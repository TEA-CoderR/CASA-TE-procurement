"""手动调货单（2026-12-08）：上传 Excel / CSV、选门店、合理性检查、建单（直接待拣货 / 草稿）、撤销、MCP"""
from datetime import date

import pytest
from openpyxl import Workbook

import transfer_flow as TF
import transfer_import as TI


def _xlsx(path, head, rows, title=None, extra_top=0):
    wb = Workbook()
    ws = wb.active
    for _ in range(extra_top):
        ws.append(["CASA&TE · trasferimento"])
    ws.append(head)
    for r in rows:
        ws.append(r)
    wb.save(path)
    return str(path)


INFO = {"by_ean": {"8001090621931": {"code": "4401", "ean": "8001090621931", "name": "DASH PODS", "dept": "DETERSIVI",
                                     "sup": "MEGA", "price": 6.5, "stock": {3: 40.0, 5: 2.0}}},
        "by_code": {"4401": None, "77": {"code": "77", "ean": "", "name": "SPUGNA", "dept": "CASA", "sup": "X",
                                         "price": 0.8, "stock": {3: 5.0}}}}
INFO["by_code"]["4401"] = INFO["by_ean"]["8001090621931"]


def test_read_chinese_sheet_with_title_rows_and_merge(tmp_path):
    p = _xlsx(tmp_path / "a.xlsx", ["编号", "条码", "品名", "数量"],
              [[None, 8001090621931, "dash", 4], [4401, None, "dash again", 2], [77, "", "spugna", "3"],
               [None, None, "senza codice", 5], [88, None, "vuoto", None], [99, None, "rotto", "2,5"]], extra_top=2)
    got = TI.read_sheet(p)
    assert [r["row"] for r in got["rows"]] == [4, 5, 6, 9]
    res = TI.build(got["rows"], 3, 5, INFO)
    by = {x["code"]: x for x in res["lines"]}
    assert by["4401"]["qty"] == 6 and by["4401"]["name"] == "DASH PODS" and "加在一起" in by["4401"]["review"][-1]
    assert by["77"]["qty"] == 3 and "库存只有 5" not in " ".join(by["77"]["review"])
    assert by["99"]["block"] and "件数写错" in by["99"]["block"][0]
    assert res["blocked"] == 1 and len(res["sheets"]) == 1
    s = res["sheets"][0]
    assert (s["frm"], s["to"]) == (3, 5) and [x["qty"] for x in s["lines"]] == [6, 3]
    assert s["lines"][0]["parts"] == {"manual": 6} and s["value"] == round(6 * 6.5 + 3 * 0.8, 2)


def test_italian_sheet_with_store_columns_overrides_choice(tmp_path):
    p = _xlsx(tmp_path / "b.xlsx", ["Da", "A", "Cod.Art.", "EAN", "Descrizione", "Pezzi"],
              [["S.FILIPPO", "S.CONCORDIO", 4401, "8001090621931", "DASH", 50],
               ["San Filippo", "MARLIA", 77, "", "SPUGNA", 1], ["PISA", "MARLIA", 77, "", "SPUGNA", 1]])
    got = TI.read_sheet(p)
    assert got["has_stores"]
    res = TI.build(got["rows"], 1, 2, INFO)
    pairs = sorted((s["frm"], s["to"]) for s in res["sheets"])
    assert pairs == [(3, 2), (3, 5)]
    bad = [x for x in res["lines"] if x["block"]]
    assert len(bad) == 1 and "PISA" in bad[0]["block"][0]
    dash = next(x for x in res["lines"] if x["code"] == "4401")
    assert "调出店库存只有 40 件" in dash["review"]


def test_checks_block_and_review():
    rows = [{"ean": "", "code": "77", "name": "", "qty": 6000}, {"ean": "123", "code": "", "name": "BOH", "qty": 2},
            {"ean": "8001090621931", "code": "", "name": "", "qty": 200}]
    res = TI.build(rows, 3, 3, INFO)
    assert all("同一家店" in " ".join(x["block"]) for x in res["lines"])
    res = TI.build(rows, 3, 5, INFO)
    by = {x["ean"] or x["code"]: x for x in res["lines"]}
    assert "太多了" in " ".join(by["77"]["block"])
    assert "数据库里没有" in by["123"]["block"][0]
    assert "€ 1,300" in " ".join(by["8001090621931"]["review"])
    no_db = TI.build(rows[1:2], 3, 5, None)
    assert not no_db["lines"][0]["block"] and "没核对" in no_db["lines"][0]["review"][0]
    assert TI.build(rows[1:2], None, 5, INFO)["lines"][0]["block"][0].startswith("没选调出")


def test_csv_semicolon_and_store_names():
    assert TI.store_of("s. marco") == 4 and TI.store_of(" San Concordio ") == 5 and TI.store_of(0) == 0
    assert TI.store_of("PISA") is None and TI.store_of("9") is None


def test_csv(tmp_path):
    p = tmp_path / "c.csv"
    p.write_text("EAN;Qta\n8001090621931;3\n;\n", encoding="utf-8")
    got = TI.read_sheet(str(p))
    assert [(r["ean"], r["qty"]) for r in got["rows"]] == [("8001090621931", 3)]
    with pytest.raises(ValueError):
        TI.read_sheet(_xlsx(tmp_path / "x.xlsx", ["foo", "bar"], [[1, 2]]))


def test_manual_transfers_created_approved_and_undone(tmp_path, monkeypatch):
    import commands as C
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    book = C.transfer_book({"tracking": {"folder": str(tmp_path)}})
    res = TI.build([{"ean": "8001090621931", "code": "", "name": "", "qty": 4}], 3, 5, INFO)
    ids, undo = C.transfers_manual({}, book, res["sheets"], note="per volantino", today=date(2026, 12, 8))
    book.reload()
    t = book.trs[ids[0]]
    assert t["state"] == "approved" and t["src"] == "manual" and TF.source_text(t) == "手动 · per volantino"
    assert TF.pieces(t) == 4
    C.transfers_undo(book, undo)
    book.reload()
    assert ids[0] not in book.trs
    ids2, _ = C.transfers_manual({}, book, res["sheets"], approve=False)
    assert book.reload().trs[ids2[0]]["state"] == "draft"
    with pytest.raises(ValueError):
        C.transfers_manual({}, book, [{"frm": 3, "to": 3, "lines": [{"qty": 1}]}])


def test_mcp_manual_transfer(tmp_path, monkeypatch):
    import commands as C
    import mcp_transfer as MTR
    import mcp_tools as MT
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    monkeypatch.setattr(TI, "lookup", lambda db, rows, stores=(): INFO)
    import reorder_service as R
    monkeypatch.setattr(R, "make_db", lambda *a, **k: type("D", (), {"engine": type("E", (), {"dispose": lambda s: None})()})())
    p = _xlsx(tmp_path / "m.xlsx", ["EAN", "Pezzi"], [["8001090621931", 4]])
    ctx = {"settings": {"tracking": {"folder": str(tmp_path)}}}
    prev = MTR.transfer_manual_prepare(ctx, {"file": p, "from": "S.FILIPPO", "to": "S.CONCORDIO", "note": "prova"})
    assert prev["能建的调货单"][0]["调出"] == "S.FILIPPO" and prev["挡住的行"] == 0 and prev["确认号"]
    out = MT.apply_change(ctx, {"ticket": prev["确认号"]}) if hasattr(MT, "apply_change") else None
    book = C.transfer_book(ctx["settings"])
    assert len(book.all()) == 1 and book.all()[0]["state"] == "approved"


def test_editable_rows_keep_sheet_stores_and_follow_choice():
    rows = [{"ean": "8001090621931", "code": "", "name": "", "qty": 4, "frm": 3, "to": 2, "frm_text": "S.FILIPPO",
             "to_text": "MARLIA", "row": 2},
            {"ean": "", "code": "77", "name": "", "qty": 1, "row": 3}, {"ean": "", "code": "77", "name": "", "qty": 2, "row": 4}]
    res = TI.build(rows, 3, 2, INFO)
    again = TI.editable_rows(res["lines"])
    res2 = TI.build(again, 4, 5, INFO)
    pairs = {x["code"]: (x["frm"], x["to"]) for x in res2["lines"]}
    assert pairs == {"4401": (3, 2), "77": (4, 5)}
    assert next(x for x in res2["lines"] if x["code"] == "77")["rows"] == [3, 4]
