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


def test_size_check_only_clear_replacements():
    """2026-12-06 用户：只要非常明确的，400 g 换 2000 g 完全不行，规格出入不要太大"""
    ok = [("SVELTO PIATTI PUMP 450ML LIMONE VERDE", "SVELTO PIATTI PUMP MENTA ML.450"),
          ("COCCOLINO AMMORBIDENTE 40 LAV", "COCCOLINO AMMORBIDENTE 50LAV"),
          ("SVELTO PIATTI LIMONE 980 ML", "SVELTO PIATTI LIMONE 1000 ML"),
          ("JUST FOR MEN BARBA&BAFFI NERO", "JUST FOR MEN BARBA&BAFFI NERO"),
          ("MASCHERA ELVIVE 300 COLORVIVE", "ELVIVE MASCHERA COLORVIVE ML.300"),
          ("DIXAN DISCS 21 LAV.4IN1 CLASSICO", "DIXAN DISCS X 21 CLASSICO"),
          ("SVELTO 980 ML X 3", "SVELTO 1000 ML X 3")]
    bad = [("SIMBA CROCCANTINI GATTO MANZO 400", "SIMBA GATTO CROCC.MANZO GR.2000"),
           ("SOFT MORBIDO 2750 ML PASSIONE", "SOFT MORBIDO CONC 2LT 95L PASSION"),
           ("FINISH GEL POWER 90 LAV. 3X600ML EG", "FINISH GEL POWER 600ML LIMONE"),
           ("FINISH GEL POWER 90 LAV.ML 600X3PZ.REG", "FINISH GEL POWER 600ML LIMONE"),
           ("SALVIETTE MILLEUSI 80PZ", "CLENDY SALVIETTE X 15 MILLEUSI"),
           ("SUPERFIVE CATTURACOLORE X 10", "SUPERFIVE CATTURACOLORE X 100"),
           ("DASH PODS LAVANDA PZ.44", "DASH PODS LAVANDA PZ.30"),
           ("ACE WC GEL DISINCROSTANTE 2*700ML", "ACE WC GEL 750ML DISINCROSTANTE"),
           ("FINISH ULTIMATE 34 CAPS", "FINISH ULTIMATE 25 CAPS")]
    assert all(GR.size_check(a, b)[0] for a, b in ok), [(a, b) for a, b in ok if not GR.size_check(a, b)[0]]
    assert not any(GR.size_check(a, b)[0] for a, b in bad), [(a, b) for a, b in bad if GR.size_check(a, b)[0]]


def test_verdict_needs_size_and_prefers_clear_candidate():
    c_big = {"ean": "1", "name": "SIMBA GATTO CROCC.MANZO GR.2000", "score": 0.95}
    c_ok = {"ean": "2", "name": "SIMBA GATTO CROCC.MANZO GR.400", "score": 0.85}
    r = {"old": {"name": "SIMBA CROCCANTINI GATTO MANZO 400 GR"}, "cands": [c_big]}
    assert DR.verdict(r) == DR.LOOK
    r["cands"] = [c_ok]
    assert DR.verdict(r) == DR.OK


def test_sure_needs_same_brand_and_same_code():
    c = lambda n: {"name": n, "score": 0.9}
    assert DR.sure("EXCELLENCE 4.54 CAST.MOG.RAMAT", c("EXCELLENCE 4.54 CAST MOG RAMATO"))
    assert not DR.sure("BELLE COLOR 001 BIONDO CHIARO", c("BELLE COLOR 8.01 BIONDO CHIARO NATURALE"))     # 另一个色号
    assert not DR.sure("AMACASA CANDEGGINA DELICATA 2 LT", c("ALBA CANDEGGINA 2LT DELICATA"))              # 另一个牌子
    assert DR.sure("NEKATARM CANFORA 20 TAVOLETTE", c("NEKATARM PIU' CANFORA TAVOLETTE PZ.20"))
    assert not DR.sure("FINISH GEL POWER 600ML", {"name": "FINISH GEL POWER 600ML LIMONE", "score": 0.7})     # 不够像
