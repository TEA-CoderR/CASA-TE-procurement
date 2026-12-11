"""
BMS 分货（2026-12-02 用户：「BMS 订单到货之后需要我们内部员工去分货给各个门店……根据电子账单或者实际的入库记录，和对应的分货单
去匹配然后给出明确分货数量」；设计方案在 claude.ai「BMS 分货 · 整体设计方案」，用户选了按推荐的规则做第一期）。
不依赖界面，测试 test_bms_split.py。第一期只读：不写数据库、不写订单跟踪、不写同步文件夹。

三样东西：
  分货单（订了什么）  BMS 单的订单文件里每家店那一页（Colli × PZ*COLLI = 件数）。订单文件同事会改（order_resync），
                      所以读文件本身，不读程序生成时记的 _programma json。文件怎么找和在途一样（order_record.resolve）。
  实到（到了什么）    数据库 BMS（门店 0）的入库单：caricolistalist Tipo CA，一张 ListaId 一张，caricolista 有发票号
  实分（分了什么）    数据库 BMS 调给门店：caricolistalist Negozio 0、Tipo UI、Fornitore = 对方门店号（件数是负的）

对单：
  入库单 → BMS 单：供应商像（order_record.supplier_score ≥ 0.8）或商品几乎都对得上；入库在下单后 0..ARRIVE_DAYS 天；
                    入库单的商品至少 MATCH_SHARE 在这张单的分货单里。几张单都像时取对得上商品最多、日期最近的，标「要确认」
  商品 → 商品：编号 → 条码（数据库里这个商品所有条码，不要 66 / 55 开头的内部码）→ 供应商货号

每个商品分几件（用户 2026-12-02 选「按推荐」）：
  到 = 订          照分货单
  到 < 订（少到）  按分货单比例，先按整箱（分货单里有半箱的按半箱）分，零头给「现有库存能卖的天数」最少的店 → 要确认
  到 > 订（多到）  先照分货单，多出来的按最近 SALES_DAYS 天销量分 → 要确认
  订单外商品       按最近 SALES_DAYS 天销量分；几家店都没卖过的留在 BMS → 要确认
  订了没到         不分，只提示
合理性检查（CLAUDE.md）：到的 ≥ 订的 BIG_X 倍、一家店分到 ≥ 分货单 STORE_X 倍 → 挡住（必须人改）；
  一家店一个商品 ≥ €BIG_LINE_EUR → 红字；各店 + 留 BMS ≠ 到的件数 → 挡住。
"""
import json
import math
import os
import re
from datetime import date, datetime, timedelta

STORES = ("1", "2", "3", "4", "5")
STORE_NAMES = {"1": "FOIANO", "2": "MARLIA", "3": "S.FILIPPO", "4": "S.MARCO", "5": "S.CONCORDIO"}
STORE_SHORT = {"1": "FO", "2": "MA", "3": "FI", "4": "SM", "5": "SC"}
BMS_NEGOZIO = 0
ORDER_DAYS = 90          # 看最近多少天下单的 BMS 单
ARRIVE_DAYS = 60         # 入库在下单后 0..这么多天
ARRIVE_EARLY = 0         # 入库比下单还早的不认（2026-12 回放：放宽 3 天会把上一张单的货挂过来）
LOW_SHARE = 0.2          # 供应商对得上、只有这一张单：商品对上这么多也先挂上，但要人确认（供应商换了款，2026-12 EURSHOES）
MATCH_SHARE = 0.5        # 入库单的商品至少这么多在分货单里
SURE_SHARE = 0.8         # 商品对上这么多，供应商名字不像也认（数据库供应商名和订单跟踪写法差很多时）
DONE_DAYS = 14           # 入库后这么多天里 BMS 调给门店的算这张的分货
SALES_DAYS = 28
BIG_X = 3
OVER_BY_PLAN = True      # 多到的按各店订的比例加（2026-12 回放：36 次多到 30 次员工就是这样分的）；False = 按销量
EXTRA_FILLS_GAP = True   # 订单外的商品（供应商换了款）先补给原款没到 / 少到的店，再按销量
STORE_X = 10
BIG_LINE_EUR = 1000
EXCLUDE_PREFIXES = ("66", "55")
SWAP_MIN = 0.8           # 疑似换条码：到货认不出来的商品和「订了没到」的名称相似度至少这么多（或供应商货号一样）才标出来
                         # （2026-12-03 用户「订的一个产品到的是另一个条码」；10–11 月回放：订单外 95 行里 16 行名字 ≥ 80% 像，
                         # 多数是换了颜色 / 尺寸，所以只标出来让人确认，不自动认）
SWAP_PRICE = 0.3         # 进价差这么多以上（30%）相似度扣 0.15
FREE_EUR = 0.1           # 进价低于这个的订单外商品（目录 / 赠品）不拿来补原款没到的店（2026-12 GLOBO：200 本圣诞目录全给了 MARLIA）
GUESS_SHARE = 0.3        # 推测凑单门店：只订给这家店的商品到了这么多（件数）才算这家店在这张 BMS 单里
CHUNK = 120              # IN (...) 一次最多这么多个编号（VPN 下 2 KB 以上的查询会断，见 CLAUDE.md）

# 一行的情况
OK, SHORT, OVER, EXTRA, MISSING = "ok", "short", "over", "extra", "missing"
KIND_TEXT = {OK: "照分货单", SHORT: "少到", OVER: "多到", EXTRA: "订单外商品", MISSING: "订了没到"}
# 提示的轻重：block = 挡住（必须改），check = 要确认，info = 只提示
BLOCK, CHECK, INFO = "block", "check", "info"
# 一张单的状态
TODO, REVIEW, PARTLY, DONE = "todo", "review", "partly", "done"
STATE_TEXT = {TODO: "待分货", REVIEW: "要你看的", PARTLY: "部分已调拨", DONE: "已调拨"}


# ===================================================================== 小工具
def ean_key(v):
    s = str(v if v is not None else "").strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s.lstrip("0") if s.isdigit() else ""


def code_key(v):
    if isinstance(v, float) and v == int(v):
        v = int(v)
    s = str(v if v is not None else "").strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s if s.isdigit() and s != "0" else ""


def sup_code_key(v):
    if isinstance(v, float) and v == int(v):
        v = int(v)
    return "".join(str(v if v is not None else "").split()).upper()


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        try:
            return float(str(v).replace(",", "."))
        except (TypeError, ValueError):
            return 0.0


def _pcs(x):
    """件数取整（半箱 × 每箱 6 件 = 3 件；Excel 里 0.5 × 6 = 2.9999… 也算 3）"""
    return int(round(_num(x)))


def _d(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def safe_name(text):
    """供应商名 → 能放进文件名的（去掉 \\ / : * ? " < > | 和空格）"""
    return re.sub(r"[\\/:*?\"<>|\s]+", "_", str(text or "").strip()).strip("_")[:40] or "BMS"


def boxes_text(pcs, pack):
    """件数 → 「2 箱 + 3 件」（每箱 1 件或不知道 → 「5 件」）"""
    pcs, pack = int(pcs or 0), int(pack or 0)
    if pcs <= 0:
        return ""
    if pack <= 1:
        return f"{pcs} 件"
    b, r = divmod(pcs, pack)
    if not b:
        return f"{r} 件"
    return f"{b} 箱" + (f" + {r} 件" if r else "")


# ===================================================================== 分货单（订单文件）
EMPTY_STOP = 200         # 连续这么多行空行就不往下读（2026-12-02 用户「为什么这么慢」：ZAMBETTI 5PDV 三张门店页
                         # 格式拉到 Excel 最底 1,048,576 行，一个文件读 20 秒，06 文件夹全部读一遍要几十分钟）
PLAN_CACHE_VER = 1       # 读分货单的写法变了就 + 1（旧的缓存作废）


def _rows(ws, min_row=1):
    """ws.iter_rows(values_only)，但连续 EMPTY_STOP 行全空就停"""
    blank = 0
    for row in ws.iter_rows(min_row=min_row, values_only=True):
        if any(v is not None and str(v).strip() != "" for v in row):
            blank = 0
            yield row
        else:
            blank += 1
            if blank >= EMPTY_STOP:
                return
            yield row


def read_plan(path):
    """
    BMS 单的订单文件 → {"items": [{key, code, ean, sup_code, desc, pack, price, planned: {门店号: 件数}}], "stores": [门店号]}
    读每家店那一页（FOIANO / MARLIA …，程序生成的 BMS 文件和同事做的 5PDV 文件都有）；同一个商品几页合成一行。
    没有门店页 → 读汇总页 GRIGLIA PER TUTTI PDV 每家店的「COLLI ORD.」列（只有这一页的老文件）
    """
    import store_orders as SO
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        titles = {ws.title.strip().upper(): ws.title for ws in wb.worksheets}
        items, order, stores = {}, [], []

        def add(sid, code, ean, sc, desc, pack, price, colli):
            code, ean, sc = code_key(code), ean_key(ean), sup_code_key(sc)
            desc = str(desc or "").strip()
            if not (code or ean or sc):
                return
            key = ("c" + code) if code else ("e" + ean) if ean else ("s" + sc + "|" + desc.upper())
            it = items.get(key)
            if it is None:
                it = items[key] = {"key": key, "code": code, "ean": ean, "sup_code": sc, "desc": desc,
                                   "pack": int(_num(pack)) or 1, "price": _num(price), "planned": {}}
                order.append(key)
            pk = int(_num(pack)) or it["pack"] or 1
            n = _pcs(_num(colli) * pk)
            if n > 0:
                it["planned"][sid] = it["planned"].get(sid, 0) + n

        for sid_i, name in SO.STORE_SHEETS.items():
            t = titles.get(name)
            if not t:
                continue
            sid = str(sid_i)
            ws = wb[t]
            cols, hdr = SO._find_header(ws)
            if not hdr:
                continue
            stores.append(sid)
            for row in _rows(ws, hdr + 1):
                def g(k):
                    c = cols.get(k)
                    return row[c - 1] if c and c - 1 < len(row) else None
                if _num(g("colli")) <= 0 and not (code_key(g("code")) or ean_key(g("ean"))):
                    continue
                add(sid, g("code"), g("ean"), g("sup_code"), g("desc"), g("pack"), g("price"), g("colli"))
        if not stores:
            grid = next((t for k, t in titles.items() if k.startswith("GRIGLIA") and "TUTTI" in k), None)
            if grid:
                stores = _read_tutti(wb[grid], add)
        if not stores:
            for ws in wb.worksheets:
                stores = _read_grid(ws, add)
                if stores:
                    break
        out = [items[k] for k in order]
        return {"items": [x for x in out if x["planned"]] + [x for x in out if not x["planned"]], "stores": stores}
    finally:
        wb.close()


def _read_tutti(ws, add):
    """汇总页：表头下面每家店一组「COLLI ORD. / QT ORD. / IMPORTO」，门店名写在表头上面几行（同一列）"""
    import store_orders as SO
    cols, hdr = SO._find_header(ws)
    if not hdr:
        return []
    rows = [list(r) for r in ws.iter_rows(min_row=1, max_row=hdr, values_only=True)]
    head = rows[-1]
    by_store = {}
    for c, v in enumerate(head, 1):
        if SO._norm(v).replace(" ", "") not in ("COLLIORD.", "COLLIORD"):
            continue
        for r in reversed(rows[:-1]):
            if c - 1 < len(r):
                sid = SO._store_of_text(r[c - 1])
                if sid:
                    by_store[str(sid)] = c
                    break
    for row in _rows(ws, hdr + 1):
        def g(k, c=None):
            c = c or cols.get(k)
            return row[c - 1] if c and c - 1 < len(row) else None
        for sid, c in by_store.items():
            add(sid, g("code"), g("ean"), g("sup_code"), g("desc"), g("pack"), g("price"), g(None, c))
    return sorted(by_store)


_GRID_CODE = ("COD.ART.", "COD.ART", "CODART", "CODARTICOLO")
_GRID_EAN = ("EAN", "CODICEEAN", "CODEAN", "BARCODE")
_GRID_SC = ("CODICE", "CODICEFORNITORE", "CODICEPRODOTTO", "ARTICOLO", "RIF.", "RIF")


def _read_grid(ws, add):
    """
    一页、每家店一列件数（供应商自己的单子，例如 PTS：Codice / EAN / Descrizione / … / FOIANO / MARLIA / …）。
    门店列里写的是件数（2026-12 PTS 的文件：五家店加起来 = Quantità）
    """
    import store_orders as SO
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=15, values_only=True), 1):
        by_store, cols = {}, {}
        for c, v in enumerate(row, 1):
            n = SO._norm(v)
            k = n.replace(" ", "")
            sid = next((s for s, nm in STORE_NAMES.items() if k == nm.replace(" ", "")), None)
            if sid:
                by_store[sid] = c
            elif k in _GRID_CODE:
                cols["code"] = c
            elif k in _GRID_EAN:
                cols["ean"] = c
            elif k in _GRID_SC:
                cols["sup_code"] = c
            elif k.startswith("DESCRIZIONE"):
                cols["desc"] = c
            elif k.startswith("PREZZO"):
                cols.setdefault("price", c)
        if len(by_store) < 2 or not (cols.get("code") or cols.get("ean") or cols.get("sup_code")):
            continue
        for r in _rows(ws, i + 1):
            def g(k, c=None):
                c = c or cols.get(k)
                return r[c - 1] if c and c - 1 < len(r) else None
            for sid, c in by_store.items():
                add(sid, g("code"), g("ean"), g("sup_code"), g("desc"), 1, g("price"), g(None, c))
        return sorted(by_store)
    return []


# ===================================================================== 手动分货：入库记录文件（用户 2026-12-03 给的 CARICO 模板）
_RC_COLS = {
    "code": ("商品编号", "编号", "COD.ART.", "COD.ART", "CODART", "CODICEARTICOLO", "CODICE"),
    "ean": ("商品条码", "条码", "EAN", "BARCODE", "CODICEABARRE", "CODICEEAN"),
    "sup_code": ("商家编码", "供应商货号", "货号", "COD.FORN.", "COD.FORN", "CODICEFORNITORE", "RIF.", "RIF"),
    "desc": ("商品名称", "名称", "品名", "DESCRIZIONE", "DESCRIZIONEARTICOLO"),
    "price": ("入货价格", "进价", "PREZZOACQUISTO", "PREZZO", "COSTO"),
    "qty": ("数量", "件数", "QUANTITA", "QUANTITÀ", "QTA", "QTA'", "PEZZI", "PZ"),
}


def read_receipt(path, supplier=""):
    """
    入库记录文件（管理系统导出的 CARICO：商品编号 / 商品条码 / 商家编码 / 商品名称 / 入货价格 / 销售价格 / 数量）
    → 一张入库单 {id, date, invoice, supplier, lines}（和数据库读出来的一样，后面照样对单、分货）
    """
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = _rows(ws)
            cols, lines = None, []
            for i, row in enumerate(rows):
                if cols is None:
                    if i >= 15:
                        break
                    found = {}
                    for c, v in enumerate(row):
                        k = re.sub(r"\s+", "", str(v or "")).upper()
                        for name, alias in _RC_COLS.items():
                            if name not in found and k in alias:
                                found[name] = c
                    if "qty" in found and ("code" in found or "ean" in found):
                        cols = found
                    continue

                def g(k):
                    c = cols.get(k)
                    return row[c] if c is not None and c < len(row) else None
                q = _num(g("qty"))
                if not q or not (code_key(g("code")) or ean_key(g("ean"))):
                    continue
                lines.append({"code": code_key(g("code")), "ean": ean_key(g("ean")), "desc": str(g("desc") or "").strip(),
                              "qty": int(round(q)), "price": _num(g("price")), "sup_code": sup_code_key(g("sup_code"))})
            if cols is not None:
                if not lines:
                    raise ValueError("入库记录文件里没有数量大于 0 的商品")
                base = os.path.splitext(os.path.basename(path))[0]
                return {"id": "m:" + base, "date": date.fromtimestamp(os.path.getmtime(path)), "invoice": ws.title.strip(),
                        "supplier_id": 0, "supplier": supplier or receipt_supplier(base), "lines": lines, "manual": True}
        raise ValueError("入库记录文件里找不到表头（要有「商品编号」或「商品条码」，和「数量」）")
    finally:
        wb.close()


def receipt_supplier(name):
    """文件名猜供应商：CARICO-5672FHP → FHP"""
    n = os.path.splitext(os.path.basename(name))[0]
    words = [w for w in re.split(r"[^A-Za-z]+", n) if len(w) >= 2 and w.upper() not in ("CARICO", "BMS", "ORDINE")]
    return " ".join(words).upper()


def manual_path():
    from settings import app_dir
    return os.path.join(app_dir(), "cache", "bms_split_manual.json")


def load_manual(path=None):
    """{"uploads": [{id, receipt, plan, supplier, by, at}], "plans": {单号: 换成的分货单路径},
        "stores": {单号: [凑单门店号]}}（第一期记在这台电脑上）"""
    try:
        with open(path or manual_path(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    d.setdefault("uploads", [])
    d.setdefault("plans", {})
    d.setdefault("stores", {})
    return d


def save_manual(data, path=None):
    p = path or manual_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def add_upload(data, receipt, plan, supplier="", by=""):
    """加一张手动分货（同一个入库记录文件再加一次 = 换分货单）→ 单号"""
    tid = "m:" + os.path.splitext(os.path.basename(receipt))[0]
    data["uploads"] = [u for u in data["uploads"] if u.get("id") != tid]
    data["uploads"].insert(0, {"id": tid, "receipt": receipt, "plan": plan, "supplier": supplier, "by": by,
                               "at": datetime.now().isoformat(timespec="seconds")})
    return tid


def sup_code_variants(sc):
    """数据库的供应商货号前面常加了供应商缩写（「PTS-PTS532F/23」「NUN-4000534」）→ 也试去掉前缀的"""
    sc = sup_code_key(sc)
    out = [sc] if sc else []
    m = re.match(r"^[A-Z]{2,5}-(.+)$", sc)
    if m:
        out.append(m.group(1))
    return out


# ===================================================================== 疑似换条码
def _norm_desc(s):
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", str(s or "").upper()).split())


def swap_score(arr, item):
    """到货认不出来的一行 和 订了没到的一个商品 有多像 → (分数 0..1, 依据)。供应商货号一样 = 1；否则看名称；进价差太多扣分"""
    import difflib
    why = []
    a_sc, i_sc = set(sup_code_variants(arr.get("sup_code"))), set(sup_code_variants(item.get("sup_code")))
    name = difflib.SequenceMatcher(None, _norm_desc(arr.get("desc")), _norm_desc(item.get("desc"))).ratio()
    score = name
    if a_sc and a_sc & i_sc:
        score = 1.0
        why.append("供应商货号一样")
    else:
        why.append(f"名称相似度 {name:.0%}")
    pa, pi = float(arr.get("price") or 0), float(item.get("price") or 0)
    if pa > 0 and pi > 0:
        if abs(pa - pi) / max(pa, pi) > SWAP_PRICE:
            score -= 0.15
            why.append(f"进价差很多（€{pa:.2f} / €{pi:.2f}）")
        else:
            why.append("进价差不多")
    return round(max(0.0, score), 3), "，".join(why)


def find_swaps(extras, missing, rejected=()):
    """
    订单外商品 extras × 订了没到的 missing → {extra 的 key: (missing 的 key, 分数, 依据)}，一对一、先配最像的。
    rejected = {(到货标识, 订的 key)} 人说过「不是同一商品」的不再标
    """
    pairs = []
    for e in extras:
        for m in missing:
            if (link_id(e), m["key"]) in rejected:
                continue
            sc, why = swap_score(e, m)
            if sc >= SWAP_MIN:
                pairs.append((sc, e["key"], m["key"], why))
    out, used = {}, set()
    for sc, ek, mk, why in sorted(pairs, key=lambda p: -p[0]):
        if ek in out or mk in used:
            continue
        out[ek] = (mk, sc, why)
        used.add(mk)
    return out


def link_id(line):
    """到货的一行在「换条码关联」里用的标识：商品编号，没有编号用条码"""
    c, e = code_key(line.get("code")), ean_key(line.get("ean"))
    return ("c" + c) if c else ("e" + e) if e else ""


def links_path():
    from settings import app_dir
    return os.path.join(app_dir(), "cache", "bms_split_links.json")


def load_links(path=None):
    """{"yes": {到货标识: {old_code, old_ean, old_sc, old_desc, new_code, new_ean, new_desc, supplier, by, at}},
        "no": {到货标识|订的 key: {…}}}（第一期记在这台电脑上）"""
    try:
        with open(path or links_path(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    d.setdefault("yes", {})
    d.setdefault("no", {})
    return d


def save_links(data, path=None):
    p = path or links_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def link_rec(arr_line, item, supplier="", by=""):
    """「换条码关联」要记的内容：订的那个商品（old_*）+ 到的这一行（new_*）"""
    return {"old_key": item["key"], "old_code": item.get("code") or "", "old_ean": item.get("ean") or "",
            "old_sc": item.get("sup_code") or "", "old_desc": item.get("desc") or "",
            "new_code": code_key(arr_line.get("code")), "new_ean": ean_key(arr_line.get("ean")),
            "new_desc": arr_line.get("desc") or "", "supplier": supplier, "by": by,
            "at": datetime.now().isoformat(timespec="seconds")}


def set_link(links, arr_line, item, yes, supplier="", by=""):
    """人确认「是同一商品」（yes=True）/「不是」→ 记下来；同一个到货标识以后的单子也认（yes）或不再标（no）"""
    import bms_split_notes as N
    lid = link_id(arr_line)
    if not lid:
        raise ValueError("这一行没有商品编号也没有条码，记不了")
    N.put_link(links, lid, link_rec(arr_line, item, supplier, by), yes)
    return links


def unset_link(links, lid):
    links["yes"].pop(lid, None)
    return links


def _rejected(links):
    return {tuple(k.split("|", 1)) for k in (links or {}).get("no", {})}


# ===================================================================== 对单
class PlanIndex:
    """一张分货单的商品按 编号 / 条码（含数据库里这个编号的所有条码）/ 供应商货号 找"""

    def __init__(self, items, barcodes=None):
        barcodes = barcodes or {}
        self.by_code, self.by_ean, self.by_sc = {}, {}, {}
        self.items = list(items)
        for it in items:
            if it["code"]:
                self.by_code.setdefault(it["code"], it)
                for e in barcodes.get(it["code"], ()):
                    self.by_ean.setdefault(e, it)
            if it["ean"]:
                self.by_ean.setdefault(it["ean"], it)
            if it["sup_code"]:
                self.by_sc.setdefault(it["sup_code"], it)

    def find(self, line, barcodes=None):
        """入库单的一行 → (分货单的商品, 怎么对上的 "code" / "ean" / "sup_code") 或 (None, None)"""
        c = line.get("code")
        if c and c in self.by_code:
            return self.by_code[c], "code"
        eans = [line.get("ean")] + list((barcodes or {}).get(c, ()))
        for e in eans:
            if e and e in self.by_ean:
                return self.by_ean[e], "ean"
        for sc in sup_code_variants(line.get("sup_code")):
            if sc in self.by_sc:
                return self.by_sc[sc], "sup_code"
        return None, None


def supplier_like(order_supplier, db_name):
    import order_record as REC
    import order_tracking as OT
    if OT.similar_supplier(OT.sup_key(order_supplier), OT.sup_key(db_name)):
        return True
    return REC.supplier_score(order_supplier, REC.name_words(db_name)) >= 0.8


def match_score(arrival, order, index, barcodes=None, left=None):
    """
    这张入库单是不是这张 BMS 单的货：{share, fit, sup, days, ok}（ok = 够格当候选）。
    share = 入库单里对得上分货单的商品占几成（按行数）；
    fit = 入库的件数有几成落在这张单「还没到的」数量里（left: {商品键: 还差几件}，None = 按分货单全部）——
    同一家供应商连着下了几张差不多的单（Lampa / Colzani / FHP），商品都对得上，就看数量对得上哪张
    """
    days = (arrival["date"] - order["date"]).days if arrival.get("date") and order.get("date") else None
    lines = [x for x in arrival["lines"] if x["qty"] > 0]
    hit, inside, total = 0, 0, 0
    used = {}
    for x in lines:
        total += x["qty"]
        it = index.find(x, barcodes)[0]
        if it is None:
            continue
        hit += 1
        room = (left or {}).get(it["key"], sum(it["planned"].values())) - used.get(it["key"], 0)
        n = max(0, min(x["qty"], room))
        used[it["key"]] = used.get(it["key"], 0) + n
        inside += n
    share = hit / len(lines) if lines else 0.0
    fit = inside / total if total else 0.0
    sup = supplier_like(order.get("supplier"), arrival.get("supplier"))
    in_time = days is not None and -ARRIVE_EARLY <= days <= ARRIVE_DAYS
    ok = in_time and ((share >= MATCH_SHARE and (sup or share >= SURE_SHARE)) or (sup and share >= LOW_SHARE))
    return {"share": round(share, 3), "fit": round(fit, 3), "sup": sup, "days": days, "ok": ok, "used": used}


def match_arrivals(arrivals, orders, indexes, barcodes=None):
    """
    每张入库单 → {"order": 单号或 None, "sure": True/False, "cands": [(单号, score)]}。
    按入库日期从早到晚一张张挂：数量落在这张单还没到的部分多的（fit）、对得上的商品多的、供应商像的、日期近的排前面；
    第二名和第一名差不到 0.1 → sure = False（要人确认）
    """
    out = {}
    left = {}       # {单号: {商品键: 还差几件}}
    for a in sorted(arrivals, key=lambda a: (a.get("date") or date.min, a["id"])):
        cands = []
        for o in orders:
            idx = indexes.get(o["id"])
            if idx is None:
                continue
            if o["id"] not in left:
                left[o["id"]] = {it["key"]: sum(it["planned"].values()) for it in idx.items}
            s = match_score(a, o, idx, barcodes, left[o["id"]])
            if s["ok"]:
                cands.append((o["id"], s))
        cands.sort(key=lambda x: (-round(x[1]["fit"] + x[1]["share"], 2), not x[1]["sup"], abs(x[1]["days"])))
        best = cands[0][0] if cands else None
        sc = [round(c[1]["fit"] + c[1]["share"], 2) for c in cands]
        sure = bool(cands) and cands[0][1]["share"] >= MATCH_SHARE and (len(cands) == 1 or sc[0] - sc[1] >= 0.1)
        if best:
            lb = left[best]
            for k, n in cands[0][1]["used"].items():
                lb[k] = lb.get(k, 0) - n
        out[a["id"]] = {"order": best, "sure": sure,
                        "cands": [(i, {k: v for k, v in c.items() if k != "used"}) for i, c in cands]}
    return out


# ===================================================================== 分几件
def unit_of(planned, pack):
    """分货的最小单位：分货单里都是整箱 → 一箱；有半箱（6 件一箱分了 3 件）→ 3 件；不知道箱规 → 1 件"""
    vals = [int(v) for v in planned.values() if v > 0]
    pack = int(pack or 1)
    g = 0
    for v in vals:
        g = math.gcd(g, v)
    if pack > 1:
        g = math.gcd(g, pack) if g else pack
    return max(1, g)


def _cover_key(sid, cover):
    v = (cover or {}).get(sid)
    return float("inf") if v is None else v


def split_short(planned, arrived, unit, cover=None):
    """少到：按分货单比例，先按 unit 分，零头给库存能卖的天数最少的店（cover {门店号: 天数}，没有算最多）"""
    P = sum(planned.values())
    alloc = {s: 0 for s in planned}
    if arrived <= 0 or P <= 0:
        return alloc
    exact = {s: p * arrived / P for s, p in planned.items()}
    for s, p in planned.items():
        alloc[s] = min(p, int(exact[s] // unit) * unit)
    left = arrived - sum(alloc.values())
    order = sorted((s for s, p in planned.items() if p > 0),
                   key=lambda s: (_cover_key(s, cover), -(exact[s] - alloc[s]), s))
    while left > 0:
        moved = False
        for s in order:
            give = min(unit, left, planned[s] - alloc[s])
            if give > 0:
                alloc[s] += give
                left -= give
                moved = True
                if left <= 0:
                    break
        if not moved:
            break
    return alloc


def split_by_sales(extra, sales, unit):
    """多出来的 / 订单外的：按销量（{门店号: 件数}）分，按 unit 分完再按销量多少一件件补。都没卖过 → {}（留 BMS）"""
    sales = {s: v for s, v in (sales or {}).items() if v and v > 0 and s in STORES}
    tot = sum(sales.values())
    if extra <= 0 or tot <= 0:
        return {}
    exact = {s: extra * v / tot for s, v in sales.items()}
    alloc = {s: int(exact[s] // unit) * unit for s in sales}
    left = extra - sum(alloc.values())
    order = sorted(sales, key=lambda s: (-(exact[s] - alloc[s]), -sales[s], s))
    i = 0
    while left > 0 and order:
        s = order[i % len(order)]
        give = min(unit, left)
        alloc[s] += give
        left -= give
        i += 1
    return {s: n for s, n in alloc.items() if n > 0}


def _unit_for(n, planned, pack):
    """把 n 件分出去用多大的单位：整箱能分完 → 一箱；分货单的单位（半箱）能分完 → 那个；不然一件件"""
    pack = int(pack or 0)
    if pack > 1 and n % pack == 0:
        return pack
    u = unit_of(planned, pack) if planned else 1
    return u if u > 1 and n % u == 0 else 1


def suggest(planned, arrived, pack, cover=None, sales=None, prefer=None):
    """
    一个商品 → (各店件数 {门店号: 件}, 留 BMS 件数, 情况)。planned {门店号: 件}；arrived 到了几件。
    prefer {门店号: 件}：这张单上原款没到 / 少到的店还差几件（订单外的商品先补给它们，供应商换款时用）
    """
    planned = {s: int(v) for s, v in (planned or {}).items() if v and int(v) > 0}
    P, A = sum(planned.values()), int(arrived or 0)
    if P <= 0:
        if A <= 0:
            return {}, 0, MISSING
        alloc = {}
        gap = {s: int(v) for s, v in (prefer or {}).items() if v and int(v) > 0}
        if EXTRA_FILLS_GAP and gap:
            n = min(A, sum(gap.values()))
            # 不知道箱规（换来的款分货单上没有）→ 整款给一家缺得最多的店，不拆成 13 / 13 / 6 / 4 这种零碎
            u = int(pack) if pack and int(pack) > 1 and n % int(pack) == 0 else n
            alloc = split_by_sales(n, gap, u)
        rest = A - sum(alloc.values())
        if rest > 0:
            for s, k in split_by_sales(rest, sales, _unit_for(rest, {}, pack)).items():
                alloc[s] = alloc.get(s, 0) + k
        return alloc, A - sum(alloc.values()), EXTRA
    if A <= 0:
        return {s: 0 for s in planned}, 0, MISSING
    if A == P:
        return dict(planned), 0, OK
    if A < P:
        alloc = split_short(planned, A, unit_of(planned, pack), cover)
        return alloc, A - sum(alloc.values()), SHORT
    extra = A - P
    u = _unit_for(extra, planned, pack)
    more = split_by_sales(extra, planned if OVER_BY_PLAN else sales, u)
    alloc = dict(planned)
    for s, n in more.items():
        alloc[s] = alloc.get(s, 0) + n
    return alloc, A - sum(alloc.values()), OVER


def checks(line):
    """一行的提示 [(轻重, 文字)]：情况 + 合理性检查（CLAUDE.md：数量 / 金额一定要有合理性检查）"""
    out = []
    P, A, pack = line["P"], line["A"], int(line.get("pack") or 1)
    # 离谱的数字（倍数 / 金额）红字挡住；人核对过点了「确认」→ 降成要看的（已确认就不再拦）。合计对不上、负数永远挡
    BIG = CHECK if line.get("acked") else BLOCK
    alloc, planned = line["alloc"], line["planned"]
    k = line["kind"]
    if k == SHORT:
        out.append((CHECK, f"少到 {P - A} 件：按分货单比例分"))
    elif k == OVER:
        out.append((CHECK, f"多到 {A - P} 件：多的按各店订的比例加" if OVER_BY_PLAN else
                    f"多到 {A - P} 件：多的按最近 {SALES_DAYS} 天销量分"))
    elif k == EXTRA:
        if float(line.get("price") or 0) < FREE_EUR:
            out.append((CHECK, f"进价几乎为 0（€{float(line.get('price') or 0):.2f}，目录 / 赠品？）：不拿来补原款，"
                               + ("按销量分" if sum(alloc.values()) else "建议留在 BMS，要分给门店自己填")))
        else:
            out.append((CHECK, "订单外商品（可能是供应商换的款）：先补原款没到的店，再按销量" if sum(alloc.values()) else
                        "订单外商品：几家店最近都没卖过，建议留在 BMS"))
    elif k == MISSING and P > 0:
        out.append((INFO, f"订了 {P} 件没到"))
    if line.get("swap"):
        sw = line["swap"]
        out.append((CHECK, f"疑似换条码：可能就是订的「{sw['desc']}」（{sw['why']}），核对后点「是同一商品」或「不是同一商品」"))
    if line.get("swap_from") and k == MISSING:
        out.append((INFO, f"可能换了条码到货：「{line['swap_from']['desc']}」"))
    for sw in line.get("swap_in") or ():
        out.append((INFO, f"换了条码到货：{sw['code'] or sw['ean']}「{sw['desc']}」（已确认是同一商品，数据库里还要关联新条码）"))
    if P > 0 and A >= BIG_X * P:
        out.append((BIG, f"到的件数是订的 {A / P:.0f} 倍，先核对是不是件 / 箱弄反了"))
    for s, n in alloc.items():
        p = planned.get(s, 0)
        if p > 0 and n >= STORE_X * p:
            out.append((BIG, f"{STORE_NAMES.get(s, s)} 分到 {n} 件，是分货单的 {n / p:.0f} 倍"))
        if line.get("price") and n * line["price"] >= BIG_LINE_EUR:
            out.append((BIG if n * line["price"] >= 10 * BIG_LINE_EUR else CHECK,
                        f"{STORE_NAMES.get(s, s)} 这一个商品 €{n * line['price']:,.0f}"))
    if pack > 1 and A > 0 and A % pack and k != MISSING:
        out.append((CHECK, f"箱规不一致：到了 {A} 件，不是每箱 {pack} 件的整数倍"))
    have = A if line.get("counted") is None else int(line["counted"])
    if line.get("counted") is not None:      # 扫码枪上点到的和入库单不一样：照扫码枪的分，提示去核对入库单
        out.append((CHECK, f"扫码枪点到 {have} 件，入库单是 {A} 件（{line.get('by') or ''}），核对入库单"))
        if A > 0 and have >= BIG_X * A:
            out.append((BIG, f"扫码枪点到的是入库单的 {have / A:.0f} 倍，先核对"))
    if sum(alloc.values()) + line["bms"] != have:
        out.append((BLOCK, f"各店合计 {sum(alloc.values())} + 留 BMS {line['bms']} ≠ 到了 {have} 件"))
    if any(n < 0 for n in alloc.values()) or line["bms"] < 0:
        out.append((BLOCK, "件数不能是负的"))
    return out


def level(line):
    """一行要不要人看：block / check（还没确认）/ None"""
    lv = {x[0] for x in line["flags"]}
    if BLOCK in lv:
        return BLOCK
    if CHECK in lv and not line.get("acked"):
        return CHECK
    return None


# ===================================================================== 一张分货任务
def build_task(order, plan, arrivals, barcodes=None, transfers=None, cover=None, sales=None, edits=None, links=None):
    """
    order: {id, date, supplier, status, bms_of, file}；plan: read_plan 的结果（None = 找不到分货单）；
    arrivals: 对到这张单的入库单；transfers: {(门店号, 编号): [(日期, 件数)]} BMS 调给门店的；
    cover / sales: {编号: {门店号: 天数 / 件数}}（给少到 / 多到的建议）；edits: 本机记的人工修改（load_edits）；
    links: 人确认过的换条码（load_links）：到的是新编号 / 新条码，按原商品算到货
    """
    plan = plan or {"items": [], "stores": []}
    full = plan
    stores, stores_how = bms_stores(order, plan)
    if stores_how != "plan":                 # 只算凑这张 BMS 的门店（过渡期同事的 5PDV 文件五家店都在，有的店是直接送门店的）
        plan = restrict_plan(plan, stores)
    idx = PlanIndex(plan["items"], barcodes)
    edits = edits or {}
    yes = (links or {}).get("yes") or {}
    got, extra, how, swapped = {}, {}, {}, {}
    for a in arrivals:
        for x in a["lines"]:
            if x["qty"] == 0:
                continue
            it, h = idx.find(x, barcodes)
            lk = yes.get(link_id(x))
            if lk and not (it is not None and it["planned"]):   # 换了条码、人确认过是同一商品（分货单上订了这个新编号的照旧）
                old = next((i for i in plan["items"] if i["key"] == lk.get("old_key")), None)
                if old is None:
                    old, _h = idx.find({"code": lk.get("old_code"), "ean": lk.get("old_ean"), "sup_code": lk.get("old_sc")})
                if old is not None:
                    it, h = old, "link"
                    swapped.setdefault(it["key"], []).append({"id": link_id(x), "code": x.get("code") or "",
                                                               "ean": x.get("ean") or "", "desc": x.get("desc") or ""})
            if it is not None:
                got[it["key"]] = got.get(it["key"], 0) + x["qty"]
                how[it["key"]] = h
            else:
                k = "x" + (x.get("code") or x.get("ean") or sup_code_key(x.get("sup_code")) or x.get("desc", ""))
                e = extra.setdefault(k, {"key": k, "code": x.get("code") or "", "ean": x.get("ean") or "",
                                         "sup_code": x.get("sup_code") or "", "desc": x.get("desc") or "",
                                         "pack": 0, "price": x.get("price") or 0.0, "planned": {}, "qty": 0})
                e["qty"] += x["qty"]
    first = min((a["date"] for a in arrivals if a.get("date")), default=None)
    lines, zero = [], []
    for it in plan["items"]:
        if not it["planned"]:
            if it["key"] in got:          # 分货单上有这一行但没订（或订的店不在这张 BMS 里）、到了 → 和订单外商品一样先补原款
                zero.append((it, got[it["key"]], how.get(it["key"])))
            continue
        ln = _line(it, got.get(it["key"], 0), how.get(it["key"]), cover, sales, edits, transfers, first)
        if it["key"] in swapped:
            ln["swap_in"] = swapped[it["key"]]
            ln["flags"] = checks(ln)
        lines.append(ln)
    gap = {}                  # 这张单上各店原款还差几件（没到 / 少到）→ 换来的款先补给它们
    for x in lines:
        for s, p in x["planned"].items():
            d = p - x["suggested"].get(s, 0)
            if d > 0:
                gap[s] = gap.get(s, 0) + d
    zero += [(e, e["qty"], None) for e in extra.values()]
    for e, qty, h in sorted(zero, key=lambda z: -z[1]):
        ln = _line(e, qty, h, cover, sales, edits, transfers, first, prefer=gap)
        for s, n in ln["suggested"].items():
            if s in gap:
                gap[s] = max(0, gap[s] - n)
        lines.append(ln)
    # 疑似换条码：到了但分货单上没订的（订单外，含分货单上有这一行但没订件数的）× 订了没到的
    missing = [x for x in lines if x["kind"] == MISSING and x["P"] > 0]
    by_key = {x["key"]: x for x in lines}
    for ek, (mk, sc, why) in find_swaps([x for x in lines if x["kind"] == EXTRA], missing, _rejected(links)).items():
        ln, m = by_key[ek], by_key[mk]
        ln["swap"] = {"key": mk, "code": m["code"], "ean": m["ean"], "sup_code": m["sup_code"], "desc": m["desc"],
                      "score": sc, "why": why}
        m["swap_from"] = {"key": ek, "desc": ln["desc"], "score": sc}
        ln["flags"] = checks(ln)
        m["flags"] = checks(m)
    t = {"id": order["id"], "order": order, "plan_stores": full.get("stores") or [], "has_plan": bool(plan["items"]),
         "arrivals": arrivals, "first_arrival": first, "lines": lines, "stores": stores, "stores_how": stores_how,
         "planned_all": sum(sum(it["planned"].values()) for it in full["items"]),
         "stores_guess": guess_stores(lines, stores) if stores_how == "plan" else []}
    t.update(summary(t))
    return t


def bms_stores(order, plan):
    """
    这张 BMS 单算哪几家店 → (门店号列表, 来源)：人手动指定的（"manual"）> 订单跟踪写的凑单门店 bms_of（"tracking"，
    比分货单上的门店少才用）> 分货单上所有门店（"plan"）。
    """
    ps = [str(s) for s in (plan or {}).get("stores") or []]
    st = sorted({str(s) for s in order.get("stores_set") or [] if str(s) in STORES})
    if st:
        return st, "manual"
    bo = sorted({str(s) for s in order.get("bms_of") or [] if str(s) in STORES})
    if bo and ps and set(bo) < set(ps):
        return bo, "tracking"
    return ps, "plan"


def restrict_plan(plan, stores):
    """分货单只留这几家店的件数（别的店那几行变成没订；到了就算订单外商品）"""
    keep = {str(s) for s in stores}
    items = []
    for it in plan["items"]:
        x = dict(it)
        x["planned"] = {s: n for s, n in it["planned"].items() if s in keep}
        items.append(x)
    return dict(plan, items=items, stores=[s for s in plan.get("stores") or [] if s in keep] or sorted(keep))


def guess_stores(lines, stores):
    """
    分货单上的门店比实际凑这张 BMS 的多时（过渡期同事做的 5PDV 文件，有的店直接送门店），按到货推测是哪几家：
    只订给一家店的商品到了 ≥ GUESS_SHARE（件数）→ 这家在；一件都没到 / 到得很少 → 不在。没有只订给它的商品的店照算在内。
    → 推测的门店号列表；看不出来 / 和分货单一样 → []
    """
    P, A = {}, {}
    for x in lines:
        ks = [s for s, n in x["planned"].items() if n > 0]
        if len(ks) == 1:
            P[ks[0]] = P.get(ks[0], 0) + x["P"]
            A[ks[0]] = A.get(ks[0], 0) + min(x["A"], x["P"])
    out = sorted(str(s) for s in stores if str(s) not in P or A.get(str(s), 0) >= GUESS_SHARE * P[str(s)])
    return out if out and len(out) < len(stores) else []


def _line(it, arrived, how, cover, sales, edits, transfers, first, prefer=None):
    code = it.get("code") or ""
    if not it["planned"] and float(it.get("price") or 0) < FREE_EUR:
        prefer = None                      # 目录 / 赠品不拿来补原款没到的店
    alloc, bms, kind = suggest(it["planned"], arrived, it.get("pack"), (cover or {}).get(code), (sales or {}).get(code),
                               prefer)
    sug = dict(alloc)
    ed = edits.get(it["key"]) or {}
    for s in STORES:
        if s in ed:
            alloc[s] = int(ed[s])
    if "bms" in ed:
        bms = int(ed["bms"])
    elif any(s in ed for s in STORES):
        bms = arrived - sum(v for v in alloc.values())
    cnt = ed.get("cnt")                    # BMS 扫码枪上点到的件数（和入库单不一样时，扫码枪改了就算数）
    alloc = {s: n for s, n in alloc.items() if n or s in it["planned"]}
    ln = {"key": it["key"], "code": code, "ean": it.get("ean") or "", "sup_code": it.get("sup_code") or "",
          "desc": it.get("desc") or "", "pack": int(it.get("pack") or 0), "price": float(it.get("price") or 0.0),
          "planned": dict(it["planned"]), "P": sum(it["planned"].values()), "A": int(arrived), "how": how,
          "kind": kind, "suggested": sug, "alloc": alloc, "bms": bms, "edited": bool(ed),
          "acked": bool(ed.get("ok")), "by": ed.get("by") or "", "done": done_of(transfers, code, first),
          "counted": int(cnt) if cnt is not None and int(cnt) != int(arrived) else None}
    ln["flags"] = checks(ln)
    return ln


def done_of(transfers, code, first):
    """这个商品入库以后 DONE_DAYS 天里 BMS 调给各店的件数 {门店号: 件}"""
    if not transfers or not code or not first:
        return {}
    out = {}
    for s in STORES:
        for d, n in transfers.get((s, code), ()):
            if first <= d <= first + timedelta(days=DONE_DAYS):
                out[s] = out.get(s, 0) + n
    return {s: n for s, n in out.items() if n}


def summary(t):
    """一张单的状态和数字"""
    ls = t["lines"]
    arrived = sum(x["A"] for x in ls)
    done = sum(sum(x["done"].values()) for x in ls)
    review = sum(1 for x in ls if level(x))
    blocks = sum(1 for x in ls if level(x) == BLOCK)
    if arrived and done >= arrived * 0.95:
        state = DONE
    elif done > 0:
        state = PARTLY
    elif review or not t.get("has_plan") or t.get("stores_guess"):
        state = REVIEW
    else:
        state = TODO
    value = sum(x["A"] * x["price"] for x in ls)
    diff = [x for x in ls if x["done"] and any(x["done"].get(s, 0) != x["alloc"].get(s, 0) for s in STORES)]
    return {"state": state, "arrived": arrived, "planned": sum(x["P"] for x in ls), "done_pcs": done,
            "review": review + (1 if t.get("stores_guess") else 0), "blocks": blocks, "value": round(value, 2), "n_lines": len(ls),
            "n_diff_done": len(diff),
            "per_store": {s: sum(x["alloc"].get(s, 0) for x in ls) for s in STORES},
            "bms_left": sum(x["bms"] for x in ls)}


def compare_done(t):
    """已经调拨的单：程序的建议 和 实际调拨 一样吗 → [(行, {门店号: (建议, 实际)})]（回放核对 / 分货核对用）"""
    out = []
    for x in t["lines"]:
        d = {s: (x["suggested"].get(s, 0), x["done"].get(s, 0)) for s in STORES
             if x["suggested"].get(s, 0) != x["done"].get(s, 0)}
        if d:
            out.append((x, d))
    return out


def finish(t):
    """重算一张单的汇总（改了件数 / 确认以后）；对单没把握的多算一个要看的"""
    t.update(summary(t))
    if not t.get("sure", True):
        t["review"] += 1
        if t["state"] == TODO:
            t["state"] = REVIEW
    return t


def apply_edit(task, key, field, value):
    """
    在已经算好的单子上改一格（页面上改件数 / 确认用，不用重读数据库）：field = 门店号 / "bms" / "ok"。
    和 set_edit 记的一样，下次读的时候 _line 会照这个改
    """
    ln = next(x for x in task["lines"] if x["key"] == key)
    if field == "ok":
        ln["acked"] = bool(value)
    elif field == "bms":
        ln["bms"] = int(value)
        ln["edited"] = True
    else:
        ln["alloc"][field] = int(value)
        ln["bms"] = (ln["A"] if ln.get("counted") is None else ln["counted"]) - sum(ln["alloc"].values())
        ln["edited"] = True
    ln["flags"] = checks(ln)
    return finish(task)


# ===================================================================== 人工修改（第一期只记在本机）
def plan_cache_path():
    from settings import app_dir
    return os.path.join(app_dir(), "cache", "bms_split_plans.json")


class PlanCache:
    """
    读过的分货单记下来（文件路径 + 大小 + 修改时间 → read_plan 的结果）：文件没变就不再打开（2026-12-02 用户「为什么这么慢」）。
    文件改过（同事改了箱数）大小 / 时间就变了 → 重读。缓存读不了 / 写不了都当没有缓存，不影响结果
    """

    def __init__(self, path=None):
        self.path = path
        self.data, self.used, self.changed = {}, set(), False
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("ver") == PLAN_CACHE_VER and isinstance(d.get("files"), dict):
                self.data = d["files"]
        except (OSError, ValueError):
            pass

    @staticmethod
    def _sig(path):
        s = os.stat(path)
        return [s.st_size, round(s.st_mtime, 3)]

    def get(self, path, read_fn):
        k = os.path.normcase(os.path.abspath(path))
        self.used.add(k)
        try:
            sig = self._sig(path)
        except OSError:
            sig = None
        e = self.data.get(k)
        if sig and isinstance(e, dict) and e.get("sig") == sig and isinstance(e.get("plan"), dict):
            return e["plan"], True
        plan = read_fn(path)
        if sig:
            self.data[k] = {"sig": sig, "plan": plan}
            self.changed = True
        return plan, False

    def save(self):
        """只留这次用到的文件（旧单子过了 90 天自动清掉）"""
        if not self.path:
            return
        keep = {k: v for k, v in self.data.items() if k in self.used}
        if not self.changed and len(keep) == len(self.data):
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                json.dump({"ver": PLAN_CACHE_VER, "files": keep}, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError:
            pass


def edits_path():
    from settings import app_dir
    return os.path.join(app_dir(), "cache", "bms_split_edits.json")


def load_edits(path=None):
    p = path or edits_path()
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_edits(data, path=None):
    p = path or edits_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def set_edit(data, task_id, key, field, value, by=""):
    """改一个格子（field = 门店号 / "bms" / "ok"）；改回和建议一样的也照记（人看过了）"""
    e = data.setdefault(str(task_id), {}).setdefault(key, {})
    e[field] = value
    e["by"] = by
    e["at"] = datetime.now().isoformat(timespec="seconds")
    return data


def clear_edits(data, task_id, key=None):
    if key is None:
        data.pop(str(task_id), None)
    else:
        (data.get(str(task_id)) or {}).pop(key, None)
    return data


# ===================================================================== 读数据（数据库只读 + 订单跟踪 + 订单文件）
def _in(n):
    return ", ".join(["%s"] * n)


def _chunks(xs, n=CHUNK):
    xs = list(xs)
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def query_arrivals(db, since):
    """BMS 的入库单（Tipo CA）since 以后 → [{id, date, invoice, supplier_id, supplier, lines: [{code, ean, desc, qty, price, sup_code}]}]"""
    import reorder_service as R
    df = R.read_sql_retry(
        "SELECT l.ListaId AS lid, DATE(l.Cdata) AS d, c.Fnumero AS inv, l.Fornitore AS fid, f.Nome AS fname, "
        "l.CodArticolo AS code, l.CodBarre AS ean, l.Descrizione AS descr, l.Quantita AS qty, l.Prezzo_A AS price, "
        "l.CodArticoloForn AS sc FROM caricolistalist l LEFT JOIN caricolista c ON c.ListaId = l.ListaId "
        "LEFT JOIN fornitore f ON f.IDFornitore = l.Fornitore "
        "WHERE l.Negozio = %s AND l.Tipo = 'CA' AND l.Cdata >= %s ORDER BY l.ListaId, l.l",
        db, (BMS_NEGOZIO, since.isoformat()))
    return arrivals_from_rows(df.to_dict("records"))


def arrivals_from_rows(rows):
    out = {}
    for r in rows:
        lid = r.get("lid")
        if lid is None:
            continue
        a = out.get(lid)
        if a is None:
            a = out[lid] = {"id": int(lid), "date": _d(r.get("d")), "invoice": str(r.get("inv") or "").strip(),
                            "supplier_id": int(r.get("fid") or 0), "supplier": str(r.get("fname") or "").strip(),
                            "lines": []}
        a["lines"].append({"code": code_key(r.get("code")), "ean": ean_key(r.get("ean")),
                           "desc": str(r.get("descr") or "").strip(), "qty": int(_num(r.get("qty"))),
                           "price": _num(r.get("price")), "sup_code": sup_code_key(r.get("sc"))})
    return list(out.values())


def query_barcodes(db, codes):
    """{编号: [条码…]}（codbarre，不要 66 / 55 开头的内部码）"""
    import reorder_service as R
    out = {}
    codes = sorted({int(c) for c in codes if str(c).isdigit()})
    for ch in _chunks(codes):
        df = R.read_sql_retry(f"SELECT CodArticolo AS c, CodBarre AS b FROM codbarre WHERE CodArticolo IN ({_in(len(ch))})",
                              db, tuple(ch))
        for r in df.to_dict("records"):
            b = ean_key(r.get("b"))
            if b and not b.startswith(EXCLUDE_PREFIXES):
                out.setdefault(str(int(r["c"])), [])
                if b not in out[str(int(r["c"]))]:
                    out[str(int(r["c"]))].append(b)
    return out


def image_ean(line, barcodes=None):
    """商品图片用哪个条码：这一行自己的条码（订单文件 / 入库单上的），没有就用数据库里这个编号的第一个条码。
    不拿内部编号去取图（编号也是数字，会取到别的商品的图）"""
    e = line.get("ean") or ""
    if e:
        return e
    bs = (barcodes or {}).get(line.get("code") or "") or ()
    return bs[0] if bs else ""


def query_transfers(db, since):
    """BMS 调给门店（Negozio 0、Tipo UI、Fornitore = 门店号，件数负的）→ {(门店号, 编号): [(日期, 件数)]}"""
    import reorder_service as R
    df = R.read_sql_retry(
        "SELECT Fornitore AS s, CodArticolo AS c, DATE(Cdata) AS d, SUM(Quantita) AS q FROM caricolistalist "
        "WHERE Negozio = %s AND Tipo = 'UI' AND Cdata >= %s AND Fornitore BETWEEN 1 AND 5 "
        "GROUP BY Fornitore, CodArticolo, DATE(Cdata)", db, (BMS_NEGOZIO, since.isoformat()))
    out = {}
    for r in df.to_dict("records"):
        try:
            k = (str(int(r["s"])), str(int(r["c"])))
        except (TypeError, ValueError):
            continue
        n = -int(_num(r.get("q")))
        if n:
            out.setdefault(k, []).append((_d(r.get("d")), n))
    return out


def query_stock_sales(db, codes, today=None, days=SALES_DAYS):
    """→ (cover {编号: {门店号: 库存能卖几天}}, sales {编号: {门店号: 最近 days 天卖了几件}})"""
    import reorder_service as R
    today = today or date.today()
    since = today - timedelta(days=days)
    codes = sorted({int(c) for c in codes if str(c).isdigit()})
    stock, sales = {}, {}
    for ch in _chunks(codes):
        df = R.read_sql_retry(f"SELECT CodArticolo AS c, G1, G2, G3, G4, G5 FROM giacenza WHERE CodArticolo IN ({_in(len(ch))})",
                              db, tuple(ch))
        for r in df.to_dict("records"):
            stock[str(int(r["c"]))] = {s: _num(r.get("G" + s)) for s in STORES}
        for y in sorted({since.year, today.year}):
            try:
                df = R.read_sql_retry(
                    f"SELECT CodArticolo AS c, Negozio AS n, SUM(Qta) AS q FROM vendite_list_{y} WHERE Data >= %s "
                    f"AND Qta > 0 AND CodArticolo IN ({_in(len(ch))}) GROUP BY CodArticolo, Negozio",
                    db, (since.isoformat(),) + tuple(ch))
            except Exception:
                if y == today.year:
                    raise
                continue
            for r in df.to_dict("records"):
                try:
                    c, n = str(int(r["c"])), str(int(r["n"]))
                except (TypeError, ValueError):
                    continue
                if n in STORES:
                    sales.setdefault(c, {})
                    sales[c][n] = sales[c].get(n, 0) + _num(r.get("q"))
    cover = {}
    for c in set(stock) | set(sales):
        cover[c] = {}
        for s in STORES:
            per_day = (sales.get(c, {}).get(s, 0)) / days
            st = (stock.get(c) or {}).get(s, 0)
            cover[c][s] = (st / per_day) if per_day > 0 else (0.0 if st <= 0 else 9999.0)
    return cover, sales


def bms_orders(rows, today=None, days=ORDER_DAYS):
    """订单跟踪里最近 days 天的 BMS 单（凑单那张，不是每家店那一份；不要作废 / 取消的）"""
    today = today or date.today()
    out = []
    for r in rows:
        if str(r.get("store")) != "BMS" or r.get("share") or not r.get("date"):
            continue
        if r.get("status") in ("void", "cancel", "deter", "draft"):   # 草稿还没发，不会到货
            continue
        if (today - r["date"]).days > days:
            continue
        out.append(r)
    return out


def shared_marker_path():
    import bms_split_notes as N
    return N.marker_path()


def notes_for(settings, me=None, migrate=True):
    """
    人工记录（改的件数、确认、手动分货、换分货单、凑单门店、换条码确认）：设置了订单跟踪文件夹 → 同步文件夹里共享的
    （bms_split_notes.SharedNotes，第一次用时把这台电脑以前本机记的搬过去）；没设置 → 本机（和第一期一样）
    """
    import bms_split_notes as N
    if not me:
        import bal_actions as BA
        me = BA.me_of(settings)
    f = N.folder_of(settings)
    if not f:
        return N.LocalNotes(edits_path(), manual_path(), links_path(), me=me).reload()
    n = N.SharedNotes(f, me=me).reload()
    if migrate:
        try:
            n.import_local(load_edits(edits_path()), load_manual(manual_path()), load_links(links_path()),
                           marker=shared_marker_path())
        except OSError:
            pass                                     # 搬不了下次再搬（标记没写）
    return n


def load(settings, db=None, st=None, today=None, log=None, progress=None, read_plan_fn=None, cache_path=None,
         notes=None):
    """
    读全部：→ {"tasks": [到了货的 BMS 单的分货任务], "unmatched": [对不上 BMS 单的入库单], "errors": [...]}
    progress(步骤号, 文字, 细节=None, 这一步做了几成=None)。在后台线程里调。
    分货单读过的记在 cache_path（默认 plan_cache_path()；传了 read_plan_fn 又没传 cache_path 就不用缓存，测试用）
    """
    import order_record as REC
    import order_tracking as OT
    import reorder_service as R
    import commands as C
    today = today or date.today()
    log = log or (lambda *a: None)
    progress = progress or (lambda *a: None)
    notes = notes if notes is not None else notes_for(settings)       # 人工记录（共享的 / 没设置订单跟踪文件夹就本机）
    if cache_path is None and read_plan_fn is None:
        cache_path = plan_cache_path()
    read_plan_fn = read_plan_fn or read_plan
    cache = PlanCache(cache_path)
    errors = []
    progress(0, "订单跟踪")
    st = st or C.tracking_store(settings)
    rows = OT.rows(st, today)
    orders = bms_orders(rows, today)
    progress(1, "数据库：BMS 入库和调拨")
    own_db = db is None
    db = db or R.make_db(settings.get("db") or None)
    try:
        since = today - timedelta(days=ORDER_DAYS)
        arrivals = query_arrivals(db, since)
        transfers = query_transfers(db, since)
        progress(2, "订单文件（分货单）")
        root = REC.record_root(settings)
        files = REC.list_files(root, today, days=ORDER_DAYS + 30)
        resolved = REC.resolve(orders, files, root)
        plans, paths = {}, {}
        # 订单跟踪里没记成 BMS 单（或记成作废 / 草稿）、但 06 总仓文件夹里有订单文件的 → 也拿来对（2026-12 回放：
        # ANDAY / Clementoni / PTS / EURSHOES 的货到了 BMS，订单跟踪里那几张是作废或草稿）
        used = {os.path.normcase(f["path"]) for f, _h in resolved.values() if f}
        for f in files:
            if f.get("store") != "C" or os.path.normcase(f["path"]) in used or not f.get("words"):
                continue
            oid = "f:" + f["rel"]
            orders.append({"id": oid, "date": f["date"], "supplier": " ".join(f["words"]), "status": None,
                           "store": "BMS", "file": f["path"], "from_file": True})
            resolved[oid] = (f, "folder")
        claimed, todo = set(), []
        for o in orders:
            f, how = resolved.get(o["id"], (None, "none"))
            if not f:
                continue
            k = os.path.normcase(f["path"])
            if k in claimed:      # 两张单认到同一个文件（FHP VILEDA / GIMI 同一天）：只给先认的那张，免得一批货挂两张单
                continue
            claimed.add(k)
            todo.append((o, f, how))
        man = notes.manual
        for o in orders:                       # 人手动换过分货单的单子
            p = notes.path(man["plans"].get(str(o["id"])))
            if p and os.path.exists(p):
                todo = [x for x in todo if x[0]["id"] != o["id"]]
                todo.append((o, {"path": p}, "manual"))
        hits = 0
        for n, (o, f, how) in enumerate(todo):
            progress(2, "订单文件（分货单）", f"{n + 1}/{len(todo)}  {os.path.basename(f['path'])}", n / max(1, len(todo)))
            try:
                plans[o["id"]], hit = cache.get(f["path"], read_plan_fn)
                hits += hit
                paths[o["id"]] = (f["path"], how)
            except Exception as e:
                errors.append(f"{o['supplier']} {o['date']:%d/%m}：订单文件读不了（{e}）")
                log(f"⚠ BMS 分货：{f['path']} 读不了：{e}")
        manual = []                            # 手动分货：上传的入库记录文件 + 分货单
        for u in man["uploads"]:
            try:
                u = dict(u, receipt=notes.path(u["receipt"]), plan=notes.path(u["plan"]))
                a = read_receipt(u["receipt"], u.get("supplier") or "")
                pl, _hit = cache.get(u["plan"], read_plan_fn)
                manual.append((u, a, pl))
            except Exception as e:
                errors.append(f"手动分货 {os.path.basename(u.get('receipt') or '')}：读不了（{e}）")
        cache.save()
        log(f"BMS 分货：{len(todo)} 个订单文件，{hits} 个没变（用上次读的），{len(todo) - hits} 个重新读")
        progress(3, "商品条码")
        codes = {x["code"] for a in arrivals for x in a["lines"] if x["code"]}
        codes |= {it["code"] for p in plans.values() for it in p["items"] if it["code"]}
        codes |= {x["code"] for _u, a, pl in manual for x in a["lines"] + pl["items"] if x["code"]}
        barcodes = query_barcodes(db, codes) if codes else {}
        progress(4, "对单")
        indexes = {oid: PlanIndex(p["items"], barcodes) for oid, p in plans.items()}
        m = match_arrivals(arrivals, orders, indexes, barcodes)
        by_order, unmatched = {}, []
        for a in arrivals:
            mm = m[a["id"]]
            a["match"] = mm
            if mm["order"]:
                by_order.setdefault(mm["order"], []).append(a)
            else:
                unmatched.append(a)
        # 要给建议的商品（少到 / 多到 / 订单外）才查库存和销量
        need = set()
        for oid, arr in by_order.items():
            t0 = build_task(_order_info(_row(orders, oid), paths.get(oid)), plans.get(oid), arr, barcodes)
            need |= {x["code"] for x in t0["lines"] if x["kind"] in (SHORT, OVER, EXTRA) and x["code"]}
        for u, a, pl in manual:
            t0 = build_task(manual_order(u, a), pl, [a], barcodes)
            need |= {x["code"] for x in t0["lines"] if x["kind"] in (SHORT, OVER, EXTRA) and x["code"]}
        progress(5, "门店库存和销量")
        cover, sales = query_stock_sales(db, need, today) if need else ({}, {})
    finally:
        if own_db:
            try:
                db.engine.dispose()
            except Exception:
                pass
    edits, links = notes.edits, notes.links
    ctx = {"barcodes": barcodes, "transfers": transfers, "cover": cover, "sales": sales}
    tasks = []
    for oid, arr in by_order.items():
        info = _order_info(_row(orders, oid), paths.get(oid))
        info["stores_set"] = list(man["stores"].get(str(oid)) or [])
        t = build_task(info, plans.get(oid), arr, barcodes, transfers, cover, sales, edits.get(str(oid)), links)
        t["sure"] = all(a["match"]["sure"] for a in arr)
        t["_plan"] = plans.get(oid)
        tasks.append(finish(t))
    for u, a, pl in manual:
        mo = manual_order(u, a)
        mo["stores_set"] = list(man["stores"].get(str(u["id"])) or [])
        t = build_task(mo, pl, [a], barcodes, transfers, cover, sales, edits.get(u["id"]), links)
        t["_plan"] = pl
        tasks.append(finish(t))
    tasks.sort(key=lambda t: (t["state"] == DONE, -(t["first_arrival"] or date.min).toordinal()))
    unmatched.sort(key=lambda a: a["date"] or date.min, reverse=True)
    return {"tasks": tasks, "unmatched": unmatched, "errors": errors, "today": today,
            "orders": orders, "barcodes": barcodes, "ctx": ctx, "notes": notes}


def manual_order(u, a):
    return {"id": u["id"], "date": a["date"], "supplier": u.get("supplier") or a["supplier"], "status": None,
            "bms_of": [], "amount": None, "file": u["plan"], "file_how": "manual", "from_file": False,
            "manual": True, "receipt": u["receipt"]}


def rebuild(task, ctx, edits=None, links=None, plan=None):
    """改了换条码确认 / 换了分货单以后，不重读数据库重算这一张（ctx = load 返回的 ctx）"""
    pl = plan if plan is not None else task.get("_plan")
    t = build_task(task["order"], pl, task["arrivals"], ctx.get("barcodes"), ctx.get("transfers"), ctx.get("cover"),
                   ctx.get("sales"), (edits or {}).get(str(task["id"])), links)
    t["sure"] = task.get("sure", True)
    t["_plan"] = pl
    return finish(t)


def _row(orders, oid):
    return next(o for o in orders if o["id"] == oid)


def _order_info(r, path_how=None):
    p, how = path_how or (None, "none")
    return {"id": r["id"], "date": r["date"], "supplier": r.get("supplier") or "", "status": r.get("status"),
            "bms_of": list(r.get("bms_of") or []), "amount": r.get("amount"), "file": p, "file_how": how,
            "from_file": bool(r.get("from_file"))}


# ===================================================================== 导出门店分货清单（意大利文，给 BMS 拣货 / 门店）
def export(task, path, today=None):
    """一张单 → Excel：总表（一个商品一行、五家店横着排，拣货用）+ 每家店一页"""
    import xlsx_report as X
    today = today or date.today()
    o = task["order"]
    sub = f"CASA&TE · BMS · {o['supplier']} · ordine {o['date']:%d/%m/%Y} · " \
          f"arrivo {(task['first_arrival'] or today):%d/%m/%Y} · " + \
          ", ".join(f"fatt. {a['invoice']}" for a in task["arrivals"] if a.get("invoice"))
    wb = X.new_book()
    lines = [x for x in task["lines"] if x["A"] > 0]
    cols = [X.Col("Cod.Art.", 11), X.Col("EAN", 16, "ean"), X.Col("Descrizione", 40, bold=True),
            X.Col("PZ*COLLI", 9, "num"), X.Col("Arrivato", 10, "num")] + \
        [X.Col(STORE_NAMES[s], 12, "num", "sup") for s in STORES] + [X.Col("Resta BMS", 10, "num", "warn"),
                                                                       X.Col("Nota", 30)]
    rows, marks = [], {}
    for i, x in enumerate(lines):
        note = "; ".join(t for lv, t in x["flags"] if lv != INFO) if level(x) else ""
        rows.append([x["code"], x["ean"], x["desc"], x["pack"] or None, x["A"]] +
                    [x["alloc"].get(s) or None for s in STORES] + [x["bms"] or None, note])
        if level(x) == BLOCK:
            marks[(i, 2)] = "RED"
        elif level(x) == CHECK:
            marks[(i, 2)] = "AMBER"
    X.add_sheet(wb, "Distribuzione", "Distribuzione merce BMS", sub, cols, rows, marks=marks)
    for s in STORES:
        mine = [x for x in lines if x["alloc"].get(s)]
        if not mine:
            continue
        r2 = [[x["code"], x["ean"], x["desc"], x["pack"] or None, x["alloc"][s], boxes_text(x["alloc"][s], x["pack"])]
              for x in mine]
        X.add_sheet(wb, STORE_NAMES[s], f"{STORE_NAMES[s]} · da BMS", sub,
                    [X.Col("Cod.Art.", 11), X.Col("EAN", 16, "ean"), X.Col("Descrizione", 40, bold=True),
                     X.Col("PZ*COLLI", 9, "num"), X.Col("Pezzi", 9, "num"), X.Col("Colli", 16)], r2)
    wb.save(path)
    return path


def export_links(links, path):
    """人确认过的换条码 → Excel（给负责录数据的人在管理系统里把新条码关联到原商品；程序只读数据库，不自己加）"""
    import xlsx_report as X
    rows = []
    for lid, r in sorted((links or {}).get("yes", {}).items(), key=lambda kv: kv[1].get("at") or ""):
        rows.append([r.get("supplier") or "", r.get("old_code") or "", r.get("old_ean") or "", r.get("old_desc") or "",
                     r.get("new_code") or "", r.get("new_ean") or "", r.get("new_desc") or "", r.get("by") or "",
                     (r.get("at") or "")[:16].replace("T", " ")])
    wb = X.new_book()
    X.add_sheet(wb, "Nuovi EAN", "Nuovi codici a barre da collegare",
                f"CASA&TE · BMS · {date.today():%d/%m/%Y} · {len(rows)}",
                [X.Col("Fornitore", 22), X.Col("Cod.Art. originale", 14), X.Col("EAN originale", 16, "ean"),
                 X.Col("Descrizione originale", 36, bold=True), X.Col("Cod.Art. arrivato", 14),
                 X.Col("EAN arrivato", 16, "ean"), X.Col("Descrizione arrivata", 36), X.Col("Confermato da", 14),
                 X.Col("Data", 16)], rows)
    wb.save(path)
    return len(rows)


def check_export(task, path):
    """导出的文件存好以后再和程序的分配逐行核对一次（CLAUDE.md：生成文件 → 发出去之前一定核对）→ 对不上的说明列表"""
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb["Distribuzione"]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()
    hdr = next((i for i, r in enumerate(rows) if r and r[0] == "Cod.Art."), None)
    if hdr is None:
        return ["导出的文件里找不到表头"]
    want = {(x["code"], x["ean"], x["desc"]): x for x in task["lines"] if x["A"] > 0}
    seen, bad = set(), []
    for r in rows[hdr + 1:]:
        if not r or all(v in (None, "") for v in r):
            continue
        k = (str(r[0] or ""), str(r[1] or ""), str(r[2] or ""))
        x = want.get(k)
        if x is None:
            bad.append(f"文件里多了：{r[2]}")
            continue
        seen.add(k)
        vals = [int(_num(v)) for v in r[5:10]]
        if vals != [x["alloc"].get(s, 0) for s in STORES] or int(_num(r[10])) != x["bms"]:
            bad.append(f"件数对不上：{x['desc']}")
    bad += [f"文件里少了：{k[2]}" for k in want if k not in seen]
    # 每家店那一页（门店照它收货）也逐行对
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        for s in STORES:
            mine = {(x["code"], x["ean"], x["desc"]): x["alloc"][s] for x in task["lines"] if x["A"] > 0 and x["alloc"].get(s)}
            if STORE_NAMES[s] not in wb.sheetnames:
                bad += [f"{STORE_NAMES[s]} 那一页没有了"] if mine else []
                continue
            rs = [list(r) for r in wb[STORE_NAMES[s]].iter_rows(values_only=True)]
            h = next((i for i, r in enumerate(rs) if r and r[0] == "Cod.Art."), None)
            got = {}
            for r in (rs[h + 1:] if h is not None else []):
                if r and any(v not in (None, "") for v in r):
                    got[(str(r[0] or ""), str(r[1] or ""), str(r[2] or ""))] = int(_num(r[4]))
            if got != mine:
                bad.append(f"{STORE_NAMES[s]} 那一页对不上")
    finally:
        wb.close()
    return bad
