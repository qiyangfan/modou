"""Liannu analyze 信封访问器：advisory 面的单一事实源。

lint 与 optimize 两个表面各自手挖 `envelope["advisory"][...]` 并重复
「规则（缺依赖）」label 模板与级别映射，口径漂移靠人肉对齐；收敛为
信封访问器后，字段名、缺省值与披露文案只在这一处维护。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

ADVISORY_UNKNOWN_RULE = "UNKNOWN"

# 外部级别三档映射：lint 命中级别与 optimize 发现级别共用同一口径。
# 值是级别词汇本身（error/warning/info），lint 侧常量与之同词。
EXTERNAL_LEVEL_MAP: dict[str, str] = {"error": "error", "warning": "warning", "hint": "info"}

# 外部级别三档 → 打包预警三档（high/medium/info）：changeset pack 的映射，
# 与 EXTERNAL_LEVEL_MAP 并列归位在输入侧单源，目标词汇不同是两面的真实差异。
WARNING_LEVEL_MAP: dict[str, str] = {"error": "high", "warning": "medium", "hint": "info"}


def skipped_rule_label(skipped: dict[str, Any]) -> str:
    """依赖缺位规则的披露文案：lint 与 optimize 共用同一模板。"""
    return f"{skipped.get('rule')}（缺 {skipped.get('missing')}）"


def advisory_engine_version(envelope: dict[str, Any]) -> str | None:
    version = envelope["report"].get("engine_version")
    return str(version) if version is not None else None


def iter_advisories(envelope: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """逐条规范审核发现；信封已过 validate_analysis_envelope，字段结构有保证。"""
    yield from envelope["advisory"].get("advisories", [])


def iter_skipped_rules(envelope: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield from envelope["advisory"].get("skipped_rules", [])


def merge_skipped_rules(envelope: dict[str, Any], into: list[str]) -> None:
    """按披露文案去重并入既有列表（显式披露，不静默省略）。"""
    for skipped in iter_skipped_rules(envelope):
        label = skipped_rule_label(skipped)
        if label not in into:
            into.append(label)


def advisory_findings(envelope: dict[str, Any]) -> list[dict[str, Any]]:
    """advisories 列表（字典条目）；空缺时返回空列表。"""
    return list(iter_advisories(envelope))
