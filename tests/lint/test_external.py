"""lint 与 optimize 共享的 Liannu 披露文案单源验证。"""

from modou.liannu_advisory import skipped_rule_label


class TestSharedSkippedRuleLabel:
    def test_lint_and_optimize_share_label_template(self) -> None:
        """lint 与 optimize 的「规则（缺依赖）」披露文案必须同源。"""
        assert skipped_rule_label({"rule": "SEM.001", "missing": "catalog"}) == "SEM.001（缺 catalog）"
