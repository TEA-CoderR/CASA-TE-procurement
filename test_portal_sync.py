"""门店端「Arrivi」和订单跟踪对接（2026-12-02 门店第 1 阶段）：在途门店单发给门店、门店登记的收货写回订单跟踪"""
from datetime import date

import pytest

import booking_api as BA
import order_tracking as OT
import portal_sync as PS
from test_booking_api import FakeSession

TODAY = date(2026, 12, 2)


@pytest.fixture(autouse=True)
def _cred(monkeypatch, tmp_path):
    monkeypatch.setenv("CASATE_CRED_DIR", str(tmp_path / "cred"))
    BA.set_token("k" * 40)


def _store(tmp_path):
    st = OT.Store(str(tmp_path / "trk"), me="T").reload()
    a = st.add({"date": "2026-11-25", "store": "3", "supplier": "MEGA CASH", "amount": 812.4, "confirmed": "2026-11-26"})
    b = st.add({"date": "2026-11-27", "store": "3", "supplier": "MELONI", "amount": 1264.9})
    c = st.add({"date": "2026-11-20", "store": "2", "supplier": "BAMA", "amount": 50, "arrived": "2026-11-24"})
    d = st.add({"date": "2026-11-27", "store": "BMS", "supplier": "GROUP", "amount": 9000})
    return st, a, b, c, d


def _lines():
    """订单明细缓存（order_record.Index 的 data）：文件 → 门店号 → 行"""
    return {"F/mega.xlsx": {"lines": {"3": [
        {"ean": "8001090621931", "code": "DA0401", "desc": "DASH POWER PODS", "colli": 4, "pack": 3},
        {"ean": "8001480700993", "code": "SV0110", "desc": "SVELTO LIMONE", "colli": 6, "pack": 12},
        {"ean": "", "code": "X1", "desc": "TYPO", "colli": 60000, "pack": 1},          # 明显错了：不发
        {"ean": "8000000000000", "code": "", "desc": "ZERO", "colli": 0, "pack": 1},
    ], "2": [{"ean": "1", "code": "", "desc": "ALTRO NEGOZIO", "colli": 2, "pack": 1}]}}}


def test_snapshot_only_open_store_orders_with_their_own_lines(tmp_path):
    st, a, b, c, d = _store(tmp_path)
    transit = {"orders": {a: {"file": "F/mega.xlsx", "path": "x"}, b: {"file": None}}}
    orders, skipped = PS.build_snapshot(OT.rows(st, TODAY), transit, _lines(), today=TODAY)
    by = {o["extId"]: o for o in orders}
    assert set(by) == {a, b}                         # 到货的、BMS 的不发
    assert by[a]["entityCode"] == 3 and by[a]["status"] == "confirmed" and by[a]["amount"] == 812.4
    assert [x["name"] for x in by[a]["lines"]] == ["DASH POWER PODS", "SVELTO LIMONE"]
    assert by[a]["lines"][0] == {"ean": "8001090621931", "code": "DA0401", "name": "DASH POWER PODS", "boxes": 4, "pack": 3}
    assert by[b]["lines"] == [] and by[b]["orderedOn"] == "2026-11-27"
    assert len(skipped) == 1 and "60000" in skipped[0]


def test_publish_sends_snapshot_with_cursor_and_never_an_accidental_empty_one(tmp_path):
    import commands as CMD
    st, a, b, *_ = _store(tmp_path)
    settings = {"portal_sync": {"cursor": 7}}
    s = FakeSession({("PUT", "/api/erp/store-orders"): (200, {"written": 2, "closed": 1})})
    res = CMD.portal_publish_orders(settings, OT.rows(st, TODAY), {"orders": {}}, session=s, log=lambda *_: None)
    assert res["written"] == 2 and res["closed"] == 1
    body = s.calls[0][3]
    assert body["seen"] == 7 and body["allowEmpty"] is False and len(body["orders"]) == 2
    # Order tracking not read (no rows): nothing is sent, the platform keeps its orders.
    s2 = FakeSession({})
    assert CMD.portal_publish_orders(settings, [], {}, session=s2)["sent"] is False and not s2.calls


def _rc(i, oid, result, **kw):
    return dict({"id": i, "extId": oid, "entityCode": 3, "supplier": "MEGA CASH", "result": result, "ddt": None,
                 "reason": None, "note": None, "byName": "Marco", "at": "2026-12-02T09:30:00.000Z",
                 "lines": [{"ean": "1", "code": "A", "name": "DASH", "ordered": 4, "got": 4},
                           {"ean": "2", "code": "B", "name": "SVELTO", "ordered": 6, "got": 6}]}, **kw)


def test_store_receipts_become_order_tracking_receipts_once(tmp_path):
    import commands as CMD
    st, a, b, *_ = _store(tmp_path)
    partial = _rc(11, a, "partial", ddt="4471", lines=[{"ean": "1", "code": "A", "name": "DASH", "ordered": 4, "got": 4},
                                                       {"ean": "2", "code": "B", "name": "SVELTO", "ordered": 6, "got": 2}])
    refused = _rc(12, b, "refused", reason="damaged", note="Cartoni bagnati", supplier="MELONI")
    ghost = _rc(13, "o-deleted", "full")
    s = FakeSession({("GET", "/api/erp/store-receipts"): (200, {"receipts": [partial, refused, ghost], "next": 13})})
    settings = {"portal_sync": {"cursor": 0}}
    res = CMD.portal_pull_receipts(settings, st, session=s, log=lambda *_: None)
    assert res["receipts"] == 2 and settings["portal_sync"]["cursor"] == 13
    assert [rc["id"] for rc, _why in res["skipped"]] == [13]
    st.reload()
    oa, ob = st.orders[a], st.orders[b]
    assert OT.status(oa) == "partial" and "缺 1 个商品" in oa["note"]
    e = oa["receipts"][-1]
    assert e["by"] == "Marco（门店）" and e["pc"] == "negozio" and e["ddt"] == "4471" and e["portal_id"] == 11
    assert e["lines"][1] == {"ean": "2", "code": "B", "desc": "SVELTO", "ordered": 6, "got": 2}
    assert OT.status(ob) == "stuck" and ob["note"] == "拒收 · 包装破损 · Cartoni bagnati"

    # The same receipts again (another computer, or the cursor was lost): nothing is written twice.
    settings["portal_sync"]["cursor"] = 0
    again = CMD.portal_pull_receipts(settings, st, session=s, log=lambda *_: None)
    assert again["receipts"] == 0 and len(st.reload().orders[a]["receipts"]) == 1


def test_two_receipts_of_one_order_in_one_round_stack_up(tmp_path):
    st, a, *_ = _store(tmp_path)
    first = _rc(21, a, "partial", lines=[{"ean": "1", "code": "A", "name": "DASH", "ordered": 4, "got": 1}])
    second = _rc(22, a, "full")
    ch, skipped = PS.changes_for(st, [first, second])
    assert not skipped and len(ch) == 1
    oid, f, rcs = ch[0]
    assert [r["id"] for r in rcs] == [21, 22]
    assert [e["portal_id"] for e in f["receipts"]] == [21, 22]
    assert f["arrived"] and f["state"] is None          # the later one decides: everything arrived


def test_record_reason_and_time():
    rec = PS.record_of(_rc(1, "x", "refused", reason="no_ddt"))
    assert rec["reason"] == "没有送货单（DDT）" and rec["by"] == "Marco（门店）"
    assert len(rec["at"]) == 16 and rec["at"].startswith("2026-12-02")
    assert PS.record_of(_rc(1, "x", "full", reason="damaged"))["reason"] == ""
