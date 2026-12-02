"""BMS 分货页：建页面、填一张单、加减器改件数、确认、恢复程序建议（不连数据库，用造的数据）"""
import os
import sys
from datetime import date

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

import bms_split as B
from test_bms_split import _nuncas, _arr

app = QApplication.instance() or QApplication(sys.argv)


class _Win(QMainWindow):
    def __init__(self):
        super().__init__()
        self.toasts = []

    def log(self, m):
        pass

    def show_toast(self, m, *a, **k):
        self.toasts.append(m)

    def notify(self, m):
        pass


def test_page_edit_ack_reset(tmp_path, monkeypatch):
    import main as M
    import bms_split_page as P
    monkeypatch.setattr(B, "edits_path", lambda: str(tmp_path / "edits.json"))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    plan = B.read_plan(_nuncas(tmp_path))
    o = {"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}
    t = B.finish(B.build_task(o, plan, [_arr(1, date(2026, 12, 1), "NUNCAS", [("354326", "", 36, ""),
                                                                            ("354321", "", 12, "")])], {}))
    win = _Win()
    pg = P.BmsSplitPage(win, {}, M._UI)
    pg.refresh = lambda: None
    win.setCentralWidget(pg.build())
    pg._loaded(({"tasks": [t], "unmatched": [], "errors": [], "today": date(2026, 12, 2)}, None))
    assert pg.cur is t and pg.t.rowCount() == 2
    wool = next(x for x in t["lines"] if x["code"] == "354326")
    k = next(k for k in range(pg.t.rowCount()) if pg._cell_line(k) is wool)
    before = wool["alloc"].get("1", 0)
    pg._stepped(pg.t.item(k, P.C_STORE0), before + 1)                 # 加一格 = 加一个单位（半箱 6 件）
    assert wool["alloc"]["1"] == before + 6 and wool["bms"] == -6 and B.level(wool) == B.BLOCK
    assert B.load_edits()["o1"][wool["key"]]["1"] == before + 6        # 记在本机
    pg._stepped(pg.t.item(k, P.C_STORE0), before - 1)
    pg.t.selectRow(k)
    pg._ack()
    assert wool["acked"] and win.toasts
    pg._reset()
    assert not wool["acked"] and wool["alloc"] == {s: n for s, n in wool["suggested"].items() if n or s in wool["planned"]}
    assert B.load_edits().get("o1") in (None, {})
