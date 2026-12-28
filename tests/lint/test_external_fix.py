"""lint 自动修正测试：adapter 解析 fix 输出（干跑 diff + 统计、写回模式）。"""

from __future__ import annotations

import subprocess

import pytest

from modou.liannu import run_fix


def _completed(stdout: str, code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["liannu"], code, stdout, "")


def test_fix_dry_run_parses_diff_and_stats(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["args"] = args
        return _completed(
            "--- work/a.sql\n+++ work/a.sql\n-SELECT COUNT(1) FROM t1;\n+SELECT COUNT(*) FROM t1;\n"
            "work/a.sql: applied=1 rolled_back=0 abandoned=0 skipped_unsafe=2\n"
        )

    monkeypatch.setattr("modou.liannu.subprocess.run", fake_run)
    outcome = run_fix("liannu", ["work/a.sql"], write_back=False)

    assert "--fix-dry-run" in captured["args"] and "--fix" not in captured["args"]
    assert outcome.stats[0].path == "work/a.sql"
    assert outcome.stats[0].applied == 1
    assert outcome.stats[0].skipped_unsafe == 2
    assert "-SELECT COUNT(1) FROM t1;" in outcome.diff_text


def test_fix_write_back_adds_fix_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert "--fix" in args
        return _completed("work/a.sql: applied=1 rolled_back=0 abandoned=0 skipped_unsafe=0\n")

    monkeypatch.setattr("modou.liannu.subprocess.run", fake_run)
    outcome = run_fix("liannu", ["work/a.sql"], write_back=True)

    assert outcome.stats[0].applied == 1
    assert outcome.diff_text == ""  # 写回模式无 diff 输出


def test_fix_requires_files(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="no files"):
        run_fix("liannu", [], write_back=False)


def test_fix_unparseable_summary_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "modou.liannu.subprocess.run",
        lambda *a, **k: _completed("no summary here\n"),
    )
    with pytest.raises(ValueError, match="unparseable fix summary"):
        run_fix("liannu", ["work/a.sql"], write_back=False)


def test_fix_rejects_nonzero_exit_with_valid_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "modou.liannu.subprocess.run",
        lambda *a, **k: _completed("work/a.sql: applied=1 rolled_back=0 abandoned=0 skipped_unsafe=0\n", code=2),
    )

    from modou.liannu import LiannuContractError

    with pytest.raises(LiannuContractError, match="exit status 2"):
        run_fix("liannu", ["work/a.sql"], write_back=False)
