"""SELL OUT 页：查完填表（行的文字 / 合计在后台算，2026-12-10），换视图、筛选后合计对"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMainWindow

app = QApplication.instance() or QApplication(sys.argv)


class _Win(QMainWindow):
    def log(self, *a, **k):
        pass

    def show_toast(self, *a, **k):
        pass

    def set_badge(self, *a, **k):
        pass

    def notify(self, *a, **k):
        pass


def test_fill_table_rows_and_total(monkeypatch):
    import main as M
    import sellout as SO
    import sellout_page as P
    from test_sellout import _run
    monkeypatch.setattr("settings.save_settings", lambda s: None)
    res = _run(monkeypatch)
    pg = P.SelloutPage(_Win(), {"show_images": False}, M._UI)
    pg.build()
    pg._done_inner((res, None))
    assert len(pg.rows) == len(pg._groups(pg.view)) > 0
    assert pg._tot_all["sv"] == SO.total([r for r, _d, _k in pg.rows])["sv"]
    for v in ("sup", "store", "item"):
        pg.set_view(v)
        assert len(pg.rows) == len(pg._groups(v))
