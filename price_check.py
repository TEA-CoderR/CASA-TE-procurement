"""
报价表和数据库对比（只读）：回答「数据库的数据够不够代替供应商报价表」。

把 distribuire 里每份供应商报价表和数据库商品表（prodotti）对一遍：
  · 报价表里的条码，数据库里找得到几个
  · 数据库登记的供应商，是不是就是报这个价的批发商（按名称粗略对）
  · 数据库进价（PrezzoForn，每件）和报价表的件价差多少
  · 箱规（qtasmallbox）和报价表的每箱件数一样不一样
  · 同一个条码有几家批发商报价（数据库每个商品只有一个供应商、一个价，这部分数据库代替不了）
数据库只读，不写库。
"""
import re

TOL = 0.05          # 进价和报价差 5% 以内算「接近」


def db_items_for_eans(db, eans):
    """条码 → {"code", "name", "price"（每件进价，没有 = None）, "pack"（箱规，没有 = None）, "supplier"（供应商名称）}"""
    import pandas as pd
    import reorder_service as RS
    by_ean = RS.codes_from_eans(db, eans)
    codes = sorted({int(c) for c in by_ean.values()})
    info = {}
    for i in range(0, len(codes), 2000):
        chunk = codes[i:i + 2000]
        ph = ", ".join(["%s"] * len(chunk))
        df = pd.read_sql(f"SELECT p.CodArticolo, COALESCE(p.Descrizione,'') AS Descrizione, p.PrezzoForn, p.qtasmallbox, "
                         f"COALESCE(f.Nome,'') AS NomeFornitore FROM prodotti p "
                         f"LEFT JOIN fornitore f ON p.IDFornitore = f.IDFornitore "
                         f"WHERE p.CodArticolo IN ({ph})", db.engine, params=tuple(chunk))
        for _, r in df.iterrows():
            code = str(int(r["CodArticolo"]))
            if code not in info:
                info[code] = {"code": code, "name": str(r["Descrizione"] or "").strip(), "price": _num(r["PrezzoForn"]),
                              "pack": _num(r["qtasmallbox"]), "supplier": str(r["NomeFornitore"] or "").strip()}
    return {e: info[c] for e, c in by_ean.items() if c in info}


def _num(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v == v and v > 0 else None


def _words(name):
    """名称里有意义的词（4 个字母以上，大写），用来粗略判断两个供应商名称是不是同一家"""
    return {w for w in re.split(r"[^A-Z0-9]+", str(name or "").upper()) if len(w) >= 4 and w not in _STOP}


_STOP = {"FORMATTATO", "LISTINO", "PREZZI", "OFFERTA", "SPA", "SRL", "SNC", "XLSX", "CASH", "CARRY", "GROUP", "ITALIA"}


def same_supplier(label, db_name):
    """
    报价表的供应商名称和数据库登记的供应商是不是同一家（粗略）：有共同的词，
    或者数据库名称里的词（5 个字母以上）出现在连写的报价表名称里（例如 FlliPetrillo ↔ F.LLI PETRILLO）
    """
    a, b = _words(label), _words(db_name)
    if a and b and (a & b):
        return True
    flat = re.sub(r"[^A-Z0-9]", "", str(label or "").upper())
    return any(len(w) >= 5 and w in flat for w in b)


def compare(files, db_items, tol=TOL):
    """
    files:    {文件名称: {条码: {"price", "pack", "desc"}}}（service.read_price_file 的结果，名称用供应商名称）
    db_items: {条码: {"code", "name", "price", "pack", "supplier"}}（db_items_for_eans 的结果）
    返回 {"files": [每份报价表的统计], "total": {...}, "rows": [明细]}
    """
    out_files, rows = [], []
    quotes = {}                                      # 条码 → [(名称, 件价)]
    for label, items in files.items():
        st = {"name": label, "items": len(items), "in_db": 0, "same_sup": 0, "price_close": 0, "price_far": 0,
              "no_db_price": 0, "pack_same": 0, "pack_diff": 0, "db_suppliers": {}}
        for ean, q in items.items():
            quotes.setdefault(ean, []).append((label, q["price"]))
            d = db_items.get(ean)
            row = {"file": label, "ean": ean, "desc": q.get("desc") or "", "price": q["price"], "pack": q.get("pack"),
                   "in_db": bool(d), "db_name": "", "db_supplier": "", "db_price": None, "db_pack": None,
                   "diff": None, "same_sup": False}
            if d:
                st["in_db"] += 1
                sup = d.get("supplier") or "—"
                st["db_suppliers"][sup] = st["db_suppliers"].get(sup, 0) + 1
                row.update(db_name=d.get("name") or "", db_supplier=d.get("supplier") or "", db_price=d.get("price"),
                           db_pack=d.get("pack"))
                if same_supplier(label, d.get("supplier")):
                    st["same_sup"] += 1
                    row["same_sup"] = True
                if d.get("price") and q["price"]:
                    diff = (d["price"] - q["price"]) / q["price"]
                    row["diff"] = diff
                    st["price_close" if abs(diff) <= tol else "price_far"] += 1
                else:
                    st["no_db_price"] += 1
                if d.get("pack") and q.get("pack"):
                    st["pack_same" if abs(d["pack"] - q["pack"]) < 1e-9 else "pack_diff"] += 1
            rows.append(row)
        st["top_suppliers"] = sorted(st["db_suppliers"].items(), key=lambda kv: -kv[1])[:3]
        out_files.append(st)
    multi = {e: v for e, v in quotes.items() if len({n for n, _ in v}) >= 2}
    spread = sum(1 for v in multi.values() if min(p for _, p in v) > 0 and
                 (max(p for _, p in v) - min(p for _, p in v)) / min(p for _, p in v) > tol)
    eans = set(quotes)
    total = {"eans": len(eans), "in_db": sum(1 for e in eans if e in db_items), "multi": len(multi), "spread": spread,
             "files": len(files)}
    for r in rows:
        r["quotes"] = len(quotes.get(r["ean"], []))
    return {"files": out_files, "total": total, "rows": rows}


def conclusion(res):
    """一句话结论（中文原文，界面用 tr 翻译各部分）"""
    from i18n import tr
    t = res["total"]
    pct = t["in_db"] / t["eans"] if t["eans"] else 0
    lines = [tr("{0} 份报价表，一共 {1:,} 个条码，数据库里找得到 {2:,} 个（{3:.0%}）", t["files"], t["eans"], t["in_db"], pct)]
    if t["multi"]:
        lines.append(tr("{0:,} 个商品有两家以上批发商报价，其中 {1:,} 个各家价格差超过 5%；数据库每个商品只有一个供应商、一个进价，比不了价",
                        t["multi"], t["spread"]))
    close = sum(f["price_close"] for f in res["files"])
    far = sum(f["price_far"] for f in res["files"])
    nop = sum(f["no_db_price"] for f in res["files"])
    if close + far:
        lines.append(tr("数据库进价和报价接近（差 5% 以内）的 {0:,} 个，差得多的 {1:,} 个；数据库没有进价的 {2:,} 个",
                        close, far, nop))
    ps = sum(f["pack_same"] for f in res["files"])
    pd_ = sum(f["pack_diff"] for f in res["files"])
    if ps + pd_:
        lines.append(tr("箱规一样的 {0:,} 个，不一样的 {1:,} 个", ps, pd_))
    return lines


def export(res, path):
    """明细导出 Excel：每份报价表一行汇总 + 每个条码一行"""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "汇总"
    ws.append(["报价表", "条码数", "数据库有", "供应商对得上", "进价接近(±5%)", "进价差得多", "数据库没进价", "箱规一样",
               "箱规不一样", "数据库登记最多的供应商"])
    for f in res["files"]:
        ws.append([f["name"], f["items"], f["in_db"], f["same_sup"], f["price_close"], f["price_far"], f["no_db_price"],
                   f["pack_same"], f["pack_diff"], "、".join(f"{n} {c}" for n, c in f["top_suppliers"])])
    ws.append([])
    for line in conclusion(res):
        ws.append([line])
    for c in ws[1]:
        c.font = Font(bold=True)
    d = wb.create_sheet("明细")
    d.append(["报价表", "条码", "报价品名", "报价件价", "报价每箱件数", "几家报价", "数据库有", "数据库品名", "数据库供应商",
              "供应商对得上", "数据库进价", "进价差 %", "数据库箱规"])
    for r in res["rows"]:
        d.append([r["file"], r["ean"], r["desc"], r["price"], r["pack"], r["quotes"], "是" if r["in_db"] else "否",
                  r["db_name"], r["db_supplier"], "是" if r["same_sup"] else "", r["db_price"],
                  round(r["diff"] * 100, 1) if r["diff"] is not None else None, r["db_pack"]])
    for c in d[1]:
        c.font = Font(bold=True)
    d.freeze_panes = "A2"
    d.auto_filter.ref = d.dimensions
    wb.save(path)


def best_quotes(files):
    """
    几份报价表 → 每个条码最便宜那家：{条码: {"price", "pack", "supplier"}}
    （检查门店订货清单时还没比价，按最便宜那家估：比价默认就挑它）
    """
    best = {}
    by_ean = {}
    for label, items in files.items():
        for ean, q in items.items():
            p = q.get("price")
            if p and p > 0:
                by_ean.setdefault(ean, {})[label] = float(p)
    import service as S
    odd = {ean: S.drop_odd_prices(u)[1] for ean, u in by_ean.items()}     # 写错的报价（€0.02…）不算最便宜（2026-11-25）
    for label, items in files.items():
        for ean, q in items.items():
            p = q.get("price")
            if not p or p <= 0 or label in odd.get(ean, ()):
                continue
            packs = best[ean]["packs"] if ean in best else []
            packs.append(float(q.get("pack") or 1))
            if ean not in best or p < best[ean]["price"]:
                best[ean] = {"price": float(p), "pack": float(q.get("pack") or 1), "supplier": label, "packs": packs}
                if q.get("desc"):
                    best[ean]["desc"] = str(q["desc"]).strip()
    return best


def link_barcodes(items, groups, skip=()):
    """
    同一个商品几个条码（2026-12-01 用户：只要其中一个条码在批发商有报价，这个商品就能订到）：
    items {条码: 报价}（一份报价，或 best_quotes 的结果）；groups = reorder_service.barcode_groups 的结果。
    要的条码报价里没有、同一个商品的另一个条码有 → 要的条码也用那一个的报价。
    skip：本身也是要订的条码（主订单里另外一行），不拿来顶别的。不改 items。
    → (新的 {条码: 报价}, {要的条码: 报价里的条码})
    """
    if not groups:
        return items, {}
    skip = set(skip or ())
    out, via = None, {}
    for e, others in groups.items():
        if e in items:
            continue
        alt = next((o for o in others if o in items and o not in skip), None)
        if alt is None:
            continue
        if out is None:
            out = dict(items)
        out[e] = items[alt]
        via[e] = alt
    return (out if out is not None else items), via


def link_index(index, via):
    """供应商文件 {条码: 行号} → 要的条码（主订单的）也指到报价里那个条码的行（写箱数、核对订单文件用）。
    报价里的那个条码换成要的条码（同一行只认一个，清数量时按要的条码对）"""
    if not via:
        return index
    out = dict(index)
    for e, alt in via.items():
        if e not in out and alt in out:
            out[e] = out.pop(alt)
    return out


# 数据库箱规比每家批发商的都大这么多倍 → 不是门店 / 批发商用的那种箱（例如直厂的整箱、一托），不用它
# （2026-11-22 bug：VIT BOBINA DOPPIA 数据库每箱 56 件、批发商都是 1 件一卖，门店清单 60 → 订了 3360 件 €14,253）
PACK_FAR = 3


def review_pack(db_pack, q):
    """审核用的每箱件数（检查清单、门店扫码枪都用这一条，2026-11-29 用户：扫码枪上一箱 56 个、桌面审核一箱 1 个）：
    数据库没有箱规 → 报价的；数据库箱规 ≥ PACK_FAR 倍于每家批发商的 → 批发商的（far = True）；其余照数据库的。
    q = best_quotes 的一行（None = 这周没有报价 → 数据库的）。→ (每箱件数, far)"""
    try:
        db = float(db_pack or 0)
    except (TypeError, ValueError):
        db = 0.0
    if not q:
        return (db_pack if db > 0 else None), False
    if db <= 0:
        return q["pack"], False
    if db >= PACK_FAR * max(q.get("packs") or [q["pack"]]):
        return q["pack"], True
    return db_pack, False


def apply_quotes(rows, quotes):
    """
    检查清单的行改用报价的件价和每箱件数（调货门槛、箱数显示、估算金额用）；报价里没有的保留数据库的。
    原来数据库的记在 db_pack / db_price，报价是哪家记在 quote_sup、报价的每箱件数记在 quote_pack。
    清单件数（file_pcs）已经按数据库箱规折好，不动。
    2026-11-19（用户：门店发来的都是箱数，他们看到的都是数据库的箱规）：数据库有箱规就照用数据库的，
    审核的箱数和门店清单是同一种箱；比价时再按每家批发商的箱规换算（service._price_row base）。
    数据库里没有的商品也按条码去报价里找（补上每箱件数、件价，名称空着的补上报价里的品名）。
    返回改了几行
    """
    n = 0
    bare = None
    for x in rows:
        e = str(x.get("ean") or "").strip()
        q = quotes.get(e)
        if not q and e:
            # 门店清单 / 数据库的条码前面多了 0（0810170060021），报价里没有（810170060021）：比价本来就按去掉前面 0 的对，
            # 检查清单也要这样对，不然算成「几家都没报价」（2026-12-06 用户：FISSAN、GOURMET 十几个其实有报价）
            if bare is None:
                bare = {}
                for k, v in quotes.items():
                    bare.setdefault(str(k).lstrip("0"), v)
            q = bare.get(e.lstrip("0"))
        if not q:
            continue
        x["db_pack"], x["db_price"] = x.get("pack"), x.get("price")
        x["price"], x["quote_sup"], x["quote_pack"] = q["price"], q["supplier"], q["pack"]
        x.pop("pack_far", None)
        x["pack"], far = review_pack(x.get("db_pack"), q)
        if far:
            x["pack_far"] = float(x["db_pack"])          # 审核时标出来、一定要人看
        if not str(x.get("name") or "").strip() and q.get("desc"):
            x["name"] = q["desc"]
        n += 1
    return n
