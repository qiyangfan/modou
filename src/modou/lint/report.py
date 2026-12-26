"""lint 报告出口：中文人读文本与机读 JSON。

渲染住在 report 包（ADR-0002：业务逻辑在内核库，表面层只做参数解析与展示）；
engine.py 只保留审核逻辑本身。
"""

from __future__ import annotations

from typing import Any

from modou.lint.engine import LEVEL_ERROR, LEVEL_INFO, LEVEL_WARNING, LintResult
from modou.reportcommon import REPORT_VERSION, exit_code_footer, report_header


def render_text(result: LintResult) -> str:
    """生成中文人读报告，逐条列出命中与建议。"""
    lines: list[str] = report_header("墨斗审核报告")
    if result.engine_version:
        lines.append(f"外部审核源：engine {result.engine_version}")
        if result.external_skipped_rules:
            lines.append(f"  规则跳过（依赖缺位）：{'、'.join(result.external_skipped_rules)}")
    if not result.hits:
        lines.append("无命中：输入未触发任何已启用规则。")
    level_labels = {LEVEL_ERROR: "错误", LEVEL_WARNING: "警告", LEVEL_INFO: "提示"}
    for hit in result.hits:
        lines.append(f"  [{level_labels.get(hit.level, hit.level)}] {hit.rule_id} {hit.file}:{hit.line}")
        lines.append(f"      {hit.message}")
        lines.append(f"      建议：{hit.suggestion}")
    lines.append("")
    by_level = {
        level: sum(1 for h in result.hits if h.level == level) for level in (LEVEL_ERROR, LEVEL_WARNING, LEVEL_INFO)
    }
    lines.append(
        f"汇总：命中 {len(result.hits)} 条（错误 {by_level[LEVEL_ERROR]} · "
        f"警告 {by_level[LEVEL_WARNING]} · 提示 {by_level[LEVEL_INFO]}）"
    )
    lines.append(exit_code_footer(result.exit_code, "0=无命中，1=存在命中，2=环境或输入错误"))
    return "\n".join(lines)


def result_to_json(result: LintResult) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "report_kind": "lint",
        "report_version": REPORT_VERSION,
        "exit_code": result.exit_code,
        "summary": {
            "hits": len(result.hits),
            "error": sum(1 for h in result.hits if h.level == LEVEL_ERROR),
            "warning": sum(1 for h in result.hits if h.level == LEVEL_WARNING),
            "info": sum(1 for h in result.hits if h.level == LEVEL_INFO),
            "files": len(result.files),
        },
        "hits": [
            {
                "rule_id": h.rule_id,
                "level": h.level,
                "file": h.file,
                "line": h.line,
                "message": h.message,
                "suggestion": h.suggestion,
            }
            for h in result.hits
        ],
    }
    if result.engine_version is not None:
        payload["external"] = {
            "engine_version": result.engine_version,
            "skipped_rules": list(result.external_skipped_rules),
        }
    if result.fix is not None:
        payload["fix"] = result.fix
    return payload
