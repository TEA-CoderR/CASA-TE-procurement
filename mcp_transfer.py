# -*- coding: utf-8 -*-
"""
MCP 工具：门店调货（2026-12-08 用户：「每次新功能都要加进 MCP 协议」）。业务都在 transfer_flow.py / commands.transfers_*。

- 只读：transfers_list（调货单列表：状态、来源、要处理的）、transfer_get（一张的每一行四个数：批准 / 拣了 / DDT / 收到）
- 会改共享数据的两步：transfers_action_prepare（批准 / 取消 / 接受差异关单）、transfers_sync_prepare（和门店扫码枪同步：
  取回拣货 / 收货、认 DDT、对上的关单、把批准的单发到平台）→ 返回确认号，用户同意后 apply_change。
- 演练模式（deter_test_start）下写操作一律挡住（调货单是真的共享记录，没有副本）。
订货时的调货不用单独调：生成订单（store_generate_orders）/ DETERSIVO 确认（deter_confirm）时自动写成「待拣货」的调货单。
"""
KIND = "transfer"
ACTIONS = {"approve": "批准（下一次同步发到调出店扫码枪）", "cancel": "取消（门店扫码枪上同步后消失）",
           "close": "接受差异关单（已经收到货、差异处理好了）"}


def _book(ctx):
    import commands as C
    return C.transfer_book(ctx["settings"])


def _blocked(ctx):
    import mcp_deter as MD
    if MD.is_test(ctx):
        raise RuntimeError("演练模式不改门店调货（调货单是真的共享记录）：先 deter_test_stop 换回正式")


def _row(t, today=None):
    import transfer_flow as TF
    st = TF.status(t)
    return {"编号": t["id"], "调出": TF.store_name(t["frm"]), "调入": TF.store_name(t["to"]), "状态": TF.STATUS[st][0],
            "来源": TF.source_text(t), "商品数": len(t["lines"]), "件数": TF.pieces(t), "货值": round(TF.value(t), 2),
            "建立": str(t["created"])[:16], "拣货": (f"{t['picked_by']} · {t['colli'] or 0} 箱" + (f" · {t['pallets']} 板" if t.get("pallets") else "")
                   if t["picked"] is not None else None),
            "DDT": t["ddt"], "收货": (t["received_by"] or "门店") if t["received"] is not None else None,
            "要处理": [x for x in [TF.overdue(t, today)] + TF.issues(t) if x] or None}


def transfers_list(ctx, args):
    import transfer_flow as TF
    b = _book(ctx)
    want = str(args.get("status") or "open")
    store = str(args.get("store") or "").upper()
    rows = []
    for t in b.all():
        st = TF.status(t)
        if want == "open" and st in ("closed", "cancelled"):
            continue
        if want not in ("open", "all") and st != want:
            continue
        if store and store not in (TF.store_name(t["frm"]).upper(), TF.store_name(t["to"]).upper(), str(t["frm"]), str(t["to"])):
            continue
        rows.append(_row(t))
    lim = int(args.get("limit") or 50)
    return {"共": len(rows), "要采购部处理": TF.todo_count(b), "调货单": rows[:lim],
            "状态说明": {k: v[0] for k, v in TF.STATUS.items()}}


def transfer_get(ctx, args):
    import transfer_flow as TF
    b = _book(ctx)
    t = b.trs.get(str(args.get("id") or ""))
    if t is None:
        raise RuntimeError("没有这张调货单（编号看 transfers_list）")
    lines = [{"行": x["i"] + 1, "品名": x["line"].get("name"), "编号": x["line"].get("code"), "EAN": x["line"].get("ean"),
              "部门": x["line"].get("dept"), "批准": x["asked"], "拣了": x["picked"], "少拣原因": TF.REASON_ZH.get(x["reason"], x["reason"]),
              "DDT": x["ddt"], "收到": x["got"], "坏了": x["damaged"] or None,
              "订货带来的件数": sum(v for k, v in TF._parts(x["line"], t.get("src")).items() if str(k).startswith("o:")) or None}
             for x in TF.per_line(t)]
    return dict(_row(t), 备注=t["note"] or None, 批准人=t["approved_by"] or None, 要拣好=t["due"], 行=lines)


def transfers_action_prepare(ctx, args):
    import transfer_flow as TF
    _blocked(ctx)
    act = str(args.get("action") or "")
    if act not in ACTIONS:
        raise RuntimeError("action 只能是 " + " / ".join(ACTIONS))
    b = _book(ctx)
    ids = [str(i) for i in args.get("ids") or []]
    ok = {"approve": lambda t: t["state"] == "draft" and t["lines"],
          "cancel": lambda t: t["state"] in ("draft", "approved") and t["received"] is None,
          "close": lambda t: t["state"] == "approved" and t["received"] is not None}[act]
    use = [i for i in ids if i in b.trs and ok(b.trs[i])]
    if not use:
        raise RuntimeError("这些调货单都不能" + ACTIONS[act][:2] + "（看 transfers_list 的状态）")
    out = {"操作": ACTIONS[act], "调货单": [_row(b.trs[i]) for i in use], "谁看得到": "共享的调货记录，同事都看得到；同步后门店扫码枪跟着变"}
    if len(use) < len(ids):
        out["跳过的（状态不对 / 找不到）"] = [i for i in ids if i not in use]
    if act == "cancel":
        n = q = 0
        for i in use:
            a, c = TF.from_order_lines(b.trs[i])
            n, q = n + a, q + c
        if n:
            out["⚠ 注意"] = f"其中 {n} 个商品（{q} 件）是订货时算的调货：调入店已经少订了这些，取消后要另外补订"
        picked = [i for i in use if b.trs[i]["picked"] is not None]
        if picked:
            out["⚠ 门店已经拣好"] = f"{len(picked)} 张：要告诉门店把货放回去"
    import mcp_tools as MT
    return MT._ticket(ctx, KIND, {"op": act, "ids": use, "why": str(args.get("why") or "")}, out)


def transfers_sync_prepare(ctx, args):
    _blocked(ctx)
    import transfer_flow as TF
    b = _book(ctx)
    n = len(TF.snapshot(b))
    import mcp_tools as MT
    return MT._ticket(ctx, KIND, {"op": "sync"}, {
        "操作": "和门店扫码枪同步一次：取回门店的拣货 / 收货、数据库里认 DDT、四个数都对上的关单、批准了的单整份发到预约平台",
        "会发到平台的调货单": n, "谁看得到": "调出 / 调入门店的扫码枪"})


def transfer_manual_prepare(ctx, args):
    """手动调货单：file = Excel / CSV 路径（表头要有件数 + EAN 或编号），或 lines = [{ean / code, qty}]；
    from / to = 调出 / 调入门店（表格里写了门店的行按表格的）"""
    _blocked(ctx)
    import commands as C
    import transfer_flow as TF
    import transfer_import as TI
    frm, to = TI.store_of(args.get("from")), TI.store_of(args.get("to"))
    if args.get("file"):
        res = C.transfers_read_sheet(ctx["settings"], str(args["file"]), frm, to, db=ctx.get("db"))
    else:
        rows = [{"ean": TI._ean(x.get("ean")), "code": TI._code(x.get("code")), "name": str(x.get("name") or ""),
                 "qty": TI._qty(x.get("qty"))} for x in args.get("lines") or []]
        rows = [r for r in rows if (r["ean"] or r["code"]) and r["qty"] is not None]
        if not rows:
            raise RuntimeError("要么 file = 调货单文件路径，要么 lines = [{ean 或 code, qty}]")
        res = _build_rows(ctx, rows, frm, to)
    if not res["sheets"]:
        raise RuntimeError("没有能调的行：" + "；".join(sorted({b for x in res["lines"] for b in x["block"]}))[:400])
    approve = args.get("approve", True) is not False
    import mcp_tools as MT
    out = {
        "操作": "新建手动调货单" + ("，直接「待拣货」（同步后调出店扫码枪上看得到）" if approve else "（草稿，在调货页再批准）"),
        "能建的调货单": [{"调出": TF.store_name(s_["frm"]), "调入": TF.store_name(s_["to"]), "商品数": len(s_["lines"]),
                     "件数": sum(x["qty"] for x in s_["lines"]), "货值": s_["value"]} for s_ in res["sheets"]],
        "挡住的行": res["blocked"],
        "挡住的原因": [{"商品": x["name"] or x["ean"] or x["code"], "原因": x["block"]} for x in res["lines"] if x["block"]][:30],
        "要核对的行": [{"商品": x["name"] or x["ean"] or x["code"], "件数": x["qty"], "问题": x["review"]}
                   for x in res["lines"] if x["review"] and not x["block"]][:30],
        "谁看得到": "调出 / 调入门店的扫码枪；调入店订货把这些件数算在途",
    }
    if res.get("db_error"):
        out["数据库"] = "没连上，商品资料没核对：" + str(res["db_error"])[:200]
    return MT._ticket(ctx, KIND, {"op": "manual", "sheets": res["sheets"], "note": str(args.get("note") or ""),
                                  "approve": approve}, out)


def _build_rows(ctx, rows, frm, to):
    import transfer_import as TI
    info, err = None, None
    try:
        db = ctx.get("db")
        if db is None:
            import reorder_service as R
            db = ctx["db"] = R.make_db(ctx["settings"].get("db") or None)
        info = TI.lookup(db, rows)
    except Exception as e:                          # noqa: BLE001  连不上：照样出预览，标「没核对」
        err = str(e)
    out = TI.build(rows, frm, to, info)
    out["db_error"] = err
    return out


SETTING_NAMES = {
    "no_out": "不调出的门店", "no_in": "不调入的门店",
    "suggest": "SELL OUT 调货建议（donor_days 调出店够卖至少几天 / keep_days 调出店留几天销量 / keep_share 至少留库存的比例 0–1 / "
               "keep_min 至少留几件 / need_days 调入店够卖不到几天才补 / fill_days 补到几天 / min_value 一行至少 € / "
               "season 1 = 季节货（圣诞等）不看压货、天数按到季末算，0 = 和别的货一样）",
    "rules": "调货单（min_sheet 一张至少 € / due_days 批准后几天拣好 / late_pick 没拣几天标红 / late_ddt 没开 DDT 几天标红 / "
             "late_recv 没收货几天标红）",
    "so_transfer": "总仓采购订货时的调货（enabled、mode waste/all、waste_ratio、keep_cycles、item_min_value、min_value、exclude_stores）",
    "ws_transfer": "DETERSIVO 订货时的调货（同上）",
}


def transfer_settings_get(ctx, args):
    import commands as C
    return {"设置": C.transfer_settings(ctx["settings"]), "说明": SETTING_NAMES}


def transfer_settings_prepare(ctx, args):
    _blocked(ctx)
    import copy
    import commands as C
    vals = {k: args[k] for k in SETTING_NAMES if k in args}
    if not vals:
        raise RuntimeError("要改什么？给 no_out / no_in / suggest / rules / so_transfer / ws_transfer 里的一个或几个")
    trial = copy.deepcopy(ctx["settings"])
    before = C.transfer_settings(trial)
    after = C.transfer_settings_apply(trial, vals, via="mcp-preview")      # 先在副本上试，值不对就在这里报错
    diff = {k: {"现在": before[k], "改成": after[k]} for k in after if after[k] != before[k]}
    if not diff:
        return {"结果": "和现在一样，不用改"}
    import mcp_tools as MT
    return MT._ticket(ctx, KIND, {"op": "settings", "values": vals}, {
        "操作": "改调货设置（全公司统一，发布新版本时同步给同事）", "改动": diff,
        "谁看得到": "以后的调货建议、调货单超时标红、订货时的调货都按新的算"})


def apply(ctx, kind, a):
    import commands as C
    _blocked(ctx)
    b = _book(ctx)
    op = a["op"]
    if op == "sync":
        db = ctx.get("db")
        if db is None:
            try:
                import reorder_service as R
                db = ctx["db"] = R.make_db(ctx["settings"].get("db") or None)
            except Exception:                    # noqa: BLE001  连不上数据库：这次不认 DDT
                db = None
        # 取到第几条（cursor）只改内存里的设置：没存也没关系，下次重取的事件按平台事件号去重
        res = C.transfers_sync(ctx["settings"], b, db=db, via="mcp")
        return {"结果": "同步好了", "取回门店事件": res["events"], "认出 DDT": res["ddt"], "关单": res["closed"],
                "DDT 没认（数据库查不了）": res["ddt_error"]}
    if op == "settings":
        import settings as ST
        after = C.transfer_settings_apply(ctx["settings"], a["values"], via="mcp")
        ST.save_settings(ctx["settings"])
        return {"结果": "调货设置改好了", "现在的设置": after,
                "注意": "桌面程序开着的话要重开一次才按新设置算（不然它关的时候会用旧设置盖回去）"}
    if op == "manual":
        ids, _undo = C.transfers_manual(ctx["settings"], b, a["sheets"], note=a.get("note") or "", approve=a["approve"], via="mcp")
        return {"结果": f"建了 {len(ids)} 张手动调货单", "编号": ids,
                "下一步": "要马上发到门店扫码枪：transfers_sync_prepare" if a["approve"] else "草稿：transfers_action_prepare approve"}
    fn = {"approve": lambda: C.transfers_approve(b, a["ids"], via="mcp"),
          "cancel": lambda: C.transfers_cancel(b, a["ids"], why=a.get("why") or "", via="mcp"),
          "close": lambda: C.transfers_close(b, a["ids"], why=a.get("why") or "接受差异", via="mcp")}[op]
    steps = fn()
    return {"结果": f"{ACTIONS[op][:2]}了 {len(steps)} 张", "下一步": "要马上发到门店扫码枪：transfers_sync_prepare"}


def tools():
    from mcp_tools import Tool, _obj
    first = "第一步，只是准备，不会改任何东西：返回要改哪几张和一个确认号；给用户看、用户同意后再 apply_change。演练模式下不能用。"
    return [
        Tool("transfers_list", "门店调货单（只读）：编号、调出 / 调入店、状态（待审批 / 待拣货 / 已拣好等 DDT / 在路上 / 已收货 / 有差异 / 已完成 / 已取消）、"
             "来源（SELL OUT 调货建议 / 订货时的调货）、件数、货值、要处理的（超时、四个数对不上）。status = open（默认，没走完的）/ all / 某个状态键；"
             "store = 只看这家店调出或调入的。",
             _obj({"status": {"type": "string"}, "store": {"type": "string"}, "limit": {"type": "integer"}}), transfers_list),
        Tool("transfer_get", "一张调货单的每一行：批准 / 拣了 / DDT / 收到 / 坏了四个数、少拣原因、订货带来的件数。",
             _obj({"id": {"type": "string"}}, ["id"]), transfer_get),
        Tool("transfers_action_prepare", "改调货单：approve = 批准 SELL OUT 来的草稿；cancel = 取消（订货来的会提醒调入店少订了）；"
             "close = 接受差异关单。why = 原因。" + first,
             _obj({"ids": {"type": "array", "items": {"type": "string"}}, "action": {"type": "string", "enum": list(ACTIONS)},
                   "why": {"type": "string"}}, ["ids", "action"]), transfers_action_prepare),
        Tool("transfer_manual_prepare", "新建手动调货单：file = 调货单 Excel / CSV 的路径（表头要有件数 + EAN 或编号；写了 Da / A 门店列的按表格），"
             "或 lines = [{ean 或 code, qty}]；from / to = 调出 / 调入门店（名字或号）；note = 备注；approve = false 建成草稿"
             "（默认直接待拣货）。返回能建的单、挡住的行（找不到商品、件数不对）、要核对的行（库存不够、货值大）。" + first,
             _obj({"file": {"type": "string"}, "lines": {"type": "array", "items": {"type": "object"}},
                   "from": {"type": "string"}, "to": {"type": "string"}, "note": {"type": "string"},
                   "approve": {"type": "boolean"}}), transfer_manual_prepare),
        Tool("transfer_settings_get", "全部调货设置（只读）：不调出 / 不调入的门店、SELL OUT 调货建议的天数和留货、调货单超时标红、"
             "总仓采购 / DETERSIVO 订货时的调货。", _obj(), transfer_settings_get),
        Tool("transfer_settings_prepare", "改调货设置：只给要改的块（no_out / no_in = 门店号列表；suggest / rules = 只放要改的键；"
             "so_transfer / ws_transfer）。返回改前 / 改后对比。" + first,
             _obj({"no_out": {"type": "array", "items": {"type": "integer"}}, "no_in": {"type": "array", "items": {"type": "integer"}},
                   "suggest": {"type": "object"}, "rules": {"type": "object"}, "so_transfer": {"type": "object"},
                   "ws_transfer": {"type": "object"}}), transfer_settings_prepare),
        Tool("transfers_sync_prepare", "和门店扫码枪同步调货单（取回拣货 / 收货、认 DDT、对上的关单、批准的单发到平台）。" + first,
             _obj(), transfers_sync_prepare),
    ]
