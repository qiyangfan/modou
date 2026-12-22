"""lint 外部规范审核源测试：命中映射、跳过体系、fail-closed 与零变化。"""

from __future__ import annotations

from typing import Any

import pytest

from modou.lint import RULES, lint_paths
from modou.lint.engine import LiannuLintError


def _envelope(
    *,
    advisories: list[dict[str, Any]] | None = None,
    skipped: list[dict[str, Any]] | None = None,
    engine: str = "3.0.0",
) -> dict[str, Any]:
    return {
        "report": {
            "contract_version": "2.0.0",
            "engine_version": engine,
            "dialect": "mysql",
            "dialect_tier": "certified",
            "dialect_evidence": "A",
            "statement_count": 1,
            "statements": [{"index": 0, "kind": "query", "readonly": True}],
            "tables": [],
            "verdict": "PASS",
            "reason": "",
            "findings": [],
        },
        "semantic": [],
        "advisory": {"advisories": list(advisories or []), "skipped_rules": list(skipped or [])},
        "lineage": {},
        "profile": {"read_tables": [], "write_tables": []},
    }


def _lint(tmp_path, monkeypatch: pytest.MonkeyPatch, envelope: dict[str, Any], **kwargs: Any):
    captured: dict[str, Any] = {}

    def fake_analysis(_exe: str, sql: str, *, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
        captured["sql"] = sql
        captured["catalog"] = catalog
        return envelope

    monkeypatch.setattr("modou.lint.engine.run_analysis", fake_analysis)
    sql_file = tmp_path / "a.sql"
    sql_file.write_text("SELECT * FROM t1 WHERE id IN (1, 2, 3);\n", encoding="utf-8")
    result = lint_paths([sql_file], RULES, **kwargs)
    return result, captured


def test_external_hits_merged_with_level_mapping(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = _envelope(
        advisories=[
            {"rule": "PERF.002", "level": "warning", "message": "no row limit", "statement": 0},
            {"rule": "SEM.010", "level": "error", "message": "bad", "statement": 0},
            {"rule": "STY.013", "level": "hint", "message": "use COUNT(*)", "statement": 0},
        ],
        skipped=[{"rule": "ANA.001", "missing": "catalog"}],
    )
    result, captured = _lint(tmp_path, monkeypatch, envelope, liannu_bin="liannu")

    external = [h for h in result.hits if h.rule_id.startswith(("PERF", "SEM", "STY"))]
    assert [(h.rule_id, h.level) for h in external] == [
        ("PERF.002", "warning"),
        ("SEM.010", "error"),
        ("STY.013", "info"),
    ]
    assert all(h.file.endswith("a.sql") for h in external)
    assert result.engine_version == "3.0.0"
    assert result.external_skipped_rules == ["ANA.001（缺 catalog）"]
    assert captured["catalog"] is None


def test_internal_rules_still_run_alongside(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = _envelope(advisories=[{"rule": "STY.013", "level": "hint", "message": "x", "statement": 0}])
    result, _ = _lint(tmp_path, monkeypatch, envelope, liannu_bin="liannu")
    # 内置 COL.001（SELECT *）与外部命中同场出现，ID 空间各自保留
    assert any(h.rule_id == "COL.001" for h in result.hits)
    assert any(h.rule_id == "STY.013" and h.message == "x" for h in result.hits)


def test_external_rule_can_be_disabled(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = _envelope(advisories=[{"rule": "PERF.002", "level": "warning", "message": "x", "statement": 0}])
    result, _ = _lint(tmp_path, monkeypatch, envelope, liannu_bin="liannu", disabled={"PERF.002"})

    assert all(h.rule_id != "PERF.002" for h in result.hits)


def test_unavailable_program_fails_closed(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_exe: str, sql: str, *, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
        raise LiannuLintError("external advisory failed: cannot run Liannu executable 'liannu'")

    monkeypatch.setattr("modou.lint.engine.run_analysis", boom)
    sql_file = tmp_path / "a.sql"
    sql_file.write_text("SELECT 1;\n", encoding="utf-8")
    with pytest.raises(LiannuLintError, match="cannot run"):
        lint_paths([sql_file], RULES, liannu_bin="liannu")


def test_unconfigured_zero_change(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_exe: str, sql: str, *, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
        pytest.fail("external advisory must stay opt-in")

    monkeypatch.setattr("modou.lint.engine.run_analysis", fail)
    sql_file = tmp_path / "a.sql"
    sql_file.write_text("SELECT * FROM t1 WHERE id IN (1, 2, 3);\n", encoding="utf-8")
    result = lint_paths([sql_file], RULES)

    assert result.engine_version is None
    assert result.external_skipped_rules == []


def test_catalog_passthrough(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = {"version": 1, "dialect": "mysql", "schemas": []}
    result, captured = _lint(tmp_path, monkeypatch, _envelope(), liannu_bin="liannu", catalog=catalog)

    assert captured["catalog"] == catalog
    assert any(h.rule_id == "COL.001" for h in result.hits)  # 内置规则照常
