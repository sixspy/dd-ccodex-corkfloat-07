"""corkfloat-07 · 同托盘双路抢贴标出库（裁决乙）主账测试。

两路贴标进并行草案；正式出库签只在胜方升正时写一次，
败方草案作废留痕，整单失败、正式出库不增、库位不双扣。
"""
from __future__ import annotations

import os

import pytest

from tests.conftest import isolated_db_path

DB_PATH = isolated_db_path("f07_tray_race")
os.environ["CORKFLOAT_DB"] = str(DB_PATH)

from backend import label_flow, mutex, tray_flow  # noqa: E402
from backend.db import bootstrap  # noqa: E402
from backend.rules import RuleError  # noqa: E402


@pytest.fixture(scope="module")
def conn():
    c = bootstrap(DB_PATH)
    yield c


def _stack_grain_remain(conn, stack_id: int) -> int:
    return int(
        conn.execute("SELECT grain_remain FROM finish_stacks WHERE id=?", (stack_id,)).fetchone()[
            "grain_remain"
        ]
    )


def _ship_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) AS c FROM ship_orders").fetchone()["c"]


def _make_tray(conn, code: str, capacity: int = 500, stack_id: int = 1) -> dict:
    return tray_flow.register_tray(
        conn,
        tray_code=code,
        stack_id=stack_id,
        grains_capacity=capacity,
        operator="corker",
        lane="月台A线",
    )


def _two_drafts(conn, tray_id: int, tag: str) -> tuple[dict, dict]:
    a = label_flow.create_label_draft(
        conn,
        label_code=f"LB-{tag}-A",
        tray_id=tray_id,
        order_code=f"SH-{tag}-A",
        customer="酒窖甲",
        grains_out=200,
        lane="甲路",
        operator="corker",
    )
    b = label_flow.create_label_draft(
        conn,
        label_code=f"LB-{tag}-B",
        tray_id=tray_id,
        order_code=f"SH-{tag}-B",
        customer="酒窖乙",
        grains_out=200,
        lane="乙路",
        operator="corker",
    )
    return a, b


def test_dual_drafts_coexist_on_same_tray(conn):
    tray = _make_tray(conn, "TR-DUAL-01")
    a, b = _two_drafts(conn, tray["id"], "DUAL01")
    assert a["status"] == "草稿" and b["status"] == "草稿"
    rows = conn.execute(
        "SELECT COUNT(*) AS c FROM tray_labels WHERE tray_id=? AND status='草稿'",
        (tray["id"],),
    ).fetchone()["c"]
    assert rows == 2


def test_only_one_winner_and_single_ship_ledger(conn):
    tray = _make_tray(conn, "TR-RACE-01")
    a, b = _two_drafts(conn, tray["id"], "RACE01")
    before_remain = _stack_grain_remain(conn, tray["stack_id"])
    before_orders = _ship_count(conn)

    win = label_flow.formalize_label(conn, a["id"], "corker")
    assert win["status"] == "正式"
    assert win["win"] == 1
    assert win["ship_order_id"] is not None

    # 败方升正：整单失败，草案作废留痕。
    with pytest.raises(RuleError) as ei:
        label_flow.formalize_label(conn, b["id"], "corker")
    assert "互斥" in str(ei.value)

    loser = label_flow.get_label(conn, b["id"])
    assert loser["status"] == "作废"
    assert loser["win"] == 0
    assert loser["ship_order_id"] is None
    assert "落败" in loser["note"]

    # 正式出库只增一条（不可双胜出库）。
    assert _ship_count(conn) == before_orders + 1
    out = conn.execute(
        "SELECT * FROM ship_orders WHERE order_code=?", (a["order_code"],)
    ).fetchone()
    assert out is not None and out["status"] == "已贴标出库"
    assert conn.execute(
        "SELECT id FROM ship_orders WHERE order_code=?", (b["order_code"],)
    ).fetchone() is None

    # 库位只扣一次（败方不扣）。
    assert _stack_grain_remain(conn, tray["stack_id"]) == before_remain - 200

    # 托盘只被胜方占有一次。
    tray_now = tray_flow.get_tray(conn, tray["id"])
    assert tray_now["status"] == "已贴出"
    assert tray_now["label_id"] == a["id"]


def test_loser_draft_cannot_sneak_formal_twice(conn):
    tray = _make_tray(conn, "TR-RACE-02")
    a, b = _two_drafts(conn, tray["id"], "RACE02")
    label_flow.formalize_label(conn, a["id"], "corker")
    with pytest.raises(RuleError):
        label_flow.formalize_label(conn, b["id"], "corker")
    # 作废单再次升正仍被拒。
    with pytest.raises(RuleError) as ei:
        label_flow.formalize_label(conn, b["id"], "corker")
    assert "作废" in str(ei.value)


def test_tray_lock_released_after_winner_commit(conn):
    tray = _make_tray(conn, "TR-LOCK-01")
    a, _ = _two_drafts(conn, tray["id"], "LOCK01")
    label_flow.formalize_label(conn, a["id"], "corker")
    # 事务结束后锁被持有人释放，不残留。
    held = conn.execute(
        "SELECT id FROM flow_locks WHERE lock_key=?",
        (mutex.tray_lock_key(tray["id"]),),
    ).fetchone()
    assert held is None


def test_new_draft_blocked_on_occupied_tray(conn):
    tray = _make_tray(conn, "TR-OCC-01")
    a, _ = _two_drafts(conn, tray["id"], "OCC01")
    label_flow.formalize_label(conn, a["id"], "corker")
    with pytest.raises(RuleError) as ei:
        label_flow.create_label_draft(
            conn,
            label_code="LB-OCC-X",
            tray_id=tray["id"],
            order_code="SH-OCC-X",
            customer="x",
            grains_out=10,
            lane="丙路",
            operator="corker",
        )
    assert "占有" in str(ei.value)


def test_grains_capacity_and_remain_guards(conn):
    # 托盘承载上限。
    with pytest.raises(RuleError):
        tray_flow.register_tray(
            conn, tray_code="TR-CAP-X", stack_id=1, grains_capacity=999999, operator="corker"
        )
    tray = _make_tray(conn, "TR-CAP-01", capacity=100)
    with pytest.raises(RuleError) as ei:
        label_flow.create_label_draft(
            conn,
            label_code="LB-CAP-A",
            tray_id=tray["id"],
            order_code="SH-CAP-A",
            customer="x",
            grains_out=150,
            lane="甲路",
            operator="corker",
        )
    assert "承载" in str(ei.value)
