"""「解包版本条件再解析」惯用法的单源（B6）。

lint 与 pack 对同一条语句各自手写 `unwrap_version_conditional` + `sqlglot.parse_one`，
且解析参数漂移过一次（lint 用 RAISE 级，pack 用默认级）——同一语句两面可解析性
判断不一致时，送审筛选与规则命中口径分叉。收敛到这一处：`parse_mysql` 统一
「解包 → 解析」流程、方言与错误级别（RAISE），`strict` 只决定解析失败是抛原异常
还是返回 None；`PARSE_ERRORS` 是调用方捕获口径的单源（TokenError 是词法层失败，
如未闭合引号，ParseError 之外的独立分支）。
"""

from __future__ import annotations

from typing import cast

import sqlglot
import sqlglot.errors
import sqlglot.expressions as exp

from modou.replay.splitter import unwrap_version_conditional

# 解析失败视为「不可解析」的捕获口径单源：ParseError/TokenError 是 sqlglot 的
# 解析/词法失败，ValueError 兜底（sqlglot 的 ParseError 继承链含 ValueError 场景）。
PARSE_ERRORS = (sqlglot.errors.ParseError, sqlglot.errors.TokenError, ValueError)


def parse_mysql(text: str, *, strict: bool = False) -> exp.Expression | None:
    """按 MySQL 方言解析单条语句；版本条件包装语句先解包再解析（M-008）。

    strict=True（lint 规则判定）：解析失败抛原异常，由调用方生成解析错误文案；
    strict=False（pack 送审筛选）：解析失败返回 None，调用方按不可解析语句处置。
    """
    unwrapped, version_gate = unwrap_version_conditional(text)
    parse_text = unwrapped if version_gate is not None else text
    try:
        node = sqlglot.parse_one(parse_text, read="mysql", error_level=sqlglot.ErrorLevel.RAISE)
    except PARSE_ERRORS:
        if strict:
            raise
        return None
    return cast("exp.Expression", node)
