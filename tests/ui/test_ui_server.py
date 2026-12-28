"""报告 UI 的 Python 侧测试：加载门禁、回环绑定、静态资源边界与端到端冒烟。"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from modou.ui import ReportLoadError, load_report, run_ui
from modou.ui.server import UiBindError


def _open(url, timeout: float = 10):
    """请求本文件构造的本地回环 URL；边界路径另行断言。"""
    return urllib.request.urlopen(url, timeout=timeout)  # noqa: S310


def _write_report(tmp_path: Path, name: str, payload: dict) -> Path:
    f = tmp_path / name
    f.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return f


VERIFY_OK = {
    "report_kind": "verify",
    "report_version": 1,
    "exit_code": 0,
    "summary": {"missing_execution": 0, "wrong_execution": 0, "historical_drift": 0},
    "env_errors": [],
    "databases": {},
}
OPTIMIZE_OK = {
    "report_kind": "optimize",
    "report_version": 1,
    "exit_code": 0,
    "env_errors": [],
    "input_errors": [],
    "advisor": {"configured": False},
    "evidence_env": {"note": "", "tables": []},
    "databases": {},
}
LINT_OK = {"report_kind": "lint", "report_version": 1, "exit_code": 0, "summary": {"hits": 0}, "hits": []}
DRIFT_OK = {
    "report_kind": "patrol_drift",
    "report_version": 1,
    "exit_code": 0,
    "summary": {"added": 0, "removed": 0, "changed": 0, "databases_with_findings": 0},
    "databases": {},
}
UNUSED_OK = {
    "report_kind": "patrol_unused_indexes",
    "report_version": 1,
    "exit_code": 0,
    "uptime_seconds": None,
    "observe_days": 7,
    "usages": [],
    "redundancies": [],
}
SLOWLOG_OK = {
    "report_kind": "patrol_slowlog",
    "report_version": 1,
    "exit_code": 0,
    "source_file": "slow.log",
    "entries_parsed": 0,
    "skipped_lines": 0,
    "top": [],
}
SUMMARY_OK = {
    "report_kind": "patrol_summary",
    "report_version": 1,
    "exit_code": 1,
    "inputs": {"drift": "drift.json", "unused": None, "slowlog": None},
    "signals": {"drift": {"exit_code": 1, "added": 1, "removed": 0, "changed": 0, "objects": []}},
}
COMPARE_OK = {
    "report_kind": "compare",
    "report_version": 1,
    "exit_code": 0,
    "env_errors": [],
    "left": {"kind": "snapshot", "source": "left.json"},
    "right": {"kind": "snapshot", "source": "right.json"},
    "data_coverage": {"status": "not_examined", "scope": None, "note": "结构等价、数据未验证"},
    "summary": {"structure_differences": 0, "data_differences": 0, "databases_with_findings": 0},
    "databases": {},
    "data": {},
}
MERGE_OK = {
    "report_kind": "merge",
    "report_version": 1,
    "exit_code": 0,
    "env_errors": [],
    "output": {"path": "out.sql", "written": True},
    "changeset": {"dir": "changes", "files": 1, "statements": 1},
    "previous": {"kind": "snapshot", "source": "base.json", "fingerprint": "0123456789abcdef"},
    "artifact": {
        "ddl_statements": 1,
        "dml_statements": 0,
        "databases": ["app"],
        "tables_created": 1,
        "tables_altered": 0,
        "tables_dropped": 0,
        "objects_changed": 0,
    },
    "filtered_dml": [],
    "verification": {"passed": True, "structure_differences": 0, "data_differences": 0},
}


class TestLoadReport:
    def test_verify_shape_detected(self, tmp_path) -> None:
        report = load_report(_write_report(tmp_path, "verify.json", VERIFY_OK))
        assert report.kind == "verify"
        assert report.version == 1

    def test_populated_collections_accept_kernel_shapes(self, tmp_path) -> None:
        """九种报告的集合字段按内核真实形状填充时必须全部可加载（UI 不拒绝自家产物）。"""
        conclusion = {
            "object_type": "table",
            "object_name": "orders",
            "kind": "wrong_execution",
            "dimensions": ["columns"],
            "details": [{"dimension": "columns", "path": "columns.remark", "expected": "-", "actual": "varchar(10)"}],
        }
        cases = {
            "verify.json": {
                **VERIFY_OK,
                "pack_warnings": [
                    {
                        "source_file": "V01__a.sql",
                        "statement_index": 1,
                        "kind": "notice",
                        "level": "info",
                        "message": "跳号",
                    }
                ],
                "databases": {"shop": [conclusion]},
            },
            "drift.json": {
                **DRIFT_OK,
                "databases": {
                    "shop": [
                        {
                            "object_type": "table",
                            "object_name": "orders",
                            "category": "changed",
                            "dimensions": ["columns"],
                            "details": [{"path": "columns.remark", "expected": "-", "actual": "varchar(10)"}],
                        }
                    ]
                },
            },
            "compare.json": {
                **COMPARE_OK,
                "databases": {"shop": [conclusion]},
                "data": {
                    "shop": [
                        {
                            "table": "orders",
                            "scope": "full",
                            "anchor": "primary_key",
                            "rows_left": 1,
                            "rows_right": 2,
                            "added": 0,
                            "removed": 1,
                            "changed": 0,
                            "truncated": False,
                            "details": [{"anchor": 1, "side": "left"}],
                            "note": "",
                        }
                    ]
                },
            },
            "lint.json": {
                **LINT_OK,
                "hits": [
                    {"rule_id": "R1", "level": "error", "file": "a.sql", "line": 1, "message": "m", "suggestion": ""}
                ],
            },
            "unused.json": {
                **UNUSED_OK,
                "usages": [{"database": "shop", "table": "t", "index_name": "idx", "status": "confirmed_unused"}],
                "redundancies": [{"database": "shop", "table": "t", "redundant_index": "a", "dominant_index": "b"}],
            },
            "slowlog.json": {
                **SLOWLOG_OK,
                "top": [{"fingerprint": "fp", "count": 3, "query_time_total": 1.5, "rows_examined_total": 9}],
            },
            "summary.json": {
                **SUMMARY_OK,
                "signals": {
                    "drift": {
                        "exit_code": 1,
                        "added": 1,
                        "removed": 0,
                        "changed": 0,
                        "objects": [{"database": "shop"}],
                    },
                    "unused": {"exit_code": 0, "items": [{"database": "shop", "table": "t"}]},
                    "slowlog": {"exit_code": 0, "top": [{"fingerprint": "fp", "count": 1}]},
                },
            },
            "optimize.json": {
                **OPTIMIZE_OK,
                "evidence_env": {"note": "n", "tables": [{"database": "shop", "table": "orders"}]},
                "databases": {
                    "shop": {
                        "statements": [
                            {
                                "index": 1,
                                "sql": "SELECT 1",
                                "baseline": {"cost": 1.0, "tables": [{"table": "orders", "access": "ALL"}]},
                                "findings": [{"message": "全表扫描", "source": "rule"}],
                                "suggestions": [
                                    {
                                        "source": "rule",
                                        "kind": "index",
                                        "content": "ADD INDEX",
                                        "status": "measured",
                                        "rows_before": [{"table": "orders", "rows": 10}],
                                        "rows_after": [{"table": "orders", "rows": 2}],
                                        "side_effects": [{"kind": "write", "message": "写放大"}],
                                    }
                                ],
                            }
                        ]
                    }
                },
            },
            "merge.json": {
                **MERGE_OK,
                "filtered_dml": [
                    {"source_file": "V01__a.sql", "statement_index": 1, "sql": "DELETE", "reason": "retired_table"}
                ],
                "verification": {
                    "passed": False,
                    "structure_differences": 1,
                    "data_differences": 0,
                    "findings": {
                        "databases": {"shop": [conclusion]},
                        "data": {"shop": [{"table": "orders", "details": [{"anchor": 1}]}]},
                    },
                },
            },
        }
        for name, payload in cases.items():
            report = load_report(_write_report(tmp_path, name, payload))
            assert report.kind == payload["report_kind"], name

    def test_legacy_verify_with_populated_collections_loads(self, tmp_path) -> None:
        """冻结版 verify（无 report_kind）携带完整集合时仍须可读。"""
        legacy = {
            k: v
            for k, v in {
                **VERIFY_OK,
                "databases": {
                    "shop": [
                        {
                            "object_type": "table",
                            "object_name": "orders",
                            "kind": "missing_execution",
                            "dimensions": [],
                            "details": [],
                        }
                    ]
                },
            }.items()
            if k != "report_kind"
        }
        report = load_report(_write_report(tmp_path, "legacy.json", legacy))
        assert report.kind == "verify"

    def test_legacy_verify_without_report_kind_loads(self, tmp_path) -> None:
        """冻结的 v1 verify 报告没有 report_kind，仍须可读。"""
        legacy = {k: v for k, v in VERIFY_OK.items() if k != "report_kind"}
        report = load_report(_write_report(tmp_path, "legacy.json", legacy))
        assert report.kind == "verify"
        assert report.version == 1

    def test_explicit_kinds(self, tmp_path) -> None:
        for name, payload in (
            ("optimize.json", OPTIMIZE_OK),
            ("lint.json", LINT_OK),
            ("drift.json", DRIFT_OK),
            ("unused.json", UNUSED_OK),
            ("slowlog.json", SLOWLOG_OK),
            ("summary.json", SUMMARY_OK),
            ("compare.json", COMPARE_OK),
            ("merge.json", MERGE_OK),
        ):
            report = load_report(_write_report(tmp_path, name, payload))
            assert report.kind == payload["report_kind"]

    def test_missing_kind_on_non_verify_shape_is_rejected(self, tmp_path) -> None:
        legacy = {k: v for k, v in OPTIMIZE_OK.items() if k != "report_kind"}
        with pytest.raises(ReportLoadError, match="unknown report kind"):
            load_report(_write_report(tmp_path, "legacy-optimize.json", legacy))

    def test_truncated_verify_report_is_rejected(self, tmp_path) -> None:
        truncated = {"report_kind": "verify", "report_version": 1, "exit_code": 0}
        with pytest.raises(ReportLoadError, match="missing required fields"):
            load_report(_write_report(tmp_path, "truncated-verify.json", truncated))

    @pytest.mark.parametrize(
        "kind",
        [
            "verify",
            "optimize",
            "lint",
            "patrol_drift",
            "patrol_unused_indexes",
            "patrol_slowlog",
            "patrol_summary",
            "compare",
            "merge",
        ],
    )
    def test_truncated_report_kinds_are_rejected(self, tmp_path, kind: str) -> None:
        truncated = {"report_kind": kind, "report_version": 1, "exit_code": 0}
        with pytest.raises(ReportLoadError, match="missing required fields"):
            load_report(_write_report(tmp_path, f"truncated-{kind}.json", truncated))

    def test_invalid_report_field_shapes_are_rejected(self, tmp_path) -> None:
        invalid_summary = {**VERIFY_OK, "summary": []}
        with pytest.raises(ReportLoadError, match="field 'summary' must be dict"):
            load_report(_write_report(tmp_path, "invalid-summary.json", invalid_summary))
        invalid_exit_code = {**VERIFY_OK, "exit_code": True}
        with pytest.raises(ReportLoadError, match="field 'exit_code' must be int"):
            load_report(_write_report(tmp_path, "invalid-exit-code.json", invalid_exit_code))

    def test_unknown_kind_rejected_listing_supported(self, tmp_path) -> None:
        f = _write_report(tmp_path, "x.json", {"report_kind": "alien", "report_version": 1})
        with pytest.raises(ReportLoadError, match="supported reports"):
            load_report(f)

    def test_wrong_version_rejected(self, tmp_path) -> None:
        f = _write_report(tmp_path, "x.json", {"report_kind": "lint", "report_version": 99})
        with pytest.raises(ReportLoadError, match="version"):
            load_report(f)

    def test_unreadable_rejected(self, tmp_path) -> None:
        with pytest.raises(ReportLoadError, match="cannot read"):
            load_report(tmp_path / "missing.json")

    def test_malformed_json_rejected(self, tmp_path) -> None:
        f = tmp_path / "broken.json"
        f.write_text("{not json", encoding="utf-8")
        with pytest.raises(ReportLoadError, match="cannot read"):
            load_report(f)


class TestBindGuard:
    def test_non_loopback_rejected(self, tmp_path) -> None:
        f = _write_report(tmp_path, "v.json", VERIFY_OK)
        with pytest.raises(UiBindError, match="loopback"):
            run_ui([f], bind="0.0.0.0", open_browser=False)  # noqa: S104  断言绑定守卫拒绝


class TestServerE2E:
    def test_api_and_static_served_loopback_only(self, tmp_path) -> None:
        f = _write_report(tmp_path, "v.json", VERIFY_OK)
        server, _reports = run_ui([f], port=0, bind="127.0.0.1", open_browser=False)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        # 只允许监听 127.0.0.1
        assert server.server_address[0] == "127.0.0.1"
        try:
            # 报告清单端点
            with _open(f"{base}/api/reports", timeout=10) as response:
                payload = json.loads(response.read().decode("utf-8"))
            assert payload["reports"][0]["kind"] == "verify"
            # 报告数据端点；id 是绝对路径，非 ASCII 由编码测试覆盖
            report_id = payload["reports"][0]["id"]
            with _open(f"{base}/api/reports/{report_id}", timeout=10) as response:
                data = json.loads(response.read().decode("utf-8"))
            assert data["data"]["exit_code"] == 0
            # 页面与静态资源
            with _open(base + "/", timeout=10) as response:
                assert b'<div id="app">' in response.read()
            # 未知报告 id → 404
            try:
                _open(f"{base}/api/reports/nonexistent", timeout=10)
                raise AssertionError("expected 404")
            except urllib.error.HTTPError as exc:
                assert exc.code == 404
        finally:
            server.shutdown()
            server.server_close()


class TestReviewRegressions:
    """覆盖清单契约、URL 编码、Host 校验、版本门禁和路径去重。"""

    def test_boolean_version_rejected(self, tmp_path) -> None:
        # bool 是 int 子类：True == 1 不得冒充 v1
        f = _write_report(tmp_path, "b.json", {"report_kind": "lint", "report_version": True})
        with pytest.raises(ReportLoadError, match="version"):
            load_report(f)

    def test_duplicate_report_paths_deduped(self, tmp_path) -> None:
        f = _write_report(tmp_path, "v.json", VERIFY_OK)
        server, reports = run_ui([f, f], port=0, bind="127.0.0.1", open_browser=False)
        try:
            assert len(reports) == 1
        finally:
            server.shutdown()
            server.server_close()

    def test_non_ascii_report_path_loads_via_encoded_id(self, tmp_path) -> None:
        d = tmp_path / "中文 目录"
        d.mkdir()
        f = _write_report(d, "验 证.json", VERIFY_OK)
        server, _reports = run_ui([f], port=0, bind="127.0.0.1", open_browser=False)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with _open(f"{base}/api/reports", timeout=10) as response:
                payload = json.loads(response.read().decode("utf-8"))
            report_id = payload["reports"][0]["id"]
            assert "中文" in report_id
            encoded = urllib.parse.quote(report_id, safe="")
            with _open(f"{base}/api/reports/{encoded}", timeout=10) as response:
                data = json.loads(response.read().decode("utf-8"))
            assert data["data"]["exit_code"] == 0
        finally:
            server.shutdown()
            server.server_close()

    def test_non_loopback_host_header_rejected(self, tmp_path) -> None:
        """DNS rebinding 防护：非回环 Host 头一律 403。"""
        f = _write_report(tmp_path, "v.json", VERIFY_OK)
        server, _reports = run_ui([f], port=0, bind="127.0.0.1", open_browser=False)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            req = urllib.request.Request(f"{base}/api/reports")  # noqa: S310  本地回环
            req.add_header("Host", "evil.example.com")
            try:
                _open(req, timeout=10)
                raise AssertionError("expected 403")
            except urllib.error.HTTPError as exc:
                assert exc.code == 403
        finally:
            server.shutdown()
            server.server_close()

    def test_traversal_attempts_rejected(self, tmp_path) -> None:
        f = _write_report(tmp_path, "v.json", VERIFY_OK)
        server, _reports = run_ui([f], port=0, bind="127.0.0.1", open_browser=False)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            for path in (
                "/../pyproject.toml",
                "/%2e%2e/pyproject.toml",
                "/..%2fpyproject.toml",
                "/%00",
                "//etc/passwd",
            ):
                try:
                    _open(f"{base}{path}", timeout=10)
                    raise AssertionError(f"expected 404 for {path}")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 404, path
        finally:
            server.shutdown()
            server.server_close()

    def test_bind_ipv6_loopback_rejected(self) -> None:
        # ::1 不在白名单，显式拒绝
        with pytest.raises(UiBindError, match="loopback"):
            run_ui([], bind="::1", open_browser=False)


class TestRenderedCollectionValidation:
    """渲染前集合校验：集合元素形状损坏时报错并指名嵌套字段（输入错误 → 退出码 2）。"""

    def test_verify_dimensions_items_must_be_strings(self, tmp_path) -> None:
        payload = {
            **VERIFY_OK,
            "databases": {
                "shop": [{"object_type": "table", "object_name": "orders", "dimensions": [1], "details": []}]
            },
        }
        with pytest.raises(ReportLoadError, match=r"field 'databases\.shop\[0\]\.dimensions\[0\]'"):
            load_report(_write_report(tmp_path, "v.json", payload))

    def test_verify_database_group_must_be_list_of_objects(self, tmp_path) -> None:
        with pytest.raises(ReportLoadError, match=r"field 'databases\.shop' must be a list"):
            load_report(_write_report(tmp_path, "v.json", {**VERIFY_OK, "databases": {"shop": {}}}))
        with pytest.raises(ReportLoadError, match=r"field 'databases\.shop\[0\]' must contain only dict"):
            load_report(_write_report(tmp_path, "v2.json", {**VERIFY_OK, "databases": {"shop": ["x"]}}))

    def test_verify_pack_warnings_rejected_when_not_object_list(self, tmp_path) -> None:
        with pytest.raises(ReportLoadError, match=r"field 'pack_warnings' must be a list"):
            load_report(_write_report(tmp_path, "v.json", {**VERIFY_OK, "pack_warnings": {"k": 1}}))
        with pytest.raises(ReportLoadError, match=r"field 'pack_warnings\[0\]' must contain only dict"):
            load_report(_write_report(tmp_path, "v2.json", {**VERIFY_OK, "pack_warnings": ["boom"]}))

    def test_compare_data_details_items_must_be_objects(self, tmp_path) -> None:
        payload = {**COMPARE_OK, "data": {"shop": [{"table": "orders", "details": ["bad"]}]}}
        with pytest.raises(ReportLoadError, match=r"field 'data\.shop\[0\]\.details\[0\]'"):
            load_report(_write_report(tmp_path, "c.json", payload))

    def test_lint_hits_items_must_be_objects(self, tmp_path) -> None:
        with pytest.raises(ReportLoadError, match=r"field 'hits\[0\]' must contain only dict"):
            load_report(_write_report(tmp_path, "l.json", {**LINT_OK, "hits": [1]}))

    def test_slowlog_top_items_must_be_objects(self, tmp_path) -> None:
        with pytest.raises(ReportLoadError, match=r"field 'top\[0\]' must contain only dict"):
            load_report(_write_report(tmp_path, "s.json", {**SLOWLOG_OK, "top": [1]}))

    def test_summary_signal_collections_validated(self, tmp_path) -> None:
        payload = {**SUMMARY_OK, "signals": {"drift": {"exit_code": 1, "objects": [{"database": "shop"}, 2]}}}
        with pytest.raises(ReportLoadError, match=r"field 'signals\.drift\.objects\[1\]'"):
            load_report(_write_report(tmp_path, "sum.json", payload))
        bad_section = {**SUMMARY_OK, "signals": {"drift": []}}
        with pytest.raises(ReportLoadError, match=r"field 'signals\.drift' must be an object"):
            load_report(_write_report(tmp_path, "sum2.json", bad_section))

    def test_optimize_statement_collections_validated(self, tmp_path) -> None:
        base = {
            "shop": {
                "statements": [{"index": 1, "sql": "SELECT 1", "suggestions": [{"kind": "index", "rows_before": "x"}]}]
            }
        }
        with pytest.raises(
            ReportLoadError, match=r"field 'databases\.shop\.statements\[0\]\.suggestions\[0\]\.rows_before'"
        ):
            load_report(_write_report(tmp_path, "o.json", {**OPTIMIZE_OK, "databases": base}))
        bad_statements = {"shop": {"statements": {"index": 1}}}
        with pytest.raises(ReportLoadError, match=r"field 'databases\.shop\.statements' must be a list"):
            load_report(_write_report(tmp_path, "o2.json", {**OPTIMIZE_OK, "databases": bad_statements}))
        bad_group = {"shop": []}
        with pytest.raises(ReportLoadError, match=r"field 'databases\.shop' must be an object"):
            load_report(_write_report(tmp_path, "o3.json", {**OPTIMIZE_OK, "databases": bad_group}))

    def test_merge_collections_validated(self, tmp_path) -> None:
        with pytest.raises(ReportLoadError, match=r"field 'filtered_dml\[0\]' must contain only dict"):
            load_report(_write_report(tmp_path, "m.json", {**MERGE_OK, "filtered_dml": [1]}))
        findings = {"databases": {"shop": [{"object_name": "orders", "dimensions": [None], "details": []}]}}
        payload = {**MERGE_OK, "verification": {"passed": False, "findings": findings}}
        with pytest.raises(
            ReportLoadError, match=r"field 'verification\.findings\.databases\.shop\[0\]\.dimensions\[0\]'"
        ):
            load_report(_write_report(tmp_path, "m2.json", payload))
        bad_findings = {"data": "not-a-group"}
        with pytest.raises(ReportLoadError, match=r"field 'verification\.findings\.data' must be an object"):
            load_report(_write_report(tmp_path, "m3.json", {**MERGE_OK, "verification": {"findings": bad_findings}}))
