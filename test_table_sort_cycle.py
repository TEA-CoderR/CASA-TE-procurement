"""点表头：升序 → 降序 → 原来的顺序（2026-12-06 用户：检查清单怎么变回按门店清单的顺序）"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PySide6.QtWidgets import QApplication, QTableWidget

app = QApplication.instance() or QApplication(sys.argv)

from erp_widgets import TableSortFilter


def test_header_click_cycles_back_to_original_order():
    data = ["b", "c", "a"]
    t = QTableWidget(0, 1)
    ctl = TableSortFilter(t, lambda: len(data), lambda i, c: data[i], lambda i, k: None)
    ctl.render()
    order = lambda: [data[i] for i in ctl.visible]
    assert order() == ["b", "c", "a"]
    ctl._clicked(0)
    assert order() == ["a", "b", "c"]
    ctl._clicked(0)
    assert order() == ["c", "b", "a"]
    ctl._clicked(0)
    assert order() == ["b", "c", "a"] and ctl.sort_col is None
