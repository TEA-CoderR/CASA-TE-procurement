"""2026-12-01 用户：订货明细列表要像 Excel 一样好用（缩放、表头分行、图片单独一列、像 Excel 一样改箱数）"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_parse_boxes_from_excel_column():
    import store_detail_window as SW
    assert SW.parse_boxes("2\r\n3\r\n\r\n4\r\n") == [2, 3, 0, 4]          # 空格子 = 0，最后的换行不算
    assert SW.parse_boxes("5\tfoo\n1,0\n") == [5, 1]                      # 一行好几格只取第一格；1,0 = 1
    assert SW.parse_boxes("") == []
    assert SW.parse_boxes("0.5\n0,25\n") == [0.5, 0.25]                       # 小数可以（凑 BMS 拼箱，2026-12-03）
    for bad in ("1\nabc\n", "-2"):
        with pytest.raises(ValueError):
            SW.parse_boxes(bad)                                           # 有一格不对：整个不粘
    with pytest.raises(ValueError) as e:
        SW.parse_boxes("1\n2\nx")
    assert e.value.args == (3, "x")


def test_big_boxes_flags_amount_and_pieces_pasted_as_boxes():
    import store_detail_window as SW
    assert SW.big_boxes(2, 12, 5, 2) == ""
    assert SW.big_boxes(20, 12, 5, 2) != ""                               # €1,200
    assert SW.big_boxes(24, 1, 1, 2) != ""                                # 24 箱，建议 2 箱：多半把件数当箱数
    assert SW.big_boxes(12, 1, 1, 10) == ""                               # 和建议差不多
    assert SW.big_boxes(5, 1, 1, 0) == ""                                 # 箱数不多


def test_image_column_first_and_keeps_saved_order():
    import store_detail_window as SW
    assert SW._ORDER.index(SW.IMG_K) == SW._ORDER.index(SW.NO_K) + 1     # 和订单文件一样：NO. 后面就是图片
    assert len(set(SW._ORDER)) == len(SW._ORDER) == SW.MARK_K + 1


def test_wrap_header_grows_when_column_narrow():
    from PySide6.QtWidgets import QTableWidget
    from erp_widgets import WrapHeader
    _app()
    t = QTableWidget(0, 2)
    t.setHorizontalHeaderLabels(["Codice Fornitore", "NO."])
    h = WrapHeader.install(t)
    t.setColumnWidth(0, 400)
    one = h.sizeHint().height()
    assert h.lines(0) == 1
    t.setColumnWidth(0, h.word_width("Codice Fornitore"))                # 最长的词放得下，整句放不下 → 两行
    assert h.lines(0) == 2 and h.sizeHint().height() > one
    t.setHorizontalHeaderLabels(["A B C D E F G H I J K", "NO."])
    t.setColumnWidth(0, h.word_width("A"))
    assert h.lines(0) == 3                                                # 最多 3 行


def test_stepper_editor_enter_commits():
    """以前加减器委托吃掉了编辑框的键盘：回车不确定，要点别处才存"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QTableWidget, QTableWidgetItem, QAbstractItemView
    from erp_widgets import StepperDelegate
    app = _app()
    t = QTableWidget(2, 1)
    for r in range(2):
        it = QTableWidgetItem("1")
        it.setFlags(it.flags() | Qt.ItemIsEditable)
        t.setItem(r, 0, it)
    StepperDelegate.install(t, 0)
    t.show()
    t.setCurrentCell(0, 0)
    t.editItem(t.item(0, 0))
    app.processEvents()
    ed = app.focusWidget()
    ed.selectAll()
    QTest.keyClicks(ed, "7")
    QTest.keyClick(ed, Qt.Key_Return)
    for _ in range(3):
        app.processEvents()
    assert t.item(0, 0).text() == "7" and t.state() != QAbstractItemView.EditingState
    t.close()
