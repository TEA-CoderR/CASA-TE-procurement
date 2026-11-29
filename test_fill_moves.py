"""加商品凑单：主订单里有、但不在这家订的商品也要能搜到（2026-11-29 BAGNO DOVE 750ML）；门店订货明细箱数"""
import service as S
import order_detail as OD

NG, MG = "Canvass 49 New Grieco.xlsx", "formattato_059603.xlsx"


def _rows():
    return [
        # 自动凑单换到了 MEGA，主订单里有 NEW GRIECO 的价格
        S._price_row_base(2, 1, {NG: 2.626, MG: 2.66}, {NG: 12, MG: 12}, "8720181022494", "BAGNO DOVE", 12),
        # 之前在 MEGA 加商品凑单加的：只有 MEGA 的价格
        S.make_added_row(3, {"ean": "111", "price": 1.0, "pack": 6, "name": "UNO"}, 6, MG, [NG, MG]),
        # 已经在 NEW GRIECO 订
        S._price_row(4, 2, {NG: 1.5, MG: 1.6}, {NG: 6, MG: 6}, "222", "DUE"),
        # 这次没订（数量 0）
        S._price_row(5, 0, {NG: 3.0, MG: None}, {NG: 4, MG: 1}, "333", "TRE"),
    ]


def test_other_order_items():
    rows = _rows()
    assign = {2: MG, 3: MG, 4: NG, 5: NG}
    got = {x["ean"]: x for x in S.other_order_items(rows, assign, NG)}
    assert set(got) == {"8720181022494", "333"}           # 没有报价表时：只有主订单里有 NEW GRIECO 价格的
    a = got["8720181022494"]
    assert a["cur"] == MG and a["cur_boxes"] == 1 and a["price"] == 2.626 and a["pack"] == 12 and not a["from_quote"]
    assert got["333"]["cur"] is None
    got = {x["ean"]: x for x in S.other_order_items(rows, assign, NG, {"111": {"price": 0.9, "pack": 6}})}
    assert set(got) == {"8720181022494", "111", "333"}    # 报价里有 → 也列出来，用报价的价格
    assert got["111"]["from_quote"] and got["111"]["price"] == 0.9 and got["111"]["cur_boxes"] == 1


def test_with_supplier_price_and_move():
    r = _rows()[1]                       # 按件数订的行，只有 MEGA 价格
    r2 = S.with_supplier_price(r, NG, 0.9, 4)
    assert r2["unit"][NG] == 0.9 and r2["packs"][NG] == 4 and r2["colli"][NG] == 2      # 6 件 → 2 箱 × 4
    assert r2["added"] == MG and r["unit"][NG] is None                                    # 原来的行不动
    b = S.with_supplier_price(_rows()[0], NG, 2.5, 6)           # 数据库箱规的行：1 箱 12 件 → NEW GRIECO 2 箱 × 6
    assert b["colli"][NG] == 2 and b["base_pack"] == 12


def test_set_row_qty_back_to_original_is_still_a_change_for_rewrite():
    # 上次修改分配改过（3 → 2），这次改回 3：qty_orig 没了，但和打开窗口时的 2 不一样 → 要重新写入
    r = S.set_row_qty(S._price_row(2, 3, {NG: 1.0}, {NG: 6}, "1", "X"), 2)
    assert r["qty_orig"] == 3
    r2 = S.set_row_qty(r, 3)
    assert "qty_orig" not in r2 and r2["qty"] != r["qty"]


def test_order_detail_added_rows_in_boxes():
    added = S.make_added_row(3, {"ean": "111", "price": 1.0, "pack": 4, "name": "UNO"}, 8, MG, [MG])
    normal = S._price_row(2, 2, {MG: 1.0}, {MG: 6}, "222", "DUE")
    d = OD.build({"state": {"rows": [normal, added], "assignment": {2: MG, 3: MG}, "baseline": {2: MG, 3: MG},
                            "sources": {}}}, {})
    by = {x["row"]: x for x in d["lines"]}
    assert not d["pieces_mode"]
    x = by[3]
    assert x["want"] == 2 and x["want_unit"] == "箱" and x["boxes"] == 2 and x["pieces"] == 8   # 不再写「8 件」
    assert "8" in x["note"]
    assert abs(x["amount"] - 8.0) < 1e-9
