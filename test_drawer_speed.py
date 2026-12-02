"""订货明细上下翻卡顿（2026-12-02）：详情栏不重复套样式、不每次重建控件；没有图的商品画表格时不再查硬盘"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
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
