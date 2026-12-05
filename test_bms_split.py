"""BMS 分货（bms_split）：读分货单、入库单对 BMS 单、每家店分几件、合理性检查、导出核对"""
import os
from datetime import date

import bms_split as B

HDR = ["NO.", "Cod.Art.", "Codice Fornitore", "Codice EAN", "Descrizione Prodotto", "PZ*COLLI", "Colli",
       "PREZZO NETTO"]


def _book(path, pages):
    """pages {页名: [(编号, 货号, 条码, 品名, 每箱, 箱数, 价)]}，表头前面空 4 行（和订单文件一样）"""
    from openpyxl import Workbook
    wb = Workbook()
    wb.remove(wb.active)
    for name, lines in pages.items():
        ws = wb.create_sheet(name)
        for _ in range(4):
            ws.append([])
        ws.append(HDR)
        for i, (code, sc, ean, desc, pack, colli, price) in enumerate(lines, 1):
            ws.append([i, code, sc, ean, desc, pack, colli, price])
    wb.save(path)
    return path


def _nuncas(tmp_path):
    # NUNCAS 11-20 的真实分货单（一部分）：WOOL 2 每箱 12 件，FI / SM 各半箱
    return _book(str(tmp_path / "Ordine_NUNCAS_1911.xlsx"), {
        "FOIANO": [(354326, 4000534, 8001704402284, "WOOL 2", 12, 1, 3.85), (354321, 4001229, 8001704012292, "MARMO", 6, 1, 4.76)],
        "MARLIA": [(354326, 4000534, 8001704402284, "WOOL 2", 12, 1, 3.85), (354321, 4001229, 8001704012292, "MARMO", 6, 0, 4.76)],
        "S.FILIPPO": [(354326, 4000534, 8001704402284, "WOOL 2", 12, 0.5, 3.85)],
        "S.MARCO": [(354326, 4000534, 8001704402284, "WOOL 2", 12, 0.5, 3.85)],
        "S.CONCORDIO": [(354326, 4000534, 8001704402284, "WOOL 2", 12, 1, 3.85),
                        (354321, 4001229, 8001704012292, "MARMO", 6, 1, 4.76)],
    })


def test_read_plan_store_pages_half_boxes(tmp_path):
    p = B.read_plan(_nuncas(tmp_path))
    assert p["stores"] == ["1", "2", "3", "4", "5"]
    wool = next(x for x in p["items"] if x["code"] == "354326")
    assert wool["planned"] == {"1": 12, "2": 12, "3": 6, "4": 6, "5": 12}
    assert wool["pack"] == 12 and wool["sup_code"] == "4000534" and wool["ean"] == "8001704402284"
    marmo = next(x for x in p["items"] if x["code"] == "354321")
    assert marmo["planned"] == {"1": 6, "5": 6}


def test_read_plan_summary_page_only(tmp_path):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "GRIGLIA PER TUTTI PDV"
    ws.append([])
    ws.append([None] * 8 + ["BMS", None, None, "BMS"])
    ws.append([None] * 8 + ["FOIANO", None, None, "MARLIA"])
    ws.append([])
    ws.append(HDR + ["COLLI ORD.", "QT ORD.", "IMPORTO", "COLLI ORD.", "QT ORD.", "IMPORTO"])
    ws.append([1, 111, "A1", 8000000000017, "X", 6, 3, 2.0, 1, 6, 12, 2, 12, 24])
    wb.save(tmp_path / "t.xlsx")
    p = B.read_plan(str(tmp_path / "t.xlsx"))
    assert p["stores"] == ["1", "2"]
    assert p["items"][0]["planned"] == {"1": 6, "2": 12}


def test_suggest_rules():
    plan = {"1": 12, "2": 12, "3": 6, "4": 6, "5": 12}
    # 到 = 订
    assert B.suggest(plan, 48, 12) == (plan, 0, B.OK)
    # 少到 36 件：单位 6 件（分货单里有半箱），按比例 9/9/4.5/4.5/9 → 先 6/6/0/0/6 … 零头给能卖天数最少的
    alloc, bms, kind = B.suggest(plan, 36, 12, cover={"1": 50, "2": 3, "3": 1, "4": 40, "5": 20})
    assert kind == B.SHORT and bms == 0 and sum(alloc.values()) == 36
    assert all(alloc[s] <= plan[s] for s in plan) and all(alloc[s] % 6 == 0 for s in plan)
    assert alloc["3"] == 6 and alloc["2"] == 12           # 库存最紧的两家先补
    # 多到：多的按各店订的比例加（BAMA 60 → 72 那种）
    alloc, bms, kind = B.suggest({"1": 6}, 18, 6, sales={"1": 0, "2": 30, "3": 10})
    assert kind == B.OVER and alloc == {"1": 18} and bms == 0
    alloc, bms, kind = B.suggest({"1": 60, "3": 30}, 108, 60)
    assert alloc == {"1": 72, "3": 36} and bms == 0
    # 订单外商品：先补原款没到的店，再按销量
    alloc, bms, kind = B.suggest({}, 72, 36, sales={"1": 5}, prefer={"4": 36})
    assert kind == B.EXTRA and alloc == {"4": 36, "1": 36}
    # 订单外商品、几家店都没卖过 → 留 BMS
    alloc, bms, kind = B.suggest({}, 24, 6, sales={})
    assert kind == B.EXTRA and alloc == {} and bms == 24
    # 订了没到
    assert B.suggest({"1": 6}, 0, 6) == ({"1": 0}, 0, B.MISSING)


def test_suggest_over_by_sales_switch(monkeypatch):
    monkeypatch.setattr(B, "OVER_BY_PLAN", False)
    alloc, bms, kind = B.suggest({"1": 6}, 18, 6, sales={"1": 0, "2": 30, "3": 10})
    assert kind == B.OVER and alloc == {"1": 6, "2": 12} and bms == 0      # 多的 12 件：按销量 3 : 1，按整箱分 → 一箱给 MARLIA


def test_substitutes_fill_missing_stores(tmp_path):
    # EURSHOES 12/1：订的款只到了一部分，供应商换了别的款 → 换来的先给原款没到的店
    plan = B.read_plan(_book(str(tmp_path / "e.xlsx"), {
        "MARLIA": [(1, "A1", 8052779600549, "UOMO", 48, 1, 3.2)],
        "S.MARCO": [(2, "B2", 8052779154325, "DONNA", 36, 1, 3.1)],
        "S.CONCORDIO": [(3, "C3", 8052779153991, "DONNA", 36, 1, 3.1)]}))
    o = {"id": "o", "date": date(2026, 11, 26), "supplier": "EURSHOSE"}
    a = _arr(1, date(2026, 12, 1), "EURSHOES", [("1", "", 48, ""), ("356599", "8052779152413", 36, "X")])
    t = B.build_task(o, plan, [a], {})
    ext = next(x for x in t["lines"] if x["kind"] == B.EXTRA)
    assert sum(ext["alloc"].values()) == 36 and set(ext["alloc"]) <= {"4", "5"}


def test_unit_of():
    assert B.unit_of({"1": 12, "2": 24}, 12) == 12
    assert B.unit_of({"1": 12, "3": 6}, 12) == 6
    assert B.unit_of({"1": 5}, 0) == 5
    assert B.unit_of({"1": 7, "2": 3}, 1) == 1


def test_checks_block_big_numbers():
    ln = {"P": 6, "A": 60, "pack": 6, "price": 2.0, "planned": {"1": 6}, "alloc": {"1": 60}, "bms": 0, "kind": B.OVER}
    lv = [x[0] for x in B.checks(ln)]
    assert lv.count(B.BLOCK) == 2               # 到的是订的 10 倍 + 一家店是分货单的 10 倍
    ln["acked"] = True                          # 人核对过、点了确认 → 不再挡
    ln["flags"] = B.checks(ln)
    assert B.level(ln) is None
    ln = {"P": 6, "A": 6, "pack": 6, "price": 400.0, "planned": {"1": 6}, "alloc": {"1": 6}, "bms": 0, "kind": B.OK}
    assert [x[0] for x in B.checks(ln)] == [B.CHECK]          # €2,400 一个商品 → 红字要确认
    ln = {"P": 6, "A": 6, "pack": 6, "price": 1.0, "planned": {"1": 6}, "alloc": {"1": 5}, "bms": 0, "kind": B.OK}
    assert B.BLOCK in [x[0] for x in B.checks(ln)]           # 合计对不上


def _arr(lid, d, sup, lines, descs=None, price=1.0):
    return {"id": lid, "date": d, "invoice": "F" + str(lid), "supplier_id": 1, "supplier": sup,
            "lines": [{"code": c, "ean": e, "desc": (descs or {}).get(c, ""), "qty": q, "price": price, "sup_code": sc}
                      for c, e, q, sc in lines]}


def test_match_arrivals_by_code_ean_and_supplier(tmp_path):
    plan = B.read_plan(_nuncas(tmp_path))
    o = {"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}
    o2 = {"id": "o2", "date": date(2026, 11, 20), "supplier": "ALTRO"}
    idx = {"o1": B.PlanIndex(plan["items"], {"354321": ["8001704099999"]}), "o2": B.PlanIndex([], {})}
    a = _arr(1, date(2026, 12, 1), "NUNCAS ITALIA S.P.A.", [("354326", "", 48, ""), ("", "8001704099999", 12, ""),
                                                          ("999", "", 12, "")])
    far = _arr(2, date(2027, 3, 1), "NUNCAS ITALIA S.P.A.", [("354326", "", 48, "")])
    other = _arr(3, date(2026, 12, 1), "COLZANI SPA", [("354326", "", 48, ""), ("777", "", 1, "")])
    m = B.match_arrivals([a, far, other], [o, o2], idx, {"354321": ["8001704099999"]})
    assert m[1]["order"] == "o1" and m[1]["sure"]
    assert m[2]["order"] is None                     # 下单 100 多天以后的不算
    assert m[3]["order"] is None                     # 供应商不像、只对上一半 → 不认


def test_build_task_nuncas_like(tmp_path):
    plan = B.read_plan(_nuncas(tmp_path))
    o = {"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}
    a = _arr(5635, date(2026, 12, 1), "NUNCAS ITALIA", [("354326", "", 48, ""), ("354321", "", 12, ""),
                                                       ("354318", "", 24, "")])
    tr = {("1", "354326"): [(date(2026, 12, 1), 12)], ("2", "354326"): [(date(2026, 12, 1), 12)],
          ("3", "354326"): [(date(2026, 12, 1), 6)], ("4", "354326"): [(date(2026, 12, 1), 6)],
          ("5", "354326"): [(date(2026, 12, 1), 12)]}
    t = B.build_task(o, plan, [a], {}, tr, sales={"354318": {"1": 10, "2": 10, "3": 5, "4": 5, "5": 10}})
    by = {x["code"]: x for x in t["lines"]}
    assert by["354326"]["kind"] == B.OK and by["354326"]["alloc"] == by["354326"]["planned"]
    assert by["354321"]["alloc"] == {"1": 6, "5": 6}
    ext = by["354318"]
    assert ext["kind"] == B.EXTRA and B.level(ext) == B.CHECK
    assert sum(ext["alloc"].values()) + ext["bms"] == 24
    assert t["state"] == B.PARTLY and t["arrived"] == 84
    assert not B.compare_done(t)[0][0]["code"] == "354326"       # 已调拨的那个和建议一样


def test_edits_and_ack(tmp_path):
    plan = B.read_plan(_nuncas(tmp_path))
    o = {"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}
    a = _arr(1, date(2026, 12, 1), "NUNCAS", [("354326", "", 36, "")])
    data = {}
    B.set_edit(data, "o1", "c354326", "1", 6, by="me")
    t = B.build_task(o, plan, [a], {}, edits=data["o1"])
    ln = t["lines"][0]
    assert ln["alloc"]["1"] == 6 and ln["edited"]
    assert ln["bms"] == 36 - sum(ln["alloc"].values())
    t2 = B.build_task(o, plan, [a], {})
    B.apply_edit(t2, "c354326", "1", 6)                     # 页面上直接改：和重新读一样
    assert t2["lines"][0]["alloc"] == ln["alloc"] and t2["lines"][0]["bms"] == ln["bms"]
    B.apply_edit(t2, "c354326", "2", 999)                   # 合计超过到货 → 留 BMS 变负 → 挡住
    assert B.level(t2["lines"][0]) == B.BLOCK and t2["blocks"] == 1
    B.set_edit(data, "o1", "c354326", "ok", True)
    t = B.build_task(o, plan, [a], {}, edits=data["o1"])
    p = str(tmp_path / "e.json")
    B.save_edits(data, p)
    assert B.load_edits(p) == data


def test_export_and_check(tmp_path):
    plan = B.read_plan(_nuncas(tmp_path))
    o = {"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}
    a = _arr(1, date(2026, 12, 1), "NUNCAS", [("354326", "8001704402284", 48, ""), ("354321", "", 12, "")])
    t = B.build_task(o, plan, [a], {})
    p = B.export(t, str(tmp_path / "out.xlsx"))
    assert os.path.exists(p)
    assert B.check_export(t, p) == []
    t["lines"][0]["alloc"]["1"] += 6                     # 程序的分配变了，文件没跟着变 → 核对出来
    assert B.check_export(t, p)


def test_boxes_text():
    assert B.boxes_text(15, 6) == "2 箱 + 3 件"
    assert B.boxes_text(12, 6) == "2 箱"
    assert B.boxes_text(3, 6) == "3 件"
    assert B.boxes_text(5, 1) == "5 件"


def test_bms_orders_filter():
    rows = [{"id": "a", "store": "BMS", "date": date(2026, 11, 20), "status": "draft"},
            {"id": "b", "store": "BMS", "date": date(2026, 11, 20), "status": "void"},
            {"id": "c", "store": "2", "date": date(2026, 11, 20), "status": "ordered"},
            {"id": "d", "store": "BMS", "date": date(2026, 6, 1), "status": "ordered"},
            {"id": "e", "store": "BMS", "date": date(2026, 11, 20), "status": "ordered", "share": True}]
    assert [r["id"] for r in B.bms_orders(rows, date(2026, 12, 2))] == []
    rows[0]["status"] = "ordered"
    assert [r["id"] for r in B.bms_orders(rows, date(2026, 12, 2))] == ["a"]


def test_rows_stop_after_many_blank_rows(tmp_path):
    """门店页格式拉到 Excel 最底（一百万行空行）：连续 EMPTY_STOP 行空就不往下读，中间隔几行空的照样读"""
    from openpyxl import Workbook, load_workbook
    wb = Workbook()
    ws = wb.active
    ws.cell(1, 1, "a")
    ws.cell(5, 1, "b")                                     # 中间 3 行空：照读
    ws.cell(5 + B.EMPTY_STOP + 10, 1, "far")               # 空了 EMPTY_STOP 行以后的：不读
    p = str(tmp_path / "x.xlsx")
    wb.save(p)
    wb = load_workbook(p, read_only=True)
    vals = [r[0] for r in B._rows(wb.active) if r[0]]
    wb.close()
    assert vals == ["a", "b"]


def test_plan_cache_rereads_only_changed_files(tmp_path):
    path = _nuncas(tmp_path)
    cp = str(tmp_path / "cache" / "plans.json")
    calls = []

    def rp(p):
        calls.append(p)
        return B.read_plan(p)

    c = B.PlanCache(cp)
    first, hit = c.get(path, rp)
    assert not hit and len(calls) == 1
    c.save()
    c = B.PlanCache(cp)
    again, hit = c.get(path, rp)                           # 文件没变：不再打开
    assert hit and len(calls) == 1 and again == first
    st = os.stat(path)
    os.utime(path, (st.st_atime, st.st_mtime + 60))        # 同事改过文件：重读
    c.get(path, rp)
    assert len(calls) == 2
    c.save()
    c = B.PlanCache(cp)
    c.save()                                               # 这次没用到的文件从缓存里清掉
    assert B.PlanCache(cp).data == {}


def test_plan_cache_broken_file_is_ignored(tmp_path):
    cp = tmp_path / "plans.json"
    cp.write_text("{not json", encoding="utf-8")
    c = B.PlanCache(str(cp))
    plan, hit = c.get(_nuncas(tmp_path), B.read_plan)
    assert not hit and plan["items"]


def test_image_ean():
    """取图的条码：行上的条码优先，没有用数据库条码，都没有就不取（不拿编号去取）"""
    assert B.image_ean({"ean": "8001", "code": "1"}, {"1": ["8002"]}) == "8001"
    assert B.image_ean({"ean": "", "code": "1"}, {"1": ["8002", "8003"]}) == "8002"
    assert B.image_ean({"ean": "", "code": "354326"}, {}) == ""


# ===================================================================== 疑似换条码 / 手动分货（2026-12-03）
def _dopla(tmp_path):
    # DOPLA 10 月真实的一张：订了 rosa（184394），到的是 184396（名称、供应商货号 11837 都一样，条码不同；
    # 分货单上也有 184396 这一行，只是没订）
    return _book(str(tmp_path / "Ordine DOPLA BMS 0110.xlsx"), {
        "FOIANO": [(184394, 11837, 8005090017138, "Piatti piani D.220  25pz rosa", 15, 1, 2.02),
                   (184396, 11837, 8005090017169, "Piatti piani D.220  25pz rosa", 15, 0, 2.02),
                   (184393, 11827, 8005090017114, "Piatti piani D.220  25pz azzurro", 15, 1, 2.02)],
        "MARLIA": [(184394, 11837, 8005090017138, "Piatti piani D.220  25pz rosa", 15, 1, 2.02)],
    })


def _dopla_arrival():
    return _arr(7, date(2026, 10, 3), "DOPLA", [("184396", "8005090017169", 30, ""), ("184393", "", 15, "")],
                descs={"184396": "Piatti piani D.220  25pz rosa"}, price=2.02)


def test_swap_candidate_flagged_and_confirmed(tmp_path):
    plan = B.read_plan(_dopla(tmp_path))
    o = {"id": "o1", "date": date(2026, 10, 1), "supplier": "DOPLA"}
    t = B.build_task(o, plan, [_dopla_arrival()], {})
    new = next(x for x in t["lines"] if x["code"] == "184396")
    old = next(x for x in t["lines"] if x["code"] == "184394")
    assert new["kind"] == B.EXTRA and old["kind"] == B.MISSING
    assert new["swap"]["key"] == old["key"] and "供应商货号一样" in new["swap"]["why"]
    assert B.level(new) == B.CHECK and old["swap_from"]["key"] == new["key"]
    # 人确认「是同一商品」→ 按原商品算到货，照分货单分；以后的单子也认
    links = B.set_link(B.load_links(str(tmp_path / "links.json")), new, new["swap"], True, "DOPLA", by="A")
    B.save_links(links, str(tmp_path / "links.json"))
    t2 = B.build_task(o, plan, [_dopla_arrival()], {}, links=B.load_links(str(tmp_path / "links.json")))
    old2 = next(x for x in t2["lines"] if x["code"] == "184394")
    assert old2["A"] == 30 and old2["kind"] == B.OK and old2["alloc"] == {"1": 15, "2": 15} and old2["how"] == "link"
    assert old2["swap_in"][0]["code"] == "184396"
    assert not any(x["code"] == "184396" for x in t2["lines"])
    out = str(tmp_path / "nuovi.xlsx")
    assert B.export_links(links, out) == 1 and os.path.exists(out)


def test_swap_rejected_not_flagged_again(tmp_path):
    plan = B.read_plan(_dopla(tmp_path))
    o = {"id": "o1", "date": date(2026, 10, 1), "supplier": "DOPLA"}
    t = B.build_task(o, plan, [_dopla_arrival()], {})
    new = next(x for x in t["lines"] if x["code"] == "184396")
    links = B.set_link(B.load_links(str(tmp_path / "l.json")), new, new["swap"], False, "DOPLA")
    t2 = B.build_task(o, plan, [_dopla_arrival()], {}, links=links)
    new2 = next(x for x in t2["lines"] if x["code"] == "184396")
    assert new2["kind"] == B.EXTRA and not new2.get("swap")


def test_swap_needs_similar_name():
    e = {"key": "x1", "code": "1", "ean": "", "sup_code": "", "desc": "SCOPA DUACTIVA", "price": 3.2}
    m = {"key": "c2", "code": "2", "ean": "", "sup_code": "", "desc": "GUANTI UNIVERSAL MEDIA", "price": 0.9}
    assert B.find_swaps([e], [m]) == {}
    m2 = dict(m, desc="SCOPA DUACTIVA", price=9.9)            # 名称一样但进价差三倍：扣分，依据里写明
    assert "进价差很多" in B.find_swaps([e], [m2])["x1"][2]
    m3 = dict(m, desc="SCOPA DUACTIVA 3 ACTION", price=3.2)
    assert B.find_swaps([e], [m3]) == {}                     # 名称只有六成像：不标


def _carico(path, rows, title="ITO-CARICO-5672"):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = title
    ws.append(["商品编号", "商品条码", "商家编码", "商品名称", "入货价格", "销售价格", "数量"])
    for r in rows:
        ws.append(r)
    wb.save(path)
    return path


def test_read_receipt_carico_template(tmp_path):
    p = _carico(str(tmp_path / "CARICO-5672FHP.xlsx"),
                [["30450", "4003790001970", "", " VILEDA GLITZI INOX SPIRALE PZ.", 0.666, 1.39, 60],
                 ["36463", "4023103095298", "", " VILEDA SCOPA DUACTIVA", 3.197, 5.99, 24],
                 [None, None, None, None, None, None, None], ["99", "", "", "ZERO", 1, 2, 0]])
    a = B.read_receipt(p)
    assert a["supplier"] == "FHP" and a["invoice"] == "ITO-CARICO-5672" and a["id"] == "m:CARICO-5672FHP"
    assert [(x["code"], x["ean"], x["qty"]) for x in a["lines"]] == [("30450", "4003790001970", 60),
                                                                    ("36463", "4023103095298", 24)]
    assert a["lines"][1]["desc"] == "VILEDA SCOPA DUACTIVA" and a["lines"][0]["price"] == 0.666


def test_read_receipt_without_header_raises(tmp_path):
    import pytest
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["a", "b"])
    wb.save(tmp_path / "x.xlsx")
    with pytest.raises(ValueError):
        B.read_receipt(str(tmp_path / "x.xlsx"))


def test_manual_add_and_rebuild(tmp_path):
    import commands as C
    plan = _nuncas(tmp_path)
    rc = _carico(str(tmp_path / "CARICO-9NUNCAS.xlsx"), [["354326", "8001704402284", "", "WOOL 2", 3.85, 6, 48]])
    mp = str(tmp_path / "manual.json")
    tid = C.bms_split_manual_add({}, rc, plan, actor="A", path=mp)
    tid2 = C.bms_split_manual_add({}, rc, plan, actor="A", path=mp)        # 同一个入库记录再加 = 换，不会多一张
    data = B.load_manual(mp)
    assert tid == tid2 == "m:CARICO-9NUNCAS" and len(data["uploads"]) == 1 and data["uploads"][0]["supplier"] == "NUNCAS"
    u = data["uploads"][0]
    a = B.read_receipt(u["receipt"])
    t = B.finish(B.build_task(B.manual_order(u, a), B.read_plan(u["plan"]), [a], {}))
    wool = next(x for x in t["lines"] if x["code"] == "354326")
    assert wool["A"] == 48 and wool["alloc"] == {"1": 12, "2": 12, "3": 6, "4": 6, "5": 12}
    assert t["order"]["file_how"] == "manual"
    t["_plan"] = B.read_plan(u["plan"])
    t2 = B.rebuild(t, {"barcodes": {}})
    assert t2["per_store"] == t["per_store"]
    assert C.bms_split_manual_remove({}, tid, path=mp) == 1 and B.load_manual(mp)["uploads"] == []


def test_set_plan_override(tmp_path):
    import commands as C
    mp = str(tmp_path / "manual.json")
    t = {"id": "o9", "order": {"supplier": "NUNCAS"}}
    pl = C.bms_split_set_plan({}, t, _nuncas(tmp_path), path=mp)
    assert pl["items"] and B.load_manual(mp)["plans"]["o9"].endswith("Ordine_NUNCAS_1911.xlsx")
    C.bms_split_set_plan({}, t, None, path=mp)
    assert "o9" not in B.load_manual(mp)["plans"]


# ===================================================================== 凑单门店（用户 2026-12-05 GLOBO：5PDV 文件五家店都在，实际 FI / SM / SC 凑的 BMS）
def _globo(tmp_path):
    # GLOBO 11-22 真实分货单的样子（一部分）：FO / MA 的货直接送门店，BMS 只到 FI / SM / SC 那几行
    return B.read_plan(_book(str(tmp_path / "Ordine_GLOBO SPA 5PDV.xlsx"), {
        "FOIANO": [(188490, "", 8014966411185, "ANIMALI PELUCHE", 6, 1, 5.61), (338146, "", 8014966427919, "DESSERT SET", 12, 1, 2.96)],
        "MARLIA": [(350012, "", 8014966423478, "BORSETTA BEAUTY", 6, 1, 2.96), (320243, "", 8014966420491, "FASHION DOLL", 12, 1, 3.0),
                   (338222, "", 8014966424536, "FLIPPER", 4, 1, 14.76)],
        "S.FILIPPO": [(350012, "", 8014966423478, "BORSETTA BEAUTY", 6, 1, 2.96), (338194, "", 8014966411253, "PISTOLA", 12, 1, 2.5)],
        "S.MARCO": [(188490, "", 8014966411185, "ANIMALI PELUCHE", 6, 1, 5.61), (350012, "", 8014966423478, "BORSETTA BEAUTY", 6, 1, 2.96),
                    (338253, "", 8014966056508, "LAVAGNA LCD", 12, 1, 4.0), (298845, "", 8014966411482, "PLAYSET PONY", 12, 1, 2.96)],
        "S.CONCORDIO": [(188490, "", 8014966411185, "ANIMALI PELUCHE", 6, 1, 5.61), (353118, "", 8014966434719, "BAMBOLA KPOP", 6, 1, 7.4)],
    }))


def _globo_arr():
    return _arr(1, date(2026, 12, 4), "GLOBO", [("188490", "", 12, ""), ("350012", "", 12, ""), ("338194", "", 12, ""),
                                                 ("353118", "", 6, ""), ("298845", "", 12, ""), ("338222", "", 4, ""), ("349996", "", 6, "")],
                {"349996": "MOTO B/O FRIZ POLICE"}, price=3.0)


def test_guess_stores_from_arrival(tmp_path):
    plan = _globo(tmp_path)
    t = B.finish(B.build_task({"id": "g", "date": date(2026, 11, 22), "supplier": "GLOBO"}, plan, [_globo_arr()], {}))
    assert t["stores"] == ["1", "2", "3", "4", "5"] and t["stores_how"] == "plan"
    assert t["stores_guess"] == ["3", "4", "5"] and t["state"] == B.REVIEW
    borsetta = next(x for x in t["lines"] if x["code"] == "350012")
    assert borsetta["kind"] == B.SHORT and borsetta["P"] == 18      # 五家店都算：MA 也在分货单上，少到


def test_stores_set_restricts_plan(tmp_path):
    plan = _globo(tmp_path)
    o = {"id": "g", "date": date(2026, 11, 22), "supplier": "GLOBO", "stores_set": ["3", "4", "5"]}
    t = B.finish(B.build_task(o, plan, [_globo_arr()], {}))
    assert t["stores"] == ["3", "4", "5"] and t["stores_how"] == "manual" and t["stores_guess"] == []
    by = {x["code"]: x for x in t["lines"]}
    assert by["188490"]["kind"] == B.OK and by["188490"]["alloc"] == {"4": 6, "5": 6}
    assert by["350012"]["kind"] == B.OK and by["350012"]["alloc"] == {"3": 6, "4": 6}
    assert "338146" not in by and "320243" not in by                 # FO / MA 订的没到：不算这张单的
    assert by["338222"]["kind"] == B.EXTRA                           # 只有 MA 订的 FLIPPER 到了 BMS：订单外商品
    assert by["338253"]["kind"] == B.MISSING and by["338253"]["P"] == 12
    assert t["planned"] == 12 + 12 + 12 + 6 + 12 + 12 and t["planned_all"] == 12 + 6 + 12 + 12 + 4 + 12 + 6 + 12 + 12 + 6 + 12
    assert sum(t["per_store"][s] for s in ("1", "2")) == 0
    # 订单外的先补 SM 没到的 LAVAGNA（12 件缺口）
    assert sum(by["338222"]["alloc"].values()) + sum(by["349996"]["alloc"].values()) <= 12
    assert set(by["349996"]["alloc"]) | set(by["338222"]["alloc"]) <= {"4"}


def test_stores_from_tracking_bms_of(tmp_path):
    plan = _globo(tmp_path)
    o = {"id": "g", "date": date(2026, 11, 22), "supplier": "GLOBO", "bms_of": ["3", "4", "5"]}
    t = B.build_task(o, plan, [_globo_arr()], {})
    assert t["stores"] == ["3", "4", "5"] and t["stores_how"] == "tracking"
    o2 = dict(o, bms_of=["1", "2", "3", "4", "5"])                  # 和分货单一样：照分货单
    assert B.build_task(o2, plan, [_globo_arr()], {})["stores_how"] == "plan"


def test_free_items_do_not_fill_gap(tmp_path):
    # GLOBO 12-04：200 本目录（€0.031）以前被当成换来的款全给了 MARLIA
    plan = _globo(tmp_path)
    a = _arr(1, date(2026, 12, 4), "GLOBO", [("356648", "8014966013464", 200, "")], {"356648": "CATALOGO NATALE"}, price=0.031)
    t = B.build_task({"id": "g", "date": date(2026, 11, 22), "supplier": "GLOBO"}, plan, [a], {})
    cat = next(x for x in t["lines"] if x["code"] == "356648")
    assert cat["kind"] == B.EXTRA and cat["alloc"] == {} and cat["bms"] == 200
    assert any("目录" in f for _lv, f in cat["flags"])


def test_zero_planned_row_fills_gap(tmp_path):
    # 分货单上有这一行但没订件数、到了 → 和订单外商品一样先补原款没到的店
    plan = B.read_plan(_book(str(tmp_path / "z.xlsx"), {
        "S.MARCO": [(1, "", 8000000000011, "A", 6, 1, 3.0), (2, "", 8000000000028, "B", 6, 0, 3.0)]}))
    a = _arr(1, date(2026, 12, 4), "X", [("2", "", 6, "")])
    t = B.build_task({"id": "z", "date": date(2026, 11, 22), "supplier": "X"}, plan, [a], {})
    b = next(x for x in t["lines"] if x["code"] == "2")
    assert b["kind"] == B.EXTRA and b["alloc"] == {"4": 6}


def test_set_stores_command(tmp_path):
    import commands as C
    mp = str(tmp_path / "manual.json")
    t = {"id": "f:GLOBO", "order": {"supplier": "GLOBO"}}
    assert C.bms_split_set_stores({}, t, ["5", "3", "4", "9"], path=mp) == ["3", "4", "5"]
    assert B.load_manual(mp)["stores"]["f:GLOBO"] == ["3", "4", "5"]
    C.bms_split_set_stores({}, t, None, path=mp)
    assert "f:GLOBO" not in B.load_manual(mp)["stores"]
