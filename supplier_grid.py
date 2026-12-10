# -*- coding: utf-8 -*-
"""
全部供应商的 Griglia（2026-12-04 用户：程序里只有 DETERSIVO 的 Griglia，其他供应商的也全部导进来，以后价格、箱规
变了第一时间在程序里改；方案见 claude.ai「Griglia 模块重新设计方案（全部供应商）」）。不依赖界面。

第 1 步（这个文件现在做的）：把总仓采购（04 … Centrale Aquisti\\周一…周五）和门店采购（03 … PDV\\01 LUNEDI…）文件夹里
全部 SCHEDA 读进程序：一家供应商一份商品资料（条码 / Cod.Art. / 供应商货号 / 品名 / 箱规 / 件价）+ ANAGRAFICA 那一页的资料 +
起订量；导入检查（读不了的文件、门店页和汇总页对不上、同一条码几行、两家供应商都有、价格 / 箱规可疑）。**只读 Excel**，
不改任何 SCHEDA。以后（第 2 步）在程序里改，第 3 步写回 SCHEDA。

放在同步文件夹（用户 12-04 定）：「2 Griglia per gli ordini\\Griglia programma」
    base\\suppliers_<时间>_<电脑>.json.gz   导入的那一份（全部供应商）
    log_<电脑>_<用户>.jsonl                每台电脑只写自己的记录（只加不改，读的时候合起来；第 1 步只有 op import）

用户定的规矩（12-04「五件事都按你的建议做」）：订货 SCHEDA（04 / 03）为准，供应商档案（3 SCHEDA OGNI FORNITORI）以后只补
品牌 / 分类 / PVP / 哪家店卖；写回 SCHEDA 要点「更新 SCHEDA」才写；同一条码在两家供应商两家都留；格式不标准的先不导入、
列在导入检查里。
"""
import gzip
import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime

import store_orders as SO

DIR = "Griglia programma"
FORMAT = 1
KINDS = (("central", "总仓采购"), ("pdv", "门店采购"))
KIND_TEXT = dict(KINDS)
STORE_SHEETS = list(SO.STORE_SHEETS.values())
ODD_PRICE = 0.05                 # 件价低于这个当写错了（和 DETERSIVO 的 MIN_PRICE 一样）
BIG_PACK = 1000                  # 一箱超过这么多件：提醒看一下（一般是把条码 / 编号写进了箱规那一格）

# 导入检查的种类（键, 名字, 说明）。名字照「一看就懂」：写清是什么问题
ISSUES = (
    ("unread", "文件读不了", "没有找到商品表头（Cod.Art. / Codice EAN / Colli），或者文件打不开 —— 这家供应商没导入"),
    ("skipped", "没导入的文件", "备份文件、同一家供应商的第二份文件 —— 没导入，留着原文件"),
    ("sheets", "门店页和汇总页不一样", "同一个商品在五家门店页 / 汇总页的件价或箱规不一样，或者有的页少了 / 多了商品"),
    ("dup", "同一条码好几行", "同一家供应商里一个条码出现好几行（可能是不同包装，也可能是重复了）"),
    ("multi", "两家供应商都有", "同一个条码在两家供应商的 SCHEDA 里都有（两家都保留，各自的价格）"),
    ("noprice", "没写件价", "件价是空的或者 0"),
    ("oddprice", "件价可疑", "件价低于 €0.05，可能写错了"),
    ("nopack", "没写箱规", "箱规是空的（订货时程序当一箱 1 件算）"),
    ("bigpack", "箱规可疑", "一箱超过 %d 件，可能把编号写进了箱规" % BIG_PACK),
    ("noean", "没有条码", "这一行没有条码（展示架、赠品这类），程序按供应商货号 + 品名认"),
)
ISSUE_TEXT = {k: t for k, t, _ in ISSUES}
ISSUE_TIP = {k: d for k, _, d in ISSUES}
# 这几种算「要核对」（工具条上的数字）；其余只是提示
ISSUE_WARN = ("unread", "sheets", "noprice", "oddprice", "bigpack")


# ------------------------------------------------------------------ 位置
def roots(settings):
    """[(种类, 文件夹)]：总仓采购 / 门店采购的 SCHEDA 文件夹（设置里的；不存在的不算）"""
    s = settings or {}
    out = []
    for kind, key, dflt in (("central", "store_orders", ""), ("pdv", "store_pdv", SO.PDV_DEFAULT_FOLDER)):
        f = (s.get(key) or {}).get("folder") or dflt
        if f and os.path.isdir(f):
            out.append((kind, f))
    return out


def store_dir(settings):
    """「2 Griglia per gli ordini\\Griglia programma」：总仓采购文件夹的上一层（没有就门店采购的上一层）"""
    rs = roots(settings)
    if not rs:
        return ""
    return os.path.join(os.path.dirname(os.path.normpath(rs[0][1])), DIR)


def sources(settings):
    """要导入的 SCHEDA：[(种类, 星期, 路径)]（和总仓采购 / 门店采购页读的是同一批文件）"""
    out = []
    for kind, r in roots(settings):
        for day, p in SO.list_schede(r):
            out.append((kind, day, p))
    return out


# ------------------------------------------------------------------ 记录
def me():
    import platform
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", os.environ.get("COMPUTERNAME") or platform.node() or "pc") or "pc"


def user():
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", os.environ.get("USERNAME") or os.environ.get("USER") or "user") or "user"


def log_path(store, pc=None, usr=None):
    return os.path.join(store, "log_%s_%s.jsonl" % (pc or me(), usr or user()))


def read_events(store):
    """所有电脑的记录合起来，按时间排（同步盘冲突副本不算；传了一半的最后一行跳过）"""
    out = []
    if not store or not os.path.isdir(store):
        return out
    for f in sorted(os.listdir(store)):
        if not (f.startswith("log_") and f.endswith(".jsonl")) or "Conflict" in f:
            continue
        try:
            with open(os.path.join(store, f), encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        try:
                            out.append(json.loads(line))
                        except ValueError:
                            pass
        except OSError:
            pass
    out.sort(key=lambda e: e.get("t") or "")
    return out


def add_event(store, ev, pc=None, usr=None, now=None):
    os.makedirs(store, exist_ok=True)
    ev = dict(ev)
    ev.setdefault("t", (now or datetime.now()).isoformat(timespec="seconds"))
    ev.setdefault("pc", pc or me())
    ev.setdefault("user", usr or user())
    with open(log_path(store, pc, usr), "a", encoding="utf-8", newline="") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return ev


def current_import(store, events=None):
    """最近一次导入（base 文件还在的）；没导入过 None"""
    for ev in reversed(read_events(store) if events is None else events):
        if ev.get("op") == "import" and os.path.isfile(os.path.join(store, "base", ev.get("base") or "")):
            return ev
    return None


# ------------------------------------------------------------------ 读一份 SCHEDA
def _txt(v):
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return str(v if v is not None else "").strip()


def _clean_desc(v):
    """品名：Excel 格子里的换行 / 制表符（openpyxl 读出来是 _x000B_ 这种，COSWELL 的品名里有）换成空格，多个空格并成一个"""
    s = re.sub(r"_x[0-9A-Fa-f]{4}_", " ", _txt(v))
    return re.sub(r"\s+", " ", s).strip()


def _err(v):
    return isinstance(v, str) and v.strip().upper().startswith(("#REF", "#VALUE", "#N/A", "#DIV", "#NAME", "#NUM"))


def _num(v):
    if _err(v):
        return None
    return SO._num(v)


def _rows(ws, cols, hdr):
    """一页的商品行 → [(行号, {字段: 原值}, 整行原值)]（和 store_orders._read_items 同样的认法：没条码没编号的行要像商品才算）"""
    out = []
    keys = ("code", "ean", "sup_code", "desc", "pack", "price")
    for r_idx, row in enumerate(ws.iter_rows(min_row=hdr + 1, values_only=True), hdr + 1):
        vals = {k: (row[cols[k] - 1] if cols.get(k) and cols[k] - 1 < len(row) else None) for k in keys}
        code, ean = _txt(vals["code"]), _txt(vals["ean"])
        if _err(code):
            code = ""
        if _err(ean):
            ean = ""
        if not code and not ean and not SO.nobar_item(_txt(vals["desc"]), _txt(vals["sup_code"]), vals["pack"], vals["price"]):
            continue
        out.append((r_idx, vals, row))
    return out


def item_key(ean, code, sup_code, desc):
    """一个商品在这家供应商里的键：条码（没有用编号；都没有用货号 + 品名）+ 供应商货号（HENKEL 同一条码几种包装，货号不一样）"""
    e = SO._ean_key(ean)
    base = e or ("#" + code if code else "~" + re.sub(r"\s+", " ", str(desc or "")).strip().upper())
    return base + "|" + str(sup_code or "").strip().upper()


def _anagrafica(ws):
    """ANAGRAFICA 页：[(标签, 值)]（B 列标签、后面第一个有字的格子；分组标题 A 列不要）"""
    out = []
    if ws is None:
        return out
    for r in ws.iter_rows(min_row=1, max_row=60, max_col=6, values_only=True):
        label = re.sub(r"\s+", " ", str(r[1] if len(r) > 1 and r[1] is not None else "")).strip().rstrip(":").strip()
        if not label:
            continue
        vals = [v for v in r[2:6] if v not in (None, "") and str(v).strip()]
        val = vals[0] if vals else ""
        if hasattr(val, "isoformat"):
            val = val.isoformat()[:10]
        out.append([label, _txt(val) if not isinstance(val, str) else re.sub(r"[ \t]+", " ", val).strip()])
    return out


# ------------------------------------------------------------------ 原表（SCHEDA 商品页原来的列）
# 2026-12-10 用户：品牌供应商 Griglia 也要和原文件一样（像 DETERSIVO 的「原表」）。96 份 SCHEDA 里 94 份是这 11 列
# （第 4 行合并写 DETTAGLIO ORDINE，第 5 行表头）；CENTURY 多一列空表头，JAVYK 后面还有 36 列 → 每家照自己的列读。
STD_HEAD = ("NO.", "Immagine", "Cod.Art.", "Codice Fornitore", "Codice EAN", "Descrizione Prodotto", "PZ*COLLI",
            "Colli", "Qtà Ordine", "PREZZO NETTO", "IMPORTO")
STD_GROUP = "DETTAGLIO ORDINE"
_STD_FIELD = {2: "code", 3: "sup_code", 4: "ean", 5: "desc", 6: "pack", 9: "price"}
_LAYOUT_FIELDS = ("code", "sup_code", "ean", "desc", "pack", "price")


def head_key(name, letter=""):
    """原表一列的键（跨供应商认同一列）：表头大写、空格并一个；表头空着用列字母"""
    k = re.sub(r"\s+", " ", str(name or "")).strip().upper()
    return k or ("#" + letter)


def _col_letter(c):
    from openpyxl.utils import get_column_letter
    return get_column_letter(c)


def _is_img(name):
    n = head_key(name)
    return n.startswith(("IMMAGINE", "FOTO", "IMMAGINI", "IMAGE"))


def std_layout():
    """导入时还没记原表的列（12-10 以前导入的）：照标准 SCHEDA 的 11 列"""
    cols = []
    for j, n in enumerate(STD_HEAD):
        cols.append({"name": n, "key": head_key(n), "letter": _col_letter(j + 1), "group": STD_GROUP,
                     "f": _STD_FIELD.get(j), "fmt": "money" if n in ("PREZZO NETTO", "IMPORTO") else "",
                     "img": j == 1})
    return {"cols": cols, "std": True}


def _layout(ws, hdr, known):
    """
    一页的原表列：[{name, key, letter, group, f, fmt, img}]（照 Excel 从左到右）。
    group = 表头上一行的分组（合并格只有第一格有字 → 往右带到下一个分组）；f = 程序认得的字段（能改的）；
    fmt = money（第一行商品的数字格式里有 €）
    """
    rows = list(ws.iter_rows(min_row=max(1, hdr - 1), max_row=hdr + 1))
    if hdr == 1:
        rows = [()] + rows
    above, head = rows[0] if rows else (), rows[1] if len(rows) > 1 else ()
    first = rows[2] if len(rows) > 2 else ()
    names = [getattr(c, "value", None) for c in head]
    last = max([j + 1 for j, v in enumerate(names) if v not in (None, "") and str(v).strip()] +
               [c for f, c in known.items() if f in _LAYOUT_FIELDS] + [0])
    field_at = {c: f for f, c in known.items() if f in _LAYOUT_FIELDS}
    cols, g = [], ""
    for j in range(last):
        a = getattr(above[j], "value", None) if j < len(above) else None
        if a not in (None, "") and str(a).strip():
            g = re.sub(r"\s+", " ", str(a)).strip()
        n = names[j] if j < len(names) else None
        name = re.sub(r"\s+", " ", str(n)).strip() if n not in (None, "") else ""
        fmt = str(getattr(first[j], "number_format", "") or "") if j < len(first) else ""
        letter = _col_letter(j + 1)
        f = field_at.get(j + 1)
        # 金额格式只认件价和程序不认得的列（GLOBO 把 PZ*COLLI 也设成了欧元格式：箱规永远按数量显示）
        money = f == "price" or ("€" in fmt and f is None)
        pct = f is None and not money and "%" in fmt.replace('"%"', "")
        cols.append({"name": name, "key": head_key(name, letter), "letter": letter, "group": g,
                     "f": f, "fmt": "money" if money else ("pct" if pct else ""), "img": _is_img(name)})
    return {"cols": cols}


def _remap(page, main):
    """别的商品页（门店采购 SAIS 分三页）的列 → 读商品那一页的第几列（按表头认）；一样就 None"""
    pk, mk = [c["key"] for c in page["cols"]], [c["key"] for c in main["cols"]]
    if pk == mk:
        return None
    at = {k: j for j, k in enumerate(pk)}
    return [at.get(k) for k in mk]


def _cellv(v):
    """原表格子的值存进 JSON：日期写成 2026-12-10，文字去掉两头空格"""
    if v is None:
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat()[:10]
    if isinstance(v, str):
        v = re.sub(r"_x[0-9A-Fa-f]{4}_", " ", v).strip()
        return v or None
    if isinstance(v, (int, float)):
        return v
    return str(v)


def _raw(row, lay, pmap=None):
    """一行商品在原表里程序不认得的那些格子（NO.、Colli、Qtà、IMPORTO、JAVYK 后面那些列）；认得的字段 / 图片列不存"""
    out = []
    for j, c in enumerate(lay["cols"]):
        src = j if pmap is None else pmap[j]
        if c["f"] or c["img"] or src is None or src >= len(row):
            out.append(None)
            continue
        out.append(_cellv(row[src]))
    while out and out[-1] is None:
        out.pop()
    return out


def layout(sup):
    return (sup or {}).get("layout") or std_layout()


def cell_value(sup, it, j, val=None):
    """原表第 j 列这个商品的值：程序认得的字段用程序里的（改过的就是改后的；val(it, f) 给就用它取，例如没保存的改动）"""
    c = layout(sup)["cols"][j]
    if c["img"]:
        return None
    if c["f"]:
        return val(it, c["f"]) if val else it.get(c["f"])
    if layout(sup).get("std") and j == 0:
        return None
    raw = it.get("raw") or ()
    return raw[j] if j < len(raw) else None


def cell_text(c, v):
    """原表格子给人看：金额列照 SCHEDA 的「#,##0.00 €」两位小数（存的数不变；件价更多位小数界面在鼠标提示里写全）；
    整数不带 .0"""
    if v in (None, ""):
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        if c.get("fmt") == "money" or c.get("f") == "price":
            return "{:,.2f} €".format(float(v))
        if c.get("fmt") == "pct":                     # 百分比格式（JAVYK 的 Mrg%：0.3767 → 37.67%）
            return ("%.2f" % (float(v) * 100)).rstrip("0").rstrip(".") + "%"
        if float(v) == int(v):
            return str(int(v))
        return ("%.4f" % v).rstrip("0").rstrip(".")
    return str(v)


def sheet(book, sid):
    """一家供应商的原表（MCP / 导出用）：{name, file, page, heads: [(列字母, 表头, 分组)], rows: [[格子文字…]]}"""
    s = book.by_id.get(sid)
    if s is None:
        raise KeyError(sid)
    lay = layout(s)
    rows = []
    for it in s["items"]:
        rows.append([cell_text(c, cell_value(s, it, j)) for j, c in enumerate(lay["cols"])])
    return {"name": s["name"], "file": s.get("file"), "page": s.get("main"), "std": bool(lay.get("std")),
            "heads": [(c["letter"], c["name"], c["group"]) for c in lay["cols"]], "rows": rows}


def read_scheda(path, kind="central", day=""):
    """
    一份 SCHEDA → 一家供应商：
    {"id", "name", "company", "kind", "day", "file", "size", "mtime", "anagrafica": [[标签, 值]], "moq": {...},
     "pages": [商品页名], "main": 读商品的那一页, "header": {页: [表头行, {字段: 列}]},
     "items": [{"k", "code", "ean", "sup_code", "desc", "pack", "price", "rows": {页: 行号}}], "issues": [...]}
    商品按第一页（总仓：FOIANO 那几页的第一页；门店：GRIGLIA 几页）读；其他门店页 / 汇总页（GRIGLIA PER TUTTI PDV）只拿来核对。
    读不了抛 ValueError（说明写清楚哪里不对）。
    """
    from openpyxl import load_workbook
    st = os.stat(path)
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        name = SO.supplier_short_name(path)
        sup = {"id": kind + ":" + name.upper(), "name": name, "company": "", "kind": kind, "day": day,
               "file": os.path.basename(path), "path": path, "size": st.st_size, "mtime": st.st_mtime,
               "anagrafica": [], "moq": {}, "pages": [], "main": "", "header": {}, "items": [], "issues": []}
        titles = {ws.title.strip().upper(): ws.title for ws in wb.worksheets}
        ana = next((ws for ws in wb.worksheets if "ANAGRAFICA" in ws.title.upper()), None)
        sup["anagrafica"] = _anagrafica(ana)
        m = SO.read_moq(ana, name)
        sup["company"] = m.get("company") or ""
        sup["moq"] = m
        stores = [titles[s] for s in STORE_SHEETS if s in titles]
        grids = [t for k, t in titles.items() if k.startswith("GRIGLIA") and "TUTTI" not in k]
        summary = next((t for k, t in titles.items() if "TUTTI" in k), None)
        if stores:
            pages, others = [stores[0]], stores[1:] + ([summary] if summary else [])
        elif grids:
            pages, others = grids, []                # 门店采购：几页 GRIGLIA 都是商品（SAIS 分三页）
        else:
            raise ValueError("没有门店页（FOIANO …），也没有 GRIGLIA 页")
        heads = {}
        for t in pages + others:
            cols, hdr = SO._find_header(wb[t])
            if hdr:
                heads[t] = (hdr, cols)
        if pages[0] not in heads:
            raise ValueError("%s 页没有找到表头（Cod.Art. / Codice EAN / Colli）" % pages[0])
        sup["pages"], sup["main"] = pages, pages[0]
        sup["header"] = {t: [h, c] for t, (h, c) in heads.items()}
        sup["layout"] = _layout(wb[pages[0]], heads[pages[0]][0], heads[pages[0]][1])
        seen = Counter()
        raw_pack = {}
        for t in pages:
            if t not in heads:
                sup["issues"].append({"kind": "unread", "text": "%s 页没有找到表头，这一页没读" % t})
                continue
            hdr, cols = heads[t]
            pmap = _remap(_layout(wb[t], hdr, cols), sup["layout"])
            for r, v, row in _rows(wb[t], cols, hdr):
                code, ean, sc = _txt(v["code"]), _txt(v["ean"]), _txt(v["sup_code"])
                code, ean = ("" if _err(code) else code), ("" if _err(ean) else ean)
                desc = _clean_desc(v["desc"])
                k = item_key(ean, code, sc, desc)
                seen[k] += 1
                if seen[k] > 1:
                    k = "%s~%d" % (k, seen[k])
                pack, price = _num(v["pack"]), _num(v["price"])
                it = {"k": k, "code": code, "ean": ean, "sup_code": sc, "desc": desc,
                      "pack": pack if pack and pack > 0 else None, "price": price if price and price > 0 else None,
                      "rows": {t: r}}
                raw = _raw(row, sup["layout"], pmap)
                if raw:
                    it["raw"] = raw
                raw_pack[k] = v["pack"]
                sup["items"].append(it)
        # 其他门店页 / 汇总页：按同一个键对上，件价 / 箱规 / 品名不一样、少了商品 → 记下来（不改，只提醒）
        by_k = {it["k"]: it for it in sup["items"]}
        diff = defaultdict(list)                   # 商品键 → [说明]
        for t in others:
            if t not in heads:
                if t != summary:
                    sup["issues"].append({"kind": "sheets", "text": "%s 页没有找到表头，没核对" % t})
                continue
            hdr, cols = heads[t]
            got, cnt = set(), Counter()
            for r, v, _row in _rows(wb[t], cols, hdr):
                code, ean, sc = _txt(v["code"]), _txt(v["ean"]), _txt(v["sup_code"])
                desc = _clean_desc(v["desc"])
                k = item_key("" if _err(ean) else ean, "" if _err(code) else code, sc, desc)
                cnt[k] += 1
                if cnt[k] > 1:
                    k = "%s~%d" % (k, cnt[k])
                it = by_k.get(k)
                if it is None:
                    diff[k].append("%s 页多了这个商品（%s）" % (t, desc[:40]))
                    continue
                got.add(k)
                it["rows"][t] = r
                pr, pk = _num(v["price"]), _num(v["pack"])
                if _err(v["price"]) or _err(v["pack"]):
                    continue                         # VARTA 汇总页整列 #REF!：不当成价格不一样
                if (pr or 0) and abs((pr or 0) - (it["price"] or 0)) > 1e-6:
                    diff[k].append("%s 页件价 %s（%s 页 %s）" % (t, _money(pr), sup["main"], _money(it["price"])))
                if (pk or 0) and (pk or 0) != (it["pack"] or 0):
                    diff[k].append("%s 页箱规 %s（%s 页 %s）" % (t, _n(pk), sup["main"], _n(it["pack"])))
            for k in by_k:
                if k not in got:
                    diff[k].append("%s 页没有这个商品" % t)
        for k, texts in diff.items():
            it = by_k.get(k)
            sup["issues"].append({"kind": "sheets", "k": k if it else None,
                                  "ean": it["ean"] if it else "", "desc": it["desc"] if it else "",
                                  "text": "；".join(texts[:6]) + ("…" if len(texts) > 6 else "")})
        # 一家供应商里的检查
        eans = Counter(SO._ean_key(it["ean"]) for it in sup["items"] if SO._ean_key(it["ean"]))
        for it in sup["items"]:
            base = {"k": it["k"], "ean": it["ean"], "desc": it["desc"]}
            e = SO._ean_key(it["ean"])
            if e and eans[e] > 1:
                sup["issues"].append(dict(base, kind="dup", text="条码 %s 在这家有 %d 行（箱规 / 货号可能不一样）" % (it["ean"], eans[e])))
            if not e:
                sup["issues"].append(dict(base, kind="noean", text="没有条码（编号 %s，货号 %s）" % (it["code"] or "—", it["sup_code"] or "—")))
            if it["price"] is None:
                sup["issues"].append(dict(base, kind="noprice", text="件价是空的或者 0"))
            elif it["price"] < ODD_PRICE:
                sup["issues"].append(dict(base, kind="oddprice", text="件价 %s" % _money(it["price"])))
            if it["pack"] is None:
                sup["issues"].append(dict(base, kind="nopack", text="箱规是空的（原表写的：%s）" % (_txt(raw_pack.get(it["k"])) or "空")))
            elif it["pack"] > BIG_PACK:
                sup["issues"].append(dict(base, kind="bigpack", text="一箱 %s 件" % _n(it["pack"])))
        return sup
    finally:
        wb.close()


def _money(v):
    return "—" if v in (None, "") else "€%s" % ("%.4f" % v).rstrip("0").rstrip(".")


def _n(v):
    if v in (None, ""):
        return "—"
    return str(int(v)) if float(v) == int(v) else ("%g" % v)


# ------------------------------------------------------------------ 导入全部
def _skip_reason(path):
    n = os.path.basename(path)
    if "备份" in n or re.search(r"\bBACKUP\b|_BAK\b", n, re.I):
        return "备份文件"
    return ""


def read_all(srcs, progress=None, cancel=None):
    """
    srcs = [(种类, 星期, 路径)] → {"suppliers": [...], "issues": [跨供应商 / 文件级的], "files": n}
    progress(i, n, 文件名)；cancel() 返回 True 就停（抛 RuntimeError）
    """
    sups, issues = [], []
    ids = {}
    n = len(srcs)
    for i, (kind, day, p) in enumerate(srcs):
        if cancel and cancel():
            raise RuntimeError("已取消")
        if progress:
            progress(i, n, os.path.basename(p))
        why = _skip_reason(p)
        if why:
            issues.append({"kind": "skipped", "file": os.path.basename(p), "sup": SO.supplier_short_name(p),
                           "text": "%s：%s" % (why, os.path.basename(p))})
            continue
        try:
            s = read_scheda(p, kind, day)
        except Exception as e:                       # 一个文件坏了不影响别的
            issues.append({"kind": "unread", "file": os.path.basename(p), "sup": SO.supplier_short_name(p),
                           "text": "%s：%s" % (os.path.basename(p), e)})
            continue
        if s["id"] in ids:
            issues.append({"kind": "skipped", "file": s["file"], "sup": s["name"],
                           "text": "同一家供应商的第二份文件（用的是 %s）：%s" % (ids[s["id"]], s["file"])})
            continue
        ids[s["id"]] = s["file"]
        sups.append(s)
    if progress:
        progress(n, n, "")
    _mark_multi(sups)
    return {"suppliers": sups, "issues": issues, "files": n}


def _mark_multi(sups):
    """两家供应商都有的条码：每一行标「两家供应商都有」（先去掉以前标的）"""
    for s in sups:
        s["issues"] = [x for x in s.get("issues") or [] if x.get("kind") != "multi"]
    where = defaultdict(set)
    for s in sups:
        for it in s["items"]:
            e = SO._ean_key(it["ean"])
            if e:
                where[e].add(s["name"])
    for s in sups:
        for it in s["items"]:
            e = SO._ean_key(it["ean"])
            if e and len(where[e]) > 1:
                s["issues"].append({"kind": "multi", "k": it["k"], "ean": it["ean"], "desc": it["desc"],
                                    "text": "也在 %s" % "、".join(sorted(where[e] - {s["name"]}))})


def save_import(settings_or_store, snap, pc=None, usr=None, now=None):
    """存一份导入（base\\suppliers_<时间>_<电脑>.json.gz）+ 写一条 import 记录；返回记录"""
    store = settings_or_store if isinstance(settings_or_store, str) else store_dir(settings_or_store)
    if not store:
        raise ValueError("找不到总仓采购 / 门店采购的 SCHEDA 文件夹，先在设置里选好")
    now = now or datetime.now()
    pc = pc or me()
    os.makedirs(os.path.join(store, "base"), exist_ok=True)
    name = "suppliers_%s_%s.json.gz" % (now.strftime("%Y%m%d_%H%M%S"), pc)
    data = dict(snap, format=FORMAT, t=now.isoformat(timespec="seconds"))
    tmp = os.path.join(store, "base", name + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(store, "base", name))
    sups = snap.get("suppliers") or []
    return add_event(store, {"op": "import", "base": name, "suppliers": len(sups),
                             "items": sum(len(s["items"]) for s in sups)}, pc=pc, usr=usr, now=now)


def load_base(store, ev):
    with gzip.open(os.path.join(store, "base", ev["base"]), "rt", encoding="utf-8") as f:
        return json.load(f)


# ------------------------------------------------------------------ 程序里的样子
class Book:
    """
    导入的那一份 + 程序里的改动（第 2 步）：suppliers / items（拍平，每个带 sup）/ 检查。
    items 里的值是套上改动以后的；改过的商品 it["orig"] = {字段: 导入时的值}，it["hist"] = [改动]（价格历史用）
    """

    def __init__(self, snap, imp=None, events=None, store=""):
        self.imp = imp or {}
        self.store = store
        self.snap = snap or {}
        self.suppliers = list(self.snap.get("suppliers") or [])
        self.file_issues = list(self.snap.get("issues") or [])
        self.by_id = {s["id"]: s for s in self.suppliers}
        self.items = []
        self.by_key = {}
        for s in self.suppliers:
            marks = defaultdict(list)
            for x in s.get("issues") or []:
                if x.get("k"):
                    marks[x["k"]].append(x["kind"])
            for it in s["items"]:
                it["sup"] = s["id"]
                it["marks"] = sorted(set(marks.get(it["k"]) or []), key=[k for k, _, _ in ISSUES].index)
                self.items.append(it)
                self.by_key[(s["id"], it["k"])] = it
        self.events = []
        self.stale = []              # 导入以前在程序里改的、SCHEDA 里又被改成别的值：照 SCHEDA（列给人看）
        self.apply_events(events or [])

    # ---------------------------------------------------------------- 改动（第 2 步）
    def apply_events(self, events):
        """
        套上改动记录（所有电脑的，按时间）：edit / add / sup，被 undo 的不算。
        导入以后改的：照套。导入以前改的（还没写回 SCHEDA 就又导入了一次）：这一格导入的值还是「改前」→ 照套（程序改的还在）；
        已经是「改后」→ SCHEDA 里已经有了；是别的值 → SCHEDA 后来又被人改了，照 SCHEDA，记进 self.stale 给人看
        """
        evs = sorted(events, key=lambda e: e.get("t") or "")
        undone = {e.get("target") for e in evs if e.get("op") == "undo"}
        imp_t = self.imp.get("t") or ""
        for e in evs:
            op = e.get("op")
            if op not in ("edit", "add", "sup") or e.get("batch") in undone or e.get("id") in undone:
                continue
            old_import = bool(imp_t) and (e.get("t") or "") < imp_t
            if op == "add":
                self._apply_add(e, old_import)
            elif op == "edit":
                self._apply_edit(e, old_import)
            else:
                self._apply_sup(e, old_import)
            self.events.append(e)

    def _apply_edit(self, e, old_import):
        it = self.by_key.get((e.get("sid"), e.get("k")))
        if it is None:
            return
        for ch in e.get("ch") or ():
            f = ch.get("f")
            if f not in FIELDS:
                continue
            cur = it.get(f)
            if old_import and not same(cur, ch.get("old")):
                if not same(cur, ch.get("new")):
                    self.stale.append({"ev": e, "item": it, "f": f, "now": cur, "new": ch.get("new")})
                continue
            it.setdefault("orig", {}).setdefault(f, cur)
            it[f] = ch.get("new")
            it.setdefault("hist", []).append({"t": e.get("t"), "eff": e.get("eff"), "f": f, "old": ch.get("old"),
                                              "new": ch.get("new"), "who": e.get("user") or "", "pc": e.get("pc") or "",
                                              "why": e.get("why") or "", "batch": e.get("batch"), "id": e.get("id")})
            if same(it[f], it["orig"][f]):
                it["orig"].pop(f, None)

    def _apply_add(self, e, old_import):
        s = self.by_id.get(e.get("sid"))
        v = e.get("item") or {}
        if s is None or not v.get("k") or (s["id"], v["k"]) in self.by_key:
            return                                  # 已经有了（重新导入以后 SCHEDA 里已经有这个商品）
        it = {f: v.get(f) for f in FIELDS}
        it.update({"k": v["k"], "rows": {}, "sup": s["id"], "marks": [], "added": True,
                   "hist": [{"t": e.get("t"), "eff": e.get("eff"), "f": "add", "old": None, "new": v.get("desc"),
                             "who": e.get("user") or "", "pc": e.get("pc") or "", "why": e.get("why") or "",
                             "batch": e.get("batch"), "id": e.get("id")}]})
        s["items"].append(it)
        self.items.append(it)
        self.by_key[(s["id"], it["k"])] = it

    def _apply_sup(self, e, old_import):
        s = self.by_id.get(e.get("sid"))
        if s is None:
            return
        ana = s.setdefault("anagrafica", [])
        for ch in e.get("ch") or ():
            label = ch.get("f")
            row = next((r for r in ana if r[0] == label), None)
            cur = row[1] if row else ""
            if old_import and not same(cur, ch.get("old")):
                continue
            if row is None:
                ana.append([label, ch.get("new") or ""])
            else:
                row[1] = ch.get("new") or ""
            s.setdefault("ana_orig", {}).setdefault(label, cur)

    def changed(self, it):
        """这个商品程序里改过、还没写回 SCHEDA 的字段（导入时的值）"""
        return it.get("orig") or {}

    def pending_count(self):
        """程序里改了、还没写回 SCHEDA 的商品数"""
        return sum(1 for it in self.items if it.get("orig") or it.get("added"))

    def history(self, sid=None, k=None):
        """改动记录（新的在前）：[{t, eff, sid, k, desc, f, old, new, who, why, batch, id, undone}]，包括撤销了的"""
        out = []
        evs = read_events(self.store) if self.store else list(self.events)
        undone = {e.get("target") for e in evs if e.get("op") == "undo"}
        for e in evs:
            op = e.get("op")
            if op not in ("edit", "add", "sup"):
                continue
            if sid and e.get("sid") != sid:
                continue
            if k and e.get("k") != k and (e.get("item") or {}).get("k") != k:
                continue
            it = self.by_key.get((e.get("sid"), e.get("k") or (e.get("item") or {}).get("k")))
            base = {"t": e.get("t"), "eff": e.get("eff"), "sid": e.get("sid"), "who": e.get("user") or "",
                    "pc": e.get("pc") or "", "why": e.get("why") or "", "batch": e.get("batch"), "id": e.get("id"),
                    "undone": e.get("batch") in undone or e.get("id") in undone,
                    "k": e.get("k") or (e.get("item") or {}).get("k"),
                    "desc": (it or {}).get("desc") or (e.get("item") or {}).get("desc") or e.get("desc") or "",
                    "ean": (it or {}).get("ean") or (e.get("item") or {}).get("ean") or ""}
            if op == "add":
                out.append(dict(base, f="add", old=None, new=(e.get("item") or {}).get("price")))
            else:
                for ch in e.get("ch") or ():
                    out.append(dict(base, f=("sup:" if op == "sup" else "") + str(ch.get("f")), old=ch.get("old"),
                                    new=ch.get("new")))
        out.sort(key=lambda x: x["t"] or "", reverse=True)
        return out

    @property
    def when(self):
        return (self.imp.get("t") or self.snap.get("t") or "")[:16].replace("T", " ")

    def issues(self):
        """全部检查：[{kind, sup(名字), text, ean, desc, k}]，文件级的在前"""
        out = [dict(x, sup=x.get("sup") or "") for x in self.file_issues]
        for s in self.suppliers:
            for x in s.get("issues") or []:
                out.append(dict(x, sup=s["name"], sid=s["id"]))
        return out

    def issue_counts(self):
        return Counter(x["kind"] for x in self.issues())

    def warn_count(self):
        c = self.issue_counts()
        return sum(c[k] for k in ISSUE_WARN)

    def sup_warns(self, sid):
        s = self.by_id.get(sid) or {}
        return sum(1 for x in s.get("issues") or [] if x["kind"] in ISSUE_WARN)

    def changed_files(self, srcs=None, settings=None):
        """导入以后 SCHEDA 改过 / 新加 / 不见了的文件：[(说明, 文件名)]（按大小 + 修改时间看，不打开文件）"""
        srcs = sources(settings) if srcs is None else srcs
        known = {os.path.normcase(s["path"]): s for s in self.suppliers}
        skipped = {x.get("file") for x in self.file_issues}
        out, seen = [], set()
        for kind, day, p in srcs:
            key = os.path.normcase(p)
            seen.add(key)
            s = known.get(key)
            if s is None:
                if os.path.basename(p) not in skipped:
                    out.append(("新加的", os.path.basename(p)))
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_size != s.get("size") or abs(st.st_mtime - (s.get("mtime") or 0)) > 2:
                out.append(("改过的", os.path.basename(p)))
        for key, s in known.items():
            if key not in seen:
                out.append(("不见了的", s["file"]))
        return out


def load(settings=None, store=None):
    """读最近一次导入 → Book；没导入过 None"""
    store = store or store_dir(settings)
    if not store:
        return None
    ev = current_import(store)
    if not ev:
        return None
    return Book(load_base(store, ev), ev, read_events(store), store)


def import_all(settings, progress=None, cancel=None, pc=None, usr=None, now=None):
    """读全部 SCHEDA → 存一份 → Book（界面在后台线程里调）"""
    srcs = sources(settings)
    if not srcs:
        raise ValueError("总仓采购 / 门店采购文件夹里没有找到 SCHEDA（设置里的文件夹对吗？）")
    snap = read_all(srcs, progress, cancel)
    store = store_dir(settings)
    ev = save_import(store, snap, pc=pc, usr=usr, now=now)
    return Book(load_base(store, ev), ev, read_events(store), store)


# ================================================================== 第 2 步：在程序里改（2026-12-05）
# 改动记录（每台电脑自己的 log_*.jsonl，只加不改）：
#   {"op": "edit", "id", "batch", "sid", "k", "ch": [{"f", "old", "new"}], "eff": 生效日期, "why": 怎么改的}
#   {"op": "add",  "id", "batch", "sid", "item": {k, desc, ean, code, sup_code, pack, price}, "eff", "why"}
#   {"op": "sup",  "id", "batch", "sid", "ch": [{"f": ANAGRAFICA 标签, "old", "new"}]}
#   {"op": "undo", "target": batch}         一次保存（一个 batch）一起撤销
# 程序里改的要等第 3 步「更新 SCHEDA」才写进 Excel；现在订货还是照 SCHEDA。
FIELDS = ("desc", "ean", "code", "sup_code", "pack", "price")
FIELD_TEXT = {"desc": "品名", "ean": "条码", "code": "Cod.Art.", "sup_code": "供应商货号", "pack": "箱规", "price": "件价",
              "add": "新加商品"}
NUM_FIELDS = ("pack", "price")
PCT_WARN = 0.30          # 件价 / 箱规一次变这么多：黄色，要确认（和 DETERSIVO Griglia 一样）
FAR = 3.0                # 和别的供应商同一条码的件价差这么多倍：黄色
MANY = 20                # 一次改这么多个商品：确认窗口写清楚改哪家、几个、平均涨跌


def new_id():
    import uuid
    return uuid.uuid4().hex[:12]


def same(a, b):
    """两个值算不算一样：数字差 < 0.00005；文字去掉前后空格；None 和空一样"""
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b)) < 5e-5
    return str(a if a is not None else "").strip() == str(b if b is not None else "").strip()


def parse_value(f, v):
    """输入的值 → 存的值；数字列认 1,50 / €1.50 / 1.234,5；不是数字抛 ValueError（说明写清楚）"""
    if f in NUM_FIELDS:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            n = float(v)
        else:
            t = str(v or "").strip().replace("€", "").replace(" ", "")
            if not t:
                return None
            if f == "pack" and re.fullmatch(r"\d{1,3}(,\d{3})+", t):        # 1,000（表格里显示的千位）
                t = t.replace(",", "")
            elif "," in t and "." in t:
                t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
            else:
                t = t.replace(",", ".")
            try:
                n = float(t)
            except ValueError:
                raise ValueError("%s「%s」不是数字" % (FIELD_TEXT[f], v))
        n = round(n, 4) if f == "price" else n
        return int(n) if f == "pack" and n == int(n) else n
    t = str(v if v is not None else "").strip()
    if f == "ean":
        t = t.replace(" ", "")
        if t.endswith(".0") and t[:-2].isdigit():
            t = t[:-2]
    return re.sub(r"\s+", " ", t) if f == "desc" else t


def valid_ean(e):
    """条码对不对：8 / 12 / 13 / 14 位数字、最后一位校验位对"""
    e = str(e or "").strip()
    if not e.isdigit() or len(e) not in (8, 12, 13, 14):
        return False
    digits = [int(d) for d in e]
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits[:-1])))
    return (10 - total % 10) % 10 == digits[-1]


def eur(v):
    """件价显示：至少两位小数，最多四位（€0.90、€1.2345）"""
    if v is None:
        return "—"
    t = "%.4f" % float(v)
    t = t.rstrip("0")
    if len(t.split(".")[1]) < 2:
        t = "%.2f" % float(v)
    return "€" + t


def _label(it):
    return "%s（%s）" % ((it.get("desc") or "")[:40], it.get("ean") or it.get("code") or it.get("sup_code") or "—")


def check(book, changes, adds=()):
    """
    改之前的合理性检查（用户 11-22「如果这个数错了十倍、一百倍，程序会不会照样把订单发出去」）。
    changes = [(商品, 字段, 新值)]，adds = [(供应商 id, 新商品 dict)] → (红：不让存, 黄：列出来确认)，都是一行一句话
    """
    red, yellow = [], []
    by_ean = defaultdict(list)                     # 别的供应商同一条码的件价
    for it in book.items:
        e = SO._ean_key(it.get("ean"))
        if e and it.get("price"):
            by_ean[e].append((it["sup"], it["price"]))
    new_vals = defaultdict(dict)
    for it, f, v in changes:
        new_vals[id(it)][f] = v
    rows = [(it, new_vals[id(it)]) for it in {id(i): i for i, _f, _v in changes}.values()]
    rows += [({"sup": sid, "k": a.get("k"), "desc": a.get("desc"), "ean": a.get("ean"), "new": True}, dict(a))
             for sid, a in adds]
    for it, nv in rows:
        name = _label(dict(it, **{k: v for k, v in nv.items() if k in ("desc", "ean")}))
        cur = lambda f: nv[f] if f in nv else it.get(f)
        if "desc" in nv and not cur("desc"):
            red.append("%s：品名不能是空的" % name)
        if "price" in nv or it.get("new"):
            p, old = cur("price"), (None if it.get("new") else it.get("price"))
            if p is None or p <= 0:
                red.append("%s：件价要大于 0" % name)
            else:
                if p < ODD_PRICE:
                    yellow.append("%s：件价 %s，低于 €0.05" % (name, eur(p)))
                if old and abs(p - old) / old >= PCT_WARN:
                    yellow.append("%s：件价 %s → %s（%+.0f%%）" % (name, eur(old), eur(p), (p - old) / old * 100))
                e = SO._ean_key(cur("ean"))
                others = [(sid, op) for sid, op in by_ean.get(e, []) if sid != it["sup"]] if e else []
                for sid, op in others:
                    if max(p, op) / min(p, op) >= FAR:
                        yellow.append("%s：件价 %s，%s 同一条码 %s（差 %.0f 倍）" % (
                            name, eur(p), (book.by_id.get(sid) or {}).get("name", sid), eur(op), max(p, op) / min(p, op)))
                        break
        if "pack" in nv or it.get("new"):
            k, old = cur("pack"), (None if it.get("new") else it.get("pack"))
            if k is None or k <= 0:
                red.append("%s：箱规要大于 0" % name)
            else:
                if k != int(k):
                    yellow.append("%s：箱规 %s 不是整数" % (name, _n(k)))
                if k > BIG_PACK:
                    yellow.append("%s：一箱 %s 件" % (name, _n(k)))
                if old and abs(k - old) / old >= PCT_WARN:
                    yellow.append("%s：箱规 %s → %s" % (name, _n(old), _n(k)))
        if "ean" in nv or (it.get("new") and cur("ean")):
            e = str(cur("ean") or "").strip()
            if e and not (e.isdigit() and len(e) in (8, 12, 13, 14)):
                red.append("%s：条码 %s 不对（要 8 / 12 / 13 / 14 位数字）" % (name, e))
            elif e and not valid_ean(e):
                yellow.append("%s：条码 %s 最后一位校验位不对，可能抄错了" % (name, e))
            if e:
                s = book.by_id.get(it["sup"]) or {}
                sc = str(cur("sup_code") or "").strip().upper()
                for o in s.get("items") or ():
                    if o is not it and o.get("k") != it.get("k") and SO._ean_key(o.get("ean")) == SO._ean_key(e) \
                            and str(o.get("sup_code") or "").strip().upper() == sc:
                        red.append("%s：这家供应商已经有条码 %s、货号一样的商品（%s）" % (name, e, (o.get("desc") or "")[:30]))
                        break
    return red, yellow


def make_events(book, changes, adds=(), why="", eff=None):
    """改动 → 记录（一个商品一条 edit，同一次保存同一个 batch）；只留真改了的；返回 (记录, batch)"""
    batch = new_id()
    eff = eff or datetime.now().strftime("%Y-%m-%d")
    per = {}
    for it, f, v in changes:
        if same(it.get(f), v):
            continue
        e = per.get(id(it))
        if e is None:
            e = per[id(it)] = {"op": "edit", "id": new_id(), "batch": batch, "sid": it["sup"], "k": it["k"],
                               "desc": it.get("desc") or "", "ch": [], "eff": eff, "why": why}
        e["ch"] = [c for c in e["ch"] if c["f"] != f] + [{"f": f, "old": it.get(f), "new": v}]
    evs = list(per.values())
    for sid, a in adds:
        item = {f: a.get(f) for f in FIELDS}
        item["k"] = a.get("k") or item_key(item.get("ean"), item.get("code"), item.get("sup_code"), item.get("desc"))
        evs.append({"op": "add", "id": new_id(), "batch": batch, "sid": sid, "item": item, "eff": eff, "why": why})
    return evs, batch


def save_events(book, evs, pc=None, usr=None, now=None):
    """记录写进这台电脑的 log，再套到 book 上（不重读整份）；返回写进去的记录"""
    if not book.store:
        raise ValueError("还没导入过，不能改")
    out = []
    t = (now or datetime.now()).isoformat(timespec="seconds")
    for e in evs:
        out.append(add_event(book.store, dict(e, t=t), pc=pc, usr=usr))
    book.apply_events(out)
    return out


def undo(book, batch, pc=None, usr=None):
    """撤销一次保存（同一个 batch 的全部改动）；调用方要重新 load 一份 Book（从导入的那份重新套）"""
    return add_event(book.store, {"op": "undo", "target": batch}, pc=pc, usr=usr)


def batch_changes(items, field="price", mode="pct", value=0.0):
    """
    批量：件价 +x% / −x%（mode pct，value = 5 表示 +5%）/ 件价改成一个数（mode set）/ 箱规改成一个数（field pack, mode set）
    → [(商品, 字段, 新值)]
    """
    out = []
    for it in items:
        if field == "price" and mode == "pct":
            if not it.get("price"):
                continue
            out.append((it, "price", round(it["price"] * (1 + value / 100.0), 4)))
        else:
            out.append((it, field, parse_value(field, value)))
    return out


def summary(changes):
    """确认窗口那一句：几个商品、件价平均涨跌多少"""
    items = {id(it) for it, _f, _v in changes}
    pct = [(v - it["price"]) / it["price"] * 100 for it, f, v in changes if f == "price" and it.get("price") and v]
    return len(items), (sum(pct) / len(pct) if pct else None)


# ------------------------------------------------------------------ 供应商发来的价目表
PL_FIELDS = ("ean", "sup_code", "desc", "pack", "price")
PL_WORDS = {
    "ean": ("EAN", "BARCODE", "BAR CODE", "CODICE A BARRE", "CODICEABARRE", "GTIN", "CODICE EAN", "条码"),
    "sup_code": ("CODICE ARTICOLO", "COD. ART", "COD.ART", "CODICE FORNITORE", "CODICE PRODOTTO", "ARTICOLO", "CODICE",
                 "COD.", "CODE", "REF", "RIF", "SKU", "货号"),
    "desc": ("DESCRIZIONE", "DESCRIPTION", "PRODOTTO", "NOME", "ARTICOLO DESCRIZIONE", "品名"),
    "pack": ("PZ*COLLI", "PZ X COLLO", "PZ/CT", "PEZZI PER", "CONFEZIONE", "CONF.", "IMBALLO", "CARTONE", "COLLO", "PZ",
             "箱规"),
    "price": ("PREZZO NETTO", "NETTO", "PREZZO", "LISTINO", "COSTO", "PRICE", "€", "EURO", "件价"),
}


def _head_score(text, f):
    t = re.sub(r"\s+", " ", str(text or "")).strip().upper()
    if not t:
        return 0
    best = 0
    for i, w in enumerate(PL_WORDS[f]):
        if t == w:
            return 100 - i
        if w in t:
            best = max(best, 50 - i)
    if f == "sup_code" and ("EAN" in t or "BARRE" in t):
        return 0
    if f == "desc" and ("COD" in t):
        return 0
    return best


def read_pricelist(path, sheet=None):
    """
    供应商的价目表（Excel / CSV）→ {"sheets": [页名], "sheet", "rows": [[格子]], "header_row": 0 起, "heads": [表头],
    "cols": {字段: 列号（0 起）}}。表头自动认（前 30 行里匹配关键词最多的那行），认不出的列让人在窗口里选
    """
    ext = os.path.splitext(path)[1].lower()
    sheets, rows = [], []
    if ext == ".csv":
        import csv
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
            sample = f.read(4096)
            f.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
            except csv.Error:
                dialect = csv.excel
            rows = [list(r) for r in csv.reader(f, dialect)]
        sheets, sheet = ["CSV"], "CSV"
    elif ext == ".xls":
        import pandas as pd
        book = pd.read_excel(path, sheet_name=None, header=None, dtype=object)
        sheets = list(book)
        sheet = sheet if sheet in book else sheets[0]
        rows = [[None if (isinstance(v, float) and v != v) else v for v in r] for r in book[sheet].values.tolist()]
    else:
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            sheets = [ws.title for ws in wb.worksheets]
            if sheet not in sheets:
                # 默认：商品行最多的那一页
                sheet = max(sheets, key=lambda t: wb[t].max_row or 0)
            rows = [list(r) for r in wb[sheet].iter_rows(values_only=True)]
        finally:
            wb.close()
    while rows and not any(v not in (None, "") for v in rows[-1]):
        rows.pop()
    hdr, cols, best = 0, {}, -1
    for i, r in enumerate(rows[:30]):
        got = {}
        for f in PL_FIELDS:
            sc = [(_head_score(v, f), c) for c, v in enumerate(r)]
            sc = [x for x in sc if x[0] > 0]
            if sc:
                got[f] = max(sc)[1]
        # 同一列被两个字段认了：留分数高的
        used = {}
        for f, c in list(got.items()):
            if c in used:
                g = used[c]
                if _head_score(r[c], f) > _head_score(r[c], g):
                    del got[g]
                    used[c] = f
                else:
                    del got[f]
            else:
                used[c] = f
        score = len(got) + (2 if "price" in got else 0) + (1 if "ean" in got or "sup_code" in got else 0)
        if score > best:
            best, hdr, cols = score, i, got
    if "ean" not in cols:                       # 表头没写 EAN：看内容，8–14 位数字最多的那一列
        n_col = max((len(r) for r in rows[hdr + 1:hdr + 200]), default=0)
        counts = [sum(1 for r in rows[hdr + 1:hdr + 200] if c < len(r) and re.fullmatch(r"\d{8,14}", _txt(r[c])))
                  for c in range(n_col)]
        if counts and max(counts) >= 3:
            c = counts.index(max(counts))
            if c not in cols.values():
                cols["ean"] = c
    heads = [_txt(v) for v in (rows[hdr] if rows else [])]
    return {"sheets": sheets, "sheet": sheet, "rows": rows, "header_row": hdr, "heads": heads, "cols": cols}


def _code_key(v):
    t = re.sub(r"[\s.\-_/]", "", _txt(v)).upper()
    return t.lstrip("0") or t


PL_KINDS = (("up", "涨价"), ("down", "降价"), ("pack", "箱规变了"), ("new", "价目表里的新商品"),
            ("missing", "价目表里没有"), ("same", "一样"), ("unsure", "对不准"))
PL_TEXT = dict(PL_KINDS)


def match_pricelist(book, sid, pl, cols=None, box_price=False, discount=0.0):
    """
    价目表 ↔ 这家供应商的商品。先按条码对（同一条码几行时再看货号），对不上按供应商货号对。
    box_price：价目表写的是一箱的价格（÷ 箱规）；discount：价目表价格再打几折（% ，例如 10 = 减 10%）。
    → [{"kind", "it", "ean", "sup_code", "desc", "old_price", "new_price", "old_pack", "new_pack", "row"}]
    kind：up / down / pack / new / missing / same / unsure（一行对上我们好几个商品，不知道是哪个）
    """
    s = book.by_id[sid]
    cols = cols if cols is not None else pl["cols"]
    items = s["items"]
    by_ean, by_code = defaultdict(list), defaultdict(list)
    for it in items:
        e = SO._ean_key(it.get("ean"))
        if e:
            by_ean[e].append(it)
        c = _code_key(it.get("sup_code"))
        if c:
            by_code[c].append(it)
    out, hit = [], set()

    def g(r, f):
        c = cols.get(f)
        return r[c] if c is not None and c < len(r) else None
    for i, r in enumerate(pl["rows"][pl["header_row"] + 1:], pl["header_row"] + 1):
        ean = _txt(g(r, "ean"))
        ean = ean[:-2] if ean.endswith(".0") else ean
        code, desc = _txt(g(r, "sup_code")), _clean_desc(g(r, "desc"))
        try:
            price = parse_value("price", g(r, "price"))
        except ValueError:
            price = None
        try:
            pack = parse_value("pack", g(r, "pack"))
        except ValueError:
            pack = None
        if not (SO._ean_key(ean) or code) or price in (None, 0):
            continue                                      # 分类标题、空行、没价格的行
        cand = by_ean.get(SO._ean_key(ean), []) if SO._ean_key(ean) else []
        if len(cand) > 1 and code:
            c2 = [it for it in cand if _code_key(it.get("sup_code")) == _code_key(code)]
            cand = c2 or cand
        if not cand and code:
            cand = by_code.get(_code_key(code), [])
        if len(cand) > 1 and pack:
            c3 = [it for it in cand if it.get("pack") == pack]
            cand = c3 if len(c3) == 1 else cand
        p = price
        if box_price and price:
            pk = pack or (cand[0].get("pack") if len(cand) == 1 else None)
            p = round(price / pk, 4) if pk else None
        if p and discount:
            p = round(p * (1 - discount / 100.0), 4)
        row = {"ean": ean, "sup_code": code, "desc": desc, "new_price": p, "new_pack": pack, "row": i + 1}
        if not cand:
            out.append(dict(row, kind="new", it=None, old_price=None, old_pack=None))
            continue
        if len(cand) > 1:
            out.append(dict(row, kind="unsure", it=None, old_price=None, old_pack=None,
                            note="对上 %d 个商品：%s" % (len(cand), "、".join(_label(x) for x in cand[:3]))))
            continue
        it = cand[0]
        hit.add(id(it))
        op, ok = it.get("price"), it.get("pack")
        if p and op and abs(p - op) > 1.5e-4:          # 价目表的价格取 4 位小数：1.91835 → 1.9183 不算降价
            kind = "up" if p > op else "down"
        elif pack and ok and not same(pack, ok):
            kind = "pack"
        else:
            kind = "same"
        out.append(dict(row, kind=kind, it=it, old_price=op, old_pack=ok, desc=it.get("desc") or desc))
    for it in items:
        if id(it) not in hit:
            out.append({"kind": "missing", "it": it, "ean": it.get("ean") or "", "sup_code": it.get("sup_code") or "",
                        "desc": it.get("desc") or "", "old_price": it.get("price"), "new_price": None,
                        "old_pack": it.get("pack"), "new_pack": None, "row": None})
    order = [k for k, _ in PL_KINDS]
    out.sort(key=lambda x: order.index(x["kind"]))
    return out


def pricelist_changes(book, sid, rows, take_pack=True):
    """选中的价目表行 → (changes, adds)：涨价 / 降价改件价，箱规变了（take_pack）改箱规，新商品加进来"""
    changes, adds = [], []
    for x in rows:
        it = x.get("it")
        if x["kind"] in ("up", "down", "pack", "same") and it is not None:
            if x.get("new_price") and abs(x["new_price"] - (it.get("price") or 0)) > 1.5e-4:
                changes.append((it, "price", x["new_price"]))
            if take_pack and x.get("new_pack") and not same(x["new_pack"], it.get("pack")):
                changes.append((it, "pack", x["new_pack"]))
        elif x["kind"] == "new":
            adds.append((sid, {"ean": x.get("ean") or "", "sup_code": x.get("sup_code") or "", "code": "",
                               "desc": x.get("desc") or "", "pack": x.get("new_pack") or None,
                               "price": x.get("new_price")}))
    return changes, adds


# ================================================================== 第 3 步：写回 SCHEDA（2026-12-05）
# 用户 12-04 定：写回要点「更新 SCHEDA」才写。一次写一家供应商：程序里改过的商品，在它的每一页（门店页 + 汇总页 / GRIGLIA 几页）
# 把品名 / 条码 / Cod.Art. / 货号 / 箱规 / 件价那一格改成程序里的值。只改值，不改格式；是公式的格子不动（跟着别的格子变，
# 或者要人手改）；格子现在的值和导入时不一样（导入以后有人在 Excel 里改过）也不动，列出来。新加的商品、供应商资料先不写。
# 真正写由 commands.scheda_writeback 做（Excel 打开临时副本 → 逐格核对 → 原文件没被动过才放回 + 备份）。
WRITE_FIELDS = ("desc", "ean", "code", "sup_code", "pack", "price")


def _cell_now(v):
    """Excel 格子里现在的值 → 和程序里的值比的样子（条码 / 编号去掉 .0）"""
    if isinstance(v, float) and v == int(v):
        return int(v)
    return v


def _same_cell(f, cell, val):
    """格子现在的值算不算等于 val（导入时的值）：数字按数字比，文字去空格；条码 / 编号按文字比"""
    if f in NUM_FIELDS:
        a = _num(cell)
        b = val if isinstance(val, (int, float)) else _num(val)
        if a is None or b is None:
            return (a is None or a == 0) and (b is None or b == 0)
        return abs(a - b) < 5e-5
    if f == "desc":
        return _clean_desc(cell) == _clean_desc(val)
    return _txt(_cell_now(cell)) == _txt(val)


def _write_value(f, v):
    """写进 Excel 的值：箱规 / 件价写数字；条码 / 编号是纯数字的写数字（和原表一样，Excel 里常见是数字格），其余写文字"""
    if f in NUM_FIELDS:
        return v
    return v if v is not None else ""


def plan_writeback(book, sid, path=None):
    """
    这家供应商要写回的格子 → {"file", "writes": [{sheet, row, col, addr, f, head, k, desc, old, new}],
    "skipped": [{sheet, addr, f, k, desc, why, old, new, now}], "adds": [还没写的新商品], "sup": [供应商资料的改动]}。
    只读文件（openpyxl，读公式）。path 不给 = SCHEDA 原件（导入时记的路径）
    """
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    s = book.by_id[sid]
    path = path or s["path"]
    heads = {t: (h, c) for t, (h, c) in (s.get("header") or {}).items()}
    todo = [it for it in s["items"] if it.get("orig")]
    out = {"file": path, "writes": [], "skipped": [], "adds": [it for it in s["items"] if it.get("added")],
           "sup": [[k, o, dict(s.get("anagrafica") or []).get(k)] for k, o in (s.get("ana_orig") or {}).items()]}
    if not todo:
        return out
    wb = load_workbook(path, data_only=False)
    try:
        head_txt = {}
        for t, (h, cols) in heads.items():
            if t in wb.sheetnames:
                head_txt[t] = {f: _txt(wb[t].cell(h, c).value) for f, c in cols.items()}
        for it in todo:
            for t, r in sorted((it.get("rows") or {}).items()):
                if t not in heads or t not in wb.sheetnames:
                    continue
                ws = wb[t]
                h, cols = heads[t]
                # 这一行还是不是这个商品（导入以后有人插 / 删过行）：条码 / 编号 / 货号要和导入时一样
                ids = [(f, it["orig"].get(f, it.get(f))) for f in ("ean", "code", "sup_code") if cols.get(f)]
                moved = [f for f, v in ids if v and not _same_cell(f, ws.cell(r, cols[f]).value, v)]
                for f, old in it["orig"].items():
                    c = cols.get(f)
                    base = {"sheet": t, "row": r, "f": f, "k": it["k"], "desc": it.get("desc") or "",
                            "old": old, "new": it.get(f)}
                    if not c:
                        out["skipped"].append(dict(base, addr="", why="这一页没有这一列"))
                        continue
                    addr = "%s%d" % (get_column_letter(c), r)
                    cell = ws.cell(r, c).value
                    base.update(addr=addr, col=c, now=cell)
                    if moved:
                        out["skipped"].append(dict(base, why="第 %d 行已经不是这个商品了（导入以后插过 / 删过行），先重新导入" % r))
                    elif isinstance(cell, str) and cell.startswith("="):
                        out["skipped"].append(dict(base, why="这一格是公式（%s），程序不改，请手改或改它引用的格子" % cell[:40]))
                    elif not _same_cell(f, cell, old):
                        out["skipped"].append(dict(base, why="这一格现在是 %s，不是导入时的 %s（导入以后在 Excel 里改过，"
                                                             "或者这一页本来就和别的页不一样），程序不覆盖"
                                                             % (_txt(_cell_now(cell)) or "空", _txt(old) or "空")))
                    else:
                        v = _write_value(f, it.get(f))
                        if f in ("ean", "code") and isinstance(cell, (int, float)) and str(v).isdigit():
                            v = int(v)                         # 原来是数字格：还写数字
                        out["writes"].append(dict(base, head=head_txt.get(t, {}).get(f) or FIELD_TEXT.get(f, f), value=v))
    finally:
        wb.close()
    return out


def reimport_one(store, sid, path=None, pc=None, usr=None, now=None):
    """写回以后：只重读这一家的 SCHEDA，换进最近一次导入、存成新的一份导入（别的供应商照旧）；返回新的 import 记录"""
    ev = current_import(store)
    if not ev:
        raise ValueError("还没导入过")
    snap = load_base(store, ev)
    sups = snap.get("suppliers") or []
    i = next((n for n, x in enumerate(sups) if x["id"] == sid), None)
    if i is None:
        raise ValueError("导入的数据里没有这家供应商")
    old = sups[i]
    new = read_scheda(path or old["path"], old["kind"], old.get("day") or "")
    if new["id"] != sid:
        raise ValueError("重读出来不是同一家供应商（%s）" % new["name"])
    sups[i] = new
    _mark_multi(sups)
    snap.pop("format", None)
    snap.pop("t", None)
    return save_import(store, snap, pc=pc, usr=usr, now=now)
