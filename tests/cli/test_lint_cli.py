"""lint CLI 测试：退出码 0/1/2 契约、跳过规则、JSON 出口。"""

from __future__ import annotations

import json

from typer.testing import CliRunner

from modou.cli import app

runner = CliRunner()


def _write(tmp_path, name: str, sql: str):
    f = tmp_path / name
    f.write_text(sql, encoding="utf-8")
    return f


class TestLintCli:
    def test_hits_exit_1(self, tmp_path) -> None:
        f = _write(tmp_path, "bad.sql", "SELECT * FROM orders\n")
        result = runner.invoke(app, ["lint", str(f)])
        assert result.exit_code == 1
        assert "COL.001" in result.output
        assert "墨斗审核报告" in result.output

    def test_clean_exit_0(self, tmp_path) -> None:
        f = _write(tmp_path, "good.sql", "SELECT id FROM orders WHERE id = 1\n")
        result = runner.invoke(app, ["lint", str(f)])
        assert result.exit_code == 0

    def test_parse_failure_recorded_exit_1(self, tmp_path) -> None:
        """解析失败记录为 PARSE.001，返回退出码 1 并继续审核。"""
        f = _write(tmp_path, "bad.sql", "SELECT 'unclosed\n")
        result = runner.invoke(app, ["lint", str(f)])
        assert result.exit_code == 1
        assert "PARSE.001" in result.output
        assert "bad.sql" in result.output

    def test_missing_path_exit_2(self, tmp_path) -> None:
        result = runner.invoke(app, ["lint", str(tmp_path / "nope.sql")])
        assert result.exit_code == 2

    def test_directory_input(self, tmp_path) -> None:
        sub = tmp_path / "cs"
        sub.mkdir()
        _write(sub, "V01__x.sql", "UPDATE t SET a = 1\n")
        _write(sub, "manifest.txt", "V01__x.sql\n")
        result = runner.invoke(app, ["lint", str(sub)])
        assert result.exit_code == 1
        assert "CLA.015" in result.output

    def test_skip_rule_overrides(self, tmp_path) -> None:
        f = _write(tmp_path, "x.sql", "SELECT * FROM t WHERE a = 1\n")
        result = runner.invoke(app, ["lint", str(f), "--skip-rule", "COL.001"])
        assert result.exit_code == 0
        # 未知规则 id = 输入错误（退出码 2）
        result2 = runner.invoke(app, ["lint", str(f), "--skip-rule", "NOPE.999"])
        assert result2.exit_code == 2
        # PARSE.001 可跳过：只有不可解析语句时，跳过后退出码为 0
        f2 = _write(tmp_path, "cond.sql", "SELECT 'unclosed\n")
        result3 = runner.invoke(app, ["lint", str(f2), "--skip-rule", "PARSE.001"])
        assert result3.exit_code == 0

    def test_config_file_disable(self, tmp_path) -> None:
        f = _write(tmp_path, "x.sql", "SELECT * FROM t WHERE a = 1\n")
        cfg = _write(tmp_path, "modou.toml", '[lint]\ndisable = ["COL.001"]\n')
        result = runner.invoke(app, ["lint", str(f), "--config", str(cfg)])
        assert result.exit_code == 0

    def test_report_json(self, tmp_path) -> None:
        f = _write(tmp_path, "x.sql", "SELECT * FROM t WHERE a = 1\n")
        out = tmp_path / "lint.json"
        result = runner.invoke(app, ["lint", str(f), "--report-json", str(out)])
        assert result.exit_code == 1
        report = json.loads(out.read_text(encoding="utf-8"))
        assert report["report_kind"] == "lint"
        assert report["exit_code"] == 1
        assert any(h["rule_id"] == "COL.001" for h in report["hits"])


class TestLintAiReview:
    """lint 残留评审接线：配置后观点进报告，退出码不变。"""

    def _spy_installed(self, monkeypatch, opinions):
        calls: list[dict] = []

        def fake_review(units, hits, config, **_):
            calls.append({"subjects": [u.subject for u in units], "model": config.model})
            return opinions

        monkeypatch.setattr("modou.ai.lane_lint.review_residual", fake_review)
        return calls

    def test_unconfigured_makes_no_ai_call_and_report_unchanged(self, tmp_path, monkeypatch) -> None:
        """未配置 BYOK 时不调用 AI，报告不包含 ai_opinions。"""
        monkeypatch.delenv("MOUDO_AI_BASE_URL", raising=False)
        monkeypatch.delenv("MOUDO_AI_API_KEY", raising=False)
        monkeypatch.delenv("MOUDO_AI_MODEL", raising=False)

        def must_not_call(*args, **_):
            raise AssertionError("AI review must not be called without BYOK config")

        monkeypatch.setattr("modou.ai.lane_lint.review_residual", must_not_call)
        f = _write(tmp_path, "x.sql", "SELECT * FROM t WHERE a = 1\n")
        out = tmp_path / "lint.json"
        result = runner.invoke(app, ["lint", str(f), "--report-json", str(out)])
        assert result.exit_code == 1
        report = json.loads(out.read_text(encoding="utf-8"))
        assert "ai_opinions" not in report
        assert "AI 观点" not in result.output

    def test_configured_attaches_opinions_without_exit_code_change(self, tmp_path, monkeypatch) -> None:
        from modou.report.opinions import AiOpinion

        monkeypatch.setenv("MOUDO_AI_BASE_URL", "https://api.example.com/v1")
        monkeypatch.setenv("MOUDO_AI_API_KEY", "k")
        monkeypatch.setenv("MOUDO_AI_MODEL", "glm-4.7")
        opinion = AiOpinion(lane="lint", subject="x.sql:1", opinion="残留语句存在跨语句依赖风险。", model="glm-4.7")
        calls = self._spy_installed(monkeypatch, [opinion])
        f = _write(tmp_path, "x.sql", "SELECT * FROM t WHERE a = 1\n")
        out = tmp_path / "lint.json"
        result = runner.invoke(app, ["lint", str(f), "--report-json", str(out)])
        assert result.exit_code == 1  # 退出码仍由命中决定（COL.001 → 1）
        assert calls and calls[0]["model"] == "glm-4.7"
        report = json.loads(out.read_text(encoding="utf-8"))
        assert report["ai_opinions"][0]["subject"] == "x.sql:1"
        assert report["ai_opinions"][0]["source"] == "ai"
        assert report["exit_code"] == 1
        assert "AI 观点" in result.output and "未实证" in result.output


class TestLintExternalSourceCli:
    """外部规则源与自动修正的 CLI 契约：opt-in、fail-closed、未配置拒绝 fix。"""

    def test_fix_requires_liannu_bin(self, tmp_path) -> None:
        f = _write(tmp_path, "x.sql", "SELECT * FROM t WHERE a = 1\n")
        result = runner.invoke(app, ["lint", str(f), "--fix-dry-run"])
        assert result.exit_code == 2
        assert "requires --liannu-bin" in result.output
        assert f.read_text(encoding="utf-8") == "SELECT * FROM t WHERE a = 1\n"

    def test_external_unavailable_exit_2(self, tmp_path, monkeypatch) -> None:
        from modou.lint.engine import LiannuLintError

        def fail(*args, **kwargs):
            raise LiannuLintError("external advisory failed: cannot run Liannu executable 'missing'")

        monkeypatch.setattr("modou.cli.lint_paths", fail)
        f = _write(tmp_path, "x.sql", "SELECT * FROM t WHERE a = 1\n")
        result = runner.invoke(app, ["lint", str(f), "--liannu-bin", "missing"])
        assert result.exit_code == 2
        assert "cannot run" in result.output

    def test_external_hits_in_report_json(self, tmp_path, monkeypatch) -> None:
        from modou.lint.engine import Hit, LintResult

        def fake_lint_paths(_path_args, rules, **kwargs):
            assert kwargs.get("liannu_bin") == "liannu"
            return LintResult(
                hits=[Hit("PERF.002", "warning", "x.sql", 1, "no row limit", "参见外部规则 PERF.002 的规范说明。")],
                files=["x.sql"],
                statements=1,
                engine_version="3.0.0",
                external_skipped_rules=["SEM.001（缺 catalog）"],
            )

        monkeypatch.setattr("modou.cli.lint_paths", fake_lint_paths)
        # 外部规则清单查询是真实子进程（CI 无 liannu），桩为空集
        monkeypatch.setattr("modou.lint.external.external_rule_ids", lambda _bin: set())
        f = _write(tmp_path, "x.sql", "SELECT * FROM t WHERE a = 1\n")
        out = tmp_path / "lint.json"
        result = runner.invoke(app, ["lint", str(f), "--liannu-bin", "liannu", "--report-json", str(out)])
        assert result.exit_code == 1
        assert "外部审核源：engine 3.0.0" in result.output
        report = json.loads(out.read_text(encoding="utf-8"))
        assert report["external"]["engine_version"] == "3.0.0"
        assert report["external"]["skipped_rules"] == ["SEM.001（缺 catalog）"]
        assert report["hits"][0]["rule_id"] == "PERF.002"

    def test_unconfigured_report_has_no_external_section(self, tmp_path) -> None:
        f = _write(tmp_path, "x.sql", "SELECT * FROM t WHERE a = 1\n")
        out = tmp_path / "lint.json"
        result = runner.invoke(app, ["lint", str(f), "--report-json", str(out)])
        assert result.exit_code == 1
        report = json.loads(out.read_text(encoding="utf-8"))
        assert "external" not in report
        assert "fix" not in report


class TestLintFixOrdering:
    """修复闭环回归：校验必须先于写回副作用（否则非法参数组合留下已改文件）。"""

    def test_invalid_skip_rule_with_fix_does_not_touch_files(self, tmp_path, monkeypatch) -> None:
        f = _write(tmp_path, "x.sql", "SELECT COUNT(1) FROM t;\n")
        fix_calls: list[bool] = []

        from modou.lint import external as lint_external

        def fail_fix(*args, **kwargs):
            fix_calls.append(True)
            raise AssertionError("run_fix must not run before rule-id validation")

        monkeypatch.setattr(lint_external.liannu, "run_fix", fail_fix)
        monkeypatch.setattr(lint_external, "external_rule_ids", lambda _bin: set())
        result = runner.invoke(app, ["lint", str(f), "--liannu-bin", "liannu", "--skip-rule", "NOT_A_RULE", "--fix"])
        assert result.exit_code == 2
        assert "unknown rule id" in result.output
        assert fix_calls == []
        # 文件未被写回（写回会 COUNT(1)→COUNT(*)）
        assert f.read_text(encoding="utf-8") == "SELECT COUNT(1) FROM t;\n"
