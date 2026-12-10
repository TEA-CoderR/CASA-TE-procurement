"""
采销动作（2026-12-05 SELL OUT 第 ② ③ 步，设计：claude.ai「SELL OUT 采销平衡（L−N）设计方案」）

② 采销动作：以「一家门店 × 一家供应商」为单位挂一个动作，到复查日（默认 30 天）要人复查：
   · 暂停进货（压货严重时建议）、只补紧急（在压货时建议）：总仓采购 / 门店采购算完箱数后，这家店这家供应商的商品
     只留「紧急缺货」的（store_orders.is_urgent：库存 + 在途够卖不到 7 天、而且卖得动），别的箱数默认改成 0
     （算「手动修改」，可以在订货明细里改回来、也可以一键恢复）；还在订的，生成订单前要确认。不自动删商品。
   · 留意断货（库存在减少 / 减少快时建议）：只提醒，不改箱数（加多少还是订货算法定）。
   用户 2026-12-04 定：「订货时提醒 + 默认不勾 + 要确认」，不自动删商品。
   记在同步文件夹（订单跟踪文件夹）里「Azioni acquisti (programma)」，和订单跟踪一样每台电脑 / 每个人写自己的文件
   （act_电脑_人.jsonl，只加不改），读的时候把所有人的合起来；设置、解除、延长、撤销都是加一条记录。
③ 调货建议：压货的店里够卖很久的商品，调给同一个商品快卖断的店（transfer_suggestions）。只给建议、导出，不下单。

不 import PySide6。
"""
import json
import math
import os
import re
import socket
import uuid
from datetime import date, datetime, timedelta

DIR = "Azioni acquisti (programma)"
DAYS = 30                     # 动作默认多久后复查

# (键, 名字, 颜色)
ACTIONS = (("stop", "暂停进货", "err"),
           ("urgent", "只补紧急", "warn"),
           ("watch", "留意断货", "accent"))
ACTION_NAME = {k: n for k, n, _t in ACTIONS}
ACTION_TONE = {k: t for k, _n, t in ACTIONS}
HOLD = ("stop", "urgent")     # 订货时只留紧急缺货商品的动作
# 采销平衡等级 → 建议的动作（sellout.BAL_LEVELS 的键）
SUGGEST = {"over2": "stop", "over1": "urgent", "under1": "watch", "under2": "watch"}
ACTION_TIP = {
    "stop": "订货时这家店这家供应商只留紧急缺货的商品（库存 + 在途够卖不到 7 天），别的默认不订；还在订的生成订单前要确认。"
            "缺货先看别的店能不能调（SELL OUT「调货建议」）",
    "urgent": "订货时这家店这家供应商只留紧急缺货的商品，别的默认不订（可以在订货明细里改回来）；还在订的生成订单前要确认",
    "watch": "只提醒：订货时顶上写着这家店这家供应商库存在减少，留意断货；箱数不改",
}


def _safe(s):
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(s or "")).strip("-") or "x"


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


def folder_of(settings):
    """动作记录放在哪：订单跟踪文件夹下面的 DIR；订单跟踪文件夹没设置 → None"""
    cfg = (settings or {}).get("tracking") or {}
    f = cfg.get("folder") or ""
    return os.path.join(f, DIR) if f and os.path.isdir(f) else None


def me_of(settings):
    cfg = (settings or {}).get("tracking") or {}
    me = cfg.get("me") or (settings or {}).get("user_name") or ""
    if not me:
        try:
            import getpass
            me = getpass.getuser()
        except Exception:
            me = "?"
    return str(me).strip()


class Book:
    """
    所有人的采销动作。acts {编号: {store, sup, sup_name, action, start, until, bal, chg, lv, note, by, at,
                                   ended（解除的日期 / None）, ended_by}}
    事件：set（新设）· end（解除）· extend（改复查日）· del（撤销新设）· reopen（撤销解除）
    """

    def __init__(self, folder, me="?", host=None):
        self.folder = folder
        self.me = me or "?"
        host = host or os.environ.get("COMPUTERNAME") or socket.gethostname()
        self.file = os.path.join(folder, f"act_{_safe(host)}_{_safe(self.me)}.jsonl") if folder else None
        self.acts = {}
        self._sig = None

    # ---- 读 ----
    def _files(self):
        try:
            return sorted(os.path.join(self.folder, f) for f in os.listdir(self.folder)
                          if f.startswith("act_") and f.endswith(".jsonl"))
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
        self.acts = {}
        for e in sorted(evs, key=lambda e: str(e["t"])):
            self._apply(e)
        self._sig = sig
        return self

    def _apply(self, e):
        k, i = e["e"], e["id"]
        a = self.acts.get(i)
        if k == "set":
            self.acts[i] = {"id": i, "store": int(e["store"]), "sup": int(e["sup"]), "sup_name": e.get("sup_name") or "",
                            "action": e.get("action"), "start": e.get("start"), "until": e.get("until"),
                            "bal": e.get("bal"), "chg": e.get("chg"), "lv": e.get("lv"), "note": e.get("note") or "",
                            "by": e.get("by") or "", "at": e["t"], "ended": None, "ended_by": ""}
        elif a is None:
            return
        elif k == "del":
            self.acts.pop(i, None)
        elif k == "end":
            a["ended"], a["ended_by"] = e.get("day") or str(e["t"])[:10], e.get("by") or ""
        elif k == "reopen":
            a["ended"], a["ended_by"] = None, ""
        elif k == "extend":
            a["until"] = e.get("until") or a["until"]

    # ---- 写 ----
    def _write(self, evs):
        if not self.file:
            raise RuntimeError("还没设置订单跟踪文件夹（采购订单跟踪 → 设置），采销动作没地方记")
        os.makedirs(self.folder, exist_ok=True)
        with open(self.file, "a", encoding="utf-8", newline="") as f:
            for e in evs:
                f.write(json.dumps(e, ensure_ascii=False, default=str) + "\n")
        for e in evs:
            self._apply(e)
        self._sig = self.signature()

    def _ev(self, kind, i, **k):
        return dict(e=kind, id=i, t=datetime.now().isoformat(timespec="microseconds"), by=self.me, **k)

    def set_many(self, items, until, today=None, note=""):
        """
        items = [{store, sup, sup_name, action, bal, chg, lv}]；同一家店同一家供应商已经有动作的先解除（换成新的）。
        返回撤销用的事件列表（undo(返回值)）
        """
        today = today or date.today()
        evs, undo = [], []
        for x in items:
            old = self.find(x["store"], x["sup"], today)
            if old is not None:
                evs.append(self._ev("end", old["id"], day=_iso(today)))
                undo.append(("reopen", old["id"]))
            i = uuid.uuid4().hex[:12]
            evs.append(self._ev("set", i, store=int(x["store"]), sup=int(x["sup"]), sup_name=x.get("sup_name") or "",
                                action=x["action"], start=_iso(today), until=_iso(until),
                                bal=x.get("bal"), chg=x.get("chg"), lv=x.get("lv"), note=note))
            undo.append(("del", i))
        self._write(evs)
        return undo

    def end_many(self, ids, today=None):
        today = today or date.today()
        ids = [i for i in ids if i in self.acts and not self.acts[i]["ended"]]
        self._write([self._ev("end", i, day=_iso(today)) for i in ids])
        return [("reopen", i) for i in ids]

    def extend_many(self, ids, until):
        ids = [i for i in ids if i in self.acts]
        old = [("extend", i, self.acts[i]["until"]) for i in ids]
        self._write([self._ev("extend", i, until=_iso(until)) for i in ids])
        return old

    def undo(self, steps):
        """撤销 set_many / end_many / extend_many 的返回值（倒着来）"""
        evs = []
        for s in reversed(steps or []):
            if s[0] == "extend":
                evs.append(self._ev("extend", s[1], until=s[2]))
            else:
                evs.append(self._ev(s[0], s[1]))
        if evs:
            self._write(evs)

    # ---- 查 ----
    def active(self, today=None):
        """还在生效的（没解除；到了复查日也算生效，等人复查）"""
        return [a for a in self.acts.values() if not a["ended"]]

    def find(self, store, sup, today=None):
        for a in self.active(today):
            if a["store"] == int(store) and a["sup"] == int(sup):
                return a
        return None

    def by_store(self, today=None):
        """{门店: {供应商编号: 动作}}"""
        out = {}
        for a in self.active(today):
            out.setdefault(a["store"], {})[a["sup"]] = a
        return out

    def due(self, today=None):
        """到复查日了的"""
        today = today or date.today()
        return [a for a in self.active(today) if (_date(a.get("until")) or today) <= today]


def load(settings, me=None):
    """打开所有人的采销动作；订单跟踪文件夹没设置 → 空的 Book（folder = None，写会报错）"""
    return Book(folder_of(settings), me=me or me_of(settings)).reload()


def default_until(today=None):
    return (today or date.today()) + timedelta(days=DAYS)


# =====================================================================
# 从 SELL OUT 的结果找「门店 × 供应商」的等级（设置动作的候选）
# =====================================================================
def candidates(groups, scope, warehouse=0):
    """
    groups = sellout.group_bal(res, "sup") 的行。返回 [{store, sup, sup_name, lv, bal, chg, action}]：
    一家店看 → 每个供应商那一行的等级；几家店一起看 → 每个供应商的「各店」（per_bal）。仓库不算（不卖东西）。
    action = 等级建议的动作（没有建议的不列）
    """
    shops = [s for s in (scope or ()) if s != warehouse]
    out = []
    for r in groups:
        sup = r.get("key")
        if sup in (None, "", 0):
            continue
        name = r.get("name") or str(sup)
        if len(shops) == 1:
            pairs = [(shops[0], r.get("bal"), r.get("bal_lv"), r.get("bal_chg"))]
        else:
            pairs = [(s, v, lv, chg) for s, (v, lv, chg) in (r.get("per_bal") or {}).items()]
        for s, v, lv, chg in pairs:
            act = SUGGEST.get(lv)
            if act:
                out.append({"store": int(s), "sup": int(sup), "sup_name": name, "lv": lv, "bal": v, "chg": chg,
                            "action": act})
    out.sort(key=lambda x: (x["chg"] if x["chg"] is not None else 0))
    return out


# =====================================================================
# 订货时：哪些行默认不订（总仓采购 / 门店采购）
# =====================================================================
def held_rows(items, lines, dem, acts, is_urgent):
    """
    一家店、一个 SCHEDA：items = SCHEDA 的商品；lines = {行号: 箱数}；dem = {商品编号: 订货算法那一行（要有 sup = 数据库供应商）}；
    acts = {供应商编号: 动作}（这家店的）；is_urgent(d) = 紧急缺货吗。
    返回 {行号: 动作}：这家店这家供应商在「暂停进货 / 只补紧急」、而且不是紧急缺货、现在有箱数的行
    """
    out = {}
    if not acts:
        return out
    for it in items or []:
        row = it["row"]
        if (lines or {}).get(row, 0) <= 0:
            continue
        d = (dem or {}).get(it.get("db_code") or it.get("code"))
        if not d:
            continue
        try:
            a = acts.get(int(d.get("sup")))
        except (TypeError, ValueError):
            a = None
        if a and a["action"] in HOLD and not is_urgent(d):
            out[row] = a
    return out


def pair_acts(items, dem, acts):
    """一家店、一个 SCHEDA 里有动作的供应商：{供应商编号: 动作}（顶上提醒 / 生成前确认用）"""
    out = {}
    for it in items or []:
        d = (dem or {}).get(it.get("db_code") or it.get("code"))
        try:
            a = acts.get(int((d or {}).get("sup")))
        except (TypeError, ValueError):
            a = None
        if a:
            out[a["sup"]] = a
    return out


# =====================================================================
# ③ 门店之间调货建议
# =====================================================================
DONOR_DAYS = 90       # 调出的店：这个商品够卖 ≥ 90 天（或这段时间一件没卖、还有库存）
NEED_DAYS = 14        # 调入的店：够卖不到 14 天、而且 14 天里至少卖得掉 1 件
KEEP_DAYS = 45        # 调出的店自己留够 45 天的销量
KEEP_SHARE = 1 / 3    # 调出的店至少留现在库存的三分之一，最少 KEEP_MIN 件：不把架子搬空（用户 2026-12-10「最好不要把调出店的库存搬空」，
KEEP_MIN = 1          # 以前一件没卖过的商品会整个调走，例如 2 个电瓶全调走）
FILL_DAYS = 30        # 调入的店补到够卖 30 天
MIN_VALUE = 10.0      # 一行调货的货值（件数 × 进价）不到 € 10 不值得调（和门店配货的调货设置一样）


SEASON = 1            # 季节货单独算（用户 2026-12-10 选「季节货单独规则」：圣诞货以前一条建议都没有）


# 设置里能改的（「调货」页 →「调货设置」→ 调货建议，存 settings["transfer_flow"]["suggest"]，全公司统一，2026-12-10）
SUGGEST_KEYS = ("donor_days", "keep_days", "keep_share", "keep_min", "need_days", "fill_days", "min_value", "season")


def suggest_defaults():
    return {"donor_days": DONOR_DAYS, "keep_days": KEEP_DAYS, "keep_share": KEEP_SHARE, "keep_min": KEEP_MIN,
            "need_days": NEED_DAYS, "fill_days": FILL_DAYS, "min_value": MIN_VALUE, "season": SEASON}


# ---- 季节货（圣诞等）：采销平衡里是「季节货 · 不评判」，不会是压货的店，按以前的规则永远没有调货建议。
# 改成：季节货不看采销平衡，每家店都可以调出（门店设置里不调出 / 不调入的照样去掉）；天数按「到季末还剩几天」算：
# 调出店留够卖到季末的量（而且至少留库存的 keep_share、keep_min 件，不搬空），调入店补到够卖到季末；季末一过（或还没到季节）不调。
def _easter(y):
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mo = (h + l - 7 * m + 114) // 31
    return date(y, mo, (h + l - 7 * m + 114) % 31 + 1)


def _windows(y):
    """[(关键词, 季节开始, 季末)]：季末 = 节日前一天 / 当天（之后不再调）"""
    ea = _easter(y)
    return [(("NATAL", "CHRISTMAS", "XMAS", "PRESEP"), date(y, 10, 15), date(y, 12, 24)),
            (("BEFANA",), date(y - 1, 11, 15), date(y, 1, 6)),
            (("BEFANA",), date(y, 11, 15), date(y + 1, 1, 6)),
            (("HALLOWEEN",), date(y, 9, 15), date(y, 10, 31)),
            (("PASQUA",), ea - timedelta(days=50), ea),
            (("CARNEVAL",), ea - timedelta(days=87), ea - timedelta(days=47))]


def season_end(texts, today=None):
    """商品名 / 供应商 / 分类里有季节词（sellout.SEASON_WORDS）而且今天在这个季节里 → 季末日期；不是季节货 / 不在季节里 → None"""
    t = " ".join(str(x or "") for x in texts).upper()
    today = today or date.today()
    ends = [e for words, s, e in _windows(today.year) if s <= today <= e and any(w in t for w in words)]
    return min(ends) if ends else None


def is_season_item(r):
    import sellout as SO
    return SO.is_season(r.get("name"), r.get("sup_name"), r.get("cat_name"), r.get("mid"), r.get("small"))


def suggest_params(settings=None):
    """调货建议的参数：设置里改过的 + 默认（坏值不要）"""
    p = suggest_defaults()
    got = (((settings or {}).get("transfer_flow") or {}).get("suggest")) or {}
    for k in SUGGEST_KEYS:
        try:
            v = float(got[k])
        except (KeyError, TypeError, ValueError):
            continue
        if v >= 0 and not (k == "keep_share" and v > 1):
            p[k] = v
    return p


def _cover(stock, daily):
    if daily <= 0:
        return math.inf if stock > 0 else 0.0
    return max(0.0, stock) / daily


def _pq(per, s):
    return float((per.get(s) or {}).get("pq") or 0.0)


def _sv(per, s):
    return float((per.get(s) or {}).get("sv") or 0.0)


def _rate(per, s):
    """销售率 = 这段时间卖了几件 ÷ 进了几件（没进货 = None）"""
    x = per.get(s) or {}
    pq = float(x.get("pq") or 0.0)
    return float(x.get("sq") or 0.0) / pq if pq > 0 else None


def transfer_suggestions(rows, days, stores, donors=None, warehouse=0, params=None, today=None, no_out=(), no_in=()):
    """
    rows = SELL OUT 商品行（每行 per[门店] = {stock, sq, pq, pv, cost, sv}，库存是现在的）；days = 这段时间几天；
    stores = 参与的门店（仓库不算）；donors = {(门店, 供应商)}：只从这些「压货」的店 × 供应商调出（None = 都可以）。
    返回 [{code, ean, name, sup, sup_name, frm, to, qty, value, price, frm_stock, frm_days, to_stock, to_days, to_daily, dept}]，
    货值大的在前。一个商品先给最缺的店，从多出来最多的店调；同一家调出店调给几家店时，留够自己的那份不重复算。
    季节货（params["season"] 开着）：不看 donors，天数按到季末还剩几天（行里 season_end = 季末日期，别的行是 None）。
    no_out / no_in = 「调货设置 → 门店」里不调出 / 不调入的店：算建议时就跳过（2026-12-10：以前到生成调货单才去掉，
    FOIANO 只调入却出现在调出那边，还占掉了别的店本来能调给 MARLIA 的那份）
    """
    no_out, no_in = set(no_out or ()), set(no_in or ())
    days = max(1, int(days or 1))
    P = dict(suggest_defaults(), **(params or {}))
    donor_days, keep_days, keep_share, keep_min = P["donor_days"], P["keep_days"], P["keep_share"], P["keep_min"]
    need_days, fill_days, min_value = P["need_days"], P["fill_days"], P["min_value"]
    shops = [s for s in stores if s != warehouse]
    today = today or date.today()
    out = []
    for r in rows:
        r_donor_days, r_keep_days, r_need_days, r_fill_days, s_end = donor_days, keep_days, need_days, fill_days, None
        if P.get("season") and is_season_item(r):
            s_end = season_end((r.get("name"), r.get("sup_name"), r.get("cat_name"), r.get("mid"), r.get("small")), today)
            if s_end is None:
                continue                      # 季节过了（或还没到）：不调
            left = max(1, (s_end - today).days + 1)
            r_donor_days = r_keep_days = r_need_days = r_fill_days = left
        per = r.get("per") or {}
        price = None
        pq, pv = r.get("pq") or 0.0, r.get("pv") or 0.0
        sq, cost = r.get("sq") or 0.0, r.get("cost") or 0.0
        if sq > 0 and cost > 0:
            price = cost / sq
        elif pq > 0 and pv > 0:
            price = pv / pq
        if not price:
            continue
        info = {}
        for s in shops:
            x = per.get(s) or {}
            stock = float(x.get("stock") or 0.0)
            daily = float(x.get("sq") or 0.0) / days
            info[s] = (stock, daily)
        # 多出来的（调出）
        spare = {}
        for s, (stock, daily) in info.items():
            if s in no_out:
                continue
            if s_end is None and donors is not None and (s, r.get("sup")) not in donors:
                continue
            if stock <= 0 or _cover(stock, daily) < r_donor_days:
                continue
            n = math.floor(stock - max(daily * r_keep_days, stock * keep_share, keep_min))
            if n >= 1:
                spare[s] = n
        if not spare:
            continue
        # 缺的（调入）：最缺的先
        needs = []
        for s, (stock, daily) in info.items():
            if s in spare or s in no_in or daily * r_need_days < 1 - 1e-9:
                continue
            cov = _cover(stock, daily)
            if cov >= r_need_days:
                continue
            want = math.ceil(daily * r_fill_days - max(0.0, stock))
            if want >= 1:
                needs.append((cov, s, want))
        needs.sort()
        rem = {k: info[k][0] for k in spare}          # 调出店调完几张以后还剩几件（同一个商品调给几家店）
        # 一家调入店先从多出来最多的店拿，不够再从下一家补（用户 2026-12-10「这个限制可以改」：以前一个商品只从一家店拿）
        for cov, s, want in needs:
            if not any(v >= 1 for v in spare.values()):
                break
            ts, td = info[s]
            got = 0
            tried = set()
            while want - got >= 1:
                cands = [k for k, v in spare.items() if v >= 1 and k not in tried]
                if not cands:
                    break
                frm = max(cands, key=lambda k: spare[k])
                tried.add(frm)
                q = int(min(want - got, spare[frm]))
                if q * price < min_value:
                    break                     # 下一家多出来的只会更少：这一行太小不值得调
                spare[frm] -= q
                rem[frm] -= q
                got += q
                fs, fd = info[frm]
                out.append({"code": r.get("code"), "ean": r.get("ean"), "name": r.get("name"), "sup": r.get("sup"),
                            "sup_name": r.get("sup_name"), "frm": frm, "to": s, "qty": q, "price": price,
                            "value": q * price, "frm_stock": fs, "frm_days": _cover(fs, fd), "to_stock": ts,
                            "to_days": cov, "to_daily": td, "season_end": s_end,
                            # 看得出为什么调（用户 2026-12-10「要能判断调出门店和调入门店的销售数据」）：这段时间卖了几件、调完够卖几天
                            "days": days, "frm_daily": fd, "frm_sold": fd * days, "to_sold": td * days,
                            "frm_after": _cover(rem[frm], fd), "to_after": _cover(ts + got, td),
                            # 表格里可以选显示的（默认不显示）：两边的进货、销售额、销售率（卖了 / 进了）、调后库存，各店合计
                            "frm_left": rem[frm], "to_left": ts + got,
                            "frm_pq": _pq(per, frm), "to_pq": _pq(per, s), "frm_sv": _sv(per, frm), "to_sv": _sv(per, s),
                            "frm_rate": _rate(per, frm), "to_rate": _rate(per, s),
                            "all_stock": sum(v[0] for v in info.values()), "all_sold": sum(v[1] for v in info.values()) * days,
                            "dept": " · ".join(x for x in (r.get("cat_name"), r.get("mid")) if x)})   # 扫码枪按部门排拣货顺序
    out.sort(key=lambda x: -x["value"])
    return out


def export_transfers(rows, path, names, period=""):
    """调货建议导出意大利文 Excel（给门店）：总表 + 每家调出店一页（拣货用）"""
    import xlsx_report as X

    def dd(v):
        return None if v == math.inf else round(v)
    cols = [X.Col("Da", 12, bold=True), X.Col("A", 12, bold=True), X.Col("Cod.Art.", 11), X.Col("EAN", 16, "ean"),
            X.Col("Descrizione", 40, bold=True), X.Col("Fornitore", 22), X.Col("Pezzi", 8, "num"),
            X.Col("Valore", 11, "price"), X.Col("Giacenza da", 11, "num"), X.Col("Giorni da", 9, "num"),
            X.Col("Giacenza a", 11, "num"), X.Col("Giorni a", 9, "num")]

    def line(x):
        return [names.get(x["frm"], x["frm"]), names.get(x["to"], x["to"]), x["code"], x["ean"] or "", x["name"],
                x["sup_name"] or "", x["qty"], round(x["value"], 2), x["frm_stock"], dd(x["frm_days"]),
                x["to_stock"], dd(x["to_days"])]
    sub = "CASA&TE · trasferimenti consigliati tra negozi" + (f" · vendite {period}" if period else "") + \
        f" · generato il {date.today():%d/%m/%Y}"
    wb = X.new_book()
    X.add_sheet(wb, "Trasferimenti", "Trasferimenti consigliati", sub, cols, [line(x) for x in rows],
                photo_eans=[x["ean"] or "" for x in rows])
    for s in sorted({x["frm"] for x in rows}):
        mine = [x for x in rows if x["frm"] == s]
        X.add_sheet(wb, str(names.get(s, s)), f"Da {names.get(s, s)}", sub, cols, [line(x) for x in mine],
                    photo_eans=[x["ean"] or "" for x in mine])
    wb.save(path)
    return path
