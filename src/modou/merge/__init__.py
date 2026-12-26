"""净效果合并（merge）车道：双态回放、净效果合成、等价验证门槛与报告出口。"""

from modou.merge.pipeline import MergeInputError, MergeOutcome, PreviousSpec, run_merge
from modou.merge.report import (
    EXIT_ERROR,
    EXIT_GATE_FAILED,
    EXIT_OK,
    REPORT_KIND,
    MergeReport,
    merge_to_json,
    render_merge_text,
)
from modou.merge.synthesize import FilteredDml, SynthesisResult, assemble_artifact, synthesize
from modou.reportcommon import REPORT_VERSION

__all__ = [
    "EXIT_ERROR",
    "EXIT_GATE_FAILED",
    "EXIT_OK",
    "REPORT_KIND",
    "REPORT_VERSION",
    "FilteredDml",
    "MergeInputError",
    "MergeOutcome",
    "MergeReport",
    "PreviousSpec",
    "SynthesisResult",
    "assemble_artifact",
    "merge_to_json",
    "render_merge_text",
    "run_merge",
    "synthesize",
]
