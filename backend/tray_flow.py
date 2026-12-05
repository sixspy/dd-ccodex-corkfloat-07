"""出库月台托盘登记与占用。

托盘绑定一个成品垛位，承载若干粒待发软木塞；
托盘状态机：待贴标 → 已贴出（被唯一一张正式贴标单占有）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.policy import audit
from backend.rules import RuleError


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def list_trays(conn: sqlite3.Connection, status: str | None = None) -> list[dict[str, Any]]:
    if status:
        rows = conn.execute(
            "SELECT * FROM trays WHERE status=? ORDER BY id", (status,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM trays ORDER BY id").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        stack = conn.execute(
            "SELECT stack_code, bay_code, grain_remain FROM finish_stacks WHERE id=?",
            (item["stack_id"],),
        ).fetchone()
        item["stack_code"] = stack["stack_code"] if stack else ""
        item["bay_code"] = stack["bay_code"] if stack else ""
        item["grain_remain"] = int(stack["grain_remain"]) if stack else 0
        out.append(item)
    return out


def get_tray(conn: sqlite3.Connection, tray_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM trays WHERE id=?", (tray_id,)).fetchone()
    return dict(row) if row else None


def require_idle_tray(conn: sqlite3.Connection, tray_id: int) -> dict[str, Any]:
    tray = get_tray(conn, tray_id)
    if not tray:
        raise RuleError("托盘不存在")
    if tray["status"] != "待贴标":
        raise RuleError(f"托盘已被贴标单 {tray['label_id']} 占有，禁止再次贴标")
    return tray


def register_tray(
    conn: sqlite3.Connection,
    *,
    tray_code: str,
    stack_id: int,
    grains_capacity: int,
    operator: str,
    lane: str = "",
) -> dict[str, Any]:
    if grains_capacity <= 0:
        raise RuleError("托盘承载粒数须大于零")
    stack = conn.execute("SELECT * FROM finish_stacks WHERE id=?", (stack_id,)).fetchone()
    if not stack:
        raise RuleError("成品垛位不存在")
    if grains_capacity > int(stack["grain_remain"]):
        raise RuleError("托盘粒数超过垛位余粒")
    dup = conn.execute("SELECT id FROM trays WHERE tray_code=?", (tray_code,)).fetchone()
    if dup:
        raise RuleError("托盘号重复")
    conn.execute(
        """
        INSERT INTO trays(tray_code, stack_id, grains_capacity, status, lane, created_at)
        VALUES(?,?,?, '待贴标', ?, ?)
        """,
        (tray_code, stack_id, grains_capacity, lane, _now()),
    )
    conn.commit()
    audit(conn, operator, "tray_register", tray_code, f"垛{stack['stack_code']}/{grains_capacity}粒")
    return dict(conn.execute("SELECT * FROM trays WHERE tray_code=?", (tray_code,)).fetchone())


def mark_tray_occupied(
    conn: sqlite3.Connection, tray_id: int, label_id: int, lane: str
) -> dict[str, Any]:
    """贴标升正成功后占有托盘（须在托盘贴标互斥事务内调用）。"""
    cur = conn.execute(
        """
        UPDATE trays
        SET status='已贴出', label_id=?, lane=?, occupied_at=?
        WHERE id=? AND status='待贴标'
        """,
        (label_id, lane, _now(), tray_id),
    )
    if cur.rowcount != 1:
        raise RuleError("托盘占有裁定失败：托盘已非待贴标")
    return dict(conn.execute("SELECT * FROM trays WHERE id=?", (tray_id,)).fetchone())
