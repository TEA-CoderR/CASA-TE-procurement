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
