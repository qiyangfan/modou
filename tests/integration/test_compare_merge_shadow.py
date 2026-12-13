"""compare/merge 影子库集成用例（MOUDO_TEST_SHADOW=1 门控）：真连库走通等价与净效果全链。"""

from __future__ import annotations

from pathlib import Path

import pymysql.connections
from typer.testing import CliRunner

from modou.cli import app
from modou.merge.pipeline import run_merge
from modou.snapshot.introspect import capture_snapshot
from tests.conftest import unique_db

runner = CliRunner()


def _server_params(conn: pymysql.connections.Connection):
    from modou.db import MysqlParams

    return MysqlParams(host=conn.host, port=conn.port, user=conn.user, password=conn.password)


def _dsn(conn: pymysql.connections.Connection) -> str:
    # pymysql 的 Connection.user/password 是 bytes，DSN 需要 str（否则拼出 b'root' 字面量）
    user = conn.user.decode() if isinstance(conn.user, bytes) else str(conn.user)
    password = conn.password.decode() if isinstance(conn.password, bytes) else str(conn.password)
    return f"mysql://{user}:{password}@{conn.host}:{conn.port}"


def _create_db(conn: pymysql.connections.Connection, db_name: str, *, rows: int) -> None:
    with conn.cursor() as cursor:
        cursor.execute(f"CREATE DATABASE {db_name}")
        cursor.execute(f"CREATE TABLE {db_name}.orders (id INT NOT NULL PRIMARY KEY, amount DECIMAL(10,2) NOT NULL)")
        for i in range(1, rows + 1):
            cursor.execute(f"INSERT INTO {db_name}.orders (id, amount) VALUES ({i}, {i * 10}.50)")  # noqa: S608


def _drop_db(conn: pymysql.connections.Connection, db_name: str) -> None:
    with conn.cursor() as cursor:
        cursor.execute(f"DROP DATABASE IF EXISTS {db_name}")


# ── compare：实时库 vs 快照，数据面逐行 ─────────────────────────────────


def test_compare_live_vs_snapshot_with_data(
    mysql_server, mysql_conn: pymysql.connections.Connection, tmp_path: Path
) -> None:
    db_name = unique_db("modou_cmp")
    _create_db(mysql_conn, db_name, rows=2)
    try:
        snapshot_path = tmp_path / "prev.json"
        capture_snapshot(_server_params(mysql_conn), [db_name], sample_rows=10)
        from modou.snapshot.capture import capture_to_file

        capture_to_file(_server_params(mysql_conn), [db_name], snapshot_path, sample_rows=10)

        # 未变更：全维度等价，退出码 0
        result = runner.invoke(
            app,
            ["compare", "--left", _dsn(mysql_conn), "-d", db_name, "--right", str(snapshot_path), "--with-data"],
        )
        assert result.exit_code == 0, result.output
        assert "已对照" in result.output

        # 线上多了一行：以左态（实时库）为参照，右侧快照缺行 → 数据面差异记「删 1」，退出码 1
        with mysql_conn.cursor() as cursor:
            cursor.execute(f"INSERT INTO {db_name}.orders (id, amount) VALUES (99, 1.00)")  # noqa: S608
        result = runner.invoke(
            app,
            ["compare", "--left", _dsn(mysql_conn), "-d", db_name, "--right", str(snapshot_path), "--with-data"],
        )
        assert result.exit_code == 1, result.output
        assert "`orders`：增 0 删 1 改 0" in result.output
    finally:
        _drop_db(mysql_conn, db_name)


# ── merge：真容器双态回放 + 验证门槛 + 落盘 ─────────────────────────────


def _write_changeset(directory: Path, files: dict[str, str]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (directory / name).write_text(content, encoding="utf-8")
    (directory / "manifest.txt").write_text("\n".join(files) + "\n", encoding="utf-8")
    return directory


def test_merge_net_effect_end_to_end(mysql_server, mysql_conn: pymysql.connections.Connection, tmp_path: Path) -> None:
    from modou.snapshot.capture import capture_to_file

    db_name = unique_db("modou_mrg")
    _create_db(mysql_conn, db_name, rows=2)
    try:
        previous = tmp_path / "prev.json"
        capture_to_file(_server_params(mysql_conn), [db_name], previous, sample_rows=10)
        changeset = _write_changeset(
            tmp_path / "cs",
            {
                "V01__add_remark.sql": f"ALTER TABLE {db_name}.orders ADD COLUMN remark VARCHAR(50) NULL;",
                "V02__insert_row.sql": f"INSERT INTO {db_name}.orders (id, amount, remark) VALUES (3, 9.90, 'new');",  # noqa: S608  库名由 unique_db 生成
            },
        )
        output = tmp_path / "net.sql"
        outcome = run_merge(changeset, previous, output, default_database=db_name)
        assert outcome.exit_code == 0, outcome.render()
        artifact = output.read_text(encoding="utf-8")
        # 净效果 DDL：加列锚定在 amount 之后；DML 保留原语句
        assert "ADD COLUMN `remark` varchar(50) NULL AFTER `amount`" in artifact
        assert "VALUES (3, 9.90, 'new')" in artifact
        assert outcome.report_json["verification"]["passed"] is True
        assert outcome.report_json["artifact"]["tables_altered"] == 1
        assert outcome.report_json["artifact"]["dml_statements"] == 1

        # 确定性：同一输入重复生成，正文（出处头之后）字节一致
        second = tmp_path / "net2.sql"
        outcome2 = run_merge(changeset, previous, second, default_database=db_name)
        assert outcome2.exit_code == 0, outcome2.render()
        body_a = output.read_text(encoding="utf-8").split("SET NAMES utf8mb4;", 1)[1]
        body_b = second.read_text(encoding="utf-8").split("SET NAMES utf8mb4;", 1)[1]
        assert body_a == body_b
    finally:
        _drop_db(mysql_conn, db_name)


def test_merge_created_then_dropped_is_zero_net_effect(
    mysql_server, mysql_conn: pymysql.connections.Connection, tmp_path: Path
) -> None:
    """链上建了又拆的表不进产物；UPDATE 保留；等价门槛照常通过。"""
    from modou.snapshot.capture import capture_to_file

    db_name = unique_db("modou_mrz")
    _create_db(mysql_conn, db_name, rows=1)
    try:
        previous = tmp_path / "prev.json"
        capture_to_file(_server_params(mysql_conn), [db_name], previous, sample_rows=10)
        changeset = _write_changeset(
            tmp_path / "cs",
            {
                "V01__create_tmp.sql": "CREATE TABLE tmp_stage (id INT NOT NULL PRIMARY KEY);",
                "V02__drop_tmp.sql": f"DROP TABLE {db_name}.tmp_stage;",
                "V03__touch.sql": f"UPDATE {db_name}.orders SET amount = amount WHERE id = 1;",  # noqa: S608 — 库名由 unique_db 生成
            },
        )
        output = tmp_path / "net.sql"
        outcome = run_merge(changeset, previous, output, default_database=db_name)
        assert outcome.exit_code == 0, outcome.render()
        artifact = output.read_text(encoding="utf-8")
        assert "tmp_stage" not in artifact
        assert "UPDATE" in artifact
        assert outcome.report_json["artifact"]["ddl_statements"] == 0
    finally:
        _drop_db(mysql_conn, db_name)
