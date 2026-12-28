"""两方结构对照内核：比较两个库清单，按维度报告新增、缺失和定义变更。

从 patrol 车道下沉到 diff 包（ADR-0011：两态等价是一等能力，结构面复用同一实现），
patrol.drift 保留再导出以维持既有调用面。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from modou.diff.render import (
    _OBJECT_CATEGORIES,
    MISSING_MARKER,
    TABLE_DIMENSIONS,
    DimensionDiff,
    _render_table_options,
    by_name,
    collapse_ddl_whitespace,
    existence_detail,
    table_options,
)
from modou.diff.render import (
    OBJECT_TYPE_LABELS as OBJECT_TYPE_LABELS,  # 再导出：equivalence/report 与 report/render 消费
)
from modou.snapshot.model import DatabaseInventory, ObjectDef, TableDef

CATEGORY_ADDED = "added"
CATEGORY_REMOVED = "removed"
CATEGORY_CHANGED = "changed"


CATEGORY_LABELS: dict[str, str] = {
    CATEGORY_ADDED: "新增",
    CATEGORY_REMOVED: "缺失",
    CATEGORY_CHANGED: "定义变更",
}


@dataclass
class DriftConclusion:
    database: str
    object_type: str
    object_name: str
    category: str
    dimensions: list[str] = field(default_factory=list)
    details: list[DimensionDiff] = field(default_factory=list)


def two_way_diff(baseline: DatabaseInventory | None, current: DatabaseInventory | None) -> list[DriftConclusion]:
    """对比单个库：基线有而当前无为缺失，反之为新增，两侧都有但维度不同为变更。"""
    if (baseline is None and current is not None and _is_empty_database(current)) or (
        current is None and baseline is not None and _is_empty_database(baseline)
    ):
        database = current or baseline
        if database is None:
            return []
        return [
            DriftConclusion(
                database=database.name,
                object_type="database",
                object_name=database.name,
                category=CATEGORY_ADDED if baseline is None else CATEGORY_REMOVED,
                dimensions=["existence"],
                details=[existence_detail(database.name, baseline is not None, current is not None)],
            )
        ]
    anchor = baseline or current
    db_name = anchor.name if anchor else "?"
    conclusions: list[DriftConclusion] = []
    for attr, object_type in _OBJECT_CATEGORIES:
        b_objects = getattr(baseline, attr) if baseline else {}
        c_objects = getattr(current, attr) if current else {}
        for name in sorted(set(b_objects) | set(c_objects)):
            b_obj, c_obj = b_objects.get(name), c_objects.get(name)
            if object_type == "table":
                conclusions.extend(_diff_table(db_name, name, b_obj, c_obj))
            else:
                conclusions.extend(_diff_definition(db_name, object_type, name, b_obj, c_obj))
    # 库级字符集与排序规则
    if baseline and current:
        sides = [
            side
            for side, b_value, c_value in (
                ("charset", baseline.charset, current.charset),
                ("collation", baseline.collation, current.collation),
            )
            if b_value != c_value
        ]
        if sides:
            conclusions.append(
                DriftConclusion(
                    database=db_name,
                    object_type="database",
                    object_name=db_name,
                    category=CATEGORY_CHANGED,
                    dimensions=sides,
                    details=[
                        DimensionDiff(
                            dimension=side,
                            path="database",
                            expected=getattr(baseline, side),
                            actual=getattr(current, side),
                        )
                        for side in sides
                    ],
                )
            )
    return conclusions


def _is_empty_database(inventory: DatabaseInventory) -> bool:
    return not any(getattr(inventory, attr) for attr, _ in _OBJECT_CATEGORIES)


def _existence_conclusion(
    db_name: str, object_type: str, name: str, b_obj: TableDef | ObjectDef | None, c_obj: TableDef | ObjectDef | None
) -> DriftConclusion:
    """一侧缺失的存在性结论： twoway 表与非表对象共用的卫语句出口。"""
    return DriftConclusion(
        database=db_name,
        object_type=object_type,
        object_name=name,
        category=CATEGORY_REMOVED if c_obj is None else CATEGORY_ADDED,
        dimensions=["existence"],
        details=[existence_detail(name, b_obj is not None, c_obj is not None)],
    )


def _diff_table(db_name: str, name: str, b_table: TableDef | None, c_table: TableDef | None) -> list[DriftConclusion]:
    if b_table is None and c_table is None:
        return []
    if b_table is None or c_table is None:
        return [_existence_conclusion(db_name, "table", name, b_table, c_table)]
    by_kind: dict[str, DriftConclusion] = {}

    def record(category: str, dimension: str, detail: DimensionDiff) -> None:
        conclusion = by_kind.get(category)
        if conclusion is None:
            conclusion = DriftConclusion(database=db_name, object_type="table", object_name=name, category=category)
            by_kind[category] = conclusion
        if dimension not in conclusion.dimensions:
            conclusion.dimensions.append(dimension)
        conclusion.details.append(detail)

    for dimension, get_items, render in TABLE_DIMENSIONS:
        b_state = by_name(get_items(b_table))
        c_state = by_name(get_items(c_table))
        for item_name in sorted(set(b_state) | set(c_state)):
            b_item, c_item = b_state.get(item_name), c_state.get(item_name)
            if b_item == c_item:
                continue
            category = CATEGORY_REMOVED if c_item is None else (CATEGORY_ADDED if b_item is None else CATEGORY_CHANGED)
            record(
                category,
                dimension,
                DimensionDiff(
                    dimension=dimension,
                    path=str(item_name),
                    expected=MISSING_MARKER if b_item is None else render(b_item),
                    actual=MISSING_MARKER if c_item is None else render(c_item),
                ),
            )

    options_b = table_options(b_table)
    options_c = table_options(c_table)
    if options_b != options_c:
        record(
            CATEGORY_CHANGED,
            "options",
            DimensionDiff(
                dimension="options",
                path="table_options",
                expected=_render_table_options(options_b),
                actual=_render_table_options(options_c),
            ),
        )
    # 固定输出顺序：缺失、新增、定义变更
    return [by_kind[k] for k in (CATEGORY_REMOVED, CATEGORY_ADDED, CATEGORY_CHANGED) if k in by_kind]


def _diff_definition(
    db_name: str, object_type: str, name: str, b_obj: ObjectDef | None, c_obj: ObjectDef | None
) -> list[DriftConclusion]:
    if b_obj is None and c_obj is None:
        return []
    if b_obj is None or c_obj is None:
        return [_existence_conclusion(db_name, object_type, name, b_obj, c_obj)]
    if collapse_ddl_whitespace(b_obj.ddl) == collapse_ddl_whitespace(c_obj.ddl):
        return []
    return [
        DriftConclusion(
            database=db_name,
            object_type=object_type,
            object_name=name,
            category=CATEGORY_CHANGED,
            dimensions=["definition"],
            details=[
                DimensionDiff(
                    dimension="definition",
                    path=name,
                    expected=collapse_ddl_whitespace(b_obj.ddl),
                    actual=collapse_ddl_whitespace(c_obj.ddl),
                )
            ],
        )
    ]
