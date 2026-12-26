"""合并产物的出处头：中文展示文本（机械生成脚本的人读元信息）。

时间戳只出现在头部，正文字节稳定（ADR-0010）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from modou import __version__
from modou.changeset.pack import PackResult, split_packed
from modou.merge.synthesize import SynthesisResult


def artifact_header(
    changeset_dir: Path, source_desc: str, fingerprint: str, pack: PackResult, synthesis: SynthesisResult
) -> str:
    """产物出处头；来源描述与指纹由调用方给定（PreviousState 的 kind/display 形态）。"""
    generated_at = datetime.now(UTC).isoformat(timespec="seconds")
    statements = len(split_packed(pack.packed_sql))
    lines = [
        "-- " + "=" * 77,
        "-- 墨斗（modou）净效果合并脚本：机械生成，请勿手改。",
        "-- 语义：上一状态 + 本产物 ≡ 上一状态 + 变更集（终态）；已通过结构 + 数据全维度等价验证。",
        f"-- 来源变更集：{changeset_dir.name}（{statements} 条语句）；上一状态：{source_desc}（指纹 {fingerprint}）",
        f"-- 摘要：净效果 DDL {len(synthesis.ddl_statements)} 条；保留 DML {len(synthesis.dml_kept)} 条；"
        f"过滤 DML {len(synthesis.filtered)} 条（作用于终态不存在的表）",
        f"-- 生成：modou {__version__}，{generated_at}",
        "-- 前导：SET NAMES utf8mb4（会话字符集）；SET FOREIGN_KEY_CHECKS=0/1（装配期顺序无关，执行完复位）。",
        "-- " + "=" * 77,
        "",
    ]
    return "\n".join(lines) + "\n"
