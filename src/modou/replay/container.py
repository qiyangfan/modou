"""通过 podman/docker CLI 管理一次性 MySQL 影子容器，仅监听本机随机端口。"""

from __future__ import annotations

import contextlib
import secrets
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field

import pymysql

from modou.db import MysqlParams

STARTUP_TIMEOUT_SECONDS = 180


class ContainerRuntimeError(Exception):
    """容器拉起/销毁失败（环境问题，verify 映射退出码 2）。"""


def detect_container_cli() -> str | None:
    """探测可用的容器 CLI：podman 优先，docker 兼容兜底。"""
    for cli in ("podman", "docker"):
        if shutil.which(cli):
            return cli
    return None


@dataclass
class ShadowMySQL:
    image: str
    cli: str
    container_name: str
    root_password: str
    host: str = "127.0.0.1"
    port: int = 0
    _closed: bool = field(default=False, init=False, repr=False)

    @classmethod
    def start(
        cls, image: str, *, cli: str | None = None, startup_timeout: int = STARTUP_TIMEOUT_SECONDS
    ) -> ShadowMySQL:
        """拉起容器并等待 MySQL 就绪；失败时清理残留容器。"""
        resolved_cli = cli or detect_container_cli()
        if resolved_cli is None:
            raise ContainerRuntimeError("no container runtime found (tried: podman, docker)")
        shadow = cls(
            image=image,
            cli=resolved_cli,
            container_name=f"modou-shadow-{uuid.uuid4().hex[:12]}",
            root_password=secrets.token_urlsafe(24),
        )
        try:
            shadow._run_container()
            shadow._resolve_port()
            shadow._wait_ready(startup_timeout)
        except BaseException:
            # close 失败不得掩盖原始启动错误
            with contextlib.suppress(Exception):
                shadow.close()
            raise
        return shadow

    def close(self) -> None:
        """销毁容器（幂等）。"""
        if self._closed:
            return
        try:
            result = subprocess.run(  # noqa: S603  参数为列表且 shell=False，无注入面
                [self.cli, "rm", "-f", self.container_name],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise ContainerRuntimeError(f"failed to remove container {self.container_name}: {exc}") from exc
        if result.returncode != 0:
            details = result.stderr.strip() or result.stdout.strip()
            missing_messages = ("no such container", "no container with name or id", "container not found")
            if not any(message in details.casefold() for message in missing_messages):
                raise ContainerRuntimeError(
                    f"failed to remove container {self.container_name}: {details or f'exit status {result.returncode}'}"
                )
        self._closed = True

    def connect_params(self) -> MysqlParams:
        return MysqlParams(host=self.host, port=self.port, user="root", password=self.root_password)

    def _run_container(self) -> None:
        try:
            result = subprocess.run(  # noqa: S603  参数为列表且 shell=False，无注入面
                [
                    self.cli,
                    "run",
                    "-d",
                    "--name",
                    self.container_name,
                    "-e",
                    f"MYSQL_ROOT_PASSWORD={self.root_password}",
                    "-p",
                    "127.0.0.1::3306",
                    self.image,
                ],
                capture_output=True,
                text=True,
                timeout=300,  # 镜像拉取可能耗时较长。
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ContainerRuntimeError(f"container start timed out: {exc}") from exc
        except OSError as exc:
            raise ContainerRuntimeError(f"container CLI failed: {exc}") from exc
        if result.returncode != 0:
            raise ContainerRuntimeError(f"container start failed: {result.stderr.strip()}")

    def _resolve_port(self) -> None:
        try:
            result = subprocess.run(  # noqa: S603  参数为列表且 shell=False，无注入面
                [self.cli, "port", self.container_name, "3306"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            # 容器 CLI 异常统一收敛为 ContainerRuntimeError
            raise ContainerRuntimeError(f"cannot resolve container port: {exc}") from exc
        if result.returncode != 0 or not result.stdout.strip():
            raise ContainerRuntimeError(f"cannot resolve container port: {result.stderr.strip()}")
        # 输出形如 127.0.0.1:32768；只取首行，畸形输出收敛为 ContainerRuntimeError
        line = result.stdout.strip().splitlines()[0]
        try:
            self.port = int(line.rsplit(":", 1)[1])
        except (IndexError, ValueError) as exc:
            raise ContainerRuntimeError(f"cannot parse container port from {line!r}") from exc

    def _wait_ready(self, timeout: int) -> None:
        """轮询直到 MySQL 可连且 SELECT 1 成功（镜像初始化期间会重启内部服务）。"""

        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                conn = self.connect_params().connect(connect_timeout=3)
                try:
                    with conn.cursor() as cursor:
                        cursor.execute("SELECT 1")
                        cursor.fetchone()
                finally:
                    conn.close()
                return
            except pymysql.err.MySQLError as exc:
                last_error = exc
                time.sleep(1.0)
        raise ContainerRuntimeError(f"mysql not ready within {timeout}s: {last_error}")
