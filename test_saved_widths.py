"""记住的列宽（2026-12-12）：商品申请列表每次打开商品列加宽 74、越存越宽（5652）→ 先加图片再套列宽；离谱的记住宽度不用"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QTableWidget, QHeaderView

import erp_widgets as W
import product_images as PI

app = QApplication.instance() or QApplication([])


def _table():
    t = QTableWidget(0, 3)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    for c in range(3):
        t.setColumnWidth(c, 100)
    return t


def _open(cfg, settings):
    """照 request_page：先 add_thumbs 再 remember，然后像拖过一样存一次"""
    t = _table()
    PI.add_thumbs(t, 1, 2, settings)
    ctl = W.TableSortFilter(t, lambda: 0, lambda r, c: "", lambda r, c: None)
    ctl.remember(cfg, "list", lambda: None, [0, 1, 2])
    n = t.columnCount()
    cfg["list_widths"] = {str(c): t.columnWidth(c) for c in range(n)}
    return t


def test_reopen_does_not_grow_name_column():
    cfg, settings = {}, {"show_images": True}
    w = [_open(cfg, settings).columnWidth(1) for _ in range(4)]
    assert len(set(w)) == 1 and w[0] < 300


def test_absurd_saved_width_ignored():
    assert W.saved_width_ok(360) and not W.saved_width_ok(5652) and not W.saved_width_ok(10) and not W.saved_width_ok("x")
    cfg = {"list_widths": {"1": 5652, "0": 150}}
    t = _table()
    ctl = W.TableSortFilter(t, lambda: 0, lambda r, c: "", lambda r, c: None)
    ctl.remember(cfg, "list", lambda: None, [0, 1, 2])
    assert t.columnWidth(1) == 100 and t.columnWidth(0) == 150
