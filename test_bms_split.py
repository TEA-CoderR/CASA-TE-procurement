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


def _arr(lid, d, sup, lines):
    return {"id": lid, "date": d, "invoice": "F" + str(lid), "supplier_id": 1, "supplier": sup,
            "lines": [{"code": c, "ean": e, "desc": "", "qty": q, "price": 1.0, "sup_code": sc} for c, e, q, sc in lines]}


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
