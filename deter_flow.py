# -*- coding: utf-8 -*-
"""
DETERSIVO 采购全流程（不依赖界面）：给 MCP（mcp_deter.py）/ 以后的命令行、采购服务器用。
2026-12-05 用户：「把整个程序可以用的功能都加进 MCP 协议…准备让 AI 全面接管程序，就从明天的 DETERSIVO 订货开始」。

和界面同一套业务函数（commands.run_check / check_rules / reorder_service / service.run_process），步骤一样：
  ① 收集文件（工作文件夹：1 门店清单 / 2 供应商报价 / 3 扣减文件）
  ② 检查门店清单（run_check + 审核规则 init_boxes）→ 改确定箱数
  ③ 确认 → 每家店生成采购主订单（4 比价结果\\日期\\门店），复制报价 / 扣减文件，门店间调货，门店报告
  ④ 比价分配（service.run_process：最低价、凑起订量、方案对比按推荐）→ Ordini 订单文件 + 订单跟踪待登记
  ⑤ 发订单邮件（commands.send_order；发前 order_edits.send_check 逐行核对）

演练（sandbox）：把门店清单 / 扣减文件 / 订单跟踪复制一份到程序文件夹 mcp_sandbox\\…，整个流程在副本上跑：
  - 报价、Griglia 读真的（只读）；数据库只读；
  - 订单跟踪的待登记只登记在副本里（设置 tracking.folder 换成副本）；
  - 不写扫码枪 / 预约平台、不存历史记录、不存审核记录（settings["_dry_run"] = True）；
  - 不发邮件（MCP 那边挡住）。
界面里的 order_check.confirm 现在还是自己那一份写法（逻辑和 write_batch 一样）；以后界面改调这里。
"""
import copy
import math
import os
import shutil
from datetime import datetime

import check_rules as CR
import reorder_service as R
import workspace as W
from i18n import tr

BIG_LINE_EUR = 1000            # 和 order_check.BIG_LINE_EUR 一样：开始比价前单行超过这个金额的先列出来核对
FAR_DAYS = 365                 # 订完够卖超过一年、金额 ≥ €100 的也列出来
FAR_MIN_EUR = 100
SANDBOX_DIR = "mcp_sandbox"


# ============================================================================ 工作文件夹
def real_root(settings):
    """真的 DETERSIVO 工作文件夹（设置里的 wholesale_root；没设就找同步文件夹里的 Ordine DETERSIVI）"""
    r = (settings or {}).get("wholesale_root") or ""
    if r and os.path.isdir(r):
        return os.path.normpath(r)
    try:
        r = W.find_shared_root()
    except Exception:
        r = None
    return os.path.normpath(r) if r else ""


def status(root, price_dir=None):
    """工作文件夹现在放了什么（和第 ① 步页面一样）"""
    st = W.scan(root)
    pd_ = price_dir or W.price_dir(root)
    lists = []
    for sid, f in st["lists"]:
        p = os.path.join(W.lists_dir(root), f)
        lists.append({"门店": W.STORES.get(sid) if sid else None, "文件": f, "修改时间": _mtime(p)})
    prices = [{"文件": f, "修改时间": _mtime(os.path.join(pd_, f))} for f in W._excel(pd_) if W.is_price_name(f)]
    elim = {W.STORES[s]: fs for s, fs in st["elim"].items()}
    busy = []
    try:
        busy = [{"谁": u, "电脑": pc, "在做": doing, "最后操作": at.strftime("%Y-%m-%d %H:%M")}
                for u, pc, doing, at in W.who_works(root)]
    except Exception:
        pass
    latest = W.latest_result_folder(root)
    return {"工作文件夹": root, "报价文件夹": pd_, "门店清单": lists, "认不出门店的清单": [x["文件"] for x in lists if not x["门店"]],
            "供应商报价": prices, "扣减文件": elim, "直接放在扣减文件下面（不会扣）": st["elim_loose"],
            "30 分钟内别的电脑在做": busy, "最近一次比价结果": latest}


def _mtime(p):
    try:
        return datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d %H:%M")
    except OSError:
        return None


# ============================================================================ 演练副本
def sandbox_create(settings, src_root, base_dir, tag=None, stores=None, lists_from=None):
    """
    演练用的工作文件夹：base_dir\\DETERSIVO_时间\\（1 门店清单 / 3 扣减文件 / 4 比价结果 / tracking）。
    门店清单默认用真工作文件夹「1 门店清单」里现在的（lists_from = 别的文件夹：从那里拿）；stores = 只要这几家（门店编号）。
    订单跟踪：共享文件夹里的修改记录和供应商通讯录复制一份（收件人、以前的单都和真的一样，登记只登记在副本里）。
    报价和 Griglia 不复制（比价读真的，只读）。返回说明
    """
    tag = tag or datetime.now().strftime("%Y%m%d_%H%M%S")
    root = os.path.join(base_dir, f"DETERSIVO_{tag}")
    W.ensure(root)
    src_lists = lists_from or W.lists_dir(src_root)
    want = set(int(s) for s in stores) if stores else None
    lists = []
    for f in W._excel(src_lists):
        sid = W.guess_store(f)
        if want and sid not in want:
            continue
        shutil.copy2(os.path.join(src_lists, f), os.path.join(W.lists_dir(root), f))
        lists.append({"门店": W.STORES.get(sid) if sid else None, "文件": f})
    elim = {}
    for sid in W.STORES:
        if want and sid not in want:
            continue
        for f in W._excel(W.elim_dir(src_root, sid)):
            shutil.copy2(os.path.join(W.elim_dir(src_root, sid), f), os.path.join(W.elim_dir(root, sid), f))
            elim.setdefault(W.STORES[sid], []).append(f)
    tracking = sandbox_tracking(settings, os.path.join(root, "tracking"))
    return {"root": root, "lists": lists, "elim": elim, "tracking": tracking["folder"], "tracking_files": tracking["files"]}


def sandbox_tracking(settings, dst_folder):
    """订单跟踪复制一份（只复制修改记录 *.jsonl 和 *.json，不要 Backup Excel）→ {"folder", "files"}"""
    import order_record as REC
    import order_tracking as OT
    src = REC.tracking_folder(settings)
    dst = os.path.join(dst_folder, OT.DATA_DIR)
    os.makedirs(dst, exist_ok=True)
    n = 0
    if src:
        sd = os.path.join(src, OT.DATA_DIR)
        for f in sorted(os.listdir(sd)) if os.path.isdir(sd) else []:
            p = os.path.join(sd, f)
            if os.path.isfile(p) and f.lower().endswith((".jsonl", ".json")):
                shutil.copy2(p, os.path.join(dst, f))
                n += 1
    return {"folder": dst_folder, "files": n}


def test_settings(settings, sandbox):
    """演练用的设置：订单跟踪换成副本、打上 _dry_run（不写平台 / 历史 / 审核记录）。别的设置不动（报价、数据库、邮箱照旧）"""
    s = copy.deepcopy(settings)
    tr_cfg = dict(s.get("tracking") or {})
    tr_cfg["folder"] = sandbox["tracking"]
    tr_cfg["auto_register"] = True
    s["tracking"] = tr_cfg
    s["_dry_run"] = True
    s["_sandbox_root"] = sandbox["root"]
    return s


def is_dry(settings):
    return bool((settings or {}).get("_dry_run"))


# ============================================================================ ② 检查门店清单
def list_items(root, stores=None):
    """「1 门店清单」里的清单 → [(门店编号, 路径)]；认不出门店的 → 另外列出来（要人说是哪家）"""
    items, unknown = [], []
    want = set(int(s) for s in stores) if stores else None
    for sid, f in W.scan(root)["lists"]:
        if not sid:
            unknown.append(f)
            continue
        if want and sid not in want:
            continue
        items.append((sid, os.path.join(W.lists_dir(root), f)))
    return items, unknown


def check(settings, root, price_dir, stores=None, log=print, assign=None):
    """
    检查门店清单（和程序第 ② 步「开始」一样）：→ (rows, meta, unknown)。
    assign = {文件名: 门店编号}：认不出门店的清单说明是哪家。只读：不写文件
    """
    import commands as CMD
    items, unknown = list_items(root, stores)
    for f, sid in (assign or {}).items():
        if f in unknown:
            items.append((int(sid), os.path.join(W.lists_dir(root), f)))
            unknown.remove(f)
    if not items:
        raise RuntimeError(tr("「门店清单」里还没有清单。"))
    lists = CMD.load_lists(items)
    rows, meta = CMD.run_check(settings, lists, price_dir=price_dir, log=log)
    CMD.review(settings, rows, meta)
    return rows, meta, unknown


def line_amount(x, moves_in=None):
    """这一行要花多少钱：确定箱数（有调货的按调货以后的箱数）× 每箱件数 × 件价（和界面 _amount 一样）"""
    m = (moves_in or {}).get((x.get("store"), str(x.get("code"))))
    b = m["colli_after"] if m else x.get("fbox") or 0
    try:
        p = float(x.get("price") or 0)
    except (TypeError, ValueError):
        return 0.0
    return b * CR._pk(x) * (p if p == p else 0.0)


def _cover(x, pieces=0):
    if not x.get("in_db") or x.get("daily0") is None:
        return None
    import store_orders as SO
    return SO.cover_days({"inv": x.get("inv0") or 0, "daily": x["daily0"]}, pieces)


def arrive_days(x, moves_in=None, moves_out=None):
    """到货后够卖几天（和界面 _arrive_days 一样）；不订也不调出 → None"""
    key = (x.get("store"), str(x.get("code")))
    out = sum(t["pieces"] for t in (moves_out or {}).get(key, []))
    m = (moves_in or {}).get(key)
    have = (m["colli_after"] * CR._pk(x) + m["pieces"]) if m else x.get("final") or 0
    if have <= 0 and not out:
        return None
    return _cover(x, have - out + float(x.get("transit_pcs") or 0))


def need_pcs(x):
    """调货用的「真正要的件数」（和界面 _need_pcs 一样）"""
    if x.get("sbox") is not None and x["fbox"] == x["sbox"]:
        pk = CR._pk(x)
        sug = max(0.0, float(x.get("suggested") or 0) - float(x.get("transit_pcs") or 0))
        return int(min(sug, x["fbox"] * pk) if pk > 0 else sug)
    return int(x.get("final") or 0)


def transfer_plan(settings, rows, meta, overrides=None):
    """门店间调货（和界面 transfer_plan 一样）→ (调货单, {(门店, 商品编号): 调货后还要订的件数})"""
    import store_orders as SO
    import transfers as TR
    snap = (meta or {}).get("snap")
    if not snap:
        return [], {}
    so = settings.get("store_orders") or {}
    wt = TR.wholesale_raw(settings)
    far = TR.excluded_stores(wt, (dict(SO.DEFAULT_FILL, **(so.get("fill") or {}))).get("far_stores"))
    by_store = {}
    for x in rows:
        by_store.setdefault(x.get("store"), []).append(dict(x, final=need_pcs(x)) if CR._can_transfer(x) else dict(x, final=0))
    return R.plan_batch_transfers(by_store, snap, wt, far, overrides, auto=True)


def move_maps(moves):
    mi, mo = {}, {}
    for m in moves or []:
        mi[(m["to"], str(m["code"]))] = m
        mo.setdefault((m["from"], str(m["code"])), []).append(m)
    return mi, mo


def big_lines(rows, moves=None):
    """开始比价前最后一道关（和界面 _big_lines 一样）：单行 ≥ €1,000，或者订完够卖 1 年以上且 ≥ €100 → [(行, 金额, 够卖天数)]"""
    mi, mo = move_maps(moves)
    out = []
    for x in rows:
        if not x.get("fbox"):
            continue
        a = line_amount(x, mi)
        v = arrive_days(x, mi, mo)
        far = v is not None and v != float("inf") and v > FAR_DAYS
        if a >= BIG_LINE_EUR or (far and a >= FAR_MIN_EUR):
            out.append((x, a, v))
    return sorted(out, key=lambda t: -t[1])


def ai_review(rows, moves=None, rules=(), review_cfg=None, today=None):
    """
    AI 一起采购（2026-12-05 用户：「每次让你采购、我再去改你的处理结果这么复杂，就没有意义了」）：
    只把要人看的行（big_lines：单行 ≥ €1,000 / 订完够卖一年以上）+ 用户规则管到的行挑出来，每行给建议箱数和一句理由
    （先按用户教过的规则 deter_rules，再按程序判断）。→ [{"x": 行, "amount", "days", "boxes", "reason", "by",
    "new_amount", "new_days"}]，金额大的在前
    """
    import deter_rules as DR
    mi, mo = move_maps(moves)
    seen, out = set(), []
    cands = [(x, a, v) for x, a, v in big_lines(rows, moves)]
    for x in rows:
        if id(x) in {id(c[0]) for c in cands}:
            continue
        r, _n = DR.rule_for(list(rules), x, today)
        if r and (x.get("fbox") or x.get("lbox")):
            cands.append((x, line_amount(x, mi), arrive_days(x, mi, mo)))
    for x, a, v in cands:
        if id(x) in seen:
            continue
        seen.add(id(x))
        p = DR.propose(x, a, v, list(rules), today, review_cfg)
        cur = int(x.get("fbox") or 0)
        b = p["boxes"]
        if b == cur:
            na, nv = a, v
        else:
            pk = CR._pk(x)
            unit = (a / (cur * pk)) if cur and pk else float(x.get("price") or 0)
            na = unit * b * pk
            nv = _cover(x, b * pk + float(x.get("transit_pcs") or 0))
        out.append(dict(p, x=x, amount=a, days=v, new_amount=na, new_days=nv))
    return sorted(out, key=lambda t: -t["amount"])


def set_boxes(rows, store, code, boxes):
    """改一行的确定箱数（只改内存里的检查结果）→ (这一行, 原来几箱)"""
    hit = [x for x in rows if x.get("store") == int(store) and str(x.get("code")) == str(code)]
    if not hit:
        hit = [x for x in rows if x.get("store") == int(store) and str(x.get("ean") or "") == str(code)]
    if not hit:
        raise RuntimeError(tr("这家店的清单里没有这个商品：{0}", code))
    x = hit[0]
    old = x.get("fbox")
    b = int(boxes)
    if b < 0:
        raise ValueError(tr("箱数不能是负的"))
    CR._set_box(x, b)
    x["edited"] = True
    x["verdict"] = R.review_verdict(x["lbox"], x["fbox"], False, x.get("in_db", True), None, tr("照清单订"))[0]
    return x, old


# ============================================================================ ③ 确认 → 生成主订单
def store_folders(root, rows, stores):
    return {sid: R.batch_store_folder(root, sid) for sid in stores
            if any(x.get("store") == sid and (x.get("fbox") or 0) > 0 for x in rows)}


def write_batch(settings, rows, meta, root, price_dir, lists=(), log=print):
    """
    检查清单确认（和界面 order_check.confirm 的 work 一样）：每家有要订的门店建 4 比价结果\\今天\\门店，
    同步报价、复制扣减文件、写采购主订单（调货以后的箱数）、调货单、门店库存快照、门店报告；
    不是演练的：扫码枪清单写回平台。最后用过的门店清单 / 扣减文件挪走。
    → {"made": [(门店, 文件夹, 商品数, 没条码的)], "problems": [...], "moves", "day_dir", "batch"}
    """
    import file_inbox as FI
    moves, new_final = transfer_plan(settings, rows, meta)
    folders = store_folders(root, rows, meta["stores"])
    tag = datetime.now().strftime("%Y%m%d_%H%M")
    day_dir = R.batch_folder(root)
    os.makedirs(day_dir, exist_ok=True)
    made, problems = [], []
    if moves:
        try:
            import store_orders as SO
            SO.export_transfers(moves, os.path.join(day_dir, f"调货单_全部门店_{tag}.xlsx"))
        except Exception as e:
            problems.append(tr("调货单没写上：{0}", e))
        import commands as C                           # 订货时的调货 → 门店调货（待拣货；演练模式 _dry_run 不写）
        C.transfers_from_order(settings, [dict(m, supplier=m.get("supplier") or "DETERSIVO") for m in moves],
                               "DETERSIVO · " + f"{datetime.now().day}/{datetime.now().month}", via="mcp", log=log)
    for sid in meta["stores"]:
        if sid not in folders:
            continue
        sroot = R.make_store_folder(folders[sid])
        if price_dir and os.path.isdir(price_dir):
            try:
                c, a = FI.sync_shared_prices(price_dir, os.path.join(sroot, "distribuire"),
                                             os.path.join(sroot, "_备份", "报价来源.json"))
                if c or a:
                    log(tr("[文件] {0}：从共用报价复制 {1} 个、挪走 {2} 个", os.path.basename(sroot), len(c), len(a)))
            except Exception as e:
                problems.append(tr("{0}：共用报价没同步过来：{1}", R.STORES.get(sid), e))
        try:
            n_el = W.copy_elim(root, sid, sroot)
            if n_el:
                log(tr("[文件] {0}：扣减文件 {1} 个", R.STORES.get(sid), n_el))
        except Exception as e:
            problems.append(tr("{0}：扣减文件没复制过去：{1}", R.STORES.get(sid), e))
        srows = []
        for x in rows:
            if x.get("store") != sid:
                continue
            y = dict(x)
            left = new_final.get((sid, str(x.get("code"))))
            if left is not None:
                pk = CR._pk(x)
                CR._set_box(y, int(math.ceil(left / pk - 1e-9)) if pk > 0 else 0)
            srows.append(y)
        mine = [m for m in moves if sid in (m["from"], m["to"])]
        try:
            path, written, skipped = R.write_checked_order(srows, sroot, sid)
        except Exception as e:
            problems.append(tr("{0}：写入失败：{1}", R.STORES.get(sid), e))
            continue
        tf = None
        if mine:
            try:
                import store_orders as SO
                tf = SO.export_transfers(mine, os.path.join(sroot, f"调货单_{R.STORES.get(sid)}_{tag}.xlsx"))
            except Exception as e:
                problems.append(tr("{0}：调货单没写上：{1}", R.STORES.get(sid), e))
        try:
            R.save_snapshot(path, sid, meta.get("snap") or {}, srows, transfers=mine, transfers_file=tf)
        except Exception as e:
            problems.append(tr("{0}：门店库存快照没存上：{1}", R.STORES.get(sid), e))
        log(tr("✔ 采购主订单：{0}（{1} 个商品）", path, written))
        if skipped:
            log(tr("⚠ {0} 个商品没有条码，没写进主订单：{1}", len(skipped),
                   "、".join(f"{x['code']} {x['name'][:20]}" for x in skipped[:10])))
        made.append((sid, sroot, written, len(skipped)))
    try:
        rep = CR.write_problem_report(rows, os.path.join(day_dir, CR.report_name(None)), url=settings.get("image_url") or None,
                                      sources=meta.get("quote_labels"), stores=meta["stores"])
        if rep:
            log(tr("✔ 门店报告（五家店一个文件）：{0}", rep))
    except Exception as e:
        problems.append(tr("门店报告没写上：{0}", e))
    if not is_dry(settings):
        try:
            import scanner_catalog as SC
            SC.send_check_feedback(settings, rows, list(lists or []), log=log)
        except Exception as e:
            log(tr("⚠ 扫码枪清单结果没写回：{0}", e))
    try:
        W.archive_used(root, [sid for sid, _r, _n, _k in made])
    except Exception as e:
        problems.append(tr("用过的清单 / 扣减文件没挪走：{0}", e))
    batch = {"time": datetime.now().isoformat(timespec="minutes"), "stores": {str(sid): r for sid, r, _n, _k in made}}
    return {"made": made, "problems": problems, "moves": moves, "day_dir": day_dir, "batch": batch}


# ============================================================================ ④ 比价分配
def compare(settings, store_root, log=print, progress=None):
    """一家门店比价（和批发商比价页一批里自动比一样：不弹窗，方案对比按推荐的选）→ summary"""
    import scenarios as SC
    import service as SV
    ordine_dir = os.path.join(store_root, "ORDINE")
    files = [f for f in W._excel(ordine_dir)]
    if not files:
        raise RuntimeError(tr("{0} 里没有采购主订单（先确认检查清单）", ordine_dir))
    ordine = max((os.path.join(ordine_dir, f) for f in files), key=os.path.getmtime)

    def choose(results):
        i = SC.recommend(results) or 0
        log(tr("[方案] 自动选用推荐的方案：{0}", tr(results[i].get("name") or "")))
        return i
    return SV.run_process(ordine, os.path.join(store_root, "eliminare"), os.path.join(store_root, "distribuire"), log,
                          progress=progress, settings=copy.deepcopy(settings), decide=None, choose=choose)


def result_of(store_root):
    """一家门店最近一次比价结果（_备份\\last_allocation.json）的摘要；没比过 None"""
    import service as SV
    d = SV.load_state(store_root)
    if not d:
        return None
    return summarize(d, store_root)


def summarize(d, store_root=None):
    lab = d.get("supplier_labels") or (d.get("state") or {}).get("labels") or {}
    sups = [{"供应商": lab.get(s.get("name")) or s.get("name"), "商品": s.get("rows"), "箱": s.get("colli"), "金额": round(float(s.get("amount") or 0), 2)}
            for s in d.get("suppliers") or [] if s.get("rows")]
    mo = d.get("min_order") or {}
    rules = [{"供应商": r.get("name"), "结果": r.get("status"), "箱": r.get("after_colli"),
              "金额": round(float(r.get("after_amount") or 0), 2)} for r in mo.get("rules") or []]
    big = [{"商品": x.get("articolo") or x.get("ean"), "条码": x.get("ean"), "供应商": x.get("supplier"), "箱": x.get("colli"),
            "每箱": x.get("pack"), "金额": round(float(x.get("amount") or 0), 2), "门店清单箱数": x.get("qty")}
           for x in d.get("big_lines") or []]
    miss = d.get("missing_items") or []
    return {"门店": os.path.basename(store_root) if store_root else None, "文件夹": store_root,
            "方案": d.get("scenario"),
            # 合计 = 各供应商订单文件的金额（凑成批发商整箱以后，和窗口第 ④ 步一样）；凑整箱前按主订单箱数算的另列（2026-12-06 两个数对不上）
            "合计金额": round(sum(s["金额"] for s in sups) or float(d.get("final_cost") or 0), 2),
            "凑成批发商整箱前的金额": round(float(d.get("final_cost") or 0), 2),
            "没达起订量的供应商（送不了货，不能发）": [r["供应商"] for r in rules if r.get("结果") == "未达标"] or None,
            "只按最低价的金额": round(float(d.get("baseline_cost") or 0), 2),
            "各供应商": sups, "起订量": rules, "起订量提醒": mo.get("warning"),
            "金额异常的商品（发前一定核对）": big, "缺失（几家都没报价）": d.get("missing"),
            "缺失明细": [{"商品": m.get("articolo") or m.get("desc") or m.get("ean"), "条码": m.get("ean"), "箱": m.get("qty")}
                     for m in miss[:40]] if isinstance(miss, list) else None,
            "箱规换算": len(d.get("pack_changes") or []), "订单文件": [os.path.basename(p) for p in d.get("orders") or []],
            "调货": len(d.get("transfers") or []), "出错": d.get("error")}


def result_lines(store_root, supplier=None, limit=300):
    """一家门店比价后每个商品分给哪家、几箱、件价、金额"""
    import service as SV
    d = SV.load_state(store_root)
    if not d:
        raise RuntimeError(tr("这家门店还没比价"))
    st = d["state"]
    labels = st.get("labels") or {}
    out = []
    for r in st.get("rows") or []:
        s = st["assignment"].get(r["row"])
        name = labels.get(s) or s
        if supplier and (not name or supplier.upper() not in str(name).upper()):
            continue
        pk = float((r.get("packs") or {}).get(s) or 1) if s else None
        c = (r.get("colli") or {}).get(s) if s else None
        price = (r.get("unit") or {}).get(s) if s else None
        try:
            q = float(r.get("qty") or 0)
        except (TypeError, ValueError):
            q = 0.0
        c = float(c) if c is not None else q
        out.append({"行": r["row"], "条码": r.get("ean"), "商品": r.get("articolo"), "门店要（箱）": q,
                    "分给": name or "（没有报价 → 缺失）", "箱": c if s else None, "每箱": pk, "件价": price,
                    "金额": round(c * (pk or 1) * float(price), 2) if s and price is not None else None,
                    "为什么换供应商": (st.get("sources") or {}).get(r["row"])})
        if len(out) >= limit:
            break
    return out


# ============================================================================ ⑤ 发订单
def batch_drafts(st, roots):
    """这一批（各门店文件夹）生成的 DETERSIVO 待登记 → [(单号, 订单)]，同一个订单文件夹下的才算"""
    import mail_send as MS
    import order_tracking as OT
    norm = [os.path.normcase(os.path.abspath(r)) for r in roots or []]
    out = []
    for oid, o in st.orders.items():
        if not OT.is_draft(o) or not MS.is_deter(o):
            continue
        f = os.path.normcase(os.path.abspath(str(o.get("file") or "")))
        if norm and not any(f.startswith(r + os.sep) for r in norm):
            continue
        out.append((oid, o))
    return sorted(out, key=lambda t: (str(t[1].get("supplier") or ""), str(t[1].get("store") or "")))


# ============================================================================ 历史
def history(root, days=60):
    """以前的比价：4 比价结果 里每一天、每家店的金额和供应商"""
    base = os.path.join(root, W.RESULTS)
    out = []
    try:
        ds = sorted((d for d in os.listdir(base) if len(d) == 10 and d[4] == "-"), reverse=True)
    except OSError:
        return out
    cut = datetime.now().timestamp() - days * 86400
    for d in ds:
        dd = os.path.join(base, d)
        try:
            when = datetime.strptime(d, "%Y-%m-%d").timestamp()
        except ValueError:
            continue
        if when < cut:
            break
        stores = []
        for s in sorted(os.listdir(dd)):
            sr = os.path.join(dd, s)
            if not os.path.isfile(os.path.join(sr, "_备份", "last_allocation.json")):
                continue
            r = result_of(sr) or {}
            stores.append({"门店": s, "合计金额": r.get("合计金额"), "方案": r.get("方案"),
                           "各供应商": {x["供应商"]: x["金额"] for x in r.get("各供应商") or []},
                           "订单文件": len(r.get("订单文件") or [])})
        out.append({"日期": d, "文件夹": dd, "门店": stores, "合计": round(sum(float(x["合计金额"] or 0) for x in stores), 2)})
    return out


# ============================================================================ 演练窗口（在程序界面上看演练）
def ui_prepare(settings, sandbox, real_cred_path=None, day=None):
    """
    演练窗口：另开一个采购程序，用副本的设置（环境变量 CASATE_SETTINGS / CASATE_CRED_DIR），界面上看到的都是演练副本：
      DETERSIVO 工作文件夹 = 副本、订单跟踪 = 副本、批发商比价这一批 = 副本里今天的门店文件夹；
      密码保管处只放数据库密码（邮箱、预约平台的密码不给 → 发不了信、写不了扫码枪平台），再加 _dry_run（send_order 也挡）。
    → {"settings": 设置文件, "cred": 密码文件夹, "env": {...}}
    """
    import json
    root = sandbox["root"]
    ui = os.path.join(root, "_演练窗口")
    os.makedirs(ui, exist_ok=True)
    s = test_settings(settings, sandbox)
    s["_real_wholesale_root"] = real_root(settings)          # 演练窗口连 MCP 时：采购规则、报价读真的工作文件夹
    s["wholesale_root"] = root
    stores = {}
    day_dir = R.batch_folder(root, day)
    for sid, n in W.STORES.items():
        p = os.path.join(day_dir, n)
        if os.path.isdir(os.path.join(p, "ORDINE")):
            stores[str(sid)] = p
    if stores:
        s["wholesale_batch"] = {"time": datetime.now().isoformat(timespec="minutes"), "stores": stores}
        s["last_folder"] = next(iter(stores.values()))
    else:
        s.pop("wholesale_batch", None)
        s["last_folder"] = root
    sp = os.path.join(ui, "settings.json")
    with open(sp, "w", encoding="utf-8", newline="") as f:
        json.dump(s, f, ensure_ascii=False, indent=2, default=str)
    cred = os.path.join(ui, "cred")
    os.makedirs(cred, exist_ok=True)
    keep = {}
    try:
        if real_cred_path and os.path.exists(real_cred_path):
            with open(real_cred_path, encoding="utf-8") as f:
                d = json.load(f)
            keep = {k: v for k, v in d.items() if k == "db.password"}       # 只要数据库（只读）
    except (OSError, ValueError):
        keep = {}
    with open(os.path.join(cred, "credentials.json"), "w", encoding="utf-8", newline="") as f:
        json.dump(keep, f, ensure_ascii=False, indent=2)
    # 报价：复制一份进副本（界面第 ① 步看得到；不大）
    real = real_root(settings)
    if real:
        for f in W._excel(W.price_dir(real)):
            dst = os.path.join(W.price_dir(root), f)
            if not os.path.exists(dst):
                shutil.copy2(os.path.join(W.price_dir(real), f), dst)
    # 比价历史：演练窗口用副本自己的（不碰程序文件夹的 history），先把副本里今天各店的结果放进去（结果页顶上一排门店靠它）
    hist = os.path.join(ui, "history")
    _seed_history(hist, list(stores.values()))
    env = {"CASATE_SETTINGS": sp, "CASATE_CRED_DIR": cred, "CASATE_HISTORY_DIR": hist}
    if real:
        env["CASATE_GRIGLIA_ROOT"] = real
    return {"settings": sp, "cred": cred, "history": hist, "env": env}


def _seed_history(hist_dir, store_roots):
    """副本的比价结果存进 hist_dir 的历史记录（临时把 history 模块指到这里，做完换回来）"""
    import history as H
    import service as SV
    old = (H.HISTORY_DIR, H.INDEX_PATH)
    H.HISTORY_DIR, H.INDEX_PATH = hist_dir, os.path.join(hist_dir, "index.json")
    try:
        os.makedirs(hist_dir, exist_ok=True)
        have = {os.path.normcase(os.path.normpath(str(e.get("folder") or ""))) for e in H.list_runs()}
        for r in store_roots:
            d = SV.load_state(r)
            if not d or not d.get("ok") or os.path.normcase(os.path.normpath(r)) in have:
                continue
            p = os.path.join(r, "_备份", "last_allocation.json")
            d["history_id"] = H.save_run(d, when=datetime.fromtimestamp(os.path.getmtime(p)))
            SV.save_state(d)
    finally:
        H.HISTORY_DIR, H.INDEX_PATH = old
