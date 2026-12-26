"""两态等价报告出口：机读 JSON 与中文人读文本（report_kind = compare）。

结论粒度与 patrol_drift 一致；两侧取值键为 left/right，不复用 verify 的
expected/actual 措辞（ADR-0011：两种证明不得互相冒充）。
"""

from __future__ import annotations

from typing import Any

from modou.diff.twoway import CATEGORY_LABELS, OBJECT_TYPE_LABELS, DriftConclusion
from modou.equivalence.kernel import (
    COVERAGE_COMPARED,
    CompareReport,
    TableDataFinding,
)
from modou.reportcommon import REPORT_VERSION, exit_code_footer, report_header
from modou.textutil import one_line as _one_line

REPORT_KIND = "compare"

SCOPE_LABELS = {None: "未对照", "full": "全表逐行", "sample": "采样行对照"}


def _databases_payload(databases: dict[str, list[DriftConclusion]]) -> dict[str, list[dict[str, Any]]]:
    return {
        db_name: [
            {
                "object_type": c.object_type,
                "object_name": c.object_name,
                "category": c.category,
                "dimensions": c.dimensions,
                "details": [
                    {"dimension": d.dimension, "path": d.path, "left": d.expected, "right": d.actual} for d in c.details
                ],
            }
            for c in conclusions
        ]
        for db_name, conclusions in databases.items()
    }


def _data_payload(data: dict[str, list[TableDataFinding]]) -> dict[str, list[dict[str, Any]]]:
    return {
        db_name: [
            {
                "table": f.table,
                "scope": f.scope,
                "anchor": f.anchor,
                "rows_left": f.rows_left,
                "rows_right": f.rows_right,
                "added": f.added,
                "removed": f.removed,
                "changed": f.changed,
                "truncated": f.truncated,
                "details": list(f.details),
                "note": f.note,
            }
            for f in findings
        ]
        for db_name, findings in data.items()
    }


def compare_to_json(report: CompareReport) -> dict[str, Any]:
    """机读出口（契约见 docs/formats.md「两态等价报告」）。"""
    coverage = report.data_coverage
    return {
        "report_version": REPORT_VERSION,
        "report_kind": REPORT_KIND,
        "generated_at": report.generated_at,
        "exit_code": report.exit_code,
        "env_errors": list(report.env_errors),
        "left": {"kind": report.left.kind, "source": report.left.display},
        "right": {"kind": report.right.kind, "source": report.right.display},
        "data_coverage": {"status": coverage.status, "scope": coverage.scope, "note": coverage.note},
        "summary": {
            "structure_differences": report.structure_differences,
            "data_differences": report.data_differences,
            "databases_with_findings": len(report.databases),
        },
        "databases": _databases_payload(report.databases),
        "data": _data_payload(report.data),
    }


def findings_payload(report: CompareReport) -> dict[str, Any]:
    """databases/data 结论体（merge 验证门槛的 findings 字段复用同一形状）。"""
    return {"databases": _databases_payload(report.databases), "data": _data_payload(report.data)}


def render_compare_text(report: CompareReport) -> str:
    """中文人读报告：按库分组列结论，数据面覆盖与限定语随行可见。"""
    lines: list[str] = report_header("墨斗两态等价报告")
    lines.append(f"左态：{report.left.kind} {report.left.display}")
    lines.append(f"右态：{report.right.kind} {report.right.display}")
    coverage = report.data_coverage
    scope_label = SCOPE_LABELS.get(coverage.scope, coverage.scope or "")
    if coverage.status == COVERAGE_COMPARED:
        lines.append(f"数据面：已对照（{scope_label}{('；' + coverage.note) if coverage.note else ''}）")
    else:
        lines.append(f"数据面：未对照（{coverage.note}）")
    lines.extend(f"环境/输入错误：{error}" for error in report.env_errors)

    for db_name, conclusions in report.databases.items():
        lines.append("")
        lines.append(f"── 库 {db_name} ──")
        for conclusion in conclusions:
            _append_conclusion(conclusion, lines)
    for db_name, findings in report.data.items():
        for finding in findings:
            _append_data_finding(db_name, finding, lines)

    if not report.databases and not report.data and not report.env_errors:
        lines.append("")
        lines.append("两态在已检查维度上等价。")

    lines.append("")
    lines.append(exit_code_footer(report.exit_code, "0=等价，1=存在差异，2=环境或输入错误"))
    return "\n".join(lines)


def _append_conclusion(conclusion: DriftConclusion, lines: list[str]) -> None:
    dims = "、".join(conclusion.dimensions) if conclusion.dimensions else "-"
    type_label = OBJECT_TYPE_LABELS.get(conclusion.object_type, conclusion.object_type)
    category = CATEGORY_LABELS.get(conclusion.category, conclusion.category)
    lines.append(f"  [{category}] {type_label} `{conclusion.object_name}`（{dims}）")
    for detail in conclusion.details:
        lines.append(f"      {detail.path}: 左 {_one_line(detail.expected)}")
        lines.append(f"      {detail.path}: 右 {_one_line(detail.actual)}")


def _append_data_finding(db_name: str, finding: TableDataFinding, lines: list[str]) -> None:
    scope_label = SCOPE_LABELS.get(finding.scope, finding.scope)
    lines.append(
        f"  数据面 `{db_name}`.`{finding.table}`：增 {finding.added} 删 {finding.removed} 改 {finding.changed}"
        f"（行数 {finding.rows_left} → {finding.rows_right}；{scope_label}；锚点 {finding.anchor}）"
    )
    if finding.note:
        lines.append(f"      注：{finding.note}")
    if finding.truncated:
        lines.append(f"      明细截断：仅展示前 {len(finding.details)} 条，计数为全量口径")
