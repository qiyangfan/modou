"""校验并加载报告，通过本机 HTTP 端点提供报告数据和前端静态资源。"""

from __future__ import annotations

import json
import threading
import urllib.parse
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# 支持的报告类型与格式版本。
SUPPORTED_REPORTS: dict[str, int] = {
    "verify": 1,
    "optimize": 1,
    "lint": 1,
    "patrol_drift": 1,
    "patrol_unused_indexes": 1,
    "patrol_slowlog": 1,
    "patrol_summary": 1,
    "compare": 1,
    "merge": 1,
}

_REQUIRED_REPORT_FIELDS: dict[str, dict[str, type[Any] | tuple[type[Any], ...]]] = {
    "verify": {"exit_code": int, "summary": dict, "databases": dict},
    "optimize": {
        "exit_code": int,
        "env_errors": list,
        "input_errors": list,
        "advisor": dict,
        "evidence_env": dict,
        "databases": dict,
    },
    "lint": {"exit_code": int, "summary": dict, "hits": list},
    "patrol_drift": {"exit_code": int, "summary": dict, "databases": dict},
    "patrol_unused_indexes": {
        "exit_code": int,
        "uptime_seconds": (int, type(None)),
        "observe_days": int,
        "usages": list,
        "redundancies": list,
    },
    "patrol_slowlog": {
        "exit_code": int,
        "source_file": str,
        "entries_parsed": int,
        "skipped_lines": int,
        "top": list,
    },
    "patrol_summary": {"exit_code": int, "inputs": dict, "signals": dict},
    "compare": {
        "exit_code": int,
        "env_errors": list,
        "left": dict,
        "right": dict,
        "data_coverage": dict,
        "summary": dict,
        "databases": dict,
        "data": dict,
    },
    "merge": {
        "exit_code": int,
        "env_errors": list,
        "output": dict,
        "changeset": dict,
        "previous": dict,
        "artifact": dict,
        "filtered_dml": list,
        "verification": dict,
    },
}

_LEGACY_VERIFY_SUMMARY_FIELDS = {"missing_execution", "wrong_execution", "historical_drift"}

# 只允许绑定回环地址。
_LOOPBACK_BINDS = {"127.0.0.1", "localhost"}


class ReportLoadError(Exception):
    """报告不可读/类型或版本不受支持（输入错误，退出码 2）。"""

    def __init__(self, reason: str) -> None:
        supported = ", ".join(f"{kind} v{version}" for kind, version in sorted(SUPPORTED_REPORTS.items()))
        super().__init__(f"{reason} (supported reports: {supported})")


class UiBindError(Exception):
    """非回环绑定被拒绝；报告含 schema 元数据，只能在本机访问。"""


@dataclass
class LoadedReport:
    id: str
    kind: str
    version: int
    source: str
    data: dict[str, Any]


def load_report(path: Path) -> LoadedReport:
    """加载并校验报告；兼容未携带 report_kind 的冻结版 verify v1。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReportLoadError(f"cannot read report {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ReportLoadError(f"report {path} is not a JSON object")
    kind = raw.get("report_kind")
    if "report_kind" not in raw and _is_legacy_verify_report(raw):
        kind = "verify"
    if not isinstance(kind, str) or kind not in SUPPORTED_REPORTS:
        raise ReportLoadError(f"unknown report kind {kind!r} in {path}")
    version = raw.get("report_version")
    # bool 是 int 子类，1.0 == 1；版本必须是真整数
    if isinstance(version, bool) or not isinstance(version, int) or version != SUPPORTED_REPORTS[kind]:
        raise ReportLoadError(
            f"unsupported {kind} report version {version!r} in {path} (expected v{SUPPORTED_REPORTS[kind]})"
        )
    _validate_report_fields(raw, kind, int(version), path)
    return LoadedReport(id=str(path.resolve()), kind=kind, version=int(version), source=path.name, data=raw)


def _validate_report_fields(raw: dict[str, Any], kind: str, version: int, path: Path) -> None:
    required_fields = _REQUIRED_REPORT_FIELDS[kind]
    missing = required_fields.keys() - raw.keys()
    if missing:
        fields = ", ".join(sorted(missing))
        raise ReportLoadError(f"report {path} is missing required fields for {kind} v{version}: {fields}")
    for field, expected_type in required_fields.items():
        value = raw[field]
        if expected_type is int:
            valid = type(value) is int
        elif expected_type == (int, type(None)):
            valid = value is None or type(value) is int
        else:
            valid = isinstance(value, expected_type)
        if not valid:
            name = (
                " or ".join(item.__name__ for item in expected_type)
                if isinstance(expected_type, tuple)
                else expected_type.__name__
            )
            raise ReportLoadError(f"report {path} field {field!r} must be {name}")
    _validate_rendered_collections(raw, kind, path)


def _validate_list_value(value: Any, field: str, path: Path, item_type: type[Any] | None = None) -> list[Any]:
    if not isinstance(value, list):
        raise ReportLoadError(f"report {path} field {field!r} must be a list")
    if item_type is not None:
        for index, item in enumerate(value):
            if not isinstance(item, item_type):
                # 错误路径与嵌套字段同一约定：字段名内携带元素索引，便于定位损坏条目
                indexed = f"{field}[{index}]"
                raise ReportLoadError(f"report {path} field {indexed!r} must contain only {item_type.__name__} values")
    return value


@dataclass(frozen=True)
class _NestedSpec:
    """对象列表内嵌套集合的形状规格：string_lists 键必须是字符串列表，nested_objects 键必须是对象列表。"""

    string_lists: tuple[str, ...] = ()
    nested_objects: tuple[str, ...] = ()


_EMPTY_SPEC = _NestedSpec()
# 结论对象规格：结构面（verify/patrol_drift/compare 同构）与数据面（compare/merge data）
_CONCLUSION_SPEC = _NestedSpec(string_lists=("dimensions",), nested_objects=("details",))
_DATA_FINDING_SPEC = _NestedSpec(nested_objects=("details",))
# optimize 语句对象：发现与建议均为对象列表
_STATEMENT_SPEC = _NestedSpec(nested_objects=("findings", "suggestions"))


def _validate_object_list_value(value: Any, field: str, path: Path, spec: _NestedSpec = _EMPTY_SPEC) -> None:
    for index, item in enumerate(_validate_list_value(value, field, path, dict)):
        item_field = f"{field}[{index}]"
        for nested in spec.string_lists:
            if nested in item:
                _validate_list_value(item[nested], f"{item_field}.{nested}", path, str)
        for nested in spec.nested_objects:
            if nested in item:
                _validate_object_list_value(item[nested], f"{item_field}.{nested}", path)


def _validate_optional_object_list(
    container: dict[str, Any], key: str, field: str, path: Path, spec: _NestedSpec = _EMPTY_SPEC
) -> None:
    if key in container:
        _validate_object_list_value(container[key], field, path, spec)


def _validate_grouped_objects(
    container: dict[str, Any], key: str, field: str, path: Path, spec: _NestedSpec = _EMPTY_SPEC
) -> None:
    groups = container.get(key)
    if groups is None:
        return
    if not isinstance(groups, dict):
        raise ReportLoadError(f"report {path} field {field!r} must be an object")
    for group, items in groups.items():
        _validate_object_list_value(items, f"{field}.{group}", path, spec)


def _validate_grouped_databases(raw: dict[str, Any], path: Path) -> None:
    """结构面结论分组（verify/patrol_drift/compare 同构）：dimensions 字符串列表 + details 对象列表。"""
    _validate_grouped_objects(raw, "databases", "databases", path, _CONCLUSION_SPEC)


def _validate_verify_collections(raw: dict[str, Any], path: Path) -> None:
    _validate_optional_object_list(raw, "pack_warnings", "pack_warnings", path)
    _validate_grouped_databases(raw, path)


def _validate_compare_collections(raw: dict[str, Any], path: Path) -> None:
    _validate_grouped_databases(raw, path)
    _validate_grouped_objects(raw, "data", "data", path, _DATA_FINDING_SPEC)


def _validate_lint_collections(raw: dict[str, Any], path: Path) -> None:
    _validate_object_list_value(raw["hits"], "hits", path)


def _validate_unused_collections(raw: dict[str, Any], path: Path) -> None:
    _validate_object_list_value(raw["usages"], "usages", path)
    _validate_object_list_value(raw["redundancies"], "redundancies", path)


def _validate_slowlog_collections(raw: dict[str, Any], path: Path) -> None:
    _validate_object_list_value(raw["top"], "top", path)


def _validate_patrol_summary_collections(raw: dict[str, Any], path: Path) -> None:
    for signal, collection in (("drift", "objects"), ("unused", "items"), ("slowlog", "top")):
        section = raw["signals"].get(signal)
        if section is not None:
            if not isinstance(section, dict):
                raise ReportLoadError(f"report {path} field 'signals.{signal}' must be an object")
            _validate_optional_object_list(section, collection, f"signals.{signal}.{collection}", path)


def _validate_optimize_collections(raw: dict[str, Any], path: Path) -> None:
    _validate_optional_object_list(raw["evidence_env"], "tables", "evidence_env.tables", path)
    for database, group in raw["databases"].items():
        _validate_optimize_group(database, group, path)


def _validate_merge_collections(raw: dict[str, Any], path: Path) -> None:
    _validate_object_list_value(raw["filtered_dml"], "filtered_dml", path)
    _validate_merge_findings(raw, path)


# 每种报告的集合校验规则单点注册（表驱动）；无集合规则的类型不注册即跳过。
_COLLECTION_VALIDATORS: dict[str, Callable[[dict[str, Any], Path], None]] = {
    "verify": _validate_verify_collections,
    "patrol_drift": _validate_grouped_databases,
    "compare": _validate_compare_collections,
    "lint": _validate_lint_collections,
    "patrol_unused_indexes": _validate_unused_collections,
    "patrol_slowlog": _validate_slowlog_collections,
    "patrol_summary": _validate_patrol_summary_collections,
    "optimize": _validate_optimize_collections,
    "merge": _validate_merge_collections,
}


def _validate_rendered_collections(raw: dict[str, Any], kind: str, path: Path) -> None:
    """按报告类型校验集合字段元素形状；一种报告的规则在注册表单点维护。"""
    validator = _COLLECTION_VALIDATORS.get(kind)
    if validator is not None:
        validator(raw, path)


def _validate_optimize_group(database: str, group: Any, path: Path) -> None:
    """optimize 单库分组：statements 逐语句校验发现/建议/基线/实证行集合。"""
    field = f"databases.{database}"
    if not isinstance(group, dict):
        raise ReportLoadError(f"report {path} field {field!r} must be an object")
    statements = group.get("statements", [])
    _validate_object_list_value(statements, f"{field}.statements", path, _STATEMENT_SPEC)
    for index, statement in enumerate(statements):
        baseline = statement.get("baseline")
        if isinstance(baseline, dict):
            _validate_optional_object_list(baseline, "tables", f"{field}.statements[{index}].baseline.tables", path)
        for suggestion_index, suggestion in enumerate(statement.get("suggestions", [])):
            for key in ("rows_before", "rows_after", "side_effects"):
                _validate_optional_object_list(
                    suggestion,
                    key,
                    f"{field}.statements[{index}].suggestions[{suggestion_index}].{key}",
                    path,
                )


def _validate_merge_findings(raw: dict[str, Any], path: Path) -> None:
    """merge 验证门槛 findings：无 compare 结论（findings 缺席/null）时跳过。"""
    findings = raw["verification"].get("findings")
    if findings is None:
        return
    if not isinstance(findings, dict):
        raise ReportLoadError(f"report {path} field 'verification.findings' must be an object")
    _validate_grouped_objects(findings, "databases", "verification.findings.databases", path, _CONCLUSION_SPEC)
    _validate_grouped_objects(findings, "data", "verification.findings.data", path, _DATA_FINDING_SPEC)


def _is_legacy_verify_report(raw: dict[str, Any]) -> bool:
    summary = raw.get("summary")
    return (
        raw.get("report_version") == 1
        and isinstance(summary, dict)
        and _LEGACY_VERIFY_SUMMARY_FIELDS.issubset(summary)
        and isinstance(raw.get("databases"), dict)
    )


def dist_dir() -> Path:
    """前端构建产物目录：包内 dist（安装态）或仓库 ui/dist（开发态）。"""
    packaged = Path(__file__).resolve().parent / "dist"
    if packaged.is_dir():
        return packaged
    repo = Path(__file__).resolve().parents[3] / "ui" / "dist"
    if repo.is_dir():
        return repo
    raise ReportLoadError("report UI assets not found (built ui/dist missing); rebuild with: cd ui && npm run build")


class _ReportServer(ThreadingHTTPServer):
    """持有报告与静态资源目录，供请求处理器读取。"""

    daemon_threads = True  # 请求线程不阻塞进程退出。
    reports: list[LoadedReport]
    assets_dir: Path


class _ReportHandler(BaseHTTPRequestHandler):
    server: _ReportServer

    def do_GET(self) -> None:
        if not self._host_is_loopback():
            # 阻止 DNS rebinding 读取本机报告。
            self.send_error(403)
            return
        if self.path == "/api/reports":
            self._json(
                {
                    "reports": [
                        {"id": report.id, "kind": report.kind, "version": report.version, "source": report.source}
                        for report in self.server.reports
                    ]
                }
            )
            return
        if self.path.startswith("/api/reports/"):
            self._serve_report(urllib.parse.unquote(self.path.removeprefix("/api/reports/")))
            return
        self._serve_static(self.path)

    def _serve_report(self, report_id: str) -> None:
        # 先解码报告 ID 再匹配。
        for report in self.server.reports:
            if report.id == report_id:
                self._json(
                    {
                        "id": report.id,
                        "kind": report.kind,
                        "version": report.version,
                        "source": report.source,
                        "data": report.data,
                    }
                )
                return
        self.send_error(404)

    def _host_is_loopback(self) -> bool:
        host = self.headers.get("Host", "")
        hostname = host.rsplit(":", 1)[0].strip("[]") if host else ""
        return hostname in _LOOPBACK_BINDS

    def _serve_static(self, path: str) -> None:
        relative = "index.html" if path in ("/", "") else path.removeprefix("/")
        target = (self.server.assets_dir / relative).resolve()
        # 只允许读取静态资源目录内的文件。
        try:
            target.relative_to(self.server.assets_dir)
        except ValueError:
            self.send_error(404)
            return
        if not target.is_file():
            self.send_error(404)
            return
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
        }.get(target.suffix, "application/octet-stream")
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass  # 不输出访问日志。


def run_ui(
    report_paths: list[Path],
    *,
    port: int = 0,
    bind: str = "127.0.0.1",
    open_browser: bool = True,
) -> tuple[ThreadingHTTPServer, list[LoadedReport]]:
    """起回环服务并返回（server, reports）；调用方负责等待中断与收尾。

    同一报告路径重复给出时按解析后路径去重（侧栏不出现重复条目）。
    """
    if bind not in _LOOPBACK_BINDS:
        raise UiBindError(
            f"bind address {bind!r} rejected: the report UI listens on loopback only "
            "(report content contains schema metadata)"
        )
    unique_paths = list(dict.fromkeys(str(Path(p).resolve()) for p in report_paths))
    reports = [load_report(Path(p)) for p in unique_paths]
    assets_dir = dist_dir().resolve()
    server = _ReportServer((bind, port), _ReportHandler)
    server.reports = reports
    server.assets_dir = assets_dir
    threading.Thread(target=server.serve_forever, daemon=True, name="modou-ui-http").start()
    if open_browser:
        # CLI 也会输出服务地址。
        webbrowser.open(f"http://127.0.0.1:{server.server_address[1]}")
    return server, reports
