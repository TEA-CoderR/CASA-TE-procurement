"""
门店调货流程（2026-12-05 第 1 期「流程跑通」，设计：claude.ai「门店调货流程设计方案」，用户选的 + 7 个问题的回答）

一张调货单 = 一家调出店 → 一家调入店。程序管单子，门店在扫码枪上动手：
  ① 建议   SELL OUT「调货建议」→ 每对门店一张草稿（from_suggestions），一张合计不到 € MIN_SHEET 不出
     ①b 订货 总仓 / 门店采购生成订单、DETERSIVO 开始比价时算出来的门店间调货（调入店已经少订了这些）
           → 直接「待拣货」（add_order：用户 2026-12-08「订货审核时已经看过了，不用再批」）；
           同一天、同两家店还没拣的单合成一张（往后加行），同一家供应商再生成一次 = 换成新的件数
  ② 审批   采购部在「门店调货」窗口改件数、删行、批准；批准的单发到预约平台（snapshot → PUT /api/erp/transfers）
  ③ 拣货   调出店扫码枪拣（平台事件 picked：每行拣了几件、少了的原因、几箱、谁拣的）
  ④ 开 DDT 调出店在 ERP 开调货 DDT；程序可以导出 ERP 能导入的 Excel（export_ddt，格式照用户给的 1323361.xlsx）
  ⑤ 在途   程序在数据库里认出 DDT（match_ddt：UI 行，调出店 → 调入店，按商品对）→ 在路上；
           批准以后、认出 DDT 以前，调入店订货把这些件数当在途（pending_lines → order_record.compute）
  ⑥ 收货   调入店扫码枪确认（平台事件 received：每行到了几件、坏了几件）
  ⑦ 差异   收到的和 DDT 不一样：在 ERP 补更正单，或者把 DDT 改成实际收到的数量（用户 2026-12-05：不一定补单）；
           程序第二天再认一次 DDT，对上了就关单；也可以「接受差异关单」
  ⑧ 对账   批准 / 拣到 / DDT / 收到 四个数逐行对（issues），对上自动关单；超时标红（overdue）

记在同步文件夹（订单跟踪文件夹）里「Trasferimenti (programma)」，和采销动作一样每台电脑每个人写自己的
tr_电脑_人.jsonl（只加不改），读的时候合起来。平台事件按平台的号去重（几台电脑都取也只记一次）。

门店能不能调出 / 调入（用户：FOIANO 只调入不调出）：settings["transfer_flow"] = {"no_out": [1], "no_in": []}。

不 import PySide6。
"""
import json
import os
import socket
import uuid
from datetime import date, datetime, timedelta

DIR = "Trasferimenti (programma)"
MIN_SHEET = 50.0        # 一张调货单合计货值不到 € 50 不出（拣货、开单、上车的人工）
DUE_DAYS = 3            # 批准后几天内拣好
LATE_PICK = 5           # 批准 n 天还没拣：标红
LATE_DDT = 2            # 拣好 n 天还没认出 DDT：标红
LATE_RECV = 3           # 认出 DDT n 天还没收货：标红
MAX_LINE_QTY = 5000     # 和平台一样：一行最多 5000 件
DEFAULT_NO_OUT = (1,)   # FOIANO 只调入不调出（用户 2026-12-05）

STATUS = {   # 键: (名字, 颜色 token)
    "draft": ("待审批", "warn"),
    "approved": ("待拣货", "accent"),
    "picked": ("已拣好 · 等 DDT", "accent"),
    "shipped": ("在路上", "accent"),
    "received": ("已收货", "ok"),
    "diff": ("有差异", "err"),
    "closed": ("已完成", "ok"),
    "cancelled": ("已取消", "faint"),
}
OPEN = ("draft", "approved")
REASON_ZH = {"not_found": "架上没有", "damaged": "坏了 / 不能卖"}


def _safe(s):
    import re
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(s or "")).strip("-") or "x"


def _i(v):
    """整数（"8" / 8.0 / 8 → 8），不是数 → None"""
    try:
        f = float(v)
        return int(f) if f == int(f) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _iso(d):
    return d.isoformat() if hasattr(d, "isoformat") else (str(d)[:10] if d else None)


def _date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def cfg(settings):
    return ({} if settings is None else settings).setdefault("transfer_flow", {})


# 设置里能改的（「调货设置」→ 调货单，存 settings["transfer_flow"]["rules"]，全公司统一，2026-12-10）；load() 时套上
RULE_KEYS = ("min_sheet", "due_days", "late_pick", "late_ddt", "late_recv")


def rule_defaults():
    return {"min_sheet": 50.0, "due_days": 3, "late_pick": 5, "late_ddt": 2, "late_recv": 3}


def rules(settings=None):
    p = rule_defaults()
    got = (((settings or {}).get("transfer_flow") or {}).get("rules")) or {}
    for k in RULE_KEYS:
        try:
            v = float(got[k])
        except (KeyError, TypeError, ValueError):
            continue
        if v >= 0:
            p[k] = v if k == "min_sheet" else int(v)
    return p


def configure(settings):
    """设置里的调货单规则套到这个模块（MIN_SHEET、DUE_DAYS、LATE_*：超时标红、生成草稿都按它）"""
    global MIN_SHEET, DUE_DAYS, LATE_PICK, LATE_DDT, LATE_RECV
    r = rules(settings)
    MIN_SHEET, DUE_DAYS, LATE_PICK, LATE_DDT, LATE_RECV = (r["min_sheet"], r["due_days"], r["late_pick"], r["late_ddt"],
                                                           r["late_recv"])
    return r


def no_out(settings):
    """不调出的门店（默认 FOIANO）"""
    c = (settings or {}).get("transfer_flow") or {}
    return {int(x) for x in (c["no_out"] if "no_out" in c else DEFAULT_NO_OUT)}


def no_in(settings):
    c = (settings or {}).get("transfer_flow") or {}
    return {int(x) for x in (c.get("no_in") or [])}


def folder_of(settings):
    t = (settings or {}).get("tracking") or {}
    f = t.get("folder") or ""
    return os.path.join(f, DIR) if f and os.path.isdir(f) else None


def me_of(settings):
    import bal_actions as BA
    return BA.me_of(settings)


# ===================================================================== 记录
def scanner_create(tr):
    """
    平台给的扫码枪调货单 {from, to, lines: [{ean, code, name, dept, qty, sup, supCode}], createdBy} → 程序的单
    {frm, to, lines, note}；调出 / 调入店不对、一行都没有 → None
    """
    frm, to = _i(tr.get("from")), _i(tr.get("to"))
    if frm is None or to is None or frm == to:
        return None
    lines = []
    for x in tr.get("lines") or []:
        q = _i(x.get("qty")) or 0
        if q <= 0:
            continue
        ln = {"code": str(x.get("code") or ""), "ean": str(x.get("ean") or ""), "name": str(x.get("name") or ""),
              "dept": str(x.get("dept") or ""), "qty": int(q), "price": None, "parts": {"scanner": int(q)}}
        if x.get("sup") not in (None, ""):
            ln["sup"] = x["sup"]
        lines.append(ln)
    if not lines:
        return None
    return {"frm": frm, "to": to, "lines": lines, "note": str(tr.get("createdBy") or "").strip()}


class Book:
    """
    所有人的调货单。trs {编号: {id, frm, to, lines: [{code, ean, name, dept, sup, qty, price}], note, src, created, by,
        state: draft / approved / cancelled / closed, approved, approved_by, due,
        picked: [{i, qty, reason}] | None, colli, picked_by, picked_at,
        received: [{i, got, damaged}] | None, received_by, received_at,
        ddt, ddt_on, ddt_lines {编号: 件数}, closed_why, pev: [平台事件号]}}
    """

    def __init__(self, folder, me="?", host=None):
        self.folder = folder
        self.me = me or "?"
        host = host or os.environ.get("COMPUTERNAME") or socket.gethostname()
        self.file = os.path.join(folder, f"tr_{_safe(host)}_{_safe(self.me)}.jsonl") if folder else None
        self.trs = {}
        self._sig = None

    def _files(self):
        try:
            return sorted(os.path.join(self.folder, f) for f in os.listdir(self.folder)
                          if f.startswith("tr_") and f.endswith(".jsonl"))
        except (OSError, TypeError):
            return []

    def signature(self):
        out = []
        for p in self._files():
            try:
                st = os.stat(p)
                out.append((os.path.basename(p), st.st_size, st.st_mtime_ns))
            except OSError:
                pass
        return tuple(out)

    def changed(self):
        return self.signature() != self._sig

    def reload(self):
        evs = []
        sig = self.signature()
        for p in self._files():
            try:
                with open(p, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            e = json.loads(line)
                        except ValueError:
                            continue                     # 同步到一半的最后一行：下次再读
                        if isinstance(e, dict) and e.get("e") and e.get("id") and e.get("t"):
                            evs.append(e)
            except OSError:
                continue
        self.trs = {}
        for e in sorted(evs, key=lambda e: str(e["t"])):
            self._apply(e)
        self._sig = sig
        return self

    def _apply(self, e):
        k, i = e["e"], e["id"]
        t = self.trs.get(i)
        if k == "create":
            if i in self.trs:
                return                           # 扫码枪的单两台电脑都取到：第一张为准
            self.trs[i] = {"id": i, "frm": int(e["frm"]), "to": int(e["to"]), "lines": list(e.get("lines") or []),
                           "note": e.get("note") or "", "src": e.get("src") or "", "created": e["t"], "by": e.get("by") or "",
                           "state": "draft", "approved": None, "approved_by": "", "due": None,
                           "picked": None, "colli": None, "pallets": None, "picked_by": "", "picked_at": None,
                           "received": None, "received_by": "", "received_at": None,
                           "ddt": None, "ddt_on": None, "ddt_lines": None, "closed_why": "", "pev": []}
            return
        if t is None:
            return
        if k == "del":
            self.trs.pop(i, None)
        elif k == "edit" and t["state"] == "draft":
            t["lines"] = list(e.get("lines") or [])
            t["note"] = e.get("note", t["note"])
        elif k == "lines" and t["state"] == "approved" and t["picked"] is None and not t["ddt"]:
            t["lines"] = list(e.get("lines") or [])          # 订货时的调货并进还没拣的单（只往后加行 / 改订货那一份）
            t["note"] = e.get("note", t["note"])
        elif k == "approve" and t["state"] == "draft":
            t["state"], t["approved"], t["approved_by"], t["due"] = "approved", e["t"], e.get("by") or "", e.get("due")
        elif k == "state":                       # 取消 / 关单 / 撤销（回到以前的状态）
            pev = e.get("pev")
            if pev is not None:                  # 门店在扫码枪上「Continua」：平台事件只记一次
                if pev in t["pev"]:
                    return
                t["pev"].append(pev)
            t["state"] = e.get("to") or t["state"]
            t["closed_why"] = e.get("why") or ""
            if t["state"] == "draft":
                t["approved"], t["approved_by"], t["due"] = None, "", None
        elif k in ("picked", "received"):
            pev = e.get("pev")
            if pev is not None and pev in t["pev"]:
                return                           # 另一台电脑已经记过这个平台事件
            if pev is not None:
                t["pev"].append(pev)
            if k == "picked" and t["picked"] is None:
                t["picked"], t["colli"], t["picked_by"], t["picked_at"] = \
                    list(e.get("lines") or []), e.get("colli"), e.get("name") or "", e.get("at") or e["t"]
                t["pallets"] = e.get("pallets")          # 板架（2026-12-08 起扫码枪可以写）
            elif k == "received" and t["received"] is None:
                t["received"], t["received_by"], t["received_at"] = list(e.get("lines") or []), e.get("name") or "", e.get("at") or e["t"]
        elif k == "rescan":                      # 扫码枪的单门店接着改完、重新登记：行和拣货数换成新的
            pev = e.get("pev")
            if (pev is not None and pev in t["pev"]) or t["received"] is not None:
                return
            if pev is not None:
                t["pev"].append(pev)
            t["lines"] = list(e.get("lines") or [])
            t["state"], t["closed_why"] = "approved", ""
            t["picked"], t["colli"], t["pallets"] = list(e.get("picked") or []), e.get("colli"), e.get("pallets")
            t["picked_by"], t["picked_at"] = e.get("name") or "", e.get("at") or e["t"]
        elif k == "ddt":
            t["ddt"], t["ddt_on"], t["ddt_lines"] = e.get("ddt"), e.get("day"), dict(e.get("lines") or {})

    def _write(self, evs):
        if not self.file:
            raise RuntimeError("还没设置订单跟踪文件夹（采购订单跟踪 → 设置），调货单没地方记")
        os.makedirs(self.folder, exist_ok=True)
        with open(self.file, "a", encoding="utf-8", newline="") as f:
            for e in evs:
                f.write(json.dumps(e, ensure_ascii=False, default=str) + "\n")
        for e in evs:
            self._apply(e)
        self._sig = self.signature()

    def _ev(self, kind, i, **k):
        return dict(e=kind, id=i, t=datetime.now().isoformat(timespec="microseconds"), by=self.me, **k)

    # ---- 采购部的动作（都返回撤销用的步骤）----
    def create_many(self, sheets, src="sellout"):
        """sheets = [{frm, to, lines, note}] → 新草稿；返回 ([新编号], 撤销步骤)"""
        evs, ids = [], []
        for s in sheets:
            i = "T" + datetime.now().strftime("%y%m%d") + "-" + uuid.uuid4().hex[:6]
            ids.append(i)
            evs.append(self._ev("create", i, frm=int(s["frm"]), to=int(s["to"]), lines=s["lines"], note=s.get("note") or "", src=src))
        self._write(evs)
        return ids, [("del", i) for i in ids]

    def edit(self, i, lines, note=None):
        t = self.trs[i]
        if t["state"] != "draft":
            raise ValueError("批准了就不能改了（门店可能已经在拣），要改先取消")
        lines = [dict(x, qty=int(x["qty"])) for x in lines if int(x.get("qty") or 0) > 0]
        bad = [x for x in lines if x["qty"] > MAX_LINE_QTY]
        if bad:
            raise ValueError(f"{bad[0].get('name') or bad[0].get('code')}：{bad[0]['qty']} 件太多了，检查一下")
        old = ("edit", i, list(t["lines"]), t["note"])
        self._write([self._ev("edit", i, lines=lines, note=t["note"] if note is None else note)])
        return [old]

    def approve_many(self, ids, today=None):
        today = today or date.today()
        ids = [i for i in ids if i in self.trs and self.trs[i]["state"] == "draft" and self.trs[i]["lines"]]
        self._write([self._ev("approve", i, due=_iso(today + timedelta(days=DUE_DAYS))) for i in ids])
        return [("state", i, "draft") for i in ids]

    def cancel_many(self, ids, why=""):
        steps, evs = [], []
        for i in ids:
            t = self.trs.get(i)
            if not t or t["state"] in ("cancelled", "closed"):
                continue
            steps.append(("state", i, t["state"]))
            evs.append(self._ev("state", i, to="cancelled", why=why))
        self._write(evs)
        return steps

    def close_many(self, ids, why=""):
        steps, evs = [], []
        for i in ids:
            t = self.trs.get(i)
            if not t or t["state"] in ("cancelled", "closed"):
                continue
            steps.append(("state", i, t["state"]))
            evs.append(self._ev("state", i, to="closed", why=why))
        self._write(evs)
        return steps

    def undo(self, steps):
        evs = []
        for s in reversed(steps or []):
            if s[0] == "del":
                evs.append(self._ev("del", s[1]))
            elif s[0] == "edit":
                evs.append(self._ev("edit", s[1], lines=s[2], note=s[3]))
            elif s[0] == "lines":
                evs.append(self._ev("lines", s[1], lines=s[2], note=s[3]))
            elif s[0] == "state":
                evs.append(self._ev("state", s[1], to=s[2]))
        if evs:
            self._write(evs)

    # ---- 平台 / 数据库来的 ----
    def apply_events(self, events, today=None):
        """
        平台事件（GET /api/erp/transfer-events）→ 记下来；返回记了几条（别的电脑记过的不再记）。
        门店在扫码枪上自己做的调货单（「Nuovo trasferimento」，2026-12-12）程序原来没有：它的 picked 事件带着单子本身
        （transfer: from / to / lines / createdBy / state）→ 先记成一张「已批准」的单（来源「扫码枪」，编号 = 平台的 extId），
        再记拣货 → 「已拣好 · 等 DDT」，和别的单一样能导出 DDT、算在途、认 DDT、收货对数。
        门店登记后还能「Continua」接着改：平台把单子先取消（放回草稿），改完再登记同一张单。每次都再来一条 picked 事件，
        transfer 是单子现在的样子 → 程序这边跟着取消 / 换成新的行和数量（已收货的不动）。
        """
        n = 0
        for x in events or []:
            evs = self._event(x, today)
            if evs:
                self._write(evs)
                n += len(evs)
        return n

    def _event(self, x, today=None):
        ext, kind = x.get("extId"), x.get("kind")
        t = self.trs.get(ext)
        tr = x.get("transfer") if x.get("origin") == "scanner" and isinstance(x.get("transfer"), dict) else None
        if kind not in ("picked", "received") or not ext or (t is not None and x.get("id") in t["pev"]):
            return []
        pick = dict(pev=x.get("id"), colli=x.get("colli"), pallets=x.get("pallets"), name=x.get("byName") or "", at=x.get("at"))
        if tr is not None and kind == "picked":
            gone = tr.get("state") == "cancelled"
            if t is None:
                c = None if gone else scanner_create(tr)
                if not c:
                    return []
                return [self._ev("create", ext, frm=c["frm"], to=c["to"], lines=c["lines"], note=c["note"], src="scanner"),
                        self._ev("approve", ext, due=_iso((today or date.today()) + timedelta(days=DUE_DAYS))),
                        self._ev("picked", ext, lines=x.get("lines") or [], **pick)]
            if t.get("src") == "scanner" and t["received"] is None:
                if gone:
                    if t["state"] == "cancelled":
                        return []
                    return [self._ev("state", ext, to="cancelled", why="门店在扫码枪上接着改", pev=x.get("id"))]
                c = scanner_create(tr)
                if c and (t["state"] == "cancelled" or t["picked"] is not None):
                    return [self._ev("rescan", ext, lines=c["lines"], picked=x.get("lines") or [], **pick)]
        if t is None:
            return []
        return [self._ev(kind, ext, lines=x.get("lines") or [], **pick)]

    def set_ddt(self, i, ddt, day, lines):
        self._write([self._ev("ddt", i, ddt=ddt, day=_iso(day), lines={str(k): v for k, v in lines.items()})])

    # ---- 查 ----
    def all(self):
        return sorted(self.trs.values(), key=lambda t: str(t["created"]), reverse=True)


def load(settings, me=None):
    configure(settings)
    return Book(folder_of(settings), me=me or me_of(settings)).reload()


# ===================================================================== 状态、对账
def status(t):
    if t["state"] in ("draft", "cancelled", "closed"):
        return t["state"]
    if t["received"] is not None:
        return "diff" if issues(t) else "received"
    if t["ddt"]:
        return "shipped"
    if t["picked"] is not None:
        return "picked"
    return "approved"


def pieces(t):
    return sum(int(x["qty"]) for x in t["lines"])


def value(t):
    return sum(int(x["qty"]) * float(x.get("price") or 0) for x in t["lines"])


def per_line(t):
    """每一行四个数：[{line, asked, picked, reason, ddt, got, damaged}]（还没有的是 None）"""
    pk = {int(p["i"]): p for p in t["picked"] or []}
    rc = {int(r["i"]): r for r in t["received"] or []}
    dd = t["ddt_lines"]
    out = []
    for i, ln in enumerate(t["lines"]):
        p = pk.get(i)
        r = rc.get(i)
        picked = int(p["qty"]) if p else (None if t["picked"] is None else 0)
        out.append({"i": i, "line": ln, "asked": int(ln["qty"]), "picked": picked, "reason": (p or {}).get("reason"),
                    "ddt": None if dd is None else int(dd.get(str(ln.get("code")), 0)),
                    "got": None if t["received"] is None else (int(r["got"]) if r else (picked or 0)),
                    "damaged": int((r or {}).get("damaged") or 0)})
    return out


def issues(t):
    """对不上的地方（中文一句一条）。少拣但有原因的不算问题（门店说清楚了）"""
    out = []
    codes = {str(x.get("code")) for x in t["lines"]}
    for x in per_line(t):
        nm = x["line"].get("name") or x["line"].get("code")
        if x["ddt"] is not None and x["picked"] is not None and x["ddt"] != x["picked"] and x["got"] is None:
            out.append(f"{nm}：拣了 {x['picked']}，DDT 写 {x['ddt']}")        # 收到以后看 DDT 和收到的
        if x["got"] is not None and x["picked"] is not None:
            ref = x["ddt"] if x["ddt"] is not None else x["picked"]
            if x["got"] != ref:
                out.append(f"{nm}：{'DDT' if x['ddt'] is not None else '拣了'} {ref}，收到 {x['got']}")
            if x["damaged"]:
                out.append(f"{nm}：坏了 {x['damaged']}")
    for c, q in (t["ddt_lines"] or {}).items():
        if c not in codes and q:
            out.append(f"DDT 里多了编号 {c}：{q} 件")
    return out


def overdue(t, today=None):
    """超时没动的（中文一句），没有 None"""
    today = today or date.today()
    st = status(t)
    if st == "approved":
        d = _date(t["approved"])
        if d and (today - d).days > LATE_PICK:
            return f"批准 {(today - d).days} 天还没拣"
    if st == "picked":
        d = _date(t["picked_at"])
        if d and (today - d).days > LATE_DDT:
            return f"拣好 {(today - d).days} 天还没看到 DDT"
    if st == "shipped":
        d = _date(t["ddt_on"])
        if d and (today - d).days > LATE_RECV:
            return f"DDT {(today - d).days} 天了还没收货"
    return None


def todo_count(book, today=None):
    """要采购部处理的张数：待审批 + 有差异 + 超时没动的（「门店调货」按钮上的数字）"""
    return sum(1 for t in book.trs.values() if status(t) in ("draft", "diff") or overdue(t, today))


def auto_close(book):
    """收到了、DDT 也认出来了、四个数都对上 → 关单。返回关了的编号"""
    ids = [t["id"] for t in book.trs.values()
           if t["state"] == "approved" and t["received"] is not None and t["ddt"] and not issues(t)]
    if ids:
        book.close_many(ids, why="四个数都对上了")
    return ids


# ===================================================================== ① 从调货建议出单
def from_suggestions(rows, settings=None, book=None, min_sheet=None):
    """
    bal_actions.transfer_suggestions 的行 → [{frm, to, lines, value}]（每对门店一张，货值大的在前）。
    不调出 / 不调入的门店去掉；同一家调入店已经有没走完的调货单里的商品不再出（不重复调）；一张不到 min_sheet 不出。
    """
    if min_sheet is None:
        min_sheet = rules(settings)["min_sheet"] if settings else MIN_SHEET
    nout, nin = no_out(settings), no_in(settings)
    busy = set()
    for t in (book.trs.values() if book else []):
        if status(t) in ("draft", "approved", "picked", "shipped"):
            for x in t["lines"]:
                busy.add((t["to"], str(x.get("code"))))
    sheets = {}
    for r in rows or []:
        frm, to = int(r["frm"]), int(r["to"])
        if frm in nout or to in nin or (to, str(r.get("code"))) in busy:
            continue
        q = int(r.get("qty") or 0)
        if q <= 0:
            continue
        s = sheets.setdefault((frm, to), {"frm": frm, "to": to, "lines": [], "value": 0.0})
        s["lines"].append({"code": str(r.get("code") or ""), "ean": str(r.get("ean") or ""), "name": r.get("name") or "",
                           "dept": r.get("dept") or "", "sup": r.get("sup"), "qty": min(q, MAX_LINE_QTY),
                           "price": round(float(r.get("price") or 0), 4)})
        s["value"] += q * float(r.get("price") or 0)
    out = [s for s in sheets.values() if s["value"] >= min_sheet]
    for s in out:
        s["lines"].sort(key=lambda x: (x["dept"], x["name"]))
    return sorted(out, key=lambda s: -s["value"])


# ===================================================================== ①b 订货时的调货（2026-12-08）
def part_key(m):
    """一行调货属于哪一份：订货的按供应商分（同一天同一家供应商再生成一次 = 换掉这一份），SELL OUT 的叫 sellout"""
    return "o:" + str(m.get("supplier") or m.get("sup") or "?")[:60]


def _parts(x, src):
    """旧的行没有 parts：整行算这张单原来来源的一份"""
    p = x.get("parts")
    if isinstance(p, dict) and p:
        return dict(p)
    return {{"order": "o:?", "manual": "manual", "scanner": "scanner"}.get(src, "sellout"): int(x.get("qty") or 0)}


def from_order(moves):
    """
    订货算出来的调货（transfers.plan / 门店采购 calc["transfers"] / DETERSIVO 的 moves，和导出的调货单 Excel 同一份）
    → [{frm, to, lines: [{code, ean, name, dept, sup, qty, price, parts}], value}]，每对门店一张。件数取整（调货按件）。
    """
    sheets = {}
    for m in moves or []:
        try:
            frm, to = int(m["from"]), int(m["to"])
            q = int(round(float(m.get("pieces") or 0)))
        except (KeyError, TypeError, ValueError):
            continue
        if q <= 0 or frm == to:
            continue
        code, ean = str(m.get("code") or "").strip(), str(m.get("ean") or "").strip()
        if not code and not ean:
            continue
        s = sheets.setdefault((frm, to), {"frm": frm, "to": to, "lines": {}, "value": 0.0})
        x = s["lines"].get(code or ean)
        if x is None:
            x = s["lines"][code or ean] = {"code": code, "ean": ean, "name": str(m.get("desc") or m.get("name") or ""),
                                           "dept": str(m.get("dept") or ""), "sup": m.get("supplier") or "", "qty": 0,
                                           "price": round(float(m.get("price") or 0), 4), "parts": {}}
        k = part_key(m)
        x["parts"][k] = x["parts"].get(k, 0) + q
        x["qty"] = sum(x["parts"].values())
        s["value"] += q * float(m.get("price") or 0)
    out = []
    for s in sheets.values():
        s["lines"] = sorted(s["lines"].values(), key=lambda x: (x["dept"], x["name"]))
        out.append(s)
    return sorted(out, key=lambda s: -s["value"])


def _same_day(t, today):
    return str(t.get("created") or "")[:10] == _iso(today) or str(t.get("approved") or "")[:10] == _iso(today)


def mergeable(t, frm, to, today):
    """能把订货的调货并进去的单：同两家店、今天建的 / 今天批的、已批准、门店还没拣、还没认出 DDT"""
    return (t["frm"] == frm and t["to"] == to and t["state"] == "approved" and t["picked"] is None
            and not t["ddt"] and _same_day(t, today))


def merge_lines(old, new, src=""):
    """
    把订货的行并进一张单：同一个商品同一份（同一家供应商）换成新的件数，别的份加上；新商品加在最后
    （门店拣货事件按行号认，已有的行不挪位置）。→ (新的行, 加了 / 改了几行)
    """
    out = [dict(x, parts=_parts(x, src)) for x in old]
    idx = {}
    for i, x in enumerate(out):
        idx.setdefault(str(x.get("code") or x.get("ean")), i)
    n = 0
    for y in new:
        i = idx.get(str(y.get("code") or y.get("ean")))
        if i is None:
            out.append(dict(y, parts=dict(y["parts"])))
            idx[str(y.get("code") or y.get("ean"))] = len(out) - 1
            n += 1
            continue
        p = out[i]["parts"]
        before = dict(p)
        p.update(y["parts"])
        if p != before:
            out[i]["qty"] = min(sum(p.values()), MAX_LINE_QTY)
            n += 1
    return out, n


def add_order(book, sheets, label="", today=None):
    """
    订货时的调货写进调货单，直接「待拣货」（门店扫码枪下次同步就看得到）。
    · 同两家店今天已经有还没拣的单（mergeable）→ 并进去（merge_lines），不再多开一张（少拣一次、少开一张 DDT）
    · 同一份（同一家供应商）今天已经在一张门店拣了 / 在路上的单里 → 这一行不再出（重新生成订单不会调两次），记进 skipped
    → {"created": [编号], "merged": [编号], "skipped": [(调出, 调入, 商品名)], "undo": 撤销步骤}
    """
    today = today or date.today()
    created, merged, skipped, undo, evs = [], [], [], [], []
    for s in sheets or []:
        frm, to = int(s["frm"]), int(s["to"])
        done = set()                           # 今天已经在走（拣了 / 在路上）的 (商品, 份)
        for t in book.trs.values():
            if t["frm"] == frm and t["to"] == to and t["state"] in ("approved", "closed") and _same_day(t, today) \
                    and not mergeable(t, frm, to, today):
                for x in t["lines"]:
                    for k in _parts(x, t.get("src")):
                        done.add((str(x.get("code") or x.get("ean")), k))
        lines = []
        for y in s["lines"]:
            key = str(y.get("code") or y.get("ean"))
            if any((key, k) in done for k in y["parts"]):
                skipped.append((frm, to, y.get("name") or key))
                continue
            lines.append(y)
        if not lines:
            continue
        target = next((t for t in sorted(book.trs.values(), key=lambda t: str(t["created"]))
                       if mergeable(t, frm, to, today)), None)
        note = label or "订货时的调货"
        if target is not None:
            new, n = merge_lines(target["lines"], lines, target.get("src"))
            if not n:
                continue
            bad = [x for x in new if x["qty"] > MAX_LINE_QTY]
            if bad:
                raise ValueError(f"{bad[0].get('name') or bad[0].get('code')}：{bad[0]['qty']} 件太多了，检查一下")
            nt = target["note"] if label and label in (target["note"] or "") else \
                " · ".join(x for x in (target["note"], label) if x)
            undo.append(("lines", target["id"], list(target["lines"]), target["note"]))
            evs.append(book._ev("lines", target["id"], lines=new, note=nt))
            merged.append(target["id"])
            continue
        i = "T" + datetime.now().strftime("%y%m%d") + "-" + uuid.uuid4().hex[:6]
        evs.append(book._ev("create", i, frm=frm, to=to, lines=lines, note=note, src="order"))
        evs.append(book._ev("approve", i, due=_iso(today + timedelta(days=DUE_DAYS))))
        created.append(i)
        undo.append(("del", i))
    if evs:
        book._write(evs)
    return {"created": created, "merged": merged, "skipped": skipped, "undo": undo}


def source_text(t):
    """调货单从哪来：「SELL OUT」/「订货 · MELONI · 8/12」/ 两个都有（并过的单）"""
    if t.get("src") == "scanner":                    # 门店在扫码枪上自己做的（2026-12-12）
        note = str(t.get("note") or "").strip()
        return "扫码枪" + (f" · {note}" if note else "")
    srcs = set()
    for x in t.get("lines") or []:
        for k in _parts(x, t.get("src")):
            srcs.add("order" if str(k).startswith("o:") else "manual" if k == "manual" else "sellout")
    out = []
    if "sellout" in srcs:
        out.append("SELL OUT")
    if "order" in srcs:
        out.append(str(t.get("note") or "").strip() or "订货")
    if "manual" in srcs:                              # 手动调货单（transfer_import，2026-12-08）
        note = str(t.get("note") or "").strip()
        out.append("手动" + (f" · {note}" if note and "order" not in srcs else ""))
    return " + ".join(out)


def from_order_lines(t):
    """这张单里订货带来的件数合计（取消时提醒：调入店那几箱是少订的）→ (行数, 件数)"""
    n = q = 0
    for x in t.get("lines") or []:
        o = sum(v for k, v in _parts(x, t.get("src")).items() if str(k).startswith("o:"))
        if o > 0:
            n += 1
            q += o
    return n, q


# ===================================================================== ② 发到平台
def dept_name(dept, cats, cat=None):
    """
    分类给扫码枪看名字（用户 2026-12-08「调货里那些分类数字改成分类名字」）：行里记的是大类号（"8"）就换成
    categorie 表的名字；没记就用商品本身的大类；查不到名字保持原样
    """
    d = str(dept or "").strip()
    n = _i(d) if d.isdigit() else None
    if n is not None and n in (cats or {}):
        return cats[n]
    if not d and cat is not None and cat in (cats or {}):
        return cats[cat]
    return d


def _line_out(x, frm, info):
    info = info or {}
    code = str(x.get("code") or "")
    p = (info.get("prods") or {}).get(code) or {}
    sup = p.get("sup", x.get("sup_id"))
    stock = (info.get("stock") or {}).get((int(frm), code))
    out = {"ean": str(x.get("ean") or "")[:20], "code": code[:40], "name": str(x.get("name") or "")[:200],
           "dept": dept_name(x.get("dept"), info.get("cats"), p.get("cat"))[:80], "qty": int(x["qty"])}
    # 门店网页下载的 DDT 清单（ERP 导入）要的：商家编号 / 商家编码 / 调出店库存（和「导出 DDT」一样）
    if sup not in (None, ""):
        out["sup"] = str(_i(sup) if _i(sup) is not None else sup)[:20]
    if p.get("sup_code"):
        out["supCode"] = str(p["sup_code"])[:60]
    if stock is not None:
        try:
            out["stock"] = int(round(float(stock)))
        except (TypeError, ValueError):
            pass
    return out


def snapshot(book, info=None):
    """
    批准了、还没关 / 取消的单 → 平台的格式（行的顺序 = 门店事件里的行号，批准后不再变）。
    info = ddt_info()：分类名字、商家编号 / 编码、调出店库存（没给就只发行本身）
    """
    out = []
    for t in book.trs.values():
        if t["state"] != "approved" or t.get("src") == "scanner":   # 扫码枪做的单平台上本来就有，不再发
            continue
        out.append({"extId": t["id"], "from": t["frm"], "to": t["to"], "due": t["due"], "note": t["note"] or None,
                    "ddt": t["ddt"], "ddtOn": t["ddt_on"], "state": "open",
                    "lines": [_line_out(x, t["frm"], info) for x in t["lines"]]})
    return out


def ddt_info(db, book):
    """
    发到平台前查一次数据库（只读）：批准了的单里所有商品的商家编号 / 编码 / 大类（prodotti）、调出店库存（giacenza）、
    大类名字（categorie）→ {"prods": {编号: {sup, sup_code, cat}}, "stock": {(店, 编号): 件}, "cats": {大类号: 名字}}
    """
    import reorder_service as R
    trs = [t for t in book.trs.values() if t["state"] == "approved"]
    codes = sorted({int(x["code"]) for t in trs for x in t["lines"] if str(x.get("code") or "").isdigit()})
    out = {"prods": {}, "stock": {}, "cats": {}}
    try:
        import sellout as SO
        out["cats"] = dict(SO.category_tree(db).get("cats") or {})
    except Exception:                          # noqa: BLE001  没有名字就发号
        pass
    if not codes:
        return out
    ph = ", ".join(["%s"] * len(codes))
    p = R.read_sql_retry("SELECT CodArticolo AS c, IDFornitore AS sup, ArticoloForn AS sc, Categoria AS cat FROM prodotti "
                         f"WHERE CodArticolo IN ({ph})", db, tuple(codes))
    for r in p.to_dict("records"):
        out["prods"][str(int(r["c"]))] = {"sup": r["sup"], "sup_code": str(r["sc"] or "").strip(), "cat": _i(r["cat"])}
    stores = sorted({int(t["frm"]) for t in trs})
    cols = ", ".join(f"G{s} AS g{s}" for s in stores)
    g = R.read_sql_retry(f"SELECT CodArticolo AS c, {cols} FROM giacenza WHERE CodArticolo IN ({ph})", db, tuple(codes))
    for r in g.to_dict("records"):
        for s in stores:
            v = r.get(f"g{s}")
            if v is not None and v == v:          # NaN（数据库空着）不发
                out["stock"][(s, str(int(r["c"])))] = v
    return out


def push(settings, book, seen, session=None, info=None):
    import booking_api as BA
    if book.folder is None or not os.path.isdir(book.folder):
        raise RuntimeError("调货单的文件夹打不开（订单跟踪文件夹没同步好？），这次不发：发空的会把门店的单全取消")
    trs = snapshot(book, info)
    # 一张没有也发（全关掉）只在记录里确实有调货单、都走完了的时候；什么记录都没读到（没同步好）不发空的
    return BA._call(settings, "PUT", "/api/erp/transfers",
                    body={"seen": int(seen or 0), "transfers": trs, "allowEmpty": not trs and bool(book.trs)},
                    session=session)


def pull(settings, after, session=None):
    import booking_api as BA
    data = BA._call(settings, "GET", "/api/erp/transfer-events", params={"after": int(after or 0)}, session=session)
    return data.get("events") or [], int(data.get("next") or after or 0)


# ===================================================================== ⑤ 认 DDT
DDT_SQL = ("SELECT Ddt AS ddt, Cdata AS d, CodArticolo AS c, SUM(-Quantita) AS q FROM caricolistalist "
           "WHERE Tipo = 'UI' AND Negozio = %s AND Fornitore = %s AND Cdata >= %s AND Cdata <= %s "
           "GROUP BY Ddt, Cdata, CodArticolo")


def ddt_candidates(rows):
    """数据库行 [{ddt, d, c, q}] → {DDT 号: {"day": 日期, "lines": {编号: 件数}}}"""
    out = {}
    for r in rows:
        k = str(r.get("ddt") or "").strip()
        if not k:
            continue
        e = out.setdefault(k, {"day": _date(r.get("d")), "lines": {}})
        c = str(int(r["c"])) if r.get("c") is not None else ""
        if c:
            e["lines"][c] = e["lines"].get(c, 0) + int(round(float(r.get("q") or 0)))
    return out


def best_ddt(t, cands, used=()):
    """这张单拣了的商品和哪张 DDT 最像（一半以上的商品对得上），没有 None"""
    want = {str(x["line"].get("code")) for x in per_line(t) if (x["picked"] or 0) > 0}
    if not want:
        return None
    best, score = None, 0.0
    for k, c in cands.items():
        if k in used:
            continue
        s = len(want & set(c["lines"])) / len(want)
        if s > score:
            best, score = k, s
    return best if score >= 0.5 else None


def match_ddt(book, db, today=None, log=print):
    """
    拣好了还没认出 DDT 的单、和有差异的单（DDT 可能更正过）：在数据库里找调出店 → 调入店的调货 DDT。
    返回认出 / 更新了的 [(编号, DDT 号)]。查不了数据库 → 报错（调用的地方说清楚，不能当成没有 DDT）
    """
    import reorder_service as R
    today = today or date.today()
    used = {t["ddt"] for t in book.trs.values() if t["ddt"]}
    done = []
    for t in book.trs.values():
        if t["state"] != "approved" or t["picked"] is None:
            continue
        if t["ddt"] and not issues(t):
            continue
        since = (_date(t["picked_at"]) or today) - timedelta(days=1)
        df = R.read_sql_retry(DDT_SQL, db, (t["frm"], t["to"], since, today))
        cands = ddt_candidates(df.to_dict("records"))
        k = t["ddt"] if t["ddt"] in cands else best_ddt(t, cands, used - {t["ddt"]})
        if not k:
            continue
        c = cands[k]
        if k != t["ddt"] or c["lines"] != (t["ddt_lines"] or {}):
            book.set_ddt(t["id"], k, c["day"], c["lines"])
            used.add(k)
            done.append((t["id"], k))
    return done


# ===================================================================== 在途（调入店订货时扣掉）
def pending_lines(book, today=None):
    """
    批准了、还没认出 DDT 的单（ERP 里还没动库存）→ order_record.add_lines 的格式：调入店这些件数算在途，
    这次不再向供应商订。拣好了的按拣了的件数。
    """
    today = today or date.today()
    out = []
    for t in book.trs.values():
        if t["state"] != "approved" or t["ddt"]:
            continue
        for x in per_line(t):
            q = x["picked"] if x["picked"] is not None else x["asked"]
            if q <= 0:
                continue
            ln = x["line"]
            out.append({"sid": str(t["to"]), "date": _date(t["approved"]) or today, "ean": str(ln.get("ean") or ""),
                        "code": str(ln.get("code") or ""), "colli": 0.0, "pcs": float(q), "pcs_only": True, "desc": ln.get("name") or "",
                        "supplier": "调货 ← " + store_name(t["frm"])})
    return out


def store_name(s):
    try:
        import sellout as SO
        return SO.NAMES.get(int(s), str(s))
    except Exception:
        return str(s)


# ===================================================================== ④ ERP 导入用的 Excel
DDT_HEAD = ["商品编号", "商品条码", "商品名称", "商家编号", "商家编码", "数量", "库存"]


def ddt_rows(t, prods=None, stock=None):
    """
    要开 DDT 的行（拣了的；还没拣就按批准的件数）：[商品编号, 条码, 名称, 商家编号, 商家编码, 数量, 库存]。
    prods = {编号: {"sup": IDFornitore, "sup_code": ArticoloForn}}；stock = {编号: 调出店现在的库存}
    """
    prods, stock = prods or {}, stock or {}
    out = []
    for x in per_line(t):
        q = x["picked"] if x["picked"] is not None else x["asked"]
        if q <= 0:
            continue
        ln = x["line"]
        c = str(ln.get("code") or "")
        p = prods.get(c) or {}
        sup = p.get("sup", ln.get("sup"))
        out.append([c, str(ln.get("ean") or ""), " " + str(ln.get("name") or "").strip(),
                    int(sup) if sup not in (None, "") else "", str(p.get("sup_code") or ""), int(q),
                    int(stock[c]) if c in stock and stock[c] is not None else ""])
    return out


def export_ddt(t, path, prods=None, stock=None):
    """照 ERP 导出的格式（用户给的 1323361.xlsx：一页、第 1 行列名、编号 / 条码是文字）写 Excel"""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = f"TR-{store_name(t['frm'])}-{store_name(t['to'])}"[:31].replace("/", "-")
    ws.append(DDT_HEAD)
    for r in ddt_rows(t, prods, stock):
        ws.append(r)
    for row in ws.iter_rows(min_row=2, max_col=2):
        for c in row:
            c.number_format = "@"
    for col, w in zip("ABCDEFG", (10, 16, 44, 10, 12, 8, 8)):
        ws.column_dimensions[col].width = w
    wb.save(path)
    return path


PROD_SQL = "SELECT CodArticolo AS c, IDFornitore AS sup, ArticoloForn AS sc FROM prodotti WHERE CodArticolo IN ({})"


def ddt_extra(db, t):
    """导出 DDT 用：商品的商家编号 IDFornitore / 商家编码 ArticoloForn（prodotti）和调出店现在的库存（giacenza）"""
    import reorder_service as R
    codes = [int(x["code"]) for x in t["lines"] if str(x.get("code") or "").isdigit()]
    if not codes:
        return {}, {}
    ph = ", ".join(["%s"] * len(codes))
    p = R.read_sql_retry(PROD_SQL.format(ph), db, tuple(codes))
    prods = {str(int(r["c"])): {"sup": r["sup"], "sup_code": str(r["sc"] or "").strip()} for r in p.to_dict("records")}
    g = R.read_sql_retry(f"SELECT CodArticolo AS c, G{int(t['frm'])} AS s FROM giacenza WHERE CodArticolo IN ({ph})", db, tuple(codes))
    stock = {str(int(r["c"])): r["s"] for r in g.to_dict("records")}
    return prods, stock
