"""订货明细：门店按钮、列表「门店」格、详情栏各店库存的店名按这次怎么订上色（2026-12-04 用户：用小数凑整箱时要看得出哪几家凑 BMS）"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QButtonGroup, QComboBox, QPushButton, QTableWidget, QTableWidgetItem

app = QApplication.instance() or QApplication(sys.argv)

import store_detail_window as SW  # noqa: E402
from theme import T  # noqa: E402


def test_drawer_store_names_route_colors_and_origin_text_only():
    from item_drawer import ItemDrawer
    d = ItemDrawer(350)
    rows = [("FOIANO", 3.0, "", 1, False, 1, False, "ok"), ("MARLIA", 0.0, "", 0.5, False, 2, False, "bms_ok"),
            ("S.FILIPPO", 2.0, "", 0.5, True, 3, True, "bms_ok"), ("PISA", 1.0, "", 0, False, 4, False, "short"),
            ("LUCCA", 1.0, "", 0, False, 5, False, None)]
    d.show_stores(rows, 0.0, lambda k: None, origin=2, route_tip=lambda st: "SUP · " + st, legend="LEGEND")
    pool = d._store_pool
    assert f"color:{T('ok')}" in pool[0][1].styleSheet()
    assert f"color:{T('warn')}" in pool[1][1].styleSheet() and f"color:{T('warn')}" in pool[2][1].styleSheet()
    assert f"color:{T('muted')}" in pool[3][1].styleSheet()
    assert f"color:{T('text')}" in pool[4][1].styleSheet()
    # 原来审的：只写字，不再用橙色（橙色 = 凑 BMS）
    assert pool[1][2].text().startswith("原来审的") and T("warn") not in pool[1][2].styleSheet()
    assert pool[1][0].toolTip().startswith("你原来在审 MARLIA") and "SUP · bms_ok" in pool[1][0].toolTip()
    assert "LEGEND" in d.stores_title.toolTip()


def test_page_route_update_notifies_changed_suppliers_only():
    import store_order_page as P

    class Win:
        got = []

        def routes_changed(self, paths):
            self.got.append(set(paths))

    class Pg:
        _plan_state = staticmethod(P.StoreOrderPage._plan_state)
        _route_state = classmethod(P.StoreOrderPage._route_state.__func__)
        _route_update = P.StoreOrderPage._route_update

    pg = Pg()
    pg.detail_win = Win()
    pg._plans = {"/a": {"stores": {1: {"status": "direct"}}, "bms": None},
                 "/b": {"stores": {1: {"status": "wait"}}, "bms": None}}
    pg._route_update()
    assert pg.route_states == {"/a": {1: "ok"}, "/b": {1: "short"}} and Win.got == [{"/a", "/b"}]
    pg._plans["/a"] = {"stores": {1: {"status": "filled"}}, "bms": None}
    pg._route_update()
    assert Win.got[-1] == {"/a"}
    pg._route_update()                       # 没变：不通知
    assert len(Win.got) == 2


class _Stub:
    """只带门店按钮 / 供应商下拉 / 表格的假窗口，直接调 DetailWindow 的上色方法"""
    _route = SW.DetailWindow._route
    _focus_path = SW.DetailWindow._focus_path
    _paint_chips = SW.DetailWindow._paint_chips
    _style_route = SW.DetailWindow._style_route

    def __init__(self):
        class Page:
            pass
        self.page = Page()
        self.page.calc = {"schede": [{"path": "/a", "name": "SUPA"}]}
        self.page.route_states = {"/a": {1: "ok", 2: "bms_ok", 3: "short"}}
        self.store_group = QButtonGroup()
        self.btns = {}
        b = QPushButton("全部门店")
        b.setProperty("sid", SW.ALL)
        self.store_group.addButton(b)
        for sid, name in ((1, "FOIANO"), (2, "MARLIA"), (3, "PISA"), (4, "LUCCA")):
            b = QPushButton(name)
            b.setObjectName("Chip")
            b.setProperty("sid", sid)
            b.setProperty("name", name)
            self.store_group.addButton(b)
            self.btns[sid] = b
        self.f_sup = QComboBox()
        self.f_sup.addItem("全部", SW.ALL)
        self.f_sup.addItem("SUPA", "/a")
        self.detail = [({"path": "/a", "name": "SUPA", "sheets": {1: 0, 2: 0}}, {"row": 5}, 2)]
        self.cur_di = 0
        self._origin_sid = None


def test_chips_colored_by_focused_supplier_and_origin_arrow():
    w = _Stub()
    w._paint_chips()                               # 全部供应商 → 按选中那一行的供应商
    assert f"color:{T('ok')}" in w.btns[1].styleSheet() and f"background:{T('ok')}" in w.btns[1].styleSheet()
    assert f"color:{T('warn')}" in w.btns[2].styleSheet()
    assert f"color:{T('muted')}" in w.btns[3].styleSheet()
    assert w.btns[4].styleSheet() == ""
    assert "SUPA" in w.btns[2].toolTip() and "凑 BMS" in w.btns[2].toolTip()
    w._origin_sid = 3
    w._paint_chips()
    assert w.btns[3].text() == "↩ PISA" and w.btns[3].toolTip().startswith("你原来在审 PISA")
    w._origin_sid = None
    w._paint_chips()
    assert w.btns[3].text() == "PISA"
    w.cur_di = None                                 # 没选行、全部供应商：不上色
    w._paint_chips()
    assert all(b.styleSheet() == "" for b in w.btns.values())
    w.f_sup.setCurrentIndex(1)                      # 选了供应商：按那家
    w._paint_chips()
    assert f"color:{T('ok')}" in w.btns[1].styleSheet()


def test_list_store_cell_colored():
    w = _Stub()
    w.table = QTableWidget(1, 50)
    for c in range(50):
        w.table.setItem(0, c, QTableWidgetItem("x"))
    w._style_route(0, 0)
    cell = w.table.item(0, SW._col(1))
    assert cell.background().color() == QColor(T("warn_soft")) and cell.foreground().color() == QColor(T("warn"))
    assert cell.font().bold() and "凑 BMS" in cell.toolTip()
    w.page.route_states = {"/a": {}}
    w._style_route(0, 0)
    assert cell.data(Qt.BackgroundRole) is None and not cell.font().bold() and cell.toolTip() == ""


def test_bms_fail_state_separate_from_not_ordered():
    """凑 BMS 没凑成（BMS 不够起订量、这次不下）的店单独一种状态（紫色），不和别的「这次不订」一样灰"""
    import store_order_page as P
    rs = P.StoreOrderPage._route_state
    plan = {"stores": {1: {"status": "wait"}, 2: {"status": "wait"}, 3: {"status": "wait"}, 4: {"status": "none"}},
            "bms": {"stores": [1, 2], "status": "short"}}
    assert [rs(plan, s) for s in (1, 2, 3, 4)] == ["bms_fail", "bms_fail", "short", "none"]
    plan["bms"]["status"] = "direct"
    plan["stores"][1]["status"] = plan["stores"][2]["status"] = "bms"
    assert [rs(plan, s) for s in (1, 2, 3)] == ["bms_ok", "bms_ok", "short"]
    plan["bms"] = None
    assert rs(plan, 1) == "short"
    w = _Stub()
    w.page.route_states = {"/a": {1: "bms_fail"}}
    w._paint_chips()
    assert f"color:{T('violet')}" in w.btns[1].styleSheet() and "没凑成" in w.btns[1].toolTip()


def _note_stub(qty, bms):
    w = _Stub()
    w.page._plans = {"/a": {"stores": {}, "bms": bms}}
    w._cur = lambda sc, sid, row: qty.get(sid, 0)
    w._bms_note = SW.DetailWindow._bms_note.__get__(w)
    sc = {"path": "/a", "name": "SUPA", "sheets": {1: 0, 2: 0, 3: 0}, "moq_colli": 10, "moq_amount": 0}
    return w, sc, {"row": 5, "pack": 50}


def test_bms_note_total_and_short_pieces():
    w, sc, it = _note_stub({1: 0.5, 2: 0.3, 3: 2}, {"stores": [1, 2], "status": "direct", "colli": 12, "amount": 300})
    text, tok, tip = w._bms_note(sc, it, {1})
    assert text == "凑 BMS 合计 0.8 箱（40 件），差 10 件凑满整箱" and tok == "err"
    assert "FOIANO  0.5 箱（25 件）" in tip and "S." not in tip.splitlines()[0]
    w, sc, it = _note_stub({1: 0.5, 2: 0.5}, {"stores": [1, 2], "status": "direct", "colli": 12, "amount": 300})
    assert w._bms_note(sc, it, {1})[:2] == ("凑 BMS 合计 1 箱（50 件）", "warn")
    # BMS 不够起订量：多一行、紫色
    w, sc, it = _note_stub({1: 0.5, 2: 0.5}, {"stores": [1, 2], "status": "short", "colli": 6, "amount": 120})
    text, tok, _ = w._bms_note(sc, it, {1})
    assert tok == "violet" and text.splitlines()[1].startswith("BMS 合计 6 箱 / €120，不够起订")
    # 这家供应商没有凑 BMS：不显示
    w, sc, it = _note_stub({1: 1}, None)
    assert w._bms_note(sc, it, {1})[0] == ""


def test_drawer_bms_note_and_violet_name():
    from item_drawer import ItemDrawer
    d = ItemDrawer(350)
    d.show_stores([("FOIANO", 3.0, "", 0.5, True, 1, True, "bms_fail")], 0.0, lambda k: None)
    assert f"color:{T('violet')}" in d._store_pool[0][1].styleSheet()
    d.show_bms_note("凑 BMS 合计 0.8 箱", "err", "tip")
    assert not d.bms_note.isHidden() and T("err") in d.bms_note.styleSheet() and d.bms_note.toolTip() == "tip"
    d.show_bms_note("")
    assert d.bms_note.isHidden()


def test_store_rows_inventory_last_aligned_two_decimals():
    """2026-12-04 用户：库存放最后面、几家店对齐；「本店」去掉；订几箱小数只留两位"""
    from item_drawer import ItemDrawer
    d = ItemDrawer(350)
    d.resize(350, 900)
    d.show()
    rows = [("FOIANO", 6.0, "", 0, False, 1, False, "bms_ok"), ("MARLIA", 2.0, "", 1 / 3, False, 2, False, "bms_ok"),
            ("S.MARCO", 1.0, "", 1 / 3, True, 4, True, "bms_ok"), ("S.CONCORDIO", None, "", 0, False, 5, False, None)]
    d.show_stores(rows, 0.0, lambda k: None, origin=2)
    app.processEvents()
    pool = d._store_pool
    assert [p[3].text() for p in pool[:4]] == ["6 件", "2 件", "1 件", "数据库没有"]
    assert pool[1][2].text() == "原来审的 · 订 0.33 箱" and pool[2][2].text() == "订 0.33 箱"
    assert all("本店" not in p[2].text() for p in pool[:4])
    rights = {p[3].mapTo(d, p[3].rect().topRight()).x() for p in pool[:4]} | \
             {d._bms_v.mapTo(d, d._bms_v.rect().topRight()).x()}
    assert len(rights) == 1                               # 库存那一格右边对齐（BMS 那行也一样）
    d.show_decision("多订 0.33 箱", "accent", 6.1, ("建议", 0), ("订货", 1 / 3))
    assert d.boxes.text().count(">0.33</span>") == 1 and d.boxes.text().count(">0</span>") == 1


def test_verdict_two_decimals():
    import reorder_service as R
    assert R.review_verdict(0, 1 / 3, False)[1] == "多订 0.33 箱"


def test_inventory_not_pushed_out_when_row_too_narrow():
    """一行字太长（长店名 + 原来审的 · 订 12.33 箱）放不下时，库存那格不被挤出右边，还是对齐"""
    from item_drawer import ItemDrawer
    d = ItemDrawer(260)
    d.resize(260, 900)
    d.show()
    rows = [("S.CONCORDIO LUNGO NOME", 1234.0, "", 12.333, False, 1, False, "bms_ok"),
            ("MARLIA", 2.0, "", 0, True, 2, True, "bms_ok")]
    d.show_stores(rows, 0.0, lambda k: None, origin=1)
    app.processEvents()
    pool = d._store_pool
    rights = {p[3].mapTo(d, p[3].rect().topRight()).x() for p in pool[:2]}
    assert len(rights) == 1
    assert pool[0][3].width() >= pool[0][3].sizeHint().width()          # 库存的字完整
