"""在影子库逐个验证索引与改写建议，并按库生成报告。

用候选前后的估计代价判定提升；EXPLAIN ANALYZE 只用于 SELECT 且仅作参考；单候选失败只降级，不中断整条流程。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pymysql
import pymysql.connections

from modou.db import quote_ident
from modou.liannu import (
    LiannuContractError,
    LiannuInvocationError,
    LiannuOutputError,
    LiannuStructureError,
    check_write_structure,
    plan_format_for_series,
    run_analysis,
    run_plan_analysis,
)
from modou.liannu_advisory import (
    ADVISORY_UNKNOWN_RULE,
    advisory_engine_version,
    advisory_findings,
    merge_skipped_rules,
)
from modou.optimize.advisor import AdvisorConfig, build_schema_summary, fetch_candidates
from modou.optimize.candidates import (
    FINDING_SOURCE_ADVISORY,
    FINDING_SOURCE_PLAN,
    MAX_CANDIDATES_PER_STATEMENT,
    IndexCandidate,
    StatementAnalysis,
    StatementTypeError,
    analyze_statement,
    build_index_ddl,
    index_name_for_candidate,
)
from modou.optimize.explain import (
    explain_analyze_tree,
    explain_json,
    explain_json_with_text,
    parse_explain_tree_actual_ms,
    refresh_statistics,
)
from modou.optimize.preflight import (
    LiannuPreflightBlockedError,
    LiannuPreflightError,
    preflight_sql,
)
from modou.optimize.report import EXIT_ERROR, EXIT_OK, STATUS_MEASURED, STATUS_UNVERIFIED, render_text, report_to_json
from modou.optimize.sideeffects import DEFAULT_INDEX_COUNT_LIMIT, check_candidate_side_effects
from modou.replay import env as replay_env
from modou.replay.container import ContainerRuntimeError, ShadowMySQL
from modou.replay.session import set_session_sql_mode
from modou.replay.shadow_runner import run_with_shadow
from modou.snapshot.compat import unsupported_version_errors, version_series
from modou.snapshot.introspect import read_meta
from modou.snapshot.model import Snapshot, TableDef
from modou.snapshot.restore import restore_snapshot

# 报告附带的实证说明
EVIDENCE_NOTE = (
    "代价为优化器估计（基于采样统计），无官方同值保证；"
    "提升幅度 =（基线代价 − 复测代价）/ 基线代价，影子库与目标库大版本一致"
)


class OptimizeInputError(Exception):
    """optimize 输入错误，映射退出码 2。"""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class OptimizeOutcome:
    report: dict[str, Any]

    @property
    def exit_code(self) -> int:
        return int(self.report.get("exit_code", EXIT_ERROR))

    def render(self) -> str:
        return render_text(self.report)

    @property
    def report_json(self) -> dict[str, Any]:
        return report_to_json(self.report)


def judge_improvement(cost_before: float | None, cost_after: float | None) -> tuple[str, str | None, float | None]:
    """代价判定：下降=实测提升；持平/上升/代价不可得=未验证（附原因）。"""
    if cost_before is None or cost_after is None:
        return STATUS_UNVERIFIED, "执行计划代价不可得（EXPLAIN JSON 缺少 query_cost 字段）", None
    if cost_after < cost_before:
        improvement = (cost_before - cost_after) / cost_before * 100.0
        return STATUS_MEASURED, None, round(improvement, 2)
    return STATUS_UNVERIFIED, "代价未降低（复测代价不低于基线）", None


def validate_inputs(
    statements: list[str], baseline: Snapshot, *, default_database: str | None = None
) -> list[StatementAnalysis]:
    """校验语句、版本、采样数据和快照覆盖范围。"""
    errors: list[str] = []
    if not statements:
        raise OptimizeInputError(["no statements to optimize"])
    errors.extend(unsupported_version_errors(baseline.meta))
    errors.extend(_sample_errors(baseline))

    analyses: list[StatementAnalysis] = []
    for position, sql in enumerate(statements, start=1):
        statement_errors, analysis = _analyze_one(sql, position, baseline, default_database)
        errors.extend(statement_errors)
        if analysis is not None and not errors:
            analyses.append(analysis)
    if errors:
        raise OptimizeInputError(errors)
    return analyses


def _sample_errors(baseline: Snapshot) -> list[str]:
    has_sample = any(
        table.sample is not None and table.sample.rows
        for inventory in baseline.databases.values()
        for table in inventory.tables.values()
    )
    if has_sample:
        return []
    return [
        "baseline snapshot has no sampled data (optimize needs row samples for cost comparison); "
        "re-capture with --sample-rows"
    ]


def _analyze_one(
    sql: str, position: int, baseline: Snapshot, default_database: str | None
) -> tuple[list[str], StatementAnalysis | None]:
    try:
        analysis = analyze_statement(sql, default_database)
    except (StatementTypeError, ValueError) as exc:
        return [f"statement #{position}: {exc}"], None
    if analysis.database is None:
        return [f"statement #{position}: statement has no qualified database and no --default-database was given"], None
    if analysis.database not in baseline.databases:
        return [f"statement #{position}: database {analysis.database!r} is not in the snapshot"], None
    errors = []
    for ref_db, ref_table in analysis.referenced_tables:
        inventory = baseline.databases.get(ref_db or analysis.database)
        if inventory is None or ref_table not in inventory.tables:
            errors.append(
                f"statement #{position}: referenced table {ref_db or analysis.database}.{ref_table} "
                "is not in the snapshot tables (re-capture including it)"
            )
    return errors, analysis


def resolve_candidates(
    candidates: list[IndexCandidate],
    tables_map: dict[str, dict[str, TableDef]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """校验候选引用的表与列，生成建议及丢弃原因，并把索引候选转为 DDL。"""
    suggestions: list[dict[str, Any]] = []
    dropped: list[str] = []
    seen: set[tuple[str | None, str, tuple[str, ...]]] = set()
    for candidate in candidates:
        if candidate.kind == "rewrite":
            suggestions.append(
                {
                    "source": candidate.source,
                    "kind": "rewrite",
                    "content": candidate.sql,
                    "columns": [],
                    "table": "",
                    "database": None,
                    "reason_label": candidate.reason,
                }
            )
            continue
        table = tables_map.get(candidate.database or "", {}).get(candidate.table)
        if table is None:
            dropped.append(
                f"{candidate.source} candidate index on unknown table {candidate.database}.{candidate.table} dropped"
            )
            continue
        known_columns = {col.name for col in table.columns}
        unknown = [col for col in candidate.columns if col not in known_columns]
        if unknown:
            dropped.append(
                f"{candidate.source} candidate index on {candidate.database}.{candidate.table} dropped: "
                f"unknown column(s) {', '.join(unknown)}"
            )
            continue
        key = (candidate.database, candidate.table, tuple(candidate.columns))
        if key in seen:
            continue
        seen.add(key)
        columns_meta = {col.name: col for col in table.columns}
        suggestions.append(
            {
                "source": candidate.source,
                "kind": "index",
                "content": build_index_ddl(candidate, columns_meta),
                "columns": list(candidate.columns),
                "table": candidate.table,
                "database": candidate.database,
                "reason_label": candidate.reason,
            }
        )
    return suggestions, dropped


def _new_external_state(plan_format: str | None) -> dict[str, Any]:
    """外部引擎证据聚合状态：判定闸/审核/计划分析的一次性产物。"""
    return {
        "engine_version": None,
        "skipped_rules": [],
        "plan_format": plan_format,
        "plan_degraded": [],
        "advisory_by_position": {},
    }


def _advisory_findings(envelope: dict[str, Any]) -> list[dict[str, str]]:
    """把规范审核条目映射为语句发现（证据级，带来源标注）。"""
    return [
        {
            "code": str(item.get("rule", ADVISORY_UNKNOWN_RULE)),
            "message": str(item.get("message", "")),
            "source": FINDING_SOURCE_ADVISORY,
            "level": str(item.get("level", "hint")),
        }
        for item in advisory_findings(envelope)
    ]


def _external_check_section(external: dict[str, Any]) -> dict[str, Any]:
    return {
        "engine_version": external["engine_version"],
        "skipped_rules": list(external["skipped_rules"]),
        "plan_analysis": {"format": external["plan_format"], "degraded": list(external["plan_degraded"])},
    }


def _run_external_gates(
    analyses: list[StatementAnalysis], liannu_bin: str, external: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """逐语句跑外部闸门与证据采集；返回 (输入错误, 环境错误)，任一错误即停。

    SELECT 先过只读判定闸（独立 check 调用，退出码契约经实战验证），再经 analyze
    信封取规范审核证据；写语句只走 analyze 结构闸（单条语句 + 写目标可识别）。
    """
    for position, analysis in enumerate(analyses, start=1):
        if analysis.is_select:
            try:
                preflight_sql(analysis.sql, liannu_bin)
            except LiannuPreflightBlockedError as exc:
                return [f"statement #{position}: Liannu preflight blocked: {exc}"], []
            except LiannuPreflightError as exc:
                return [], [f"Liannu preflight failed for statement #{position}: {exc}"]
        try:
            envelope = run_analysis(liannu_bin, analysis.sql)
        except (LiannuInvocationError, LiannuOutputError, LiannuContractError) as exc:
            return [], [f"Liannu analysis failed for statement #{position}: {exc}"]
        if not analysis.is_select:
            try:
                check_write_structure(envelope)
            except LiannuStructureError as exc:
                return [f"statement #{position}: {exc}"], []
        external["engine_version"] = advisory_engine_version(envelope)
        external["advisory_by_position"][position] = _advisory_findings(envelope)
        merge_skipped_rules(envelope, external["skipped_rules"])
    return [], []


def run_optimize(
    statements: list[str],
    baseline: Snapshot,
    *,
    default_database: str | None = None,
    image: str | None = None,
    container_cli: str | None = None,
    advisor_config: AdvisorConfig | None = None,
    index_count_limit: int = DEFAULT_INDEX_COUNT_LIMIT,
    keep_container: bool = False,
    shadow: ShadowMySQL | None = None,
    liannu_bin: str | None = None,
) -> OptimizeOutcome:
    """执行完整优化实证；默认销毁自建容器，注入的容器不接管生命周期。"""
    try:
        analyses = validate_inputs(statements, baseline, default_database=default_database)
    except OptimizeInputError as exc:
        return _error_outcome([], input_errors=exc.errors)

    external = _new_external_state(plan_format_for_series(version_series(baseline.meta.server_version)))
    if liannu_bin is not None:
        gate_input_errors, gate_env_errors = _run_external_gates(analyses, liannu_bin, external)
        if gate_input_errors or gate_env_errors:
            return _error_outcome(gate_env_errors, input_errors=gate_input_errors, external=external)

    involved_dbs = _involved_databases(analyses)
    tables_map = {db: baseline.databases[db].tables for db in involved_dbs if db in baseline.databases}

    if shadow is not None:
        return _guard_shadow_call(
            lambda: _optimize_on_shadow(
                shadow,
                baseline,
                analyses,
                involved_dbs,
                tables_map,
                advisor_config,
                index_count_limit,
                liannu_bin,
                external,
            )
        )

    resolved_image = image or f"mysql:{version_series(baseline.meta.server_version)}"

    def body(shadow: ShadowMySQL) -> OptimizeOutcome:
        return _guard_shadow_call(
            lambda: _optimize_on_shadow(
                shadow,
                baseline,
                analyses,
                involved_dbs,
                tables_map,
                advisor_config,
                index_count_limit,
                liannu_bin,
                external,
            )
        )

    try:
        started = ShadowMySQL.start(resolved_image, cli=container_cli)
    except ContainerRuntimeError as exc:
        # 容器拉起失败是环境错误；body 内无 start/close 路径，CRE 不会从这里产生
        return _error_outcome([f"shadow container failed: {exc}"], external=external)
    return run_with_shadow(lambda: started, body, keep_container=keep_container)


def _involved_databases(analyses: list[StatementAnalysis]) -> list[str]:
    """返回语句主库与所有引用库，供影子恢复和报告使用。"""
    databases = {analysis.database for analysis in analyses if analysis.database}
    databases.update(
        database for analysis in analyses for database, _ in analysis.referenced_tables if database is not None
    )
    return sorted(databases)


def _guard_shadow_call(call: Callable[[], OptimizeOutcome]) -> OptimizeOutcome:
    try:
        return call()
    except (pymysql.err.MySQLError, OSError, RuntimeError, ValueError) as exc:
        # 影子阶段运行异常收敛为退出码 2；编程错误不捕获
        return _error_outcome([f"shadow operation failed: {exc}"])


def _optimize_on_shadow(
    shadow: ShadowMySQL,
    baseline: Snapshot,
    analyses: list[StatementAnalysis],
    involved_dbs: list[str],
    tables_map: dict[str, dict[str, TableDef]],
    advisor_config: AdvisorConfig | None,
    index_count_limit: int,
    liannu_bin: str | None = None,
    external: dict[str, Any] | None = None,
) -> OptimizeOutcome:
    conn = shadow.connect_params().connect()
    try:
        shadow_meta = read_meta(conn)
        compat_errors = replay_env.compatibility_errors(baseline.meta, shadow_meta)
        if compat_errors:
            return _error_outcome(compat_errors)
        set_session_sql_mode(conn, baseline.meta.sql_mode)
        restore_snapshot(conn, baseline, database_filter=set(involved_dbs), include_data=True)
        refresh_statistics(conn, _sampled_tables(baseline, involved_dbs))

        schema_summary = build_schema_summary(baseline, set(involved_dbs))
        databases_report: dict[str, dict[str, Any]] = {}
        advisor_dropped: list[str] = []
        for position, analysis in enumerate(analyses, start=1):
            db_name = analysis.database or involved_dbs[0]
            conn.select_db(db_name)
            statement_report = _measure_statement(
                conn,
                position,
                analysis,
                tables_map,
                schema_summary,
                advisor_config,
                index_count_limit,
                advisor_dropped,
                liannu_bin=liannu_bin,
                external=external,
            )
            databases_report.setdefault(db_name, {"statements": []})["statements"].append(statement_report)

        report = {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "exit_code": EXIT_OK,
            "env_errors": [],
            "input_errors": [],
            "advisor": {
                "configured": advisor_config is not None,
                "model": advisor_config.model if advisor_config else None,
                "dropped": advisor_dropped,
            },
            "external_check": _external_check_section(external or _new_external_state(None)),
            "evidence_env": {
                "note": EVIDENCE_NOTE,
                "tables": _evidence_tables(baseline, involved_dbs),
            },
            "databases": databases_report,
        }
        return OptimizeOutcome(report=report)
    finally:
        conn.close()


def _measure_statement(
    conn: pymysql.connections.Connection,
    position: int,
    analysis: StatementAnalysis,
    tables_map: dict[str, dict[str, TableDef]],
    schema_summary: list[dict[str, Any]],
    advisor_config: AdvisorConfig | None,
    index_count_limit: int,
    advisor_dropped: list[str],
    liannu_bin: str | None = None,
    external: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """测量单条语句：基线计划、规则与 AI 候选、逐候选实证、两级状态。

    配置外部引擎时额外并入两类证据级发现（规范审核与计划结构分析），并对外部
    引擎执行改写候选预检；两类证据均不改变建议状态与退出码。
    """
    sql = analysis.sql
    plan_text: str | None = None
    if liannu_bin is not None and external is not None:
        baseline_plan, plan_text = explain_json_with_text(conn, sql)
    else:
        baseline_plan = explain_json(conn, sql)
    actual_before = _reference_actual_ms(conn, analysis)

    # AI 候选与规则候选一样，都需通过影子库实证。
    ai_candidates = fetch_candidates(
        advisor_config,
        sql,
        schema_summary,
        explain_facts={"query_cost": baseline_plan.query_cost, "table_accesses": baseline_plan.table_accesses},
        dropped=advisor_dropped,
    )
    # AI 候选通常不带库名，归属当前语句的库；表名校验在 resolve_candidates
    for candidate in ai_candidates:
        if candidate.kind == "index" and candidate.database is None and analysis.database is not None:
            candidate.database = analysis.database
    suggestions, dropped = resolve_candidates([*analysis.candidates, *ai_candidates], tables_map)
    advisor_dropped.extend(dropped)
    if len(suggestions) > MAX_CANDIDATES_PER_STATEMENT:
        advisor_dropped.extend(
            [
                f"{suggestion['source']} candidate {suggestion['kind']} on "
                f"{suggestion['database'] or suggestion['table']} dropped: "
                f"per-statement candidate limit {MAX_CANDIDATES_PER_STATEMENT} reached"
                for suggestion in suggestions[MAX_CANDIDATES_PER_STATEMENT:]
            ]
        )
        suggestions = suggestions[:MAX_CANDIDATES_PER_STATEMENT]
    kept, env_failed = _gate_rewrite_candidates(suggestions, liannu_bin=liannu_bin, advisor_dropped=advisor_dropped)
    measured = _measure_candidates(
        conn, analysis, kept, env_failed, tables_map, index_count_limit, actual_before, baseline_plan
    )

    findings = [
        {"code": f.code, "message": f.message, "source": f.source, **({"level": f.level} if f.level else {})}
        for f in analysis.findings
    ]
    if external is not None:
        findings.extend(external["advisory_by_position"].get(position, []))
    if liannu_bin is not None and external is not None and plan_text is not None:
        findings.extend(_merge_plan_findings(liannu_bin, plan_text, position, external))

    return {
        "index": position,
        "database": analysis.database,
        "sql": sql,
        "baseline": {
            "cost": baseline_plan.query_cost,
            "tables": baseline_plan.table_accesses,
            "actual_time_ms": actual_before,
        },
        "findings": findings,
        "suggestions": measured,
    }


def _measure_candidates(
    conn: pymysql.connections.Connection,
    analysis: StatementAnalysis,
    kept: list[dict[str, Any]],
    env_failed: dict[str, str],
    tables_map: dict[str, dict[str, TableDef]],
    index_count_limit: int,
    actual_before: float | None,
    baseline_plan: Any,
) -> list[dict[str, Any]]:
    """逐候选测量；预检环境失败的改写候选直接标未验证（不进影子实证）。"""
    measured: list[dict[str, Any]] = []
    for suggestion in kept:
        if suggestion["content"] in env_failed:
            result = _base_suggestion_result(
                suggestion, baseline_plan.query_cost, baseline_plan.table_accesses, actual_before
            )
            result["status"] = STATUS_UNVERIFIED
            result["reason"] = f"改写候选安全预检环境失败：{env_failed[suggestion['content']]}"
            measured.append(result)
            continue
        measured.append(
            _measure_suggestion(
                conn,
                analysis,
                suggestion,
                tables_map,
                index_count_limit,
                actual_before,
                baseline_plan.query_cost,
                baseline_plan.table_accesses,
            )
        )
    return measured


def _merge_plan_findings(
    liannu_bin: str, plan_text: str, position: int, external: dict[str, Any]
) -> list[dict[str, str]]:
    """影子基线计划的确定性结构分析：成功返回证据级发现；失败降级披露，不影响实测。"""
    try:
        plan_report = run_plan_analysis(liannu_bin, plan_text, plan_format=external["plan_format"])
    except (LiannuContractError, LiannuInvocationError, LiannuOutputError) as exc:
        external["plan_degraded"].append({"statement": position, "reason": str(exc)})
        return []
    return [
        {
            "code": str(item.get("rule", "PLAN")),
            "message": str(item.get("message", "")),
            "source": FINDING_SOURCE_PLAN,
        }
        for item in plan_report.get("findings", [])
    ]


def _base_suggestion_result(
    suggestion: dict[str, Any],
    baseline_cost: float | None,
    baseline_rows: list[dict[str, Any]],
    actual_before: float | None,
) -> dict[str, Any]:
    """建议条目的统一基础结构（两级状态之外的字段）。"""
    return {
        "source": suggestion["source"],
        "kind": suggestion["kind"],
        "content": suggestion["content"],
        "cost_before": baseline_cost,
        "cost_after": None,
        "improvement_pct": None,
        "rows_before": baseline_rows,
        "rows_after": [],
        "actual_time_before_ms": actual_before,
        "actual_time_after_ms": None,
        "reason": None,
        "side_effects": [],
    }


def _gate_rewrite_candidates(
    suggestions: list[dict[str, Any]],
    *,
    liannu_bin: str | None,
    advisor_dropped: list[str],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """改写候选过只读预检：拦截的丢弃并披露；预检环境失败的保留原因映射。

    返回 (放行候选, {改写 SQL: 环境失败原因})；未配置或非改写候选原样放行。
    """
    kept: list[dict[str, Any]] = []
    env_failed: dict[str, str] = {}
    for suggestion in suggestions:
        if suggestion["kind"] != "rewrite" or liannu_bin is None:
            kept.append(suggestion)
            continue
        try:
            preflight_sql(suggestion["content"], liannu_bin)
        except LiannuPreflightBlockedError as exc:
            advisor_dropped.append(f"ai rewrite candidate dropped: security preflight blocked ({exc})")
        except LiannuPreflightError as exc:
            env_failed[suggestion["content"]] = str(exc)
            kept.append(suggestion)
        else:
            kept.append(suggestion)
    return kept, env_failed


def _measure_suggestion(
    conn: pymysql.connections.Connection,
    analysis: StatementAnalysis,
    suggestion: dict[str, Any],
    tables_map: dict[str, dict[str, TableDef]],
    index_count_limit: int,
    actual_before: float | None,
    baseline_cost: float | None,
    baseline_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """测量单个候选：副作用检查、实证或跳过、状态判定。"""
    result = _base_suggestion_result(suggestion, baseline_cost, baseline_rows, actual_before)

    if suggestion["kind"] == "index":
        table = tables_map.get(suggestion["database"] or "", {}).get(suggestion["table"])
        notes = (
            check_candidate_side_effects(suggestion["columns"], table, index_count_limit=index_count_limit)
            if table is not None
            else []
        )
        result["side_effects"] = [{"kind": note.kind, "message": note.message} for note in notes]
        if any(note.kind == "CANDIDATE_REDUNDANT" for note in notes):
            result["status"] = STATUS_UNVERIFIED
            result["reason"] = "冗余候选：被现有索引覆盖（确定性判定），未进入影子实证"
            return result
        return _evidence_index_candidate(conn, analysis, suggestion, result, actual_before)
    return _evidence_rewrite_candidate(conn, suggestion, result)


def _evidence_index_candidate(
    conn: pymysql.connections.Connection,
    analysis: StatementAnalysis,
    suggestion: dict[str, Any],
    result: dict[str, Any],
    actual_before: float | None,
) -> dict[str, Any]:
    """实证索引候选：建索引、刷新统计、复测，再删除并刷新统计。"""
    db_name = suggestion["database"]
    table_name = suggestion["table"]
    index_name = index_name_for_candidate(suggestion["columns"])

    def drop_candidate_index() -> None:
        with conn.cursor() as cursor:
            cursor.execute(
                f"ALTER TABLE {quote_ident(db_name)}.{quote_ident(table_name)} DROP INDEX {quote_ident(index_name)}"
            )
        refresh_statistics(conn, [(db_name, table_name)])

    applied = False
    stage = "apply index"
    try:
        with conn.cursor() as cursor:
            cursor.execute(suggestion["content"])
        applied = True
        stage = "refresh statistics"
        refresh_statistics(conn, [(db_name, table_name)])
        stage = "explain"
        after_plan = explain_json(conn, analysis.sql)
        stage = "drop index"
        drop_candidate_index()
    except (pymysql.err.MySQLError, ValueError) as exc:
        result["status"] = STATUS_UNVERIFIED
        result["reason"] = f"影子实证环境原因（{stage} 阶段）：{exc}"
        if applied:
            # 索引已落地时尽力回滚；删除失败必须披露，否则后续候选基线会偏高
            try:
                drop_candidate_index()
            except (pymysql.err.MySQLError, ValueError) as drop_exc:
                result["side_effects"].append(
                    {
                        "kind": "INDEX_DROP_FAILED",
                        "message": (f"候选索引 {index_name} 未能从影子库删除，后续候选的基线可能偏高：{drop_exc}"),
                    }
                )
        return result

    status, reason, improvement = judge_improvement(result["cost_before"], after_plan.query_cost)
    result.update(
        status=status,
        reason=reason,
        improvement_pct=improvement,
        cost_after=after_plan.query_cost,
        rows_after=after_plan.table_accesses,
        actual_time_after_ms=_reference_actual_ms(conn, analysis) if analysis.is_select else None,
    )
    return result


def _evidence_rewrite_candidate(
    conn: pymysql.connections.Connection,
    suggestion: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    """只取得改写语句的计划；没有结果等价证据时不得宣称实测提升。"""
    try:
        after_plan = explain_json(conn, suggestion["content"])
    except (pymysql.err.MySQLError, ValueError) as exc:
        result["status"] = STATUS_UNVERIFIED
        result["reason"] = f"改写语句无法在影子库取得执行计划：{exc}"
        return result
    result.update(
        status=STATUS_UNVERIFIED,
        reason="改写只取得 EXPLAIN 计划，未证明与原语句结果等价",
        cost_after=after_plan.query_cost,
        rows_after=after_plan.table_accesses,
    )
    return result


def _reference_actual_ms(conn: pymysql.connections.Connection, analysis: StatementAnalysis) -> float | None:
    """对 SELECT 执行 EXPLAIN ANALYZE 取参考耗时；DML 不执行。"""
    if not analysis.is_select:
        return None
    try:
        return parse_explain_tree_actual_ms(explain_analyze_tree(conn, analysis.sql))
    except (pymysql.err.MySQLError, ValueError):
        return None


def _sampled_tables(baseline: Snapshot, dbs: list[str]) -> list[tuple[str, str]]:
    return [
        (db, table.name)
        for db in dbs
        if db in baseline.databases
        for table in baseline.databases[db].tables.values()
        if table.sample is not None and table.sample.rows
    ]


def _evidence_tables(baseline: Snapshot, dbs: list[str]) -> list[dict[str, Any]]:
    """列出涉及库的全部表；未采样表的 sampled_rows 为 None。"""
    tables: list[dict[str, Any]] = []
    for db in dbs:
        if db not in baseline.databases:
            continue
        for table in baseline.databases[db].tables.values():
            sample = table.sample
            tables.append(
                {
                    "database": db,
                    "table": table.name,
                    "sampled_rows": sample.sampled_rows if sample is not None else None,
                    "estimated_rows": sample.estimated_rows if sample is not None else None,
                }
            )
    return tables


def _error_outcome(
    errors: list[str],
    *,
    input_errors: list[str] | None = None,
    external: dict[str, Any] | None = None,
) -> OptimizeOutcome:
    return OptimizeOutcome(
        report={
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "exit_code": EXIT_ERROR,
            "env_errors": errors,
            "input_errors": input_errors or [],
            "advisor": {"configured": False, "model": None, "dropped": []},
            "external_check": _external_check_section(external or _new_external_state(None)),
            "evidence_env": {"note": "", "tables": []},
            "databases": {},
        }
    )
