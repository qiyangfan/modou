"""检查 MCP 工具与 CLI 分析类子命令一一对应。"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("fastmcp", reason="MCP surface tests need the fastmcp dependency")

from typer.testing import CliRunner

from modou.cli import app
from modou.server import build_mcp_server
from modou.server.surface_map import (
    EVIDENCE_PRIMITIVES,
    EXCLUDED_COMMANDS,
    cli_command_map,
    registered_cli_names,
)


def _tool_names() -> set[str]:
    import asyncio

    server = build_mcp_server()

    async def collect() -> set[str]:
        from fastmcp import Client

        async with Client(server) as client:
            tools = await client.list_tools()
            return {tool.name for tool in tools}

    return asyncio.run(collect())


def _tool_descriptions() -> dict[str, str]:
    import asyncio

    server = build_mcp_server()

    async def collect() -> dict[str, str]:
        from fastmcp import Client

        async with Client(server) as client:
            tools = await client.list_tools()
            return {tool.name: (tool.description or "") for tool in tools}

    return asyncio.run(collect())


class TestParity:
    def test_tool_set_matches_cli_analysis_commands(self) -> None:
        mapping = cli_command_map()
        assert mapping, "CLI must expose analysis commands"
        assert set(mapping) == _tool_names(), (
            f"MCP tools and CLI analysis commands diverged: cli={sorted(mapping)}, mcp={sorted(_tool_names())}"
        )

    def test_excluded_commands_present_in_cli(self) -> None:
        """排除清单只能包含真实存在的非分析命令，避免失效名单。"""
        missing = EXCLUDED_COMMANDS - registered_cli_names()
        assert not missing, f"excluded commands no longer exist in CLI: {missing}"

    def test_tool_names_follow_sep986_safe_subset(self) -> None:
        for name in _tool_names():
            assert 1 <= len(name) <= 64
            assert name.replace("_", "a").isalnum(), f"tool name {name!r} outside safe charset"

    def test_descriptions_synced_with_cli_help(self) -> None:
        mapping = cli_command_map()
        descriptions = _tool_descriptions()
        for name, help_text in mapping.items():
            assert descriptions.get(name) == help_text, f"description drift for tool {name}"

    def test_optimize_cli_and_mcp_share_liannu_preflight_arguments(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from modou import cli, server
        from modou.optimize.pipeline import OptimizeOutcome
        from modou.snapshot.model import snapshot_to_json
        from tests.optimize.conftest import make_snapshot

        statements = tmp_path / "slow.sql"
        statements.write_text("SELECT * FROM orders WHERE user_id = 1\n", encoding="utf-8")
        baseline = tmp_path / "baseline.json"
        baseline.write_text(snapshot_to_json(make_snapshot(with_sample=True)), encoding="utf-8")
        report_path = tmp_path / "cli-report.json"
        calls: list[tuple[list[str], str | None]] = []

        def fake_optimize(
            sql_statements: list[str], _baseline, *, liannu_bin: str | None = None, **_kwargs
        ) -> OptimizeOutcome:
            calls.append((sql_statements, liannu_bin))
            return OptimizeOutcome(
                report={
                    "exit_code": 2,
                    "env_errors": ["Liannu preflight failed"],
                    "input_errors": [],
                    "advisor": {"configured": False, "model": None, "dropped": []},
                    "evidence_env": {"note": "", "tables": []},
                    "databases": {},
                }
            )

        monkeypatch.setattr(cli, "run_optimize", fake_optimize)
        monkeypatch.setattr(server, "run_optimize", fake_optimize)
        liannu_bin = "/workspace/liannu/target/release/liannu"
        cli_result = CliRunner().invoke(
            app,
            [
                "optimize",
                str(statements),
                "--baseline",
                str(baseline),
                "--default-database",
                "shop",
                "--liannu-bin",
                liannu_bin,
                "--report-json",
                str(report_path),
            ],
        )

        import asyncio

        async def call_mcp():
            from fastmcp import Client

            async with Client(build_mcp_server()) as client:
                return await client.call_tool(
                    "optimize",
                    {
                        "statements_file": str(statements),
                        "baseline": str(baseline),
                        "default_database": "shop",
                        "liannu_bin": liannu_bin,
                    },
                )

        mcp_result = asyncio.run(call_mcp())

        assert cli_result.exit_code == mcp_result.data["exit_code"] == 2
        assert json.loads(report_path.read_text(encoding="utf-8")) == mcp_result.data["report"]
        assert calls == [
            (["SELECT * FROM orders WHERE user_id = 1"], liannu_bin),
            (["SELECT * FROM orders WHERE user_id = 1"], liannu_bin),
        ]

    def test_patrol_slowlog_cli_and_mcp_share_liannu_argument(self, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
        """patrol slowlog 的负载分析参数 CLI 与 MCP 同传。"""
        from modou.patrol.slowlog import SlowlogReport

        slow_file = tmp_path / "slow.log"
        slow_file.write_text("", encoding="utf-8")
        calls: list[str | None] = []

        def fake_analyze(text, source, *, top=20, **_kwargs):
            return SlowlogReport(source_file=source, entries_parsed=0, top=[])

        def fake_workload(report, *, liannu_bin):
            calls.append(liannu_bin)
            report.workload = {"analysis": {"status": "PASS", "findings": []}, "sent_records": 0}
            return report.workload

        monkeypatch.setattr("modou.patrol.slowlog.analyze_slowlog", fake_analyze)
        monkeypatch.setattr("modou.patrol.slowlog.analyze_workload", fake_workload)

        import asyncio

        async def call_mcp():
            from fastmcp import Client

            async with Client(build_mcp_server()) as client:
                return await client.call_tool(
                    "patrol_slowlog", {"slowlog_file": str(slow_file), "liannu_bin": "liannu"}
                )

        mcp_result = asyncio.run(call_mcp())
        cli_result = CliRunner().invoke(app, ["patrol", "slowlog", str(slow_file), "--liannu-bin", "liannu"])

        assert cli_result.exit_code == 0
        assert mcp_result.data["exit_code"] == 0
        assert calls == ["liannu", "liannu"]

    def test_lint_cli_and_mcp_share_liannu_arguments(self, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
        """lint 的外部引擎参数（liannu_bin/catalog_snapshot）CLI 与 MCP 同传。"""
        from modou import cli
        from modou.lint.engine import LintResult

        sql_file = tmp_path / "a.sql"
        sql_file.write_text("SELECT * FROM t1;\n", encoding="utf-8")
        snapshot_file = tmp_path / "baseline.json"
        snapshot_file.write_text("{}", encoding="utf-8")  # 内容由 fake export_catalog 隔离
        calls: list[dict] = []

        def fake_lint_paths(_path_args, rules, **kwargs):
            calls.append(dict(kwargs))
            return LintResult()

        monkeypatch.setattr(cli, "lint_paths", fake_lint_paths)
        monkeypatch.setattr("modou.lint.lint_paths", fake_lint_paths)
        # 外部规则清单查询是真实子进程（CI 无 liannu），桩为空集
        monkeypatch.setattr("modou.lint.external.external_rule_ids", lambda _bin: set())
        monkeypatch.setattr(cli, "build_catalog_from_file", lambda *a, **k: {"version": 1, "schemas": []})
        monkeypatch.setattr(
            "modou.snapshot.export.build_catalog_from_file", lambda *a, **k: {"version": 1, "schemas": []}
        )

        import asyncio

        async def call_mcp():
            from fastmcp import Client

            async with Client(build_mcp_server()) as client:
                return await client.call_tool(
                    "lint",
                    {
                        "paths": [str(sql_file)],
                        "liannu_bin": "liannu",
                        "catalog_snapshot": str(snapshot_file),
                    },
                )

        mcp_result = asyncio.run(call_mcp())

        cli_result = CliRunner().invoke(
            app,
            [
                "lint",
                str(sql_file),
                "--liannu-bin",
                "liannu",
                "--catalog-snapshot",
                str(snapshot_file),
            ],
        )

        assert cli_result.exit_code == mcp_result.data["exit_code"] == 0
        assert len(calls) == 2
        for kwargs in calls:
            assert kwargs.get("liannu_bin") == "liannu"
            assert kwargs.get("catalog") == {"version": 1, "schemas": []}

    def test_pack_cli_and_mcp_share_liannu_argument(self, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
        """pack 的外部审核参数 CLI 与 MCP 同传。"""
        from modou import cli, server
        from modou.changeset.pack import PackResult

        changeset = tmp_path / "changeset"
        changeset.mkdir()
        (changeset / "V01__a.sql").write_text("CREATE TABLE t (id int);\n", encoding="utf-8")
        (changeset / "manifest.txt").write_text("V01__a.sql\n", encoding="utf-8")
        calls: list[dict] = []

        def fake_pack(directory, *, liannu_bin=None, **_kwargs):
            calls.append({"liannu_bin": liannu_bin})
            return PackResult(packed_sql="-- packed\n")

        monkeypatch.setattr(cli, "pack_changeset", fake_pack)
        monkeypatch.setattr(server, "pack_changeset", fake_pack)

        import asyncio

        async def call_mcp():
            from fastmcp import Client

            async with Client(build_mcp_server()) as client:
                return await client.call_tool("pack", {"changeset_dir": str(changeset), "liannu_bin": "liannu"})

        mcp_result = asyncio.run(call_mcp())
        cli_result = CliRunner().invoke(app, ["pack", str(changeset), "--liannu-bin", "liannu"])

        assert cli_result.exit_code == 0
        assert mcp_result.data["exit_code"] == 0
        assert [c["liannu_bin"] for c in calls] == ["liannu", "liannu"]


class TestDescriptionGuard:
    def test_tool_descriptions_non_empty(self) -> None:
        """每个 MCP 工具都必须提供非空描述。"""
        descriptions = _tool_descriptions()
        assert descriptions, "no tools registered"
        empty = [name for name, text in descriptions.items() if not text.strip()]
        assert not empty, f"tools with empty description: {empty}"


class TestEvidenceParity:
    """检查证据原语映射；三方 diff 和 EXPLAIN 由 verify/optimize 报告承载。"""

    def test_primitive_set_frozen(self) -> None:
        assert set(EVIDENCE_PRIMITIVES) == {
            "snapshot_summary",
            "replay_verify",
            "threeway_diff",
            "explain",
            "lint_hits",
        }

    def test_primitives_point_to_registered_tools(self) -> None:
        tools = _tool_names()
        for primitive, tool in EVIDENCE_PRIMITIVES.items():
            assert tool in tools, f"evidence primitive {primitive!r} points to unregistered tool {tool!r}"


class TestCompareSideErrorTranslation:
    def test_unexpected_error_becomes_tool_error(self, monkeypatch) -> None:
        """建连等意外异常必须转译为 cannot resolve <label> 工具错误，不裸抛框架异常。"""
        from modou.server import _compare_side

        def fake_resolve_side(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr("modou.equivalence.resolve_side", fake_resolve_side)
        with pytest.raises(Exception, match="cannot resolve left"):
            _compare_side("left", "left", [], host=None, port=None, user=None, password=None)
