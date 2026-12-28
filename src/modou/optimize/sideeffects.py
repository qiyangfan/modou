"""检查索引候选的冗余、外键依赖、数量上限和写放大。

按列与前缀长度识别重复或冗余索引；表达式索引不参与比较；唯一索引和外键依赖影响冗余方向。
"""

from __future__ import annotations

from dataclasses import dataclass

from modou.index_analysis import IndexView, find_redundant_pairs, fk_required_index_names, index_views_from_table
from modou.snapshot.model import TableDef

# 单表二级索引数上限，可由 CLI 覆盖
DEFAULT_INDEX_COUNT_LIMIT = 10


@dataclass
class SideEffectNote:
    # kind: CANDIDATE_REDUNDANT / EXISTING_BECOMES_REDUNDANT / FK_DEPENDENCY /
    #       INDEX_COUNT / WRITE_AMPLIFICATION / INDEX_DROP_FAILED
    kind: str
    message: str


def check_candidate_side_effects(
    candidate_columns: list[str],
    table: TableDef,
    *,
    index_count_limit: int = DEFAULT_INDEX_COUNT_LIMIT,
) -> list[SideEffectNote]:
    """检查一条索引候选的副作用，返回随建议展示的附注。"""
    notes: list[SideEffectNote] = []
    candidate = IndexView(
        name="(候选)",
        columns=list(candidate_columns),
        unique=False,
        expression_only=False,
        keys=[(column, None, "A") for column in candidate_columns],
    )
    existing = sorted(index_views_from_table(table), key=lambda v: v.name)
    fk_protected = fk_required_index_names(table)

    for redundant_view, dominant_view, case in find_redundant_pairs([candidate, *existing]):
        if redundant_view is candidate:
            case_label = {
                "duplicate": "列集合与现有索引完全相同",
                "prefix_non_unique": "列序列被现有索引前缀覆盖",
                "unique_prefix": "现有唯一索引前缀已提供等效访问路径",
            }[case]
            notes.append(
                SideEffectNote(
                    "CANDIDATE_REDUNDANT",
                    f"候选索引 {candidate_columns} 冗余：{case_label}（现有索引 {dominant_view.name}），建议放弃",
                )
            )
        elif redundant_view.name in fk_protected:
            notes.append(
                SideEffectNote(
                    "FK_DEPENDENCY",
                    f"现有索引 {redundant_view.name} 被外键依赖，不可删除；候选落地前应先评估直接依赖现有索引",
                )
            )
        else:
            notes.append(
                SideEffectNote(
                    "EXISTING_BECOMES_REDUNDANT",
                    f"候选落地后现有索引 {redundant_view.name} 变冗余（前缀被候选覆盖），建议评估替换",
                )
            )

    secondary_count = sum(1 for view in existing if view.name != "PRIMARY")
    if secondary_count + 1 > index_count_limit:
        notes.append(
            SideEffectNote(
                "INDEX_COUNT",
                f"候选落地后该表二级索引数达 {secondary_count + 1}，超过上限 {index_count_limit}，写放大风险高",
            )
        )
    notes.append(
        SideEffectNote(
            "WRITE_AMPLIFICATION",
            "新增二级索引会增加写入开销（每次 INSERT/UPDATE 维护一份索引），请结合写负载评估",
        )
    )
    return notes
