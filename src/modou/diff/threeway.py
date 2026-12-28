"""比较基线 B、回放期望态 E 和执行后实际态 A，按结构字段维度生成结论。

E=A 为一致；E≠A 且 B=A 为漏执行；E≠A 且 B=E 为历史漂移；其他情况为错执行。
各结构化维度分别判定，再按对象和类别聚合。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

from modou.diff.render import (
    _DIMENSION_LABELS,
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
from modou.snapshot.model import (
    DatabaseInventory,
    ObjectDef,
    TableDef,
)

KIND_MISSING = "missing_execution"
KIND_WRONG = "wrong_execution"
KIND_DRIFT = "historical_drift"


class DiffInvariantError(Exception):
    """三方分类的内部不变量被破坏，属编程错误，必须向上抛出。"""


@dataclass
class ObjectConclusion:
    database: str
    object_type: str
    object_name: str
    kind: str
    dimensions: list[str] = field(default_factory=list)
    details: list[DimensionDiff] = field(default_factory=list)

    @property
    def dimension_labels(self) -> list[str]:
        return [_DIMENSION_LABELS.get(d, d) for d in self.dimensions]


def three_way_diff(
    baseline: DatabaseInventory | None,
    expected: DatabaseInventory | None,
    actual: DatabaseInventory | None,
) -> list[ObjectConclusion]:
    """对单个库做三方对比，返回全部结论（按 对象 × 类别 聚合）。"""
    if (expected is None and actual is not None and _is_empty_database(actual)) or (
        actual is None and expected is not None and _is_empty_database(expected)
    ):
        anchor = expected or baseline or actual
        db_name = anchor.name if anchor else "?"
        return [
            ObjectConclusion(
                database=db_name,
                object_type="database",
                object_name=db_name,
                kind=_classify(baseline is not None, expected is not None, actual is not None),
                dimensions=["existence"],
                details=[existence_detail(db_name, expected is not None, actual is not None)],
            )
        ]
    anchor = expected or baseline or actual
    db_name = anchor.name if anchor else "?"
    conclusions: list[ObjectConclusion] = []
    for attr, object_type in _OBJECT_CATEGORIES:
        b_objects = getattr(baseline, attr) if baseline else {}
        e_objects = getattr(expected, attr) if expected else {}
        a_objects = getattr(actual, attr) if actual else {}
        for name in sorted(set(b_objects) | set(e_objects) | set(a_objects)):
            conclusions.extend(
                _diff_object(
                    db_name,
                    object_type,
                    name,
                    b_objects.get(name),
                    e_objects.get(name),
                    a_objects.get(name),
                )
            )
    # 库级字符集/排序规则：只在期望与实际不同时产出结论；不能改用 B≠A 作为守卫
    baseline_state = (baseline.charset, baseline.collation) if baseline else None
    if expected and actual and (expected.charset, expected.collation) != (actual.charset, actual.collation):
        # 字符集与排序规则各自成维度，不合并
        sides = [
            side
            for side, e_value, a_value in (
                ("charset", expected.charset, actual.charset),
                ("collation", expected.collation, actual.collation),
            )
            if e_value != a_value
        ]
        conclusions.append(
            ObjectConclusion(
                database=db_name,
                object_type="database",
                object_name=db_name,
                kind=_classify(
                    baseline_state,
                    (expected.charset, expected.collation),
                    (actual.charset, actual.collation),
                ),
                dimensions=sides,
                details=[
                    DimensionDiff(
                        dimension=side,
                        path="database",
                        expected=side_e,
                        actual=side_a,
                    )
                    for side, side_e, side_a in (
                        ("charset", expected.charset, actual.charset),
                        ("collation", expected.collation, actual.collation),
                    )
                    if side in sides
                ],
            )
        )
    return conclusions


def _is_empty_database(inventory: DatabaseInventory) -> bool:
    return not any(getattr(inventory, attr) for attr, _ in _OBJECT_CATEGORIES)


def _diff_object(
    db_name: str,
    object_type: str,
    name: str,
    b_obj: TableDef | ObjectDef | None,
    e_obj: TableDef | ObjectDef | None,
    a_obj: TableDef | ObjectDef | None,
) -> list[ObjectConclusion]:
    """按维度分类单个对象，按类别聚合为 0~3 条结论。"""
    if object_type == "table":
        dimension_findings = _table_dimension_findings(
            cast(TableDef | None, b_obj), cast(TableDef | None, e_obj), cast(TableDef | None, a_obj)
        )
    else:
        dimension_findings = _definition_dimension_findings(
            cast(ObjectDef | None, b_obj), cast(ObjectDef | None, e_obj), cast(ObjectDef | None, a_obj)
        )

    by_kind: dict[str, ObjectConclusion] = {}
    for kind, dimension, details in dimension_findings:
        conclusion = by_kind.get(kind)
        if conclusion is None:
            conclusion = ObjectConclusion(database=db_name, object_type=object_type, object_name=name, kind=kind)
            by_kind[kind] = conclusion
        if dimension not in conclusion.dimensions:
            conclusion.dimensions.append(dimension)
        conclusion.details.extend(details)
    # 固定输出顺序：漏执行、错执行、历史漂移
    return [by_kind[kind] for kind in (KIND_MISSING, KIND_WRONG, KIND_DRIFT) if kind in by_kind]


def _classify(b_state: object, e_state: object, a_state: object) -> str:
    if e_state == a_state:
        raise DiffInvariantError("classify requires expected != actual")
    if b_state == a_state:
        return KIND_MISSING
    if b_state == e_state:
        return KIND_DRIFT
    return KIND_WRONG


def _existence_finding(
    b_obj: TableDef | ObjectDef | None, e_obj: TableDef | ObjectDef | None, a_obj: TableDef | ObjectDef | None
) -> tuple[str, str, list[DimensionDiff]]:
    """一侧缺失的存在性判定： threeway 表与非表对象共用的卫语句出口。"""
    name = e_obj.name if e_obj else (a_obj.name if a_obj else "?")
    return (
        _classify(b_obj is not None, e_obj is not None, a_obj is not None),
        "existence",
        [existence_detail(name, e_obj is not None, a_obj is not None)],
    )


def _table_dimension_findings(
    b_table: TableDef | None,
    e_table: TableDef | None,
    a_table: TableDef | None,
) -> list[tuple[str, str, list[DimensionDiff]]]:
    """判定表的存在性、列/索引/外键/检查约束与表选项。"""
    findings: list[tuple[str, str, list[DimensionDiff]]] = []

    if e_table is None or a_table is None:
        if e_table is None and a_table is None:
            # 删除符合期望，不产出结论。
            return findings
        findings.append(_existence_finding(b_table, e_table, a_table))
        return findings

    # 逐条目比较 E→A，并按该条目在 B 中的状态归因；整维度比较会把「建表后漏加一列」误判为错执行
    for dimension, get_items, render in TABLE_DIMENSIONS:
        b_state = by_name(get_items(b_table)) if b_table else {}
        e_state = by_name(get_items(e_table))
        a_state = by_name(get_items(a_table))
        for kind, detail in _classify_items(dimension, b_state, e_state, a_state, render):
            findings.append((kind, dimension, [detail]))

    options_e = table_options(e_table)
    options_a = table_options(a_table)
    if options_e != options_a:
        # 基线无此表时以 None 参与分类，避免把新建表的选项差异误判；
        # 例如 latin1 客户端可能导致中文注释被双重编码
        options_b = table_options(b_table) if b_table else None
        findings.append(
            (
                _classify(options_b, options_e, options_a),
                "options",
                [
                    DimensionDiff(
                        dimension="options",
                        path="table_options",
                        expected=_render_table_options(options_e),
                        actual=_render_table_options(options_a),
                    )
                ],
            )
        )
    return findings


def _definition_dimension_findings(
    b_obj: ObjectDef | None,
    e_obj: ObjectDef | None,
    a_obj: ObjectDef | None,
) -> list[tuple[str, str, list[DimensionDiff]]]:
    """视图/过程/函数/触发器/事件：存在性 + 定义两个维度。"""
    if e_obj is None or a_obj is None:
        if e_obj is None and a_obj is None:
            # 删除符合期望，不产出结论。
            return []
        return [_existence_finding(b_obj, e_obj, a_obj)]
    # 快路径用原文比较，空白差异不在 threeway 定义漂移的归因范围内（展示文本才折空白）
    if e_obj.ddl == a_obj.ddl:
        return []
    b_ddl = b_obj.ddl if b_obj else None
    return [
        (
            _classify(b_ddl, e_obj.ddl, a_obj.ddl),
            "definition",
            [
                DimensionDiff(
                    dimension="definition",
                    path=e_obj.name,
                    expected=collapse_ddl_whitespace(e_obj.ddl),
                    actual=collapse_ddl_whitespace(a_obj.ddl),
                )
            ],
        )
    ]


def _classify_items(
    dimension: str,
    b_state: dict[str, Any],
    e_state: dict[str, Any],
    a_state: dict[str, Any],
    render: Callable[[object], str],
) -> list[tuple[str, DimensionDiff]]:
    """维度内逐条目分类：只看 E 与 A 有差异的条目，按该条目在 B 中的状态归因。"""
    findings: list[tuple[str, DimensionDiff]] = []
    for name in sorted(set(e_state) | set(a_state)):
        expected, actual = e_state.get(name), a_state.get(name)
        if expected == actual:
            continue
        kind = _classify(b_state.get(name), expected, actual)
        findings.append(
            (
                kind,
                DimensionDiff(
                    dimension=dimension,
                    path=str(name),
                    expected=MISSING_MARKER if expected is None else render(expected),
                    actual=MISSING_MARKER if actual is None else render(actual),
                ),
            )
        )
    return findings
