"""Liannu 外部 SQL 安全引擎共享适配层。

仅经 CLI 子进程面接入：外部引擎十入口对同一输入逐字节一致，CLI 面无信息损失，
且不向核心引入任何 Python 依赖。本模块只做三件事：进程调用封装（列表参数、
stdin、无 shell、有界超时）、JSON 契约校验（fail-closed）、错误分类
（环境不可用 / 输出不可解析 / 契约不符 / 明确拦截 / 结构不满足）。

契约口径：`contract_version` 支持主版本 2 与 3，必需字段做子集校验；新增可选字段
（如 3.0.0 的 resolved / catalog_digest）对本层不可见。任何契约不符都按
「检查无法完成」处理，方向永远倒向安全一侧。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Any

LIANNU_TIMEOUT_SECONDS = 5

VERDICTS = frozenset({"PASS", "BLOCKED", "ERROR"})
PLAN_STATUSES = frozenset({"PASS", "BLOCKED", "ERROR"})
SUPPORTED_REPORT_MAJORS = frozenset({"2", "3"})
DIALECT_EVIDENCE = frozenset({"A", "B"})
ANALYSIS_ENVELOPE_KEYS = frozenset({"report", "semantic", "advisory", "lineage", "profile"})

CHECK_REQUIRED_FIELDS = frozenset(
    {
        "contract_version",
        "engine_version",
        "dialect",
        "dialect_evidence",
        "statement_count",
        "statements",
        "tables",
        "verdict",
        "reason",
        "findings",
    }
)

_INVALID_CHECK_REPORT = "Liannu returned invalid JSON report"
_INVALID_ANALYSIS_ENVELOPE = "Liannu returned invalid analysis envelope"


def _is_dict_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value)


def _is_name_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def _has_text_fields(value: dict[str, Any], fields: tuple[str, ...]) -> bool:
    return all(isinstance(value.get(field), str) and value[field].strip() for field in fields)


class LiannuInvocationError(Exception):
    """外部引擎无法执行、超时或返回非 UTF-8 输出（环境错误）。"""


class LiannuOutputError(Exception):
    """外部引擎返回无法解析的输出（环境错误）。"""


class LiannuContractError(ValueError):
    """外部引擎输出不满足已知契约（fail-closed，按环境错误处理）。"""


class LiannuStructureError(Exception):
    """语句结构不满足闸门要求（多语句 / 写目标不可识别；属输入错误）。"""


# 环境错误三元组：调用方统一按「Liannu 不可用」处理的异常集合，各消费方 except 此元组。
LIANNU_UNAVAILABLE: tuple[type[Exception], ...] = (LiannuInvocationError, LiannuOutputError, LiannuContractError)


@dataclass
class LiannuRun:
    """一次外部引擎 JSON 子命令调用的结果。"""

    returncode: int
    report: dict[str, Any]


@dataclass
class LiannuTextRun:
    """一次外部引擎文本子命令调用的结果（fix 等）。"""

    returncode: int
    stdout: str
    stderr: str


def _require_exit_status(run: LiannuRun | LiannuTextRun, command: str, allowed: tuple[int, ...] = (0,)) -> None:
    if run.returncode not in allowed:
        raise LiannuContractError(f"Liannu exit status {run.returncode} with {command} output")


def _run_subprocess(
    executable: str,
    args: list[str],
    *,
    stdin_text: str,
    timeout: int,
) -> subprocess.CompletedProcess[str]:
    """以列表参数运行外部引擎子命令；进程与编码失败统一抛 LiannuInvocationError。"""
    command = [executable, *args]
    try:
        return subprocess.run(  # noqa: S603  参数为列表且 shell=False，无注入面
            command,
            input=stdin_text,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=timeout,
            check=False,
            shell=False,
        )
    except FileNotFoundError as exc:
        raise LiannuInvocationError(f"cannot run Liannu executable {executable!r}") from exc
    except subprocess.TimeoutExpired as exc:
        raise LiannuInvocationError(f"Liannu timed out after {timeout}s") from exc
    except UnicodeDecodeError as exc:
        raise LiannuInvocationError("Liannu returned invalid UTF-8 output") from exc
    except OSError as exc:
        raise LiannuInvocationError(f"cannot run Liannu executable: {exc}") from exc


def run_json(
    executable: str,
    args: list[str],
    *,
    stdin_text: str,
    timeout: int = LIANNU_TIMEOUT_SECONDS,
) -> LiannuRun:
    """以列表参数运行外部引擎 JSON 子命令；进程与编码失败抛 LiannuInvocationError。"""
    completed = _run_subprocess(executable, args, stdin_text=stdin_text, timeout=timeout)
    try:
        report = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise LiannuOutputError("Liannu returned invalid JSON") from exc
    return LiannuRun(returncode=completed.returncode, report=report)


def validate_check_report(
    report: Any,
    *,
    dialect: str = "mysql",
    require_pass_single_readonly: bool = False,
) -> dict[str, Any]:
    """校验判定报告（report/2.x、3.x）：契约主版本、方言证据与结构字段。"""
    if not isinstance(report, dict) or not CHECK_REQUIRED_FIELDS.issubset(report):
        raise LiannuContractError(_INVALID_CHECK_REPORT)
    statement_count = report.get("statement_count")
    statements = report.get("statements")
    verdict = report.get("verdict")
    contract_version = report.get("contract_version")
    contract_major = contract_version.split(".", maxsplit=1)[0] if isinstance(contract_version, str) else ""
    if not (
        contract_major in SUPPORTED_REPORT_MAJORS
        and isinstance(report.get("engine_version"), str)
        and report.get("dialect") == dialect
        and (contract_major != "2" or report.get("dialect_tier") == "certified")
        and isinstance(report.get("dialect_evidence"), str)
        and report["dialect_evidence"] in DIALECT_EVIDENCE
        and isinstance(verdict, str)
        and verdict in VERDICTS
        and isinstance(report.get("reason"), str)
    ):
        raise LiannuContractError(_INVALID_CHECK_REPORT)
    if isinstance(statement_count, bool) or not isinstance(statement_count, int) or statement_count < 0:
        raise LiannuContractError(_INVALID_CHECK_REPORT)
    if not isinstance(statements, list) or len(statements) != statement_count:
        raise LiannuContractError(_INVALID_CHECK_REPORT)
    if not isinstance(report.get("tables"), list) or not isinstance(report.get("findings"), list):
        raise LiannuContractError(_INVALID_CHECK_REPORT)
    if (
        require_pass_single_readonly
        and verdict == "PASS"
        and (statement_count != 1 or not isinstance(statements[0], dict) or statements[0].get("readonly") is not True)
    ):
        raise LiannuContractError(_INVALID_CHECK_REPORT)
    return report


def report_diagnostic(report: dict[str, Any], verdict: str) -> str:
    """从稳定报告字段提取一行诊断。"""
    code = report.get("code")
    reason = report.get("reason")
    if code and reason and str(reason).startswith(f"{code}:"):
        return str(reason)
    parts = [str(value) for value in (code, reason) if value]
    return ": ".join(parts) if parts else f"Liannu verdict {verdict}"


def validate_analysis_envelope(report: Any, *, dialect: str = "mysql") -> dict[str, Any]:
    """校验 analyze 五键信封：判定报告 + advisory + profile 结构。"""
    if not isinstance(report, dict) or not ANALYSIS_ENVELOPE_KEYS.issubset(report):
        raise LiannuContractError(_INVALID_ANALYSIS_ENVELOPE)
    validate_check_report(report["report"], dialect=dialect, require_pass_single_readonly=False)
    advisory = report["advisory"]
    if (
        not isinstance(advisory, dict)
        or not _is_dict_list(advisory.get("advisories"))
        or not _is_dict_list(advisory.get("skipped_rules"))
        or not all(_has_text_fields(item, ("rule", "level", "message")) for item in advisory.get("advisories", []))
        or not all(_has_text_fields(item, ("rule", "missing")) for item in advisory.get("skipped_rules", []))
    ):
        raise LiannuContractError(_INVALID_ANALYSIS_ENVELOPE)
    profile = report["profile"]
    if (
        not isinstance(profile, dict)
        or not _is_name_list(profile.get("read_tables"))
        or not _is_name_list(profile.get("write_tables"))
    ):
        raise LiannuContractError(_INVALID_ANALYSIS_ENVELOPE)
    return report


def check_write_structure(envelope: dict[str, Any]) -> str:
    """写语句结构闸：单条语句、确为写语句且触表可识别，返回写目标表名。

    引擎画像事实（3.0.0 实测）：UPDATE 的目标在 `write_tables`，DELETE 的目标
    归入 `read_tables`（读出再删）；`statements[].readonly` 才是可靠写信号。
    """
    report = envelope["report"]
    if report.get("statement_count") != 1:
        raise LiannuStructureError("expected a single statement, got multiple")
    statements = report.get("statements") or []
    if not statements or not isinstance(statements[0], dict) or statements[0].get("readonly") is not False:
        raise LiannuStructureError("statement is not a write statement")
    profile = envelope["profile"]
    targets = list(profile.get("write_tables") or []) + list(profile.get("read_tables") or [])
    if not targets:
        raise LiannuStructureError("no recognizable write target")
    return str(targets[0])


def run_analysis(
    executable: str,
    sql: str,
    *,
    catalog: dict[str, Any] | None = None,
    timeout: int = LIANNU_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """单语句 analyze：返回已校验的五键信封；退出码 ≥2（用法/输入错误）按契约失败处理。

    catalog（由 snapshot/export_catalog 构建或引擎 catalog 面产物）经临时文件传递，
    用于解锁依赖 schema 的审核规则。
    """
    args = ["analyze", "--dialect", "mysql", "--format", "json"]
    catalog_path: str | None = None
    try:
        if catalog is not None:
            fd, catalog_path = tempfile.mkstemp(suffix=".json")
            with open(fd, "w", encoding="utf-8") as catalog_file:
                json.dump(catalog, catalog_file)
            args += ["--catalog", catalog_path]
        run = run_json(executable, args, stdin_text=sql, timeout=timeout)
    finally:
        if catalog_path is not None:
            with contextlib.suppress(OSError):
                os.unlink(catalog_path)
    _require_exit_status(run, "analyze", allowed=(0, 1))
    return validate_analysis_envelope(run.report)


def run_plan_analysis(
    executable: str,
    plan_payload: str,
    *,
    plan_format: str,
    timeout: int = LIANNU_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """执行计划结构分析：计划原文经临时文件传递，返回已校验的 PlanReport。"""
    fd, plan_path = tempfile.mkstemp(suffix=".json")
    try:
        with open(fd, "w", encoding="utf-8") as plan_file:
            plan_file.write(plan_payload)
        run = run_json(
            executable,
            [
                "explain",
                "--dialect",
                "mysql",
                "--plan-format",
                plan_format,
                "--plan-file",
                plan_path,
                "--source-kind",
                "estimated",
            ],
            stdin_text="",
            timeout=timeout,
        )
    finally:
        # 临时文件用完即删；删除失败不影响主流程（失败路径同样尝试清理）
        with contextlib.suppress(OSError):
            os.unlink(plan_path)
    _require_exit_status(run, "plan analysis")
    return validate_plan_report(run.report)


def validate_plan_report(report: Any) -> dict[str, Any]:
    """校验执行计划分析报告（query-plan-analysis/1）。"""
    if (
        not isinstance(report, dict)
        or not isinstance(report.get("status"), str)
        or report.get("status") not in PLAN_STATUSES
        or not _is_dict_list(report.get("findings"))
        or not isinstance(report.get("nodes"), list)
    ):
        raise LiannuContractError("Liannu returned invalid plan analysis report")
    if report["status"] == "ERROR":
        raise LiannuContractError("Liannu plan analysis returned ERROR status")
    return report


def plan_format_for_series(series: str) -> str:
    """按服务大版本选计划格式轮廓：5.x → v1，8.x 及以上 → v2。"""
    return "mysql-json-v1" if series.startswith("5") else "mysql-json-v2"


def validate_catalog(report: Any) -> dict[str, Any]:
    """校验引擎 catalog 面产物：版本与 schema 列表结构。"""
    if (
        not isinstance(report, dict)
        or not isinstance(report.get("version"), int)
        or not isinstance(report.get("schemas"), list)
    ):
        raise LiannuContractError("Liannu returned invalid catalog")
    return report


def run_rules(executable: str, *, timeout: int = LIANNU_TIMEOUT_SECONDS) -> list[dict[str, Any]]:
    """查询权威规则清单（rules --json），供跳过体系校验外部规则 id。"""
    run = run_json(executable, ["rules", "--json"], stdin_text="", timeout=timeout)
    _require_exit_status(run, "rules")
    if not isinstance(run.report, list) or not _is_dict_list(run.report):
        raise LiannuContractError("Liannu returned invalid rules list")
    return run.report


def validate_workload(report: Any) -> dict[str, Any]:
    """校验负载分析报告（workload-analysis/1）：状态与发现/计数结构。"""
    if (
        not isinstance(report, dict)
        or not isinstance(report.get("status"), str)
        or report.get("status") not in PLAN_STATUSES
        or not _is_dict_list(report.get("findings"))
        or isinstance(report.get("record_count"), bool)
        or not isinstance(report.get("record_count"), int)
        or report["record_count"] < 0
    ):
        raise LiannuContractError("Liannu returned invalid workload analysis")
    if report["status"] == "ERROR":
        raise LiannuContractError("Liannu workload analysis returned ERROR status")
    return report


def run_workload(executable: str, payload: dict[str, Any], *, timeout: int = LIANNU_TIMEOUT_SECONDS) -> dict[str, Any]:
    """负载分析：规范化观测 JSON 经临时文件传递，返回已校验的 workload-analysis/1。"""
    fd, workload_path = tempfile.mkstemp(suffix=".json")
    try:
        with open(fd, "w", encoding="utf-8") as workload_file:
            json.dump(payload, workload_file)
        run = run_json(executable, ["workload", "--file", workload_path], stdin_text="", timeout=timeout)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(workload_path)
    _require_exit_status(run, "workload analysis")
    return validate_workload(run.report)


@dataclass
class FixStats:
    """单个文件的自动修正统计。"""

    path: str
    applied: int
    rolled_back: int
    abandoned: int
    skipped_unsafe: int


@dataclass
class FixOutcome:
    """一次 fix 调用的结果：干跑 diff 与逐文件统计。"""

    diff_text: str
    stats: list[FixStats]


_FIX_SUMMARY_PATTERN = re.compile(
    r"^(?P<path>.+?): applied=(?P<applied>\d+) rolled_back=(?P<rolled_back>\d+) "
    r"abandoned=(?P<abandoned>\d+) skipped_unsafe=(?P<skipped_unsafe>\d+)\s*$"
)


def run_text(
    executable: str,
    args: list[str],
    *,
    stdin_text: str = "",
    timeout: int = LIANNU_TIMEOUT_SECONDS,
) -> LiannuTextRun:
    """以列表参数运行外部引擎文本子命令（fix 等）；进程与编码失败抛 LiannuInvocationError。"""
    completed = _run_subprocess(executable, args, stdin_text=stdin_text, timeout=timeout)
    return LiannuTextRun(returncode=completed.returncode, stdout=completed.stdout, stderr=completed.stderr)


def run_fix(
    executable: str,
    files: list[str],
    *,
    write_back: bool,
    timeout: int = LIANNU_TIMEOUT_SECONDS,
) -> FixOutcome:
    """自动修正（仅 safe 修法）：干跑输出 diff，写回模式由引擎落盘后汇报统计。"""
    if not files:
        raise ValueError("no files given to run_fix")
    args = ["fix", "--dialect", "mysql"]
    for file_path in files:
        args += ["--file", file_path]
    args.append("--fix" if write_back else "--fix-dry-run")
    run = run_text(executable, args, timeout=timeout)
    _require_exit_status(run, "fix")
    stats: list[FixStats] = []
    diff_lines: list[str] = []
    for line in run.stdout.splitlines():
        match = _FIX_SUMMARY_PATTERN.match(line)
        if match is None:
            diff_lines.append(line)
            continue
        stats.append(
            FixStats(
                path=match.group("path"),
                applied=int(match.group("applied")),
                rolled_back=int(match.group("rolled_back")),
                abandoned=int(match.group("abandoned")),
                skipped_unsafe=int(match.group("skipped_unsafe")),
            )
        )
    if not stats:
        raise ValueError("Liannu returned unparseable fix summary")
    return FixOutcome(diff_text="\n".join(diff_lines).strip("\n"), stats=stats)
