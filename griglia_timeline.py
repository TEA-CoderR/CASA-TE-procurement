"""
Griglia 停售 / 新品时间线（2026-11-29 用户：「给停售产品和新品做一个时间线，知道停售产品是哪个时间停售的、
新品是哪个时候出现的；停售产品又重新出现了，给我一个提醒」）。

每次 Griglia 统计（读这周报价）后记一次变化，只记「变了」的那天：
  停售     Griglia 里的商品，这次所有批发商报价里都没有了（上次还有）
  重新出现 以前记成停售的商品，这次又有批发商报价了（不管它还在不在 Griglia 里）
  新品     报价里有、Griglia 里没有的商品，第一次被看到
记录 = {"since": 第一次记录的日期, "last": 最后一次记录的日期, "labels": [上次读到的批发商],
        "items": {条码: {"ev": [[日期, 种类, 记号], …], "name": 名称, "sup": Griglia 供应商}}}
记号：""  = 那天读报价时发现的；"est" = 第一次记录时用以前的「新上架记录」（每家报价里每个条码第一次 / 最后一次
看到的日期）推算的；"before" = 记录开始之前就是这样了（日期写的是记录开始那天）。

防误报（程序设计准则：数据对不上要挡住）：这次少了上次有的某家批发商的报价（文件没放 / 读不了），
这次不记新的停售（否则那家的商品会全部变成停售，下周又全部「重新出现」）。

和新上架记录一样：本机一份 + 工作文件夹「_程序数据」里每台电脑一份，读的时候合起来。
不依赖界面，可以单独测试。
"""
import os
import json

GONE, BACK, NEW = "gone", "back", "new"
RECENT_DAYS = 14               # 「最近重新出现」：14 天内的才提醒
FILE_PREFIX = "Griglia时间线_"


# ---------- 读写 ----------
def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save(path, tl):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8", newline="") as f:
            json.dump(tl, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(path + ".tmp", path)
    except Exception:
        pass


def _clean(ev):
    """按日期排好，连着两条一样的种类只留早的那条"""
    out = []
    for e in sorted((list(x) + ["", ""])[:3] for x in ev if x and x[0]):
        if out and out[-1][1] == e[1]:
            continue
        out.append(e)
    return out


def merge(a, b):
    """两份记录合起来：每个条码的变化合在一起按日期排；since 取早的；last / labels 取最后记录的那份"""
    a, b = a or {}, b or {}
    if not a:
        return json.loads(json.dumps(b)) if b else {}
    if not b:
        return json.loads(json.dumps(a))
    newer = a if (a.get("last") or "") >= (b.get("last") or "") else b
    out = {"since": min(x for x in (a.get("since"), b.get("since")) if x) if (a.get("since") or b.get("since")) else None,
           "last": newer.get("last"), "labels": list(newer.get("labels") or []), "items": {}}
    for src in (a, b):
        for e, rec in (src.get("items") or {}).items():
            cur = out["items"].setdefault(e, {"ev": []})
            cur["ev"] = cur["ev"] + [list(x) for x in rec.get("ev") or []]
            for k in ("name", "sup"):
                if rec.get(k) and not cur.get(k):
                    cur[k] = rec[k]
    for rec in out["items"].values():
        rec["ev"] = _clean(rec["ev"])
    return out


def shared_files(shared_dir):
    try:
        return [os.path.join(shared_dir, n) for n in sorted(os.listdir(shared_dir))
                if n.startswith(FILE_PREFIX) and n.endswith(".json") and "conflict" not in n.lower()]
    except OSError:
        return []


def load_all(path, shared_dir=None):
    tl = load(path)
    for p in shared_files(shared_dir) if shared_dir else []:
        tl = merge(tl, load(p))
    return tl


def save_all(path, tl, shared_dir=None, pc=None):
    """本机一份；同步盘里只写这台电脑自己那份（不会两台电脑改同一个文件）"""
    save(path, tl)
    if shared_dir:
        if not pc:
            import workspace as W
            pc = W.me()
        save(os.path.join(shared_dir, "%s%s.json" % (FILE_PREFIX, pc)), tl)


# ---------- 状态 ----------
def state(rec):
    """这个条码现在记的是什么：GONE / BACK / NEW / None（看最后一条停售 / 重新出现）"""
    ev = (rec or {}).get("ev") or []
    for d, k, *_ in reversed(ev):
        if k in (GONE, BACK):
            return k
    return NEW if any(x[1] == NEW for x in ev) else None


def last_of(rec, kind):
    """这个条码最后一次 kind 的 [日期, 种类, 记号]；没有返回 None"""
    for x in reversed((rec or {}).get("ev") or []):
        if x[1] == kind:
            return x
    return None


def first_of(rec, kind):
    for x in (rec or {}).get("ev") or []:
        if x[1] == kind:
            return x
    return None


# ---------- 用以前的新上架记录推算（第一次记录时） ----------
def _seen_index(seen):
    """新上架记录 → (每个条码 [最早, 最晚, 最早是不是那家的开始日], 所有记录过的日期, 最早的开始日)"""
    idx, dates, starts = {}, set(), []
    for lab, rec in (seen or {}).items():
        since = rec.get("since")
        if since:
            starts.append(since)
            dates.add(since)
        for e, (f, l) in (rec.get("eans") or {}).items():
            dates.update((f, l))
            cur = idx.get(e)
            base = bool(since) and f <= since
            if not cur:
                idx[e] = [f, l, base]
            else:
                if f < cur[0]:
                    cur[0], cur[2] = f, base
                elif f == cur[0]:
                    cur[2] = cur[2] or base
                cur[1] = max(cur[1], l)
    return idx, sorted(dates), (min(starts) if starts else None)


def _gone_guess(e, idx, dates, start, today):
    """第一次记录时已经停售的：最后一次在报价里之后、下一次读报价那天；一次都没见过 → 记录开始以前"""
    s = idx.get(e)
    if not s:
        return [start or today, GONE, "before"]
    nxt = next((d for d in dates if d > s[1]), None)
    if not nxt or nxt >= today:
        return [today, GONE, ""]
    return [nxt, GONE, "est"]


def _new_guess(e, idx, start, today):
    s = idx.get(e)
    if not s:
        return [today, NEW, ""] if start and start < today else [start or today, NEW, "before"]
    if s[2]:
        return [s[0], NEW, "before"]
    return [s[0], NEW, "est"]


# ---------- 每次统计后更新 ----------
def update(tl, today, labels, offered, gone, new, seen=None):
    """
    tl      现在的记录（load_all 的结果，可以是 {}）
    today   这次的日期 YYYY-MM-DD
    labels  这次读到的批发商
    offered 这次报价里所有条码（集合）
    gone    这次停售的 Griglia 商品 {条码: {"name", "supplier"}}（stats 的 gone，加替代品之前的）
    new     这次的新品 {条码: [哪几家批发商在做]}（只在上次没有的批发商那里有的：那家刚开始读，当成原来就有）
    seen    新上架记录（只在第一次记录时用来推算以前的日期）
    返回 (新记录, {"gone": [这次新停售的条码], "back": [这次重新出现的条码], "skipped": 少了哪几家（这次没记停售）})
    """
    tl = json.loads(json.dumps(tl or {}))
    first = not tl.get("items") and not tl.get("last")
    items = tl.setdefault("items", {})
    prev = list(tl.get("labels") or [])
    missing = [l for l in prev if l not in labels]
    idx, dates, start = _seen_index(seen) if first else ({}, [], None)
    res = {"gone": [], "back": [], "skipped": missing}
    # 停售 → 又有报价了
    for e, rec in items.items():
        if state(rec) == GONE and e in offered:
            rec["ev"].append([today, BACK, ""])
            res["back"].append(e)
    # 新停售
    if not missing:
        for e, x in gone.items():
            rec = items.setdefault(e, {"ev": []})
            if x.get("name"):
                rec["name"] = x["name"]
            if x.get("supplier"):
                rec["sup"] = x["supplier"]
            if state(rec) == GONE:
                continue
            ev = _gone_guess(e, idx, dates, start, today) if first else [today, GONE, ""]
            rec["ev"].append(ev)
            if not first:
                res["gone"].append(e)
    # 新品第一次出现
    for e, labs in new.items():
        rec = items.get(e)
        if rec and first_of(rec, NEW):
            continue
        rec = items.setdefault(e, {"ev": []})              # 新品不存名称（一万多个，名称从这次报价里拿）
        if first:
            ev = _new_guess(e, idx, start, today)
        elif prev and labs and not any(l in prev for l in labs):
            ev = [today, NEW, "before"]                    # 新加的批发商（或改了名）：它的商品不算这天才出现
        else:
            ev = [today, NEW, ""]
        rec["ev"].append(ev)
    for rec in items.values():
        rec["ev"] = _clean(rec["ev"])
    tl["since"] = tl.get("since") or (min(start, today) if start else today)
    tl["last"] = max(today, tl.get("last") or today)
    tl["labels"] = list(labels)
    return tl, res


def recent_back(tl, today, days=RECENT_DAYS):
    """最近 days 天内重新出现、现在还有报价的条码 → 那天的日期"""
    from datetime import date, timedelta
    lim = (date.fromisoformat(today) - timedelta(days=days)).isoformat()
    out = {}
    for e, rec in (tl.get("items") or {}).items():
        if state(rec) != BACK:
            continue
        x = last_of(rec, BACK)
        if x and x[0] >= lim:
            out[e] = x[0]
    return out


def events(tl, names=None):
    """
    时间线的每一行（新的在前）：[{"date", "kind", "flag", "ean", "name", "sup", "gone_since"（重新出现的：哪天停售的）}]
    names = {条码: 名称}（这次统计里的名称，优先用）
    """
    names = names or {}
    out = []
    for e, rec in (tl.get("items") or {}).items():
        prev_gone = None
        for d, k, flag in rec.get("ev") or []:
            row = {"date": d, "kind": k, "flag": flag, "ean": e, "name": names.get(e) or rec.get("name") or "",
                   "sup": rec.get("sup") or ""}
            if k == GONE:
                prev_gone = (d, flag)
            elif k == BACK and prev_gone:
                row["gone_since"] = prev_gone
            out.append(row)
    out.sort(key=lambda r: (r["date"], r["kind"] == BACK), reverse=True)
    return out


# ---------- 停售 / 新品表按日期分组（2026-11-29 用户：不要单独一页，在停售 / 新品里按时间分类） ----------
def date_key(ev):
    """一行的日期分组键：[日期, 种类, 记号] → 「2026-11-27」/「2026-10-28|before」；没有记录 → 「」"""
    if not ev or not ev[0]:
        return ""
    return ev[0] + ("|before" if (ev[2] if len(ev) > 2 else "") == "before" else "")


def groups(evs):
    """
    每行的 [日期, 种类, 记号]（或 None）→ 日期列表 [(键, 日期, 记号, 个数)]，新的在前、「以前」在最后、没记录的最后。
    同一天有推算的也有当天记的：记号用当天记的（""）
    """
    cnt, flag = {}, {}
    for ev in evs:
        k = date_key(ev)
        cnt[k] = cnt.get(k, 0) + 1
        if k:
            f = "before" if k.endswith("|before") else (ev[2] if len(ev) > 2 else "")
            flag[k] = "" if (flag.get(k, f) == "" or f == "") else f
    keys = sorted((k for k in cnt if k), key=lambda k: (not k.endswith("|before"), k.split("|")[0]), reverse=True)
    out = [(k, k.split("|")[0], flag[k], cnt[k]) for k in keys]
    if "" in cnt:
        out.append(("", "", "", cnt[""]))
    return out
