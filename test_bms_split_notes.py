"""BMS 分货人工记录共享（2026-12-11）：同步文件夹里每台电脑一个 jsonl，合起来读；文件复制；以前本机记的搬一次"""
import json
import os
from datetime import date

import pytest

import bms_split as B
import bms_split_notes as N
from test_bms_split import _arr, _carico, _nuncas


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch):
    import commands as C
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)


def _two(tmp_path):
    f = str(tmp_path / N.DIR)
    return N.SharedNotes(f, me="anna", host="PC1").reload(), N.SharedNotes(f, me="marco", host="PC2").reload()


def test_two_computers_merge_and_last_wins(tmp_path):
    a, b = _two(tmp_path)
    a.set_cells("o1", [("k1", "1", 12), ("k1", "2", 6)])
    b.set_cells("o1", [("k2", "ok", True)])
    b.set_cells("o1", [("k1", "1", 10)])                     # 同一格后改的算
    assert sorted(os.listdir(a.folder)) == ["bs_PC1_anna.jsonl", "bs_PC2_marco.jsonl"]
    assert a.changed()
    a.reload()
    assert a.edits["o1"]["k1"]["1"] == 10 and a.edits["o1"]["k1"]["2"] == 6 and a.edits["o1"]["k2"]["ok"] is True
    assert a.edits["o1"]["k1"]["by"] == "marco"
    a.set_stores("g", ["3", "4", "5"])
    a.clear("o1", ["k1"])
    b.reload()
    assert b.manual["stores"]["g"] == ["3", "4", "5"] and "k1" not in b.edits["o1"] and "k2" in b.edits["o1"]
    b.set_stores("g", [])
    a.reload()
    assert "g" not in a.manual["stores"]


def test_bad_line_ignored(tmp_path):
    a, _b = _two(tmp_path)
    a.set_cells("o1", [("k1", "1", 3)])
    with open(a.file, "a", encoding="utf-8") as f:
        f.write('{"e": "edit", "t": "2026-12-11T10:00", "task": "o1", "cells": [["k9"\n')   # 同步到一半
    assert a.reload().edits["o1"]["k1"]["1"] == 3


def test_upload_copies_files_outside_sync_folder(tmp_path):
    out = tmp_path / "Downloads"
    out.mkdir()
    rc = _carico(str(out / "CARICO-9NUNCAS.xlsx"), [["354326", "8001704402284", "", "WOOL 2", 3.85, 6, 48]])
    sync = tmp_path / "SynologyDrive" / "2 Griglia per gli ordini" / "01 RECORD ORDINE"
    sync.mkdir(parents=True)
    plan = _nuncas(sync)
    a, b = _two(tmp_path)
    a.add_upload("m:CARICO-9NUNCAS", rc, plan, "NUNCAS")
    u = b.reload().manual["uploads"][0]
    assert u["receipt"].startswith("files/") and u["plan"] == plan      # 下载文件夹里的复制进去；同步文件夹里的记原路径
    assert os.path.isfile(b.path(u["receipt"])) and b.path(u["plan"]) == plan
    assert B.read_receipt(b.path(u["receipt"]))["lines"][0]["qty"] == 48
    b.set_plan("m:CARICO-9NUNCAS", rc)                                   # 手动分货换分货单 = 改这一张
    assert a.reload().manual["uploads"][0]["plan"].startswith("files/") and not a.manual["plans"]
    a.remove_upload("m:CARICO-9NUNCAS")
    assert b.reload().manual["uploads"] == []


def test_import_local_once_without_overwriting(tmp_path):
    a, b = _two(tmp_path)
    b.set_cells("o1", [("k1", "1", 5)])
    marker = str(tmp_path / "cache" / "done")
    old_edits = {"o1": {"k1": {"1": 99, "by": "x"}, "k2": {"ok": True, "by": "x"}}}
    old_links = {"yes": {"c1": {"old_key": "k5"}}, "no": {}}
    old_manual = {"uploads": [], "plans": {"o2": "/nowhere/p.xlsx"}, "stores": {"o3": ["4"]}}
    assert a.import_local(old_edits, old_manual, old_links, marker=marker) == 5
    assert a.import_local(old_edits, old_manual, old_links, marker=marker) == 0       # 只搬一次
    b.reload()
    assert b.edits["o1"]["k1"]["1"] == 5                                  # 共享里已经有的不盖
    assert b.edits["o1"]["k2"]["ok"] is True and b.links["yes"]["c1"]["old_key"] == "k5"
    assert b.manual["plans"]["o2"] == "/nowhere/p.xlsx" and b.manual["stores"]["o3"] == ["4"]


def test_notes_for_shared_or_local(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "edits_path", lambda: str(tmp_path / "e.json"))
    monkeypatch.setattr(B, "manual_path", lambda: str(tmp_path / "m.json"))
    monkeypatch.setattr(B, "links_path", lambda: str(tmp_path / "l.json"))
    monkeypatch.setattr(B, "shared_marker_path", lambda: str(tmp_path / "done"))
    B.save_edits({"o1": {"k1": {"2": 7}}}, str(tmp_path / "e.json"))
    loc = B.notes_for({}, me="anna")
    assert not loc.shared and loc.edits["o1"]["k1"]["2"] == 7
    loc.set_cells("o1", [("k1", "3", 1)])
    assert B.load_edits(str(tmp_path / "e.json"))["o1"]["k1"]["3"] == 1   # 没设置订单跟踪文件夹：照旧本机
    trk = tmp_path / "trk"
    trk.mkdir()
    sh = B.notes_for({"tracking": {"folder": str(trk)}}, me="anna")
    assert sh.shared and sh.folder == str(trk / N.DIR)
    assert sh.edits["o1"]["k1"] == {"2": 7, "3": 1, "by": "anna", "at": sh.edits["o1"]["k1"]["at"]}   # 本机的搬过来了
    assert os.path.exists(tmp_path / "done")


def _wool_task():
    plan = B.read_plan(_nuncas_tmp())
    a = _arr(1, date(2026, 11, 25), "NUNCAS", [("354326", "", 48, ""), ("354321", "", 12, "")])
    o = {"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}
    t = B.finish(B.build_task(o, plan, [a], {}))
    t["_plan"] = plan
    return t


_TMP = {}


def _nuncas_tmp():
    return _TMP["plan"]


@pytest.fixture
def wool(tmp_path):
    _TMP["plan"] = _nuncas(tmp_path)
    return _wool_task()


def test_set_cells_checks_and_records(tmp_path, wool):
    import commands as C
    a, b = _two(tmp_path)
    k = next(x["key"] for x in wool["lines"] if x["code"] == "354326")
    with pytest.raises(RuntimeError):
        C.bms_split_set_cells({}, wool, [(k, "1", -1)], notes=a)
    with pytest.raises(RuntimeError):
        C.bms_split_set_cells({}, wool, [(k, "9", 1)], notes=a)
    with pytest.raises(RuntimeError):
        C.bms_split_set_cells({}, wool, [(k, "1", 24), (k, "ok", True)], notes=a)     # 合计 60 ≠ 到了 48：不能确认
    assert not os.path.exists(a.file)                                                   # 挡住的一条都没记
    C.bms_split_set_cells({}, wool, [(k, "1", 6), (k, "bms", 6), (k, "ok", True)], notes=a)
    x = next(x for x in wool["lines"] if x["key"] == k)
    assert x["alloc"]["1"] == 6 and x["acked"]
    assert b.reload().edits["o1"][k]["1"] == 6
    with open(a.file, encoding="utf-8") as f:
        e = json.loads(f.readline())
    assert e["e"] == "edit" and e["by"] == "anna"
    assert C.bms_split_clear({}, wool, notes=b) == 1 and a.reload().edits.get("o1") is None
