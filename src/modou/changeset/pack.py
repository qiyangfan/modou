"""按序合并变更集，并附带破坏性预警与大表锁风险标注。

预警不构成验收结论；解析失败只产生 unparseable 提示（报告契约值），不阻塞打包。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlglot import exp

from modou import __version__
from modou.changeset.discovery import (
    CODE_LEGACY_FILENAME,
    CODE_SEQUENCE_GAP,
    CODE_SUBDIRECTORY_SQL,
    CODE_TIMESTAMP_NUMBERING,
    ChangeFile,
    DiscoveryResult,
    discover_changeset,
)
from modou.liannu import LIANNU_UNAVAILABLE, run_analysis
from modou.liannu_advisory import WARNING_LEVEL_MAP
from modou.replay.parsing import parse_mysql
from modou.replay.splitter import final_delimiter, split_statements, unwrap_version_conditional

SUPPORTED_TARGET_MAJORS = ("5.7", "8.0")

# 产物会话字符集前导（M-005）：保证非 ASCII 注释/字面量不依赖执行端客户端默认字符集；
# 不计入变更集语句序号（见 split_packed）。
PREAMBLE_STATEMENT = "SET NAMES utf8mb4"

# 外部规范审核级别三档 → 打包预警三档：映射单源在 liannu_advisory.WARNING_LEVEL_MAP。
# 切分器已消费 DELIMITER 行；过程体语句按头部识别跳过（引擎不审核存储过程块）
_ROUTINE_STATEMENT_PREFIXES = ("CREATE PROCEDURE", "CREATE TRIGGER", "CREATE FUNCTION", "CREATE EVENT")


class LiannuPackError(Exception):
    """外部规范审核无法完成（程序缺失/超时/输出不可解析），CLI 映射退出码 2。"""


class ChangesetValidationError(Exception):
    """变更集校验失败：errors 非空，拒绝打包（CLI 映射退出码 1）。"""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("changeset validation failed")
        self.errors = errors


# 预警种类与级别词汇（报告 JSON 契约值，勿改拼写）；单一事实源在本模块。
WARNING_KIND_DESTRUCTIVE = "destructive"
WARNING_KIND_LOCK_RISK = "lock_risk"
WARNING_KIND_UNPARSEABLE = "unparseable"
WARNING_KIND_NOTICE = "notice"
WARNING_KIND_ADVISORY = "advisory"

WARNING_LEVEL_HIGH = "high"
WARNING_LEVEL_MEDIUM = "medium"
WARNING_LEVEL_INFO = "info"


@dataclass
class StatementWarning:
    source_file: str
    statement_index: int  # 打包产物内全局序号（1 起，与回放序号一致）
    kind: str  # 取值见上方 WARNING_KIND_* 常量
    level: str  # 取值见上方 WARNING_LEVEL_* 常量
    message: str  # 人读文本（中文）


@dataclass(frozen=True)
class PackedStatement:
    source_file: str
    statement_index: int
    sql: str


@dataclass
class PackResult:
    packed_sql: str
    warnings: list[StatementWarning] = field(default_factory=list)
    discovery: DiscoveryResult | None = None
    contains_dml: bool = False  # 变更集含数据语句（verify 数据面证据成立的判定输入，M-004）
    # 外部规范审核披露（opt-in：配置检查程序时才有值）
    external_check: dict[str, Any] | None = None
    source_statements: tuple[PackedStatement, ...] = ()


def pack_changeset(
    directory: Path,
    *,
    allow_legacy_names: bool = False,
    target_major: str = "8.0",
    liannu_bin: str | None = None,
) -> PackResult:
    """发现、校验并按序合并变更集，逐语句产出预警；校验失败抛 ChangesetValidationError。

    liannu_bin 配置时逐文件追加外部规范审核（opt-in）：审核命中以 advisory 预警并入，
    不改变打包成败与退出码；检查程序不可用抛 LiannuPackError（CLI 映射退出码 2）。
    """
    if target_major not in SUPPORTED_TARGET_MAJORS:
        raise ValueError(f"unsupported target major: {target_major} (supported: {SUPPORTED_TARGET_MAJORS})")
    discovery = discover_changeset(directory, allow_legacy_names=allow_legacy_names)
    if discovery.errors:
        raise ChangesetValidationError(discovery.errors)

    merged_result = _merge_files_with_warnings(discovery, target_major=target_major, liannu_bin=liannu_bin)
    # 跳号/legacy 等非阻塞提示并入预警输出
    merged_result.warnings.extend(_discovery_warnings(discovery))
    if liannu_bin is not None:
        # 引擎披露以既有 notice 类别并入（加法可见，报告数组结构不变）
        merged_result.warnings.append(_external_disclosure_notice(merged_result.external_stats))
    packed_sql = (
        _provenance_header(directory, discovery, merged_result.warnings, merged_result.global_index)
        + f"{PREAMBLE_STATEMENT};\n"
        + "".join(merged_result.chunks)
    )
    return PackResult(
        packed_sql=packed_sql,
        warnings=merged_result.warnings,
        discovery=discovery,
        contains_dml=merged_result.contains_dml,
        source_statements=merged_result.source_statements,
        external_check=dict(merged_result.external_stats) if liannu_bin is not None else None,
    )


@dataclass
class _MergeOutcome:
    """逐文件累加的打包中间产物（pack_changeset 内部聚合，避免长元组按位解包）。"""

    chunks: list[str]
    warnings: list[StatementWarning]
    global_index: int
    contains_dml: bool
    external_stats: dict[str, Any]
    source_statements: tuple[PackedStatement, ...]


def _merge_files_with_warnings(
    discovery: DiscoveryResult, *, target_major: str, liannu_bin: str | None
) -> _MergeOutcome:
    """逐文件累加打包产物并产出预警；任一文件边界粘连即抛 ChangesetValidationError。

    同一文件内容只切分一次，预警、来源语句与边界校验共用同一份语句序列。
    """
    chunks: list[str] = []
    warnings: list[StatementWarning] = []
    global_index = 0
    merged = ""  # 逐文件累加产物，用于校验合并后语句边界不漂移
    expected_total = 0
    contains_dml = False
    source_statements: list[PackedStatement] = []
    external_stats = {"engine_version": None, "statements_checked": 0, "advisory_hits": 0, "skipped_statements": 0}
    # 粘连归因到最近一个有语句的文件，空文件不是根因。
    last_nonempty_item: ChangeFile | None = None
    for item in discovery.items:
        try:
            content = item.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            # 文件不可读或非 UTF-8 时按校验错误报告。
            raise ChangesetValidationError([f"cannot read {item.filename}: {exc}"]) from exc
        chunks.append(f"-- ===== {item.filename} =====\n{content.rstrip()}\n")
        file_statements = split_statements(content)
        file_warnings, file_dml = _analyze_file(
            item, file_statements, start_index=global_index + 1, target_major=target_major
        )
        warnings.extend(file_warnings)
        contains_dml = contains_dml or file_dml
        if liannu_bin is not None:
            _external_file_advisory(
                item,
                file_statements,
                start_index=global_index + 1,
                stats=external_stats,
                liannu_bin=liannu_bin,
                warnings=warnings,
            )
        source_statements.extend(
            PackedStatement(item.filename, global_index + offset, statement)
            for offset, statement in enumerate(file_statements, start=1)
        )
        file_count = len(file_statements)
        global_index += file_count
        expected_total += file_count
        merged = "".join(chunks)
        # 语句数变化说明文件边界粘连，预警序号会与回放序号错位；
        # 通常因前一文件缺分隔符或 DELIMITER 未复位。
        if len(split_statements(merged)) != expected_total:
            culprit = last_nonempty_item.filename if last_nonempty_item is not None else item.filename
            raise ChangesetValidationError(
                [
                    f"merged statement boundaries would shift when appending {item.filename}; file {culprit} "
                    "likely does not end with a statement delimiter (or leaves a DELIMITER block unbalanced) - "
                    "append ';' / 'DELIMITER ;' to its last statement"
                ]
            )
        # 后续文件可能抵消总数变化，因此仍逐文件检查 DELIMITER 是否复位。
        if final_delimiter(content) != ";":
            raise ChangesetValidationError(
                [
                    f"file {item.filename} leaves a non-default DELIMITER in effect at EOF "
                    "(DELIMITER block left unbalanced) - append 'DELIMITER ;' after its last statement"
                ]
            )
        if file_count > 0:
            last_nonempty_item = item
    return _MergeOutcome(
        chunks=chunks,
        warnings=warnings,
        global_index=global_index,
        contains_dml=contains_dml,
        external_stats=external_stats,
        source_statements=tuple(source_statements),
    )


def _external_disclosure_notice(stats: dict[str, Any]) -> StatementWarning:
    """外部审核引擎披露 notice：加法可见，报告数组结构不变。"""
    return StatementWarning(
        source_file="-",
        statement_index=0,
        kind=WARNING_KIND_NOTICE,
        level=WARNING_LEVEL_INFO,
        message=(
            f"外部规范审核：engine {stats['engine_version']}，"
            f"送审 {stats['statements_checked']} 条，"
            f"命中 {stats['advisory_hits']} 条，"
            f"跳过 {stats['skipped_statements']} 条（存储过程块/不可解析语句）"
        ),
    )


def _external_file_advisory(
    item: ChangeFile,
    statements: list[str],
    *,
    start_index: int,
    stats: dict[str, Any],
    liannu_bin: str,
    warnings: list[StatementWarning],
) -> None:
    """单文件外部规范审核：仅送可解析的普通语句（存储过程块/不可解析语句剥离）。

    命中以 advisory 预警并入；审核不改变打包成败。程序不可用抛 LiannuPackError。
    """
    eligible: list[str] = []
    eligible_offsets: list[int] = []
    eligible_gates: list[int | None] = []
    for offset, statement in enumerate(statements):
        upper = statement.strip().upper()
        if upper.startswith(_ROUTINE_STATEMENT_PREFIXES):
            stats["skipped_statements"] += 1
            continue
        node = parse_mysql(statement, strict=False)
        if node is None:
            stats["skipped_statements"] += 1
            continue
        unwrapped, version_gate = unwrap_version_conditional(statement)
        eligible.append(unwrapped.rstrip().rstrip(";"))
        eligible_offsets.append(offset)
        eligible_gates.append(version_gate)
    if not eligible:
        return
    try:
        envelope = run_analysis(liannu_bin, ";\n".join(eligible))
    except LIANNU_UNAVAILABLE as exc:
        raise LiannuPackError(f"external advisory failed: {exc}") from exc
    stats["engine_version"] = envelope["report"].get("engine_version")
    stats["statements_checked"] += len(eligible)
    for advisory in envelope["advisory"].get("advisories", []):
        statement_index = advisory.get("statement")
        idx = (
            statement_index if isinstance(statement_index, int) and 0 <= statement_index < len(eligible_offsets) else 0
        )
        offset = eligible_offsets[idx]
        stats["advisory_hits"] += 1
        # 与 _statement_warnings 的版本条件注释保持同一措辞（同步锚点）
        version_note = (
            f"（该语句带版本条件 /*!{gate}，仅 MySQL ≥ {_gate_label(gate)} 执行）"
            if (gate := eligible_gates[idx]) is not None
            else ""
        )
        warnings.append(
            StatementWarning(
                source_file=item.filename,
                statement_index=start_index + offset,
                kind=WARNING_KIND_ADVISORY,
                level=WARNING_LEVEL_MAP.get(str(advisory.get("level", "hint")), "info"),
                message=f"外部规范 {advisory.get('rule', 'UNKNOWN')}：{advisory.get('message', '')}{version_note}",
            )
        )


def _provenance_header(
    directory: Path,
    discovery: DiscoveryResult,
    warnings: list[StatementWarning],
    statement_count: int,
) -> str:
    """生成产物出处头；变更集目录是事实源，合并文件只是派生物。"""
    counts = Counter(w.kind for w in warnings)
    advisory = counts[WARNING_KIND_ADVISORY]
    generated_at = datetime.now(UTC).isoformat(timespec="seconds")
    # 摘要分组按预警词汇表固定三档：破坏性 / 锁风险 / 待人工复核；外部规范命中按需追加。
    summary = (
        f"破坏性语句 {counts[WARNING_KIND_DESTRUCTIVE]} 条；"
        f"锁风险标注 {counts[WARNING_KIND_LOCK_RISK]} 条；"
        f"待人工复核 {counts[WARNING_KIND_UNPARSEABLE]} 条"
    )
    if advisory:
        # 外部规范审核为 opt-in：仅配置检查程序且产生命中时追加，未配置产物逐字节不变
        summary += f"；外部规范命中 {advisory} 条"
    lines = [
        "-- " + "=" * 77,
        "-- 墨斗（modou）合并变更脚本：机械生成，请勿手改；变更集目录是唯一事实源，本文件是派生物。",
        "--",
        f"-- 来源变更集：{directory.name}（{len(discovery.items)} 个文件，{statement_count} 条语句）",
        f"-- 摘要：{summary}",
        f"-- 生成：modou {__version__}，{generated_at}",
        f"-- 前导：{PREAMBLE_STATEMENT}（会话字符集声明，不计入语句序号）。",
        "-- 口径：按序号顺序合并，语句边界已在打包时校验；预警不阻塞执行，明细见打包输出或 --report-json。",
        "-- " + "=" * 77,
        "",
    ]
    return "\n".join(lines) + "\n"


def split_packed(packed_sql: str) -> list[str]:
    """对打包产物做语句切分；首部字符集前导不计入变更集语句序号。

    回放、预警与产物切分共用的单一实现：预警序号、回放序号与变更集语句序号由此保持对齐（M-005）。
    """
    statements = split_statements(packed_sql)
    if statements and statements[0].rstrip().upper().endswith(PREAMBLE_STATEMENT.upper()):
        return statements[1:]
    return statements


def _analyze_file(
    item: ChangeFile, statements: list[str], *, start_index: int, target_major: str
) -> tuple[list[StatementWarning], bool]:
    """逐语句预警；同时返回本文件是否含数据语句（M-004 数据面证据判定输入）。"""
    warnings: list[StatementWarning] = []
    contains_dml = False
    for offset, statement in enumerate(statements):
        index = start_index + offset
        statement_warnings, is_dml = _analyze_statement(item.filename, index, statement, target_major)
        warnings.extend(statement_warnings)
        contains_dml = contains_dml or is_dml
    return warnings, contains_dml


def _parse_text(statement: str) -> str:
    """送 DDL 预警判定的可解析文本：版本条件包装语句解包，其余原样（M-008 惯用法）。"""
    unwrapped, version_gate = unwrap_version_conditional(statement)
    return unwrapped if version_gate is not None else statement


def _analyze_statement(
    source_file: str, index: int, statement: str, target_major: str
) -> tuple[list[StatementWarning], bool]:
    """单语句预警与 DML 识别；版本条件包装语句解包后照常分析（M-008）。"""
    _, version_gate = unwrap_version_conditional(statement)
    node = parse_mysql(statement, strict=False)
    if node is None:
        return [
            StatementWarning(
                source_file=source_file,
                statement_index=index,
                kind=WARNING_KIND_UNPARSEABLE,
                level=WARNING_LEVEL_INFO,
                message="语句无法解析，请人工复核其影响（预警不因解析失败阻塞打包）。",
            )
        ], False

    if isinstance(node, (exp.Update, exp.Delete, exp.Insert, exp.Merge, exp.Replace)):
        warnings = _dml_statement_warnings(source_file, index, node)
        is_dml = True
    elif isinstance(node, exp.Command) and _starts_with_call(statement):
        # CALL may run a procedure that changes data; its body is not available to the packer.
        warnings = []
        is_dml = True
    else:
        warnings = _ddl_statement_warnings(source_file, index, node, _parse_text(statement), target_major)
        is_dml = False
    if version_gate is not None:
        # 版本条件注释文案只在两处出现（此处与 _provenance 上方 advisory 路径），措辞必须一致
        note = f"（该语句带版本条件 /*!{version_gate}，仅 MySQL ≥ {_gate_label(version_gate)} 执行）"
        warnings = [replace(w, message=w.message + note) for w in warnings]
    return warnings, is_dml


def _starts_with_call(statement: str) -> bool:
    """Skip leading SQL comments and identify a procedure call conservatively."""
    text = _parse_text(statement).lstrip()
    while text:
        if text.startswith("/*"):
            end = text.find("*/", 2)
            if end < 0:
                return False
            text = text[end + 2 :].lstrip()
            continue
        if text.startswith("#") or (text.startswith("--") and (len(text) == 2 or text[2].isspace())):
            _, separator, text = text.partition("\n")
            if not separator:
                return False
            text = text.lstrip()
            continue
        word = text.split(maxsplit=1)[0].rstrip(";(").upper()
        return word == "CALL"
    return False


def _gate_label(gate: int) -> str:
    """版本门槛数字转人读版本号：50700 → 5.7.0，80016 → 8.0.16（5/6 位两种形态）。"""
    text = str(gate)
    if len(text) == 5:
        major, minor, patch = text[0], text[1:3], text[3:5]
    else:
        major, minor, patch = text[:2], text[2:4], text[4:6]
    return f"{int(major)}.{int(minor)}.{int(patch)}"


def _dml_statement_warnings(source_file: str, index: int, node: exp.Expr) -> list[StatementWarning]:
    if isinstance(node, (exp.Update, exp.Delete)) and node.args.get("where") is None:
        verb = "UPDATE" if isinstance(node, exp.Update) else "DELETE"
        return [
            StatementWarning(
                source_file=source_file,
                statement_index=index,
                kind=WARNING_KIND_DESTRUCTIVE,
                level=WARNING_LEVEL_HIGH,
                message=f"破坏性语句：{verb} 未带 WHERE 条件，将作用于全表，请确认是否为有意全表操作。",
            )
        ]
    return []


def _drop_warning(
    source_file: str, index: int, node: exp.Expr, statement: str, target_major: str
) -> list[StatementWarning]:
    kind = (node.args.get("kind") or "OBJECT").upper()
    return [
        StatementWarning(
            source_file=source_file,
            statement_index=index,
            kind=WARNING_KIND_DESTRUCTIVE,
            level=WARNING_LEVEL_HIGH,
            message=f"破坏性语句：DROP {kind}，删除后不可恢复，请确认备份与回滚预案。",
        )
    ]


def _truncate_warning(
    source_file: str, index: int, node: exp.Expr, statement: str, target_major: str
) -> list[StatementWarning]:
    return [
        StatementWarning(
            source_file=source_file,
            statement_index=index,
            kind=WARNING_KIND_DESTRUCTIVE,
            level=WARNING_LEVEL_HIGH,
            message="破坏性语句：TRUNCATE 清空全表数据且不可回滚，请确认备份与回滚预案。",
        )
    ]


def _alter_algorithm_warning(
    source_file: str, index: int, node: exp.Expr, statement: str, target_major: str
) -> list[StatementWarning]:
    return [
        StatementWarning(
            source_file=source_file,
            statement_index=index,
            kind=WARNING_KIND_LOCK_RISK,
            level=WARNING_LEVEL_MEDIUM,
            message="ALTER 无法解析出执行算法，按 MySQL 默认行为可能为 COPY 全表重建，请人工确认。",
        )
    ]


def _alter_entry(
    source_file: str, index: int, node: exp.Expr, statement: str, target_major: str
) -> list[StatementWarning]:
    """规则表适配位：入口签名统一为 Expr，窄化后交给 _analyze_alter。"""
    return _analyze_alter(source_file, index, node, target_major) if isinstance(node, exp.Alter) else []


# DDL 预警规则表：一条规则 =（AST 节点类型, 命中判定, 预警构造）；与 lint 包的表驱动同构（B4 单源风格）。
# 顺序即判定顺序：ALTER 结构化解析优先，Command 文本兜底殿后。
_DDL_WARNING_RULES: list[
    tuple[
        type[exp.Expr],
        Callable[[exp.Expr, str], bool],
        Callable[[str, int, exp.Expr, str, str], list[StatementWarning]],
    ]
] = [
    (exp.Drop, lambda _node, _statement: True, _drop_warning),
    (exp.TruncateTable, lambda _node, _statement: True, _truncate_warning),
    (exp.Alter, lambda _node, _statement: True, _alter_entry),
    (exp.Command, lambda _node, statement: statement.upper().lstrip().startswith("ALTER"), _alter_algorithm_warning),
]


def _ddl_statement_warnings(
    source_file: str, index: int, node: exp.Expr, statement: str, target_major: str
) -> list[StatementWarning]:
    for node_type, matches, build in _DDL_WARNING_RULES:
        if isinstance(node, node_type) and matches(node, statement):
            return build(source_file, index, node, statement, target_major)
    return []


def _analyze_alter(source_file: str, index: int, node: exp.Alter, target_major: str) -> list[StatementWarning]:
    """按操作类型标注锁风险；算法随目标大版本变化，5.7 无 INSTANT。"""
    warnings: list[StatementWarning] = []
    actions = node.args.get("actions") or []
    table_name = node.this.sql(dialect="mysql") if node.this is not None else "?"
    for action in actions:
        note = _alter_note(action, target_major)
        if note is None:
            continue
        warnings.append(
            StatementWarning(
                source_file=source_file,
                statement_index=index,
                kind=WARNING_KIND_LOCK_RISK,
                level=WARNING_LEVEL_MEDIUM,
                message=f"ALTER {table_name}：{note}",
            )
        )
    # 引擎/字符集整体转换在 options 中，不在 actions
    if node.args.get("options"):
        warnings.append(
            StatementWarning(
                source_file=source_file,
                statement_index=index,
                kind=WARNING_KIND_LOCK_RISK,
                level=WARNING_LEVEL_HIGH,
                message=(
                    f"ALTER {table_name}：表级选项变更（ENGINE/字符集等）触发 COPY 全表重建并阻塞写入，"
                    "大表务必用 pt-osc/gh-ost 或低峰窗口执行。"
                ),
            )
        )
    return warnings


def _alter_note(action: exp.Expression, target_major: str) -> str | None:
    if isinstance(action, exp.ColumnDef):
        if target_major == "5.7":
            return "ADD COLUMN 走 INPLACE（5.7 无 INSTANT），不阻塞写但需评估表规模。"
        return (
            "ADD COLUMN 可走 INSTANT（8.0.12+），通常秒级完成；"
            "若失败会以报错快速终止，可显式指定 ALGORITHM=INSTANT 验证。"
        )
    if isinstance(action, exp.Drop):
        if target_major == "5.7":
            return "DROP COLUMN 走 INPLACE 并重建表，大表耗时与磁盘占用翻倍，建议 pt-osc/gh-ost。"
        return (
            "DROP COLUMN 在 8.0.29+ 可 INSTANT，否则 INPLACE 重建；不确定小版本时按重建评估，大表建议 pt-osc/gh-ost。"
        )
    if isinstance(action, exp.AddConstraint):
        return "ADD INDEX/约束走 INPLACE：不阻塞写但需构建索引树，大表注意耗时与临时磁盘。"
    if isinstance(action, (exp.ModifyColumn, exp.AlterColumn, exp.RenameColumn)):
        return (
            "列定义变更多为 COPY/INPLACE 重建，写阻塞风险最高；仅加长 varchar 等元数据场景可在线，"
            "大表建议 pt-osc/gh-ost 或低峰窗口。"
        )
    return None


def _discovery_warnings(discovery: DiscoveryResult) -> list[StatementWarning]:
    warnings: list[StatementWarning] = []
    for warning in discovery.warnings:
        # 按 code 分派类别与级别；目录级警告统一 notice/info（M-002：不再做文本前缀嗅探）
        kind = WARNING_KIND_NOTICE
        level = WARNING_LEVEL_INFO
        text = _DISCOVERY_LABELS[warning.code](warning.message)
        warnings.append(
            StatementWarning(
                source_file="-",
                statement_index=0,
                kind=kind,
                level=level,
                message=text,
            )
        )
    return warnings


def _label_sequence_gap(message: str) -> str:
    return f"变更集序号跳号：{message}"


def _label_generic(message: str) -> str:
    return f"变更集目录提示：{message}"


_DISCOVERY_LABELS: dict[str, Callable[[str], str]] = {
    CODE_SEQUENCE_GAP: _label_sequence_gap,
    CODE_SUBDIRECTORY_SQL: _label_generic,
    CODE_LEGACY_FILENAME: _label_generic,
    CODE_TIMESTAMP_NUMBERING: _label_generic,
}
