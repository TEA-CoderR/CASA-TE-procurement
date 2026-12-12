"""
同步订单文件里人手改的内容（2026-12-01 用户：「生成的订单，同事会去订单文件里面改内容的，这里一定需要有一个同步订单文件的改动的地方，
可能还会有直送单变成 BMS、BMS 凑单里面的某个门店变成直送单」；用户选了「汇总文件里改去向」）。

总仓采购每家供应商生成（store_orders.write_plans）：
  Ordine_供应商_门店_日月.xlsx   直送门店，一家店一个（发给供应商）
  Ordine_供应商_BMS_日月.xlsx    BMS 凑单的几家店（发给供应商，BMS 收货后分货）
  Riepilogo_供应商_日月.xlsx     汇总（全部门店，汇总页门店名上面写 DIRETTO / BMS；只给自己看，不发）
  _programma\\供应商_日月.json    程序写进去的箱数和去向（save_generated；在同步文件夹里，哪台电脑都能核对）

规则：
  · 箱数：哪个文件里改都算（和程序写进去的不一样的格子）；同一格几个文件都改了，用最后存的那个
  · 去向：只看汇总文件门店名上面那一格（DIRETTO / BMS / 空 = 这次不订）
  · 写错的格子（文字、负数）不改，列出来；小数箱数只有 BMS 的门店能填、几家店合计要整箱（不对的不改，列出来）；数量 / 金额合理性检查（CLAUDE.md）：比程序写的多 10 倍以上、
    一个商品 ≥ €1,000 → 标出来要审核；不够起订量 → 标出来
  · 已经发给供应商的单不自动改去向（要先在订单跟踪处理）；箱数照改，提醒要重新发
  · 同步 = 按改好的内容重新生成要发的文件 + 汇总文件，订单跟踪的待登记跟着改（新的去向新建、没有了的删掉）；
    原来的文件先备份，可以撤销
不依赖界面，测试 test_order_resync.py。
"""
import os
import re
import json
import shutil
from datetime import datetime

import store_orders as S

META_DIR = "_programma"
BACKUP_DIR = "_备份"
OLD_DIR = "_Sostituiti"          # 不再需要的文件（例如改成 BMS 的那家店原来的直送文件）挪到这里，不删
SOURCE = "store_orders"
BIG_X = 10                       # 比程序写进去的多这么多倍 → 要审核
BIG_LINE_EUR = 1000              # 一个商品金额 ≥ 这个 → 要审核（和 order_check / service 一样）
DEST_DIRECT, DEST_BMS = "direct", "bms"
MARK_DEST = {S.GRIGLIA_MARK["direct"]: DEST_DIRECT, S.GRIGLIA_MARK["bms"]: DEST_BMS}


def _safe(name):
    return re.sub(r'[\\/:*?"<>|]', "_", name)


def meta_path(folder, supplier, tag):
    return os.path.join(folder, META_DIR, f"{_safe(supplier)}_{tag}.json")


def _keys(d):
    """{"1": {"12": 3}} → {1: {12: 3}}；"BMS" 不变"""
    out = {}
    for k, v in (d or {}).items():
        kk = int(k) if str(k).isdigit() else k
        out[kk] = {int(r): n for r, n in v.items()} if isinstance(v, dict) else v
    return out


def _strs(d):
    return {str(k): ({str(r): n for r, n in v.items()} if isinstance(v, dict) else v) for k, v in (d or {}).items()}


def _mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return None


def save_generated(folder, sc, tag, summary, files, direct, b, when=None):
    """
    write_plans 写完一家供应商后调：记下程序写进去的箱数、每家店的去向、文件名、写完时的修改时间。
    files {门店号 / "BMS": 路径}；direct [(门店号, 方案)]；b BMS 方案（None = 没有 BMS 单）
    """
    when = when or datetime.now()
    base, dest = {}, {}
    for sid, st in direct:
        base[sid] = {r: n for r, n in (st.get("lines") or {}).items() if n}
        dest[sid] = DEST_DIRECT
    for sid, ln in ((b or {}).get("per_store") or {}).items():
        if ln:
            base[sid] = {r: n for r, n in ln.items() if n}
            dest[sid] = DEST_BMS
    names = {str(k): os.path.basename(p) for k, p in files.items()}
    names["summary"] = os.path.basename(summary)
    m = {"ver": 1, "supplier": sc["name"], "scheda": sc["path"], "tag": tag, "day": when.date().isoformat(),
         "source": SOURCE, "files": names, "dest": _strs(dest), "base": _strs(base),
         "mtimes": {n: _mtime(os.path.join(folder, n)) for n in names.values()},
         "moq_colli": sc.get("moq_colli"), "moq_amount": sc.get("moq_amount")}   # 起订量（含手动改的）
    p = meta_path(folder, sc["name"], tag)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    _hide(os.path.dirname(p))
    with open(p, "w", encoding="utf-8", newline="") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
    return p


def _hide(path):
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(path, 0x2)
        except Exception:
            pass


def load_meta(path):
    with open(path, encoding="utf-8") as f:
        m = json.load(f)
    m["base"] = _keys(m.get("base"))
    m["dest"] = _keys(m.get("dest"))
    m["_path"] = path
    m["_folder"] = os.path.dirname(os.path.dirname(path))
    return m


def metas_for(paths):
    """订单文件 → 记录它的 _programma\\*.json（同一个只给一次）"""
    out, seen = [], set()
    for p in paths:
        if not p:
            continue
        d = os.path.join(os.path.dirname(p), META_DIR)
        if not os.path.isdir(d):
            continue
        name = os.path.basename(p)
        for fn in os.listdir(d):
            q = os.path.join(d, fn)
            if not fn.endswith(".json") or q in seen:
                continue
            try:
                with open(q, encoding="utf-8") as f:
                    files = (json.load(f).get("files") or {}).values()
            except (OSError, ValueError):
                continue
            if name in files:
                seen.add(q)
                out.append(q)
    return out


def changed_files(meta):
    """记录里的文件哪些在 Excel 里存过（修改时间变了、现在没开着）；不打开文件，可以经常看"""
    out = []
    for n in meta["files"].values():
        p = os.path.join(meta["_folder"], n)
        mt, mt0 = _mtime(p), (meta.get("mtimes") or {}).get(n)
        if mt is not None and mt0 is not None and abs(mt - mt0) > 1 and not S._locked(p):
            out.append(p)
    return out


def read_marks(path):
    """汇总页门店名上面那一格 → {门店号: "direct" / "bms" / None}（认不出的门店不出现）"""
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = next((w for w in wb.worksheets if S._is_summary_sheet(w.title)), None)
        if ws is None:
            return {}
        grid = [list(r) for r in ws.iter_rows(min_row=1, max_row=15, values_only=True)]
    finally:
        wb.close()
    names = {S._norm(n): sid for sid, n in S.STORE_SHEETS.items()}
    out = {}
    for r in range(1, len(grid)):
        for c, v in enumerate(grid[r]):
            sid = names.get(S._norm(v)) if v not in (None, "") else None
            if sid is None or sid in out:
                continue
            above = grid[r - 1][c] if c < len(grid[r - 1]) else None
            out[sid] = MARK_DEST.get(S._norm(above))
    return out


def scan(meta_path_):
    """
    读一家供应商这次生成的文件，和程序写进去的比 → {
      meta, sc, dest0 / dest（每家店去向：改之前 / 改之后）, base / lines（每家店 {行: 箱}）,
      cells [{sid, row, old, new, file}], bad [{sid, row, file}], moves [(门店号, 原去向, 新去向)],
      totals {去向键: {"colli", "amount", "ok"（够起订量）}}, flags [文字]（要审核的）, warns [文字], changed }
    """
    m = load_meta(meta_path_)
    folder = m["_folder"]
    summ = os.path.join(folder, m["files"]["summary"])
    if not os.path.exists(summ):
        raise FileNotFoundError(f"汇总文件不在了：{summ}")
    sc = S.parse_scheda(summ)
    for k in ("moq_colli", "moq_amount"):          # 生成时用的起订量（设置里手动改过的也算）
        if k in m:
            sc[k] = m[k]
    by_row = {it["row"]: it for it in sc["items"]}
    base, dest0 = m["base"], m["dest"]
    # 去向：汇总文件门店名上面那一格
    dest = dict(dest0)
    for sid, d in read_marks(summ).items():
        dest[sid] = d
    dest = {k: v for k, v in dest.items() if v}
    # 箱数：每个文件里和程序写进去的不一样的格子；同一格几个文件改了用最后存的
    srcs = [(summ, None)]
    for k, n in m["files"].items():
        if k == "summary":
            continue
        p = os.path.join(folder, n)
        if os.path.exists(p):
            srcs.append((p, {int(k)} if str(k).isdigit() else None))
    best, bad, warns = {}, [], []
    bms_members = {sid for sid, d in dest0.items() if d == DEST_BMS}
    for p, sids in srcs:
        try:
            vals = S.read_colli(sc, p, sids)
        except Exception as e:
            warns.append(f"{os.path.basename(p)} 读不了：{e}")
            continue
        mt = _mtime(p) or 0
        is_bms = os.path.basename(p) == m["files"].get(S.BMS)
        for sid, rows in vals.items():
            if is_bms and sid not in bms_members:
                if any(n for n in rows.values()):
                    warns.append(f"BMS 文件里 {S.STORE_SHEETS[sid]} 那一页填了箱数，但汇总文件里它不是 BMS → 没同步"
                                 f"（要改成 BMS 请在汇总文件 {S.STORE_SHEETS[sid]} 上面写 BMS）")
                continue
            b = base.get(sid) or {}
            for row, n in rows.items():
                if n is None:
                    bad.append({"sid": sid, "row": row, "file": p})
                    continue
                if n == b.get(row, 0):
                    continue
                k = (sid, row)
                if k not in best or mt >= best[k][1]:
                    best[k] = (n, mt, p)
    lines = {sid: dict(v) for sid, v in base.items()}
    cells = []
    for (sid, row), (n, _mt, p) in sorted(best.items(), key=lambda x: (x[0][0], x[0][1])):
        old = (base.get(sid) or {}).get(row, 0)
        ln = lines.setdefault(sid, {})
        if n:
            ln[row] = n
        else:
            ln.pop(row, None)
        cells.append({"sid": sid, "row": row, "old": old, "new": n, "file": p})
    cells = _drop_fractions(sc, lines, dest, base, cells, bad)
    lines = {sid: ln for sid, ln in lines.items() if ln}
    flags = []
    for c in cells:
        it = by_row.get(c["row"]) or {}
        amt = c["new"] * (it.get("pack") or 1) * (it.get("price") or 0)
        what = f"{S.STORE_SHEETS.get(c['sid'], c['sid'])} · {it.get('desc') or it.get('ean') or c['row']}"
        if c["new"] and c["old"] and c["new"] >= BIG_X * c["old"]:
            flags.append(f"{what}：{c['old']} → {c['new']} 箱（多了 {c['new'] / c['old']:.0f} 倍）")
        elif amt >= BIG_LINE_EUR and c["new"] > c["old"]:
            flags.append(f"{what}：{c['new']} 箱 · €{amt:,.2f}")
    # 改了去向的门店
    moves = []
    for sid in sorted(set(dest0) | set(dest)):
        a, b_ = dest0.get(sid), dest.get(sid)
        if a != b_ and (lines.get(sid) or a):
            moves.append((sid, a, b_))
    for sid, d in dest.items():
        if not lines.get(sid) and d and dest0.get(sid) != d:
            warns.append(f"{S.STORE_SHEETS.get(sid, sid)} 写了 {S.GRIGLIA_MARK.get(d, d)}，但那一页没有箱数 → 不订")
    for sid in lines:
        if sid not in dest:
            warns.append(f"{S.STORE_SHEETS.get(sid, sid)} 有箱数，但汇总文件上面没写 DIRETTO / BMS → 这次不订")
    groups = _groups(dest, lines)
    totals = {}
    for key, sids in groups.items():
        c = a = 0.0
        for sid in sids:
            cc, aa = S._totals({r: n for r, n in lines[sid].items() if r in by_row}, by_row)
            c, a = c + cc, a + aa
        ok = S._satisfied(c, a, sc.get("moq_colli"), sc.get("moq_amount"))
        totals[key] = {"colli": c, "amount": round(a, 2), "ok": ok, "stores": sids}
        if not ok:
            nm = "BMS" if key == S.BMS else S.STORE_SHEETS[key]
            need = "、".join(x for x in (f"{sc['moq_colli']:g} 箱" if sc.get("moq_colli") else "",
                                         f"€{sc['moq_amount']:,.0f}" if sc.get("moq_amount") else "") if x)
            flags.append(f"{nm} 不够起订量：{c:g} 箱 · €{a:,.2f}（起订 {need}）")
    return {"meta": m, "sc": sc, "dest0": dest0, "dest": dest, "base": base, "lines": lines, "cells": cells,
            "bad": bad, "moves": moves, "totals": totals, "flags": flags, "warns": warns,
            "changed": bool(cells or moves)}


def _drop_fractions(sc, lines, dest, base, cells, bad):
    """
    人手改的小数箱数（2026-12-03 用户：凑 BMS 的几家店可以半箱半箱拼一箱）：只有 BMS 的门店能填小数，
    同一个商品几家店合计要整箱、每家折成件数要整件（规则和配货一样，store_orders.fraction_problems）。
    不对的：这几格改回程序写的、算进 bad（不改，列出来）。返回剩下的 cells
    """
    plan = {"stores": {sid: {"status": "direct", "lines": lines.get(sid) or {}}
                       for sid, d in dest.items() if d == DEST_DIRECT},
            "bms": {"status": "direct", "per_store": {sid: lines.get(sid) or {}
                                                      for sid, d in dest.items() if d == DEST_BMS}}}
    probs = S.fraction_problems(sc, plan)
    if not probs:
        return cells
    keys = set()
    for p in probs:
        if p["kind"] == "total":          # 合计不对：这个商品 BMS 门店里改过的格子都不算
            keys |= {(c["sid"], c["row"]) for c in cells if c["row"] == p["row"] and dest.get(c["sid"]) == DEST_BMS}
        else:
            keys |= {(sid, p["row"]) for sid in p["stores"]}
    keep = []
    for c in cells:
        k = (c["sid"], c["row"])
        if k not in keys:
            keep.append(c)
            continue
        old = (base.get(c["sid"]) or {}).get(c["row"], 0)
        ln = lines.setdefault(c["sid"], {})
        if old:
            ln[c["row"]] = old
        else:
            ln.pop(c["row"], None)
        bad.append({"sid": c["sid"], "row": c["row"], "file": c["file"], "fraction": True})
    return keep


def _groups(dest, lines):
    """{去向键: [门店号]}：直送 = 门店号自己；BMS = "BMS"（几家店）。只算有箱数的"""
    out = {}
    for sid, d in sorted(dest.items(), key=lambda x: str(x[0])):
        if not lines.get(sid):
            continue
        if d == DEST_DIRECT:
            out[sid] = [sid]
        elif d == DEST_BMS:
            out.setdefault(S.BMS, []).append(sid)
    return out


# ===================================================================== 订单跟踪
def _orders(st, m):
    """
    这次生成的单 → {去向键: (单号, 单 或 None, 门店代码)}。先按待登记 id（来源 | 生成那天 | 门店 | 供应商）找；
    找不到再按订单文件名 + 门店 + 供应商找（2026-12-04 ZAMBETTI S.CONCORDIO：待登记和 PIANO 里手填的那行合并了，
    单号换成了 Excel 那张 → 以前找不到，同步会多建一张重复的待登记）
    """
    import order_tracking as OT
    names = {os.path.basename(n).lower() for n in (m.get("files") or {}).values() if n != m["files"].get("summary")}
    out = {}
    for key in list(S.STORE_SHEETS) + [S.BMS]:
        store = OT.store_code(S.STORE_SHEETS[key]) if key in S.STORE_SHEETS else OT.store_code(S.BMS)
        oid = OT.draft_id(m.get("source") or SOURCE, m["day"], store, m["supplier"])
        o = st.orders.get(oid)
        if o is None or o.get("state") == "cancel":
            hit = next(((k, x) for k, x in st.orders.items()
                        if str(x.get("store") or "") == store and x.get("state") != "cancel"
                        and os.path.basename(str(x.get("file") or "").replace("\\", "/")).lower() in names), None)
            # 文件名里已经有供应商（Ordine_供应商_门店_日月.xlsx）：文件名 + 门店对上就算；供应商写法可能不一样
            # （PIANO 里写「ZAMBETTI」，程序里是「F.LLI ZAMBETTI SRL」）
            if hit:
                oid, o = hit
        out[key] = (oid, o, store)
    return out


def _sent(o):
    import order_tracking as OT
    return o is not None and not OT.is_draft(o) and o.get("state") != "cancel"


def blocked(res, st):
    """改了去向、但原来那张单已经发给供应商了 → [文字]（这种不自动改，要先在订单跟踪处理）"""
    if st is None:
        return []
    orders = _orders(st, res["meta"])
    out = []
    for sid, a, _b in res["moves"]:
        key = S.BMS if a == DEST_BMS else sid
        if a and _sent(orders.get(key, (None, None))[1]):
            out.append(f"{S.STORE_SHEETS.get(sid, sid)}：原来的{'BMS 单' if key == S.BMS else '直送单'}已经发给供应商了")
    return out


def sent_changed(res, st):
    """箱数改了、但那张单已经发出去了 → [去向键]（同步后要重新发给供应商）"""
    if st is None:
        return []
    orders = _orders(st, res["meta"])
    keys = {S.BMS if res["dest"].get(c["sid"]) == DEST_BMS else c["sid"] for c in res["cells"]}
    out = []
    for k in keys:
        o = orders.get(k, (None, None))[1]
        if not _sent(o):
            continue
        # 2026-12-04 用户：「这是错误的提醒」——订单跟踪里这张单的箱数、金额已经就是同步后的（发出去的就是改好的数），不用重发
        t = res["totals"].get(k) or {}
        try:
            same = abs(float(o.get("colli") or 0) - float(t.get("colli") or 0)) < 1e-6 and \
                abs(float(o.get("amount") or 0) - float(t.get("amount") or 0)) < 0.01
        except (TypeError, ValueError):
            same = False
        if not same:
            out.append(k)
    return out


# ===================================================================== 同步
def _file_name(m, key):
    tag = m["tag"]
    dest = S.BMS if key == S.BMS else S.STORE_SHEETS[key]
    return f"Ordine_{_safe(m['supplier'])}_{dest}_{tag}.xlsx"


def apply(res, st=None, actor=None, now=None, touched=None):
    """
    按 scan 的结果：备份 → 重写汇总文件 + 要发的文件 → 订单跟踪的待登记跟着改 → 记录更新。
    返回 {"files": [写了的文件], "moved": [挪走的文件], "orders": n, "undo": 撤销用}。有文件开着 / 原来的单已发出又改了去向 → 抛错
    touched（修改订单用）：只改这几个去向键的单，金额 / 箱数按改动的差额加减（见 _update_tracking）
    """
    m, sc = res["meta"], res["sc"]
    folder = m["_folder"]
    stop = blocked(res, st)
    if stop:
        raise RuntimeError("；".join(stop) + "。先在订单跟踪里处理这张单，再同步。")
    involved = [os.path.join(folder, n) for n in m["files"].values()]
    groups = _groups(res["dest"], res["lines"])
    targets = {key: os.path.join(folder, _file_name(m, key)) for key in groups}
    for p in involved + list(targets.values()):
        if os.path.exists(p) and S._locked(p):
            raise RuntimeError(f"{os.path.basename(p)} 还在 Excel 里开着，关掉再同步")
    now = now or datetime.now()
    bdir = os.path.join(folder, META_DIR, BACKUP_DIR, f"{_safe(m['supplier'])}_{now:%Y%m%d_%H%M%S}")
    os.makedirs(bdir, exist_ok=True)
    for p in involved:
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(bdir, os.path.basename(p)))
    shutil.copy2(m["_path"], os.path.join(bdir, os.path.basename(m["_path"])))
    summ = os.path.join(folder, m["files"]["summary"])
    lines = res["lines"]
    marks = {name: "" for name in S.STORE_SHEETS.values()}
    for key, sids in groups.items():
        for sid in sids:
            marks[S.STORE_SHEETS[sid]] = S.GRIGLIA_MARK["bms" if key == S.BMS else "direct"]
    written = []
    allp = {sid: lines[sid] for sids in groups.values() for sid in sids}
    S.write_order_file(sc, allp, summ, marks=marks)          # 汇总文件自己当模板（附加列、图片公式都在）
    written.append(summ)
    store_names = set(sc["sheets"].values())
    kept = []
    for key, sids in groups.items():
        p = targets[key]
        if _file_matches(sc, p, sids, lines):
            # 要发的文件里的箱数已经就是同步后的（同事就是在这个文件里改的）：不重写，
            # 同事改的抬头（送货门店、日期）、删掉的行和列都留着（2026-12-04 ZAMBETTI）
            kept.append(p)
            continue
        if key == S.BMS:
            S.write_order_file(sc, {sid: lines[sid] for sid in sids}, p,
                               marks={k: (v if k in {S.STORE_SHEETS[s] for s in sids} else "") for k, v in marks.items()})
            S._slim(p, S._is_data_sheet, None)
        else:
            own = sc["sheets"][key]
            S.write_order_file(sc, {key: lines[key]}, p)
            S._slim(p, lambda t, own=own: (t in store_names and t != own) or S._is_summary_sheet(t) or S._is_data_sheet(t),
                    None)
        written.append(p)
    # 不再需要的文件挪到 _Sostituiti（不删）
    keep = {os.path.normcase(p) for p in written + kept}
    moved = []
    for k, n in m["files"].items():
        p = os.path.join(folder, n)
        if k != "summary" and os.path.exists(p) and os.path.normcase(p) not in keep:
            od = os.path.join(folder, OLD_DIR)
            os.makedirs(od, exist_ok=True)
            q = os.path.join(od, n)
            if os.path.exists(q):
                os.remove(q)
            shutil.move(p, q)
            moved.append((p, q))
    # 订单跟踪
    n_orders, prev = 0, {}
    if st is not None:
        n_orders, prev = _update_tracking(st, m, sc, groups, lines, targets, touched=touched, base=res.get("base"),
                                          dest0=res.get("dest0"))
    # 记录：以后再改，和这次同步后的比
    files = {str(k): os.path.basename(p) for k, p in targets.items()}
    files["summary"] = m["files"]["summary"]
    dest = {sid: (DEST_BMS if key == S.BMS else DEST_DIRECT) for key, sids in groups.items() for sid in sids}
    new = {k: v for k, v in m.items() if not k.startswith("_")}
    new.update({"files": files, "dest": _strs(dest), "base": _strs({sid: lines[sid] for sid in dest}),
                "mtimes": {n: _mtime(os.path.join(folder, n)) for n in files.values()},
                "synced": now.isoformat(timespec="seconds"), "synced_by": actor})
    with open(m["_path"], "w", encoding="utf-8", newline="") as f:
        json.dump(new, f, ensure_ascii=False, indent=1)
    return {"files": written, "kept": kept, "moved": moved, "orders": n_orders,
            "undo": {"backup": bdir, "folder": folder, "meta": m["_path"], "created": [p for p in written
                     if not os.path.exists(os.path.join(bdir, os.path.basename(p)))], "moved": moved, "prev": prev}}


def _file_matches(sc, p, sids, lines):
    """要发的文件里每家店的箱数和同步后的一样（别的门店页没有箱数）→ True（这个文件不用重写）"""
    if not os.path.exists(p):
        return False
    try:
        got = S.read_colli(sc, p)
    except Exception:
        return False
    if not all(sid in got for sid in sids):
        return False
    for sid, rows in got.items():
        want = {r: n for r, n in ((lines.get(sid) or {}) if sid in sids else {}).items() if n}
        have = {r: n for r, n in rows.items() if n != 0}
        if have != want:
            return False
    return True


TRACK_FIELDS = ("amount", "colli", "file", "bms_of", "shares", "draft")


def _update_tracking(st, m, sc, groups, lines, targets, touched=None, base=None, dest0=None):
    """
    新的去向新建待登记、改了的更新金额 / 箱数、没有了的待登记删掉（已发出的不删）→ (改了几张, 改之前 {单号: 字段 或 None})。
    touched（修改订单，2026-12-12 真实数据 CARTIERA：MARLIA / S.FILIPPO 是同事在 PIANO 手填的单，金额和程序按订单文件
    算的不一样）：只动 touched 里的去向键；已有的单金额 / 箱数 = 原来的 + （改后算的 − 改前算的），不拿程序算的整个盖掉
    （不然没改过的单也被改金额、写进 PIANO）
    """
    by_row = {it["row"]: it for it in sc["items"]}
    orders = _orders(st, m)
    old_groups = _groups(dest0 or {}, base or {}) if touched is not None else {}
    changes, prev, gone = [], {}, []
    for key, (oid, o, store) in orders.items():
        if touched is not None and key not in touched:
            continue
        if key in groups:
            sids = groups[key]
            c = a = 0.0
            shares = {}
            for sid in sids:
                cc, aa = S._totals({r: n for r, n in lines[sid].items() if r in by_row}, by_row)
                c, a = c + cc, a + aa
                shares[str(sid)] = round(aa, 2)
            f = {"amount": round(a, 2), "colli": c, "file": targets[key]}
            if touched is not None and o is not None and key in old_groups:
                c0 = a0 = 0.0
                for sid in old_groups[key]:
                    cc, aa = S._totals({r: n for r, n in (base.get(sid) or {}).items() if r in by_row}, by_row)
                    c0, a0 = c0 + cc, a0 + aa
                try:
                    f["amount"] = round(float(o.get("amount") or 0) + a - a0, 2)
                    f["colli"] = float(o.get("colli") or 0) + c - c0
                except (TypeError, ValueError):
                    pass
            if key == S.BMS:
                f["bms_of"] = sorted(str(s) for s in sids)
                f["shares"] = shares
            if o is None:
                f.update({"date": m["day"], "store": store, "supplier": m["supplier"], "origin": m.get("source") or SOURCE,
                          "draft": True})
                prev[oid] = None
                changes.append((oid, f))
            else:
                ch = {k: v for k, v in f.items() if o.get(k) != v}
                if ch:
                    prev[oid] = {k: o.get(k) for k in ch}
                    changes.append((oid, ch))
        elif o is not None and not _sent(o) and o.get("state") != "cancel":
            gone.append(oid)
            prev[oid] = {k: o.get(k) for k in o}
    if changes:
        st.set_many(changes, src="file")
    if gone:
        st.delete(gone, src="file")
    return len(changes) + len(gone), prev


def undo(u, st=None):
    """撤销同步：文件放回备份、这次新建的文件挪走、订单跟踪改回去"""
    for p, q in u.get("moved") or []:
        if os.path.exists(q) and not os.path.exists(p):
            shutil.move(q, p)
    for p in u.get("created") or []:
        if os.path.exists(p):
            od = os.path.join(u["folder"], OLD_DIR)
            os.makedirs(od, exist_ok=True)
            shutil.move(p, os.path.join(od, os.path.basename(p) + ".annullato"))
    for fn in os.listdir(u["backup"]):
        src = os.path.join(u["backup"], fn)
        dst = u["meta"] if fn.endswith(".json") else os.path.join(u["folder"], fn)
        shutil.copy2(src, dst)
    if st is not None and u.get("prev"):
        sets, dels = [], []
        for oid, f in u["prev"].items():
            if f is None:
                dels.append(oid)
            else:
                sets.append((oid, f))
        if sets:
            st.set_many(sets, src="file")
        if dels:
            st.delete(dels, src="file")


def summary_text(res):
    """确认框里的说明：改了哪些、去向怎么变、要审核的"""
    name = S.STORE_SHEETS
    out = []
    for sid, a, b in res["moves"]:
        t = {DEST_DIRECT: "直送", DEST_BMS: "BMS", None: "不订"}
        out.append(f"{name.get(sid, sid)}：{t.get(a, a)} → {t.get(b, b)}")
    if res["cells"]:
        out.append(f"箱数改了 {len(res['cells'])} 个商品")
    for key, t in res["totals"].items():
        nm = "BMS（" + "、".join(name[s] for s in t["stores"]) + "）" if key == S.BMS else name[key]
        out.append(f"{nm}：{t['colli']:g} 箱 · €{t['amount']:,.2f}" + ("" if t["ok"] else " · 不够起订量"))
    return out
