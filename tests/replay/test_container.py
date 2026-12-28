"""容器启动失败与销毁失败必须被明确处理。"""

from __future__ import annotations

import subprocess

import pytest

from modou.replay import container
from modou.replay.container import ContainerRuntimeError, ShadowMySQL


def _completed(returncode: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["docker", "rm"], returncode=returncode, stdout="", stderr=stderr)


def test_keyboard_interrupt_during_readiness_removes_started_container(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def interrupt(_self: ShadowMySQL, _timeout: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(ShadowMySQL, "_run_container", lambda _self: None)
    monkeypatch.setattr(ShadowMySQL, "_resolve_port", lambda _self: None)
    monkeypatch.setattr(ShadowMySQL, "_wait_ready", interrupt)

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return _completed(0)

    monkeypatch.setattr(container.subprocess, "run", run)

    with pytest.raises(KeyboardInterrupt):
        ShadowMySQL.start("mysql:8", cli="docker")

    assert len(calls) == 1
    assert calls[0][1:3] == ["rm", "-f"]


def test_close_raises_when_runtime_cannot_remove_container(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(container.subprocess, "run", lambda *_args, **_kwargs: _completed(1, "daemon unavailable"))
    shadow = ShadowMySQL(image="mysql:8", cli="docker", container_name="modou-shadow-test", root_password="secret")

    with pytest.raises(ContainerRuntimeError, match="daemon unavailable"):
        shadow.close()


@pytest.mark.parametrize("message", ["No such container: missing", "Error: no container with name or ID: missing"])
def test_close_treats_already_missing_container_as_success(monkeypatch: pytest.MonkeyPatch, message: str) -> None:
    monkeypatch.setattr(container.subprocess, "run", lambda *_args, **_kwargs: _completed(1, message))
    shadow = ShadowMySQL(image="mysql:8", cli="docker", container_name="missing", root_password="secret")

    shadow.close()


def test_close_success_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        return _completed(0)

    monkeypatch.setattr(container.subprocess, "run", run)
    shadow = ShadowMySQL(image="mysql:8", cli="docker", container_name="modou-shadow-test", root_password="secret")

    shadow.close()
    shadow.close()

    assert calls == 1
