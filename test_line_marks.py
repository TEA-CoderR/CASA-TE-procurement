"""订货明细标颜色（2026-12-10 用户：右键单元格像 Excel 一样标颜色，按颜色筛选 / 排序；AI 拿不准的也标出来）"""
import os
import sys
import types
from datetime import date

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem

app = QApplication.instance() or QApplication(sys.argv)

import line_marks as LM  # noqa: E402
import store_detail_window as SW  # noqa: E402
from erp_widgets import MARK_ROLE  # noqa: E402


def test_put_merge_clear_prune_and_sort():
    cfg = {}
    k = LM.key("sais", 1, "348840")
    assert k == "SAIS|1|348840"
    assert LM.put(cfg, k, "红", [5], "拿不准", "Claude", today=date(2026, 12, 10)) is None
    LM.put(cfg, k, "红色", [16])                    # 同色再标别的格：合在一起，备注留着
    e = LM.get(cfg, k)
    assert e["c"] == "red" and e["f"] == [5, 16] and e["n"] == "拿不准"
    assert LM.covers(e, 16) and not LM.covers(e, 3)
    LM.put(cfg, k, "green")                          # 整行
    assert LM.covers(LM.get(cfg, k), 3) and LM.label(LM.get(cfg, k)) == "● 绿色"
    assert LM.sort_key(LM.get(cfg, LM.key("X", 1, "1"))) == 99 and LM.sort_key({"c": "red"}) == 0
    with pytest.raises(ValueError):
        LM.color_key("粉色")
    assert LM.clear(cfg, k)["c"] == "green" and LM.get(cfg, k) is None
    LM.put(cfg, k, "blue", today=date(2026, 9, 1))
    assert LM.prune(cfg, today=date(2026, 12, 10)) == 1 and not cfg[LM.CFG]


def test_marks_not_synced_to_colleagues():
    import company_sync as CS
    assert "color_marks" in CS.SKIP_IN["store_orders"] and "color_marks" in CS.SKIP_IN["store_pdv"]


class _W:
    _mark_key = SW.DetailWindow._mark_key
    _mark = SW.DetailWindow._mark
    _style_mark = SW.DetailWindow._style_mark
    refresh_marks = SW.DetailWindow.refresh_marks
    set_marks = SW.DetailWindow.set_marks
    clear_marks = SW.DetailWindow.clear_marks

    def __init__(self):
        self.page = types.SimpleNamespace(cfg={}, settings={"user_name": "Lun"})
        sc = {"path": "/a", "name": "SAIS"}
        self.detail = [(sc, {"row": 5, "code": "348840"}, 1), (sc, {"row": 6, "code": "348838"}, 1)]
        self.pos = [0, 1]
        self._loading = False
        self.f_view = types.SimpleNamespace(currentData=lambda: "all")
        self.table = QTableWidget(2, len(SW._ORDER))
        for r in range(2):
            for c in range(len(SW._ORDER)):
                self.table.setItem(r, c, QTableWidgetItem(""))
            self.table.item(r, 0).setData(SW.DI_ROLE, r)
        self.flashed = []

    def flash(self, t):
        self.flashed.append(t)


def test_detail_window_cell_and_row_marks(monkeypatch):
    monkeypatch.setattr(SW, "save_settings", lambda s: None)
    w = _W()
    t = w.table
    w.set_marks([0], "red", [5])                       # 只标「名称」这一格
    mc = SW._col(SW.MARK_K)
    assert t.item(0, mc).text() == "● 红色" and t.item(0, mc).data(SW.KEY_ROLE) == 0
    assert t.item(0, SW._col(5)).data(MARK_ROLE) is not None and t.item(0, SW._col(3)).data(MARK_ROLE) is None
    assert "Lun" in t.item(0, mc).toolTip() and t.item(1, mc).text() == ""
    w.set_marks([1], "yellow")                          # 整行
    assert all(t.item(1, c).data(MARK_ROLE) is not None for c in range(t.columnCount()))
    w.clear_marks([0, 1])
    assert t.item(0, mc).text() == "" and t.item(0, SW._col(5)).data(MARK_ROLE) is None
    assert all(t.item(1, c).data(MARK_ROLE) is None for c in range(t.columnCount()))
    assert w.flashed[-1].endswith("2 行")


def test_mcp_mark_lines_goes_to_window(tmp_path, monkeypatch):
    import agent_tools as AT
    import commands as C
    import mcp_bridge as MB
    import settings as ST
    from test_agent import _pdv_setup
    settings, _ = _pdv_setup(tmp_path, monkeypatch)
    calc = C.store_compute(settings, "pdv", "周一", db=object(), log=lambda m: None)
    ui = calc.pop("_ui")
    row = calc["schede"][0]["items"][0]["row"]
    refreshed = []
    page = types.SimpleNamespace(calc=calc, colli=ui["colli"], edited=set(), cfg=settings.setdefault("store_pdv", {}),
                                 settings=settings, TITLE="门店采购",
                                 detail_win=types.SimpleNamespace(refresh_marks=lambda: refreshed.append(1), flash=lambda t: None))
    monkeypatch.setattr(ST, "save_settings", lambda s: None)
    win = types.SimpleNamespace(store_pdv=page, store_orders=None, log=lambda t: None, show_toast=lambda t: None)
    ctx = {"settings": settings, "log": lambda m: None, "live": MB.Live(win, lambda fn, wait=True, **k: fn())}
    tools = {t.name: t for t in AT.build_tools()}
    out = tools["store_mark_lines"].run(ctx, {"kind": "pdv", "marks": [
        {"supplier": "PROVA", "store": "FOIANO", "row": row, "color": "黄色", "note": "去年夏天才卖，拿不准"}]})
    assert "窗口" in out and refreshed
    lines = tools["store_supplier_lines"].run(ctx, {"kind": "pdv", "supplier": "PROVA", "store": "FOIANO"})
    assert any(x["颜色标记"] == "黄色：去年夏天才卖，拿不准" for x in lines if x["行"] == row)
    tools["store_mark_lines"].run(ctx, {"kind": "pdv", "marks": [{"supplier": "PROVA", "store": "1", "row": row, "color": "清除"}]})
    assert not page.cfg[LM.CFG]
