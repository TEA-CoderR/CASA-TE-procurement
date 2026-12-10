"""季节货过季不订（2026-12-10 用户：泳池药剂、户外椅 12 月还订了 1 箱）"""
from datetime import date

import forecast as F

P = dict(F.DEFAULT_PARAMS, engine="v2")
SUMMER = [0] * 11 + [1, 2, 0, 3, 2, 4, 1, 2, 3, 1, 0, 1] + [0] * 37     # 7–9 月卖，最近 11 周没卖


def test_summer_goods_out_of_season_are_not_ordered_and_marked():
    a = F.analyze(SUMMER, 0, "C", P)
    assert a["qty"] == 0 and a["off_season"] and "过季" in a["decision"]
    assert F.season_months(F.off_season(SUMMER, 30), date(2026, 12, 10)) == "7–9"
    # 关掉：照旧（最少陈列补 1 件）
    b = F.analyze(SUMMER, 0, "C", dict(P, off_season=False))
    assert not b["off_season"] and b["qty"] >= 1


def test_not_seasonal_or_season_coming():
    steady = [1, 0, 0, 1, 0, 0, 1, 0, 0, 1] * 6
    assert F.off_season(steady, 30) is None                          # 全年零星在卖
    xmas = [0] * 46 + [5, 10, 20, 30, 10, 2] + [0] * 8               # 去年同期接下来就是旺季：照常备货
    assert F.off_season(xmas, 30) is None
    assert F.off_season([0] * 11 + [1, 2] + [0] * 47, 30) is None    # 卖得太少看不出季节
    selling = [1] + SUMMER[1:]                                       # 最近还在卖
    assert F.off_season(selling, 30) is None


def test_off_season_not_restocked_when_out_of_stock():
    """2026-12-10 用户截图：夏季货没货 → 「没货 · 补 1 箱」把过季的 0 又变成 1 箱"""
    import store_orders as S
    d = {"sugg": 0, "inv": 0, "inv_raw": 0, "transit": 0, "long_daily": 0.1, "daily": 0.05, "decision": ""}
    assert S.colli_for(d, 4) == 1
    d["decision"] = "⚪【过季】季节货 · 旺季 5–9 月"
    assert S.slow_restock(d, 4) is None and S.colli_for(d, 4) == 0
