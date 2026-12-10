"""SELL OUT 第 ② ③ 步：采销动作的记录、订货时默认不订的行、调货建议、圣诞旺季的界限"""
import math
from datetime import date

import bal_actions as BA
import sellout as SO


def _book(tmp_path, me="anna", host="PC1"):
    return BA.Book(str(tmp_path / BA.DIR), me=me, host=host).reload()


def test_set_end_extend_undo_and_all_computers_merged(tmp_path):
    a = _book(tmp_path)
    undo = a.set_many([{"store": 1, "sup": 418, "sup_name": "SAIS SRL", "action": "stop", "bal": -0.12, "chg": -5000,
                        "lv": "over2"}], date(2027, 1, 4), today=date(2026, 12, 5))
    # 另一台电脑、另一个人读得到
    b = _book(tmp_path, me="marco", host="PC2")
    assert [x["sup_name"] for x in b.active()] == ["SAIS SRL"]
    rec = b.find(1, 418)
    assert rec["action"] == "stop" and rec["until"] == "2027-01-04" and rec["by"] == "anna"
    assert b.by_store()[1][418]["id"] == rec["id"]
    assert not b.due(date(2027, 1, 3)) and b.due(date(2027, 1, 4))
    # 同一家店同一家供应商再设：旧的解除、换成新的；撤销 → 回到原来的
    u2 = b.set_many([{"store": 1, "sup": 418, "sup_name": "SAIS SRL", "action": "urgent"}], date(2027, 2, 1))
    a.reload()
    assert [x["action"] for x in a.active()] == ["urgent"]
    b.undo(u2)
    a.reload()
    assert [(x["action"], x["id"]) for x in a.active()] == [("stop", rec["id"])]
    # 延长、解除、撤销解除
    e = a.extend_many([rec["id"]], date(2027, 2, 15))
    assert a.find(1, 418)["until"] == "2027-02-15"
    a.undo(e)
    assert a.find(1, 418)["until"] == "2027-01-04"
    ed = a.end_many([rec["id"]])
    assert a.find(1, 418) is None and b.reload().active() == []
    a.undo(ed)
    assert a.find(1, 418) is not None
    a.undo(undo)                                   # 撤销最早那次新设：没有了
    assert a.reload().active() == []


def test_no_tracking_folder_cannot_write(tmp_path):
    bk = BA.load({"tracking": {"folder": str(tmp_path / "nope")}})
    assert bk.folder is None and bk.active() == []
    try:
        bk.set_many([{"store": 1, "sup": 1, "action": "stop"}], date(2027, 1, 1))
    except RuntimeError:
        pass
    else:
        raise AssertionError("没有订单跟踪文件夹也写了")


def test_held_rows_keep_urgent_only_for_hold_actions():
    items = [{"row": 5, "code": "100", "db_code": "100"}, {"row": 6, "code": "101", "db_code": "101"},
             {"row": 7, "code": "102", "db_code": "102"}, {"row": 8, "code": "103", "db_code": "103"},
             {"row": 9, "code": "104", "db_code": "104"}]
    lines = {5: 2, 6: 1, 7: 3, 8: 1}                   # 第 9 行本来就不订
    dem = {"100": {"sup": 418, "urgent": False}, "101": {"sup": 418, "urgent": True},
           "102": {"sup": 566, "urgent": False}, "103": {"sup": 999, "urgent": False}, "104": {"sup": 418}}
    acts = {418: {"sup": 418, "action": "stop"}, 566: {"sup": 566, "action": "watch"}}
    held = BA.held_rows(items, lines, dem, acts, lambda d: d.get("urgent"))
    assert set(held) == {5}                             # 紧急的（6）留着；留意断货（566）、没动作的（999）不动
    assert set(BA.pair_acts(items, dem, acts)) == {418, 566}
    assert BA.held_rows(items, lines, dem, {}, lambda d: False) == {}


def test_held_rows_use_real_urgency_rule():
    import store_orders as S
    items = [{"row": 1, "code": "1", "db_code": "1"}, {"row": 2, "code": "2", "db_code": "2"}]
    dem = {"1": {"sup": 7, "daily": 1.0, "inv": 2, "transit": 0},          # 够卖 2 天：紧急
           "2": {"sup": 7, "daily": 1.0, "inv": 40, "transit": 0}}         # 够卖 40 天：不紧急
    held = BA.held_rows(items, {1: 1, 2: 1}, dem, {7: {"sup": 7, "action": "urgent"}}, S.is_urgent)
    assert set(held) == {2}


def test_candidates_one_store_and_per_store():
    one = [{"key": 418, "name": "SAIS", "bal": -0.1, "bal_lv": "over2", "bal_chg": -900},
           {"key": 566, "name": "MELONI", "bal": 0.01, "bal_lv": "ok", "bal_chg": 10},
           {"key": 876, "name": "MEGA", "bal": 0.1, "bal_lv": "under2", "bal_chg": 500}]
    c = BA.candidates(one, (3,))
    assert [(x["store"], x["sup"], x["action"]) for x in c] == [(3, 418, "stop"), (3, 876, "watch")]
    multi = [{"key": 418, "name": "SAIS", "bal_lv": "multi",
              "per_bal": {1: (-0.05, "over1", -300), 2: (0.0, "ok", 0), 3: (-0.2, "over2", -2000)}}]
    c = BA.candidates(multi, (0, 1, 2, 3))
    assert [(x["store"], x["action"]) for x in c] == [(3, "stop"), (1, "urgent")]


def _row(code, sup, price, per):
    sq = sum(x.get("sq", 0) for x in per.values())
    return {"code": code, "ean": "80" + code, "name": f"ART {code}", "sup": sup, "sup_name": "SAIS",
            "sq": sq, "cost": sq * price, "pq": 0, "pv": 0, "per": per}


def test_transfer_suggestions_from_overstocked_store_to_short_store():
    # 90 天：FOIANO（1）卖 9 件、库存 60 → 够卖 600 天；MARLIA（2）卖 90 件、库存 2 → 够卖 2 天
    r = _row("1", 418, 5.0, {1: {"stock": 60, "sq": 9}, 2: {"stock": 2, "sq": 90}, 3: {"stock": 20, "sq": 30}})
    out = BA.transfer_suggestions([r], 90, (0, 1, 2, 3), donors={(1, 418)})
    assert len(out) == 1
    x = out[0]
    # 调出店留 45 天：60 − 0.1 × 45 = 55.5 → 55 件可调；调入店补到 30 天：1 × 30 − 2 = 28 件
    assert (x["frm"], x["to"], x["qty"]) == (1, 2, 28)
    assert math.isclose(x["value"], 140.0) and math.isclose(x["to_days"], 2.0)
    # 不是压货的店 × 供应商不调出；货值太小不调
    assert BA.transfer_suggestions([r], 90, (1, 2, 3), donors={(3, 418)}) == []
    cheap = _row("2", 418, 0.2, {1: {"stock": 60, "sq": 9}, 2: {"stock": 2, "sq": 90}})
    assert BA.transfer_suggestions([cheap], 90, (1, 2), donors=None) == []
    # 卖得太慢的店（14 天卖不到 1 件）不算缺货
    slow = _row("3", 418, 5.0, {1: {"stock": 60, "sq": 9}, 2: {"stock": 0, "sq": 5}})
    assert BA.transfer_suggestions([slow], 90, (1, 2), donors=None) == []


def test_transfer_suggestions_split_spare_and_export(tmp_path):
    r = _row("1", 418, 5.0, {1: {"stock": 40, "sq": 0}, 2: {"stock": 0, "sq": 90}, 3: {"stock": 1, "sq": 45}})
    out = BA.transfer_suggestions([r], 90, (1, 2, 3))
    # 调出店至少留三分之一（40 → 留 13.3，可调 26）：最缺的（MARLIA 0 天）先要 30 件，只给得出 26，S.FILIPPO 没了
    assert [(x["to"], x["qty"]) for x in out] == [(2, 26)]
    assert out[0]["frm_days"] == math.inf
    # 一件没卖过、只有 2 件：留 1 件，不搬空
    two = _row("9", 418, 50.0, {1: {"stock": 2, "sq": 0}, 2: {"stock": 0, "sq": 90}})
    assert [x["qty"] for x in BA.transfer_suggestions([two], 90, (1, 2))] == [1]
    one = _row("8", 418, 50.0, {1: {"stock": 1, "sq": 0}, 2: {"stock": 0, "sq": 90}})
    assert BA.transfer_suggestions([one], 90, (1, 2)) == []
    p = BA.export_transfers(out, str(tmp_path / "t.xlsx"), SO.NAMES, "01/09/2026 – 29/11/2026")
    import openpyxl
    wb = openpyxl.load_workbook(p)
    assert wb.sheetnames[0] == "Trasferimenti" and "FOIANO" in wb.sheetnames


def test_peak_season_relaxes_overstock_side_only():
    assert SO.is_peak(date(2026, 12, 4)) and SO.is_peak(date(2026, 10, 15)) and not SO.is_peak(date(2026, 10, 14))
    assert not SO.is_peak(date(2027, 1, 10))
    assert SO.bal_level(-0.04, 1000) == "over1"
    assert SO.bal_level(-0.04, 1000, peak=True) == "ok"
    assert SO.bal_level(-0.10, 1000, peak=True) == "over1"
    assert SO.bal_level(-0.13, 1000, peak=True) == "over2"
    assert SO.bal_level(0.05, 1000, peak=True) == "under1"           # 库存减少那边不变
    r = {"key": 418, "name": "SAIS", "pv": 10400.0, "cost": 10000.0, "sv": 10000.0, "pq": 1, "diff_rate": 0.0}
    SO.balance(dict(r), "sup", (3,), date(2026, 9, 6), date(2026, 12, 4))
    a = SO.balance(dict(r), "sup", (3,), date(2026, 9, 6), date(2026, 12, 4))
    b = SO.balance(dict(r), "sup", (3,), date(2026, 3, 1), date(2026, 5, 29))
    assert a["bal_lv"] == "ok" and b["bal_lv"] == "over1"


def test_fill_suppliers_from_product_table(monkeypatch):
    import pandas as pd
    import store_orders as S
    asked = []

    def fake(sql, eng, params=()):
        asked.append(params)
        return pd.DataFrame({"CodArticolo": [100, 101], "IDFornitore": [418, None]})
    monkeypatch.setattr(pd, "read_sql", fake)
    dem = {1: {"100": {"daily": 1}, "101": {"daily": 1}, "102": {"daily": 1, "sup": 7}}, "_missing": []}
    n = S.fill_suppliers(type("DB", (), {"engine": None})(), dem)
    assert n == 1 and dem[1]["100"]["sup"] == 418 and "sup" not in dem[1]["101"] and dem[1]["102"]["sup"] == 7
    assert asked == [(100, 101)]
