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
    同一个条码几行（比价里「加商品」加的）合在一起：有一行订到就算订到，件数加起来。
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
                cur["added"] = cur["added"] and bool(r.get("added"))
            else:
                out[e] = {"status": ORDERED, "supplier": str(name)[:80], "pieces": pieces, "why": "",
                          "name": _name(r), "added": bool(r.get("added"))}
            continue
        if cur and cur["status"] == ORDERED:
            continue
        tr_ = trans.get(e)
        if tr_:
            src = ", ".join(sorted({_store_name(t.get("from")) for t in tr_ if t.get("from") is not None}))
            out[e] = {"status": TRANSFER, "supplier": "", "pieces": sum(_num(t.get("pieces")) for t in tr_),
                      "why": ("Arriva da " + src + " (trasferimento tra negozi)") if src else "Trasferimento tra negozi",
                      "name": _name(r), "added": bool(r.get("added"))}
            continue
        if want <= 0:
            out[e] = {"status": SKIPPED, "supplier": "", "pieces": 0, "why": "", "name": _name(r), "added": False}
            continue
        m = miss.get(str(row))
        if m:
            why = WHY.get(m.get("reason") or "", WHY_NONE)
        else:
            ok = [x for x, p in (r.get("prices") or {}).items() if p is not None]
            why = WHY_NONE if not ok else WHY_UNASSIGNED
        out[e] = {"status": MISSING, "supplier": "", "pieces": 0, "why": why, "name": _name(r),
                  "added": bool(r.get("added"))}
    return out


def _name(r):
    return str((r or {}).get("articolo") or (r or {}).get("name") or "").strip()[:120]


def order_boxes(summary):
    """主订单每个条码订了几箱（门店扫码枪上看的箱数；按件数订的行 = 订的箱数）→ {条码去前导 0: 箱数}"""
    st = (summary or {}).get("state") or {}
    assign = st.get("assignment") or {}
    out = {}
    for r in st.get("rows") or []:
        e = _e(r.get("ean"))
        want = _num(r.get("qty"))
        if not e or want <= 0:
            continue
        if r.get("pieces") is None:
            boxes = want
        else:
            f = _get(assign, r.get("row"))
            c = (r.get("colli") or {}).get(f) if f else None
            pk = _num((r.get("packs") or {}).get(f), 0) if f else 0
            boxes = _num(c) if c is not None else (want / pk if pk > 0 else 1)
        out[e] = out.get(e, 0) + max(1, int(round(boxes)))
    return out


def unmatched(asked, feedback, results):
    """
    门店清单上找不到比价结果的条码（没换替代商品、也没记订单上的条码）+ 订单上没有对应清单行的条码（不是比价里「加商品」加的）。
    这两边多半是同一个商品的不同条码（数据库一个商品几个条码，订单用主条码）：publish 用数据库对上。
    """
    old = (feedback or {}).get("lines") or {}
    claimed, lost = set(), []
    for ean, want in (asked or {}).items():
        if int(want or 0) <= 0:
            continue
        ln = old.get(ean) or {}
        t = _e(ln.get("subEan")) or _e(ln.get("orderEan")) or _e(ean)
        if t in results:
            claimed.add(t)
        elif not ln.get("subEan"):
            lost.append(_e(ean))
    spare = [e for e, x in results.items() if e not in claimed and not x.get("added") and x["status"] != SKIPPED]
    return [e for e in lost if e], spare


def match_aliases(settings, lost, spare, log=print):
    """清单条码 → 订单条码：两边在数据库里是同一个商品编号（prodotti / codbarre）。查不了数据库就不对（只记日志）"""
    if not lost or not spare:
        return {}
    try:
        import reorder_service as R
        db = R.make_db((settings or {}).get("db") or None)
        want = sorted(set(lost) | set(spare))
        codes = R.codes_from_eans(db, want + ["0" + e for e in want if len(e) < 13])
    except Exception as e:
        log(f"⚠ 扫码枪：清单上 {len(lost)} 个条码和订单上的对不上，数据库没查成（{e}），往期页面上这几个不写结果")
        return {}
    code = {_e(k): v for k, v in codes.items()}
    by_code = {}
    for e in spare:
        if code.get(e):
            by_code.setdefault(code[e], e)
    return {e: by_code[code[e]] for e in lost if code.get(e) in by_code}


def merge(feedback, asked, results, ordered_at, run_id="", aliases=None, order=None):
    """
    检查时写回的 feedback（{"lines": {条码: {boxes, note, subEan?, subName?}}}）+ 门店清单（{条码: 箱数}）+ 比价结果
    → 新的 feedback（照样是那个格式，多 status / supplier / pieces / why / name，最上面 orderedAt）。
    门店清单里的条码：换成替代商品的按替代商品找比价结果，同一个商品的另一个条码按订单上的条码（orderEan，
    或 aliases = 数据库对出来的）找；检查时就定了 0 箱的写 skipped（原因照用检查时的 note）。
    name = 订单上的商品名（和电脑上「门店订货明细」一样；门店扫码枪上扫的名字可能是空的 / 别的条码的叫法），
    换成替代商品的不写（扫码枪照样显示门店要的那个 +「Al suo posto: …」）。
    订单上有、门店清单里没有的（采购部在比价里「加商品」给门店加的，2026-12-01 用户：是办公室给门店加的商品，不是为了凑起订量）也写进去，记 added（2026-12-01 S.MARCO：
    扫码枪 144 个、电脑 147 个，两个商品名字对不上，一个只有条码）。
    order = order_boxes(比价)：采购部加的商品订了几箱。
    """
    aliases = aliases or {}
    fb = dict(feedback or {})
    old = dict(fb.get("lines") or {})
    lines = {}
    claimed = set()
    for ean, want in (asked or {}).items():
        if int(want or 0) <= 0:
            continue
        ln = {k: v for k, v in dict(old.get(ean) or {"boxes": int(want)}).items()
              if k not in ("status", "supplier", "pieces", "why", "name", "added")}
        if not ln.get("subEan") and not ln.get("orderEan") and aliases.get(_e(ean)):
            ln["orderEan"] = aliases[_e(ean)]
        target = _e(ln.get("subEan")) or _e(ln.get("orderEan")) or _e(ean)
        res = results.get(target)
        if res:
            claimed.add(target)
        if res and res["status"] != SKIPPED and int(ln.get("boxes") or 0) <= 0 and not ln.get("subEan"):
            # 检查时写回了 0 箱，订单上却有这个商品（以前按清单上的条码对不上订单的主条码，2026-11-29 S.MARCO）：按订单
            ln["boxes"] = int((order or {}).get(target) or want)
            if str(ln.get("note") or "").startswith("Non ordinato"):
                ln.pop("note", None)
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
        if res and res.get("name") and not ln.get("subEan"):
            ln["name"] = res["name"][:120]
        lines[ean] = ln
    for e, res in (results or {}).items():
        if e in claimed or res["status"] == SKIPPED or any(_e(k) == e for k in lines):
            continue
        boxes = int((order or {}).get(e) or 0)
        if boxes <= 0:
            continue
        ln = {"boxes": boxes, "status": res["status"], "added": True}
        for k, n in (("name", 120), ("supplier", 80), ("why", 160)):
            if res.get(k):
                ln[k] = str(res[k])[:n]
        if res["pieces"]:
            ln["pieces"] = round(float(res["pieces"]), 2)
        lines[e] = ln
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
    结果是按实际订单写的（source = office，这周没用扫码枪清单）不算：再推照样走实际订单那条路（_publish_office）。
    以前当成扫码枪清单来合，每个订单商品都标成「采购部加的」，扫了没订的零散商品多出没名字的行（2026-12-01 FOIANO / S.FILIPPO）。
    """
    best = None
    for lst in lists or []:
        if str(lst.get("entityCode")) != str(store) or not lst.get("feedback"):
            continue
        fb = lst.get("feedback") or {}
        if fb.get("source") == "office":
            continue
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
    results = results_by_ean(summary, labels)
    lost, spare = unmatched(asked, lst.get("feedback"), results)
    aliases = match_aliases(settings, lost, spare, log) if lost and spare else {}
    fb = merge(lst.get("feedback"), asked, results, stamp, run_id, aliases=aliases, order=order_boxes(summary))
    SC.send_feedback(settings, lst["id"], fb, session=session)
    n = len(fb["lines"])
    miss = sum(1 for v in fb["lines"].values() if v.get("status") == MISSING)
    extra = sum(1 for v in fb["lines"].values() if v.get("added"))
    log(f"扫码枪：{_store_name(store)} 的清单结果已写回（{n} 个商品，没订到 {miss} 个"
        + (f"，采购部加的 {extra} 个" if extra else "") + "）")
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
