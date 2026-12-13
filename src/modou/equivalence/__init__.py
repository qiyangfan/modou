"""两态等价（compare）车道：状态解析、对照内核与报告出口。"""

from __future__ import annotations

from modou.equivalence.kernel import (
    ANCHOR_PRIMARY_KEY,
    ANCHOR_WHOLE_ROW,
    COVERAGE_COMPARED,
    COVERAGE_NOT_EXAMINED,
    NOTE_STRUCTURE_ONLY,
    SCOPE_FULL,
    SCOPE_SAMPLE,
    SOURCE_FULL,
    SOURCE_SAMPLE,
    CompareReport,
    DataCoverage,
    RowReader,
    SideRef,
    SideState,
    TableDataFinding,
    TableRows,
    compare_states,
    live_row_reader,
)
from modou.equivalence.report import (
    REPORT_KIND,
    REPORT_VERSION,
    compare_to_json,
    findings_payload,
    render_compare_text,
)
from modou.equivalence.state import load_snapshot_file, resolve_side

__all__ = [
    "ANCHOR_PRIMARY_KEY",
    "ANCHOR_WHOLE_ROW",
    "COVERAGE_COMPARED",
    "COVERAGE_NOT_EXAMINED",
    "NOTE_STRUCTURE_ONLY",
    "REPORT_KIND",
    "REPORT_VERSION",
    "SCOPE_FULL",
    "SCOPE_SAMPLE",
    "SOURCE_FULL",
    "SOURCE_SAMPLE",
    "CompareReport",
    "DataCoverage",
    "RowReader",
    "SideRef",
    "SideState",
    "TableDataFinding",
    "TableRows",
    "compare_states",
    "compare_to_json",
    "findings_payload",
    "live_row_reader",
    "load_snapshot_file",
    "render_compare_text",
    "resolve_side",
]
