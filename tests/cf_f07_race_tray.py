"""corkfloat-07 · 真实并发争用：多路线程同刻对同一托盘贴标升正。

争用互斥双成是夹具核心病灶。本测试不给顺序假设，用 Barrier 让 N 路
线程在同一瞬间进入 formalize_label，断言：
  - 恰有一路胜（status=正式、win=1、回挂出库单）；
  - 其余全败（status=作废、RuleError）；
  - 正式出库仅一条、库位仅扣一次、托盘唯一占有、锁不残留。
"""
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.conftest import isolated_db_path

DB_PATH = isolated_db_path("f07_race")
os.environ["CORKFLOAT_DB"] = str(DB_PATH)

from backend import label_flow, mutex, tray_flow  # noqa: E402
from backend.db import bootstrap, connect  # noqa: E402
from backend.rules import RuleError  # noqa: E402

bootstrap(DB_PATH)
RACERS = 6
GRAINS = 120


@pytest.fixture(scope="module")
def setup():
    # 主线程连接负责造数据；争用线程各自开独立连接。
    admin = connect(DB_PATH)
    tray = tray_flow.register_tray(
        admin,
        tray_code="TR-CONC-01",
        stack_id=1,
        grains_capacity=GRAINS * RACERS,
        operator="corker",
        lane="月台并发线",
    )
    label_ids: list[int] = []
    for i in range(RACERS):
        d = label_flow.create_label_draft(
            admin,
            label_code=f"LB-CONC-{i:02d}",
            tray_id=tray["id"],
            order_code=f"SH-CONC-{i:02d}",
            customer=f"客户{i}",
            grains_out=GRAINS,
            lane=f"路{i}",
            operator="corker",
        )
        label_ids.append(d["id"])
    stack_id = int(tray["stack_id"])
    remain_before = int(
        admin.execute(
            "SELECT grain_remain FROM finish_stacks WHERE id=?", (stack_id,)
        ).fetchone()["grain_remain"]
    )
    yield {
        "admin": admin,
        "tray_id": tray["id"],
        "label_ids": label_ids,
        "stack_id": stack_id,
        "remain_before": remain_before,
    }


def _race_one(barrier: threading.Barrier, label_id: int) -> dict:
    conn = connect(DB_PATH)
    barrier.wait()  # 所有线程同刻进入升正。
    try:
        item = label_flow.formalize_label(conn, label_id, f"racer-{label_id}")
        return {"label_id": label_id, "ok": True, "status": item["status"], "win": item["win"]}
    except RuleError as e:
        return {"label_id": label_id, "ok": False, "error": str(e)}
    except Exception as e:  # 任何非预期异常都不应被吞成“败方”
        return {"label_id": label_id, "ok": False, "error": f"UNEXPECTED:{type(e).__name__}:{e}"}
    finally:
        conn.close()


def test_concurrent_formalize_single_winner(setup):
    barrier = threading.Barrier(RACERS)
    with ThreadPoolExecutor(max_workers=RACERS) as pool:
        results = list(pool.map(lambda lid: _race_one(barrier, lid), setup["label_ids"]))

    wins = [r for r in results if r["ok"]]
    losses = [r for r in results if not r["ok"]]
    assert len(wins) == 1, f"互斥双成：出现 {len(wins)} 个胜方 {wins}"
    assert len(losses) == RACERS - 1
    # 不同时序下败因措辞不同（锁争用 / 托盘已占有），均须归到托盘贴标互斥裁定。
    assert all(("互斥" in r["error"] or "占有" in r["error"]) for r in losses)

    admin = setup["admin"]
    # 正式贴标仅一张。
    formal_n = admin.execute(
        "SELECT COUNT(*) AS c FROM tray_labels WHERE tray_id=? AND status='正式'",
        (setup["tray_id"],),
    ).fetchone()["c"]
    assert formal_n == 1
    # 败方全部作废留痕。
    void_n = admin.execute(
        "SELECT COUNT(*) AS c FROM tray_labels WHERE tray_id=? AND status='作废'",
        (setup["tray_id"],),
    ).fetchone()["c"]
    assert void_n == RACERS - 1
    # 正式出库签仅一条，且只回挂在胜方。
    ship_n = admin.execute(
        """
        SELECT COUNT(*) AS c FROM ship_orders o
        JOIN tray_labels l ON l.ship_order_id=o.id
        WHERE l.tray_id=?
        """,
        (setup["tray_id"],),
    ).fetchone()["c"]
    assert ship_n == 1
    # 库位仅扣一次。
    remain_after = int(
        admin.execute(
            "SELECT grain_remain FROM finish_stacks WHERE id=?", (setup["stack_id"],)
        ).fetchone()["grain_remain"]
    )
    assert setup["remain_before"] - remain_after == GRAINS
    # 托盘唯一占有。
    tray = admin.execute(
        "SELECT * FROM trays WHERE id=?", (setup["tray_id"],)
    ).fetchone()
    assert tray["status"] == "已贴出"
    assert tray["label_id"] == wins[0]["label_id"]
    # 锁全部释放，无残留死锁。
    left = admin.execute(
        "SELECT COUNT(*) AS c FROM flow_locks WHERE lock_key=?",
        (mutex.tray_lock_key(setup["tray_id"]),),
    ).fetchone()["c"]
    assert left == 0


def test_concurrent_lock_acquire_itself_is_atomic(setup):
    """直接对锁服务做并发抢锁，验证 UNIQUE 裁定本身不会双成。"""
    barrier = threading.Barrier(RACERS)
    key = "tray_label:probe-atomic"

    def grab(i: int) -> bool:
        conn = connect(DB_PATH)
        barrier.wait()
        try:
            return mutex.try_acquire(conn, key, f"h{i}", f"n{i}")
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=RACERS) as pool:
        got = list(pool.map(grab, range(RACERS)))
    assert sum(1 for x in got if x) == 1
    admin = setup["admin"]
    assert admin.execute(
        "SELECT COUNT(*) AS c FROM flow_locks WHERE lock_key=?", (key,)
    ).fetchone()["c"] == 1
    admin.execute("DELETE FROM flow_locks WHERE lock_key=?", (key,))
    admin.commit()
