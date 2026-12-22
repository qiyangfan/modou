"""由快照构建外部引擎目录，解锁依赖 schema 的规范审核规则。

lint 层级低于 snapshot（不能反向 import），故目录导出落在本层：snapshot 可向下
消费共享适配层 modou.liannu。导出只读快照内存对象，逐表取归一化建表原文喂引擎
catalog 面。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from modou import liannu
from modou.snapshot.model import Snapshot, snapshot_from_json


def export_catalog(snapshot: Snapshot, *, liannu_bin: str, dialect: str = "mysql") -> dict[str, Any]:
    """把快照内全部表的建表 DDL 喂给引擎 catalog 面，返回已校验的目录 JSON 对象。"""
    ddl_statements = [
        table.ddl for inventory in snapshot.databases.values() for table in inventory.tables.values() if table.ddl
    ]
    if not ddl_statements:
        raise ValueError("snapshot has no table DDL to build a catalog from")
    run = liannu.run_json(liannu_bin, ["catalog", "--dialect", dialect], stdin_text="\n".join(ddl_statements))
    return liannu.validate_catalog(run.report)


def build_catalog_from_file(snapshot_path: Path, *, liannu_bin: str, dialect: str = "mysql") -> dict[str, Any]:
    """读取快照文件并构建目录；文件/结构错误向上抛（调用方映射退出码 2）。"""
    snapshot = snapshot_from_json(snapshot_path.read_text(encoding="utf-8"))
    return export_catalog(snapshot, liannu_bin=liannu_bin, dialect=dialect)
