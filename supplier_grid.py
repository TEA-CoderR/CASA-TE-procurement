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
    """一页的商品行 → [(行号, {字段: 原值})]（和 store_orders._read_items 同样的认法：没条码没编号的行要像商品才算）"""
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
        out.append((r_idx, vals))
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
        seen = Counter()
        raw_pack = {}
        for t in pages:
            if t not in heads:
                sup["issues"].append({"kind": "unread", "text": "%s 页没有找到表头，这一页没读" % t})
                continue
            hdr, cols = heads[t]
            for r, v in _rows(wb[t], cols, hdr):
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
            for r, v in _rows(wb[t], cols, hdr):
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
    # 两家供应商都有的条码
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
    return {"suppliers": sups, "issues": issues, "files": n}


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
    """导入的那一份（以后第 2 步再套上改动记录）：suppliers / items（拍平，每个带 sup）/ 检查"""

    def __init__(self, snap, imp=None):
        self.imp = imp or {}
        self.snap = snap or {}
        self.suppliers = list(self.snap.get("suppliers") or [])
        self.file_issues = list(self.snap.get("issues") or [])
        self.by_id = {s["id"]: s for s in self.suppliers}
        self.items = []
        for s in self.suppliers:
            marks = defaultdict(list)
            for x in s.get("issues") or []:
                if x.get("k"):
                    marks[x["k"]].append(x["kind"])
            for it in s["items"]:
                it["sup"] = s["id"]
                it["marks"] = sorted(set(marks.get(it["k"]) or []), key=[k for k, _, _ in ISSUES].index)
                self.items.append(it)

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
    return Book(load_base(store, ev), ev)


def import_all(settings, progress=None, cancel=None, pc=None, usr=None, now=None):
    """读全部 SCHEDA → 存一份 → Book（界面在后台线程里调）"""
    srcs = sources(settings)
    if not srcs:
        raise ValueError("总仓采购 / 门店采购文件夹里没有找到 SCHEDA（设置里的文件夹对吗？）")
    snap = read_all(srcs, progress, cancel)
    store = store_dir(settings)
    ev = save_import(store, snap, pc=pc, usr=usr, now=now)
    return Book(load_base(store, ev), ev)
