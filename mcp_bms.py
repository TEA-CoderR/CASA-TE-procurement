# -*- coding: utf-8 -*-
"""
MCP 工具：BMS 分货的修改（2026-12-11 用户选「共享记录 + 接进 MCP」；CLAUDE.md「每个新功能都要加进 MCP」）。
业务都在 bms_split.py / bms_split_notes.py / commands.bms_split_*，这里只是把参数认清楚、先给用户看、再执行。

- 只读（agent_tools 里的）：bms_split_list（到了货的 BMS 单）、bms_split_detail（一张单每个商品：商品键、分货单、到了、建议、已调拨）
- 直接做（只写这台电脑上的 Excel，不改共享数据）：bms_split_export（导出门店分货清单，导出后逐行核对）、bms_split_export_links
- 两步（改的是同步文件夹里共享的 BMS 分货记录，同事电脑都看得到）→ 返回确认号，用户同意后 apply_change，能 undo_change：
  bms_split_set_prepare（改每家店几件 / 留 BMS 几件 / 确认）、bms_split_reset_prepare（恢复程序建议）、
  bms_split_stores_prepare（凑单门店）、bms_split_plan_prepare（换分货单）、bms_split_link_prepare（疑似换条码：是 / 不是同一商品、取消关联）、
  bms_split_manual_prepare（手动分货：上传入库记录 + 分货单）、bms_split_manual_remove_prepare
- 扫码枪（2026-12-11）：bms_scanner_status（只读：每张单在 BMS 扫码枪上的情况）；两步：bms_scanner_send_prepare（核对好的单
  发到扫码枪 / 撤回）、bms_scanner_sync_prepare（取回扫码枪的事件 + 再发一次）、bms_scanner_ito_prepare（生成门店 ITO 清单，
  记「DDT 在做」，扫码枪上锁住这几家店）
- 演练模式（deter_test_start）下写操作一律挡住（BMS 分货记录是真的共享记录，没有副本）。
"""
import copy
import os
from datetime import date

KIND = "bms_split"
LINK_ACTIONS = {"same": "是同一商品（按原商品照分货单分，以后的单子这个新条码也这样认）",
                "not_same": "不是同一商品（以后不再标）", "unlink": "取消「是同一商品」"}


def _blocked(ctx):
    import mcp_deter as MD
    if MD.is_test(ctx):
        raise RuntimeError("演练模式不改 BMS 分货（分货记录是真的共享记录）：先 deter_test_stop 换回正式")


def _res(ctx):
    """读好的 BMS 分货（agent_tools 里同一份缓存）；同事在别的电脑上改过 → 套上新记录"""
    import agent_tools as AT
    import bms_split as B
    res = AT._bms(ctx)
    n = res.get("notes")
    if n is not None and n.changed():
        before = copy.deepcopy((n.manual.get("uploads"), n.manual.get("plans")))
        n.reload()
        if (n.manual.get("uploads"), n.manual.get("plans")) != before:      # 别人换了分货单 / 手动分货：要重读文件
            return AT._bms(ctx, fresh=True)
        for k, t in enumerate(res["tasks"]):
            t["order"]["stores_set"] = list(n.manual["stores"].get(str(t["id"])) or [])
            res["tasks"][k] = B.rebuild(t, res.get("ctx") or {}, n.edits, n.links)
    return res


def _task(ctx, order):
    res = _res(ctx)
    key = str(order or "").strip().upper()
    t = next((t for t in res["tasks"] if str(t["id"]).upper() == key), None) or \
        next((t for t in res["tasks"] if key and key in t["order"]["supplier"].upper()), None)
    if t is None:
        raise RuntimeError("找不到这张单（先用 bms_split_list 看单号）")
    return res, t


def _replace(ctx, t):
    res = ctx.get("bms") or {}
    for k, x in enumerate(res.get("tasks") or []):
        if x["id"] == t["id"]:
            res["tasks"][k] = t


def _line(t, item):
    """商品：商品键（bms_split_detail 的「商品键」）/ 编号 / 条码"""
    import bms_split as B
    s = str(item or "").strip()
    for f in (lambda x: x["key"] == s, lambda x: x["code"] and x["code"] == B.code_key(s),
              lambda x: x["ean"] and x["ean"] == B.ean_key(s)):
        hit = [x for x in t["lines"] if f(x)]
        if len(hit) == 1:
            return hit[0]
        if len(hit) > 1:
            raise RuntimeError(f"「{s}」对上了 {len(hit)} 个商品，用 bms_split_detail 里的商品键")
    raise RuntimeError(f"这张单没有「{s}」（用 bms_split_detail 看商品键 / 编号 / 条码）")


def _store(s):
    """门店：号 1–5 / 名字 / 缩写 / BMS"""
    import bms_split as B
    v = str(s or "").strip().upper()
    if v in ("BMS", "0", "留 BMS"):
        return "bms"
    if v in B.STORES:
        return v
    for k in B.STORES:
        if v in (B.STORE_NAMES[k].upper(), B.STORE_SHORT[k].upper(), B.STORE_NAMES[k].upper().replace(".", "")):
            return k
    raise RuntimeError(f"不认识的门店「{s}」（1–5 / FOIANO / MARLIA / S.FILIPPO / S.MARCO / S.CONCORDIO / BMS）")


def _alloc_text(x):
    import bms_split as B
    d = {B.STORE_NAMES[s]: n for s, n in x["alloc"].items() if n}
    if x["bms"]:
        d["留 BMS"] = x["bms"]
    return d


def _preview(t, what, rows, extra=None):
    out = {"单号": t["id"], "供应商": t["order"]["supplier"], "要改的": what, "明细": rows,
           "谁看得到": "记在同步文件夹的「Distribuzione BMS (programma)」，同事电脑上的 BMS 分货也跟着变；不改数据库、不改订单文件"}
    out.update(extra or {})
    return out


def _ticket(ctx, args, preview):
    import mcp_tools as MT
    p = MT._ticket(ctx, KIND, args, preview)
    p["下一步"] = (f"把上面的内容给用户看，用户在对话里明确说可以，再调用 apply_change(ticket=\"{p['确认号']}\")。"
                f"{MT.TICKET_MIN} 分钟内有效。改的是共享的 BMS 分货记录，能用 undo_change 撤销。")
    return p


# ===================================================================== 准备（第一步）
def set_prepare(ctx, args):
    """改件数 / 确认：changes = [{item, store, qty}]，confirm = [item…]"""
    import bms_split as B
    _blocked(ctx)
    _res_, t = _task(ctx, args.get("order"))
    cells, rows = [], {}
    for c in args.get("changes") or []:
        x = _line(t, c.get("item"))
        s = _store(c.get("store"))
        try:
            q = int(c.get("qty"))
        except (TypeError, ValueError):
            raise RuntimeError(f"{x['desc']}：件数要是整数（{c.get('qty')}）")
        if q < 0:
            raise RuntimeError(f"{x['desc']}：件数不能是负的")
        cells.append((x["key"], s, q))
    for it in args.get("confirm") or []:
        x = _line(t, it)
        cells.append((x["key"], "ok", True))
    if not cells:
        raise RuntimeError("没有要改的（changes 写每家店几件，confirm 写要确认的商品）")
    sim = copy.deepcopy(t)
    for k, f, v in cells:
        B.apply_edit(sim, k, f, v)
    for k, f, v in cells:
        a, b = next(x for x in t["lines"] if x["key"] == k), next(x for x in sim["lines"] if x["key"] == k)
        bad = [f2 for lv, f2 in b["flags"] if lv == B.BLOCK]
        if f == "ok" and bad:
            raise RuntimeError(f"{b['desc']}：{bad[0]}，先改好件数再确认")
        rows[k] = {"商品": b["desc"], "编号": b["code"], "条码": b["ean"], "到了": b["A"],
                   "现在": _alloc_text(a), "改成": _alloc_text(b), "确认": bool(b["acked"]),
                   "提示": [f2 for _lv, f2 in b["flags"]] or None}
    return _ticket(ctx, {"op": "set", "order": t["id"], "cells": cells},
                   _preview(t, f"{len(rows)} 个商品的分货件数 / 确认", list(rows.values()),
                            {"这张单改完": {"各店合计": {B.STORE_NAMES[s]: n for s, n in sim["per_store"].items() if n},
                                       "留 BMS": sim["bms_left"], "要人看的": sim["review"]}}))


def reset_prepare(ctx, args):
    import bms_split as B
    _blocked(ctx)
    res, t = _task(ctx, args.get("order"))
    items = [_line(t, i)["key"] for i in args.get("items") or []]
    have = (res["notes"].edits.get(str(t["id"])) or {}) if res.get("notes") else {}
    keys = [k for k in have if not items or k in items]
    if not keys:
        return {"要恢复的": 0, "说明": "这张单（这几个商品）没有手改过"}
    rows = [{"商品": x["desc"], "现在": _alloc_text(x),
             "程序建议": {B.STORE_NAMES[s]: n for s, n in x["suggested"].items() if n}} for x in t["lines"] if x["key"] in keys]
    return _ticket(ctx, {"op": "reset", "order": t["id"], "keys": items},
                   _preview(t, f"恢复程序建议：去掉 {len(keys)} 个商品手改的件数和确认", rows))


def stores_prepare(ctx, args):
    import bms_split as B
    _blocked(ctx)
    _r, t = _task(ctx, args.get("order"))
    st = sorted({_store(s) for s in args.get("stores") or []} - {"bms"})
    now = [B.STORE_NAMES.get(s, s) for s in t.get("stores") or []]
    return _ticket(ctx, {"op": "stores", "order": t["id"], "stores": st},
                   _preview(t, "凑单门店", [{"现在": now, "现在来源": t.get("stores_how"),
                                          "改成": [B.STORE_NAMES[s] for s in st] or "恢复程序自己认的",
                                          "按到货推测": [B.STORE_NAMES.get(s, s) for s in t.get("stores_guess") or []] or None}],
                            {"改完": "只按这几家店的分货单分；别的店订的商品到了算订单外商品"}))


def plan_prepare(ctx, args):
    import bms_split as B
    _blocked(ctx)
    _r, t = _task(ctx, args.get("order"))
    f = str(args.get("file") or "").strip()
    row = {"现在的分货单": t["order"].get("file"), "改成": f or "恢复程序自动找的"}
    if f:
        if not os.path.isfile(f):
            raise RuntimeError(f"找不到文件：{f}")
        pl = B.read_plan(f)
        if not pl["items"]:
            raise RuntimeError("分货单里读不到商品（要有门店页 FOIANO / MARLIA…、GRIGLIA PER TUTTI PDV，或门店名做列名的表）")
        row["新分货单商品数"] = len(pl["items"])
    return _ticket(ctx, {"op": "plan", "order": t["id"], "file": f or None},
                   _preview(t, "换分货单", [row], {"改完": "这张单按新分货单重新对单、重新分（不在同步文件夹里的文件会复制一份进去）"}))


def link_prepare(ctx, args):
    _blocked(ctx)
    _r, t = _task(ctx, args.get("order"))
    act = str(args.get("action") or "")
    if act not in LINK_ACTIONS:
        raise RuntimeError("action 只能是 " + " / ".join(LINK_ACTIONS))
    x = _line(t, args.get("item"))
    if act == "unlink":
        if not x.get("swap_in"):
            raise RuntimeError(f"{x['desc']} 没有「是同一商品」的关联")
        row = {"原商品": x["desc"], "取消的新条码": [sw.get("desc") or sw["id"] for sw in x["swap_in"]]}
    else:
        if not x.get("swap"):
            raise RuntimeError(f"{x['desc']} 没有标「疑似换条码」")
        row = {"到的": x["desc"], "编号": x["code"], "条码": x["ean"], "可能就是订的": x["swap"].get("desc"),
               "相似度": x["swap"].get("score"), "依据": x["swap"].get("why")}
    return _ticket(ctx, {"op": "link", "order": t["id"], "key": x["key"], "action": act},
                   _preview(t, LINK_ACTIONS[act], [row], {"数据库": "不改；新条码要有人在管理系统里关联（bms_split_export_links 导出清单）"}))


def manual_prepare(ctx, args):
    import bms_split as B
    _blocked(ctx)
    rc, pl = str(args.get("receipt") or "").strip(), str(args.get("plan") or "").strip()
    for f in (rc, pl):
        if not os.path.isfile(f):
            raise RuntimeError(f"找不到文件：{f}")
    a = B.read_receipt(rc, str(args.get("supplier") or ""))
    p = B.read_plan(pl)
    if not p["items"]:
        raise RuntimeError("分货单里读不到商品")
    sup = str(args.get("supplier") or "") or a["supplier"]
    tid = "m:" + os.path.splitext(os.path.basename(rc))[0]
    return _ticket(ctx, {"op": "manual", "receipt": rc, "plan": pl, "supplier": sup},
                   {"要改的": "加一张手动分货", "单号": tid, "供应商": sup, "入库记录": f"{len(a['lines'])} 行 {sum(x['qty'] for x in a['lines'])} 件",
                    "分货单": f"{len(p['items'])} 个商品", "谁看得到": "同事电脑上的 BMS 分货也会多这一张（文件不在同步文件夹里的会复制一份进去）"})


def manual_remove_prepare(ctx, args):
    _blocked(ctx)
    _r, t = _task(ctx, args.get("order"))
    if not t["order"].get("manual"):
        raise RuntimeError("这张不是手动分货（自动认出来的单不能删，可以换分货单 / 凑单门店）")
    return _ticket(ctx, {"op": "manual_remove", "order": t["id"]},
                   _preview(t, "删除这张手动分货（入库记录和分货单文件不动）", [{"入库记录": t["order"].get("receipt"), "分货单": t["order"].get("file")}]))


# ===================================================================== 执行（apply_change）/ 撤销（undo_change）
def apply(ctx, kind, a):
    import agent_tools as AT
    import bms_split as B
    import commands as C
    _blocked(ctx)
    res = _res(ctx)
    n = res.get("notes")
    op = a["op"]
    actor = ctx.get("actor") or "Claude"
    if op == "scan_sync":
        out = C.bms_scanner_sync(ctx["settings"], res["tasks"], actor=actor, via="mcp", notes=n)
        return {"结果": _sync_text(out), "关掉的单": out["closed"] or None}
    if op == "manual":
        tid = C.bms_split_manual_add(ctx["settings"], a["receipt"], a["plan"], a["supplier"], actor=actor, via="mcp", notes=n)
        AT._bms(ctx, fresh=True)
        return {"结果": f"加了手动分货 {tid}", "_undo": ("remove", tid)}
    t = next((x for x in res["tasks"] if x["id"] == a["order"]), None)
    if t is None:
        raise RuntimeError("这张单不见了（重新 bms_split_list 看）")
    if op == "set":
        old = copy.deepcopy(n.edits.get(str(t["id"])) or {})
        C.bms_split_set_cells(ctx["settings"], t, a["cells"], actor=actor, via="mcp", notes=n)
        keys = sorted({k for k, _f, _v in a["cells"]})
        return {"结果": f"改好了 {len(keys)} 个商品", "_undo": ("cells", t["id"], keys, {k: old.get(k) for k in keys})}
    if op == "reset":
        old = copy.deepcopy(n.edits.get(str(t["id"])) or {})
        k = C.bms_split_clear(ctx["settings"], t, a["keys"] or None, actor=actor, via="mcp", notes=n)
        _replace(ctx, B.rebuild(t, res.get("ctx") or {}, n.edits, n.links))
        keys = [x for x in old if not a["keys"] or x in a["keys"]]
        return {"结果": f"恢复了 {k} 个商品的程序建议", "_undo": ("cells", t["id"], keys, {x: old.get(x) for x in keys})}
    if op == "stores":
        old = list(t["order"].get("stores_set") or [])
        st = C.bms_split_set_stores(ctx["settings"], t, a["stores"], actor=actor, via="mcp", notes=n)
        t["order"]["stores_set"] = st
        nt = B.rebuild(t, res.get("ctx") or {}, n.edits, n.links)
        _replace(ctx, nt)
        return {"结果": "凑单门店：" + (" · ".join(B.STORE_NAMES[s] for s in nt["stores"]) or "恢复程序认的"),
                "_undo": ("stores", t["id"], old)}
    if op == "plan":
        old = n.manual["plans"].get(str(t["id"]))
        C.bms_split_set_plan(ctx["settings"], t, a["file"], actor=actor, via="mcp", notes=n)
        AT._bms(ctx, fresh=True)
        return {"结果": "换好分货单了，重新读了一遍" if a["file"] else "恢复了程序自动找的分货单",
                "_undo": ("plan", t["id"], n.path(old) if old else None)}
    if op == "link":
        before = copy.deepcopy(n.links)
        if a["action"] == "unlink":
            C.bms_split_unlink(ctx["settings"], t, a["key"], actor=actor, via="mcp", notes=n)
        else:
            C.bms_split_link(ctx["settings"], t, a["key"], a["action"] == "same", actor=actor, via="mcp", notes=n)
        _replace(ctx, B.rebuild(t, res.get("ctx") or {}, n.edits, n.links))
        return {"结果": LINK_ACTIONS[a["action"]], "_undo": ("links", before)}
    if op == "scan_send":
        out = C.bms_scanner_send(ctx["settings"], t, actor=actor, via="mcp", notes=n, tasks=res["tasks"])
        return {"结果": "发到 BMS 扫码枪了", "同步": _sync_text(out.get("sync")), "_undo": ("unsend", t["id"])}
    if op == "scan_unsend":
        out = C.bms_scanner_unsend(ctx["settings"], t, actor=actor, via="mcp", notes=n, tasks=res["tasks"])
        return {"结果": "从扫码枪撤回了", "同步": _sync_text(out.get("sync")), "_undo": ("send", t["id"])}
    if op == "scan_ito":
        out = C.bms_scanner_export_ito(ctx["settings"], t, a["stores"], actor=actor, via="mcp", notes=n, force=a.get("force"),
                                       tasks=res["tasks"])
        if out["not_ready"] and not out["files"]:
            raise RuntimeError("这几家店扫码枪上还没「齐了」：" + "、".join(B.STORE_NAMES[s] for s in out["not_ready"]) +
                               "（用户确认照现在的件数生成 → force=true 重新准备）")
        done = [s for s, _p in out["files"]]
        return {"结果": f"生成了 {len(done)} 张 ITO 清单", "文件": [p for _s, p in out["files"]],
                "关掉的单": out["closed"] or None, "_undo": ("unddt", t["id"], done)}
    if op == "manual_remove":
        u = next((u for u in n.manual["uploads"] if u.get("id") == t["id"]), None)
        C.bms_split_manual_remove(ctx["settings"], t["id"], actor=actor, via="mcp", notes=n)
        res["tasks"] = [x for x in res["tasks"] if x["id"] != t["id"]]
        return {"结果": f"删了手动分货 {t['id']}", "_undo": ("upload", u)}
    raise RuntimeError(op)


def undo(ctx, step):
    """apply 返回的「撤销」→ 改回去（也是往共享记录后面加一条，不删别人的记录）"""
    import agent_tools as AT
    import bms_split as B
    _blocked(ctx)
    res = _res(ctx)
    n = res["notes"]
    k = step[0]
    if k == "cells":
        _k, tid, keys, old = step
        n.clear(tid, keys)
        cells = [(key, f, v) for key, d in old.items() if d for f, v in d.items() if f not in ("by", "at")]
        n.set_cells(tid, cells)
    elif k == "stores":
        n.set_stores(step[1], step[2])
    elif k == "plan":
        n.set_plan(step[1], step[2])
    elif k == "links":
        before = step[1]
        now = n.links
        for lid in set(now["yes"]) - set(before["yes"]):
            n.unlink([lid])
        for lid, rec in before["yes"].items():
            if now["yes"].get(lid) != rec:
                n.link(lid, rec, True)
        for key in set(now["no"]) - set(before["no"]):
            n._do([{"e": "unno", "key": key}])
    elif k in ("unsend", "send"):
        t = next((x for x in res["tasks"] if x["id"] == step[1]), None)
        import commands as C
        f = C.bms_scanner_unsend if k == "unsend" else C.bms_scanner_send
        f(ctx["settings"], t or {"id": step[1]}, actor=ctx.get("actor") or "Claude", via="mcp", notes=n,
          tasks=res["tasks"] if t else None)
        return {"结果": "撤销了（扫码枪上也改回去了）"}
    elif k == "unddt":
        import commands as C
        C.bms_scanner_unddt(ctx["settings"], {"id": step[1]}, step[2], actor=ctx.get("actor") or "Claude", via="mcp", notes=n)
        return {"结果": "撤销了：这几家店扫码枪上又能改了（已经生成的 Excel 文件留着，没导入 ITO 的话删掉就好）"}
    elif k == "remove":
        n.remove_upload(step[1])
    elif k == "upload":
        u = step[1]
        if u:
            n._do([{"e": "upload", "id": u["id"], "receipt": u["receipt"], "plan": u["plan"], "supplier": u.get("supplier") or ""}])
    AT._bms(ctx, fresh=k in ("plan", "remove", "upload"))
    if k not in ("plan", "remove", "upload"):
        r = ctx["bms"]
        for i, t in enumerate(r["tasks"]):
            t["order"]["stores_set"] = list(n.manual["stores"].get(str(t["id"])) or [])
            r["tasks"][i] = B.rebuild(t, r.get("ctx") or {}, n.edits, n.links)
    return {"结果": "撤销了（同事电脑上也改回去了）"}


# ===================================================================== 扫码枪（2026-12-11）
def _sync_text(out):
    if not out:
        return "这次没和平台同步（下次同步再发）"
    return f"取回 {out['events']} 条；平台：{out.get('sent')}"


def scanner_status(ctx, args):
    """只读：发到扫码枪的单、每家店放好了多少 / 齐了 / 清单生成了、扫码枪上问的问题"""
    import bms_scanner as BS
    import bms_split as B
    res = _res(ctx)
    n = res.get("notes")
    rows = []
    for t in res["tasks"]:
        if args.get("order") and str(t["id"]).upper() != str(args["order"]).upper() and \
                str(args["order"]).upper() not in t["order"]["supplier"].upper():
            continue
        st = BS.state_of(n, t["id"])
        if not st["sent"] and not args.get("order"):
            continue
        rows.append({"单号": t["id"], "供应商": t["order"]["supplier"], "情况": BS.status_text(t, n) or "没发到扫码枪",
                     "能发吗": BS.send_problems(t) or "可以" if not st["sent"] else None,
                     "门店": {B.STORE_NAMES[s]: {"件数": p["pieces"], "还差几个商品": p["todo"], "齐了": bool(p["ready"]),
                                                 "清单生成了": p["ddt"]} for s, p in BS.progress(t, n).items()},
                     "扫码枪上问的": [f"{q['by']}：{q['text']}" for q in st["notes"][-5:]] or None})
    return {"单": rows, "说明": "扫码枪上改的件数已经算进分货里（bms_split_detail 看，「人工记录」写着谁改的）；"
                               "要取回最新的先 bms_scanner_sync_prepare"}


def scanner_send_prepare(ctx, args):
    import bms_scanner as BS
    import bms_split as B
    _blocked(ctx)
    _r, t = _task(ctx, args.get("order"))
    n = _r.get("notes")
    if args.get("withdraw"):
        return _ticket(ctx, {"op": "scan_unsend", "order": t["id"]},
                       _preview(t, "从 BMS 扫码枪撤回（扫码枪上打的勾留着）", [], {"谁看得到": "BMS 扫码枪上这张单消失；同步文件夹里记一条"}))
    bad = BS.send_problems(t)
    if bad:
        raise RuntimeError("这张单还不能发到扫码枪：" + "；".join(bad))
    if BS.is_open(n, t["id"]):
        raise RuntimeError("已经在扫码枪上了")
    BS.split_out(t, n)
    return _ticket(ctx, {"op": "scan_send", "order": t["id"]}, _preview(
        t, "发到 BMS 扫码枪", [{"商品": x["desc"], "分配": _alloc_text(x)} for x in t["lines"] if BS.have(x) > 0][:40],
        {"各店合计": {B.STORE_NAMES[s]: k for s, k in t["per_store"].items() if k},
         "谁看得到": "BMS 扫码枪上马上出现这张单（预约平台）；扫码枪上改的件数直接算数；记在同步文件夹，同事电脑也看得到"}))


def scanner_sync_prepare(ctx, args):
    _blocked(ctx)
    res = _res(ctx)
    import bms_scanner as BS
    n = res.get("notes")
    open_ = [t["order"]["supplier"] for t in res["tasks"] if BS.is_open(n, t["id"])]
    return _ticket(ctx, {"op": "scan_sync", "order": None}, {
        "要改的": "和 BMS 扫码枪同步：取回扫码枪上放好的 / 改的件数 / 齐了的店（记进同步文件夹的分货记录），发出去的单再发一次",
        "在扫码枪上的单": open_ or None, "谁看得到": "同事电脑上的 BMS 分货跟着变；BMS 扫码枪上的单跟着变"})


def scanner_ito_prepare(ctx, args):
    import bms_scanner as BS
    import bms_split as B
    _blocked(ctx)
    _r, t = _task(ctx, args.get("order"))
    n = _r.get("notes")
    prog = BS.progress(t, n)
    stores = [_store(s) for s in args.get("stores") or ()] or [s for s, p in prog.items() if p["ready"] and not p["ddt"]]
    stores = [s for s in stores if s != "bms"]
    if not stores:
        raise RuntimeError("没有要生成的店（扫码枪上还没有「齐了」的店；要照现在的件数生成就写 stores）")
    st = BS.state_of(n, t["id"])
    not_ready = [s for s in stores if st["sent"] and not prog.get(s, {}).get("ready")]
    if not_ready and not args.get("force"):
        raise RuntimeError("这几家店扫码枪上还没「齐了」：" + "、".join(B.STORE_NAMES[s] for s in not_ready) +
                           "（先问用户；用户同意照现在的件数生成就加 force=true）")
    rows = [{"门店": B.STORE_NAMES[s], "商品": prog.get(s, {}).get("products"), "件数": prog.get(s, {}).get("pieces")} for s in stores]
    return _ticket(ctx, {"op": "scan_ito", "order": t["id"], "stores": stores, "force": bool(args.get("force"))}, _preview(
        t, "生成门店 ITO 清单（一店一个 Excel，导入 ITO 做 DDT）", rows,
        {"放哪": BS.ito_folder(ctx["settings"]), "谁看得到": "清单放同步文件夹；扫码枪上这几家店锁住不能再改；每家店都生成了这张单就关掉"}))


# ===================================================================== 直接做（只写本机 Excel）
def _out_path(ctx, args, name):
    p = str(args.get("path") or "").strip()
    if p:
        return p
    cfg = ctx["settings"].get("bms_split") or {}
    d = cfg.get("export_dir") or os.path.join(os.path.expanduser("~"), "Downloads")
    if not os.path.isdir(d):
        d = os.path.expanduser("~")
    return os.path.join(d, name)


def export(ctx, args):
    import bms_split as B
    import commands as C
    _r, t = _task(ctx, args.get("order"))
    name = f"Distribuzione_BMS_{B.safe_name(t['order']['supplier'])}_{(t['first_arrival'] or date.today()):%d%m}.xlsx"
    path = _out_path(ctx, args, name)
    C.bms_split_export(ctx["settings"], t, path, actor=ctx.get("actor") or "Claude", via="mcp")
    return {"导出了": path, "核对": "逐行和程序的分配核对过，对得上", "要人看的还没处理": t["review"] or None,
            "说明": "只写了这台电脑上的 Excel（意大利文，给门店），没改共享记录"}


def export_links(ctx, args):
    import commands as C
    res = _res(ctx)
    if not res["notes"].links["yes"]:
        return {"导出了": None, "说明": "还没有确认过「是同一商品」的换条码"}
    path = _out_path(ctx, args, f"Nuovi_EAN_BMS_{date.today():%d%m}.xlsx")
    n = C.bms_split_export_links(ctx["settings"], path, actor=ctx.get("actor") or "Claude", via="mcp", notes=res["notes"])
    return {"导出了": path, "几条": n, "说明": "给负责录数据的人在管理系统里关联新条码（程序不写数据库）"}


def tools():
    from mcp_tools import Tool, _obj
    first = ("第一步，只是准备，不会改任何东西：返回改前 / 改后和一个确认号；给用户看、用户同意后再 apply_change（能 undo_change）。"
             "改的是同步文件夹里共享的 BMS 分货记录，同事电脑都看得到。演练模式下不能用。")
    order = {"type": "string", "description": "单号（bms_split_list 的「单号」），也可以写供应商名"}
    item = {"type": "string", "description": "商品：bms_split_detail 的「商品键」，或编号 / 条码"}
    return [
        Tool("bms_split_set_prepare", "BMS 分货改件数 / 确认：changes = [{item, store, qty}]（store = 1–5 / FOIANO… / BMS（留 BMS 几件），"
             "qty = 这家店分几件）；confirm = [item…]（确认这几个商品，各店合计要等于到货）。返回每个商品改前 / 改后、这张单改完各店合计。" + first,
             _obj({"order": order, "changes": {"type": "array", "items": {"type": "object", "properties": {
                 "item": item, "store": {"type": "string"}, "qty": {"type": "integer"}}}},
                   "confirm": {"type": "array", "items": {"type": "string"}}}, ["order"]), set_prepare),
        Tool("bms_split_reset_prepare", "BMS 分货恢复程序建议：去掉这张单（items 给了就只这几个商品）手改的件数和确认。" + first,
             _obj({"order": order, "items": {"type": "array", "items": {"type": "string"}}}, ["order"]), reset_prepare),
        Tool("bms_split_stores_prepare", "BMS 分货指定凑单门店（这张 BMS 单是哪几家店凑的，例如 GLOBO 是 S.FILIPPO / S.MARCO / S.CONCORDIO）："
             "stores = 门店列表，空列表 = 恢复程序自己认的。只按这几家店的分货单分。" + first,
             _obj({"order": order, "stores": {"type": "array", "items": {"type": "string"}}}, ["order", "stores"]), stores_prepare),
        Tool("bms_split_plan_prepare", "BMS 分货换分货单（程序自动找的订单文件不对时）：file = 订单文件路径；不给 = 恢复自动找的。" + first,
             _obj({"order": order, "file": {"type": "string"}}, ["order"]), plan_prepare),
        Tool("bms_split_link_prepare", "BMS 分货疑似换条码：action = same（是同一商品：按原商品照分货单分，以后也这样认）/ "
             "not_same（不是，以后不再标）/ unlink（取消「是同一商品」）。item = 标着疑似换条码的那一行（unlink 用原商品那一行）。" + first,
             _obj({"order": order, "item": item, "action": {"type": "string", "enum": list(LINK_ACTIONS)}}, ["order", "item", "action"]),
             link_prepare),
        Tool("bms_split_manual_prepare", "BMS 手动分货（程序对不上入库记录 / 分货单时）：receipt = 入库记录 Excel（CARICO 模板：商品编号 / 条码 / "
             "数量…），plan = 分货单（订单文件），supplier = 供应商名（不给按文件名猜）。" + first,
             _obj({"receipt": {"type": "string"}, "plan": {"type": "string"}, "supplier": {"type": "string"}}, ["receipt", "plan"]),
             manual_prepare),
        Tool("bms_split_manual_remove_prepare", "删除一张手动分货（只删记录，文件不动）。" + first, _obj({"order": order}, ["order"]),
             manual_remove_prepare),
        Tool("bms_scanner_status", "只读：BMS 扫码枪分货的情况：发到扫码枪的单、每家店放好了多少 / 齐了 / ITO 清单生成了、扫码枪上问办公室的话；"
             "给 order 也看没发的单能不能发。", _obj({"order": order}), scanner_status),
        Tool("bms_scanner_send_prepare", "把核对好的 BMS 单发到 BMS 扫码枪（仓库扫一件看到每家店几件，放好打勾，件数不对在扫码枪上直接改）；"
             "withdraw=true = 从扫码枪撤回。有红字 / 没确认的 / 凑单门店没确认的不能发。" + first,
             _obj({"order": order, "withdraw": {"type": "boolean"}}, ["order"]), scanner_send_prepare),
        Tool("bms_scanner_sync_prepare", "和 BMS 扫码枪同步一次：取回扫码枪上放好的 / 改的件数 / 齐了的店（记进共享记录），发出去的单再发一次。" + first,
             _obj({}), scanner_sync_prepare),
        Tool("bms_scanner_ito_prepare", "生成门店 ITO 清单（一店一个 Excel，门店调货导出 DDT 同一个格式，库存是 BMS 的，导入 ITO 做 DDT）："
             "stores 不给 = 扫码枪上齐了、还没生成的店；没齐的店要用户同意后 force=true。写好逐行核对；生成后扫码枪上这几家店锁住，"
             "每家店都生成了这张单就关掉。" + first,
             _obj({"order": order, "stores": {"type": "array", "items": {"type": "string"}}, "force": {"type": "boolean"}}, ["order"]),
             scanner_ito_prepare),
        Tool("bms_split_export", "导出一张单的门店分货清单（意大利文 Excel，给门店）：导出后逐行和程序的分配核对，对不上删掉文件报错；"
             "有红字（件数明显不对）的不导出。path 不给 = 上次导出的文件夹 / 下载。只写这台电脑上的文件，不改共享记录。",
             _obj({"order": order, "path": {"type": "string"}}, ["order"]), export),
        Tool("bms_split_export_links", "导出确认过「是同一商品」的新条码（Excel，给录数据的人在管理系统里关联）。只写这台电脑上的文件。",
             _obj({"path": {"type": "string"}}), export_links),
    ]
