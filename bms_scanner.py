# -*- coding: utf-8 -*-
"""
BMS 分货上扫码枪（2026-12-11 用户：「1 可以，2 在扫码枪上要可以直接改，不然一件事要做两次。3 DDT 是我们这边生成几张
对应的门店清单文件，然后导入 ITO 这个 ERP 去做 DDT 文件。分货过程一定要清晰明了，简单高效」）。

一张单的流程：
  ① 办公室在「BMS 分货」里核对好（没有要看的、没有红字）→「发到扫码枪」（send）
  ② 同步：发出去的单整份发到平台（PUT /api/erp/bms-splits，和门店调货一样是快照）；BMS 扫码枪扫一件 → 看到每家店几件 →
     放好打勾；件数不对在扫码枪上直接改（马上算数，办公室不用再改一次）；一家店的都放好了点「齐了」
  ③ 同步取回扫码枪的事件（GET /api/erp/bms-split-events）→ 记进共享记录（bms_split_notes：改件数变成人工修改，
     by 写扫码枪上的名字 +「（扫码枪）」）
  ④「生成 ITO 清单」：齐了的店一店一个 Excel（门店调货导出 DDT 同一个格式 transfer_flow.DDT_HEAD，库存是 BMS 的 G0），
     导入 ITO 做 DDT；生成了的店记 ddt（扫码枪上这家店就锁住不能再改）。每家店都生成了 → 这张单关掉（扫码枪上消失）

数量合理性（CLAUDE.md）：发之前这张单不能有红字 / 没确认的提示；每行 各店 + 留 BMS = 到了（扫码枪点了就按点到的）；
清单写好以后逐行和程序的分配核对，对不上就删掉文件不算生成。数据库只读。不 import PySide6。
"""
import os
import re
from datetime import date

import bms_split as B

STORES = B.STORES


class ScannerError(RuntimeError):
    pass


def cfg(settings):
    return (settings or {}).setdefault("bms_scanner", {})


# ===================================================================== 状态
def state_of(notes, tid):
    """一张单在扫码枪上的情况 → {sent, closed, placed, ready, ddt, notes}（没发过 sent = None）"""
    return notes.scan_of(tid)


def is_open(notes, tid):
    st = state_of(notes, tid)
    return bool(st["sent"]) and not st["closed"]


def stores_of(t):
    """这张单要送的店（凑单门店 + 分到了件数的店）"""
    out = {str(s) for s in t.get("stores") or ()}
    for x in t["lines"]:
        out |= {s for s, n in x["alloc"].items() if n}
    return sorted(s for s in out if s in STORES)


def have(x):
    return x["A"] if x.get("counted") is None else int(x["counted"])


def progress(t, notes):
    """→ {门店号: {"pieces", "products", "todo", "ready", "ddt"}}（扫码枪上放好了多少）"""
    st = state_of(notes, t["id"])
    out = {}
    for s in stores_of(t):
        mine = [x for x in t["lines"] if x["alloc"].get(s)]
        out[s] = {"pieces": sum(x["alloc"][s] for x in mine), "products": len(mine),
                  "todo": sum(1 for x in mine if s not in (st["placed"].get(x["key"]) or ())),
                  "ready": st["ready"].get(s), "ddt": st["ddt"].get(s)}
    return out


def status_text(t, notes):
    """列表 / 标题用的一句：「扫码枪：FI 齐了 · SM 还差 3 个商品」；没发 → 空"""
    st = state_of(notes, t["id"])
    if not st["sent"]:
        return ""
    if st["closed"]:
        return "扫码枪：分完了"
    parts = []
    for s, p in progress(t, notes).items():
        n = B.STORE_SHORT.get(s, s)
        if p["ddt"]:
            parts.append(f"{n} DDT")
        elif p["ready"]:
            parts.append(f"{n} 齐了")
        elif p["todo"] < p["products"]:
            parts.append(f"{n} 差 {p['todo']}")
    return "扫码枪：" + (" · ".join(parts) if parts else "还没开始")


# ===================================================================== ① 发之前核对
def send_problems(t):
    """这张单能不能发到扫码枪 → 说明列表（空 = 可以）"""
    out = []
    if not t.get("has_plan"):
        out.append("找不到分货单")
    if t.get("stores_guess"):
        out.append("凑单门店要先确认（点「凑单门店」）")
    blocks = [x for x in t["lines"] if B.level(x) == B.BLOCK]
    review = [x for x in t["lines"] if B.level(x) == B.CHECK]
    if blocks:
        out.append(f"{len(blocks)} 个商品有红字（{blocks[0]['desc']}…）")
    if review:
        out.append(f"{len(review)} 个商品还没确认（{review[0]['desc']}…）")
    if not any(have(x) > 0 for x in t["lines"]):
        out.append("这张单一件都没到")
    if not t.get("sure", True):
        out.append("对单没把握，先核对是不是这张单")
    return out


# ===================================================================== ② 发到平台
def line_out(x):
    alloc = {s: int(n) for s, n in x["alloc"].items() if s in STORES and int(n or 0) > 0}
    return {"key": x["key"], "ean": x.get("ean") or "", "code": x.get("code") or "", "name": (x.get("desc") or "")[:200],
            "pack": int(x.get("pack") or 0), "arrived": int(x["A"]), "counted": x.get("counted"),
            "alloc": alloc, "bms": int(x["bms"]), "by": str(x.get("by") or "")[:40]}


def split_out(t, notes):
    st = state_of(notes, t["id"])
    o = t["order"]
    lines = [line_out(x) for x in t["lines"] if have(x) > 0]
    for ln, x in zip(lines, [x for x in t["lines"] if have(x) > 0]):
        if sum(ln["alloc"].values()) + ln["bms"] != have(x) or ln["bms"] < 0:
            raise ScannerError(f"{o.get('supplier')}「{x.get('desc')}」：各店 + 留 BMS ≠ 到了的件数，先在「BMS 分货」里改好")
    stores = sorted(set(stores_of(t)) | {s for ln in lines for s in ln["alloc"]})
    first = t.get("first_arrival")
    return {"extId": str(t["id"]), "supplier": str(o.get("supplier") or "")[:120],
            "orderDate": o["date"].isoformat() if hasattr(o.get("date"), "isoformat") else None,
            "arrivedOn": first.isoformat() if hasattr(first, "isoformat") else None,
            "note": None, "stores": stores, "ddt": dict(st["ddt"]),
            "sentBy": str((st["sent"] or {}).get("by") or "")[:40] or None, "lines": lines}


def snapshot(tasks, notes):
    """发出去、还没分完的单 → 平台格式。发出去的单这次没读到（数据库 / 订单跟踪没读全）→ 不发（发了平台会把它取消）"""
    by_id = {str(t["id"]): t for t in tasks}
    out, missing = [], []
    for tid, st in notes.scan["tasks"].items():
        if not st["sent"] or st["closed"]:
            continue
        t = by_id.get(tid)
        if t is None:
            missing.append(tid)
            continue
        out.append(split_out(t, notes))
    if missing:
        raise ScannerError(f"发到扫码枪的单这次有 {len(missing)} 张没读到（{missing[0]}），先「刷新」读全了再同步；"
                           "没读到就发，扫码枪上的单会被取消")
    return out


def push(settings, splits, seen, session=None, any_sent=False):
    import booking_api as BA
    return BA._call(settings, "PUT", "/api/erp/bms-splits",
                    body={"seen": int(seen or 0), "splits": splits, "allowEmpty": not splits and any_sent},
                    session=session)


def pull(settings, after, session=None):
    """平台上扫码枪的事件（after 以后的，全部）→ (事件, 新的 cursor)"""
    import booking_api as BA
    out, cur = [], int(after or 0)
    for _ in range(50):
        data = BA._call(settings, "GET", "/api/erp/bms-split-events", params={"after": cur}, session=session)
        evs = data.get("events") or []
        out += evs
        nxt = int(data.get("next") or cur)
        if not evs or nxt <= cur:
            break
        cur = nxt
    return out, cur


def apply_to_tasks(tasks, notes):
    """取回的改件数套到已经算好的单上（不用重读数据库）：照共享记录里扫码枪改的格子重算这几行"""
    for t in tasks:
        ed = notes.edits.get(str(t["id"])) or {}
        hit = False
        for x in t["lines"]:
            e = ed.get(x["key"]) or {}
            if "cnt" not in e:
                continue
            for s in STORES:
                if s in e:
                    x["alloc"][s] = int(e[s])
            x["alloc"] = {s: n for s, n in x["alloc"].items() if n or s in x["planned"]}
            x["bms"] = int(e.get("bms", x["bms"]))
            x["counted"] = int(e["cnt"]) if int(e["cnt"]) != int(x["A"]) else None
            x["by"], x["edited"], x["acked"] = e.get("by") or x.get("by"), True, bool(e.get("ok"))
            x["flags"] = B.checks(x)
            hit = True
        if hit:
            B.finish(t)
    return tasks


def auto_close(tasks, notes):
    """每家店都生成了 ITO 清单的单 → 关掉（扫码枪上消失）→ 关了的单号"""
    out = []
    for t in tasks:
        st = state_of(notes, t["id"])
        if st["sent"] and not st["closed"]:
            ss = stores_of(t)
            if ss and all(st["ddt"].get(s) for s in ss):
                notes.close(t["id"], why="每家店都生成了 ITO 清单")
                out.append(str(t["id"]))
    return out


def sync(settings, notes, tasks, session=None, publish=True):
    """
    和 BMS 扫码枪同步一次：① 取回扫码枪的事件记进共享记录 ② 改的件数套到 tasks 上 ③ 都生成了清单的单关掉
    ④ 发出去的单整份发到平台。cursor 记在 settings["bms_scanner"]["cursor"]（调用的人存设置）。
    → {"events", "closed", "sent"}
    """
    if not getattr(notes, "shared", False):
        raise ScannerError("扫码枪分货要先在设置里选订单跟踪文件夹（记录放同步文件夹，几台电脑都看得到）")
    c = cfg(settings)
    notes.reload()
    evs, nxt = pull(settings, c.get("cursor") or 0, session=session)
    n = notes.add_scan(evs)
    c["cursor"] = int(nxt or 0)
    apply_to_tasks(tasks, notes)
    closed = auto_close(tasks, notes)
    sent = None
    if publish:
        splits = snapshot(tasks, notes)
        # 一张都没有也发（撤回 / 分完了，平台上要关掉）只在记录里确实发过单的时候；什么都没发过就不碰平台
        any_sent = bool(notes.scan["tasks"])
        if splits or any_sent:
            sent = push(settings, splits, c["cursor"], session=session, any_sent=any_sent)
    return {"events": n, "closed": closed, "sent": sent}


# ===================================================================== ④ ITO 清单（门店调货导出 DDT 同一个格式）
PROD_SQL = "SELECT CodArticolo AS c, IDFornitore AS sup, ArticoloForn AS sc FROM prodotti WHERE CodArticolo IN ({})"


def ito_extra(db, t):
    """商家编号 / 商家编码（prodotti）和 BMS 现在的库存（giacenza G0）：只读"""
    import reorder_service as R
    codes = sorted({int(x["code"]) for x in t["lines"] if str(x.get("code") or "").isdigit()})
    prods, stock = {}, {}
    for ch in B._chunks(codes):
        ph = ", ".join(["%s"] * len(ch))
        p = R.read_sql_retry(PROD_SQL.format(ph), db, tuple(ch))
        for r in p.to_dict("records"):
            prods[str(int(r["c"]))] = {"sup": r["sup"], "sup_code": str(r["sc"] or "").strip()}
        g = R.read_sql_retry(f"SELECT CodArticolo AS c, G0 AS s FROM giacenza WHERE CodArticolo IN ({ph})", db, tuple(ch))
        for r in g.to_dict("records"):
            v = r["s"]
            if v is not None and v == v:
                stock[str(int(r["c"]))] = v
    return prods, stock


def ito_rows(t, s, prods=None, stock=None):
    """一家店的 DDT 行：[商品编号, 条码, 名称, 商家编号, 商家编码, 数量, 库存]（件数 0 的不要；没有编号的照写条码）"""
    prods, stock = prods or {}, stock or {}
    out = []
    for x in t["lines"]:
        q = int(x["alloc"].get(s) or 0)
        if q <= 0:
            continue
        c = str(x.get("code") or "")
        p = prods.get(c) or {}
        sup = p.get("sup")
        try:
            sup = int(sup) if sup not in (None, "") else ""
        except (TypeError, ValueError):
            sup = str(sup)
        out.append([c, str(x.get("ean") or ""), " " + str(x.get("desc") or "").strip(), sup,
                    str(p.get("sup_code") or x.get("sup_code") or ""), q,
                    int(stock[c]) if c in stock and stock[c] is not None else ""])
    return out


def _safe(s):
    return re.sub(r"[^\w.-]+", "_", str(s or "")).strip("_")[:40] or "x"


def ito_name(t, s, today=None):
    today = today or date.today()
    return f"DDT_BMS-{_safe(B.STORE_NAMES.get(s, s))}_{_safe(t['order'].get('supplier'))}_{today:%Y%m%d}.xlsx"


def write_ito(t, s, path, prods=None, stock=None):
    from openpyxl import Workbook
    import transfer_flow as TF
    wb = Workbook()
    ws = wb.active
    ws.title = f"BMS-{B.STORE_NAMES.get(s, s)}"[:31].replace("/", "-")
    ws.append(TF.DDT_HEAD)
    for r in ito_rows(t, s, prods, stock):
        ws.append(r)
    for row in ws.iter_rows(min_row=2, max_col=2):
        for c in row:
            c.number_format = "@"
    for col, w in zip("ABCDEFG", (10, 16, 44, 10, 12, 8, 8)):
        ws.column_dimensions[col].width = w
    wb.save(path)
    return path


def check_ito(t, s, path):
    """写好的清单再读一次和程序的分配逐行核对（CLAUDE.md：生成文件 → 拿去用之前一定核对）→ 对不上的说明列表"""
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = [list(r) for r in wb.active.iter_rows(values_only=True)]
    finally:
        wb.close()
    want = {}
    for x in t["lines"]:
        q = int(x["alloc"].get(s) or 0)
        if q > 0:
            k = (str(x.get("code") or ""), str(x.get("ean") or ""))
            want[k] = want.get(k, 0) + q
    got = {}
    for r in rows[1:]:
        if not r or all(v in (None, "") for v in r):
            continue
        k = (str(r[0] or ""), str(r[1] or ""))
        got[k] = got.get(k, 0) + int(B._num(r[5]))
    bad = [f"件数对不上：{k[0] or k[1]} 文件 {got.get(k, 0)} / 程序 {n}" for k, n in want.items() if got.get(k, 0) != n]
    bad += [f"文件里多了：{k[0] or k[1]}" for k in got if k not in want]
    return bad


def ito_folder(settings):
    """清单放哪：订单跟踪文件夹\\Distribuzione BMS (programma)\\DDT（同事电脑也打得开）；没设置 → None"""
    import bms_split_notes as N
    f = N.folder_of(settings)
    return os.path.join(f, "DDT") if f else None


def export_ito(t, stores, folder, db=None, prods=None, stock=None, today=None):
    """几家店的 ITO 清单 → [(门店号, 路径)]；核对不过的删掉文件、抛 ScannerError"""
    if db is not None and prods is None:
        prods, stock = ito_extra(db, t)
    os.makedirs(folder, exist_ok=True)
    out = []
    for s in stores:
        if not ito_rows(t, s, prods, stock):
            continue
        p = os.path.join(folder, ito_name(t, s, today))
        write_ito(t, s, p, prods, stock)
        bad = check_ito(t, s, p)
        if bad:
            try:
                os.remove(p)
            except OSError:
                pass
            raise ScannerError(f"{B.STORE_NAMES.get(s, s)} 的清单和程序的分配对不上，没有留文件：" + "；".join(bad[:3]))
        out.append((s, p))
    return out
