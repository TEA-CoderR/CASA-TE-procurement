"""DETERSIVO 订单文件人手改过 → 找出来、同步回程序；以前比价留下的数量清掉（2026-11-22）"""
import os
import time

from openpyxl import Workbook, load_workbook

import order_edits as OE


HEAD = ["CODICE EAN", "DESCRIZIONE", "PEZZI_X_CARTONE", "PREZZO NETTO", "ORDINE"]


def _quote(path, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(HEAD)
    for r in rows:
        ws.append(r)
    wb.save(path)


def _setup(tmp_path, monkeypatch, dup=False):
    import reorder_service as RS
    import service
    from config import SUPPLIER_RESULT_COL
    monkeypatch.setattr(service, "_save_history", lambda *a, **k: None)
    monkeypatch.setattr(service, "_backup_inputs", lambda *a, **k: None)
    monkeypatch.setattr(service, "track_orders", lambda *a, **k: None)
    monkeypatch.setattr(service, "load_settings", lambda: {})
    root = tmp_path / "2026-11-22" / "S.CONCORDIO"
    (root / "ORDINE").mkdir(parents=True)
    (root / "distribuire").mkdir()
    (root / "_备份").mkdir()
    main = root / "ORDINE" / "确认订单.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(RS.ORDER_HEADERS)
    ws.append(["8000000000011", "SAPONE", 2, None, "1", 6, "S.CONCORDIO"])
    if dup:                                            # 同一个条码第二行（门店清单两个编号是同一个商品）
        ws.append(["8000000000011", "SAPONE BIS", 1, None, "1", 6, "S.CONCORDIO"])
    ws.cell(1, 31).value = "MEGA.xlsx"
    ws.cell(2, SUPPLIER_RESULT_COL).value = "MEGA.xlsx"
    if dup:
        ws.cell(3, SUPPLIER_RESULT_COL).value = "MEGA.xlsx"
    wb.save(main)
    dist = root / "distribuire"
    _quote(dist / "MEGA.xlsx", [["8000000000011", "SAPONE", 6, 1.0, 2],
                                ["8000000000028", "DETERSIVO", 4, 2.0, None],
                                ["8000000000035", "VECCHIO", 12, 0.5, 1],        # 以前比价留下的
                                [None, "TANICA OLIO LT.5", 16, 1.9, None]])      # 没条码（MEGA 有的商品是这样）
    rows = [service._price_row(2, 2, {"MEGA.xlsx": 1.0}, {"MEGA.xlsx": 6}, "8000000000011", "SAPONE")]
    if dup:
        rows.append(service._price_row(3, 1, {"MEGA.xlsx": 1.0}, {"MEGA.xlsx": 6}, "8000000000011", "SAPONE BIS"))
    asg = {r["row"]: "MEGA.xlsx" for r in rows}
    data = {"state": {"rows": rows, "rules": [], "baseline": dict(asg), "assignment": asg,
                      "sources": {}, "ordine_file": str(main), "distribuire_path": str(dist),
                      "labels": {"MEGA.xlsx": "MEGA CASH"}},
            "suppliers": [{"name": "MEGA.xlsx", "colli": 2, "amount": 12, "rows": 1}]}
    service.export_orders(str(dist), {"MEGA.xlsx"}, labels={"MEGA.xlsx": "MEGA CASH"}, settings={})
    service.save_state(data)
    order = root / "Ordini" / "Ordine_S.CONCORDIO_MEGA CASH_2211.xlsx"
    return data, root, order


def _edit(order, values):
    wb = load_workbook(order)
    ws = wb.active
    for r, v in values.items():
        ws.cell(r, 5).value = v
    wb.save(order)
    t = time.time() + 10
    os.utime(order, (t, t))


def test_hand_edits_and_leftovers_found(tmp_path, monkeypatch):
    data, root, order = _setup(tmp_path, monkeypatch)
    assert order.exists() and (root / "distribuire" / OE.LOG_NAME).exists()
    assert OE.find(data) == []                         # 刚生成、没人改过：不读
    _edit(order, {2: 5, 3: 3, 5: 8})                   # SAPONE 2 → 5、DETERSIVO 加 3 箱、没条码的 TANICA 加 8 箱
    got = {e["desc"]: e for e in OE.find(data)}
    assert set(got) == {"SAPONE", "DETERSIVO", "VECCHIO", "TANICA OLIO LT.5"}
    assert got["SAPONE"]["kind"] == "manual" and (got["SAPONE"]["old"], got["SAPONE"]["new"]) == (2, 5)
    assert got["SAPONE"]["row"] == 2
    assert got["DETERSIVO"]["row"] is None and got["DETERSIVO"]["price"] == 2.0 and got["DETERSIVO"]["pack"] == 4
    assert got["TANICA OLIO LT.5"]["ean"] == "" and got["TANICA OLIO LT.5"]["new"] == 8
    assert got["VECCHIO"]["kind"] == "stale" and (got["VECCHIO"]["old"], got["VECCHIO"]["new"]) == (0, 1)
    assert OE.file_totals(str(order)) == (17.0, round(5 * 6 * 1.0 + 3 * 4 * 2.0 + 1 * 12 * 0.5 + 8 * 16 * 1.9, 2))


def test_sync_writes_edits_into_program_and_clears_leftovers(tmp_path, monkeypatch):
    import service
    from config import SUPPLIER_RESULT_COL
    data, root, order = _setup(tmp_path, monkeypatch)
    _edit(order, {2: 5, 3: 3, 5: 8})
    out, n = OE.apply(data, OE.find(data), lambda *a: None)
    assert n == 4
    m = load_workbook(root / "ORDINE" / "确认订单.xlsx").active
    assert m.cell(2, 3).value == 5                                            # 主订单 COLLI
    assert m.cell(3, 1).value == "8000000000028" and m.cell(3, SUPPLIER_RESULT_COL).value == "MEGA.xlsx"
    w = load_workbook(root / "distribuire" / "MEGA.xlsx").active
    assert [w.cell(r, 5).value for r in range(2, 6)] == [5, 3, None, 8]       # VECCHIO 清掉，TANICA 照订单文件
    st = out["state"]
    assert st["manual"] == {"MEGA.xlsx": {"#TANICA OLIO LT.5": 8.0}} and st["reconciled"]
    o = load_workbook(order).active                                           # 订单文件按程序重新生成
    assert [o.cell(r, 5).value for r in range(2, 6)] == [5, 3, None, 8]
    assert OE.find(out, check_all=True) == []
    # 之后修改分配 / 换方案：人手加的没条码那行照样保留
    out2, _n = service.rewrite_assignment(out, dict(st["assignment"]), {}, lambda *a: None, force=True)
    w = load_workbook(root / "distribuire" / "MEGA.xlsx").active
    assert [w.cell(r, 5).value for r in range(2, 6)] == [5, 3, None, 8]


def test_order_file_open_in_excel_is_not_synced(tmp_path, monkeypatch):
    import pytest
    data, root, order = _setup(tmp_path, monkeypatch)
    _edit(order, {2: 5})
    (root / "Ordini" / ("~$" + order.name[2:])).write_text("x")
    with pytest.raises(ValueError):
        OE.apply(data, OE.find(data), lambda *a: None)


def test_reconcile_reports_only_quantities_program_did_not_write(tmp_path):
    import service
    import quote_format as QF
    p = tmp_path / "Q.xlsx"
    _quote(p, [["8000000000011", "A", 6, 1.0, 2], ["8000000000028", "B", 4, 2.0, 1], ["8000000000035", "C", 6, 1.0, 3]])
    wb = load_workbook(p)
    ws = QF.order_sheet(wb)
    col_ord, index, oi = service._supplier_index(ws, str(p))
    s_n, c_n, stale = service._reconcile_orders(ws, str(p), col_ord, index, oi, {"8000000000011": 4}, {},
                                                {"8000000000011": 2, "8000000000028": 1})
    assert (s_n, c_n) == (1, 2)
    assert stale == [("C", 3.0)]                       # B 是上次程序写的（换了供应商）→ 正常清掉，不报
    assert [ws.cell(r, 5).value for r in range(2, 5)] == [4, None, None]


def test_tracking_reads_detersivo_order_file(tmp_path, monkeypatch):
    from datetime import date
    import order_record as REC
    data, root, order = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(OE, "_totals_cache_path", lambda: str(tmp_path / "cache" / "t.json"))
    OE._TOTALS.clear()
    _edit(order, {2: 5})
    o = {"origin": "wholesale", "file": str(order), "date": date.today().isoformat()}
    colli, amt, _mt, f = REC._wholesale_total(o, date.today(), 60, None)
    assert (colli, amt) == (6.0, 36.0) and f == str(order)
    assert REC._wholesale_total(dict(o, state="cancel"), date.today(), 60, None) is None


def test_send_blocked_when_order_file_has_leftover_quantities(tmp_path, monkeypatch):
    """发信前最后一道检查：订单文件里有程序没分给这家的数量 → 不发；人手改的不拦；同步后能发"""
    import pytest
    import commands as CMD
    data, root, order = _setup(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError) as e:                       # VECCHIO 1 箱是以前留下的
        CMD._check_attachments([(str(order), "Ordine.xlsx")])
    assert "VECCHIO" in str(e.value)
    CMD._check_attachments([(str(tmp_path / "x.xlsx"), "x.xlsx")])   # 不是比价订单文件：不管
    out, _n = OE.apply(data, [x for x in OE.find(data, check_all=True) if x["kind"] == "stale"], lambda *a: None)
    _edit(order, {2: 5})                                         # 人手改的：照样能发
    CMD._check_attachments([(str(order), "Ordine.xlsx")])


def test_total_row_formula_is_not_an_order_line(tmp_path, monkeypatch):
    """2026-11-29 S.FILIPPO：NEW GRIECO 报价最下面自带 =SUM 合计行，Excel 存过以后有结果 → 不能当成一行 52 箱的商品"""
    data, root, order = _setup(tmp_path, monkeypatch)
    wb = load_workbook(order)
    ws = wb.active
    ws.cell(7, 5).value = "=SUM(E2:E6)"
    wb.save(order)
    # 模拟 Excel 存过：公式结果也存进文件（openpyxl 不算公式，直接把 data_only 读到的值改掉）
    import zipfile
    import shutil
    tmp = str(order) + ".tmp"
    with zipfile.ZipFile(order) as zi, zipfile.ZipFile(tmp, "w") as zo:
        for it in zi.infolist():
            b = zi.read(it.filename)
            if it.filename.startswith("xl/worksheets/"):
                b = b.replace(b"<f>SUM(E2:E6)</f><v></v>", b"<f>SUM(E2:E6)</f><v>3</v>").replace(
                    b"<f>SUM(E2:E6)</f></c>", b"<f>SUM(E2:E6)</f><v>3</v></c>")
            zo.writestr(it, b)
    shutil.move(tmp, order)
    assert load_workbook(order, data_only=True).active.cell(7, 5).value == 3
    _lay, items = OE._read_boxes(str(order))
    assert not any(OE.is_row_key(k) for k in items)
    assert OE.file_totals(str(order))[0] == 3.0                      # SAPONE 2 + VECCHIO 1，合计行不算
    # 以前同步时记成人手加的（@行号）：不算程序要的，也不记
    data["state"]["manual"] = {"MEGA.xlsx": {"@7": 3.0}}
    assert "@7" not in OE.expected(data["state"], "MEGA.xlsx")
    e = {"kind": "manual", "file": "MEGA.xlsx", "key": "@7", "ean": "", "new": 3, "row": None}
    assert OE.plan(data, [e])[2] == {}


def test_compare_and_rewrite_with_other_barcode_of_same_product(tmp_path, monkeypatch):
    """2026-12-01：主订单的条码报价里没有、同一个商品的另一个条码有 → 按那个条码比价、写进那一行；
    修改分配、发信前核对订单文件都按它对上（不能当成「以前留下的」拦住）"""
    import reorder_service as RS
    import service
    import commands as CMD
    monkeypatch.setattr(service, "_save_history", lambda *a, **k: None)
    monkeypatch.setattr(service, "_backup_inputs", lambda *a, **k: None)
    monkeypatch.setattr(service, "track_orders", lambda *a, **k: None)
    monkeypatch.setattr(service, "_publish_store_result", lambda *a, **k: None)
    monkeypatch.setattr(service, "calculate_formulas", lambda p, *a, **k: p)
    monkeypatch.setattr(service, "convert_to_xlsx", lambda p, *a, **k: p)
    monkeypatch.setattr(service, "fill_missing_suppliers", lambda *a, **k: 0)
    monkeypatch.setattr(service, "barcode_links", lambda eans, *a, **k: {"6621960003494": ["5500027896693", "5000204238242"]})
    root = tmp_path / "2026-11-29" / "S.MARCO"
    for d in ("ORDINE", "distribuire", "eliminare", "_备份"):
        (root / d).mkdir(parents=True)
    main = root / "ORDINE" / "确认订单.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(RS.ORDER_HEADERS)
    ws.append(["6621960003494", "PRONTO TRIGGER ALOE VERA ML.50", 2, 24, "185771", 12, "S.MARCO"])
    ws.append(["8000000000011", "SAPONE", 1, 6, "1", 6, "S.MARCO"])
    wb.save(main)
    RS.save_snapshot(str(main), 5, {5: {"185771": {"inv": 0, "daily": 1, "cycle": 30, "ean": "6621960003494"}}})
    _quote(root / "distribuire" / "MEGA.xlsx", [["5000204238242", "PRONTO TRIGGER 500ML ALOE", 12, 2.5, None],
                                                ["8000000000011", "SAPONE", 6, 1.0, None]])
    logs = []
    s = service.run_process(str(main), str(root / "eliminare"), str(root / "distribuire"), logs.append,
                            settings={})
    assert s["ok"], s.get("error")
    st = s["state"]
    assert st["ean_alias"] == {"MEGA.xlsx": {"6621960003494": "5000204238242"}}
    assert st["assignment"] == {2: "MEGA.xlsx", 3: "MEGA.xlsx"} and s["missing"] == 0, "\n".join(map(str, logs))
    w = load_workbook(root / "distribuire" / "MEGA.xlsx").active
    assert [w.cell(r, 5).value for r in (2, 3)] == [2, 1]                  # 写在批发商报价那个条码的行
    assert service.linked_lines(st["rows"], st["assignment"], st["ean_alias"])[0]["quote_ean"] == "5000204238242"
    order = next((root / "Ordini").glob("*.xlsx"))
    assert OE.find(s, check_all=True) == []                                # 订单文件和程序对得上
    CMD._check_attachments([(str(order), "Ordine.xlsx")])                  # 发信前核对不拦
    # 修改分配（改数量：36 件 = 3 箱）照样写到那一行
    out, _n = service.rewrite_assignment(s, dict(st["assignment"]), {}, lambda *a: None, qty={2: 36})
    w = load_workbook(root / "distribuire" / "MEGA.xlsx").active
    assert [w.cell(r, 5).value for r in (2, 3)] == [3, 1]
    assert OE.find(out, check_all=True) == []


def test_same_barcode_in_two_rows_blocks_send_until_merged(tmp_path, monkeypatch):
    """主订单里同一个条码两行都分给 MEGA（2 + 1 箱），订单文件只写得下一行（2026-12-06 MARLIA PETRILLO 少了 1 箱）。
    这里的订单文件是 2 箱（报价文件原来的数量），程序里两行合计 3 箱"""
    import pytest
    import commands as CMD
    data, root, order = _setup(tmp_path, monkeypatch, dup=True)
    assert set(OE.dup_rows(data["state"], "MEGA.xlsx")) == {"8000000000011"}
    got = {e["key"]: e for e in OE.find(data)}                   # 订单文件没动过也要列出来
    d = got["8000000000011"]
    assert d["kind"] == "dup" and d["old"] == 3 and d["new"] == 2 and d["dup_rows"] == [2, 3] and d["row"] == 3
    with pytest.raises(RuntimeError) as e:
        CMD._check_attachments([(str(order), "Ordine.xlsx")])
    assert "2 行" in str(e.value) and "SAPONE" in str(e.value)
    _edit(order, {2: 3})                                         # 要订合计的 3 箱：先在订单文件里改好，再同步
    es = [x for x in OE.find(data, check_all=True) if x["kind"] in ("dup", "stale")]
    assert {x["kind"] for x in es} == {"dup", "stale"}
    out, _n = OE.apply(data, es, lambda *a: None)
    q = {r["row"]: r["qty"] for r in out["state"]["rows"]}
    assert q[2] == 0 and q[3] == 3                               # 合并成一行，箱数照订单文件
    assert OE.dup_rows(out["state"], "MEGA.xlsx") == {}
    assert OE.find(out, check_all=True) == []
    CMD._check_attachments([(str(order), "Ordine.xlsx")])        # 合并以后能发
    assert load_workbook(order).active.cell(2, 5).value == 3
