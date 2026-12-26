"""快照文件加载单源的直接用例（B6）：异常统一、label 进入文案。"""

from __future__ import annotations

from pathlib import Path

import pytest

from modou.snapshot.loader import SnapshotLoadError, load_snapshot_file


def test_missing_file_raises_snapshot_load_error(tmp_path: Path) -> None:
    with pytest.raises(SnapshotLoadError, match="cannot load baseline snapshot"):
        load_snapshot_file(tmp_path / "nope.json", "baseline")


def test_malformed_json_raises_snapshot_load_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    with pytest.raises(SnapshotLoadError, match="cannot load target snapshot"):
        load_snapshot_file(bad, "target")


def test_snapshot_load_error_is_value_error() -> None:
    """调用方按 ValueError 捕获即可覆盖全部加载失败（保持旧 except 口径兼容）。"""
    assert issubclass(SnapshotLoadError, ValueError)
