"""
只读模拟（2026-12-05 SELL OUT 第 ② 步）：假设把现在 SELL OUT 评出来压货的「门店 × 供应商」都设上建议的采销动作
（压货严重 → 暂停进货，在压货 → 只补紧急），总仓采购 / 门店采购这次会默认少订哪些行、多少钱。

不写任何文件：动作只在内存里，不写同步文件夹；store_compute 只读 SCHEDA、查数据库。
用法：python tools/sim_bal_actions.py [central|pdv] [星期文件夹，空 = 全部] [结束日期 YYYY-MM-DD]
"""
import os
import sys
from collections import defaultdict
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bal_actions as BA          # noqa: E402
import commands as C              # noqa: E402
import reorder_service as R       # noqa: E402
import sellout as SO              # noqa: E402
import store_orders as S          # noqa: E402
from settings import load_settings   # noqa: E402


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else "central"
    day = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else None
    end = date.fromisoformat(sys.argv[3]) if len(sys.argv) > 3 else date.today() - timedelta(days=1)
    start = end - timedelta(days=89)
    settings = load_settings()
    db = R.make_db(settings.get("db") or None)
    print(f"SELL OUT {start:%d/%m/%Y} – {end:%d/%m/%Y}（90 天）· 全部门店 · 圣诞旺季={SO.is_peak(end)}")
    raw = SO.query(db, {"start": start, "end": end, "stores": []})
    res = SO.build(raw)
    groups = SO.group_bal(res, "sup")
    cands = [c for c in BA.candidates(groups, res["scope"]) if c["action"] in BA.HOLD]
    acts = defaultdict(dict)
    for c in cands:
        acts[c["store"]][c["sup"]] = dict(c)
    print(f"压货的门店 × 供应商：{len(cands)} 个（暂停进货 {sum(c['action'] == 'stop' for c in cands)}，"
          f"只补紧急 {sum(c['action'] == 'urgent' for c in cands)}）")
    for c in cands[:40]:
        print(f"  {SO.NAMES.get(c['store'])}\t{c['sup_name']}\t{SO.BAL_NAME[c['lv']]}\t{c['bal'] * 100:+.1f}\t€{c['chg']:,.0f}")

    calc = C.store_compute(settings, kind, day=day, log=lambda m: None, db=db)
    colli = calc["_ui"]["colli"]
    tot_rows = tot_eur = keep_rows = keep_eur = 0
    per = defaultdict(lambda: [0, 0.0, 0, 0.0])        # (门店, 供应商名) → 少订行, 少订 €, 紧急留着的行, €
    for sc in calc["schede"]:
        items = {it["row"]: it for it in sc["items"]}
        for sid, lines in colli.get(sc["path"], {}).items():
            a = acts.get(sid)
            if not a:
                continue
            dem = calc["demand"].get(sid, {})
            held = BA.held_rows(sc["items"], lines, dem, a, S.is_urgent)
            pairs = BA.pair_acts(sc["items"], dem, a)
            for row, n in lines.items():
                if n <= 0:
                    continue
                it = items.get(row)
                d = dem.get((it or {}).get("db_code") or (it or {}).get("code")) or {}
                if d.get("sup") not in pairs:
                    continue
                eur = n * (it.get("pack") or 0) * (it.get("price") or 0)
                k = (sid, sc["name"])
                if row in held:
                    per[k][0] += 1
                    per[k][1] += eur
                    tot_rows += 1
                    tot_eur += eur
                else:
                    per[k][2] += 1
                    per[k][3] += eur
                    keep_rows += 1
                    keep_eur += eur
    print(f"\n{kind} · {day or '全部'}：{len(calc['schede'])} 家 SCHEDA")
    print(f"默认不订：{tot_rows} 行 €{tot_eur:,.0f}；紧急缺货照常订：{keep_rows} 行 €{keep_eur:,.0f}")
    for (sid, name), (n, e, k, ke) in sorted(per.items(), key=lambda kv: -kv[1][1]):
        print(f"  {SO.NAMES.get(sid)}\t{name}\t不订 {n} 行 €{e:,.0f}\t留着 {k} 行 €{ke:,.0f}")
    no_sup = sum(1 for v in calc["demand"].values() if isinstance(v, dict)
                 for d in v.values() if isinstance(d, dict) and "daily" in d and "sup" not in d)
    print(f"\n没有数据库供应商的商品（认不出动作）：{no_sup}")


if __name__ == "__main__":
    main()
