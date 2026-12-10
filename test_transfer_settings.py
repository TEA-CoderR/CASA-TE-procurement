"""调货设置（2026-12-10）：调货建议的参数、调货单规则、订货时的调货都能在一个地方改；MCP 两步"""
import os
import sys
from datetime import date, timedelta

import pytest

import bal_actions as BA
import transfer_flow as TF


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    import commands as C
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    yield
    TF.configure({})


def _row(code, sup, price, per):
    sq = sum(x.get("sq", 0) for x in per.values())
    return {"code": code, "ean": "80" + code, "name": f"ART {code}", "sup": sup, "sup_name": "S",
            "sq": sq, "cost": sq * price, "pq": 0, "pv": 0, "per": per}


def test_suggest_params_change_result():
    r = _row("1", 7, 5.0, {1: {"stock": 40, "sq": 0}, 2: {"stock": 0, "sq": 90}})
    assert [x["qty"] for x in BA.transfer_suggestions([r], 90, (1, 2))] == [26]          # 默认留 1/3
    st = {"transfer_flow": {"suggest": {"keep_share": 0.5, "fill_days": 20}}}
    p = BA.suggest_params(st)
    assert p["keep_share"] == 0.5 and p["donor_days"] == BA.DONOR_DAYS
    assert [x["qty"] for x in BA.transfer_suggestions([r], 90, (1, 2), params=p)] == [20]
    assert BA.suggest_params({"transfer_flow": {"suggest": {"keep_share": 3, "need_days": "x"}}}) == BA.suggest_defaults()


def test_apply_and_rules_used_for_overdue():
    import commands as C
    st = {}
    after = C.transfer_settings_apply(st, {"no_out": [1, 3], "rules": {"late_pick": 9, "min_sheet": 80},
                                           "suggest": {"keep_min": 2}, "ws_transfer": {"enabled": True}})
    assert after["no_out"] == [1, 3] and after["rules"]["late_pick"] == 9 and after["rules"]["min_sheet"] == 80.0
    assert after["suggest"]["keep_min"] == 2 and after["ws_transfer"]["enabled"] is True
    assert st["transfer_flow"]["rules"] == {"late_pick": 9, "min_sheet": 80.0}
    t = {"state": "approved", "approved": (date.today() - timedelta(days=7)).isoformat(), "received": None,
         "picked": None, "ddt": None, "lines": []}
    assert TF.LATE_PICK == 9 and TF.overdue(t) is None
    t["approved"] = (date.today() - timedelta(days=10)).isoformat()
    assert TF.overdue(t)
    with pytest.raises(ValueError):
        C.transfer_settings_apply(st, {"suggest": {"keep_share": 2}})


def test_mcp_settings(tmp_path, monkeypatch):
    import mcp_transfer as MTR
    import mcp_tools as MT
    import settings as ST
    saved = {}
    monkeypatch.setattr(ST, "save_settings", lambda s: saved.update(s))
    ctx = {"settings": {"tracking": {"folder": str(tmp_path)}}}
    g = MTR.transfer_settings_get(ctx, {})
    assert g["设置"]["no_out"] == [1]
    prev = MTR.transfer_settings_prepare(ctx, {"suggest": {"keep_days": 60}})
    assert prev["改动"]["suggest"]["改成"]["keep_days"] == 60 and "transfer_flow" not in ctx["settings"]
    MT.apply_change(ctx, {"ticket": prev["确认号"]})
    assert ctx["settings"]["transfer_flow"]["suggest"]["keep_days"] == 60 and saved
    assert MTR.transfer_settings_prepare(ctx, {"suggest": {"keep_days": 60}}) == {"结果": "和现在一样，不用改"}


def test_settings_dialog_roundtrip(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    import store_transfer_dialog as D
    st = {"transfer_flow": {"no_out": [1], "suggest": {"keep_share": 0.25}}}
    d = D.TransferSettingsDialog(None, st)
    v = d.values()
    assert v["no_out"] == [1] and v["suggest"]["keep_share"] == 0.25 and v["rules"]["late_pick"] == 5
    d.sg["keep_days"].setValue(50)
    d._ok()
    assert st["transfer_flow"]["suggest"]["keep_days"] == 50 and "transfer" in st["store_orders"]
