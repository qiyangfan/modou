"""merge 管线离线用例：假影子库走完双态回放、合成、验证门槛与落盘，不拉容器。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

import modou.merge.pipeline as pipeline_module
from modou.changeset.pack import PackResult, pack_changeset
from modou.db import MysqlParams
from modou.equivalence import TableRows
from modou.merge.pipeline import run_merge
from modou.replay.container import ShadowMySQL
from modou.replay.replay import ReplayError, ReplayResult
from modou.snapshot.model import (
    ColumnDef,
    DatabaseInventory,
    IndexDef,
    IndexPart,
    Snapshot,
    SnapshotMeta,
    TableDef,
    TableSample,
    snapshot_to_json,
)

META = SnapshotMeta("8.4.6", "MySQL", "utf8mb4", "utf8mb4_0900_ai_ci", 0, "")

_SYSTEM = {"mysql", "information_schema", "performance_schema", "sys"}


def _inventory(*, with_remark: bool = False, comment: str = "") -> DatabaseInventory:
    columns = [
        ColumnDef(
            name="id",
            ordinal=1,
            column_type="int",
            nullable=False,
            default=None,
            extra="",
            collation=None,
            comment="",
            generation_expression="",
        )
    ]
    if with_remark:
        columns.append(
            ColumnDef(
                name="remark",
                ordinal=2,
                column_type="varchar(10)",
                nullable=True,
                default=None,
                extra="",
                collation=None,
                comment="",
                generation_expression="",
            )
        )
    table = TableDef(
        name="orders",
        engine="InnoDB",
        collation="utf8mb4_0900_ai_ci",
        comment=comment,
        create_options="",
        ddl="CREATE TABLE `orders` (\n  `id` int NOT NULL,\n  PRIMARY KEY (`id`)\n) ENGINE=InnoDB",
        columns=columns,
        indexes=[
            IndexDef(
                name="PRIMARY",
                unique=True,
                parts=[IndexPart(seq=1, column="id", sub_part=None, direction="A", expression=None)],
            )
        ],
        sample=TableSample(columns=["id"], rows=[], sampled_rows=0, estimated_rows=0),
    )
    return DatabaseInventory(name="shop", charset="utf8mb4", collation="utf8mb4_0900_ai_ci", tables={"orders": table})


P0 = _inventory()
P1 = _inventory(with_remark=True)
P1_MUTATED = _inventory(with_remark=True, comment="改过的表")


def _snapshot_file(path: Path, *, complete_data: bool = True, truncated: bool = False) -> Path:
    snapshot = Snapshot(
        format_version=2, tool_version="t", captured_at="c", meta=META, databases={"shop": _inventory()}
    )
    table = snapshot.databases["shop"].tables["orders"]
    if not complete_data:
        table.sample = None
    elif truncated:
        table.sample = TableSample(
            columns=["id"],
            rows=[[1]],
            sampled_rows=1,
            estimated_rows=5,
            method="primary_key_asc_row_limit_reached",
        )
    path.write_text(snapshot_to_json(snapshot), encoding="utf-8")
    return path


def _changeset(tmp_path: Path) -> Path:
    directory = tmp_path / "cs"
    directory.mkdir()
    (directory / "V01__add_remark.sql").write_text(
        "ALTER TABLE orders ADD COLUMN remark VARCHAR(10) NULL;", encoding="utf-8"
    )
    (directory / "manifest.txt").write_text("V01__add_remark.sql\n", encoding="utf-8")
    return directory


@dataclass
class FakeShadow:
    label: str
    closed: int = 0

    def connect_params(self) -> MysqlParams:
        return MysqlParams(host="127.0.0.1", port=1, user="root", password="p")

    def close(self) -> None:
        self.closed += 1


class FakeCursor:
    def __init__(self) -> None:
        self.sqls: list[str] = []

    def execute(self, sql: str, params: object = None) -> None:
        self.sqls.append(sql)

    def fetchall(self) -> list[tuple[object, ...]]:
        # SCHEMATA 枚举：离线用例固定回答单库 shop
        if "SCHEMATA" in self.sqls[-1]:
            return [("shop",)]
        return []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


class FakeConnection:
    def cursor(self) -> FakeCursor:
        return FakeCursor()

    def select_db(self, name: str) -> None:
        return None

    def close(self) -> None:
        return None


@pytest.fixture()
def patched(monkeypatch: pytest.MonkeyPatch):
    """隔离容器、连接、种子与回放：三个内省位次的清单由用例注入。"""
    state: dict[str, object] = {
        "shadows": [FakeShadow("A"), FakeShadow("B")],
        "seeded": [],
        "artifact_executed": [],
        "changeset_replayed": 0,
    }
    monkeypatch.setattr(
        ShadowMySQL, "start", classmethod(lambda cls, image, cli=None, startup_timeout=180: state["shadows"].pop(0))
    )
    monkeypatch.setattr(MysqlParams, "connect", lambda self, **kwargs: FakeConnection())
    monkeypatch.setattr(pipeline_module, "read_meta", lambda conn: META)
    monkeypatch.setattr(
        pipeline_module,
        "restore_snapshot",
        lambda conn, snapshot, **kwargs: state["seeded"].append(("snapshot", kwargs.get("include_data"))),
    )
    monkeypatch.setattr(
        pipeline_module, "replay_statements", lambda conn, stmts: ReplayResult(executed_count=len(stmts))
    )
    monkeypatch.setattr(
        pipeline_module,
        "live_row_reader",
        lambda conn: lambda db, table: TableRows(columns=["id"], rows=[], anchor="primary_key", source="full"),
    )
    return state


def _patch_introspect(monkeypatch: pytest.MonkeyPatch, sequence: list[DatabaseInventory]) -> None:
    """按调用次序返回内省清单：P0（种子后）→ P1（变更集后）→ P2（产物后）。"""
    calls = {"n": 0}

    def fake(_conn: object, _db: str) -> DatabaseInventory:
        inventory = sequence[min(calls["n"], len(sequence) - 1)]
        calls["n"] += 1
        return inventory

    monkeypatch.setattr(pipeline_module, "read_database_inventory", fake)


class TestGateAndArtifact:
    def test_happy_path_writes_verified_artifact(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        _patch_introspect(monkeypatch, [P0, P1, P1])
        output = tmp_path / "net.sql"
        outcome = run_merge(
            _changeset(tmp_path), _snapshot_file(tmp_path / "prev.json"), output, default_database="shop"
        )
        assert outcome.exit_code == 0, outcome.render()
        artifact = output.read_text(encoding="utf-8")
        assert "SET NAMES utf8mb4;" in artifact
        assert "SET FOREIGN_KEY_CHECKS=0;" in artifact
        assert "ADD COLUMN `remark` varchar(10) NULL AFTER `id`" in artifact
        assert "SET FOREIGN_KEY_CHECKS=1;" in artifact
        payload = outcome.report_json
        assert payload["report_kind"] == "merge"
        assert payload["exit_code"] == 0
        assert payload["output"] == {"path": str(output), "written": True}
        assert payload["verification"]["passed"] is True
        assert payload["verification"]["data_scope"] == "full"
        assert payload["previous"]["kind"] == "snapshot"
        assert len(payload["previous"]["fingerprint"]) == 16

    def test_snapshot_seed_restores_with_data(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        _patch_introspect(monkeypatch, [P0, P1, P1])
        outcome = run_merge(
            _changeset(tmp_path), _snapshot_file(tmp_path / "prev.json"), tmp_path / "net.sql", default_database="shop"
        )
        assert outcome.exit_code == 0
        assert patched["seeded"] == [("snapshot", True), ("snapshot", True)]  # 影子 A 与 B 各一次，样本随行

    def test_verification_failure_does_not_write(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        """P2 与 P1 存在差异：不落盘、退出码 1、报告携带差异明细。"""
        _patch_introspect(monkeypatch, [P0, P1, P1_MUTATED])
        output = tmp_path / "net.sql"
        outcome = run_merge(
            _changeset(tmp_path), _snapshot_file(tmp_path / "prev.json"), output, default_database="shop"
        )
        assert outcome.exit_code == 1
        assert not output.exists()
        assert outcome.report_json["verification"]["passed"] is False
        assert outcome.report_json["verification"]["findings"]["databases"]["shop"]
        assert outcome.report_json["output"]["written"] is False

    def test_artifact_replay_failure_is_gate_failure(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        """产物自身执行失败 = 验证不通过（退出码 1，非 2）。"""
        _patch_introspect(monkeypatch, [P0, P1, P1])
        monkeypatch.setattr(
            pipeline_module,
            "_execute_artifact",
            lambda conn, artifact: ReplayResult(
                executed_count=0, error=ReplayError(statement_index=3, sql="X", error_code=1064, error_message="bad")
            ),
        )
        outcome = run_merge(
            _changeset(tmp_path), _snapshot_file(tmp_path / "prev.json"), tmp_path / "net.sql", default_database="shop"
        )
        assert outcome.exit_code == 1
        assert outcome.report_json["verification"]["passed"] is False
        assert outcome.report_json["verification"]["data_scope"] == "not_examined"

    def test_changeset_replay_failure_is_input_error(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        """变更集在种子上回放失败属输入错误：退出码 2。"""
        _patch_introspect(monkeypatch, [P0, P1, P1])
        monkeypatch.setattr(
            pipeline_module,
            "_replay_changeset",
            lambda conn, pack, sql_mode, default_database: ReplayResult(
                executed_count=0, error=ReplayError(statement_index=1, sql="X", error_code=1046, error_message="no db")
            ),
        )
        outcome = run_merge(
            _changeset(tmp_path), _snapshot_file(tmp_path / "prev.json"), tmp_path / "net.sql", default_database="shop"
        )
        assert outcome.exit_code == 2
        assert any("1046" in e for e in outcome.report_json["env_errors"])

    def test_refuses_to_overwrite_existing_target(self, tmp_path: Path, patched: dict) -> None:
        output = tmp_path / "net.sql"
        output.write_text("keep me", encoding="utf-8")
        outcome = run_merge(
            _changeset(tmp_path), _snapshot_file(tmp_path / "prev.json"), output, default_database="shop"
        )
        assert outcome.exit_code == 2
        assert "overwrite" in outcome.report_json["env_errors"][0]
        assert output.read_text(encoding="utf-8") == "keep me"  # 既有文件不被触碰
        assert len(patched["shadows"]) == 2  # 未消耗影子（未启动）

    def test_refuses_target_created_during_verification(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        _patch_introspect(monkeypatch, [P0, P1, P1])
        output = tmp_path / "net.sql"
        original_verify = pipeline_module._verify_shadows

        def create_target_then_verify(*args, **kwargs):
            output.write_text("created concurrently", encoding="utf-8")
            return original_verify(*args, **kwargs)

        monkeypatch.setattr(pipeline_module, "_verify_shadows", create_target_then_verify)
        outcome = run_merge(
            _changeset(tmp_path), _snapshot_file(tmp_path / "prev.json"), output, default_database="shop"
        )

        assert outcome.exit_code == 2
        assert outcome.report_json["output"]["written"] is False
        assert output.read_text(encoding="utf-8") == "created concurrently"

    def test_shadow_lifecycle(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        _patch_introspect(monkeypatch, [P0, P1, P1])
        run_merge(
            _changeset(tmp_path), _snapshot_file(tmp_path / "prev.json"), tmp_path / "net.sql", default_database="shop"
        )
        assert all(shadow.closed == 1 for shadow in patched["shadows"])


class TestSeeds:
    @pytest.mark.parametrize("sample_state", ["missing", "truncated"])
    def test_incomplete_snapshot_data_is_rejected_before_shadow_start(
        self, tmp_path: Path, patched: dict, monkeypatch: pytest.MonkeyPatch, sample_state: str
    ) -> None:
        _patch_introspect(monkeypatch, [P0, P1, P1])
        previous = _snapshot_file(
            tmp_path / "prev.json", complete_data=sample_state != "missing", truncated=sample_state == "truncated"
        )

        outcome = run_merge(_changeset(tmp_path), previous, tmp_path / "net.sql", default_database="shop")

        assert outcome.exit_code == 2
        assert "complete row data" in outcome.report_json["env_errors"][0]
        assert len(patched["shadows"]) == 2

    def test_sql_dir_seed_replayed_in_name_order(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        _patch_introspect(monkeypatch, [P0, P1, P1])
        previous = tmp_path / "prevsql"
        previous.mkdir()
        (previous / "02_second.sql").write_text("SELECT 2;", encoding="utf-8")
        (previous / "01_first.sql").write_text("SELECT 1;", encoding="utf-8")
        output = tmp_path / "net.sql"
        outcome = run_merge(_changeset(tmp_path), previous, output, default_database="shop")
        assert outcome.exit_code == 0
        payload = outcome.report_json
        assert payload["previous"]["kind"] == "sql_dir"
        assert len(payload["previous"]["fingerprint"]) == 16

    def test_sql_dir_seed_applies_default_database(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        """SQL 目录种子的回放会话带 --default-database（未限定语句的宿主库）。"""
        _patch_introspect(monkeypatch, [P0, P1, P1])
        monkeypatch.setattr(
            pipeline_module,
            "replay_statements",
            lambda conn, stmts: ReplayResult(executed_count=len(stmts)),
        )
        selected: list[str] = []

        class SelectingConnection(FakeConnection):
            def select_db(self, name: str) -> None:
                selected.append(name)

        monkeypatch.setattr(MysqlParams, "connect", lambda self, **kwargs: SelectingConnection())
        previous = tmp_path / "prevsql"
        previous.mkdir()
        (previous / "01_a.sql").write_text("CREATE TABLE t (id INT PRIMARY KEY);", encoding="utf-8")
        outcome = run_merge(_changeset(tmp_path), previous, tmp_path / "net.sql", default_database="shop")
        assert outcome.exit_code == 0, outcome.render()
        assert "shop" in selected  # 种子回放会话注入了默认库

    def test_bad_previous_path_is_input_error(self, tmp_path: Path, patched: dict) -> None:
        outcome = run_merge(_changeset(tmp_path), tmp_path / "nope.json", tmp_path / "net.sql", default_database="shop")
        assert outcome.exit_code == 2

    def test_invalid_changeset_is_input_error(self, tmp_path: Path, patched: dict) -> None:
        directory = tmp_path / "bad_cs"
        directory.mkdir()
        (directory / "V01__a.sql").write_text("SELECT 1;", encoding="utf-8")
        (directory / "manifest.txt").write_text("V09__missing.sql\n", encoding="utf-8")
        outcome = run_merge(
            directory, _snapshot_file(tmp_path / "prev.json"), tmp_path / "net.sql", default_database="shop"
        )
        assert outcome.exit_code == 2


class TestFilteredDmlInReport:
    def test_collect_dml_reads_pack_source_statements(self, tmp_path: Path) -> None:
        """DML 归集直接取打包来源语句：全局序号与 pack 预警同源，不再重读盘重切分。"""
        directory = tmp_path / "cs3"
        directory.mkdir()
        (directory / "V01__a.sql").write_text("CREATE TABLE a(id INT);\nUPDATE t SET x = 1;\n", encoding="utf-8")
        (directory / "V02__b.sql").write_text("DELETE FROM t;", encoding="utf-8")
        (directory / "manifest.txt").write_text("V01__a.sql\nV02__b.sql\n", encoding="utf-8")
        pack = pack_changeset(directory)
        assert pipeline_module._collect_dml(pack) == [
            ("V01__a.sql", 1, "CREATE TABLE a(id INT)"),
            ("V01__a.sql", 2, "UPDATE t SET x = 1"),
            ("V02__b.sql", 3, "DELETE FROM t"),
        ]
        # 无发现结果的裸 PackResult（如 MCP 平价桩）：归集为空
        assert pipeline_module._collect_dml(PackResult(packed_sql="")) == []

    def test_filtered_dml_reported(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        _patch_introspect(monkeypatch, [P0, P1, P1])
        directory = tmp_path / "cs2"
        directory.mkdir()
        (directory / "V01__add.sql").write_text(
            "ALTER TABLE orders ADD COLUMN remark VARCHAR(10) NULL;\n"
            "INSERT INTO gone_table (id) VALUES (1);\n"
            "UPDATE orders SET id = id;\n",
            encoding="utf-8",
        )
        (directory / "manifest.txt").write_text("V01__add.sql\n", encoding="utf-8")
        outcome = run_merge(
            directory, _snapshot_file(tmp_path / "prev.json"), tmp_path / "net.sql", default_database="shop"
        )
        assert outcome.exit_code == 0
        filtered = outcome.report_json["filtered_dml"]
        assert len(filtered) == 1
        assert filtered[0]["source_file"] == "V01__add.sql"
        assert filtered[0]["reason"] == "retired_table"
        assert outcome.report_json["artifact"]["dml_statements"] == 1

    def test_determinism_two_runs_identical_body(self, tmp_path: Path, patched: dict, monkeypatch) -> None:
        """同一输入两次运行：产物 DDL/DML 部分字节一致（出处头时间戳除外）。"""
        changeset = _changeset(tmp_path)
        previous = _snapshot_file(tmp_path / "prev.json")
        bodies = []
        for run in range(2):
            _patch_introspect(monkeypatch, [P0, P1, P1])
            state: dict[str, object] = {
                "shadows": [FakeShadow("A"), FakeShadow("B")],
                "seeded": [],
            }
            monkeypatch.setattr(
                ShadowMySQL,
                "start",
                classmethod(lambda cls, image, cli=None, startup_timeout=180, _s=state: _s["shadows"].pop(0)),
            )
            monkeypatch.setattr(MysqlParams, "connect", lambda self, **kwargs: FakeConnection())
            monkeypatch.setattr(pipeline_module, "read_meta", lambda conn: META)
            monkeypatch.setattr(pipeline_module, "restore_snapshot", lambda conn, snapshot, **kwargs: None)
            monkeypatch.setattr(
                pipeline_module, "replay_statements", lambda conn, stmts: ReplayResult(executed_count=len(stmts))
            )
            monkeypatch.setattr(
                pipeline_module,
                "live_row_reader",
                lambda conn: lambda db, table: TableRows(columns=["id"], rows=[], anchor="primary_key", source="full"),
            )
            output = tmp_path / f"net_{run}.sql"
            outcome = run_merge(changeset, previous, output, default_database="shop")
            assert outcome.exit_code == 0
            text = output.read_text(encoding="utf-8")
            bodies.append(text.split("SET NAMES utf8mb4;", 1)[1])
        assert bodies[0] == bodies[1]
