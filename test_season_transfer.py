"""季节货（圣诞等）调货建议（用户 2026-12-10 选「季节货单独规则」）：不看采销平衡、天数按到季末算、季末后不调"""
from datetime import date

import bal_actions as BA


def _row(name, per, sup_name="DUE ESSE", price=5.0):
    sq = sum(x.get("sq", 0) for x in per.values())
    return {"code": "1", "ean": "801", "name": name, "sup": 9, "sup_name": sup_name,
            "sq": sq, "cost": sq * price, "pq": 0, "pv": 0, "per": per}


PER = {1: {"stock": 30, "sq": 9}, 2: {"stock": 1, "sq": 90}, 3: {"stock": 10, "sq": 45}}


def test_christmas_goods_ignore_balance_and_fill_to_season_end():
    r = _row("PALLINE NATALE ROSSE", PER)
    out = BA.transfer_suggestions([r], 90, (1, 2, 3), donors=set(), today=date(2026, 12, 10))
    assert [(x["frm"], x["to"], x["qty"]) for x in out] == [(1, 2, 14)]   # 到 24/12 还 15 天：每天 1 件，有 1 件 → 补 14
    assert out[0]["season_end"] == date(2026, 12, 24)
    # 供应商名字是圣诞的也算
    out = BA.transfer_suggestions([_row("PALLINE ROSSE", PER, "DUE ESSE CHRISTMAS")], 90, (1, 2, 3), donors=set(),
                                  today=date(2026, 12, 10))
    assert len(out) == 1


def test_christmas_goods_keep_enough_and_stop_after_season():
    r = _row("PALLINE NATALE", {1: {"stock": 6, "sq": 18}, 2: {"stock": 0, "sq": 90}})
    # 调出店每天 0.2 件 × 15 天 = 3，至少留 1/3 = 2 → 留 3，调 3
    out = BA.transfer_suggestions([r], 90, (1, 2), donors=set(), today=date(2026, 12, 10))
    assert [x["qty"] for x in out] == [3]
    assert BA.transfer_suggestions([r], 90, (1, 2), donors=set(), today=date(2026, 12, 27)) == []
    # 关掉季节货规则：和别的货一样（不是压货的店不调出）
    p = dict(BA.suggest_defaults(), season=0)
    assert BA.transfer_suggestions([r], 90, (1, 2), donors=set(), params=p, today=date(2026, 12, 10)) == []


def test_season_end_dates():
    assert BA.season_end(["XMAS TREE"], date(2026, 11, 1)) == date(2026, 12, 24)
    assert BA.season_end(["XMAS TREE"], date(2026, 9, 1)) is None
    assert BA.season_end(["CALZA BEFANA"], date(2027, 1, 3)) == date(2027, 1, 6)
    assert BA.season_end(["UOVO PASQUA"], date(2027, 3, 1)) == date(2027, 3, 28)
    assert BA.season_end(["DETERSIVO"], date(2026, 12, 10)) is None
    assert BA._easter(2026) == date(2026, 4, 5)


def test_rows_show_sales_of_both_stores_and_after():
    r = _row("PALLINE NATALE", {1: {"stock": 6, "sq": 18}, 2: {"stock": 0, "sq": 90}})
    x = BA.transfer_suggestions([r], 90, (1, 2), donors=set(), today=date(2026, 12, 10))[0]
    assert x["days"] == 90 and x["frm_sold"] == 18 and x["to_sold"] == 90
    assert round(x["frm_after"]) == 15 and round(x["to_after"]) == 3      # 调出店剩 3 件 ÷ 0.2；调入店 3 件 ÷ 1


def test_suggest_dialog_columns_and_double_click(monkeypatch, tmp_path):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest = __import__("pytest")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    import bal_actions_dialog as D
    import main as M
    U = M._UI
    r = _row("PALLINE NATALE", {1: {"stock": 6, "sq": 18}, 2: {"stock": 0, "sq": 90}})
    rows = BA.transfer_suggestions([r], 90, (1, 2), donors=set(), today=date(2026, 12, 10))
    import settings as ST
    monkeypatch.setattr(ST, "save_settings", lambda *a, **k: None)
    seen = []
    import product_window as PW

    class Fake:
        def __init__(self, *a, **k):
            pass

        def show_item(self, x, months=None):
            seen.append(x)
    monkeypatch.setattr(PW, "ProductWindow", Fake)
    dlg = D.TransferSuggestDialog(None, U, rows, {"show_images": False})
    assert dlg.table.columnCount() == len(D.TransferSuggestDialog.COLS)
    assert dlg.table.isColumnHidden(4) and not dlg.table.isColumnHidden(0)      # EAN 默认不显示
    assert all(dlg.table.isColumnHidden(c) for c in range(17, len(dlg.COLS)))    # 加的信息列默认不显示，自己勾
    texts = [dlg._text(0, c) for c in range(len(dlg.COLS))]
    assert texts[8] == "18" and texts[12] == "90" and "24/12" in texts[16]
    assert texts[17] == "5.00" and texts[19] == "0.20" and texts[29] == "6" and texts[31] == "24/12/2026"
    dlg.open_item(0)
    assert seen and seen[0]["code"] == "1"
    dlg.deleteLater()


def test_no_out_store_never_sends_and_others_take_its_place():
    # FOIANO（1）只调入不调出：建议里不出现 1 调出，MARLIA（2）从 3 拿
    per = {1: {"stock": 30, "sq": 9}, 2: {"stock": 0, "sq": 90}, 3: {"stock": 30, "sq": 9}}
    r = _row("PALLINE NATALE", per)
    out = BA.transfer_suggestions([r], 90, (1, 2, 3), donors=set(), today=date(2026, 12, 10), no_out={1})
    assert [(x["frm"], x["to"]) for x in out] == [(3, 2)]
    assert BA.transfer_suggestions([r], 90, (1, 2, 3), donors=set(), today=date(2026, 12, 10), no_in={2}) == []


def test_saved_column_widths_come_back(monkeypatch):
    """列宽记住以后重新打开要套回去（以前「按内容宽度」的列 setColumnWidth 不起作用，拖好的宽度每次都没了）"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = __import__("pytest").importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    import bal_actions_dialog as D
    import main as M
    import settings as ST
    monkeypatch.setattr(ST, "save_settings", lambda *a, **k: None)
    rows = BA.transfer_suggestions([_row("PALLINE NATALE", {1: {"stock": 6, "sq": 18}, 2: {"stock": 0, "sq": 90}})],
                                   90, (1, 2), donors=set(), today=date(2026, 12, 10))
    st = {"show_images": False, "transfer_flow": {"suggest_table_widths": {"frm": 333, "qty": 91}}}
    dlg = D.TransferSuggestDialog(None, M._UI, rows, st)
    app.processEvents()
    assert dlg.table.columnWidth(0) == 333 and dlg.table.columnWidth(6) == 91
    dlg.deleteLater()


def test_short_store_filled_from_second_store_when_first_not_enough():
    # MARLIA（2）要 14 件；3 多 6 件、4 多 5 件 → 先从 3 拿 6，再从 4 拿 5
    per = {2: {"stock": 1, "sq": 90}, 3: {"stock": 9, "sq": 0}, 4: {"stock": 8, "sq": 0}}
    r = _row("PALLINE NATALE", per)
    out = BA.transfer_suggestions([r], 90, (2, 3, 4), donors=set(), today=date(2026, 12, 10))
    assert sorted((x["frm"], x["qty"]) for x in out) == [(3, 6), (4, 5)]
    assert max(x["to_left"] for x in out) == 12
