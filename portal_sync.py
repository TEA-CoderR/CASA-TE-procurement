# -*- coding: utf-8 -*-
"""
门店端「Arrivi」和订单跟踪对接（2026-12-02 门店端第 1 阶段：到货收货）。不依赖界面。

谁管什么：
  · 订单归程序管：订单跟踪里还没到货的门店单（每家店自己的单，不含 BMS 凑单那一份），连同订单文件里的明细
    （条码、编号、品名、箱数、箱规）和金额，整份发到预约平台（PUT /api/erp/store-orders）。平台上不在这一份里的
    单 = 已经到了 / 取消了 / 超过 60 天，平台自动关掉。
  · 收货归门店管：门店在 /negozio/arrivi 登记「全部收到 / 缺货（逐个商品数）/ 拒收（原因）」，程序按顺序取回
    （GET /api/erp/store-receipts?after=上次取到的号），照收货登记的格式（receipt.py）写进订单跟踪：
    全部收到 → 到货；缺货 → 部分到货 + 备注；拒收 → 卡住了 + 备注「拒收 · 原因」。
  · 每条收货在订单上记 portal_id（平台上的号）：同一条不会写两次（几台电脑都开着也一样）。
  · 发上去的单带 seen = 程序已经写进订单跟踪的最后一条收货：门店刚登记、程序还没取回的单，平台不会被旧状态盖掉。

合理性检查（项目准则「数量 / 金额一定要有合理性检查」）：一行箱数 > MAX_LINE_BOXES、金额 > MAX_AMOUNT 的
不发（写进 skipped，日志里列出来），平台那边也会再挡一次。
"""
import order_record as REC

MAX_LINE_BOXES = 5000          # 和平台 src/lib/store/arrivals.ts 一样
MAX_AMOUNT = 1_000_000
EVERY_SECONDS = 300            # 订单跟踪页最多每 5 分钟同步一次

# 平台的拒收原因 → 程序里的（receipt.REFUSE_REASONS）
REASON_ZH = {"damaged": "包装破损", "wrong_goods": "货不对", "wrong_qty": "数量不对",
             "no_ddt": "没有送货单（DDT）", "other": "其他"}


def cfg(settings):
    return (settings or {}).setdefault("portal_sync", {})


def enabled(settings):
    """这台电脑开了「门店收货同步」（系统设置里每台电脑自己开，不随发布同步）"""
    import booking_api as BA
    return bool(cfg(settings).get("on")) and BA.ready(settings)


# ===================================================================== 程序 → 平台
def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _iso(d):
    return d.isoformat() if hasattr(d, "isoformat") else (str(d)[:10] if d else None)


def order_lines(r, info, index_data):
    """这张单在订单文件里这家店的行（用订单明细缓存，不再打开 Excel）→ [{ean, code, name, boxes, pack}], [跳过的说明]"""
    if not info or not info.get("file"):
        return [], []
    ent = (index_data or {}).get(info["file"]) or {}
    lines = ent.get("lines") or {}
    out, bad = [], []
    for sid, x in REC.order_lines(r, {"store": REC.folder_store(info["file"])}, lines):
        if sid != r["store"]:
            continue
        n = _num(x.get("colli"))
        if n <= 0:
            continue
        name = str(x.get("desc") or "")[:200]
        if n > MAX_LINE_BOXES:
            bad.append(f"{r['supplier']} · {name or x.get('ean')}：{n:g} 箱（太多，没发给门店）")
            continue
        ean, code = str(x.get("ean") or "")[:20], str(x.get("code") or "")[:40]
        if not ean and not code:
            continue
        pack = _num(x.get("pack")) or None
        out.append({"ean": ean, "code": code, "name": name, "boxes": round(n, 2),
                    "pack": pack if pack and pack <= 10_000 else None})
    return out, bad


def build_snapshot(rows, transit, index_data, today=None):
    """
    订单跟踪的行 + 在途结果（order_record.compute）+ 订单明细缓存 → (要发的单, 跳过的说明)。
    只发门店自己的单（门店号 1–5、没到货、没取消、不超过 60 天）；BMS 凑单那一份不单独发
    """
    orders, skipped = [], []
    tr_orders = (transit or {}).get("orders") or {}
    import mail_send as MS
    for r in REC.open_orders(rows or [], today):
        if r.get("store") not in REC.STORE_NAMES or r.get("share") or r.get("group") or r.get("virtual"):
            continue
        if r.get("portal_ext"):                   # 门店自己在门店端加的单：平台上本来就有，不再发一份
            continue
        if not str(r.get("supplier") or "").strip():
            continue
        lines, bad = order_lines(r, tr_orders.get(r["id"]), index_data)
        skipped += bad
        amount = r.get("amount")
        amount = round(_num(amount), 2) if amount not in (None, "") else None
        if amount is not None and not (0 <= amount <= MAX_AMOUNT):
            skipped.append(f"{r['supplier']} · {REC.STORE_NAMES[r['store']]}：金额 €{amount:,.2f} 不合理，没写金额")
            amount = None
        orders.append({"extId": str(r["id"])[:80], "entityCode": int(r["store"]),
                       "supplier": str(r["supplier"]).strip()[:120], "orderedOn": _iso(r["date"]),
                       "expected": _iso(r.get("expected")), "status": r["status"], "amount": amount,
                       "note": None, "lines": lines,
                       # 发给供应商的订单号：门店在门店端约卸货时带上，预约平台按它对回这张单
                       "orderNo": (r.get("no") or MS.order_no(r["id"], {"date": r["date"], "store": r["store"]}))[:60]})
    return orders, skipped


def push(settings, orders, seen, session=None):
    import booking_api as BA
    return BA._call(settings, "PUT", "/api/erp/store-orders",
                    body={"seen": int(seen or 0), "orders": orders, "allowEmpty": not orders}, session=session)


# ===================================================================== 平台 → 程序
def photo(settings, receipt_id, session=None):
    """门店收货拍的 bolla 照片（JPEG 字节）；没有 → None"""
    import booking_api as BA
    import requests
    s = session or requests
    url = BA.base_url(settings) + f"/api/erp/store-receipts/{int(receipt_id)}/photo"
    r = s.request("GET", url, headers={"Authorization": f"Bearer {BA.token()}"}, timeout=30)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.content


def pull(settings, after, session=None):
    """门店登记的收货（after 以后的，按顺序）→ (收货列表, 下一次从哪个号开始)"""
    import booking_api as BA
    data = BA._call(settings, "GET", "/api/erp/store-receipts", params={"after": int(after or 0)}, session=session)
    return data.get("receipts") or [], int(data.get("next") or after or 0)


def _local_at(iso):
    """平台的时间（UTC）→ 本机时间 'YYYY-MM-DD HH:MM'"""
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return datetime.now().strftime("%Y-%m-%d %H:%M")


def manual_order(rc):
    """门店在门店端手动加的单（程序里没有）第一次收货 → 订单跟踪新建这张单的字段"""
    from datetime import date
    day = str(rc.get("orderedOn") or "")[:10] or date.today().isoformat()
    no = str(rc.get("orderNo") or "").strip()
    return {"date": day, "store": str(rc.get("entityCode") or ""), "supplier": str(rc.get("supplier") or "").strip(),
            "origin": "negozio", "portal_ext": rc.get("extId"), "ref": no,
            "note": "门店手动加的单" + (f"（订单号 {no}）" if no else "")}


def extra_of(rc):
    """门店端收货多记的：bolla 照片（平台上，portal_id 取）、几个板 / 几箱、单据金额、DDT / 发票"""
    out = {}
    for k_src, k in (("pallets", "pallets"), ("colli", "colli"), ("amount", "doc_amount"), ("docType", "doc_type")):
        if rc.get(k_src) not in (None, ""):
            out[k] = rc.get(k_src)
    if rc.get("hasPhoto"):
        out["photo"] = True
    return out


def record_of(rc):
    """平台的一条收货 → receipt.changes 要的登记内容"""
    reason = REASON_ZH.get(rc.get("reason") or "", rc.get("reason") or "") if rc.get("result") == "refused" else ""
    return {"at": _local_at(rc.get("at")), "by": f"{rc.get('byName') or '?'}（门店）", "result": rc.get("result"),
            "ddt": rc.get("ddt") or "", "reason": reason, "note": rc.get("note") or "",
            "lines": [{"ean": x.get("ean"), "code": x.get("code"), "desc": x.get("name"),
                       "ordered": x.get("ordered"), "got": x.get("got")} for x in rc.get("lines") or []]}


def has_receipt(order, portal_id):
    return any(isinstance(e, dict) and e.get("portal_id") == portal_id for e in order.get("receipts") or [])


def changes_for(st, receipts):
    """
    要写进订单跟踪的改动：[(单号, 字段, [平台收货…])]，和没写的 [(平台收货, 原因)]。
    同一张单一次来了几条：一条接一条叠上去（后登记的决定状态），合成一次改动
    """
    import receipt as RC
    out, skipped, pending = [], [], {}
    for rc in receipts or []:
        oid = rc.get("extId")
        base = pending.get(oid) or st.orders.get(oid)
        if base is None:
            skipped.append((rc, "订单跟踪里没有这张单（可能被删了）"))
            continue
        if has_receipt(base, rc.get("id")):
            continue
        if rc.get("result") not in RC.RESULTS:
            skipped.append((rc, "收货结果看不懂"))
            continue
        f = RC.changes(base, record_of(rc), pc="negozio")
        f["receipts"][-1]["portal_id"] = rc.get("id")
        f["receipts"][-1]["store"] = rc.get("entityCode")
        f["receipts"][-1].update(extra_of(rc))
        pending[oid] = dict(base, **f)
        prev = next((x for x in out if x[0] == oid), None)
        out = [x for x in out if x[0] != oid] + [(oid, f, (prev[2] if prev else []) + [rc])]
    return out, skipped
