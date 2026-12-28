"""构造 SQL 优化 AI 请求并解析候选；调用失败返回空清单。"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from modou.ai.client import (
    DEFAULT_TIMEOUT_SECONDS,
    ENV_API_KEY,
    ENV_BASE_URL,
    ENV_MODEL,
    AiCallError,
    AiConfig,
    Transport,
    complete,
    config_from_env,
    default_transport,
    extract_json_array,
)
from modou.optimize.candidates import IndexCandidate
from modou.snapshot.model import Snapshot

# 兼容既有导入路径：AdvisorConfig 即 AiConfig
AdvisorConfig = AiConfig


def build_schema_summary(snapshot: Snapshot, databases: set[str]) -> list[dict[str, Any]]:
    """按库列出表、列与索引的元数据摘要。"""
    summary: list[dict[str, Any]] = []
    for db_name in sorted(snapshot.databases):
        if db_name not in databases:
            continue
        inventory = snapshot.databases[db_name]
        for table_name in sorted(inventory.tables):
            table = inventory.tables[table_name]
            summary.append(
                {
                    "database": db_name,
                    "table": table_name,
                    "engine": table.engine,
                    "columns": [
                        f"{col.name} {col.column_type}{'' if col.nullable else ' NOT NULL'}" for col in table.columns
                    ],
                    "indexes": [
                        f"{index.name}{' UNIQUE' if index.unique else ''}"
                        f"{' INVISIBLE' if not index.visible else ''} "
                        + "("
                        + ", ".join(part.column for part in index.parts if part.column)
                        + ")"
                        for index in table.indexes
                    ],
                }
            )
    return summary


def build_request_payload(
    config: AdvisorConfig,
    statement_sql: str,
    schema_summary: list[dict[str, Any]],
    *,
    explain_facts: dict[str, Any] | None = None,
    max_candidates: int = 5,
) -> dict[str, Any]:
    """构造请求体，可附基线 EXPLAIN 事实供模型定位高代价访问。"""
    system = (
        "You are a MySQL index and query advisor. Given one slow SQL statement and schema metadata, "
        f"propose at most {max_candidates} concrete suggestions. Respond with ONLY a JSON array; "
        'each item is either {"type":"index","table":"<table name>","columns":["<col>",...]} '
        "for a secondary index candidate (leftmost equality columns first, then one range column) "
        'or {"type":"rewrite","sql":"<rewritten sql>"} for a query rewrite. '
        "Do not propose indexes that already exist in the schema. No prose."
    )
    user: dict[str, Any] = {
        "statement": statement_sql,
        "schema": schema_summary,
    }
    if explain_facts is not None:
        system += (
            " Baseline EXPLAIN facts from the shadow database are provided; use them to target the "
            "expensive access paths instead of guessing."
        )
        user["explain_facts"] = explain_facts
    return {
        "model": config.model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
        ],
        "temperature": 0,
    }


def fetch_candidates(
    config: AdvisorConfig | None,
    statement_sql: str,
    schema_summary: list[dict[str, Any]],
    *,
    explain_facts: dict[str, Any] | None = None,
    transport: Transport = default_transport,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    dropped: list[str] | None = None,
) -> list[IndexCandidate]:
    """未配置时返回空且不联网；已配置时调用 BYOK 端点，失败返回空清单，不阻塞报告。

    dropped 非 None 时，回复解析阶段的丢弃原因逐条追加进去（显式披露纪律，审查 A2）。
    """
    if config is None:
        return []
    payload = build_request_payload(config, statement_sql, schema_summary, explain_facts=explain_facts)
    try:
        content = complete(config, payload, transport=transport, timeout_seconds=timeout_seconds)
    except AiCallError:
        return []
    return parse_candidate_content(content, dropped=dropped)


def _parse_index_item(item: dict[str, Any], position: int, note: Callable[[str], None]) -> IndexCandidate | None:
    """解析单个 index 候选；形态不合规时披露原因并返回 None。"""
    table = item.get("table")
    columns = item.get("columns")
    if not isinstance(table, str) or not table:
        note(f"[item {position}] dropped index candidate: missing/empty table")
        return None
    if not isinstance(columns, list) or not columns:
        note(f"[item {position}] dropped index candidate: missing/empty columns")
        return None
    if any(not isinstance(col, str) or not col for col in columns):
        note(f"[item {position}] dropped index candidate: invalid column name")
        return None
    normalized = list(columns)
    return IndexCandidate(
        database=None,
        table=table,
        columns=normalized,
        reason="AI 建议索引",
        source="ai",
        kind="index",
    )


def _parse_rewrite_item(item: dict[str, Any], position: int, note: Callable[[str], None]) -> IndexCandidate | None:
    """解析单个 rewrite 候选；sql 缺失或全空白时披露原因并返回 None。"""
    sql = item.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        note(f"[item {position}] dropped rewrite candidate: missing/empty sql")
        return None
    return IndexCandidate(
        database=None,
        table="",
        columns=[],
        reason="AI 改写建议",
        source="ai",
        kind="rewrite",
        sql=sql.strip().rstrip(";"),
    )


def parse_candidate_content(content: str, *, dropped: list[str] | None = None) -> list[IndexCandidate]:
    """从回复中提取并解析候选；不可解析或形态不对的条目逐条丢弃。

    dropped 非 None 时逐条披露丢弃原因（含整体不可解析），不允许静默消失。
    """

    def note(message: str) -> None:
        if dropped is not None:
            dropped.append(message)

    items = extract_json_array(content)
    if items is None:
        note("advisor reply has no JSON array; skipped")
        return []
    parsers = {"index": _parse_index_item, "rewrite": _parse_rewrite_item}
    candidates: list[IndexCandidate] = []
    for position, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            note(f"[item {position}] dropped: not a JSON object")
            continue
        kind = item.get("type")
        parser = parsers.get(kind) if isinstance(kind, str) else None
        if parser is None:
            note(f"[item {position}] dropped: unknown type {kind!r}")
            continue
        candidate = parser(item, position, note)
        if candidate is not None:
            candidates.append(candidate)
    return candidates


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "ENV_API_KEY",
    "ENV_BASE_URL",
    "ENV_MODEL",
    "AdvisorConfig",
    "Transport",
    "build_request_payload",
    "build_schema_summary",
    "config_from_env",
    "fetch_candidates",
    "parse_candidate_content",
]
