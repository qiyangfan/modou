"""验收管线：在影子库回放变更集推导期望态，再与基线和实际快照做三方 diff。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pymysql
from pymysql.connections import Connection

from modou.changeset.pack import (
    WARNING_KIND_NOTICE,
    WARNING_LEVEL_MEDIUM,
    ChangesetValidationError,
    PackResult,
    StatementWarning,
    pack_changeset,
    split_packed,
)
from modou.diff.threeway import ObjectConclusion, three_way_diff
from modou.replay import env as replay_env
from modou.replay.container import ContainerRuntimeError, ShadowMySQL
from modou.replay.replay import ReplayError, replay_statements
from modou.replay.shadow_runner import run_with_shadow
from modou.report.render import EXIT_DIFF, EXIT_ERROR, EXIT_OK, VerifyReport, render_text, report_to_json
from modou.snapshot.compat import unsupported_version_errors, version_series
from modou.snapshot.introspect import read_database_inventory, read_meta
from modou.snapshot.model import DatabaseInventory, Snapshot
from modou.snapshot.restore import restore_snapshot

# MySQL ER_NO_DB_ERROR：语句未限定目标库且会话无默认库
ER_NO_DB_ERROR = 1046


class VerifyInputError(Exception):
    """verify 输入错误，映射退出码 2。"""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class VerifyOutcome:
    report: VerifyReport
    report_json: dict[str, Any]

    @property
    def exit_code(self) -> int:
        return self.report.exit_code

    def render(self) -> str:
        return render_text(self.report)


def run_verify(
    baseline: Snapshot,
    after: Snapshot,
    changeset_dir: Path,
    *,
    image: str | None = None,
    container_cli: str | None = None,
    database_filter: list[str] | None = None,
    default_database: str | None = None,
    allow_legacy_names: bool = False,
    keep_container: bool = False,
    shadow: ShadowMySQL | None = None,
) -> VerifyOutcome:
    """执行完整验收；默认销毁自建容器，注入的容器不接管生命周期。"""
    try:
        # 锁风险注记跟随基线大版本；5.7 无 INSTANT
        target_major = "5.7" if version_series(baseline.meta.server_version).startswith("5.") else "8.0"
        pack = pack_changeset(changeset_dir, allow_legacy_names=allow_legacy_names, target_major=target_major)
    except ChangesetValidationError as exc:
        raise VerifyInputError(exc.errors) from exc
    _append_dml_evidence_warning(pack, baseline, after)

    # 采集/内省依赖 8.0+ 元数据（STATISTICS.expression、CHECK_CONSTRAINTS），
    # 入口处拒绝更老版本；5.7 只用于 pack 的锁风险注记
    version_errors = unsupported_version_errors(baseline.meta)
    if version_errors:
        return _outcome(EXIT_ERROR, pack=pack, errors=version_errors)

    requested_dbs = _resolve_database_filter(baseline, after, database_filter)
    # 基线缺库可能是变更集新建库；只有回放后影子中也没有该库时才是输入错误
    baseline_missing = [db for db in requested_dbs if db not in baseline.databases]

    if shadow is not None:
        return _verify_on_shadow(shadow, baseline, after, pack, requested_dbs, default_database, baseline_missing)

    started, failure = _start_shadow(image, baseline, container_cli, pack)
    if failure is not None:
        return failure
    if started is None:  # 与 failure 二选一；不用 assert，python -O 下仍生效
        return _outcome(EXIT_ERROR, pack=pack, errors=["shadow container did not start (unknown reason)"])
    return run_with_shadow(
        lambda: started,
        lambda shadow: _verify_on_shadow(
            shadow, baseline, after, pack, requested_dbs, default_database, baseline_missing
        ),
        keep_container=keep_container,
    )


def _append_dml_evidence_warning(pack: PackResult, baseline: Snapshot, after: Snapshot) -> None:
    """数据面证据缺口警告（M-004）：变更含 DML 而快照未采样行时，结论只覆盖结构面。

    非阻塞：追加为 notice 级预警，报告与 JSON 双出口随 pack_warnings 呈现，退出码语义不变。
    """
    if not pack.contains_dml:
        return
    if _snapshot_sampled(baseline) or _snapshot_sampled(after):
        return
    pack.warnings.append(
        StatementWarning(
            source_file="-",
            statement_index=0,
            kind=WARNING_KIND_NOTICE,
            level=WARNING_LEVEL_MEDIUM,
            message=(
                "验收证据缺口：变更集含数据语句（DML），但执行前后快照均未采样行，数据面未被验收，"
                "本次结论仅覆盖结构面；如需数据面验收，请用 --sample-rows 重新采集快照。"
            ),
        )
    )


def _snapshot_sampled(snapshot: Snapshot) -> bool:
    """快照是否携带采样行（任一表 sampled_rows > 0 即视为带采样）。"""
    return any(
        table.sample is not None and table.sample.sampled_rows > 0
        for database in snapshot.databases.values()
        for table in database.tables.values()
    )


def _resolve_database_filter(baseline: Snapshot, after: Snapshot, database_filter: list[str] | None) -> list[str]:
    if database_filter:
        return list(dict.fromkeys(database_filter))
    return sorted(set(baseline.databases) | set(after.databases))


def _start_shadow(
    image: str | None,
    baseline: Snapshot,
    container_cli: str | None,
    pack: PackResult,
) -> tuple[ShadowMySQL | None, VerifyOutcome | None]:
    resolved_image = image or f"mysql:{version_series(baseline.meta.server_version)}"
    try:
        return ShadowMySQL.start(resolved_image, cli=container_cli), None
    except ContainerRuntimeError as exc:
        return None, _outcome(EXIT_ERROR, pack=pack, errors=[f"shadow container failed: {exc}"])


def _verify_on_shadow(
    shadow: ShadowMySQL,
    baseline: Snapshot,
    after: Snapshot,
    pack: PackResult,
    requested_dbs: list[str],
    default_database: str | None,
    baseline_missing: list[str],
) -> VerifyOutcome:
    try:
        return _verify_on_shadow_inner(shadow, baseline, after, pack, requested_dbs, default_database, baseline_missing)
    except (pymysql.err.MySQLError, OSError, ValueError, RuntimeError) as exc:
        # 影子库阶段的运行异常收敛为退出码 2；编程错误不捕获
        return _outcome(EXIT_ERROR, pack=pack, errors=[f"shadow operation failed: {exc}"])


def _verify_on_shadow_inner(
    shadow: ShadowMySQL,
    baseline: Snapshot,
    after: Snapshot,
    pack: PackResult,
    requested_dbs: list[str],
    default_database: str | None,
    baseline_missing: list[str],
) -> VerifyOutcome:
    conn = shadow.connect_params().connect()
    try:
        shadow_meta = read_meta(conn)
        compat_errors = replay_env.compatibility_errors(baseline.meta, shadow_meta)
        if compat_errors:
            return _outcome(EXIT_ERROR, pack=pack, errors=compat_errors)

        # 会话 sql_mode 对齐基线，否则同一条语句可能得到不同结果
        _set_session_sql_mode(conn, baseline.meta.sql_mode)
        restore_snapshot(conn, baseline, database_filter=set(requested_dbs))
    finally:
        conn.close()

    # 回放用新会话：restore 会残留当前库，复用会掩盖缺少 --default-database 的错误
    conn = shadow.connect_params().connect()
    try:
        _set_session_sql_mode(conn, baseline.meta.sql_mode)
        if default_database is not None:
            conn.select_db(default_database)
        # split_packed 与预警序号同源（字符集前导不计入语句序号，M-005）
        result = replay_statements(conn, split_packed(pack.packed_sql))
        if result.error is not None:
            return _replay_failed(pack, result.error)
        expected_dbs = _introspect_expected(conn, requested_dbs)
    finally:
        conn.close()

    # 基线缺库且回放后影子中也没有：期望态无法推导
    un_derived = [db for db in baseline_missing if db not in expected_dbs]
    if un_derived:
        return _outcome(
            EXIT_ERROR,
            pack=pack,
            errors=[
                f"database {db!r} is absent from the baseline snapshot and was not created by replaying the "
                "changeset; expected state cannot be derived"
                for db in un_derived
            ],
        )

    databases: dict[str, list[ObjectConclusion]] = {}
    for db_name in requested_dbs:
        conclusions = three_way_diff(
            baseline.databases.get(db_name),
            expected_dbs.get(db_name),
            after.databases.get(db_name),
        )
        if conclusions:
            databases[db_name] = conclusions
    return _outcome(EXIT_DIFF if databases else EXIT_OK, pack=pack, databases=databases)


def _set_session_sql_mode(conn: Connection, sql_mode: str) -> None:
    with conn.cursor() as cursor:
        cursor.execute("SET SESSION sql_mode = %s", (sql_mode,))


def _replay_failed(pack: PackResult, error: ReplayError) -> VerifyOutcome:
    payload = {
        "statement_index": error.statement_index,
        "sql": error.sql,
        "error_code": error.error_code,
        "error_message": error.error_message,
    }
    hint = (
        " (hint: statements without USE/qualified names need --default-database)"
        if error.error_code == ER_NO_DB_ERROR
        else ""
    )
    return _outcome(
        EXIT_ERROR,
        pack=pack,
        replay_error=payload,
        errors=[
            f"changeset replay failed at statement #{error.statement_index}: "
            f"error {error.error_code}: {error.error_message}{hint}"
        ],
    )


def _introspect_expected(conn: Connection, requested_dbs: list[str]) -> dict[str, DatabaseInventory]:
    """内省影子库得到期望态；不存在的库跳过，由管线判定。"""
    with conn.cursor() as cursor:
        cursor.execute("SELECT schema_name FROM information_schema.SCHEMATA")
        existing = {str(row[0]) for row in cursor.fetchall()}
    expected: dict[str, DatabaseInventory] = {}
    for db_name in requested_dbs:
        if db_name in existing:
            expected[db_name] = read_database_inventory(conn, db_name)
    return expected


def _outcome(
    exit_code: int,
    *,
    errors: list[str] | None = None,
    pack: PackResult | None = None,
    replay_error: dict[str, Any] | None = None,
    databases: dict[str, list[ObjectConclusion]] | None = None,
) -> VerifyOutcome:
    report = VerifyReport(
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        exit_code=exit_code,
        env_errors=errors or [],
        replay_error=replay_error,
        pack_warnings=pack.warnings if pack else [],
        databases=databases or {},
    )
    return VerifyOutcome(report=report, report_json=report_to_json(report))
