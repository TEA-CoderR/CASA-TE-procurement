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


def test_page_thumbs(tmp_path, monkeypatch):
    """商品名左边有小图（取图用条码，没有条码用数据库里编号的条码）；设置里关了图片就不加"""
    import main as M
    import bms_split_page as P
    import product_images as PI
    monkeypatch.setattr(B, "edits_path", lambda: str(tmp_path / "edits.json"))
    plan = B.read_plan(_nuncas(tmp_path))
    o = {"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}
    t = B.finish(B.build_task(o, plan, [_arr(1, date(2026, 12, 1), "NUNCAS", [("354326", "", 36, "")])], {}))
    for show, want in ((True, True), (False, False)):
        win = _Win()
        pg = P.BmsSplitPage(win, {"show_images": show}, M._UI)
        pg.refresh = lambda: None
        win.setCentralWidget(pg.build())
        pg._loaded(({"tasks": [t], "unmatched": [], "errors": [], "today": date(2026, 12, 2),
                     "barcodes": {"354326": ["8001234567890"]}}, None))
        d = pg.t.itemDelegateForColumn(0)
        assert isinstance(d, PI.ThumbDelegate) is want
        if want:
            k = next(k for k in range(pg.t.rowCount()) if pg._cell_line(k)["code"] == "354326")
            x = pg._cell_line(k)
            assert d._ean(pg.t.model().index(k, 0)) == (x["ean"] or "8001234567890")


def test_page_swap_confirm_and_unlink(tmp_path, monkeypatch):
    """疑似换条码：选中那一行出现「是同一商品 / 不是同一商品」；确认后按原商品分，取消关联又回来"""
    import main as M
    import bms_split_page as P
    from test_bms_split import _dopla, _dopla_arrival
    monkeypatch.setattr(B, "edits_path", lambda: str(tmp_path / "edits.json"))
    monkeypatch.setattr(B, "links_path", lambda: str(tmp_path / "links.json"))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    plan = B.read_plan(_dopla(tmp_path))
    o = {"id": "o1", "date": date(2026, 10, 1), "supplier": "DOPLA"}
    t = B.finish(B.build_task(o, plan, [_dopla_arrival()], {}))
    t["_plan"] = plan
    win = _Win()
    pg = P.BmsSplitPage(win, {"show_images": False}, M._UI)
    pg.refresh = lambda: None
    win.setCentralWidget(pg.build())
    pg._loaded(({"tasks": [t], "unmatched": [], "errors": [], "today": date(2026, 12, 2), "ctx": {"barcodes": {}}}, None))
    k = next(k for k in range(pg.t.rowCount()) if pg._cell_line(k).get("swap"))
    assert pg.t.item(k, 2).text() == "疑似换条码"
    pg.t.selectRow(k)
    assert not pg.b_same.isHidden() and not pg.b_notsame.isHidden()
    pg._swap(True)
    rosa = next(x for x in pg.cur["lines"] if x["code"] == "184394")
    assert rosa["A"] == 30 and rosa["swap_in"] and B.load_links()["yes"]
    k = next(k for k in range(pg.t.rowCount()) if pg._cell_line(k) is rosa)
    pg.t.selectRow(k)
    assert not pg.b_unlink.isHidden()
    pg._unlink()
    assert not B.load_links()["yes"]
    assert any(x.get("swap") for x in pg.cur["lines"])


def test_manual_dialog_reads_and_records(tmp_path, monkeypatch):
    import main as M
    import bms_split_page as P
    from test_bms_split import _carico
    monkeypatch.setattr(B, "manual_path", lambda: str(tmp_path / "manual.json"))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    win = _Win()
    pg = P.BmsSplitPage(win, {"show_images": False}, M._UI)
    pg.refresh = lambda: None
    win.setCentralWidget(pg.build())
    rc = _carico(str(tmp_path / "CARICO-9NUNCAS.xlsx"), [["354326", "8001704402284", "", "WOOL 2", 3.85, 6, 48]])
    d = P.ManualDialog(win, pg)
    d.e_rc.setText(rc)
    d.e_plan.setText(_nuncas(tmp_path))
    d._go()
    assert d.result_id == "m:CARICO-9NUNCAS" and B.load_manual()["uploads"][0]["supplier"] == "NUNCAS"  # 没填名字：按文件名猜
    d2 = P.ManualDialog(win, pg)
    d2.e_rc.setText(str(tmp_path / "CARICO-9NUNCAS.xlsx"))
    d2.e_plan.setText(rc)                     # 分货单选错（选成入库记录）：报错、不记
    d2._go()
    assert d2.result_id is None


def test_page_barcode_column_and_stores(tmp_path, monkeypatch):
    """条码列默认显示；「凑单门店」勾 FI / SM / SC → 重算这张单，可以撤销（用户 12-05 GLOBO）"""
    import main as M
    import bms_split_page as P
    from test_bms_split import _globo, _globo_arr
    monkeypatch.setattr(B, "edits_path", lambda: str(tmp_path / "edits.json"))
    monkeypatch.setattr(B, "manual_path", lambda: str(tmp_path / "manual.json"))
    monkeypatch.setattr(B, "links_path", lambda: str(tmp_path / "links.json"))
    plan = _globo(tmp_path)
    o = {"id": "g", "date": date(2026, 11, 22), "supplier": "GLOBO"}
    t = B.finish(B.build_task(o, plan, [_globo_arr()], {}))
    t["_plan"] = plan
    win = _Win()
    acts = []
    win.show_toast = lambda m, *a, **k: acts.append(k.get("action"))
    pg = P.BmsSplitPage(win, {}, M._UI)
    pg.refresh = lambda: None
    win.setCentralWidget(pg.build())
    pg._loaded(({"tasks": [t], "unmatched": [], "errors": [], "today": date(2026, 12, 5), "ctx": {}}, None))
    assert not pg.t.isColumnHidden(1)
    k = next(k for k in range(pg.t.rowCount()) if pg._cell_line(k)["code"] == "188490")
    assert pg.t.item(k, 1).text() == "8014966411185"
    assert "FI · SM · SC" in pg.d_sub.text()                          # 提示按到货推测的门店
    dlg = P.StoresDialog(win, t)
    assert [s for s, cb in dlg.boxes.items() if cb.isChecked()] == ["3", "4", "5"]

    class _D:
        def __init__(self, *_a):
            self.chosen = ["3", "4", "5"]

        def exec(self):
            return P.QDialog.Accepted
    monkeypatch.setattr(P, "StoresDialog", _D)
    pg._set_stores()
    assert pg.cur["stores"] == ["3", "4", "5"] and pg.cur["stores_how"] == "manual"
    assert B.load_manual()["stores"]["g"] == ["3", "4", "5"]
    acts[-1][1]()                                                      # 撤销
    assert pg.cur["stores_how"] == "plan" and "g" not in B.load_manual()["stores"]


def test_page_shared_notes_follow_colleague(tmp_path, monkeypatch):
    """共享记录（2026-12-11）：这台电脑改的写进同步文件夹；同事改的看着这一页时自动套上（不读数据库）"""
    import main as M
    import bms_split_page as P
    import bms_split_notes as N
    import commands as C
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    plan = B.read_plan(_nuncas(tmp_path))
    o = {"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}
    t = B.finish(B.build_task(o, plan, [_arr(1, date(2026, 12, 1), "NUNCAS", [("354326", "", 48, "")])], {}))
    t["_plan"] = plan
    folder = str(tmp_path / N.DIR)
    mine = N.SharedNotes(folder, me="anna", host="PC1").reload()
    win = _Win()
    pg = P.BmsSplitPage(win, {"show_images": False}, M._UI)
    pg.refresh = lambda: None
    win.setCentralWidget(pg.build())
    win.show()
    pg._loaded(({"tasks": [t], "unmatched": [], "errors": [], "today": date(2026, 12, 2), "ctx": {"barcodes": {}},
                 "notes": mine}, None))
    wool = next(x for x in pg.cur["lines"] if x["code"] == "354326")
    k = next(k for k in range(pg.t.rowCount()) if pg._cell_line(k) is wool)
    pg._stepped(pg.t.item(k, P.C_STORE0), wool["alloc"]["1"] - 1)
    other = N.SharedNotes(folder, me="marco", host="PC2").reload()
    assert other.edits["o1"][wool["key"]]["1"] == 6                     # 同事电脑读得到
    other.set_cells("o1", [(wool["key"], "2", 6), (wool["key"], "bms", 12)])
    other.set_stores("o1", ["1", "2"])
    pg._sync_notes()
    w2 = next(x for x in pg.cur["lines"] if x["code"] == "354326")
    assert w2["alloc"]["2"] == 6 and w2["bms"] == 12 and pg.cur["stores"] == ["1", "2"]
