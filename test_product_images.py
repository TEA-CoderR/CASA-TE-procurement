"""商品图片（product_images.py）：条码整理、服务器文件夹名、没有图的标记"""
import os
import time

import product_images as PI


def test_norm_ean_and_candidates():
    assert PI.norm_ean(" 8002910029470 ") == "8002910029470"
    assert PI.norm_ean(8002910029470.0) == "8002910029470"
    assert PI.norm_ean("ABC") == "" and PI.norm_ean(None) == "" and PI.norm_ean("123") == ""
    assert PI.candidates("8002910029470") == ["8002910029470"]
    assert PI.candidates("83887775320") == ["83887775320", "0083887775320"]     # 数据库去掉了前面的 0
    assert PI.DEFAULT_URL.format(ean="8002910029470") == "https://img.casaete.top/prodotti/8002910029470/01.webp"


def test_missing_marker_expires(tmp_path):
    st = PI.ImageStore(str(tmp_path), enabled=True)
    assert not st.known_missing("8002910029470")
    p = st._miss("8002910029470")
    open(p, "w").close()
    assert st.known_missing("8002910029470")
    old = time.time() - (PI.MISS_DAYS + 1) * 86400
    os.utime(p, (old, old))
    assert not st.known_missing("8002910029470")                                 # 过了 7 天再问一次


def test_thumb_size_and_row_height():
    import product_images as PI
    assert PI.thumb_size({}) == 64
    assert PI.thumb_size({"image_size": "s"}) == 40
    assert PI.thumb_size({"image_size": "l"}) == 96
    assert PI.row_height({"image_size": "l"}) == 104
    assert PI.row_height({"show_images": False, "image_size": "l"}) == 34
    assert PI.row_height({"image_size": "s"}) == 48


def test_403_not_marked_missing_and_old_markers_cleared(tmp_path):
    d = str(tmp_path)
    open(os.path.join(d, "8002910029470.none"), "w").close()          # 旧版本记下的「没有图」
    st = PI.ImageStore(d, enabled=True)
    assert not os.path.exists(os.path.join(d, "8002910029470.none"))  # 作废一次
    PI.ImageStore(d, enabled=True)                                     # 第二次打开不再清

    class R:
        def __init__(self, code):
            self.status_code, self.content = code, b""

    class S:
        def __init__(self, code):
            self.code = code

        def get(self, url, timeout=0):
            return R(self.code)
    st._session = S(403)
    st._fetch("8002910029471")
    assert not st.known_missing("8002910029471")                       # 服务器拒绝：不当成没有图
    st._session = S(404)
    st._fetch("8002910029472")
    assert st.known_missing("8002910029472")                           # 真没有：记一天


def test_double_click_thumb_opens_preview_only(tmp_path, monkeypatch):
    """双击表格里的小图 → 只放大看大图（表格自己的双击，例如打开商品详情，不能也跟着开）；双击名称文字 → 照原来"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem
    from PySide6.QtGui import QImage, QColor
    from PySide6.QtCore import Qt, QPoint
    from PySide6.QtTest import QTest
    app = QApplication.instance() or QApplication([])
    st = PI.ImageStore(str(tmp_path), enabled=True)
    monkeypatch.setattr(PI, "_STORE", st)
    ean = "8002910029470"
    img = QImage(50, 50, QImage.Format_RGB32)
    img.fill(QColor("red"))
    img.save(st._png(ean))
    shown, opened = [], []
    monkeypatch.setattr(PI, "preview", lambda parent, e, settings=None, title=None: shown.append((e, title)))
    t = QTableWidget(1, 2)
    t.setItem(0, 0, QTableWidgetItem("SAPONE"))
    t.setItem(0, 1, QTableWidgetItem(ean))
    t.setColumnWidth(0, 300)
    t.verticalHeader().setDefaultSectionSize(48)
    t.setItemDelegateForColumn(0, PI.ThumbDelegate(t, 1, 40, {}))
    t.cellDoubleClicked.connect(lambda k, c: opened.append((k, c)))
    t.resize(500, 200)
    t.show()
    app.processEvents()
    r = t.visualRect(t.model().index(0, 0))

    def dbl(x):
        p = QPoint(r.left() + x, r.center().y())
        QTest.mouseClick(t.viewport(), Qt.LeftButton, Qt.NoModifier, p)
        QTest.mouseDClick(t.viewport(), Qt.LeftButton, Qt.NoModifier, p)
        app.processEvents()

    dbl(20)                                                             # 小图上：只放大
    assert shown == [(ean, "SAPONE")] and opened == []
    dbl(200)                                                            # 名称文字上：照原来（不放大）
    assert shown == [(ean, "SAPONE")] and opened == [(0, 0)]
    t.item(0, 0).setText("")                                            # 只有图的「图片」列：整格都算
    dbl(200)
    assert len(shown) == 2 and opened == [(0, 0)]
    t.close()
