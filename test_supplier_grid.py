# -*- coding: utf-8 -*-
"""全部供应商的 Griglia（supplier_grid）：读 SCHEDA、导入检查、存 / 读一份导入、导入后改过的文件"""
import os
import time

from openpyxl import Workbook

import supplier_grid as SG

HEAD = ["NO.", "Immagine", "Cod.Art.", "Codice Fornitore", "Codice EAN", "Descrizione Prodotto", "PZ*COLLI", "Colli",
        "Qtà Ordine", "PREZZO  NETTO", "IMPORTO"]


def _ana(wb, company="ACME SPA", importo=500):
    ws = wb.active
    ws.title = "SCHEDA ANAGRAFICA FORNITORI "
    ws.append(["SCHEDA ANAGRAFICA FORNITORI"])
    ws.append(["INFORMAZIONI DI BASE", "RAGIONE SOCIALE:", company])
    ws.append([None, "EMAIL :", "ordini@acme.it"])
    ws.append([None, "MINIMO ORDINE IMPORTO:", importo])


def _grid(ws, rows):
    for _ in range(4):
        ws.append([])
    ws.append(HEAD)
    for i, r in enumerate(rows, 1):
        code, sc, ean, desc, pack, price = r
        ws.append([i, None, code, sc, ean, desc, pack, None, 0, price, 0])


ROWS = [("101", "A-1", "8001234567895", "DETERSIVO 1L", 12, 1.5),
        ("102", "A-2", "8001234567901", "SAPONE 500ML", 24, 0.9),
        ("103", "A-3", "8001234567901", "SAPONE 500ML X3", 8, 2.4),       # 同一条码另一种包装
        ("104", "", "", "ESPOSITORE DA BANCO", 1, 25.0),                    # 没有条码的展示架
        ("105", "A-5", "8001234567918", "SPUGNA", None, 0.01)]             # 没写箱规、件价可疑


def _central(path, store_rows=None):
    wb = Workbook()
    _ana(wb)
    _grid(wb.create_sheet("GRIGLIA PER TUTTI PDV"), ROWS)
    for s in SG.STORE_SHEETS:
        _grid(wb.create_sheet(s), (store_rows or {}).get(s, ROWS))
    wb.save(path)


def _pdv(path):
    wb = Workbook()
    _ana(wb, "BETA SRL", 300)
    _grid(wb.create_sheet("GRIGLIA "), [("201", "B-1", "8001234567925", "ZERBINO", 4, 2.67),
                                        ("202", "B-2", "8001234567901", "SAPONE 500ML", 6, 0.85)])
    wb.save(path)


def _setup(tmp_path):
    root = tmp_path / "2 Griglia per gli ordini"
    c, p = root / "04 Centrale" / "LUNEDI", root / "03 PDV" / "05 VENERDI"
    c.mkdir(parents=True)
    p.mkdir(parents=True)
    marlia = [r if r[0] != "101" else ("101", "A-1", "8001234567895", "DETERSIVO 1L", 12, 1.65) for r in ROWS]
    _central(str(c / "SCHEDA ACME 2308.xlsx"), {"MARLIA": marlia})
    _central(str(c / "SCHEDA ACME_备份_20261201.xlsx"))
    _pdv(str(p / "SCHEDA BETA 0726.xlsx"))
    settings = {"store_orders": {"folder": str(root / "04 Centrale")}, "store_pdv": {"folder": str(root / "03 PDV")}}
    return settings, root


def test_read_scheda_items_anagrafica_and_checks(tmp_path):
    settings, _root = _setup(tmp_path)
    srcs = SG.sources(settings)
    assert [(k, d, os.path.basename(p)) for k, d, p in srcs] == [
        ("central", "周一", "SCHEDA ACME 2308.xlsx"), ("central", "周一", "SCHEDA ACME_备份_20261201.xlsx"),
        ("pdv", "周五", "SCHEDA BETA 0726.xlsx")]
    s = SG.read_scheda(srcs[0][2], "central", "周一")
    assert s["name"] == "ACME" and s["company"] == "ACME SPA" and s["main"] == "FOIANO"
    assert s["moq"]["amount"] == 500
    assert ["EMAIL", "ordini@acme.it"] in s["anagrafica"]
    assert len(s["items"]) == 5
    a = s["items"][0]
    assert (a["code"], a["ean"], a["sup_code"], a["pack"], a["price"]) == ("101", "8001234567895", "A-1", 12, 1.5)
    # 五家门店页 + 汇总页的行号都记着（以后写回 SCHEDA 用）
    assert set(a["rows"]) == set(SG.STORE_SHEETS) | {"GRIGLIA PER TUTTI PDV"} and a["rows"]["MARLIA"] == 6
    # 同一条码两种包装：两个商品，键不一样（货号不一样）
    assert len({it["k"] for it in s["items"]}) == 5
    kinds = {}
    for x in s["issues"]:
        kinds.setdefault(x["kind"], []).append(x)
    assert len(kinds["dup"]) == 2 and len(kinds["noean"]) == 1
    assert len(kinds["nopack"]) == 1 and len(kinds["oddprice"]) == 1
    # MARLIA 页件价不一样：只提醒，商品照第一页（FOIANO）的
    assert len(kinds["sheets"]) == 1 and "MARLIA 页件价 €1.65" in kinds["sheets"][0]["text"]
    assert a["price"] == 1.5


def test_import_all_save_load_and_changed_files(tmp_path):
    settings, root = _setup(tmp_path)
    book = SG.import_all(settings, pc="PC1", usr="xh")
    store = SG.store_dir(settings)
    assert store == os.path.join(str(root), "Griglia programma")
    assert [s["name"] for s in book.suppliers] == ["ACME", "BETA"]
    assert len(book.items) == 7
    c = book.issue_counts()
    assert c["skipped"] == 1                      # 备份文件没导入
    assert c["multi"] == 3                        # 8001234567901 在 ACME（两行）和 BETA（一行）都有：每一行都标
    assert book.warn_count() == c["sheets"] + c["oddprice"]
    assert os.path.isfile(os.path.join(store, "log_PC1_xh.jsonl"))
    again = SG.load(settings)
    assert again is not None and len(again.items) == 7 and again.imp["items"] == 7
    assert again.changed_files(settings=settings) == []
    time.sleep(0.01)
    _pdv(str(root / "03 PDV" / "05 VENERDI" / "SCHEDA BETA 0726.xlsx"))
    os.utime(str(root / "03 PDV" / "05 VENERDI" / "SCHEDA BETA 0726.xlsx"), (time.time() + 60, time.time() + 60))
    _pdv(str(root / "03 PDV" / "05 VENERDI" / "SCHEDA GAMMA 0726.xlsx"))
    assert sorted(again.changed_files(settings=settings)) == [("改过的", "SCHEDA BETA 0726.xlsx"),
                                                              ("新加的", "SCHEDA GAMMA 0726.xlsx")]


def test_unreadable_file_does_not_stop_import(tmp_path):
    d = tmp_path / "LUNEDI"
    d.mkdir()
    wb = Workbook()
    wb.active.title = "Foglio1"
    wb.active.append(["niente"])
    wb.save(str(d / "SCHEDA ROTTO.xlsx"))
    _central(str(d / "SCHEDA ACME.xlsx"))
    res = SG.read_all([("central", "周一", str(d / "SCHEDA ROTTO.xlsx")), ("central", "周一", str(d / "SCHEDA ACME.xlsx"))])
    assert [s["name"] for s in res["suppliers"]] == ["ACME"]
    assert res["issues"][0]["kind"] == "unread" and "ROTTO" in res["issues"][0]["text"]


def test_no_folders_no_store(tmp_path):
    assert SG.roots({"store_orders": {"folder": str(tmp_path / "nope")}, "store_pdv": {"folder": str(tmp_path / "x")}}) == []
    assert SG.store_dir({"store_orders": {"folder": ""}, "store_pdv": {"folder": str(tmp_path / "x")}}) == ""
    assert SG.load(store=str(tmp_path)) is None


def test_desc_cell_line_breaks_cleaned():
    # COSWELL 的品名里有 Excel 格子换行，openpyxl 读出来是 _x000b_（12-04 用户电脑真实数据）
    assert SG._clean_desc("MNP DERM SCUDO_x000b_SPRAY + LOZIONI 120pz_x000b_") == "MNP DERM SCUDO SPRAY + LOZIONI 120pz"
    assert SG._clean_desc(12.0) == "12"


# ------------------------------------------------------------------ 第 2 步：在程序里改
from datetime import datetime  # noqa: E402


def _book(tmp_path):
    settings, root = _setup(tmp_path)
    SG.import_all(settings, pc="PC1", usr="xh", now=datetime(2026, 12, 5, 9, 0, 0))
    return settings, root, SG.load(settings)


def _it(book, desc, sup="ACME"):
    return next(it for it in book.items if it["desc"] == desc and book.by_id[it["sup"]]["name"] == sup)


def test_edit_save_reload_and_undo(tmp_path):
    settings, _root, book = _book(tmp_path)
    a = _it(book, "DETERSIVO 1L")
    evs, batch = SG.make_events(book, [(a, "price", 1.6), (a, "pack", 12), (a, "pack", 10)], why="手改", eff="2026-12-10")
    assert len(evs) == 1 and [c["f"] for c in evs[0]["ch"]] == ["price", "pack"]    # 同一格改两次只留最后一次
    SG.save_events(book, evs, pc="PC2", usr="b", now=datetime(2026, 12, 5, 10, 0, 0))
    assert a["price"] == 1.6 and a["pack"] == 10 and SG.Book.changed(book, a) == {"price": 1.5, "pack": 12}
    assert book.pending_count() == 1
    again = SG.load(settings)                      # 另一台电脑打开：读两台电脑的记录
    b = _it(again, "DETERSIVO 1L")
    assert b["price"] == 1.6 and b["pack"] == 10
    h = again.history(k=b["k"])
    assert [(x["f"], x["old"], x["new"], x["eff"], x["who"]) for x in h] == [
        ("price", 1.5, 1.6, "2026-12-10", "b"), ("pack", 12, 10, "2026-12-10", "b")]
    SG.undo(again, batch, pc="PC1", usr="xh")
    third = SG.load(settings)
    c = _it(third, "DETERSIVO 1L")
    assert c["price"] == 1.5 and c["pack"] == 12 and not third.changed(c) and third.pending_count() == 0
    assert all(x["undone"] for x in third.history(k=c["k"]))


def test_old_edit_after_reimport(tmp_path):
    """导入以前改的：SCHEDA 还是改前 → 照套；SCHEDA 里被人改成别的 → 照 SCHEDA，列出来"""
    settings, root, book = _book(tmp_path)
    a, s = _it(book, "DETERSIVO 1L"), _it(book, "SAPONE 500ML")
    evs, _b = SG.make_events(book, [(a, "price", 1.6), (s, "price", 1.0)])
    SG.save_events(book, evs, pc="PC1", usr="xh", now=datetime(2026, 12, 5, 10, 0, 0))
    # 有人在 Excel 里把 SAPONE 改成 0.95，然后重新导入
    rows = [r if r[0] != "102" else ("102", "A-2", "8001234567901", "SAPONE 500ML", 24, 0.95) for r in ROWS]
    _central(str(root / "04 Centrale" / "LUNEDI" / "SCHEDA ACME 2308.xlsx"), {k: rows for k in SG.STORE_SHEETS})
    wb_path = str(root / "04 Centrale" / "LUNEDI" / "SCHEDA ACME 2308.xlsx")
    from openpyxl import load_workbook
    wb = load_workbook(wb_path)
    wb["GRIGLIA PER TUTTI PDV"]["J7"] = 0.95
    wb.save(wb_path)
    SG.import_all(settings, pc="PC1", usr="xh", now=datetime(2026, 12, 5, 11, 0, 0))
    book2 = SG.load(settings)
    assert _it(book2, "DETERSIVO 1L")["price"] == 1.6           # 程序改的还在（SCHEDA 还是 1.5）
    assert _it(book2, "SAPONE 500ML")["price"] == 0.95          # 照 SCHEDA
    assert [(x["f"], x["now"], x["new"]) for x in book2.stale] == [("price", 0.95, 1.0)]


def test_add_item_and_supplier_info(tmp_path):
    settings, _root, book = _book(tmp_path)
    sid = next(s["id"] for s in book.suppliers if s["name"] == "BETA")
    evs, _b = SG.make_events(book, [], adds=[(sid, {"desc": "TAPPETO", "ean": "8001234567932", "sup_code": "B-9",
                                                   "pack": 6, "price": 3.2})])
    SG.save_events(book, evs, pc="PC1", usr="xh")
    t = _it(book, "TAPPETO", "BETA")
    assert t["added"] and t["k"] == "8001234567932|B-9" and book.pending_count() == 1
    SG.save_events(book, [{"op": "sup", "id": "x1", "batch": "s1", "sid": sid,
                           "ch": [{"f": "EMAIL", "old": "ordini@acme.it", "new": "new@beta.it"}]}], pc="PC1", usr="xh")
    again = SG.load(settings)
    assert ["EMAIL", "new@beta.it"] in again.by_id[sid]["anagrafica"]
    assert _it(again, "TAPPETO", "BETA")["price"] == 3.2


def test_parse_value_and_ean():
    assert SG.parse_value("price", "1,50") == 1.5
    assert SG.parse_value("price", "€ 1.234,5") == 1234.5
    assert SG.parse_value("pack", "12") == 12 and isinstance(SG.parse_value("pack", "12"), int)
    assert SG.parse_value("ean", "8001234567895.0") == "8001234567895"
    assert SG.parse_value("desc", " A   B ") == "A B"
    try:
        SG.parse_value("price", "abc")
        assert False
    except ValueError as e:
        assert "件价" in str(e)
    assert SG.valid_ean("8001234567897") and not SG.valid_ean("8001234567890") and not SG.valid_ean("12345")


def test_check_red_and_yellow(tmp_path):
    _settings, _root, book = _book(tmp_path)
    a, s = _it(book, "DETERSIVO 1L"), _it(book, "SAPONE 500ML")
    red, yellow = SG.check(book, [(a, "price", 0), (s, "price", 5.0), (a, "pack", 2000), (s, "ean", "8001234567890")])
    assert any("件价要大于 0" in x for x in red)
    assert any("条码 8001234567890 最后一位校验位不对" in x for x in yellow)
    assert SG.check(book, [(s, "ean", "12AB")])[0]
    assert any("€0.90 → €5.00" in x for x in yellow)            # 涨了 400%
    assert any("一箱 2000 件" in x for x in yellow)
    _r, yellow = SG.check(book, [(s, "price", 5.0)])
    assert any("BETA 同一条码" in x for x in yellow)             # BETA 卖 0.85，差 6 倍
    red, yellow = SG.check(book, [(a, "price", 1.55)])
    assert red == [] and yellow == []
    # 新商品条码和已有的商品一样（货号也一样）：不让存
    red, _y = SG.check(book, [], adds=[(a["sup"], {"desc": "X", "ean": "8001234567895", "sup_code": "A-1",
                                                   "pack": 1, "price": 1})])
    assert any("已经有条码" in x for x in red)


def test_batch_changes_and_summary(tmp_path):
    _settings, _root, book = _book(tmp_path)
    acme = [it for it in book.items if book.by_id[it["sup"]]["name"] == "ACME"]
    ch = SG.batch_changes(acme, "price", "pct", 10)
    assert len(ch) == 5 and dict((it["desc"], v) for it, _f, v in ch)["DETERSIVO 1L"] == 1.65
    n, avg = SG.summary(ch)
    assert n == 5 and abs(avg - 10) < 1e-6
    ch = SG.batch_changes(acme[:2], "pack", "set", "6")
    assert [v for _i, _f, v in ch] == [6, 6]


def test_pricelist_read_and_match(tmp_path):
    _settings, _root, book = _book(tmp_path)
    sid = next(s["id"] for s in book.suppliers if s["name"] == "ACME")
    wb = Workbook()
    ws = wb.active
    ws.append(["LISTINO 2027"])
    ws.append([])
    ws.append(["Codice", "Descrizione", "EAN", "Pz x collo", "Prezzo netto"])
    ws.append(["A-1", "DETERSIVO 1L", "8001234567895", 12, 1.6])          # 涨价
    ws.append(["A-2", "SAPONE 500ML", "8001234567901", 24, 0.8])          # 降价（同一条码两行：按货号认）
    ws.append(["A-3", "SAPONE X3", "8001234567901", 6, 2.4])              # 箱规变了
    ws.append(["A-9", "NUOVO", "8001234567949", 10, 3.0])                 # 新商品
    ws.append(["A-5", "SPUGNA", "8001234567918", None, 0.01004])          # 只是小数位数不一样：算一样
    ws.append(["DETERGENZA"])                                             # 分类标题：跳过
    p = str(tmp_path / "listino.xlsx")
    wb.save(p)
    pl = SG.read_pricelist(p)
    assert pl["header_row"] == 2
    assert pl["cols"] == {"sup_code": 0, "desc": 1, "ean": 2, "pack": 3, "price": 4}
    res = SG.match_pricelist(book, sid, pl)
    kinds = {}
    for x in res:
        kinds.setdefault(x["kind"], []).append(x)
    assert [x["it"]["desc"] for x in kinds["up"]] == ["DETERSIVO 1L"]
    assert [x["it"]["desc"] for x in kinds["down"]] == ["SAPONE 500ML"]
    assert [x["it"]["desc"] for x in kinds["pack"]] == ["SAPONE 500ML X3"]
    assert [x["desc"] for x in kinds["new"]] == ["NUOVO"]
    assert [x["desc"] for x in kinds["missing"]] == ["ESPOSITORE DA BANCO"]
    assert [x["it"]["desc"] for x in kinds["same"]] == ["SPUGNA"]
    changes, adds = SG.pricelist_changes(book, sid, res)
    assert sorted((it["desc"], f, v) for it, f, v in changes) == [
        ("DETERSIVO 1L", "price", 1.6), ("SAPONE 500ML", "price", 0.8), ("SAPONE 500ML X3", "pack", 6)]
    assert adds[0][1]["desc"] == "NUOVO" and adds[0][1]["price"] == 3.0
    # 价目表写的是一箱的价格，再减 10%
    res = SG.match_pricelist(book, sid, pl, box_price=True, discount=10)
    up = next(x for x in res if x.get("it") and x["it"]["desc"] == "DETERSIVO 1L")
    assert up["new_price"] == round(1.6 / 12 * 0.9, 4)
