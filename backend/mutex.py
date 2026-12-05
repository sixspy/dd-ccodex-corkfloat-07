"""批次写锁：冲坯 / 浮选槽 / 垛位 / 托盘贴标争用。

互斥裁定只认 flow_locks.lock_key 的 UNIQUE 约束：抢锁即一条 INSERT，
撞约束即败方，杜绝「先查后插」在并发下的双成。
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone

from backend.rules import RuleError


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _commit(conn: sqlite3.Connection, attempts: int = 8) -> None:
    delay = 0.01
    for i in range(attempts):
        try:
            conn.commit()
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() or i == attempts - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.2)


def tray_lock_key(tray_id: int) -> str:
    """托盘贴标互斥锁键：一托盘一锁。"""
    return f"tray_label:{int(tray_id)}"


def try_acquire(conn: sqlite3.Connection, lock_key: str, holder: str, note: str = "") -> bool:
    """原子抢锁。

    成功（含同持有人重入续租）返回 True；锁已被他人持有时返回 False。
    不做先 SELECT 后 INSERT 的检查——胜负由 UNIQUE 约束一次落定。
    """
    try:
        conn.execute(
            "INSERT INTO flow_locks(lock_key, holder, note, since) VALUES(?,?,?,?)",
            (lock_key, holder, note, _now()),
        )
        _commit(conn)
        return True
    except sqlite3.IntegrityError:
        conn.rollback()
        row = conn.execute(
            "SELECT * FROM flow_locks WHERE lock_key=?", (lock_key,)
        ).fetchone()
        if row and row["holder"] == holder:
            conn.execute(
                "UPDATE flow_locks SET since=?, note=? WHERE lock_key=?",
                (_now(), note, lock_key),
            )
            _commit(conn)
            return True
        return False


def acquire(conn: sqlite3.Connection, lock_key: str, holder: str, note: str = "") -> dict:
    if not try_acquire(conn, lock_key, holder, note):
        row = conn.execute(
            "SELECT * FROM flow_locks WHERE lock_key=?", (lock_key,)
        ).fetchone()
        raise RuleError(f"锁已被 {row['holder'] if row else '他人'} 占用")
    return dict(conn.execute("SELECT * FROM flow_locks WHERE lock_key=?", (lock_key,)).fetchone())


def release(conn: sqlite3.Connection, lock_key: str, holder: str) -> None:
    row = conn.execute("SELECT * FROM flow_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if not row:
        return
    if row["holder"] != holder:
        raise RuleError("无权释放他人持有的锁")
    conn.execute("DELETE FROM flow_locks WHERE lock_key=?", (lock_key,))
    conn.commit()


def list_locks(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM flow_locks ORDER BY lock_key")]


def touch(conn: sqlite3.Connection, lock_key: str, holder: str) -> None:
    """续租：仅持有人可刷新时间戳。"""
    row = conn.execute("SELECT * FROM flow_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if not row:
        raise RuleError("锁不存在")
    if row["holder"] != holder:
        raise RuleError("非持有人无法续租")
    conn.execute("UPDATE flow_locks SET since=? WHERE lock_key=?", (_now(), lock_key))
    conn.commit()
