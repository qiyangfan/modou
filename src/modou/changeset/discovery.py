"""扫描变更集目录，校验 V 命名和 manifest，并按序整理脚本。"""

import itertools
import re
from dataclasses import dataclass, field
from pathlib import Path

# V<序号>__<描述>.sql：序号至少两位，描述限字母、数字、连字符、下划线
_NAME_PATTERN = re.compile(r"^V(?P<seq>\d{2,})__(?P<desc>[A-Za-z0-9_-]+)\.sql$")
MANIFEST_NAME = "manifest.txt"

# 警告类别码：pack 端按 code 分派文案，不再做文本前缀嗅探
CODE_SUBDIRECTORY_SQL = "subdirectory_sql"
CODE_LEGACY_FILENAME = "legacy_filename"
CODE_TIMESTAMP_NUMBERING = "timestamp_numbering"
CODE_SEQUENCE_GAP = "sequence_gap"

# 时间戳/大序号量级：序号本身稀疏是常态，逐对跳号检查不适用（M-002）
_TIMESTAMP_SCALE_MIN = 100_000_000
# 日期形态序号：yyyyMMdd 或 yyyyMMddHHMMSS（19/20 开头的世纪年份）
_DATE_LIKE_SEQ = re.compile(r"^(?:19|20)\d{6}$|^(?:19|20)\d{12}$")


@dataclass(frozen=True)
class ChangeFile:
    """单个变更脚本：序号决定回放顺序。"""

    path: Path
    filename: str
    seq: int
    description: str


@dataclass(frozen=True)
class DiscoveryWarning:
    """结构化目录警告：code 供程序分派，message 供人读。"""

    code: str
    message: str


@dataclass
class DiscoveryResult:
    """发现结果：items 按 seq 排序（legacy 文件缀于其后按文件名排序）。"""

    items: list[ChangeFile] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[DiscoveryWarning] = field(default_factory=list)


def _parse_manifest(directory: Path, errors: list[str]) -> set[str]:
    """读取 manifest.txt，返回声明的文件名集合；manifest 缺失、不可读或行非法记入 errors。"""
    manifest_path = directory / MANIFEST_NAME
    if not manifest_path.is_file():
        errors.append(f"manifest missing: {directory / MANIFEST_NAME} is required for packing")
        return set()
    try:
        manifest_text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        # 权限或编码错误按输入错误处理。
        errors.append(f"cannot read {manifest_path}: {exc}")
        return set()
    declared: set[str] = set()
    for raw in manifest_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "/" in line or "\\" in line or ".." in line:
            errors.append(f"manifest entry must be a bare filename, got: {line}")
            continue
        declared.add(line)
    return declared


def discover_changeset(directory: Path, *, allow_legacy_names: bool = False) -> DiscoveryResult:
    """扫描并按序整理脚本；校验 manifest、文件名和重复序号，跳号只警告。

    allow_legacy_names 为真时，非 V 命名文件按文件名纳入并警告。
    """
    result = DiscoveryResult()
    if not directory.is_dir():
        result.errors.append(f"changeset directory not found: {directory}")
        return result

    declared = _parse_manifest(directory, result.errors)
    sql_files = _discover_sql_names(directory, result.warnings)
    _check_manifest_coverage(sql_files, declared, result.errors)
    numbered, legacy, seq_by_name = _build_change_files(directory, sql_files, allow_legacy_names, result)
    _check_duplicate_sequences(seq_by_name, result.errors)
    numbered.sort(key=lambda item: item.seq)
    _check_sequence_gaps(numbered, result.warnings)

    result.items = numbered + sorted(legacy, key=lambda item: item.filename)
    return result


def _discover_sql_names(directory: Path, warnings: list[DiscoveryWarning]) -> list[str]:
    """顶层 .sql 文件名清单（子目录里的 .sql 不属于变更集，只给警告）。"""
    sql_files = sorted(p.name for p in directory.glob("*.sql"))
    nested_sql = [str(p.relative_to(directory)) for p in directory.rglob("*.sql") if p.parent != directory]
    if nested_sql:
        nested_list = ", ".join(sorted(nested_sql))
        warnings.append(
            DiscoveryWarning(
                code=CODE_SUBDIRECTORY_SQL,
                message=f"subdirectory contains .sql files that are NOT part of the changeset: {nested_list}",
            )
        )
    return sql_files


def _check_manifest_coverage(sql_files: list[str], declared: set[str], errors: list[str]) -> None:
    errors.extend(f"file not declared in {MANIFEST_NAME}: {name}" for name in sorted(set(sql_files) - declared))
    errors.extend(f"manifest declares missing file: {name}" for name in sorted(declared - set(sql_files)))


def _build_change_files(
    directory: Path, sql_files: list[str], allow_legacy_names: bool, result: DiscoveryResult
) -> tuple[list[ChangeFile], list[ChangeFile], dict[str, int]]:
    numbered: list[ChangeFile] = []
    legacy: list[ChangeFile] = []
    seq_by_name: dict[str, int] = {}
    for name in sql_files:
        match = _NAME_PATTERN.match(name)
        if match is None:
            if allow_legacy_names:
                legacy.append(ChangeFile(directory / name, name, seq=0, description=name))
                result.warnings.append(
                    DiscoveryWarning(
                        code=CODE_LEGACY_FILENAME,
                        message=f"legacy filename admitted by flag (appended after numbered files): {name}",
                    )
                )
            else:
                result.errors.append(
                    f"filename not matching V<seq>__<desc>.sql: {name} "
                    "(rename, or pass --allow-legacy-names to admit legacy directory)"
                )
            continue
        seq = int(match.group("seq"))
        seq_by_name[name] = seq
        numbered.append(ChangeFile(directory / name, name, seq=seq, description=match.group("desc")))
    return numbered, legacy, seq_by_name


def _check_duplicate_sequences(seq_by_name: dict[str, int], errors: list[str]) -> None:
    seq_to_names: dict[int, list[str]] = {}
    for name, seq in seq_by_name.items():
        seq_to_names.setdefault(seq, []).append(name)
    for seq, names in sorted(seq_to_names.items()):
        if len(names) > 1:
            errors.append(f"duplicate sequence number {seq}: {', '.join(sorted(names))}")


def _check_sequence_gaps(numbered: list[ChangeFile], warnings: list[DiscoveryWarning]) -> None:
    """逐对跳号检查只服务连续小序号（真正防漏）；时间戳/日期形态跳号无信号（M-002）。"""
    if not numbered:
        return
    if min(item.seq for item in numbered) >= _TIMESTAMP_SCALE_MIN or all(
        _DATE_LIKE_SEQ.match(str(item.seq)) for item in numbered
    ):
        warnings.append(
            DiscoveryWarning(
                code=CODE_TIMESTAMP_NUMBERING,
                message=(
                    "timestamp-style numbering detected; per-pair sequence gap check skipped "
                    "(sparse sequence numbers are expected in this style)"
                ),
            )
        )
        return
    name_by_seq = {item.seq: item.filename for item in numbered}
    for prev, curr in itertools.pairwise(item.seq for item in numbered):
        if curr - prev > 1:
            warnings.append(
                DiscoveryWarning(
                    code=CODE_SEQUENCE_GAP,
                    message=(
                        f"sequence gap: {prev} -> {curr} (missing {prev + 1}): "
                        f"{name_by_seq[prev]} -> {name_by_seq[curr]}"
                    ),
                )
            )
