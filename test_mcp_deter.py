"""MCP 的 DETERSIVO 全流程（2026-12-05）：演练副本、改箱数、金额异常、正式模式要确认号、演练绝不发信"""
import json
import os
import sys
import types

import pytest

if "win32com" not in sys.modules:                 # 云端没有 Excel：service 只要能 import
    _w = types.ModuleType("win32com")
    _c = types.ModuleType("win32com.client")
    _w.client = _c
    sys.modules["win32com"] = _w
    sys.modules["win32com.client"] = _c

import deter_flow as DF
import mcp_deter as MD
import mcp_tools as MT
import order_tracking as OT
import workspace as W


def _row(store, code, fbox, pack=6, price=2.0, **k):
    x = {"store": store, "code": code, "ean": f"80{code}", "name": f"Art {code}", "lbox": fbox, "sbox": fbox,
         "fbox": fbox, "final": fbox * pack, "pack": pack, "price": price, "in_db": True, "in_quote": True,
         "verdict": "same"}
    x.update(k)
    return x


def _real(tmp_path):
    """真工作文件夹 + 订单跟踪（假的）"""
    root = tmp_path / "Ordine DETERSIVI"
    W.ensure(str(root))
    (root / "1 门店清单" / "DETER1.xlsx").write_bytes(b"x1")
    (root / "1 门店清单" / "DETER 3.xlsx").write_bytes(b"x3")
    (root / "1 门店清单" / "boh.xlsx").write_bytes(b"?")
    (root / "3 扣减文件" / "FOIANO" / "elim.xlsx").write_bytes(b"e")
    (root / "2 供应商报价" / "Listino.xlsx").write_bytes(b"p")
    trk = tmp_path / "tracking"
    os.makedirs(trk / OT.DATA_DIR / "Backup Excel")
    (trk / OT.DATA_DIR / "log_PC_x.jsonl").write_text("", encoding="utf-8")
    (trk / OT.DATA_DIR / "supplier_contacts.json").write_text("{}", encoding="utf-8")
    (trk / OT.DATA_DIR / "Backup Excel" / "big.xlsx").write_bytes(b"b")
    return {"wholesale_root": str(root), "tracking": {"folder": str(trk), "me": "XH"}}


def test_sandbox_copies_lists_elim_tracking_not_real(tmp_path):
    s = _real(tmp_path)
    sb = DF.sandbox_create(s, s["wholesale_root"], str(tmp_path / "app" / "mcp_sandbox"), tag="t1", stores=[1, 3])
    assert sorted(x["文件"] for x in sb["lists"]) == ["DETER 3.xlsx", "DETER1.xlsx"]      # 只要这两家（认不出的不要）
    assert os.path.exists(os.path.join(sb["root"], "3 扣减文件", "FOIANO", "elim.xlsx"))
    assert sb["tracking_files"] == 2                                                   # Backup Excel 不复制
    t = DF.test_settings(s, sb)
    assert t["tracking"]["folder"] == sb["tracking"] and t["_dry_run"] and DF.is_dry(t)
    assert s["tracking"]["folder"] != sb["tracking"] and "_dry_run" not in s           # 真的设置没动
    assert t["wholesale_root"] == s["wholesale_root"]                                 # 报价 / Griglia / 在途读真的


def test_set_boxes_amount_and_big_lines():
    rows = [_row(1, "A", 2), _row(1, "B", 100, pack=12, price=1.0), _row(2, "A", 1)]
    x, old = DF.set_boxes(rows, 1, "A", 5)
    assert old == 2 and x["fbox"] == 5 and x["final"] == 30 and x["edited"]
    assert DF.line_amount(x) == pytest.approx(60.0)
    DF.set_boxes(rows, 1, "80B", 90)                                                  # 用条码也认
    big = DF.big_lines(rows)
    assert [b[0]["code"] for b in big] == ["B"] and big[0][1] == pytest.approx(1080.0)
    with pytest.raises(RuntimeError):
        DF.set_boxes(rows, 3, "A", 1)
    with pytest.raises(ValueError):
        DF.set_boxes(rows, 1, "A", -1)


def test_store_folders_only_stores_with_orders(tmp_path):
    rows = [_row(1, "A", 2), _row(2, "A", 0)]
    f = DF.store_folders(str(tmp_path), rows, [1, 2])
    assert list(f) == [1] and f[1].endswith(os.path.join("4 比价结果", f[1].split(os.sep)[-2], "FOIANO"))


def test_batch_drafts_only_this_batch(tmp_path):
    st = OT.Store(str(tmp_path), me="t", host="T")
    b1 = str(tmp_path / "4 比价结果" / "2026-12-05" / "FOIANO")
    st.orders = {"a": {"draft": True, "origin": "wholesale", "supplier": "MELONI", "store": "1",
                       "file": os.path.join(b1, "Ordini", "Ordine_FOIANO_MELONI.xlsx")},
                 "b": {"draft": True, "origin": "wholesale", "supplier": "MELONI", "store": "1",
                       "file": os.path.join(str(tmp_path), "4 比价结果", "2026-11-29", "FOIANO", "Ordini", "x.xlsx")},
                 "c": {"draft": True, "origin": "store_orders", "supplier": "X", "store": "1", "file": os.path.join(b1, "y.xlsx")},
                 "d": {"origin": "wholesale", "supplier": "Y", "store": "1", "file": os.path.join(b1, "z.xlsx")}}
    assert [k for k, _o in DF.batch_drafts(st, [b1])] == ["a"]


def test_history_reads_last_allocation(tmp_path):
    root = tmp_path / "ws"
    d = root / "4 比价结果" / __import__("datetime").date.today().isoformat() / "MARLIA"
    os.makedirs(d / "_备份")
    os.makedirs(d / "ORDINE")
    (d / "ORDINE" / "o.xlsx").write_bytes(b"o")
    data = {"suppliers": [{"name": "m.xlsx", "rows": 3, "colli": 4, "amount": 120.5}, {"name": "X", "rows": 0}],
            "final_cost": 120.5, "supplier_labels": {"m.xlsx": "MELONI"}, "scenario": "全部供应商", "orders": [str(d / "Ordini" / "Ordine_MARLIA_MELONI.xlsx")],
            "state": {"ordine_file": str(d / "ORDINE" / "o.xlsx"), "assignment": {}, "baseline": {}, "sources": {}, "rows": []}}
    (d / "_备份" / "last_allocation.json").write_text(json.dumps(data), encoding="utf-8")
    h = DF.history(str(root), days=3)
    assert h[0]["合计"] == 120.5 and h[0]["门店"][0]["各供应商"] == {"MELONI": 120.5}


# ---------------------------------------------------------------------------- MCP
def _ctx(tmp_path, monkeypatch):
    s = _real(tmp_path)
    import settings as SET
    monkeypatch.setattr(SET, "app_dir", lambda: str(tmp_path / "app"))
    return {"settings": s, "calc": {}, "actor": "Claude", "log": lambda m: None}


def test_tools_listed_and_unique():
    names = [t.name for t in MT.build_tools()]
    assert len(names) == len(set(names))
    assert {"deter_status", "deter_test_start", "deter_check", "deter_check_lines", "deter_set_boxes", "deter_confirm",
            "deter_compare", "deter_job", "deter_results", "deter_result_lines", "deter_send_list", "deter_send_prepare",
            "deter_history", "store_generate_orders_prepare", "order_mail_send_prepare"} <= set(names)
    assert not set(names) & {"order_mail_send", "store_generate_orders", "orders_update", "mail_apply"}   # 直接改的不给


def test_test_mode_switches_tracking_and_blocks_sending(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, monkeypatch)
    real_trk = ctx["settings"]["tracking"]["folder"]
    r = MD.deter_test_start(ctx, {"stores": ["FOIANO"]})
    assert MD.is_test(ctx) and "演练" in r["模式"]
    assert ctx["settings"]["tracking"]["folder"] != real_trk and ctx["real_settings"]["tracking"]["folder"] == real_trk
    assert MD._root(ctx).startswith(str(tmp_path / "app" / "mcp_sandbox"))
    assert MD._price_dir(ctx) == W.price_dir(ctx["real_settings"]["wholesale_root"])     # 报价读真的
    tools = {t.name: t for t in MT.build_tools()}
    with pytest.raises(RuntimeError, match="演练模式不发信"):
        tools["order_mail_send_prepare"].run(ctx, {"order_id": "x"})
    with pytest.raises(RuntimeError, match="演练"):
        MD.apply(ctx, "deter_send", {"mails": [], "buyer": "Lucas"})
    MD.deter_test_stop(ctx, {})
    assert not MD.is_test(ctx) and ctx["settings"]["tracking"]["folder"] == real_trk


def test_real_mode_confirm_needs_ticket(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, monkeypatch)
    ctx["deter"] = {"rows": [_row(1, "A", 2)], "meta": {"stores": [1], "snap": None, "files": {}}}
    called = []
    monkeypatch.setattr(MD, "_do_confirm", lambda c: called.append(1) or {"ok": 1})
    r = MD.deter_confirm(ctx, {})
    assert not called and "确认号" in r and r["操作"].startswith("确认检查清单")        # 正式：只准备
    MT.apply_change(ctx, {"ticket": r["确认号"]})
    assert called == [1]
    with pytest.raises(RuntimeError):                                                  # 确认号只能用一次
        MT.apply_change(ctx, {"ticket": r["确认号"]})


def test_test_mode_confirm_runs_directly(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, monkeypatch)
    MD.deter_test_start(ctx, {})
    ctx["deter"].update(rows=[_row(1, "A", 2)], meta={"stores": [1], "snap": None, "files": {}})
    called = []
    monkeypatch.setattr(MD, "_do_confirm", lambda c: called.append(1) or {"ok": 1})
    assert MD.deter_confirm(ctx, {}) == {"ok": 1} and called == [1]


def test_job_runs_in_background_and_reports(tmp_path):
    ctx = {"settings": {}}
    v = MD.start_job(ctx, "x", lambda log: log("ciao") or {"fatto": 1}, wait=5)
    assert v["状态"] == "完成" and v["结果"] == {"fatto": 1} and "ciao" in v["最近的过程"]
    v = MD.start_job(ctx, "y", lambda log: 1 / 0, wait=5)
    assert v["状态"] == "出错" and "ZeroDivisionError" in v["出错"]
    assert MD.deter_job(ctx, {"job": "x-1", "wait": 0})["状态"] == "完成"


def test_send_prepare_reports_mail_problem_instead_of_failing(tmp_path, monkeypatch):
    import commands as C
    ctx = _ctx(tmp_path, monkeypatch)
    MD.deter_test_start(ctx, {})

    def boom(*a, **k):
        raise RuntimeError("还没设置邮箱")
    monkeypatch.setattr(C, "order_mail_draft", boom)
    r = MD.deter_send_prepare(ctx, {"order_ids": ["x"], "buyer": "Lucas"})
    assert "演练：不会发" in r and "还没设置邮箱" in r["邮件"][0]["不能发"]


def test_ui_prepare_copy_settings_only_db_password(tmp_path, monkeypatch):
    s = _real(tmp_path)
    sb = DF.sandbox_create(s, s["wholesale_root"], str(tmp_path / "sb"), tag="u")
    os.makedirs(os.path.join(sb["root"], "4 比价结果", "2026-12-05", "MARLIA", "ORDINE"))
    md = os.path.join(sb["root"], "4 比价结果", "2026-12-05", "MARLIA")
    os.makedirs(os.path.join(md, "_备份"))
    open(os.path.join(md, "ORDINE", "o.xlsx"), "wb").write(b"o")
    json.dump({"ok": True, "suppliers": [], "state": {"ordine_file": os.path.join(md, "ORDINE", "o.xlsx"), "assignment": {},
               "baseline": {}, "sources": {}, "rows": []}}, open(os.path.join(md, "_备份", "last_allocation.json"), "w"))
    import history as H
    real_hist = H.HISTORY_DIR
    cred = tmp_path / "credentials.json"
    cred.write_text(json.dumps({"db.password": "x", "booking.token": "t", "mail.a@b.it": "p"}), encoding="utf-8")
    import datetime as _d
    info = DF.ui_prepare(s, sb, str(cred), day=_d.date(2026, 12, 5))
    got = json.load(open(info["settings"], encoding="utf-8"))
    assert got["_dry_run"] and got["wholesale_root"] == sb["root"] and got["tracking"]["folder"] == sb["tracking"]
    assert got["wholesale_batch"]["stores"] == {"2": os.path.join(sb["root"], "4 比价结果", "2026-12-05", "MARLIA")}
    assert json.load(open(os.path.join(info["cred"], "credentials.json"))) == {"db.password": "x"}   # 邮箱 / 平台密码不给
    assert H.HISTORY_DIR == real_hist and info["env"]["CASATE_HISTORY_DIR"] == info["history"]       # 真的历史没动
    idx = json.load(open(os.path.join(info["history"], "index.json"), encoding="utf-8"))
    assert len(idx) == 1 and os.path.normpath(idx[0]["folder"]) == os.path.normpath(md)
    assert os.path.exists(os.path.join(sb["root"], "2 供应商报价", "Listino.xlsx"))                  # 报价复制进副本


def test_send_order_refuses_in_dry_run():
    import commands as C
    with pytest.raises(RuntimeError, match="演练"):
        C.send_order({"_dry_run": True}, None, ["a"], "f", ["t@x.it"], [], "s", "b", [])
