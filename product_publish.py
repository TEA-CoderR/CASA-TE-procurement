"""
扫码枪「Scheda prodotto」（2026-12-08 用户：首页扫码要有一个商品信息页，展示商品信息 + 各个门店的库存）。不依赖界面。

每天一次（和扫码枪目录一起，main.py 早上那次）从数据库（只读）读全部有条码的商品：
  [条码, 编号, 名称, 大类名, 供应商, 卖价, 今天的单品特价, 特价到哪天, {门店号: 库存}]
分几段发到预约平台 /api/erp/products（一段最多 PART 行），最后一段发完平台才把这次没发的商品删掉。
只发有用的：某家店（或仓库）有库存的，或者最近一年有过价格的都发；全公司都是 0 而且没价格的不发（几万个死商品）。
数据库查询按编号分段（PAGE 行一段），大查询会被 VPN 丢包（见 reorder_service.big_query_blocked）。

2026-12-10 用户（扫码枪 Scheda prodotto 要看所有商品的销量）：每行第 10 项 = 每家店近 SALES_MONTHS 个月每月卖了几件
  {门店号: [件数 × 24]}（从旧到新，前 12 个 = 去年同月，最后一个 = 本月、还没过完；一件没卖的店不发；全没卖 = None），
  每段多带 salesMonth = 最后一个月 'YYYY-MM'。算法和 scanner_catalog.store_history 一样（vendite_list_N 按月合计）。
  老平台不认第 10 项（会回 VALIDATION）：那次自动去掉销量重发，价格和库存照发。settings["product_sales"] = False 就不发销量。
"""
import math
import uuid
from datetime import date, timedelta

PART = 4000
PART_SALES = 2000      # 带销量的一行大很多：平台 nginx 一次最多 2 MB（2026-12-11 实测 2000 行最大 0.9 MB）
MAX_PARTS = 190        # 平台一次发布最多收 200 段（留一点余量）：商品多了每段自动放大
PAGE = 2000
STORES = (0, 1, 2, 3, 4, 5)
SALES_STORES = (1, 2, 3, 4, 5)        # vendite_list_N（0 = 仓库，没有销售）
SALES_MONTHS = 24
SALES_SPAN = 5000        # 一条查询查多少个编号的区间（5000 个编号 ≈ 最多 1.2 万行结果）


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else round(f, 2)


def _ean(v):
    """和 utils.clean_ean 一样去掉前导零（utils 会带进 Excel，这里不用）"""
    if v is None:
        return ""
    if isinstance(v, float) and v == int(v):
        v = int(v)
    s = str(v).strip()
    if s.endswith(".0"):
        s = s[:-2]
    s = s.lstrip("0")
    return s if s.isdigit() and 1 <= len(s) <= 20 else ""


def _day(v):
    """数据库里的日期（文字 / 日期）→ 'YYYY-MM-DD' 或 None"""
    if v is None:
        return None
    s = str(v).strip()[:10].replace("/", "-")
    if len(s) == 10 and s[4] == "-":
        return s
    if len(s) == 10 and s[2] == "-":                 # dd-mm-yyyy
        return f"{s[6:10]}-{s[3:5]}-{s[0:2]}"
    return None


def row_of(r, cats, today=None):
    """数据库一行（prodotti + giacenza + fornitore）→ 平台的一行；没条码 / 没用的 → None"""
    ean = _ean(r.get("CodBarre"))
    if not ean:
        return None
    stock = {}
    for s in STORES:
        v = _num(r.get(f"G{s}"))
        if v is not None:
            stock[str(s)] = v
    price = _num(r.get("PrezzoVedi1"))
    if price is not None and price <= 0:
        price = None
    if price is not None and price > 100_000:
        price = None
    if not any(v for v in stock.values()) and price is None:
        return None
    today = (today or date.today()).isoformat()
    promo, end = _num(r.get("PrezzoVediOfferta")), _day(r.get("PrezzoVediOfferta_fine"))
    start = _day(r.get("PrezzoVediOfferta_inizio"))
    if not (promo and promo > 0 and end and end >= today and (not start or start <= today) and (price is None or promo < price)):
        promo, end = None, None
    try:
        cat = cats.get(int(r.get("Categoria"))) or ""
    except (TypeError, ValueError):
        cat = ""
    code = r.get("CodArticolo")
    try:
        code = str(int(code))
    except (TypeError, ValueError):
        code = str(code or "")
    return [ean, code[:40], str(r.get("Descrizione") or "").strip()[:200], str(cat).strip()[:80],
            str(r.get("Fornitore") or "").strip()[:120], price, promo, end, stock]


def ddt_of(r):
    """商家编号 IDFornitore / 商家编码 ArticoloForn → [编号, 编码]；都没有 None。
    2026-12-12 用户：扫码枪上新建的调货也要能导进 ITO 做 DDT，清单里要这两列（和桌面端「导出 DDT」一样）"""
    sup = r.get("IDFornitore")
    try:
        sup = str(int(sup)) if sup is not None and sup == sup else ""
    except (TypeError, ValueError):
        sup = str(sup or "").strip()
    code = r.get("ArticoloForn")
    code = "" if code is None or code != code else str(code).strip()
    return [sup[:20], code[:60]] if (sup or code) else None


def pack_of(r):
    """数据库每箱件数（qtasmallbox）→ 数字；没填 / 0 / 不像数 → None"""
    try:
        q = float(r.get("qtasmallbox") or 0)
    except (TypeError, ValueError):
        return None
    if math.isnan(q) or q <= 0 or q > 100000:
        return None
    return int(q) if q == int(q) else round(q, 2)


def read_rows(db, log=print, today=None):
    """数据库 → 全部要发的行（按编号分段读）"""
    import reorder_service as R
    try:
        import sellout as SO
        cats = dict(SO.category_tree(db).get("cats") or {})
    except Exception:                                     # noqa: BLE001  没有大类名就空着
        cats = {}
    gcols = ", ".join(f"g.G{s}" for s in STORES)
    out, last, pages = [], -1, 0
    while True:
        df = R.read_sql_retry(
            "SELECT p.CodArticolo, p.CodBarre, p.Descrizione, p.Categoria, p.PrezzoVedi1, p.PrezzoVediOfferta, "
            "p.PrezzoVediOfferta_inizio, p.PrezzoVediOfferta_fine, COALESCE(f.Nome, '') AS Fornitore, "
            "p.IDFornitore, p.ArticoloForn, p.qtasmallbox, " + gcols + " "
            "FROM prodotti p LEFT JOIN giacenza g ON g.CodArticolo = p.CodArticolo "
            "LEFT JOIN fornitore f ON f.IDFornitore = p.IDFornitore "
            "WHERE p.CodArticolo > %s ORDER BY p.CodArticolo LIMIT " + str(PAGE), db, (last,))
        recs = df.to_dict("records")
        pages += 1
        for r in recs:
            x = row_of(r, cats, today)
            if x:
                ddt, pack = ddt_of(r), pack_of(r)
                if pack:
                    x += [None, ddt, pack]         # 第 12 项：每箱件数（扫码枪商品卡片、新建调货显示箱规）
                elif ddt:
                    x += [None, ddt]               # 第 11 项：商家编号 / 商家编码（第 10 项销量 add_sales 再填）
                out.append(x)
        if len(recs) < PAGE:
            break
        last = int(recs[-1]["CodArticolo"])
    log(f"扫码枪商品信息：读了 {pages} 段，要发 {len(out)} 个商品")
    return out


def _qty(v):
    try:
        q = float(v or 0)
    except (TypeError, ValueError):
        return 0
    if math.isnan(q):
        return 0
    return int(q) if q == int(q) else round(q, 1)


def read_sales(db, codes, today=None, log=print):
    """
    每家店每个商品近 SALES_MONTHS 个月每月卖了几件 + 最近 30 天卖了几件
    → ({编号: {"门店号": {"m": [件数 × 24], "d30": 件数}}}, 'YYYY-MM' 最后一个月)。
    只读；一家店一家店、按 SALES_SPAN 个编号的区间查（查询要短：VPN 发不出 2 KB 以上的查询）。一件没卖的店不放进去。
    """
    import reorder_service as R
    keys = R.month_keys(SALES_MONTHS, today)
    pos = {k: i for i, k in enumerate(keys)}
    since = date(keys[0][0], keys[0][1], 1)
    d30 = (today or date.today()) - timedelta(days=30)
    ids = sorted({int(c) for c in codes if str(c).strip().lstrip("-").isdigit()})
    want = set(ids)
    # 按编号区间查（BETWEEN 两个数），不是 IN (1000 个编号)：一条 IN 有 7 KB，这台电脑的 VPN 发不出 2 KB 以上的查询
    # （2013 Lost connection，见 reorder_service.big_query_blocked）。区间里不要的编号查回来再丢掉
    spans = []
    for x in ids:
        lo = x - x % SALES_SPAN
        if not spans or spans[-1][0] != lo:
            spans.append((lo, lo + SALES_SPAN - 1))
    out = {}
    for sid in SALES_STORES:
        for lo, hi in spans:
            df = R.read_sql_retry(
                f"SELECT CodArticolo AS c, YEAR(Data) AS y, MONTH(Data) AS m, SUM(Qta) AS q, "
                f"SUM(CASE WHEN Data >= %s THEN Qta ELSE 0 END) AS d FROM vendite_list_{sid} "
                f"WHERE CodArticolo BETWEEN %s AND %s AND Data >= %s GROUP BY CodArticolo, YEAR(Data), MONTH(Data)",
                db, (d30, lo, hi, since))
            for r in df.to_dict("records"):
                try:
                    ci, k = int(r["c"]), (int(r["y"]), int(r["m"]))
                except (TypeError, ValueError):
                    continue
                if k not in pos or ci not in want:
                    continue
                one = out.setdefault(str(ci), {}).setdefault(str(sid), {"m": [0] * SALES_MONTHS, "d30": 0})
                one["m"][pos[k]] = _qty(r["q"])
                one["d30"] = _qty(one["d30"] + _qty(r.get("d")))
    for c in list(out):
        out[c] = {s: a for s, a in out[c].items() if any(a["m"]) or a["d30"]} or None
        if out[c] is None:
            del out[c]
    n = sum(len(v) for v in out.values())
    log(f"扫码枪商品信息：{len(out)} 个商品有销量（{n} 个「商品 × 门店」）")
    return out, f"{keys[-1][0]}-{keys[-1][1]:02d}"


def add_sales(rows, sales):
    """每行加第 10 项（{门店号: [24 个月]}，没卖过 = None）。改 rows 里的行"""
    for r in rows:
        while len(r) < 9:
            r.append(None)
        r[9:10] = [sales.get(r[1])]
    return rows


def _strip(rows, n):
    return [r[:n] for r in rows]


def push(settings, rows, data_date=None, session=None, sales_month=None, log=print):
    """
    分段发到平台。→ {"rows", "parts", "removed", "sales"}。一段失败就停（平台上还是上一次完整的那份）。
    sales_month = 行里带了销量（第 10 项）：老平台第一段回 VALIDATION 就去掉销量从头重发（"sales": False）。
    """
    import booking_api as BA
    if not rows:
        raise RuntimeError("一个商品都没读到，这次不发（发空的会把扫码枪的商品信息全清掉）")
    def send(rs, month):
        # 2026-12-11：带销量每段 1500 行 → 33.9 万个商品 227 段，超过平台的 200 段，销量被整个丢掉
        size = max(PART_SALES if month else PART, math.ceil(len(rs) / MAX_PARTS))
        parts = max(1, math.ceil(len(rs) / size))
        up = uuid.uuid4().hex[:16]
        removed = 0
        for k in range(parts):
            body = {"upload": up, "part": k, "parts": parts, "dataDate": data_date, "rows": rs[k * size:(k + 1) * size]}
            if month:
                body["salesMonth"] = month
            res = BA._call(settings, "POST", "/api/erp/products", body=body, session=session)
            removed = int(res.get("removed") or 0)
        return removed, parts

    with_sales = bool(sales_month) and any(len(r) > 9 for r in rows)
    with_pack = any(len(r) > 11 for r in rows)
    with_ddt = any(len(r) > 10 for r in rows)
    # 一级一级退：箱规 + 商家编号 + 销量 → 商家编号 + 销量 → 只有销量 → 都不带（老平台不认新的项会回 VALIDATION）
    tries = []
    if with_pack:
        tries.append((rows, sales_month if with_sales else None, with_sales, True, True))
    if with_ddt:
        tries.append((_strip(rows, 11), sales_month if with_sales else None, with_sales, True, False))
    if with_sales:
        tries.append((_strip(rows, 10), sales_month, True, False, False))
    tries.append((_strip(rows, 9), None, False, False, False))
    for k, (rs, month, sales, ddt, pack) in enumerate(tries):
        try:
            removed, parts = send(rs, month)
            return {"rows": len(rows), "parts": parts, "removed": removed, "sales": sales, "ddt": ddt, "pack": pack}
        except Exception as e:                       # noqa: BLE001
            if getattr(e, "code", "") != "VALIDATION" or k == len(tries) - 1:
                raise
            log("扫码枪商品信息：平台还不认" + ("箱规" if pack else "商家编号" if ddt else "销量") + "（没更新），这次不带")
