"""
已经订了、还没到货的商品（在途）——2026-11-03 用户：用共享盘「01 RECORD ORDINE」里的历史订单明细，结合采购订单跟踪，
看哪些商品已经订过但还没到货。

文件夹（settings tracking.record，默认 RECORD_DEFAULT）：
  01 FOIANO … 05 S.CONCORDIO   门店自己订的（门店采购），里面按月份分子文件夹，文件名大致是「Ordine 供应商 门店 ddmm.xlsx」
  06 RECORD CENTRALE ACQUISTI  总仓订的（总仓采购），各门店页 / GRIGLIA PER TUTTI PDV
  07 RECORD DETERSIVI …        DETERSIVO 每周比价的结果（日期 \\ 门店 \\ ORDINE \\ 确认订单_*.xlsx）

规则（用户定）：
  · 在途箱数从建议量里扣（一开始说只显示，同一天改成要扣）：总仓 / 门店采购 store_orders.apply_transit + colli_for，
    检查清单 order_check.init_boxes（整箱扣）
  · 订单跟踪里超过 MAX_DAYS（60）天还没标到货的单不算（多半是忘了点到货）
  · DETERSIVO 订单跟踪不记到货 → 不算在途；改成检查清单前把上一周的订单列出来，人勾哪些没到 → 生成扣减文件
    （deter_last_order / write_elim），原来的上传扣减文件留着
  · 2026-11-30 用户改了：「算在途没有 DETERSIVO 和非 DETERSIVO 的说法，没入库的全都要算在途」。DETERSIVO 比价的确认订单
    （下单不超过 MAX_DAYS 天）每个商品，这家店数据库里下单以后还没有供应商送货（caricolistalist CA）的 → 算在途
    （deter_transit）。检查清单用 for_check：这几天刚比完价的单（重新检查 / 重新比价时不扣自己）、
    「上周没到的」已经勾进扣减文件的商品（比价时还会再扣一次）不算，免得扣两次

一张没到货的单对哪个文件：手动指定的（订单字段 record：相对 RECORD 文件夹的路径，"-" = 没有文件）> 程序生成的订单文件
（字段 file）> 自动找（门店文件夹或 06、供应商名对得上、文件日期在下单日 −7 … +10 天，取最近的）。
不依赖界面，测试 test_order_record.py。
"""
import os
import re
import json
import difflib
import threading
import time
from datetime import date, datetime, timedelta

RECORD_DEFAULT = r"D:\SynologyDrive\SynologyDrive\2 Griglia per gli ordini\01 RECORD ORDINE"
MAX_DAYS = 60            # 下单超过这么多天还没标到货：不算在途
SCAN_DAYS = 90           # 只看最近这么多天的订单文件（旧文件不读，省时间）
DATE_BEFORE, DATE_AFTER = 7, 10      # 文件日期在下单日前 7 天 … 后 10 天
CACHE_VER = 2           # 2：明细多了单价（price，订单文件改过 → 金额跟着算）
OPEN_STATES = ("ordered", "confirmed", "shipped", "partial", "stuck")
STORE_DIRS = {"01": "1", "02": "2", "03": "3", "04": "4", "05": "5", "06": "C", "07": "D"}
STORE_NAMES = {"1": "FOIANO", "2": "MARLIA", "3": "S.FILIPPO", "4": "S.MARCO", "5": "S.CONCORDIO"}
NO_FILE = "-"
# 文件名里不是供应商名的词
_STOP = set("""ORDINE ORDINI ORD SCHEDA COPY COPIA FOIANO CAPANNORI MARLIA MARLYA PDV BMS BATCH SAN S SANFILIPPO FILIPPO
MARCO CONCORDIO SMARCO SFILIPPO SCONCORDIO URGENTE STAGIONALE PROMO CONFERMA NON ARRIVA MINIMO INVERNALE ESTIVO
SPA SRL SAS SNC XLSX XLS DI E C A SOCIO UNICO SOC COOPERATIVA""".split())


# ===================================================================== 小工具
def ean_key(v):
    s = str(v or "").strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s.lstrip("0") if s.isdigit() else ""


def code_key(v):
    if isinstance(v, float) and v == int(v):
        v = int(v)
    return str(v or "").strip()


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        try:
            return float(str(v).replace(",", "."))
        except (TypeError, ValueError):
            return 0.0


def folder_store(rel):
    """相对 RECORD 文件夹的路径 → "1".."5"（门店文件夹）/ "C"（06 总仓）/ "D"（07 DETERSIVO）/ None"""
    top = re.split(r"[\\/]", str(rel or ""), maxsplit=1)[0].strip()
    return STORE_DIRS.get(top[:2]) if top[:2].isdigit() else None


def file_date(name, mtime):
    """
    文件名里的日期（「… 2610.xlsx」= 26/10，「07.08」，「201026」= 20/10/26，「10626」= 10/6/26）；
    只认修改日期前 30 天 … 后 3 天之内的（「0726_batch」「2308_batch」这种是模板的版本，不是下单日）。认不出 → 修改日期
    """
    mt = mtime if isinstance(mtime, date) else datetime.fromtimestamp(mtime).date()
    base = re.sub(r"\.(xlsx|xlsm|xls|et)$", "", os.path.basename(str(name)), flags=re.I)
    best = None
    cands = []
    for m in re.finditer(r"(?<!\d)(\d{1,2})[._\-/](\d{1,2})(?:[._\-/](\d{2,4}))?(?!\d)", base):
        cands.append((int(m.group(1)), int(m.group(2))))
    for m in re.finditer(r"(?<!\d)(\d{3,6})(?!\d)", base):
        s = m.group(1)
        if len(s) == 4:
            cands.append((int(s[:2]), int(s[2:])))
        elif len(s) == 3:
            cands.append((int(s[:1]), int(s[1:])))
        elif len(s) == 6:
            cands.append((int(s[:2]), int(s[2:4])))
        elif len(s) == 5:
            cands.append((int(s[:1]), int(s[1:3])))
    for dd, mm in cands:
        for y in (mt.year, mt.year - 1):
            try:
                d = date(y, mm, dd)
            except ValueError:
                continue
            diff = (mt - d).days
            if -3 <= diff <= 30 and (best is None or abs(diff) < abs((mt - best).days)):
                best = d
    return best or mt


def name_words(name):
    """文件名 → 可能是供应商名的词（大写）"""
    base = re.sub(r"\.(xlsx|xlsm|xls|et)$", "", os.path.basename(str(name)), flags=re.I)
    base = re.sub(r"\(\d+\)", " ", base)
    out = []
    for w in re.split(r"[^A-Za-z0-9'À-ÿ]+", base):
        u = w.upper().strip("'")
        if len(u) < 2 or u in _STOP or u.isdigit() or re.fullmatch(r"\d+PDV|\d+[A-Z]?", u):
            continue
        out.append(u)
    return out


def _key(s):
    from order_tracking import sup_key
    return sup_key(s)


def supplier_score(supplier, words):
    """订单跟踪里的供应商名 和 文件名的词 有多像（0–1）"""
    k = _key(str(supplier or "").split("(")[0]) or _key(supplier)
    if not k or not words:
        return 0.0
    joined = "".join(_key(w) for w in words)
    if len(k) >= 3 and (k in joined or (len(k) >= 5 and k[:5] in joined)):
        return 1.0
    for w in words:
        wk = _key(w)
        if len(wk) >= 4 and (k.startswith(wk) or wk.startswith(k[:max(4, min(len(k), 6))])):
            return 0.95
    return difflib.SequenceMatcher(None, k, joined[:len(k) + 4]).ratio()


# ===================================================================== 列出文件、读明细
def list_files(root, today=None, days=SCAN_DAYS):
    """01–06 文件夹里最近 days 天的订单文件 → [{rel, path, store, date, mtime, size, words}]（rel 用 / 分隔）"""
    today = today or date.today()
    out = []
    if not root or not os.path.isdir(root):
        return out
    for dp, dns, fns in os.walk(root):
        rel_dir = os.path.relpath(dp, root)
        st_ = folder_store(rel_dir) if rel_dir != "." else None
        if rel_dir == ".":
            dns[:] = [d for d in dns if STORE_DIRS.get(d[:2]) in ("1", "2", "3", "4", "5", "C")]
            continue
        dns[:] = [d for d in dns if not d.startswith(("_", "."))]
        for fn in fns:
            if fn.startswith(("~$", ".", "Riepilogo_")) or not fn.lower().endswith((".xlsx", ".xlsm")):
                continue
            p = os.path.join(dp, fn)
            try:
                s = os.stat(p)
            except OSError:
                continue
            d = file_date(fn, s.st_mtime)
            if (today - d).days > days:
                continue
            out.append({"rel": os.path.join(rel_dir, fn).replace("\\", "/"), "path": p, "store": st_, "date": d,
                        "mtime": s.st_mtime, "size": s.st_size, "words": name_words(fn)})
    return out


def _dest_store(wb, grid):
    """GRIGLIA 页表头「Luogo di destinazione」那一格写的是哪家店"""
    import store_orders as SO
    ws = wb[grid]
    for row in ws.iter_rows(min_row=1, max_row=4, values_only=True):
        cells = list(row)
        for c, v in enumerate(cells):
            if SO._norm(v).replace(" ", "").rstrip(":") == "LUOGODIDESTINAZIONE":
                for x in cells[c + 1:c + 4]:
                    sid = SO._store_of_text(x)
                    if sid:
                        return str(sid)
    return None


def read_lines(path, folder_sid=None):
    """
    一个订单文件 → {门店号 "1".."5" / "BMS" / "?": [{ean, code, desc, colli, pack}]}（只要 Colli > 0 的行）
    有门店页（FOIANO / MARLIA …）按门店页；只有 GRIGLIA 页的（门店自己订）算在文件夹那家店，06 里的看「送货地址」；
    只有 GRIGLIA PER TUTTI PDV 的算 BMS
    """
    import store_orders as SO
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        titles = {ws.title.strip().upper(): ws.title for ws in wb.worksheets}
        sheets = [(str(sid), titles[n]) for sid, n in SO.STORE_SHEETS.items() if n in titles]
        if not sheets:
            grids = [t for k, t in titles.items() if k.startswith("GRIGLIA") and "TUTTI" not in k]
            if grids:
                sid = folder_sid if folder_sid in STORE_NAMES else (_dest_store(wb, grids[0]) or "?")
                sheets = [(sid, g) for g in grids]
            else:
                sheets = [("BMS", t) for k, t in titles.items() if k.startswith("GRIGLIA")]
        out = {}
        for sid, t in sheets:
            ws = wb[t]
            cols, hdr = SO._find_header(ws)
            if not hdr:
                continue
            for row in ws.iter_rows(min_row=hdr + 1, values_only=True):
                def g(k):
                    c = cols.get(k)
                    return row[c - 1] if c and c - 1 < len(row) else None
                n = _num(g("colli"))
                if n <= 0:
                    continue
                e, c = ean_key(g("ean")), code_key(g("code"))
                if not e and not c:
                    continue
                out.setdefault(sid, []).append({"ean": e, "code": c, "desc": str(g("desc") or "").strip(),
                                                "colli": n, "pack": _num(g("pack")) or 1, "price": _num(g("price"))})
        return out
    finally:
        wb.close()


class Index:
    """读过的订单文件明细（cache/record_index.json：相对路径 + 大小 + 修改时间一样就不再打开）"""

    def __init__(self, cache_path=None):
        self.cache_path = cache_path
        self.data = {}
        if cache_path and os.path.exists(cache_path):
            try:
                with open(cache_path, encoding="utf-8") as f:
                    d = json.load(f)
                if d.get("ver") == CACHE_VER:
                    self.data = d.get("files") or {}
            except Exception:
                self.data = {}
        self._dirty = False

    @staticmethod
    def _sig(f):
        return f"{f['size']}|{int(f['mtime'])}"

    def get(self, f):
        e = self.data.get(f["rel"])
        return e if e and e.get("sig") == self._sig(f) else None

    def lines(self, f, log=None):
        """这个文件的明细（读过、没改过就用缓存）；读不了 → {}，ent["error"] 记原因"""
        e = self.get(f)
        if e is None:
            try:
                e = {"sig": self._sig(f), "lines": read_lines(f["path"], f.get("store"))}
            except Exception as ex:
                e = {"sig": self._sig(f), "lines": {}, "error": str(ex)[:200]}
                if log:
                    log(f"⚠ {f['rel']}：{ex}")
            self.data[f["rel"]] = e
            self._dirty = True
        return e.get("lines") or {}

    def save(self, keep=None):
        if keep is not None:
            for k in list(self.data):
                if k not in keep:
                    del self.data[k]
                    self._dirty = True
        if not (self.cache_path and self._dirty):
            return
        try:
            os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
            tmp = self.cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as fh:
                json.dump({"ver": CACHE_VER, "files": self.data}, fh, ensure_ascii=False)
            os.replace(tmp, self.cache_path)
            self._dirty = False
        except OSError:
            pass


# ===================================================================== 对单
def open_orders(rows, today=None, max_days=MAX_DAYS):
    """订单跟踪里算在途的单：没到货、没取消、不是 DETERSIVO、不是待登记、下单不超过 max_days 天"""
    today = today or date.today()
    out = []
    for r in rows:
        if r.get("status") not in OPEN_STATES or not r.get("date"):
            continue
        if (today - r["date"]).days > max_days:
            continue
        out.append(r)
    return out


def match(order, files):
    """一张单 → 最像的文件（files 是 list_files 的结果）；没有 None"""
    sid = str(order.get("store") or "")
    best, bkey = None, None
    for f in files:
        if f["store"] != "C" and f["store"] != sid:      # BMS 单只看 06；门店单看那家店的文件夹 + 06
            continue
        diff = (f["date"] - order["date"]).days
        if diff < -DATE_BEFORE or diff > DATE_AFTER:
            continue
        sc = supplier_score(order.get("supplier"), f["words"])
        if sc < 0.8:
            continue
        k = (-sc, abs(diff), f["store"] == "C")
        if bkey is None or k < bkey:
            best, bkey = f, k
    return best


def _abs_file(root, path):
    if not path:
        return None
    p = path if os.path.isabs(path) else os.path.join(root or "", path)
    return p if os.path.exists(p) else None


def resolve(orders, files, root=None):
    """每张单 → (文件 dict 或 None, 怎么来的 "manual" / "program" / "auto" / "none")"""
    by_rel = {f["rel"]: f for f in files}
    out = {}
    for o in orders:
        rec = str(o.get("record") or "")
        if rec == NO_FILE:
            out[o["id"]] = (None, "none")
            continue
        if rec:
            f = by_rel.get(rec.replace("\\", "/"))
            if f is None:
                p = _abs_file(root, rec)
                if p:
                    s = os.stat(p)
                    f = {"rel": rec.replace("\\", "/"), "path": p, "store": folder_store(rec), "date": o["date"],
                         "mtime": s.st_mtime, "size": s.st_size, "words": name_words(p)}
            out[o["id"]] = (f, "manual") if f else (None, "none")
            continue
        p = _abs_file(None, o.get("file"))
        if p and p.lower().endswith((".xlsx", ".xlsm")):
            s = os.stat(p)
            sid = str(o.get("store") or "")
            out[o["id"]] = ({"rel": p, "path": p, "store": sid if sid in STORE_NAMES else "C", "date": o["date"],
                             "mtime": s.st_mtime, "size": s.st_size, "words": name_words(p)}, "program")
            continue
        f = match(o, files)
        out[o["id"]] = (f, "auto") if f else (None, "none")
    return out


def order_lines(order, f, lines):
    """这张单在这个文件里是哪些行：门店单 → 那家店的；BMS 单 → 所有门店的（[(门店号, 行)]）"""
    sid = str(order.get("store") or "")
    if sid in STORE_NAMES:
        if sid in lines:
            return [(sid, x) for x in lines[sid]]
        if f and f.get("store") == sid and "?" in lines:
            return [(sid, x) for x in lines["?"]]
        return []
    return [(s, x) for s, xs in lines.items() for x in xs]


def in_transit(orders, resolved, index, log=None):
    """
    → {"by_ean": {(门店号, 条码): 信息}, "by_code": {(门店号, 编号): 信息}, "orders": {单号: {file, how, n, colli}}}
    信息 = {"colli", "pcs", "orders": [(下单日 iso, 供应商, 箱数, 单号)]}。同一个文件里同一家店只算一次（门店单 + BMS 单对到同一个
    文件时不重复）
    """
    by_ean, by_code, info = {}, {}, {}
    used = set()
    for o in sorted(orders, key=lambda o: (str(o.get("store")) == "BMS", str(o["date"]))):
        f, how = resolved.get(o["id"], (None, "none"))
        if f is None:
            info[o["id"]] = {"file": None, "how": how, "n": 0, "colli": 0}
            continue
        lines = index.lines(f, log)
        ls = order_lines(o, f, lines)
        n, tot = 0, 0.0
        for sid, x in ls:
            if (f["rel"], sid) in used:
                continue
            n += 1
            tot += x["colli"]
            ent_o = (o["date"].isoformat(), o.get("supplier") or "", x["colli"], o["id"])
            for key, d in (((sid, x["ean"]), by_ean), ((sid, x["code"]), by_code)):
                if not key[1]:
                    continue
                e = d.setdefault(key, {"colli": 0.0, "pcs": 0.0, "orders": [], "desc": x["desc"]})
                e["colli"] += x["colli"]
                e["pcs"] += x["colli"] * (x["pack"] or 1)
                e["orders"].append(ent_o)
        for sid in {s for s, _ in ls}:
            used.add((f["rel"], sid))
        info[o["id"]] = {"file": f["rel"], "path": f["path"], "how": how, "n": n, "colli": tot,
                         "error": (index.data.get(f["rel"]) or {}).get("error")}
    return {"by_ean": by_ean, "by_code": by_code, "orders": info}


def lookup(transit, sid, ean=None, code=None):
    """这家店这个商品在途（先条码再编号）；没有 None"""
    if not transit:
        return None
    sid = str(sid)
    e = ean_key(ean)
    if e and (sid, e) in transit["by_ean"]:
        return transit["by_ean"][(sid, e)]
    c = code_key(code)
    if c and (sid, c) in transit["by_code"]:
        return transit["by_code"][(sid, c)]
    return None


def transit_text(t):
    """鼠标提示：哪几张单"""
    if not t:
        return ""
    return "\n".join(f"{o[0][8:10]}/{o[0][5:7]} · {o[1]} · {o[4] if len(o) > 4 else format(o[2], 'g')}" for o in t["orders"])


def order_ids(t):
    """这个商品在途的那几张单的单号（订单跟踪里的）"""
    out = []
    for o in (t or {}).get("orders") or []:
        if len(o) > 3 and o[3] not in out:
            out.append(o[3])
    return out


# ===================================================================== 一步到位（页面 / 线程里用）
def record_root(settings):
    cfg = (settings or {}).get("tracking") or {}
    return cfg.get("record") or RECORD_DEFAULT


def deduct_on(settings):
    """「建议量扣掉在途」开关（订单跟踪设置，tracking.deduct_transit，默认开；2026-11-03 用户要开关）"""
    return ((settings or {}).get("tracking") or {}).get("deduct_transit") is not False


def tracking_folder(settings):
    f = ((settings or {}).get("tracking") or {}).get("folder") or ""
    return f if f and os.path.isdir(f) else ""


def cache_path():
    from settings import app_dir
    return os.path.join(app_dir(), "cache", "record_index.json")


def compute(settings, rows=None, today=None, log=None, cache=True, deter=True, transfers=True):
    """
    读订单跟踪 + RECORD 文件夹 → in_transit 的结果（另加 "root"、"files"、"ok"）。
    订单跟踪文件夹没设 / RECORD 文件夹不在 → ok False，空结果。在后台线程里调用（第一次要打开很多大文件）
    """
    import order_tracking as OT
    today = today or date.today()
    root = record_root(settings)
    empty = {"by_ean": {}, "by_code": {}, "orders": {}, "root": root, "files": 0, "ok": False}
    if rows is None:
        folder = tracking_folder(settings)
        if not folder:
            return empty
        rows = OT.rows(OT.Store(folder).reload(), today)
    orders = open_orders(rows, today)
    files = list_files(root, today)
    idx = Index(cache_path() if cache else None)
    res = in_transit(orders, resolve(orders, files, root), idx, log)
    idx.save(keep={f["rel"] for f in files} | {v["file"] for v in res["orders"].values() if v.get("file")})
    res.update(root=root, files=len(files), ok=os.path.isdir(root))
    if transfers:                 # 门店调货：批准了、ERP 里还没开 DDT 的，调入店算在途（这次不再向供应商订）
        try:
            import transfer_flow as TF
            tl = TF.pending_lines(TF.load(settings), today) if TF.folder_of(settings) else []
        except Exception as e:
            tl = []
            (log or print)(f"⚠ 在途：门店调货没算进去（{e}）")
        res["transfers"] = tl
        add_lines(res, tl)
    if deter:
        miss = []
        try:
            lines = deter_transit(settings, today, log=log, missing=miss)
        except Exception as e:
            lines = []
            res["deter_error"] = str(e)
            (log or print)(f"⚠ 在途：DETERSIVO 订单没算进去（{e}）")
        res["deter"] = lines
        res["deter_missing"] = miss
        res["base_by_ean"], res["base_by_code"] = dict(res["by_ean"]), dict(res["by_code"])
        add_lines(res, lines)
    return res


_MEMO = {"t": 0.0, "key": None, "res": None}
_LOCK = threading.Lock()


def cached(settings, rows=None, max_age=300, force=False, log=None):
    """
    compute 的结果记 max_age 秒（订单跟踪页、检查清单、总仓 / 门店采购都要用，免得每次都去扫文件夹）。
    rows 给了（订单跟踪页刚读完）或 force → 重算。几个线程同时要时只算一次
    """
    key = (record_root(settings), tracking_folder(settings))
    with _LOCK:
        m = _MEMO
        if not force and rows is None and m["key"] == key and m["res"] is not None and time.time() - m["t"] < max_age:
            return m["res"]
        res = compute(settings, rows=rows, log=log)
        m.update(t=time.time(), key=key, res=res)
        return res


def forget():
    """订单跟踪改过（到货、指定了文件）：下次重算"""
    with _LOCK:
        _MEMO.update(t=0.0, res=None)


# ===================================================================== DETERSIVO：上一周的订单 → 勾选没到货 → 扣减文件
def _date_of_folder(name):
    n = str(name).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%y", "%d-%m-%Y"):
        try:
            return datetime.strptime(n, fmt).date()
        except ValueError:
            pass
    return None


def deter_candidates(roots, store_name, today=None, days=14, min_days=1):
    """
    DETERSIVO 最近 days 天（今天以前；min_days=0 连今天）的比价结果文件夹里这家店的确认订单：[(日期, 路径)]，新的在前。
    roots：几个「日期 \\ 门店」文件夹的上一层（程序的「4 比价结果」、RECORD 的 07 文件夹）；同一天两边都有取新的那份
    """
    today = today or date.today()
    found = {}
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for dn in os.listdir(root):
            d = _date_of_folder(dn)
            if not d or not (min_days <= (today - d).days <= days):
                continue
            od = os.path.join(root, dn, store_name, "ORDINE")
            if not os.path.isdir(od):
                continue
            fs = [os.path.join(od, f) for f in os.listdir(od)
                  if f.lower().endswith((".xlsx", ".xlsm")) and not f.startswith("~$")]
            if not fs:
                continue
            p = max(fs, key=os.path.getmtime)
            if d not in found or os.path.getmtime(p) > os.path.getmtime(found[d]):
                found[d] = p
    return sorted(found.items(), reverse=True)


def deter_roots(settings, ws_root=None):
    """DETERSIVO 比价结果在哪：程序的「4 比价结果」（ws_root = DETERSIVO 工作文件夹）+ RECORD 文件夹里 07 开头的那个"""
    import workspace as W
    out = []
    wr = ws_root or (settings or {}).get("wholesale_root") or W.default_root()
    out.append(os.path.join(wr, W.RESULTS))
    rr = record_root(settings)
    if os.path.isdir(rr):
        out += [os.path.join(rr, d) for d in os.listdir(rr) if d[:2] == "07" and os.path.isdir(os.path.join(rr, d))]
    return out


def read_deter_order(path):
    """
    DETERSIVO 确认订单（ORDINE 页，第 1 行表头 CODICE EAN / ARTICOLO / COLLI，「供应商调整」后一列是分给哪家的报价文件）
    → [{ean, desc, colli, supplier, code, pack}]；没分到供应商的（哪家都没有、没订）不要。
    code / pack：CodArticolo / CASSA_DB 两列（COLLI 是数据库箱规的箱，件数 = COLLI × CASSA_DB），老文件没有 → "" / None
    """
    from openpyxl import load_workbook
    labels = {}
    alloc = os.path.join(os.path.dirname(os.path.dirname(path)), "_备份", "last_allocation.json")
    try:
        with open(alloc, encoding="utf-8") as f:
            labels = json.load(f).get("supplier_labels") or {}
    except Exception:
        labels = {}
    norm = lambda s: re.sub(r"\s+", " ", str(s or "").replace("\xa0", " ")).strip()
    labels = {norm(k).lower(): v for k, v in labels.items()}
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb["ORDINE"] if "ORDINE" in wb.sheetnames else wb.worksheets[0]
        rows = ws.iter_rows(values_only=True)
        hdr = [norm(v).upper() for v in next(rows, ())]
        def col(*names):
            return next((i for i, h in enumerate(hdr) if h in names), None)
        ce, cd, cc = col("CODICE EAN", "EAN"), col("ARTICOLO", "DESCRIZIONE"), col("COLLI")
        ck, cp = col("CODARTICOLO"), col("CASSA_DB")
        adj = col("供应商调整")
        # 分给哪家：「供应商调整」后一列（表头空着）；老文件没有这一列 → 报价列表头前面那一列
        prices = [i for i, h in enumerate(hdr) if h.lower().endswith((".xlsx", ".xls"))]
        cs = adj + 1 if adj is not None else ((prices[0] - 1) if prices else None)
        out = []
        if ce is None or cc is None:
            return out
        for r in rows:
            e = ean_key(r[ce] if ce < len(r) else None)
            n = _num(r[cc] if cc < len(r) else None)
            if not e or n <= 0:
                continue
            sup = norm(r[cs]) if cs is not None and cs < len(r) else ""
            if not sup or not sup.lower().endswith((".xlsx", ".xls")):
                continue
            label = labels.get(sup.lower())
            if not label:
                try:
                    import supplier_names as SN
                    label = SN.label_of(sup)
                except Exception:
                    label = re.sub(r"\.(xlsx|xls)$", "", sup, flags=re.I)
            pk = _num(r[cp]) if cp is not None and cp < len(r) else 0
            out.append({"ean": e, "desc": norm(r[cd]) if cd is not None and cd < len(r) else "", "colli": n,
                        "supplier": label, "code": code_key(r[ck]) if ck is not None and ck < len(r) else "",
                        "pack": pk if pk > 0 else None})
        return out
    finally:
        wb.close()


ELIM_PREFIX = "Non arrivati"


def elim_name(day):
    """勾选生成的扣减文件名（一家店一个，上周那张单的日期）"""
    return f"{ELIM_PREFIX} {day:%d%m}.xlsx"


def read_elim_eans(folder):
    """这家店扣减文件夹里以前勾选生成的文件 → 勾过的条码（再打开窗口时还是勾着的）"""
    out = set()
    if not folder or not os.path.isdir(folder):
        return out
    from openpyxl import load_workbook
    for f in os.listdir(folder):
        if not f.startswith(ELIM_PREFIX) or not f.lower().endswith(".xlsx"):
            continue
        try:
            wb = load_workbook(os.path.join(folder, f), read_only=True, data_only=True)
            for r in wb.active.iter_rows(min_row=2, values_only=True):
                e = ean_key(r[0] if r else None)
                if e:
                    out.add(e)
            wb.close()
        except Exception:
            continue
    return out


def write_elim(lines, path):
    """勾了「没到货」的行 → 扣减文件（和比价的 eliminare 一样：A 列 CODICE EAN、COLLI 列）"""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "NON ARRIVATI"
    ws.append(["CODICE EAN", "ARTICOLO", "COLLI", "FORNITORE"])
    for x in lines:
        ws.append([x["ean"], x.get("desc") or "", x["colli"], x.get("supplier") or ""])
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 44
    ws.column_dimensions["D"].width = 16
    os.makedirs(os.path.dirname(path), exist_ok=True)
    wb.save(path)
    return path


# ===================================================================== 订单文件改过 → 订单跟踪的箱数 / 金额
SYNC_SOURCES = ("store_orders", "store_pdv")      # LUCAS定制采购（总仓 / 门店采购）生成的订单文件
FILE_SRC = "file"                                 # 修改记录里的来源：从订单文件读回来的


def _to_date(v):
    import order_tracking as OT
    return OT.to_date(v)


def _sig_iso(ts):
    from datetime import timezone
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


WHOLESALE = "wholesale"                           # DETERSIVO 比价生成的单


def _wholesale_total(o, today, max_days, log):
    """DETERSIVO 单的订单文件（这台电脑上有的）现在几箱、多少钱 → (箱数, 金额, 修改时间, 文件) 或 None"""
    if o.get("state") == "cancel":
        return None
    p = str(o.get("file") or "")
    d = _to_date(o.get("date"))
    if not p or d is None or (today - d).days > max_days or not os.path.exists(p):
        return None
    try:
        import order_edits as OE
        colli, amt = OE.file_totals(p)
        return colli, amt, os.path.getmtime(p), p
    except Exception as e:
        if log:
            log(f"⚠ {os.path.basename(p)} 读不了：{e}")
        return None


def file_totals(st, today=None, index=None, root=None, log=None, max_days=MAX_DAYS):
    """
    程序生成的单（总仓 / 门店采购）→ 它的订单文件现在一共几箱、多少钱：{单号: (箱数, 金额 或 None, 文件修改时间, 文件)}。
    文件优先用手动指定的（RECORD ORDINE 里那份），没有就用程序生成的那份；这台电脑打不开的跳过。
    一个文件里直送门店和 BMS 写在一起：门店单只算那家店的页，BMS 单算这个文件里没有自己直送单的门店。
    金额 = 箱数 × 每箱件数 × 单价（和生成时一样算）；文件里没有单价 → 金额 None（只改箱数）
    """
    today = today or date.today()
    cand, direct = [], {}
    out = {}
    for oid, o in st.orders.items():
        if o.get("origin") == WHOLESALE:                # DETERSIVO：比价生成的 Ordini 订单文件（2026-11-22 用户）
            got = _wholesale_total(o, today, max_days, log)
            if got:
                out[oid] = got
            continue
        if o.get("origin") not in SYNC_SOURCES:
            continue
        p = str(o.get("file") or "")
        if p:
            direct.setdefault(os.path.normcase(p), set()).add(str(o.get("store") or ""))
        if o.get("state") == "cancel" or str(o.get("record") or "") == NO_FILE:
            continue
        d = _to_date(o.get("date"))
        if d is None or (today - d).days > max_days:
            continue
        cand.append(dict(o, id=oid, date=d))
    if not cand:
        return out
    res = resolve(cand, [], root)
    idx = index or Index(None)
    for o in cand:
        f, how = res.get(o["id"], (None, "none"))
        if f is None or how not in ("manual", "program"):
            continue
        lines = idx.lines(f, log)
        if (idx.data.get(f["rel"]) or {}).get("error"):
            continue
        sid = str(o.get("store") or "")
        if sid in STORE_NAMES:
            ls = order_lines(o, f, lines)
        else:                                          # BMS：去掉这个文件里有直送单的门店
            own = direct.get(os.path.normcase(str(o.get("file") or "")), set()) if how == "program" else set()
            ls = [(s_, x) for s_, x in order_lines(o, f, lines) if s_ not in own]
        colli = round(sum(x["colli"] for _s, x in ls), 3)
        priced = [x for _s, x in ls if x.get("price")]
        amt = round(sum(x["colli"] * (x["pack"] or 1) * x["price"] for x in priced), 2) \
            if (priced and len(priced) == len(ls)) else (0.0 if not ls else None)
        out[o["id"]] = (colli, amt, f["mtime"], f["rel"])
    return out


def sync_files(st, settings=None, today=None, log=None, index=None):
    """
    订单文件里改了箱数（减少 / 整行砍掉）→ 订单跟踪这张单的箱数、金额跟着改（2026-11-04 用户：在生成的订单文件里减少或者砍掉箱数，
    要同步回程序）。谁最后改听谁：程序里人手改金额 / 箱数比文件晚，就不动。改了的金额照常写回 PIANO Excel。
    返回 [(单号, {改了什么}, 文件)]
    """
    tot = file_totals(st, today, index=index, root=record_root(settings), log=log)
    changes = []
    for oid, (colli, amt, mtime, rel) in tot.items():
        o = st.orders.get(oid) or {}
        meta = st.meta.get(oid, {})
        ft = _sig_iso(mtime)
        ch = {}
        for k, v in (("colli", colli), ("amount", amt)):
            if v is None:
                continue
            cur = o.get(k)
            try:
                same = cur is not None and abs(float(cur) - float(v)) < 0.01
            except (TypeError, ValueError):
                same = False
            if same:
                continue
            w = meta.get(k)
            if w and w[2] not in ("auto", FILE_SRC) and w[0] > ft:
                continue                                # 程序里有人改得比文件晚
            ch[k] = v
        if ch:
            changes.append((oid, ch, rel))
    if changes:
        st.set_many([(oid, ch) for oid, ch, _r in changes], src=FILE_SRC)
        if log:
            for oid, ch, rel in changes:
                o = st.orders.get(oid) or {}
                log(f"订单文件改过 → {o.get('supplier')} · {STORE_NAMES.get(str(o.get('store')), o.get('store'))}："
                    + "、".join(f"{'箱数' if k == 'colli' else '金额'} {v:g}" for k, v in ch.items())
                    + f"（{os.path.basename(rel)}）")
    return changes


# ===================================================================== DETERSIVO 订单也算在途（2026-11-30 用户）
DETER_OWN_DAYS = 3        # 检查清单：这几天内刚比完价的 DETERSIVO 单不扣（重新检查 / 重新比价的就是这张单）


def deter_orders(settings, today=None, days=MAX_DAYS):
    """每家店下单不超过 days 天（连今天）的 DETERSIVO 确认订单：[{"sid", "date", "path", "lines"}]"""
    import workspace as W
    today = today or date.today()
    roots = deter_roots(settings)
    out = []
    for sid, name in W.STORES.items():
        for day, path in deter_candidates(roots, name, today, days=days, min_days=0):
            try:
                lines = read_deter_order(path)
            except Exception:
                continue
            out.append({"sid": str(sid), "date": day, "path": path, "lines": lines})
    return out


def arrived_after(receipts, sid, code, day):
    """这家店这个商品在 day 以后（不含那天）有没有供应商送货入库"""
    last = receipts.get((str(sid), str(code)))
    return bool(last and last > day)


def query_last_receipts(db, sids, codes, since):
    """数据库（只读）：这几家店这些商品 since 以后最后一次供应商送货（CA）的日期 → {(门店号, 编号): date}"""
    import reorder_service as R
    out = {}
    codes = sorted({int(c) for c in codes if str(c).isdigit()})
    neg = sorted({int(s) for s in sids})
    if not codes or not neg:
        return out
    ph_n = ", ".join(["%s"] * len(neg))
    for i in range(0, len(codes), 1000):
        ch = codes[i:i + 1000]
        ph = ", ".join(["%s"] * len(ch))
        df = R.read_sql_retry(
            f"SELECT Negozio AS n, CodArticolo AS c, MAX(DATE(Cdata)) AS d FROM caricolistalist "
            f"WHERE Negozio IN ({ph_n}) AND CodArticolo IN ({ph}) AND Cdata >= %s AND Quantita > 0 AND Tipo = 'CA' "
            f"GROUP BY Negozio, CodArticolo", db, tuple(neg) + tuple(ch) + (since.isoformat(),))
        for r in df.to_dict("records"):
            d = _to_date(r.get("d"))
            if d is None:
                continue
            try:
                out[(str(int(r["n"])), str(int(r["c"])))] = d
            except (TypeError, ValueError):
                continue
    return out


def batch_delivered(lines, receipts, sid, day):
    """
    同一家批发商同一张单（同一家店、同一天、同一家批发商）算不算已经送过货：一半以上（至少 1 个）的商品下单以后入库了。
    只到了一两个的不算（可能是别的单的货），免得把真的还在路上的整张单当成缺货
    """
    coded = [x for x in lines if x.get("code")]
    if len(coded) < 2:
        return False
    got = sum(1 for x in coded if arrived_after(receipts, sid, x["code"], day))
    return got >= 1 and got * 2 >= len(coded)


def pending_lines(orders, receipts, missing=None):
    """
    确认订单的每个商品里还没入库的 → [{sid, date, ean, code, colli, pcs, supplier, desc}]（在途）。
    2026-11-30 用户：同一家批发商同一批订的货，其他都到了就个别没到 = 批发商缺货，不会来了 → 不算在途，
    放进 missing（同样的格式），程序里标出来「实际没到」
    """
    out = []
    for o in orders:
        by_sup = {}
        for x in o["lines"]:
            by_sup.setdefault(x.get("supplier") or "", []).append(x)
        for sup, xs in by_sup.items():
            done = bool(sup) and batch_delivered(xs, receipts, o["sid"], o["date"])
            for x in xs:
                if not x.get("code"):
                    continue                       # 数据库认不出的商品查不了入库，也扣不了
                if arrived_after(receipts, o["sid"], x["code"], o["date"]):
                    continue
                pk = x.get("pack") or 1
                ln = {"sid": o["sid"], "date": o["date"], "ean": x["ean"], "code": x["code"], "colli": x["colli"],
                      "pcs": x["colli"] * pk, "supplier": sup, "desc": x.get("desc") or ""}
                if done:
                    if missing is not None:
                        missing.append(ln)
                    continue
                out.append(ln)
    return out


def missing_text(x):
    """「实际没到」的说明：11/22 MELONI 那批货到了，这个没到（批发商缺货）"""
    return f"{x['date']:%d/%m} {x['supplier'] or 'DETERSIVO'}"


def missing_by_item(missing):
    """{(门店号, 条码): 最近一次没到的那条}，检查清单 / 详情栏标「实际没到」用"""
    out = {}
    for x in sorted(missing or [], key=lambda x: x["date"]):
        out[(x["sid"], x["ean"])] = x
    return out


def deter_transit(settings, today=None, log=None, db=None, missing=None):
    """
    DETERSIVO 比价下的单里还没入库的商品（在途）。下单日 = 比价结果文件夹的日期；到没到看这家店数据库入库：
    下单以后有这个商品的供应商送货（CA）就算到了。查不了数据库 → 报错（调用的地方记日志，不能当成都到了）
    """
    import reorder_service as R
    today = today or date.today()
    orders = deter_orders(settings, today)
    if not orders:
        return []
    need = sorted({x["ean"] for o in orders for x in o["lines"] if not x.get("code") and x.get("ean")})
    own = db is None
    db = db or R.make_db((settings or {}).get("db") or None)
    try:
        if need:
            m = R.codes_from_eans(db, need + ["0" + e for e in need if len(e) < 13])
            for o in orders:
                for x in o["lines"]:
                    if not x.get("code"):
                        x["code"] = m.get(x["ean"]) or m.get("0" + x["ean"]) or ""
        since = min(o["date"] for o in orders)
        rec = query_last_receipts(db, {o["sid"] for o in orders}, {x["code"] for o in orders for x in o["lines"]
                                                                    if x.get("code")}, since)
    finally:
        if own:
            try:
                db.engine.dispose()
            except Exception:
                pass
    miss = [] if missing is None else missing
    lines = pending_lines(orders, rec, miss)
    if log:
        log(f"在途：DETERSIVO {len(orders)} 张确认订单，还没入库的 {len(lines)} 个商品"
            f"（另有 {len(miss)} 个同一批货到了它没到 = 批发商缺货，不算在途）")
    return lines


def add_lines(res, lines):
    """把 DETERSIVO 没入库的商品（和门店调货，pcs_only）加进 in_transit 的结果（by_ean / by_code，单号写 None：订单跟踪里没有对应的单）"""
    for x in lines:
        ent_o = (x["date"].isoformat(), x["supplier"] or "DETERSIVO", x["colli"], None)
        if x.get("pcs_only"):                     # 门店调货：按件，没有箱
            ent_o += (f"{x['pcs']:g} 件",)
        for key, d in (((x["sid"], x["ean"]), res.setdefault("by_ean", {})),
                       ((x["sid"], x["code"]), res.setdefault("by_code", {}))):
            if not key[1]:
                continue
            e = d.get(key)
            e = dict(e, orders=list(e["orders"])) if e else {"colli": 0.0, "pcs": 0.0, "orders": [], "desc": x["desc"]}
            e["colli"] += x["colli"]
            e["pcs"] += x["pcs"]
            e["orders"].append(ent_o)
            d[key] = e
    return res


def for_check(res, ws_root=None, today=None, own_days=DETER_OWN_DAYS):
    """
    检查清单用的在途：DETERSIVO 那部分去掉 ① 这几天刚比完价的单（重新检查 / 重新比价的就是这张单，不能扣自己）
    ② 「上周没到的」已经勾进这家店扣减文件的商品（比价时还会再扣一次）。别的单照旧。不改传进来的结果
    """
    if not res or not res.get("deter"):
        return res
    import workspace as W
    today = today or date.today()
    ws_root = ws_root or W.default_root()
    elim = {}
    keep = []
    for x in res["deter"]:
        if (today - x["date"]).days < own_days:
            continue
        if ws_root:
            if x["sid"] not in elim:
                try:
                    elim[x["sid"]] = read_elim_eans(W.elim_dir(ws_root, int(x["sid"])))
                except Exception:
                    elim[x["sid"]] = set()
            if x["ean"] in elim[x["sid"]]:
                continue
        keep.append(x)
    out = dict(res, by_ean=dict(res.get("base_by_ean") or {}), by_code=dict(res.get("base_by_code") or {}), deter=keep)
    return add_lines(out, keep)
