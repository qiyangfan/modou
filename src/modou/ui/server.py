"""校验并加载报告，通过本机 HTTP 端点提供报告数据和前端静态资源。"""

from __future__ import annotations

import json
import threading
import urllib.parse
import webbrowser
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
