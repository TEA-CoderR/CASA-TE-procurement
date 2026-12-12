"""藏起来的列不能在表头上占位置（2026-12-12 品牌供应商 Griglia 原表右边一大片空白、往右滚几列被冻结列盖住）"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QTableWidget, QHeaderView, QTableWidgetItem

app = QApplication.instance() or QApplication(sys.argv)


def _used(t):
    hh = t.horizontalHeader()
    return hh.length(), sum(hh.sectionSize(c) for c in range(hh.count()))


def test_hidden_columns_take_no_space():
    """ColumnChooser 藏列 → 马上改宽度（TableSortFilter 第一次按内容定宽 / 记住的列宽）：表头长度 = 看得见的列加起来"""
    from erp_widgets import ColumnChooser
    t = QTableWidget(3, 10)
    t.resize(800, 300)
    t.show()
    app.processEvents()
    hh = t.horizontalHeader()
    hh.setSectionResizeMode(QHeaderView.ResizeToContents)
    app.processEvents()
    t.setColumnCount(30)
    for c in range(30):
        t.setItem(0, c, QTableWidgetItem("x" * 20))
    cfg = {}
    ColumnChooser(t, cfg, "k", list(range(30)), lambda: None, forced=lambda: set(range(10, 30)))
    for c in range(30):
        hh.setSectionResizeMode(c, QHeaderView.Interactive)
    for c in range(30):
        t.resizeColumnToContents(c)
    app.processEvents()
    n, vis = _used(t)
    assert n == vis
    assert hh.sectionPosition(29) == hh.sectionPosition(9) + hh.sectionSize(9)
