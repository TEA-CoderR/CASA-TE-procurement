# -*- coding: utf-8 -*-
"""
MCP 工具：扫码枪账号（2026-12-12 用户要「管理设备」：一台扫码枪在各门店和 BMS 之间切换；「每次新功能都要加进 MCP」）。
业务在 commands.scanner_device_* / scanner_catalog（账号存在预约平台）。

- 只读：scanner_devices（全部扫码枪：类型、门店 / 管理设备现在在哪家店、可以切换到、状态、最后在线）、
  scanner_switches（一台管理设备的切换记录）
- 会改平台账号的两步：scanner_device_add_prepare（新增门店扫码枪 / 管理设备，返回配对码）、scanner_device_set_prepare
  （改名 / 换门店 / 改可以切换到的门店）、scanner_device_off_prepare（停用 / 启用）→ 确认号，用户同意后 apply_change。
- 演练模式（deter_test_start）下写操作一律挡住（账号是真的，没有副本）。
"""
KIND = "scanner"


def _blocked(ctx):
    import mcp_deter as MD
    if MD.is_test(ctx):
        raise RuntimeError("演练模式不改扫码枪账号（账号在预约平台上，是真的）：先 deter_test_stop 换回正式")


def _tk(ctx, a, preview):
    from mcp_tools import _ticket, TICKET_MIN
    out = _ticket(ctx, KIND, a, preview)
    out["下一步"] = (f"把上面的内容给用户看，用户在对话里明确说可以，再调用 apply_change(ticket=\"{out['确认号']}\")。"
                  f"{TICKET_MIN} 分钟内有效。改的是预约平台上的扫码枪账号，采购部和门店都看得到。")
    return out


def _when(iso):
    return str(iso or "")[:16].replace("T", " ") or None


def _row(d):
    import scanner_catalog as SC
    man = SC.is_manager(d)
    st = "已停用" if not d.get("active") else ("已配对" if d.get("paired") else f"等待配对（{_when(d.get('pairExpiresAt'))} 前）")
    return {"编号": d.get("id"), "名称": d.get("name"), "类型": "管理设备" if man else "门店扫码枪",
            "门店": (("现在在 " + SC.where_text(d)) if SC.where_text(d) else "还没选门店") if man else SC.where_text(d),
            "切换过来的时间": _when(d.get("currentSince")) if man else None,
            "可以切换到": SC.stores_text(d.get("stores")) if man else None,
            "状态": st, "最后在线": _when(d.get("lastSeenAt"))}


def _find(ctx, device_id):
    import scanner_catalog as SC
    devs, _cat = SC.devices(ctx["settings"])
    d = next((x for x in devs if str(x.get("id")) == str(device_id)), None)
    if d is None:
        raise RuntimeError("没有这台扫码枪（编号看 scanner_devices）")
    return d


def _codes(stores):
    """["MARLIA", "BMS", 3] → [2, 0, 3]"""
    import scanner_catalog as SC
    names = {v.upper(): k for k, v in SC.OTHER_NAMES.items()}
    out = []
    for s in stores or []:
        t = str(s).strip().upper()
        c = int(t) if t.isdigit() else names.get(t, names.get(t.replace("SAN ", "S.")))
        if c is None or c not in SC.MANAGER_CODES:
            raise RuntimeError(f"不认识的门店：{s}（写 FOIANO / MARLIA / S.FILIPPO / S.MARCO / S.CONCORDIO / BMS 或门店号）")
        if c not in out:
            out.append(c)
    return sorted(out, key=SC.MANAGER_CODES.index)          # 门店在前、BMS 最后（和程序里一样）


def _store_arg(store):
    """一家店 → 平台的写法（"1"–"5" / "BMS"）"""
    c = _codes([store])[0]
    return "BMS" if c == 0 else str(c)


def scanner_devices(ctx, args):
    import scanner_catalog as SC
    devs, cat = SC.devices(ctx["settings"])
    rows = [_row(d) for d in SC.sort_devices(devs)]
    return {"共": len(rows), "管理设备": sum(1 for d in devs if SC.is_manager(d)), "扫码枪": rows,
            "目录": ({"发布": _when(cat.get("createdAt")), "商品数": cat.get("itemCount"), "谁发布": cat.get("createdBy")} if cat else None)}


def scanner_switches(ctx, args):
    import scanner_catalog as SC
    d = _find(ctx, args.get("id"))
    if not SC.is_manager(d):
        return {"扫码枪": d.get("name"), "说明": "门店扫码枪只在一家店用，没有切换记录"}
    rows = SC.switches(ctx["settings"], d["id"])
    lim = int(args.get("limit") or 100)
    return {"扫码枪": d.get("name"), "现在在": SC.where_text(d) or "还没选门店", "共": len(rows),
            "切换记录": [{"时间": _when(r.get("at")), "从": SC.store_label(r["from"]) if r.get("from") is not None else "（配对后第一次选）",
                      "到": SC.store_label(r.get("to"))} for r in rows[:lim]]}


def scanner_device_add_prepare(ctx, args):
    import scanner_catalog as SC
    _blocked(ctx)
    kind = "manager" if str(args.get("kind") or "store") == "manager" else "store"
    name = str(args.get("name") or "").strip()
    if not name:
        raise RuntimeError("要写名称（门店扫码枪例如 TC22 FOIANO 1；管理设备写使用人，例如 Gestione · Luca——门店看得到）")
    if kind == "manager":
        codes = _codes(args.get("stores")) if args.get("stores") else list(SC.MANAGER_CODES)
        if not codes:
            raise RuntimeError("管理设备至少要能切换到一家门店")
        a = {"name": name, "kind": kind, "stores": codes}
        what = {"新增": "管理设备", "名称": name, "可以切换到": SC.stores_text(codes)}
    else:
        if args.get("store") in (None, ""):
            raise RuntimeError("门店扫码枪要写 store（哪家店 / BMS）")
        a = {"name": name, "kind": kind, "store": _store_arg(args.get("store"))}
        what = {"新增": "门店扫码枪", "名称": name, "门店": SC.store_label(0 if a["store"] == "BMS" else int(a["store"]))}
    out = _tk(ctx, dict(a, op="add"), dict(what, 改完会怎样="预约平台上多一个扫码枪账号，给出一个配对码（7 天有效、只能用一次），"
                                                                "在扫码枪上输入就配好；在哪家店做的事算哪家店，记录写这个名称",
                                                     怎么撤销="scanner_device_off_prepare 停用（马上不能用），再在程序里删除"))
    return out


def scanner_device_set_prepare(ctx, args):
    import scanner_catalog as SC
    _blocked(ctx)
    d = _find(ctx, args.get("id"))
    a = {"op": "set", "id": d["id"]}
    before, after = {}, {}
    if args.get("name"):
        a["name"] = str(args["name"]).strip()
        before["名称"], after["名称"] = d.get("name"), a["name"]
    if SC.is_manager(d):
        if args.get("stores") is not None:
            a["stores"] = _codes(args.get("stores"))
            if not a["stores"]:
                raise RuntimeError("管理设备至少要能切换到一家门店")
            before["可以切换到"], after["可以切换到"] = SC.stores_text(d.get("stores")), SC.stores_text(a["stores"])
    elif args.get("store") not in (None, ""):
        a["store"] = _store_arg(args["store"])
        before["门店"], after["门店"] = SC.where_text(d), SC.store_label(0 if a["store"] == "BMS" else int(a["store"]))
    if not after:
        raise RuntimeError("没有要改的（name；门店扫码枪 store；管理设备 stores）")
    note = "不用重新配对。" + ("管理设备现在在的店不在新范围里的话，扫码枪上要重新选门店。" if "stores" in a else "")
    return _tk(ctx, a, {"扫码枪": d.get("name"), "改前": before, "改后": after, "注意": note,
                                  "怎么撤销": "再 scanner_device_set_prepare 改回去"})


def scanner_device_off_prepare(ctx, args):
    _blocked(ctx)
    d = _find(ctx, args.get("id"))
    on = bool(args.get("active", False))
    return _tk(ctx, {"op": "on" if on else "off", "id": d["id"]}, {
        "扫码枪": d.get("name"), "改成": "启用" if on else "停用",
        "改完会怎样": "可以重新配对" if on else "这台扫码枪马上不能用，没发出去的改动留在它上面；要再用得重新配对",
        "怎么撤销": "scanner_device_off_prepare active=true，再在程序里点「重新配对」" if not on else "再停用"})


def apply(ctx, kind, a):
    import commands as C
    import scanner_catalog as SC
    _blocked(ctx)
    st = ctx["settings"]
    who = ctx.get("actor") or "Claude"
    if a["op"] == "add":
        dev, code = C.scanner_device_add(st, a["name"], a["kind"], a.get("store"), a.get("stores"), actor=who, via="mcp")
        return {"结果": f"新增好了：{dev.get('name')}", "配对码": SC.pretty_code(code),
                "下一步": f"扫码枪上打开 CASA&TE Scanner，输入配对码 → Collega（{_when(dev.get('pairExpiresAt'))} 前有效、只能用一次）"}
    if a["op"] == "set":
        dev = C.scanner_device_set(st, a["id"], a.get("name"), a.get("store"), a.get("stores"), actor=who, via="mcp")
        return {"结果": "改好了", "现在": _row(dev)}
    dev = C.scanner_device_off(st, a["id"], a["op"] == "on", actor=who, via="mcp")
    return {"结果": "启用了" if a["op"] == "on" else "停用了，这台扫码枪马上不能用", "现在": _row(dev)}


def tools():
    from mcp_tools import Tool, _obj
    first = "第一步，只是准备，不会改任何东西：返回要做什么和确认号；给用户看、用户同意后再 apply_change。演练模式下不能用。"
    stores = {"type": "array", "items": {"type": "string"}, "description": "门店名或门店号，BMS = 0"}
    return [
        Tool("scanner_devices", "全部扫码枪账号（只读）：编号、名称、类型（门店扫码枪 / 管理设备）、门店（管理设备 = 现在在哪家店）、"
             "可以切换到、状态（已配对 / 等待配对 / 已停用）、最后在线；还有最新目录。", _obj(), scanner_devices),
        Tool("scanner_switches", "一台管理设备的切换记录（只读）：什么时候从哪家店切到哪家店（新的在前）。",
             _obj({"id": {"type": "integer"}, "limit": {"type": "integer"}}, ["id"]), scanner_switches),
        Tool("scanner_device_add_prepare", "新增扫码枪账号：kind = store（门店扫码枪，store = 哪家店或 BMS）/ manager（管理设备，"
             "stores = 可以切换到的，不给 = 全部 5 家店 + BMS）；name = 名称（管理设备写使用人，门店看得到）。用户同意后返回配对码。" + first,
             _obj({"name": {"type": "string"}, "kind": {"type": "string", "enum": ["store", "manager"]},
                   "store": {"type": "string"}, "stores": stores}, ["name"]), scanner_device_add_prepare),
        Tool("scanner_device_set_prepare", "改扫码枪账号：name = 新名称；门店扫码枪 store = 换门店；管理设备 stores = 新的可以切换到。"
             "不用重新配对。" + first,
             _obj({"id": {"type": "integer"}, "name": {"type": "string"}, "store": {"type": "string"}, "stores": stores}, ["id"]),
             scanner_device_set_prepare),
        Tool("scanner_device_off_prepare", "停用（active=false，默认：马上不能用）/ 启用（active=true）一台扫码枪。" + first,
             _obj({"id": {"type": "integer"}, "active": {"type": "boolean"}}, ["id"]), scanner_device_off_prepare),
    ]
