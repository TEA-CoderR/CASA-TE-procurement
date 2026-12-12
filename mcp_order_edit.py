# -*- coding: utf-8 -*-
"""
MCP 工具：修改订单（2026-12-12；CLAUDE.md「每个新功能都要加进 MCP」）。业务在 order_edit.py / commands.order_edit_*。

- 只读：store_order_edit_view（总仓采购生成的一家供应商：每家店去向、每张单箱数金额 / 够不够起订量 / 已发出、每个商品每家店几箱）
- 两步：store_order_edit_prepare（改箱数 / 去向 / 解锁已发出的单）→ 返回改前改后、要改哪些文件 / 订单跟踪哪几张、
  要审核的、确认号 → 用户同意后 apply_change → 能 undo_change。
  改的是同步文件夹里的订单文件、汇总文件、配货汇总表和共享的采购订单跟踪（同事都看得到；PIANO 程序下次同步写进去）。
- 演练模式（deter_test_start）下不能改（订单文件、订单跟踪没有副本）。
"""
KIND = "order_edit"
DEST_IN = {"direct": "direct", "直送": "direct", "diretto": "direct", "bms": "bms", "none": None, "不订": None, "": None}


def _blocked(ctx):
    import mcp_deter as MD
    if MD.is_test(ctx):
        raise RuntimeError("演练模式不能修改订单（订单文件、订单跟踪是真的共享数据）：先 deter_test_stop 换回正式")


def _find(ctx, args):
    """order = 单号；或 supplier = 供应商名（最近一次总仓采购生成的）→ (st, state)"""
    import commands as C
    import mcp_tools as MT
    import order_edit as OE
    st = MT._store(ctx)
    oid = str(args.get("order") or "").strip()
    if not oid:
        q = str(args.get("supplier") or "").strip().upper()
        if not q:
            raise RuntimeError("给 order（单号）或 supplier（供应商名）")
        hits = sorted(((str(o.get("date") or ""), k) for k, o in st.orders.items()
                       if OE.editable_order(o) and q in str(o.get("supplier") or "").upper() and o.get("state") != "cancel"),
                      reverse=True)
        if not hits:
            raise RuntimeError(f"订单跟踪里没有总仓采购生成的「{q}」的单")
        oid = hits[0][1]
    return st, C.order_edit_load(st, order_id=oid)


def view(ctx, args):
    import order_edit as OE
    _st, state = _find(ctx, args)
    v = OE.view(state)
    out = {"供应商": v["supplier"], "生成那天": v["day"], "起订量": v["moq"],
           "每家店去向": {x["store"]: x["dest"] for x in v["stores"]},
           "订单": [{"单": o["order"], "门店": o["stores"], "箱数": o["colli"], "金额": o["amount"],
                   "够起订量": o["moq_ok"], "差": o["moq_gap"] or None, "已发给供应商（锁住）": o["sent"], "单号": o["order_id"]}
                  for o in v["orders"]],
           "商品": [{"行": x["row"], "EAN": x["ean"], "编号": x["code"], "名称": x["desc"], "每箱件数": x["pack"], "件价": x["price"],
                   "每家店箱数": x["boxes"]} for x in v["lines"]],
           "记录": v["meta"]}
    if v["excel_changes"]:
        out["注意"] = f"同事在 Excel 里改过 {v['excel_changes']} 处还没同步：上面已经算进去了，改的时候会一起写进去"
    return out


def _changes(state, args):
    """args → (lines, dest, unlocked)；认不出的抛错"""
    import order_edit as OE
    lines = {sid: dict(v) for sid, v in state["lines"].items()}
    dest = dict(state["dest"])
    for c in args.get("changes") or []:
        sid = OE.store_id(c.get("store"))
        if sid is None:
            raise RuntimeError(f"不认识的门店：{c.get('store')}")
        row = OE.find_row(state, ean=c.get("ean"), code=c.get("code"), row=c.get("row"))
        if row is None:
            raise RuntimeError(f"这家供应商的 SCHEDA 里找不到这个商品：{c.get('ean') or c.get('code') or c.get('row')}")
        n = c.get("boxes")
        lines.setdefault(sid, {})[row] = float(n) if n not in (None, "") else 0
    for k, d in (args.get("dest") or {}).items():
        sid = OE.store_id(k)
        if sid is None:
            raise RuntimeError(f"不认识的门店：{k}")
        key = str(d or "").strip().lower()
        if key not in DEST_IN:
            raise RuntimeError(f"去向只能是 direct / bms / none：{d}")
        if DEST_IN[key]:
            dest[sid] = DEST_IN[key]
        else:
            dest.pop(sid, None)
    unlocked = set()
    for k in args.get("unlock") or []:
        if str(k).strip().upper() == "BMS":
            unlocked.add("BMS")
        else:
            sid = OE.store_id(k)
            if sid is None:
                raise RuntimeError(f"不认识的门店：{k}")
            unlocked.add(sid)
    return lines, dest, unlocked


def prepare(ctx, args):
    import mcp_tools as MT
    import order_edit as OE
    _blocked(ctx)
    st, state = _find(ctx, args)
    lines, dest, unlocked = _changes(state, args)
    res = OE.build(state, lines, dest, unlocked)
    if res["errors"]:
        return {"不能改": res["errors"], "说明": "改好上面这些再 prepare（没有生成确认号）"}
    if not res["changed"]:
        return {"没有改动": True}
    items = state["items"]
    pt = OE.plan_text(state, res)
    out = {"供应商": state["meta"]["supplier"], "生成那天": state["meta"].get("day"),
           "箱数改了": [{"门店": OE.store_name(c["sid"]), "商品": (items.get(c["row"]) or {}).get("desc"),
                      "EAN": (items.get(c["row"]) or {}).get("ean"), "改前": c["old"], "改后": c["new"]} for c in res["cells"]],
           "去向改了": [f"{OE.store_name(s)}：{OE.DEST_TEXT.get(a)} → {OE.DEST_TEXT.get(b)}" for s, a, b in res["moves"]],
           "改完每张单": [{"单": OE.key_name(k), "箱数": t["colli"], "金额": t["amount"], "够起订量": t["ok"]}
                     for k, t in res["totals"].items()],
           "订单文件": pt["files"], "采购订单跟踪": pt["orders"] or ["不变"],
           "配货汇总表": "这家的几行跟着改，旁边写「已修改 日期 时间」"}
    if res["flags"]:
        out["要审核"] = res["flags"]
    if res["warns"]:
        out["注意"] = res["warns"]
    if res["resend"]:
        out["要重新发给供应商"] = [OE.key_name(k) for k in res["resend"]]
    a = {"meta": state["meta"]["_path"], "changes": args.get("changes") or [], "dest": args.get("dest") or {},
         "unlock": args.get("unlock") or [], "cells": len(res["cells"])}
    p = MT._ticket(ctx, KIND, a, out)
    p["下一步"] = (f"把上面的内容给用户看，用户在对话里明确说可以，再调用 apply_change(ticket=\"{p['确认号']}\")。"
                f"{MT.TICKET_MIN} 分钟内有效。改的是同步文件夹里的订单文件和共享的采购订单跟踪，能用 undo_change 撤销。")
    return p


def apply(ctx, kind, a):
    """apply_change：重新读一遍（这期间可能有人改过），同样的改动再算一次，格子数对不上就不写"""
    import commands as C
    import mcp_tools as MT
    import order_edit as OE
    _blocked(ctx)
    st = MT._store(ctx)
    state = C.order_edit_load(st, meta=a["meta"])
    lines, dest, unlocked = _changes(state, a)
    res = OE.build(state, lines, dest, unlocked)
    if res["errors"]:
        raise RuntimeError("；".join(res["errors"][:5]))
    if len(res["cells"]) != a.get("cells"):
        raise RuntimeError("准备以后订单文件又被改过（改动的格子数变了），重新 prepare 一次")
    out = C.order_edit_apply(st, state, res, via="mcp", actor=ctx.get("actor") or st.me)
    r = {"结果": f"改好了：写了 {len(out['files'])} 个文件，订单跟踪改了 {out['orders']} 张",
         "_undo": out["undo"]}
    if out.get("resend"):
        r["要重新发给供应商"] = [OE.key_name(k) for k in out["resend"]]
    if out.get("warns"):
        r["注意"] = out["warns"]
    return r


def undo(ctx, u):
    import commands as C
    import mcp_tools as MT
    _blocked(ctx)
    st = MT._store(ctx)
    C.order_edit_undo(st, u, via="mcp", actor=ctx.get("actor") or st.me)
    return "已撤销：订单文件放回备份，订单跟踪、配货汇总表改回去"


def tools():
    from mcp_tools import Tool, _obj
    order = {"type": "string", "description": "单号（orders_list 里总仓采购生成的任意一张），或者给 supplier"}
    sup = {"type": "string", "description": "供应商名的一段：用最近一次总仓采购生成的"}
    return [
        Tool("store_order_edit_view", "只读：总仓采购生成的一家供应商这次的订单（和界面「修改订单」窗口一样）："
             "每家店去向（直送 / BMS / 不订）、每张单箱数金额 / 够不够起订量 / 是否已发给供应商（已发的锁住）、"
             "每个订了的商品每家店几箱。同事在 Excel 里改过没同步的也算进去。",
             _obj({"order": order, "supplier": sup}), view),
        Tool("store_order_edit_prepare", "修改总仓采购生成的订单（界面「修改订单」）：changes = [{store, ean 或 code 或 row, boxes}]"
             "（boxes = 这家店订几箱，0 = 不订这个商品）；dest = {门店: direct / bms / none}；unlock = 已发给供应商的单要改箱数时写"
             "（门店名或 BMS；只能改箱数、不能改去向，改完要重新发送订单邮件）。"
             "第一步，只是准备，不会改任何东西：返回改前 / 改后、要改哪些文件 / 订单跟踪哪几张、要审核的和一个确认号；"
             "给用户看、用户同意后再 apply_change（能 undo_change）。演练模式下不能用。",
             _obj({"order": order, "supplier": sup,
                   "changes": {"type": "array", "items": {"type": "object", "properties": {
                       "store": {"type": "string"}, "ean": {"type": "string"}, "code": {"type": "string"},
                       "row": {"type": "integer"}, "boxes": {"type": "number"}}}},
                   "dest": {"type": "object", "additionalProperties": {"type": "string"}},
                   "unlock": {"type": "array", "items": {"type": "string"}}}), prepare),
    ]
