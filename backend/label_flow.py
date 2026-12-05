"""出库月台托盘贴标（两路拣货同抢一托盘的互斥裁定）。

裁决乙：两路贴标各自落「草稿」并行推进；正式出库签只在胜方升正时
写一次——托盘占有、正式出库单、库位扣减同事务落账；败方草稿置
「作废」留痕，整单失败，正式出库不增、库位不扣。同托盘不可双胜。
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

from backend import mutex, tray_flow
from backend.policy import audit
from backend.rules import RuleError


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _commit_with_retry(conn: sqlite3.Connection, attempts: int = 8) -> None:
    """SQLite 高并发写冲突下重试提交，避免败方留痕因锁等待丢失。"""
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


def list_labels(conn: sqlite3.Connection, tray_id: int | None = None) -> list[dict[str, Any]]:
    if tray_id:
        rows = conn.execute(
            "SELECT * FROM tray_labels WHERE tray_id=? ORDER BY id DESC", (tray_id,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM tray_labels ORDER BY id DESC LIMIT 120").fetchall()
    return [dict(r) for r in rows]


def get_label(conn: sqlite3.Connection, label_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM tray_labels WHERE id=?", (label_id,)).fetchone()
    return dict(row) if row else None


def create_label_draft(
    conn: sqlite3.Connection,
    *,
    label_code: str,
    tray_id: int,
    order_code: str,
    customer: str,
    grains_out: int,
    lane: str,
    operator: str,
    note: str = "",
) -> dict[str, Any]:
    if grains_out <= 0:
        raise RuleError("贴标粒数须大于零")
    tray = conn.execute("SELECT * FROM trays WHERE id=?", (tray_id,)).fetchone()
    if not tray:
        raise RuleError("托盘不存在")
    if tray["status"] != "待贴标":
        raise RuleError("托盘已被正式贴标占有，禁止再开贴标草稿")
    if grains_out > int(tray["grains_capacity"]):
        raise RuleError("贴标粒数超过托盘承载")
    stack = conn.execute(
        "SELECT * FROM finish_stacks WHERE id=?", (tray["stack_id"],)
    ).fetchone()
    if grains_out > int(stack["grain_remain"]):
        raise RuleError("垛位余粒不足，禁止贴标出库")
    dup = conn.execute("SELECT id FROM tray_labels WHERE label_code=?", (label_code,)).fetchone()
    if dup:
        raise RuleError("贴标单号重复")
    order_dup = conn.execute(
        "SELECT id FROM tray_labels WHERE order_code=? AND status IN ('草稿','正式')",
        (order_code,),
    ).fetchone()
    if order_dup:
        raise RuleError("出库单号重复")
    conn.execute(
        """
        INSERT INTO tray_labels(label_code, tray_id, order_code, customer, grains_out,
          lane, status, win, operator, note, created_at)
        VALUES(?,?,?,?,?,?,'草稿',0,?,?,?)
        """,
        (label_code, tray_id, order_code, customer, grains_out, lane, operator, note, _now()),
    )
    conn.commit()
    audit(conn, operator, "tray_label_draft", label_code, f"托盘{tray_id}/{lane}")
    return dict(conn.execute("SELECT * FROM tray_labels WHERE label_code=?", (label_code,)).fetchone())


def _void_loser(conn: sqlite3.Connection, label: dict[str, Any], reason: str, keeper: str) -> None:
    """败方草案作废留痕：不动正式出库、不动库位。"""
    conn.execute(
        """
        UPDATE tray_labels
        SET status='作废', note=note||?
        WHERE id=? AND status='草稿'
        """,
        (f" |作废:{reason}（胜方{keeper}）", label["id"]),
    )


def formalize_label(conn: sqlite3.Connection, label_id: int, operator: str) -> dict[str, Any]:
    """贴标升正：托盘贴标互斥内，占有托盘 + 写一次正式出库 + 库位扣减同事务。"""
    label = get_label(conn, label_id)
    if not label:
        raise RuleError("贴标单不存在")
    if label["status"] == "正式":
        raise RuleError("贴标单已升正")
    if label["status"] == "作废":
        raise RuleError("贴标草案已作废，禁止升正")

    tray_id = int(label["tray_id"])
    holder = f"label:{label_id}:{operator}"
    lock_key = mutex.tray_lock_key(tray_id)

    def _lose(reason: str, keeper: str) -> None:
        """败方落账：草案作废留痕，不写正式出库、不扣库位。"""
        _void_loser(conn, label, reason, keeper)
        _commit_with_retry(conn)
        audit(
            conn,
            operator,
            "tray_label_lose",
            label["label_code"],
            f"托盘{tray_id}争用落败，胜方{keeper}",
        )

    # 情形一：胜方事务已提交，托盘转为「已贴出」、锁已释放。
    tray_now = tray_flow.get_tray(conn, tray_id)
    if tray_now and tray_now["status"] != "待贴标":
        keeper = f"贴标单{tray_now['label_id']}"
        _lose("托盘贴标互斥落败：托盘已被胜方占有", keeper)
        raise RuleError(f"托盘贴标互斥：托盘{tray_id}已被 {keeper} 贴标，本路整单失败")

    # 情形二：胜方事务在途，托盘贴标互斥锁仍被持有。
    if not mutex.try_acquire(conn, lock_key, holder, label["label_code"]):
        keeper_row = conn.execute(
            "SELECT holder, note FROM flow_locks WHERE lock_key=?", (lock_key,)
        ).fetchone()
        keeper = keeper_row["note"] if keeper_row and keeper_row["note"] else (
            keeper_row["holder"] if keeper_row else "另一拣货路"
        )
        _lose("托盘贴标互斥落败：争用锁未成", keeper)
        raise RuleError(f"托盘贴标互斥：托盘{tray_id}已被 {keeper} 贴标，本路整单失败")

    loser_committed = False
    try:
        # 进入临界区后复查：拿锁与复查之间托盘状态可能已变（前一胜方刚提交）。
        tray = tray_flow.get_tray(conn, tray_id)
        if not tray or tray["status"] != "待贴标":
            keeper = f"贴标单{tray['label_id']}" if tray else "未知"
            _lose("托盘贴标互斥落败：临界区复查托盘已被占有", keeper)
            loser_committed = True
            raise RuleError(
                f"托盘贴标互斥：托盘{tray_id}已被 {keeper} 贴标占有，本路整单失败"
            )
        stack = conn.execute(
            "SELECT * FROM finish_stacks WHERE id=?", (tray["stack_id"],)
        ).fetchone()
        grains_out = int(label["grains_out"])
        if grains_out > int(stack["grain_remain"]):
            raise RuleError("垛位余粒不足，禁止贴标出库")
        order_dup = conn.execute(
            "SELECT id FROM ship_orders WHERE order_code=?", (label["order_code"],)
        ).fetchone()
        if order_dup:
            raise RuleError("出库单号重复")
        # 1) 正式出库签只写这一次。
        cur = conn.execute(
            """
            INSERT INTO ship_orders(order_code, stack_id, grains_out, customer, status, created_at, operator)
            VALUES(?,?,?,?,'已贴标出库',?,?)
            """,
            (
                label["order_code"],
                stack["id"],
                grains_out,
                label["customer"],
                _now(),
                operator,
            ),
        )
        ship_order_id = int(cur.lastrowid)

        # 2) 库位扣减（胜方仅此一次）。
        new_remain = int(stack["grain_remain"]) - grains_out
        new_status = "在垛" if new_remain > 0 else "已空"
        conn.execute(
            "UPDATE finish_stacks SET grain_remain=?, status=? WHERE id=?",
            (new_remain, new_status, stack["id"]),
        )
        if new_remain == 0:
            conn.execute(
                "UPDATE cork_blanks SET status='已发运' WHERE id=?",
                (stack["blank_id"],),
            )

        # 3) 贴标单升正并回挂出库单；托盘占有与上述同事务。
        conn.execute(
            """
            UPDATE tray_labels
            SET status='正式', win=1, formalized_at=?, ship_order_id=?
            WHERE id=?
            """,
            (_now(), ship_order_id, label_id),
        )
        tray_flow.mark_tray_occupied(conn, tray_id, label_id, label["lane"])
        _commit_with_retry(conn)
        audit(
            conn,
            operator,
            "tray_label_win",
            label["label_code"],
            f"托盘{tray_id}贴标出库-{grains_out}粒，出库单{label['order_code']}",
        )
    except Exception:
        # 败方留痕已单独提交，不可再 rollback 把它抹掉。
        if not loser_committed:
            conn.rollback()
        raise
    finally:
        row = conn.execute(
            "SELECT holder FROM flow_locks WHERE lock_key=?", (lock_key,)
        ).fetchone()
        if row and row["holder"] == holder:
            conn.execute("DELETE FROM flow_locks WHERE lock_key=?", (lock_key,))
            _commit_with_retry(conn)

    return get_label(conn, label_id)  # type: ignore[return-value]
