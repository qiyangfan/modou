"""车道调用模板的降级语义：失败与不可解析都降级为一条 degraded 观点。"""

from __future__ import annotations

from typing import Any

from modou.ai.client import AiCallError, AiConfig, Transport
from modou.ai.lane_template import request_opinions
from modou.report.opinions import STATUS_DEGRADED


def _fake_transport(raise_error: bool, content: str = "") -> Transport:
    def transport(url: str, api_key: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        if raise_error:
            raise AiCallError("connection refused")
        return {"choices": [{"message": {"content": content}}]}

    return transport


_CONFIG = AiConfig(base_url="http://localhost", api_key="k", model="m")


def test_call_failure_degrades() -> None:
    opinions = request_opinions(
        _CONFIG,
        system="s",
        user_payload={},
        lane="verify",
        subject="report",
        parse=lambda items: [],
        transport=_fake_transport(raise_error=True),
    )
    assert len(opinions) == 1
    assert opinions[0].status == STATUS_DEGRADED
    assert opinions[0].degraded_reason == "connection refused"


def test_unparsable_reply_degrades() -> None:
    opinions = request_opinions(
        _CONFIG,
        system="s",
        user_payload={},
        lane="lint",
        subject="s1",
        parse=lambda items: [],
        transport=_fake_transport(raise_error=False, content="not json"),
    )
    assert len(opinions) == 1
    assert opinions[0].status == STATUS_DEGRADED
    assert opinions[0].degraded_reason == "unparsable reply (no JSON array)"


def test_parse_result_passthrough() -> None:
    from modou.report.opinions import AiOpinion

    def parse(items: list[Any]) -> list[AiOpinion]:
        return [AiOpinion(lane="patrol", subject="cross-signal", opinion="ok", model="m")]

    opinions = request_opinions(
        _CONFIG,
        system="s",
        user_payload={},
        lane="patrol",
        subject="cross-signal",
        parse=parse,
        transport=_fake_transport(raise_error=False, content='[{"subject":"cross-signal","opinion":"ok"}]'),
    )
    assert [o.opinion for o in opinions] == ["ok"]


class TestFacade:
    def test_unconfigured_returns_empty_without_calling_lane(self, monkeypatch) -> None:
        """未配置 BYOK：门面不调车道、零网络。"""
        from modou.ai import facade

        monkeypatch.delenv("MOUDO_AI_BASE_URL", raising=False)
        called = False

        def lane(_config):
            nonlocal called
            called = True
            return []

        assert facade.opinions_if_configured(lane) == []
        assert not called

    def test_configured_passes_config_to_lane(self, monkeypatch) -> None:
        from modou.ai import facade

        monkeypatch.setenv("MOUDO_AI_BASE_URL", "https://api.example.com/v1")
        monkeypatch.setenv("MOUDO_AI_API_KEY", "k")
        monkeypatch.setenv("MOUDO_AI_MODEL", "m1")
        seen: list[str] = []
        assert facade.opinions_if_configured(lambda config: seen.append(config.model) or []) == []
        assert seen == ["m1"]

    def test_report_with_opinions_merges(self, monkeypatch) -> None:
        from modou.ai import facade
        from modou.report.opinions import AiOpinion

        monkeypatch.setenv("MOUDO_AI_BASE_URL", "https://api.example.com/v1")
        monkeypatch.setenv("MOUDO_AI_API_KEY", "k")
        monkeypatch.setenv("MOUDO_AI_MODEL", "m1")

        def lane(_config):
            return [AiOpinion(lane="verify", subject="report", opinion="x", model="m1")]

        merged = facade.report_with_opinions({"exit_code": 0}, lane)
        assert merged["ai_opinions"][0]["subject"] == "report"
