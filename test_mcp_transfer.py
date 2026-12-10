"""MCP 的门店调货（2026-12-08）：只读列表 / 明细、改调货单要确认号、演练模式挡住、取消订货来的单会提醒"""
from datetime import date

import pytest

import mcp_tools as MT
import mcp_transfer as MTR
import transfer_flow as TF


def _mv(frm, to, code, pcs, sup="MELONI"):
    return {"from": frm, "to": to, "supplier": sup, "code": str(code), "ean": f"80{code}", "desc": f"ART {code}",
            "pieces": pcs, "price": 2.0}


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    import commands as C
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    st = {"tracking": {"folder": str(tmp_path)}}
    b = C.transfer_book(st)
    TF.add_order(b, TF.from_order([_mv(3, 5, 1, 4), _mv(3, 5, 2, 6)]), "订货 · MELONI · 8/12", today=date.today())
    b.create_many([{"frm": 4, "to": 2, "lines": [{"code": "9", "ean": "809", "name": "ART 9", "qty": 10, "price": 3.0}]}])
    return {"settings": st}


def test_list_and_get(ctx):
    r = MTR.transfers_list(ctx, {})
    assert r["共"] == 2 and r["要采购部处理"] == 1
    o = next(x for x in r["调货单"] if x["来源"].startswith("订货"))
    assert o["状态"] == "待拣货" and o["件数"] == 10
    assert MTR.transfers_list(ctx, {"store": "MARLIA"})["共"] == 1
    g = MTR.transfer_get(ctx, {"id": o["编号"]})
    assert [(x["编号"], x["批准"], x["订货带来的件数"]) for x in g["行"]] == [("1", 4, 4), ("2", 6, 6)]


def test_actions_need_ticket_and_warn(ctx):
    r = MTR.transfers_list(ctx, {})
    o = next(x["编号"] for x in r["调货单"] if x["来源"].startswith("订货"))
    d = next(x["编号"] for x in r["调货单"] if x["状态"] == "待审批")
    p = MTR.transfers_action_prepare(ctx, {"ids": [o], "action": "cancel"})
    assert "少订" in p["⚠ 注意"] and p["确认号"]
    assert MTR.transfers_list(ctx, {})["共"] == 2                     # 只准备：没改
    MT.apply_change(ctx, {"ticket": p["确认号"]})
    assert MTR.transfers_list(ctx, {})["共"] == 1                     # 取消了（open 里没了）
    p = MTR.transfers_action_prepare(ctx, {"ids": [d], "action": "approve"})
    MT.apply_change(ctx, {"ticket": p["确认号"]})
    assert MTR.transfers_list(ctx, {"status": "approved"})["共"] == 1
    with pytest.raises(RuntimeError):
        MTR.transfers_action_prepare(ctx, {"ids": [d], "action": "approve"})   # 已经批过了


def test_test_mode_blocks_writes(ctx, monkeypatch):
    import mcp_deter as MD
    monkeypatch.setattr(MD, "is_test", lambda c: True)
    with pytest.raises(RuntimeError, match="演练"):
        MTR.transfers_sync_prepare(ctx, {})
    assert MTR.transfers_list(ctx, {})["共"] == 2                     # 只读照样能用


def test_tools_registered():
    names = {t.name for t in MT.build_tools()}
    assert {"transfers_list", "transfer_get", "transfers_action_prepare", "transfers_sync_prepare"} <= names
