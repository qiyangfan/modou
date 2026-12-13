"""报告渲染共用的文本小工具（verify / compare / merge 三车道单源）。"""

from __future__ import annotations

__all__ = ["one_line"]


def one_line(text: str, limit: int = 160) -> str:
    """折叠空白为单行摘要；超长截断并标注省略号。"""
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 3] + "..."
