"""修改订单（2026-12-12）：窗口里改箱数 / 去向 → 重新写订单文件、汇总文件、订单跟踪、配货汇总表；已发出的单锁住 / 解锁 / 要重发"""
import os

from openpyxl import Workbook, load_workbook

import order_edit as OE
import order_resync as RS
import order_tracking as OT
import store_orders as S
from test_order_resync import _setup, _set


def _lines(state):
    return {sid: dict(v) for sid, v in state["lines"].items()}


def _run_summary(folder, sc, rows):
    """照 export_summary 的样子写一张配货汇总表（生成订单\\日期\\第NN次\\配货汇总_日月.xlsx）"""
    p = os.path.join(os.path.dirname(folder), "配货汇总_0112.xlsx")
    wb = Workbook()
    ws = wb.active
    ws.title = "配货汇总"
    ws.append(["星期", "供应商", "起订条件", "去向", "箱数", "金额 €", "状态", "凑单加了", "凑单金额 €",
               "借给 BMS 箱数", "借给 BMS 金额 €", "说明"])
    ws.append(["周二", "PROVA", "€100", "FOIANO", 30, 360.0, "直接送店"])
    ws.append(["周二", "PROVA", "€100", "MARLIA", 0, 0, "不用订"])
    ws.append(["周二", "PROVA", "€100", "S.FILIPPO", 0, 0, "并入 BMS"])
    ws.append(["周二", "PROVA", "€100", "BMS", 5, 60.0, "BMS 分货", None, None, None, None, "合并：S.FILIPPO"])
    ws.append([])
    ws.append(["", "", "", "直接送店合计", 30, 360.0])
    ws.append(["", "", "", "BMS 合计", 5, 60.0])
    ws.append(["", "", "", "采购总额", 35, 420.0])
    ws2 = wb.create_sheet("订货明细")
    ws2.append(["星期", "供应商", "门店", "去向", "商品编号", "条码", "名称", "每箱件数", "件价", "订货箱数", "金额 €", "备注"])
    by = {it["row"]: it for it in sc["items"]}
    ws2.append(["周二", "PROVA", "FOIANO", "FOIANO", S.item_code(by[rows[0]]), by[rows[0]]["ean"], "ART 0", 6, 2.0, 30, 360.0, ""])
    ws2.append(["周二", "PROVA", "S.FILIPPO", "BMS", S.item_code(by[rows[1]]), by[rows[1]]["ean"], "ART 1", 6, 2.0, 5, 60.0, ""])
    wb.save(p)
    return p


def test_load_and_change_boxes_rewrites_files_tracking_and_summary(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {3: {1: 5}})
    run = _run_summary(folder, sc, rows)
    state = OE.load(mp, st)
    assert state["lines"] == {1: {rows[0]: 30}, 3: {rows[1]: 5}} and state["dest"] == {1: "direct", 3: "bms"}
    assert set(state["orders"]) == {1, "BMS"} and not state["sent"]
    ln = _lines(state)
    ln[1][rows[0]] = 20
    ln[1][rows[2]] = 2                                   # 新加一个商品
    res = OE.build(state, ln, state["dest"])
    assert not res["errors"] and res["changed"]
    assert [(c["sid"], c["row"], c["old"], c["new"]) for c in res["cells"]] == [(1, rows[0], 30, 20), (1, rows[2], 0, 2)]
    txt = OE.plan_text(state, res)
    assert any("Ordine_PROVA_FOIANO_0112.xlsx：重新生成" in x for x in txt["files"])
    assert any("€360.00 → €264.00" in x for x in txt["orders"])
    out = OE.apply(state, res, st, actor="t")
    st.reload()
    day = RS.load_meta(mp)["day"]
    o = st.orders[OT.draft_id("store_orders", day, "1", "PROVA")]
    assert o["colli"] == 22 and o["amount"] == 22 * 12 and not o.get("resend")
    f1 = os.path.join(folder, "Ordine_PROVA_FOIANO_0112.xlsx")
    assert load_workbook(f1)["FOIANO"][f"H{rows[0]}"].value == 20
    assert not RS.scan(mp)["changed"]                     # 记录跟着更新：再打开没有「Excel 改动」
    ws = load_workbook(run)["配货汇总"]
    assert ws["E2"].value == 22 and ws["F2"].value == 264.0 and "已修改" in ws["L2"].value
    assert ws["F9"].value == 324.0                        # 采购总额 420 - 360 + 264
    d = load_workbook(run)["订货明细"]
    assert d["J2"].value == 20 and d.cell(d.max_row, 10).value == 2 and d.cell(d.max_row, 12).value == "修改后新加"
    # 撤销：文件、订单跟踪、配货汇总表都回去
    OE.undo(out["undo"], st)
    st.reload()
    assert st.orders[OT.draft_id("store_orders", day, "1", "PROVA")]["colli"] == 30
    assert load_workbook(f1)["FOIANO"][f"H{rows[0]}"].value == 30
    assert load_workbook(run)["配货汇总"]["E2"].value == 30
    assert not os.path.exists(os.path.join(folder, "_run_配货汇总_0112.xlsx"))


def test_excel_edits_are_brought_in_not_overwritten(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {})
    f1 = os.path.join(folder, "Ordine_PROVA_FOIANO_0112.xlsx")
    _set(f1, "FOIANO", f"H{rows[1]}", 4)                   # 同事在 Excel 里加了一个商品
    state = OE.load(mp, st)
    assert state["lines"][1] == {rows[0]: 30, rows[1]: 4} and len(state["excel"]["cells"]) == 1
    ln = _lines(state)
    ln[1][rows[0]] = 10
    res = OE.build(state, ln, state["dest"])
    assert sorted((c["row"], c["new"]) for c in res["cells"]) == [(rows[0], 10), (rows[1], 4)]


def test_destination_change_and_none_store_ignored(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}, 2: {0: 40}}, {3: {1: 5}})
    state = OE.load(mp, st)
    ln = _lines(state)
    dest = dict(state["dest"])
    dest[2] = "bms"                                       # MARLIA 直送 → BMS
    ln[5] = {rows[2]: 3}                                  # S.CONCORDIO 填了箱数但去向还是不订
    res = OE.build(state, ln, dest)
    assert res["moves"] == [(2, "direct", "bms")] and res["totals"]["BMS"]["stores"] == [2, 3]
    assert 5 not in res["lines"] and any("S.CONCORDIO" in w for w in res["warns"])
    OE.apply(state, res, st, actor="t")
    st.reload()
    day = RS.load_meta(mp)["day"]
    assert OT.draft_id("store_orders", day, "2", "PROVA") not in st.orders
    assert st.orders[OT.draft_id("store_orders", day, "BMS", "PROVA")]["bms_of"] == ["2", "3"]


def test_checks_block_and_flag(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {3: {1: 5}, 4: {1: 1}})
    state = OE.load(mp, st)
    ln = _lines(state)
    ln[1][rows[0]] = 2.5                                  # 直送不能拆箱
    ln[3][rows[2]] = -1                                   # 负数
    res = OE.build(state, ln, state["dest"])
    assert any("直送门店不能拆箱" in e for e in res["errors"]) and any("要是 0 或正数" in e for e in res["errors"])
    try:
        OE.apply(state, res, st)
        assert False, "有错不能写"
    except RuntimeError:
        pass
    ln = _lines(state)
    ln[1][rows[0]] = 400                                  # 多了 10 倍以上
    ln[4][rows[1]] = 0                                    # BMS 剩 5 箱 · €60 < €100
    res = OE.build(state, ln, state["dest"])
    assert not res["errors"]
    assert any("多了 13 倍" in f for f in res["flags"]) and any("BMS 不够起订量" in f for f in res["flags"])


def test_cover_days_flag_with_demand(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 3}}, {})
    by = {it["row"]: it for it in sc["items"]}
    demand = {1: {OE.item_code(by[rows[0]]): {"inv": 10, "daily": 0.1}}}
    state = OE.load(mp, st, demand=demand)
    ln = _lines(state)
    ln[1][rows[0]] = 10                                   # 10 + 60 件 ÷ 0.1 = 700 天
    res = OE.build(state, ln, state["dest"])
    assert any("订后够卖 700 天" in f for f in res["flags"])


def test_sent_order_locked_then_unlocked_marks_resend(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {3: {1: 5}, 4: {2: 6}})
    day = RS.load_meta(mp)["day"]
    bid = OT.draft_id("store_orders", day, "BMS", "PROVA")
    st.set(bid, {"draft": None, "sent": {"at": "x"}})       # BMS 单已经发出去了
    st.reload()
    state = OE.load(mp, st)
    assert state["sent"] == {"BMS"}
    ln = _lines(state)
    ln[3][rows[1]] = 7
    res = OE.build(state, ln, state["dest"])
    assert any("锁住" in e for e in res["errors"])
    res = OE.build(state, ln, state["dest"], unlocked={"BMS"})
    assert not res["errors"] and res["resend"] == ["BMS"]
    # 解锁了也不能改去向、不能改成 0 箱
    dest = dict(state["dest"])
    dest[4] = "direct"
    assert any("不能改去向" in e for e in OE.build(state, ln, dest, unlocked={"BMS"})["errors"])
    ln0 = _lines(state)
    ln0[3], ln0[4] = {}, {}
    assert any("不能改成不订" in e for e in OE.build(state, ln0, state["dest"], unlocked={"BMS"})["errors"])
    dest = dict(state["dest"])
    dest[1] = "bms"                                       # 别的店也不能并进已发出的 BMS 单
    assert any("并进来" in e for e in OE.build(state, _lines(state), dest, unlocked={"BMS"})["errors"])
    out = OE.apply(state, res, st, actor="t")
    st.reload()
    b = st.orders[bid]
    assert b["resend"]["colli0"] == 11 and b["colli"] == 13 and b["shares"]["3"] == 7 * 12
    rows_ = {r["id"]: r for r in OT.rows(st)}
    assert rows_[bid]["resend"]
    OE.undo(out["undo"], st)
    st.reload()
    assert not st.orders[bid].get("resend") and st.orders[bid]["colli"] == 11


def test_hand_entered_amount_kept_and_untouched_sent_order_not_resend(tmp_path):
    """
    2026-12-12 真实数据 CARTIERA：已发出的 MARLIA / S.FILIPPO 是同事在 PIANO 手填的，金额和程序算的不一样。
    只改 MARLIA → MARLIA 金额按差额加减；没改的 S.FILIPPO 金额不动、不标要重发；撤销后不留多余文件
    """
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}, 3: {1: 5}}, {})
    run = _run_summary(folder, sc, rows)
    day = RS.load_meta(mp)["day"]
    fid = OT.draft_id("store_orders", day, "1", "PROVA")
    sid_ = OT.draft_id("store_orders", day, "3", "PROVA")
    st.set(fid, {"draft": None, "sent": {"at": "x"}, "amount": 333.33})     # 手填的金额（程序算 €360）
    st.set(sid_, {"draft": None, "sent": {"at": "x"}, "amount": 55.55})     # 手填的金额（程序算 €60）
    st.reload()
    state = OE.load(mp, st)
    ln = _lines(state)
    ln[1][rows[0]] = 31                                     # FOIANO +1 箱（€12）
    res = OE.build(state, ln, state["dest"], unlocked={1, 3})
    assert not res["errors"] and res["resend"] == [1] and res["touched"] == {1}
    txt = OE.plan_text(state, res)
    assert any("€333.33 → €345.33" in x for x in txt["orders"]) and not any("S.FILIPPO" in x for x in txt["orders"])
    out = OE.apply(state, res, st, actor="t")
    st.reload()
    assert st.orders[fid]["amount"] == 345.33 and st.orders[fid]["resend"]
    assert st.orders[sid_]["amount"] == 55.55 and not st.orders[sid_].get("resend")
    OE.undo(out["undo"], st)
    st.reload()
    assert st.orders[fid]["amount"] == 333.33 and not st.orders[fid].get("resend")
    assert not [f for f in os.listdir(folder) if f.startswith("_run_")]
    assert load_workbook(run)["配货汇总"]["E2"].value == 30
    # 已发出的单整家改去向：提示是「不能改去向」
    dest = dict(state["dest"])
    dest[1] = "bms"
    assert any("不能改去向" in e for e in OE.build(state, _lines(state), dest, unlocked={1})["errors"])


def test_meta_for_order_and_view(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {3: {1: 5}})
    day = RS.load_meta(mp)["day"]
    o = st.orders[OT.draft_id("store_orders", day, "1", "PROVA")]
    assert OE.editable_order(o) and OE.meta_for_order(o) == mp
    v = OE.view(OE.load(mp, st))
    assert v["supplier"] == "PROVA" and {x["order"] for x in v["orders"]} == {"FOIANO", "BMS"}
    assert v["lines"][0]["boxes"] == {"FOIANO": 30}
    state = OE.load(mp, st)
    assert OE.find_row(state, ean=sc["items"][1]["ean"]) == rows[1] and OE.store_id("marlia") == 2


def test_dialog_edit_lock_unlock(tmp_path, monkeypatch):
    """窗口：改箱数、已发出的锁住、解锁后能改、去向切换、恢复为打开时"""
    import os as _os
    _os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    app = QApplication.instance() or QApplication([])
    from order_edit_dialog import OrderEditDialog
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}, 2: {1: 4}}, {3: {1: 5}})
    day = RS.load_meta(mp)["day"]
    st.set(OT.draft_id("store_orders", day, "2", "PROVA"), {"draft": None, "sent": {"at": "x"}})
    st.reload()
    dlg = OrderEditDialog(None, {"show_images": False}, st, OE.load(mp, st), focus=1)
    i0, i1 = dlg.rows.index(rows[0]), dlg.rows.index(rows[1])
    dlg.set_boxes(i0, 1, 12)
    assert dlg.res["cells"] == [{"sid": 1, "row": rows[0], "old": 30, "new": 12, "file": None}] and dlg.b_ok.isEnabled()
    dlg.set_boxes(i1, 2, 9)                                # MARLIA 已发出：锁住，改不了
    assert dlg.lines[2][rows[1]] == 4
    assert dlg.cards[2].unlock.isVisibleTo(dlg)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    dlg.unlock(2)
    dlg.set_boxes(i1, 2, 9)
    assert dlg.lines[2][rows[1]] == 9 and dlg.res["resend"] == [2] and not dlg.res["errors"]
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    dlg.set_dest(2, "bms")                                 # 已发出的不能改去向
    assert dlg.dest[2] == "direct"
    dlg.set_dest(5, "direct")
    dlg.set_boxes(i0, 5, 2)
    assert dlg.res["totals"][5]["colli"] == 2
    dlg._reset()
    assert not dlg.res["changed"] and not dlg.b_ok.isEnabled()
    dlg.close()


def test_tracking_board_resend_button_and_edit_entry():
    import tracking_board as TB
    r = {"status": "ordered", "resend": {"at": "x"}, "origin": "store_orders", "file": "f.xlsx"}
    assert TB.action_of(r) == ("send", "重新发送订单邮件") and TB.order_editable(r)
    assert not TB.order_editable({"status": "shipped", "origin": "store_orders", "file": "f", "shipped": "2026-12-01"})
    assert not TB.order_editable({"status": "draft", "origin": "wholesale", "file": "f"})
    assert TB.action_of({"status": "ordered"})[0] == "confirm"
