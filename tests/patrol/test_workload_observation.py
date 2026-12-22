"""patrol 负载分析测试：聚合→观测转换、编排编排与披露节。"""

from __future__ import annotations

from typing import Any

import pytest

from modou.patrol.slowlog import (
    WORKLOAD_MAX_DURATION_MS,
    WORKLOAD_MAX_RECORDS,
    WORKLOAD_MIN_ROWS_READ,
    SlowAggregate,
    SlowlogReport,
    analyze_workload,
    workload_input_from_report,
)


def _report(top: list[SlowAggregate] | None = None) -> SlowlogReport:
    return SlowlogReport(source_file="slow.log", entries_parsed=len(top or []), top=top or [])


def _agg(
    fingerprint: str, count: int, total: float, maximum: float, rows: int, sample: str = "SELECT 1"
) -> SlowAggregate:
    return SlowAggregate(
        fingerprint=fingerprint,
        count=count,
        query_time_total=total,
        query_time_max=maximum,
        rows_examined_total=rows,
        sample=sample,
    )


class TestWorkloadInputConversion:
    def test_field_mapping_integer_and_order(self) -> None:
        report = _report(
            [
                _agg("fp-a", count=12, total=1.5004, maximum=1.5, rows=99999, sample="SELECT * FROM orders"),
                _agg("fp-b", count=1, total=0.2, maximum=0.2, rows=10),
            ]
        )
        payload, truncated = workload_input_from_report(report)

        assert truncated == 0
        assert payload["dialect"] == "mysql"
        observations = payload["observations"]
        assert len(observations) == 2
        first = observations[0]
        assert first["kind"] == "aggregate_observation"
        assert first["sql"] == "SELECT * FROM orders"  # 样本语句附带
        metrics = {(m["metric_id"], m["statistic"]): m for m in first["metrics"]}
        assert metrics[("executions.count", "sum")]["value"]["coefficient"] == 12
        # 毫秒整数化：1.5004s → 1500ms（四舍五入口径）
        assert metrics[("duration.execution", "sum")]["value"]["coefficient"] == 1500
        assert metrics[("duration.execution", "max")]["value"]["coefficient"] == 1500
        assert metrics[("rows.read", "sum")]["value"]["coefficient"] == 99999
        # 第二条观测保序
        assert observations[1]["identity"]["native_id"] != first["identity"]["native_id"]

    def test_thresholds_and_ranking_defaults(self) -> None:
        payload, _ = workload_input_from_report(_report([_agg("fp-a", 1, 0.1, 0.1, 1)]))
        policy = payload["policy"]
        thresholds = {(t["metric_id"], t["statistic"]): t["value"]["coefficient"] for t in policy["thresholds"]}
        assert thresholds[("duration.execution", "max")] == WORKLOAD_MAX_DURATION_MS == 1000
        assert thresholds[("rows.read", "sum")] == WORKLOAD_MIN_ROWS_READ == 100000
        assert policy["ranking"]["metric_id"] == "duration.execution"

    def test_truncation_at_limit(self) -> None:
        many = [_agg(f"fp-{i}", 1, 0.1, 0.1, 1) for i in range(WORKLOAD_MAX_RECORDS + 5)]
        payload, truncated = workload_input_from_report(_report(many))
        assert len(payload["observations"]) == WORKLOAD_MAX_RECORDS
        assert truncated == 5


class TestWorkloadOrchestration:
    def test_configured_attaches_analysis(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured: dict[str, Any] = {}

        def fake_workload(_exe: str, payload: dict[str, Any]) -> dict[str, Any]:
            captured["payload"] = payload
            return {
                "status": "BLOCKED",
                "findings": [
                    {
                        "identity": {"native_id": "fp-0000"},
                        "metric_id": "duration.execution",
                        "statistic": "max",
                        "unit": "ms",
                        "observed": {"coefficient": 1500, "scale": 0},
                        "threshold_value": {"coefficient": 1000, "scale": 0},
                    }
                ],
                "record_count": 1,
            }

        monkeypatch.setattr("modou.patrol.slowlog.run_workload", fake_workload)
        report = _report([_agg("fp-a", 12, 3.0, 1.5, 99999)])
        section = analyze_workload(report, liannu_bin="liannu")

        assert section["analysis"]["findings"][0]["observed"]["coefficient"] == 1500
        assert section["sent_records"] == 1
        assert section["truncated"] == 0
        assert section["thresholds"]["max_duration_ms"] == 1000
        assert captured["payload"]["observations"][0]["sql"] == "SELECT 1"

    def test_unavailable_fails_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from modou.patrol.slowlog import LiannuWorkloadError

        def boom(_exe: str, payload: dict[str, Any]) -> dict[str, Any]:
            raise LiannuWorkloadError("workload analysis failed: cannot run Liannu executable 'missing'")

        monkeypatch.setattr("modou.patrol.slowlog.run_workload", boom)
        with pytest.raises(LiannuWorkloadError, match="cannot run"):
            analyze_workload(_report([_agg("fp-a", 1, 0.1, 0.1, 1)]), liannu_bin="missing")


class TestDisclosure:
    def test_json_and_render_include_section_when_present(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from modou.patrol.report import slowlog_render, slowlog_to_json

        monkeypatch.setattr(
            "modou.patrol.slowlog.run_workload",
            lambda _exe, payload: {"status": "BLOCKED", "findings": [], "record_count": 0},
        )
        report = _report([_agg("fp-a", 1, 0.1, 0.1, 1)])
        report.workload = analyze_workload(report, liannu_bin="liannu")

        as_json = slowlog_to_json(report)
        assert as_json["workload_analysis"]["analysis"]["status"] == "BLOCKED"
        assert "负载分析" in slowlog_render(report)

    def test_absent_when_unconfigured(self) -> None:
        from modou.patrol.report import slowlog_render, slowlog_to_json

        report = _report([_agg("fp-a", 1, 0.1, 0.1, 1)])
        assert slowlog_to_json(report).get("workload_analysis") is None
        assert "负载分析" not in slowlog_render(report)
