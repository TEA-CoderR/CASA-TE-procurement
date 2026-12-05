"""AI 一起审核 DETERSIVO + 用户教的规则（2026-12-05）：只挑要人看的行、给建议和理由；规则记在同步文件夹、下次自动照做"""
import os
import sys
import types

import pytest

if "win32com" not in sys.modules:
    _w = types.ModuleType("win32com")
    _c = types.ModuleType("win32com.client")
    _w.client = _c
    sys.modules["win32com"] = _w
    sys.modules["win32com.client"] = _c

import deter_flow as DF
import deter_rules as DR
import mcp_deter as MD
import mcp_tools as MT
from test_mcp_deter import _ctx, _row


def _slow(store=4, code="SV", lbox=15, inv=59, daily=1.1 / 30, pack=4, price=5.25, **k):
    """S.MARCO SVELTO 那种：店里有很多、卖得很慢、门店要很多"""
    return _row(store, code, lbox, pack=pack, price=price, name="SVELTO PIATTI 1000ML X3 LIMONE",
                inv0=inv, daily0=daily, tier="C", **k)


def test_rules_file_add_remove_expire(tmp_path):
    root = str(tmp_path)
    r = DR.add(root, {"text": "SVELTO 这周促销", "name_has": "svelto", "action": "keep_list", "until": "2026-12-20"}, by="X")
    assert r["id"] == 1 and r["name_has"] == ["svelto"] and os.path.exists(DR.path_for(root))
    DR.add(root, {"text": "说明", "action": "note"})
    rules = DR.load(root)["rules"]
    from datetime import date
    assert len(DR.active(rules, date(2026, 12, 10))) == 2 and len(DR.active(rules, date(2026, 12, 21))) == 1
    with pytest.raises(ValueError):                    # 会改箱数的不能管全部商品
        DR.add(root, {"text": "全部不订", "action": "zero"})
    DR.remove(root, 1)
    assert [x["id"] for x in DR.load(root)["rules"]] == [2]


def test_review_proposes_cut_with_reason_and_rule_overrides():
    x = _slow()
    rows = [x, _row(1, "OK", 1)]
    props = DF.ai_review(rows, [], [])
    assert len(props) == 1 and props[0]["x"] is x                    # 只挑要人看的
    p = props[0]
    assert p["boxes"] < 15 and p["by"] == "程序判断" and "59" in p["reason"] and "月销" in p["reason"]
    assert p["new_amount"] < p["amount"]
    rule = {"id": 7, "text": "S.MARCO 的 SVELTO 在做促销，照清单", "store": 4, "name_has": ["svelto"], "action": "keep_list"}
    p2 = DF.ai_review(rows, [], [rule])[0]
    assert p2["boxes"] == 15 and p2["by"] == "规则 #7" and "促销" in p2["reason"]
    # 更具体的规则（指定商品）优先
    r2 = {"id": 8, "text": "这个固定 3 箱", "code": "SV", "action": "boxes", "boxes": 3}
    assert DF.ai_review(rows, [], [rule, r2])[0]["boxes"] == 3


def test_rule_brings_in_lines_that_are_not_big():
    y = _row(2, "PR", 2, name="PRIL GEL 540ML", inv0=5, daily0=0.5)
    props = DF.ai_review([y], [], [{"id": 1, "text": "PRIL 不要了", "name_has": ["pril"], "action": "zero"}])
    assert len(props) == 1 and props[0]["boxes"] == 0


def test_mcp_review_apply_and_rule_ticket(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, monkeypatch)
    x = _slow()
    ctx["deter"] = {"rows": [x, _row(1, "OK", 1)], "meta": {"stores": [1, 4], "snap": None, "files": {}}}
    r = MD.deter_review(ctx, {})
    assert len(r["要你看的"]) == 1 and r["要你看的"][0]["序号"] == 1 and any("起订量" in s for s in r["规则"])
    MD.deter_review_apply(ctx, {"overrides": [{"index": 1, "boxes": 5}]})
    assert x["fbox"] == 5 and x.get("edited")
    t = MD.deter_rule_add(ctx, {"text": "S.MARCO SVELTO 促销", "store": "S.MARCO", "name_has": ["SVELTO"], "action": "keep_list"})
    root = ctx["settings"]["wholesale_root"]
    assert "确认号" in t and not os.path.exists(DR.path_for(root))   # 两步：没 apply 前不写
    MT.apply_change(ctx, {"ticket": t["确认号"]})
    assert DR.load(root)["rules"][0]["store"] == 4
    r = MD.deter_review(ctx, {})
    assert r["要你看的"][0]["依据"] == "规则 #1" and r["要你看的"][0]["我建议"] == 15
    assert any("deter_rule_add" == t.name for t in MD.tools())
