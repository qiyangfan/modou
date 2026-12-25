"""AI 车道调用模板：请求 → 解析 → 降级的单一编排点。

三条车道（verify/lint/patrol）各自复制「chat_content → AiCallError 降级 →
extract_json_array 失败降级 → 解析观点」的同构模板，降级策略一变要改三处；
收敛为本模板后，差异只剩系统提示词、用户载荷与结果解析三个函数参数。
降级语义不变：调用失败与回复不可解析都产出一条 degraded 观点，不影响退出码。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from modou.ai.client import (
    DEFAULT_TIMEOUT_SECONDS,
    AiCallError,
    AiConfig,
    Transport,
    chat_content,
    default_transport,
    extract_json_array,
)
from modou.report.opinions import AiOpinion, degraded


def request_opinions(
    config: AiConfig,
    *,
    system: str,
    user_payload: dict[str, Any],
    lane: str,
    subject: str,
    parse: Callable[[list[Any]], list[AiOpinion]],
    transport: Transport = default_transport,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> list[AiOpinion]:
    """单轮车道调用：失败与不可解析均降级为一条 degraded 观点（不抛出、不碰退出码）。"""
    try:
        content = chat_content(
            config, system=system, user_payload=user_payload, transport=transport, timeout_seconds=timeout_seconds
        )
    except AiCallError as exc:
        return [degraded(lane, subject, config.model, str(exc))]
    items = extract_json_array(content)
    if items is None:
        # 回复不可解析时按调用失败降级。
        return [degraded(lane, subject, config.model, "unparsable reply (no JSON array)")]
    return parse(items)
