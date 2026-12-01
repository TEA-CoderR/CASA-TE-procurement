"""门店扫码枪往期订货反馈：比价结果 → 写回平台的每个商品（store_feedback）"""
import sys
import types
from datetime import datetime

if "win32com" not in sys.modules:                 # utils 一 import 就要（云端没有 Excel）
    w = types.ModuleType("win32com"); c = types.ModuleType("win32com.client"); w.client = c
    sys.modules["win32com"] = w; sys.modules["win32com.client"] = c

import store_feedback as SF  # noqa: E402


def _summary():
    rows = [
        {"row": 1, "ean": "8001", "qty": 2, "packs": {"MEL.xlsx": 6}, "prices": {"MEL.xlsx": 1.0}},
        {"row": 2, "ean": "8002", "qty": 1, "prices": {"MEL.xlsx": None}},
        {"row": 3, "ean": "8003", "qty": 3, "prices": {"MEL.xlsx": 2.0, "PET.xlsx": 1.5}},
        {"row": 4, "ean": "8004", "qty": 1, "prices": {}},
        {"row": 5, "ean": "8005", "qty": 4, "packs": {"PET.xlsx": 12}, "colli": {"PET.xlsx": 2}, "prices": {"PET.xlsx": 1.0}},
        {"row": 6, "ean": "0009", "qty": 1, "packs": {"PET.xlsx": 3}, "prices": {"PET.xlsx": 1.0}},
    ]
    return {"ok": True, "history_id": "20261123_101500", "main_file": "确认订单_FOIANO_1123.xlsx",
            "missing_items": [{"row": 2, "reason": "没有任何报价"}, {"row": 3, "reason": "只有被排除的供应商有报价"}],
            "transfers": [{"ean": "8004", "from": 2, "pieces": 6}],
            "state": {"rows": rows, "assignment": {"1": "MEL.xlsx", "5": "PET.xlsx", "6": "PET.xlsx"},
                      "labels": {"MEL.xlsx": "MELONI", "PET.xlsx": "PETRILLO"}}}


def test_results_by_ean():
    r = SF.results_by_ean(_summary())
    assert r["8001"] == {"status": "ordered", "supplier": "MELONI", "pieces": 12, "why": "", "name": "", "added": False}
    assert r["8002"]["status"] == "missing" and "Nessun grossista" in r["8002"]["why"]
    assert r["8003"]["why"].startswith("Lo aveva solo")
    assert r["8004"]["status"] == "transfer" and "MARLIA" in r["8004"]["why"]
    assert r["8005"]["pieces"] == 24                    # 按这家箱规：2 箱 × 12
    assert r["9"]["supplier"] == "PETRILLO"             # 条码前导 0 不算


def test_merge_keeps_check_result_and_follows_substitute():
    fb = {"lines": {"8001": {"boxes": 2}, "7777": {"boxes": 1, "subEan": "8005", "subName": "NUOVO"},
                    "8006": {"boxes": 0, "note": "Non ordinato: scorta per ~90 giorni"},
                    "8002": {"boxes": 1, "status": "ordered", "supplier": "OLD"}}}
    asked = {"8001": 2, "7777": 1, "8006": 3, "8002": 1, "9999": 0}
    out = SF.merge(fb, asked, SF.results_by_ean(_summary()), "2026-11-23T09:15:00+00:00", "20261123_101500")
    L = out["lines"]
    assert set(L) == {"8001", "7777", "8006", "8002"}
    assert L["8001"]["status"] == "ordered" and L["8001"]["supplier"] == "MELONI"
    assert L["7777"]["supplier"] == "PETRILLO" and L["7777"]["subName"] == "NUOVO"
    assert L["8006"] == {"boxes": 0, "note": "Non ordinato: scorta per ~90 giorni", "status": "skipped"}
    assert L["8002"]["status"] == "missing" and "supplier" not in L["8002"]      # 上次写的旧结果不留
    assert out["orderedAt"].startswith("2026-11-23") and out["run"] == "20261123_101500"


def test_pick_list_only_the_list_used_by_this_comparison():
    run_at = datetime(2026, 11, 23, 10, 15)
    checked = {"id": 1, "entityCode": 1, "week": "2026-11-22", "feedback": {"lines": {}},
               "feedbackAt": "2026-11-23T08:00:00Z"}
    assert SF.pick_list([checked], 1, run_at, "20261123_101500")["id"] == 1
    assert SF.pick_list([checked], 2, run_at, "20261123_101500") is None
    # 检查写回在这次比价以后（打开以前的历史记录改分配）→ 不写
    assert SF.pick_list([checked], 1, datetime(2026, 11, 20), "20261120_090000") is None
    # 已经有比价结果：同一次 / 更新的一次可以，以前的一次不行
    done = dict(checked, feedback={"lines": {}, "run": "20261123_101500"}, feedbackAt="2026-11-24T08:00:00Z")
    assert SF.pick_list([done], 1, run_at, "20261123_101500")["id"] == 1
    assert SF.pick_list([done], 1, datetime(2026, 11, 24, 9), "20261124_090000")["id"] == 1
    assert SF.pick_list([done], 1, datetime(2026, 11, 22), "20261122_090000") is None
    assert SF.pick_list([dict(checked, feedback=None)], 1, run_at, "20261123_101500") is None


def test_publish_sends_merged_feedback(monkeypatch):
    import booking_api as BA
    import scanner_catalog as SC
    sent = []
    monkeypatch.setattr(BA, "ready", lambda s: True)
    monkeypatch.setattr(SC, "store_lists", lambda s, week=None, session=None: {"lists": [
        {"id": 7, "entityCode": 1, "week": "2026-11-22", "feedbackAt": "2026-11-23T08:00:00Z",
         "feedback": {"lines": {"8001": {"boxes": 2}}}, "lines": [{"ean": "8001", "boxes": 2}, {"ean": "8002", "boxes": 1}]}]})
    monkeypatch.setattr(SC, "send_feedback", lambda s, i, fb, session=None: sent.append((i, fb)))
    n = SF.publish({}, _summary(), log=lambda *a: None)
    assert sent[0][0] == 7 and n == len(sent[0][1]["lines"])
    assert sent[0][1]["lines"]["8002"]["status"] == "missing"
    assert SF.publish({}, dict(_summary(), main_file="ORDINE.xlsx"), log=lambda *a: None) == 0


def test_check_feedback_names_the_substitute():
    rows = [{"store": 1, "ean": "8005", "name": "NUOVO", "fbox": 2, "repl": {"old_ean": "7777", "old_name": "VECCHIO"}}]
    fb = SC_feedback(rows)
    assert fb["lines"]["7777"]["subEan"] == "8005" and fb["lines"]["7777"]["subName"] == "NUOVO"


def SC_feedback(rows):
    import scanner_catalog as SC
    return SC.feedback_for({"7777": 1}, rows)


def test_office_lines_are_the_real_order():
    s = _summary()
    for r in s["state"]["rows"]:
        r["articolo"] = "ART " + r["ean"]
    L = SF.office_lines(s)
    assert set(L) == {"8001", "8002", "8003", "8004", "8005", "9"}
    assert L["8001"] == {"name": "ART 8001", "boxes": 2, "status": "ordered", "supplier": "MELONI", "pieces": 12}
    assert L["8002"]["status"] == "missing" and L["8002"]["boxes"] == 1 and "Nessun grossista" in L["8002"]["why"]
    assert L["8004"]["status"] == "transfer"


def test_publish_without_scanner_list_sends_the_real_order(monkeypatch):
    import booking_api as BA
    import scanner_catalog as SC
    sent, office = [], []
    monkeypatch.setattr(BA, "ready", lambda s: True)
    # FOIANO saved some scans, but the list was not used (no feedback from the check) → only the real order
    monkeypatch.setattr(SC, "store_lists", lambda s, week=None, session=None: {"lists": [
        {"id": 7, "entityCode": 1, "week": "2026-11-22", "feedback": None, "lines": [{"ean": "555", "boxes": 4}]}]})
    monkeypatch.setattr(SC, "send_feedback", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(SC, "send_office_order", lambda s, store, at, fb, session=None: office.append((store, at, fb)) or {"skipped": None})
    n = SF.publish({}, _summary(), log=lambda *a: None)
    assert n == 6 and not sent
    store, at, fb = office[0]
    assert store == 1 and at.startswith("2026-11-23") and fb["source"] == "office" and fb["run"] == "20261123_101500"
    assert "555" not in fb["lines"] and fb["lines"]["8002"]["status"] == "missing"
    # the platform says that week's scanner list was used → nothing written
    monkeypatch.setattr(SC, "send_office_order", lambda *a, **k: {"skipped": "list"})
    assert SF.publish({}, _summary(), log=lambda *a: None) == 0


def test_merge_finds_result_by_order_barcode():
    """清单上的条码和订单上的不一样（同一个商品另一个条码）：按 orderEan 找比价结果，没订到也写清楚"""
    fb = {"lines": {"5000204238242": {"boxes": 1, "orderEan": "8002"}}}
    out = SF.merge(fb, {"5000204238242": 1}, SF.results_by_ean(_summary()), "2026-11-30T09:00:00+00:00")
    ln = out["lines"]["5000204238242"]
    assert ln["status"] == "missing" and "Nessun grossista" in ln["why"]


def _smarco():
    """2026-11-29 S.MARCO：清单上的条码是同一个商品的另一个（检查时旧程序写回了 0 箱 + Non ordinato），
    一个清单行没有名字（采购部加的），订单上还有采购部给门店加的商品"""
    rows = [
        {"row": 1, "ean": "8001", "articolo": "DASH", "qty": 2, "packs": {"MEL.xlsx": 6}, "prices": {"MEL.xlsx": 1.0}},
        {"row": 70, "ean": "8059147053044", "articolo": "CHICCO BABY BAGNO 500 PROT.DELICAT", "qty": 1,
         "prices": {"MEL.xlsx": None}},
        {"row": 132, "ean": "8720182540614", "articolo": "SUNSILK BALSAMO RICCI ML.200", "qty": 1,
         "prices": {"MEL.xlsx": None}},
        {"row": 147, "ean": "8720181022494", "articolo": "BAGNO DOVE 750ML", "qty": 12.0, "pieces": 12.0,
         "packs": {"GRI.xlsx": 12.0}, "colli": {"GRI.xlsx": 1}, "prices": {"GRI.xlsx": 2.6}, "added": "GRI.xlsx"},
    ]
    return {"ok": True, "history_id": "20261129_125336", "main_file": "确认订单_S.MARCO_20261129_1251.xlsx",
            "missing_items": [{"row": 70, "reason": "没有任何报价"}, {"row": 132, "reason": "没有任何报价"}],
            "state": {"rows": rows, "assignment": {"1": "MEL.xlsx", "147": "GRI.xlsx"},
                      "labels": {"MEL.xlsx": "MELONI", "GRI.xlsx": "NEW GRIECO"}}}


def test_merge_alias_names_and_added_items():
    s = _smarco()
    fb = {"lines": {"8001": {"boxes": 2}, "8058664138333": {"boxes": 0, "note": "Non ordinato"},
                    "8720182540614": {"boxes": 1}}}
    asked = {"8001": 2, "8058664138333": 1, "8720182540614": 1}
    res = SF.results_by_ean(s)
    lost, spare = SF.unmatched(asked, fb, res)
    assert lost == ["8058664138333"] and spare == ["8059147053044"]       # 采购部加的 Dove 不拿来对
    out = SF.merge(fb, asked, res, "2026-11-29T12:00:00+00:00", "20261129_125336",
                   aliases={"8058664138333": "8059147053044"}, order=SF.order_boxes(s))
    L = out["lines"]
    chicco = L["8058664138333"]
    assert chicco["boxes"] == 1 and chicco["status"] == "missing" and "Nessun grossista" in chicco["why"]
    assert "note" not in chicco and chicco["orderEan"] == "8059147053044"
    assert chicco["name"].startswith("CHICCO BABY BAGNO")                  # 和电脑上订单的名字一样
    assert L["8720182540614"]["name"] == "SUNSILK BALSAMO RICCI ML.200"    # 清单行没名字也有
    assert L["8001"]["name"] == "DASH" and L["8001"]["status"] == "ordered"
    dove = L["8720181022494"]
    assert dove["added"] is True and dove["boxes"] == 1 and dove["supplier"] == "NEW GRIECO" and dove["name"] == "BAGNO DOVE 750ML"
    assert set(L) == {"8001", "8058664138333", "8720182540614", "8720181022494"}   # 电脑上的订单一个不少


def test_merge_keeps_store_name_for_substitute():
    fb = {"lines": {"7777": {"boxes": 1, "subEan": "8001", "subName": "DASH"}}}
    out = SF.merge(fb, {"7777": 1}, SF.results_by_ean(_smarco()), "2026-11-29T12:00:00+00:00")
    assert "name" not in out["lines"]["7777"] and out["lines"]["7777"]["status"] == "ordered"


def test_match_aliases_by_product_code(monkeypatch):
    import reorder_service as R
    monkeypatch.setattr(R, "make_db", lambda *a, **k: object())
    monkeypatch.setattr(R, "codes_from_eans", lambda db, eans: {"8058664138333": "84781", "8059147053044": "84781",
                                                                "5000204238242": "185771"})
    m = SF.match_aliases({}, ["8058664138333", "5000204238242"], ["8059147053044"], log=lambda *a: None)
    assert m == {"8058664138333": "8059147053044"}

    def boom(*a, **k):
        raise RuntimeError("Lost connection")
    monkeypatch.setattr(R, "codes_from_eans", boom)
    logs = []
    assert SF.match_aliases({}, ["1"], ["2"], log=logs.append) == {} and "数据库没查成" in logs[0]


def test_republish_office_order_stays_office(monkeypatch):
    """这周按实际订单写的（source office）：修改分配再推还是走实际订单，不当成扫码枪清单来合"""
    import booking_api as BA
    import scanner_catalog as SC
    sent, office = [], []
    monkeypatch.setattr(BA, "ready", lambda s: True)
    monkeypatch.setattr(SC, "store_lists", lambda s, week=None, session=None: {"lists": [
        {"id": 7, "entityCode": 1, "week": "2026-11-22", "feedbackAt": "2026-11-23T10:00:00Z",
         "feedback": {"source": "office", "run": "20261123_101500", "lines": {"8001": {"boxes": 2, "name": "A"}}},
         "lines": [{"ean": "555", "boxes": 4}]}]})
    monkeypatch.setattr(SC, "send_feedback", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(SC, "send_office_order", lambda s, store, at, fb, session=None: office.append(fb) or {"skipped": None})
    assert SF.publish({}, _summary(), log=lambda *a: None) == 6
    assert not sent and office[0]["source"] == "office"
    assert "555" not in office[0]["lines"] and not any(v.get("added") for v in office[0]["lines"].values())
