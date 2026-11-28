"""门店订货明细（order_detail.build）"""
import order_detail as OD

A, B, C = "formattato_059603.xlsx", "Listino_01 - Offerte.xlsx", "(Prezzi)FlliPetrillo_Base_14_11.xlsx"


def _summary():
    rows = [
        # 1. 最低价那家订：2 箱 × 6 件 × 1.00
        {"row": 2, "qty": 2, "ean": "111", "articolo": "UNO", "prices": {A: 6.0, B: 7.2}, "amt": {A: 6.0, B: 7.2},
         "unit": {A: 1.0, B: 1.2}, "packs": {A: 6, B: 6}, "inv": 6, "daily": 1.0},
        # 2. 凑起订量换到 B（多花 1.2 × 1）
        {"row": 3, "qty": 1, "ean": "222", "articolo": "DUE", "prices": {A: 6.0, B: 7.2}, "amt": {A: 6.0, B: 7.2},
         "unit": {A: 1.0, B: 1.2}, "packs": {A: 6, B: 6}},
        # 3. 批发商都没有报价
        {"row": 4, "qty": 3, "ean": "333", "articolo": "TRE", "prices": {A: None, B: None}, "packs": {}},
        # 4. 只有方案排除的批发商（C）有货
        {"row": 5, "qty": 1, "ean": "444", "articolo": "QUATTRO", "prices": {C: 5.0}, "unit": {C: 0.5},
         "packs": {C: 10}},
        # 5. 数据库箱规换算：门店要 12 件（2 箱 × 6），A 一箱 8 件 → 订 2 箱 16 件；数量在修改分配里改过
        {"row": 6, "qty": 2, "qty_orig": 3, "ean": "555", "articolo": "CINQUE", "base_pack": 6, "need": 12,
         "prices": {A: 8.0}, "amt": {A: 8.0}, "unit": {A: 0.5}, "packs": {A: 8}, "colli": {A: 2}},
        # 6. 数量是 0：不订
        {"row": 7, "qty": 0, "ean": "666", "articolo": "SEI", "prices": {A: 6.0}, "packs": {A: 6}},
    ]
    return {
        "supplier_labels": {A: "MEGA CASH", C: "PETRILLO"},
        "missing_items": [{"row": 4, "reason": "没有任何报价", "offers": []},
                          {"row": 5, "reason": "只有被排除的供应商有报价", "offers": [C]}],
        "changes": [{"row": 3, "source": "自动凑单"}],
        "transfers": [{"ean": "111", "from": 999, "pieces": 4}],
        "state": {"rows": rows, "labels": {B: "MELONI"},
                  "assignment": {2: A, 3: B, 6: A}, "baseline": {2: A, 3: A, 5: C, 6: A}, "sources": {}},
    }


def test_lines_and_totals():
    d = OD.build(_summary(), {})
    by = {x["row"]: x for x in d["lines"]}
    assert [x["row"] for x in d["lines"]] == [2, 3, 4, 5, 6, 7]

    a = by[2]
    assert a["status"] == OD.ORDERED and a["supplier"] == "MEGA CASH"
    assert (a["boxes"], a["pack"], a["pieces"]) == (2, 6, 12)
    assert abs(a["amount"] - 12.0) < 1e-9 and a["extra"] is None and a["reason"] == ""
    assert "调货" in a["note"]
    assert abs(a["days_after"] - 18) < 1e-9          # (6 + 12) ÷ 1

    b = by[3]
    assert b["supplier"] == "MELONI" and b["cheapest"] == "MEGA CASH"
    assert abs(b["extra"] - 1.2) < 1e-9 and b["reason"] == "凑起订量"

    assert by[4]["status"] == OD.MISSING and by[4]["reason"] == "批发商都没有报价"
    assert by[5]["status"] == OD.MISSING and by[5]["reason"] == "只有方案排除的批发商有货"
    assert "PETRILLO" in by[5]["note"]

    e = by[6]
    assert (e["boxes"], e["pieces"], e["need"]) == (2, 16, 12) and e["want_orig"] == 3
    assert "12" in e["note"] and "16" in e["note"]

    assert by[7]["status"] == OD.SKIPPED and by[7]["reason"] == "数量为 0"

    c = d["counts"]
    assert (c["total"], c["ordered"], c["missing"], c["skipped"]) == (6, 3, 2, 1)
    assert c["reasons"] == {"批发商都没有报价": 1, "只有方案排除的批发商有货": 1, "数量为 0": 1}
    # 每家合计：金额 = 订单数量 × 价格，和比价结果里每家的金额一样
    sp = {x["name"]: x for x in d["suppliers"]}
    assert set(sp) == {"MEGA CASH", "MELONI"}
    assert sp["MEGA CASH"]["items"] == 2 and sp["MEGA CASH"]["boxes"] == 4
    assert abs(sp["MEGA CASH"]["amount"] - (12.0 + 16.0)) < 1e-9
    assert abs(d["amount"] - (12.0 + 7.2 + 16.0)) < 1e-9
    assert d["suppliers"][0]["name"] == "MEGA CASH"        # 金额大的在前


def test_string_keys_from_history_file():
    """历史记录文件（json）里分配的键是文字"""
    s = _summary()
    st = s["state"]
    for k in ("assignment", "baseline"):
        st[k] = {str(r): v for r, v in st[k].items()}
    d = OD.build(s, {})
    assert d["counts"]["ordered"] == 3
    assert {x["row"]: x["cheapest"] for x in d["lines"]}[3] == "MEGA CASH"


def test_labels_fallback_from_file_name():
    """没有记下名称的报价文件：按文件名猜（petrillo → PETRILLO），猜不出用文件名"""
    lab = OD.label_map({"state": {"rows": [{"prices": {C: 1.0, "Canvass 47 New Grieco.xlsx": 1.0, "xyz.xlsx": 1}}]}},
                       {})
    assert lab[C] == "PETRILLO"
    assert lab["Canvass 47 New Grieco.xlsx"] == "NEW GRIECO"
    assert lab["xyz.xlsx"] == "xyz"


def test_empty():
    d = OD.build({}, {})
    assert d["lines"] == [] and d["amount"] == 0 and d["counts"]["total"] == 0


def test_line_flags():
    """要核对：只订 1–2 件；单个商品 ≥ €300 金额大，≥ €1,000 金额异常"""
    assert [k for k, _t in OD.line_flags(1, 5)] == ["few"]
    assert [k for k, _t in OD.line_flags(2, 5)] == ["few"]
    assert OD.line_flags(3, 299.99) == []
    assert [k for k, _t in OD.line_flags(24, 300)] == ["big"]
    assert [k for k, _t in OD.line_flags(1, 1500)] == ["few", "huge"]
    assert OD.line_flags(None, None) == []


def test_flags_in_build():
    s = _summary()
    s["state"]["rows"][0]["amt"] = {A: 200.0, B: 7.2}       # 2 箱 × €200 = €400
    s["state"]["rows"][1]["packs"] = {A: 6, B: 1}            # MELONI 一箱 1 件 → 只订 1 件
    d = OD.build(s, {})
    by = {x["row"]: x for x in d["lines"]}
    assert [k for k, _t in by[2]["flags"]] == ["big"]
    assert [k for k, _t in by[3]["flags"]] == ["few"]
    assert by[4]["flags"] == [] and by[6]["flags"] == []     # 没订到的、正常的不提醒
    assert (d["counts"]["check"], d["counts"]["few"], d["counts"]["big"]) == (2, 1, 1)
