"""
历史未结订单核对（2026-11-26 用户同意第 3 条）：以前（默认 11 月以前）下的单还开着（已下单 / 已确认 / 卡住了…），
多半是货早到了、没人在程序里登记收货。按数据库入库记录查一遍：
  · 查得到入库（同一家供应商、同一家门店 / BMS 仓库、下单以后 MATCH_DAYS 天内有供应商送货 CA）→ 列出来，人确认后登记到货
    （收货记录写「入库记录（历史补登）」+ 入库日期 / 行数 / 件数 / 金额，不冒充哪个卸货人）；
  · 查不到 → 列出来，人决定取消订单还是继续跟踪（继续跟踪的记 old_ok，以后不再列）。
以后新的单照旧要门店的人点「确认收货」、选卸货人（用户：到货一定要人标、要有收货人），这里只清以前的旧账。不依赖界面。

2026-11-29 用户「超期列表还剩这么多没处理」，补了：
  · 这个月下的、已经超期的单也查（以前只查这个月以前的）；
  · BMS 凑单整张算一张、查仓库入库（下面每家店的状态各看各的，已经到了的不算没到）；
  · 供应商名：括号前那段也算（FHP(GIMI) → FHP DI R. FREUDENBERG）、拼错一两个字母也算（Centuty = CENTURY）；
  · 已经登记到货的单用掉的那车货不再分给别的单；
  · 入库金额和订单差很多（< 一半 或 > 2 倍）→ 标出来、默认不勾；
  · 查不到的写出「这家店最后一次收到这家供应商的货」是哪天，备注写了取消 / 关门的默认勾上去取消。
"""
from datetime import date, datetime, timedelta

import difflib
import re

import order_tracking as OT

MATCH_DAYS = 60                 # 下单以后多少天内的入库算这张单的
LOOK_BACK = 180                 # 查不到时往回找「最后一次送货」最多看多少天
AMOUNT_FAR = 2.0                # 入库金额 / 订单金额 超过 2 倍或不到一半 → 金额差很多，要人看
CANCEL_WORDS = re.compile(r"取消|关门|不做了|不要了|annull|cancel|chius", re.I)
BY = "入库记录（历史补登）"
ARRIVAL_TYPES = ("CA",)         # 供应商送货（调货 CI / UI 不算到货）
STORE_NEG = {"1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "BMS": 0}


def default_before(today=None):
    """默认看这个月以前的单（这个月的还在正常走流程）"""
    t = today or date.today()
    return date(t.year, t.month, 1)


def _members_open(st, r):
    """BMS 凑单：下面每家店那一份里还没到的（看它们自己的状态）"""
    return [m for m in r.get("members") or [] if OT.status(st.orders.get(m) or {}) in OT.OPEN]


def candidates(st, before, rows=None, overdue=True):
    """
    还开着、没被标过「继续跟踪」的单：下单日期在 before 以前，或者（overdue=True）已经超期的（DETER、待登记、作废的不算）。
    BMS 凑单（用户 2026-11-29：几家店凑一张单，送到 BMS 仓库、BMS 收货，再由我们自己开车分到门店）：
    整张 BMS 单算一张，查仓库的入库；每家店那一份不单独列。下面每家店都已经到了的不列。
    """
    rows = rows if rows is not None else OT.rows(st)
    out = []
    for r in rows:
        if r.get("share"):                    # 跟着 BMS 单
            continue
        o = st.orders.get(r["id"]) or {}
        if r.get("group"):
            if not _members_open(st, r):
                continue
            s = r["status"]
        else:
            s = r["status"]
            if s not in OT.OPEN:
                continue
        if not r["date"] or o.get("old_ok"):
            continue
        if r.get("group") and all((st.orders.get(m) or {}).get("old_ok") for m in _members_open(st, r)):
            continue
        if r["date"] >= before and not (overdue and r.get("overdue")):
            continue
        out.append(r)
    return sorted(out, key=lambda r: (r["date"], r["supplier"]))


def expand(st, rows_or_ids):
    """要改的单号：BMS 凑单 → 下面还没到的每家店那一份（BMS 单本身是算出来的，状态跟着它们走）"""
    out = []
    for r in rows_or_ids:
        if isinstance(r, dict) and r.get("group"):
            out += _members_open(st, r)
            if r["id"] in st.orders and OT.status(st.orders[r["id"]]) in OT.OPEN:
                out.append(r["id"])
        else:
            out.append(r["id"] if isinstance(r, dict) else r)
    return list(dict.fromkeys(out))


def _like(a, b):
    return a == b or (len(a) >= 4 and len(b) >= 4 and (a in b or b in a))


def _head(raw):
    """FHP(GIMI) / FHP (VILEDA) → FHP：括号前那段（同一家供应商不同品牌的单）"""
    h = str(raw or "").split("(")[0]
    return OT.sup_key(h) if h.strip() and h != str(raw or "") else ""


def _close(a, b):
    """拼错一两个字母：Centuty = CENTURY ITALIA（比数据库名字的第一个词）"""
    if min(len(a), len(b)) < 5 or a[:3] != b[:3]:
        return False
    return difflib.SequenceMatcher(None, a, b[:len(a) + 1]).ratio() >= 0.8


def supplier_ids(rows, db_names):
    """
    订单跟踪的供应商（合并后的键）→ 数据库供应商编号 [..]：
    名字去掉 SRL / SPA 后一样，或一个包含另一个；括号前那段是数据库名字的开头（FHP(GIMI) → FHP DI R. FREUDENBERG）；
    只差一两个字母（Centuty → CENTURY ITALIA）。几种都对上的都算，真正对哪一家看入库记录。
    """
    dbk = [(int(i), OT.sup_key(n), OT.sup_key(str(n).split()[0]) if str(n).split() else "")
           for i, n in (db_names or {}).items() if n]
    raw = {}
    for r in rows:
        raw.setdefault(r["sup_key"], set()).update({r.get("raw_supplier") or "", r.get("supplier") or ""})
    out = {}
    for k, names in raw.items():
        exact = [i for i, n, _w in dbk if n == k]
        got = set(exact or [i for i, n, _w in dbk if _like(k, n)])
        for h in {_head(x) for x in names} - {""}:
            if len(h) >= 3:
                got.update(i for i, n, _w in dbk if n == h or n.startswith(h))
        if not got:
            got.update(i for i, _n, w in dbk if _close(k, w))
        out[k] = sorted(got)
    return out


def _neg_of(r):
    """入库查哪里：BMS 单和 BMS 凑单每家店那一份 → 仓库（0）"""
    if r.get("share") or r.get("group"):
        return 0
    return STORE_NEG.get(str(r["store"]))


def claimed(rows, sup_ids, days=1):
    """已经登记到货的单用掉的那几车货：{(数据库供应商, 门店号, 那天)}（到货日期前后 days 天）"""
    out = set()
    for r in rows:
        if r.get("status") != "arrived" or not r.get("arrived"):
            continue
        neg = _neg_of(r)
        if neg is None:
            continue
        for sid in sup_ids.get(r["sup_key"]) or []:
            for d in range(-days, days + 1):
                out.add((int(sid), neg, r["arrived"] + timedelta(days=d)))
    return out


def far(r, x):
    """入库金额和订单金额差很多（订单有金额、入库有金额才比）"""
    a, v = float(r.get("amount") or 0), float(x.get("v") or 0)
    return bool(a > 0 and v > 0 and (v > a * AMOUNT_FAR or v < a / AMOUNT_FAR))


def match(rows, receipts, sup_ids, days=MATCH_DAYS, used=None):
    """
    receipts = [{"sup": 数据库供应商编号, "neg": 门店号, "day": date, "n": 行数, "q": 件数, "v": 金额}]（一天一家一行）
    每张单找下单当天到 days 天内、最早那次入库；同一次入库只给一张单（按下单日期先后分，免得两张单都算到同一车货上）。
    used：已经算给别的单（已登记到货）的那几车，不再用。BMS 单（含凑单）只找仓库。
    返回 {单号: 那次入库}
    """
    by = {}
    for x in receipts:
        by.setdefault((int(x["sup"]), int(x["neg"])), []).append(x)
    for v in by.values():
        v.sort(key=lambda x: x["day"])
    used, out = set(used or ()), {}
    for r in sorted(rows, key=lambda r: r["date"]):
        neg = _neg_of(r)
        if neg is None:
            continue
        best = None
        for sid in sup_ids.get(r["sup_key"]) or []:
            for x in by.get((int(sid), neg), []):
                k = (int(sid), neg, x["day"])
                if k in used or x["day"] < r["date"] or x["day"] > r["date"] + timedelta(days=days):
                    continue
                if best is None or x["day"] < best[1]["day"]:
                    best = (k, x)
                break
        if not best and r.get("group"):
            best = _at_stores(r, by, sup_ids, used, days)
        if best:
            used.update(best[0] if isinstance(best[0], list) else [best[0]])
            out[r["id"]] = dict(best[1])
    return out


def _at_stores(r, by, sup_ids, used, days):
    """
    BMS 凑单仓库里查不到：看凑单那几家店自己的入库（分货后门店再入库的情况）——只当参考（at_store=True），
    check() 把它放进「查不到入库」让人判断，不能直接登记到货。
    同一供应商、下单后 days 天内、最早有入库的那天，把那天几家店的入库加起来。
    """
    negs = [STORE_NEG.get(str(s)) for s in r.get("bms_of") or []]
    negs = [n for n in negs if n]
    for sid in sup_ids.get(r["sup_key"]) or []:
        xs = [x for n in negs for x in by.get((int(sid), n), [])
              if (int(sid), n, x["day"]) not in used and r["date"] <= x["day"] <= r["date"] + timedelta(days=days)]
        if not xs:
            continue
        d = min(x["day"] for x in xs)
        day = [x for x in xs if x["day"] == d]
        tot = {"sup": int(sid), "neg": None, "day": d, "n": sum(x["n"] for x in day), "q": sum(x["q"] for x in day),
               "v": sum(x["v"] for x in day), "at_store": True,
               "stores": sorted(int(x["neg"]) for x in day)}
        return [(int(sid), int(x["neg"]), d) for x in day], tot
    return None


def last_receipt(r, receipts, ids):
    """这家店（BMS = 仓库）在下单以前 / 以后最后一次收到这家供应商的货：入库 或 None"""
    neg, ids = _neg_of(r), {int(i) for i in ids or []}
    xs = [x for x in receipts if int(x["sup"]) in ids and int(x["neg"]) == neg]
    return max(xs, key=lambda x: x["day"]) if xs else None


def query_receipts(db, sup_ids, since):
    """数据库（只读）：这几家供应商 since 以后每天每家门店的供应商送货（CA）"""
    import pandas as pd
    ids = sorted({int(i) for v in sup_ids.values() for i in v})
    if not ids:
        return []
    out = []
    tp = ", ".join(f"'{t}'" for t in ARRIVAL_TYPES)
    for i in range(0, len(ids), 500):
        ch = ids[i:i + 500]
        ph = ", ".join(["%s"] * len(ch))
        df = pd.read_sql(
            f"SELECT Fornitore AS sup, Negozio AS neg, DATE(Cdata) AS d, COUNT(*) AS n, SUM(Quantita) AS q, "
            f"SUM(Quantita * Prezzo_A) AS v FROM caricolistalist WHERE Fornitore IN ({ph}) AND Cdata >= %s "
            f"AND Quantita > 0 AND Tipo IN ({tp}) GROUP BY Fornitore, Negozio, DATE(Cdata)",
            db.engine, params=tuple(ch) + (since.isoformat(),))
        for x in df.to_dict("records"):
            try:
                d = x["d"] if isinstance(x["d"], date) else datetime.fromisoformat(str(x["d"])[:10]).date()
                if isinstance(d, datetime):
                    d = d.date()
                out.append({"sup": int(x["sup"]), "neg": int(x["neg"]), "day": d, "n": int(x["n"] or 0),
                            "q": float(x["q"] or 0), "v": float(x["v"] or 0)})
            except (TypeError, ValueError):
                continue
    return out


def check(st, db, before, log=print, today=None):
    """
    查一遍 → {"found": [(行, 入库)], "none": [(行, 最后一次送货 或 None)], "no_supplier": [行]}
    found 里金额差很多的入库带 far=True；none 里备注写了取消 / 关门的带 cancel_hint=True（行里）
    """
    import reorder_service as R
    all_rows = OT.rows(st, today=today)
    rows = candidates(st, before, all_rows)
    if not rows:
        return {"found": [], "none": [], "no_supplier": []}
    names = R.supplier_names(db)
    ids = supplier_ids(rows, names)
    since = min(r["date"] for r in rows) - timedelta(days=LOOK_BACK)
    rec = query_receipts(db, ids, since)
    arrived = [dict(r, status="arrived") for r in all_rows                 # BMS 凑单每家店那一份看它自己的状态
               if r["sup_key"] in ids and not r.get("group")
               and OT.status(st.orders.get(r["id"]) or {}) == "arrived"]
    got = match(rows, rec, ids, used=claimed(arrived, ids))
    # BMS 单仓库查不到、只有凑单门店的入库：用户 2026-11-29「这种特殊情况就留到待处理里面，让人工判断」
    # → 放进「查不到入库」，门店那次入库写在「上次到货」里当参考
    hint = {oid: x for oid, x in got.items() if x.get("at_store")}
    got = {oid: x for oid, x in got.items() if oid not in hint}
    found = [(r, got[r["id"]]) for r in rows if r["id"] in got]
    no_sup = [r for r in rows if r["id"] not in got and not ids.get(r["sup_key"])]
    none = [(dict(r, cancel_hint=bool(CANCEL_WORDS.search(r.get("note") or ""))),
             hint.get(r["id"]) or last_receipt(r, rec, ids.get(r["sup_key"])))
            for r in rows if r["id"] not in got and ids.get(r["sup_key"])]
    for r, x in found:
        x["sup_name"] = names.get(int(x["sup"]), "")
        x["far"] = far(r, x)
    for r, x in none:
        if x:
            x["sup_name"] = names.get(int(x["sup"]), "")
    log(f"[订单跟踪] 历史未结 / 超期订单 {len(rows)} 张：查得到入库 {len(found)} 张"
        f"（金额差很多 {sum(1 for _r, x in found if x['far'])}），查不到 {len(none)} 张，"
        f"数据库里对不上供应商 {len(no_sup)} 张")
    return {"found": found, "none": none, "no_supplier": no_sup}


def receipt_note(x):
    return (f"历史补登：数据库入库 {x['day']:%d/%m/%Y} · {x['n']} 行 · {x['q']:g} 件"
            + (f" · €{x['v']:,.2f}" if x.get("v") else ""))


def apply_arrived(st, found, pc=""):
    """查得到入库的 → 登记到货（收货记录写明是按入库记录补登的）；返回撤销用的 [(单号, 改之前的字段)]"""
    import receipt as RC
    ch, undo = [], []
    for r, x in found:
        for oid in expand(st, [r]):                # BMS 凑单：仓库收了 = 每家店那一份都到了
            o = st.orders.get(oid)
            if not o or OT.status(o) not in OT.OPEN:
                continue
            f = RC.changes(o, {"at": datetime(x["day"].year, x["day"].month, x["day"].day), "by": BY,
                               "result": "full", "note": receipt_note(x)}, pc=pc)
            undo.append((oid, {k: o.get(k) for k in f}))
            ch.append((oid, f))
    st.set_many(ch)
    return undo


def keep_tracking(st, ids):
    """查不到入库、但还要跟：记下来，以后不再列（订单本身不改）。ids 可以是行（BMS 凑单会展开）"""
    ids = expand(st, ids)
    ch = [(oid, {"old_ok": date.today().isoformat()}) for oid in ids if oid in st.orders]
    st.set_many(ch)
    return [(oid, {"old_ok": None}) for oid, _f in ch]


def cancel(st, ids, note="历史单核对：数据库查不到入库，取消"):
    ch, undo = [], []
    for oid in expand(st, ids):
        o = st.orders.get(oid)
        if not o:
            continue
        old = str(o.get("note") or "")
        undo.append((oid, {"state": o.get("state"), "note": o.get("note")}))
        ch.append((oid, {"state": "cancel", "note": (old + " · " if old else "") + note}))
    st.set_many(ch)
    return undo
