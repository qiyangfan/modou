"""快照 JSON 文件加载单源：全仓 9 处 `snapshot_from_json(read_text)` 收敛到这一处。

调用方只捕 `SnapshotLoadError`（ValueError 子类，保持旧 except 口径兼容），
错误文案自带 label；退出码/ToolError 映射留在各表面层。
"""

from __future__ import annotations

from pathlib import Path

from modou.snapshot.model import Snapshot, snapshot_from_json


class SnapshotLoadError(ValueError):
    """快照文件不可读或格式非法（缺文件/权限/JSON/结构字段）。"""


def load_snapshot_file(path: Path, label: str = "snapshot") -> Snapshot:
    """读取快照 JSON；格式/权限错误统一抛 SnapshotLoadError（文案含 label）。"""
    try:
        return snapshot_from_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        raise SnapshotLoadError(f"cannot load {label} snapshot: {exc}") from exc
