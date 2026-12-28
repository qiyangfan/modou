"""净效果 DDL/DML 合成（ADR-0010）：双态内省对照 → 确定性净效果语句。

推导权威是数据库内省的结构化字段，不解析变更集 DDL 拼终态（ADR-0004）；
sqlglot 仅用于识别语句类别与 DML 目标表（路由用途），不参与终态推导。
排序一律用 Python sorted（UTF-8 码点序与 LC_ALL=C 字节序等价），保证
同一输入重复生成的 DDL 部分字节一致。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TypeVar

import sqlglot
from sqlglot import exp

from modou.db import quote_ident
from modou.diff.render import collapse_ddl_whitespace
from modou.replay.splitter import unwrap_version_conditional
from modou.snapshot.model import (
    CheckDef,
    ColumnDef,
    DatabaseInventory,
    ForeignKeyDef,
    IndexDef,
    IndexPart,
    ObjectDef,
    TableDef,
)

T = TypeVar("T")

# 建库/改库语句的字符集从 collation 前缀推导（MySQL collation 命名恒为 <charset>_<suffix>，
# 含 charset 为 binary、collation 为 binary 的特例，前缀规则同样成立）
# 表对象语句里需要 DELIMITER 包装的 CREATE（过程体含内嵌分号，客户端会误切）
_ROUTINE_CREATE_PATTERN = re.compile(
    r"^CREATE\s+(?:OR\s+REPLACE\s+)?(PROCEDURE|FUNCTION|TRIGGER|EVENT)\b", re.IGNORECASE
)
# 对象 DDL 头部的名称 token（用于注入库名限定）
_OBJECT_NAME_PATTERN = re.compile(
    r"(?is)^(CREATE\s+(?:OR\s+REPLACE\s+)?"
    r"(?:ALGORITHM\s*=\s*[A-Z]+\s+)?(?:DEFINER\s*=\s*\S+\s+)?"
    r"(?:SQL\s+SECURITY\s+(?:DEFINER|INVOKER)\s+)?"
    r"(?:VIEW|PROCEDURE|FUNCTION|TRIGGER|EVENT)\s+)([^\s(]+)(.*)$"
)
_AUTO_INCREMENT_COUNTER = re.compile(r"\s*AUTO_INCREMENT=\d+\b", re.IGNORECASE)
_LEADING_CREATE_TABLE = re.compile(r"^CREATE\s+TABLE\s+\S+\s*", re.IGNORECASE | re.DOTALL)
# 默认值文本含括号（函数/表达式）时按表达式默认值加括号输出
_BINARY_TYPE_PREFIXES = ("binary", "varbinary", "blob", "tinyblob", "mediumblob", "longblob")

_DML_TYPES: tuple[type[exp.Expression], ...] = (exp.Insert, exp.Update, exp.Delete, exp.Replace, exp.Merge)
_DDL_TYPES: tuple[type[exp.Expression], ...] = (exp.Create, exp.Alter, exp.Drop)


@dataclass(frozen=True)
class FilteredDml:
    """被过滤的数据语句（作用于终态不存在的表）。"""

    source_file: str
    statement_index: int
    sql: str
    reason: str


@dataclass
class SynthesisResult:
    """合成结果：净效果 DDL（有序）、保留的 DML（原序）与过滤记录。"""

    ddl_statements: list[str] = field(default_factory=list)
    dml_kept: list[str] = field(default_factory=list)
    filtered: list[FilteredDml] = field(default_factory=list)
    tables_created: int = 0
    tables_altered: int = 0
    tables_dropped: int = 0
    objects_changed: int = 0
    databases: list[str] = field(default_factory=list)


def synthesize(
    previous_inventories: dict[str, DatabaseInventory],
    target_inventories: dict[str, DatabaseInventory],
    dml_statements: list[tuple[str, int, str]],
    *,
    default_database: str | None = None,
) -> SynthesisResult:
    """由上一状态与目标态的内省清单合成净效果；DML 按原序保留、仅过滤退役表的语句。"""
    result = SynthesisResult()
    touched: list[str] = []
    db_names = sorted(set(previous_inventories) | set(target_inventories))

    for db_name in db_names:
        previous, target = previous_inventories.get(db_name), target_inventories.get(db_name)
        if target is None:
            result.ddl_statements.append(f"DROP DATABASE {qualify(db_name)};")
            if previous is not None:
                result.tables_dropped += len(previous.tables)
            touched.append(db_name)
            continue
        if previous is None:
            result.ddl_statements.append(
                f"CREATE DATABASE {qualify(db_name)} CHARACTER SET {target.charset} COLLATE {target.collation};"
            )
            touched.append(db_name)
        elif (previous.charset, previous.collation) != (target.charset, target.collation):
            result.ddl_statements.append(
                f"ALTER DATABASE {qualify(db_name)} CHARACTER SET {target.charset} COLLATE {target.collation};"
            )
            touched.append(db_name)
        _synthesize_tables(result, touched, db_name, previous, target)
        _synthesize_objects(result, touched, db_name, previous, target)

    result.objects_changed = _count_object_changes(previous_inventories, target_inventories)
    result.databases = sorted(dict.fromkeys(touched))
    _preserve_dml(result, target_inventories, dml_statements, default_database=default_database)
    return result


def qualify(db_name: str, name: str | None = None) -> str:
    """反引号限定名；单参时仅库名，双参时输出 `db`.`name`。"""
    if name is None:
        return quote_ident(db_name)
    return f"{quote_ident(db_name)}.{quote_ident(name)}"


def assemble_artifact(header: str, result: SynthesisResult) -> str:
    """装配产物：会话前导 + 净效果 DDL（过程体 DELIMITER 包装）+ 原序 DML + 收尾。

    DDL 部分不含时间戳，同一输入重复装配字节一致；出处头时间戳除外（ADR-0010）。
    """
    lines: list[str] = [header.rstrip()]
    lines.append("SET NAMES utf8mb4;")
    lines.append("SET FOREIGN_KEY_CHECKS=0;")
    for statement in result.ddl_statements:
        lines.extend(_artifact_lines(statement))
    lines.extend(statement if statement.rstrip().endswith(";") else statement + ";" for statement in result.dml_kept)
    lines.append("SET FOREIGN_KEY_CHECKS=1;")
    return "\n".join(lines) + "\n"


def _artifact_lines(statement: str) -> list[str]:
    """过程/触发器/事件的 CREATE 体内含分号，用 DELIMITER 包装供客户端与回放切分器识别。"""
    text = statement.rstrip()
    if _ROUTINE_CREATE_PATTERN.match(text):
        if text.endswith(";"):
            text = text[:-1].rstrip()
        return ["DELIMITER $$", f"{text}$$", "DELIMITER ;"]
    return [text if text.endswith(";") else text + ";"]


def _synthesize_tables(
    result: SynthesisResult,
    touched: list[str],
    db_name: str,
    previous: DatabaseInventory | None,
    target: DatabaseInventory,
) -> None:
    previous_tables = previous.tables if previous is not None else {}
    for name in sorted(set(previous_tables) | set(target.tables)):
        previous_table, target_table = previous_tables.get(name), target.tables.get(name)
        if target_table is None:
            result.ddl_statements.append(f"DROP TABLE {qualify(db_name, name)};")
            result.tables_dropped += 1
            touched.append(db_name)
        elif previous_table is None:
            result.ddl_statements.append(_create_table(db_name, target_table))
            result.tables_created += 1
            touched.append(db_name)
        else:
            alter = _alter_table(db_name, previous_table, target_table)
            if alter is not None:
                result.ddl_statements.append(alter)
                result.tables_altered += 1
                touched.append(db_name)


def _create_table(db_name: str, table: TableDef) -> str:
    """新表取终态 SHOW CREATE 原文：剥 AUTO_INCREMENT 计数器，注入库名限定。"""
    body = _AUTO_INCREMENT_COUNTER.sub("", _LEADING_CREATE_TABLE.sub("", table.ddl, count=1)).rstrip()
    return f"CREATE TABLE {qualify(db_name, table.name)} {body};"


def _alter_table(db_name: str, previous_table: TableDef, target_table: TableDef) -> str | None:
    """变更表按五面差异合成 ALTER；无差异返回 None。"""
    actions = _column_actions(previous_table, target_table)
    actions.extend(_index_actions(previous_table, target_table))
    actions.extend(_foreign_key_actions(db_name, previous_table, target_table))
    actions.extend(_check_actions(previous_table, target_table))
    options = _option_actions(previous_table, target_table)
    actions.extend(options)
    if not actions:
        return None
    return f"ALTER TABLE {qualify(db_name, previous_table.name)} {', '.join(actions)};"


def _column_actions(previous_table: TableDef, target_table: TableDef) -> list[str]:
    """列差异：同位次一删一增按改名合成 CHANGE，其余 DROP/ADD/MODIFY（按目标位次稳定序）。"""
    previous_by_name = {c.name: c for c in previous_table.columns}
    target_by_name = {c.name: c for c in target_table.columns}
    added = sorted(set(target_by_name) - set(previous_by_name))
    removed = sorted(set(previous_by_name) - set(target_by_name))
    changed = sorted(
        name for name in set(previous_by_name) & set(target_by_name) if previous_by_name[name] != target_by_name[name]
    )

    # 改名判定：被删列与新增列目标位次相同 → CHANGE（保留该列数据；语义由验证门槛兜底）
    rename_by_ordinal = {target_by_name[name].ordinal: name for name in added}
    renames: set[str] = set()
    for name in removed:
        if previous_by_name[name].ordinal in rename_by_ordinal:
            renames.add(name)
    renamed_ordinals = {previous_by_name[name].ordinal for name in renames}

    actions: list[str] = [f"DROP COLUMN {quote_ident(name)}" for name in removed if name not in renames]
    # 列增改按目标位次输出（ADD 的锚点引用更低位次的列，先低位次后高位次）
    column_ops: list[tuple[int, str]] = []
    for name in added:
        target_column = target_by_name[name]
        if target_column.ordinal in renamed_ordinals:
            continue  # 该位次已按改名合成 CHANGE
        anchor = _anchor(target_table, target_column.ordinal)
        column_ops.append(
            (target_column.ordinal, f"ADD COLUMN {_render_column_def(target_column, target_table)} {anchor}")
        )
    for name in changed:
        target_column = target_by_name[name]
        previous_column = previous_by_name[name]
        anchor = (
            _anchor(target_table, target_column.ordinal) if target_column.ordinal != previous_column.ordinal else ""
        )
        suffix = f" {anchor}" if anchor else ""
        column_ops.append(
            (target_column.ordinal, f"MODIFY COLUMN {_render_column_def(target_column, target_table)}{suffix}")
        )
    for old_name in sorted(renames):
        ordinal = previous_by_name[old_name].ordinal
        new_name = rename_by_ordinal[ordinal]
        column_ops.append(
            (
                ordinal,
                f"CHANGE COLUMN {quote_ident(old_name)} {_render_column_def(target_by_name[new_name], target_table)}",
            )
        )
    column_ops.sort(key=lambda item: item[0])
    actions.extend(action for _, action in column_ops)
    return actions


def _anchor(table: TableDef, ordinal: int) -> str:
    """列位置锚定：首位列用 FIRST，其余 AFTER 前一列（以目标态位次为准）。"""
    if ordinal <= 1:
        return "FIRST"
    previous_column = next((c for c in table.columns if c.ordinal == ordinal - 1), None)
    return f"AFTER {quote_ident(previous_column.name)}" if previous_column else "FIRST"


def _named_set_diff[T](
    previous_by_name: dict[str, T], target_by_name: dict[str, T]
) -> tuple[list[str], list[str], list[str]]:
    """按名集合三分：`(dropped, changed, added)`，各自按名排序。

    dropped = 上一状态独有；changed = 两态同名但定义不同（dataclass 比较）；
    added = 目标态独有。三个调用方（索引/外键/CHECK）只负责把名字映射成各自语法的 DDL 片段。
    """
    dropped = sorted(set(previous_by_name) - set(target_by_name))
    changed = sorted(
        name for name in set(previous_by_name) & set(target_by_name) if previous_by_name[name] != target_by_name[name]
    )
    added = sorted(set(target_by_name) - set(previous_by_name))
    return dropped, changed, added


def _index_actions(previous_table: TableDef, target_table: TableDef) -> list[str]:
    """索引差异：删在前（FK 依赖的索引先于列操作），增在后；改名按 DROP+ADD。"""
    previous_by_name = {i.name: i for i in previous_table.indexes}
    target_by_name = {i.name: i for i in target_table.indexes}
    dropped, changed, added = _named_set_diff(previous_by_name, target_by_name)
    actions: list[str] = [
        "DROP PRIMARY KEY" if name == "PRIMARY" else f"DROP INDEX {quote_ident(name)}" for name in dropped
    ]
    for name in changed:
        actions.append("DROP PRIMARY KEY" if name == "PRIMARY" else f"DROP INDEX {quote_ident(name)}")
        actions.append(_render_add_index(target_by_name[name]))
    actions.extend(_render_add_index(target_by_name[name]) for name in added)
    return actions


def _render_add_index(index: IndexDef) -> str:
    if index.name == "PRIMARY":
        return f"ADD PRIMARY KEY {_render_index_parts(index)}"
    kind = "UNIQUE KEY" if index.unique else "KEY"
    visibility = " INVISIBLE" if not index.visible else ""
    return f"ADD {kind} {quote_ident(index.name)} {_render_index_parts(index)}{visibility}"


def _render_index_parts(index: IndexDef) -> str:
    parts = ", ".join(_render_index_part(part) for part in index.parts)
    return f"({parts})"


def _render_index_part(part: IndexPart) -> str:
    direction = " DESC" if part.direction == "D" else ""
    if part.expression:
        expression = part.expression.strip()
        # information_schema 的表达式可能已带整体外括号，剥一层避免 ADD KEY 双层括号
        if expression.startswith("(") and expression.endswith(")"):
            expression = expression[1:-1].strip()
        return f"({expression}){direction}"
    if part.sub_part:
        return f"{quote_ident(part.column)}({part.sub_part}){direction}"
    return f"{quote_ident(part.column)}{direction}"


def _foreign_key_actions(db_name: str, previous_table: TableDef, target_table: TableDef) -> list[str]:
    """外键差异：删在前增在后；引用表带库名限定（产物执行期无 USE 上下文）。"""
    previous_by_name = {fk.name: fk for fk in previous_table.foreign_keys}
    target_by_name = {fk.name: fk for fk in target_table.foreign_keys}
    dropped, changed, added = _named_set_diff(previous_by_name, target_by_name)
    actions = [f"DROP FOREIGN KEY {quote_ident(name)}" for name in dropped]
    for name in changed:
        actions.append(f"DROP FOREIGN KEY {quote_ident(name)}")
        actions.append(_render_add_foreign_key(name, target_by_name[name], db_name))
    actions.extend(_render_add_foreign_key(name, target_by_name[name], db_name) for name in added)
    return actions


def _render_add_foreign_key(name: str, fk: ForeignKeyDef, db_name: str) -> str:
    columns = ", ".join(quote_ident(c) for c in fk.columns)
    ref_columns = ", ".join(quote_ident(c) for c in fk.ref_columns)
    # 引用表带库名限定：产物执行期无 USE 上下文
    references = f"REFERENCES {qualify(fk.ref_database or db_name, fk.ref_table)} ({ref_columns})"
    text = f"ADD CONSTRAINT {quote_ident(name)} FOREIGN KEY ({columns}) {references}"
    if fk.on_delete and fk.on_delete != "NO ACTION":
        text += f" ON DELETE {fk.on_delete}"
    if fk.on_update and fk.on_update != "NO ACTION":
        text += f" ON UPDATE {fk.on_update}"
    return text


def _check_actions(previous_table: TableDef, target_table: TableDef) -> list[str]:
    """CHECK 差异：删除用 DROP CONSTRAINT，新增带 ENFORCED 标注。"""
    previous_by_name = {c.name: c for c in previous_table.check_constraints}
    target_by_name = {c.name: c for c in target_table.check_constraints}
    dropped, changed, added = _named_set_diff(previous_by_name, target_by_name)
    actions = [f"DROP CONSTRAINT {quote_ident(name)}" for name in dropped]
    for name in changed:
        actions.append(f"DROP CONSTRAINT {quote_ident(name)}")
        actions.append(_render_add_check(target_by_name[name]))
    actions.extend(_render_add_check(target_by_name[name]) for name in added)
    return actions


def _render_add_check(check: CheckDef) -> str:
    enforced = "NOT ENFORCED" if check.enforced == "NO" else "ENFORCED"
    return f"ADD CONSTRAINT {quote_ident(check.name)} CHECK {check.expression} {enforced}"


def _option_actions(previous_table: TableDef, target_table: TableDef) -> list[str]:
    """表选项差异：ENGINE / DEFAULT CHARACTER SET+COLLATE / COMMENT / 其余 create_options。"""
    actions: list[str] = []
    if previous_table.engine != target_table.engine and target_table.engine:
        actions.append(f"ENGINE={target_table.engine}")
    if previous_table.collation != target_table.collation and target_table.collation:
        charset = target_table.collation.split("_", 1)[0]
        actions.append(f"DEFAULT CHARACTER SET={charset}")
        actions.append(f"COLLATE={target_table.collation}")
    if previous_table.comment != target_table.comment:
        actions.append(f"COMMENT='{_escape(target_table.comment)}'")
    if previous_table.create_options != target_table.create_options and target_table.create_options:
        actions.append(target_table.create_options)
    return actions


# 非表对象的同义词形态：与 diff/render.py 的 _OBJECT_CATEGORIES（tables/views/… 六类）
# 刻意不同——本表无 tables（表走专门的 _synthesize_tables），第二列是 SHOW CREATE 的
# kind 大写词而非 object_type 小写名。两侧新增/删减对象类型时须同步修改（同步锚点）。
_OBJECT_FIELDS: tuple[tuple[str, str], ...] = (
    ("views", "VIEW"),
    ("procedures", "PROCEDURE"),
    ("functions", "FUNCTION"),
    ("triggers", "TRIGGER"),
    ("events", "EVENT"),
)


def _synthesize_objects(
    result: SynthesisResult,
    touched: list[str],
    db_name: str,
    previous: DatabaseInventory | None,
    target: DatabaseInventory,
) -> None:
    """对象（视图/过程/函数/触发器/事件）：新取终态 DDL，变更 DROP+CREATE，消失 DROP。"""
    for attr, kind in _OBJECT_FIELDS:
        previous_objects = getattr(previous, attr) if previous is not None else {}
        target_objects = getattr(target, attr)
        for name in sorted(set(previous_objects) - set(target_objects)):
            result.ddl_statements.append(f"DROP {kind} {qualify(db_name, name)};")
            touched.append(db_name)
        for name in sorted(set(previous_objects) & set(target_objects)):
            if collapse_ddl_whitespace(previous_objects[name].ddl) != collapse_ddl_whitespace(target_objects[name].ddl):
                result.ddl_statements.append(f"DROP {kind} {qualify(db_name, name)};")
                result.ddl_statements.append(_qualify_object_create(db_name, target_objects[name]) + ";")
                touched.append(db_name)
        for name in sorted(set(target_objects) - set(previous_objects)):
            result.ddl_statements.append(_qualify_object_create(db_name, target_objects[name]) + ";")
            touched.append(db_name)


def _qualify_object_create(db_name: str, obj: ObjectDef) -> str:
    """对象 DDL 注入库名限定；头部形态不符合预期时保守保留原文。"""
    match = _OBJECT_NAME_PATTERN.match(obj.ddl)
    if match is None:
        return obj.ddl
    head, name_token, rest = match.group(1), match.group(2), match.group(3)
    if name_token.strip('`"') != obj.name:
        return obj.ddl
    return f"{head}{qualify(db_name, obj.name)}{rest}"


def _count_object_changes(
    previous_inventories: dict[str, DatabaseInventory], target_inventories: dict[str, DatabaseInventory]
) -> int:
    count = 0
    for db_name in set(previous_inventories) | set(target_inventories):
        previous = previous_inventories.get(db_name)
        target = target_inventories.get(db_name)
        for attr, _kind in _OBJECT_FIELDS:
            previous_objects = getattr(previous, attr) if previous else {}
            target_objects = getattr(target, attr) if target else {}
            count += len(set(previous_objects) ^ set(target_objects))
            count += sum(
                1
                for name in set(previous_objects) & set(target_objects)
                if collapse_ddl_whitespace(previous_objects[name].ddl)
                != collapse_ddl_whitespace(target_objects[name].ddl)
            )
    return count


def _preserve_dml(
    result: SynthesisResult,
    target_inventories: dict[str, DatabaseInventory],
    dml_statements: list[tuple[str, int, str]],
    *,
    default_database: str | None,
) -> None:
    """DML 原序保留；仅过滤作用于终态不存在表的语句（不做行级净效果反推）。

    无法解析或非 DDL/DML 可识别的语句保守保留（丢弃未知语句会静默改变语义）；
    可识别的 DDL 语句由净效果合成替代，不保留。
    """
    for source_file, statement_index, statement in dml_statements:
        classification = _classify(statement)
        if classification is None:
            result.dml_kept.append(statement)
            continue
        kind, target = classification
        if kind != "dml" or target is None:
            continue  # 可识别 DDL：由合成产物替代
        resolved = _resolve_target(target, target_inventories, default_database)
        if resolved is None:
            result.dml_kept.append(statement)
            continue
        db_name, table_name = resolved
        inventory = target_inventories.get(db_name)
        if inventory is None or table_name not in inventory.tables:
            result.filtered.append(
                FilteredDml(
                    source_file=source_file,
                    statement_index=statement_index,
                    sql=statement,
                    reason="retired_table",
                )
            )
            continue
        result.dml_kept.append(statement)


def _classify(statement: str) -> tuple[str, exp.Table | None] | None:
    """语句分类：('dml', 目标表) / ('ddl', None) / None（未识别，保守保留）。"""
    unwrapped, _gate = unwrap_version_conditional(statement)
    try:
        node = sqlglot.parse_one(unwrapped, dialect="mysql")
    except (sqlglot.errors.ParseError, ValueError):
        return None
    if node is None:
        return None
    if isinstance(node, _DML_TYPES):
        target_node = node.this
        if isinstance(target_node, exp.Schema):
            # INSERT INTO t (cols) 的目标是 Schema(this=Table)；剥一层取表
            target_node = target_node.this
        if not isinstance(target_node, exp.Table):
            return None
        return "dml", target_node
    if isinstance(node, _DDL_TYPES):
        return "ddl", None
    return None


def _resolve_target(
    table: exp.Table,
    target_inventories: dict[str, DatabaseInventory],
    default_database: str | None,
) -> tuple[str, str] | None:
    """解析 DML 目标（库名, 表名）：限定名优先，其次 default_database，再次唯一目标库。

    返回 None = 完全无法定位（保守保留语句）；定位成功后的存在性判断由调用方过滤。
    """
    db_name = table.db or default_database
    if db_name is None and len(target_inventories) == 1:
        db_name = next(iter(target_inventories))
    if db_name is None:
        return None
    return db_name, table.name


def _render_column_def(column: ColumnDef, table: TableDef) -> str:
    """由内省结构化字段渲染列定义（MODIFY/CHANGE/ADD 通用）。"""
    parts = [quote_ident(column.name), column.column_type]
    if column.generation_expression:
        stored = "STORED" if "STORED" in column.extra.upper() else "VIRTUAL"
        parts.append(f"GENERATED ALWAYS AS ({column.generation_expression}) {stored}")
    else:
        _append_charset(parts, column, table)
    parts.append("NOT NULL" if not column.nullable else "NULL")
    if not column.generation_expression:
        if column.default is not None:
            text = str(column.default)
            parts.append(f"DEFAULT ({text})" if "(" in text else f"DEFAULT {text}")
        if "auto_increment" in column.extra.lower():
            parts.append("AUTO_INCREMENT")
        on_update = _on_update_clause(column.extra)
        if on_update:
            parts.append(f"ON UPDATE {on_update}")
    if column.comment:
        parts.append(f"COMMENT '{_escape(column.comment)}'")
    return " ".join(parts)


def _append_charset(parts: list[str], column: ColumnDef, table: TableDef) -> None:
    """字符串列仅在 collation 异于表默认时显式声明（继承列省略，避免 MODIFY 重置语义漂移）。"""
    if column.collation is None:
        return
    if column.column_type.lower().startswith(_BINARY_TYPE_PREFIXES):
        return  # 二进制类型不接受字符集子句
    if column.collation == table.collation:
        return
    parts.append(f"CHARACTER SET {column.collation.split('_', 1)[0]}")
    parts.append(f"COLLATE {column.collation}")


def _on_update_clause(extra: str) -> str | None:
    lowered = extra.lower()
    marker = "on update "
    if marker not in lowered:
        return None
    index = lowered.index(marker)
    return extra[index + len(marker) :].strip()


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("'", "''")
