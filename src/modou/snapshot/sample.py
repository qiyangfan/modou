"""按主键顺序确定性采样，并转换快照中保存和还原的行值。"""

from __future__ import annotations

import datetime
from decimal import Decimal

from modou.db import quote_ident
from modou.snapshot.model import IndexPart, TableDef

BINARY_TAG = "$binary"

# TEXT/BLOB 索引必须带前缀长度；64 是选择性与长度的折中
TEXT_PREFIX_LENGTH = 64
_TEXT_TYPE_PREFIXES = ("text", "blob", "tinytext", "tinyblob", "mediumtext", "mediumblob", "longtext", "longblob")


class NoPrimaryKeyError(Exception):
    """表无可用主键（或主键全为表达式部分），无法做确定性顺序采样。"""


def json_safe_value(value: object) -> object:
    """将 pymysql 返回值转为 JSON 可序列化类型，保留时间精度。"""
    if value is None or isinstance(value, (int, float, str, bool)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return {BINARY_TAG: value.hex()}
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, datetime.time):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        # MySQL TIME 可为负、可带小数秒，pymysql 以 timedelta 返回
        total_microseconds = ((value.days * 86400 + value.seconds) * 1_000_000) + value.microseconds
        sign = "-" if total_microseconds < 0 else ""
        absolute_microseconds = abs(total_microseconds)
        total_seconds, microseconds = divmod(absolute_microseconds, 1_000_000)
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        base = f"{sign}{hours:02d}:{minutes:02d}:{seconds:02d}"
        return f"{base}.{microseconds:06d}" if microseconds else base
    if isinstance(value, (set, frozenset)):
        return ",".join(sorted(str(item) for item in value))
    return str(value)


def restore_value(json_value: object, column_type: str) -> object:
    """把快照中的 JSON 值转回可绑定参数，并还原二进制标记。"""
    if isinstance(json_value, dict) and BINARY_TAG in json_value:
        return bytes.fromhex(str(json_value[BINARY_TAG]))
    return json_value


def has_usable_primary_key(table: TableDef) -> bool:
    primary = next((idx for idx in table.indexes if idx.name == "PRIMARY"), None)
    if primary is None:
        return False
    return bool(_orderable_key_parts(primary.parts))


def _orderable_key_parts(parts: list[IndexPart]) -> list[str]:
    """主键中可排序的普通列（排除函数/表达式部分）。"""
    return [part.column for part in parts if part.column]


def build_sample_sql(database: str, table: TableDef, *, limit: int) -> str:
    """构造按主键排序并限制行数的采样 SQL；排除不能显式插入的生成列。"""
    if not table.columns:
        raise NoPrimaryKeyError(f"table {database}.{table.name} has no column metadata")
    primary = next((idx for idx in table.indexes if idx.name == "PRIMARY"), None)
    key_parts = _orderable_key_parts(primary.parts) if primary else []
    if not key_parts:
        raise NoPrimaryKeyError(f"table {database}.{table.name} has no usable primary key")

    return _stable_scan_sql(database, table, key_parts, f" LIMIT {int(limit)}")


def build_full_scan_sql(database: str, table: TableDef) -> str:
    """构造全表稳定序读取 SQL（两态等价数据面，覆盖全表不截断）。

    有主键按主键序，无主键按全列序（配合多集对照）；排除生成列，与采样列口径一致。
    """
    if not table.columns:
        raise NoPrimaryKeyError(f"table {database}.{table.name} has no column metadata")
    primary = next((idx for idx in table.indexes if idx.name == "PRIMARY"), None)
    key_parts = _orderable_key_parts(primary.parts) if primary else []
    if key_parts:
        return _stable_scan_sql(database, table, key_parts, "")
    all_columns = [col.name for col in table.columns if not col.generation_expression]
    if not all_columns:
        raise NoPrimaryKeyError(f"table {database}.{table.name} has only generated columns")
    return _stable_scan_sql(database, table, all_columns, "")


def _stable_scan_sql(database: str, table: TableDef, order_by: list[str], suffix: str) -> str:
    """稳定序读取 SQL 的单一拼装点；库名/表名/列名经 quote_ident 反引号转义。"""
    sample_columns = [col for col in table.columns if not col.generation_expression]
    columns = ", ".join(quote_ident(col.name) for col in sample_columns)
    order = ", ".join(quote_ident(part) + " ASC" for part in order_by)
    db = quote_ident(database)
    tbl = quote_ident(table.name)
    return f"SELECT {columns} FROM {db}.{tbl} ORDER BY {order}{suffix}"  # noqa: S608


def build_index_prefix(column_type: str) -> str:
    """TEXT/BLOB 列的索引需要前缀长度，其余整列索引。"""
    lowered = column_type.lower()
    if lowered.startswith(_TEXT_TYPE_PREFIXES):
        return str(TEXT_PREFIX_LENGTH)
    return ""
