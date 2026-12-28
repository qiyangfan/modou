"""影子托管模板的清理语义：拉起失败清理已拉起部分，业务失败按所有权清理。"""

from __future__ import annotations

from typing import Any

import pytest

from modou.replay.shadow_runner import run_with_shadow, run_with_two_shadows


class _FakeShadow:
    def __init__(self, name: str) -> None:
        self.name = name
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_two_shadows_cleanup_on_keyboard_interrupt_during_second_start() -> None:
    """第二只拉起期间被 Ctrl-C 打断（BaseException）：第一只也必须清理，不残留容器。"""
    first = _FakeShadow("first")
    calls = 0

    def start() -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            return first
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_with_two_shadows(start, lambda a, b: None)  # type: ignore[arg-type,return-value]
    assert first.closed


def test_two_shadows_first_start_failure_propagates() -> None:
    """第一只就拉起失败：无事可清理，异常原样上抛。"""

    def start() -> Any:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_with_two_shadows(start, lambda a, b: None)  # type: ignore[arg-type,return-value]


@pytest.mark.parametrize(("owned", "keep_container"), [(False, False), (True, True)])
def test_two_shadows_second_start_failure_respects_lifecycle_options(owned: bool, keep_container: bool) -> None:
    first = _FakeShadow("first")
    calls = 0

    def start() -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            return first
        raise RuntimeError("second shadow failed to start")

    with pytest.raises(RuntimeError, match="second shadow failed to start"):
        run_with_two_shadows(
            start,
            lambda a, b: None,
            owned=owned,
            keep_container=keep_container,
        )  # type: ignore[arg-type,return-value]

    assert first.closed is (owned and not keep_container)


def test_two_shadows_body_cleans_both() -> None:
    """业务体正常返回：双影子按所有权清理。"""
    first, second = _FakeShadow("first"), _FakeShadow("second")
    calls = 0

    def start() -> Any:
        nonlocal calls
        calls += 1
        return first if calls == 1 else second

    run_with_two_shadows(start, lambda a, b: "ok")  # type: ignore[arg-type,return-value]
    assert first.closed and second.closed


def test_single_shadow_body_exception_cleans_up() -> None:
    """业务体抛异常时按所有权清理（owned 默认 True）。"""
    shadow = _FakeShadow("only")

    def body(_shadow: Any) -> int:
        raise ValueError("boom")

    with pytest.raises(ValueError):
        run_with_shadow(lambda: shadow, body)  # type: ignore[arg-type,return-value]
    assert shadow.closed


def test_single_shadow_keep_container_skips_cleanup() -> None:
    """keep_container=True 时自建容器保留，供调试。"""
    shadow = _FakeShadow("only")
    run_with_shadow(lambda: shadow, lambda _s: 1, keep_container=True)  # type: ignore[arg-type,return-value]
    assert not shadow.closed
