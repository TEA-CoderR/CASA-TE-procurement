"""门店端第 2 期（2026-12-08）：订单号发给门店、门店约的卸货写回订单、门店手动加的单、收货多记的（照片 / 板 / 箱 / 金额）、
扫码枪商品信息、MCP"""
from datetime import date, datetime

import pytest

import booking_api as BA
import order_tracking as OT
import portal_sync as PS
from test_booking_api import FakeSession

TODAY = date(2026, 12, 8)


@pytest.fixture(autouse=True)
def _cred(monkeypatch, tmp_path):
    import commands as C
    monkeypatch.setenv("CASATE_CRED_DIR", str(tmp_path / "cred"))
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    BA.set_token("k" * 40)


def _st(tmp_path):
    st = OT.Store(str(tmp_path / "trk"), me="T").reload()
    a = st.add({"date": "2026-12-05", "store": "3", "supplier": "MEGA CASH", "amount": 812.4})
    b = st.add({"date": "2026-12-06", "store": "2", "supplier": "MELONI", "amount": 300, "no": "MEL-77"})
    return st, a, b


def test_snapshot_carries_order_number_and_skips_store_added_orders(tmp_path):
    st, a, b = _st(tmp_path)
    m = st.add({"date": "2026-12-06", "store": "2", "supplier": "LOCALE", "portal_ext": "NEG-2-261206-ab"})
    orders, _ = PS.build_snapshot(OT.rows(st, TODAY), {"orders": {}}, {}, today=TODAY)
    by = {o["extId"]: o for o in orders}
    assert m not in by
    assert by[b]["orderNo"] == "MEL-77"
    assert by[a]["orderNo"]                                  # 没写订单号：和发给供应商的订单号一样算


def test_store_bookings_written_on_the_order_once(tmp_path):
    import commands as CMD
    st, a, b = _st(tmp_path)
    bk = {"extId": a, "id": 9, "code": "AB12", "status": "confirmed", "date": "2026-12-10", "time": "07:00",
          "endTime": "13:00", "slot": "am", "carrierName": "MEGA CASH", "pallets": 2, "parcels": 0}
    now = datetime(2026, 12, 8, 10, 0)
    ch = CMD.portal_apply_bookings(st, [bk, {"extId": "o-gone", "id": 1}], now=now, log=lambda *_: None)
    assert [oid for oid, _ in ch] == [a]
    o = st.reload().orders[a]
    assert o["booking"]["date"] == "2026-12-10" and o["booking"]["by"] == "门店" and o["expected"] == "2026-12-10"
    assert CMD.portal_apply_bookings(st, [bk], now=now, log=lambda *_: None) == []      # 没变化不再写


def test_publish_returns_store_bookings(tmp_path):
    import commands as CMD
    st, a, b = _st(tmp_path)
    s = FakeSession({("PUT", "/api/erp/store-orders"): (200, {"written": 2, "closed": 0, "bookings": [{"extId": a}]})})
    res = CMD.portal_publish_orders({"portal_sync": {"cursor": 0}}, OT.rows(st, TODAY), {"orders": {}}, session=s,
                                    log=lambda *_: None)
    assert res["bookings"] == [{"extId": a}]
    assert {o["extId"]: o["orderNo"] for o in s.calls[0][3]["orders"]}[b] == "MEL-77"


def _rc(i, ext, **kw):
    return dict({"id": i, "extId": ext, "entityCode": 2, "supplier": "LOCALE SRL", "result": "full", "ddt": "D1",
                 "reason": None, "note": None, "byName": "Giulia", "at": "2026-12-08T09:30:00.000Z", "lines": [],
                 "manual": False, "orderNo": None, "orderedOn": None}, **kw)


def test_manual_store_order_becomes_a_tracking_order_with_receipt_extras(tmp_path):
    import commands as CMD
    st, a, b = _st(tmp_path)
    rc1 = _rc(31, "NEG-2-261207-ff", manual=True, orderNo="F-881", orderedOn="2026-12-07", pallets=1, colli=12,
              amount=455.5, docType="ddt", hasPhoto=True)
    rc2 = _rc(32, b, pallets=None, colli=4, hasPhoto=True)
    s = FakeSession({("GET", "/api/erp/store-receipts"): (200, {"receipts": [rc1, rc2], "next": 32})})
    settings = {"portal_sync": {"cursor": 0}}
    res = CMD.portal_pull_receipts(settings, st, session=s, log=lambda *_: None)
    assert res["receipts"] == 2
    st.reload()
    made = [o for o in st.orders.values() if o.get("portal_ext") == "NEG-2-261207-ff"]
    assert len(made) == 1
    o = made[0]
    assert o["store"] == "2" and o["supplier"] == "LOCALE SRL" and o["date"] == "2026-12-07" and "F-881" in o["note"]
    e = o["receipts"][-1]
    assert (e["pallets"], e["colli"], e["doc_amount"], e["doc_type"], e["photo"], e["portal_id"]) == (1, 12, 455.5, "ddt", True, 31)
    e2 = st.orders[b]["receipts"][-1]
    assert e2["colli"] == 4 and "pallets" not in e2 and e2["photo"] is True

    # 同一张手动单再来一次收货：认得，不再新建
    settings["portal_sync"]["cursor"] = 32
    s2 = FakeSession({("GET", "/api/erp/store-receipts"): (200, {"receipts": [_rc(33, "NEG-2-261207-ff", manual=True)], "next": 33})})
    CMD.portal_pull_receipts(settings, st, session=s2, log=lambda *_: None)
    assert len([x for x in st.reload().orders.values() if x.get("portal_ext") == "NEG-2-261207-ff"]) == 1


def test_receipt_photo_saved(tmp_path):
    import commands as CMD
    called = {}

    def fake(settings, rid, session=None):
        called["id"] = rid
        return b"\xff\xd8jpeg"
    import portal_sync
    orig = portal_sync.photo
    portal_sync.photo = fake
    try:
        p = CMD.portal_receipt_photo({}, 5, str(tmp_path / "x.jpg"))
        assert open(p, "rb").read() == b"\xff\xd8jpeg" and called["id"] == 5
        portal_sync.photo = lambda *a, **k: None
        assert CMD.portal_receipt_photo({}, 6, str(tmp_path / "y.jpg")) is None
    finally:
        portal_sync.photo = orig


def test_product_row_stock_price_and_promo():
    import product_publish as PP
    cats = {12: "DETERSIVI"}
    r = {"CodBarre": "8001090621931.0", "CodArticolo": 4401.0, "Descrizione": " DASH PODS ", "Categoria": 12,
         "Fornitore": "MEGA", "PrezzoVedi1": 9.9, "PrezzoVediOfferta": 7.5, "PrezzoVediOfferta_inizio": "2026-12-01",
         "PrezzoVediOfferta_fine": "2026-12-20", "G0": 40, "G2": 3, "G3": None}
    row = PP.row_of(r, cats, today=TODAY)
    assert row == ["8001090621931", "4401", "DASH PODS", "DETERSIVI", "MEGA", 9.9, 7.5, "2026-12-20", {"0": 40.0, "2": 3.0}]
    assert PP.row_of(dict(r, PrezzoVediOfferta_fine="2026-12-01"), cats, today=TODAY)[6:8] == [None, None]   # 特价过期
    assert PP.row_of(dict(r, PrezzoVediOfferta=12), cats, today=TODAY)[6] is None                         # 特价比原价贵
    assert PP.row_of(dict(r, CodBarre=""), cats, today=TODAY) is None
    assert PP.row_of(dict(r, G0=0, G2=0, PrezzoVedi1=0), cats, today=TODAY) is None                       # 死商品不发


def test_mcp_portal_tools(tmp_path, monkeypatch):
    import commands as C
    import mcp_portal as MP
    import mcp_tools as MT
    names = {t.name for t in MT.build_tools()}
    assert {"portal_receipt_photo", "portal_order_bookings", "products_publish_prepare"} <= names
    st, a, b = _st(tmp_path)
    st.set(a, {"booking": {"id": 1, "status": "confirmed", "date": "2026-12-10", "slot": "am", "by": "门店"}})
    monkeypatch.setattr(C, "tracking_store", lambda settings, me=None: st.reload())
    r = MP.portal_order_bookings({"settings": {}}, {})
    assert [x["单号"] for x in r["约了卸货的在途单"]] == [a] and r["约了卸货的在途单"][0]["谁约的"] == "门店"
    with pytest.raises(RuntimeError):
        MP.portal_receipt_photo({"settings": {}}, {})
