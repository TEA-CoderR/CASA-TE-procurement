"""凑 BMS 的门店箱数可以填小数（2026-12-03 用户：半箱半箱拼一箱，或三家店 0.2 / 0.3 / 0.5）：
只有并进 BMS 的门店能填小数；同一个商品几家店合计要整箱；每家折成件数要整件；不对的不能配货"""
import os

import pytest
from openpyxl import load_workbook

import store_orders as S
import order_resync as RS
from test_store_orders import _scheda, FILL
from test_order_resync import _setup, _set


def _d(sugg, daily=1.0, inv=0):
    return {"sugg": sugg, "daily": daily, "inv": inv}


def _plan(colli, moq_amount=100, stores=(1, 2, 3)):
    sc = _scheda(moq_amount=moq_amount)
    dem = {s: {"1": _d(0), "2": _d(0), "3": _d(0)} for s in stores}
    return sc, S.plan_supplier(sc, dem, dict(FILL, far_stores=[], max_amount_gap=0, max_colli_gap=0,
                                             bms_order=[1, 2, 3]), list(stores), colli=colli, mode="all_bms")


def test_is_whole():
    assert S.is_whole(0.2 + 0.3 + 0.5) and S.is_whole(2) and S.is_whole(0.1 * 3 * 10)
    assert not S.is_whole(0.8) and not S.is_whole(2.4)


def test_three_stores_make_one_box():
    # B 一箱 6 件：0.5 = 3 件；A 一箱 10 件：0.2 / 0.3 / 0.5 = 2 / 3 / 5 件
    sc, p = _plan({1: {6: 0.2, 7: 1.5}, 2: {6: 0.3, 7: 0.5}, 3: {6: 0.5}})
    assert S.bms_ordered(p["bms"])
    assert abs(p["bms"]["lines"][6] - 1) < 1e-9 and p["bms"]["lines"][7] == 2
    assert S.fraction_problems(sc, p) == []
    S.check_fractions([("周一", sc, p)])                      # 不抛


def test_total_not_whole_is_blocked():
    sc, p = _plan({1: {6: 0.2}, 2: {6: 0.3}, 3: {6: 10}})
    probs = S.fraction_problems(sc, p)
    assert [(x["kind"], x["row"], round(x["total"], 6)) for x in probs] == [("total", 6, 10.5)]
    assert set(probs[0]["stores"]) == {1, 2, 3}               # 三家都标红
    with pytest.raises(S.FractionError) as e:
        S.check_fractions([("周一", sc, p)])
    assert "10.5" in str(e.value)


def test_pieces_not_whole_is_blocked():
    # C 一箱 12 件：0.2 = 2.4 件 → 不行（合计 1 箱也不行）
    sc, p = _plan({1: {8: 0.2}, 2: {8: 0.8}, 3: {6: 10}})
    probs = S.fraction_problems(sc, p)
    assert [(x["kind"], sorted(x["stores"])) for x in probs] == [("pieces", [1, 2])]
    fmt, *args = S.fraction_text(probs[0])
    assert fmt.format(*args) == "0.2 箱 × 每箱 12 件 = 2.4 件，不是整件"


def test_direct_store_cannot_split_box():
    sc = _scheda(moq_amount=50)
    dem = {1: {"1": _d(0)}}
    p = S.plan_supplier(sc, dem, dict(FILL, max_amount_gap=0, max_colli_gap=0), [1], colli={1: {6: 5.5}})
    assert p["stores"][1]["status"] == "direct"
    assert [x["kind"] for x in S.fraction_problems(sc, p)] == ["direct"]


def test_not_ordered_store_is_ignored():
    # 不够起订量、这次不订的门店：填了小数也不管
    sc = _scheda(moq_amount=1000)
    dem = {1: {"1": _d(0)}}
    p = S.plan_supplier(sc, dem, dict(FILL, max_amount_gap=0, max_colli_gap=0), [1], colli={1: {6: 0.5}})
    assert p["stores"][1]["status"] == "wait"
    assert S.fraction_problems(sc, p) == []


def test_allocate_refuses_bad_fraction(tmp_path):
    sc, p = _plan({1: {6: 0.2}, 2: {6: 0.3}, 3: {6: 10}})
    sc["path"], sc["day"] = "x", "周一"
    calc = {"schede": [sc], "stores": [1, 2, 3], "demand": {s: {"1": _d(0)} for s in (1, 2, 3)}, "base": {}}
    with pytest.raises(S.FractionError):
        S.allocate(calc, {"x": {1: {6: 0.2}, 2: {6: 0.3}, 3: {6: 10}}}, dict(FILL, far_stores=[]),
                   str(tmp_path / "out"), log=lambda *a: None, modes={"x": "all_bms"})
    assert not os.path.exists(tmp_path / "out")             # 一个文件都没写


def test_box_value_reads_fractions():
    assert S._box_value(0.5) == 0.5 and S._box_value("0,25") == 0.25 and S._box_value(2.0) == 2
    assert S._box_value(-1) is None and S._box_value("abc") is None


def test_fraction_written_to_bms_file(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {}, {3: {1: 0.5, 0: 10}, 4: {1: 0.5}})
    bms = os.path.join(folder, "Ordine_PROVA_BMS_0112.xlsx")
    wb = load_workbook(bms)
    assert wb["S.FILIPPO"][f"H{rows[1]}"].value == 0.5 and wb["S.MARCO"][f"H{rows[1]}"].value == 0.5
    assert not RS.scan(mp)["changed"]                         # 读回来和程序写的一样（小数不当写错）


def test_resync_fraction_in_bms_ok_but_not_in_direct(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {1: {0: 30}}, {3: {1: 1}, 4: {2: 6}})
    bms = os.path.join(folder, "Ordine_PROVA_BMS_0112.xlsx")
    _set(bms, "S.FILIPPO", f"H{rows[1]}", 0.5)                # S.FILIPPO 1 → 0.5
    _set(bms, "S.MARCO", f"H{rows[1]}", 0.5)                  # S.MARCO 0 → 0.5：合计 1 箱，可以
    f1 = os.path.join(folder, "Ordine_PROVA_FOIANO_0112.xlsx")
    _set(f1, "FOIANO", f"H{rows[0]}", 29.5)                   # 直送不能拆箱 → 不改
    res = RS.scan(mp)
    assert sorted((c["sid"], c["new"]) for c in res["cells"]) == [(3, 0.5), (4, 0.5)]
    assert [(b["sid"], b.get("fraction")) for b in res["bad"]] == [(1, True)]
    assert res["lines"][1][rows[0]] == 30


def test_resync_bms_total_not_whole_not_changed(tmp_path):
    sc, rows, folder, st, mp, written = _setup(tmp_path, {}, {3: {1: 1}, 4: {2: 6}})
    bms = os.path.join(folder, "Ordine_PROVA_BMS_0112.xlsx")
    _set(bms, "S.FILIPPO", f"H{rows[1]}", 0.5)                # 只改了一家：合计 0.5 箱 → 不改
    res = RS.scan(mp)
    assert res["cells"] == [] and [b["sid"] for b in res["bad"]] == [3]
    assert res["lines"][3][rows[1]] == 1


def test_thirds_written_as_033_034_are_accepted():
    # 真实单 IDEA PIOGGIA 11-10：一箱 60 件三家店分，写 0.33 / 0.33 / 0.34 → 每家 20 件
    items = [{"row": 6, "code": "1", "ean": "", "desc": "OMBR", "pack": 60, "price": 1.0},
             {"row": 7, "code": "2", "ean": "", "desc": "GOLF", "pack": 48, "price": 1.0}]
    sc = _scheda(items=items)
    plan = {"stores": {}, "bms": {"status": "direct", "per_store": {1: {6: 0.33, 7: 0.33}, 2: {6: 0.33, 7: 0.33},
                                                                    3: {6: 0.34, 7: 0.34}}}}
    assert S.fraction_problems(sc, plan) == []
    assert [S.share_pieces(n, 60) for n in (0.33, 0.33, 0.34)] == [20, 20, 20]


def test_half_of_single_piece_box_is_blocked():
    # 真实单 BEPER 11-26：一箱 1 件，两家店各 0.5 箱 → 半件，分不了
    items = [{"row": 6, "code": "1", "ean": "", "desc": "SCOPA", "pack": 1, "price": 99.0}]
    sc = _scheda(items=items)
    plan = {"stores": {}, "bms": {"status": "direct", "per_store": {4: {6: 0.5}, 5: {6: 0.5}}}}
    assert [x["kind"] for x in S.fraction_problems(sc, plan)] == ["pieces"]


# ---- 2026-12-03 用户：小数只有人手能填，程序任何时候都不要填小数 ----
def test_stepper_never_makes_fractions():
    from erp_widgets import step_value
    assert step_value(0.5, "+") == 1 and step_value(0.5, "-") == 0          # 小数点 ± 到整数
    assert step_value(1.5, "-") == 1 and step_value(1.5, "+") == 2
    assert step_value(0.33, "+") == 1 and step_value(2, "+") == 3 and step_value(1, "-") == 0
    assert step_value(0, "-") is None                                        # 到 0 了不动
    for cur in (0, 0.2, 0.5, 1, 1.25, 3.999, 7):
        for w in "+-":
            v = step_value(cur, w)
            assert v is None or (isinstance(v, int) and v >= 0)


def test_program_suggestions_and_fill_are_whole_boxes():
    """建议箱数（两种算法）、凑单加箱都是整箱"""
    import random
    rnd = random.Random(7)
    v2 = {"engine": "v2"}
    for _ in range(300):
        d = {"sugg": rnd.choice([0, 1, 3, 5.5, 7, 13, 40.2]), "daily": rnd.choice([0, 0.1, 0.7, 3.3]),
             "inv": rnd.choice([0, 2, 9]), "tier": rnd.choice("ABC"), "cycle": 30}
        pack = rnd.choice([1, 4, 6, 12, 60])
        for algo in (None, v2):
            n = S.colli_for(d, pack, algo)
            assert isinstance(n, int), (d, pack, algo, n)
    sc, plan = _plan(None)
    for st in plan["stores"].values():
        assert all(float(n).is_integer() for n in (st.get("lines") or {}).values())
    for ln in ((plan.get("bms") or {}).get("per_store") or {}).values():
        assert all(float(n).is_integer() for n in (ln or {}).values())


def test_agent_set_boxes_is_whole():
    """采购助手 / MCP 改箱数：只能整数（小数只有人在界面上填）"""
    import commands as C
    calc = {"schede": [{"name": "ACME", "path": "p"}], "_ui": {"colli": {}}}
    for bad in (0.5, 2.7):
        with pytest.raises(ValueError):
            C.store_set_boxes(calc, "ACME", 2, 5, bad)
    C.store_set_boxes(calc, "ACME", 3, 5, 2.0)
    got = calc["_ui"]["colli"]["p"]
    assert 5 not in got.get(2, {}) and got[3][5] == 2 and isinstance(got[3][5], int)


# ---- 2026-12-04 用户：凑 BMS 拆箱直接填件数，程序换成箱数 ----
def test_pieces_to_boxes():
    from store_detail_window import pieces_to_boxes, pieces_text
    assert pieces_to_boxes("24", 12) == 2 and isinstance(pieces_to_boxes(24, 12), int)
    assert pieces_to_boxes("6", 12) == 0.5 and pieces_to_boxes("", 12) == 0
    for bad in ("2.5", "-3", "abc"):
        with pytest.raises(ValueError):
            pieces_to_boxes(bad, 12)
    third = pieces_to_boxes(20, 60)
    assert pieces_text(third, 60) == "20"
    assert S.is_whole(third * 3)                              # 三家各 20 件 = 正好 1 箱（不取整才加得回来）
    assert S.is_whole(sum(pieces_to_boxes(p, 7) for p in (1, 2, 4)))


def test_pieces_split_passes_bms_fraction_check():
    """三家凑 BMS 的店各填 20 件（每箱 60 件）：小数检查认，合计 1 箱"""
    sc = {"items": [{"row": 5, "pack": 60}]}
    from store_detail_window import pieces_to_boxes
    b = pieces_to_boxes(20, 60)
    plan = {"stores": {}, "bms": {"status": "direct", "per_store": {1: {5: b}, 2: {5: b}, 3: {5: b}}}}
    assert S.fraction_problems(sc, plan) == []
    plan["bms"]["per_store"][3] = {5: pieces_to_boxes(10, 60)}          # 合计 50 件，不是整箱
    assert [p["kind"] for p in S.fraction_problems(sc, plan)] == ["total"]


def test_pieces_boxes_survive_order_file_roundtrip():
    """件数换成的 1/3 箱写进订单文件再读回来：和程序记的一样，三家合计还是整箱（以前写文件留 4 位 → 0.9999）"""
    import re
    from store_detail_window import pieces_to_boxes
    b = pieces_to_boxes(20, 60)
    xml = S._cell_xml("F5", b, "")
    back = S._box_value(re.search(r"<v>(.*)</v>", xml).group(1))
    assert back == b and S.is_whole(back * 3)
    assert S._box_value("0.5") == 0.5 and S._box_value(2.0) == 2 and S._cell_xml("A1", 3.0, "") == '<c r="A1"><v>3</v></c>'
    assert S._cell_xml("A1", 1.7425, "") == '<c r="A1"><v>1.7425</v></c>'


def test_total_problem_text_in_pieces():
    """合计不是整箱：提示写件数、差几件（2026-12-04 实测：「0.666667 箱」不好懂）"""
    from store_detail_window import pieces_to_boxes
    sc = {"items": [{"row": 5, "pack": 24}]}
    b = pieces_to_boxes(8, 24)
    plan = {"stores": {}, "bms": {"status": "direct", "per_store": {1: {5: b}, 2: {5: b}}}}
    fmt, *args = S.fraction_text(S.fraction_problems(sc, plan)[0])
    assert fmt.format(*args) == "凑 BMS 的几家店合计 16 件（0.667 箱），差 8 件凑满整箱"
