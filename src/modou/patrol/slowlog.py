"""从本地 MySQL 慢日志解析条目，并按查询指纹聚合耗时和扫描行数。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from modou.liannu import LiannuContractError, LiannuInvocationError, LiannuOutputError, run_workload
from modou.patrol.fingerprint import fingerprint

_HEADER_TIME = re.compile(r"^# Time:\s*(.+)$")
_HEADER_USER = re.compile(r"^# User@Host:")
_METRIC_QUERY_TIME = re.compile(r"Query_time:\s*([0-9.eE+-]+)")
_METRIC_LOCK_TIME = re.compile(r"Lock_time:\s*([0-9.eE+-]+)")
_METRIC_ROWS_SENT = re.compile(r"Rows_sent:\s*(\d+)")
_METRIC_ROWS_EXAMINED = re.compile(r"Rows_examined:\s*(\d+)")
_SET_TIMESTAMP = re.compile(r"^SET\s+timestamp\s*=\s*(\d+)\s*;", re.IGNORECASE)
_USE_LINE = re.compile(r"^USE\s+", re.IGNORECASE)

# 负载分析口径（文档化默认值；全部 opt-in，未配置不触发）
WORKLOAD_MAX_RECORDS = 1000  # 引擎单批上限
WORKLOAD_MAX_DURATION_MS = 1000  # 超阈值口径：最大耗时
WORKLOAD_MIN_ROWS_READ = 100000  # 超阈值口径：扫描行数


class LiannuWorkloadError(Exception):
    """负载分析无法完成（程序缺失/超时/输出不可解析），映射退出码 2。"""


@dataclass
class SlowEntry:
    query_time: float
    lock_time: float
    rows_sent: int
    rows_examined: int
    statement: str
    time_hint: str | None = None  # 时间来源：日志头或 SET timestamp，仅供参考

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.statement)


@dataclass
class SlowAggregate:
    fingerprint: str
    count: int = 0
    query_time_total: float = 0.0
    query_time_max: float = 0.0
    rows_examined_total: int = 0
    sample: str = ""


@dataclass
class SlowlogReport:
    source_file: str
    entries_parsed: int = 0
    skipped_lines: int = 0
    top: list[SlowAggregate] = field(default_factory=list)
    # 外部负载分析披露（opt-in：配置检查程序时才有值）
    workload: dict[str, Any] | None = None


def parse_slowlog(text: str) -> tuple[list[SlowEntry], int]:
    """返回条目清单和跳过条目数；指标值损坏时跳过该条，不中断解析。"""
    return _SlowlogParser().parse(text)


class _SlowlogParser:
    """逐行状态机：条目在 Query_time 头出现时开始，在 USE/EOF/下一条目头时收束。"""

    def __init__(self) -> None:
        self.entries: list[SlowEntry] = []
        self.skipped = 0
        self.metrics: tuple[float, float, int, int] | None = None
        self.time_hint: str | None = None
        self.pending_time_hint: str | None = None
        self.statement_lines: list[str] = []

    def parse(self, text: str) -> tuple[list[SlowEntry], int]:
        for raw_line in text.splitlines():
            self._consume(raw_line.rstrip("\r"))
        self.flush()
        return self.entries, self.skipped

    def _consume(self, line: str) -> None:
        if line.startswith("#"):
            self._consume_header(line)
            return
        if self._consume_control(line):
            return
        if line.strip() == "" and self.metrics is None:
            return
        self.statement_lines.append("" if line.strip() == "" else line)

    def _consume_header(self, line: str) -> None:
        # Query_time 出现即条目起点；其余字段按需提取，兼容 log_slow_extra 与老版本
        query_time = _METRIC_QUERY_TIME.search(line)
        if query_time:
            self._start_entry(line, query_time)
            return
        time_match = _HEADER_TIME.match(line)
        if time_match:
            self.time_hint = time_match.group(1)

    def _start_entry(self, line: str, query_time: re.Match[str]) -> None:
        self.flush()
        # 时间提示属于当前条目，起新条目时快照并复位
        self.pending_time_hint = self.time_hint
        self.time_hint = None
        lock = _METRIC_LOCK_TIME.search(line)
        sent = _METRIC_ROWS_SENT.search(line)
        examined = _METRIC_ROWS_EXAMINED.search(line)
        try:
            self.metrics = (
                float(query_time.group(1)),
                float(lock.group(1)) if lock else 0.0,
                int(sent.group(1)) if sent else 0,
                int(examined.group(1)) if examined else 0,
            )
        except ValueError:
            # 数值损坏时跳过该条目；正则可能放过 1.2.3 这类坏值
            self.metrics = None
            self.statement_lines = []
            self.skipped += 1

    def _consume_control(self, line: str) -> bool:
        set_match = _SET_TIMESTAMP.match(line)
        if set_match:
            # SET timestamp 仅在缺少日志头时间时作兜底
            if self.pending_time_hint is None:
                self.pending_time_hint = set_match.group(1)
            return True
        if _USE_LINE.match(line):
            # USE 终止当前条目，不进入语句本体
            self.flush()
            return True
        return False

    def flush(self) -> None:
        statement = "\n".join(self.statement_lines).strip()
        if self.metrics is not None and statement:
            query_time, lock_time, rows_sent, rows_examined = self.metrics
            self.entries.append(
                SlowEntry(
                    query_time=query_time,
                    lock_time=lock_time,
                    rows_sent=rows_sent,
                    rows_examined=rows_examined,
                    statement=statement,
                    time_hint=self.pending_time_hint,
                )
            )
        self.metrics = None
        self.statement_lines = []


def aggregate(entries: list[SlowEntry], *, top: int = 20) -> list[SlowAggregate]:
    """按指纹聚合：次数、累计/最大耗时、扫描行数、样本语句；按累计耗时降序。"""
    by_fingerprint: dict[str, SlowAggregate] = {}
    for entry in entries:
        key = entry.fingerprint
        agg = by_fingerprint.get(key)
        if agg is None:
            agg = SlowAggregate(fingerprint=key)
            by_fingerprint[key] = agg
        agg.count += 1
        agg.query_time_total += entry.query_time
        agg.query_time_max = max(agg.query_time_max, entry.query_time)
        agg.rows_examined_total += entry.rows_examined
        if not agg.sample:
            agg.sample = entry.statement
    ordered = sorted(by_fingerprint.values(), key=lambda a: a.query_time_total, reverse=True)
    return ordered[:top]


def analyze_slowlog(text: str, source_file: str, *, top: int = 20) -> SlowlogReport:
    entries, skipped = parse_slowlog(text)
    return SlowlogReport(
        source_file=source_file,
        entries_parsed=len(entries),
        skipped_lines=skipped,
        top=aggregate(entries, top=top),
    )


def read_slowlog_file(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def workload_input_from_report(
    report: SlowlogReport, *, max_records: int = WORKLOAD_MAX_RECORDS
) -> tuple[dict[str, Any], int]:
    """聚合结果 → 标准化负载观测：整数化、保序、超上限截断。

    指标映射（引擎登记的公共 metric 族）：执行次数 → executions.count、
    累计/最大耗时 → duration.execution（sum/max，ms 整数化四舍五入）、
    扫描行数 → rows.read（引擎把 DELETE 画像为「读出再删」，慢日志扫描行数
    统一归读面口径）。返回 (payload, 截断条数)。
    """
    top = report.top[:max_records]
    truncated = max(0, len(report.top) - max_records)
    observations = []
    for position, agg in enumerate(top):
        observations.append(
            {
                "kind": "aggregate_observation",
                "identity": {
                    "namespace": "modou-patrol",
                    "scope": {"source": report.source_file},
                    "native_id": f"fp-{position:04d}",
                },
                "window": {"start": "0", "end": "1"},
                "sql": agg.sample,
                "metrics": [
                    {
                        "metric_id": "executions.count",
                        "value": {"coefficient": agg.count, "scale": 0},
                        "unit": "count",
                        "statistic": "sum",
                        "temporality": "window",
                        "source_field": "count",
                    },
                    {
                        "metric_id": "duration.execution",
                        "value": {"coefficient": round(agg.query_time_total * 1000), "scale": 0},
                        "unit": "ms",
                        "statistic": "sum",
                        "temporality": "window",
                        "source_field": "query_time_total",
                    },
                    {
                        "metric_id": "duration.execution",
                        "value": {"coefficient": round(agg.query_time_max * 1000), "scale": 0},
                        "unit": "ms",
                        "statistic": "max",
                        "temporality": "window",
                        "source_field": "query_time_max",
                    },
                    {
                        "metric_id": "rows.read",
                        "value": {"coefficient": agg.rows_examined_total, "scale": 0},
                        "unit": "rows",
                        "statistic": "sum",
                        "temporality": "window",
                        "source_field": "rows_examined_total",
                    },
                ],
            }
        )
    payload = {
        "dialect": "mysql",
        "observations": observations,
        "policy": {
            "thresholds": [
                {
                    "metric_id": "duration.execution",
                    "statistic": "max",
                    "temporality": "window",
                    "unit": "ms",
                    "op": ">",
                    "value": {"coefficient": WORKLOAD_MAX_DURATION_MS, "scale": 0},
                },
                {
                    "metric_id": "rows.read",
                    "statistic": "sum",
                    "temporality": "window",
                    "unit": "rows",
                    "op": ">",
                    "value": {"coefficient": WORKLOAD_MIN_ROWS_READ, "scale": 0},
                },
            ],
            "ranking": {"metric_id": "duration.execution", "statistic": "sum", "temporality": "window", "unit": "ms"},
        },
    }
    return payload, truncated


def analyze_workload(report: SlowlogReport, *, liannu_bin: str) -> dict[str, Any]:
    """把聚合结果交外部引擎做负载分析，返回披露节；分析不可用抛 LiannuWorkloadError。"""
    payload, truncated = workload_input_from_report(report)
    try:
        analysis = run_workload(liannu_bin, payload)
    except (LiannuInvocationError, LiannuOutputError, LiannuContractError) as exc:
        raise LiannuWorkloadError(f"workload analysis failed: {exc}") from exc
    return {
        "analysis": analysis,
        "sent_records": len(report.top) - truncated,
        "truncated": truncated,
        "thresholds": {"max_duration_ms": WORKLOAD_MAX_DURATION_MS, "min_rows_read": WORKLOAD_MIN_ROWS_READ},
    }
