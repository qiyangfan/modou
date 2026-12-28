"""两方对照内核直接用例：新增/缺失/定义变更/表选项/库级漂移。

two_way_diff 是 verify/equivalence/merge compare/patrol drift 四车道共用的对照内核
（ADR-0011），此前无直接测试；本文件是 diff 包演进的安全网。
"""

from dataclasses import replace

from modou.diff.render import MISSING_MARKER
from modou.diff.twoway import CATEGORY_ADDED, CATEGORY_CHANGED, CATEGORY_REMOVED, two_way_diff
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


def column(
    name: str, column_type: str = "int", ordinal: int = 1, nullable: bool = True, default: str | None = None
) -> ColumnDef:
    return ColumnDef(
        name=name,
        ordinal=ordinal,
        column_type=column_type,
        nullable=nullable,
        default=default,
        extra="",
        collation=None,
        comment="",
        generation_expression="",
    )


def index(name: str, columns: list[str], unique: bool = False) -> IndexDef:
    return IndexDef(
        name=name,
        unique=unique,
        parts=[
            IndexPart(seq=i + 1, column=c, sub_part=None, direction="A", expression=None) for i, c in enumerate(columns)
        ],
    )


def table(
    name: str,
    *,
    columns: list[ColumnDef],
    indexes: list[IndexDef] | None = None,
    foreign_keys: list[ForeignKeyDef] | None = None,
    checks: list[CheckDef] | None = None,
    comment: str = "",
) -> TableDef:
    return TableDef(
        name=name,
        engine="InnoDB",
        collation="utf8mb4_0900_ai_ci",
        comment=comment,
        create_options="",
        ddl=f"CREATE TABLE `{name}` (...)",
        columns=columns,
        indexes=indexes or [],
        foreign_keys=foreign_keys or [],
        check_constraints=checks or [],
    )


def db(
    name: str = "appdb", *, tables: dict | None = None, views: dict | None = None, procedures: dict | None = None
) -> DatabaseInventory:
    return DatabaseInventory(
        name=name,
        charset="utf8mb4",
        collation="utf8mb4_0900_ai_ci",
        tables=tables or {},
        views=views or {},
        procedures=procedures or {},
    )


def by_category(conclusions, category: str):
    return [c for c in conclusions if c.category == category]


# ── 一致 ────────────────────────────────────────────────────────────────


def test_identical_inventories_yield_nothing() -> None:
    d = db(tables={"t1": table("t1", columns=[column("id")], indexes=[index("idx_a", ["a"])])})
    assert two_way_diff(d, d) == []


def test_both_none_yield_nothing() -> None:
    assert two_way_diff(None, None) == []


def test_empty_database_creation_and_deletion_are_reported() -> None:
    assert [(item.object_type, item.category, item.dimensions) for item in two_way_diff(None, db())] == [
        ("database", CATEGORY_ADDED, ["existence"])
    ]
    assert [(item.object_type, item.category, item.dimensions) for item in two_way_diff(db(), None)] == [
        ("database", CATEGORY_REMOVED, ["existence"])
    ]


# ── 存在性：表级 ─────────────────────────────────────────────────────────


def test_table_added() -> None:
    baseline = db(tables={"t1": table("t1", columns=[column("id")])})
    current = db(tables={"t1": table("t1", columns=[column("id")]), "t2": table("t2", columns=[column("id")])})
    conclusions = two_way_diff(baseline, current)
    assert [(c.object_name, c.category, c.dimensions) for c in conclusions] == [("t2", CATEGORY_ADDED, ["existence"])]
    detail = conclusions[0].details[0]
    assert detail.expected == MISSING_MARKER
    assert detail.actual == "exists"


def test_table_removed() -> None:
    baseline = db(tables={"t1": table("t1", columns=[column("id")]), "old": table("old", columns=[column("id")])})
    current = db(tables={"t1": table("t1", columns=[column("id")])})
    conclusions = two_way_diff(baseline, current)
    assert [(c.object_name, c.category, c.dimensions) for c in conclusions] == [
        ("old", CATEGORY_REMOVED, ["existence"])
    ]
    detail = conclusions[0].details[0]
    assert detail.expected == "exists"
    assert detail.actual == MISSING_MARKER


# ── 存在性：非表对象 ─────────────────────────────────────────────────────


def test_view_added_and_removed() -> None:
    baseline = db(views={"v": ObjectDef(name="v", ddl="CREATE VIEW v AS SELECT 1")})
    current = db(
        views={
            "v": ObjectDef(name="v", ddl="CREATE VIEW v AS SELECT 1"),
            "w": ObjectDef(name="w", ddl="CREATE VIEW w AS SELECT 1"),
        }
    )
    added = two_way_diff(baseline, current)
    assert [(c.object_type, c.object_name, c.category) for c in added] == [("view", "w", CATEGORY_ADDED)]
    removed = two_way_diff(baseline, db())
    assert [(c.object_type, c.object_name, c.category) for c in removed] == [("view", "v", CATEGORY_REMOVED)]


# ── 表维度：列/索引/外键/检查约束 ─────────────────────────────────────────


def test_column_type_changed() -> None:
    baseline = db(tables={"t1": table("t1", columns=[column("id"), column("tier", "varchar(10)", ordinal=2)])})
    current = db(tables={"t1": table("t1", columns=[column("id"), column("tier", "varchar(50)", ordinal=2)])})
    conclusions = two_way_diff(baseline, current)
    assert [(c.object_name, c.category, c.dimensions) for c in conclusions] == [("t1", CATEGORY_CHANGED, ["columns"])]
    detail = conclusions[0].details[0]
    assert detail.path == "tier"
    assert "varchar(10)" in detail.expected
    assert "varchar(50)" in detail.actual


def test_column_added_and_removed() -> None:
    baseline = db(tables={"t1": table("t1", columns=[column("id"), column("gone", ordinal=2)])})
    current = db(tables={"t1": table("t1", columns=[column("id"), column("new", "bigint", ordinal=2)])})
    conclusions = two_way_diff(baseline, current)
    assert [(c.category, c.dimensions) for c in conclusions] == [
        (CATEGORY_REMOVED, ["columns"]),
        (CATEGORY_ADDED, ["columns"]),
    ]
    removed = conclusions[0]
    assert {d.path: (d.expected != MISSING_MARKER, d.actual == MISSING_MARKER) for d in removed.details} == {
        "gone": (True, True)
    }
    added = conclusions[1]
    assert {d.path: (d.expected == MISSING_MARKER, d.actual != MISSING_MARKER) for d in added.details} == {
        "new": (True, True)
    }


def test_index_added_removed_and_changed() -> None:
    baseline = db(
        tables={
            "t1": table(
                "t1",
                columns=[column("a"), column("b", ordinal=2)],
                indexes=[index("idx_keep", ["a"]), index("idx_ab", ["a", "b"])],
            )
        }
    )
    current = db(
        tables={
            "t1": table(
                "t1",
                columns=[column("a"), column("b", ordinal=2)],
                indexes=[index("idx_keep", ["a"]), index("idx_ba", ["b", "a"]), index("idx_extra", ["b"])],
            )
        }
    )
    conclusions = two_way_diff(baseline, current)
    # twoway 按名比较：idx_ab 消失、idx_ba/idx_extra 出现，均归存在性增删，无同名词义变更
    removed = [c for c in conclusions if c.category == CATEGORY_REMOVED]
    changed = [c for c in conclusions if c.category == CATEGORY_CHANGED]
    added = [c for c in conclusions if c.category == CATEGORY_ADDED]
    assert len(removed) == len(added) == 1 and changed == []
    assert all(c.dimensions == ["indexes"] for c in conclusions)
    assert {d.path for d in removed[0].details} == {"idx_ab"}
    assert {d.path for d in added[0].details} == {"idx_ba", "idx_extra"}


def test_foreign_key_changed() -> None:
    fk_base = ForeignKeyDef(
        name="fk_o",
        columns=["uid"],
        ref_table="t_users",
        ref_columns=["id"],
        on_update="NO ACTION",
        on_delete="CASCADE",
    )
    fk_cur = replace(fk_base, on_delete="SET NULL")
    baseline = db(tables={"t_o": table("t_o", columns=[column("uid")], foreign_keys=[fk_base])})
    current = db(tables={"t_o": table("t_o", columns=[column("uid")], foreign_keys=[fk_cur])})
    conclusions = two_way_diff(baseline, current)
    assert [(c.object_name, c.category, c.dimensions) for c in conclusions] == [
        ("t_o", CATEGORY_CHANGED, ["foreign_keys"])
    ]
    assert "CASCADE" in conclusions[0].details[0].expected
    assert "SET NULL" in conclusions[0].details[0].actual


def test_cross_database_foreign_key_change_is_rendered() -> None:
    local = ForeignKeyDef("fk_o", ["uid"], "t_users", ["id"], "NO ACTION", "CASCADE")
    remote = replace(local, ref_database="archive")
    baseline = db(tables={"t_o": table("t_o", columns=[column("uid")], foreign_keys=[local])})
    current = db(tables={"t_o": table("t_o", columns=[column("uid")], foreign_keys=[remote])})

    conclusions = two_way_diff(baseline, current)

    assert conclusions[0].dimensions == ["foreign_keys"]
    assert "archive.t_users" in conclusions[0].details[0].actual


def test_check_constraint_changed() -> None:
    check_base = CheckDef(name="ck", expression="amount > 0", enforced="YES")
    check_cur = CheckDef(name="ck", expression="amount >= 0", enforced="YES")
    baseline = db(tables={"t1": table("t1", columns=[column("amount", "decimal(10,2)")], checks=[check_base])})
    current = db(tables={"t1": table("t1", columns=[column("amount", "decimal(10,2)")], checks=[check_cur])})
    conclusions = two_way_diff(baseline, current)
    assert [(c.object_name, c.category, c.dimensions) for c in conclusions] == [
        ("t1", CATEGORY_CHANGED, ["check_constraints"])
    ]


# ── 表选项 ──────────────────────────────────────────────────────────────


def test_table_comment_changed_reports_options_dimension() -> None:
    baseline = db(tables={"t1": table("t1", columns=[column("id")])})
    current = db(tables={"t1": table("t1", columns=[column("id")], comment="订单表")})
    conclusions = two_way_diff(baseline, current)
    assert [(c.object_name, c.category, c.dimensions) for c in conclusions] == [("t1", CATEGORY_CHANGED, ["options"])]
    assert conclusions[0].details[0].path == "table_options"
    assert "订单表" in conclusions[0].details[0].actual


def test_invisible_index_change_is_rendered() -> None:
    visible = index("idx_user", ["uid"])
    hidden = replace(visible, visible=False)
    baseline = db(tables={"t1": table("t1", columns=[column("uid")], indexes=[visible])})
    current = db(tables={"t1": table("t1", columns=[column("uid")], indexes=[hidden])})

    conclusions = two_way_diff(baseline, current)

    assert conclusions[0].dimensions == ["indexes"]
    assert "invisible" not in conclusions[0].details[0].expected
    assert "invisible" in conclusions[0].details[0].actual


# ── 结论顺序与聚合 ────────────────────────────────────────────────────────


def test_table_conclusion_order_is_removed_added_changed() -> None:
    """同表多类结论按 缺失→新增→定义变更 排序（twoway.py _diff_table 固定输出顺序）。"""
    baseline = db(
        tables={
            "t1": table(
                "t1",
                columns=[column("id"), column("gone", ordinal=2)],
                indexes=[index("idx_old", ["id"])],
            )
        }
    )
    current = db(
        tables={
            "t1": table(
                "t1",
                columns=[column("id"), column("new", ordinal=2)],
                indexes=[index("idx_old", ["id"]), index("idx_new", ["id"])],
            )
        }
    )
    conclusions = two_way_diff(baseline, current)
    assert [(c.object_name, c.category, c.dimensions) for c in conclusions] == [
        ("t1", CATEGORY_REMOVED, ["columns"]),
        ("t1", CATEGORY_ADDED, ["columns", "indexes"]),
    ]


def test_unchanged_dimensions_do_not_leak_into_dimensions_list() -> None:
    """只有列变时 dimensions 只含 columns，不带未变维度。"""
    baseline = db(tables={"t1": table("t1", columns=[column("id")], indexes=[index("idx_a", ["a"])])})
    current = db(tables={"t1": table("t1", columns=[column("id", "bigint")], indexes=[index("idx_a", ["a"])])})
    conclusions = two_way_diff(baseline, current)
    assert conclusions[0].dimensions == ["columns"]


# ── 定义归一：视图/过程/函数/触发器/事件 ───────────────────────────────────


def test_view_whitespace_only_change_is_not_drift() -> None:
    baseline = db(views={"v": ObjectDef(name="v", ddl="CREATE VIEW v AS\nSELECT\n    id\nFROM t")})
    current = db(views={"v": ObjectDef(name="v", ddl="CREATE VIEW v AS SELECT id FROM t")})
    assert two_way_diff(baseline, current) == []


def test_view_definition_changed() -> None:
    baseline = db(views={"v": ObjectDef(name="v", ddl="CREATE VIEW v AS SELECT 1")})
    current = db(views={"v": ObjectDef(name="v", ddl="CREATE VIEW v AS SELECT 2")})
    conclusions = two_way_diff(baseline, current)
    assert [(c.object_type, c.object_name, c.category, c.dimensions) for c in conclusions] == [
        ("view", "v", CATEGORY_CHANGED, ["definition"])
    ]


def test_view_string_literal_whitespace_change_is_drift() -> None:
    baseline = db(views={"v": ObjectDef(name="v", ddl="CREATE VIEW v AS SELECT 'a  b' AS value")})
    current = db(views={"v": ObjectDef(name="v", ddl="CREATE VIEW v AS SELECT 'a b' AS value")})

    conclusions = two_way_diff(baseline, current)

    assert [(c.object_type, c.object_name, c.category, c.dimensions) for c in conclusions] == [
        ("view", "v", CATEGORY_CHANGED, ["definition"])
    ]
    assert "'a  b'" in conclusions[0].details[0].expected
    assert "'a b'" in conclusions[0].details[0].actual


def test_procedure_definition_changed() -> None:
    baseline = db(procedures={"p": ObjectDef(name="p", ddl="CREATE PROCEDURE p() BEGIN SELECT 1; END")})
    current = db(procedures={"p": ObjectDef(name="p", ddl="CREATE PROCEDURE p() BEGIN SELECT 2; END")})
    conclusions = two_way_diff(baseline, current)
    assert [(c.object_type, c.category, c.dimensions) for c in conclusions] == [
        ("procedure", CATEGORY_CHANGED, ["definition"])
    ]


# ── 库级字符集/排序规则 ──────────────────────────────────────────────────


def test_database_charset_drift() -> None:
    baseline = db()
    current = DatabaseInventory(name="appdb", charset="latin1", collation="latin1_swedish_ci")
    conclusions = two_way_diff(baseline, current)
    assert [(c.object_type, c.object_name, c.category, c.dimensions) for c in conclusions] == [
        ("database", "appdb", CATEGORY_CHANGED, ["charset", "collation"])
    ]
    assert [d.dimension for d in conclusions[0].details] == ["charset", "collation"]


def test_database_charset_same_yields_nothing() -> None:
    assert two_way_diff(db(), db()) == []


# ── 整库缺失 ────────────────────────────────────────────────────────────


def test_baseline_none_everything_is_added() -> None:
    current = db(
        tables={"t1": table("t1", columns=[column("id")])},
        views={"v": ObjectDef(name="v", ddl="CREATE VIEW v AS SELECT 1")},
    )
    conclusions = two_way_diff(None, current)
    assert all(c.category == CATEGORY_ADDED for c in conclusions)
    assert {(c.object_type, c.object_name) for c in conclusions} == {("table", "t1"), ("view", "v")}


def test_current_none_everything_is_removed() -> None:
    baseline = db(tables={"t1": table("t1", columns=[column("id")])})
    conclusions = two_way_diff(baseline, None)
    assert all(c.category == CATEGORY_REMOVED for c in conclusions)
    assert [(c.object_type, c.object_name) for c in conclusions] == [("table", "t1")]
