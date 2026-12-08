"""
手动调货单（2026-12-08 用户：「要可以手动上传调货单，可以选择出货门店和入货门店，因为有时候会有一些手动调货」）。不依赖界面。

  read_sheet(path)          Excel（.xlsx / .xlsm / .xls）或 CSV → 每一行 {ean, code, name, qty, frm, to, price, row}
                            表头在前 15 行里找（中文 / 意大利文 / 英文都认），没有表头就不读；
                            程序自己导出的调货单 / 调货建议（Da / A、调出门店 / 调入门店）也能直接上传
  build(rows, frm, to, info) 合并同一个商品、配上数据库里的商品资料 → 预览行（每行带要核对的问题）+ 能建的调货单
  lookup(db, rows, stores)   数据库（只读）按 EAN / 编号查：编号、条码、名称、大类、供应商、进价、各店库存

合理性检查（CLAUDE.md「数量 / 金额一定要有合理性检查」）：
  · 件数不是正整数 / 超过 transfer_flow.MAX_LINE_QTY → 这一行不调（挡住）
  · 数据库里找不到这个商品 → 不调（门店扫码枪认不出、ERP 开不了 DDT）
  · 调出店库存不够（件数 > 库存）→ 标「调出店库存只有 n」，要审核
  · 一行货值 ≥ BIG_LINE_EUR、件数 ≥ BIG_QTY → 标出来，要审核
  · 调出 = 调入、门店不认识 → 挡住
"""
import csv
import math
import os

BIG_LINE_EUR = 1000.0
BIG_QTY = 500
HEAD_ROWS = 15

HEADS = {
    "ean": ("ean", "条码", "商品条码", "codiceabarre", "barcode", "codbarre", "cod.barre", "barre", "ean13"),
    "code": ("cod.art.", "cod.art", "codart", "codarticolo", "编号", "商品编号", "codice", "cod.articolo", "articolo"),
    "name": ("品名", "商品名称", "名称", "descrizione", "nome", "prodotto", "description"),
    "qty": ("件数", "调货件数", "数量", "批准", "pezzi", "pz", "qta", "qtà", "q.tà", "quantità", "quantita", "qty", "quantity"),
    "frm": ("调出门店", "调出", "出货门店", "da", "from", "negozioda", "dalnegozio"),
    "to": ("调入门店", "调入", "入货门店", "a", "to", "negozioa", "alnegozio"),
    "price": ("件价€", "件价", "进价", "prezzo", "costo", "price"),
}
_LOOK = {}
for _k, _vs in HEADS.items():
    for _v in _vs:
        _LOOK[_v] = _k

STORE_ALIASES = {0: ("BMS", "MAGAZZINO", "仓库", "总仓"), 1: ("FOIANO",), 2: ("MARLIA",),
                 3: ("S.FILIPPO", "SAN FILIPPO", "SFILIPPO"), 4: ("S.MARCO", "SAN MARCO", "SMARCO"),
                 5: ("S.CONCORDIO", "SAN CONCORDIO", "SCONCORDIO")}


def _norm_head(v):
    return str(v or "").strip().lower().replace(" ", "").replace("\n", "")


def store_of(v):
    """门店号 / 名字（FOIANO、S.MARCO、San Marco、4）→ 门店号；认不出 → None"""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not (isinstance(v, float) and math.isnan(v)):
        n = int(v)
        return n if n in STORE_ALIASES else None
    s = str(v).strip().upper()
    if not s:
        return None
    if s.isdigit():
        n = int(s)
        return n if n in STORE_ALIASES else None
    flat = s.replace(" ", "").replace(".", "")
    for n, names in STORE_ALIASES.items():
        for a in names:
            if s == a or flat == a.replace(" ", "").replace(".", ""):
                return n
    return None


def _ean(v):
    if v is None:
        return ""
    if isinstance(v, float):
        if math.isnan(v):
            return ""
        if v == int(v):
            v = int(v)
    s = str(v).strip()
    if s.endswith(".0"):
        s = s[:-2]
    s = s.lstrip("0")
    return s if s.isdigit() and len(s) <= 20 else ""


def _code(v):
    if v is None:
        return ""
    if isinstance(v, float):
        if math.isnan(v):
            return ""
        if v == int(v):
            v = int(v)
    s = str(v).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s


def _qty(v):
    """件数：正整数才算；空 → None；写错（文字、小数、负数）→ 原样的文字（预览里标出来）"""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        f = float(str(v).replace(",", ".").strip()) if isinstance(v, str) else float(v)
    except (TypeError, ValueError):
        return str(v)
    if math.isnan(f):
        return None
    if f != int(f) or f <= 0:
        return str(v)
    return int(f)


def _price(v):
    try:
        f = float(str(v).replace(",", ".")) if isinstance(v, str) else float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or f <= 0 else round(f, 4)


def _grid(path):
    """文件 → [(页名, [[格子…]…])]"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".csv":
        with open(path, "rb") as f:
            raw = f.read()
        for enc in ("utf-8-sig", "cp1252", "gbk"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = raw.decode("utf-8", "replace")
        try:
            dialect = csv.Sniffer().sniff(text[:4000], delimiters=";,\t")
        except csv.Error:
            dialect = csv.excel
        return [("CSV", [list(r) for r in csv.reader(text.splitlines(), dialect)])]
    if ext == ".xls":
        import pandas as pd
        out = []
        for name, df in pd.read_excel(path, sheet_name=None, header=None, dtype=object).items():
            out.append((str(name), [[None if (isinstance(x, float) and math.isnan(x)) else x for x in r]
                                    for r in df.values.tolist()]))
        return out
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        return [(ws.title, [list(r) for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]
    finally:
        wb.close()


def _header(rows):
    """前 HEAD_ROWS 行里找表头：要有件数，再要有 EAN 或编号 → (第几行, {字段: 第几列})；找不到 → None"""
    for i, r in enumerate(rows[:HEAD_ROWS]):
        cols = {}
        for c, v in enumerate(r or []):
            k = _LOOK.get(_norm_head(v))
            if k and k not in cols:
                cols[k] = c
        if "qty" in cols and ("ean" in cols or "code" in cols):
            return i, cols
    return None


def read_sheet(path):
    """
    → {"rows": [{ean, code, name, qty, frm, to, price, sheet, row}], "sheets": 读了几页, "skipped": [页名]}
    同一个文件几页都有表头（程序导出的「每家调出店一页」）：只读第一页有门店列的总表，避免同一行读两遍。
    """
    pages = _grid(path)
    found = []
    for name, rows in pages:
        h = _header(rows)
        if h:
            found.append((name, rows, h))
    if not found:
        raise ValueError("没找到表头：要有一列件数（件数 / 数量 / Pezzi / Qta），再有一列 EAN（条码）或编号（Cod.Art.）")
    with_store = [x for x in found if "frm" in x[2][1] and "to" in x[2][1]]
    use = with_store[:1] if with_store else found[:1]
    out = []
    for name, rows, (hi, cols) in use:
        for k, r in enumerate(rows[hi + 1:], start=hi + 2):
            r = list(r or [])

            def g(key):
                c = cols.get(key)
                return r[c] if c is not None and c < len(r) else None
            ean, code, qty = _ean(g("ean")), _code(g("code")), _qty(g("qty"))
            if not ean and not code:
                continue
            if qty is None:
                continue
            out.append({"ean": ean, "code": code, "name": str(g("name") or "").strip(), "qty": qty,
                        "frm": store_of(g("frm")) if "frm" in cols else None,
                        "to": store_of(g("to")) if "to" in cols else None,
                        "frm_text": str(g("frm") or "").strip(), "to_text": str(g("to") or "").strip(),
                        "price": _price(g("price")), "sheet": name, "row": k})
    return {"rows": out, "sheets": len(use), "skipped": [n for n, _r, _h in found if all(n != u[0] for u in use)],
            "has_stores": bool(with_store)}


# ===================================================================== 数据库（只读）
def lookup(db, rows, stores=()):
    """
    → {"by_ean": {条码: info}, "by_code": {编号: info}}；info = {code, ean, name, dept, sup, price, stock: {店: 件}}。
    按条码、编号两路查（编号是数字的才查）。数据库只读。
    """
    import reorder_service as R
    try:
        import sellout as SO
        cats = dict(SO.category_tree(db).get("cats") or {})
    except Exception:                                     # noqa: BLE001  没有大类名就空着
        cats = {}
    eans = sorted({r["ean"] for r in rows if r.get("ean")})
    codes = sorted({int(r["code"]) for r in rows if str(r.get("code") or "").isdigit()})
    stores = sorted({int(s) for s in stores if s is not None} | {0, 1, 2, 3, 4, 5})
    gcols = ", ".join(f"g.G{s} AS g{s}" for s in stores)
    base = ("SELECT p.CodArticolo AS c, p.CodBarre AS e, p.Descrizione AS n, p.Categoria AS cat, p.PrezzoForn AS pf, "
            "COALESCE(f.Nome, '') AS sup, " + gcols + " FROM prodotti p "
            "LEFT JOIN giacenza g ON g.CodArticolo = p.CodArticolo LEFT JOIN fornitore f ON f.IDFornitore = p.IDFornitore ")
    recs = []
    for i in range(0, len(eans), 400):
        part = eans[i:i + 400]
        # 数据库里的条码可能带前导零：两种写法都查
        vals = part + ["0" + x for x in part] + ["00" + x for x in part]
        ph = ", ".join(["%s"] * len(vals))
        recs += R.read_sql_retry(base + f"WHERE p.CodBarre IN ({ph})", db, tuple(vals)).to_dict("records")
    for i in range(0, len(codes), 400):
        part = codes[i:i + 400]
        ph = ", ".join(["%s"] * len(part))
        recs += R.read_sql_retry(base + f"WHERE p.CodArticolo IN ({ph})", db, tuple(part)).to_dict("records")
    by_ean, by_code = {}, {}
    for r in recs:
        info = info_of(r, cats, stores)
        if not info:
            continue
        by_code[info["code"]] = info
        if info["ean"]:
            by_ean.setdefault(info["ean"], info)
    return {"by_ean": by_ean, "by_code": by_code}


def info_of(r, cats, stores=(0, 1, 2, 3, 4, 5)):
    code = _code(r.get("c"))
    if not code:
        return None
    try:
        dept = cats.get(int(r.get("cat"))) or ""
    except (TypeError, ValueError):
        dept = ""
    stock = {}
    for s in stores:
        v = r.get(f"g{s}")
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if not math.isnan(f):
            stock[int(s)] = f
    return {"code": code, "ean": _ean(r.get("e")), "name": str(r.get("n") or "").strip(), "dept": str(dept).strip(),
            "sup": str(r.get("sup") or "").strip(), "price": _price(r.get("pf")), "stock": stock}


# ===================================================================== 预览 + 建单
def build(rows, frm=None, to=None, info=None):
    """
    rows = read_sheet 的行（或手动加的行，同样的字段）；frm / to = 选的调出 / 调入门店（表格里写了门店的行按表格的）；
    info = lookup 的结果（None = 没查数据库：只按表格里的名字建，全部标「没核对商品资料」）。
    → {"lines": [预览行], "sheets": [{frm, to, lines, value}], "blocked": n, "review": n, "value": €}
    预览行 = {i, frm, to, code, ean, name, dept, sup, qty, price, value, stock_from, stock_to, rows, block: [..], review: [..]}
    """
    info = info or {}
    by_ean, by_code = info.get("by_ean") or {}, info.get("by_code") or {}
    have_db = bool(info)
    merged, order = {}, []
    import transfer_flow as TF
    for r in rows or []:
        # 表格里写了门店就按表格的（写了但认不出 → 挡住，不偷偷换成选的那家）；没写 → 用选的
        f = r.get("frm") if r.get("frm") is not None else (None if r.get("frm_text") else frm)
        t = r.get("to") if r.get("to") is not None else (None if r.get("to_text") else to)
        p = by_ean.get(r.get("ean") or "") or by_code.get(r.get("code") or "")
        key = (f, t, p["code"] if p else (r.get("ean") or r.get("code")))
        x = merged.get(key)
        if x is None:
            x = merged[key] = {"frm": f, "to": t, "code": (p or {}).get("code") or r.get("code") or "",
                               "ean": (p or {}).get("ean") or r.get("ean") or "",
                               "name": (p or {}).get("name") or r.get("name") or "", "dept": (p or {}).get("dept") or "",
                               "sup": (p or {}).get("sup") or "", "price": (p or {}).get("price") or r.get("price"),
                               "stock": (p or {}).get("stock") or {}, "qty": 0, "bad_qty": [], "rows": [],
                               "found": bool(p), "frm_text": r.get("frm_text") or "", "to_text": r.get("to_text") or "",
                               "own_f": r.get("frm") is not None or bool(r.get("frm_text")),
                               "own_t": r.get("to") is not None or bool(r.get("to_text"))}
            order.append(key)
        if isinstance(r.get("qty"), int):
            x["qty"] += r["qty"]
        elif r.get("qty") is not None:
            x["bad_qty"].append(str(r.get("qty")))
        x["bad_qty"] += list(r.get("qty_bad") or [])
        if r.get("rows"):
            x["rows"] += list(r["rows"])
        elif r.get("row"):
            x["rows"].append(r["row"])
    lines = []
    for n, key in enumerate(order):
        x = merged[key]
        block, review = [], []
        f, t = x["frm"], x["to"]
        if f is None:
            block.append(f"调出门店「{x['frm_text']}」认不出" if x["frm_text"] else "没选调出门店")
        if t is None:
            block.append(f"调入门店「{x['to_text']}」认不出" if x["to_text"] else "没选调入门店")
        if f is not None and f == t:
            block.append("调出、调入是同一家店")
        if x["bad_qty"]:
            block.append("件数写错了：" + "、".join(x["bad_qty"][:3]))
        if x["qty"] <= 0 and not x["bad_qty"]:
            block.append("件数是 0（不调）")
        if x["qty"] > TF.MAX_LINE_QTY:
            block.append(f"{x['qty']} 件太多了（一行最多 {TF.MAX_LINE_QTY}）")
        if have_db and not x["found"]:
            block.append("数据库里没有这个商品（门店扫码枪认不出、ERP 开不了 DDT）")
        if not have_db:
            review.append("没核对商品资料（数据库没连上）")
        sf = x["stock"].get(f) if f is not None else None
        st = x["stock"].get(t) if t is not None else None
        if have_db and x["found"] and f is not None and x["qty"] > 0 and (sf is None or sf < x["qty"]):
            review.append(f"调出店库存只有 {0 if sf is None else int(sf)} 件")
        value = round(x["qty"] * float(x["price"] or 0), 2)
        if value >= BIG_LINE_EUR:
            review.append(f"这一行货值 € {value:,.0f}，核对件数")
        elif x["qty"] >= BIG_QTY:
            review.append(f"{x['qty']} 件，核对件数")
        if len(x["rows"]) > 1:
            review.append(f"表格里有 {len(x['rows'])} 行是这个商品（件数已加在一起）")
        lines.append({"i": n, "frm": f, "to": t, "code": x["code"], "ean": x["ean"], "name": x["name"], "dept": x["dept"],
                      "sup": x["sup"], "qty": x["qty"], "price": x["price"], "value": value, "stock_from": sf,
                      "stock_to": st, "rows": x["rows"], "block": block, "review": review,
                      "frm_text": x["frm_text"], "to_text": x["to_text"], "found": x["found"],
                      "own_f": x["own_f"], "own_t": x["own_t"], "bad_qty": x["bad_qty"]})
    return {"lines": lines, **sheets_of(lines)}


def editable_rows(lines):
    """预览行 → 再算一次用的行（界面改件数、换门店、加商品以后照这个重新 build，不用再读文件 / 查数据库）。
    表格里写了门店的行留着表格的门店，没写的跟着选的门店变"""
    out = []
    for x in lines:
        own_f, own_t = x.get("own_f"), x.get("own_t")
        out.append({"ean": x["ean"], "code": x["code"], "name": x["name"], "qty": x["qty"], "price": x["price"],
                    "frm": x["frm"] if own_f else None, "to": x["to"] if own_t else None,
                    "frm_text": x.get("frm_text") if own_f else "", "to_text": x.get("to_text") if own_t else "",
                    "rows": list(x.get("rows") or []), "qty_bad": list(x.get("bad_qty") or [])})
    return out


def sheets_of(lines, skip=()):
    """预览行 → 能建的调货单（挡住的行、skip 里的行不要）：每对门店一张"""
    sheets = {}
    for x in lines:
        if x["block"] or x["i"] in skip:
            continue
        s = sheets.setdefault((x["frm"], x["to"]), {"frm": x["frm"], "to": x["to"], "lines": [], "value": 0.0})
        s["lines"].append({"code": x["code"], "ean": x["ean"], "name": x["name"], "dept": x["dept"], "sup": x["sup"],
                           "qty": int(x["qty"]), "price": round(float(x["price"] or 0), 4), "parts": {"manual": int(x["qty"])}})
        s["value"] += x["value"]
    out = sorted(sheets.values(), key=lambda s: (s["frm"], s["to"]))
    for s in out:
        s["value"] = round(s["value"], 2)
    return {"sheets": out, "blocked": sum(1 for x in lines if x["block"]),
            "review": sum(1 for x in lines if x["review"] and not x["block"]),
            "value": round(sum(s["value"] for s in out), 2)}
