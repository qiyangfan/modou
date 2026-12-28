"""两态等价内核用例：结构五面与数据面（离线纯逻辑，不连库不拉容器）。"""

from __future__ import annotations

from dataclasses import replace

from modou.equivalence import SideState, TableRows, compare_states
from modou.snapshot.model import (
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

NOTE_STRUCTURE_ONLY = "结构等价、数据未验证"


def _meta() -> SnapshotMeta:
    return SnapshotMeta("8.4.6", "MySQL", "utf8mb4", "utf8mb4_0900_ai_ci", 0, "")


def _column(name: str, ctype: str = "int", ordinal: int = 1, **overrides: object) -> ColumnDef:
    fields = {
        "name": name,
        "ordinal": ordinal,
        "column_type": ctype,
        "nullable": False,
        "default": None,
        "extra": "",
        "collation": None,
        "comment": "",
        "generation_expression": "",
    }
    fields.update(overrides)
    return ColumnDef(**fields)  # type: ignore[arg-type]


def _pk() -> IndexDef:
    return IndexDef(
        name="PRIMARY",
        unique=True,
        parts=[IndexPart(seq=1, column="id", sub_part=None, direction="A", expression=None)],
    )


def _table(name: str = "orders", *, columns: list[ColumnDef] | None = None, **overrides: object) -> TableDef:
    fields = {
        "name": name,
        "engine": "InnoDB",
        "collation": "utf8mb4_0900_ai_ci",
        "comment": "",
        "create_options": "",
        "ddl": f"CREATE TABLE `{name}` (`id` int NOT NULL, PRIMARY KEY (`id`))",
        "columns": columns if columns is not None else [_column("id")],
        "indexes": [_pk()],
        "foreign_keys": [],
        "check_constraints": [],
        "sample": None,
    }
    fields.update(overrides)
    return TableDef(**fields)  # type: ignore[arg-type]


def _inventory(
    name: str = "shop", tables: dict[str, TableDef] | None = None, **table_overrides: object
) -> DatabaseInventory:
    return DatabaseInventory(
        name=name,
        charset="utf8mb4",
        collation="utf8mb4_0900_ai_ci",
        tables=tables if tables is not None else {"orders": _table(**table_overrides)},
    )


def _snapshot(*inventories: DatabaseInventory) -> Snapshot:
    return Snapshot(
        format_version=2,
        tool_version="t",
        captured_at="c",
        meta=_meta(),
        databases={inv.name: inv for inv in inventories},
    )


def _snapshot_side(snapshot: Snapshot, display: str = "left.json") -> SideState:
    return SideState.from_snapshot(snapshot, display=display)


def _live_side(
    inventories: list[DatabaseInventory],
    rows: dict[tuple[str, str], TableRows] | None = None,
    *,
    display: str = "mysql://u***@127.0.0.1:3306",
) -> SideState:
    def reader(db_name: str, table: TableDef) -> TableRows | None:
        if rows is None:
            return TableRows(columns=["id"], rows=[], anchor="primary_key", source="full")
        return rows.get((db_name, table.name))

    return SideState.from_live(
        meta=_meta(),
        databases={inv.name: inv for inv in inventories},
        display=display,
        reader=reader,
    )


# ── 2.1 结构面 ───────────────────────────────────────────────────────────


class TestStructureEquivalence:
    def test_identical_sides_exit_ok_and_data_not_examined(self) -> None:
        """同构两态：退出码 0；数据面未对照时必须显式标注「结构等价、数据未验证」。"""
        report = compare_states(
            _snapshot_side(_snapshot(_inventory())),
            _snapshot_side(_snapshot(_inventory()), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 0
        assert report.databases == {}
        assert report.data_coverage.status == "not_examined"
        assert report.data_coverage.note == NOTE_STRUCTURE_ONLY
        assert report.data_coverage.scope is None

    def test_table_ddl_text_does_not_count(self) -> None:
        """结构化字段全等时，表 DDL 文本差异不算差异（与三方 diff 同口径）。"""
        left = _inventory()
        right = _inventory(ddl="CREATE TABLE `orders` (\n  `id` int NOT NULL\n) /*!50100 */;")
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 0

    def test_view_definition_whitespace_normalized(self) -> None:
        """视图等对象按空白归一后的 DDL 比较；换行缩进不算差异。"""
        left = DatabaseInventory(
            name="shop",
            charset="utf8mb4",
            collation="utf8mb4_0900_ai_ci",
            views={"v": ObjectDef(name="v", ddl="CREATE VIEW v AS\n  SELECT id\n  FROM t")},
        )
        right = DatabaseInventory(
            name="shop",
            charset="utf8mb4",
            collation="utf8mb4_0900_ai_ci",
            views={"v": ObjectDef(name="v", ddl="CREATE VIEW v AS SELECT id FROM t")},
        )
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 0

    def test_column_type_change_located(self) -> None:
        """列定义变化：退出码 1，指认对象与维度，两侧取值在场。"""
        left = _inventory(columns=[_column("id"), _column("name", "varchar(40)", ordinal=2, nullable=True)])
        right = _inventory(columns=[_column("id"), _column("name", "varchar(64)", ordinal=2, nullable=True)])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 1
        conclusions = report.databases["shop"]
        assert conclusions[0].object_name == "orders"
        assert conclusions[0].category == "changed"
        assert "columns" in conclusions[0].dimensions
        detail = conclusions[0].details[0]
        assert detail.path == "name"
        assert "varchar(40)" in detail.expected
        assert "varchar(64)" in detail.actual

    def test_column_added_and_removed(self) -> None:
        left = _inventory(columns=[_column("id")])
        right = _inventory(columns=[_column("id"), _column("remark", "varchar(10)", ordinal=2, nullable=True)])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 1
        conclusion = report.databases["shop"][0]
        assert conclusion.category == "added"
        assert "columns" in conclusion.dimensions

    def test_index_change_located(self) -> None:
        right_table = _table(
            indexes=[
                _pk(),
                IndexDef(
                    name="idx_name",
                    unique=False,
                    parts=[IndexPart(seq=1, column="name", sub_part=None, direction="A", expression=None)],
                ),
            ]
        )
        report = compare_states(
            _snapshot_side(_snapshot(_inventory())),
            _snapshot_side(_snapshot(_inventory(tables={"orders": right_table})), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 1
        assert "indexes" in report.databases["shop"][0].dimensions

    def test_foreign_key_change_located(self) -> None:
        fk = ForeignKeyDef(
            name="fk_p", columns=["pid"], ref_table="p", ref_columns=["id"], on_update="NO ACTION", on_delete="CASCADE"
        )
        right_table = _table(foreign_keys=[fk])
        report = compare_states(
            _snapshot_side(_snapshot(_inventory())),
            _snapshot_side(_snapshot(_inventory(tables={"orders": right_table})), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 1
        assert "foreign_keys" in report.databases["shop"][0].dimensions

    def test_check_change_located(self) -> None:
        check = CheckDef(name="chk", expression="(`amount` >= 0)", enforced="YES")
        right_table = _table(check_constraints=[check])
        report = compare_states(
            _snapshot_side(_snapshot(_inventory())),
            _snapshot_side(_snapshot(_inventory(tables={"orders": right_table})), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 1
        assert "check_constraints" in report.databases["shop"][0].dimensions

    def test_table_options_change_located(self) -> None:
        report = compare_states(
            _snapshot_side(_snapshot(_inventory())),
            _snapshot_side(_snapshot(_inventory(comment="运单表")), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 1
        assert "options" in report.databases["shop"][0].dimensions

    def test_database_charset_change_located(self) -> None:
        right = replace(_inventory(), charset="latin1", collation="latin1_swedish_ci")
        report = compare_states(
            _snapshot_side(_snapshot(_inventory())),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 1
        conclusion = report.databases["shop"][0]
        assert conclusion.object_type == "database"
        assert "charset" in conclusion.dimensions

    def test_table_existence_difference(self) -> None:
        """单侧存在的表：退出码 1，按 added/removed 归类。"""
        left_inventory = _inventory()
        left_inventory.tables["legacy"] = _table("legacy")
        report = compare_states(
            _snapshot_side(_snapshot(left_inventory)),
            _snapshot_side(_snapshot(_inventory()), display="right.json"),
            with_data=False,
        )
        assert report is not None
        assert report.exit_code == 1
        removed = [c for c in report.databases["shop"] if c.object_name == "legacy"]
        assert removed and removed[0].category == "removed"

    def test_multi_database_grouped(self) -> None:
        """多库按库分组报告，一处差异即可退出码 1。"""
        report = compare_states(
            _snapshot_side(_snapshot(_inventory("shop"), _inventory("billing"))),
            _snapshot_side(_snapshot(_inventory("shop"), _inventory("billing", comment="账单")), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 1
        assert set(report.databases) == {"billing"}


# ── 2.2 数据面 ───────────────────────────────────────────────────────────


def _sample(
    table: TableDef, columns: list[str], rows: list[list[object]], *, method: str = "primary_key_asc"
) -> TableDef:
    table.sample = TableSample(
        columns=columns, rows=rows, sampled_rows=len(rows), estimated_rows=None, method=method, note=""
    )
    return table


class TestDataFace:
    def test_with_data_off_stays_not_examined(self) -> None:
        """缺省不开数据面；两侧有采样行也不对照。"""
        left = _inventory()
        right = _inventory()
        _sample(left.tables["orders"], ["id"], [[1]])
        _sample(right.tables["orders"], ["id"], [[2]])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 0
        assert report.data_coverage.status == "not_examined"
        assert report.data_coverage.note == NOTE_STRUCTURE_ONLY

    def test_equal_sampled_rows_exit_ok_scope_sample(self) -> None:
        left = _inventory()
        right = _inventory()
        _sample(left.tables["orders"], ["id"], [[1], [2]])
        _sample(right.tables["orders"], ["id"], [[1], [2]])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        assert report.exit_code == 0
        assert report.data_coverage.status == "compared"
        assert report.data_coverage.scope == "sample"
        assert report.data == {}

    def test_truncated_snapshot_sample_matches_same_live_primary_key_range(self) -> None:
        snapshot_inventory = _inventory()
        _sample(
            snapshot_inventory.tables["orders"],
            ["id"],
            [[1], [2]],
            method="primary_key_asc_row_limit_reached",
        )
        live = _live_side(
            [_inventory()],
            {("shop", "orders"): TableRows(columns=["id"], rows=[[1], [2], [3]], anchor="primary_key", source="full")},
        )

        report = compare_states(_snapshot_side(_snapshot(snapshot_inventory)), live, with_data=True)

        assert report.exit_code == 0
        assert report.data_coverage.scope == "sample"
        assert report.data == {}

    def test_truncated_snapshot_sample_still_reports_changes_inside_sample_range(self) -> None:
        snapshot_inventory = _inventory()
        _sample(
            snapshot_inventory.tables["orders"],
            ["id"],
            [[1], [2]],
            method="primary_key_asc_row_limit_reached",
        )
        live = _live_side(
            [_inventory()],
            {
                ("shop", "orders"): TableRows(
                    columns=["id"], rows=[[1], [99], [100]], anchor="primary_key", source="full"
                )
            },
        )

        report = compare_states(_snapshot_side(_snapshot(snapshot_inventory)), live, with_data=True)

        assert report.exit_code == 1
        finding = report.data["shop"][0]
        assert finding.added == 1 and finding.removed == 1
        assert finding.scope == "sample"

    def test_row_added_removed_changed_counts(self) -> None:
        """主键锚点：增删改分计数，任一差异即退出码 1。"""
        left = _inventory()
        right = _inventory()
        _sample(left.tables["orders"], ["id", "amount"], [[1, 10], [2, 20], [3, 30]])
        _sample(right.tables["orders"], ["id", "amount"], [[2, 20], [3, 31], [4, 40]])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        assert report.exit_code == 1
        finding = report.data["shop"][0]
        assert finding.added == 1 and finding.removed == 1 and finding.changed == 1
        assert finding.rows_left == 3 and finding.rows_right == 3
        assert finding.anchor == "primary_key"
        kinds = {d["kind"] for d in finding.details}
        assert kinds == {"added", "removed", "changed"}

    def test_structurally_equal_but_rows_differ_exits_diff(self) -> None:
        """结构全等、数据有差异 → 退出码 1（数据面是等价判定的一部分）。"""
        left = _inventory()
        right = _inventory()
        _sample(left.tables["orders"], ["id"], [[1]])
        _sample(right.tables["orders"], ["id"], [[1], [2]])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        assert report.exit_code == 1

    def test_no_primary_key_whole_row_anchor(self) -> None:
        """无主键表按全列多集对照并标注「无稳定锚点」。"""
        plain = [_column("code", "varchar(10)")]
        left_table = _table("logs", columns=plain, indexes=[])
        right_table = _table("logs", columns=[_column("code", "varchar(10)")], indexes=[])
        _sample(left_table, ["code"], [["a"], ["b"]])
        _sample(right_table, ["code"], [["a"], ["a"]])
        left = DatabaseInventory(
            name="shop", charset="utf8mb4", collation="utf8mb4_0900_ai_ci", tables={"logs": left_table}
        )
        right = DatabaseInventory(
            name="shop", charset="utf8mb4", collation="utf8mb4_0900_ai_ci", tables={"logs": right_table}
        )
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        assert report.exit_code == 1
        finding = report.data["shop"][0]
        assert finding.anchor == "whole_row"
        assert "无稳定锚点" in finding.note
        assert finding.changed == 0  # 无锚点无法配对，只有集合增减
        assert finding.added == 1 and finding.removed == 1

    def test_sampling_missing_explicitly_qualified(self) -> None:
        """一侧快照无采样行：数据面未取证，显式限定，不得输出无条件等价。"""
        left = _inventory()  # 无 sample
        right = _inventory()
        _sample(right.tables["orders"], ["id"], [[1]])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        assert report.exit_code == 0
        assert report.data_coverage.status == "not_examined"
        assert "数据未验证" in report.data_coverage.note
        assert "采样" in report.data_coverage.note

    def test_structure_diff_and_with_data_off_note(self) -> None:
        """结构面已有差异时，数据面未对照的限定语不必是「结构等价」。"""
        report = compare_states(
            _snapshot_side(_snapshot(_inventory())),
            _snapshot_side(_snapshot(_inventory(comment="x")), display="right.json"),
            with_data=False,
        )
        assert report.exit_code == 1
        assert report.data_coverage.status == "not_examined"
        assert report.data_coverage.note != NOTE_STRUCTURE_ONLY

    def test_live_full_scope_when_both_live(self) -> None:
        left = _live_side([_inventory()])
        right = _live_side([_inventory()], display="mysql://u***@host:3307")
        report = compare_states(left, right, with_data=True)
        assert report.exit_code == 0
        assert report.data_coverage.status == "compared"
        assert report.data_coverage.scope == "full"

    def test_details_capped_with_truncated_flag(self) -> None:
        """明细展示截断有标注；计数保持全量口径。"""
        left = _inventory()
        right = _inventory()
        _sample(left.tables["orders"], ["id"], [[n] for n in range(1, 26)])
        _sample(right.tables["orders"], ["id"], [[n] for n in range(1, 51)])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        finding = report.data["shop"][0]
        assert finding.added == 25
        assert len(finding.details) < finding.added
        assert finding.truncated is True

    def test_binary_primary_key_rows_comparable(self) -> None:
        """二进制列（json_safe_value 归一为 dict）进行键不得崩溃（VARBINARY 主键合法 schema）。"""
        binary_pk = IndexDef(
            name="PRIMARY",
            unique=True,
            parts=[IndexPart(seq=1, column="id", sub_part=None, direction="A", expression=None)],
        )
        columns = [_column("id", "varbinary(16)")]
        left_table = _table("sealed", columns=columns, indexes=[binary_pk])
        right_table = _table("sealed", columns=[_column("id", "varbinary(16)")], indexes=[binary_pk])
        _sample(left_table, ["id"], [[{"$binary": "aa"}], [{"$binary": "bb"}]])
        _sample(right_table, ["id"], [[{"$binary": "bb"}], [{"$binary": "cc"}]])
        left = DatabaseInventory(
            name="shop", charset="utf8mb4", collation="utf8mb4_0900_ai_ci", tables={"sealed": left_table}
        )
        right = DatabaseInventory(
            name="shop", charset="utf8mb4", collation="utf8mb4_0900_ai_ci", tables={"sealed": right_table}
        )
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        finding = report.data["shop"][0]
        assert finding.anchor == "primary_key"
        assert finding.removed == 1 and finding.added == 1 and finding.changed == 0
        assert finding.details[0]["key"].startswith("id=")

    def test_binary_column_without_primary_key_multiset(self) -> None:
        """无主键表含二进制列：多集对照同样不得因 dict 不可哈希崩溃。"""
        columns = [_column("payload", "varbinary(8)")]
        left_table = _table("blobs", columns=columns, indexes=[])
        right_table = _table("blobs", columns=[_column("payload", "varbinary(8)")], indexes=[])
        _sample(left_table, ["payload"], [[{"$binary": "00"}], [{"$binary": "01"}]])
        _sample(right_table, ["payload"], [[{"$binary": "01"}]])
        left = DatabaseInventory(
            name="shop", charset="utf8mb4", collation="utf8mb4_0900_ai_ci", tables={"blobs": left_table}
        )
        right = DatabaseInventory(
            name="shop", charset="utf8mb4", collation="utf8mb4_0900_ai_ci", tables={"blobs": right_table}
        )
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        finding = report.data["shop"][0]
        assert finding.added == 0 and finding.removed == 1 and finding.changed == 0

    def test_details_materialized_up_to_cap_only(self) -> None:
        """明细只物化展示上限条目（构造期截断），计数与截断标注保持全量口径。"""
        left = _inventory()
        right = _inventory()
        _sample(left.tables["orders"], ["id"], [[n] for n in range(1, 26)])
        _sample(right.tables["orders"], ["id"], [[n] for n in range(1, 51)])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        finding = report.data["shop"][0]
        assert finding.added == 25
        assert len(finding.details) == 20  # DETAIL_CAP
        assert finding.truncated is True
