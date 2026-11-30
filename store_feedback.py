"""
门店扫码枪「Ordini passati」（往期订货反馈，2026-11-29 B，用户：「APP 端看不到往期的订货明细，不知道我们给他们订了
哪些货，哪些订了替代货，哪些因为什么原因没订成」）。

确认开始比价时已经把「最后定了几箱」写回平台（scanner_catalog.send_check_feedback）。比价做完（或修改分配 / 换方案以后）
再写一次：每个商品真正在哪家批发商订的、订了几件，没订到的写清楚为什么（意大利文，门店看得懂），换成替代商品的写换成了哪个。
平台把两次的合在一起（同一张清单的 feedback），扫码枪往期页面就能一行一行看到。

只在这家店这周的扫码枪清单确实用在了这次检查里（平台上已经有检查时写回的结果、而且比价在那之后）才写，
打开旧的历史记录改分配不会写到别的星期的清单上。

没用扫码枪清单的门店（还在发旧的 Excel 清单，2026-11-30 用户：「慢慢让他们全部过渡到用扫码枪订货」）：照实际主订单
写一份（office_lines → 平台 /store-lists/office，按比价时间归到最近的截止日那一周）。扫码枪往期页面只显示实际订单，
扫码枪里存着、没用上的那些扫描不拿来对比（不会显示成「没订成」）。平台那周已经有扫码枪清单的结果就不写。
不依赖界面，测试在 test_store_feedback.py。
"""
from datetime import datetime, timezone

ORDERED, MISSING, TRANSFER, SKIPPED = "ordered", "missing", "transfer", "skipped"

# 比价时记下的「没订到」原因（scenarios.missing_items 的 reason）→ 门店看的意大利文
WHY = {
    "没有任何报价": "Nessun grossista lo aveva questa settimana",
    "只有被排除的供应商有报价": "Lo aveva solo un grossista che questa settimana non usiamo",
}
WHY_NONE = "Nessun grossista lo aveva questa settimana"
WHY_UNASSIGNED = "Non ordinato dall'ufficio acquisti"


def _e(v):
    s = str(v or "").strip()
    if s.endswith(".0"):
        s = s[:-2]
    s = s.lstrip("0") or s
    return s if s.isdigit() else ""


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _get(d, k):
    if not d:
        return None
    v = d.get(k)
    return v if v is not None else d.get(str(k))


def _store_name(sid):
    try:
        from reorder_service import STORES
        return STORES.get(sid) or STORES.get(int(sid)) or str(sid)
    except Exception:
        return str(sid)


def results_by_ean(summary, labels=None):
    """
    一次比价（主订单每行）→ {条码去前导 0: {"status", "supplier", "pieces", "why"}}。
    同一个条码几行（加商品凑单加的）合在一起：有一行订到就算订到，件数加起来。
    """
    s = summary or {}
    st = s.get("state") or {}
    assign = st.get("assignment") or {}
    labels = labels if labels is not None else (st.get("labels") or s.get("supplier_labels") or {})
    miss = {str(m["row"]): m for m in s.get("missing_items") or [] if m.get("row") is not None}
    trans = {}
    for t in s.get("transfers") or []:
        if t.get("ean"):
            trans.setdefault(_e(t["ean"]), []).append(t)
    out = {}
    for r in st.get("rows") or []:
        e = _e(r.get("ean"))
        if not e:
            continue
        row = r.get("row")
        f = _get(assign, row)
        want = _num(r.get("qty"))
        cur = out.get(e)
        if f:
            pk = _num((r.get("packs") or {}).get(f), 1.0) or 1.0
            c = (r.get("colli") or {}).get(f)
            boxes = _num(c) if c is not None else want
            pieces = boxes * pk if r.get("pieces") is None else want
            name = labels.get(f) or f
            if cur and cur["status"] == ORDERED:
                cur["pieces"] += pieces
                if name not in cur["supplier"].split(" · "):
                    cur["supplier"] = (cur["supplier"] + " · " + name)[:80]
            else:
                out[e] = {"status": ORDERED, "supplier": str(name)[:80], "pieces": pieces, "why": ""}
            continue
        if cur and cur["status"] == ORDERED:
            continue
        tr_ = trans.get(e)
        if tr_:
            src = ", ".join(sorted({_store_name(t.get("from")) for t in tr_ if t.get("from") is not None}))
            out[e] = {"status": TRANSFER, "supplier": "", "pieces": sum(_num(t.get("pieces")) for t in tr_),
                      "why": ("Arriva da " + src + " (trasferimento tra negozi)") if src else "Trasferimento tra negozi"}
            continue
        if want <= 0:
            out[e] = {"status": SKIPPED, "supplier": "", "pieces": 0, "why": ""}
            continue
        m = miss.get(str(row))
        if m:
            why = WHY.get(m.get("reason") or "", WHY_NONE)
        else:
            ok = [x for x, p in (r.get("prices") or {}).items() if p is not None]
            why = WHY_NONE if not ok else WHY_UNASSIGNED
        out[e] = {"status": MISSING, "supplier": "", "pieces": 0, "why": why}
    return out


def merge(feedback, asked, results, ordered_at, run_id=""):
    """
    检查时写回的 feedback（{"lines": {条码: {boxes, note, subEan?, subName?}}}）+ 门店清单（{条码: 箱数}）+ 比价结果
    → 新的 feedback（照样是那个格式，多 status / supplier / pieces / why，最上面 orderedAt）。
    门店清单里的条码：换成替代商品的按替代商品找比价结果，同一个商品的另一个条码按订单上的条码（orderEan）找；
    检查时就定了 0 箱的写 skipped（原因照用检查时的 note）。
    """
    fb = dict(feedback or {})
    old = dict(fb.get("lines") or {})
    lines = {}
    for ean, want in (asked or {}).items():
        if int(want or 0) <= 0:
            continue
        ln = {k: v for k, v in dict(old.get(ean) or {"boxes": int(want)}).items()
              if k not in ("status", "supplier", "pieces", "why")}
        target = _e(ln.get("subEan")) or _e(ln.get("orderEan")) or _e(ean)
        res = results.get(target)
        if int(ln.get("boxes") or 0) <= 0:
            ln["status"] = SKIPPED
        elif res:
            ln["status"] = res["status"]
            if res["supplier"]:
                ln["supplier"] = res["supplier"]
            if res["pieces"]:
                ln["pieces"] = round(float(res["pieces"]), 2)
            if res["why"]:
                ln["why"] = res["why"][:160]
        lines[ean] = ln
    fb["lines"] = lines
    fb["orderedAt"] = ordered_at
    if run_id:
        fb["run"] = run_id
    return fb


def office_lines(summary, labels=None):
    """
    没用扫码枪清单的门店：这次比价的主订单每个商品 → {条码: {name, boxes, status, supplier?, pieces?, why?}}。
    boxes = 门店要的箱数（按件数订的行 = 订的箱数）；不订的（0 箱）不写。
    """
    res = results_by_ean(summary, labels)
    st = (summary or {}).get("state") or {}
    assign = st.get("assignment") or {}
    lines = {}
    for r in st.get("rows") or []:
        e = _e(r.get("ean"))
        x = res.get(e)
        if not e or not x or x["status"] == SKIPPED:
            continue
        want = _num(r.get("qty"))
        if r.get("pieces") is None:
            boxes = want
        else:
            f = _get(assign, r.get("row"))
            c = (r.get("colli") or {}).get(f) if f else None
            pk = _num((r.get("packs") or {}).get(f), 0) if f else 0
            boxes = _num(c) if c is not None else (want / pk if pk > 0 else 1)
        boxes = max(1, int(round(boxes))) if want > 0 else 0
        if boxes <= 0:
            continue
        ln = lines.get(e)
        if ln:
            ln["boxes"] += boxes
            continue
        ln = {"name": str(r.get("articolo") or r.get("name") or "")[:120], "boxes": boxes, "status": x["status"]}
        if x["supplier"]:
            ln["supplier"] = x["supplier"]
        if x["pieces"]:
            ln["pieces"] = round(float(x["pieces"]), 2)
        if x["why"]:
            ln["why"] = x["why"][:160]
        lines[e] = ln
    return lines


def _run_time(summary):
    """历史记录编号 20261123_101500 → 那次比价的时间（本地）"""
    hid = str((summary or {}).get("history_id") or "")[:15]
    try:
        return datetime.strptime(hid, "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def _local(iso):
    try:
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        return t
    return t.astimezone().replace(tzinfo=None)


def pick_list(lists, store, run_at, run_id=""):
    """
    平台上这家店的清单里，这次比价用的那张（最近的一张）：
      已经有比价结果的（feedback.run = 哪次比价）：同一次（修改分配 / 换方案）或更新的一次比价才写；
      还只有检查结果的：检查写回在这次比价之前才写（打开以前的历史记录改分配，不会写到这周的清单上）。
    """
    best = None
    for lst in lists or []:
        if str(lst.get("entityCode")) != str(store) or not lst.get("feedback"):
            continue
        fb = lst.get("feedback") or {}
        at = _local(lst.get("feedbackAt"))
        done = str(fb.get("run") or "")
        if done:
            if not run_id or run_id < done:
                continue
        elif at is None or (run_at is not None and at > run_at):
            continue
        key = str(lst.get("week") or "")
        if best is None or key > best[0]:
            best = (key, lst)
    return best[1] if best else None


def publish(settings, summary, log=print, session=None, now=None):
    """比价 / 修改分配存好以后：把结果写回这家店的扫码枪清单。返回写了几个商品（0 = 没写 / 不用写）"""
    import booking_api as BA
    import scanner_catalog as SC
    from reorder_service import guess_store
    if not BA.ready(settings) or not (summary or {}).get("ok"):
        return 0
    store = guess_store((summary or {}).get("main_file") or "")
    if store is None:
        return 0
    run_at = _run_time(summary) or (now or datetime.now())
    run_id = str(summary.get("history_id") or "")
    data = SC.store_lists(settings, session=session)
    lst = pick_list((data or {}).get("lists"), store, run_at, run_id)
    try:
        import order_detail as OD
        labels = OD.label_map(summary, settings)
    except Exception:
        labels = None
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    if not lst:
        return _publish_office(settings, summary, store, run_at, run_id, labels, stamp, log, session)
    asked = {str(l.get("ean")): int(l.get("boxes") or 0) for l in lst.get("lines") or []}
    fb = merge(lst.get("feedback"), asked, results_by_ean(summary, labels), stamp, run_id)
    SC.send_feedback(settings, lst["id"], fb, session=session)
    n = len(fb["lines"])
    miss = sum(1 for v in fb["lines"].values() if v.get("status") == MISSING)
    log(f"扫码枪：{_store_name(store)} 的清单结果已写回（{n} 个商品，没订到 {miss} 个）")
    return n


def _publish_office(settings, summary, store, run_at, run_id, labels, stamp, log, session):
    """这家店这周没用扫码枪清单：把实际订单写到扫码枪往期页面（平台按比价时间放进那一周）"""
    import scanner_catalog as SC
    lines = office_lines(summary, labels)
    if not lines:
        return 0
    fb = {"lines": lines, "orderedAt": stamp, "source": "office"}
    if run_id:
        fb["run"] = run_id
    at = run_at.astimezone(timezone.utc).isoformat(timespec="seconds")
    r = SC.send_office_order(settings, store, at, fb, session=session) or {}
    if r.get("skipped"):
        return 0
    miss = sum(1 for v in lines.values() if v.get("status") == MISSING)
    log(f"扫码枪：{_store_name(store)} 这次没用扫码枪清单，实际订单已推到门店扫码枪（{len(lines)} 个商品，没订到 {miss} 个）")
    return len(lines)
