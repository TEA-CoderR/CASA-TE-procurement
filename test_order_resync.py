"""同步订单文件里人手改的内容（2026-12-01）：箱数 + 汇总文件里改去向（直送 ↔ BMS）"""
import os

from openpyxl import Workbook, load_workbook

import order_resync as RS
import order_tracking as OT
import store_orders as S

STORES = ["FOIANO", "MARLIA", "S.FILIPPO", "S.MARCO", "S.CONCORDIO"]


def _scheda(path, moq_amount=100):
    wb = Workbook()
    ana = wb.active
    ana.title = "SCHEDA ANAGRAFICA FORNITORI"
    ana.cell(2, 2, "RAGIONE SOCIALE:")
    ana.cell(2, 3, "PROVA SRL")
    ana.cell(35, 2, "MINIMO ORDINE VOLUME:")
    ana.cell(36, 2, "MINIMO ORDINE IMPORTO:")
    ana.cell(36, 3, moq_amount)
    g = wb.create_sheet("GRIGLIA PER TUTTI PDV")
    g.cell(2, 1, "DETTAGLIO ORDINE")                       # 门店名上面一行（真文件里有，去向写在这一行）
    for k, n in enumerate(STORES):
        g.cell(3, 12 + k, n)
    for n in STORES:
        ws = wb.create_sheet(n)
        for c, h in enumerate(["NO.", "Immagine", "Cod.Art.", "Codice Fornitore", "Codice EAN", "Descrizione Prodotto",
                               "PZ*COLLI", "Colli", "Qtà Ordine", "PREZZO NETTO", "IMPORTO"], 1):
            ws.cell(5, c, h)
        for i in range(3):
            r = 6 + i
            ws.cell(r, 3, str(100 + i))
            ws.cell(r, 5, str(8000000000100 + i))
            ws.cell(r, 6, f"ART {i}")
            ws.cell(r, 7, 6)
            ws.cell(r, 10, 2.0)
    wb.save(path)


def _plan(sc, direct, bms):
    """direct {门店号: {行: 箱}}；bms {门店号: {行: 箱}}"""
    by_row = {it["row"]: it for it in sc["items"]}
    stores = {sid: {"status": "direct", "lines": ln, "colli": sum(ln.values()), "amount": S._totals(ln, by_row)[1]}
              for sid, ln in direct.items()}
    b = None
    if bms:
        c = sum(sum(ln.values()) for ln in bms.values())
        b = {"status": "direct", "per_store": bms, "colli": c,
             "amount": sum(S._totals(ln, by_row)[1] for ln in bms.values())}
        for sid in bms:
            stores[sid] = {"status": "bms", "lines": {}, "colli": 0, "amount": 0}
    return {"stores": stores, "bms": b}


def _setup(tmp_path, direct, bms):
    p = str(tmp_path / "SCHEDA PROVA 0726.xlsx")
    _scheda(p)
    sc = S.parse_scheda(p)
    rows = [it["row"] for it in sc["items"]]
    out = str(tmp_path / "生成订单" / "20261201" / "第01次_1000")
    plan = _plan(sc, {k: {rows[r]: n for r, n in v.items()} for k, v in direct.items()},
                 {k: {rows[r]: n for r, n in v.items()} for k, v in bms.items()})
    written = S.write_plans([("周二", sc, plan)], out, "0112")
    folder = os.path.join(out, "周二")
    st = OT.Store(str(tmp_path / "track"), me="t", host="h")
    items = [{"store": OT.store_code(w[2]), "supplier": w[1], "colli": w[3], "amount": w[4], "file": w[0],
              "bms_of": list(w[7]) if len(w) > 7 else None, "shares": dict(w[8]) if len(w) > 8 and w[8] else None}
             for w in written]
    OT.register_drafts(st, "store_orders", items)
    mp = RS.meta_path(folder, "PROVA", "0112")
    # 生成那天 = 今天（测试里 register_drafts 也用今天）
    return sc, rows, folder, st, mp, written


def _set(path, sheet, cell, value):
    wb = load_workbook(path)
    wb[sheet][cell] = value
    wb.save(path)


def test_meta_written_and_nothing_changed(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {3: {1: 5}, 4: {2: 6}})
    assert os.path.exists(mp) and os.path.exists(os.path.join(folder, "Riepilogo_PROVA_0112.xlsx"))
    m = RS.load_meta(mp)
    assert m["dest"] == {1: "direct", 3: "bms", 4: "bms"} and m["base"][1] == {rows[0]: 30}
    assert RS.read_marks(os.path.join(folder, "Riepilogo_PROVA_0112.xlsx")) == {1: "direct", 2: None, 3: "bms", 4: "bms",
                                                                                 5: None}
    res = RS.scan(mp)
    assert not res["changed"] and res["cells"] == [] and res["moves"] == []
    assert RS.metas_for([written[0][0]]) == [mp]


def test_boxes_changed_in_direct_file_sync_back(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {3: {1: 5}, 4: {2: 6}})
    f1 = os.path.join(folder, "Ordine_PROVA_FOIANO_0112.xlsx")
    _set(f1, "FOIANO", f"H{rows[0]}", 20)                     # 同事把 FOIANO 30 箱改成 20
    _set(f1, "FOIANO", f"H{rows[1]}", 400)                    # 新加一行，金额 400×12 = €4,800 → 要审核
    res = RS.scan(mp)
    assert [(c["sid"], c["old"], c["new"]) for c in res["cells"]] == [(1, 30, 20), (1, 0, 400)]
    assert any("€4,800" in x for x in res["flags"])
    out = RS.apply(res, st, actor="t")
    st.reload()
    oid = OT.draft_id("store_orders", RS.load_meta(mp)["day"], "1", "PROVA")
    assert st.orders[oid]["colli"] == 420 and st.orders[oid]["amount"] == 420 * 12
    assert load_workbook(os.path.join(folder, "Riepilogo_PROVA_0112.xlsx"))["FOIANO"][f"H{rows[0]}"].value == 20
    assert not RS.scan(mp)["changed"]                         # 同步后再看：没有新改动
    RS.undo(out["undo"], st)
    st.reload()
    assert st.orders[oid]["colli"] == 30
    assert load_workbook(f1)["FOIANO"][f"H{rows[0]}"].value == 20       # 撤销 = 回到同步之前（同事改的还在）
    assert RS.scan(mp)["changed"]


def test_trimmed_file_rows_deleted_and_header_changed(tmp_path):
    """2026-12-04 ZAMBETTI：同事把要发的文件里没订的商品整行删掉、右边数据列删掉、抬头改了，商品往上挪
    → 按商品认行（不按行号），删掉的商品 = 不订；同步时这个文件不重写（同事改的抬头留着）"""
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {1: 3, 2: 4}}, {})
    f1 = os.path.join(folder, "Ordine_PROVA_FOIANO_0112.xlsx")
    wb = load_workbook(f1)
    ws = wb["FOIANO"]
    ws.delete_rows(rows[0])                                  # ART 0 没订，整行删掉 → ART 1 / ART 2 往上挪一行
    ws.delete_cols(12, 30)                                   # 右边的数据列删掉
    ws["F2"] = "CASA & TE SRL · Foiano"                       # 抬头换成门店的
    ws[f"H{rows[0] + 1}"] = 6                                # ART 2：4 → 6
    wb.save(f1)
    os.utime(f1, (os.path.getmtime(f1) + 5,) * 2)
    res = RS.scan(mp)
    assert [(c["sid"], c["row"], c["old"], c["new"]) for c in res["cells"]] == [(1, rows[2], 4, 6)]
    assert res["flags"] == [] and res["bad"] == []
    out = RS.apply(res, st, actor="t")
    assert out["kept"] == [f1] and f1 not in out["files"]
    assert load_workbook(f1)["FOIANO"]["F2"].value == "CASA & TE SRL · Foiano"     # 同事改的留着
    st.reload()
    oid = OT.draft_id("store_orders", RS.load_meta(mp)["day"], "1", "PROVA")
    assert st.orders[oid]["colli"] == 9 and st.orders[oid]["amount"] == 9 * 12
    assert not RS.scan(mp)["changed"]
    # 删掉一个订了的商品 = 这个商品不订了
    wb = load_workbook(f1)
    wb["FOIANO"].delete_rows(rows[0])                        # ART 1（3 箱）删掉
    wb.save(f1)
    os.utime(f1, (os.path.getmtime(f1) + 10,) * 2)
    res = RS.scan(mp)
    assert [(c["row"], c["old"], c["new"]) for c in res["cells"]] == [(rows[1], 3, 0)]


def test_sheet_without_any_known_item_not_read_as_all_deleted(tmp_path):
    """编号 / EAN 列都删了、一个商品都认不出来：不能当成整张单都删了"""
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {1: 3}}, {})
    f1 = os.path.join(folder, "Ordine_PROVA_FOIANO_0112.xlsx")
    wb = load_workbook(f1)
    for r in range(rows[0], rows[0] + 3):
        wb["FOIANO"].cell(r, 3).value = None
        wb["FOIANO"].cell(r, 5).value = None
    wb.save(f1)
    assert 1 not in S.read_colli(sc, f1, {1})


def test_direct_store_moved_into_bms_via_summary_mark(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}, 2: {0: 40}}, {3: {1: 5}, 4: {2: 6}})
    summ = os.path.join(folder, "Riepilogo_PROVA_0112.xlsx")
    _set(summ, "GRIGLIA PER TUTTI PDV", "M2", "BMS")         # MARLIA 上面 DIRETTO → BMS
    res = RS.scan(mp)
    assert res["moves"] == [(2, "direct", "bms")] and res["totals"]["BMS"]["stores"] == [2, 3, 4]
    day = RS.load_meta(mp)["day"]
    old_marlia = OT.draft_id("store_orders", day, "2", "PROVA")
    assert old_marlia in st.orders
    RS.apply(res, st, actor="t")
    st.reload()
    assert old_marlia not in st.orders                        # 原来的直送待登记删掉
    bms = st.orders[OT.draft_id("store_orders", day, "BMS", "PROVA")]
    assert bms["bms_of"] == ["2", "3", "4"] and bms["colli"] == 51
    assert not os.path.exists(os.path.join(folder, "Ordine_PROVA_MARLIA_0112.xlsx"))
    assert os.path.exists(os.path.join(folder, RS.OLD_DIR, "Ordine_PROVA_MARLIA_0112.xlsx"))   # 不删，挪开
    wb = load_workbook(os.path.join(folder, "Ordine_PROVA_BMS_0112.xlsx"))
    assert wb["MARLIA"][f"H{rows[0]}"].value == 40


def test_bms_store_becomes_direct(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {3: {1: 5}, 4: {2: 60}})
    summ = os.path.join(folder, "Riepilogo_PROVA_0112.xlsx")
    _set(summ, "GRIGLIA PER TUTTI PDV", "O2", "DIRETTO")     # S.MARCO 从 BMS 改成直送
    res = RS.scan(mp)
    assert res["moves"] == [(4, "bms", "direct")]
    assert any("BMS 不够起订量" in x for x in res["flags"])    # 剩下 S.FILIPPO 5 箱 · €60 < €100
    RS.apply(res, st, actor="t")
    st.reload()
    day = RS.load_meta(mp)["day"]
    sm = st.orders[OT.draft_id("store_orders", day, "4", "PROVA")]
    assert sm["colli"] == 60 and sm["draft"] and os.path.exists(sm["file"])
    assert st.orders[OT.draft_id("store_orders", day, "BMS", "PROVA")]["bms_of"] == ["3"]


def test_sent_order_blocks_destination_change_and_bad_cells_listed(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}, 2: {0: 40}}, {3: {1: 5}})
    day = RS.load_meta(mp)["day"]
    oid = OT.draft_id("store_orders", day, "2", "PROVA")
    st.set(oid, {"draft": None, "state": "ordered"})          # MARLIA 已经发出去了
    summ = os.path.join(folder, "Riepilogo_PROVA_0112.xlsx")
    _set(summ, "GRIGLIA PER TUTTI PDV", "M2", "BMS")
    _set(summ, "FOIANO", f"H{rows[1]}", "tre")
    res = RS.scan(mp)
    assert res["bad"] and res["bad"][0]["sid"] == 1
    assert RS.blocked(res, st)
    try:
        RS.apply(res, st)
        raise AssertionError("应该挡住")
    except RuntimeError as e:
        assert "已经发给供应商" in str(e)


def test_commands_find_changed_files_and_sync(tmp_path):
    import time
    import commands as CMD
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {3: {1: 5}, 4: {2: 6}})
    st.reload()
    assert CMD.order_file_changes(st) == []                    # 没人改过
    f1 = os.path.join(folder, "Ordine_PROVA_FOIANO_0112.xlsx")
    _set(f1, "FOIANO", f"H{rows[0]}", 25)
    t = time.time() + 5
    os.utime(f1, (t, t))
    found = CMD.order_file_changes(st)
    assert [x["supplier"] for x in found] == ["PROVA"] and found[0]["files"] == [f1]
    (res, err), = CMD.order_file_scan(st, [found[0]["meta"]])
    assert not err and res["blocked"] == [] and res["resend"] == []
    CMD.order_file_sync(st, res, actor="t")
    st.reload()
    assert CMD.order_file_changes(st) == []                    # 同步后记录里的修改时间更新了


def test_order_merged_with_excel_row_found_by_file_no_duplicate(tmp_path):
    """2026-12-04 ZAMBETTI S.CONCORDIO：待登记和 PIANO 手填的那行合并了（单号换了）→ 同步按文件名 + 门店 + 供应商找到它，不多建一张"""
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}, 2: {1: 5}}, {})
    day = RS.load_meta(mp)["day"]
    old = OT.draft_id("store_orders", day, "1", "PROVA")
    o = dict(st.orders[old])
    st.delete([old])
    o.update({"draft": None, "date": day})
    new = st.add(o)                                            # Excel 那张：单号不一样，已下单
    st.reload()
    assert new != old and not OT.is_draft(st.orders[new])
    f1 = os.path.join(folder, "Ordine_PROVA_MARLIA_0112.xlsx")
    _set(f1, "MARLIA", f"H{rows[1]}", 6)                       # MARLIA 5 → 6（FOIANO 没改）
    res = RS.scan(mp)
    assert RS._orders(st, res["meta"])[1][0] == new
    RS.apply(res, st, actor="t")
    st.reload()
    assert old not in st.orders and st.orders[new]["colli"] == 30
    assert len([k for k, x in st.orders.items() if x.get("store") == "1"]) == 1


def test_no_resend_warning_when_edited_file_was_the_one_sent(tmp_path):
    """2026-12-04 用户「这是错误的提醒」：在要发的文件里改完才发出去 → 不提示「同步后要重新发」；发出去以后才改的 → 照样提示"""
    from datetime import datetime, timedelta
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {})
    f1 = os.path.join(folder, "Ordine_PROVA_FOIANO_0112.xlsx")
    _set(f1, "FOIANO", f"H{rows[0]}", 20)
    oid = OT.draft_id("store_orders", RS.load_meta(mp)["day"], "1", "PROVA")
    mt = datetime.fromtimestamp(os.path.getmtime(f1))
    st.set(oid, {"draft": None, "sent": {"at": (mt + timedelta(minutes=5)).isoformat(timespec="seconds")}})
    res = RS.scan(mp)
    assert [(c["old"], c["new"]) for c in res["cells"]] == [(30, 20)]
    assert RS.sent_changed(res, st) == []
    st.set(oid, {"sent": {"at": (mt - timedelta(minutes=5)).isoformat(timespec="seconds")}})
    assert RS.sent_changed(res, st) == [1]
