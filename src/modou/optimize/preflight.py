"""通过 Liannu CLI 对 optimize 的只读候选执行可选安全预检。

判定闸保留独立的 `check` 调用（退出码契约经实战验证）；进程调用、契约校验与
错误分类委托共享适配层 `modou.liannu`。
"""

from __future__ import annotations

from modou import liannu
from modou.liannu import LiannuInvocationError, LiannuOutputError

PREFLIGHT_TIMEOUT_SECONDS = liannu.LIANNU_TIMEOUT_SECONDS


class LiannuPreflightError(Exception):
    """Liannu 无法完成预检时抛出。"""


class LiannuPreflightBlockedError(LiannuPreflightError):
    """Liannu 明确拦截 SQL 时抛出。"""


def preflight_sql(sql: str, executable: str) -> None:
    """通过 Liannu JSON CLI 检查一条 MySQL 查询，异常表示拒绝或检查失败。"""
    try:
        run = liannu.run_json(
            executable,
            ["check", "--dialect", "mysql", "--format", "json"],
            stdin_text=sql,
            timeout=PREFLIGHT_TIMEOUT_SECONDS,
        )
    except LiannuInvocationError as exc:
        raise LiannuPreflightError(str(exc)) from exc
    except LiannuOutputError as exc:
        raise LiannuPreflightError(str(exc)) from exc

    try:
        report = liannu.validate_check_report(run.report, require_pass_single_readonly=True)
    except liannu.LiannuContractError as exc:
        raise LiannuPreflightError(str(exc)) from exc
    verdict = report["verdict"]
    if run.returncode == 0 and verdict == "PASS":
        return
    if run.returncode == 1 and verdict == "BLOCKED":
        raise LiannuPreflightBlockedError(liannu.report_diagnostic(report, verdict))
    if run.returncode == 1 and verdict == "ERROR":
        raise LiannuPreflightError(liannu.report_diagnostic(report, verdict))
    raise LiannuPreflightError(f"Liannu exit status {run.returncode} with verdict {verdict!r}")
