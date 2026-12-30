"""Liannu 共享适配层测试：进程调用、契约校验、错误分类（fail-closed）。"""

from __future__ import annotations

import json
import subprocess

import pytest

from modou.liannu import (
    LiannuContractError,
    LiannuInvocationError,
    LiannuOutputError,
    LiannuStructureError,
    check_write_structure,
    plan_format_for_series,
    run_analysis,
    run_json,
    run_plan_analysis,
    run_rules,
    run_workload,
    validate_analysis_envelope,
    validate_check_report,
    validate_plan_report,
    validate_workload,
)


def _check_report(
    verdict: str = "BLOCKED",
    *,
    contract: str = "2.0.0",
    dialect: str = "mysql",
    statement_count: int = 1,
    readonly: bool = False,
    engine: str = "3.0.0",
    dialect_evidence: str = "A",
) -> dict[str, object]:
    report: dict[str, object] = {
        "contract_version": contract,
        "engine_version": engine,
        "dialect": dialect,
        "dialect_tier": "certified",
        "dialect_evidence": dialect_evidence,
        "statement_count": statement_count,
        "statements": [
            {"index": i, "kind": "query" if readonly else "update", "readonly": readonly}
            for i in range(statement_count)
        ],
        "tables": [],
        "verdict": verdict,
        "reason": "reason",
        "findings": [],
    }
    if contract.startswith("3."):
        report.pop("dialect_tier")
    return report


def _envelope(
    *,
    verdict: str = "BLOCKED",
    write_tables: list[str] | None = None,
    advisories: list[dict[str, object]] | None = None,
    skipped: list[dict[str, object]] | None = None,
    statement_count: int = 1,
) -> dict[str, object]:
    return {
        "report": _check_report(verdict, statement_count=statement_count),
        "semantic": [],
        "advisory": {"advisories": advisories or [], "skipped_rules": skipped or []},
        "lineage": {"edges": []},
        "profile": {"read_tables": [], "write_tables": write_tables if write_tables is not None else ["orders"]},
    }


def _completed(payload: str, code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["liannu"], code, payload, "")


# ── 进程调用 ──────────────────────────────────────────────────────────


def test_run_json_returns_parsed_report(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((args, kwargs))
        return _completed(json.dumps({"ok": 1}), code=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    run = run_json("liannu", ["check", "--format", "json"], stdin_text="SELECT 1")

    assert run.returncode == 0
    assert run.report == {"ok": 1}
    assert calls[0][0] == ["liannu", "check", "--format", "json"]
    assert calls[0][1]["input"] == "SELECT 1"
    assert calls[0][1]["shell"] is False


def test_run_json_missing_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("liannu")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(LiannuInvocationError, match="cannot run"):
        run_json("liannu", ["check"], stdin_text="")


def test_run_json_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def timed_out(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired("liannu", timeout=5)

    monkeypatch.setattr(subprocess, "run", timed_out)
    with pytest.raises(LiannuInvocationError, match="timed out"):
        run_json("liannu", ["check"], stdin_text="")


def test_run_json_invalid_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    def invalid_encoding(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(subprocess, "run", invalid_encoding)
    with pytest.raises(LiannuInvocationError, match="invalid UTF-8"):
        run_json("liannu", ["check"], stdin_text="")


def test_run_json_os_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def permission_denied(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise PermissionError("denied")

    monkeypatch.setattr(subprocess, "run", permission_denied)
    with pytest.raises(LiannuInvocationError, match="cannot run"):
        run_json("liannu", ["check"], stdin_text="")


def test_run_json_malformed_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed("not-json"))
    with pytest.raises(LiannuOutputError, match="invalid JSON"):
        run_json("liannu", ["check"], stdin_text="")


# ── 判定报告契约 ──────────────────────────────────────────────────────


def test_valid_check_report_passes() -> None:
    report = validate_check_report(_check_report("PASS", readonly=True), require_pass_single_readonly=True)
    assert report["verdict"] == "PASS"


@pytest.mark.parametrize("contract", ["2.0.0", "3.0.0"])
@pytest.mark.parametrize("evidence", ["A", "B"])
def test_supported_check_report_contracts_pass(contract: str, evidence: str) -> None:
    report = validate_check_report(_check_report("PASS", readonly=True, contract=contract, dialect_evidence=evidence))
    assert report["contract_version"] == contract


def test_check_report_unknown_extra_fields_allowed() -> None:
    report = _check_report("PASS", readonly=True)
    report["resolved"] = {"tables": []}  # 3.0.0 新增字段对既有校验不可见
    report["catalog_digest"] = "abc"
    validate_check_report(report, require_pass_single_readonly=True)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"contract": "4.0.0"},
        {"dialect": "postgres"},
        {"statement_count": 2},
    ],
)
def test_check_report_contract_violations_fail_closed(kwargs: dict[str, object]) -> None:
    with pytest.raises(LiannuContractError, match="invalid JSON report"):
        validate_check_report(_check_report("PASS", readonly=True, **kwargs), require_pass_single_readonly=True)


def test_check_report_version_two_requires_dialect_tier() -> None:
    report = _check_report("PASS", readonly=True)
    del report["dialect_tier"]

    with pytest.raises(LiannuContractError, match="invalid JSON report"):
        validate_check_report(report)


@pytest.mark.parametrize("evidence", ["C", "", "a"])
def test_check_report_rejects_unsupported_dialect_evidence(evidence: str) -> None:
    with pytest.raises(LiannuContractError, match="invalid JSON report"):
        validate_check_report(_check_report("PASS", readonly=True, contract="3.0.0", dialect_evidence=evidence))


def test_check_report_version_three_does_not_require_dialect_tier() -> None:
    report = _check_report("PASS", readonly=True, contract="3.0.0")

    assert "dialect_tier" not in report
    assert validate_check_report(report)["contract_version"] == "3.0.0"


def test_check_report_pass_with_multiple_statements_fails() -> None:
    report = _check_report("PASS", readonly=True, statement_count=2)
    with pytest.raises(LiannuContractError, match="invalid JSON report"):
        validate_check_report(report, require_pass_single_readonly=True)


def test_check_report_missing_fields_fail() -> None:
    report = {"verdict": "PASS"}
    with pytest.raises(LiannuContractError, match="invalid JSON report"):
        validate_check_report(report)


def test_check_report_non_dict_fails() -> None:
    with pytest.raises(LiannuContractError, match="invalid JSON report"):
        validate_check_report([1, 2])


@pytest.mark.parametrize("verdict", [[], {}])
def test_check_report_unhashable_verdict_fails_closed(verdict: object) -> None:
    report = _check_report()
    report["verdict"] = verdict

    with pytest.raises(LiannuContractError, match="invalid JSON report"):
        validate_check_report(report)


# ── analyze 信封与写路径结构闸 ────────────────────────────────────────


def test_valid_envelope_passes() -> None:
    envelope = validate_analysis_envelope(_envelope(verdict="BLOCKED", write_tables=["orders"]))
    assert envelope["profile"]["write_tables"] == ["orders"]


def test_envelope_missing_key_fails() -> None:
    envelope = _envelope()
    del envelope["profile"]
    with pytest.raises(LiannuContractError, match="invalid analysis envelope"):
        validate_analysis_envelope(envelope)


def test_envelope_malformed_advisory_fails() -> None:
    envelope = _envelope()
    envelope["advisory"] = {"advisories": "nope"}
    with pytest.raises(LiannuContractError, match="invalid analysis envelope"):
        validate_analysis_envelope(envelope)


@pytest.mark.parametrize("field", ["advisories", "skipped_rules"])
def test_envelope_rejects_non_object_advisory_items(field: str) -> None:
    envelope = _envelope()
    envelope["advisory"][field] = [None]

    with pytest.raises(LiannuContractError, match="invalid analysis envelope"):
        validate_analysis_envelope(envelope)


@pytest.mark.parametrize(
    ("field", "item"),
    [
        ("advisories", {}),
        ("advisories", {"rule": "R", "level": 3, "message": "bad level"}),
        ("skipped_rules", {}),
        ("skipped_rules", {"rule": "R", "missing": None}),
    ],
)
def test_envelope_rejects_malformed_advisory_fields(field: str, item: dict[str, object]) -> None:
    envelope = _envelope()
    envelope["advisory"][field] = [item]

    with pytest.raises(LiannuContractError, match="invalid analysis envelope"):
        validate_analysis_envelope(envelope)


def test_envelope_malformed_profile_fails() -> None:
    envelope = _envelope()
    envelope["profile"] = {"write_tables": None}
    with pytest.raises(LiannuContractError, match="invalid analysis envelope"):
        validate_analysis_envelope(envelope)


def test_envelope_rejects_non_string_profile_tables() -> None:
    envelope = _envelope()
    envelope["profile"]["write_tables"] = [{}]

    with pytest.raises(LiannuContractError, match="invalid analysis envelope"):
        validate_analysis_envelope(envelope)


def test_write_gate_passes_single_write() -> None:
    target = check_write_structure(_envelope(verdict="BLOCKED", write_tables=["orders"]))
    assert target == "orders"


def test_write_gate_rejects_multi_statement() -> None:
    with pytest.raises(LiannuStructureError, match="single statement"):
        check_write_structure(_envelope(statement_count=2))


def test_write_gate_rejects_missing_write_target() -> None:
    with pytest.raises(LiannuStructureError, match="write target"):
        check_write_structure(_envelope(write_tables=[]))


# ── analyze / explain 编排 ───────────────────────────────────────────


def test_run_analysis_returns_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((args, kwargs))
        return _completed(json.dumps(_envelope()), code=1)

    monkeypatch.setattr(subprocess, "run", fake_run)
    envelope = run_analysis("liannu", "UPDATE t SET a = 1")

    assert calls[0][0] == ["liannu", "analyze", "--dialect", "mysql", "--format", "json"]
    assert calls[0][1]["input"] == "UPDATE t SET a = 1"
    assert envelope["report"]["verdict"] == "BLOCKED"


def test_run_analysis_rejects_usage_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(json.dumps(_envelope()), code=2))
    with pytest.raises(LiannuContractError, match="exit status"):
        run_analysis("liannu", "UPDATE t SET a = 1")


def test_run_analysis_rejects_invalid_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(json.dumps({"report": {}})))
    with pytest.raises(LiannuContractError, match="invalid analysis envelope"):
        run_analysis("liannu", "SELECT 1")


def test_run_plan_analysis_passes_payload_via_temp_file(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["args"] = args
        plan_file = args[args.index("--plan-file") + 1]
        import pathlib

        captured["payload"] = pathlib.Path(plan_file).read_text(encoding="utf-8")
        captured["plan_file"] = plan_file
        return _completed(json.dumps({"status": "PASS", "completeness": "complete", "findings": [], "nodes": []}))

    monkeypatch.setattr(subprocess, "run", fake_run)
    report = run_plan_analysis("liannu", '{"query_block": {}}', plan_format="mysql-json-v2")

    assert report["status"] == "PASS"
    assert captured["payload"] == '{"query_block": {}}'
    assert "--plan-format" in captured["args"] and "mysql-json-v2" in captured["args"]
    import os

    assert not os.path.exists(str(captured["plan_file"]))  # 临时文件用完即删


def test_run_plan_analysis_rejects_malformed_report(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(json.dumps({"status": "WEIRD"})))
    with pytest.raises(LiannuContractError, match="invalid plan analysis"):
        run_plan_analysis("liannu", "{}", plan_format="mysql-json-v2")


def test_run_plan_analysis_rejects_nonzero_exit_with_valid_report(monkeypatch: pytest.MonkeyPatch) -> None:
    report = {"status": "PASS", "completeness": "complete", "findings": [], "nodes": []}
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(json.dumps(report), code=2))

    with pytest.raises(LiannuContractError, match="exit status 2"):
        run_plan_analysis("liannu", "{}", plan_format="mysql-json-v2")


@pytest.mark.parametrize(
    "report",
    [
        {"status": [], "findings": [], "nodes": []},
        {"status": "PASS", "findings": [None], "nodes": []},
    ],
)
def test_plan_report_malformed_values_fail_closed(report: dict[str, object]) -> None:
    with pytest.raises(LiannuContractError, match="invalid plan analysis"):
        validate_plan_report(report)


def test_plan_report_error_status_fails_closed() -> None:
    with pytest.raises(LiannuContractError, match="ERROR status"):
        validate_plan_report({"status": "ERROR", "findings": [], "nodes": []})


@pytest.mark.parametrize(
    "report",
    [
        {"status": {}, "findings": [], "record_count": 0},
        {"status": "PASS", "findings": [None], "record_count": 0},
        {"status": "PASS", "findings": [], "record_count": True},
    ],
)
def test_workload_report_malformed_values_fail_closed(report: dict[str, object]) -> None:
    with pytest.raises(LiannuContractError, match="invalid workload analysis"):
        validate_workload(report)


def test_run_rules_rejects_non_object_items(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed("[null]"))

    with pytest.raises(LiannuContractError, match="invalid rules list"):
        run_rules("liannu")


def test_run_rules_rejects_nonzero_exit_with_valid_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed('[{"id":"R001"}]', code=2))

    with pytest.raises(LiannuContractError, match="exit status 2"):
        run_rules("liannu")


@pytest.mark.parametrize(
    "report",
    [
        {"status": "ERROR", "findings": [], "record_count": 0},
        {"status": "PASS", "findings": [], "record_count": 0},
    ],
)
def test_run_workload_fails_on_error_status_or_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch, report: dict[str, object]
) -> None:
    code = 2 if report["status"] == "PASS" else 0
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _completed(json.dumps(report), code=code))

    with pytest.raises(LiannuContractError):
        run_workload("liannu", {})


def test_plan_format_for_series() -> None:
    assert plan_format_for_series("5.7") == "mysql-json-v1"
    assert plan_format_for_series("8.0") == "mysql-json-v2"
    assert plan_format_for_series("8.4") == "mysql-json-v2"
