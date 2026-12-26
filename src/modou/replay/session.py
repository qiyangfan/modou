"""回放会话准备：sql_mode 对齐等会话级口径的单源。

verify / merge / optimize 三条回放车道共享同一会话前置（sql_mode 对齐基线），
此前各写一份 `_set_session_sql_mode`，口径漂移靠人肉对齐；收敛到这一处。
"""

from __future__ import annotations

import pymysql.connections


def set_session_sql_mode(conn: pymysql.connections.Connection, sql_mode: str) -> None:
    """对齐会话 sql_mode，保证同一条语句在不同车道得到相同结果。"""
    with conn.cursor() as cursor:
        cursor.execute("SET SESSION sql_mode = %s", (sql_mode,))
