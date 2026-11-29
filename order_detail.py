"""
DETERSIVO 门店订货明细（2026-11-28 B，用户：历史记录「打开这次结果」只能看到分给哪几家，
看不到门店清单里每个商品订了没有、订了多少箱、在哪家订的、哪些没订到）。

build(summary) 把一次比价的结果（结果页 / 历史记录里存的那一份）摊成一行一个商品：
  门店清单要几箱 → 分给哪家 → 这家订几箱 × 每箱几件 → 件价 / 金额；
  没订到的写清楚为什么（批发商都没有报价 / 只有方案排除的批发商有货 / 数量改成 0 / 门店间调货代替）；
  没用最低价的写清楚为什么换（凑起订量 / 方案排除 / 手动改的）和多花多少。
不依赖界面，界面在 order_detail_dialog.py。
"""
from i18n import tr

ORDERED, MISSING, SKIPPED = "ordered", "missing", "skipped"

# 要核对的行（用户 2026-11-28「总件数特别少，只订了一件两件这种，还有那种总金额特别大，我好判断是不是哪里出问题了」）：
#   订到的件数 ≤ FEW_PIECES（箱规 / 数量可能填错了）；单个商品金额 ≥ BIG_EUR（DETERSIVO 一般一行几十欧，
#   真实数据 4 次比价最大 €164）；≥ service.BIG_LINE_EUR（€1,000）是「金额异常」，红字。
FEW_PIECES = 2
BIG_EUR = 300


def line_flags(pieces, amount):
    """一行订货要不要核对：返回 [(种类, 说明)]，种类 few / big / huge"""
    out = []
    if pieces is not None and 0 < pieces <= FEW_PIECES:
        out.append(("few", tr("只订 {0:g} 件", pieces)))
    try:
        from service import BIG_LINE_EUR
    except Exception:
        BIG_LINE_EUR = 1000
    if amount is not None and amount >= BIG_LINE_EUR:
        out.append(("huge", tr("金额异常 €{0:,.0f}", amount)))
    elif amount is not None and amount >= BIG_EUR:
        out.append(("big", tr("金额大 €{0:,.0f}", amount)))
    return out


def _missing_text(raw):
    """比价时记下的「没订到」原因 → 业务说法（用户 2026-11-11：写清楚是什么状态、为什么）"""
    return {"没有任何报价": tr("批发商都没有报价"),
            "只有被排除的供应商有报价": tr("只有方案排除的批发商有货")}.get(raw, raw)


def _source_text(src):
    """没用最低价的原因（state["sources"] / changes[].source）→ 业务说法"""
    return {"自动凑单": tr("凑起订量"), "方案排除": tr("方案排除了最低价那家"),
            "手动": tr("手动改的")}.get(src, src)


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _get(d, row):
    """历史记录里的键可能是数字也可能是文字"""
    if not d:
        return None
    v = d.get(row)
    return v if v is not None else d.get(str(row))


def _store_name(sid):
    try:
        from reorder_service import STORES
        return STORES.get(sid) or STORES.get(int(sid)) or str(sid)
    except Exception:
        return str(sid)


def label_map(summary, settings=None):
    """{供应商文件名: 供应商名称}：先用这次比价记下的名称，没有再按设置猜（supplier_names.label_of）"""
    st = (summary or {}).get("state") or {}
    labels = dict((summary or {}).get("supplier_labels") or {})
    labels.update(st.get("labels") or {})
    files = set()
    for r in st.get("rows") or []:
        files.update(k for k in (r.get("prices") or {}) if k)
    import supplier_names as SN
    for f in files:
        if not labels.get(f):
            labels[f] = SN.label_of(f, settings)
    return labels


def build(summary, settings=None):
    """
    返回 {
      "pieces_mode": 主订单按件数（PEZZI）,
      "lines": [{row, ean, articolo, brand, want, want_unit（箱 / 件）, need（门店要几件，知道的话）, want_orig, status, status_text, reason,
                 supplier, file, boxes, pack, pieces, unit, amount, cheapest, cheapest_unit, extra,
                 note, flags（要核对：[(few / big / huge, 说明)]）, inv, daily, days_now, days_after}],
      "suppliers": [{name, file, items, boxes, amount}]（金额大的在前）,
      "counts": {total, ordered, missing, skipped, reasons: {原因: 个数}, check, few, big},
      "amount": 采购总额,
    }
    """
    s = summary or {}
    st = s.get("state") or {}
    rows = st.get("rows") or []
    assign = st.get("assignment") or {}
    base = st.get("baseline") or {}
    sources = st.get("sources") or {}
    labels = label_map(s, settings)
    # 整张主订单按件数（PEZZI）订货；只有个别行是件数（加商品凑单加的）时每行自己标单位
    pieces_mode = bool(rows) and all(r.get("pieces") is not None for r in rows)

    def name(f):
        return labels.get(f) or f or ""

    miss = {}
    for m in s.get("missing_items") or []:
        if m.get("row") is not None:
            miss[str(m["row"])] = m
    changes = {}
    for c in s.get("changes") or []:
        if c.get("row") is not None:
            changes[str(c["row"])] = c
    trans = {}
    for t in s.get("transfers") or []:
        if t.get("ean"):
            trans.setdefault(str(t["ean"]), []).append(t)

    lines, sups = [], {}
    for r in rows:
        row = r.get("row")
        key = str(row)
        f = _get(assign, row)
        b = _get(base, row)
        want = _num(r.get("qty"))
        unit_ = r.get("unit") or r.get("prices") or {}
        amt_ = r.get("amt") or r.get("prices") or {}
        packs = r.get("packs") or {}
        ln = {"row": row, "ean": str(r.get("ean") or ""), "articolo": r.get("articolo") or "",
              "brand": r.get("sup_name") or "", "want": want,
              "want_unit": tr("件") if r.get("pieces") is not None else tr("箱"),
              "need": _num(r.get("need")) if r.get("base_pack") else (want if r.get("pieces") is not None else None),
              "want_orig": _num(r["qty_orig"]) if "qty_orig" in r else None,
              "status": ORDERED, "status_text": tr("已订"), "reason": "",
              "supplier": "", "file": f or "", "boxes": None, "pack": None, "pieces": None,
              "unit": None, "amount": 0.0, "cheapest": name(b) if b else "",
              "cheapest_unit": unit_.get(b) if b else None, "extra": None, "note": "",
              "inv": r.get("inv"), "daily": r.get("daily"), "days_now": None, "days_after": None}
        notes = []
        for t in trans.get(ln["ean"], []):
            notes.append(tr("从 {0} 调货 {1:g} 件", _store_name(t.get("from")), _num(t.get("pieces"))))
        if f:
            pk = _num(packs.get(f), 1.0) or 1.0
            c = (r.get("colli") or {}).get(f)
            boxes = _num(c) if c is not None else want
            ln.update(supplier=name(f), boxes=boxes, pack=pk, pieces=boxes * pk,
                      unit=unit_.get(f), amount=want * _num(amt_.get(f)))
            if ln["need"] is None and c is None:           # 普通主订单：门店要的就是这几箱 × 这家每箱件数
                ln["need"] = want * pk
            if b and b != f:
                pb, pc = amt_.get(b), amt_.get(f)
                if pb is not None and pc is not None:
                    ln["extra"] = (_num(pc) - _num(pb)) * want
                src = _get(sources, row) or (changes.get(key) or {}).get("source") or ""
                ln["reason"] = _source_text(src) if src else tr("没用最低价")
            if r.get("base_pack") and c is not None and abs(boxes * pk - _num(r.get("need"))) > 1e-9:
                notes.append(tr("门店要 {0:g} 件，按这家箱规订到 {1:g} 件", _num(r.get("need")), boxes * pk))
            sp = sups.setdefault(f, {"name": name(f), "file": f, "items": 0, "boxes": 0.0, "amount": 0.0})
            sp["items"] += 1
            sp["boxes"] += boxes
            sp["amount"] += ln["amount"]
            if r.get("pieces") is not None and not pieces_mode:
                # 加商品凑单加的（按件数订）：「门店清单」一样写箱数（以前写「8 件」，和别的行单位不一样，2026-11-29）
                notes.insert(0, tr("加商品凑单加的：{0:g} 件", want))
                ln["want"], ln["want_unit"] = boxes, tr("箱")
                if ln["want_orig"] is not None:
                    ln["want_orig"] = ln["want_orig"] / pk
        else:
            m = miss.get(key)
            if m:
                raw = m.get("reason") or ""
                ln.update(status=MISSING, status_text=tr("没订到"), reason=_missing_text(raw))
                offers = [name(x) for x in (m.get("offers") or []) if x]
                if offers:
                    notes.append(tr("有货的：{0}", "、".join(offers)))
            elif want <= 0:
                ln.update(status=SKIPPED, status_text=tr("不订"),
                          reason=tr("门店间调货代替") if trans.get(ln["ean"]) else tr("数量为 0"))
            elif trans.get(ln["ean"]):
                ln.update(status=SKIPPED, status_text=tr("不订"), reason=tr("门店间调货代替"))
            else:
                ok = [x for x, p in (r.get("prices") or {}).items() if p is not None]
                ln.update(status=MISSING, status_text=tr("没订到"),
                          reason=tr("批发商都没有报价") if not ok else tr("没分给任何一家"))
        if ln["want_orig"] is not None:
            notes.append(tr("数量改过：原来 {0:g} {1}", ln["want_orig"], ln["want_unit"]))
        ln["note"] = "；".join(notes)
        ln["flags"] = line_flags(ln["pieces"], ln["amount"]) if f else []
        if r.get("daily") is not None:
            try:
                import store_orders as SO
                d = {"inv": r.get("inv") or 0, "daily": r.get("daily") or 0}
                ln["days_now"] = SO.cover_days(d)
                ln["days_after"] = SO.cover_days(d, ln["pieces"] or 0)
            except Exception:
                pass
        lines.append(ln)

    counts = {"total": len(lines), "ordered": 0, "missing": 0, "skipped": 0, "reasons": {},
              "check": sum(1 for ln in lines if ln["flags"]),
              "few": sum(1 for ln in lines if any(k == "few" for k, _t in ln["flags"])),
              "big": sum(1 for ln in lines if any(k in ("big", "huge") for k, _t in ln["flags"]))}
    for ln in lines:
        counts[ln["status"]] += 1
        if ln["status"] != ORDERED:
            counts["reasons"][ln["reason"]] = counts["reasons"].get(ln["reason"], 0) + 1
    return {"pieces_mode": pieces_mode, "lines": lines,
            "suppliers": sorted(sups.values(), key=lambda x: -x["amount"]),
            "counts": counts, "amount": sum(x["amount"] for x in sups.values())}
