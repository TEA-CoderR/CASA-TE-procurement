# -*- coding: utf-8 -*-
"""
SELL OUT 分析（进销存，2026-11-16 用户：照 ERP「进销存报表」做，筛选时间、供应商、大 / 中 / 小类、门店…，导出照 SELLOUT_HALLOWEEN.xlsx）

不依赖界面。数据库只读。

一行 = 一个商品在选的日期、门店范围里：
  现有库存  giacenza G0..G5（选的门店合计；「全部」含仓库）
  采购      caricolistalist：CA = 供应商进货（有进价 Prezzo_A），CI = 调入（+），UI = 调出（−）；UI-N 等别的类型不算
            选几家门店时，它们之间的调货一进一出抵掉；只看一家店时，从仓库 / 别的店调进来的也算这家店的进货
            调货没有进价 → 按这个商品这段时间 CA 的平均进价算，没有就用销售记录的进价，再没有用商品表的 PrezzoForn
  销售      vendite_list_<门店>：销量 Qta，销售额 = TotRighe − TotCodIva（不含税），成本 = TotAcquisto
  销售率    件数 = 销售量 ÷ 采购量；金额 = 销售额 ÷ 采购额
  销采率    差额 = 销售额 − 采购额；差额率 = 差额 ÷ 销售额（这段时间没有采购量的商品空着；合计 = 全部销售额 − 全部采购额）
  毛利      毛利额 = 销售额 − 销售记录的成本；毛利率 = 毛利额 ÷ 销售额
  剩余库存  剩余量 = 采购量 − 销售量；剩余额 = 剩余量 × 平均进价（采购量 ≤ 0 的商品空着，不算进合计）
  采购额    每行入库都按那一行的进价 Prezzo_A（调货 CI / UI 也有自己的进价）；那一行没有进价才按 CA 平均进价补
  2026-11-19 和 ERP「进销存报表」逐行对过（DUE ESSE 01/08–16/11、SAIS 01/01–16/11 · FOIANO）

分类：ERP 的 categorie 只有两级（Categoria 大类 / Sottocategoria 小类）。小类的名字多半写成「中类 - 小类」
（例：FESTE SPECIALI - ACC.CARNEVALE E HALLOWEEN、CAFFETTIERE E ACCESSORI - BOLLITORI）→ 按第一个「 - 」拆成中类和小类；
没有「 - 」的整个名字当中类，小类空着。
"""
import re
from datetime import date, datetime, timedelta

STORES = ((1, "FOIANO"), (2, "MARLIA"), (3, "S.FILIPPO"), (4, "S.MARCO"), (5, "S.CONCORDIO"))
WAREHOUSE = 0
ALL_SCOPE = (0, 1, 2, 3, 4, 5)
NAMES = dict(STORES)
NAMES[WAREHOUSE] = "BMS"
PURCHASE_TYPES = ("CA", "CI", "UI", "MG")     # MG：ERP 进销存报表也算进货（2026-11-19 对过 FOIANO：差的 8 件就是 MG）
# 合计时直接相加的字段（剩余按每个商品算好再加，采购量 ≤ 0 的不算，和 ERP 合计行一样）
SUMS = ("stock", "pq", "pv", "sq", "sv", "cost", "rem_q", "rem_v")
GROUPS = ("item", "sup", "cat", "mid", "small", "store")
CHUNK = 1500
_DASH = re.compile(r"\s+-\s+")


def _f(v):
    try:
        x = float(v)
        return 0.0 if x != x else x
    except (TypeError, ValueError):
        return 0.0


def _d(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _i(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 日期
PRESETS = (("month", "本月"), ("last_month", "上月"), ("d30", "最近 30 天"), ("d90", "最近 90 天"),
           ("year", "今年"), ("custom", "自定义"))


def preset_range(key, today=None):
    """快捷日期 → (开始, 结束)，含当天"""
    t = today or date.today()
    if key == "month":
        return t.replace(day=1), t
    if key == "last_month":
        end = t.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if key == "d30":
        return t - timedelta(days=29), t
    if key == "d90":
        return t - timedelta(days=89), t
    if key == "year":
        return date(t.year, 1, 1), t
    return None


# ---------------------------------------------------------------- 分类
def split_sub(name):
    """小类名称 → (中类, 小类)"""
    s = re.sub(r"\s+", " ", str(name or "")).strip()
    if not s:
        return "", ""
    parts = _DASH.split(str(name).strip(), maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return re.sub(r"\s+", " ", parts[0]).strip(), re.sub(r"\s+", " ", parts[1]).strip()
    return s, ""


def build_tree(rows):
    """
    categorie 表的行 [(Categorie, SottoCategorie 或 None, Descrizione)] →
      {"cats": {大类号: 名称}, "subs": {(大类号, 小类号): {"cat", "sub", "mid", "small", "name"}}}
    """
    cats, subs = {}, {}
    for c, s, n in rows:
        c = _i(c)
        if c is None:
            continue
        name = re.sub(r"\s+", " ", str(n or "")).strip()
        s = _i(s)
        if s is None:
            cats[c] = name
        else:
            mid, small = split_sub(name)
            subs[(c, s)] = {"cat": c, "sub": s, "mid": mid, "small": small, "name": name}
    return {"cats": cats, "subs": subs}


_TREE = {}


def category_tree(db):
    """categorie 表（一小时读一次）"""
    import time
    import pandas as pd
    key = str(getattr(getattr(db, "engine", None), "url", ""))
    hit = _TREE.get(key)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    df = pd.read_sql("SELECT Categorie, SottoCategorie, Descrizione FROM categorie", db.engine)
    tree = build_tree(zip(df["Categorie"], df["SottoCategorie"], df["Descrizione"]))
    _TREE[key] = (time.time(), tree)
    return tree


def mids_of(tree, cats=()):
    """中类列表 [(大类号, 中类名)]（选了大类只列那几个大类的）"""
    seen = []
    for (c, _s), x in sorted(tree["subs"].items(), key=lambda kv: (kv[0][0], kv[1]["mid"])):
        if cats and c not in cats:
            continue
        k = (c, x["mid"])
        if x["mid"] and k not in seen:
            seen.append(k)
    return seen


def subs_of(tree, cats=(), mids=()):
    """小类列表 [(大类号, 小类号)]：有小类名的（选了大类 / 中类只列里面的）"""
    out = []
    for (c, s), x in sorted(tree["subs"].items(), key=lambda kv: (kv[0][0], kv[1]["mid"], kv[1]["small"])):
        if cats and c not in cats:
            continue
        if mids and (c, x["mid"]) not in mids:
            continue
        if x["small"]:
            out.append((c, s))
    return out


def sub_pairs(tree, f):
    """筛选里的分类 → 允许的 (大类号, 小类号)；None = 不按小类筛"""
    subs = [tuple(x) for x in (f.get("subs") or [])]
    if subs:
        return set(subs)
    mids = {tuple(x) for x in (f.get("mids") or [])}
    if mids:
        return {k for k, x in tree["subs"].items() if (k[0], x["mid"]) in mids}
    return None


def prod_where(f, tree, alias="p"):
    """筛选 → (SQL 条件, 参数)；没有任何商品条件 → ("", ())"""
    conds, params = [], []
    sups = [int(x) for x in (f.get("sups") or [])]
    if sups:
        conds.append(f"{alias}.IDFornitore IN ({', '.join(['%s'] * len(sups))})")
        params += sups
    cats = [int(x) for x in (f.get("cats") or [])]
    if cats:
        conds.append(f"{alias}.Categoria IN ({', '.join(['%s'] * len(cats))})")
        params += cats
    pairs = sub_pairs(tree, f)
    if pairs is not None:
        if not pairs:
            conds.append("1 = 0")
        else:
            ors = []
            for c, s in sorted(pairs):
                ors.append(f"({alias}.Categoria = %s AND {alias}.Sottocategoria = %s)")
                params += [c, s]
            conds.append("(" + " OR ".join(ors) + ")")
    codes = [int(x) for x in (f.get("codes") or [])]
    if codes:
        conds.append(f"{alias}.CodArticolo IN ({', '.join(['%s'] * len(codes))})")
        params += codes
    return " AND ".join(conds), tuple(params)


def scope_of(f):
    """选的门店 → 要算的地点（空 = 全部，含仓库）"""
    st = [int(x) for x in (f.get("stores") or [])]
    return tuple(sorted(set(st))) if st else ALL_SCOPE


# ---------------------------------------------------------------- 读数据库
_COST = "CASE WHEN v.TotAcquisto IS NOT NULL AND v.TotAcquisto <> 0 THEN v.TotAcquisto ELSE v.PrezzoAcquisto * v.Qta END"


def _sales_store(db, sid, d1, d2, where, params):
    import pandas as pd
    t = f"vendite_list_{int(sid)}"
    join = " JOIN prodotti p ON p.CodArticolo = v.CodArticolo" if where else ""
    w = f"v.Data >= %s AND v.Data < %s" + (f" AND {where}" if where else "")
    prm = (d1, d2 + timedelta(days=1)) + params
    items = pd.read_sql(f"SELECT v.CodArticolo AS c, SUM(v.Qta) AS q, SUM(v.TotRighe - v.TotCodIva) AS rev, "
                        f"SUM({_COST}) AS cost FROM {t} v{join} WHERE {w} GROUP BY v.CodArticolo",
                        db.engine, params=prm)
    days = pd.read_sql(f"SELECT DATE(v.Data) AS d, SUM(v.Qta) AS q, SUM(v.TotRighe - v.TotCodIva) AS rev "
                       f"FROM {t} v{join} WHERE {w} GROUP BY DATE(v.Data)", db.engine, params=prm)
    return {"items": {int(r["c"]): (_f(r["q"]), _f(r["rev"]), _f(r["cost"])) for r in items.to_dict("records")
                      if _i(r["c"]) is not None},
            "days": {str(r["d"])[:10]: (_f(r["q"]), _f(r["rev"])) for r in days.to_dict("records")}}


def _purchases(db, d1, d2, where, params):
    """入库每天每个商品每个地点每种类型一行（所有地点都读：CA 平均进价按全部算，调货在 Python 里按范围挑）"""
    import pandas as pd
    join = " JOIN prodotti p ON p.CodArticolo = l.CodArticolo" if where else ""
    w = "l.Cdata >= %s AND l.Cdata <= %s" + (f" AND {where}" if where else "")
    df = pd.read_sql("SELECT l.Cdata AS d, l.CodArticolo AS c, l.Negozio AS s, l.Tipo AS t, SUM(l.Quantita) AS q, "
                     "SUM(CASE WHEN l.Prezzo_A > 0 THEN l.Quantita * l.Prezzo_A ELSE 0 END) AS v, "
                     "SUM(CASE WHEN l.Prezzo_A > 0 THEN l.Quantita ELSE 0 END) AS qp "
                     f"FROM caricolistalist l{join} WHERE {w} GROUP BY l.Cdata, l.CodArticolo, l.Negozio, l.Tipo",
                     db.engine, params=(d1, d2) + params)
    out = []
    for r in df.to_dict("records"):
        c, s = _i(r["c"]), _i(r["s"])
        if c is None or s is None:
            continue
        out.append((str(r["d"])[:10], c, s, str(r["t"] or "").strip().upper(), _f(r["q"]), _f(r["v"]), _f(r["qp"])))
    return out


def _chunks(codes):
    codes = sorted(codes)
    for i in range(0, len(codes), CHUNK):
        yield codes[i:i + CHUNK]


def _stock(db, codes, where, params, scope):
    """{商品: {地点: 库存}}：要的商品 + （有商品筛选时）筛选里所有有库存的商品"""
    import pandas as pd
    cols = ", ".join(f"g.G{s}" for s in ALL_SCOPE)
    out = {}

    def take(df):
        for r in df.to_dict("records"):
            c = _i(r["CodArticolo"])
            if c is None:
                continue
            out[c] = {s: _f(r.get(f"G{s}")) for s in ALL_SCOPE}
    for ch in _chunks(codes):
        take(pd.read_sql(f"SELECT g.CodArticolo, {cols} FROM giacenza g WHERE g.CodArticolo IN "
                         f"({', '.join(['%s'] * len(ch))})", db.engine, params=tuple(ch)))
    if where:
        nz = " OR ".join(f"g.G{s} <> 0" for s in scope)
        take(pd.read_sql(f"SELECT g.CodArticolo, {cols} FROM giacenza g JOIN prodotti p ON p.CodArticolo = g.CodArticolo "
                         f"WHERE {where} AND ({nz})", db.engine, params=params))
    return out


def _products(db, codes):
    import pandas as pd
    out = {}
    for ch in _chunks(codes):
        df = pd.read_sql("SELECT CodArticolo, CodBarre, Descrizione, IDFornitore, Categoria, Sottocategoria, PrezzoForn "
                         f"FROM prodotti WHERE CodArticolo IN ({', '.join(['%s'] * len(ch))})", db.engine, params=tuple(ch))
        for r in df.to_dict("records"):
            c = _i(r["CodArticolo"])
            if c is not None:
                out[c] = r
    return out


def query(db, f, log=None, on_store=None):
    """读数据库 → 原始数据（给 build 用）"""
    import reorder_service as R
    log = log or (lambda *_: None)
    d1, d2 = _d(f["start"]), _d(f["end"])
    if not d1 or not d2 or d2 < d1:
        raise ValueError("开始 / 结束日期不对")
    tree = category_tree(db)
    where, params = prod_where(f, tree)
    scope = scope_of(f)
    shops = [s for s in scope if s != WAREHOUSE]
    sales = R.per_store(shops, lambda sid: _sales_store(db, sid, d1, d2, where, params), on_store) if shops else {}
    purch = _purchases(db, d1, d2, where, params)
    codes = {c for s in sales.values() for c in s["items"]} | {r[1] for r in purch if r[2] in scope}
    stock = _stock(db, codes, where, params, scope)
    codes |= {c for c, g in stock.items() if any(g.get(s) for s in scope)}
    prods = _products(db, codes)
    try:
        sups = R.supplier_names(db)
    except Exception:
        sups = {}
    return {"start": d1, "end": d2, "scope": scope, "tree": tree, "sales": sales, "purch": purch, "stock": stock,
            "prods": prods, "sups": sups, "filters": dict(f)}


# ---------------------------------------------------------------- 计算（纯函数）
def _blank():
    return {"stock": 0.0, "pq": 0.0, "pv": 0.0, "sq": 0.0, "sv": 0.0, "cost": 0.0}


def metrics(r, agg=False):
    """
    一行 → 平均进价 / 售价、销售率、差额、毛利、剩余（照 ERP 进销存报表）。
    agg=False（一个商品 / 一家店的一个商品）：采购量 ≤ 0 的 剩余空着（None），没有采购量的差额空着，不算进合计。
    agg=True（合计、按供应商 / 分类 / 门店合计）：剩余用加好的 rem_q / rem_v，差额 = 销售额 − 采购额。
    """
    pq, pv, sq, sv, cost = r["pq"], r["pv"], r["sq"], r["sv"], r["cost"]
    r["p_avg"] = pv / pq if pq else None
    r["s_avg"] = sv / sq if sq else None
    r["rate_q"] = sq / pq if pq > 0 else None
    r["rate_v"] = sv / pv if pv > 0 else None
    if not agg:
        bought = pq > 0
        if not bought:
            r["p_avg"] = None                         # 采购量 ≤ 0（只有调出 / 退货）：ERP 平均进价空着
        r["rem_q"] = pq - sq if bought else None
        r["rem_v"] = (pq - sq) * r["p_avg"] if bought else None
        r["diff"] = sv - pv if pq else None           # 有采购（负的也算）才写差额，ERP 一样
        r["diff_rate"] = r["diff"] / sv if r["diff"] is not None and sv else None
    else:
        r["diff"] = sv - pv                           # 合计 = 全部销售额 − 全部采购额（ERP 合计行一样）
        r["diff_rate"] = r["diff"] / sv if sv else None
    r["profit"] = sv - cost                           # 毛利 = 销售额 − 销售记录的成本 TotAcquisto（退货行是负的、抵掉）
    r["margin"] = r["profit"] / sv if sv else None
    return r


def bucket(r):
    """卖得怎么样：out 卖完 / good 卖得好（70–100%）/ mid 一般（30–70%）/ slow 滞销（< 30%）/ none 没卖出 /
       nobuy 没进货只有销售 / stock 只有库存（这段时间没进没卖）"""
    pq, sq = r["pq"], r["sq"]
    if pq <= 0:
        return "nobuy" if sq > 0 else "stock"
    if sq <= 0:
        return "none"
    rq = sq / pq
    return "out" if rq >= 1 else "good" if rq >= 0.7 else "mid" if rq >= 0.3 else "slow"


BUCKETS = (("out", "卖完", "ok"), ("good", "卖得好", "cyan"), ("mid", "一般", "accent"), ("slow", "滞销", "warn"),
           ("none", "没卖出", "err"), ("nobuy", "没进货", "violet"), ("stock", "只有库存", "muted"))


def build(raw):
    """原始数据 → {"rows": [商品行], "days": [(日期, 销量, 销售额, 进货量, 进货额)], "other_types": {类型: 件数}, …}"""
    scope = set(raw["scope"])
    tree, prods, sups = raw["tree"], raw["prods"], raw["sups"]
    rows = {}

    def row(c):
        if c not in rows:
            p = prods.get(c) or {}
            cat, sub = _i(p.get("Categoria")), _i(p.get("Sottocategoria"))
            sx = tree["subs"].get((cat, sub)) or {}
            sid = _i(p.get("IDFornitore"))
            rows[c] = dict(_blank(), code=c, ean=str(p.get("CodBarre") or "").strip(),
                           name=str(p.get("Descrizione") or "").strip(), sup=sid, sup_name=sups.get(sid, "") if sid else "",
                           cat=cat, sub=sub, cat_name=tree["cats"].get(cat, ""), mid=sx.get("mid", ""),
                           small=sx.get("small", ""), forn=_f(p.get("PrezzoForn")), per={})
        return rows[c]

    def per(r, s):
        return r["per"].setdefault(s, _blank())
    # 销售
    for s, res in raw["sales"].items():
        for c, (q, rev, cost) in res["items"].items():
            r = row(c)
            x = per(r, s)
            x["sq"] += q
            x["sv"] += rev
            x["cost"] += cost
    # 进货：先算每个商品的 CA 平均进价（全部地点）
    ca = {}
    for _d_, c, _s, t, q, v, qp in raw["purch"]:
        if t == "CA" and qp > 0:
            a = ca.setdefault(c, [0.0, 0.0])
            a[0] += v
            a[1] += qp
    other, pdays, days_by = {}, {}, {}           # days_by：{地点: {日期: [销量, 销售额, 进货量, 进货额]}}（切门店时用）

    def unit(c):
        if c in ca and ca[c][1]:
            return ca[c][0] / ca[c][1]
        r = rows.get(c)
        if r:
            sq = sum(x["sq"] for x in r["per"].values())
            if sq > 0:
                return sum(x["cost"] for x in r["per"].values()) / sq
            if r["forn"] > 0:
                return r["forn"]
        p = prods.get(c) or {}
        return _f(p.get("PrezzoForn"))
    for d, c, s, t, q, v, qp in raw["purch"]:
        if s not in scope:
            continue
        if t not in PURCHASE_TYPES:
            other[t] = other.get(t, 0.0) + q
            continue
        r = row(c)
        val = v + (q - qp) * unit(c)                  # 有进价的行按自己的进价（调货行也有），没有的按 CA 平均进价补
        x = per(r, s)
        x["pq"] += q
        x["pv"] += val
        a = pdays.setdefault(d, [0.0, 0.0])
        a[0] += q
        a[1] += val
        b = days_by.setdefault(s, {}).setdefault(d, [0.0, 0.0, 0.0, 0.0])
        b[2] += q
        b[3] += val
    # 库存
    for c, g in raw["stock"].items():
        if any(g.get(s) for s in scope) or c in rows:
            r = row(c)
            for s in scope:
                if g.get(s):
                    per(r, s)["stock"] += g[s]
    out = []
    for c, r in rows.items():
        for k in ("stock", "pq", "pv", "sq", "sv", "cost"):
            r[k] = sum(x[k] for x in r["per"].values())
        for x in r["per"].values():
            metrics(x)
        metrics(r)
        r["bucket"] = bucket(r)
        out.append(r)
    out.sort(key=lambda r: -r["sv"])
    sdays = {}
    for sid, res in raw["sales"].items():
        for d, (q, rev) in res["days"].items():
            a = sdays.setdefault(d, [0.0, 0.0])
            a[0] += q
            a[1] += rev
            b = days_by.setdefault(sid, {}).setdefault(d, [0.0, 0.0, 0.0, 0.0])
            b[0] += q
            b[1] += rev
    days = []
    d = raw["start"]
    while d <= raw["end"]:
        k = d.isoformat()
        sq, sv = sdays.get(k, (0.0, 0.0))
        pq, pv = pdays.get(k, (0.0, 0.0))
        days.append((d, sq, sv, pq, pv))
        d += timedelta(days=1)
    return {"rows": out, "days": days, "days_by": days_by, "other_types": other, "start": raw["start"],
            "end": raw["end"], "scope": raw["scope"], "filters": raw.get("filters") or {}}


ITEM_KEYS = ("code", "ean", "name", "sup", "sup_name", "cat", "sub", "cat_name", "mid", "small", "forn")


def view(res, stores):
    """
    查一次「全部」以后，切到几家门店看（2026-11-16 用户：点门店直接切换，不再重新读数据库）：
    每个商品只加这几家的数字（res 里每行的 per[门店]），重新算平均价 / 销售率 / 剩余，每天的走势也只加这几家。
    这几家里没进没卖没库存的商品不列。stores 空 = 全部（原样返回）。
    和直接按这几家查数据库结果一样（调货一进一出照样在这几家之间抵掉）。
    """
    want = tuple(s for s in res["scope"] if s in set(stores or ()))
    if not want or want == tuple(res["scope"]):
        return res
    rows = []
    for r in res["rows"]:
        per = {s: r["per"][s] for s in want if s in r["per"]}
        if not per or not any(x.get(k) for x in per.values() for k in ("stock", "pq", "sq")):
            continue
        d = {k: r.get(k) for k in ITEM_KEYS}
        for k in ("stock", "pq", "pv", "sq", "sv", "cost"):
            d[k] = sum(x[k] for x in per.values())
        d["per"] = per
        metrics(d)
        d["bucket"] = bucket(d)
        rows.append(d)
    rows.sort(key=lambda r: -r["sv"])
    by = res.get("days_by") or {}
    days = []
    for day, *_rest in res["days"]:
        k = day.isoformat()
        a = [0.0, 0.0, 0.0, 0.0]
        for s in want:
            b = (by.get(s) or {}).get(k)
            if b:
                for i in range(4):
                    a[i] += b[i]
        days.append((day, a[0], a[1], a[2], a[3]))
    return dict(res, rows=rows, days=days, scope=want)


def _zero():
    return {k: 0.0 for k in SUMS}


def total(rows):
    t = _zero()
    for r in rows:
        for k in SUMS:
            t[k] += r.get(k) or 0.0
    t["n"] = len(rows)
    return metrics(t, agg=True)


GROUP_LABEL = {"item": "商品", "sup": "供应商", "cat": "大类", "mid": "中类", "small": "小类", "store": "门店"}


def group(rows, by):
    """按供应商 / 大类 / 中类 / 小类 / 门店 合计 → 行（name = 这一组的名字，n = 几个商品）"""
    if by == "item":
        return rows
    g = {}
    if by == "store":
        for r in rows:
            for s, x in r["per"].items():
                a = g.setdefault(s, dict(_zero(), key=s, name=NAMES.get(s, str(s)), n=0, codes=set()))
                for k in SUMS:
                    a[k] += x.get(k) or 0.0
                a["codes"].add(r["code"])
        out = []
        for s, a in sorted(g.items()):
            a["n"] = len(a.pop("codes"))
            out.append(metrics(a, agg=True))
        out.sort(key=lambda r: -r["sv"])
        return out
    for r in rows:
        if by == "sup":
            key, name = r["sup"], r["sup_name"] or (str(r["sup"]) if r["sup"] else "—")
        elif by == "cat":
            key, name = r["cat"], r["cat_name"] or "—"
        elif by == "mid":
            key, name = (r["cat"], r["mid"]), r["mid"] or "—"
        else:
            key, name = (r["cat"], r["sub"]), r["small"] or r["mid"] or "—"
        a = g.setdefault(key, dict(_zero(), key=key, name=name, n=0, cat_name=r["cat_name"],
                                   mid=r["mid"] if by in ("mid", "small") else "",
                                   small=r["small"] if by == "small" else "", per_st={}))
        for k in SUMS:
            a[k] += r.get(k) or 0.0
        a["n"] += 1
        for s, x in (r.get("per") or {}).items():          # 各店的采销平衡（几家店一起看时；仓库不卖东西，不算）
            if s == WAREHOUSE:
                continue
            b = a["per_st"].setdefault(s, [0.0, 0.0, 0.0])
            b[0] += x.get("pv") or 0.0
            b[1] += x.get("cost") or 0.0
            b[2] += x.get("sv") or 0.0
    out = [metrics(a, agg=True) for a in g.values()]
    out.sort(key=lambda r: -r["sv"])
    return out


def group_bal(res, by):
    """group + 每行的采销平衡（res = build / view 的结果，要它的门店范围和开始日期）"""
    scope, start = tuple(res.get("scope") or ()), res.get("start")
    rows = group(res["rows"], by)
    for r in rows:
        balance(r, by, scope, start, res.get("end"))
        if r.get("per_bal") is not None and len(r["per_bal"]) < 2:
            r["per_bal"] = None
    return rows


def bucket_counts(rows):
    """[(键, 名称, 颜色, 商品数, 剩余额)]"""
    c = {k: [0, 0.0] for k, _n, _t in BUCKETS}
    for r in rows:
        a = c[r["bucket"]]
        a[0] += 1
        a[1] += r["rem_v"] or 0.0
    return [(k, n, t, c[k][0], c[k][1]) for k, n, t in BUCKETS]


# ---------------------------------------------------------------- 采销平衡（2026-12-04 用户：L−N 评判标准）
# 采销平衡 = 差额率 − 毛利率 = (销售额 − 采购额) ÷ 销售额 − (销售额 − 成本) ÷ 销售额 = (成本 − 采购额) ÷ 销售额
#   = 这段时间库存（按进价）减少了多少，占销售额百分之几。正 = 在消化库存，负 = 在压货。
# 库存增减 = 成本 − 采购额（€，= 销售−采购 − 毛利额；负 = 买的比卖掉的多，钱压在库存里）
# 毛利用程序的（退货抵掉成本），不用 ERP 进销存报表的（退货成本当正数加，L−N 会偏高 0–4 个点）—— 用户 2026-12-04 定
BAL_TOL = 0.03            # ±3 个点以内 = 平衡
BAL_STRONG = 0.08         # 超过 ±8 个点 = 严重
BAL_L_LOW, BAL_L_HIGH = 0.35, 0.40    # 差额率（L）健康区间：辅助提醒
BAL_MIN_SV = 500.0        # 销售额不到 € 500 不评判
SEASON_WORDS = ("NATAL", "CHRISTMAS", "XMAS", "HALLOWEEN", "CARNEVAL", "PASQUA", "BEFANA", "PRESEP")
# 圣诞旺季（2026-12-05 用户：「圣诞旺季你觉得合理就行，毕竟是季节货」）：看的时间段结束在 10/15–12/31 之间，
# 节前备货本来就会多进，压货那一边放宽：−5 以下才算「在压货」、−12 以下才算「压货严重」（平衡 / 库存减少那边不变）。
# 名字里就是圣诞的货（SEASON_WORDS）照样是「季节货」，不评判
PEAK = ((10, 15), (12, 31))
PEAK_TOL, PEAK_STRONG = 0.05, 0.12
OPENED = {5: date(2026, 10, 15)}      # 新开的店：开业日（开业不到 90 天的时间段 = 开业铺货，不评判）
OPEN_DAYS = 90
BAL_LEVELS = (("over2", "压货严重", "err", "暂停进货一个月，缺货先调货"),
              ("over1", "在压货", "warn", "只补紧急商品，观察一个月"),
              ("ok", "平衡", "ok", "照常订货"),
              ("under1", "库存在减少", "accent", "照常订，留意断货"),
              ("under2", "库存减少快", "violet", "加订，先看卖完的商品"),
              ("season", "季节货", "muted", "季节货：季末再评"),
              ("opening", "开业铺货", "muted", "开业铺货：满 90 天再评"),
              ("few", "数据不足", "muted", "销售额太少或进价不对，不评判"),
              ("multi", "几家店合看", "muted", "几家店合在一起不评判：点一家门店，或看「各店」一列"))
BAL_NAME = {k: n for k, n, _t, _a in BAL_LEVELS}
BAL_NAME["na"] = "不评判"
BAL_TONE = {k: t for k, _n, t, _a in BAL_LEVELS}
BAL_ACTION = {k: a for k, _n, _t, a in BAL_LEVELS}
BAL_ACTION["na"] = "季节货、开业铺货、数据不足、几家店合看：不评判"
BAL_ORDER = {k: i for i, (k, *_r) in enumerate(BAL_LEVELS)}
BAL_FILL = {"over2": ("FEE2E2", "B91C1C"), "over1": ("FEF3C7", "A16207"), "ok": ("DCFCE7", "15803D"),
            "under1": ("DBEAFE", "1D4ED8"), "under2": ("EDE9FE", "6D28D9")}


def bal_value(pv, cost, sv):
    """(采销平衡, 库存增减 €)；销售额 ≤ 0 时采销平衡是 None"""
    chg = (cost or 0.0) - (pv or 0.0)
    return (chg / sv if sv and sv > 0 else None), chg


def is_peak(end):
    """看的时间段结束在圣诞旺季里（PEAK）"""
    if not end:
        return False
    md = (end.month, end.day)
    return PEAK[0] <= md <= PEAK[1]


def bal_level(v, sv, pv=None, pq=None, season=False, opening=False, peak=False):
    """采销平衡 → 等级键（见 BAL_LEVELS）；peak = 圣诞旺季，压货那边放宽"""
    if opening:
        return "opening"
    if v is None or (sv or 0) < BAL_MIN_SV or (pq and pv is not None and pq > 0 and pv < 0):
        return "few"
    if season:
        return "season"
    if v < -(PEAK_STRONG if peak else BAL_STRONG):
        return "over2"
    if v < -(PEAK_TOL if peak else BAL_TOL) - 1e-9:
        return "over1"
    if v <= BAL_TOL + 1e-9:
        return "ok"
    return "under1" if v <= BAL_STRONG else "under2"


def is_season(*names):
    t = " ".join(str(x or "") for x in names).upper()
    return any(w in t for w in SEASON_WORDS)


def is_opening(scope, start):
    """看的门店里有开业不到 90 天的（这段时间开头离开业日不到 90 天）"""
    for s in scope or ():
        d = OPENED.get(s)
        if d and start and (start - d).days < OPEN_DAYS:
            return True
    return False


def l_hint(diff_rate):
    """差额率（L）不在 35–40% → 一句辅助提醒；在就空"""
    if diff_rate is None:
        return ""
    if diff_rate < BAL_L_LOW:
        return "差额率低于 35%：看毛利和周转"
    if diff_rate > BAL_L_HIGH:
        return "差额率高于 40%：看会不会断货"
    return ""


def balance(r, by="item", scope=(), start=None, end=None):
    """一行（商品 / 组）加上 bal（采销平衡）、bal_chg（库存增减 €）、bal_lv（等级）、bal_hint；
       组（不是商品、不是门店）且看几家店时，per_bal = {门店: (采销平衡, 等级)}"""
    v, chg = bal_value(r.get("pv"), r.get("cost"), r.get("sv"))
    r["bal"], r["bal_chg"] = v, chg
    if by == "item":
        r["bal_lv"] = None                    # 一个商品的比例没意义，只看库存增减
        r["bal_hint"] = ""
        return r
    if by == "store":
        season = False
        opening = is_opening((r.get("key"),), start)
    else:
        season = is_season(r.get("name"), r.get("cat_name"), r.get("mid"), r.get("small")) if by != "sup" else \
            is_season(r.get("name")) or bool(r.get("season"))
        opening = is_opening(scope, start) and len(tuple(scope)) == 1
    shops = [s for s in (scope or ()) if s != WAREHOUSE]
    peak = is_peak(end)
    r["bal_lv"] = bal_level(v, r.get("sv"), r.get("pv"), r.get("pq"), season, opening, peak)
    if by != "store" and len(shops) > 1 and r["bal_lv"] not in ("few", "season"):
        r["bal_lv"] = "multi"             # 用户 12-04 定：几家店合在一起只当汇总看，等级按每家店自己的（各店）
    r["bal_hint"] = l_hint(r.get("diff_rate")) if r["bal_lv"] not in ("few", "opening") else ""
    ps = r.get("per_st")
    if ps:
        out = {}
        for s, (pv, cost, sv) in ps.items():
            bv, _c = bal_value(pv, cost, sv)
            out[s] = (bv, bal_level(bv, sv, season=season, opening=is_opening((s,), start), peak=peak), cost - pv)
        r["per_bal"] = out
    return r


BAL_NA = ("season", "opening", "few", "multi")      # 不评判的几种：右上合成一行「不评判」（2026-12-05：9 行放不下）


def bal_match(lv, pick):
    """等级 lv 算不算选中的 pick（pick = "na" 时不评判的几种都算）"""
    return lv in BAL_NA if pick == "na" else lv == pick


def bal_counts(rows):
    """[(等级, 名称, 颜色, 几行, 库存增减 €)]：五个等级 + 不评判的合成一行（"na"）"""
    c = {k: [0, 0.0] for k, *_r in BAL_LEVELS}
    for r in rows:
        lv = r.get("bal_lv")
        pb = r.get("per_bal")
        if lv == "multi" and pb:                  # 几家店合看：按「这一组 × 每家店」数
            for _v, l2, chg in pb.values():
                c[l2][0] += 1
                c[l2][1] += chg
        elif lv in c:
            c[lv][0] += 1
            c[lv][1] += r.get("bal_chg") or 0.0
    out = [(k, n, t, c[k][0], c[k][1]) for k, n, t, _a in BAL_LEVELS if k not in BAL_NA]
    out.append(("na", "不评判", "muted", sum(c[k][0] for k in BAL_NA), sum(c[k][1] for k in BAL_NA)))
    return out


def scope_label(scope, lang="it"):
    scope = tuple(scope)
    if scope == ALL_SCOPE:
        return xl_text(lang)["all"]
    return " + ".join(NAMES.get(s, str(s)) for s in scope)


# ---------------------------------------------------------------- 导出（照 SELLOUT_HALLOWEEN.xlsx）
# 导出的文字分三种语言（2026-12-12 用户：导出时选 中文 / English / Italiano，导出干净的单语言文件）。
# 门店名、商品名、供应商名、分类名是数据，不翻。
LANGS = (("zh", "中文"), ("en", "English"), ("it", "Italiano"))
XL_TEXT = {
    "zh": {
        "head": ("序号", "图片", "编号", "条码", "商品名称", "现有库存", "采购量", "平均进价", "采购额", "销售量", "平均售价",
                 "销售额", "按数量", "按金额", "差额率", "销售-采购", "毛利率", "毛利额", "剩余量", "剩余额", "供应商", "大类",
                 "中类", "小类", "卖得怎样"),
        "bands": {"buy": "采购", "sale": "销售", "rate": "销售率", "diff": "销采率", "profit": "毛利", "rem": "剩余库存",
                  "class": "分类", "bal": "采销平衡"},
        "hints": {13: "销售量 / 采购量", 14: "销售额 / 采购额", 15: "(销售 − 采购) / 销售", 16: "销售 − 采购",
                  17: "毛利额 / 销售额", 18: "单品毛利 × 销售件数", 19: "采购量 − 销售量", 20: "剩余量 × 平均进价",
                  25: "(销售成本 − 采购) / 销售", 26: "销售成本 − 采购"},
        "bal_head": ("差额 L−N", "库存增减", "采购分析"),
        "bal": {"over2": "差额 < −8 个百分点 | 进得太多，库存高：暂停补货一个月",
                "over1": "差额 −3 ~ −8 个百分点 | 进得偏多，库存在涨：少进一点",
                "ok": "平衡 ±3 个百分点 | 照常补货",
                "under1": "差额 +3 ~ +8 个百分点 | 消化得不错：留意断货",
                "under2": "差额 > +8 个百分点 | 进得少，库存在减：加订",
                "season": "季节货：季末再评", "opening": "新店开业：满 90 天再评", "few": "数据不足",
                "multi": "几家店合在一起：请一家一家看"},
        "buckets": {"out": "卖完", "good": "卖得好", "mid": "一般", "slow": "滞销", "none": "没卖出", "nobuy": "没进货",
                    "stock": "只有库存"},
        "group": {"item": "商品", "sup": "供应商", "cat": "大类", "mid": "中类", "small": "小类", "store": "门店"},
        "store_head": ("门店", "现有库存", "采购量", "采购额", "销售量", "销售额", "销售率（数量）", "销售率（金额）", "毛利额",
                       "毛利率", "剩余量", "剩余额", "商品数"),
        "n_items": "商品数", "total": "合计", "all": "全部门店", "stores_sheet": "门店对比", "compare": "门店对比",
        "kpi": ("采购", "销售", "销售率", "毛利", "剩余"), "pz": "件", "pz_rate": "按数量", "eur_rate": "按金额",
        "generated": "生成于 {0}", "rows": "{0} 行",
        "filters": {"sup": "供应商", "cat": "大类", "mid": "中类", "small": "小类", "list": "商品名单"},
    },
    "en": {
        "head": ("No.", "Photo", "Code", "EAN", "Description", "Stock on hand", "Qty purchased", "Avg cost",
                 "Purchase value", "Qty sold", "Avg price", "Sales value", "By qty", "By value", "Gap %",
                 "Sales − purchases", "Margin %", "Gross profit", "Qty left", "Value left", "Supplier", "Category",
                 "Mid category", "Subcategory", "Sales status"),
        "bands": {"buy": "Purchases", "sale": "Sales", "rate": "Sell-through", "diff": "Sales vs purchases",
                  "profit": "Margin", "rem": "Remaining stock", "class": "Classification", "bal": "Purchase / sales balance"},
        "hints": {13: "qty sold / qty purchased", 14: "sales / purchases (€)", 15: "(sales − purchases) / sales",
                  16: "sales − purchases", 17: "gross profit / sales", 18: "unit margin × qty sold",
                  19: "qty purchased − qty sold", 20: "qty left × avg cost",
                  25: "(cost of sales − purchases) / sales", 26: "cost of sales − purchases"},
        "bal_head": ("Gap L−N", "Stock change", "Purchasing analysis"),
        "bal": {"over2": "Gap < −8 pp | overbuying; high stock: pause reorders for one month",
                "over1": "Gap −3/−8 pp | buying too much; stock rising: reduce purchases",
                "ok": "Balanced ±3 pp | keep reordering as usual",
                "under1": "Gap +3/+8 pp | good sell-down: watch for stock-outs",
                "under2": "Gap > +8 pp | low buying; stock falling: increase reorders",
                "season": "Seasonal goods: assess at end of season", "opening": "New store: assess after 90 days",
                "few": "Insufficient data", "multi": "Several stores together: assess store by store"},
        "buckets": {"out": "Sold out", "good": "Selling well", "mid": "Average", "slow": "Slow-moving",
                    "none": "No sales", "nobuy": "Not purchased", "stock": "Stock only"},
        "group": {"item": "Item", "sup": "Supplier", "cat": "Category", "mid": "Mid category", "small": "Subcategory",
                  "store": "Store"},
        "store_head": ("Store", "Stock on hand", "Qty purchased", "Purchase value", "Qty sold", "Sales value",
                       "Sell-through (qty)", "Sell-through (value)", "Gross profit", "Margin %", "Qty left",
                       "Value left", "Items"),
        "n_items": "Items", "total": "TOTAL", "all": "ALL STORES", "stores_sheet": "STORES", "compare": "store comparison",
        "kpi": ("Purchases", "Sales", "Sell-through", "Margin", "Remaining"), "pz": "pcs", "pz_rate": "pcs",
        "eur_rate": "€", "generated": "generated {0}", "rows": "{0} rows",
        "filters": {"sup": "Supplier", "cat": "Category", "mid": "Mid category", "small": "Subcategory", "list": "List"},
    },
    "it": {
        "head": ("N.", "Foto", "Codice", "EAN", "Descrizione", "Giacenza attuale", "Q.tà acquistata", "Costo medio",
                 "Valore acquisti", "Q.tà venduta", "Prezzo medio", "Valore vendite", "Qt", "Valore", "Scarto %",
                 "Vendite − acquisti", "Margine %", "Margine €", "Q.tà residua", "Valore residuo", "Fornitore",
                 "Categoria", "Cat. media", "Sottocategoria", "Andamento"),
        "bands": {"buy": "Acquisti", "sale": "Vendite", "rate": "Sell-through", "diff": "Vendite vs acquisti",
                  "profit": "Margine", "rem": "Rimanenza", "class": "Classificazione",
                  "bal": "Equilibrio acquisti / vendite"},
        "hints": {13: "venduto / acquistato (pz)", 14: "vendite / acquisti (€)", 15: "(vendite − acquisti) / vendite",
                  16: "vendite − acquisti", 17: "margine / vendite", 18: "margine unitario × pz venduti",
                  19: "acquistato − venduto", 20: "q.tà residua × costo medio",
                  25: "(costo del venduto − acquisti) / vendite", 26: "costo del venduto − acquisti"},
        "bal_head": ("Scostamento L−N", "Variazione scorte", "Analisi acquisti"),
        "bal": {"over2": "Scarto <−8 p.p. | acquisti eccessivi; scorte elevate: sospendere i riordini per un mese",
                "over1": "Scarto −3/−8 p.p. | acquisti alti; scorte in aumento: ridurre gli acquisti",
                "ok": "Equilibrio ±3 p.p. | mantenere il riordino",
                "under1": "Scarto +3/+8 p.p. | smaltimento moderato: attenzione alle rotture",
                "under2": "Scarto >+8 p.p. | acquisti bassi; scorte in calo: aumentare i riordini",
                "season": "Merce stagionale: valutare a fine stagione",
                "opening": "Apertura negozio: valutare dopo 90 giorni",
                "few": "Dati insufficienti",
                "multi": "Più negozi insieme: valutare negozio per negozio"},
        "buckets": {"out": "Esaurito", "good": "Vende bene", "mid": "Nella media", "slow": "Lento", "none": "Invenduto",
                    "nobuy": "Non acquistato", "stock": "Solo giacenza"},
        "group": {"item": "Articolo", "sup": "Fornitore", "cat": "Categoria", "mid": "Cat. media",
                  "small": "Sottocategoria", "store": "Negozio"},
        "store_head": ("Negozio", "Giacenza attuale", "Q.tà acquistata", "Valore acquisti", "Q.tà venduta",
                       "Valore vendite", "Sell-through Qt", "Sell-through Valore", "Margine €", "Margine %",
                       "Q.tà residua", "Valore residuo", "N. articoli"),
        "n_items": "N. articoli", "total": "TOTALE", "all": "TUTTI PDV", "stores_sheet": "NEGOZI",
        "compare": "confronto negozi",
        "kpi": ("Acquisti", "Vendite", "Sell-through", "Margine", "Rimanenza"), "pz": "pz", "pz_rate": "pz",
        "eur_rate": "€", "generated": "generato il {0}", "rows": "{0} righe",
        "filters": {"sup": "Fornitore", "cat": "Categoria", "mid": "Cat. media", "small": "Sottocategoria",
                    "list": "Elenco"},
    },
}
BAL_IT = XL_TEXT["it"]["bal"]


def xl_text(lang):
    """导出用的文字（不认识的语言用意大利文）"""
    return XL_TEXT.get(lang) or XL_TEXT["it"]


BANDS = ((7, 9, "buy"), (10, 12, "sale"), (13, 14, "rate"), (15, 16, "diff"), (17, 18, "profit"), (19, 20, "rem"),
         (21, 25, "class"))
WIDTHS = (6, 9, 14, 16, 44, 10, 10, 10, 12, 10, 10, 12, 9, 9, 10, 12, 10, 12, 10, 12, 28, 26, 22, 32, 11)
# 颜色（导出用，和界面一样一组一种颜色）
NAVY, INK, MUTED, LINE, ZEBRA = "1F3A5F", "1F2937", "6B7280", "D9DEE7", "F7F9FC"
BAND_FILL = {"buy": ("EDE9FE", "5B21B6"), "sale": ("DBEAFE", "1D4ED8"), "rate": ("CFFAFE", "0E7490"),
             "diff": ("FEF3C7", "A16207"), "profit": ("DCFCE7", "15803D"), "rem": ("FFE4E6", "BE123C"),
             "class": ("F3F4F6", "374151"), "bal": ("FCE7F3", "9D174D")}
BUCKET_FILL = {"out": ("DCFCE7", "15803D"), "good": ("CFFAFE", "0E7490"), "mid": ("DBEAFE", "1D4ED8"),
               "slow": ("FEF3C7", "A16207"), "none": ("FEE2E2", "B91C1C"), "nobuy": ("EDE9FE", "6D28D9"),
               "stock": ("F3F4F6", "6B7280")}
F_QTY = '#,##0;[Red]-#,##0;"–"'
F_EUR = '€ #,##0.00;[Red]-€ #,##0.00;"–"'
F_PCT = '0.0%;[Red]-0.0%;"–"'
FMTS = {6: F_QTY, 7: F_QTY, 8: F_EUR, 9: F_EUR, 10: F_QTY, 11: F_EUR, 12: F_EUR, 13: F_PCT, 14: F_PCT, 15: F_PCT,
        16: F_EUR, 17: F_PCT, 18: F_EUR, 19: F_QTY, 20: F_EUR}
TOP = 6                          # 表头第 6 行（1 标题 · 2 说明 · 3 指标 · 4 空 · 5 分组 · 6 列名 · 7 公式说明）
FIRST = 8


def store_rows(rows, sid):
    """商品行 → 这一家店的数字（每行的 per[门店]）；这家店没进没卖没库存的不要"""
    out = []
    for r in rows:
        x = (r.get("per") or {}).get(sid)
        if not x or not any(x.get(k) for k in ("stock", "pq", "sq")):
            continue
        d = {k: r.get(k) for k in ("code", "ean", "name", "sup", "sup_name", "cat", "sub", "cat_name", "mid", "small")}
        for k in ("stock", "pq", "pv", "sq", "sv", "cost"):
            d[k] = x.get(k) or 0.0
        metrics(d)
        d["bucket"] = bucket(d)
        d["per"] = {sid: x}
        out.append(d)
    out.sort(key=lambda r: -r["sv"])
    return out


LANG_SHEET = "_lingua"           # 三语切换版：隐藏的翻译表（A1 = 现在用第几种语言，第 2 行语言名，往下一行一句话三种写法）


class _Tx:
    """
    导出里的文字。fn(文字表) → 这一格的字。
    单语言：直接写字。三语切换版（switch=True）：三种写法放进隐藏的翻译表，这一格写公式按语言下拉框取词
    （=INDEX(翻译表这一行, 第几种语言)），Excel 和 WPS 都能用，不用宏。
    """
    def __init__(self, lang="it", switch=False):
        self.lang = lang if lang in XL_TEXT else "it"
        self.switch = switch
        self.rows = {}                 # (中, 英, 意) → 翻译表第几行
        self.corners = []              # (工作表, 列)：右上角语言格

    def t(self, fn):
        if not self.switch:
            return fn(XL_TEXT[self.lang])
        vals = tuple(fn(XL_TEXT[c]) for c, _n in LANGS)
        if len(set(vals)) == 1:
            return vals[0]
        k = self.rows.setdefault(vals, len(self.rows) + 3)
        return f"=INDEX('{LANG_SHEET}'!$B${k}:$D${k},'{LANG_SHEET}'!$A$1)"

    def finish(self, wb):
        """三语切换版：第一页右上角放语言下拉框，别的页右上角跟着它（点了跳到第一页）；翻译表藏起来"""
        if not self.switch or not self.corners:
            return
        from openpyxl.styles import Alignment, Border, PatternFill, Side
        from openpyxl.utils import get_column_letter as L
        from openpyxl.worksheet.datavalidation import DataValidation
        from openpyxl.worksheet.hyperlink import Hyperlink
        names = [n for _c, n in LANGS]
        first = wb.worksheets[0]
        col = next(c for w, c in self.corners if w is first)
        ref = f"'{first.title}'!${L(col)}$1"
        ls = wb.create_sheet(LANG_SHEET)
        ls.sheet_state = "hidden"
        default = [c for c, _n in LANGS].index(self.lang) + 1
        ls["A1"] = f"=IFERROR(MATCH({ref},$B$2:$D$2,0),{default})"
        for j, n in enumerate(names):
            ls.cell(2, 2 + j, n)
        for vals, k in self.rows.items():
            for j, v in enumerate(vals):
                ls.cell(k, 2 + j, v)
        line = Side(style="thin", color="FFFFFF")
        for ws, c in self.corners:
            cell = ws.cell(1, c)
            cell.fill = PatternFill("solid", fgColor="FFFFFF")
            cell.font = _font(bold=True, color=NAVY, size=11)
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.border = Border(left=line, right=line, top=line, bottom=line)
            ic = ws.cell(1, c - 1, "🌐")
            ic.font = _font(size=13, color="FFFFFF")
            ic.alignment = Alignment(horizontal="right", vertical="center")
            if ws is first:
                cell.value = names[default - 1]
                dv = DataValidation(type="list", formula1='"' + ",".join(names) + '"', allow_blank=False)
                dv.promptTitle = "Lingua · Language · 语言"
                dv.prompt = "中文 / English / Italiano"
                dv.showInputMessage = True
                dv.showErrorMessage = True
                ws.add_data_validation(dv)
                dv.add(cell.coordinate)
            else:
                cell.value = f"={ref}"
                cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'{first.title}'!{L(col)}1")


def _lab(lx, scope):
    scope = tuple(scope)
    return lx["all"] if scope == ALL_SCOPE else " + ".join(NAMES.get(s, str(s)) for s in scope)


def _font(**k):
    from openpyxl.styles import Font
    import xlsx_report as X
    return Font(name=X.XL_FONT, size=k.pop("size", 10), **k)


def _kpi_line(t, lx=None):
    lx = lx or xl_text("it")
    buy, sale, rate, marg, rem = lx["kpi"]
    pz = lx["pz"]

    def e(v):
        return "–" if v is None else f"€ {v:,.0f}"

    def pc(v):
        return "–" if v is None else f"{v * 100:.1f}%"
    return (f"{buy} {e(t['pv'])} ({t['pq']:,.0f} {pz})   ·   {sale} {e(t['sv'])} ({t['sq']:,.0f} {pz})   ·   "
            f"{rate} {pc(t['rate_q'])} {lx['pz_rate']} / {pc(t['rate_v'])} {lx['eur_rate']}   ·   "
            f"{marg} {e(t['profit'])} ({pc(t['margin'])})   ·   {rem} {e(t['rem_v'])} ({t['rem_q']:,.0f} {pz})")


def _head(ws, title, sub, t, ncol, tx=None):
    """第 1–3 行：深蓝标题条 · 灰色说明 · 一行指标（title / sub：文字表 → 字）；三语切换版右上角留两格放语言"""
    tx = tx or _Tx()
    from openpyxl.styles import Alignment, PatternFill
    from openpyxl.utils import get_column_letter as L
    ws.row_dimensions[1].height = 30
    ws.row_dimensions[2].height = 18
    ws.row_dimensions[3].height = 24
    ws.row_dimensions[4].height = 6
    for c in range(1, ncol + 1):
        ws.cell(1, c).fill = PatternFill("solid", fgColor=NAVY)
        ws.cell(3, c).fill = PatternFill("solid", fgColor="EEF2F7")
    ws.cell(1, 1, tx.t(title)).font = _font(size=15, bold=True, color="FFFFFF")
    ws.cell(1, 1).alignment = Alignment(vertical="center", indent=1)
    ws.cell(2, 1, tx.t(sub)).font = _font(size=9, color=MUTED)
    ws.cell(2, 1).alignment = Alignment(vertical="center", indent=1)
    ws.cell(3, 1, tx.t(lambda lx: _kpi_line(t, lx))).font = _font(size=10, bold=True, color=NAVY)
    ws.cell(3, 1).alignment = Alignment(vertical="center", indent=1)
    for r in (1, 2, 3):
        ws.merge_cells(f"A{r}:{L(ncol - 2 if r == 1 and tx.switch else ncol)}{r}")
    if tx.switch:
        tx.corners.append((ws, ncol))


BAL_WIDTHS = (12, 13, 58)


def _heads(lx, by, ncol):
    """一张进销存表的列名"""
    if by == "item":
        return list(lx["head"][:ncol])
    h = list(lx["head"][:24]) + list(lx["bal_head"])
    h[1], h[2], h[3], h[4] = "", "", lx["n_items"], lx["group"].get(by, "")
    return h


def _item_sheet(wb, name, title, sub, rows, by, url, scope=(), start=None, end=None, tx=None):
    """一张进销存表（照 SELLOUT 模板的列）；按组看时最后多三列 采销平衡（2026-12-04）"""
    from openpyxl.styles import Alignment, Border, PatternFill, Side
    from openpyxl.utils import get_column_letter as L
    from openpyxl.formatting.rule import DataBarRule
    tx = tx or _Tx()
    ws = wb.create_sheet(_sheet_name(wb, name))
    item = by == "item"
    ncol = len(WIDTHS) if item else 24 + len(BAL_WIDTHS)
    if not item:
        for r in rows:
            if "bal_lv" not in r:
                balance(r, by, scope, start, end)
    thin = Side(style="thin", color=LINE)
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    t = total(rows)
    _head(ws, title, sub, t, ncol, tx)
    for c in range(1, ncol + 1):
        ws.column_dimensions[L(c)].width = WIDTHS[c - 1] if c <= 24 or item else BAL_WIDTHS[c - 25]
    if not item:
        ws.column_dimensions["B"].width = 3
        ws.column_dimensions["C"].width = 3
        ws.column_dimensions["D"].width = 11
    ws.row_dimensions[TOP - 1].height = 20
    ws.row_dimensions[TOP].height = 30
    ws.row_dimensions[TOP + 1].height = 24
    # 分组表头 + 列名
    bands = BANDS if item else BANDS[:-1] + ((21, 24, "class"), (25, 27, "bal"))
    for a, b, key in bands:
        b = min(b, ncol)
        bg, fg = BAND_FILL[key]
        ws.merge_cells(start_row=TOP - 1, start_column=a, end_row=TOP - 1, end_column=b)
        ws.cell(TOP - 1, a, tx.t(lambda lx, k=key: lx["bands"][k]))
        for c in range(a, b + 1):
            ws.cell(TOP - 1, c).fill = PatternFill("solid", fgColor=fg)
            ws.cell(TOP - 1, c).border = box
        ws.cell(TOP - 1, a).font = _font(bold=True, color="FFFFFF")
        ws.cell(TOP - 1, a).alignment = center
    for c in range(1, ncol + 1):
        h = tx.t(lambda lx, c=c: _heads(lx, by, ncol)[c - 1])
        band = next((k for a, b, k in bands if a <= c <= b), None)
        bg, fg = BAND_FILL[band] if band else ("E5E7EB", INK)
        cell = ws.cell(TOP, c, h)
        cell.fill = PatternFill("solid", fgColor=bg)
        cell.font = _font(bold=True, color=fg if band else INK)
        cell.alignment = center
        cell.border = box
    for c in XL_TEXT["it"]["hints"]:
        if c > 20 and item:
            continue
        cell = ws.cell(TOP + 1, c, tx.t(lambda lx, c=c: lx["hints"][c]))
        cell.font = _font(size=7, color="9CA3AF")
        cell.alignment = center
    # 数据
    for i, r in enumerate(rows):
        y = FIRST + i
        zebra = PatternFill("solid", fgColor=ZEBRA) if i % 2 else None
        if item:
            img = _img_formula(r["ean"], url) if r["ean"] else ""
            ean = int(r["ean"]) if r["ean"].isdigit() and len(r["ean"]) < 16 else r["ean"]
            ids = [i + 1, img, r["code"], ean, r["name"]]
            tail = [r.get("sup_name") or "", r.get("cat_name") or "", r.get("mid") or "", r.get("small") or "",
                    tx.t(lambda lx, b=r.get("bucket"): lx["buckets"].get(b, ""))]
        else:
            ids = [i + 1, "", "", r["n"], r["name"]]
            tail = ["", r.get("cat_name") or "", r.get("mid") or "", r.get("small") or "",
                    r.get("bal"), r.get("bal_chg"), tx.t(lambda lx, b=r.get("bal_lv"): lx["bal"].get(b, ""))]
        vals = ids + [r["stock"], r["pq"], r["p_avg"], r["pv"], r["sq"], r["s_avg"], r["sv"], r["rate_q"], r["rate_v"],
                      r["diff_rate"], r["diff"], r["margin"], r["profit"], r["rem_q"], r["rem_v"]] + tail
        for c, v in enumerate(vals, 1):
            if isinstance(v, float):
                v = round(v, 4)
            cell = ws.cell(y, c, v)
            cell.border = box
            cell.font = _font(color=INK)
            if zebra is not None:
                cell.fill = zebra
            if c in FMTS or (not item and c in (25, 26)):
                cell.number_format = FMTS.get(c) or (F_PCT if c == 25 else F_EUR)
                cell.alignment = Alignment(horizontal="right", vertical="center")
            elif c == 4:
                cell.number_format = "0"
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif c <= 3:
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.alignment = Alignment(vertical="center", wrap_text=c == 5)
        if not item:
            ws.cell(y, 5).font = _font(color=INK, bold=True)
            bf = BAL_FILL.get(r.get("bal_lv"))
            if bf:
                for c in (25, 27):
                    ws.cell(y, c).fill = PatternFill("solid", fgColor=bf[0])
                    ws.cell(y, c).font = _font(bold=True, color=bf[1], size=9 if c == 27 else 10)
        if item:
            bg, fg = BUCKET_FILL.get(r.get("bucket"), ("FFFFFF", INK))
            cb = ws.cell(y, 25)
            cb.fill = PatternFill("solid", fgColor=bg)
            cb.font = _font(bold=True, color=fg, size=9)
            cb.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[y].height = 34 if item else 20
    # 合计
    y = FIRST + len(rows)
    last = max(y - 1, FIRST)
    S = lambda c: f"=SUM({L(c)}{FIRST}:{L(c)}{last})"           # noqa: E731
    tot = {5: tx.t(lambda lx: lx["total"]), 6: S(6), 7: S(7), 8: f"=IFERROR(I{y}/G{y},0)", 9: S(9), 10: S(10),
           11: f"=IFERROR(L{y}/J{y},0)", 12: S(12), 13: f"=IFERROR(J{y}/G{y},0)", 14: f"=IFERROR(L{y}/I{y},0)",
           15: f"=IFERROR((L{y}-I{y})/L{y},0)", 16: f"=L{y}-I{y}", 17: f"=IFERROR(R{y}/L{y},0)", 18: S(18),
           19: S(19), 20: S(20)}
    if not item:
        tot[4] = S(4)
        tot[26] = f"=L{y}-R{y}-I{y}"
        tot[25] = f"=IFERROR(Z{y}/L{y},0)"
    for c in range(1, ncol + 1):
        cell = ws.cell(y, c, tot.get(c))
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.font = _font(bold=True, color="FFFFFF")
        cell.border = box
        if c in FMTS or (not item and c in (25, 26)):
            cell.number_format = (FMTS.get(c) or (F_PCT if c == 25 else F_EUR)).replace("[Red]", "")
            cell.alignment = Alignment(horizontal="right", vertical="center")
    ws.row_dimensions[y].height = 24
    # 销售率两列：绿色数据条（一眼看出卖得快慢）
    if rows:
        for col, color in (("M", "34D399"), ("N", "60A5FA")):
            ws.conditional_formatting.add(f"{col}{FIRST}:{col}{last}",
                                          DataBarRule(start_type="num", start_value=0, end_type="num", end_value=1.5,
                                                      color=color, showValue=True))
    ws.freeze_panes = f"F{FIRST}"
    ws.auto_filter.ref = f"C{TOP}:{L(ncol)}{last}"
    ws.sheet_view.zoomScale = 90
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f"{TOP - 1}:{TOP}"
    return ws


# 门店对比的列：(宽, 格式)；列名在 XL_TEXT[语言]["store_head"]
STORE_COLS = ((18, None), (12, F_QTY), (12, F_QTY), (14, F_EUR), (11, F_QTY), (14, F_EUR), (14, F_PCT), (15, F_PCT),
              (14, F_EUR), (10, F_PCT), (11, F_QTY), (14, F_EUR), (11, F_QTY))


def _store_sheet(wb, title, sub, items, scope, tx=None):
    """门店对比：一家店一行 + 合计（门店名可以点，跳到这家店那一页）"""
    from openpyxl.styles import Alignment, Border, PatternFill, Side
    from openpyxl.utils import get_column_letter as L
    from openpyxl.formatting.rule import DataBarRule
    tx = tx or _Tx()
    ws = wb.create_sheet(_sheet_name(wb, XL_TEXT[tx.lang]["stores_sheet"]), 0)
    ncol = len(STORE_COLS)
    thin = Side(style="thin", color=LINE)
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    _head(ws, title, sub, total(items), ncol, tx)
    for c, (w, _f) in enumerate(STORE_COLS, 1):
        h = tx.t(lambda lx, c=c: lx["store_head"][c - 1])
        ws.column_dimensions[L(c)].width = w
        cell = ws.cell(TOP, c, h)
        cell.fill = PatternFill("solid", fgColor=NAVY if c == 1 else "E5E7EB")
        cell.font = _font(bold=True, color="FFFFFF" if c == 1 else INK)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = box
    ws.row_dimensions[TOP].height = 30
    g = {x["key"]: x for x in group(items, "store")}
    order = [s for s in scope if s in g]
    y = TOP + 1
    for i, s in enumerate(order):
        r = g[s]
        vals = [NAMES.get(s, str(s)), r["stock"], r["pq"], r["pv"], r["sq"], r["sv"], r["rate_q"], r["rate_v"],
                r["profit"], r["margin"], r["rem_q"], r["rem_v"], r["n"]]
        for c, v in enumerate(vals, 1):
            cell = ws.cell(y, c, round(v, 4) if isinstance(v, float) else v)
            cell.border = box
            cell.font = _font(color=INK, bold=c == 1)
            if i % 2:
                cell.fill = PatternFill("solid", fgColor=ZEBRA)
            if STORE_COLS[c - 1][1]:
                cell.number_format = STORE_COLS[c - 1][1]
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(vertical="center", indent=1)
        link = _sheet_title(wb, NAMES.get(s, str(s)))
        if link:
            from openpyxl.worksheet.hyperlink import Hyperlink
            ws.cell(y, 1).hyperlink = Hyperlink(ref=ws.cell(y, 1).coordinate, location=f"'{link}'!A1")
            ws.cell(y, 1).font = _font(color="1D4ED8", bold=True, underline="single")
        ws.row_dimensions[y].height = 24
        y += 1
    last = y - 1
    S = lambda c: f"=SUM({L(c)}{TOP + 1}:{L(c)}{last})"           # noqa: E731
    tot = {1: tx.t(lambda lx: lx["total"]), 2: S(2), 3: S(3), 4: S(4), 5: S(5), 6: S(6), 7: f"=IFERROR(E{y}/C{y},0)",
           8: f"=IFERROR(F{y}/D{y},0)", 9: S(9), 10: f"=IFERROR(I{y}/F{y},0)", 11: S(11), 12: S(12),
           13: total(items)["n"]}
    for c in range(1, ncol + 1):
        cell = ws.cell(y, c, tot.get(c))
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.font = _font(bold=True, color="FFFFFF")
        cell.border = box
        if STORE_COLS[c - 1][1]:
            cell.number_format = STORE_COLS[c - 1][1].replace("[Red]", "")
            cell.alignment = Alignment(horizontal="right", vertical="center")
        else:
            cell.alignment = Alignment(vertical="center", indent=1)
    ws.row_dimensions[y].height = 26
    if order:
        ws.conditional_formatting.add(f"F{TOP + 1}:F{last}", DataBarRule(start_type="num", start_value=0,
                                                                         end_type="max", color="60A5FA", showValue=True))
        ws.conditional_formatting.add(f"G{TOP + 1}:G{last}", DataBarRule(start_type="num", start_value=0, end_type="num",
                                                                         end_value=1.5, color="34D399", showValue=True))
    ws.freeze_panes = f"B{TOP + 1}"
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    return ws


def _sheet_name(wb, name):
    n = re.sub(r"[\\/*?:\[\]]", "-", str(name))[:31] or "Foglio"
    base, k = n, 2
    while n in wb.sheetnames:
        n = f"{base[:28]} {k}"
        k += 1
    return n


def _sheet_title(wb, name):
    n = re.sub(r"[\\/*?:\[\]]", "-", str(name))[:31]
    return n if n in wb.sheetnames else None


def export(res, rows, path, title="", url=None, by="item", items=None, filters_text="", lang="it", switch=False,
           filters=None, codes_name=""):
    """
    写 Excel：
      NEGOZI     门店对比（几家店才有）：一家店一行 + 合计，店名点了跳到那一页
      TUTTI PDV  汇总（选的门店合在一起，就是 rows = 现在表格里看到的行）
      每家门店一页（同样的列，数字只算这家店）
    每页：深蓝标题条 · 说明 · 一行指标 · 分组表头（颜色和界面一样）· 斑马纹 · 销售率数据条 · 负数红字 · 最后一行合计公式。
    items = 商品行（按供应商 / 分类看时，各店那几页从商品行重新合计；不给就用 res["rows"]）
    lang = "zh" / "en" / "it"：标题、说明、表头、合计、工作表名都用这种语言（门店名、商品名等数据不翻）。
    switch = True：三语切换版（2026-12-12 用户）：第一页右上角下拉框选 中文 / English / Italiano，全部页的文字跟着变；
                   一开始是 lang；工作表名不会变（用 lang）。
    筛选条件：filters = [(sup / cat / mid / small, [名字…])] + codes_name（按语言写）；或者 filters_text（已经写好的一句）。
    """
    from openpyxl import Workbook
    tx = _Tx(lang, switch)
    lx0 = XL_TEXT[tx.lang]
    wb = Workbook()
    wb.remove(wb.active)
    scope = list(res["scope"])
    shops = [x for x in scope if x != WAREHOUSE] + [x for x in scope if x == WAREHOUSE]      # 仓库放最后
    items = list(items if items is not None else (rows if by == "item" else res["rows"]))
    period = f"{res['start']:%d/%m/%Y} – {res['end']:%d/%m/%Y}"
    today = f"{date.today():%d/%m/%Y}"
    code = {id(XL_TEXT[c]): c for c, _n in LANGS}

    def sub(lx, n=None):
        ft = filter_text(code[id(lx)], filters or [], codes_name) if (filters or codes_name) else filters_text
        parts = [period, ft, lx["generated"].format(today)] + ([lx["rows"].format(f"{n:,}")] if n is not None else [])
        return " · ".join(x for x in parts if x)
    multi = len(shops) > 1
    # 汇总
    _item_sheet(wb, _lab(lx0, scope), (lambda lx: title) if title else (lambda lx: f"SELL OUT · {_lab(lx, scope)}"),
                lambda lx: sub(lx, len(rows)), rows, by, url, scope, res.get("start"), res.get("end"), tx)
    # 每家门店
    if multi:
        for s in (shops if by != "store" else []):
            sr = store_rows(items, s)
            if not sr:
                continue
            data = sr if by == "item" else group(sr, by)
            nm = NAMES.get(s, str(s))
            _item_sheet(wb, nm, lambda lx, nm=nm: f"SELL OUT · {nm}", lambda lx, n=len(data): sub(lx, n), data, by,
                        url, (s,), res.get("start"), res.get("end"), tx)
        _store_sheet(wb, lambda lx: f"SELL OUT · {_lab(lx, scope)} · {lx['compare']}", sub, items, shops, tx)
        wb.active = 0
    tx.finish(wb)
    wb.save(path)
    return path


def filter_text(lang, parts, codes_name=""):
    """说明行里的筛选条件：parts = [(sup / cat / mid / small, [名字…])]，名字超过 3 个写 +n"""
    lx = xl_text(lang)["filters"]
    out = []
    for key, names in parts:
        if names:
            out.append(f"{lx[key]}: " + ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else ""))
    if codes_name:
        out.append(f"{lx['list']}: {codes_name}")
    return " · ".join(out)


def _img_formula(ean, url=None):
    """照片格：主图读不到读备用图"""
    try:
        import product_images as PI
        return "=" + PI.image_formula(ean, url or PI.DEFAULT_URL, 40)
    except Exception:
        return f'=IFERROR(_xlfn.IMAGE("{(url or _img_url()).format(ean=ean)}","",3,40,40),"")'


def _img_url():
    try:
        import product_images as PI
        return PI.DEFAULT_URL
    except Exception:
        return "https://img.casaete.top/prodotti/{ean}/01.webp"
