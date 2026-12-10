"""季节货（圣诞等）调货建议（用户 2026-12-10 选「季节货单独规则」）：不看采销平衡、天数按到季末算、季末后不调"""
from datetime import date

import bal_actions as BA


def _row(name, per, sup_name="DUE ESSE", price=5.0):
    sq = sum(x.get("sq", 0) for x in per.values())
    return {"code": "1", "ean": "801", "name": name, "sup": 9, "sup_name": sup_name,
            "sq": sq, "cost": sq * price, "pq": 0, "pv": 0, "per": per}


PER = {1: {"stock": 30, "sq": 9}, 2: {"stock": 1, "sq": 90}, 3: {"stock": 10, "sq": 45}}


def test_christmas_goods_ignore_balance_and_fill_to_season_end():
    r = _row("PALLINE NATALE ROSSE", PER)
    out = BA.transfer_suggestions([r], 90, (1, 2, 3), donors=set(), today=date(2026, 12, 10))
    assert [(x["frm"], x["to"], x["qty"]) for x in out] == [(1, 2, 14)]   # 到 24/12 还 15 天：每天 1 件，有 1 件 → 补 14
    assert out[0]["season_end"] == date(2026, 12, 24)
    # 供应商名字是圣诞的也算
    out = BA.transfer_suggestions([_row("PALLINE ROSSE", PER, "DUE ESSE CHRISTMAS")], 90, (1, 2, 3), donors=set(),
                                  today=date(2026, 12, 10))
    assert len(out) == 1


def test_christmas_goods_keep_enough_and_stop_after_season():
    r = _row("PALLINE NATALE", {1: {"stock": 6, "sq": 18}, 2: {"stock": 0, "sq": 90}})
    # 调出店每天 0.2 件 × 15 天 = 3，至少留 1/3 = 2 → 留 3，调 3
    out = BA.transfer_suggestions([r], 90, (1, 2), donors=set(), today=date(2026, 12, 10))
    assert [x["qty"] for x in out] == [3]
    assert BA.transfer_suggestions([r], 90, (1, 2), donors=set(), today=date(2026, 12, 27)) == []
    # 关掉季节货规则：和别的货一样（不是压货的店不调出）
    p = dict(BA.suggest_defaults(), season=0)
    assert BA.transfer_suggestions([r], 90, (1, 2), donors=set(), params=p, today=date(2026, 12, 10)) == []


def test_season_end_dates():
    assert BA.season_end(["XMAS TREE"], date(2026, 11, 1)) == date(2026, 12, 24)
    assert BA.season_end(["XMAS TREE"], date(2026, 9, 1)) is None
    assert BA.season_end(["CALZA BEFANA"], date(2027, 1, 3)) == date(2027, 1, 6)
    assert BA.season_end(["UOVO PASQUA"], date(2027, 3, 1)) == date(2027, 3, 28)
    assert BA.season_end(["DETERSIVO"], date(2026, 12, 10)) is None
    assert BA._easter(2026) == date(2026, 4, 5)
