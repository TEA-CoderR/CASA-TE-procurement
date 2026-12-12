"""MCP 修改订单（2026-12-12）：只读看、两步改（确认号）、能撤销、有错不给确认号、演练模式挡住"""
import os

import pytest
from openpyxl import load_workbook

import mcp_order_edit as MOE
import mcp_tools as MT
import order_resync as RS
import order_tracking as OT
from test_order_resync import _setup


@pytest.fixture
def env(tmp_path, monkeypatch):
    import commands as C
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {3: {1: 5}})
    monkeypatch.setattr(MT, "_store", lambda ctx: st)
    day = RS.load_meta(mp)["day"]
    return {"ctx": {"settings": {}, "actor": "Claude"}, "st": st, "sc": sc, "rows": rows, "folder": folder,
            "fo": OT.draft_id("store_orders", day, "1", "PROVA")}


def test_view_by_supplier(env):
    v = MOE.view(env["ctx"], {"supplier": "prova"})
    assert v["供应商"] == "PROVA" and v["每家店去向"]["FOIANO"] == "直送" and v["每家店去向"]["S.FILIPPO"] == "BMS"
    assert {o["单"] for o in v["订单"]} == {"FOIANO", "BMS"}


def test_prepare_apply_undo(env):
    ean = env["sc"]["items"][0]["ean"]
    p = MOE.prepare(env["ctx"], {"order": env["fo"], "changes": [{"store": "FOIANO", "ean": ean, "boxes": 20}]})
    assert p["确认号"] and p["箱数改了"][0]["改后"] == 20
    assert env["st"].orders[env["fo"]]["colli"] == 30                       # 只准备：没改
    r = MT.apply_change(env["ctx"], {"ticket": p["确认号"]})
    assert "改好了" in r["结果"] and env["st"].orders[env["fo"]]["colli"] == 20
    f1 = os.path.join(env["folder"], "Ordine_PROVA_FOIANO_0112.xlsx")
    assert load_workbook(f1)["FOIANO"][f"H{env['rows'][0]}"].value == 20
    MT.undo_change(env["ctx"], {"ticket": p["确认号"]})
    assert env["st"].orders[env["fo"]]["colli"] == 30
    assert load_workbook(f1)["FOIANO"][f"H{env['rows'][0]}"].value == 30


def test_errors_give_no_ticket_and_sandbox_blocked(env, monkeypatch):
    ean = env["sc"]["items"][0]["ean"]
    p = MOE.prepare(env["ctx"], {"order": env["fo"], "changes": [{"store": "FOIANO", "ean": ean, "boxes": 2.5}]})
    assert "不能改" in p and "确认号" not in p
    with pytest.raises(RuntimeError):
        MOE.prepare(env["ctx"], {"order": env["fo"], "changes": [{"store": "ROMA", "ean": ean, "boxes": 2}]})
    import mcp_deter as MD
    monkeypatch.setattr(MD, "is_test", lambda ctx: True)
    with pytest.raises(RuntimeError):
        MOE.prepare(env["ctx"], {"order": env["fo"], "changes": [{"store": "FOIANO", "ean": ean, "boxes": 2}]})


def test_tools_registered():
    names = {t.name for t in MT.build_tools()}
    assert {"store_order_edit_view", "store_order_edit_prepare"} <= names
