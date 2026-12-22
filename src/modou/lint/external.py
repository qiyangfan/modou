"""lint 外部规则源的编排助手：流水线执行、修正统计挂载。

业务逻辑落内核（ADR-0002）；CLI/MCP 只做参数解析与出口映射。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from modou import liannu
from modou.lint.engine import LiannuLintError, LintResult, Rule, Thresholds


def external_rule_ids(liannu_bin: str) -> set[str]:
    """查询外部权威规则清单；不可用抛 LiannuLintError（映射退出码 2）。"""
    try:
        rules = liannu.run_rules(liannu_bin)
    except (liannu.LiannuContractError, liannu.LiannuInvocationError, liannu.LiannuOutputError) as exc:
        raise LiannuLintError(f"external rule list failed: {exc}") from exc
    return {str(item.get("id")) for item in rules if item.get("id")}


def run_lint_pipeline(
    paths: list[Path],
    rules: list[Rule],
    *,
    thresholds: Thresholds | None,
    disabled: set[str],
    builtin_known_ids: set[str],
    liannu_bin: str | None,
    catalog: dict[str, Any] | None,
    fix_requested: bool,
    write_back: bool,
    run_lint: Callable[..., LintResult],
) -> tuple[LintResult, liannu.FixOutcome | None]:
    """外部源 prep + 规则清单校验 + 审核执行；任何失败抛 LiannuLintError（退出码 2）。

    run_lint 由调用方注入（lint_paths），避免本模块与引擎函数形成多余耦合面。
    顺序红线：先做无副作用的规则清单并集与校验，最后才执行 fix 写回——
    校验失败（如未知规则 id）时不得留下已修改的文件。
    """
    known_rule_ids = set(builtin_known_ids)
    if liannu_bin is not None:
        known_rule_ids |= external_rule_ids(liannu_bin)
    missing_rules = sorted(disabled - known_rule_ids)
    if missing_rules:
        raise LiannuLintError(
            f"unknown rule id(s) in skip/disable: {', '.join(missing_rules)}; "
            f"sample known ids: {', '.join(sorted(known_rule_ids)[:6])}"
        )
    fix_outcome = None
    if fix_requested and liannu_bin is not None:
        try:
            fix_outcome = liannu.run_fix(liannu_bin, [str(p) for p in paths], write_back=write_back)
        except (liannu.LiannuInvocationError, liannu.LiannuOutputError, ValueError) as exc:
            raise LiannuLintError(f"autofix failed: {exc}") from exc
    result = run_lint(paths, rules, thresholds=thresholds, disabled=disabled, liannu_bin=liannu_bin, catalog=catalog)
    return result, fix_outcome


def attach_fix(result: LintResult, outcome: liannu.FixOutcome, *, write_back: bool) -> str:
    """把修正统计挂到结果（报告 JSON 加法节），返回人读摘要行。"""
    result.fix = {
        "mode": "write" if write_back else "dry-run",
        "files": [
            {
                "path": stat.path,
                "applied": stat.applied,
                "rolled_back": stat.rolled_back,
                "abandoned": stat.abandoned,
                "skipped_unsafe": stat.skipped_unsafe,
            }
            for stat in outcome.stats
        ],
    }
    mode_label = "已写回" if write_back else "干跑"
    detail = "；".join(
        f"{stat.path} applied={stat.applied} skipped_unsafe={stat.skipped_unsafe}" for stat in outcome.stats
    )
    return f"自动修正（{mode_label}）：{detail}"
