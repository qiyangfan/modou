"""diff 渲染内核：两方/三方对照共用的维度标签、渲染原语与 DDL 归一。

两方（twoway）与三方（threeway）对照共用同一套渲染文本与存在性标记，
保证同一对象在两类报告里的口径一致；此前 twoway 寄生导入 threeway 私有
符号、DDL 归一存在双胞胎实现，收敛到此单一事实源（ADR-0011 同源原则）。
"""

from __future__ import annotations

from typing import Any

from modou.snapshot.model import (
    CheckDef,
    ColumnDef,
    ForeignKeyDef,
    IndexDef,
    IndexPart,
)

MISSING_MARKER = "<missing>"

_OBJECT_CATEGORIES: list[tuple[str, str]] = [
    # (inventory 属性, object_type)
    ("tables", "table"),
    ("views", "view"),
    ("procedures", "procedure"),
    ("functions", "function"),
    ("triggers", "trigger"),
    ("events", "event"),
]

_DIMENSION_LABELS: dict[str, str] = {
    "existence": "存在性",
    "options": "表选项",
    "columns": "列",
    "indexes": "索引",
    "foreign_keys": "外键",
    "check_constraints": "检查约束",
    "definition": "定义",
    "charset": "库字符集",
    "collation": "库排序规则",
}

OBJECT_TYPE_LABELS: dict[str, str] = {
    "database": "库",
    "table": "表",
    "view": "视图",
    "procedure": "存储过程",
    "function": "函数",
    "trigger": "触发器",
    "event": "事件",
}


def normalize_ddl(ddl: str) -> str:
    """归一 DDL 空白，跨版本的换行和缩进不算漂移；比较和展示使用同一文本。"""
    return " ".join(ddl.split())


def render_table_options(options: tuple[Any, ...]) -> str:
    engine, collation, comment, create_options = options
    return f"engine={engine} collation={collation} comment={comment!r} options={create_options!r}"


def render_column(column: ColumnDef) -> str:
    # 参与相等性比较的字段都必须出现在渲染文本中；缺 collation/comment 时两侧文本相同，读者看不出差异
    nullability = "NULL" if column.nullable else "NOT NULL"
    default = f" default={column.default!r}" if column.default is not None else ""
    extra = f" extra={column.extra}" if column.extra else ""
    generated = f" as({column.generation_expression})" if column.generation_expression else ""
    collation = f" collation={column.collation}" if column.collation else ""
    comment = f" comment={column.comment!r}" if column.comment else ""
    return f"{column.column_type} {nullability}{default}{extra}{generated}{collation}{comment} ordinal={column.ordinal}"


def render_index(index: IndexDef) -> str:
    parts = ",".join(render_index_part(part) for part in index.parts)
    uniqueness = "unique" if index.unique else "index"
    return f"{uniqueness}({parts})"


def render_index_part(part: IndexPart) -> str:
    if part.expression:
        text = part.expression
    elif part.sub_part:
        text = f"{part.column}({part.sub_part})"
    else:
        text = part.column
    # 降序方向是结构的一部分，缺省时两侧渲染相同
    return f"{text} {part.direction}" if part.direction == "D" else text


def render_foreign_key(fk: ForeignKeyDef) -> str:
    return f"{fk.columns}->{fk.ref_table}.{fk.ref_columns} on_update={fk.on_update} on_delete={fk.on_delete}"


def render_check(check: CheckDef) -> str:
    return f"{check.expression} enforced={check.enforced}"


# 两方/三方对照的公共别名聚合：_render_* 是两个内核文件的既有调用面，集中
# 在此定义，避免每文件重复同一组 as 导入（jscpd 克隆源）。
_render_check = render_check
_render_column = render_column
_render_foreign_key = render_foreign_key
_render_index = render_index
_render_table_options = render_table_options
