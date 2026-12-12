"""门店调货第 1 期（transfer_flow）：调货单记录、从建议出单、发平台、平台事件、认 DDT、在途、导出 ERP Excel"""
from datetime import date

import pandas as pd
import pytest

import transfer_flow as TF


def _book(tmp_path, me="anna", host="PC1"):
    return TF.Book(str(tmp_path / TF.DIR), me=me, host=host).reload()


def _sug(frm, to, code, qty, price, name=None, dept="CUCINA"):
    return {"frm": frm, "to": to, "code": str(code), "ean": f"80{code}", "name": name or f"ART {code}", "dept": dept,
            "sup": 544, "qty": qty, "price": price}


ROWS = [_sug(3, 5, 101, 10, 3.0), _sug(3, 5, 102, 20, 1.5, dept="BAGNO"),       # 3→5：€ 60
        _sug(3, 2, 103, 5, 2.0),                                                  # 3→2：€ 10 → 不出
        _sug(1, 5, 104, 100, 5.0),                                                # FOIANO 不调出
        _sug(4, 1, 105, 40, 2.0)]                                                 # 调入 FOIANO：€ 80


def test_from_suggestions_rules(tmp_path):
    sh = TF.from_suggestions(ROWS, {})
    assert [(s["frm"], s["to"]) for s in sh] == [(4, 1), (3, 5)]              # 货值大的在前
    assert [x["code"] for x in sh[1]["lines"]] == ["102", "101"]               # 按部门排（拣货顺路）
    assert sh[1]["value"] == pytest.approx(60.0)
    # 设置：FOIANO 也不调入；S.CONCORDIO 不调入
    sh = TF.from_suggestions(ROWS, {"transfer_flow": {"no_out": [1], "no_in": [1, 5]}})
    assert sh == []
    # 改成 FOIANO 可以调出：1→5 出来
    sh = TF.from_suggestions(ROWS, {"transfer_flow": {"no_out": []}})
    assert (1, 5) in [(s["frm"], s["to"]) for s in sh]
    # 已经在没走完的调货单里（同一家调入店）的商品不再出
    b = _book(tmp_path)
    b.create_many([{"frm": 3, "to": 5, "lines": TF.from_suggestions(ROWS, {})[1]["lines"]}])
    assert [(s["frm"], s["to"]) for s in TF.from_suggestions(ROWS, {}, book=b)] == [(4, 1)]


def test_book_create_edit_approve_cancel_undo_two_computers(tmp_path):
    a = _book(tmp_path)
    sh = TF.from_suggestions(ROWS, {})
    ids, u_create = a.create_many(sh)
    assert len(ids) == 2 and all(TF.status(a.trs[i]) == "draft" for i in ids)
    i = ids[1]                                                                 # 3→5
    # 改件数（0 件的行删掉）
    lines = [dict(x) for x in a.trs[i]["lines"]]
    lines[0]["qty"] = 0
    u_edit = a.edit(i, lines)
    assert TF.pieces(a.trs[i]) == 10
    with pytest.raises(ValueError):
        a.edit(i, [dict(lines[1], qty=TF.MAX_LINE_QTY + 1)])
    a.undo(u_edit)
    assert TF.pieces(a.trs[i]) == 30
    # 批准 → 不能再改；另一台电脑读得到
    u_ap = a.approve_many([i], today=date(2026, 12, 5))
    assert a.trs[i]["due"] == "2026-12-08"
    with pytest.raises(ValueError):
        a.edit(i, lines)
    b = _book(tmp_path, me="marco", host="PC2")
    assert TF.status(b.trs[i]) == "approved" and b.trs[i]["approved_by"] == "anna"
    # 取消、撤销取消、撤销批准、撤销新建
    u_c = b.cancel_many([i], why="门店说没货")
    assert TF.status(b.trs[i]) == "cancelled"
    b.undo(u_c)
    assert TF.status(b.trs[i]) == "approved"
    b.undo(u_ap)
    assert TF.status(b.trs[i]) == "draft" and b.trs[i]["due"] is None
    b.undo(u_create)
    a.reload()
    assert a.trs == {}


def _approved(tmp_path, **k):
    b = _book(tmp_path, **k)
    ids, _ = b.create_many(TF.from_suggestions([_sug(3, 5, 101, 10, 3.0), _sug(3, 5, 102, 20, 1.5)], {}))
    assert [x["code"] for x in b.trs[ids[0]]["lines"]] == ["101", "102"]     # 行号 0 = 101（10 件）、1 = 102（20 件）
    b.approve_many(ids, today=date(2026, 12, 1))
    return b, ids[0]


def _ev(eid, ext, kind, lines, colli=None):
    return {"id": eid, "extId": ext, "kind": kind, "lines": lines, "colli": colli, "byName": "Giulia",
            "at": "2026-12-02T09:00:00.000Z"}


def test_snapshot_and_push_guard(tmp_path):
    b, i = _approved(tmp_path)
    snap = TF.snapshot(b)
    assert snap[0]["extId"] == i and snap[0]["from"] == 3 and snap[0]["to"] == 5 and snap[0]["state"] == "open"
    assert [x["qty"] for x in snap[0]["lines"]] == [10, 20] and snap[0]["due"] == "2026-12-04"
    # 草稿不发
    b.create_many([{"frm": 2, "to": 4, "lines": [{"code": "9", "ean": "", "name": "X", "qty": 1, "price": 99}]}])
    assert len(TF.snapshot(b)) == 1
    # 文件夹打不开不发（发空的会把门店的单全取消）
    nob = TF.Book(None)
    with pytest.raises(RuntimeError):
        TF.push({}, nob, 0)
    calls = []
    import booking_api
    orig = booking_api._call
    booking_api._call = lambda s, m, p, params=None, body=None, session=None: calls.append(body) or {"written": 0}
    try:
        with pytest.raises(RuntimeError):
            TF.push({}, _book(tmp_path / "vuoto"), 0)              # 文件夹还没有：不发
        (tmp_path / "vuoto" / TF.DIR).mkdir(parents=True)
        TF.push({}, _book(tmp_path / "vuoto"), 0)                  # 文件夹在、一张单都没有：不能 allowEmpty
        b.close_many([t for t in b.trs])
        TF.push({}, b, 7)                                          # 都关了：发空的、allowEmpty
    finally:
        booking_api._call = orig
    assert calls[0]["allowEmpty"] is False and calls[-1] == {"seen": 7, "transfers": [], "allowEmpty": True}


def test_events_ddt_receive_issues_close(tmp_path):
    a, i = _approved(tmp_path)
    b = _book(tmp_path, me="marco", host="PC2")
    pick = _ev(11, i, "picked", [{"i": 0, "qty": 8, "reason": "not_found"}, {"i": 1, "qty": 20, "reason": None}], 2)
    assert a.apply_events([pick, _ev(12, "altro", "picked", [])]) == 1
    assert b.apply_events([pick]) == 0 or b.reload() and TF.status(b.trs[i]) == "picked"
    b.reload()
    assert b.apply_events([pick]) == 0                             # 另一台电脑再取到也不重复记
    b.reload()
    t = b.trs[i]
    assert TF.status(t) == "picked" and t["colli"] == 2 and t["picked_by"] == "Giulia" and t["pev"] == [11]
    assert TF.issues(t) == []                                     # 少拣了但说了原因：不是问题
    assert TF.overdue(t, date(2026, 12, 3)) is None and "还没看到 DDT" in TF.overdue(t, date(2026, 12, 6))
    # 认 DDT（DDT 少写了一件）
    rows = [{"ddt": "2603/600", "d": "2026-12-02", "c": 102, "q": 19.0}, {"ddt": "2603/600", "d": "2026-12-02", "c": 101, "q": 8.0},
            {"ddt": "2603/601", "d": "2026-12-02", "c": 999, "q": 3.0}]

    class FakeR:
        @staticmethod
        def read_sql_retry(q, db, params):
            assert params[:2] == (3, 5)
            return pd.DataFrame(rows)
    import sys
    sys.modules["reorder_service"], real = FakeR, sys.modules.get("reorder_service")
    try:
        assert TF.match_ddt(b, db=None, today=date(2026, 12, 3)) == [(i, "2603/600")]
        t = b.trs[i]
        assert TF.status(t) == "shipped" and t["ddt_lines"] == {"102": 19, "101": 8}
        assert TF.issues(t) == ["ART 102：拣了 20，DDT 写 19"]
        assert TF.pending_lines(b) == []                           # 认出 DDT：ERP 已经动了库存，不再算在途
        # 收货：按拣的数收到（20），坏了 1 → 有差异
        b.apply_events([_ev(13, i, "received", [{"i": 0, "got": 8, "damaged": 1}])])
        t = b.trs[i]
        assert TF.status(t) == "diff"
        assert TF.issues(t) == ["ART 101：坏了 1", "ART 102：DDT 19，收到 20"]
        assert TF.auto_close(b) == []
        # 门店把 DDT 改成实际收到的（用户：不一定补单）→ 再认一次就对上了（坏了的还要人看）
        rows[0]["q"] = 20.0
        assert TF.match_ddt(b, db=None, today=date(2026, 12, 4)) == [(i, "2603/600")]
        assert TF.issues(b.trs[i]) == ["ART 101：坏了 1"]
        b.close_many([i], why="接受差异")
        assert TF.status(b.trs[i]) == "closed" and TF.snapshot(b) == []
    finally:
        if real is not None:
            sys.modules["reorder_service"] = real
        else:
            sys.modules.pop("reorder_service")


def test_auto_close_when_all_match(tmp_path):
    b, i = _approved(tmp_path)
    b.apply_events([_ev(1, i, "picked", [{"i": 0, "qty": 10}, {"i": 1, "qty": 20}], 1),
                    _ev(2, i, "received", [])])                   # 没写的行 = 按拣的收到
    b.set_ddt(i, "2603/700", date(2026, 12, 2), {"102": 20, "101": 10})
    assert TF.status(b.trs[i]) == "received" and TF.issues(b.trs[i]) == []
    assert TF.auto_close(b) == [i] and TF.status(b.trs[i]) == "closed"


def test_ddt_candidates_and_best():
    c = TF.ddt_candidates([{"ddt": "A", "d": "2026-12-04", "c": 1, "q": 3}, {"ddt": "A", "d": "2026-12-04", "c": 1, "q": 2},
                           {"ddt": "", "d": None, "c": 2, "q": 9}, {"ddt": "B", "d": "2026-12-04", "c": 2, "q": 1}])
    assert c == {"A": {"day": date(2026, 12, 4), "lines": {"1": 5}}, "B": {"day": date(2026, 12, 4), "lines": {"2": 1}}}
    t = {"lines": [{"code": "1", "qty": 5}, {"code": "2", "qty": 1}, {"code": "3", "qty": 1}],
         "picked": [{"i": 0, "qty": 5}, {"i": 1, "qty": 1}, {"i": 2, "qty": 0, "reason": "not_found"}],
         "received": None, "ddt_lines": None}
    assert TF.best_ddt(t, c) == "A"                               # 拣了的 2 个商品对上 1 个 = 一半
    assert TF.best_ddt(t, c, used={"A"}) == "B"
    assert TF.best_ddt(t, {"C": {"day": None, "lines": {"9": 1}}}) is None


def test_pending_lines_in_transit(tmp_path):
    b, i = _approved(tmp_path)
    p = TF.pending_lines(b)
    assert {(x["sid"], x["code"], x["pcs"]) for x in p} == {("5", "101", 10.0), ("5", "102", 20.0)}
    assert p[0]["date"] == date.today() and p[0]["supplier"].startswith("调货 ← ")
    b.apply_events([_ev(1, i, "picked", [{"i": 0, "qty": 4, "reason": "damaged"}, {"i": 1, "qty": 0, "reason": "not_found"}], 1)])
    assert {(x["code"], x["pcs"]) for x in TF.pending_lines(b)} == {("101", 4.0)}   # 拣好了按拣的
    # 草稿不算在途
    b2 = _book(tmp_path / "x")
    b2.create_many([{"frm": 3, "to": 5, "lines": [{"code": "1", "qty": 3}]}])
    assert TF.pending_lines(b2) == []


def test_pending_lines_feed_order_record(tmp_path):
    import order_record as OR
    b, i = _approved(tmp_path)
    res = {}
    OR.add_lines(res, TF.pending_lines(b))
    assert res                                                     # 格式 order_record 认得


def test_export_ddt_matches_erp_format(tmp_path):
    from openpyxl import load_workbook
    b, i = _approved(tmp_path)
    b.apply_events([_ev(1, i, "picked", [{"i": 0, "qty": 0, "reason": "not_found"}, {"i": 1, "qty": 20}], 1)])
    p = TF.export_ddt(b.trs[i], str(tmp_path / "ddt.xlsx"), prods={"102": {"sup": 876, "sup_code": "AB-1"}}, stock={"102": 55})
    ws = load_workbook(p).active
    rows = list(ws.iter_rows(values_only=True))
    assert list(rows[0]) == ["商品编号", "商品条码", "商品名称", "商家编号", "商家编码", "数量", "库存"]
    assert rows[1:] == [("102", "80102", " ART 102", 876, "AB-1", 20, 55)]   # 拣了 0 的行不写


def test_todo_count_and_commands_audit(tmp_path, monkeypatch):
    import commands as C
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    s = {"tracking": {"folder": str(tmp_path), "me": "anna"}}
    b = C.transfer_book(s)
    ids, undo, sheets = C.transfers_create(s, b, ROWS)
    assert len(ids) == 2 and TF.todo_count(b) == 2                    # 两张草稿要审批
    C.transfers_approve(b, ids)
    assert TF.todo_count(b) == 0
    C.transfers_undo(b, undo)
    assert C.transfer_book(s).trs == {}
    with pytest.raises(RuntimeError):
        C.transfer_book({"tracking": {"folder": str(tmp_path / "manca")}})


# ---------------------------------------------------------------- ①b 订货时的调货（2026-12-08）
def _mv(frm, to, code, pcs, sup="MELONI", price=2.0):
    return {"from": frm, "to": to, "path": "x.xlsx", "supplier": sup, "code": str(code), "ean": f"80{code}",
            "desc": f"ART {code}", "pieces": pcs, "price": price, "value": pcs * price}


def test_order_transfers_approved_merged_and_replaced(tmp_path):
    today = date.today()
    b = _book(tmp_path)
    sh = TF.from_order([_mv(3, 5, 201, 4), _mv(3, 5, 202, 6.0), _mv(4, 5, 203, 3), _mv(3, 3, 204, 2), _mv(3, 5, 205, 0)])
    assert [(s["frm"], s["to"], len(s["lines"])) for s in sh] == [(3, 5, 2), (4, 5, 1)]   # 同店 / 0 件不出
    r = TF.add_order(b, sh, "订货 · MELONI · 8/12", today=today)
    assert len(r["created"]) == 2 and not r["merged"]
    t = b.trs[r["created"][0]]
    assert TF.status(t) == "approved" and t["src"] == "order" and t["due"]   # 不用再批：直接待拣货
    assert TF.source_text(t) == "订货 · MELONI · 8/12"
    assert [x["code"] for x in TF.snapshot(b)[0]["lines"]] == ["201", "202"]
    # 同一家供应商今天再生成一次：换成新的件数，不再多开一张；别的供应商加在后面（行号不挪）
    r2 = TF.add_order(b, TF.from_order([_mv(3, 5, 201, 5), _mv(3, 5, 206, 2, sup="SAPI")]), "订货 · SAPI · 8/12", today=today)
    assert not r2["created"] and r2["merged"] == [t["id"]]
    t = b.trs[t["id"]]
    assert [(x["code"], x["qty"]) for x in t["lines"]] == [("201", 5), ("202", 6), ("206", 2)]
    # 同一个商品两家供应商的份：加起来
    TF.add_order(b, TF.from_order([_mv(3, 5, 201, 3, sup="SAPI")]), "", today=today)
    assert b.trs[t["id"]]["lines"][0]["qty"] == 8
    assert TF.from_order_lines(b.trs[t["id"]]) == (3, 16)
    # 另一台电脑读到的一样
    other = _book(tmp_path, me="bob", host="PC2")
    assert [(x["code"], x["qty"]) for x in other.trs[t["id"]]["lines"]] == [("201", 8), ("202", 6), ("206", 2)]
    # 撤销：回到合并以前
    b.undo(r2["undo"])
    assert [(x["code"], x["qty"]) for x in b.trs[t["id"]]["lines"]] == [("201", 4), ("202", 6)]


def test_order_transfers_merge_into_sellout_and_skip_picked(tmp_path):
    today = date.today()
    b = _book(tmp_path)
    ids, _ = b.create_many([{"frm": 3, "to": 5, "lines": [dict(_sug(3, 5, 301, 10, 3.0))]}])
    b.approve_many(ids, today=today)
    r = TF.add_order(b, TF.from_order([_mv(3, 5, 301, 2), _mv(3, 5, 302, 4)]), "订货 · MELONI · 8/12", today=today)
    assert r["merged"] == ids and not r["created"]
    t = b.trs[ids[0]]
    assert [(x["code"], x["qty"]) for x in t["lines"]] == [("301", 12), ("302", 4)]   # SELL OUT 10 + 订货 2
    assert TF.source_text(t) == "SELL OUT + 订货 · MELONI · 8/12"
    assert TF.from_order_lines(t) == (2, 6)
    # 门店拣好了：不能再往里并；同一份再生成不会再出（不调两次），新商品另开一张
    b.apply_events([{"id": 1, "extId": ids[0], "kind": "picked", "lines": [{"i": 0, "qty": 12}, {"i": 1, "qty": 4}],
                     "colli": 1, "byName": "Marco", "at": "2026-12-08T10:00:00Z"}])
    r = TF.add_order(b, TF.from_order([_mv(3, 5, 302, 4), _mv(3, 5, 303, 1)]), "订货 · MELONI · 8/12", today=today)
    assert [x[2] for x in r["skipped"]] == ["ART 302"]
    assert len(r["created"]) == 1 and [x["code"] for x in b.trs[r["created"][0]]["lines"]] == ["303"]
    # 拣好的单行数没变
    assert len(b.trs[ids[0]]["lines"]) == 2


def test_commands_transfers_from_order_never_blocks(tmp_path, monkeypatch):
    import commands as C
    logs = []
    # 没设置订单跟踪文件夹：只记日志
    r = C.transfers_from_order({}, [_mv(3, 5, 401, 4)], "订货", log=logs.append, sync=False)
    assert r["error"] and not r["created"] and logs
    # 演练：不写
    r = C.transfers_from_order({"_dry_run": True}, [_mv(3, 5, 401, 4)], "订货", log=logs.append)
    assert not r["created"] and r["error"] is None
    # 正常：写进订单跟踪文件夹下面
    st = {"tracking": {"folder": str(tmp_path)}}
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    r = C.transfers_from_order(st, [_mv(3, 5, 401, 4)], "订货 · MELONI · 8/12", log=logs.append, sync=False)
    assert len(r["created"]) == 1
    assert (tmp_path / TF.DIR).is_dir()


def test_snapshot_dept_names_ddt_details_and_pallets(tmp_path):
    """分类号换成名字（用户 2026-12-08）、DDT 清单要的商家编号 / 编码 / 库存跟着发，扫码枪写的板架数记下来"""
    b, i = _approved(tmp_path)
    b.trs[i]["lines"][0]["dept"] = "8"
    code0, code1 = str(b.trs[i]["lines"][0]["code"]), str(b.trs[i]["lines"][1]["code"])
    info = {"cats": {8: "CASALINGHI", 4: "DETERSIVI"}, "prods": {code0: {"sup": 301.0, "sup_code": "A-1", "cat": 8},
                                                                 code1: {"sup": None, "sup_code": "", "cat": 4}},
            "stock": {(3, code0): 40.0}}
    lines = TF.snapshot(b, info)[0]["lines"]
    assert lines[0]["dept"] == "CASALINGHI" and lines[0]["sup"] == "301" and lines[0]["supCode"] == "A-1" and lines[0]["stock"] == 40
    assert "sup" not in lines[1] and "stock" not in lines[1]
    assert TF.snapshot(b)[0]["lines"][0]["dept"] == "8"                       # 查不到名字：照原样
    assert TF.dept_name("", {4: "DETERSIVI"}, 4) == "DETERSIVI" and TF.dept_name("BUCATO", {}) == "BUCATO"
    ev = _ev(21, i, "picked", [{"i": 0, "qty": 10, "reason": None}, {"i": 1, "qty": 20, "reason": None}], 0)
    ev["pallets"] = 2
    assert b.apply_events([ev]) == 1
    b.reload()
    assert b.trs[i]["pallets"] == 2 and b.trs[i]["colli"] == 0


def test_ddt_info_reads_products_stock_and_categories(tmp_path, monkeypatch):
    import pandas as pd
    import reorder_service as R
    import sellout as SO
    b, i = _approved(tmp_path)
    sqls = []

    def fake(sql, db, params=None):
        sqls.append(sql)
        if "FROM prodotti" in sql:
            return pd.DataFrame([{"c": 101, "sup": 301, "sc": " A-1 ", "cat": 8.0}])
        return pd.DataFrame([{"c": 101, "g3": 12.0}, {"c": 102, "g3": None}])
    monkeypatch.setattr(R, "read_sql_retry", fake)
    monkeypatch.setattr(SO, "category_tree", lambda db: {"cats": {8: "CASALINGHI"}, "subs": {}})
    info = TF.ddt_info(object(), b)
    assert info["prods"]["101"] == {"sup": 301, "sup_code": "A-1", "cat": 8} and info["stock"] == {(3, "101"): 12.0}
    assert "G3 AS g3" in sqls[1] and info["cats"] == {8: "CASALINGHI"}
    b.trs[i]["lines"][0]["dept"] = "8"
    assert TF.snapshot(b, info)[0]["lines"][0]["dept"] == "CASALINGHI"


def _scanner_ev(n, ext, kind="picked", lines=None, frm=3, to=2):
    return {"id": n, "extId": ext, "kind": kind, "origin": "scanner", "byName": "Marco", "at": "2026-12-12T15:00:00Z",
            "lines": lines if lines is not None else [{"i": 0, "qty": 5, "reason": None}, {"i": 1, "qty": 2, "reason": None}],
            "transfer": {"from": frm, "to": to, "createdBy": "Marco · TC22 S.FILIPPO",
                         "lines": [{"ean": "8000000000048", "code": "1001", "name": "ACE 2 L", "dept": "BUCATO", "qty": 5,
                                    "sup": "123", "supCode": "ACE-2L", "stock": 40},
                                   {"ean": "8000000000017", "code": "1002", "name": "DIXAN", "dept": "BUCATO", "qty": 2}]}}


def test_scanner_made_transfers_come_in_once_and_export_like_the_others(tmp_path):
    """2026-12-12：门店扫码枪「Nuovo trasferimento」做的单同步进来 → 来源「扫码枪」、已拣好等 DDT、算在途、能导出 DDT、不再发回平台"""
    from openpyxl import load_workbook
    a, b = _book(tmp_path, "anna", "PC1"), _book(tmp_path, "luca", "PC2")
    ext = "APP-3-kabc-2"
    assert a.apply_events([_scanner_ev(7, ext)], today=date(2026, 12, 12)) == 3     # 建单 + 批准 + 拣货
    t = a.trs[ext]
    assert (t["frm"], t["to"], t["src"], TF.status(t)) == (3, 2, "scanner", "picked")
    assert TF.source_text(t) == "扫码枪 · Marco · TC22 S.FILIPPO"
    assert [x["qty"] for x in t["lines"]] == [5, 2] and t["picked_by"] == "Marco"
    # 另一台电脑同一批事件：不重复建单、不重复记拣货
    b.reload()
    assert b.apply_events([_scanner_ev(7, ext)]) == 0 and len(b.trs) == 1
    # 两台电脑同时取到、各写了一份 create：第一张为准，拣货只算一次
    c = _book(tmp_path / "other", "x", "PC3")
    c.apply_events([_scanner_ev(7, ext)])
    c.apply_events([_scanner_ev(7, ext)])
    assert len(c.trs) == 1 and TF.status(c.trs[ext]) == "picked"
    # 在途（调入店 MARLIA）、导出 DDT 和别的单一样、不发回平台
    assert {(x["sid"], x["code"], x["pcs"]) for x in TF.pending_lines(a)} == {("2", "1001", 5.0), ("2", "1002", 2.0)}
    ws = load_workbook(TF.export_ddt(t, str(tmp_path / "ddt.xlsx"), prods={"1001": {"sup": 123, "sup_code": "ACE-2L"}})).active
    assert list(ws.iter_rows(values_only=True))[1][:6] == ("1001", "8000000000048", " ACE 2 L", 123, "ACE-2L", 5)
    assert TF.snapshot(a) == []
    # 收货也照样记
    a.apply_events([_scanner_ev(9, ext, "received", [{"i": 0, "got": 5, "damaged": 0}, {"i": 1, "got": 2, "damaged": 0}])])
    assert TF.status(a.trs[ext]) == "received"
    # 平台旧版（没有 transfer）/ 不是扫码枪的未知单：照旧不记
    assert a.apply_events([{"id": 10, "extId": "APP-3-x-4", "kind": "picked", "lines": []}]) == 0


def test_scanner_transfer_continued_on_the_scanner_follows_on_the_program(tmp_path):
    """2026-12-12：门店登记后在扫码枪上「Continua」接着改 → 程序这边先取消，重新登记后换成新的行和数量；另一台电脑不重复记"""
    a, b = _book(tmp_path, "anna", "PC1"), _book(tmp_path, "luca", "PC2")
    ext = "APP-3-kabc-2"
    a.apply_events([_scanner_ev(7, ext)], today=date(2026, 12, 12))
    gone = _scanner_ev(8, ext)
    gone["transfer"]["state"] = "cancelled"
    assert a.apply_events([gone]) == 1
    assert a.trs[ext]["state"] == "cancelled" and TF.pending_lines(a) == []
    again = _scanner_ev(9, ext, lines=[{"i": 0, "qty": 8, "reason": None}])
    again["transfer"]["lines"] = [{"ean": "8000000000048", "code": "1001", "name": "ACE 2 L", "dept": "BUCATO", "qty": 8, "sup": "123"}]
    again["transfer"]["state"] = "open"
    assert a.apply_events([again]) == 1
    t = a.trs[ext]
    assert TF.status(t) == "picked" and [x["qty"] for x in t["lines"]] == [8] and t["picked"] == [{"i": 0, "qty": 8, "reason": None}]
    assert {(x["code"], x["pcs"]) for x in TF.pending_lines(a)} == {("1001", 8.0)}
    # 另一台电脑读同一批（含最早的那条）：结果一样，不多记
    b.reload()
    assert b.apply_events([_scanner_ev(7, ext), gone, again]) == 0
    assert [x["qty"] for x in b.trs[ext]["lines"]] == [8]
    # 一台电脑很晚才同步：建单时已经是改过的样子，后面的事件不再改
    c = _book(tmp_path / "late", "x", "PC3")
    first = _scanner_ev(7, ext)
    first["transfer"] = again["transfer"]
    c.apply_events([first, gone, again])
    assert TF.status(c.trs[ext]) == "picked" and [x["qty"] for x in c.trs[ext]["lines"]] == [8]
    # 平台上已经取消的单、程序还没有 → 不建
    d = _book(tmp_path / "d", "y", "PC4")
    assert d.apply_events([gone]) == 0
