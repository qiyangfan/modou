"""两态等价报告出口用例：机读 JSON 契约与人读文本（对照 docs/formats.md）。"""

from __future__ import annotations

import json

from modou.equivalence import compare_states, compare_to_json, render_compare_text
from modou.equivalence.report import REPORT_KIND, REPORT_VERSION
from tests.equivalence.test_kernel import (
    NOTE_STRUCTURE_ONLY,
    _inventory,
    _live_side,
    _sample,
    _snapshot,
    _snapshot_side,
)


def _compare(left_inv=..., right_inv=...):
    """约定俗成的最小两态：缺省同构，差异由参数注入。"""

    def build(inv: object) -> object:
        return inv if inv is not ... else _inventory()

    return compare_states(
        _snapshot_side(_snapshot(build(left_inv))),  # type: ignore[arg-type]
        _snapshot_side(_snapshot(build(right_inv)), display="right.json"),  # type: ignore[arg-type]
        with_data=False,
    )


class TestCompareJson:
    def test_contract_keys_and_version(self) -> None:
        payload = compare_to_json(_compare())
        assert payload["report_version"] == REPORT_VERSION
        assert payload["report_kind"] == REPORT_KIND
        assert payload["exit_code"] == 0
        assert payload["left"] == {"kind": "snapshot", "source": "left.json"}
        assert payload["right"] == {"kind": "snapshot", "source": "right.json"}
        assert payload["env_errors"] == []
        assert payload["summary"] == {
            "structure_differences": 0,
            "data_differences": 0,
            "databases_with_findings": 0,
        }

    def test_data_coverage_annotation_structure_only(self) -> None:
        """数据面未取证：显式标注「结构等价、数据未验证」，无 scope。"""
        payload = compare_to_json(_compare())
        assert payload["data_coverage"] == {
            "status": "not_examined",
            "scope": None,
            "note": NOTE_STRUCTURE_ONLY,
        }

    def test_differences_grouped_with_left_right_values(self) -> None:
        left = _inventory(columns=None, comment="")
        right = _inventory(comment="运单表")
        payload = compare_to_json(_compare(left, right))
        assert payload["exit_code"] == 1
        assert payload["summary"]["structure_differences"] == 1
        assert payload["summary"]["databases_with_findings"] == 1
        conclusion = payload["databases"]["shop"][0]
        assert conclusion["object_type"] == "table"
        assert conclusion["object_name"] == "orders"
        assert conclusion["category"] == "changed"
        assert "options" in conclusion["dimensions"]
        detail = conclusion["details"][0]
        assert detail["dimension"] == "options"
        assert "左" not in json.dumps(detail)  # 机读侧用 left/right 键
        assert "left" in detail and "right" in detail

    def test_data_payload_counts_and_details(self) -> None:
        left = _inventory()
        right = _inventory()
        _sample(left.tables["orders"], ["id"], [[1]])
        _sample(right.tables["orders"], ["id"], [[1], [2]])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        payload = compare_to_json(report)
        assert payload["data_coverage"]["status"] == "compared"
        assert payload["data_coverage"]["scope"] == "sample"
        finding = payload["data"]["shop"][0]
        assert finding["table"] == "orders"
        assert finding["added"] == 1 and finding["removed"] == 0 and finding["changed"] == 0
        assert finding["rows_left"] == 1 and finding["rows_right"] == 2
        assert finding["anchor"] == "primary_key"
        assert finding["details"][0]["kind"] == "added"
        assert finding["details"][0]["right"] == {"id": 2}
        assert payload["summary"]["data_differences"] == 1
        assert payload["exit_code"] == 1

    def test_equal_tables_without_differences_absent_from_data(self) -> None:
        """对照过但零差异且无限定注记的表不进 data 结论。"""
        left = _inventory()
        right = _inventory()
        _sample(left.tables["orders"], ["id"], [[1]])
        _sample(right.tables["orders"], ["id"], [[1]])
        report = compare_states(
            _snapshot_side(_snapshot(left)),
            _snapshot_side(_snapshot(right), display="right.json"),
            with_data=True,
        )
        payload = compare_to_json(report)
        assert payload["data"] == {}
        assert payload["exit_code"] == 0
        assert payload["summary"]["data_differences"] == 0

    def test_json_serializable(self) -> None:
        left = _inventory()
        right = _inventory(comment="x")
        payload = compare_to_json(_compare(left, right))
        assert json.loads(json.dumps(payload, ensure_ascii=False))["exit_code"] == 1


class TestCompareText:
    def test_text_mentions_coverage_and_exit_code(self) -> None:
        text = render_compare_text(_compare())
        assert "墨斗两态等价报告" in text
        assert "结构等价、数据未验证" in text
        assert "退出码：0" in text

    def test_text_lists_findings_with_left_right(self) -> None:
        left = _inventory()
        right = _inventory(comment="运单表")
        text = render_compare_text(_compare(left, right))
        assert "库 shop" in text
        assert "表 `orders`" in text
        assert "左 " in text and "右 " in text
        assert "退出码：1" in text

    def test_text_live_sides(self) -> None:
        report = compare_states(_live_side([_inventory()]), _live_side([_inventory()]), with_data=True)
        text = render_compare_text(report)
        assert "live" in text
        assert "已对照" in text
