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
