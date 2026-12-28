"""diff 共享内核：两方/三方对照共用的差异明细模型、表维度清单、渲染原语与 DDL 归一。

两方（twoway）与三方（threeway）对照共用同一套渲染文本与存在性标记，
保证同一对象在两类报告里的口径一致；此前 twoway 寄生导入 threeway 私有
符号、DDL 归一存在双胞胎实现，收敛到此单一事实源（ADR-0011 同源原则）。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot.tokenizer_core import TokenType

from modou.snapshot.model import (
    CheckDef,
    ColumnDef,
    ForeignKeyDef,
    IndexDef,
    IndexPart,
)

MISSING_MARKER = "<missing>"


@dataclass
class DimensionDiff:
    """单个维度内一条差异明细：expected/actual 均为可读渲染文本。"""

    dimension: str
    path: str
    expected: str
    actual: str


def existence_detail(name: str, expected_exists: bool, actual_exists: bool) -> DimensionDiff:
    """构造「对象存在性」差异明细，两侧口径固定为 exists/<missing>。"""
    return DimensionDiff(
        dimension="existence",
        path=name,
        expected="exists" if expected_exists else MISSING_MARKER,
        actual="exists" if actual_exists else MISSING_MARKER,
    )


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


def collapse_ddl_whitespace(ddl: str) -> str:
    """折叠 SQL 词法单元之间的空白，保留字符串、标识符和注释原文。"""
    try:
        tokens = sqlglot.tokenize(ddl, read="mysql")
    except sqlglot.errors.TokenError:
        # 无法可靠识别字符串边界时保留原文，避免把内容变化误判为等价。
        return ddl

    protected = [
        (token.start, token.end + 1)
        for token in tokens
        if token.token_type in (TokenType.STRING, TokenType.IDENTIFIER, TokenType.COMMENT)
    ]
    if not protected:
        return " ".join(ddl.split())

    normalized: list[str] = []
    cursor = 0
    for start, end in protected:
        normalized.append(re.sub(r"\s+", " ", ddl[cursor:start]))
        normalized.append(ddl[start:end])
        cursor = end
    normalized.append(re.sub(r"\s+", " ", ddl[cursor:]))
    return "".join(normalized)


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
    visibility = " invisible" if not index.visible else ""
    return f"{uniqueness}{visibility}({parts})"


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
    database = f"{fk.ref_database}." if fk.ref_database else ""
    return f"{fk.columns}->{database}{fk.ref_table}.{fk.ref_columns} on_update={fk.on_update} on_delete={fk.on_delete}"


def render_check(check: CheckDef) -> str:
    return f"{check.expression} enforced={check.enforced}"


def by_name(items: list[Any]) -> dict[str, Any]:
    """按 name 建索引，twoway/threeway 维度比较共用。"""
    return {item.name: item for item in items}


def table_options(table: Any) -> tuple[Any, Any, Any, Any]:
    """表选项四元组，参与比较与渲染；顺序即 render_table_options 的展开顺序。"""
    return (table.engine, table.collation, table.comment, table.create_options)


# 表结构维度对照表：twoway/threeway 共用的唯一事实源。
# (维度名, 取条目列表, 渲染函数)；条目内部再按 name 索引比较。
# 新增对照维度只改本表，两个对照内核自动跟随（ADR-0011 同源原则）。
TABLE_DIMENSIONS: list[tuple[str, Callable[[Any], list[Any]], Callable[[Any], str]]] = [
    ("columns", lambda t: t.columns, render_column),
    ("indexes", lambda t: t.indexes, render_index),
    ("foreign_keys", lambda t: t.foreign_keys, render_foreign_key),
    ("check_constraints", lambda t: t.check_constraints, render_check),
]


# 两方/三方对照的公共别名聚合：_render_* 是两个内核文件的既有调用面，集中
# 在此定义，避免每文件重复同一组 as 导入（jscpd 克隆源）。
_render_check = render_check
_render_column = render_column
_render_foreign_key = render_foreign_key
_render_index = render_index
_render_table_options = render_table_options
