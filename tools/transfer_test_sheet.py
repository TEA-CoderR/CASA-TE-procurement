# -*- coding: utf-8 -*-
"""
放一张测试调货单，给门店扫码枪（测试版）试拣货 / 收货（2026-12-08 用户：「给我准备一份调货清单，我去三号店店里测试」；
用户选了「平台只合服务器部分」：正式平台有调货接口，门店的正式扫码枪没有调货页面，只有测试版看得到）。

只读数据库：调出店多出来、调入店卖得动的商品挑几个（调出店留够 45 天，调入店补到够卖 30 天，一行最多 12 件）。
不写同步文件夹（采购程序的「门店调货」里没有这张）；要加 --send 才发，不加只打印清单。
发到哪：默认是采购程序设置里的预约平台（系统设置 → 预约平台，和程序平时一样的地址和密钥）；--url / --token 可以换成别的（例如测试平台）。
注意：平台上的调货单是「整份」发的，发这一张会把平台上别的没走完的调货单关掉（现在正式平台上没有别的）。

  python tools/transfer_test_sheet.py              # 看清单（S.FILIPPO → S.CONCORDIO，6 个商品）
  python tools/transfer_test_sheet.py --send       # 发到预约平台
  python tools/transfer_test_sheet.py --cancel     # 测完：把这张测试单取消（发一份空的）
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


def _put(st, a, body):
    import requests
    import booking_api as BA
    url = (a.url or BA.base_url(st)).rstrip("/")
    tok = a.token or BA.token()
    if not tok:
        sys.exit("没有预约平台的密钥：采购程序 → 系统设置 → 预约平台 先填好（或者 --token）")
    print("发到", url)
    return requests.put(url + "/api/erp/transfers", json=body, headers={"Authorization": f"Bearer {tok}"}, timeout=30)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frm", type=int, default=3)
    ap.add_argument("--to", type=int, default=5)
    ap.add_argument("-n", type=int, default=6)
    ap.add_argument("--url", default="")
    ap.add_argument("--token", default="")
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--cancel", action="store_true")
    a = ap.parse_args()
    import settings as S
    import reorder_service as R
    st = S.load_settings()
    if a.cancel:
        r = _put(st, a, {"seen": 0, "allowEmpty": True, "transfers": []})
        print(r.status_code, r.text[:500])
        return
    db = R.make_db(st.get("db") or None)
    lines = pick(db, a.frm, a.to, a.n)
    print(f"调货单（测试）：{NAMES[a.frm]} → {NAMES[a.to]}，{len(lines)} 个商品，{sum(x['qty'] for x in lines)} 件")
    for x in lines:
        print(f"  {x['code']:>8}  {x['ean']:<14}  {x['name'][:40]:<40}  {x['qty']:>3} pz   ({x['dept']})")
    if not lines:
        return
    if not a.send:
        print("\n只打印了清单。没问题就加 --send 发到预约平台。")
        return
    body = {"seen": 0, "allowEmpty": False, "transfers": [{
        "extId": f"TEST-{date.today():%y%m%d}-{a.frm}{a.to}", "from": a.frm, "to": a.to,
        "due": (date.today() + timedelta(days=2)).isoformat(), "note": "Prova dello scanner", "ddt": None, "ddtOn": None,
        "state": "open", "lines": [{"ean": x["ean"][:20], "code": str(x["code"]), "name": x["name"][:200],
                                    "dept": x["dept"][:80], "qty": int(x["qty"])} for x in lines]}]}
    r = _put(st, a, body)
    print(r.status_code, r.text[:500])


if __name__ == "__main__":
    main()
