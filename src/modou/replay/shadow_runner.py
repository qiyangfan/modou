"""影子库生命周期编排：拉起、托管运行、按所有权清理的单一模板。

verify（单影子）、merge（双影子）、optimize（单影子）三条管线各自复制
「ShadowMySQL.start → try 业务 → finally 抑制清理异常」的模板，清理语义
（自建销毁、注入不接管、清理失败不覆盖结论）历史上靠注释互抄，极易漂移；
收敛为本模块后，所有权与清理口径只在这一处维护。
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable

from modou.replay.container import ContainerRuntimeError, ShadowMySQL


def close_shadow(shadow: ShadowMySQL) -> None:
    """清理影子容器；失败抑制，不覆盖业务结论（残留容器可用 podman/docker ps 查找）。"""
    with contextlib.suppress(ContainerRuntimeError):
        shadow.close()


def run_with_shadow[T](
    start: Callable[[], ShadowMySQL],
    body: Callable[[ShadowMySQL], T],
    *,
    keep_container: bool = False,
    owned: bool = True,
) -> T:
    """单影子托管：拉起 → 业务 → 按所有权清理。

    owned=False（注入的影子）不接管生命周期；keep_container=True 保留自建容器调试。
    start 抛出的 ContainerRuntimeError 原样上抛，由调用方决定退出码语义。
    """
    shadow = start()
    try:
        return body(shadow)
    finally:
        if owned and not keep_container:
            close_shadow(shadow)


def run_with_two_shadows[T](
    start: Callable[[], ShadowMySQL],
    body: Callable[[ShadowMySQL, ShadowMySQL], T],
    *,
    keep_container: bool = False,
    owned: bool = True,
) -> T:
    """双影子托管（merge 专用）：任一拉起失败时清理已拉起的影子。

    用 except BaseException 而非 Exception：KeyboardInterrupt 等退出路径同样
    不能泄漏已拉起的容器（与旧 finally 模板行为对齐）。
    """
    first = start()
    try:
        second = start()
    except BaseException:
        if owned and not keep_container:
            close_shadow(first)
        raise
    try:
        return body(first, second)
    finally:
        if owned and not keep_container:
            close_shadow(first)
            close_shadow(second)
