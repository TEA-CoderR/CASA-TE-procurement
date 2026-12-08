"""
扫码枪「Scheda prodotto」（2026-12-08 用户：首页扫码要有一个商品信息页，展示商品信息 + 各个门店的库存）。不依赖界面。

每天一次（和扫码枪目录一起，main.py 早上那次）从数据库（只读）读全部有条码的商品：
  [条码, 编号, 名称, 大类名, 供应商, 卖价, 今天的单品特价, 特价到哪天, {门店号: 库存}]
分几段发到预约平台 /api/erp/products（一段最多 PART 行），最后一段发完平台才把这次没发的商品删掉。
只发有用的：某家店（或仓库）有库存的，或者最近一年有过价格的都发；全公司都是 0 而且没价格的不发（几万个死商品）。
数据库查询按编号分段（PAGE 行一段），大查询会被 VPN 丢包（见 reorder_service.big_query_blocked）。
"""
import math
import uuid
from datetime import date

PART = 4000
PAGE = 2000
STORES = (0, 1, 2, 3, 4, 5)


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
            "p.PrezzoVediOfferta_inizio, p.PrezzoVediOfferta_fine, COALESCE(f.Nome, '') AS Fornitore, " + gcols + " "
            "FROM prodotti p LEFT JOIN giacenza g ON g.CodArticolo = p.CodArticolo "
            "LEFT JOIN fornitore f ON f.IDFornitore = p.IDFornitore "
            "WHERE p.CodArticolo > %s ORDER BY p.CodArticolo LIMIT " + str(PAGE), db, (last,))
        recs = df.to_dict("records")
        pages += 1
        for r in recs:
            x = row_of(r, cats, today)
            if x:
                out.append(x)
        if len(recs) < PAGE:
            break
        last = int(recs[-1]["CodArticolo"])
    log(f"扫码枪商品信息：读了 {pages} 段，要发 {len(out)} 个商品")
    return out


def push(settings, rows, data_date=None, session=None):
    """分段发到平台。→ {"rows", "parts", "removed"}。一段失败就停（平台上还是上一次完整的那份）"""
    import booking_api as BA
    if not rows:
        raise RuntimeError("一个商品都没读到，这次不发（发空的会把扫码枪的商品信息全清掉）")
    up = uuid.uuid4().hex[:16]
    parts = max(1, math.ceil(len(rows) / PART))
    removed = 0
    for k in range(parts):
        res = BA._call(settings, "POST", "/api/erp/products",
                       body={"upload": up, "part": k, "parts": parts, "dataDate": data_date,
                             "rows": rows[k * PART:(k + 1) * PART]}, session=session)
        removed = int(res.get("removed") or 0)
    return {"rows": len(rows), "parts": parts, "removed": removed}
