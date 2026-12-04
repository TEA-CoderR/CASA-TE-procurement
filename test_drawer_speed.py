"""订货明细上下翻卡顿（2026-12-02）：详情栏不重复套样式、不每次重建控件；没有图的商品画表格时不再查硬盘"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel

app = QApplication.instance() or QApplication(sys.argv)


def _count_css(monkeypatch):
    from PySide6.QtWidgets import QWidget
    n = {"c": 0}
    real = QWidget.setStyleSheet

    def spy(self, css):
        n["c"] += 1
        return real(self, css)
    monkeypatch.setattr(QWidget, "setStyleSheet", spy)
    return n


def test_drawer_reuses_widgets_and_styles(monkeypatch):
    from item_drawer import ItemDrawer
    d = ItemDrawer(350)
    rows = [("FOIANO", 12.0, "30", 2, True), ("MARLIA", 0.0, "", 0, False), ("S.CONCORDIO", None, "", 0, False)]
    tags = [("紧急缺货", "err"), ("箱规不一致", "warn")]

    def show(r, tg):
        d.show_head("SAPONE", "A 类 · 6 件/箱", "", None, {"show_images": False})
        d.show_decision("多订", "warn", 12.0, ("建议", 1), ("订货", 2), "warn")
        d.show_tags(tg, "原因")
        d.show_stats(12.0, 0, 0, "5", "30", None, "够卖", "")
        d.show_stores(r)
    show(rows, tags)
    kids = len(d.findChildren(QLabel))
    n = _count_css(monkeypatch)
    show(rows, tags)                                   # 同样的样式：一次都不该再套
    assert n["c"] == 0
    show(rows[1:], tags[:1])                           # 少一家店、少一个标签：藏起来，不删不建
    assert len(d.findChildren(QLabel)) == kids
    texts = [lb.text() for lb in d.findChildren(QLabel) if lb.isVisibleTo(d)]
    assert "MARLIA" in texts and "FOIANO" not in texts and "紧急缺货" in texts and "箱规不一致" not in texts
    show([], [])
    assert any(lb.text() == "没有门店库存数据" and lb.isVisibleTo(d) for lb in d.findChildren(QLabel))


def test_no_image_does_not_touch_disk_again(tmp_path, monkeypatch):
    import product_images as PI
    st = PI.ImageStore(str(tmp_path), enabled=True)
    e = "8002910029470"
    open(st._miss(e), "w").close()                     # 服务器上没有这张图
    assert st.pixmap(e, 30, 1.0) is None
    calls = {"n": 0}
    real = os.path.exists
    monkeypatch.setattr(os.path, "exists", lambda p: (calls.__setitem__("n", calls["n"] + 1), real(p))[1])
    for _ in range(5):
        assert st.pixmap(e, 30, 1.0) is None
    assert calls["n"] == 0


def test_drawer_bms_row_and_pick_store():
    """2026-12-03：各店库存最上面一行 BMS；点别的门店回调门店键，正在看别的店时上面一条「正在看 … · 回到本店」"""
    from item_drawer import ItemDrawer
    d = ItemDrawer(350)
    picked = []
    rows = [("FOIANO", 3.0, "", 1, False, 1, False), ("MARLIA", 0.0, "", 1, True, 2, True),
            ("S.FILIPPO", 0.0, "", 0, False, 3, False)]
    d.show_viewing(None, "MARLIA")
    d.show_stores(rows, 17.0, picked.append)
    vis = [lb.text() for lb in d.findChildren(QLabel) if lb.isVisibleTo(d)]
    assert "BMS" in vis and "17 件" in vis
    assert not d.viewbar.isVisibleTo(d)
    pool = d._store_pool
    assert pool[1][0].pick is None                    # 正在看的那家点了没反应
    pool[0][0].pick()
    assert picked == [1]
    # 换成看 FOIANO：FOIANO 高亮写「正在看」，MARLIA 还写「本店」、点了回去
    back = []
    d.show_viewing("FOIANO", "MARLIA", lambda: back.append(1))
    rows2 = [("FOIANO", 3.0, "", 1, True, 1, False), ("MARLIA", 0.0, "", 1, False, 2, True),
             ("S.FILIPPO", 0.0, "", 0, False, 3, False)]
    d.show_stores(rows2, None, picked.append)
    assert d.viewbar.isVisibleTo(d) and "FOIANO" in d.view_lbl.text()
    assert "正在看" in pool[0][2].text() and "本店" not in pool[1][2].text()     # 2026-12-04 用户：「本店」去掉
    assert not d._bms_row.isVisibleTo(d)              # 没有 BMS 数据：不显示那一行
    d.view_back.click()
    assert back == [1]
    pool[1][0].pick()
    assert picked == [1, 2]
    # 老的五项写法照样能用（检查门店订货清单）
    d.show_stores([("FOIANO", 12.0, "30", 2, True)])
    assert pool[0][2].text() == "订 2 箱" and pool[0][3].text() == "12 件"


def test_bms_stock_value():
    from store_detail_window import bms_stock
    assert bms_stock({"gia_all": [24, 1, 2, 3, 4, 5]}) == 24.0
    assert bms_stock({"gia_all": [None, 1]}) == 0.0
    assert bms_stock({}) is None and bms_stock(None) is None


def test_store_pick_does_not_touch_sheet_or_list_view():
    """2026-12-03 真实数据试出来的：「正在看哪家店」以前和「订单表 / 列表」用了同一个名字 self._view，
    载入 / 选一行后订单表看法丢了（从起订量检查点进来不跳到那家供应商）"""
    import inspect
    import store_detail_window as SW
    src = inspect.getsource(SW.DetailWindow)
    for fn in (SW.DetailWindow._select_row, SW.DetailWindow._pick_store, SW.DetailWindow.load):
        body = inspect.getsource(fn)
        assert "self._view =" not in body and "self._view if" not in body
    assert "self._drawer_view = None" in src


def test_store_row_click_on_release_and_origin_mark():
    """2026-12-04 用户：有时候点了没反应 → 松开才算、等鼠标事件处理完再切；原来在审的店写「原来审的」"""
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from item_drawer import ItemDrawer
    d = ItemDrawer(350)
    picked = []
    rows = [("FOIANO", 3.0, "", 1, False, 1, False), ("MARLIA", 0.0, "", 1, False, 2, False),
            ("S.FILIPPO", 0.0, "", 1, True, 3, True)]
    d.show_stores(rows, 0.0, picked.append, origin=2)
    d.resize(350, 900)
    d.show()
    row, n_, r_, _v = d._store_pool[1]
    assert r_.text().startswith("原来审的") and "MARLIA" in row.toolTip()
    assert "原来审的" not in d._store_pool[0][2].text()
    QTest.mouseClick(n_, Qt.LeftButton, pos=QPoint(5, 5))         # 点在店名文字上也算
    app.processEvents()
    assert picked == [2]
    d.show_stores(rows, 0.0, picked.append, origin=None)
    assert not d._store_pool[1][2].text().startswith("原来审的")


def test_store_row_click_on_text_with_copy_helper():
    """真程序装了全程序「文字可选中复制」（CopyHelper）：各店那几行第一次画出来时正在看的那一行没设成能点，
    店名 / 数字被做成可选中的文字 → 以后点字被文字拿走、没反应（2026-12-04 用户电脑真鼠标 125 次 49 次没反应）"""
    from PySide6.QtCore import QPoint, QEvent
    from PySide6.QtTest import QTest
    from erp_widgets import CopyHelper
    from item_drawer import ItemDrawer
    helper = CopyHelper(app)
    app.installEventFilter(helper)
    try:
        d = ItemDrawer(350)
        d.resize(350, 900)
        d.show()
        picked = []
        first = [("FOIANO", 3.0, "", 1, False, 1, False), ("MARLIA", 0.0, "", 1, False, 2, False),
                 ("S.FILIPPO", 0.0, "", 1, True, 3, True)]                    # 先看 S.FILIPPO
        d.show_stores(first, 0.0, picked.append)
        app.processEvents()
        d.show_stores([r[:4] + (r[5] == 2, r[5], r[5] == 2) for r in first], 0.0, picked.append)   # 再回 MARLIA
        app.processEvents()
        row, n_, r_, _v = d._store_pool[2]                                            # S.FILIPPO 那一行
        assert not (n_.textInteractionFlags() & Qt.TextSelectableByMouse)
        QTest.mouseClick(n_, Qt.LeftButton, pos=QPoint(5, 5))
        QTest.mouseClick(r_, Qt.LeftButton, pos=QPoint(5, 5))
        app.processEvents()
        assert picked == [3, 3]
    finally:
        app.removeEventFilter(helper)


def test_decision_card_height_fixed():
    """结论卡高度不随有没有标签变：下面各店那几行不上下跳（双击第二下会点到旁边那家）"""
    from item_drawer import ItemDrawer
    d = ItemDrawer(350)
    d.resize(350, 900)
    d.show()
    d.show_decision("不订", "muted", 0, ("建议", 0), ("订货", 0))
    d.show_tags([], "")
    app.processEvents()
    h0 = d.dec.sizeHint().height()
    d.show_tags([("慢销", "warn")], "x")
    app.processEvents()
    assert d.dec.sizeHint().height() == h0
