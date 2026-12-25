"""AI 车道门面：「读 BYOK 配置 → 有则调车道 → 并入报告」的单一编排点。

CLI 与 MCP 六个调用点各自复制「config_from_env(dict(os.environ)) → 判空 →
调车道 → attach_ai_opinions」模板；未配置不联网、观点不影响退出码的语义
靠三处注释互抄维持。收敛为本门面后，BYOK 读取与并报告只在这一处发生，
表面层只保留各自的渲染与错误转译。
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from modou.ai.client import AiConfig, config_from_env
from modou.report.opinions import AiOpinion, attach_ai_opinions


def ai_config() -> AiConfig | None:
    """读进程环境的 BYOK 配置；未配置返回 None（调用方零网络）。"""
    return config_from_env(dict(os.environ))


def opinions_if_configured(
    lane: Callable[[AiConfig], list[AiOpinion]],
) -> list[AiOpinion]:
    """未配置返回空清单；配置了才调车道。"""
    config = ai_config()
    if config is None:
        return []
    return lane(config)


def report_with_opinions(
    report: dict[str, Any],
    lane: Callable[[AiConfig], list[AiOpinion]],
) -> dict[str, Any]:
    """按需调车道并把观点并入报告；未配置时报告原样返回。"""
    return attach_ai_opinions(report, opinions_if_configured(lane))
