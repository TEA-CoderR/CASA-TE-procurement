"""BMS 分货上扫码枪（2026-12-11）：发之前核对、发到平台的快照、取回扫码枪的事件（改件数直接算数）、ITO 清单、关单"""
from datetime import date

import pytest

import bms_scanner as BS
import bms_split as B
import bms_split_notes as N
import commands as C
from test_bms_split import _arr, _nuncas


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch):
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    plan = B.read_plan(_nuncas(tmp_path))
    a = _arr(1, date(2026, 11, 25), "NUNCAS", [("354326", "8001704402284", 48, ""), ("354321", "8001704012292", 12, "")])
    t = B.finish(B.build_task({"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}, plan, [a], {}))
    trk = tmp_path / "trk"
    trk.mkdir()
    settings = {"tracking": {"folder": str(trk)}}
    notes = N.SharedNotes(N.folder_of(settings), me="anna", host="PC1").reload()
    calls = []

    def fake_call(st, method, path, body=None, params=None, session=None):
        calls.append((method, path, body, params))
        if method == "GET":
            evs = [e for e in PLATFORM if e["id"] > int(params["after"])]
            return {"events": evs, "next": evs[-1]["id"] if evs else int(params["after"])}
        return {"written": len(body["splits"]), "closed": 0}
    import booking_api as BA
    monkeypatch.setattr(BA, "_call", fake_call)
    monkeypatch.setattr("settings.save_settings", lambda s: None)
    PLATFORM.clear()
    return settings, notes, t, calls


PLATFORM = []


def test_send_needs_a_clean_task_and_goes_as_snapshot(setup):
    settings, notes, t, calls = setup
    assert BS.send_problems(t) == []                       # 到 = 订：没有要看的
    wool = next(x for x in t["lines"] if x["code"] == "354326")
    wool["alloc"]["1"] = 99                                 # 合计对不上 → 红字，不能发
    wool["flags"] = B.checks(wool)
    with pytest.raises(RuntimeError):
        C.bms_scanner_send(settings, t, actor="anna", notes=notes)
    wool["alloc"]["1"] = 12
    wool["flags"] = B.checks(wool)
    out = C.bms_scanner_send(settings, t, actor="anna", notes=notes, tasks=[t])
    assert out["sent"] == "o1" and BS.is_open(notes, "o1")
    put = [c for c in calls if c[0] == "PUT"][-1]
    sp = put[2]["splits"][0]
    assert put[1] == "/api/erp/bms-splits" and sp["extId"] == "o1" and sp["supplier"] == "NUNCAS"
    assert sp["stores"] == ["1", "2", "3", "4", "5"]
    w = next(x for x in sp["lines"] if x["code"] == "354326")
    assert w["alloc"] == {"1": 12, "2": 12, "3": 6, "4": 6, "5": 12} and w["bms"] == 0 and w["arrived"] == 48
    # 发出去的单这次没读到（数据库没读全）：不发，免得平台把它取消
    with pytest.raises(BS.ScannerError):
        BS.snapshot([], notes)


def test_scanner_events_count_at_once_and_ddt_closes(setup, tmp_path):
    settings, notes, t, calls = setup
    C.bms_scanner_send(settings, t, actor="anna", notes=notes, tasks=[t])
    at = "2026-12-11T09:00:00Z"
    PLATFORM.extend([
        {"id": 1, "extId": "o1", "kind": "placed", "lineKey": _key(t, "354326"), "stores": ["1", "2"], "byName": "Luca", "at": at},
        # 点到 42 件不是 48：S.CONCORDIO 少 6 件，扫码枪上直接改
        {"id": 2, "extId": "o1", "kind": "qty", "lineKey": _key(t, "354326"), "stores": ["5"],
         "alloc": {"1": 12, "2": 12, "3": 6, "4": 6, "5": 6}, "bms": 0, "counted": 42, "byName": "Luca", "at": at},
        {"id": 3, "extId": "o1", "kind": "placed", "lineKey": _key(t, "354321"), "stores": ["1"], "byName": "Luca", "at": at},
        {"id": 4, "extId": "o1", "kind": "ready", "stores": ["1"], "byName": "Luca", "at": at},
        {"id": 5, "extId": "o1", "kind": "note", "lineKey": _key(t, "354321"), "text": "scatola rotta", "byName": "Luca", "at": at},
    ])
    out = C.bms_scanner_sync(settings, [t], actor="anna", notes=notes)
    assert out["events"] == 5 and BS.cfg(settings)["cursor"] == 5
    wool = next(x for x in t["lines"] if x["code"] == "354326")
    assert wool["alloc"]["5"] == 6 and wool["counted"] == 42 and wool["by"] == "Luca" + N.SCANNER
    assert B.level(wool) == B.CHECK and any("扫码枪点到 42" in f for _l, f in wool["flags"])
    assert not any(lv == B.BLOCK for lv, _f in wool["flags"])          # 合计按点到的算
    st = BS.state_of(notes, "o1")
    assert st["ready"]["1"]["by"] == "Luca" and st["notes"][0]["text"] == "scatola rotta"
    # 同事电脑也取回同一批事件：只算一次
    other = N.SharedNotes(notes.folder, me="marco", host="PC2").reload()
    assert other.add_scan(PLATFORM) == 0
    # 重新读一遍（像重开程序）：改的件数照样在
    t2 = B.finish(B.build_task({"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}, t["_plan"] if "_plan" in t else
                               B.read_plan(_nuncas(tmp_path)), [_arr(1, date(2026, 11, 25), "NUNCAS",
                               [("354326", "8001704402284", 48, ""), ("354321", "8001704012292", 12, "")])], {},
                               edits=other.edits.get("o1")))
    assert next(x for x in t2["lines"] if x["code"] == "354326")["counted"] == 42
    # 快照里也是点到的
    sp = [c for c in calls if c[0] == "PUT"][-1][2]["splits"][0]
    assert next(x for x in sp["lines"] if x["code"] == "354326")["counted"] == 42
    # ITO 清单：齐了的店直接出；没齐的店要 force
    r = C.bms_scanner_export_ito(settings, t, ["1", "2"], folder=str(tmp_path / "ddt"), actor="anna", notes=notes,
                                 prods={"354326": {"sup": 77, "sup_code": "4000534"}}, stock={"354326": 40})
    assert r["files"] == [] and r["not_ready"] == ["2"]
    r = C.bms_scanner_export_ito(settings, t, ["1"], folder=str(tmp_path / "ddt"), actor="anna", notes=notes,
                                 prods={"354326": {"sup": 77, "sup_code": "4000534"}}, stock={"354326": 40}, tasks=[t])
    (s, path), = r["files"]
    from openpyxl import load_workbook
    rows = [list(x) for x in load_workbook(path).active.iter_rows(values_only=True)]
    assert rows[0] == ["商品编号", "商品条码", "商品名称", "商家编号", "商家编码", "数量", "库存"]
    assert rows[1] == ["354326", "8001704402284", " WOOL 2", 77, "4000534", 12, 40]
    assert BS.state_of(notes, "o1")["ddt"]["1"]
    # 其余几家也生成了 → 单子关掉，扫码枪上消失
    r = C.bms_scanner_export_ito(settings, t, ["2", "3", "4", "5"], folder=str(tmp_path / "ddt"), actor="anna",
                                 notes=notes, force=True, prods={}, stock={})
    assert r["closed"] == ["o1"] and not BS.is_open(notes, "o1")
    assert BS.snapshot([t], notes) == []
    # 撤销一家店的清单：重新打开
    C.bms_scanner_unddt(settings, t, ["5"], actor="anna", notes=notes)
    assert BS.is_open(notes, "o1") and "5" not in BS.state_of(notes, "o1")["ddt"]


def test_ito_check_refuses_a_wrong_file(setup, tmp_path, monkeypatch):
    settings, notes, t, _calls = setup
    real = BS.ito_rows
    monkeypatch.setattr(BS, "ito_rows", lambda t, s, p=None, st=None: [r[:5] + [r[5] * 10] + r[6:] for r in real(t, s, p, st)])
    with pytest.raises(BS.ScannerError):
        BS.export_ito(t, ["1"], str(tmp_path / "ddt"), prods={}, stock={})
    assert not list((tmp_path / "ddt").iterdir())          # 对不上的文件不留


def test_unsend_and_status(setup):
    settings, notes, t, calls = setup
    assert BS.status_text(t, notes) == ""
    C.bms_scanner_send(settings, t, actor="anna", notes=notes, tasks=[t])
    assert BS.status_text(t, notes) == "扫码枪：还没开始"
    C.bms_scanner_unsend(settings, t, actor="anna", notes=notes, tasks=[t])
    put = [c for c in calls if c[0] == "PUT"][-1][2]
    assert put["splits"] == [] and put["allowEmpty"] is True       # 撤回了：发空的，平台上取消
    assert not BS.is_open(notes, "o1")


def _key(t, code):
    return next(x["key"] for x in t["lines"] if x["code"] == code)
