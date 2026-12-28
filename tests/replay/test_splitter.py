"""语句切分器测试：字符串、注释与 DELIMITER 边界。"""

import subprocess
import sys

from modou.replay.splitter import final_delimiter, split_statements, unwrap_version_conditional


def test_unwrap_version_conditional_returns_inner_and_gate() -> None:
    """整条语句是版本条件注释时，解出内层语句与版本门槛。"""
    inner, gate = unwrap_version_conditional("/*!50700 ALTER TABLE t MODIFY COLUMN c INT */")
    assert gate == 50700
    assert inner == "ALTER TABLE t MODIFY COLUMN c INT"


def test_unwrap_keeps_multiline_wrapped_statement() -> None:
    sql = "/*!50700 ALTER TABLE t\n    MODIFY COLUMN c INT\n    COMMENT 'x' */"
    inner, gate = unwrap_version_conditional(sql)
    assert gate == 50700
    assert inner.startswith("ALTER TABLE t")


def test_unwrap_allows_leading_comment_lines() -> None:
    """真实材料形态：语句前有行注释，代码内容整体是版本条件包装。"""
    sql = "-- 对齐排序规则\n/*!50700 ALTER TABLE t MODIFY COLUMN c INT */"
    inner, gate = unwrap_version_conditional(sql)
    assert gate == 50700
    assert inner.startswith("-- 对齐排序规则")
    assert "ALTER TABLE t MODIFY COLUMN c INT" in inner


def test_unwrap_plain_input_with_long_whitespace_prefix_finishes_promptly() -> None:
    """近似包装但不是包装的长前导空白，不应触发指数级回溯。"""
    statement = " " * 32 + "SELECT 1"
    result = subprocess.run(  # noqa: S603 -- 固定解释器与脚本，SQL 只作为参数传入
        [
            sys.executable,
            "-c",
            "from modou.replay.splitter import unwrap_version_conditional; import sys; "
            "sql = sys.argv[1]; assert unwrap_version_conditional(sql) == (sql, None)",
            statement,
        ],
        capture_output=True,
        text=True,
        timeout=3,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_unwrap_leaves_plain_statement_alone() -> None:
    sql = "INSERT INTO t VALUES (1)"
    assert unwrap_version_conditional(sql) == (sql, None)


def test_unwrap_leaves_embedded_comment_alone() -> None:
    """只解整语句级包装，语句内嵌注释不动（保守解包）。"""
    sql = "INSERT /* x */ INTO t VALUES (1)"
    assert unwrap_version_conditional(sql) == (sql, None)


def test_unwrap_leaves_non_executable_comment_alone() -> None:
    """普通 /* */ 注释不是可执行注释，不解包。"""
    sql = "/* 40101 是版本门槛 */ SELECT 1"
    assert unwrap_version_conditional(sql) == (sql, None)


def test_simple_statements() -> None:
    assert split_statements("SELECT 1; SELECT 2;") == ["SELECT 1", "SELECT 2"]


def test_semicolon_inside_strings_not_split() -> None:
    sql = "INSERT INTO t VALUES ('a;b', \"c;d\", `e;f`); SELECT 2;"
    assert split_statements(sql) == ["INSERT INTO t VALUES ('a;b', \"c;d\", `e;f`)", "SELECT 2"]


def test_string_escapes() -> None:
    sql = r"SELECT 'it\'s; ok', 'it''s; ok'; SELECT 2;"
    assert len(split_statements(sql)) == 2


def test_comments_with_semicolons_not_split() -> None:
    sql = "SELECT 1 /* 内部;注释 */; # 尾注;释\nSELECT 2; -- 行注;释\nSELECT 3;"
    assert split_statements(sql) == ["SELECT 1 /* 内部;注释 */", "# 尾注;释\nSELECT 2", "-- 行注;释\nSELECT 3"]


def test_double_dash_without_space_is_not_comment() -> None:
    sql = "SELECT 1--2; SELECT 3;"
    assert split_statements(sql) == ["SELECT 1--2", "SELECT 3"]


def test_version_comment_with_semicolon_stays_one_statement() -> None:
    sql = "/*!40101 SET NAMES utf8mb4 */;\n/*!50003 CREATE PROCEDURE p() BEGIN SELECT 1; END */;"
    parts = split_statements(sql)
    assert len(parts) == 2


def test_delimiter_block_keeps_procedure_intact() -> None:
    sql = (
        "CREATE TABLE t(id INT);\n"
        "DELIMITER $$\n"
        "CREATE PROCEDURE p() BEGIN SELECT 1; SELECT 2; END$$\n"
        "CREATE TRIGGER tr AFTER INSERT ON t FOR EACH ROW BEGIN SET @x=1; END$$\n"
        "DELIMITER ;\n"
        "SELECT 3;\n"
    )
    parts = split_statements(sql)
    assert len(parts) == 4
    assert parts[1].startswith("CREATE PROCEDURE p()")
    assert parts[1].endswith("END")
    assert parts[2].startswith("CREATE TRIGGER tr")
    assert parts[3] == "SELECT 3"


def test_delimiter_double_semicolon() -> None:
    sql = "DELIMITER ;;\nCREATE PROCEDURE p() BEGIN SELECT 1; END;;\nDELIMITER ;\nSELECT 2;"
    parts = split_statements(sql)
    assert len(parts) == 2
    assert parts[0] == "CREATE PROCEDURE p() BEGIN SELECT 1; END"


def test_empty_and_comment_only_input() -> None:
    assert split_statements("") == []
    assert split_statements("   \n-- only comment\n") == []


def test_statement_without_trailing_delimiter() -> None:
    assert split_statements("SELECT 1") == ["SELECT 1"]


def test_final_delimiter_tracks_delimiter_directives() -> None:
    assert final_delimiter("SELECT 1;") == ";"
    assert final_delimiter("DELIMITER $$\nCREATE PROCEDURE p() BEGIN SELECT 1; END$$\nDELIMITER ;") == ";"
    assert final_delimiter("DELIMITER $$\nCREATE PROCEDURE p() BEGIN SELECT 1; END$$") == "$$"
    assert final_delimiter("") == ";"
