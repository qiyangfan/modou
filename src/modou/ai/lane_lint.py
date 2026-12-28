"""评审 lint 引擎未命中的残留语句。

只产出观点；无效条目丢弃，批次调用失败降级，不影响退出码。
"""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

from modou.ai.bundler import DEFAULT_MAX_CHARS, DEFAULT_MAX_STATEMENTS, StatementUnit, bundle_units
from modou.ai.client import DEFAULT_TIMEOUT_SECONDS, AiConfig, Transport, default_transport
from modou.ai.injector import render_rule_context
from modou.ai.lane_common import parse_opinions
from modou.ai.lane_template import request_opinions
from modou.lint.engine import Hit
from modou.report.opinions import AiOpinion

LANE = "lint"

_SYSTEM_PROMPT = (
    "You are a senior MySQL migration reviewer doing SEMANTIC review of SQL statements that already "
    "passed all static rules. Report only risks static rules cannot express: cross-statement ordering "
    "or dependency conflicts, intent mismatch with the change, destructive data effects, lock or "
    "replication hazards. Respond with ONLY a JSON array; each item is "
    '{"subject":"<subject exactly as given>","opinion":"<one short paragraph in Chinese>"} '
    "for statements that deserve a remark; omit statements with nothing to flag. No prose outside JSON."
)


def residual_opinions(result: Any, ai_config: Any) -> list[AiOpinion]:
    """lint 车道 AI 残留评审编排（CLI/MCP 共用单源）：未配置零网络返回空。"""
    if ai_config is None:
        return []
    units = [StatementUnit(file=r.file, line=r.line, sql=r.sql) for r in result.residuals]
    return review_residual(units, result.hits, ai_config)


def review_residual(
    units: Sequence[StatementUnit],
    hits: Sequence[Hit],
    config: AiConfig,
    *,
    transport: Transport = default_transport,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    max_statements: int = DEFAULT_MAX_STATEMENTS,
    max_chars: int = DEFAULT_MAX_CHARS,
    max_concurrent_batches: int = 4,
) -> list[AiOpinion]:
    """并发分包评审残留语句，按输入批次顺序聚合并返回观点。"""
    if not units:
        return []
    batches = bundle_units(list(units), max_statements=max_statements, max_chars=max_chars)
    worker_count = max(1, min(max_concurrent_batches, len(batches)))
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        results = executor.map(
            lambda batch: _review_batch(batch, hits, config, transport=transport, timeout_seconds=timeout_seconds),
            batches,
        )
        return [opinion for batch_opinions in results for opinion in batch_opinions]


def _review_batch(
    batch: list[StatementUnit],
    hits: Sequence[Hit],
    config: AiConfig,
    *,
    transport: Transport,
    timeout_seconds: float,
) -> list[AiOpinion]:
    file_aliases: dict[str, str] = {}
    aliases: dict[str, str] = {}
    statements: list[dict[str, str]] = []
    for index, unit in enumerate(batch, start=1):
        file_alias = file_aliases.setdefault(unit.file, f"file-{len(file_aliases) + 1}")
        alias = f"statement-{index}"
        aliases[alias] = unit.subject
        statements.append({"subject": alias, "file": file_alias, "line": str(unit.line), "sql": unit.sql})
    subjects = set(aliases)
    relevant_hits = [replace(hit, file=file_aliases[hit.file]) for hit in hits if hit.file in file_aliases]
    rule_context = render_rule_context(relevant_hits)
    user_payload: dict[str, Any] = {"statements": statements}
    if rule_context:
        user_payload["static_rule_hits"] = rule_context
    return request_opinions(
        config,
        system=_SYSTEM_PROMPT,
        user_payload=user_payload,
        lane=LANE,
        subject=_batch_subject(batch),
        parse=lambda items: [
            replace(opinion, subject=aliases[opinion.subject])
            for opinion in parse_opinions(items, LANE, subjects, config.model)
        ],
        transport=transport,
        timeout_seconds=timeout_seconds,
    )


def _batch_subject(batch: list[StatementUnit]) -> str:
    if len(batch) == 1:
        return batch[0].subject
    return f"{batch[0].subject}~{batch[-1].subject}"
