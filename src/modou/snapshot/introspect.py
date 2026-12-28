"""只读采集 MySQL 版本、服务器变量和数据库对象定义，生成结构化快照。"""

from __future__ import annotations

import re
from datetime import UTC

import pymysql.connections
import pymysql.cursors

from modou.db import MysqlParams, quote_ident
from modou.snapshot.compat import unsupported_version_errors
from modou.snapshot.model import (
    FORMAT_VERSION,
    SAMPLE_METHOD_PRIMARY_KEY_ASC,
    SAMPLE_METHOD_ROW_LIMIT_REACHED,
    SAMPLE_METHOD_SKIPPED_NO_PRIMARY_KEY,
    CheckDef,
    ColumnDef,
    DatabaseInventory,
    ForeignKeyDef,
    IndexDef,
    IndexPart,
    ObjectDef,
    Snapshot,
    SnapshotMeta,
    TableDef,
    TableSample,
)
from modou.snapshot.sample import NoPrimaryKeyError, build_sample_sql, json_safe_value

# 影子库会改写 DEFINER，剥离该子句避免假差异。
_DEFINER_PATTERN = re.compile(r"DEFINER\s*=\s*`[^`]+`@`[^`]+`\s*", re.IGNORECASE)

# AUTO_INCREMENT 是运行时计数器，不属于表结构。
_AUTO_INCREMENT_OPTION_PATTERN = re.compile(r"\bauto_increment=\d+\s*", re.IGNORECASE)


def read_meta(conn: pymysql.connections.Connection) -> SnapshotMeta:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT VERSION(), @@version_comment, @@character_set_server, "
            "@@collation_server, @@lower_case_table_names, @@sql_mode"
        )
        row = cursor.fetchone()
    if row is None:
        raise RuntimeError("SELECT VERSION() returned no row")
    version, version_comment, charset, collation, lctn, sql_mode = row
    return SnapshotMeta(
        server_version=str(version),
        version_comment=str(version_comment),
        character_set_server=str(charset),
        collation_server=str(collation),
        lower_case_table_names=int(lctn),
        sql_mode=str(sql_mode),
    )


def strip_definer(ddl: str) -> str:
    """归一化对象 DDL：剥离 DEFINER 子句。"""
    return _DEFINER_PATTERN.sub("", ddl.strip())


def _strip_runtime_options(create_options: str) -> str:
    return _AUTO_INCREMENT_OPTION_PATTERN.sub("", create_options or "").strip()


def read_database_inventory(
    conn: pymysql.connections.Connection, db_name: str, *, sample_rows: int | None = None
) -> DatabaseInventory:
    """读取单库结构；权限错误直接抛出，避免静默漏采造成错误的 diff 结论。"""
    inventory = DatabaseInventory(name=db_name, charset="", collation="")
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT default_character_set_name, default_collation_name "
            "FROM information_schema.SCHEMATA WHERE schema_name = %s",
            (db_name,),
        )
        row = cursor.fetchone()
        if row is None:
            raise ValueError(f"database not found: {db_name}")
        inventory.charset, inventory.collation = str(row[0]), str(row[1])

        cursor.execute(
            "SELECT table_name, engine, table_collation, table_comment, create_options, table_rows "
            "FROM information_schema.TABLES WHERE table_schema = %s AND table_type = 'BASE TABLE'",
            (db_name,),
        )
        table_rows = cursor.fetchall()
        estimated_by_table: dict[str, int | None] = {}
        for table_name, engine, table_collation, table_comment, create_options, estimated_rows in table_rows:
            estimated_by_table[str(table_name)] = None if estimated_rows is None else int(estimated_rows)
            inventory.tables[str(table_name)] = TableDef(
                name=str(table_name),
                engine=str(engine or ""),
                collation=str(table_collation or ""),
                comment=str(table_comment or ""),
                create_options=_strip_runtime_options(str(create_options or "")),
                ddl=_read_table_ddl(cursor, db_name, str(table_name)),
            )

        for table_def in inventory.tables.values():
            table_def.columns = _read_columns(cursor, db_name, table_def.name)
            table_def.indexes = _read_indexes(cursor, db_name, table_def.name)
            table_def.foreign_keys = _read_foreign_keys(cursor, db_name, table_def.name)
            table_def.check_constraints = _read_check_constraints(cursor, db_name, table_def.name)

        if sample_rows is not None and sample_rows > 0:
            for table_def in inventory.tables.values():
                table_def.sample = _sample_table(
                    cursor, db_name, table_def, limit=sample_rows, estimated_rows=estimated_by_table.get(table_def.name)
                )

        _read_named_objects(
            cursor,
            db_name,
            inventory.views,
            "SELECT table_name FROM information_schema.VIEWS WHERE table_schema = %s ORDER BY table_name",
            "VIEW",
        )
        _read_routines(cursor, db_name, inventory)
        _read_named_objects(
            cursor,
            db_name,
            inventory.triggers,
            "SELECT trigger_name FROM information_schema.TRIGGERS WHERE trigger_schema = %s ORDER BY trigger_name",
            "TRIGGER",
        )
        _read_named_objects(
            cursor,
            db_name,
            inventory.events,
            "SELECT event_name FROM information_schema.EVENTS WHERE event_schema = %s ORDER BY event_name",
            "EVENT",
        )
    return inventory


def _read_named_objects(
    cursor: pymysql.cursors.Cursor,
    db_name: str,
    target: dict[str, ObjectDef],
    query: str,
    kind: str,
) -> None:
    """按名册查询逐个 SHOW CREATE，填充单一类型的对象字典（视图/触发器/事件共用）。"""
    cursor.execute(query, (db_name,))
    for (object_name,) in cursor.fetchall():
        target[str(object_name)] = ObjectDef(
            name=str(object_name), ddl=strip_definer(_show_create(cursor, kind, db_name, str(object_name)))
        )


def _read_routines(cursor: pymysql.cursors.Cursor, db_name: str, inventory: DatabaseInventory) -> None:
    """存储过程与函数同表存放，按 routine_type 分拣到两个字典。"""
    cursor.execute(
        "SELECT routine_name, routine_type FROM information_schema.ROUTINES "
        "WHERE routine_schema = %s AND routine_type IN ('PROCEDURE', 'FUNCTION') "
        "ORDER BY routine_type, routine_name",
        (db_name,),
    )
    for routine_name, routine_type in cursor.fetchall():
        is_procedure = str(routine_type) == "PROCEDURE"
        target = inventory.procedures if is_procedure else inventory.functions
        target[str(routine_name)] = ObjectDef(
            name=str(routine_name),
            ddl=strip_definer(
                _show_create(cursor, "PROCEDURE" if is_procedure else "FUNCTION", db_name, str(routine_name))
            ),
        )


def _sample_table(
    cursor: pymysql.cursors.Cursor,
    db_name: str,
    table: TableDef,
    *,
    limit: int,
    estimated_rows: int | None,
) -> TableSample:
    """对单表确定性采样；无主键表记录跳过原因，不使采集失败。"""
    estimated = estimated_rows
    try:
        # 多取一行用于判断结果是否被截断
        sql = build_sample_sql(db_name, table, limit=limit + 1)
    except NoPrimaryKeyError as exc:
        return TableSample(
            columns=[],
            rows=[],
            sampled_rows=0,
            estimated_rows=estimated,
            method=SAMPLE_METHOD_SKIPPED_NO_PRIMARY_KEY,
            note=str(exc),
        )
    cursor.execute(sql)
    names = [str(desc[0]) for desc in cursor.description] if cursor.description else []
    # 超出 limit 说明结果被截断
    rows = [[json_safe_value(value) for value in row] for row in cursor.fetchall()]
    reached = len(rows) > limit
    rows = rows[:limit]
    method = SAMPLE_METHOD_ROW_LIMIT_REACHED if reached else SAMPLE_METHOD_PRIMARY_KEY_ASC
    return TableSample(
        columns=names,
        rows=rows,
        sampled_rows=len(rows),
        estimated_rows=estimated,
        method=method,
        note="",
    )


def capture_snapshot(params: MysqlParams, database_names: list[str], *, sample_rows: int | None = None) -> Snapshot:
    """只读采集指定数据库；MySQL 版本须为 8.0 或更高。可选采集行样本供优化实证使用。"""
    conn = params.connect()
    try:
        meta = read_meta(conn)
        version_errors = unsupported_version_errors(meta)
        if version_errors:
            raise ValueError("; ".join(version_errors))
        snapshot = Snapshot(
            format_version=FORMAT_VERSION,
            tool_version=_tool_version(),
            captured_at=_utc_now(),
            meta=meta,
        )
        for db_name in database_names:
            snapshot.databases[db_name] = read_database_inventory(conn, db_name, sample_rows=sample_rows)
        return snapshot
    finally:
        conn.close()


def _read_table_ddl(cursor: pymysql.cursors.Cursor, db_name: str, table_name: str) -> str:
    cursor.execute(f"SHOW CREATE TABLE {quote_ident(db_name)}.{quote_ident(table_name)}")
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError(f"SHOW CREATE TABLE returned no row for {db_name}.{table_name}")
    return str(row[1])


def _read_columns(cursor: pymysql.cursors.Cursor, db_name: str, table_name: str) -> list[ColumnDef]:
    cursor.execute(
        "SELECT column_name, ordinal_position, column_type, is_nullable, column_default, "
        "extra, collation_name, column_comment, generation_expression "
        "FROM information_schema.COLUMNS WHERE table_schema = %s AND table_name = %s "
        "ORDER BY ordinal_position",
        (db_name, table_name),
    )
    return [
        ColumnDef(
            name=str(name),
            ordinal=int(ordinal),
            column_type=str(column_type),
            nullable=is_nullable == "YES",
            default=None if default is None else str(default),
            extra=str(extra or ""),
            collation=None if collation is None else str(collation),
            comment=str(comment or ""),
            generation_expression=str(generation or ""),
        )
        for name, ordinal, column_type, is_nullable, default, extra, collation, comment, generation in cursor.fetchall()
    ]


def _read_indexes(cursor: pymysql.cursors.Cursor, db_name: str, table_name: str) -> list[IndexDef]:
    cursor.execute(
        "SELECT index_name, non_unique, seq_in_index, column_name, collation, sub_part, expression, is_visible "
        "FROM information_schema.STATISTICS WHERE table_schema = %s AND table_name = %s "
        "ORDER BY index_name, seq_in_index",
        (db_name, table_name),
    )
    indexes: dict[str, IndexDef] = {}
    for index_name, non_unique, seq, column, direction, sub_part, expression, is_visible in cursor.fetchall():
        index = indexes.setdefault(
            str(index_name),
            IndexDef(name=str(index_name), unique=non_unique == 0, visible=str(is_visible).upper() != "NO"),
        )
        index.parts.append(
            IndexPart(
                seq=int(seq),
                column=str(column),
                sub_part=None if sub_part is None else int(sub_part),
                direction=str(direction or ""),
                expression=None if expression is None else str(expression),
            )
        )
    return [indexes[name] for name in sorted(indexes)]


def _read_foreign_keys(cursor: pymysql.cursors.Cursor, db_name: str, table_name: str) -> list[ForeignKeyDef]:
    cursor.execute(
        "SELECT rc.constraint_name, rc.update_rule, rc.delete_rule, "
        "kcu.column_name, kcu.referenced_table_schema, kcu.referenced_table_name, "
        "kcu.referenced_column_name, kcu.ordinal_position "
        "FROM information_schema.referential_constraints rc "
        "JOIN information_schema.key_column_usage kcu "
        "ON rc.constraint_name = kcu.constraint_name AND rc.constraint_schema = kcu.constraint_schema "
        "AND kcu.table_name = rc.table_name "
        # 唯一索引名仅表内唯一，关联必须带 table_name，否则会把其他表的列拼进本表外键
        "AND kcu.referenced_table_name IS NOT NULL "
        "WHERE rc.constraint_schema = %s AND rc.table_name = %s "
        "ORDER BY rc.constraint_name, kcu.ordinal_position",
        (db_name, table_name),
    )
    foreign_keys: dict[str, ForeignKeyDef] = {}
    for (
        constraint_name,
        update_rule,
        delete_rule,
        column,
        ref_schema,
        ref_table,
        ref_column,
        _ordinal,
    ) in cursor.fetchall():
        fk = foreign_keys.setdefault(
            str(constraint_name),
            ForeignKeyDef(
                name=str(constraint_name),
                columns=[],
                ref_table=str(ref_table),
                ref_columns=[],
                on_update=str(update_rule),
                on_delete=str(delete_rule),
                ref_database=None if str(ref_schema) == db_name else str(ref_schema),
            ),
        )
        fk.columns.append(str(column))
        fk.ref_columns.append(str(ref_column))
    return [foreign_keys[name] for name in sorted(foreign_keys)]


def _read_check_constraints(cursor: pymysql.cursors.Cursor, db_name: str, table_name: str) -> list[CheckDef]:
    # enforced 取自 TABLE_CONSTRAINTS：8.4 的 CHECK_CONSTRAINTS 没有该列
    cursor.execute(
        "SELECT cc.constraint_name, cc.check_clause, tc.enforced "
        "FROM information_schema.table_constraints tc "
        "JOIN information_schema.check_constraints cc "
        "ON tc.constraint_name = cc.constraint_name AND tc.constraint_schema = cc.constraint_schema "
        "WHERE tc.constraint_schema = %s AND tc.table_name = %s AND tc.constraint_type = 'CHECK' "
        "ORDER BY cc.constraint_name",
        (db_name, table_name),
    )
    return [
        CheckDef(name=str(name), expression=str(clause), enforced=str(enforced))
        for name, clause, enforced in cursor.fetchall()
    ]


# SHOW CREATE 各对象的第 2 列含义不同，必须按列名取值。
_DDL_COLUMN_BY_KIND: dict[str, str] = {
    "TABLE": "Create Table",
    "VIEW": "Create View",
    "TRIGGER": "SQL Original Statement",
    "PROCEDURE": "Create Procedure",
    "FUNCTION": "Create Function",
    "EVENT": "Create Event",
}


def _show_create(cursor: pymysql.cursors.Cursor, kind: str, db_name: str, object_name: str) -> str:
    column = _DDL_COLUMN_BY_KIND[kind]
    dict_cursor = cursor.connection.cursor(pymysql.cursors.DictCursor)
    try:
        dict_cursor.execute(f"SHOW CREATE {kind} {quote_ident(db_name)}.{quote_ident(object_name)}")
        row = dict_cursor.fetchone()
    finally:
        dict_cursor.close()
    if row is None or column not in row:
        raise ValueError(f"SHOW CREATE {kind} returned no {column!r} for {db_name}.{object_name}")
    return str(row[column])


def _tool_version() -> str:
    from modou import __version__

    return __version__


def _utc_now() -> str:
    from datetime import datetime

    return datetime.now(UTC).isoformat(timespec="seconds")
