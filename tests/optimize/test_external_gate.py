"""外部引擎优化车道增强测试：写路径结构闸、改写候选预检、advisory 与计划分析并入。

行为口径：判定闸（check）仍是 opt-in 且只管 SELECT；写语句走 analyze 信封的
结构闸；advisory 与计划发现一律证据级（不改退出码与建议状态）。
"""

from __future__ import annotations

from typing import Any

import pytest

from modou.liannu import LiannuInvocationError
from modou.liannu_advisory import merge_skipped_rules
from modou.optimize import pipeline, preflight
from modou.optimize.candidates import analyze_statement
from modou.optimize.explain import ExplainPlan
from modou.optimize.preflight import LiannuPreflightBlockedError, LiannuPreflightError
from tests.optimize.conftest import make_snapshot

UPDATE_SQL = "UPDATE orders SET amount = 1 WHERE user_id = 1"


def _envelope(
    *,
    statement_count: int = 1,
    write_tables: list[str] | None = None,
    advisories: list[dict[str, object]] | None = None,
    skipped: list[dict[str, object]] | None = None,
    engine: str = "3.0.0",
    read_tables: list[str] | None = None,
) -> dict[str, Any]:
    report = {
        "contract_version": "2.0.0",
        "engine_version": engine,
        "dialect": "mysql",
        "dialect_tier": "certified",
        "dialect_evidence": "A",
        "statement_count": statement_count,
        "statements": [{"index": i, "kind": "update", "readonly": False} for i in range(statement_count)],
        "tables": [],
        "verdict": "BLOCKED",
        "reason": "",
        "findings": [],
    }
    return {
        "report": report,
        "semantic": [],
        "advisory": {"advisories": list(advisories or []), "skipped_rules": list(skipped or [])},
        "lineage": {},
        "profile": {
            "read_tables": list(read_tables or []),
            "write_tables": list(write_tables) if write_tables is not None else ["orders"],
        },
    }


def _stop_shadow(*args: object, **kwargs: object) -> object:
    raise pipeline.ContainerRuntimeError("stop after gates")


def _must_not_start_shadow(*args: object, **kwargs: object) -> object:
    pytest.fail("gate failure must stop before starting the shadow database")
    raise AssertionError  # pragma: no cover


# ── 写路径结构闸 ──────────────────────────────────────────────────────


def test_write_passes_gate_and_reaches_shadow(monkeypatch: pytest.MonkeyPatch) -> None:
    readonly_calls: list[str] = []

    def record_readonly(sql: str, executable: str) -> None:
        readonly_calls.append(sql)

    monkeypatch.setattr(pipeline, "preflight_sql", record_readonly)
    monkeypatch.setattr(pipeline, "run_analysis", lambda _exe, sql: _envelope())
    monkeypatch.setattr(pipeline.ShadowMySQL, "start", _stop_shadow)
    outcome = pipeline.run_optimize(
        [UPDATE_SQL], make_snapshot(with_sample=True), default_database="shop", liannu_bin="liannu"
    )

    assert outcome.exit_code == 2
    assert "stop after gates" in outcome.report["env_errors"][0]  # 闸通过才到达影子启动
    assert outcome.report["input_errors"] == []
    assert readonly_calls == []  # 写语句不进只读判定闸


def test_multi_statement_analysis_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "run_analysis", lambda _exe, sql: _envelope(statement_count=2))
    monkeypatch.setattr(pipeline.ShadowMySQL, "start", _must_not_start_shadow)
    outcome = pipeline.run_optimize(
        [UPDATE_SQL], make_snapshot(with_sample=True), default_database="shop", liannu_bin="liannu"
    )

    assert outcome.exit_code == 2
    assert any("single statement" in e for e in outcome.report["input_errors"])


def test_missing_write_target_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "run_analysis", lambda _exe, sql: _envelope(write_tables=[]))
    monkeypatch.setattr(pipeline.ShadowMySQL, "start", _must_not_start_shadow)
    outcome = pipeline.run_optimize(
        [UPDATE_SQL], make_snapshot(with_sample=True), default_database="shop", liannu_bin="liannu"
    )

    assert outcome.exit_code == 2
    assert any("write target" in e for e in outcome.report["input_errors"])


def test_delete_target_in_read_tables_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """引擎画像事实：DELETE 的目标表在 read_tables（读出再删），结构闸应放行。"""
    monkeypatch.setattr(pipeline, "run_analysis", lambda _exe, sql: _envelope(write_tables=[], read_tables=["orders"]))
    monkeypatch.setattr(pipeline.ShadowMySQL, "start", _stop_shadow)
    outcome = pipeline.run_optimize(
        ["DELETE FROM orders WHERE user_id = 1"],
        make_snapshot(with_sample=True),
        default_database="shop",
        liannu_bin="liannu",
    )

    assert outcome.exit_code == 2
    assert "stop after gates" in outcome.report["env_errors"][0]  # DELETE 过闸到达影子启动
    assert outcome.report["input_errors"] == []


def test_analysis_unavailable_is_env_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(_exe: str, sql: str) -> dict[str, Any]:
        raise LiannuInvocationError("cannot run Liannu executable 'liannu'")

    monkeypatch.setattr(pipeline, "run_analysis", unavailable)
    monkeypatch.setattr(pipeline.ShadowMySQL, "start", _must_not_start_shadow)
    outcome = pipeline.run_optimize(
        [UPDATE_SQL], make_snapshot(with_sample=True), default_database="shop", liannu_bin="liannu"
    )

    assert outcome.exit_code == 2
    assert any("Liannu analysis failed" in e for e in outcome.report["env_errors"])


def test_gates_stay_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_analysis(_exe: str, sql: str) -> dict[str, Any]:
        pytest.fail("structural gate must stay opt-in")

    def fail_preflight(sql: str, executable: str) -> None:
        pytest.fail("readonly gate must stay opt-in")

    monkeypatch.setattr(pipeline, "run_analysis", fail_analysis)
    monkeypatch.setattr(pipeline, "preflight_sql", fail_preflight)
    monkeypatch.setattr(pipeline.ShadowMySQL, "start", _stop_shadow)
    outcome = pipeline.run_optimize([UPDATE_SQL], make_snapshot(with_sample=True), default_database="shop")

    assert outcome.exit_code == 2
    assert "stop after gates" in outcome.report["env_errors"][0]


def test_select_gate_order_preflight_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """SELECT 先过只读判定闸；被拦截时不再调用 analyze。"""
    analysis_calls: list[str] = []

    def blocked(sql: str, executable: str) -> None:
        raise preflight.LiannuPreflightBlockedError("FORBIDDEN_FUNC: LOAD_FILE")

    def record_analysis(_exe: str, sql: str) -> dict[str, Any]:
        analysis_calls.append(sql)
        return _envelope()

    monkeypatch.setattr(pipeline, "preflight_sql", blocked)
    monkeypatch.setattr(pipeline, "run_analysis", record_analysis)
    monkeypatch.setattr(pipeline.ShadowMySQL, "start", _must_not_start_shadow)
    outcome = pipeline.run_optimize(
        ["SELECT LOAD_FILE('/x') FROM orders"],
        make_snapshot(with_sample=True),
        default_database="shop",
        liannu_bin="liannu",
    )

    assert outcome.exit_code == 2
    assert "FORBIDDEN_FUNC" in outcome.report["input_errors"][0]
    assert analysis_calls == []


# ── advisory 与计划分析并入（证据级） ────────────────────────────────


def _measure(
    monkeypatch: pytest.MonkeyPatch,
    *,
    liannu_bin: str | None = "liannu",
    external: dict[str, Any] | None = None,
    plan_report: dict[str, Any] | None = None,
    plan_error: Exception | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    analysis = analyze_statement("SELECT * FROM orders WHERE user_id = 1", "shop")
    monkeypatch.setattr(
        pipeline,
        "explain_json_with_text",
        lambda conn, sql: (ExplainPlan(42.0, []), '{"query_block": {}}'),
    )
    monkeypatch.setattr(pipeline, "explain_json", lambda conn, sql: ExplainPlan(42.0, []))
    monkeypatch.setattr(pipeline, "_reference_actual_ms", lambda conn, analysis: None)
    monkeypatch.setattr(pipeline, "fetch_candidates", lambda *args, **kwargs: [])

    def fake_plan(_exe: str, payload: str, *, plan_format: str) -> dict[str, Any]:
        if plan_error is not None:
            raise plan_error
        return plan_report or {"status": "PASS", "completeness": "complete", "findings": [], "nodes": []}

    monkeypatch.setattr(pipeline, "run_plan_analysis", fake_plan)
    state = external if external is not None else pipeline._new_external_state("mysql-json-v2")
    report = pipeline._measure_statement(
        conn=None,
        position=1,
        analysis=analysis,
        tables_map={"shop": {}},
        schema_summary=[],
        advisor_config=None,
        index_count_limit=10,
        advisor_dropped=[],
        liannu_bin=liannu_bin,
        external=state,
    )
    return report, state


def test_advisory_findings_merged_with_source(monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = _envelope(
        advisories=[{"rule": "PERF.002", "level": "warning", "message": "no row limit"}],
        skipped=[{"rule": "SEM.001", "missing": "catalog"}],
    )
    external = pipeline._new_external_state("mysql-json-v2")
    external["advisory_by_position"][1] = pipeline._advisory_findings(envelope)
    merge_skipped_rules(envelope, external["skipped_rules"])
    report, state = _measure(monkeypatch, external=external)

    advisory = [f for f in report["findings"] if f.get("source") == "advisory"]
    assert advisory == [{"code": "PERF.002", "message": "no row limit", "source": "advisory", "level": "warning"}]
    assert state["skipped_rules"] == ["SEM.001（缺 catalog）"]


def test_plan_findings_merged_and_degradation_disclosed(monkeypatch: pytest.MonkeyPatch) -> None:
    report, _state = _measure(
        monkeypatch,
        plan_report={
            "status": "PASS",
            "completeness": "complete",
            "findings": [{"rule": "PLAN.001", "message": "full table scan"}],
            "nodes": [],
        },
    )
    plan_findings = [f for f in report["findings"] if f.get("source") == "plan"]
    assert plan_findings == [{"code": "PLAN.001", "message": "full table scan", "source": "plan"}]

    report2, state2 = _measure(monkeypatch, plan_error=LiannuInvocationError("timed out"))
    assert [f for f in report2["findings"] if f.get("source") == "plan"] == []
    assert state2["plan_degraded"] and "timed out" in state2["plan_degraded"][0]["reason"]


def test_unconfigured_measure_has_no_external_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    report, _state = _measure(monkeypatch, liannu_bin=None)
    assert all(f.get("source") not in {"advisory", "plan"} for f in report["findings"])


# ── AI 改写候选预检 ──────────────────────────────────────────────────


def _rewrite_suggestion() -> dict[str, Any]:
    return {
        "source": "ai",
        "kind": "rewrite",
        "content": "SELECT id FROM orders WHERE user_id = 1",
        "columns": [],
        "table": "",
        "database": None,
        "reason_label": "AI 改写",
    }


class TestRewriteCandidatePreflight:
    def test_blocked_rewrite_dropped_with_reason(self, monkeypatch: pytest.MonkeyPatch) -> None:
        explain_calls: list[str] = []
        monkeypatch.setattr(pipeline, "explain_json", lambda conn, sql: explain_calls.append(sql))
        monkeypatch.setattr(
            pipeline,
            "preflight_sql",
            lambda sql, _exe: (_ for _ in ()).throw(LiannuPreflightBlockedError("FORBIDDEN_FUNC: LOAD_FILE")),
        )
        dropped: list[str] = []
        kept, env_failed = pipeline._gate_rewrite_candidates(
            [_rewrite_suggestion()], liannu_bin="liannu", advisor_dropped=dropped
        )

        assert kept == []
        assert env_failed == {}
        assert dropped and "FORBIDDEN_FUNC" in dropped[0]
        assert explain_calls == []  # 被拦截的改写不进影子实证

    def test_env_failure_marks_unverified(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def env_fail(sql: str, executable: str) -> None:
            raise LiannuPreflightError("Liannu timed out after 5s")

        monkeypatch.setattr(pipeline, "preflight_sql", env_fail)
        suggestion = _rewrite_suggestion()
        kept, env_failed = pipeline._gate_rewrite_candidates([suggestion], liannu_bin="liannu", advisor_dropped=[])

        assert env_failed != {}
        assert "timed out" in env_failed[suggestion["content"]]
        assert kept == [suggestion]

    def test_unconfigured_gates_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(sql: str, executable: str) -> None:
            pytest.fail("rewrite gate must stay opt-in")

        monkeypatch.setattr(pipeline, "preflight_sql", fail)
        suggestion = _rewrite_suggestion()
        kept, env_failed = pipeline._gate_rewrite_candidates([suggestion], liannu_bin=None, advisor_dropped=[])

        assert kept == [suggestion]
        assert env_failed == {}


class TestFindingShape:
    def test_builtin_findings_carry_source_field(self) -> None:
        """findings 统一形状：内置命中带 source=builtin，证据级条目带 advisory/plan。"""
        from modou.optimize.candidates import FINDING_SOURCE_BUILTIN, Finding

        assert FINDING_SOURCE_BUILTIN == "builtin"
        f = Finding("OR_CONDITION", "msg")
        assert f.source == "builtin"
        assert f.level is None
