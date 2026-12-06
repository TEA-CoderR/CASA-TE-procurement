"""DETERSIVO 缺货找替代（2026-12-06）：只找要订、几家都没报价的；Griglia 里有的替换进 Griglia，没有的只记录；下次检查清单换上"""
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if "win32com" not in sys.modules:                 # 云端没有 Excel：service 只要能 import
    _w = types.ModuleType("win32com")
    _c = types.ModuleType("win32com.client")
    _w.client = _c
    sys.modules["win32com"] = _w
    sys.modules["win32com.client"] = _c

import commands as C
import deter_replace as DR
import griglia_replace as GR
from test_griglia_replace import QUOTES, _grid


def _row(store, ean, name, fbox, in_quote=False, in_grid=None, code=""):
    return {"store": store, "ean": ean, "name": name, "code": code, "lbox": fbox, "fbox": fbox,
            "in_quote": in_quote, "in_grid": in_grid}


ROWS = [_row(1, "8001111000014", "COCCOLINO AMMORBIDENTE 40 LAV", 2, in_grid=True),
        _row(2, "8001111000014", "COCCOLINO AMMORBIDENTE 40 LAV", 3, in_grid=True),
        _row(1, "8007777000019", "SVELTO PIATTI LIMONE 980 ML", 1, in_grid=False),       # 不在 Griglia
        _row(1, "8003333000010", "SAPONE MARSIGLIA 250 GR", 1, in_grid=True),            # 没有像的
        _row(1, "8004444000013", "DETERSIVO PAVIMENTI 1 LT", 4, in_quote=True),          # 有报价：不找
        _row(5, "8005555000016", "CANDEGGINA 1 LT", 0)]                                  # 不订：不找


def test_missing_groups_by_ean_and_skips_quoted_and_zero():
    ms = DR.missing(ROWS)
    assert [m["ean"] for m in ms] == ["8001111000014", "8003333000010", "8007777000019"]
    assert ms[0]["boxes"] == 5 and ms[0]["need"] == {"FOIANO": 2, "MARLIA": 3}
    assert DR.stores_text(ms[0]) == "FOIANO 2 · MARLIA 3"


def test_find_marks_grid_rows_and_verdicts():
    g = _grid()
    sugg = DR.find(ROWS, g, QUOTES)
    by = {r["old"]["ean"]: r for r in sugg}
    coc = by["8001111000014"]
    assert coc["old"]["in_grid"] and coc["old"]["row"] and coc["old"]["boxes"] == 5     # Griglia 那一行带上（替换要用）
    assert coc["cands"][0]["ean"] == "8001111000021"
    sv = by["8007777000019"]
    assert not sv["old"]["in_grid"] and sv["cands"][0]["ean"] == "8002222000024"
    assert by["8003333000010"]["verdict"] == DR.NONE
    assert sum(DR.counts(sugg).values()) == 3
    assert sugg[-1]["verdict"] == DR.NONE                                           # 找不到的排最后


def test_record_no_grid_substitute_used_by_next_check(tmp_path):
    GR.set_shared("")
    g = _grid(str(tmp_path / "G.xlsx"))
    sugg = DR.find(ROWS, g, QUOTES)
    sv = next(r for r in sugg if r["old"]["ean"] == "8007777000019")
    assert DR.record(str(tmp_path), [(sv["old"], sv["cands"][0])], by="me") == 1
    done = GR.load_done(str(tmp_path))
    assert done["8007777000019"]["new"] == "8002222000024" and done["8007777000019"]["no_grid"]
    subs = GR.substitutes(done, g)                       # 新商品不在 Griglia 也算（原商品本来就不在）
    assert subs["8007777000019"]["ean"] == "8002222000024" and subs["8007777000019"]["in_grid"] is False
    rows = [dict(ROWS[2])]
    assert GR.apply_substitutes(rows, subs) == 1
    assert rows[0]["ean"] == "8002222000024" and rows[0]["in_grid"] is False and rows[0]["repl"]["old_ean"] == "8007777000019"
    # 原来的规矩不变：Griglia 的替代记录，新商品不在 Griglia 就不换
    assert GR.substitutes({"X": {"new": "Y"}}, g) == {}


def test_apply_splits_grid_and_record_only(tmp_path, monkeypatch):
    GR.set_shared("")
    g = _grid(str(tmp_path / "G.xlsx"))
    sugg = DR.find(ROWS, g, QUOTES)
    picks = [(r["old"], r["cands"][0]) for r in sugg if r["cands"]]
    seen = {}

    def fake_add(grid, ps, **k):
        seen["eans"] = [o["ean"] for o, _c in ps]
        return {"written": [(ps[0][0]["ean"], 4, 9)], "backup": "bk", "file": "G.xlsx", "checked": 10}
    monkeypatch.setattr(C, "griglia_add_replacements", fake_add)
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    res = C.deter_apply_replacements({}, g, picks, root=str(tmp_path))
    assert seen["eans"] == ["8001111000014"]                       # 只有 Griglia 里的去改 Griglia
    assert res["recorded"] == 1 and not res["skipped"]
    assert GR.load_done(str(tmp_path))["8007777000019"]["no_grid"]


def test_apply_refused_in_rehearsal():
    with pytest.raises(RuntimeError, match="演练"):
        C.deter_apply_replacements({"_dry_run": True}, None, [])


def test_alias_records_list_ean_when_grid_matched_by_code(tmp_path):
    GR.set_shared("")
    g = _grid(str(tmp_path / "G.xlsx"))
    rows = [_row(1, "8000000000999", "COCCOLINO AMMORBIDENTE 40 LAV", 2, in_grid=True, code="101")]
    sugg = DR.find(rows, g, QUOTES)
    o = sugg[0]["old"]
    assert o["ean"] == "8001111000014" and o["list_ean"] == "8000000000999"           # Griglia 按编号认出来
    assert DR.alias(str(tmp_path), [(o["ean"], 4, 9)], [(o, sugg[0]["cands"][0])]) == 1
    assert GR.load_done(str(tmp_path))["8000000000999"]["new"] == "8001111000021"


def test_mcp_tools_listed_and_prepare_needs_ticket(tmp_path, monkeypatch):
    import mcp_deter as MD
    import mcp_tools as MT
    names = {t.name for t in MT.build_tools()}
    assert {"deter_replacements", "deter_replace_prepare"} <= names
    ctx = {"settings": {}, "calc": {}, "actor": "Claude", "log": lambda m: None}
    g = _grid(str(tmp_path / "G.xlsx"))
    MD._S(ctx).update(rows=ROWS, meta={"stores": [1, 2]})
    monkeypatch.setattr(C, "deter_replacements",
                        lambda s, rows, root, pd, log=None: {"grid": g, "sugg": DR.find(rows, g, QUOTES), "pool": GR.pool(g, QUOTES)})
    monkeypatch.setattr(MD, "_root", lambda ctx: str(tmp_path))
    monkeypatch.setattr(MD, "_price_dir", lambda ctx: "")
    out = MD.deter_replacements(ctx, {})
    assert out["缺货商品"] == 3 and out["明细"][0]["候选"]
    i = next(d["序号"] for d in out["明细"] if d["条码"] == "8007777000019")
    t = MD.deter_replace_prepare(ctx, {"picks": [{"index": i}]})
    assert t["确认号"] and "只记替代记录" in t["明细"][0]["怎么登记"]
