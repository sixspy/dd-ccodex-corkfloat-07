"""corkfloat-07 · 贴标幻觉账防守。

夹具「双路同托贴标双成」对应三类假账，全部不得出现：
  1. 败方假已出：败方贴标不得回挂任何正式出库单；
  2. 双签假齐：同一托盘不得出现两张正式贴标 / 两笔正式出库签；
  3. 库假双扣：垛位粒数只能被扣一次，余额与出库流水严格对齐。
"""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from tests.conftest import isolated_db_path

DB_PATH = isolated_db_path("f07_mirage")
os.environ["CORKFLOAT_DB"] = str(DB_PATH)

from app import app, reset_conn  # noqa: E402
from backend import label_flow, tray_flow  # noqa: E402
from backend.db import bootstrap  # noqa: E402
from backend.rules import RuleError  # noqa: E402


@pytest.fixture(scope="module")
def conn():
    yield bootstrap(DB_PATH)


@pytest.fixture(scope="module")
def client():
    bootstrap(DB_PATH)
    with TestClient(app) as c:
        yield c
    reset_conn()


def _token(client: TestClient) -> dict:
    r = client.post("/api/login", json={"username": "corker", "password": "float-demo"})
    assert r.status_code == 200, r.text
    return {"X-Token": r.json()["token"]}


def _race_once(conn, tag: str) -> tuple[dict, dict, dict]:
    tray = tray_flow.register_tray(
        conn,
        tray_code=f"TR-MG-{tag}",
        stack_id=1,
        grains_capacity=600,
        operator="corker",
    )
    a = label_flow.create_label_draft(
        conn,
        label_code=f"LB-{tag}-A",
        tray_id=tray["id"],
        order_code=f"SH-{tag}-A",
        customer="酒窖甲",
        grains_out=250,
        lane="甲路",
        operator="corker",
    )
    b = label_flow.create_label_draft(
        conn,
        label_code=f"LB-{tag}-B",
        tray_id=tray["id"],
        order_code=f"SH-{tag}-B",
        customer="酒窖乙",
        grains_out=250,
        lane="乙路",
        operator="corker",
    )
    win = label_flow.formalize_label(conn, a["id"], "corker")
    with pytest.raises(RuleError):
        label_flow.formalize_label(conn, b["id"], "corker")
    return tray, a, win


def test_no_mirage_shipment_for_loser(conn):
    tray, a, win = _race_once(conn, "M1")
    loser = conn.execute(
        "SELECT * FROM tray_labels WHERE label_code='LB-M1-B'"
    ).fetchone()
    # 败方假已出：无正式出库单回挂、无 win 标记。
    assert loser["status"] == "作废"
    assert loser["ship_order_id"] is None
    assert loser["win"] == 0
    # 败方出库单号在正式出库台账中根本不存在。
    ghost = conn.execute(
        "SELECT id FROM ship_orders WHERE order_code='SH-M1-B'"
    ).fetchone()
    assert ghost is None


def test_no_double_formal_signatures(conn):
    tray, a, win = _race_once(conn, "M2")
    formal_labels = conn.execute(
        "SELECT COUNT(*) AS c FROM tray_labels WHERE tray_id=? AND status='正式'",
        (tray["id"],),
    ).fetchone()["c"]
    assert formal_labels == 1  # 双签假齐：只允许一张正式贴标
    formal_orders = conn.execute(
        """
        SELECT COUNT(*) AS c FROM ship_orders o
        JOIN tray_labels l ON l.ship_order_id=o.id
        WHERE l.tray_id=?
        """,
        (tray["id"],),
    ).fetchone()["c"]
    assert formal_orders == 1
    # 托盘占有唯一。
    occupied = conn.execute(
        "SELECT COUNT(*) AS c FROM trays WHERE id=? AND status='已贴出' AND label_id=?",
        (tray["id"], a["id"]),
    ).fetchone()["c"]
    assert occupied == 1


def test_no_double_inventory_deduction(conn):
    remain_before = int(
        conn.execute("SELECT grain_remain FROM finish_stacks WHERE id=1").fetchone()[
            "grain_remain"
        ]
    )
    tray, a, win = _race_once(conn, "M3")
    remain_after = int(
        conn.execute("SELECT grain_remain FROM finish_stacks WHERE id=1").fetchone()[
            "grain_remain"
        ]
    )
    # 库假双扣：只扣胜方一笔 250，而非 500。
    assert remain_before - remain_after == 250
    # 流水与库存对账：该托盘所有正式出库粒数之和 == 实际扣减量。
    booked = conn.execute(
        """
        SELECT COALESCE(SUM(o.grains_out),0) AS s
        FROM ship_orders o JOIN tray_labels l ON l.ship_order_id=o.id
        WHERE l.tray_id=?
        """,
        (tray["id"],),
    ).fetchone()["s"]
    assert booked == 250


def test_http_loser_sees_400_not_success(client, conn):
    h = _token(client)
    r = client.post(
        "/api/trays",
        headers=h,
        json={"tray_code": "TR-MG-HTTP", "stack_id": 1, "grains_capacity": 400, "lane": "月台A线"},
    )
    assert r.status_code == 200, r.text
    tray_id = r.json()["item"]["id"]
    for lane, code in (("甲路", "LB-HTTP-A"), ("乙路", "LB-HTTP-B")):
        rr = client.post(
            "/api/tray/labels",
            headers=h,
            json={
                "label_code": code,
                "tray_id": tray_id,
                "order_code": code.replace("LB", "SH"),
                "customer": f"客户{lane}",
                "grains_out": 180,
                "lane": lane,
            },
        )
        assert rr.status_code == 200, rr.text
    labels = client.get("/api/tray/labels", headers=h).json()["items"]
    ids = {x["label_code"]: x["id"] for x in labels if x["tray_id"] == tray_id}
    ok = client.post(f"/api/tray/labels/{ids['LB-HTTP-A']}/formal", headers=h)
    assert ok.status_code == 200
    bad = client.post(f"/api/tray/labels/{ids['LB-HTTP-B']}/formal", headers=h)
    # 双显示成功被拒：败方拿到 400 而非 200。
    assert bad.status_code == 400
    assert "互斥" in bad.json()["error"]
