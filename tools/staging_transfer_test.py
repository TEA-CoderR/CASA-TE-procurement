# -*- coding: utf-8 -*-
"""
在测试平台（staging）上放一张调货单，给门店扫码枪试拣货 / 收货（2026-12-08 用户：「给我准备一份调货清单，我去三号店店里测试」）。

只读数据库：调出店多出来、调入店卖得动的商品挑几个（调出店留够 45 天，调入店补到够卖 30 天，一行最多 12 件）。
不写同步文件夹、不碰正式平台：只发到命令行给的 --url（测试平台），而且要加 --send 才发；不加只打印清单。

  python tools/staging_transfer_test.py                         # 看清单（S.FILIPPO → S.CONCORDIO，6 个商品）
  python tools/staging_transfer_test.py --url https://staging.xxx --token 测试平台的ERP_API_TOKEN --send
"""
import argparse
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

NAMES = {1: "FOIANO", 2: "MARLIA", 3: "S.FILIPPO", 4: "S.MARCO", 5: "S.CONCORDIO"}
DAYS = 60


def pick(db, frm, to, n, today=None):
    import reorder_service as R
    today = today or date.today()
    g = R.read_sql_retry(f"SELECT CodArticolo AS c, G{frm} AS a, G{to} AS b FROM giacenza WHERE G{frm} >= 6", db, ())
    stock = {int(r["c"]): (float(r["a"] or 0), float(r["b"] or 0)) for r in g.to_dict("records")}
    if not stock:
        return []
    since = (today - timedelta(days=DAYS)).isoformat()
    sales = {}
    codes = sorted(stock)
    for i in range(0, len(codes), 800):
        ch = codes[i:i + 800]
        ph = ", ".join(["%s"] * len(ch))
        df = R.read_sql_retry(f"SELECT CodArticolo AS c, Negozio AS s, SUM(Qta) AS q FROM vendite_list_{today.year} "
                              f"WHERE Data >= %s AND Qta > 0 AND Negozio IN (%s, %s) AND CodArticolo IN ({ph}) "
                              f"GROUP BY CodArticolo, Negozio", db, (since, frm, to) + tuple(ch))
        for r in df.to_dict("records"):
            sales.setdefault(int(r["c"]), {})[int(r["s"])] = float(r["q"] or 0)
    out = []
    for c, (a, b) in stock.items():
        da = sales.get(c, {}).get(frm, 0) / DAYS
        db_ = sales.get(c, {}).get(to, 0) / DAYS
        if db_ <= 0 or (b > 0 and b / db_ >= 14):
            continue                                   # 调入店卖不动 / 还够卖
        spare = a - da * 45
        need = db_ * 30 - max(b, 0)
        q = int(min(spare, need, 12))
        if q >= 2:
            out.append({"code": c, "qty": q, "spare": spare})
    out.sort(key=lambda x: -x["spare"])
    out = out[:n]
    if out:
        ph = ", ".join(["%s"] * len(out))
        cs = tuple(x["code"] for x in out)
        names = {int(r["c"]): str(r["d"] or "").strip() for r in R.read_sql_retry(
            f"SELECT CodArticolo AS c, MAX(Descrizione) AS d FROM prodotti WHERE CodArticolo IN ({ph}) GROUP BY CodArticolo", db, cs).to_dict("records")}
        cats = {int(r["c"]): str(r["k"] or "").strip() for r in R.read_sql_retry(
            f"SELECT CodArticolo AS c, MAX(Categoria) AS k FROM prodotti WHERE CodArticolo IN ({ph}) GROUP BY CodArticolo", db, cs).to_dict("records")}
        eans = {}
        for r in R.read_sql_retry(f"SELECT CodArticolo AS c, CodBarre AS b FROM codbarre WHERE CodArticolo IN ({ph})", db, cs).to_dict("records"):
            eans.setdefault(int(r["c"]), str(r["b"] or "").strip())
        for x in out:
            x.update(name=names.get(x["code"], ""), dept=cats.get(x["code"], ""), ean=eans.get(x["code"], ""))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frm", type=int, default=3)
    ap.add_argument("--to", type=int, default=5)
    ap.add_argument("-n", type=int, default=6)
    ap.add_argument("--url", default="")
    ap.add_argument("--token", default="")
    ap.add_argument("--send", action="store_true")
    a = ap.parse_args()
    import settings as S
    import reorder_service as R
    db = R.make_db(S.load_settings().get("db") or None)
    lines = pick(db, a.frm, a.to, a.n)
    print(f"调货单（测试）：{NAMES[a.frm]} → {NAMES[a.to]}，{len(lines)} 个商品，{sum(x['qty'] for x in lines)} 件")
    for x in lines:
        print(f"  {x['code']:>8}  {x['ean']:<14}  {x['name'][:40]:<40}  {x['qty']:>3} pz   ({x['dept']})")
    if not lines:
        return
    if not a.send:
        print("\n只打印了清单。发到测试平台：加 --url 测试平台网址 --token 测试平台的 ERP_API_TOKEN --send")
        return
    if not a.url or "staging" not in a.url:
        sys.exit("为了安全只发到测试平台：--url 要是测试平台的网址（里面有 staging）")
    import requests
    body = {"seen": 0, "allowEmpty": False, "transfers": [{
        "extId": f"TEST-{date.today():%y%m%d}-{a.frm}{a.to}", "from": a.frm, "to": a.to,
        "due": (date.today() + timedelta(days=2)).isoformat(), "note": "Prova dello scanner", "ddt": None, "ddtOn": None,
        "state": "open", "lines": [{"ean": x["ean"][:20], "code": str(x["code"]), "name": x["name"][:200],
                                    "dept": x["dept"][:80], "qty": int(x["qty"])} for x in lines]}]}
    r = requests.put(a.url.rstrip("/") + "/api/erp/transfers", json=body, headers={"Authorization": f"Bearer {a.token}"}, timeout=30)
    print(r.status_code, r.text[:500])


if __name__ == "__main__":
    main()
