"""
修改订单（2026-12-12 用户：「生成订单之后，这个页面能不能给我加一个修改订单的接口？不然我每次都得回到前一步去做……
像 DETERSIVO 里面最后的修改分配那样的接口。包括在采购订单跟踪里面的待登记订单里面，点进去也要可以进入这个接口」）。

总仓采购生成的一家供应商（一次生成 = 一个 _programma\\供应商_日月.json）：在窗口里直接改每家店每个商品的箱数、
每家店的去向（直送 / BMS / 不订），确认后重新写订单文件、汇总文件（Riepilogo），订单跟踪的单跟着改，配货汇总表里这家的几行也改。

和「同步订单文件改动」（order_resync）用同一套写文件 / 改订单跟踪 / 备份 / 撤销（RS.apply / RS.undo），只是改动从窗口来：
  · 打开时先 RS.scan：同事在 Excel 里改过、还没同步的先带进来（不会被盖掉），对比的基准是程序上次写进去的（meta base）
  · 已经发给供应商的单（用户 12-12 选的「默认锁住，可以解锁改箱数」）：默认锁住；解锁后只能改箱数、不能改去向、
    不能改成 0 箱（要取消到订单跟踪取消）、别的店也不能并进来；写完订单跟踪那张单标 resend（改过 · 要重发），
    主按钮变「重新发送订单邮件」
  · 合理性检查（CLAUDE.md）：多了 10 倍、单个商品 ≥ €1,000、订后够卖太久（有销量数据时）、不够起订量 → 标出来要审核；
    小数箱数不对、文字 / 负数、已发出的单被改 → 挡住不写
不改配货规则（不调 plan_supplier），只按人改的写。不依赖界面，测试 test_order_edit.py。
"""
import os
import shutil
from datetime import datetime

import store_orders as S
import order_resync as RS

DIRECT, BMS_DEST = RS.DEST_DIRECT, RS.DEST_BMS
BIG_X = RS.BIG_X
BIG_LINE_EUR = RS.BIG_LINE_EUR
MUCH_DAYS = 365                  # 订后够卖超过这么多天 → 要审核（和 check_rules.MUCH_DAYS 同一个意思）
DEST_TEXT = {DIRECT: "直送", BMS_DEST: "BMS", None: "不订"}


def store_name(sid):
    return S.STORE_SHEETS.get(sid, str(sid))


def key_name(key):
    return "BMS" if key == S.BMS else store_name(key)


def key_of(sid, dest):
    """门店 + 去向 → 订单键（直送 = 门店号；BMS = "BMS"；不订 = None）"""
    return S.BMS if dest == BMS_DEST else sid if dest == DIRECT else None


# ===================================================================== 找到要改的那一次生成
def meta_for_order(o):
    """订单跟踪里的一张单（总仓采购生成的）→ 它那一次生成的 _programma 记录路径；找不到 None"""
    if not o:
        return None
    import sync_paths
    f = str(o.get("file") or "").strip()
    if not f:
        return None
    try:
        f = sync_paths.local_path(f)
    except Exception:
        pass
    hits = RS.metas_for([f])
    return hits[0] if hits else None


def editable_order(o):
    """这张单能不能用「修改订单」（总仓采购生成、有记录的）"""
    return bool(o) and (o.get("origin") or "") == RS.SOURCE and bool(str(o.get("file") or "").strip())


# ===================================================================== 读
def load(meta_path, st=None, demand=None):
    """
    读一家供应商这次生成的单 → state：
      meta, sc, items {行: 商品}, base（程序上次写进去的 {门店: {行: 箱}}）, dest0（上次写的去向）,
      lines / dest（打开窗口时的：已经带上同事在 Excel 里改的）, excel {cells, moves, bad, warns}（Excel 里改了什么）,
      orders {订单键: {"id", "sent", "draft", "colli", "amount", "state"}}, sent {订单键}（已经发出去的 → 默认锁住）,
      demand（可选，{门店号: {商品编号: 销量数据}}，有的话算订后够卖几天）
    """
    res = RS.scan(meta_path)
    m, sc = res["meta"], res["sc"]
    orders, sent = {}, set()
    if st is not None:
        for key, (oid, o, _store) in RS._orders(st, m).items():
            if o is None:
                continue
            is_sent = RS._sent(o)
            orders[key] = {"id": oid, "sent": is_sent, "draft": bool(o.get("draft")), "colli": o.get("colli"),
                           "amount": o.get("amount"), "state": o.get("state"), "resend": bool(o.get("resend"))}
            if is_sent:
                sent.add(key)
    return {"meta": m, "sc": sc, "items": {it["row"]: it for it in sc["items"]},
            "base": {sid: dict(v) for sid, v in res["base"].items()}, "dest0": dict(res["dest0"]),
            "lines": {sid: dict(v) for sid, v in res["lines"].items()}, "dest": dict(res["dest"]),
            "excel": {"cells": res["cells"], "moves": res["moves"], "bad": res["bad"], "warns": res["warns"]},
            "orders": orders, "sent": sent, "demand": demand}


def item_code(it):
    return it.get("db_code") or it.get("code")


def cover_after(state, sid, row, boxes):
    """这家店这个商品订 boxes 箱以后够卖几天（没有销量数据 → None）"""
    dem = (state.get("demand") or {}).get(sid) or {}
    it = state["items"].get(row) or {}
    x = dem.get(item_code(it))
    if not x:
        return None
    try:
        return S.cover_days(x, (boxes or 0) * (it.get("pack") or 1))
    except Exception:
        return None


def cell_flags(state, sid, row, old, new):
    """一格（门店 × 商品）改了以后要审核的：多了 10 倍、金额 ≥ €1,000、订后够卖超过 MUCH_DAYS 天 → [文字]"""
    it = state["items"].get(row) or {}
    out = []
    amt = (new or 0) * (it.get("pack") or 1) * (it.get("price") or 0)
    if new and old and new >= BIG_X * old:
        out.append(f"{old:g} → {new:g} 箱（多了 {new / old:.0f} 倍）")
    elif amt >= BIG_LINE_EUR and new > old:
        out.append(f"{new:g} 箱 · €{amt:,.2f}")
    if new and new > old:
        days = cover_after(state, sid, row, new)
        if days is not None and days > MUCH_DAYS and days != float("inf"):
            out.append(f"订后够卖 {days:.0f} 天")
    return out


def plan_from(res, old=None):
    """
    改好的 → 和 store_orders.plan_supplier 一样样子的方案（生成订单完成页按它重画表格、金额）。
    old：原来的方案（凑单加了 / 借货这些说明照留着能对上的）
    """
    items = {it["row"]: it for it in res["sc"]["items"]}
    stores = {}
    for sid in S.STORE_SHEETS:
        d = res["dest"].get(sid) if res["lines"].get(sid) else None
        ln = dict(res["lines"].get(sid) or {})
        c, a = S._totals({r: n for r, n in ln.items() if r in items}, items) if ln else (0, 0.0)
        prev = ((old or {}).get("stores") or {}).get(sid) or {}
        stores[sid] = {"status": "direct" if d == DIRECT else "bms" if d == BMS_DEST else "none",
                       "lines": ln if d == DIRECT else {}, "colli": c if d == DIRECT else 0,
                       "amount": round(a, 2) if d == DIRECT else 0.0,
                       "added": prev.get("added") or [] if d == DIRECT else [], "lent": [],
                       "base_lines": prev.get("base_lines"), "dem_rows": prev.get("dem_rows")}
    b = None
    t = res["totals"].get(S.BMS)
    if t:
        b = {"status": "direct" if t["ok"] else "forced", "colli": t["colli"], "amount": t["amount"],
             "per_store": {sid: dict(res["lines"][sid]) for sid in t["stores"]}, "stores": list(t["stores"]),
             "added": [], "how": ["manual"], "lenders": {}}
        for sid in t["stores"]:
            stores[sid]["colli"], stores[sid]["amount"] = 0, 0.0
    return {"stores": stores, "bms": b, "edited": True}


def totals(state, lines, dest):
    """{订单键: {"colli", "amount", "ok", "stores"}}（只算有箱数的）"""
    items = state["items"]
    sc = state["sc"]
    out = {}
    for key, sids in RS._groups(dest, lines).items():
        c = a = 0.0
        shares = {}
        for sid in sids:
            cc, aa = S._totals({r: n for r, n in lines[sid].items() if r in items}, items)
            c, a = c + cc, a + aa
            shares[sid] = round(aa, 2)
        out[key] = {"colli": c, "amount": round(a, 2), "ok": S._satisfied(c, a, sc.get("moq_colli"), sc.get("moq_amount")),
                    "stores": sids, "shares": shares}
    return out


def moq_gap(state, t):
    """不够起订量差多少：「差 2 箱、差 €45.00」；够了 ""（和总仓采购的写法一样）"""
    sc = state["sc"]
    parts = []
    if sc.get("moq_colli") and t["colli"] < sc["moq_colli"]:
        parts.append(f"差 {sc['moq_colli'] - t['colli']:g} 箱")
    if sc.get("moq_amount") and t["amount"] < sc["moq_amount"]:
        parts.append(f"差 €{sc['moq_amount'] - t['amount']:,.2f}")
    return "、".join(parts)


def touched_keys(dest0, dest, cells, moves):
    """这次真的改了的单（订单键）：有格子改了的门店、换了去向的门店，改前改后所在的单"""
    sids = {c["sid"] for c in cells} | {s for s, _a, _b in moves}
    out = set()
    for sid in sids:
        for d in ((dest0 or {}).get(sid), (dest or {}).get(sid)):
            if d:
                out.add(key_of(sid, d))
    return out


def order_after(state, res, key):
    """
    改完以后这张单在订单跟踪里的 (箱数, 金额)：原来的 + （改后算的 − 改前算的）。
    同事在 PIANO 手填的单金额和程序算的可能不一样（2026-12-12 CARTIERA MARLIA 登记 €1,794.27、程序算 €2,308.50），
    只加减改动的部分，不整个换成程序算的；没有原来的单 = 新建，就是程序算的
    """
    t = res["totals"].get(key)
    o = state["orders"].get(key)
    if t is None:
        return None
    if o is None:
        return t["colli"], t["amount"]
    t0 = totals(state, res["base"], res["dest0"]).get(key) or {"colli": 0.0, "amount": 0.0}
    try:
        return float(o.get("colli") or 0) + t["colli"] - t0["colli"], round(float(o.get("amount") or 0) + t["amount"] - t0["amount"], 2)
    except (TypeError, ValueError):
        return t["colli"], t["amount"]


# ===================================================================== 改好的 → 要写的
def build(state, lines, dest, unlocked=()):
    """
    窗口里改好的 lines {门店: {行: 箱}}、dest {门店: direct / bms}（没有 = 不订）→ 和 RS.scan 一样格式的结果
    （RS.apply 直接能用），再多：errors（挡住不写的）、resend（已发出、箱数改了 → 要重发的订单键）、ignored（不订的店填了的箱数）。
    unlocked：解锁了的已发出订单键
    """
    items = state["items"]
    base, dest0 = state["base"], state["dest0"]
    sent = set(state.get("sent") or ())
    unlocked = set(unlocked or ()) & sent
    errors, warns, flags = [], [], []
    clean, bad = {}, []
    ignored = {}
    for sid, ln in (lines or {}).items():
        for row, n in (ln or {}).items():
            if n in (None, ""):
                continue
            try:
                v = float(n)
            except (TypeError, ValueError):
                bad.append({"sid": sid, "row": row})
                continue
            if v < 0:
                bad.append({"sid": sid, "row": row})
                continue
            if not v:
                continue
            v = int(v) if float(v).is_integer() else v
            if row not in items:
                bad.append({"sid": sid, "row": row})
                continue
            if not (dest or {}).get(sid):
                ignored[sid] = ignored.get(sid, 0) + v
                continue
            clean.setdefault(sid, {})[row] = v
    dest = {sid: d for sid, d in (dest or {}).items() if d in (DIRECT, BMS_DEST)}
    for b in bad:
        it = items.get(b["row"]) or {}
        errors.append(f"{store_name(b['sid'])} · {it.get('desc') or b['row']}：箱数写的不对（要是 0 或正数）")
    for sid, n in ignored.items():
        warns.append(f"{store_name(sid)} 去向是「不订」，填的 {n:g} 箱不会写进订单（要订请选直送或 BMS）")
    # 箱数改了的格子（和程序上次写进去的比）
    cells = []
    for sid in sorted(set(base) | set(clean), key=str):
        b0, b1 = base.get(sid) or {}, clean.get(sid) or {}
        for row in sorted(set(b0) | set(b1)):
            old, new = b0.get(row, 0), b1.get(row, 0)
            if old != new:
                cells.append({"sid": sid, "row": row, "old": old, "new": new, "file": None})
    # 去向改了的
    moves = []
    for sid in sorted(set(dest0) | set(dest), key=str):
        a, b_ = dest0.get(sid), dest.get(sid)
        if a != b_ and (clean.get(sid) or a):
            moves.append((sid, a, b_))
    # 已经发出去的单：锁住 / 解锁只能改箱数
    k_old = {sid: key_of(sid, d) for sid, d in dest0.items()}
    k_new = {sid: key_of(sid, d) for sid, d in dest.items()}
    for key in sorted(sent, key=str):
        nm = key_name(key)
        sids0 = sorted(s for s, k in k_old.items() if k == key)
        sids1 = sorted(s for s, k in k_new.items() if k == key and clean.get(s))
        if set(sids0) != set(sids1):
            gone = [store_name(s) for s in sids0 if s not in sids1]
            came = [store_name(s) for s in sids1 if s not in sids0]
            if not sids1 and not any(dest.get(s) and clean.get(s) for s in sids0):
                errors.append(f"{nm} 那张单已经发给供应商了，不能改成不订 / 0 箱（要取消请到采购订单跟踪取消这张单）")
            else:
                errors.append(f"{nm} 那张单已经发给供应商了，不能改去向"
                              + (f"（{'、'.join(gone)} 移出）" if gone else "") + (f"（{'、'.join(came)} 并进来）" if came else ""))
            continue
        changed = any(c["sid"] in sids0 for c in cells)
        if changed and key not in unlocked:
            errors.append(f"{nm} 那张单已经发给供应商了（锁住），要改先点「解锁修改」")
    # 小数箱数（规则和配货一样）
    plan = {"stores": {sid: {"status": "direct", "lines": clean.get(sid) or {}} for sid, d in dest.items() if d == DIRECT},
            "bms": {"status": "direct", "per_store": {sid: clean.get(sid) or {} for sid, d in dest.items() if d == BMS_DEST}}}
    for p in S.fraction_problems(state["sc"], plan):
        it = items.get(p["row"]) or {}
        fmt, *args = S.fraction_text(p)
        try:
            why = fmt.format(*args)
        except Exception:
            why = fmt
        who = "、".join(f"{store_name(s)} {n:g}" for s, n in p["stores"].items())
        errors.append(f"{it.get('desc') or p['row']}（{who}）：{why}")
    # 要审核的（不挡，写之前再列一次）
    for c in cells:
        it = items.get(c["row"]) or {}
        what = f"{store_name(c['sid'])} · {it.get('desc') or it.get('ean') or c['row']}"
        flags += [f"{what}：{x}" for x in cell_flags(state, c["sid"], c["row"], c["old"], c["new"])]
    tot = totals(state, clean, dest)
    for key, t in tot.items():
        if not t["ok"]:
            flags.append(f"{key_name(key)} 不够起订量：{t['colli']:g} 箱 · €{t['amount']:,.2f}（{moq_gap(state, t)}）")
    # 已发出、这次真的改了箱数 → 要重发（不拿订单跟踪的金额和程序算的比：同事手填的单本来就对不上，
    # 2026-12-12 真实数据 CARTIERA S.FILIPPO 没改也被标「要重发」）
    touched = touched_keys(dest0, dest, cells, moves)
    resend = sorted(sent & set(tot) & touched, key=str)
    return {"meta": state["meta"], "sc": state["sc"], "dest0": dest0, "dest": dest, "base": base, "lines": clean,
            "cells": cells, "bad": bad, "moves": moves, "totals": tot, "flags": flags, "warns": warns,
            "errors": errors, "resend": resend, "ignored": ignored, "changed": bool(cells or moves), "touched": touched}


def plan_text(state, res):
    """确认框：要改哪些文件、订单跟踪哪几张单怎么变（{"files": [...], "orders": [...]}）"""
    m = res["meta"]
    groups = RS._groups(res["dest"], res["lines"])
    old_groups = RS._groups(res["dest0"], res["base"])
    files, orders = [], []
    touched = {c["sid"] for c in res["cells"]} | {s for s, _a, _b in res["moves"]}
    for key in sorted(set(groups) | set(old_groups), key=str):
        fn = RS._file_name(m, key)
        now, before = set(groups.get(key) or ()), set(old_groups.get(key) or ())
        if key not in groups:
            files.append(f"{fn}：不要了，挪到 {RS.OLD_DIR}（不删）")
        elif key not in old_groups:
            files.append(f"{fn}：新生成")
        elif now != before or (now & touched):
            n = len({c["row"] for c in res["cells"] if c["sid"] in now})
            files.append(f"{fn}：重新生成" + (f"（{n} 个商品改了）" if n else ""))
    if not files:
        files.append("要发的文件都没变，不动")
    files.append(f"{m['files']['summary']}（汇总文件）：跟着改")
    for key in sorted(set(res["totals"]) | set(state["orders"]), key=str):
        o = state["orders"].get(key)
        t = res["totals"].get(key)
        nm = f"{m['supplier']} · {key_name(key)}"
        if o is None and t:
            orders.append(f"{nm}：新建待登记 · {t['colli']:g} 箱 · €{t['amount']:,.2f}")
        elif o is not None and not t:
            if not o["sent"]:
                orders.append(f"{nm}：待登记删掉（这次不订了）")
        elif o is not None and key in (res.get("touched") or ()):
            c0, a0 = float(o.get("colli") or 0), float(o.get("amount") or 0)
            c1, a1 = order_after(state, res, key)
            if abs(c0 - c1) > 1e-6 or abs(a0 - a1) > 0.005:
                orders.append(f"{nm}{'（已发出 · 改完要重新发送）' if o['sent'] else ' 待登记'}："
                              f"€{a0:,.2f} → €{a1:,.2f}，{c0:g} → {c1:g} 箱")
    return {"files": files, "orders": orders}


# ===================================================================== 写
def run_summary_path(meta):
    """这次配货的配货汇总表：生成订单\\日期\\第NN次_时间\\配货汇总_日月.xlsx（订单文件在下面一层星期文件夹里）"""
    return os.path.join(os.path.dirname(meta["_folder"]), f"配货汇总_{meta['tag']}.xlsx")


def apply(state, res, st=None, actor=None, now=None):
    """
    写：RS.apply（备份 → 重写要发的文件 + 汇总文件 → 订单跟踪 → 记录）→ 已发出改了箱数的单标 resend →
    配货汇总表里这家的几行跟着改（做不成不挡，返回 warns）。有 errors 的不写（抛错）。返回 RS.apply 的结果 + resend / warns，
    undo 里多了撤销 resend 和配货汇总表要用的
    """
    if res.get("errors"):
        raise RuntimeError("；".join(res["errors"][:5]))
    if not res.get("changed"):
        raise RuntimeError("没有改动")
    now = now or datetime.now()
    # 已发出的单：RS.apply 里的 blocked 只管去向，这里 build 已经挡过了
    run_sum = run_summary_path(res["meta"])
    run_bak = None
    if os.path.exists(run_sum):
        if S._locked(run_sum):
            raise RuntimeError(f"{os.path.basename(run_sum)} 还在 Excel 里开着，关掉再写")
    out = RS.apply(res, st, actor=actor, now=now, touched=res.get("touched") or set())
    u = out["undo"]
    warns = []
    # 已发出、箱数改了：标「改过 · 要重发」（金额 / 箱数 RS.apply 已经改了；src=file 和「同步订单文件改动」一样）
    resend_prev = {}
    if st is not None and res.get("resend"):
        ch = []
        for key in res["resend"]:
            o = state["orders"].get(key) or {}
            oid = o.get("id")
            cur = st.orders.get(oid) if oid else None
            if cur is None:
                continue
            resend_prev[oid] = {"resend": cur.get("resend")}
            # 箱数 / 金额 RS.apply 已经按差额改了（只改了的单），这里只标「要重发」
            f = {"resend": {"at": now.isoformat(timespec="seconds"), "by": actor or getattr(st, "me", ""),
                            "colli0": o.get("colli"), "amount0": o.get("amount")}}
            ch.append((oid, f))
        if ch:
            st.set_many(ch, src="file")
    u["resend_prev"] = resend_prev
    # 配货汇总表
    if os.path.exists(run_sum):
        try:
            # 放在 RS 备份文件夹外面：RS.undo 会把备份文件夹里的每个文件都放回星期文件夹
            # （以前放里面，撤销后星期文件夹多出一个 _run_配货汇总_….xlsx.tmp）
            run_bak = u["backup"] + "_run_" + os.path.basename(run_sum)
            shutil.copy2(run_sum, run_bak)
            update_run_summary(run_sum, state, res, now)
            u["run_summary"] = [run_sum, run_bak]
        except Exception as e:
            warns.append(f"配货汇总表没改成（订单文件、订单跟踪已经改好了）：{e}")
    out["resend"] = list(res.get("resend") or [])
    out["warns"] = warns
    return out


def undo(u, st=None):
    """撤销：RS.undo（文件放回备份、订单跟踪改回去）+ resend 标记改回去 + 配货汇总表放回去"""
    rs = {k: v for k, v in u.items() if k not in ("resend_prev", "run_summary")}
    rb = u.get("run_summary")
    RS.undo(rs, st)
    if rb and os.path.exists(rb[1]):
        shutil.copy2(rb[1], rb[0])
    if st is not None and u.get("resend_prev"):
        st.set_many([(oid, f) for oid, f in u["resend_prev"].items()], src="file")


def update_run_summary(path, state, res, now=None):
    """
    配货汇总表里这家供应商的几行按改好的改：第一页（配货汇总）每家店 / BMS 的箱数、金额、状态，「说明」写「已修改 日 时」，
    下面三行合计按差额改；第二页（订货明细）每个商品 × 门店的去向、订货箱数、金额（新加的商品加在后面，不订了的清空）
    """
    from openpyxl import load_workbook
    now = now or datetime.now()
    sup = res["meta"]["supplier"]
    items = state["items"]
    lines, dest = res["lines"], res["dest"]
    tot = res["totals"]
    note = f"已修改 {now:%d/%m %H:%M}"
    wb = load_workbook(path)
    try:
        ws = wb["配货汇总"] if "配货汇总" in wb.sheetnames else wb.worksheets[0]
        head = [c.value for c in ws[1]]
        col = {h: i + 1 for i, h in enumerate(head) if h}
        cD, cC, cA, cS, cN = col.get("去向"), col.get("箱数"), col.get("金额 €"), col.get("状态"), col.get("说明")
        names = {n: sid for sid, n in S.STORE_SHEETS.items()}
        d_dir = d_bms = 0.0
        dc_dir = dc_bms = 0.0
        day, cond, last = None, None, None
        has_bms = False
        for r in range(2, ws.max_row + 1):
            if ws.cell(r, 2).value != sup:
                continue
            last = r
            day, cond = ws.cell(r, 1).value, ws.cell(r, 3).value
            where = ws.cell(r, cD).value
            oc, oa = float(ws.cell(r, cC).value or 0), float(ws.cell(r, cA).value or 0)
            ost = str(ws.cell(r, cS).value or "")
            if where == S.BMS:
                has_bms = True
                t = tot.get(S.BMS)
                nc, na = (t["colli"], t["amount"]) if t else (0, 0)
                was = oc if ("不订" not in ost and "不够" not in ost) else 0.0
                wasa = oa if was else 0.0
                if abs(nc - was) > 1e-9 or abs(na - wasa) > 0.005:
                    ws.cell(r, cS).value = S.BMS_STATUS_TEXT["direct"] if t else "不订（修改后）"
                ws.cell(r, cC).value, ws.cell(r, cA).value = nc, na
                dc_bms += nc - was
                d_bms += na - wasa
            elif where in names:
                sid = names[where]
                d = dest.get(sid) if lines.get(sid) else None
                was_direct = ost in (S.STATUS_TEXT["direct"], S.STATUS_TEXT["filled"], "直接送店（修改后）")
                nc, na = (tot[sid]["colli"], tot[sid]["amount"]) if d == DIRECT and sid in tot else (0, 0)
                if was_direct:
                    dc_dir -= oc
                    d_dir -= oa
                dc_dir += nc
                d_dir += na
                if d == BMS_DEST and tot.get(S.BMS):          # 凑 BMS 的门店：这一行写它那一份（合计照旧只算 BMS 那一行）
                    nc = sum(lines.get(sid, {}).values())
                    na = tot[S.BMS]["shares"].get(sid, 0)
                was_bms = "BMS" in ost and not was_direct
                same = (abs(oc - nc) < 1e-9 and abs(oa - na) < 0.005 and
                        ((d == DIRECT) == was_direct) and ((d == BMS_DEST) == was_bms))
                ws.cell(r, cC).value, ws.cell(r, cA).value = nc, na
                if not same:
                    ws.cell(r, cS).value = ("直接送店（修改后）" if d == DIRECT else "并入 BMS（修改后）" if d == BMS_DEST
                                            else "不订（修改后）")
            if cN:
                was_note = str(ws.cell(r, cN).value or "")
                ws.cell(r, cN).value = was_note if note in was_note else (was_note + "；" + note if was_note else note)
        if tot.get(S.BMS) and not has_bms and last:
            ws.insert_rows(last + 1)
            t = tot[S.BMS]
            vals = {1: day, 2: sup, 3: cond, cD: S.BMS, cC: t["colli"], cA: t["amount"], cS: S.BMS_STATUS_TEXT["direct"]}
            if cN:
                vals[cN] = "合并：" + "、".join(store_name(s) for s in t["stores"]) + "；" + note
            for c, v in vals.items():
                ws.cell(last + 1, c).value = v
            dc_bms += t["colli"]
            d_bms += t["amount"]
        for r in range(2, ws.max_row + 1):
            lab = ws.cell(r, cD).value if cD else None
            delta = {"直接送店合计": (dc_dir, d_dir), "BMS 合计": (dc_bms, d_bms),
                     "采购总额": (dc_dir + dc_bms, d_dir + d_bms)}.get(lab)
            if delta and not ws.cell(r, 2).value:
                ws.cell(r, cC).value = (float(ws.cell(r, cC).value or 0) + delta[0])
                ws.cell(r, cA).value = round(float(ws.cell(r, cA).value or 0) + delta[1], 2)
        if "订货明细" in wb.sheetnames:
            _update_detail_sheet(wb["订货明细"], sup, items, lines, dest)
        wb.save(path)
    finally:
        wb.close()


def _update_detail_sheet(ws, sup, items, lines, dest):
    head = [c.value for c in ws[1]]
    col = {h: i + 1 for i, h in enumerate(head) if h}
    cS, cDest, cCode, cEan = col.get("门店"), col.get("去向"), col.get("商品编号"), col.get("条码")
    cBox, cAmt, cNote = col.get("订货箱数"), col.get("金额 €"), col.get("备注")
    if not all((cS, cDest, cBox, cAmt)):
        return
    names = {n: sid for sid, n in S.STORE_SHEETS.items()}
    by_key = {}
    for row, it in items.items():
        by_key[("c", str(S.item_code(it)))] = row
        if it.get("ean"):
            by_key[("e", str(it["ean"]))] = row
    want = {(sid, r): n for sid, ln in lines.items() if dest.get(sid) for r, n in ln.items() if n}
    seen = set()
    day = None
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, 2).value != sup:
            continue
        day = ws.cell(r, 1).value
        sid = names.get(ws.cell(r, cS).value)
        row = by_key.get(("e", str(ws.cell(r, cEan).value))) if cEan and ws.cell(r, cEan).value else None
        if row is None and cCode:
            row = by_key.get(("c", str(ws.cell(r, cCode).value)))
        if sid is None or row is None:
            continue
        k = (sid, row)
        old = ws.cell(r, cBox).value
        if k in want and k not in seen:
            n = want[k]
            it = items[row]
            ws.cell(r, cDest).value = S.BMS if dest[sid] == BMS_DEST else store_name(sid)
            ws.cell(r, cBox).value = n
            ws.cell(r, cAmt).value = round(n * (it.get("pack") or 1) * (it.get("price") or 0), 2)
            if cNote and old != n:
                ws.cell(r, cNote).value = _note(ws.cell(r, cNote).value, "修改后")
            seen.add(k)
        elif old:
            ws.cell(r, cBox).value = None
            ws.cell(r, cAmt).value = None
            if cNote:
                ws.cell(r, cNote).value = _note(ws.cell(r, cNote).value, "修改后不订")
    for (sid, row), n in sorted(want.items(), key=lambda x: (x[0][0], x[0][1])):
        if (sid, row) in seen:
            continue
        it = items[row]
        vals = {1: day, 2: sup, cS: store_name(sid), cDest: S.BMS if dest[sid] == BMS_DEST else store_name(sid),
                cBox: n, cAmt: round(n * (it.get("pack") or 1) * (it.get("price") or 0), 2)}
        if cCode:
            vals[cCode] = S.item_code(it)
        if cEan:
            vals[cEan] = it.get("ean")
        if col.get("名称"):
            vals[col["名称"]] = it.get("desc")
        if col.get("每箱件数"):
            vals[col["每箱件数"]] = it.get("pack")
        if col.get("件价"):
            vals[col["件价"]] = it.get("price")
        if cNote:
            vals[cNote] = "修改后新加"
        ws.append([vals.get(c) for c in range(1, ws.max_column + 1)])


def _note(old, add):
    parts = [x for x in str(old or "").split("、") if x and x not in ("修改后", "修改后不订", "修改后新加")]
    return "、".join(parts + [add])


# ===================================================================== 给 MCP / 助手：一张单 → 能看的样子
def view(state):
    """一家供应商这次生成的单：每家店的去向、每张单的箱数金额 / 够不够起订量 / 是否已发出、每个订了的商品每家店几箱"""
    m, items = state["meta"], state["items"]
    tot = totals(state, state["lines"], state["dest"])
    stores = []
    for sid, nm in S.STORE_SHEETS.items():
        stores.append({"store": nm, "dest": DEST_TEXT.get(state["dest"].get(sid)),
                       "boxes": sum((state["lines"].get(sid) or {}).values())})
    orders = []
    for key, t in tot.items():
        o = state["orders"].get(key) or {}
        orders.append({"order": key_name(key), "stores": [store_name(s) for s in t["stores"]], "colli": t["colli"],
                       "amount": t["amount"], "moq_ok": t["ok"], "moq_gap": moq_gap(state, t),
                       "sent": bool(o.get("sent")), "order_id": o.get("id")})
    rows = sorted({r for ln in state["lines"].values() for r in ln})
    lines = []
    for r in rows:
        it = items.get(r) or {}
        lines.append({"row": r, "ean": it.get("ean"), "code": S.item_code(it), "desc": it.get("desc"), "pack": it.get("pack"),
                      "price": it.get("price"),
                      "boxes": {store_name(sid): ln[r] for sid, ln in state["lines"].items() if ln.get(r)}})
    return {"supplier": m["supplier"], "day": m.get("day"), "tag": m.get("tag"), "meta": m["_path"],
            "moq": S.moq_text(S.sc_moq(state["sc"])), "stores": stores, "orders": orders, "lines": lines,
            "excel_changes": len(state["excel"]["cells"]) + len(state["excel"]["moves"])}


def find_row(state, ean=None, code=None, row=None):
    """按 EAN / 商品编号 / 行号找 SCHEDA 里的商品 → 行号；找不到 None"""
    if row is not None and int(row) in state["items"]:
        return int(row)
    for r, it in state["items"].items():
        if ean and str(it.get("ean") or "") == str(ean).strip():
            return r
        if code and str(S.item_code(it) or "") == str(code).strip():
            return r
    return None


def store_id(name):
    """FOIANO / 1 / foiano → 1"""
    s = str(name or "").strip().upper()
    for sid, nm in S.STORE_SHEETS.items():
        if s == nm.upper() or s == str(sid) or (s and nm.upper().startswith(s)):
            return sid
    return None
