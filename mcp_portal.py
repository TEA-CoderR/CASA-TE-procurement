# -*- coding: utf-8 -*-
"""
MCP 工具：门店端 / 扫码枪「Ordini e arrivi」第 2 期和「Scheda prodotto」（2026-12-08）。业务在 commands.portal_* / products_publish。

- 只读：portal_receipt_photo（门店收货拍的 bolla 照片，存到临时文件夹，返回路径）、
        portal_order_bookings（订单跟踪里门店约了卸货的单）
- 两步（返回确认号，用户同意后 apply_change）：products_publish_prepare（全部商品 + 各门店库存发到预约平台，扫码枪首页扫码用）。
  门店约的卸货、门店手动加的单、收货（照片 / 板数 / 箱数 / 金额 / 收货人）在「和门店同步」时自动写进订单跟踪，不用单独调。
- 演练模式（deter_test_start）下写操作一律挡住。
"""
KIND = "portal"


def portal_receipt_photo(ctx, args):
    import os
    import tempfile
    import commands as C
    rid = int(args.get("receipt") or 0)
    if rid <= 0:
        raise RuntimeError("receipt = 门店收货的平台编号（订单跟踪收货记录里的 portal_id）")
    path = os.path.join(tempfile.gettempdir(), f"bolla_{rid}.jpg")
    res = C.portal_receipt_photo(ctx["settings"], rid, path, via="mcp")
    return {"照片": res} if res else {"照片": None, "说明": "门店端没有这张收货的照片（拒收时可以不拍）"}


def portal_order_bookings(ctx, args):
    import booking_api as BA
    import commands as C
    import order_tracking as OT
    st = C.tracking_store(ctx["settings"])
    out = []
    for r in OT.rows(st):
        bk = r.get("booking") or {}
        if not bk or not r.get("open"):
            continue
        out.append({"单号": r["id"], "供应商": r["supplier"], "门店": r["store_name"], "卸货": BA.text(bk), "谁约的": bk.get("by") or "",
                    "订单号": r.get("no") or None})
    manual = [{"单号": oid, "供应商": o.get("supplier"), "门店": OT.store_label(o), "备注": o.get("note")}
              for oid, o in st.orders.items() if o.get("portal_ext")]
    return {"约了卸货的在途单": out, "门店手动加的单": manual}


def _blocked(ctx):
    import mcp_deter as MD
    if MD.is_test(ctx):
        raise RuntimeError("演练模式不发商品信息（预约平台是真的）：先 deter_test_stop 换回正式")


def products_publish_prepare(ctx, args):
    _blocked(ctx)
    import mcp_tools as MT
    return MT._ticket(ctx, KIND, {"op": "products"}, {
        "操作": "从数据库（只读）读全部有条码的商品：名称、大类、供应商、卖价、单品特价、每家店和仓库的库存，分段发到预约平台",
        "谁看得到": "所有门店的扫码枪（首页扫码的「Scheda prodotto」）",
        "说明": "程序每天早上自动发一次；这里是马上再发一次。读不到商品就不发，不会清空平台上的"})


def apply(ctx, kind, a):
    import commands as C
    _blocked(ctx)
    if a.get("op") == "products":
        res = C.products_publish(ctx["settings"], db=ctx.get("db"), via="mcp")
        return {"结果": "发好了", "商品数": res["rows"], "段数": res["parts"], "平台上删掉的旧商品": res["removed"]}
    raise RuntimeError("不认识的操作")


def tools():
    from mcp_tools import Tool, _obj
    first = "第一步，只是准备，不会改任何东西：返回确认号；给用户看、用户同意后再 apply_change。演练模式下不能用。"
    return [
        Tool("portal_receipt_photo", "门店收货时拍的送货单（bolla）照片（只读）：receipt = 收货记录的 portal_id。存成 JPEG，返回文件路径。",
             _obj({"receipt": {"type": "integer"}}, ["receipt"]), portal_receipt_photo),
        Tool("portal_order_bookings", "门店在门店端 / 扫码枪上约了卸货的在途单（日期、上午 / 下午、谁约的）和门店手动加的单（只读）。",
             _obj(), portal_order_bookings),
        Tool("products_publish_prepare", "把全部商品（名称、价格、特价、各门店库存）马上发到预约平台，给扫码枪首页扫码的商品信息页。" + first,
             _obj(), products_publish_prepare),
    ]
