"""CLI 入口：解析参数并展示内核结果，不承载业务逻辑。"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Annotated, Any, NoReturn

import pymysql.err
import typer

from modou import __version__
from modou.ai.client import config_from_env as ai_config_from_env
from modou.changeset.pack import ChangesetValidationError, LiannuPackError, pack_changeset
from modou.db import MysqlParams
from modou.lint import PARSE_RULE_ID, RULES, lint_paths
from modou.lint import engine as lint_engine
from modou.lint import external as lint_external
from modou.lint import render_text as render_lint_text
from modou.lint.config import LintConfigError, load_lint_config
from modou.optimize.pipeline import run_optimize
from modou.params import resolve_params
from modou.patrol.unused_indexes import DEFAULT_OBSERVE_DAYS
from modou.replay.splitter import split_statements
from modou.report.opinions import AiOpinion, attach_ai_opinions, render_opinions_section
from modou.snapshot.capture import capture_to_file
from modou.snapshot.export import build_catalog_from_file
from modou.snapshot.model import Snapshot, snapshot_from_json
from modou.verify import VerifyInputError, run_verify

app = typer.Typer(
    name="modou",
    help="墨斗：数据库工程化的本地层——变更验收、SQL 优化、规则审核、漂移洞察。",
    no_args_is_help=True,
)

MysqlHostOption = Annotated[str | None, typer.Option("--host")]
MysqlPortOption = Annotated[int | None, typer.Option("--port", min=1, max=65535)]
MysqlUserOption = Annotated[str | None, typer.Option("--user")]
MysqlPasswordOption = Annotated[
    str | None, typer.Option("--password", help="MySQL password (env: MOUDO_MYSQL_PASSWORD).")
]


# 空 callback 强制子命令模式；否则单命令 Typer 会把子命令名当作参数
@app.callback()
def main() -> None:
    """墨斗：数据库工程化的本地层——变更验收、SQL 优化、规则审核、漂移洞察。"""


@app.command()
def version() -> None:
    """Print the modou version."""
    typer.echo(f"modou {__version__}")


# ── 快照 ─────────────────────────────────────────────────────────────────

snapshot_app = typer.Typer(help="快照采集：只读导出线上结构（执行前后各一次）。")
app.add_typer(snapshot_app, name="snapshot")


@snapshot_app.command("capture")
def snapshot_capture(
    database: list[str] = typer.Option(..., "--database", "-d", help="Database names to capture (repeatable)."),
    output: Path = typer.Option(..., "--output", "-o", help="Output JSON file path."),
    sample_rows: int | None = typer.Option(
        None,
        "--sample-rows",
        min=1,
        help="Sample N rows per table (primary-key order) for optimize evidence; omit for structure-only.",
    ),
    dsn: str | None = typer.Option(None, "--dsn", help="Connection DSN: mysql://user:pass@host:port"),
    host: str | None = typer.Option(None, "--host", help="MySQL host (overrides DSN)."),
    port: int | None = typer.Option(None, "--port", min=1, max=65535, help="MySQL port (overrides DSN)."),
    user: str | None = typer.Option(None, "--user", help="MySQL user (overrides DSN)."),
    password: str | None = typer.Option(None, "--password", help="MySQL password (env: MOUDO_MYSQL_PASSWORD)."),
    report_json: Path | None = typer.Option(
        None, "--report-json", help="Write metadata-only snapshot summary (evidence primitive for host agents)."
    ),
) -> None:
    """Capture a read-only structural snapshot of the given databases."""
    params = _resolve_params(dsn, host, port, user, password)
    try:
        snapshot = capture_to_file(params, list(dict.fromkeys(database)), output, sample_rows=sample_rows)
    except (pymysql.err.MySQLError, ValueError, OSError) as exc:
        # 采集失败属环境/输入错误，退出码 2；1 只用于「存在差异」
        typer.secho(f"snapshot capture failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    if report_json is not None:
        from modou.snapshot.summary import snapshot_summary

        _write_json_report(report_json, snapshot_summary(snapshot))
    sampled_note = f", sample-rows={sample_rows}" if sample_rows else ""
    typer.echo(
        f"captured {len(snapshot.databases)} database(s) "
        f"(server {snapshot.meta.server_version}{sampled_note}) -> {output}"
    )
    for db_name, inventory in snapshot.databases.items():
        sampled = sum(1 for t in inventory.tables.values() if t.sample is not None and t.sample.rows)
        typer.echo(
            f"  {db_name}: {len(inventory.tables)} tables ({sampled} sampled), {len(inventory.views)} views, "
            f"{len(inventory.procedures)} procedures, {len(inventory.functions)} functions, "
            f"{len(inventory.triggers)} triggers, {len(inventory.events)} events"
        )


# ── 变更：pack ───────────────────────────────────────────────────────────


@app.command()
def pack(
    changeset_dir: Path = typer.Argument(..., help="Changeset directory (V<seq>__<desc>.sql + manifest.txt)."),
    output: Path | None = typer.Option(None, "--output", "-o", help="Write merged SQL to file (default: stdout)."),
    report_json: Path | None = typer.Option(None, "--report-json", help="Write machine-readable warnings to file."),
    allow_legacy_names: bool = typer.Option(
        False, "--allow-legacy-names", help="Admit non-V-named .sql files (legacy directory)."
    ),
    target_major: str = typer.Option(
        "8.0", "--target-major", help="Target MySQL major for lock-risk notes (5.7 or 8.0)."
    ),
    liannu_bin: str | None = typer.Option(
        None,
        "--liannu-bin",
        help=(
            "Optional Liannu executable (contract 2.x): adds advisory findings as warnings "
            "(local process; no DB, no network; does not change pack success or exit code)."
        ),
    ),
) -> None:
    """Merge the changeset in sequence and attach destructive/lock-risk warnings."""
    try:
        result = pack_changeset(
            changeset_dir,
            allow_legacy_names=allow_legacy_names,
            target_major=target_major,
            liannu_bin=liannu_bin,
        )
    except ChangesetValidationError as exc:
        typer.secho("changeset validation failed, packing rejected:", fg=typer.colors.RED, err=True)
        for error in exc.errors:
            typer.secho(f"  - {error}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    except LiannuPackError as exc:
        typer.secho(f"pack failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    except ValueError as exc:
        # 参数取值错误收敛为退出码 2，不抛出 traceback
        typer.secho(f"pack failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    _write_pack_output(result, output)

    # 预警走 stderr，避免缺省输出到 stdout 的合并 SQL 混入非 SQL 文本
    for warning in result.warnings:
        typer.secho(
            f"[{warning.kind}] {warning.source_file} #{warning.statement_index}: {warning.message}",
            fg=typer.colors.YELLOW,
            err=True,
        )
    if report_json is not None:
        try:
            report_json.write_text(
                json.dumps(
                    [
                        {
                            "source_file": w.source_file,
                            "statement_index": w.statement_index,
                            "kind": w.kind,
                            "level": w.level,
                            "message": w.message,
                        }
                        for w in result.warnings
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            typer.secho(f"cannot write warnings report: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc
        typer.echo(f"warnings report -> {report_json}", err=True)


def _write_pack_output(result: Any, output: Path | None) -> None:
    """合并 SQL 走 stdout 或文件；打包摘要走 stderr。"""
    if output is None:
        typer.echo(result.packed_sql, nl=False)
        return
    try:
        output.write_text(result.packed_sql, encoding="utf-8")
    except OSError as exc:
        typer.secho(f"cannot write packed file: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    discovery = result.discovery
    if discovery is not None:  # 不用 assert：python -O 会剥离断言
        typer.echo(f"packed {len(discovery.items)} file(s) -> {output}", err=True)


# ── 变更：verify ─────────────────────────────────────────────────────────


@app.command()
def verify(
    changeset_dir: Path = typer.Argument(..., help="Changeset directory (V<seq>__<desc>.sql + manifest.txt)."),
    baseline: Path = typer.Option(..., "--baseline", help="Before-execution snapshot JSON."),
    after: Path = typer.Option(..., "--after", help="After-execution snapshot JSON."),
    image: str | None = typer.Option(None, "--image", help="Shadow image (default: mysql:<baseline version series>)."),
    container_cli: str | None = typer.Option(
        None, "--container-cli", help="Container CLI (podman/docker; auto-detect)."
    ),
    database: list[str] | None = typer.Option(
        None, "--database", "-d", help="Databases to verify (default: all in snapshots)."
    ),
    default_database: str | None = typer.Option(
        None, "--default-database", help="Default database for statements without USE/qualification."
    ),
    report_json: Path | None = typer.Option(None, "--report-json", help="Write machine-readable report to file."),
    allow_legacy_names: bool = typer.Option(
        False, "--allow-legacy-names", help="Admit non-V-named .sql files (legacy directory)."
    ),
    keep_container: bool = typer.Option(
        False, "--keep-container", help="Keep the shadow container for troubleshooting."
    ),
) -> None:
    """Replay the changeset on a local shadow MySQL and three-way diff baseline/expected/actual.

    Optional AI failure attribution via MOUDO_AI_* env (BYOK); without it no network call is made,
    and opinions never affect the exit code.
    """
    try:
        baseline_snapshot = snapshot_from_json(baseline.read_text(encoding="utf-8"))
        after_snapshot = snapshot_from_json(after.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        typer.secho(f"cannot load snapshot files: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    try:
        outcome = run_verify(
            baseline_snapshot,
            after_snapshot,
            changeset_dir,
            image=image,
            container_cli=container_cli,
            database_filter=list(database) if database else None,
            default_database=default_database,
            allow_legacy_names=allow_legacy_names,
            keep_container=keep_container,
        )
    except VerifyInputError as exc:
        typer.secho("changeset validation failed:", fg=typer.colors.RED, err=True)
        for error in exc.errors:
            typer.secho(f"  - {error}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    # AI 归因可选：零差异不调用，观点不影响退出码
    ai_config = ai_config_from_env(dict(os.environ))
    opinions: list[AiOpinion] = []
    if ai_config is not None:
        from modou.ai.lane_verify import attribute_findings

        opinions = attribute_findings(
            outcome.report_json,
            changeset_dir,
            baseline_snapshot,
            config=ai_config,
            default_database=default_database,
            allow_legacy_names=allow_legacy_names,
        )

    if report_json is not None:
        _write_json_report(report_json, attach_ai_opinions(outcome.report_json, opinions))
    typer.echo(outcome.render() + render_opinions_section(opinions))
    raise typer.Exit(code=outcome.exit_code)


# ── 等价：compare ────────────────────────────────────────────────────────


def _is_live_dsn(value: str) -> bool:
    return "://" in value


@app.command()
def compare(
    left: str = typer.Option(..., "--left", help="Left state: snapshot JSON path or mysql:// DSN."),
    right: str = typer.Option(..., "--right", help="Right state: snapshot JSON path or mysql:// DSN."),
    database: list[str] | None = typer.Option(
        None, "--database", "-d", help="Databases to compare (required when a side is a live DSN; repeatable)."
    ),
    with_data: bool = typer.Option(
        False, "--with-data", help="Compare table rows; both sides need data evidence (samples or live)."
    ),
    host: str | None = typer.Option(None, "--host", help="MySQL host (overrides DSNs on BOTH sides)."),
    port: int | None = typer.Option(
        None, "--port", min=1, max=65535, help="MySQL port (overrides DSNs on BOTH sides)."
    ),
    user: str | None = typer.Option(None, "--user", help="MySQL user (overrides DSNs on BOTH sides)."),
    password: str | None = typer.Option(
        None, "--password", help="MySQL password (overrides DSNs on BOTH sides; env: MOUDO_MYSQL_PASSWORD)."
    ),
    report_json: Path | None = typer.Option(None, "--report-json", help="Write machine-readable report to file."),
) -> None:
    """Two-state equivalence check: structure by default, row-level data with --with-data.

    Exit 0=equivalent (data face explicitly annotated when not examined), 1=differences,
    2=environment or input error. Unlike verify, no changeset or expected state is involved.
    """
    from modou.equivalence import compare_states, compare_to_json, render_compare_text, resolve_side

    databases = list(dict.fromkeys(database)) if database else []
    if (_is_live_dsn(left) or _is_live_dsn(right)) and not databases:
        _cli_fail("--database is required when a side is a live DSN")

    def _close(conn: pymysql.connections.Connection | None) -> None:
        if conn is not None:
            conn.close()

    try:
        with contextlib.ExitStack() as stack:
            left_side, left_conn = resolve_side(
                left, "left", databases, allow_prompt=True, host=host, port=port, user=user, password=password
            )
            stack.callback(_close, left_conn)
            right_side, right_conn = resolve_side(
                right, "right", databases, allow_prompt=True, host=host, port=port, user=user, password=password
            )
            stack.callback(_close, right_conn)
            report = compare_states(left_side, right_side, with_data=with_data, databases=databases or None)
    except (pymysql.err.MySQLError, OSError, ValueError) as exc:
        _cli_fail(f"compare failed: {exc}", exc)

    if report_json is not None:
        _write_json_report(report_json, compare_to_json(report))
    typer.echo(render_compare_text(report))
    raise typer.Exit(code=report.exit_code)


# ── 净效果：merge ────────────────────────────────────────────────────────


@app.command()
def merge(
    changeset_dir: Path = typer.Argument(..., help="Changeset directory (V<seq>__<desc>.sql + manifest.txt)."),
    previous: Path = typer.Option(
        ..., "--previous", help="Previous state: snapshot JSON or a directory of .sql files (name order)."
    ),
    output: Path = typer.Option(..., "--output", "-o", help="Net-effect SQL file (must not exist; never overwritten)."),
    default_database: str | None = typer.Option(
        None, "--default-database", help="Default database for statements without USE/qualification."
    ),
    image: str | None = typer.Option(None, "--image", help="Shadow image (default: mysql:<previous version series>)."),
    container_cli: str | None = typer.Option(
        None, "--container-cli", help="Container CLI (podman/docker; auto-detect)."
    ),
    allow_legacy_names: bool = typer.Option(
        False, "--allow-legacy-names", help="Admit non-V-named .sql files (legacy directory)."
    ),
    keep_container: bool = typer.Option(
        False, "--keep-container", help="Keep both shadow containers for troubleshooting."
    ),
    report_json: Path | None = typer.Option(None, "--report-json", help="Write machine-readable report to file."),
) -> None:
    """Generate a net-effect SQL file by dual replay + introspection diff (ADR-0010).

    The artifact must pass the full-dimension equivalence gate (seed + artifact ≡ seed +
    changeset) before it is written; verification failure keeps the scene in the report and
    writes nothing. Existing deliverables are read-only; an existing target file is refused.
    """
    from modou.merge import merge_to_json, run_merge

    outcome = run_merge(
        changeset_dir,
        previous,
        output,
        default_database=default_database,
        image=image,
        container_cli=container_cli,
        allow_legacy_names=allow_legacy_names,
        keep_container=keep_container,
    )
    if report_json is not None:
        _write_json_report(report_json, merge_to_json(outcome.report))
    typer.echo(outcome.render())
    raise typer.Exit(code=outcome.exit_code)


# ── 优化：optimize ───────────────────────────────────────────────────────


@app.command()
def optimize(
    statements_file: Path = typer.Argument(..., help="File with slow SQL statement(s) (SELECT/UPDATE/DELETE)."),
    baseline: Path = typer.Option(
        ..., "--baseline", help="Sampled baseline snapshot JSON (see snapshot capture --sample-rows)."
    ),
    default_database: str | None = typer.Option(
        None, "--default-database", help="Default database for statements without USE/qualification."
    ),
    image: str | None = typer.Option(None, "--image", help="Shadow image (default: mysql:<baseline version series>)."),
    container_cli: str | None = typer.Option(
        None, "--container-cli", help="Container CLI (podman/docker; auto-detect)."
    ),
    report_json: Path | None = typer.Option(None, "--report-json", help="Write machine-readable report to file."),
    index_count_limit: int = typer.Option(
        10, "--index-count-limit", min=1, help="Secondary-index-per-table limit for side-effect warnings."
    ),
    liannu_bin: str | None = typer.Option(
        None,
        "--liannu-bin",
        help=(
            "Optional Liannu executable (contract 2.x): SELECT readonly gate, write-structure "
            "gate, advisory findings and shadow EXPLAIN plan analysis."
        ),
    ),
    keep_container: bool = typer.Option(
        False, "--keep-container", help="Keep the shadow container for troubleshooting."
    ),
) -> None:
    """Analyze slow SQL, propose index/rewrite candidates and verify them on a local shadow MySQL.

    Optional AI advisor via MOUDO_AI_* env (BYOK); without it no network call is made.
    """
    baseline_snapshot = _load_snapshot(baseline, "baseline snapshot")
    try:
        statements = split_statements(statements_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        typer.secho(f"cannot read statements file: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    advisor_config = ai_config_from_env(dict(os.environ))
    outcome = run_optimize(
        statements,
        baseline_snapshot,
        default_database=default_database,
        image=image,
        container_cli=container_cli,
        advisor_config=advisor_config,
        index_count_limit=index_count_limit,
        keep_container=keep_container,
        liannu_bin=liannu_bin,
    )

    if report_json is not None:
        _write_json_report(report_json, outcome.report_json)
    typer.echo(outcome.render())
    if outcome.exit_code != 0:
        raise typer.Exit(code=outcome.exit_code)


# ── 审核：lint ───────────────────────────────────────────────────────────


@app.command()
def lint(
    paths: list[Path] = typer.Argument(..., help="SQL file(s), directory or changeset directory."),
    report_json: Path | None = typer.Option(None, "--report-json", help="Write machine-readable hits to file."),
    skip_rule: list[str] = typer.Option([], "--skip-rule", help="Skip a rule id (repeatable; overrides config file)."),
    config: Path | None = typer.Option(None, "--config", help="Config file (default: modou.toml in cwd)."),
    liannu_bin: str | None = typer.Option(
        None,
        "--liannu-bin",
        help=(
            "Optional Liannu executable (contract 2.x): adds its advisory rules as an external "
            "rule source (local process; no DB, no network)."
        ),
    ),
    catalog_snapshot: Path | None = typer.Option(
        None,
        "--catalog-snapshot",
        help="Baseline snapshot JSON to build the engine catalog from (unlocks schema-aware rules).",
    ),
    fix_dry_run: bool = typer.Option(
        False, "--fix-dry-run", help="Show unified diff of safe autofixes without modifying files."
    ),
    fix: bool = typer.Option(False, "--fix", help="Apply safe autofixes to files, then re-lint."),
) -> None:
    """Run static SQL rule checks (no database). Exit 0/1/2.

    Optional external rule source via --liannu-bin (local process, opt-in).
    Optional AI residual review via MOUDO_AI_* env (BYOK); without it no network call is made
    and the report carries no AI section.
    """
    try:
        lint_config = load_lint_config(config)
    except LintConfigError as exc:
        typer.secho(f"lint config error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    fix_requested = fix_dry_run or fix
    if fix_requested and liannu_bin is None:
        typer.secho(
            "automatic fix requires --liannu-bin (external engine provides the safe fixes)",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)

    disabled = set(lint_config.disabled) | set(skip_rule)
    for path in paths:
        if not path.exists():
            typer.secho(f"path not found: {path}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2)
    # PARSE.001 是引擎产出的工具命中，不在规则清单中，但同样可跳过
    builtin_known_ids = {rule.rule_id for rule in RULES} | {PARSE_RULE_ID}
    fix_outcome = None
    catalog: dict[str, Any] | None = None
    try:
        if catalog_snapshot is not None and liannu_bin is not None:
            catalog = build_catalog_from_file(catalog_snapshot, liannu_bin=liannu_bin)
        result, fix_outcome = lint_external.run_lint_pipeline(
            list(paths),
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
        if fix_outcome is not None and fix_dry_run and fix_outcome.diff_text:
            typer.echo(fix_outcome.diff_text)
    except (OSError, UnicodeDecodeError, ValueError, lint_engine.LiannuLintError) as exc:
        typer.secho(f"lint failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    if fix_outcome is not None:
        typer.echo(lint_external.attach_fix(result, fix_outcome, write_back=fix))

    # AI 残留评审可选：未配置时不联网，观点只写入报告且不影响退出码
    opinions = _lint_ai_opinions(result, ai_config_from_env(dict(os.environ)))

    if report_json is not None:
        from modou.lint import result_to_json

        _write_json_report(report_json, attach_ai_opinions(result_to_json(result), opinions))
    typer.echo(render_lint_text(result) + render_opinions_section(opinions))
    raise typer.Exit(code=result.exit_code)


def _lint_ai_opinions(result: Any, ai_config: Any) -> list[AiOpinion]:
    """AI 残留评审可选：未配置零网络，观点不影响退出码。"""
    if ai_config is None:
        return []
    from modou.ai.bundler import StatementUnit
    from modou.ai.lane_lint import review_residual

    units = [StatementUnit(file=r.file, line=r.line, sql=r.sql) for r in result.residuals]
    return review_residual(units, result.hits, ai_config)


# ── 洞察：patrol ─────────────────────────────────────────────────────────

patrol_app = typer.Typer(help="漂移巡检：两方漂移 / 未用与冗余索引 / 慢日志指纹聚合。")
app.add_typer(patrol_app, name="patrol")


@patrol_app.command("drift")
def patrol_drift(
    baseline: Path = typer.Option(..., "--baseline", help="Baseline snapshot JSON."),
    after: Path | None = typer.Option(None, "--after", help="Current snapshot JSON (or use --dsn to capture live)."),
    dsn: str | None = typer.Option(None, "--dsn", help="Capture the current snapshot live from this DSN."),
    database: list[str] = typer.Option([], "--database", "-d", help="Databases to patrol (repeatable)."),
    host: MysqlHostOption = None,
    port: MysqlPortOption = None,
    user: MysqlUserOption = None,
    password: MysqlPasswordOption = None,
    report_json: Path | None = typer.Option(None, "--report-json"),
) -> None:
    """Two-way structural drift between a baseline snapshot and a current snapshot."""
    baseline_snapshot = _load_snapshot(baseline, "baseline snapshot")

    if after is not None:
        current_snapshot = _load_snapshot(after, "current snapshot")
    elif dsn is not None:
        if not database:
            typer.secho("--database is required with --dsn", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2)
        try:
            params = resolve_params(dsn, host, port, user, password, allow_prompt=True)
            from modou.snapshot.introspect import capture_snapshot

            current_snapshot = capture_snapshot(params, list(dict.fromkeys(database)))
        except (pymysql.err.MySQLError, OSError, ValueError) as exc:
            typer.secho(f"live capture failed: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc
    else:
        typer.secho("provide --after snapshot or --dsn for live capture", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)

    from modou.patrol.drift import drift_between_snapshots
    from modou.patrol.report import drift_render, drift_to_json

    report = drift_between_snapshots(baseline_snapshot.databases, current_snapshot.databases)
    if report_json is not None:
        _write_json_report(report_json, drift_to_json(report))
    typer.echo(drift_render(report))
    raise typer.Exit(code=report.exit_code)


@patrol_app.command("unused-indexes")
def patrol_unused_indexes(
    dsn: str | None = typer.Option(None, "--dsn", help="Live mode: DSN of the target server."),
    database: list[str] = typer.Option([], "--database", "-d", help="Databases (repeatable; live mode)."),
    snapshot: Path | None = typer.Option(None, "--snapshot", help="Offline mode: snapshot JSON for redundancy checks."),
    observe_days: int = typer.Option(
        DEFAULT_OBSERVE_DAYS, "--observe-days", min=1, help="Observation window in days for confirmed-unused."
    ),
    host: MysqlHostOption = None,
    port: MysqlPortOption = None,
    user: MysqlUserOption = None,
    password: MysqlPasswordOption = None,
    report_json: Path | None = typer.Option(None, "--report-json"),
) -> None:
    """Layered unused-index detection (live) plus offline redundancy judgment (snapshot)."""
    from modou.patrol.report import unused_render, unused_to_json
    from modou.patrol.unused_indexes import UnusedIndexesReport

    inventories, params, uptime = _patrol_inventories(dsn, database, snapshot, host, port, user, password)
    usages, redundancies = _judge_inventories(inventories, params, uptime, observe_days)
    report = UnusedIndexesReport(
        observe_days=observe_days, uptime_seconds=uptime, usages=usages, redundancies=redundancies
    )
    if report_json is not None:
        _write_json_report(report_json, unused_to_json(report))
    typer.echo(unused_render(report))


def _cli_fail(message: str, cause: Exception | None = None) -> NoReturn:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=2) from cause


def _load_snapshot(path: Path, label: str) -> Snapshot:
    try:
        return snapshot_from_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _cli_fail(f"cannot load {label}: {exc}", exc)


def _write_json_report(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        _cli_fail(f"cannot write report: {exc}", exc)
    typer.echo(f"report -> {path}", err=True)


def _patrol_inventories(
    dsn: str | None,
    database: list[str],
    snapshot: Path | None,
    host: str | None,
    port: int | None,
    user: str | None,
    password: str | None,
) -> tuple[list[Any], MysqlParams | None, int | None]:
    from modou.patrol.unused_indexes import PerformanceSchemaDisabledError, collect_from_live

    if dsn is not None:
        if not database:
            _cli_fail("--database is required with --dsn")
        try:
            params = resolve_params(dsn, host, port, user, password, allow_prompt=True)
            uptime: int | None = None
            last_uptime: int | None = None
            inventories = []
            conn = params.connect()
            try:
                for db_name in dict.fromkeys(database):
                    inventory, uptime = collect_from_live(conn, db_name)
                    inventories.append(inventory)
                last_uptime = uptime
            finally:
                conn.close()
        except (pymysql.err.MySQLError, OSError, ValueError, PerformanceSchemaDisabledError) as exc:
            _cli_fail(f"unused-indexes failed: {exc}", exc)
        return inventories, params, last_uptime
    if snapshot is not None:
        try:
            snapshot_data = snapshot_from_json(snapshot.read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            _cli_fail(f"cannot load snapshot: {exc}", exc)
        return list(snapshot_data.databases.values()), None, None
    _cli_fail("provide --dsn (live) or --snapshot (offline)")


def _judge_inventories(
    inventories: list[Any], params: MysqlParams | None, uptime: int | None, observe_days: int
) -> tuple[list[Any], list[Any]]:
    from modou.patrol.unused_indexes import (
        IndexUsage,
        PerformanceSchemaDisabledError,
        find_redundant_from_inventory,
        judge_unused_indexes,
        read_index_io_counts,
    )

    usages: list[IndexUsage] = []
    redundancies = []
    for inventory in inventories:
        if uptime is not None and params is not None:
            try:
                conn = params.connect()
                try:
                    counts = read_index_io_counts(conn, inventory.name)
                finally:
                    conn.close()
            except (pymysql.err.MySQLError, PerformanceSchemaDisabledError) as exc:
                _cli_fail(f"unused-indexes failed: {exc}", exc)
            usages.extend(judge_unused_indexes(inventory, counts, uptime_seconds=uptime, observe_days=observe_days))
        redundancies.extend(find_redundant_from_inventory(inventory))
    return usages, redundancies


@patrol_app.command("summarize")
def patrol_summarize(
    drift: Path | None = typer.Option(None, "--drift", help="Drift report JSON (patrol_drift)."),
    unused: Path | None = typer.Option(None, "--unused", help="Unused-indexes report JSON (patrol_unused_indexes)."),
    slowlog: Path | None = typer.Option(None, "--slowlog", help="Slowlog report JSON (patrol_slowlog)."),
    report_json: Path | None = typer.Option(None, "--report-json"),
) -> None:
    """Cross-signal patrol digest from existing reports.

    Optional AI narrative via MOUDO_AI_* env (BYOK); without it no network call is made,
    and opinions never affect the exit code.
    """
    from modou.patrol.summary import SummaryInputError, summarize_render, summarize_reports

    def _load(option: str, path: Path | None) -> dict[str, Any] | None:
        if path is None:
            return None
        try:
            return dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            typer.secho(f"cannot load {option} report: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc

    try:
        report = summarize_reports(
            _load("drift", drift),
            _load("unused", unused),
            _load("slowlog", slowlog),
            inputs={
                "drift": str(drift) if drift else None,
                "unused": str(unused) if unused else None,
                "slowlog": str(slowlog) if slowlog else None,
            },
        )
    except SummaryInputError as exc:
        typer.secho(f"patrol summarize failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    # AI 叙事可选：digest 是确定性事实，叙事只是观点，不影响退出码
    ai_config = ai_config_from_env(dict(os.environ))
    opinions: list[AiOpinion] = []
    if ai_config is not None:
        from modou.ai.lane_patrol import narrativize

        opinions = narrativize(report, config=ai_config)

    if report_json is not None:
        _write_json_report(report_json, attach_ai_opinions(report, opinions))
    typer.echo(summarize_render(report) + render_opinions_section(opinions))
    raise typer.Exit(code=int(report["exit_code"]))


@patrol_app.command("slowlog")
def patrol_slowlog(
    slowlog_file: Path = typer.Argument(..., help="Slow query log file (local, parsed offline)."),
    top: int = typer.Option(20, "--top", min=1, help="Top N fingerprints by total query time."),
    report_json: Path | None = typer.Option(None, "--report-json"),
    liannu_bin: str | None = typer.Option(
        None,
        "--liannu-bin",
        help=(
            "Optional Liannu executable (contract 2.x): deterministic workload analysis on the "
            "aggregated fingerprints (local process; no DB, no network)."
        ),
    ),
) -> None:
    """Aggregate a MySQL slow query log by query fingerprint (pt-query-digest semantics)."""
    from modou.patrol.report import slowlog_render, slowlog_to_json
    from modou.patrol.slowlog import LiannuWorkloadError, analyze_slowlog, analyze_workload

    try:
        report = analyze_slowlog(slowlog_file.read_text(encoding="utf-8", errors="replace"), str(slowlog_file), top=top)
    except OSError as exc:
        typer.secho(f"cannot read slowlog: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    if liannu_bin is not None:
        try:
            report.workload = analyze_workload(report, liannu_bin=liannu_bin)
        except LiannuWorkloadError as exc:
            typer.secho(f"slowlog workload analysis failed: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc
    if report_json is not None:
        _write_json_report(report_json, slowlog_to_json(report))
    typer.echo(slowlog_render(report))


# ── MCP 服务 ─────────────────────────────────────────────────────────────


@app.command()
def mcp() -> None:
    """Start the MCP server (stdio, local-only). Requires the 'mcp' extra."""
    try:
        from modou.server import run_server

        run_server()
    except ModuleNotFoundError as exc:
        if exc.name != "fastmcp":
            raise
        typer.secho(
            "MCP surface dependencies not installed (fastmcp missing); "
            "install with: uv tool install 'modou[mcp]' or pip install 'modou[mcp]'",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2) from exc


def _resolve_params(
    dsn: str | None,
    host: str | None,
    port: int | None,
    user: str | None,
    password: str | None,
) -> MysqlParams:
    """归一连接参数并允许交互提示；实现见 modou.params，MCP 共用。"""
    try:
        return resolve_params(dsn, host, port, user, password, allow_prompt=True)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


# ── 报告 UI ──────────────────────────────────────────────────────────────


@app.command()
def ui(
    report: list[Path] = typer.Option(..., "--report", help="Report JSON file(s) (repeatable)."),
    port: int = typer.Option(0, "--port", min=0, max=65535, help="Local port (0 = pick a free one)."),
    bind: str = typer.Option("127.0.0.1", "--bind", help="Bind address (loopback only)."),
    no_open: bool = typer.Option(False, "--no-open", help="Do not open the browser (headless/remote shell)."),
) -> None:
    """Render reports in a local read-only web UI (loopback only, no login)."""
    from modou.ui import ReportLoadError, load_report, run_ui
    from modou.ui.server import UiBindError

    try:
        for path in report:
            load_report(path)  # 先校验全部报告，坏输入不启动服务
        server, _reports = run_ui(list(report), port=port, bind=bind, open_browser=not no_open)
    except (ReportLoadError, UiBindError, OSError) as exc:
        # 端口占用/绑定失败属用户可修正的输入错误，退出码 2
        typer.secho(f"ui failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    import threading

    actual_port = server.server_address[1]
    # 始终打印地址：无头环境浏览器打不开时可手动访问
    typer.echo(f"serving on http://127.0.0.1:{actual_port} (Ctrl-C to stop)", err=True)
    try:
        # run_ui 已用守护线程运行 serve_forever，主线程只等待中断
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    raise typer.Exit(code=0)


if __name__ == "__main__":
    app()
