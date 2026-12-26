"""净效果合并报告出口：机读 JSON 与中文人读文本（report_kind = merge）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from modou.exitcode import EXIT_ERROR as EXIT_ERROR
from modou.exitcode import EXIT_FINDINGS as EXIT_FINDINGS
from modou.exitcode import EXIT_OK as EXIT_OK
from modou.reportcommon import REPORT_VERSION, exit_code_footer, report_header
from modou.textutil import one_line as _one_line

REPORT_KIND = "merge"

EXIT_GATE_FAILED = EXIT_FINDINGS


@dataclass(frozen=True)
class ChangesetSummary:
    """变更集摘要（changeset 字段的契约形状）。"""

    dir: str
    files: int
    statements: int


@dataclass(frozen=True)
class PreviousState:
    """上一状态摘要（previous 字段的契约形状）。"""

    kind: str
    source: str
    fingerprint: str


@dataclass(frozen=True)
class ArtifactSummary:
    """净效果摘要（artifact 字段的契约形状，键与 UI MergeData.artifact 对齐）。"""

    ddl_statements: int
    dml_statements: int
    databases: list[str]
    tables_created: int
    tables_altered: int
    tables_dropped: int
    objects_changed: int


@dataclass(frozen=True)
class VerificationSummary:
    """验证门槛结论摘要（verification 字段的契约形状；findings 为 None 表示无 compare 结论）。"""

    passed: bool
    structure_differences: int
    data_differences: int
    data_scope: str
    note: str
    findings: dict[str, Any] | None = None


@dataclass
class MergeReport:
    """净效果合并报告（契约见 docs/formats.md「净效果合并报告」）。"""

    generated_at: str
    exit_code: int
    env_errors: list[str] = field(default_factory=list)
    output_path: str = ""
    output_written: bool = False
    changeset: ChangesetSummary | None = None
    previous: PreviousState | None = None
    artifact: ArtifactSummary | None = None
    filtered_dml: list[dict[str, Any]] = field(default_factory=list)
    verification: VerificationSummary | None = None


def merge_to_json(report: MergeReport) -> dict[str, Any]:
    return {
        "report_version": REPORT_VERSION,
        "report_kind": REPORT_KIND,
        "generated_at": report.generated_at,
        "exit_code": report.exit_code,
        "env_errors": list(report.env_errors),
        "output": {"path": report.output_path, "written": report.output_written},
        "changeset": dict(report.changeset.__dict__) if report.changeset else {},
        "previous": dict(report.previous.__dict__) if report.previous else {},
        "artifact": dict(report.artifact.__dict__) if report.artifact else {},
        "filtered_dml": list(report.filtered_dml),
        "verification": dict(report.verification.__dict__) if report.verification else {},
    }


def render_merge_text(report: MergeReport) -> str:
    lines: list[str] = report_header("墨斗净效果合并报告")
    lines.extend(f"环境/输入错误：{error}" for error in report.env_errors)
    _append_changeset_section(report, lines)
    status = "已落盘" if report.output_written else "未落盘（验证不通过或出错）"
    lines.append(f"产物：{report.output_path}（{status}）")
    _append_artifact_section(report, lines)
    _append_verification_section(report, lines)
    lines.append("")
    lines.append(exit_code_footer(report.exit_code, "0=验证通过已落盘，1=验证不通过未落盘，2=环境或输入错误"))
    return "\n".join(lines)


def _append_changeset_section(report: MergeReport, lines: list[str]) -> None:
    if report.changeset:
        counts = f"{report.changeset.files} 文件，{report.changeset.statements} 语句"
        lines.append(f"变更集：{report.changeset.dir}（{counts}）")
    if report.previous:
        lines.append(f"上一状态：{report.previous.kind} {report.previous.source}（指纹 {report.previous.fingerprint}）")


def _append_artifact_section(report: MergeReport, lines: list[str]) -> None:
    if not report.artifact:
        return
    artifact = report.artifact
    lines.append(
        f"净效果：DDL {artifact.ddl_statements} 条，保留 DML {artifact.dml_statements} 条，"
        f"过滤 DML {len(report.filtered_dml)} 条；涉及库 {artifact.databases}"
    )
    lines.extend(
        f"  过滤 [{item['source_file']} #{item['statement_index']}]: {_one_line(item['sql'])}"
        for item in report.filtered_dml
    )


def _append_verification_section(report: MergeReport, lines: list[str]) -> None:
    verification = report.verification
    if not verification:
        return
    verdict = "通过" if verification.passed else "不通过"
    lines.append(f"── 验证门槛（种子 + 产物 ≡ 种子 + 变更集）：{verdict} ──")
    lines.append(
        f"  结构差异 {verification.structure_differences}，数据差异 {verification.data_differences}"
        f"（数据面：{verification.data_scope}）"
    )
    if verification.note:
        lines.append(f"  注：{verification.note}")
    findings = verification.findings
    if not findings:
        return
    for db_name, conclusions in (findings.get("databases") or {}).items():
        for conclusion in conclusions:
            dims = "、".join(conclusion["dimensions"]) or "-"
            lines.append(f"  [{conclusion['category']}] {db_name}.`{conclusion['object_name']}`（{dims}）")
    for db_name, data_findings in (findings.get("data") or {}).items():
        for finding in data_findings:
            counts = f"增 {finding['added']} 删 {finding['removed']} 改 {finding['changed']}"
            lines.append(f"  数据面 {db_name}.`{finding['table']}`：{counts}")
