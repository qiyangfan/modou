"""索引可见性与跨库外键目标的只读采集。"""

from __future__ import annotations

from modou.snapshot.introspect import _read_foreign_keys, _read_indexes


class _Cursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.query = ""

    def execute(self, query: str, _params: tuple[str, str]) -> None:
        self.query = query

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


def test_read_indexes_captures_visibility() -> None:
    cursor = _Cursor([("idx_hidden", 1, 1, "status", "A", None, None, "NO")])

    indexes = _read_indexes(cursor, "shop", "orders")

    assert "is_visible" in cursor.query.lower()
    assert len(indexes) == 1
    assert indexes[0].visible is False


def test_read_foreign_keys_captures_cross_database_target() -> None:
    cursor = _Cursor([("fk_remote", "NO ACTION", "CASCADE", "parent_id", "archive", "parent", "id", 1)])

    foreign_keys = _read_foreign_keys(cursor, "shop", "orders")

    assert "referenced_table_schema" in cursor.query.lower()
    assert len(foreign_keys) == 1
    assert foreign_keys[0].ref_database == "archive"


def test_read_foreign_keys_normalizes_local_database_target() -> None:
    cursor = _Cursor([("fk_local", "NO ACTION", "NO ACTION", "parent_id", "shop", "parent", "id", 1)])

    foreign_keys = _read_foreign_keys(cursor, "shop", "orders")

    assert foreign_keys[0].ref_database is None
