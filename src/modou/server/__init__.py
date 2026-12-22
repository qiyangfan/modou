"""把 CLI 分析命令映射为本地 stdio MCP 工具。

工具描述与 CLI help 同源；意外异常屏蔽内部细节。fastmcp 为可选依赖。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from modou import __version__
from modou.ai.client import config_from_env
from modou.changeset.pack import ChangesetValidationError, pack_changeset
from modou.lint import engine as lint_engine
from modou.optimize.pipeline import run_optimize
from modou.params import PasswordUnavailableError, resolve_params
from modou.replay.splitter import split_statements
from modou.report.opinions import AiOpinion
from modou.server.surface_map import EVIDENCE_PRIMITIVES, EXCLUDED_COMMANDS, cli_command_map
from modou.snapshot.capture import capture_to_file
from modou.snapshot.model import Snapshot, snapshot_from_json
from modou.verify import VerifyInputError, VerifyOutcome, run_verify


def build_mcp_server() -> FastMCP:
    """构建 MCP server：工具清单与 CLI 分析类子命令一一对应。"""
    mcp = FastMCP(
        "modou",
        version=__version__,
        instructions=(
            "墨斗（modou）：database engineering toolbelt — changeset packing/verification, "
            "slow SQL optimization with shadow-DB evidence, rule lint and drift patrol. "
            "All tools run locally; verification/optimization spin up a disposable containerized "
            "shadow MySQL. exit_code semantics mirror the CLI: 0=ok, 1=findings exist (verify/lint), "
            "2=environment or input error."
        ),
        mask_error_details=True,
    )
    _register_tools(mcp)
    return mcp


def _register_tools(mcp: FastMCP) -> None:
    # 工具参数默认值在定义期求值，常量必须在定义前导入
    from modou.patrol.unused_indexes import DEFAULT_OBSERVE_DAYS

    command_help = cli_command_map()
    _register_pack(mcp, command_help)
    _register_verify(mcp, command_help)
    _register_compare(mcp, command_help)
    _register_merge(mcp, command_help)
    _register_snapshot_capture(mcp, command_help)
    _register_optimize(mcp, command_help)
    _register_lint(mcp, command_help)
    _register_patrol_drift(mcp, command_help)
    _register_patrol_unused_indexes(mcp, command_help, DEFAULT_OBSERVE_DAYS)
    _register_patrol_slowlog(mcp, command_help)
    _register_patrol_summarize(mcp, command_help)
    _register_version(mcp, command_help)


def _register_pack(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="pack",
        description=command_help["pack"],
    )
    def pack(
        changeset_dir: str,
        output: str | None = None,
        allow_legacy_names: bool = False,
        target_major: str = "8.0",
        liannu_bin: str | None = None,
    ) -> dict[str, Any]:
        """Merge the changeset in sequence and attach destructive/lock-risk warnings."""
        from modou.changeset.pack import LiannuPackError

        try:
            result = pack_changeset(
                Path(changeset_dir),
                allow_legacy_names=allow_legacy_names,
                target_major=target_major,
                liannu_bin=liannu_bin,
            )
        except ChangesetValidationError as exc:
            raise ToolError(f"changeset validation failed: {'; '.join(exc.errors)}") from exc
        except LiannuPackError as exc:
            raise ToolError(f"pack failed: {exc}") from exc
        except ValueError as exc:
            raise ToolError(f"pack failed: {exc}") from exc
        warnings_payload = [
            {
                "source_file": w.source_file,
                "statement_index": w.statement_index,
                "kind": w.kind,
                "level": w.level,
                "message": w.message,
            }
            for w in result.warnings
        ]
        packed_written_to = None
        if output is not None:
            try:
                Path(output).write_text(result.packed_sql, encoding="utf-8")
            except OSError as exc:
                raise ToolError(f"cannot write packed file: {exc}") from exc
            packed_written_to = output
        return {
            "exit_code": 0,
            "packed_sql": None if output is not None else result.packed_sql,
            "packed_written_to": packed_written_to,
            "warnings": warnings_payload,
        }


def _register_verify(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="verify",
        description=command_help["verify"],
    )
    def verify(
        changeset_dir: str,
        baseline: str,
        after: str,
        default_database: str | None = None,
        database: list[str] | None = None,
        image: str | None = None,
        container_cli: str | None = None,
        allow_legacy_names: bool = False,
        keep_container: bool = False,
    ) -> dict[str, Any]:
        """Replay the changeset on a local shadow MySQL and three-way diff baseline/expected/actual."""
        try:
            baseline_snapshot = snapshot_from_json(Path(baseline).read_text(encoding="utf-8"))
            after_snapshot = snapshot_from_json(Path(after).read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ToolError(f"cannot load snapshot files: {exc}") from exc
        try:
            outcome = run_verify(
                baseline_snapshot,
                after_snapshot,
                Path(changeset_dir),
                image=image,
                container_cli=container_cli,
                database_filter=database,
                default_database=default_database,
                allow_legacy_names=allow_legacy_names,
                keep_container=keep_container,
            )
        except VerifyInputError as exc:
            raise ToolError(f"changeset validation failed: {'; '.join(exc.errors)}") from exc
        # AI 归因可选：未配置不联网，观点不影响退出码
        from modou.report.opinions import attach_ai_opinions

        opinions = _verify_opinions(outcome, changeset_dir, baseline_snapshot, default_database, allow_legacy_names)
        # 报告与退出码是结论数据，不转成工具错误
        return {"exit_code": outcome.exit_code, "report": attach_ai_opinions(outcome.report_json, opinions)}


def _verify_opinions(
    outcome: VerifyOutcome,
    changeset_dir: str,
    baseline_snapshot: Snapshot,
    default_database: str | None,
    allow_legacy_names: bool,
) -> list[AiOpinion]:
    import os

    ai_config = config_from_env(dict(os.environ))
    if ai_config is None:
        return []
    from modou.ai.lane_verify import attribute_findings

    return attribute_findings(
        outcome.report_json,
        Path(changeset_dir),
        baseline_snapshot,
        config=ai_config,
        default_database=default_database,
        allow_legacy_names=allow_legacy_names,
    )


def _register_compare(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="compare",
        description=command_help["compare"],
    )
    def compare(
        left: str,
        right: str,
        database: list[str] | None = None,
        with_data: bool = False,
        host: str | None = None,
        port: int | None = None,
        user: str | None = None,
        password: str | None = None,
    ) -> dict[str, Any]:
        """Two-state equivalence check: structure by default, row-level data with with_data."""
        report = _run_compare(left, right, database, with_data, host, port, user, password)
        return {"exit_code": report["exit_code"], "report": report}


def _run_compare(
    left: str,
    right: str,
    database: list[str] | None,
    with_data: bool,
    host: str | None,
    port: int | None,
    user: str | None,
    password: str | None,
) -> dict[str, Any]:
    """compare 内核编排（CLI 同源）；环境/输入错误翻译为工具错误。"""
    from modou.equivalence import compare_states, compare_to_json

    databases = list(dict.fromkeys(database)) if database else []
    left_side, left_conn = _compare_side(left, "left", databases, host, port, user, password)
    try:
        right_side, right_conn = _compare_side(right, "right", databases, host, port, user, password)
    except BaseException:
        if left_conn is not None:
            left_conn.close()
        raise
    try:
        report = compare_states(left_side, right_side, with_data=with_data, databases=databases or None)
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(f"compare failed: {exc}") from exc
    finally:
        for conn in (left_conn, right_conn):
            if conn is not None:
                conn.close()
    return compare_to_json(report)


def _compare_side(
    value: str,
    label: str,
    databases: list[str],
    host: str | None,
    port: int | None,
    user: str | None,
    password: str | None,
) -> tuple[Any, Any]:
    """单侧状态解析（内核单源），错误翻译为工具错误。"""
    from modou.equivalence import resolve_side
    from modou.params import PasswordUnavailableError

    try:
        return resolve_side(
            value, label, databases, allow_prompt=False, host=host, port=port, user=user, password=password
        )
    except (PasswordUnavailableError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError(f"cannot resolve {label}: {exc}") from exc


def _register_merge(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="merge",
        description=command_help["merge"],
    )
    def merge(
        changeset_dir: str,
        previous: str,
        output: str,
        default_database: str | None = None,
        image: str | None = None,
        container_cli: str | None = None,
        allow_legacy_names: bool = False,
        keep_container: bool = False,
    ) -> dict[str, Any]:
        """Generate a net-effect SQL file by dual replay + introspection diff (ADR-0010)."""
        from modou.merge import run_merge

        # 报告与退出码是结论数据，不转成工具错误；目标已存在等拒绝也随报告返回
        outcome = run_merge(
            Path(changeset_dir),
            Path(previous),
            Path(output),
            default_database=default_database,
            image=image,
            container_cli=container_cli,
            allow_legacy_names=allow_legacy_names,
            keep_container=keep_container,
        )
        return {"exit_code": outcome.exit_code, "report": outcome.report_json}


def _register_snapshot_capture(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="snapshot_capture",
        description=command_help["snapshot_capture"],
    )
    def snapshot_capture(
        database: list[str],
        output: str,
        sample_rows: int | None = None,
        dsn: str | None = None,
        host: str | None = None,
        port: int | None = None,
        user: str | None = None,
        password: str | None = None,
    ) -> dict[str, Any]:
        """Capture a read-only structural snapshot of the given databases."""
        try:
            params = resolve_params(dsn, host, port, user, password, allow_prompt=False)
        except PasswordUnavailableError as exc:
            raise ToolError(str(exc)) from exc
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        try:
            snapshot = capture_to_file(params, list(dict.fromkeys(database)), Path(output), sample_rows=sample_rows)
        except (OSError, ValueError) as exc:
            raise ToolError(f"snapshot capture failed: {exc}") from exc
        except Exception as exc:
            raise ToolError(f"snapshot capture failed: {exc}") from exc
        from modou.snapshot.summary import snapshot_summary

        # summary 与 CLI --report-json 使用同一内核输出。
        return {"exit_code": 0, "output": str(output), "summary": snapshot_summary(snapshot)}


def _register_optimize(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="optimize",
        description=command_help["optimize"],
    )
    def optimize(
        statements_file: str,
        baseline: str,
        default_database: str | None = None,
        image: str | None = None,
        container_cli: str | None = None,
        index_count_limit: int = 10,
        keep_container: bool = False,
        liannu_bin: str | None = None,
    ) -> dict[str, Any]:
        """Analyze slow SQL, propose index/rewrite candidates and verify them on a local shadow MySQL."""
        try:
            baseline_snapshot = snapshot_from_json(Path(baseline).read_text(encoding="utf-8"))
            statements = split_statements(Path(statements_file).read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
            raise ToolError(f"cannot load inputs: {exc}") from exc
        import os

        outcome = run_optimize(
            statements,
            baseline_snapshot,
            default_database=default_database,
            image=image,
            container_cli=container_cli,
            advisor_config=config_from_env(dict(os.environ)),
            index_count_limit=index_count_limit,
            keep_container=keep_container,
            liannu_bin=liannu_bin,
        )
        return {"exit_code": outcome.exit_code, "report": outcome.report_json}


def _register_lint(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="lint",
        description=command_help["lint"],
    )
    def lint(
        paths: list[str],
        skip_rule: list[str] | None = None,
        config: str | None = None,
        liannu_bin: str | None = None,
        catalog_snapshot: str | None = None,
        fix_dry_run: bool = False,
        fix: bool = False,
    ) -> dict[str, Any]:
        """Run static SQL rule checks (no database). AI residual review when BYOK env is set."""
        import os

        from modou.lint import PARSE_RULE_ID, RULES, lint_paths, result_to_json
        from modou.lint import external as lint_external
        from modou.lint.config import LintConfigError, load_lint_config
        from modou.report.opinions import attach_ai_opinions
        from modou.snapshot.export import build_catalog_from_file

        try:
            lint_config = load_lint_config(Path(config) if config else None)
        except LintConfigError as exc:
            raise ToolError(f"lint config error: {exc}") from exc
        fix_requested = fix_dry_run or fix
        if fix_requested and liannu_bin is None:
            raise ToolError("lint failed: automatic fix requires liannu_bin")
        disabled = set(lint_config.disabled) | set(skip_rule or [])
        # PARSE.001 不在规则清单中，但同样可跳过
        builtin_known_ids = {rule.rule_id for rule in RULES} | {PARSE_RULE_ID}
        catalog: dict[str, Any] | None = None
        fix_outcome = None
        try:
            if catalog_snapshot is not None and liannu_bin is not None:
                catalog = build_catalog_from_file(Path(catalog_snapshot), liannu_bin=liannu_bin)
            result, fix_outcome = lint_external.run_lint_pipeline(
                [Path(p) for p in paths],
                RULES,
                thresholds=lint_config.thresholds,
                disabled=disabled,
                builtin_known_ids=builtin_known_ids,
                liannu_bin=liannu_bin,
                catalog=catalog,
                fix_requested=fix_requested,
                write_back=fix,
                run_lint=lint_paths,
            )
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise ToolError(f"lint failed: {exc}") from exc
        except lint_engine.LiannuLintError as exc:
            raise ToolError(f"lint failed: {exc}") from exc

        if fix_outcome is not None:
            lint_external.attach_fix(result, fix_outcome, write_back=fix)

        opinions = _lint_opinions(result, config_from_env(dict(os.environ)))
        return {"exit_code": result.exit_code, "report": attach_ai_opinions(result_to_json(result), opinions)}


def _lint_opinions(result: Any, ai_config: Any) -> list[AiOpinion]:
    # AI 残留评审可选：未配置不联网，观点不影响退出码
    if ai_config is None:
        return []
    from modou.ai.bundler import StatementUnit
    from modou.ai.lane_lint import review_residual

    units = [StatementUnit(file=r.file, line=r.line, sql=r.sql) for r in result.residuals]
    return review_residual(units, result.hits, ai_config)


def _register_patrol_drift(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="patrol_drift",
        description=command_help["patrol_drift"],
    )
    def patrol_drift(
        baseline: str,
        after: str | None = None,
        dsn: str | None = None,
        database: list[str] | None = None,
        host: str | None = None,
        port: int | None = None,
        user: str | None = None,
        password: str | None = None,
    ) -> dict[str, Any]:
        """Two-way structural drift between a baseline snapshot and a current snapshot."""
        from modou.patrol.drift import drift_between_snapshots
        from modou.patrol.report import drift_to_json
        from modou.snapshot.introspect import capture_snapshot

        try:
            baseline_snapshot = snapshot_from_json(Path(baseline).read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ToolError(f"cannot load baseline snapshot: {exc}") from exc
        if after is not None:
            try:
                current_snapshot = snapshot_from_json(Path(after).read_text(encoding="utf-8"))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ToolError(f"cannot load current snapshot: {exc}") from exc
        elif dsn is not None:
            if not database:
                raise ToolError("--database is required with --dsn")
            try:
                params = resolve_params(dsn, host, port, user, password, allow_prompt=False)
                current_snapshot = capture_snapshot(params, list(dict.fromkeys(database)))
            except (PasswordUnavailableError, ValueError) as exc:
                raise ToolError(str(exc)) from exc
            except Exception as exc:
                raise ToolError(f"live capture failed: {exc}") from exc
        else:
            raise ToolError("provide after snapshot path or dsn for live capture")
        report = drift_between_snapshots(baseline_snapshot.databases, current_snapshot.databases)
        return {"exit_code": report.exit_code, "report": drift_to_json(report)}


def _register_patrol_unused_indexes(mcp: FastMCP, command_help: dict[str, str], default_observe_days: int) -> None:
    @mcp.tool(
        name="patrol_unused_indexes",
        description=command_help["patrol_unused_indexes"],
    )
    def patrol_unused_indexes(
        dsn: str | None = None,
        database: list[str] | None = None,
        snapshot: str | None = None,
        observe_days: int = default_observe_days,
        host: str | None = None,
        port: int | None = None,
        user: str | None = None,
        password: str | None = None,
    ) -> dict[str, Any]:
        """Layered unused-index detection (live) plus offline redundancy judgment (snapshot)."""
        from modou.patrol.report import unused_to_json
        from modou.patrol.unused_indexes import UnusedIndexesReport

        if observe_days < 1:
            # 0 天观察窗会让「确认未用」失去门槛
            raise ToolError("observe_days must be >= 1")
        if dsn is not None:
            usages, uptime = _live_usages(dsn, database, host, port, user, password, observe_days)
            redundancies: list[Any] = []
        elif snapshot is not None:
            usages = []
            uptime = None
            redundancies = _snapshot_redundancies(snapshot)
        else:
            raise ToolError("provide dsn (live) or snapshot (offline)")
        report = UnusedIndexesReport(
            uptime_seconds=uptime, observe_days=observe_days, usages=usages, redundancies=redundancies
        )
        return {"exit_code": 0, "report": unused_to_json(report)}


def _live_usages(
    dsn: str,
    database: list[str] | None,
    host: str | None,
    port: int | None,
    user: str | None,
    password: str | None,
    observe_days: int,
) -> tuple[list[Any], int | None]:
    from modou.patrol.unused_indexes import (
        PerformanceSchemaDisabledError,
        collect_from_live,
        judge_unused_indexes,
        read_index_io_counts,
    )

    if not database:
        raise ToolError("database list is required with dsn")
    try:
        params = resolve_params(dsn, host, port, user, password, allow_prompt=False)
        conn = params.connect()
    except (PasswordUnavailableError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        # 建连失败必须转成工具错误，否则会被 mask 成无信息文案
        raise ToolError(f"unused-indexes failed: {exc}") from exc
    usages: list[Any] = []
    uptime: int | None = None
    try:
        for db_name in dict.fromkeys(database):
            inventory, db_uptime = collect_from_live(conn, db_name)
            uptime = db_uptime
            counts = read_index_io_counts(conn, db_name)
            usages.extend(judge_unused_indexes(inventory, counts, uptime_seconds=db_uptime, observe_days=observe_days))
    except PerformanceSchemaDisabledError as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError(f"unused-indexes failed: {exc}") from exc
    finally:
        conn.close()
    return usages, uptime


def _snapshot_redundancies(snapshot: str) -> list[Any]:
    from modou.patrol.unused_indexes import find_redundant_from_inventory

    try:
        snapshot_data = snapshot_from_json(Path(snapshot).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ToolError(f"cannot load snapshot: {exc}") from exc
    redundancies: list[Any] = []
    for inventory in snapshot_data.databases.values():
        redundancies.extend(find_redundant_from_inventory(inventory))
    return redundancies


def _register_patrol_slowlog(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="patrol_slowlog",
        description=command_help["patrol_slowlog"],
    )
    def patrol_slowlog(
        slowlog_file: str,
        top: int = 20,
        liannu_bin: str | None = None,
    ) -> dict[str, Any]:
        """Aggregate a MySQL slow query log by query fingerprint (pt-query-digest semantics)."""
        from modou.patrol.report import slowlog_to_json
        from modou.patrol.slowlog import LiannuWorkloadError, analyze_slowlog, analyze_workload

        try:
            report = analyze_slowlog(
                Path(slowlog_file).read_text(encoding="utf-8", errors="replace"), slowlog_file, top=top
            )
        except OSError as exc:
            raise ToolError(f"cannot read slowlog: {exc}") from exc
        if liannu_bin is not None:
            try:
                report.workload = analyze_workload(report, liannu_bin=liannu_bin)
            except LiannuWorkloadError as exc:
                raise ToolError(f"slowlog workload analysis failed: {exc}") from exc
        return {"exit_code": 0, "report": slowlog_to_json(report)}


def _register_patrol_summarize(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="patrol_summarize",
        description=command_help["patrol_summarize"],
    )
    def patrol_summarize(
        drift: str | None = None,
        unused: str | None = None,
        slowlog: str | None = None,
    ) -> dict[str, Any]:
        """Cross-signal patrol digest from existing reports. AI narrative when BYOK env is set."""
        import os

        from modou.ai.lane_patrol import narrativize
        from modou.patrol.summary import SummaryInputError, summarize_reports
        from modou.report.opinions import attach_ai_opinions

        def _load(path: str | None) -> dict[str, Any] | None:
            if path is None:
                return None
            try:
                return dict(json.loads(Path(path).read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ToolError(f"cannot load patrol report: {exc}") from exc

        try:
            report = summarize_reports(
                _load(drift),
                _load(unused),
                _load(slowlog),
                inputs={"drift": drift, "unused": unused, "slowlog": slowlog},
            )
        except SummaryInputError as exc:
            raise ToolError(f"patrol summarize failed: {exc}") from exc
        ai_config = config_from_env(dict(os.environ))
        opinions: list[AiOpinion] = []
        if ai_config is not None:
            opinions = narrativize(report, config=ai_config)
        return {"exit_code": int(report["exit_code"]), "report": attach_ai_opinions(report, opinions)}


def _register_version(mcp: FastMCP, command_help: dict[str, str]) -> None:
    @mcp.tool(
        name="version",
        description=command_help["version"],
    )
    def version() -> dict[str, Any]:
        """Print the modou version."""
        return {"exit_code": 0, "version": __version__}


def run_server() -> None:
    """以 stdio 传输运行（客户端按需拉起，进程结束即退）。"""
    build_mcp_server().run()


__all__ = ["EVIDENCE_PRIMITIVES", "EXCLUDED_COMMANDS", "build_mcp_server", "cli_command_map", "run_server"]
