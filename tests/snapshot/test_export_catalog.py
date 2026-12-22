"""快照目录导出测试：TableDef.ddl → 外部引擎目录 JSON。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from modou.snapshot.export import export_catalog
from tests.optimize.conftest import make_snapshot


def test_export_catalog_builds_from_ddl(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_run_json(_exe: str, args: list[str], *, stdin_text: str, **kwargs: object) -> Any:
        captured["args"] = args
        captured["stdin"] = stdin_text

        return SimpleNamespace(
            returncode=0,
            report={
                "version": 1,
                "dialect": "mysql",
                "case_sensitive": False,
                "schemas": [{"name": "public", "complete": True, "tables": []}],
            },
        )

    monkeypatch.setattr("modou.snapshot.export.liannu.run_json", fake_run_json)
    catalog = export_catalog(make_snapshot(with_sample=True), liannu_bin="liannu")

    assert catalog["version"] == 1
    assert "--dialect" in captured["args"] and "mysql" in captured["args"]
    assert "CREATE TABLE `orders`" in captured["stdin"]


def test_export_catalog_empty_snapshot_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = make_snapshot(with_sample=True)
    for inventory in snapshot.databases.values():
        inventory.tables.clear()
    with pytest.raises(ValueError, match="no table DDL"):
        export_catalog(snapshot, liannu_bin="liannu")


def test_export_catalog_rejects_invalid_catalog_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "modou.snapshot.export.liannu.run_json",
        lambda *a, **k: SimpleNamespace(returncode=0, report={"unexpected": True}),
    )
    with pytest.raises(ValueError, match="invalid catalog"):
        export_catalog(make_snapshot(with_sample=True), liannu_bin="liannu")


def test_export_catalog_output_is_json_serializable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "modou.snapshot.export.liannu.run_json",
        lambda *a, **k: SimpleNamespace(returncode=0, report={"version": 1, "dialect": "mysql", "schemas": []}),
    )
    catalog = export_catalog(make_snapshot(with_sample=True), liannu_bin="liannu")
    assert json.dumps(catalog)  # 可直接供 analyze --catalog 临时文件使用
