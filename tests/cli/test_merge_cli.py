"""merge CLI 表面层用例：退出码 0/1/2、双出口与拒绝覆盖（管线由离线夹具隔离）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

import modou.merge.pipeline as pipeline_module
from modou.cli import app
from modou.db import MysqlParams
from modou.equivalence import TableRows
from modou.replay.container import ShadowMySQL
from modou.replay.replay import ReplayResult
from tests.merge.test_pipeline_offline import (
    META,
    P0,
    P1,
    FakeConnection,
    FakeShadow,
    _changeset,
    _inventory,
    _snapshot_file,
)

runner = CliRunner()


@pytest.fixture()
def patched(monkeypatch: pytest.MonkeyPatch):
    """与管线离线用例同款隔离：容器/连接/种子/回放全部假化。"""
    state: dict[str, object] = {"shadows": [FakeShadow("A"), FakeShadow("B")]}
    monkeypatch.setattr(
        ShadowMySQL, "start", classmethod(lambda cls, image, cli=None, startup_timeout=180: state["shadows"].pop(0))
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
    return state


def _patch_introspect(monkeypatch: pytest.MonkeyPatch, sequence: list[object]) -> None:
    calls = {"n": 0}

    def fake(_conn: object, _db: str) -> object:
        inventory = sequence[min(calls["n"], len(sequence) - 1)]
        calls["n"] += 1
        return inventory

    monkeypatch.setattr(pipeline_module, "read_database_inventory", fake)


def test_merge_writes_artifact_and_report(tmp_path: Path, patched: dict, monkeypatch) -> None:
    _patch_introspect(monkeypatch, [P0, P1, P1])
    output = tmp_path / "net.sql"
    report = tmp_path / "merge.json"
    result = runner.invoke(
        app,
        [
            "merge",
            str(_changeset(tmp_path)),
            "--previous",
            str(_snapshot_file(tmp_path / "prev.json")),
            "-o",
            str(output),
            "--default-database",
            "shop",
            "--report-json",
            str(report),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "已落盘" in result.output
    assert "验证门槛" in result.output
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["report_kind"] == "merge"
    assert payload["exit_code"] == 0
    assert payload["output"]["written"] is True


def test_merge_gate_failure_exit_diff_without_artifact(tmp_path: Path, patched: dict, monkeypatch) -> None:
    _patch_introspect(monkeypatch, [P0, P1, _inventory(with_remark=True, comment="漂移")])
    output = tmp_path / "net.sql"
    result = runner.invoke(
        app,
        [
            "merge",
            str(_changeset(tmp_path)),
            "--previous",
            str(_snapshot_file(tmp_path / "prev.json")),
            "-o",
            str(output),
        ],
    )
    assert result.exit_code == 1
    assert not output.exists()
    assert "未落盘" in result.output


def test_merge_refuses_overwrite_exit_error(tmp_path: Path, patched: dict) -> None:
    output = tmp_path / "net.sql"
    output.write_text("keep", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "merge",
            str(_changeset(tmp_path)),
            "--previous",
            str(_snapshot_file(tmp_path / "prev.json")),
            "-o",
            str(output),
        ],
    )
    assert result.exit_code == 2
    assert "overwrite" in result.output


def test_merge_invalid_changeset_exit_error(tmp_path: Path, patched: dict) -> None:
    directory = tmp_path / "bad"
    directory.mkdir()
    (directory / "V01__a.sql").write_text("SELECT 1;", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "merge",
            str(directory),
            "--previous",
            str(_snapshot_file(tmp_path / "prev.json")),
            "-o",
            str(tmp_path / "n.sql"),
        ],
    )
    assert result.exit_code == 2
    assert "validation failed" in result.output
