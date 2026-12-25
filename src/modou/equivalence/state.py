"""compare/merge 单侧状态的解析：快照 JSON 文件或实时库（版本地板校验）。

CLI 与 MCP 表面层共用；差异只在口令提示策略（allow_prompt）与错误翻译，
由调用方包装，不在本模块重复。
"""

from __future__ import annotations

from pathlib import Path

from pymysql.connections import Connection

from modou.equivalence.kernel import SideState, live_row_reader
from modou.params import PromptFn, mask_dsn, resolve_params
from modou.snapshot.compat import unsupported_version_errors
from modou.snapshot.introspect import read_database_inventory, read_meta
from modou.snapshot.model import Snapshot, snapshot_from_json

__all__ = ["load_snapshot_file", "resolve_side"]


def load_snapshot_file(path: Path, label: str) -> Snapshot:
    """读取快照 JSON；格式/权限错误统一为 ValueError（表面层映射退出码 2 / 工具错误）。"""
    try:
        return snapshot_from_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"cannot load {label} snapshot: {exc}") from exc


def resolve_side(
    value: str,
    label: str,
    databases: list[str],
    *,
    allow_prompt: bool,
    host: str | None = None,
    port: int | None = None,
    user: str | None = None,
    password: str | None = None,
    prompt: PromptFn | None = None,
) -> tuple[SideState, Connection | None]:
    """解析单侧状态；实时侧返回打开的连接（行读取延迟到比对期），调用方负责关闭。

    value 以 ``scheme://`` 形态出现时按实时 DSN 解析，否则视为快照 JSON 路径。
    实时侧必须显式给出对照库名单（对照范围不臆测）。
    """
    if "://" not in value:
        return SideState.from_snapshot(load_snapshot_file(Path(value), label), display=str(value)), None
    if not databases:
        raise ValueError(f"--database is required when {label} is a live DSN")
    params = resolve_params(value, host, port, user, password, allow_prompt=allow_prompt, prompt=prompt)
    conn = params.connect()
    try:
        meta = read_meta(conn)
        version_errors = unsupported_version_errors(meta)
        if version_errors:
            raise ValueError("; ".join(version_errors))
        inventories = {db: read_database_inventory(conn, db) for db in databases}
    except BaseException:
        conn.close()
        raise
    return (
        SideState.from_live(meta=meta, databases=inventories, display=mask_dsn(value), reader=live_row_reader(conn)),
        conn,
    )
