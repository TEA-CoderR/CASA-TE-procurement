"""门店端第 2 期（2026-12-08）：订单号发给门店、门店约的卸货写回订单、门店手动加的单、收货多记的（照片 / 板 / 箱 / 金额）、
扫码枪商品信息、MCP"""
from datetime import date, datetime, timedelta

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


def test_product_sales_months_per_store(monkeypatch):
    """每家店近 24 个月月销量：前 12 个 = 去年同月，最后一个 = 本月；没卖的店 / 没卖的商品不发；按编号区间查、查询要短"""
    import pandas as pd
    import product_publish as PP
    import reorder_service as R
    asked = []

    def fake(sql, db, params):
        sid = int(sql.split("vendite_list_")[1].split()[0])
        asked.append((sid, (params[1], params[2]), params[-1], params[0], len(sql)))
        data = {1: [(4401, 2026, 12, 3, 3), (4401, 2026, 11, 4, 1), (4401, 2025, 12, 5, 0), (4401, 2024, 12, 9, 0), (77, 2026, 1, 2.5, 0),
                    (4402, 2026, 12, 7, 7)],          # 4402 在区间里但不发 → 丢掉
                2: [(4401, 2026, 11, -0.0, 0), (88, 2026, 12, 0, 0)]}.get(sid, [])
        return pd.DataFrame([{"c": c, "y": y, "m": m, "q": q, "d": d} for c, y, m, q, d in data if params[1] <= c <= params[2]],
                            columns=["c", "y", "m", "q", "d"])
    monkeypatch.setattr(R, "read_sql_retry", fake)
    monkeypatch.setattr(PP, "SALES_SPAN", 100)
    sales, month = PP.read_sales(None, ["4401", "77", "88", "x"], today=TODAY, log=lambda *_: None)
    assert month == "2026-12"
    a = sales["4401"]["1"]["m"]
    assert len(a) == 24 and a[-1] == 3 and a[-2] == 4 and a[11] == 5 and sum(a) == 12   # 2024-12 不在 24 个月里
    assert sales["4401"]["1"]["d30"] == 4                                    # 最近 30 天：本月 3 + 上月 1
    assert sales["77"]["1"]["m"][12] == 2.5 and sales["77"]["1"]["d30"] == 0  # 2026-01 = 第 13 个
    assert "2" not in sales["4401"] and "88" not in sales                    # 一件没卖：不发
    assert "4402" not in sales
    assert {s for s, *_ in asked} == {1, 2, 3, 4, 5}
    assert {r for _, r, *_ in asked} == {(0, 99), (4400, 4499)}               # 77 和 88 一个区间，4401 一个
    assert max(n for *_, n in asked) < 1200                                  # 查询短：VPN 发不出 2 KB 以上的
    assert asked[0][2] == date(2025, 1, 1) and asked[0][3] == TODAY - timedelta(days=30)
    rows = [["1", "4401"], ["2", "99"]]
    PP.add_sales(rows, sales)
    assert rows[0][9] == sales["4401"] and rows[1][9] is None and len(rows[1]) == 10


def test_product_push_falls_back_without_sales(monkeypatch):
    """老平台不认销量（VALIDATION）：去掉第 10 项重发，价格库存照发；别的错照样报"""
    import booking_api as BA
    import product_publish as PP
    sent = []

    def call(settings, method, path, body=None, session=None):
        sent.append(body)
        if "salesMonth" in body:
            raise BA.BookingApiError("VALIDATION", "rows.0: too many items")
        return {"removed": 1}
    monkeypatch.setattr(BA, "_call", call)
    row = ["1", "4401", "DASH", "", "", 9.9, None, None, {"1": 2.0}, {"1": {"m": [0] * 23 + [3], "d30": 3}}]
    res = PP.push({}, [row], None, sales_month="2026-12", log=lambda *_: None)
    assert res["sales"] is False and res["removed"] == 1
    assert len(sent) == 2 and len(sent[1]["rows"][0]) == 9 and "salesMonth" not in sent[1]
    sent.clear()
    monkeypatch.setattr(BA, "_call", lambda *a, **k: sent.append(k.get("body") or a[3]) or {"removed": 0})
    res = PP.push({}, [row], None, sales_month="2026-12", log=lambda *_: None)
    assert res["sales"] is True and sent[0]["salesMonth"] == "2026-12" and len(sent[0]["rows"][0]) == 10

    def boom(*a, **k):
        raise BA.BookingApiError("NETWORK", "giù")
    monkeypatch.setattr(BA, "_call", boom)
    with pytest.raises(BA.BookingApiError):
        PP.push({}, [row], None, sales_month="2026-12", log=lambda *_: None)


def test_product_push_smaller_parts_with_sales(monkeypatch):
    """带销量一段少发一些（平台一次最多 2 MB）；平台不认销量重发时回到大段"""
    import booking_api as BA
    import product_publish as PP
    sent = []
    monkeypatch.setattr(BA, "_call", lambda s, m, p, body=None, session=None: sent.append(body) or {"removed": 0})
    rows = [[str(i), str(i), "X", "", "", 1.0, None, None, {"1": 1}, {str(s): {"m": [1234] * 24, "d30": 1234} for s in range(1, 6)}] for i in range(PP.PART_SALES * 2 + 1)]
    res = PP.push({}, rows, None, sales_month="2026-12", log=lambda *_: None)
    assert res["parts"] == 3 and {b["parts"] for b in sent} == {3}
    assert sum(len(b["rows"]) for b in sent) == len(rows)
    import json
    assert max(len(json.dumps(b)) for b in sent) < 2_000_000


def test_product_push_never_more_than_platform_parts(monkeypatch):
    """商品多了每段自动放大，一次发布不超过平台收的 200 段（2026-12-11：33.9 万商品带销量 227 段，销量被丢掉）"""
    import booking_api as BA
    import product_publish as PP
    sent = []
    monkeypatch.setattr(BA, "_call", lambda s, m, p, body=None, session=None: sent.append(body) or {"removed": 0})
    monkeypatch.setattr(PP, "PART_SALES", 3)
    monkeypatch.setattr(PP, "MAX_PARTS", 10)
    rows = [[str(i), str(i), "X", "", "", 1.0, None, None, {"1": 1}, {"1": {"m": [1] * 24, "d30": 1}}] for i in range(95)]
    res = PP.push({}, rows, None, sales_month="2026-12", log=lambda *_: None)
    assert res["parts"] == 10 and len(sent) == 10 and sum(len(b["rows"]) for b in sent) == 95


def test_product_rows_carry_supplier_id_and_code_for_ddt(monkeypatch):
    """2026-12-12：扫码枪新建的调货要能导进 ITO → 商品表第 11 项带商家编号 / 商家编码；老平台不认就退回不带"""
    import booking_api as BA
    import product_publish as PP
    assert PP.ddt_of({"IDFornitore": 123.0, "ArticoloForn": " ACE-2L "}) == ["123", "ACE-2L"]
    assert PP.ddt_of({"IDFornitore": None, "ArticoloForn": float("nan")}) is None
    sent = []

    def call(settings, method, path, body=None, session=None):
        sent.append(body)
        if any(len(r) > 10 for r in body["rows"]):
            raise BA.BookingApiError("VALIDATION", "rows.0: too many items")
        return {"removed": 0}
    monkeypatch.setattr(BA, "_call", call)
    row = ["1", "4401", "DASH", "", "", 9.9, None, None, {"1": 2.0}, {"1": {"m": [0] * 23 + [3], "d30": 3}}, ["123", "X"]]
    res = PP.push({}, [row], None, sales_month="2026-12", log=lambda *_: None)
    assert res["sales"] is True and res["ddt"] is False and len(sent) == 2 and len(sent[1]["rows"][0]) == 10
    sent.clear()
    monkeypatch.setattr(BA, "_call", lambda s, m, p, body=None, session=None: sent.append(body) or {"removed": 0})
    res = PP.push({}, [row], None, log=lambda *_: None)                  # 没有销量：第 10 项空着，照样带商家编号
    assert res["ddt"] is True and res["sales"] is False and sent[0]["rows"][0][10] == ["123", "X"] and "salesMonth" not in sent[0]


def test_product_rows_carry_pieces_per_box(monkeypatch):
    """2026-12-12：扫码枪商品卡片要显示箱规 → 第 12 项每箱件数；平台还不认就退回只带商家编号"""
    import booking_api as BA
    import product_publish as PP
    assert PP.pack_of({"qtasmallbox": 12.0}) == 12 and PP.pack_of({"qtasmallbox": 0}) is None
    assert PP.pack_of({"qtasmallbox": float("nan")}) is None and PP.pack_of({}) is None
    sent = []

    def call(settings, method, path, body=None, session=None):
        sent.append(body)
        if any(len(r) > 11 for r in body["rows"]):
            raise BA.BookingApiError("VALIDATION", "rows.0: too many items")
        return {"removed": 0}
    monkeypatch.setattr(BA, "_call", call)
    row = ["1", "4401", "DASH", "", "", 9.9, None, None, {"1": 2.0}, None, ["123", "X"], 12]
    res = PP.push({}, [row], None, log=lambda *_: None)
    assert res["pack"] is False and res["ddt"] is True and len(sent) == 2 and sent[1]["rows"][0][10] == ["123", "X"]
    sent.clear()
    monkeypatch.setattr(BA, "_call", lambda s, m, p, body=None, session=None: sent.append(body) or {"removed": 0})
    res = PP.push({}, [row], None, log=lambda *_: None)
    assert res["pack"] is True and sent[0]["rows"][0][11] == 12
