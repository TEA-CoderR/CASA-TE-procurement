"""MCP 的 BMS 分货修改（2026-12-11）：要确认号、改的是共享记录、能撤销、演练模式挡住、别的电脑改了会套上"""
from datetime import date

import pytest

import bms_split as B
import bms_split_notes as N
import mcp_bms as MB
import mcp_tools as MT
from test_bms_split import _arr, _dopla, _dopla_arrival, _nuncas


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    import commands as C
    monkeypatch.setattr(C, "audit", lambda *a, **k: None)
    plan = B.read_plan(_nuncas(tmp_path))
    a = _arr(1, date(2026, 11, 25), "NUNCAS", [("354326", "", 48, ""), ("354321", "", 12, "")])
    t = B.finish(B.build_task({"id": "o1", "date": date(2026, 11, 20), "supplier": "NUNCAS"}, plan, [a], {}))
    t["_plan"] = plan
    dp = B.read_plan(_dopla(tmp_path))
    d = B.finish(B.build_task({"id": "o2", "date": date(2026, 10, 1), "supplier": "DOPLA"}, dp, [_dopla_arrival()], {}))
    d["_plan"] = dp
    folder = str(tmp_path / N.DIR)
    notes = N.SharedNotes(folder, me="Claude", host="PC1").reload()
    c = {"settings": {"tracking": {"folder": str(tmp_path)}}, "actor": "Claude"}
    c["bms"] = {"tasks": [t, d], "unmatched": [], "errors": [], "ctx": {"barcodes": {}}, "notes": notes}
    return c


def _wool(ctx):
    return next(x for x in ctx["bms"]["tasks"][0]["lines"] if x["code"] == "354326")


def test_set_needs_ticket_then_shared_and_undo(ctx, tmp_path):
    p = MB.set_prepare(ctx, {"order": "o1", "changes": [{"item": "354326", "store": "FOIANO", "qty": 6},
                                                        {"item": "354326", "store": "BMS", "qty": 6}],
                             "confirm": ["354326"]})
    assert p["确认号"] and p["明细"][0]["改成"]["FOIANO"] == 6 and p["明细"][0]["确认"]
    assert _wool(ctx)["alloc"]["1"] == 12                                  # 只准备：没改
    r = MT.apply_change(ctx, {"ticket": p["确认号"]})
    assert _wool(ctx)["alloc"]["1"] == 6 and _wool(ctx)["acked"] and "undo_change" in r["撤销"]
    other = N.SharedNotes(str(tmp_path / N.DIR), me="anna", host="PC2").reload()
    assert other.edits["o1"][_wool(ctx)["key"]]["1"] == 6                  # 别的电脑读得到
    MT.undo_change(ctx, {"ticket": p["确认号"]})
    assert _wool(ctx)["alloc"]["1"] == 12 and not _wool(ctx)["acked"]
    assert not other.reload().edits.get("o1")


def test_confirm_blocked_when_total_wrong(ctx):
    with pytest.raises(RuntimeError):
        MB.set_prepare(ctx, {"order": "o1", "changes": [{"item": "354326", "store": "1", "qty": 30}], "confirm": ["354326"]})
    with pytest.raises(RuntimeError):
        MB.set_prepare(ctx, {"order": "o1", "changes": [{"item": "354326", "store": "ROMA", "qty": 3}]})


def test_other_computer_change_is_picked_up(ctx, tmp_path):
    other = N.SharedNotes(str(tmp_path / N.DIR), me="anna", host="PC2").reload()
    k = _wool(ctx)["key"]
    other.set_cells("o1", [(k, "2", 0), (k, "bms", 12)])
    MB.set_prepare(ctx, {"order": "o1", "confirm": [k]})                   # 准备时先套上别人改的
    assert _wool(ctx)["alloc"]["2"] == 0 and _wool(ctx)["bms"] == 12


def test_stores_and_reset(ctx):
    p = MB.stores_prepare(ctx, {"order": "NUNCAS", "stores": ["S.FILIPPO", "sm", "5"]})
    MT.apply_change(ctx, {"ticket": p["确认号"]})
    t = ctx["bms"]["tasks"][0]
    assert t["stores"] == ["3", "4", "5"] and ctx["bms"]["notes"].manual["stores"]["o1"] == ["3", "4", "5"]
    MT.undo_change(ctx, {"ticket": p["确认号"]})
    assert "o1" not in ctx["bms"]["notes"].manual["stores"]
    p = MB.set_prepare(ctx, {"order": "o1", "changes": [{"item": "354326", "store": "1", "qty": 0}]})
    MT.apply_change(ctx, {"ticket": p["确认号"]})
    assert MB.reset_prepare(ctx, {"order": "o2"})["要恢复的"] == 0
    p = MB.reset_prepare(ctx, {"order": "o1"})
    MT.apply_change(ctx, {"ticket": p["确认号"]})
    assert _wool(ctx)["alloc"]["1"] == 12


def test_link_same_and_undo(ctx):
    d = ctx["bms"]["tasks"][1]
    x = next(x for x in d["lines"] if x.get("swap"))
    p = MB.link_prepare(ctx, {"order": "o2", "item": x["key"], "action": "same"})
    assert p["明细"][0]["可能就是订的"]
    MT.apply_change(ctx, {"ticket": p["确认号"]})
    rosa = next(x for x in ctx["bms"]["tasks"][1]["lines"] if x["code"] == "184394")
    assert rosa["A"] == 30 and rosa["swap_in"] and ctx["bms"]["notes"].links["yes"]
    MT.undo_change(ctx, {"ticket": p["确认号"]})
    assert not ctx["bms"]["notes"].links["yes"]
    rosa = next(x for x in ctx["bms"]["tasks"][1]["lines"] if x["code"] == "184394")
    assert rosa["A"] == 0


def test_test_mode_blocks_writes(ctx):
    ctx["deter"] = {"sandbox": {"dir": "x"}}
    with pytest.raises(RuntimeError):
        MB.set_prepare(ctx, {"order": "o1", "confirm": ["354326"]})


def test_tools_registered():
    names = {t.name for t in MT.build_tools()}
    assert {"bms_split_set_prepare", "bms_split_stores_prepare", "bms_split_link_prepare", "bms_split_manual_prepare",
            "bms_split_export", "bms_split_list", "bms_split_detail"} <= names
