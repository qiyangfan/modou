"""两态等价内核（ADR-0011）：输入两个状态，结构面 + 数据面输出确定性结论。

结构面复用两方对照（diff.twoway）的归一口径；数据面按主键稳定序对照，
无锚点表按全列多集对照并显式标注。未取证时结论显式限定，措辞不越权
（verify 证执行忠实度，本内核只判两个状态，无期望态语义）。
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from modou.diff.twoway import DriftConclusion, two_way_diff
from modou.snapshot.model import (
    SAMPLE_METHOD_ROW_LIMIT_REACHED,
    DatabaseInventory,
    Snapshot,
    SnapshotMeta,
    TableDef,
    sample_method_skipped,
)
from modou.snapshot.sample import json_safe_value

ANCHOR_PRIMARY_KEY = "primary_key"
ANCHOR_WHOLE_ROW = "whole_row"
SOURCE_SAMPLE = "sample"
SOURCE_FULL = "full"
SCOPE_FULL = "full"
SCOPE_SAMPLE = "sample"
COVERAGE_COMPARED = "compared"
COVERAGE_NOT_EXAMINED = "not_examined"
NOTE_STRUCTURE_ONLY = "结构等价、数据未验证"
# 单表明细展示上限：计数恒为全量口径，仅展示截断
DETAIL_CAP = 20

# 数据证据读取器：参数为（库名, 该侧清单中的表定义），返回稳定序行集
RowReader = Callable[[str, TableDef], "TableRows"]


@dataclass
class TableRows:
    """单表数据证据：稳定序列与锚点口径。"""

    columns: list[str]
    rows: list[list[Any]]
    anchor: str
    source: str


@dataclass(frozen=True)
class SideRef:
    """报告中的状态来源描述。"""

    kind: str
    display: str


@dataclass
class SideState:
    """参与等价判定的一侧状态：结构清单 + 可选数据证据。"""

    kind: str
    display: str
    meta: SnapshotMeta
    databases: dict[str, DatabaseInventory]
    live_reader: RowReader | None = None

    @classmethod
    def from_snapshot(cls, snapshot: Snapshot, display: str | None = None) -> SideState:
        """快照侧：数据证据来自采集时的采样行（结构级快照无数据证据）。"""
        return cls(
            kind="snapshot",
            display=display or "<snapshot>",
            meta=snapshot.meta,
            databases=snapshot.databases,
        )

    @classmethod
    def from_live(
        cls,
        *,
        meta: SnapshotMeta,
        databases: dict[str, DatabaseInventory],
        display: str,
        reader: RowReader,
    ) -> SideState:
        """实时库侧：数据证据由行读取器按需全量读取。"""
        return cls(kind="live", display=display, meta=meta, databases=databases, live_reader=reader)

    def rows_for(self, db_name: str, table: TableDef) -> TableRows | None:
        """返回该表的数据证据；无证据返回 None（未采样或采样被跳过）。"""
        if self.live_reader is not None:
            return self.live_reader(db_name, table)
        sample = table.sample
        if sample is None or sample_method_skipped(sample.method):
            return None
        # skipped_no_primary_key 已在上面过滤；此处剩余方式均按主键锚定
        anchor = ANCHOR_PRIMARY_KEY
        return TableRows(
            columns=list(sample.columns),
            rows=[list(row) for row in sample.rows],
            anchor=anchor,
            source=SOURCE_SAMPLE,
        )


@dataclass
class DataCoverage:
    """数据面覆盖标注（措辞不越权的落点）。"""

    status: str
    scope: str | None = None
    note: str = ""


@dataclass
class TableDataFinding:
    """单表数据面结论：计数恒为全量口径，明细展示截断有标注。"""

    database: str
    table: str
    scope: str
    anchor: str
    rows_left: int
    rows_right: int
    added: int = 0
    removed: int = 0
    changed: int = 0
    truncated: bool = False
    details: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""

    @property
    def has_differences(self) -> bool:
        return bool(self.added or self.removed or self.changed)


@dataclass
class CompareReport:
    """两态等价报告。"""

    generated_at: str
    left: SideRef
    right: SideRef
    env_errors: list[str] = field(default_factory=list)
    data_coverage: DataCoverage = field(default_factory=lambda: DataCoverage(status=COVERAGE_NOT_EXAMINED))
    databases: dict[str, list[DriftConclusion]] = field(default_factory=dict)
    data: dict[str, list[TableDataFinding]] = field(default_factory=dict)

    @property
    def exit_code(self) -> int:
        if self.env_errors:
            return 2
        if self.databases or self._data_diff_count():
            return 1
        return 0

    @property
    def structure_differences(self) -> int:
        return sum(len(conclusions) for conclusions in self.databases.values())

    @property
    def data_differences(self) -> int:
        return self._data_diff_count()

    def _data_diff_count(self) -> int:
        return sum(1 for findings in self.data.values() for f in findings if f.has_differences)


def compare_states(
    left: SideState,
    right: SideState,
    *,
    with_data: bool,
    databases: list[str] | None = None,
) -> CompareReport:
    """对两个状态做等价判定；缺省结构面，with_data 显式开启数据面。

    databases 为对照范围（None = 两侧并集）；实时侧的库必须由调用方显式给出。
    """
    scope = sorted(set(databases)) if databases else sorted(set(left.databases) | set(right.databases))
    structure: dict[str, list[DriftConclusion]] = {}
    for db_name in scope:
        conclusions = two_way_diff(left.databases.get(db_name), right.databases.get(db_name))
        if conclusions:
            structure[db_name] = conclusions
    data, coverage = _compare_data(left, right, scope, with_data=with_data, structure=structure)
    return CompareReport(
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        left=SideRef(kind=left.kind, display=left.display),
        right=SideRef(kind=right.kind, display=right.display),
        data_coverage=coverage,
        databases=structure,
        data=data,
    )


def _compare_data(
    left: SideState,
    right: SideState,
    scope: list[str],
    *,
    with_data: bool,
    structure: dict[str, list[DriftConclusion]],
) -> tuple[dict[str, list[TableDataFinding]], DataCoverage]:
    """数据面对照：仅当两侧都有数据证据的表才参与；覆盖与限定语按事实输出。"""
    if not with_data:
        return {}, _not_examined(structure, reason="")
    findings: dict[str, list[TableDataFinding]] = {}
    compared = 0
    skipped = 0
    all_full = True
    for db_name in scope:
        left_inv, right_inv = left.databases.get(db_name), right.databases.get(db_name)
        if left_inv is None or right_inv is None:
            continue  # 单侧缺库是结构面存在性差异，无行可对照
        for table_name in sorted(set(left_inv.tables) & set(right_inv.tables)):
            left_rows = left.rows_for(db_name, left_inv.tables[table_name])
            right_rows = right.rows_for(db_name, right_inv.tables[table_name])
            if left_rows is None or right_rows is None:
                skipped += 1
                continue
            left_rows, right_rows = _align_sampled_rows(
                left_inv.tables[table_name], right_inv.tables[table_name], left_rows, right_rows
            )
            finding = _compare_table(
                db_name, left_inv.tables[table_name], right_inv.tables[table_name], left_rows, right_rows
            )
            compared += 1
            if finding.scope != SCOPE_FULL:
                all_full = False
            # 无差异且无限定注记的表不进结论（覆盖事实由 data_coverage 表达）
            if finding.has_differences or finding.note:
                findings.setdefault(db_name, []).append(finding)
    if compared == 0:
        reason = "（两侧无可用数据证据：快照未采样行或实时侧未连库）"
        return {}, _not_examined(structure, reason=reason)
    note = f"{compared} 张表已对照，{skipped} 张缺数据证据未对照" if skipped else ""
    return findings, DataCoverage(status=COVERAGE_COMPARED, scope=SCOPE_FULL if all_full else SCOPE_SAMPLE, note=note)


def _align_sampled_rows(
    left_table: TableDef, right_table: TableDef, left_rows: TableRows, right_rows: TableRows
) -> tuple[TableRows, TableRows]:
    """将实时全表读取截到另一侧被截断的确定性主键样本范围。"""
    if left_rows.source == SOURCE_SAMPLE and right_rows.source == SOURCE_FULL:
        sample = left_table.sample
        if sample is not None and sample.method == SAMPLE_METHOD_ROW_LIMIT_REACHED:
            right_rows = _limit_sample_rows(right_rows, sample.sampled_rows)
    elif right_rows.source == SOURCE_SAMPLE and left_rows.source == SOURCE_FULL:
        sample = right_table.sample
        if sample is not None and sample.method == SAMPLE_METHOD_ROW_LIMIT_REACHED:
            left_rows = _limit_sample_rows(left_rows, sample.sampled_rows)
    return left_rows, right_rows


def _limit_sample_rows(rows: TableRows, limit: int) -> TableRows:
    return TableRows(columns=rows.columns, rows=rows.rows[:limit], anchor=rows.anchor, source=SOURCE_SAMPLE)


def _not_examined(structure: dict[str, list[DriftConclusion]], *, reason: str) -> DataCoverage:
    if structure:
        return DataCoverage(status=COVERAGE_NOT_EXAMINED, note=f"结构面存在差异，数据面未对照{reason}")
    return DataCoverage(status=COVERAGE_NOT_EXAMINED, note=f"{NOTE_STRUCTURE_ONLY}{reason}")


def _compare_table(
    db_name: str,
    left_table: TableDef,
    right_table: TableDef,
    left_rows: TableRows,
    right_rows: TableRows,
) -> TableDataFinding:
    """单表行对照：主键锚点可配对时逐行判增删改，否则全列多集对照。"""
    shared = [c for c in left_rows.columns if c in set(right_rows.columns)]
    notes: list[str] = []
    if len(shared) != len(left_rows.columns) or len(shared) != len(right_rows.columns):
        notes.append("两侧行列集不一致，按交集对照")
    left_pk, right_pk = _pk_columns(left_table), _pk_columns(right_table)
    pairable = bool(left_pk) and left_pk == right_pk and all(c in shared for c in left_pk)
    if pairable:
        anchor = ANCHOR_PRIMARY_KEY
    else:
        anchor = ANCHOR_WHOLE_ROW
        notes.append("无稳定锚点，按全列多集对照（只计增删，不做行配对）")
    base = TableDataFinding(
        database=db_name,
        table=left_table.name,
        scope=SCOPE_SAMPLE if SOURCE_SAMPLE in (left_rows.source, right_rows.source) else SCOPE_FULL,
        anchor=anchor,
        rows_left=len(left_rows.rows),
        rows_right=len(right_rows.rows),
        note="；".join(notes),
    )
    if not shared:
        notes.append("两侧无共同列，未对照行")
        base.note = "；".join(notes)
        return base
    if pairable:
        counts, details, truncated = _compare_by_key(left_rows, right_rows, shared, left_pk)
    else:
        counts, details, truncated = _compare_as_multiset(left_rows, right_rows, shared)
    base.added, base.removed, base.changed = counts
    base.truncated = truncated
    base.details = details
    return base


def _pk_columns(table: TableDef) -> list[str]:
    primary = next((idx for idx in table.indexes if idx.name == "PRIMARY"), None)
    if primary is None:
        return []
    return [part.column for part in primary.parts if part.column]


def _key_text(pk: list[str], values: list[Any]) -> str:
    return ",".join(f"{c}={v}" for c, v in zip(pk, values, strict=True))


def _hashable_values(values: list[Any]) -> tuple[str, ...]:
    """行值的可哈希规范化键：二进制列经 json_safe_value 归一为 dict，直接入键会不可哈希。"""
    return tuple(json.dumps(v, sort_keys=True, ensure_ascii=False, default=str) for v in values)


def _compare_by_key(
    left_rows: TableRows, right_rows: TableRows, shared: list[str], pk: list[str]
) -> tuple[list[int], list[dict[str, Any]], bool]:
    """主键配对：分计增、删、改；明细按（类别,键文本）稳定序展示截断（计数恒为全量）。

    行键取可哈希规范化形式（二进制列为 dict 值）；明细只物化展示上限内的条目。
    """
    left_index = {c: i for i, c in enumerate(left_rows.columns)}
    right_index = {c: i for i, c in enumerate(right_rows.columns)}
    left_pk_pos = [left_index[c] for c in pk]
    right_pk_pos = [right_index[c] for c in pk]
    # 键 -> (原始主键值, 交集列投影)；展示文本按原始值渲染，配对与比较用规范化键
    left_map: dict[tuple[str, ...], tuple[tuple[Any, ...], dict[str, Any]]] = {}
    right_map: dict[tuple[str, ...], tuple[tuple[Any, ...], dict[str, Any]]] = {}
    for row in left_rows.rows:
        raw = tuple(row[p] for p in left_pk_pos)
        left_map[_hashable_values(list(raw))] = (raw, {c: row[left_index[c]] for c in shared})
    for row in right_rows.rows:
        raw = tuple(row[p] for p in right_pk_pos)
        right_map[_hashable_values(list(raw))] = (raw, {c: row[right_index[c]] for c in shared})

    added_keys = sorted((_key_text(pk, list(right_map[h][0])), h) for h in set(right_map) - set(left_map))
    removed_keys = sorted((_key_text(pk, list(left_map[h][0])), h) for h in set(left_map) - set(right_map))
    changed_keys: list[tuple[str, tuple[str, ...]]] = [
        (_key_text(pk, list(left_map[h][0])), h)
        for h in set(left_map) & set(right_map)
        if left_map[h][1] != right_map[h][1]
    ]

    total = len(added_keys) + len(removed_keys) + len(changed_keys)
    details: list[dict[str, Any]] = []
    for kind, entries in (("added", added_keys), ("removed", removed_keys), ("changed", changed_keys)):
        for text, h in entries:
            if len(details) >= DETAIL_CAP:
                break
            if kind == "added":
                details.append({"key": text, "kind": kind, "left": None, "right": right_map[h][1]})
            elif kind == "removed":
                details.append({"key": text, "kind": kind, "left": left_map[h][1], "right": None})
            else:
                details.append({"key": text, "kind": kind, "left": left_map[h][1], "right": right_map[h][1]})
    return [len(added_keys), len(removed_keys), len(changed_keys)], details, total > DETAIL_CAP


def _compare_as_multiset(
    left_rows: TableRows, right_rows: TableRows, shared: list[str]
) -> tuple[list[int], list[dict[str, Any]], bool]:
    """全列多集对照：无锚点时只计增删，重复行按出现次数消化。

    行键取可哈希规范化形式（二进制列为 dict 值）；明细只物化展示上限内的条目。
    """
    left_index = {c: i for i, c in enumerate(left_rows.columns)}
    right_index = {c: i for i, c in enumerate(right_rows.columns)}
    left_counter: Counter[tuple[str, ...]] = Counter()
    right_counter: Counter[tuple[str, ...]] = Counter()
    left_raw: dict[tuple[str, ...], list[Any]] = {}
    right_raw: dict[tuple[str, ...], list[Any]] = {}
    for row in left_rows.rows:
        values = [row[left_index[c]] for c in shared]
        h = _hashable_values(values)
        left_counter[h] += 1
        left_raw[h] = values
    for row in right_rows.rows:
        values = [row[right_index[c]] for c in shared]
        h = _hashable_values(values)
        right_counter[h] += 1
        right_raw[h] = values
    added = right_counter - left_counter
    removed = left_counter - right_counter

    total = sum(added.values()) + sum(removed.values())
    details: list[dict[str, Any]] = []
    for kind, counter, raw_map in (("added", added, right_raw), ("removed", removed, left_raw)):
        for h, count in sorted(counter.items()):
            projected = dict(zip(shared, raw_map[h], strict=True))
            for _ in range(count):
                if len(details) >= DETAIL_CAP:
                    break
                entry: dict[str, Any] = {"key": "row", "kind": kind, "left": None, "right": None}
                entry["right" if kind == "added" else "left"] = projected
                details.append(entry)
    return [sum(added.values()), sum(removed.values()), 0], details, total > DETAIL_CAP


def live_row_reader(conn: Any) -> RowReader:
    """构造实时库行读取器：稳定序全量读取，值归一为 JSON 安全类型（覆盖全表、不截断）。"""
    from modou.snapshot.sample import build_full_scan_sql, has_usable_primary_key

    def read(db_name: str, table: TableDef) -> TableRows:
        with conn.cursor() as cursor:
            cursor.execute(build_full_scan_sql(db_name, table))
            names = [str(desc[0]) for desc in cursor.description] if cursor.description else []
            rows = [[json_safe_value(value) for value in row] for row in cursor]
        anchor = ANCHOR_PRIMARY_KEY if has_usable_primary_key(table) else ANCHOR_WHOLE_ROW
        return TableRows(columns=names, rows=rows, anchor=anchor, source=SOURCE_FULL)

    return read
