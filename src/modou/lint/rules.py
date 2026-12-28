"""基于 sqlglot AST 的 SOAR 高频反模式规则库；规则范围与判定规则见 ``docs/rules.md``。"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import sqlglot.expressions as exp

from modou.lint.engine import LEVEL_ERROR, LEVEL_INFO, LEVEL_WARNING, Rule, Thresholds

# ── 判定辅助 ────────────────────────────────────────────────────────────────

_INT_DTYPE_NAMES = {
    "INT",
    "INTEGER",
    "TINYINT",
    "SMALLINT",
    "MEDIUMINT",
    "BIGINT",
    # BIGINT UNSIGNED 等：sqlglot 归一为 U 前缀类型
    "UINT",
    "UTINYINT",
    "USMALLINT",
    "UMEDIUMINT",
    "UBIGINT",
    # MySQL 别名：SERIAL 等价 BIGINT UNSIGNED AUTO_INCREMENT UNIQUE，BOOLEAN/BOOL 等价 TINYINT(1)
    "SERIAL",
    "BOOLEAN",
    "BOOL",
}
_TIMESTAMP_DTYPE_NAMES = {"TIMESTAMP", "TIMESTAMPTZ"}
_CHAR_DTYPE_NAMES = {"VARCHAR", "CHAR", "NVARCHAR", "TEXT", "TINYTEXT", "MEDIUMTEXT", "LONGTEXT"}
_PASSWORD_NAMES = {"password", "passwd", "pwd", "pass", "userpass", "user_pass", "login_password"}
_HASH_MARKERS = ("hash", "md5", "sha", "digest", "token")
_COMPARISON_NODES = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like, exp.In)
_ARITHMETIC_NODES = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)


def _create_table_entries(tree: exp.Expr) -> list[exp.Expr]:
    """返回 CREATE TABLE 的条目（列定义与约束）；非建表语句返回空。"""
    if not isinstance(tree, exp.Create) or tree.kind != "TABLE":
        return []
    schema = tree.this
    if not isinstance(schema, exp.Schema):
        return []
    return list(schema.expressions)


def _column_defs(tree: exp.Expr) -> list[exp.ColumnDef]:
    """返回 CREATE TABLE 的列定义；非建表语句返回空。"""
    return [e for e in _create_table_entries(tree) if isinstance(e, exp.ColumnDef)]


def _table_constraints(tree: exp.Expr) -> list[exp.Expr]:
    return [e for e in _create_table_entries(tree) if not isinstance(e, exp.ColumnDef)]


def _flattened_table_constraints(tree: exp.Expr) -> list[exp.Expr]:
    """展开具名 CONSTRAINT 内的主键和索引约束。"""
    flattened: list[exp.Expr] = []
    for constraint in _table_constraints(tree):
        if isinstance(constraint, exp.Constraint):
            flattened.extend(constraint.args.get("expressions") or [])
        else:
            flattened.append(constraint)
    return flattened


def _dtype_name(coldef: exp.ColumnDef) -> str:
    kind = coldef.args.get("kind")
    if kind is None or getattr(kind, "this", None) is None:
        return ""
    return str(kind.this.name) if hasattr(kind.this, "name") else str(kind.this)


def _constraint_kinds(coldef: exp.ColumnDef) -> list[exp.Expr]:
    return [c.args["kind"] for c in (coldef.constraints or []) if c.args.get("kind") is not None]


def _has_constraint_of(coldef: exp.ColumnDef, constraint_type: type | tuple[type, ...]) -> bool:
    return any(isinstance(k, constraint_type) for k in _constraint_kinds(coldef))


def _index_column_name(index: exp.Expr) -> str:
    """读取普通 KEY 或 UNIQUE KEY 的显式索引名。"""
    this = index.args.get("this")
    if isinstance(this, exp.Schema):
        return this.this.name if isinstance(this.this, exp.Identifier) else ""
    return this.name if isinstance(this, exp.Identifier) else ""


def _naming_pairs(tree: exp.Expr) -> list[tuple[str, str]]:
    """返回表级 UNIQUE KEY 与普通 KEY 的命名检查项；FULLTEXT、SPATIAL 和列级 UNIQUE 不检查。"""
    pairs: list[tuple[str, str]] = []

    def fulltext_or_spatial(node: exp.Expr) -> bool:
        return str(node.args.get("kind") or "").upper() in ("FULLTEXT", "SPATIAL")

    for constraint in _table_constraints(tree):
        if isinstance(constraint, exp.Constraint):
            name = constraint.this.name if isinstance(constraint.this, exp.Identifier) else ""
            for inner in constraint.args.get("expressions") or []:
                if isinstance(inner, exp.UniqueColumnConstraint):
                    pairs.append((name, "uk_"))
                elif isinstance(inner, exp.IndexColumnConstraint) and not fulltext_or_spatial(inner):
                    pairs.append((name, "idx_"))
        elif isinstance(constraint, exp.UniqueColumnConstraint):
            pairs.append((_index_column_name(constraint), "uk_"))
        elif isinstance(constraint, exp.IndexColumnConstraint) and not fulltext_or_spatial(constraint):
            pairs.append((_index_column_name(constraint), "idx_"))
    return pairs


def _prune_nested_query(node: exp.Expr) -> bool:
    """子查询/集合操作边界：其内部的谓词与列自成上下文，不归外层。"""
    return isinstance(node, (exp.Select, exp.Union, exp.Subquery))


def _wrapped_predicate_columns(node: exp.Expr | None) -> list[exp.Column]:
    """返回比较表达式中被函数或运算包裹的列，去重并保持顺序；不跨子查询和集合操作。

    Func/运算子树内的二次遍历同样剪枝（M-001）：否则函数内部的子查询列会被误收敛
    为「被包裹列」，穿透边界成批误报。
    """
    if node is None:
        return []
    seen: set[int] = set()
    columns: list[exp.Column] = []
    for sub in node.walk(prune=_prune_nested_query):
        if not isinstance(sub, (*exp.Func.__subclasses__(), *_ARITHMETIC_NODES)):
            continue
        for col in sub.walk(prune=_prune_nested_query):
            if isinstance(col, exp.Column) and id(col) not in seen:
                seen.add(id(col))
                columns.append(col)
    return columns


def _predicate_roots(tree: exp.Expr) -> list[exp.Expr]:
    """谓词上下文根节点：各级查询的 WHERE / HAVING / JOIN（含 ON），含嵌套查询各自的谓词。

    SET 赋值目标、SELECT 列表与 ORDER BY 不在其中——索引失效判定只关心谓词
    （M-001 改进方向①）。
    """
    return [node for node in tree.walk() if isinstance(node, (exp.Where, exp.Having, exp.Join))]


def _predicate_comparisons(root: exp.Expr) -> list[exp.Expr]:
    """谓词上下文内的比较节点；跨进子查询/集合操作即止（其谓词自成上下文，另册覆盖）。"""
    return [node for node in root.walk(prune=_prune_nested_query) if isinstance(node, _COMPARISON_NODES)]


def _fun001_messages(tree: exp.Expr) -> list[str]:
    """谓词中被函数/运算包裹的列命中；同语句同规则按列集合聚合为一条消息（M-001 改进方向③）。"""
    grouped: dict[tuple[str, ...], None] = {}
    for root in _predicate_roots(tree):
        for comparison in _predicate_comparisons(root):
            columns = _wrapped_predicate_columns(comparison)
            if columns:
                grouped.setdefault(tuple(dict.fromkeys(col.name for col in columns)))
    return [f"谓词中列 {', '.join(names)} 被函数或运算包裹，索引失效" for names in grouped]


def _is_prefix_wildcard_like(like: exp.Expr) -> bool:
    return (
        isinstance(like.this, exp.Column)
        and isinstance(like.expression, exp.Literal)
        and isinstance(like.expression.this, str)
        and like.expression.this[:1] in ("%_")
    )


def _pk_column_name(pk_part: exp.Expr) -> str:
    """取主键列名；sqlglot 各版本可能给出 Column 或 Identifier。"""
    return pk_part.name if hasattr(pk_part, "name") else ""


def _has_pk_or_unique(tree: exp.Expr) -> bool:
    """判断建表语句是否声明主键或唯一键（含列级、表级和具名约束）。"""
    for coldef in _column_defs(tree):
        if _has_constraint_of(coldef, (exp.PrimaryKeyColumnConstraint, exp.UniqueColumnConstraint)):
            return True
    return any(isinstance(c, (exp.PrimaryKey, exp.UniqueColumnConstraint)) for c in _flattened_table_constraints(tree))


def _pk_column_defs(tree: exp.Expr) -> list[exp.ColumnDef]:
    """返回主键列定义，合并列级与表级/具名 CONSTRAINT 声明。"""
    by_name = {coldef.name: coldef for coldef in _column_defs(tree)}
    names = [coldef.name for coldef in _column_defs(tree) if _has_constraint_of(coldef, exp.PrimaryKeyColumnConstraint)]
    for constraint in _flattened_table_constraints(tree):
        if isinstance(constraint, exp.PrimaryKey):
            names.extend(name for name in (_pk_column_name(e) for e in constraint.expressions) if name)
    seen: set[str] = set()
    coldefs: list[exp.ColumnDef] = []
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        coldef = by_name.get(name)
        if coldef is not None:
            coldefs.append(coldef)
    return coldefs


def _secondary_index_count(tree: exp.Expr) -> int:
    """统计二级索引数；列级 UNIQUE 计入，主键不计。"""
    count = sum(
        1
        for c in _flattened_table_constraints(tree)
        if isinstance(c, (exp.IndexColumnConstraint, exp.UniqueColumnConstraint))
    )
    count += sum(1 for coldef in _column_defs(tree) if _has_constraint_of(coldef, exp.UniqueColumnConstraint))
    return count


def _in_null_message(node: exp.In) -> str:
    """ARG.004 的命中提示，按列表是否混有非 NULL 值区分三值逻辑结果。"""
    if all(isinstance(e, exp.Null) for e in node.expressions):
        return "IN 列表只含 NULL 字面量：条件恒不为真"
    return "IN 列表含 NULL 字面量：有匹配值时为真，无匹配值时为未知而非假；取反后恒不为真"


# ── 规则清单（26 条，顺序即输出顺序）────────────────────────────────────────


def _single_message(tree: exp.Expr, message: str, predicate: Callable[[exp.Expr], bool]) -> list[str]:
    """整树级规则：整棵解析树至多产出一条命中（与逐节点遍历的规则相区分）。"""
    return [message] if predicate(tree) else []


def _table_index_count_messages(tree: exp.Expr, th: Thresholds) -> list[str]:
    create = tree if isinstance(tree, exp.Create) and tree.kind == "TABLE" else None
    count = _secondary_index_count(create) if create is not None else 0
    return [f"二级索引 {count} 个，超过阈值 {th.index_count}"] if count > th.index_count else []


RULES: list[Rule] = [
    Rule(
        "ARG.001",
        LEVEL_WARNING,
        "LIKE 前缀通配符",
        "无法走索引；确需模糊匹配请用搜索引擎或覆盖索引+延迟关联",
        lambda tree, th: [
            f"列 {like.this.name} 的 LIKE 模式以通配符开头（{like.expression.this!r}），索引失效"
            for like in tree.find_all(exp.Like)
            if not like.args.get("negate") and _is_prefix_wildcard_like(like)
        ],
    ),
    Rule(
        "ARG.004",
        LEVEL_ERROR,
        "IN 列表含 NULL",
        "IN 列表含 NULL 时结果只会是真或未知，取反后恒不为真；疑似笔误",
        lambda tree, th: [
            _in_null_message(node)
            for node in _iter_in(tree)
            if not node.args.get("negate") and any(isinstance(e, exp.Null) for e in node.expressions)
        ],
    ),
    Rule(
        "ARG.005",
        LEVEL_WARNING,
        "IN 列表元素过多",
        "超长 IN 列表建议改临时表 JOIN 或分批",
        lambda tree, th: [
            f"IN 列表含 {len(node.expressions)} 个元素（阈值 {th.in_list}）"
            for node in _iter_in(tree)
            if len(node.expressions) > th.in_list
        ],
    ),
    Rule(
        "ARG.006",
        LEVEL_INFO,
        "对列判 NULL",
        "IS NULL 可能全表扫描；可考虑默认值语义替代",
        lambda tree, th: [
            f"列 {node.this.name} 使用 IS [NOT] NULL 判定"
            for node in tree.find_all(exp.Is)
            if isinstance(node.this, exp.Column) and isinstance(node.expression, exp.Null)
        ],
    ),
    Rule(
        "ARG.011",
        LEVEL_WARNING,
        "负向查询",
        "NOT IN / NOT LIKE 通常退化为全表扫描",
        lambda tree, th: [
            "NOT IN / NOT LIKE 负向条件无法有效利用索引"
            for node in tree.walk()
            if (isinstance(node, exp.Not) and isinstance(node.this, (exp.In, exp.Like)))
            or (isinstance(node, exp.Like) and node.args.get("negate"))
            or (isinstance(node, exp.In) and node.args.get("negate"))
        ],
    ),
    Rule(
        "CLA.001",
        LEVEL_WARNING,
        "SELECT 无 WHERE",
        "全表扫描确认是否必要；大表请加分页或过滤条件",
        lambda tree, th: _single_message(
            tree,
            "SELECT 语句无 WHERE 条件，将全表扫描",
            lambda node: (
                isinstance(node, exp.Select) and node.args.get("from_") is not None and node.args.get("where") is None
            ),
        ),
    ),
    Rule(
        "CLA.002",
        LEVEL_ERROR,
        "ORDER BY RAND()",
        "随机排序需全表计算，效率极低；用应用侧随机或随机主键法",
        lambda tree, th: [
            "ORDER BY RAND() 需对全部结果集随机计算"
            for order in tree.find_all(exp.Order)
            for expr in order.expressions
            if isinstance(expr.this, exp.Rand)
        ],
    ),
    Rule(
        "CLA.003",
        LEVEL_WARNING,
        "大 OFFSET 分页",
        "深翻页扫描并丢弃 offset 行；建议书签（keyset）分页",
        lambda tree, th: (
            [_offset_message(tree, th)] if (offset := _offset_value(tree)) is not None and offset > th.offset else []
        ),
    ),
    Rule(
        "CLA.015",
        LEVEL_ERROR,
        "UPDATE 无 WHERE",
        "全表更新；确认非误写，必要时先在影子库验证影响面",
        lambda tree, th: _single_message(
            tree,
            "UPDATE 语句无 WHERE 条件，将更新全表",
            lambda node: isinstance(node, exp.Update) and node.args.get("where") is None,
        ),
    ),
    Rule(
        "COL.001",
        LEVEL_WARNING,
        "SELECT *",
        "表结构变更时行为漂移；显式列出所需列",
        lambda tree, th: _single_message(
            tree,
            "SELECT * 随表结构变更漂移，且无法利用覆盖索引",
            lambda select: (
                isinstance(select, exp.Select)
                and any(
                    isinstance(projection, exp.Star)
                    or (isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star))
                    for projection in select.expressions
                )
            ),
        ),
    ),
    Rule(
        "COL.002",
        LEVEL_WARNING,
        "INSERT 未指定列名",
        "表结构变更（加列/调序）时语义漂移；显式列名",
        lambda tree, th: _single_message(
            tree,
            "INSERT 未显式指定列名",
            lambda node: isinstance(node, exp.Insert) and isinstance(node.this, exp.Table),
        ),
    ),
    Rule(
        "COL.005",
        LEVEL_INFO,
        "列缺注释",
        "列应带 COMMENT 说明业务含义",
        lambda tree, th: _missing_comment_message(tree),
    ),
    Rule(
        "COL.013",
        LEVEL_WARNING,
        "TIMESTAMP 列无默认值",
        "无默认值的 TIMESTAMP 列在严格模式下插入报错，影响在线变更",
        lambda tree, th: [
            f"TIMESTAMP 列 {coldef.name} 未设默认值"
            for coldef in _column_defs(tree)
            if _dtype_name(coldef) in _TIMESTAMP_DTYPE_NAMES
            and not _has_constraint_of(coldef, exp.DefaultColumnConstraint)
        ],
    ),
    Rule(
        "DIS.001",
        LEVEL_INFO,
        "疑似多余 DISTINCT",
        "若选择列含主键/唯一键，DISTINCT 无效果，徒增去重开销",
        lambda tree, th: _single_message(
            tree,
            "DISTINCT 与主键形态列并存或作用于 *，疑似多余",
            lambda select: (
                isinstance(select, exp.Select)
                and bool(select.args.get("distinct"))
                and (
                    select.find(exp.Star) is not None
                    or any(isinstance(e, exp.Column) and e.name.lower() == "id" for e in select.expressions)
                )
            ),
        ),
    ),
    Rule(
        "FUN.001",
        LEVEL_WARNING,
        "谓词中对列施加函数/运算",
        "索引失效；改写为对常量侧运算或使用函数索引（8.0+）",
        lambda tree, th: _fun001_messages(tree),
    ),
    Rule(
        "FUN.005",
        LEVEL_INFO,
        "COUNT(col) 应为 COUNT(*)",
        "COUNT(col) 语义为非空计数且难走最优计划；统计行数用 COUNT(*)",
        lambda tree, th: [
            f"COUNT({count.this.name}) 建议改为 COUNT(*)"
            for count in tree.find_all(exp.Count)
            if isinstance(count.this, exp.Column)
        ],
    ),
    Rule(
        "JOI.001",
        LEVEL_WARNING,
        "逗号 JOIN 与 ANSI JOIN 混用",
        "易引入笛卡尔积；统一 ANSI JOIN 写法",
        lambda tree, th: _single_message(
            tree,
            "逗号 JOIN 与 ANSI JOIN 混用",
            lambda select: (
                isinstance(select, exp.Select)
                and sum(1 for j in select.args.get("joins", []) or [] if j.args.get("on") is None) > 0
                and sum(1 for j in select.args.get("joins", []) or [] if j.args.get("on") is not None) > 0
            ),
        ),
    ),
    Rule(
        "KEY.002",
        LEVEL_ERROR,
        "表无主键/唯一键",
        "无主键表阻塞 gh-ost/pt-osc 在线变更，副本回放也慢",
        lambda tree, th: _single_message(
            tree,
            "表没有主键也没有唯一键，无法安全在线变更",
            lambda create: isinstance(create, exp.Create) and create.kind == "TABLE" and not _has_pk_or_unique(create),
        ),
    ),
    Rule(
        "KEY.005",
        LEVEL_WARNING,
        "单表索引数过多",
        "每加一个索引都放大写开销；合并或删除低价值索引",
        _table_index_count_messages,
    ),
    Rule(
        "KEY.007",
        LEVEL_WARNING,
        "主键应为整型",
        "非整型主键（如 VARCHAR）聚簇存储代价高、二级索引膨胀",
        lambda tree, th: _pk_type_messages(tree),
    ),
    Rule(
        "LCK.002",
        LEVEL_WARNING,
        "INSERT ON DUPLICATE KEY UPDATE",
        "自增暴涨、主从不一致风险；评估改用 INSERT IGNORE 或先查后写",
        lambda tree, th: _single_message(
            tree,
            "INSERT ON DUPLICATE KEY UPDATE：自增消耗与主从一致性风险",
            lambda node: isinstance(node, exp.Insert) and node.args.get("conflict") is not None,
        ),
    ),
    Rule(
        "RES.002",
        LEVEL_WARNING,
        "LIMIT 无 ORDER BY",
        "结果集不确定，分页可能重复/丢行；补确定性排序",
        lambda tree, th: _single_message(
            tree,
            "LIMIT 未配合 ORDER BY，结果集不确定",
            lambda select: (
                isinstance(select, exp.Select)
                and select.args.get("limit") is not None
                and select.args.get("order") is None
            ),
        ),
    ),
    Rule(
        "RES.003",
        LEVEL_ERROR,
        "UPDATE/DELETE 带 LIMIT",
        "主从执行序不一致风险；用确定范围（主键列表）替代",
        lambda tree, th: _dml_limit_message(tree),
    ),
    Rule(
        "SEC.002",
        LEVEL_ERROR,
        "疑似明文密码列",
        "密码列应存哈希（bcrypt/argon2 等），禁止明文",
        lambda tree, th: [
            f"列 {coldef.name} 疑似明文密码存储（类型 {_dtype_name(coldef)}）"
            for coldef in _column_defs(tree)
            if _looks_like_password_column(coldef)
        ],
    ),
    Rule(
        "STA.003",
        LEVEL_INFO,
        "索引命名前缀",
        "二级索引用 idx_、唯一索引用 uk_（SOAR 口径）",
        lambda tree, th: [
            f"索引 {name} 命名不符合{prefix}前缀规范"
            for name, prefix in _naming_pairs(tree)
            if name and not name.startswith(prefix)
        ],
    ),
    Rule(
        "SUB.002",
        LEVEL_INFO,
        "UNION 应为 UNION ALL",
        "无需去重时 UNION 的隐式去重开销大；确认后改 UNION ALL",
        lambda tree, th: _single_message(
            tree,
            "UNION 触发去重排序；无重复可能时改 UNION ALL",
            lambda node: isinstance(node, exp.Union) and bool(node.args.get("distinct")),
        ),
    ),
]


def _iter_in(tree: exp.Expr) -> Iterator[exp.In]:
    return tree.find_all(exp.In)


def _pk_type_messages(tree: exp.Expr) -> list[str]:
    if not (isinstance(tree, exp.Create) and tree.kind == "TABLE"):
        return []
    return [
        f"主键列 {coldef.name} 类型 {dtype} 非整型"
        for coldef in _pk_column_defs(tree)
        for dtype in [_dtype_name(coldef)]
        if dtype and dtype not in _INT_DTYPE_NAMES
    ]


def _dml_limit_message(tree: exp.Expr) -> list[str]:
    if isinstance(tree, (exp.Update, exp.Delete)) and tree.args.get("limit") is not None:
        return [f"{type(tree).__name__} 带 LIMIT 子句，主从可能不一致"]
    return []


def _offset_value(tree: exp.Expr) -> int | None:
    if not isinstance(tree, exp.Select):
        return None
    offset = tree.args.get("offset")
    if offset is None:
        return None
    literal = offset.args.get("expression") or offset.args.get("this")
    value = getattr(literal, "this", literal)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _offset_message(tree: exp.Expr, th: Thresholds) -> str:
    return f"OFFSET {_offset_value(tree)} 超过阈值 {th.offset}，深翻页将扫描并丢弃大量行"


def _missing_comment_message(tree: exp.Expr) -> list[str]:
    missing = [
        coldef.name for coldef in _column_defs(tree) if not _has_constraint_of(coldef, exp.CommentColumnConstraint)
    ]
    if not missing:
        return []
    preview = ", ".join(missing[:5]) + ("…" if len(missing) > 5 else "")
    return [f"{len(missing)} 个列缺少 COMMENT：{preview}"]


def _looks_like_password_column(coldef: exp.ColumnDef) -> bool:
    name = coldef.name.lower()
    if any(marker in name for marker in _HASH_MARKERS):
        return False
    if name not in _PASSWORD_NAMES and not name.endswith(("_password", "_passwd", "_pwd")):
        return False
    return _dtype_name(coldef) in _CHAR_DTYPE_NAMES


def get_rule(rule_id: str) -> Rule:
    for rule in RULES:
        if rule.rule_id == rule_id:
            return rule
    raise KeyError(rule_id)
