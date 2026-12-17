"""通过 Liannu CLI 对 optimize 的只读候选执行可选安全预检。"""

from __future__ import annotations

import json
import subprocess
from typing import Any

PREFLIGHT_TIMEOUT_SECONDS = 5


class LiannuPreflightError(Exception):
    """Liannu 无法完成预检时抛出。"""


class LiannuPreflightBlockedError(LiannuPreflightError):
    """Liannu 明确拦截 SQL 时抛出。"""


def preflight_sql(sql: str, executable: str) -> None:
    """通过 Liannu JSON CLI 检查一条 MySQL 查询，异常表示拒绝或检查失败。"""
    command = [executable, "check", "--dialect", "mysql", "--format", "json"]
    try:
        completed = subprocess.run(  # noqa: S603  参数为列表且 shell=False，无注入面
            command,
            input=sql,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=PREFLIGHT_TIMEOUT_SECONDS,
            check=False,
            shell=False,
        )
    except FileNotFoundError as exc:
        raise LiannuPreflightError(f"cannot run Liannu executable {executable!r}") from exc
    except subprocess.TimeoutExpired as exc:
        raise LiannuPreflightError(f"Liannu preflight timed out after {PREFLIGHT_TIMEOUT_SECONDS}s") from exc
    except UnicodeDecodeError as exc:
        raise LiannuPreflightError("Liannu returned invalid UTF-8 output") from exc
    except OSError as exc:
        raise LiannuPreflightError(f"cannot run Liannu executable: {exc}") from exc

    try:
        report = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise LiannuPreflightError("Liannu returned invalid JSON") from exc
    report = _validate_report(report)
    verdict = report["verdict"]
    if completed.returncode == 0 and verdict == "PASS":
        return
    if completed.returncode == 1 and verdict == "BLOCKED":
        raise LiannuPreflightBlockedError(_report_message(report, verdict))
    if completed.returncode == 1 and verdict == "ERROR":
        raise LiannuPreflightError(_report_message(report, verdict))
    raise LiannuPreflightError(f"Liannu exit status {completed.returncode} with verdict {verdict!r}")


def _validate_report(report: Any) -> dict[str, Any]:
    """检查 JSON 报告满足 Liannu 2.0 的 MySQL 结果契约。"""
    if not isinstance(report, dict):
        raise LiannuPreflightError("Liannu returned invalid JSON report")
    required_fields = {
        "contract_version",
        "engine_version",
        "dialect",
        "dialect_tier",
        "dialect_evidence",
        "statement_count",
        "statements",
        "tables",
        "verdict",
        "reason",
        "findings",
    }
    if not required_fields.issubset(report):
        raise LiannuPreflightError("Liannu returned invalid JSON report")
    statement_count = report.get("statement_count")
    statements = report.get("statements")
    verdict = report.get("verdict")
    if not _is_liannu_mysql_report(report):
        raise LiannuPreflightError("Liannu returned invalid JSON report")
    if isinstance(statement_count, bool) or not isinstance(statement_count, int) or statement_count < 0:
        raise LiannuPreflightError("Liannu returned invalid JSON report")
    if not isinstance(statements, list) or len(statements) != statement_count:
        raise LiannuPreflightError("Liannu returned invalid JSON report")
    if not isinstance(report.get("tables"), list) or not isinstance(report.get("findings"), list):
        raise LiannuPreflightError("Liannu returned invalid JSON report")
    if verdict == "PASS" and not _is_single_readonly_statement(statements, statement_count):
        raise LiannuPreflightError("Liannu returned invalid JSON report")
    return report


def _is_liannu_mysql_report(report: dict[str, Any]) -> bool:
    """确认版本、方言和结果字段符合 Liannu 2.0 契约。"""
    contract_version = report.get("contract_version")
    return (
        isinstance(contract_version, str)
        and contract_version.split(".", maxsplit=1)[0] == "2"
        and isinstance(report.get("engine_version"), str)
        and report.get("dialect") == "mysql"
        and report.get("dialect_tier") == "certified"
        and report.get("dialect_evidence") == "A"
        and report.get("verdict") in {"PASS", "BLOCKED", "ERROR"}
        and isinstance(report.get("reason"), str)
    )


def _is_single_readonly_statement(statements: list[Any], statement_count: int) -> bool:
    """确认 PASS 只对应一条只读语句。"""
    return statement_count == 1 and isinstance(statements[0], dict) and statements[0].get("readonly") is True


def _report_message(report: dict[str, Any], verdict: str) -> str:
    """从稳定报告字段提取一行诊断。"""
    code = report.get("code")
    reason = report.get("reason")
    if code and reason and str(reason).startswith(f"{code}:"):
        return str(reason)
    parts = [str(value) for value in (code, reason) if value]
    return ": ".join(parts) if parts else f"Liannu verdict {verdict}"
