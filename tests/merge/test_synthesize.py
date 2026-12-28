"""净效果合成用例：新表 CREATE、删表 DROP、五面 ALTER 锚定、建拆归零、DML 保留与过滤、字节稳定。"""

from __future__ import annotations

from dataclasses import replace

from modou.merge.synthesize import synthesize
from modou.snapshot.model import (
    CheckDef,
    DatabaseInventory,
    ForeignKeyDef,
    IndexDef,
    IndexPart,
    ObjectDef,
    TableDef,
)
from tests.equivalence.test_kernel import _column, _pk, _table

# ── 素材构造 ─────────────────────────────────────────────────────────────


def _inv(tables: dict[str, TableDef] | None = None, **overrides: object) -> DatabaseInventory:
    fields = {
        "name": "shop",
        "charset": "utf8mb4",
        "collation": "utf8mb4_0900_ai_ci",
        "tables": tables if tables is not None else {},
    }
    fields.update(overrides)
    return DatabaseInventory(**fields)  # type: ignore[arg-type]


def _idx(name: str, *columns: str, unique: bool = False) -> IndexDef:
    return IndexDef(
        name=name,
        unique=unique,
        parts=[
            IndexPart(seq=i + 1, column=c, sub_part=None, direction="A", expression=None) for i, c in enumerate(columns)
        ],
    )


# ── 4.1 新表 / 删表 / 五面 ALTER ─────────────────────────────────────────


class TestNewAndDroppedTables:
    def test_new_table_creates_from_terminal_ddl_without_auto_increment(self) -> None:
        """新表取终态 SHOW CREATE 原文，剥离 AUTO_INCREMENT 计数器。"""
        ddl = (
            "CREATE TABLE `orders` (\n  `id` bigint NOT NULL AUTO_INCREMENT,\n  `name` varchar(64) NOT NULL,\n"
            "  PRIMARY KEY (`id`)\n) ENGINE=InnoDB AUTO_INCREMENT=42 DEFAULT CHARSET=utf8mb4 COMMENT='运单表'"
        )
        target = _inv(tables={"orders": _table("orders", ddl=ddl)})
        result = synthesize({}, {"shop": target}, [])
        assert len(result.ddl_statements) == 2
        assert result.ddl_statements[0] == "CREATE DATABASE `shop` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;"
        create = result.ddl_statements[1]
        assert "AUTO_INCREMENT=42" not in create
        assert create.startswith("CREATE TABLE `shop`.`orders`")
        assert create.rstrip().endswith(";")

    def test_dropped_table_emits_drop(self) -> None:
        previous = _inv(tables={"legacy": _table("legacy")})
        result = synthesize({"shop": previous}, {"shop": _inv()}, [])
        assert result.ddl_statements == ["DROP TABLE `shop`.`legacy`;"]
        assert result.tables_dropped == 1

    def test_created_then_dropped_table_has_zero_net_effect(self) -> None:
        """链上建了又拆的对象：两态均不存在 → 不进产物。"""
        inventories = {"shop": _inv(tables={"orders": _table()})}
        result = synthesize(inventories, inventories, [])
        assert result.ddl_statements == []
        assert result.dml_kept == []

    def test_new_database_counts_each_created_table_once(self) -> None:
        target = _inv(tables={"one": _table("one"), "two": _table("two")})

        result = synthesize({}, {"shop": target}, [])

        assert result.tables_created == 2


class TestAlteredTableFaces:
    def _altered(self, previous_table: TableDef, target_table: TableDef) -> list[str]:
        previous = _inv(tables={"orders": previous_table})
        target = _inv(tables={"orders": target_table})
        return synthesize({"shop": previous}, {"shop": target}, []).ddl_statements

    def test_add_column_with_position_anchor(self) -> None:
        previous = _table(columns=[_column("id"), _column("name", "varchar(64)", ordinal=2)])
        target = _table(
            columns=[
                _column("id"),
                _column("name", "varchar(64)", ordinal=2),
                _column("remark", "varchar(255)", ordinal=3, nullable=True),
            ]
        )
        statements = self._altered(previous, target)
        assert len(statements) == 1
        assert "ALTER TABLE `shop`.`orders`" in statements[0]
        assert "ADD COLUMN `remark` varchar(255) NULL AFTER `name`" in statements[0]

    def test_add_first_column_uses_first_anchor(self) -> None:
        previous = _table(columns=[_column("id")])
        target = _table(columns=[_column("flag", "tinyint(1)", nullable=True), _column("id", ordinal=2)])
        statements = self._altered(previous, target)
        assert "ADD COLUMN `flag` tinyint(1) NULL FIRST" in statements[0]

    def test_modify_column_retype(self) -> None:
        previous = _table(columns=[_column("id"), _column("amount", "int", ordinal=2)])
        target = _table(columns=[_column("id"), _column("amount", "bigint", ordinal=2)])
        statements = self._altered(previous, target)
        assert "MODIFY COLUMN `amount` bigint NOT NULL" in statements[0]

    def test_drop_column(self) -> None:
        previous = _table(columns=[_column("id"), _column("junk", "int", ordinal=2)])
        target = _table(columns=[_column("id")])
        statements = self._altered(previous, target)
        assert "DROP COLUMN `junk`" in statements[0]

    def test_column_rename_becomes_change(self) -> None:
        """同位次的一删一增按改名合成 CHANGE（保留该列数据；语义由验证门槛兜底）。"""
        previous = _table(columns=[_column("id"), _column("uname", "varchar(64)", ordinal=2)])
        target = _table(columns=[_column("id"), _column("username", "varchar(64)", ordinal=2)])
        statements = self._altered(previous, target)
        assert "CHANGE COLUMN `uname` `username` varchar(64) NOT NULL" in statements[0]

    def test_add_and_drop_index(self) -> None:
        previous = _table(indexes=[_pk()])
        target = _table(indexes=[_pk(), _idx("idx_name", "name", unique=True)])
        statements = self._altered(previous, target)
        assert "ADD UNIQUE KEY `idx_name` (`name`)" in statements[0]

        statements = self._altered(target, previous)
        assert "DROP INDEX `idx_name`" in statements[0]

    def test_add_primary_key_uses_alter_add_syntax(self) -> None:
        previous = _table(indexes=[])
        target = _table(indexes=[_pk()])

        statements = self._altered(previous, target)

        assert "ADD PRIMARY KEY (`id`)" in statements[0]

    def test_replace_primary_key_uses_alter_add_syntax(self) -> None:
        previous = _table(indexes=[_pk()])
        target_pk = IndexDef(
            name="PRIMARY",
            unique=True,
            parts=[IndexPart(seq=1, column="other_id", sub_part=None, direction="A", expression=None)],
        )
        target = _table(indexes=[target_pk])

        statements = self._altered(previous, target)

        assert "DROP PRIMARY KEY" in statements[0]
        assert "ADD PRIMARY KEY (`other_id`)" in statements[0]

    def test_descending_index_part_is_preserved(self) -> None:
        previous = _table(indexes=[])
        descending = IndexDef(
            name="idx_created",
            unique=False,
            parts=[IndexPart(seq=1, column="created_at", sub_part=None, direction="D", expression=None)],
        )
        target = _table(indexes=[descending])

        statements = self._altered(previous, target)

        assert "ADD KEY `idx_created` (`created_at` DESC)" in statements[0]

    def test_invisible_index_remains_invisible_when_added(self) -> None:
        invisible = IndexDef(
            name="idx_hidden",
            unique=False,
            parts=[IndexPart(seq=1, column="status", sub_part=None, direction="A", expression=None)],
            visible=False,
        )

        statements = self._altered(_table(indexes=[]), _table(indexes=[invisible]))

        assert "ADD KEY `idx_hidden` (`status`) INVISIBLE" in statements[0]

    def test_foreign_key_qualified_reference(self) -> None:
        """FK 引用表必须带库名限定（产物执行期无 USE 上下文）。"""
        fk = ForeignKeyDef(
            name="fk_parent",
            columns=["pid"],
            ref_table="parent",
            ref_columns=["id"],
            on_update="NO ACTION",
            on_delete="CASCADE",
        )
        previous = _table(columns=[_column("id"), _column("pid", "int", ordinal=2)], foreign_keys=[])
        target = _table(columns=[_column("id"), _column("pid", "int", ordinal=2)], foreign_keys=[fk])
        statements = self._altered(previous, target)
        assert (
            "ADD CONSTRAINT `fk_parent` FOREIGN KEY (`pid`) REFERENCES `shop`.`parent` (`id`) ON DELETE CASCADE"
            in statements[0]
        )

    def test_cross_database_foreign_key_keeps_target_database(self) -> None:
        fk = ForeignKeyDef(
            name="fk_remote",
            columns=["pid"],
            ref_table="parent",
            ref_columns=["id"],
            on_update="NO ACTION",
            on_delete="NO ACTION",
            ref_database="archive",
        )
        previous = _table(columns=[_column("id"), _column("pid", "int", ordinal=2)], foreign_keys=[])
        target = _table(columns=[_column("id"), _column("pid", "int", ordinal=2)], foreign_keys=[fk])

        statements = self._altered(previous, target)

        assert "REFERENCES `archive`.`parent` (`id`)" in statements[0]

    def test_check_constraint_add_and_drop(self) -> None:
        check = CheckDef(name="chk_amount", expression="(`amount` >= 0)", enforced="YES")
        previous = _table(columns=[_column("id")], check_constraints=[])
        target = _table(columns=[_column("id")], check_constraints=[check])
        statements = self._altered(previous, target)
        assert "ADD CONSTRAINT `chk_amount` CHECK (`amount` >= 0) ENFORCED" in statements[0]
        statements = self._altered(target, previous)
        assert "DROP CONSTRAINT `chk_amount`" in statements[0]

    def test_table_options_change(self) -> None:
        previous = _table(comment="")
        target = _table(comment="运单表", collation="utf8mb4_bin")
        statements = self._altered(previous, target)
        assert "DEFAULT CHARACTER SET=utf8mb4" in statements[0]
        assert "COLLATE=utf8mb4_bin" in statements[0]
        assert "COMMENT='运单表'" in statements[0]

    def test_database_charset_change(self) -> None:
        previous = _inv(tables={"orders": _table()}, charset="utf8mb4", collation="utf8mb4_0900_ai_ci")
        target = _inv(tables={"orders": _table()}, charset="latin1", collation="latin1_swedish_ci")
        result = synthesize({"shop": previous}, {"shop": target}, [])
        assert "ALTER DATABASE `shop` CHARACTER SET latin1 COLLATE latin1_swedish_ci;" in result.ddl_statements

    def test_unchanged_table_emits_nothing(self) -> None:
        table = _table(columns=[_column("id")])
        statements = self._altered(table, replace(table))
        assert statements == []


class TestObjects:
    def test_new_view_created_from_terminal_ddl(self) -> None:
        target = _inv()
        target.views["v_join"] = ObjectDef(name="v_join", ddl="CREATE VIEW v_join AS SELECT 1")
        result = synthesize({}, {"shop": target}, [])
        assert "CREATE VIEW `shop`.`v_join` AS SELECT 1;" in result.ddl_statements

    def test_view_with_algorithm_and_security_clauses_is_qualified(self) -> None:
        target = _inv()
        target.views["v_join"] = ObjectDef(
            name="v_join",
            ddl="CREATE ALGORITHM=UNDEFINED SQL SECURITY DEFINER VIEW `v_join` AS SELECT 1",
        )

        result = synthesize({}, {"shop": target}, [])

        assert "CREATE ALGORITHM=UNDEFINED SQL SECURITY DEFINER VIEW `shop`.`v_join` AS SELECT 1;" in (
            result.ddl_statements
        )

    def test_dropped_object_emits_kind_drop(self) -> None:
        previous = _inv()
        previous.views["v_old"] = ObjectDef(name="v_old", ddl="CREATE VIEW v_old AS SELECT 1")
        result = synthesize({"shop": previous}, {"shop": _inv()}, [])
        assert "DROP VIEW `shop`.`v_old`;" in result.ddl_statements

    def test_changed_object_is_drop_then_create(self) -> None:
        previous = _inv()
        previous.procedures["sp"] = ObjectDef(name="sp", ddl="CREATE PROCEDURE sp() BEGIN SELECT 1; END")
        target = _inv()
        target.procedures["sp"] = ObjectDef(name="sp", ddl="CREATE PROCEDURE sp() BEGIN SELECT 2; END")
        result = synthesize({"shop": previous}, {"shop": target}, [])
        joined = "\n".join(result.ddl_statements)
        assert joined.index("DROP PROCEDURE `shop`.`sp`;") < joined.index("CREATE PROCEDURE `shop`.`sp`")

    def test_whitespace_only_ddl_difference_not_changed(self) -> None:
        """跨版本的换行/缩进差异不算对象变更，与 diff 车道 twoway 同一口径。"""
        previous = _inv()
        previous.views["v_join"] = ObjectDef(name="v_join", ddl="CREATE VIEW v_join AS\n        SELECT 1")
        target = _inv()
        target.views["v_join"] = ObjectDef(name="v_join", ddl="CREATE VIEW v_join AS SELECT 1")
        result = synthesize({"shop": previous}, {"shop": target}, [])
        assert result.ddl_statements == []
        assert result.objects_changed == 0

    def test_string_literal_whitespace_change_recreates_object(self) -> None:
        previous = _inv()
        previous.views["v_join"] = ObjectDef(name="v_join", ddl="CREATE VIEW v_join AS SELECT 'a  b' AS value")
        target = _inv()
        target.views["v_join"] = ObjectDef(name="v_join", ddl="CREATE VIEW v_join AS SELECT 'a b' AS value")

        result = synthesize({"shop": previous}, {"shop": target}, [])

        assert result.ddl_statements[0] == "DROP VIEW `shop`.`v_join`;"
        assert "SELECT 'a b' AS value" in result.ddl_statements[1]
        assert result.objects_changed == 1


class TestStatementCounters:
    def test_created_altered_dropped_counters(self) -> None:
        """建/改/删表计数按发射点累计，与产物语句一一对应。"""
        previous = _inv(tables={"legacy": _table("legacy"), "orders": _table(comment="")})
        target = _inv(tables={"orders": _table(comment="运单表"), "fresh": _table("fresh")})
        result = synthesize({"shop": previous}, {"shop": target}, [])
        assert (result.tables_created, result.tables_altered, result.tables_dropped) == (1, 1, 1)


# ── 4.3 DML 保留与过滤 ───────────────────────────────────────────────────


class TestDmlPreservation:
    def test_dml_kept_in_original_order(self) -> None:
        inventories = {"shop": _inv(tables={"orders": _table()})}
        dml = [
            ("V01__a.sql", 1, "INSERT INTO orders (id) VALUES (1);"),
            ("V02__b.sql", 2, "UPDATE orders SET id = 2 WHERE id = 1;"),
            ("V03__c.sql", 3, "DELETE FROM orders WHERE id = 2;"),
        ]
        result = synthesize(inventories, inventories, dml, default_database="shop")
        assert result.dml_kept == [s for _, _, s in dml]
        assert result.filtered == []

    def test_zero_row_update_preserved(self) -> None:
        """零行影响 UPDATE（回填占位）必须原样保留，不做行级反推。"""
        inventories = {"shop": _inv(tables={"orders": _table()})}
        dml = [("V01__a.sql", 1, "UPDATE orders SET remark = 'x' WHERE 1 = 0;")]
        result = synthesize(inventories, inventories, dml, default_database="shop")
        assert result.dml_kept == [dml[0][2]]

    def test_dml_on_retired_table_filtered(self) -> None:
        """作用于终态不存在表的 DML 过滤并记录；其余语句原序保留。"""
        previous = _inv(tables={"legacy": _table("legacy"), "orders": _table()})
        target = _inv(tables={"orders": _table()})
        dml = [
            ("V01__a.sql", 1, "INSERT INTO legacy (id) VALUES (1);"),
            ("V02__b.sql", 2, "UPDATE orders SET id = id WHERE id = 9;"),
        ]
        result = synthesize({"shop": previous}, {"shop": target}, dml, default_database="shop")
        assert result.dml_kept == [dml[1][2]]
        assert len(result.filtered) == 1
        assert result.filtered[0].source_file == "V01__a.sql"
        assert result.filtered[0].statement_index == 1
        assert result.filtered[0].reason == "retired_table"

    def test_unparseable_dml_kept_conservatively(self) -> None:
        """无法解析的语句保守保留（不臆测其作用对象）。"""
        inventories = {"shop": _inv(tables={"orders": _table()})}
        dml = [("V01__a.sql", 1, "SOME WEIRD STATEMENT ~~~;")]
        result = synthesize(inventories, inventories, dml, default_database="shop")
        assert result.dml_kept == [dml[0][2]]

    def test_qualified_and_unqualified_targets(self) -> None:
        """带库限定与依赖 default_database 的目标都能正确判定。"""
        previous = _inv(tables={"orders": _table()})
        inventories = {"shop": previous}
        dml = [
            ("V01__a.sql", 1, "INSERT INTO shop.orders (id) VALUES (1);"),
            ("V02__b.sql", 2, "INSERT INTO missing.t (id) VALUES (1);"),
            ("V03__c.sql", 3, "UPDATE orders SET id = id;"),
        ]
        result = synthesize(inventories, inventories, dml, default_database="shop")
        assert len(result.dml_kept) == 2
        assert result.filtered[0].statement_index == 2


# ── 4.4 确定性 ───────────────────────────────────────────────────────────


class TestDeterminism:
    def test_two_runs_byte_identical_and_c_sorted(self) -> None:
        """两次合成字节一致；同批对象按名称稳定排序（LC_ALL=C 口径）。"""
        target = _inv(
            tables={
                "zeta": _table("zeta", columns=[_column("id")]),
                "alpha": _table("alpha", columns=[_column("id")]),
                "Beta": _table("Beta", columns=[_column("id")]),
            }
        )
        dml = [("V01__a.sql", 1, "UPDATE zeta SET id = id;")]
        first = synthesize({}, {"shop": target}, dml, default_database="shop")
        second = synthesize({}, {"shop": target}, dml, default_database="shop")
        assert first.ddl_statements == second.ddl_statements
        assert first.dml_kept == second.dml_kept
        creates = [s for s in first.ddl_statements if s.startswith("CREATE TABLE")]
        assert [s.split("`")[3] for s in creates] == ["Beta", "alpha", "zeta"]

    def test_changed_table_columns_sorted_by_target_ordinal(self) -> None:
        previous = _table(columns=[_column("id")])
        target = _table(
            columns=[
                _column("id"),
                _column("b_add", "int", ordinal=2, nullable=True),
                _column("a_add", "int", ordinal=3, nullable=True),
            ]
        )
        result = synthesize({"shop": _inv(tables={"orders": previous})}, {"shop": _inv(tables={"orders": target})}, [])
        alter = result.ddl_statements[0]
        assert alter.index("`b_add`") < alter.index("`a_add`")
