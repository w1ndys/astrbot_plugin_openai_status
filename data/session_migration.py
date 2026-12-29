# 数据层：仅在旧版首次升级时把数字群号统一归入 snowluma。
import re
import sqlite3


def _legacy_target(session: str) -> str | None:
    """兼容裸群号和旧 OneBot 群会话，保留私聊、其他类型与非数字会话。"""
    # 旧版命令可能带 OneBot 的 unique_session 前缀（成员号_群号）。
    value = session.strip()
    match = re.fullmatch(r".+:GroupMessage:(?:[0-9]+_)?([0-9]+)", value)
    # 其他消息类型或非数字平台目标不参与迁移。
    if match:
        value = match.group(1)
    elif not value.isascii() or not value.isdecimal():
        return None
    target = f"snowluma:GroupMessage:{value}"
    return None if target == session else target


def migrate_sessions(conn: sqlite3.Connection) -> None:
    """迁移订阅和推送去重键，版本号与数据一起提交或回滚。"""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        # 新装也标记为已升级，后续新增的跨平台同号群必须独立保留。
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 1:
            return
        _move_rows(conn, "subscriptions", "updated_at")
        _move_rows(conn, "push_records", "created_at")
        conn.execute("PRAGMA user_version = 1")


def _move_rows(conn: sqlite3.Connection, table: str, timestamp: str) -> None:
    """目标已存在时保留目标，否则保留最近一条。冲突原行单独归档。"""
    # 表名和列名只取上面两组常量。推送记录按 (session, dedup_key) 判重。
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {table}_legacy_conflicts AS SELECT * FROM {table} WHERE 0"
    )
    rows = conn.execute(
        f"SELECT id, session FROM {table} ORDER BY {timestamp} DESC, id DESC"
    ).fetchall()
    for row_id, session in rows:
        target = _legacy_target(session)
        # 无关会话与已在目标实例的记录保持原样。
        if target is None:
            continue
        try:
            conn.execute(f"UPDATE {table} SET session = ? WHERE id = ?", (target, row_id))
        except sqlite3.IntegrityError as exc:
            # 只处理会话归并造成的唯一键冲突，其他错误必须回滚。
            if exc.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                raise
            conn.execute(
                f"INSERT INTO {table}_legacy_conflicts SELECT * FROM {table} WHERE id = ?",
                (row_id,),
            )
            conn.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
