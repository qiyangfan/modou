"""pack 外部规范预警测试：新 kind、级别映射、DELIMITER 剥离、fail-closed 与零变化。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from modou.changeset.pack import LiannuPackError, pack_changeset


def _changeset(tmp_path: Path, sql: str) -> Path:
    directory = tmp_path / "changeset"
    directory.mkdir()
    (directory / "V01__init.sql").write_text(sql, encoding="utf-8")
    (directory / "manifest.txt").write_text("V01__init.sql\n", encoding="utf-8")
    return directory


def _envelope(advisories: list[dict[str, Any]], engine: str = "3.0.0") -> dict[str, Any]:
    return {
        "report": {
            "contract_version": "2.0.0",
            "engine_version": engine,
            "dialect": "mysql",
            "dialect_tier": "certified",
            "dialect_evidence": "A",
            "statement_count": 1,
            "statements": [{"index": 0, "kind": "create", "readonly": False}],
            "tables": [],
            "verdict": "BLOCKED",
            "reason": "",
            "findings": [],
        },
        "semantic": [],
        "advisory": {"advisories": advisories, "skipped_rules": []},
        "lineage": {},
        "profile": {"read_tables": [], "write_tables": []},
    }


def test_advisory_warnings_merged_with_level_mapping(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_analysis(_exe: str, sql: str, *, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
        captured["sql"] = sql
        return _envelope(
            [
                {"rule": "COL.005", "level": "error", "message": "columns lack comments", "statement": 0},
                {"rule": "PERF.002", "level": "warning", "message": "no row limit", "statement": 0},
                {"rule": "STY.001", "level": "hint", "message": "style", "statement": 0},
            ]
        )

    monkeypatch.setattr("modou.changeset.pack.run_analysis", fake_analysis)
    directory = _changeset(tmp_path, "CREATE TABLE goods (id BIGINT PRIMARY KEY);\n")
    result = pack_changeset(directory, liannu_bin="liannu")

    advisory = [w for w in result.warnings if w.kind == "advisory"]
    levels = [w.level for w in advisory]
    assert levels == ["high", "medium", "info"]
    assert result.external_check is not None
    assert result.external_check["engine_version"] == "3.0.0"
    assert result.external_check["advisory_hits"] == 3
    assert result.external_check["statements_checked"] == 1


def test_pack_success_and_exit_semantics_unchanged(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "modou.changeset.pack.run_analysis",
        lambda _exe, sql, *, catalog=None: _envelope(
            [{"rule": "COL.005", "level": "error", "message": "x", "statement": 0}]
        ),
    )
    directory = _changeset(tmp_path, "CREATE TABLE goods (id BIGINT PRIMARY KEY);\n")
    result = pack_changeset(directory, liannu_bin="liannu")

    assert result.packed_sql.startswith("-- ")
    assert "CREATE TABLE goods" in result.packed_sql  # 打包成败不受预警影响


def test_unavailable_program_fails_closed(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_exe: str, sql: str, *, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
        raise LiannuPackError("external advisory failed: cannot run Liannu executable 'missing'")

    monkeypatch.setattr("modou.changeset.pack.run_analysis", boom)
    directory = _changeset(tmp_path, "CREATE TABLE goods (id BIGINT PRIMARY KEY);\n")
    with pytest.raises(LiannuPackError, match="cannot run"):
        pack_changeset(directory, liannu_bin="liannu")


def test_unconfigured_zero_change(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_exe: str, sql: str, *, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
        pytest.fail("external advisory must stay opt-in")

    monkeypatch.setattr("modou.changeset.pack.run_analysis", fail)
    directory = _changeset(tmp_path, "CREATE TABLE goods (id BIGINT PRIMARY KEY);\nDROP TABLE goods;\n")
    result = pack_changeset(directory)

    assert result.external_check is None
    assert {w.kind for w in result.warnings} <= {"destructive", "lock_risk", "unparseable", "notice"}


def test_delimiter_blocks_not_sent(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_analysis(_exe: str, sql: str, *, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
        captured["sql"] = sql
        return _envelope([{"rule": "COL.005", "level": "error", "message": "x", "statement": 0}])

    monkeypatch.setattr("modou.changeset.pack.run_analysis", fake_analysis)
    sql = (
        "CREATE TABLE goods (id BIGINT PRIMARY KEY);\n"
        "DELIMITER $$\n"
        "CREATE PROCEDURE p() BEGIN SELECT 1; END$$\n"
        "DELIMITER ;\n"
    )
    directory = _changeset(tmp_path, sql)
    result = pack_changeset(directory, liannu_bin="liannu")

    # 存储过程块不进送审文本；只有可解析的普通语句送审
    assert "DELIMITER" not in captured["sql"]
    assert "PROCEDURE" not in captured["sql"]
    assert result.external_check is not None
    assert result.external_check["skipped_statements"] >= 1  # 过程体整块跳过


def test_unparseable_statement_not_sent(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_analysis(_exe: str, sql: str, *, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
        captured["sql"] = sql
        return _envelope([])

    monkeypatch.setattr("modou.changeset.pack.run_analysis", fake_analysis)
    sql = "CREATE TABLE goods (id BIGINT PRIMARY KEY);\nTHIS IS NOT SQL AT ALL;\n"
    directory = _changeset(tmp_path, sql)
    result = pack_changeset(directory, liannu_bin="liannu")

    assert "THIS IS NOT SQL" not in captured["sql"]
    assert result.external_check is not None
    assert result.external_check["skipped_statements"] >= 1


def test_version_conditional_advisory_carries_gate_note(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """版本条件语句的外部预警附门槛注记（与内置破坏性预警同口径）。"""

    def fake_analysis(_exe: str, sql: str, *, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
        return _envelope([{"rule": "PERF.002", "level": "warning", "message": "no row limit", "statement": 0}])

    monkeypatch.setattr("modou.changeset.pack.run_analysis", fake_analysis)
    directory = _changeset(tmp_path, "/*!80016 SELECT id FROM goods */;\n")
    result = pack_changeset(directory, liannu_bin="liannu")

    advisory = [w for w in result.warnings if w.kind == "advisory"]
    assert advisory and "/*!80016" in advisory[0].message and "8.0.16" in advisory[0].message
