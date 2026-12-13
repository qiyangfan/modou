"""compare CLI 表面层用例：参数校验、退出码 0/1/2 与双出口（不连库）。"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from modou.cli import app
from modou.snapshot.model import (
    DatabaseInventory,
    Snapshot,
    SnapshotMeta,
    TableDef,
    snapshot_to_json,
)

runner = CliRunner()


def _meta() -> SnapshotMeta:
    return SnapshotMeta("8.4.6", "MySQL", "utf8mb4", "utf8mb4_0900_ai_ci", 0, "")


def _snapshot_file(path: Path, *, comment: str = "", table_name: str = "orders") -> Path:
    inventory = DatabaseInventory(
        name="shop",
        charset="utf8mb4",
        collation="utf8mb4_0900_ai_ci",
        tables={
            table_name: TableDef(
                name=table_name,
                engine="InnoDB",
                collation="utf8mb4_0900_ai_ci",
                comment=comment,
                create_options="",
                ddl=f"CREATE TABLE `{table_name}` (`id` int NOT NULL, PRIMARY KEY (`id`))",
                columns=[],
                indexes=[],
            )
        },
    )
    snapshot = Snapshot(
        format_version=2, tool_version="t", captured_at="c", meta=_meta(), databases={"shop": inventory}
    )
    path.write_text(snapshot_to_json(snapshot), encoding="utf-8")
    return path


def test_identical_snapshots_exit_ok(tmp_path: Path) -> None:
    left = _snapshot_file(tmp_path / "l.json")
    right = _snapshot_file(tmp_path / "r.json")
    result = runner.invoke(app, ["compare", "--left", str(left), "--right", str(right)])
    assert result.exit_code == 0, result.output
    assert "结构等价、数据未验证" in result.output


def test_different_snapshots_exit_diff_with_report(tmp_path: Path) -> None:
    left = _snapshot_file(tmp_path / "l.json")
    right = _snapshot_file(tmp_path / "r.json", comment="运单表")
    report = tmp_path / "cmp.json"
    result = runner.invoke(app, ["compare", "--left", str(left), "--right", str(right), "--report-json", str(report)])
    assert result.exit_code == 1, result.output
    assert "表 `orders`" in result.output
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["report_kind"] == "compare"
    assert payload["exit_code"] == 1
    assert payload["databases"]["shop"][0]["object_name"] == "orders"


def test_missing_snapshot_file_exit_error(tmp_path: Path) -> None:
    left = _snapshot_file(tmp_path / "l.json")
    result = runner.invoke(app, ["compare", "--left", str(left), "--right", str(tmp_path / "nope.json")])
    assert result.exit_code == 2
    assert "cannot" in result.output or "load" in result.output


def test_live_side_requires_database(tmp_path: Path) -> None:
    """任一侧为实时 DSN 时必须显式给 --database（对照范围不臆测）。"""
    left = _snapshot_file(tmp_path / "l.json")
    result = runner.invoke(app, ["compare", "--left", str(left), "--right", "mysql://root:pw@127.0.0.1:1"])
    assert result.exit_code == 2
    assert "--database" in result.output


def test_live_side_unreachable_exit_error(tmp_path: Path) -> None:
    left = _snapshot_file(tmp_path / "l.json")
    result = runner.invoke(
        app,
        ["compare", "--left", str(left), "--right", "mysql://root:pw@127.0.0.1:1", "-d", "shop"],
    )
    assert result.exit_code == 2


def test_with_data_without_samples_stays_qualified(tmp_path: Path) -> None:
    """--with-data 开启但两侧快照无采样行：显式限定，不越权声称全维度等价。"""
    left = _snapshot_file(tmp_path / "l.json")
    right = _snapshot_file(tmp_path / "r.json")
    result = runner.invoke(app, ["compare", "--left", str(left), "--right", str(right), "--with-data"])
    assert result.exit_code == 0, result.output
    assert "数据未验证" in result.output
