"""parse_mysql 单源：解析参数与解包惯用法统一（B6）。"""

from __future__ import annotations

import pytest
import sqlglot.errors

from modou.replay.parsing import parse_mysql


def test_plain_statement_parses() -> None:
    tree = parse_mysql("SELECT 1")
    assert tree is not None
    assert tree.sql(dialect="mysql") == "SELECT 1"


def test_version_wrapped_statement_unwraps_before_parsing() -> None:
    """M-008：整语句版本条件包装解包后再解析；sqlglot 不认可执行注释形态。"""
    wrapped = "/*!80000 CREATE TABLE t (id int) */"
    assert parse_mysql(wrapped, strict=True) is not None


def test_unparseable_non_strict_returns_none() -> None:
    """pack 送审筛选口径：语法/词法失败不抛错，返回 None。"""
    assert parse_mysql("GARBAGE (((", strict=False) is None
    assert parse_mysql("'unclosed", strict=False) is None
    assert parse_mysql("", strict=False) is None


def test_unparseable_strict_raises_parse_error() -> None:
    """lint 规则判定口径：解析失败抛原异常，调用方取首行文案。"""
    with pytest.raises(sqlglot.errors.ParseError):
        parse_mysql("GARBAGE (((", strict=True)


def test_lexical_error_strict_raises_token_error() -> None:
    """词法失败（未闭合引号）独立于 ParseError 分支，strict 下原样抛出。"""
    with pytest.raises(sqlglot.errors.TokenError):
        parse_mysql("'unclosed", strict=True)
