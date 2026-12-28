"""基于快照元数据分析索引关系。"""

from __future__ import annotations

from dataclasses import dataclass

from modou.snapshot.model import TableDef


@dataclass
class IndexView:
    """用于比较的可见索引视图；键包含列、前缀长度与排序方向。"""

    name: str
    columns: list[str]
    unique: bool
    expression_only: bool
    keys: list[tuple[str, int | None, str]] | None = None
    visible: bool = True

    def __post_init__(self) -> None:
        if self.keys is None:
            self.keys = [(column, None, "A") for column in self.columns]


def index_views_from_table(table: TableDef) -> list[IndexView]:
    views: list[IndexView] = []
    for index in table.indexes:
        keys = [(part.column, part.sub_part, part.direction) for part in index.parts if part.column]
        expression_only = any(part.column is None or part.expression for part in index.parts)
        views.append(
            IndexView(
                name=index.name,
                columns=[column for column, _, _ in keys],
                unique=index.unique,
                expression_only=expression_only,
                keys=keys,
                visible=index.visible,
            )
        )
    return views


def fk_required_index_names(table: TableDef) -> set[str]:
    """返回外键依赖的索引名：外键列是索引前缀即视为依赖。"""
    required: set[str] = set()
    for fk in table.foreign_keys:
        for index in table.indexes:
            columns = [part.column for part in index.parts if part.column]
            if columns[: len(fk.columns)] == fk.columns:
                required.add(index.name)
    return required


def find_redundant_pairs(pool: list[IndexView]) -> list[tuple[IndexView, IndexView, str]]:
    """两两比较索引，返回冗余方、主导方和情形；重复索引按输入顺序判定。"""
    redundant: list[tuple[IndexView, IndexView, str]] = []
    comparable: list[tuple[IndexView, list[tuple[str, int | None, str]]]] = []
    for view in pool:
        keys = view.keys
        if not view.visible or view.expression_only or not keys:
            continue
        comparable.append((view, keys))
    for i in range(len(comparable)):
        for j in range(i + 1, len(comparable)):
            first, first_keys = comparable[i]
            second, second_keys = comparable[j]
            if first_keys == second_keys:
                redundant.append(_duplicate_pair(first, second))
                continue
            if _is_prefix(first_keys, second_keys):
                if first.unique:
                    redundant.append((second, first, "unique_prefix"))
                else:
                    redundant.append((first, second, "prefix_non_unique"))
            elif _is_prefix(second_keys, first_keys):
                if second.unique:
                    redundant.append((first, second, "unique_prefix"))
                else:
                    redundant.append((second, first, "prefix_non_unique"))
    return redundant


def _duplicate_pair(first: IndexView, second: IndexView) -> tuple[IndexView, IndexView, str]:
    if first.unique and not second.unique:
        return second, first, "duplicate"
    return first, second, "duplicate"


def _is_prefix(prefix: list[tuple[str, int | None, str]], whole: list[tuple[str, int | None, str]]) -> bool:
    return len(prefix) < len(whole) and whole[: len(prefix)] == prefix
