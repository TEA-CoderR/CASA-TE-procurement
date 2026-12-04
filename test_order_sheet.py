"""订货明细 · 订单表看法（order_sheet）：输入 / 粘贴 / 清空 / 撤销都改到 page.colli"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_parse_boxes_and_block():
    import order_sheet as OS
    assert OS.parse_boxes("") == 0 and OS.parse_boxes(" 3 ") == 3 and OS.parse_boxes("2,0") == 2
    assert OS.parse_boxes("-1") is None and OS.parse_boxes("x") is None
    assert OS.parse_boxes("1.5") == 1.5 and OS.parse_boxes("0,25") == 0.25        # 小数可以（凑 BMS 拼箱，2026-12-03）
    assert OS.parse_block("1\t2\r\n3\t\n") == [["1", "2"], ["3", ""]]


def test_route_of_plan():
    import order_sheet as OS
    plan = {"stores": {1: {"status": "direct", "colli": 3}, 2: {"status": "bms", "colli": 1},
                       3: {"status": "wait", "colli": 2}, 4: {"status": "none", "colli": 0}},
            "bms": {"status": "short"}}
    assert OS.route_of(plan, 1)[0] == "DIRETTO"
    assert OS.route_of(plan, 2) == ("BMS", "warn")
    assert OS.route_of(plan, 3)[1] == "faint" and OS.route_of(plan, 4)[0] == "—"


def _sheet():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    import order_sheet as OS
    items = [{"row": 6 + i, "code": str(100 + i), "ean": f"80000000{i}", "desc": f"ART {i}", "pack": 4, "price": 2.5}
             for i in range(4)]
    sc = {"path": "p.xlsx", "name": "ACME", "day": "LUNEDI", "items": items, "sheets": {1: "FOIANO", 2: "MARLIA"},
          "moq_colli": 0, "moq_amount": 100}

    class Page:
        settings, cfg = {}, {}
        calc = {"schede": [sc], "stores": [1, 2], "days": [30, 60, 90, 180],
                "demand": {1: {}, 2: {}}, "base": {"p.xlsx": {1: {6: 2}, 2: {}}}}
        colli = {"p.xlsx": {1: {6: 2}, 2: {}}}
        edited = set()

        def set_qty(self, sc, sid, row, n, refresh=True):
            ln = self.colli.setdefault(sc["path"], {}).setdefault(sid, {})
            if n:
                ln[row] = n
            else:
                ln.pop(row, None)

        def lines_changed(self, path=None):
            pass

        def _preview(self, sc):
            return None

    class Win:
        page = Page()
        detail, _loading = [], False
        msgs = []

        def _orig(self, sc, sid, row):
            return self.page.calc["base"]["p.xlsx"].get(sid, {}).get(row, 0)

        def _verdict(self, sc, it, sid, n=None):
            return "same", "照建议订"

        def flash(self, t):
            self.msgs.append(t)

    w = Win()
    sh = OS.OrderSheet(w)
    sh.reload()
    return app, sh, w.page


def test_type_paste_clear_and_undo_change_page_colli():
    from PySide6.QtGui import QGuiApplication
    app, sh, page = _sheet()
    assert sh.tab == 1 and [sh.tabs.tabText(i) for i in range(sh.tabs.count())][-1]
    t = sh.table
    t.item(1, sh._colli_col).setText("3")        # 门店页 Colli 列
    app.processEvents()
    assert page.colli["p.xlsx"][1][7] == 3
    t.setCurrentCell(2, sh._colli_col)
    QGuiApplication.clipboard().setText("5\n1\n")
    sh.paste()
    assert page.colli["p.xlsx"][1] == {6: 2, 7: 3, 8: 5, 9: 1}
    sh.undo()
    assert page.colli["p.xlsx"][1] == {6: 2, 7: 3}
    t.setRangeSelected(__import__("PySide6.QtWidgets", fromlist=["QTableWidgetSelectionRange"])
                       .QTableWidgetSelectionRange(0, sh._colli_col, 1, sh._colli_col), True)
    sh.clear_selected()
    assert page.colli["p.xlsx"][1] == {}
    # 汇总页：每家店 库存 + Colli，MARLIA 的 Colli 能改
    sh.tabs.setCurrentIndex(sh.tabs.count() - 1)
    assert sh.tab == "sum"
    marlia = next(c for c in range(t.columnCount()) if "MARLIA" in str(sh.band.bands.get(c)) and "Colli" in t.horizontalHeaderItem(c).text())
    t.item(0, marlia).setText("2")
    app.processEvents()
    assert page.colli["p.xlsx"][2] == {6: 2}


def test_fraction_typed_and_marked_red():
    """凑 BMS 拼箱（2026-12-03）：订单表里能填 0.5；page.frac_marks 里的格子标红、提示原因"""
    from PySide6.QtGui import QColor
    from theme import T
    app, sh, page = _sheet()
    t = sh.table
    t.item(1, sh._colli_col).setText("0.5")
    app.processEvents()
    assert page.colli["p.xlsx"][1][7] == 0.5
    page.frac_marks = {("p.xlsx", 1, 7): "凑 BMS 的几家店合计 0.5 箱，不是整箱"}
    sh.render()
    c = t.item(1, sh._colli_col)
    assert c.text() == "0.5" and c.background().color() == QColor(T("err_soft"))
    assert "不是整箱" in c.toolTip()
    assert t.item(0, sh._colli_col).background().color() != QColor(T("err_soft"))


def test_page_frac_update_marks_and_notifies():
    """起订量检查算出的小数问题 → frac_marks；变了的格子通知订货明细窗口；没勾的供应商不管"""
    import store_order_page as P
    import store_orders as S
    items = [{"row": 6, "code": "1", "ean": "", "desc": "A", "pack": 10, "price": 1.0}]
    sc = {"path": "p.xlsx", "name": "ACME", "items": items}
    plan = {"stores": {}, "bms": {"status": "direct", "stores": [1, 2], "per_store": {1: {6: 0.5}, 2: {6: 0.2}}}}
    got = []

    class W:
        def frac_changed(self, keys):
            got.append(set(keys))

    class Pg:
        calc = {"schede": [sc]}
        _plans = {"p.xlsx": plan}
        alloc_on = {"p.xlsx"}
        detail_win = W()

        def _preview(self, sc_):
            return plan

    pg = Pg()
    P.StoreOrderPage._frac_update(pg)
    assert set(pg.frac_marks) == {("p.xlsx", 1, 6), ("p.xlsx", 2, 6)} and got == [set(pg.frac_marks)]
    assert len(P.StoreOrderPage.frac_problems(pg, {"p.xlsx"})) == 1
    plan["bms"]["per_store"][2][6] = 0.5                       # 改好了：0.5 + 0.5 = 1 箱
    P.StoreOrderPage._frac_update(pg)
    assert pg.frac_marks == {} and got[-1] == {("p.xlsx", 1, 6), ("p.xlsx", 2, 6)}
    pg.alloc_on = set()
    plan["bms"]["per_store"][2][6] = 0.2
    P.StoreOrderPage._frac_update(pg)
    assert pg.frac_marks == {}                                 # 没勾选配货的供应商不管
    assert S.fraction_problems(sc, plan)


def test_select_and_reload_render_once(monkeypatch):
    """2026-12-04 实测：选供应商 / 第一次切到订单表，整张表画了两遍（大供应商 1 秒多）→ 只画一遍"""
    import order_sheet as OS
    n = {"c": 0}
    real = OS.OrderSheet.render

    def spy(self, *a, **k):
        n["c"] += 1
        return real(self, *a, **k)
    monkeypatch.setattr(OS.OrderSheet, "render", spy)
    _app, sheet, page = _sheet()
    page.calc["schede"] = page.calc["schede"] + [dict(page.calc["schede"][0], path="q.xlsx", name="BETA")]
    page.colli["q.xlsx"] = {1: {6: 1}, 2: {}}
    n["c"] = 0
    sheet.reload()
    assert n["c"] == 1
    paths = [sheet.sups.item(i).data(OS.Qt.UserRole) for i in range(sheet.sups.count())]
    for p in reversed(paths):
        n["c"] = 0
        sheet.select(p)
        assert n["c"] == 1
