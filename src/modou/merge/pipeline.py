"""merge 管线：双态回放 + 内省对照 + 等价验证门槛（ADR-0010）。

P0 = --previous 种子库（快照或 SQL 目录）；P1 = P0 + 变更集（目标态）；净效果 DDL
由 P0/P1 内省差异合成，DML 原序保留；P2 = 同种子重建 + 执行产物，P2 ≡ P1 全维度
等价（结构 + 数据逐行）才落盘；验证失败不写产物并保留差异明细。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pymysql
from pymysql.connections import Connection

from modou.changeset.pack import ChangesetValidationError, PackResult, pack_changeset, split_packed
from modou.db import quote_ident
from modou.equivalence import CompareReport, SideState, compare_states, live_row_reader
from modou.merge.header import artifact_header
from modou.merge.report import (
    EXIT_ERROR,
    EXIT_GATE_FAILED,
    EXIT_OK,
    ArtifactSummary,
    ChangesetSummary,
    MergeReport,
    PreviousState,
    merge_to_json,
    render_merge_text,
)
from modou.merge.report import VerificationSummary as VerificationSummary
from modou.merge.synthesize import SynthesisResult, assemble_artifact, synthesize
from modou.replay import env as replay_env
from modou.replay.container import ShadowMySQL
from modou.replay.replay import ReplayError, ReplayResult, replay_statements
from modou.replay.session import set_session_sql_mode
from modou.replay.shadow_runner import run_with_two_shadows
from modou.replay.splitter import split_statements
from modou.snapshot.compat import unsupported_version_errors, version_series
from modou.snapshot.introspect import read_database_inventory, read_meta
from modou.snapshot.model import (
    SAMPLE_METHOD_PRIMARY_KEY_ASC,
    DatabaseInventory,
    Snapshot,
    SnapshotMeta,
    snapshot_from_json,
)
from modou.snapshot.restore import restore_snapshot

DEFAULT_IMAGE = "mysql:8.4"
# 系统库不参与净效果对照
_SYSTEM_DATABASES = {"mysql", "information_schema", "performance_schema", "sys"}


class MergeInputError(Exception):
    """merge 输入错误（种子不可读、变更集回放失败等），映射退出码 2。"""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


# 上一状态种子类型（报告 JSON 契约值，勿改拼写）
PREVIOUS_KIND_SNAPSHOT = "snapshot"
PREVIOUS_KIND_SQL_DIR = "sql_dir"


@dataclass(frozen=True)
class PreviousSpec:
    """上一状态种子：结构快照或按文件名字节序回放的 SQL 目录。"""

    kind: str  # 取值 PREVIOUS_KIND_* 常量（报告契约值，勿改拼写）
    display: str
    fingerprint: str
    snapshot: Snapshot | None = None
    sql_files: tuple[tuple[str, str], ...] = ()


@dataclass
class MergeOutcome:
    report: MergeReport
    report_json: dict[str, Any]

    @property
    def exit_code(self) -> int:
        return self.report.exit_code

    def render(self) -> str:
        return render_merge_text(self.report)


def run_merge(
    changeset_dir: Path,
    previous_path: Path,
    output_path: Path,
    *,
    default_database: str | None = None,
    image: str | None = None,
    container_cli: str | None = None,
    allow_legacy_names: bool = False,
    keep_container: bool = False,
) -> MergeOutcome:
    """生成净效果增量并通过验证门槛；门槛不通过不写产物，目标文件已存在时拒绝覆盖。"""
    if output_path.exists():
        return _error_outcome(output_path, [f"refusing to overwrite existing target file: {output_path}"])
    try:
        pack = pack_changeset(changeset_dir, allow_legacy_names=allow_legacy_names)
    except ChangesetValidationError as exc:
        return _error_outcome(output_path, [f"changeset validation failed: {'; '.join(exc.errors)}"])
    try:
        spec = _resolve_previous(previous_path)
    except MergeInputError as exc:
        return _error_outcome(output_path, list(exc.errors))

    try:

        def start() -> ShadowMySQL:
            return _start_shadow(spec, image, container_cli)

        def body(shadow_a: ShadowMySQL, shadow_b: ShadowMySQL) -> MergeOutcome:
            return _merge_on_shadows(
                shadow_a, shadow_b, spec, pack, changeset_dir, output_path, default_database=default_database
            )

        return run_with_two_shadows(start, body, keep_container=keep_container)
    except MergeInputError as exc:
        return _error_outcome(output_path, list(exc.errors))
    except (pymysql.err.MySQLError, OSError, ValueError, RuntimeError) as exc:
        # 影子库阶段的运行异常收敛为退出码 2；编程错误不捕获
        return _error_outcome(output_path, [f"shadow operation failed: {exc}"])


def _merge_on_shadows(
    shadow_a: ShadowMySQL,
    shadow_b: ShadowMySQL,
    spec: PreviousSpec,
    pack: PackResult,
    changeset_dir: Path,
    output_path: Path,
    *,
    default_database: str | None,
) -> MergeOutcome:
    params_a, params_b = shadow_a.connect_params(), shadow_b.connect_params()

    # 影子 A：种子 → P0 → 变更集 → P1（目标态）
    meta_a, p0, p1 = _build_target_state(params_a, spec, pack, default_database)
    # 净效果合成与装配（纯内核；产物字节不含时间戳，出处头除外）
    synthesis = synthesize(p0, p1, _collect_dml(pack), default_database=default_database)
    artifact = assemble_artifact(
        artifact_header(changeset_dir, f"{spec.kind} {spec.display}", spec.fingerprint, pack, synthesis),
        synthesis,
    )
    # 影子 B：同种子重建 → 执行产物（P2）
    meta_b, artifact_replay = _build_artifact_state(params_b, spec, artifact, default_database)
    note = ""
    compare_report: CompareReport | None = None
    if artifact_replay.error is not None:
        # 产物自身执行失败 = 验证不通过（生成物问题，退出码 1 而非 2）；
        # 门槛对照无需进行——其结论必被本错误取代（报告 findings=None + note）
        note = f"产物执行失败：{_replay_error_text('artifact', artifact_replay.error)}"
        passed = False
    else:
        # 验证门槛：P2（种子 + 产物）≡ P1（种子 + 变更集），结构 + 数据逐行全等才落盘
        compare_report = _verify_shadows(params_a, params_b, meta_a, meta_b, p1)
        passed = compare_report.exit_code == 0

    if passed:
        try:
            with output_path.open("x", encoding="utf-8") as output_file:
                output_file.write(artifact)
        except OSError as exc:
            return _error_outcome(output_path, [f"cannot write merged artifact: {exc}"])

    return _success_outcome(
        changeset_dir=changeset_dir,
        spec=spec,
        pack=pack,
        output_path=output_path,
        written=passed,
        synthesis=synthesis,
        verification=_verification_payload(compare_report, note),
    )


def _build_target_state(
    params: Any, spec: PreviousSpec, pack: PackResult, default_database: str | None
) -> tuple[SnapshotMeta, dict[str, DatabaseInventory], dict[str, DatabaseInventory]]:
    """影子库上构建目标态：种子 → P0 内省 → 回放变更集 → P1 内省。

    种子会话与回放会话分离：restore 残留当前库会掩盖缺参错误。
    """
    conn = params.connect()
    try:
        meta = read_meta(conn)
        compat = _compatibility_errors(spec, meta)
        if compat:
            raise MergeInputError(compat)
        _seed_shadow(conn, spec, default_database)
        p0 = _introspect_databases(conn)
    finally:
        conn.close()
    conn = params.connect()
    try:
        replay = _replay_changeset(conn, pack, _sql_mode(spec), default_database)
        if replay.error is not None:
            raise MergeInputError([_replay_error_text("changeset", replay.error)])
        p1 = _introspect_databases(conn)
    finally:
        conn.close()
    return meta, p0, p1


def _build_artifact_state(
    params: Any, spec: PreviousSpec, artifact: str, default_database: str | None
) -> tuple[SnapshotMeta, ReplayResult]:
    """影子库上构建产物态：同种子重建 → 执行净效果产物。"""
    conn = params.connect()
    try:
        meta = read_meta(conn)
        compat = _compatibility_errors(spec, meta)
        if compat:
            raise MergeInputError(compat)
        _seed_shadow(conn, spec, default_database)
    finally:
        conn.close()
    conn = params.connect()
    try:
        _prepare_session(conn, _sql_mode(spec), default_database)
        replay = _execute_artifact(conn, artifact)
    finally:
        conn.close()
    return meta, replay


def _verify_shadows(
    params_a: Any,
    params_b: Any,
    meta_a: SnapshotMeta,
    meta_b: SnapshotMeta,
    p1: dict[str, DatabaseInventory],
) -> CompareReport:
    """P2 内省 + P2 ≡ P1 全维度等价判定（数据逐行，双侧实时库）。"""
    conn_p1 = params_a.connect()
    conn_p2 = params_b.connect()
    try:
        p2 = _introspect_databases(conn_p2)
        return _verify_equivalence(conn_p1, conn_p2, meta_a, meta_b, p1, p2)
    finally:
        conn_p1.close()
        conn_p2.close()


def _verify_equivalence(
    conn_p1: Connection,
    conn_p2: Connection,
    meta_a: SnapshotMeta,
    meta_b: SnapshotMeta,
    p1: dict[str, DatabaseInventory],
    p2: dict[str, DatabaseInventory],
) -> CompareReport:
    """构造两侧实时状态并做全维度等价判定（P2 为左、P1 为右）。"""
    p2_side = SideState.from_live(
        meta=meta_b,
        databases=p2,
        display="shadow:P2（种子+产物）",
        reader=live_row_reader(conn_p2),
    )
    p1_side = SideState.from_live(
        meta=meta_a, databases=p1, display="shadow:P1（种子+变更集）", reader=live_row_reader(conn_p1)
    )
    return compare_states(p2_side, p1_side, with_data=True)


def _start_shadow(spec: PreviousSpec, image: str | None, container_cli: str | None) -> ShadowMySQL:
    resolved = image or (
        f"mysql:{version_series(spec.snapshot.meta.server_version)}" if spec.snapshot is not None else DEFAULT_IMAGE
    )
    return ShadowMySQL.start(resolved, cli=container_cli)


def _resolve_previous(path: Path) -> PreviousSpec:
    """解析上一状态：快照 JSON 或 SQL 目录（按文件名字节序，不递归子目录）。"""
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8")
            snapshot = snapshot_from_json(text)
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
            raise MergeInputError([f"cannot load previous snapshot {path}: {exc}"]) from exc
        incomplete = _incomplete_snapshot_data_tables(snapshot)
        if incomplete:
            names = ", ".join(incomplete)
            raise MergeInputError(
                [
                    "previous snapshot does not contain complete row data required by the merge verification gate: "
                    f"{names}; recapture with --sample-rows large enough to include all rows, "
                    "or use a SQL directory seed"
                ]
            )
        return PreviousSpec(
            kind=PREVIOUS_KIND_SNAPSHOT, display=str(path), fingerprint=_sha16(text.encode("utf-8")), snapshot=snapshot
        )
    if path.is_dir():
        files = sorted(p for p in path.glob("*.sql") if p.is_file())
        digest = hashlib.sha256()
        loaded: list[tuple[str, str]] = []
        for file_path in files:
            try:
                content = file_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise MergeInputError([f"cannot read previous SQL file {file_path}: {exc}"]) from exc
            digest.update(file_path.name.encode("utf-8"))
            digest.update(b"\0")
            digest.update(content.encode("utf-8"))
            digest.update(b"\0")
            loaded.append((file_path.name, content))
        return PreviousSpec(
            kind=PREVIOUS_KIND_SQL_DIR, display=str(path), fingerprint=_sha16(digest.digest()), sql_files=tuple(loaded)
        )
    raise MergeInputError([f"previous state not found (snapshot JSON or SQL directory expected): {path}"])


def _incomplete_snapshot_data_tables(snapshot: Snapshot) -> list[str]:
    incomplete: list[str] = []
    for database_name, database in sorted(snapshot.databases.items()):
        for table_name, table in sorted(database.tables.items()):
            sample = table.sample
            if (
                sample is None
                or sample.method != SAMPLE_METHOD_PRIMARY_KEY_ASC
                or sample.sampled_rows != len(sample.rows)
            ):
                incomplete.append(f"{database_name}.{table_name}")
    return incomplete


def _sha16(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _compatibility_errors(spec: PreviousSpec, shadow_meta: SnapshotMeta) -> list[str]:
    """快照种子校验影子版本系列与大小写参数；SQL 目录种子只校验 8.0 地板。"""
    if spec.snapshot is not None:
        return replay_env.compatibility_errors(spec.snapshot.meta, shadow_meta)
    return unsupported_version_errors(shadow_meta)


def _sql_mode(spec: PreviousSpec) -> str:
    return spec.snapshot.meta.sql_mode if spec.snapshot is not None else ""


def _seed_shadow(conn: Connection, spec: PreviousSpec, default_database: str | None = None) -> None:
    """灌入上一状态：快照带样本数据随行；SQL 目录逐文件按序回放（默认库口径与变更集一致）。"""
    if spec.snapshot is not None:
        restore_snapshot(conn, spec.snapshot, include_data=True)
        return
    # 宿主库在空影子库上不存在时先补建（继承服务器默认字符集），
    # 与「运维侧预建 schema 再回放」的既有交付习惯一致
    if default_database is not None:
        with conn.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE IF NOT EXISTS {quote_ident(default_database)}")
    _prepare_session(conn, "", default_database)
    for name, content in spec.sql_files:
        result = replay_statements(conn, split_statements(content))
        if result.error is not None:
            raise MergeInputError([_replay_error_text(f"previous SQL file {name}", result.error)])


def _prepare_session(conn: Connection, sql_mode: str, default_database: str | None) -> None:
    if sql_mode:
        set_session_sql_mode(conn, sql_mode)
    if default_database is not None:
        conn.select_db(default_database)


def _replay_changeset(conn: Connection, pack: PackResult, sql_mode: str, default_database: str | None) -> ReplayResult:
    """在种子库上回放变更集；会话口径与 verify 一致（sql_mode 对齐 + 默认库注入）。"""
    _prepare_session(conn, sql_mode, default_database)
    return replay_statements(conn, split_packed(pack.packed_sql))


def _execute_artifact(conn: Connection, artifact: str) -> ReplayResult:
    """在种子库上执行净效果产物；前导 SET NAMES 计入语句序（产物自含）。"""
    return replay_statements(conn, split_statements(artifact))


def _introspect_databases(conn: Connection) -> dict[str, DatabaseInventory]:
    """内省全部非系统库；不存在的库不会出现（由 SCHEMATA 枚举保证）。"""
    with conn.cursor() as cursor:
        cursor.execute("SELECT schema_name FROM information_schema.SCHEMATA")
        existing = {str(row[0]) for row in cursor.fetchall()}
    return {name: read_database_inventory(conn, name) for name in sorted(existing - _SYSTEM_DATABASES)}


def _collect_dml(pack: PackResult) -> list[tuple[str, int, str]]:
    """按文件归集全部语句（含非 DML），全局序号与 pack 预警序号同源。"""
    refs: list[tuple[str, int, str]] = []
    if pack.discovery is None:
        return refs
    index = 0
    for item in pack.discovery.items:
        content = item.path.read_text(encoding="utf-8")
        for statement in split_statements(content):
            index += 1
            refs.append((item.filename, index, statement))
    return refs


def _replay_error_text(stage: str, error: ReplayError) -> str:
    return (
        f"{stage} replay failed at statement #{error.statement_index}: error {error.error_code}: {error.error_message}"
    )


def _verification_payload(compare_report: Any, note: str) -> VerificationSummary:
    """验证门槛结论摘要；产物执行失败时无 compare 结论（findings=None）。"""
    if compare_report is None:
        return VerificationSummary(
            passed=False,
            structure_differences=0,
            data_differences=0,
            data_scope="not_examined",
            note=note,
            findings=None,
        )
    from modou.equivalence.report import findings_payload

    passed = compare_report.exit_code == 0
    return VerificationSummary(
        passed=passed,
        structure_differences=compare_report.structure_differences,
        data_differences=compare_report.data_differences,
        data_scope=compare_report.data_coverage.scope or "full",
        note=note,
        findings=None if passed else findings_payload(compare_report),
    )


def _error_outcome(output_path: Path, errors: list[str]) -> MergeOutcome:
    report = MergeReport(
        generated_at=_utc_now(),
        exit_code=EXIT_ERROR,
        env_errors=list(errors),
        output_path=str(output_path),
        output_written=False,
    )
    return MergeOutcome(report=report, report_json=merge_to_json(report))


def _success_outcome(
    *,
    changeset_dir: Path,
    spec: PreviousSpec,
    pack: PackResult,
    output_path: Path,
    written: bool,
    synthesis: SynthesisResult,
    verification: VerificationSummary,
) -> MergeOutcome:
    statements = len(split_packed(pack.packed_sql))
    report = MergeReport(
        generated_at=_utc_now(),
        exit_code=EXIT_OK if written else EXIT_GATE_FAILED,
        env_errors=[],
        output_path=str(output_path),
        output_written=written,
        changeset=ChangesetSummary(
            dir=changeset_dir.name,
            files=len(pack.discovery.items) if pack.discovery else 0,
            statements=statements,
        ),
        previous=PreviousState(kind=spec.kind, source=spec.display, fingerprint=spec.fingerprint),
        artifact=ArtifactSummary(
            ddl_statements=len(synthesis.ddl_statements),
            dml_statements=len(synthesis.dml_kept),
            databases=list(synthesis.databases),
            tables_created=synthesis.tables_created,
            tables_altered=synthesis.tables_altered,
            tables_dropped=synthesis.tables_dropped,
            objects_changed=synthesis.objects_changed,
        ),
        filtered_dml=[
            {
                "source_file": f.source_file,
                "statement_index": f.statement_index,
                "sql": f.sql,
                "reason": f.reason,
            }
            for f in synthesis.filtered
        ],
        verification=verification,
    )
    return MergeOutcome(report=report, report_json=merge_to_json(report))


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
