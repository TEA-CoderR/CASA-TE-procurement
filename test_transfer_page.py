"""调货页 + 新建手动调货单窗口（不连数据库、不连平台，用造的数据）"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

app = QApplication.instance() or QApplication(sys.argv)

INFO = {"by_ean": {"8001": {"code": "4401", "ean": "8001", "name": "DASH", "dept": "D", "sup": "M", "price": 6.5,
                            "stock": {3: 40.0, 5: 2.0}}}, "by_code": {}}


class _Win(QMainWindow):
    def __init__(self):
        super().__init__()
        self.badges, self.toasts = {}, []

    def set_badge(self, k, v):
        self.badges[k] = v

    def show_toast(self, m, *a, **k):
        self.toasts.append(m)


def test_page_and_manual_dialog(tmp_path, monkeypatch):
    import main as M
    import commands as C
    import transfer_page as P
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    settings = {"tracking": {"folder": str(tmp_path)}, "show_images": False}
    monkeypatch.setattr("settings.save_settings", lambda s: None)
    win = _Win()
    pg = P.TransferPage(win, settings, M._UI)
    pg.build()
    assert pg.board is not None and pg.s_draft.value.text() == "0"

    d = P.ManualTransferDialog(win, M._UI, settings, pg.board.book)
    d._set_store(d.c_from, 3)
    d._set_store(d.c_to, 5)
    d.info = INFO
    d.rows = [{"ean": "8001", "code": "", "name": "", "qty": 4}, {"ean": "9", "code": "", "name": "X", "qty": 1}]
    d._rebuild()
    assert d.res["blocked"] == 1 and len(d.res["sheets"]) == 1
    d._set_qty(0, 50)                               # 超过调出店库存 → 要核对
    assert d.res["lines"][0]["qty"] == 50 and d.res["review"] == 1
    d._swap()
    assert d.stores() == (5, 3) and d.res["sheets"][0]["frm"] == 5
    d._swap()
    d.create()
    ids, undo, approve = d.created
    assert approve and len(ids) == 1
    t = pg.board.book.reload().trs[ids[0]]
    assert t["state"] == "approved" and t["lines"][0]["qty"] == 50 and t["frm"] == 3 and t["to"] == 5
    monkeypatch.setattr(pg.board, "sync", lambda quiet=False: None)
    pg.board.show_undo(undo, "x", ids)
    pg._paint()
    assert pg.s_pick.value.text() == "1"
