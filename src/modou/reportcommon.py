"""报告出口公共原语：标题行、退出码尾注与报告版本单源（B7 收敛）。

各报告的正文结构是真实业务差异，不引模板方法；这里只收三件逐字复写的样板：
标题头两行、退出码尾注句式、``REPORT_VERSION`` 常量。

放根级而非 modou.report 包：render.py 所属包在分层契约中高于
equivalence/lint 等底层车道，公共原语放那里会逼底层向上导入（分层违例）。
"""

from __future__ import annotations

# 全仓报告 JSON 契约版本（report_version 字段值），单一事实源。
REPORT_VERSION = 1

# 人读文本标题分隔线（与标题行成对出现）。
_TITLE_RULE = "＝" * 40


def report_header(title: str) -> list[str]:
    """报告标题头两行：标题行 + 全角分隔线。"""
    return [title, _TITLE_RULE]


def exit_code_footer(exit_code: int, legend: str) -> str:
    """报告退出码尾注：``退出码：<code>（<legend>）``；legend 由各报告给出口径。"""
    return f"退出码：{exit_code}（{legend}）"
