"""Liannu 只读预检适配：三态、进程错误与超时。"""

from __future__ import annotations

import json
import subprocess

import pytest

from modou.optimize.preflight import (
    LiannuPreflightBlockedError,
    LiannuPreflightError,
    preflight_sql,
)


def _result(verdict: str, *, code: int, report_code: str | None = None) -> subprocess.CompletedProcess[str]:
    report: dict[str, object] = {
        "contract_version": "2.0.0",
        "engine_version": "2.0.0",
        "dialect": "mysql",
        "dialect_tier": "certified",
        "dialect_evidence": "A",
        "statement_count": 1,
        "statements": [{"index": 0, "kind": "query", "readonly": True}],
        "tables": [],
        "verdict": verdict,
        "reason": f"{report_code}: LOAD_FILE" if report_code else "reason",
        "findings": [],
    }
    if report_code is not None:
        report["code"] = report_code
    return subprocess.CompletedProcess(
        args=["liannu"],
        returncode=code,
        stdout=json.dumps(report),
        stderr="",
    )


def test_pass_uses_json_cli_and_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((args, kwargs))
        return _result("PASS", code=0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    preflight_sql("SELECT 1", "liannu")

    assert calls[0][0] == ["liannu", "check", "--dialect", "mysql", "--format", "json"]
    assert calls[0][1]["input"] == "SELECT 1"
    assert calls[0][1]["shell"] is False


def test_blocked_report_raises_with_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: _result("BLOCKED", code=1, report_code="FORBIDDEN_FUNC"),
    )

    with pytest.raises(LiannuPreflightBlockedError, match="FORBIDDEN_FUNC") as raised:
        preflight_sql("SELECT LOAD_FILE('/etc/passwd')", "liannu")
    assert str(raised.value) == "FORBIDDEN_FUNC: LOAD_FILE"


def test_error_report_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: _result("ERROR", code=1, report_code="PARSE_ERROR"),
    )

    with pytest.raises(LiannuPreflightError, match="PARSE_ERROR"):
        preflight_sql("SELECT (", "liannu")


def test_malformed_json_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(["liannu"], 0, "not-json", ""),
    )

    with pytest.raises(LiannuPreflightError, match="invalid JSON"):
        preflight_sql("SELECT 1", "liannu")


def test_non_utf8_output_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def invalid_encoding(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(subprocess, "run", invalid_encoding)

    with pytest.raises(LiannuPreflightError, match="invalid UTF-8"):
        preflight_sql("SELECT 1", "liannu")


@pytest.mark.parametrize(
    "report",
    [
        {"verdict": "PASS"},
        {
            "contract_version": "2.0.0",
            "engine_version": "2.0.0",
            "dialect": "postgres",
            "dialect_tier": "certified",
            "dialect_evidence": "A",
            "statement_count": 1,
            "statements": [{"index": 0, "kind": "query", "readonly": True}],
            "tables": [],
            "verdict": "PASS",
            "reason": "",
            "findings": [],
        },
        {
            "contract_version": "2.0.0",
            "engine_version": "2.0.0",
            "dialect": "mysql",
            "dialect_tier": "certified",
            "dialect_evidence": "A",
            "statement_count": 1,
            "statements": [],
            "tables": [],
            "verdict": "PASS",
            "reason": "",
            "findings": [],
        },
    ],
)
def test_incomplete_or_wrong_dialect_report_fails_closed(
    monkeypatch: pytest.MonkeyPatch, report: dict[str, object]
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(["liannu"], 0, json.dumps(report), ""),
    )

    with pytest.raises(LiannuPreflightError, match="invalid JSON report"):
        preflight_sql("SELECT 1", "liannu")


def test_nonzero_exit_with_pass_report_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: _result("PASS", code=1),
    )

    with pytest.raises(LiannuPreflightError, match="exit status"):
        preflight_sql("SELECT 1", "liannu")


def test_missing_executable_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("liannu")

    monkeypatch.setattr(subprocess, "run", missing)

    with pytest.raises(LiannuPreflightError, match="cannot run"):
        preflight_sql("SELECT 1", "liannu")


def test_timeout_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def timed_out(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired("liannu", timeout=5)

    monkeypatch.setattr(subprocess, "run", timed_out)

    with pytest.raises(LiannuPreflightError, match="timed out"):
        preflight_sql("SELECT 1", "liannu")
