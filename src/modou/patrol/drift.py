"""两方漂移巡检：语义是漂移（以基线为参照），对照内核由 modou.diff.twoway 承载。

内核从本模块下沉到 diff 包（ADR-0011：等价判定与漂移巡检共用同一实现）；
本模块保留巡检编排（逐库聚合）与既有再导出，调用面不变。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from modou.diff.twoway import (
    CATEGORY_ADDED,
    CATEGORY_CHANGED,
    CATEGORY_LABELS,
    CATEGORY_REMOVED,
    DriftConclusion,
    two_way_diff,
)
from modou.exitcode import EXIT_FINDINGS, EXIT_OK
from modou.snapshot.model import DatabaseInventory

__all__ = [
    "CATEGORY_ADDED",
    "CATEGORY_CHANGED",
    "CATEGORY_LABELS",
    "CATEGORY_REMOVED",
    "DriftConclusion",
    "DriftReport",
    "drift_between_snapshots",
    "two_way_diff",
]


@dataclass
class DriftReport:
    conclusions: dict[str, list[DriftConclusion]] = field(default_factory=dict)

    @property
    def exit_code(self) -> int:
        return EXIT_FINDINGS if self.conclusions else EXIT_OK

    def count(self, category: str) -> int:
        return sum(1 for items in self.conclusions.values() for c in items if c.category == category)


def drift_between_snapshots(
    baseline_databases: dict[str, DatabaseInventory],
    current_databases: dict[str, DatabaseInventory],
) -> DriftReport:
    """逐库做两方对比并按库聚合。"""
    report = DriftReport()
    for db_name in sorted(set(baseline_databases) | set(current_databases)):
        conclusions = two_way_diff(baseline_databases.get(db_name), current_databases.get(db_name))
        if conclusions:
            report.conclusions[db_name] = conclusions
    return report
