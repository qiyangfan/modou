"""确定性地汇总漂移、未用索引和慢日志报告，供跨信号分析使用。

校验每份报告的类型；摘要不调用 AI，退出码取输入报告中的最严重档。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, overload

from modou.exitcode import EXIT_ERROR, EXIT_FINDINGS, EXIT_OK
from modou.patrol.unused_indexes import (
    STATUS_CONFIRMED_UNUSED,
    STATUS_INSUFFICIENT_DATA,
    STATUS_LOW_USE,
)
from modou.reportcommon import REPORT_VERSION

_KIND_BY_SIGNAL = {
    "drift": "patrol_drift",
    "unused": "patrol_unused_indexes",
    "slowlog": "patrol_slowlog",
}

_MAX_OBJECTS = 20
_MAX_TOP = 3


class SummaryInputError(Exception):
    """输入不可读、缺信号或 report_kind 错位，映射退出码 2。"""


def load_report_file(path: str | Path, signal: str) -> dict[str, Any]:
    """读取单份报告 JSON，并保证顶层是对象，供 CLI 与 MCP 共用。"""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SummaryInputError(f"cannot load {signal} report: {exc}") from exc
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SummaryInputError(f"cannot load {signal} report: {exc}") from exc
    if not isinstance(loaded, dict):
        raise SummaryInputError(f"{signal} report must be a JSON object")
    return loaded


def summarize_reports(
    drift: dict[str, Any] | None,
    unused: dict[str, Any] | None,
    slowlog: dict[str, Any] | None,
    *,
    inputs: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """聚合巡检报告；类型或字段形状错误时抛出 ``SummaryInputError``。"""
    loaded = {"drift": drift, "unused": unused, "slowlog": slowlog}
    if all(report is None for report in loaded.values()):
        raise SummaryInputError("at least one of --drift/--unused/--slowlog is required")
    for signal, report in loaded.items():
        if report is None:
            continue
        if not isinstance(report, dict):
            raise SummaryInputError(f"{signal} report must be a JSON object")
        if report.get("report_kind") != _KIND_BY_SIGNAL[signal]:
            raise SummaryInputError(
                f"{signal} slot expects report_kind={_KIND_BY_SIGNAL[signal]!r}, got {report.get('report_kind')!r}"
            )

    signals: dict[str, Any] = {}
    if drift is not None:
        summary = _section(drift, "summary", dict, "drift")
        databases = _section(drift, "databases", dict, "drift")
        signals["drift"] = {
            "exit_code": _exit_code(drift, "drift"),
            "added": summary.get("added", 0),
            "removed": summary.get("removed", 0),
            "changed": summary.get("changed", 0),
            "objects": [
                {
                    "database": db_name,
                    "object_type": conclusion.get("object_type"),
                    "object_name": conclusion.get("object_name"),
                    "category": conclusion.get("category"),
                }
                for db_name, conclusions in databases.items()
                if isinstance(conclusions, list)
                for conclusion in conclusions
                if isinstance(conclusion, dict)
            ][:_MAX_OBJECTS],
        }
    if unused is not None:
        usages = _section(unused, "usages", list, "unused")
        redundancies = _section(unused, "redundancies", list, "unused")
        usage_items = [u for u in usages if isinstance(u, dict)]
        signals["unused"] = {
            "exit_code": _exit_code(unused, "unused"),
            "uptime_seconds": unused.get("uptime_seconds"),
            "observe_days": unused.get("observe_days"),
            "confirmed_unused": sum(1 for u in usage_items if u.get("status") == STATUS_CONFIRMED_UNUSED),
            "low_use": sum(1 for u in usage_items if u.get("status") == STATUS_LOW_USE),
            "insufficient_data": sum(1 for u in usage_items if u.get("status") == STATUS_INSUFFICIENT_DATA),
            "redundant": len(redundancies),
            "items": [
                {
                    "database": u.get("database"),
                    "table": u.get("table"),
                    "index": u.get("index_name"),
                    "status": u.get("status"),
                }
                for u in usage_items
            ][:_MAX_OBJECTS],
        }
    if slowlog is not None:
        top = _section(slowlog, "top", list, "slowlog")
        top_items = [a for a in top if isinstance(a, dict)]
        signals["slowlog"] = {
            "exit_code": _exit_code(slowlog, "slowlog"),
            "entries_parsed": slowlog.get("entries_parsed", 0),
            "fingerprints": len(top_items),
            "top": [
                {
                    "fingerprint": agg.get("fingerprint"),
                    "count": agg.get("count"),
                    "query_time_total": agg.get("query_time_total"),
                    "rows_examined_total": agg.get("rows_examined_total"),
                }
                for agg in top_items
            ][:_MAX_TOP],
        }

    exit_codes = [int(signal["exit_code"]) for signal in signals.values()]
    # 取输入报告最严重档：2=有环境错误，1=有发现，0=无发现
    summary_exit = (
        EXIT_ERROR
        if any(code >= EXIT_ERROR for code in exit_codes)
        else (EXIT_FINDINGS if any(code >= EXIT_FINDINGS for code in exit_codes) else EXIT_OK)
    )
    return {
        "report_kind": "patrol_summary",
        "report_version": REPORT_VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "exit_code": summary_exit,
        "inputs": inputs if inputs is not None else dict.fromkeys(_KIND_BY_SIGNAL),
        "signals": signals,
    }


@overload
def _section(report: dict[str, Any], key: str, expected: type[dict[str, Any]], signal: str) -> dict[str, Any]: ...


@overload
def _section(report: dict[str, Any], key: str, expected: type[list[Any]], signal: str) -> list[Any]: ...


def _section(
    report: dict[str, Any], key: str, expected: type[dict[str, Any]] | type[list[Any]], signal: str
) -> dict[str, Any] | list[Any]:
    """取报告的消费段并校验形状（缺席按空处理，类型不符 = 输入错误）。"""
    value = report.get(key)
    if value is None:
        return expected()
    if not isinstance(value, expected):
        raise SummaryInputError(f"{signal} report field {key!r} must be {expected.__name__}")
    return value


def _exit_code(report: dict[str, Any], signal: str) -> int:
    value = report.get("exit_code", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        raise SummaryInputError(f"{signal} report exit_code must be an integer, got {value!r}")
    code = int(value)
    if code not in {EXIT_OK, EXIT_FINDINGS, EXIT_ERROR}:
        raise SummaryInputError(f"{signal} report exit_code must be 0, 1, or 2, got {value!r}")
    return code


def summarize_render(report: dict[str, Any]) -> str:
    """生成人读摘要；观点区由 opinions 模块追加。"""
    lines = ["墨斗综合巡检报告", "＝" * 40]
    signals = report.get("signals") or {}
    if "drift" in signals:
        s = signals["drift"]
        lines.append(f"漂移：新增 {s['added']} · 缺失 {s['removed']} · 定义变更 {s['changed']}")
    if "unused" in signals:
        s = signals["unused"]
        lines.append(
            f"未用索引：确认未用 {s['confirmed_unused']} · 疑似低用 {s['low_use']}"
            f" · 数据不足 {s['insufficient_data']} · 冗余 {s['redundant']}"
        )
    if "slowlog" in signals:
        s = signals["slowlog"]
        lines.append(f"慢日志：解析 {s['entries_parsed']} 条，聚合 {s['fingerprints']} 个指纹")
    lines.append("")
    lines.append(f"退出码：{report['exit_code']}（0=无发现，1=存在发现，2=环境或输入错误）")
    return "\n".join(lines)
