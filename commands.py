"""
业务命令（不依赖界面）：桌面程序、命令行、以后的采购服务器 / MCP 都调用这里（2026-11-06 第 0 阶段）。

· run_check  检查门店订货清单（原来写在 order_check.OrderCheck.start 的后台线程里，逐行搬过来，结果一样）
· read_quotes / apply_quotes  读供应商报价、改用最便宜那家的箱规和件价
· load_lists  读门店清单文件（和界面「拖进清单」同一套识别）

规则：这里不 import PySide6；进度用 progress.post_step / post_progress（TaskDialog 有这两个方法，
命令行用 PrintProgress），日志用 log(文字)。
"""
import os
import time

from i18n import tr
import reorder_service as R


class NullProgress:
    """不显示进度"""
    def post_step(self, i, state="running", count="", detail=""):
        pass

    def post_progress(self, pct):
        pass


class PrintProgress(NullProgress):
    """命令行：每一步开始 / 结束打一行"""
    def __init__(self, steps, out=print):
        self.steps, self.out, self._last = steps, out, {}

    def post_step(self, i, state="running", count="", detail=""):
        if self._last.get(i) == state or not (0 <= i < len(self.steps)):
            return
        self._last[i] = state
        mark = {"running": "…", "done": "✔", "error": "✘"}.get(state, "·")
        self.out(f"{mark} {tr(self.steps[i])} {count}".rstrip())


CHECK_STEPS = ["读取清单、对上商品编号", "查询门店销量与库存", "查询五家门店库存（调货用）",
               "读取供应商报价（箱规、件价）", "对比清单数量"]


def algo_params(settings):
    """算法参数（和 reorder_page.algo_params 一样；这里不能 import 界面模块）"""
    import forecast as F
    return dict(F.DEFAULT_PARAMS, **(settings.get("algo") or {}))


def check_params(settings):
    """检查清单用的参数（和界面上的选项同一份设置：reorder.cycle / days / use_supplier_cycles + 算法设置）"""
    cfg = settings.get("reorder") or {}
    return dict(days=[int(d) for d in (cfg.get("days") or R.DEFAULT_SALES_DAYS)],
                cycle=int(cfg.get("cycle", 30)),
                use_cfg=bool(cfg.get("use_supplier_cycles", True)),
                algo=algo_params(settings))


def load_lists(items):
    """[(门店编号或 None, 清单文件路径)] → run_check 要的 lists；门店没给就按文件名认（认不出抛错）。
    同一家门店给了两份，用后面那份（和界面一样）"""
    lists = []
    for sid, path in items:
        info = R.parse_order_file(path)
        sid = sid or R.guess_store(path)
        if not sid:
            raise ValueError(tr("文件名里看不出是哪家门店：{0}", os.path.basename(path)))
        lists = [x for x in lists if x["store"] != sid]
        lists.append({"store": sid, "unit": "colli", "path": path, "rows": [dict(r) for r in info["rows"]]})
    return lists


def attach_stock_reports(settings, rows, log=print):
    """门店在扫码枪上报的库存错误（还没处理的）挂到检查清单的行上：x["stock_report"] = {counted, system, by, at}。
    没连预约平台 / 读不到就算了（只是提醒）"""
    try:
        import booking_api as BA
        import scanner_catalog as SC
        if not BA.ready(settings):
            return 0
        reps = SC.open_reports_by_item(SC.stock_reports(settings, "open"))
    except Exception as e:
        log(tr("⚠ 门店报的库存错误没读到：{0}", e))
        return 0
    n = 0
    for x in rows:
        x.pop("stock_report", None)
        use_counted_stock(x, None)
        r = reps.get((int(x.get("store") or 0), SC._ean(x.get("ean"))))
        if r:
            x["stock_report"] = {"counted": r.get("counted"), "system": r.get("systemQty"), "by": r.get("countedBy"),
                                 "at": r.get("createdAt")}
            use_counted_stock(x, r.get("counted"))
            n += 1
    if n:
        log(tr("[检查清单] {0} 个商品门店报了库存不对（扫码枪清点），建议箱数按门店点的数算，判断后面写「门店报库存」", n))
    return n


def use_counted_stock(x, counted):
    """2026-11-21 用户定：门店报了库存不对（还没处理）→ 建议量按门店点的数算。
    原来的（系统库存）存在 *_sys，counted = None 先还原。建议件数：有目标库存 = 目标 − 点的数，
    没有就按差多少件加减（原来建议 0 的按日均 × 周期 − 点的数）。"""
    for k in ("store_inv", "inv0", "suggested"):
        if k + "_sys" in x:
            x[k] = x.pop(k + "_sys")
    if counted is None:
        return
    try:
        c = max(0.0, float(counted))
    except (TypeError, ValueError):
        return
    for k in ("store_inv", "inv0", "suggested"):
        x[k + "_sys"] = x.get(k)
    old = float(x.get("inv0") or 0)
    sugg = float(x.get("suggested") or 0)
    tgt = x.get("target")
    if isinstance(tgt, (int, float)) and tgt == tgt and tgt > 0:
        new = max(0.0, float(tgt) - c)
    elif sugg > 0:
        new = max(0.0, sugg + old - c)
    else:
        d = float((x.get("daily0") if x.get("daily0") is not None else x.get("daily")) or 0)
        new = max(0.0, d * float(x.get("cycle") or 30) - c)
    x["store_inv"] = c
    x["inv0"] = c
    x["suggested"] = round(new, 2)


def run_check(settings, lists, *, price_dir, log=print, progress=None, days=None, cycle=None, use_cfg=None, algo=None):
    """
    检查门店订货清单：查数据库（本店 + 其他门店）、Griglia、品牌供应商、在途、报价 → (rows, meta)。
    lists = [{"store", "unit", "path", "rows"}]（load_lists 或界面给的）；参数没给就用设置里的。
    出错抛异常（界面 / 命令行自己显示）。只读：不写任何文件、不改数据库（只写缓存）。
    """
    progress = progress or NullProgress()
    p = check_params(settings)
    days = p["days"] if days is None else days
    cycle = p["cycle"] if cycle is None else cycle
    use_cfg = p["use_cfg"] if use_cfg is None else use_cfg
    algo = p["algo"] if algo is None else algo
    dbs = settings.get("db") or None
    q_pool = None
    try:
        progress.post_step(0, "running", "", "")
        progress.post_progress(5)
        # 报价（Excel）和数据库同时读：读报价主要用电脑，查数据库主要在等服务器，一起做省时间
        from concurrent.futures import ThreadPoolExecutor
        q_pool = _quotes_pool()          # 一直留着的两条线程（读报价可能用 Excel：线程退出时拆 COM 会和界面互相卡死，2026-11-16）
        t_q = time.time()
        q_fut = q_pool.submit(lambda: (read_quotes(settings, price_dir, log), time.time()))   # 记下读完的时间
        import order_record as REC
        tr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="transit")
        settings_ = settings
        tr_fut = tr_pool.submit(lambda: REC.cached(settings_) if REC.tracking_folder(settings_) else None)
        tr_pool.shutdown(wait=False)
        db = R.make_db(dbs)
        need = [r["ean"] for x in lists for r in x["rows"] if not r["code"] and r["ean"]]
        if need:
            m = R.codes_from_eans(db, need)
            for x in lists:
                for r in x["rows"]:
                    if not r["code"] and r["ean"] in m:
                        r["code"] = m[r["ean"]]
        union = []
        for x in lists:
            x["codes"] = [r["code"] for r in x["rows"] if r["code"]]
            union += [c for c in x["codes"] if c not in union]
        progress.post_step(0, "done", f"{len(union)}", "")
        progress.post_step(1, "running", "", "")
        t0 = time.time()
        ms = R.ping(db)
        if ms is not None:
            log(tr("[检查清单] 数据库响应 {0:.0f} 毫秒", ms))
        try:
            upto = R.sales_latest(db)
            late = R.stale_days(upto)
            if late is not None and late > R.STALE_DAYS:
                log(tr("⚠ 数据库里最新的销售是 {0}，已经 {1} 天没同步：销量和库存都是那天的", upto.strftime("%d/%m/%Y %H:%M"), late))
        except Exception:
            pass
        pre_snap = None
        # 供应商编号（只显示用）和下面的门店查询同时查，不用排在最后等（结果一样）
        sup_fut = q_pool.submit(R._timed, "供应商编号", None, R.supplier_info, db, union) if union else None
        others = [k for k in R.STORES if k != 0]
        if len(lists) == 1 and lists[0]["codes"] and union:
            # 只有一份清单（平常都是）：这家店和其他门店（调货用）同时查，结果和一家家查一样
            x0 = lists[0]
            log(tr("[检查清单] 门店 {0}，{1} 个商品", R.STORES.get(x0["store"], x0["store"]), len(x0["codes"])))
            every = [x0["store"]] + [k for k in others if k != x0["store"]]

            def one(sid):
                return R.compute_suggestions(db, sid, x0["codes"] if sid == x0["store"] else union, days, cycle,
                                             None, use_supplier_cycles=use_cfg, algo=algo)
            try:
                dfs = R.per_store(every, one, lambda k, sid: (
                    progress.post_step(1, "running", f"{k + 1} / {len(every)}", R.STORES.get(sid, "")),
                    progress.post_progress(15 + 70 * k / max(1, len(every)))))
                x0["df"] = dfs[x0["store"]]
                x0["result"] = R.to_rows(x0["df"], x0["rows"], days)
                pre_snap = {sid: R.stock_of(dfs[sid], days) for sid in others if sid in dfs}
            except Exception as e:
                x0.pop("df", None)
                log(tr("⚠ 几家门店一起查没成功，改成一家家查：{0}", e))
        for k, x in enumerate(lists):
            if x.get("df") is not None:
                continue
            sid = x["store"]
            log(tr("[检查清单] 门店 {0}，{1} 个商品", R.STORES.get(sid, sid), len(x["codes"])))
            progress.post_step(1, "running", f"{k + 1} / {len(lists)}", R.STORES.get(sid, ""))
            progress.post_progress(15 + 40 * k / max(1, len(lists)))
            x["df"], x["result"] = None, []
            if x["codes"]:
                x["df"] = R.compute_suggestions(db, sid, x["codes"], days, cycle, None, use_supplier_cycles=use_cfg,
                                                algo=algo)
                x["result"] = R.to_rows(x["df"], x["rows"], days)
        progress.post_step(1, "done", f"{len(lists)} / {len(lists)}", "")
        # 五家门店这批商品（所有清单合起来）的库存和日均：先算门店间调货，比价时算够卖天数（查不到不影响检查）
        progress.post_step(2, "running", "", "")
        progress.post_progress(55)
        snap = pre_snap
        if union and snap is None:
            try:
                others = [k for k in R.STORES if k != 0]
                one = lists[0] if len(lists) == 1 else None          # 只有一份清单：它自己那家不用再查
                snap = R.stock_snapshot(
                    db, union, days, cycle, others, use_cfg, algo, own=one["store"] if one else None,
                    own_df=one["df"] if one else None,
                    on_store=lambda k, sid: (progress.post_step(2, "running", f"{k + 1} / {len(others)}", R.STORES.get(sid, "")),
                                             progress.post_progress(55 + 30 * k / max(1, len(others)))))
                progress.post_step(2, "done", f"{len(others)} / {len(others)}", "")
            except Exception as e:
                log(tr("⚠ 其他门店库存没查到（不能算调货）：{0}", e))
                progress.post_step(2, "error", "", str(e))
        else:
            progress.post_step(2, "done", "", "")
        sup_info = sup_fut.result() if sup_fut is not None else {}     # Codice Fornitore + 供应商名（只显示用）
        log(tr("[检查清单] 数据库查询用了 {0:.0f} 秒", time.time() - t0))
        db.engine.dispose()
        rows = []
        for x in lists:
            mine = R.check_rows(x["rows"], x["result"], x["unit"])
            for r in mine:
                r["store"] = x["store"]
                rows.append(r)
            # 清单几行 → 检查里几个商品：差的写清楚（合并的、数据库里没有的），免得以为没读到（2026-11-15）
            rep = R.list_report(x["rows"], mine)
            line = tr("[检查清单] {0}：清单 {1} 行 → {2} 个商品", R.STORES.get(x["store"], x["store"]), rep["lines"], rep["items"])
            if rep["nodb"]:
                line += tr("；数据库里没有（新商品？照清单订，在表格里判断写「数据库没有」）{0} 个：{1}", len(rep["nodb"]),
                           "、".join(n[:30] for n in rep["nodb"][:20]))
            if rep["merged"]:
                line += tr("；同一个商品写了几行、合成一行：{0}", "、".join(
                    f"{a[:30]} ← {'、'.join(n[:30] for n in b)}" for a, b in rep["merged"][:10]))
            log(line)
        R.add_supplier_info(rows, sup_info)
        if rows and not any(r.get("in_db") for r in rows):
            # 一个都没在数据库里找到：几乎一定是数据库刚才没连上或者清单不对，不能拿这个结果去生成主订单
            raise RuntimeError(tr("清单里的 {0} 个商品在数据库里一个都没找到：可能是数据库刚才没连上，或者清单里的条码 / 商品编号不对。请检查数据库连接后再点一次「开始」。",
                                  len(rows)))
        # 箱规、件价用 distribuire 里最便宜那家的报价（比价默认挑它）；报价里没有的才用数据库的
        progress.post_step(3, "running", "", "")
        progress.post_progress(86)
        # Griglia：不在我们 DETERSIVI 总表里的商品单独列出来（工作文件夹「0 Griglia」里没有就不检查）
        try:
            import griglia as G
            grid = G.load_for(os.path.dirname(price_dir)) if price_dir else None
        except Exception as e:
            grid = None
            log(tr("⚠ Griglia 读不了：{0}", e))
        if grid:
            for x in rows:
                x["in_grid"] = G.contains(grid, x.get("ean"), x.get("code"))
            log(tr("[检查清单] Griglia {0}：{1} 个商品不在里面", grid["name"],
                   sum(1 for x in rows if x.get("in_grid") is False)))
            # 停售的旧商品找过替代品的（找替代商品 → 替换进 Griglia）：门店清单里还写着旧条码 → 换成新商品去采购
            try:
                import griglia_replace as GR
                from utils import clean_ean
                GR.set_shared((settings.get("griglia") or {}).get("source") or "")
                subs = GR.substitutes_for(grid, os.path.dirname(price_dir), log)
                n_s = GR.apply_substitutes(rows, subs, clean_ean)
                if n_s:
                    log(tr("[检查清单] {0} 个停售的商品换成了替代商品：{1}", n_s, "、".join(
                        f"{x['repl']['old_ean']} → {x['ean']}" for x in rows if x.get("repl"))[:400]))
            except Exception as e:
                log(tr("⚠ 替代商品没换上：{0}", e))
        # 非 Griglia 商品能不能直接向品牌供应商订：到 LUCAS定制采购的 SCHEDA 里找（门店报告用；读不了不影响检查）
        try:
            import store_orders as SO
            from settings import app_dir
            # 总仓采购 + 门店采购两个文件夹的 SCHEDA 都算（门店采购的就是门店自己能直接订的供应商）
            sroot = [r for r in ((settings.get("store_orders") or {}).get("folder") or "",
                                 (settings.get("store_pdv") or {}).get("folder") or SO.PDV_DEFAULT_FOLDER)
                     if r and os.path.isdir(r)]
            if sroot and any(x.get("in_grid") is False for x in rows):
                idx = SO.scheda_index(sroot, os.path.join(app_dir(), "cache", "schede_index.json"), log)
                ovr = dict((settings.get("store_pdv") or {}).get("moq_override") or {})
                ovr.update((settings.get("store_orders") or {}).get("moq_override") or {})
                for x in rows:
                    if x.get("in_grid") is False:
                        bi = SO.brand_item(idx, x.get("ean"), x.get("code"))
                        x["brand"] = bi[0] if bi else None
                        if bi:            # 门店报告右边的统计：直厂这几个商品多少箱、多少钱、起订量
                            x["brand_pack"], x["brand_price"] = bi[1], bi[2]
                            x["brand_moq"] = SO.apply_override(idx["moq"].get(bi[0]) or {}, ovr.get(bi[0]))
                log(tr("[检查清单] 品牌供应商配单文件 {0} 份：{1} 个非 Griglia 商品可以直接向品牌供应商订", idx["files"],
                       sum(1 for x in rows if x.get("brand"))))
        except Exception as e:
            log(tr("⚠ 品牌供应商配单文件读不了：{0}", e))
        # 在途（已经订了还没到货）：确定建议箱数时扣掉（init_boxes）
        transit = None
        try:
            transit = tr_fut.result()
            # DETERSIVO 没入库的也算在途，但这几天刚比完价的（就是这次要重新检查的单）和「上周没到的」勾过的不扣两次
            transit = REC.for_check(transit, settings.get("wholesale_root") or None)
        except Exception as e:
            log(tr("⚠ 在途（RECORD ORDINE）读不了：{0}", e))
        n_tr = 0
        deduct = REC.deduct_on(settings)          # 开关关了：在途只显示，不扣
        for x in rows:
            t_ = REC.lookup(transit, x.get("store"), x.get("ean"), x.get("code")) if (transit and deduct) else None
            x.pop("transit_pcs", None)
            if t_:
                x["transit_pcs"] = float(t_["pcs"])
                n_tr += 1
        if n_tr:
            log(tr("在途：{0} 个商品已经订了还没到货，建议箱数里扣掉了", n_tr))
        # 同一批 DETERSIVO 货到了、这个没到（批发商缺货）：不算在途，详情栏标「实际没到」
        miss = REC.missing_by_item((transit or {}).get("deter_missing"))
        n_miss = 0
        for x in rows:
            x.pop("deter_missing", None)
            m_ = miss.get((str(x.get("store")), REC.ean_key(x.get("ean"))))
            if m_:
                x["deter_missing"] = REC.missing_text(m_)
                n_miss += 1
        if n_miss:
            log(tr("在途：{0} 个商品上次 DETERSIVO 那批货到了它没到（批发商缺货），不算在途", n_miss))
        attach_stock_reports(settings, rows, log)
        q_files, q_end = q_fut.result()
        n_q, n_files = apply_quotes(settings, rows, price_dir, log, files=q_files)
        if n_files:
            log(tr("[检查清单] 读报价用了 {0:.0f} 秒（和数据库同时读）", q_end - t_q))
        progress.post_step(3, "done", tr("{0} 份报价", n_files) if n_files else tr("没有报价，用数据库"), "")
        progress.post_step(4, "running", "", "")
        progress.post_progress(95)
        return rows, dict(stores=[x["store"] for x in lists], days=days, cycle=cycle,
                          units={x["store"]: x["unit"] for x in lists},
                          files={x["store"]: x["path"] for x in lists}, snap=snap,
                          quoted=n_q, quote_files=n_files,
                          quote_labels=list(q_files.keys()) if q_files else [],
                          store=lists[0]["store"], transit=transit)
    finally:
        pass                             # 读报价的线程留着下次用，不关


_QPOOL = []


def _quotes_pool():
    """读报价 / 查供应商编号用的两条线程：建一次一直用（不退出）"""
    if not _QPOOL:
        from concurrent.futures import ThreadPoolExecutor
        _QPOOL.append(ThreadPoolExecutor(max_workers=2, thread_name_prefix="quotes"))
    return _QPOOL[0]


def read_quotes(settings, price_dir, log):
    """读 price_dir 里的全部报价：{供应商名: {条码: 报价}}；没有文件夹返回 None。可以在后台线程里跑"""
    if not price_dir or not os.path.isdir(price_dir):
        return None
    com = False
    try:                        # 个别报价还要用 Excel 算公式：后台线程里先准备好 Excel 调用
        import pythoncom
        pythoncom.CoInitialize()
        com = True
    except Exception:
        pass
    try:
        return read_quote_files(settings, price_dir, log)
    finally:
        if com:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def apply_quotes(settings, rows, price_dir, log, files=False):
    """读 price_dir 里的报价，检查清单的行改用最便宜那家的每箱件数和件价：(改了几行, 读了几份报价)
    files：已经提前读好的报价（read_quotes 的结果）；不给就现在读"""
    if files is False:
        files = read_quotes(settings, price_dir, log)
    if files is None:
        log(tr("[检查清单] 没找到供应商报价文件夹，箱规和件价用数据库的"))
        return 0, 0
    import price_check as PC
    if not files:
        log(tr("[检查清单] 供应商报价文件夹里没有报价，箱规和件价用数据库的"))
        return 0, 0
    best = PC.best_quotes(files)
    # 同一个商品几个条码：报价里没有这个条码、有同一商品的另一个 → 也算有报价（比价时按那个条码订，2026-12-01）
    eans = [str(x.get("ean") or "").strip() for x in rows]
    bare = {str(k).lstrip("0") for k in best}
    lack = [e for e in eans if e and e not in best and e.lstrip("0") not in bare]      # 前面多几个 0 的不算没有
    via = {}
    if lack:
        import service as SV
        best, via = PC.link_barcodes(best, SV.barcode_links(lack, settings, log), eans)
        if via:
            log(tr("[检查清单] {0} 个商品报价里是同一商品的另一个条码（比价时按那个条码订）：{1}", len(via),
                   "、".join(f"{e} → {a}" for e, a in list(via.items())[:8]) + (" …" if len(via) > 8 else "")))
    n = PC.apply_quotes(rows, best)
    for x in rows:                                  # 这几家报价里都没有（比价时会成为缺失）
        x["in_quote"] = bool(x.get("quote_sup"))
        x.pop("quote_ean", None)
        if str(x.get("ean") or "").strip() in via:
            x["quote_ean"] = via[str(x.get("ean") or "").strip()]
    diff = sum(1 for x in rows if x.get("quote_sup") and x.get("db_pack") and abs(x.get("quote_pack", x["pack"]) - x["db_pack"]) > 1e-9)
    log(tr("[检查清单] {0} 份报价：{1} 个商品改用最便宜那家的件价（箱数照数据库箱规），其中 {2} 个报价箱规和数据库不一样",
           len(files), n, diff))
    return n, len(files)


def read_quote_files(settings, price_dir, log):
    import service as SV
    import supplier_names as SN
    import workspace as W
    files = {}
    for f in sorted(os.listdir(price_dir)):
        low = f.lower()
        if not low.endswith((".xlsx", ".xls")) or f.startswith(("~", "$")) or not W.is_price_name(f):
            continue
        try:
            name = SN.label_of(f, settings)
            files[name if name not in files else f"{name} ({SN.stem(f)})"] = SV.read_price_file(os.path.join(price_dir, f))
        except Exception as e:
            log(tr("⚠ 报价文件读不了，跳过：{0}（{1}）", f, e))
    return files


# ===================================================================== 审核规则（建议箱数）
def review(settings, rows, meta=None):
    """检查结果 → 每行的清单箱数 / 建议箱数 / 确定箱数 + 判断（和界面打开检查窗口时一样：init_boxes）"""
    import check_rules as CR
    CR.init_boxes(rows, None, algo_params(settings), settings.get("reorder") or {})
    for x in rows:
        x["verdict"] = R.review_verdict(x["lbox"], x["fbox"], False, x.get("in_db", True), None, tr("照清单订"))[0]
    return rows


# ===================================================================== 审计日志
def audit(actor, via, command, detail=None, result=None):
    """谁（actor）、从哪（via：desktop / cli / agent）、做了什么（command + detail）、结果（result）。
    一行一条 JSON，只加不改：logs/audit.jsonl（以后搬到采购服务器统一记）。写不了不影响业务"""
    import json
    from datetime import datetime
    try:
        from settings import app_dir
        d = os.path.join(app_dir(), "logs")
        os.makedirs(d, exist_ok=True)
        line = json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), "actor": actor, "via": via,
                           "command": command, "detail": detail, "result": result}, ensure_ascii=False, default=str)
        with open(os.path.join(d, "audit.jsonl"), "a", encoding="utf-8", newline="") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ===================================================================== 门店扫码枪：往期订货反馈
def publish_store_result(settings, summary, log=print, actor=None, via="desktop", session=None):
    """比价 / 修改分配存好以后：把每个商品在哪家订的、订了几件、没订到的原因写回这家店的扫码枪清单
    （门店扫码枪「Ordini passati」看得到）。写不了只记日志，不影响比价。返回写了几个商品"""
    import store_feedback as SF
    try:
        n = SF.publish(settings, summary, log=log, session=session)
    except Exception as e:
        log(f"⚠ 扫码枪清单的比价结果没写回平台：{e}")
        return 0
    if n:
        audit(actor, via, "publish_store_result", {"history_id": (summary or {}).get("history_id"),
                                                   "main_file": (summary or {}).get("main_file")}, {"lines": n})
    return n


def publish_store_result_later(summary, log=print, settings=None):
    """service 里比价存好以后调：放后台线程（连不上平台不拖慢比价）"""
    import threading
    if os.environ.get("PYTEST_CURRENT_TEST"):        # 跑测试时别连真的平台
        return

    def run():
        try:
            from settings import load_settings
            publish_store_result(settings or load_settings(), summary, log=log)
        except Exception as e:
            log(f"⚠ 扫码枪清单的比价结果没写回平台：{e}")
    threading.Thread(target=run, name="store-result", daemon=True).start()


# ===================================================================== 订单跟踪
def tracking_store(settings, me=None):
    """打开共享的订单跟踪（没设置文件夹抛错）"""
    import order_record as REC
    import order_tracking as OT
    folder = REC.tracking_folder(settings)
    if not folder:
        raise RuntimeError(tr("还没设置订单跟踪文件夹（采购订单跟踪 → 设置）"))
    cfg = settings.get("tracking") or {}
    me = (me or cfg.get("me") or settings.get("user_name") or OT.default_me()).strip()
    return OT.Store(folder, me=me).reload()


def list_drafts(st):
    """待登记（程序生成、还没确认已下单）的订单"""
    import order_tracking as OT
    return [dict(o, id=oid) for oid, o in st.orders.items() if OT.is_draft(o)]


def confirm_orders(st, ids, via="desktop", today=None, buyer=None):
    """确认已下单：待登记 → 已下单（下单日期 = 今天）。返回确认了几张；记审计日志"""
    import order_tracking as OT
    ids = list(ids)
    n = OT.confirm_drafts(st, ids, today=today, buyer=buyer)
    audit(st.me, via, "confirm_orders", {"ids": ids}, {"confirmed": n})
    return n


# ===================================================================== 门店端「Arrivi」（门店第 1 阶段：到货收货）
def portal_apply_receipts(settings, st, receipts, nxt, via="desktop", log=print):
    """
    门店在门店端登记的收货（portal_sync.pull 取回来的）写进订单跟踪：和「确认收货」同一种登记，by 写「名字（门店）」，
    每条记 portal_id，同一条不会写两次。取到哪了记在 settings["portal_sync"]["cursor"]（调用的人负责存设置）。
    → {"receipts": 写了几条, "orders": [(单号, 字段, [平台收货])], "skipped": [(平台收货, 原因)], "cursor": 号}
    """
    import portal_sync as PS
    # 门店在门店端手动加的单（程序里没有）：第一次有收货时在订单跟踪里建这张单（记 portal_ext，下次认得）
    known = {str(o.get("portal_ext")): oid for oid, o in st.orders.items() if o.get("portal_ext")}
    receipts = [dict(rc) for rc in receipts or []]
    made = []
    for rc in receipts:
        ext = str(rc.get("extId") or "")
        if rc.get("manual") and ext and ext not in st.orders:
            if ext not in known:
                known[ext] = st.add(PS.manual_order(rc))
                made.append(known[ext])
            rc["extId"] = known[ext]
    if made:
        audit(st.me, via, "portal_manual_orders", {"orders": made})
        log(f"门店端：门店手动加的 {len(made)} 张单写进了订单跟踪（备注「门店手动加的单」）")
    ch, skipped = PS.changes_for(st, receipts)
    if ch:
        st.set_many([(oid, f) for oid, f, _ in ch], src="portal")
        audit(st.me, via, "portal_apply_receipts",
              {"receipts": [rc.get("id") for _, _, rcs in ch for rc in rcs]},
              {"orders": [oid for oid, _, _ in ch]})
    for rc, why in skipped:
        log(f"⚠ 门店收货没写进订单跟踪：{rc.get('supplier') or ''} #{rc.get('id')}：{why}")
    PS.cfg(settings)["cursor"] = int(nxt or 0)
    return {"receipts": sum(len(rcs) for _, _, rcs in ch), "orders": ch, "skipped": skipped, "cursor": int(nxt or 0)}


def portal_pull_receipts(settings, st, via="desktop", session=None, log=print):
    """取回门店登记的收货并写进订单跟踪（命令行 / 后台用；界面先在后台取、再在界面线程里 portal_apply_receipts）"""
    import portal_sync as PS
    receipts, nxt = PS.pull(settings, PS.cfg(settings).get("cursor") or 0, session=session)
    return portal_apply_receipts(settings, st, receipts, nxt, via=via, log=log)


def portal_publish_orders(settings, rows, transit, via="desktop", session=None, log=print):
    """
    订单跟踪里没到货的门店单（带订单文件里的明细）整份发到门店端。订单跟踪没读到（rows 空）就不发，
    免得把平台上的单全关掉。→ {"written", "closed", "skipped": [说明]}
    """
    import order_record as REC
    import portal_sync as PS
    if not rows:
        return {"written": 0, "closed": 0, "skipped": [], "sent": False}
    orders, skipped = PS.build_snapshot(rows, transit, REC.Index(REC.cache_path()).data)
    res = PS.push(settings, orders, PS.cfg(settings).get("cursor") or 0, session=session)
    for x in skipped:
        log("⚠ " + x)
    audit(None, via, "portal_publish_orders", {"orders": len(orders)},
          {"written": res.get("written"), "closed": res.get("closed"), "skipped": len(skipped)})
    return {"written": res.get("written", 0), "closed": res.get("closed", 0), "skipped": skipped, "sent": True,
            "bookings": list(res.get("bookings") or [])}


def portal_apply_bookings(st, bookings, via="desktop", now=None, log=print):
    """
    门店在门店端 / 扫码枪上给单约的卸货（portal_publish_orders 回来的 bookings）写进订单：和预约平台查到的一样
    （o["booking"]、约好的日期写进预计到货）。只改有变化的。→ [(单号, 字段)]
    """
    import booking_api as BA
    import order_tracking as OT
    changes = []
    for b in bookings or []:
        oid = b.get("extId")
        o = st.orders.get(oid)
        if not o:
            continue
        f = BA.changes_from(o, b, now=now)
        if f:
            if "booking" in f and not (o.get("booking") or {}).get("by"):
                f["booking"]["by"] = "门店"
            changes.append((oid, f))
    if changes:
        st.set_many(changes, src="booking")
        audit(st.me, via, "portal_apply_bookings", {"orders": [oid for oid, _ in changes]})
        for oid, f in changes:
            o = st.orders.get(oid) or {}
            log(f"门店约了卸货：{o.get('supplier') or ''} · {OT.store_label(o)} → {BA.text(f.get('booking') or o.get('booking'))}")
    return changes


def portal_receipt_photo(settings, portal_id, path, via="desktop"):
    """门店收货拍的 bolla 照片存到 path（JPEG）。平台上没有 → None；有 → path"""
    import portal_sync as PS
    data = PS.photo(settings, portal_id)
    if not data:
        return None
    with open(path, "wb") as f:
        f.write(data)
    audit(None, via, "portal_receipt_photo", {"receipt": portal_id, "path": path})
    return path


def products_publish(settings, db=None, via="desktop", session=None, log=print):
    """扫码枪「Scheda prodotto」：全部商品（名称、卖价、特价、各门店库存、各店近 24 个月月销量）发到预约平台（product_publish）。
    → {"rows", "parts", "removed"}。数据库只读；读不到商品就不发（不会把平台上的清空）"""
    import product_publish as PP
    import reorder_service as R
    own = db is None
    db = db or R.make_db((settings or {}).get("db") or None)
    try:
        rows = PP.read_rows(db, log=log)
        try:
            data_date = str(R.sales_latest(db) or "")[:10] or None
        except Exception:                           # noqa: BLE001  没有日期就不写
            data_date = None
        month = None
        if (settings or {}).get("product_sales", True):
            # 每家店近 24 个月月销量（2026-12-10 用户：Scheda prodotto 要看所有商品的销量）；查不动只是这次不发销量
            try:
                sales, month = PP.read_sales(db, [r[1] for r in rows], log=log)
                PP.add_sales(rows, sales)
            except Exception as e:                  # noqa: BLE001
                month = None
                log(f"扫码枪商品信息：销量没读到，这次只发价格和库存（{R.db_error_text(e)}）")
        res = PP.push(settings, rows, data_date, session=session, sales_month=month, log=log)
    finally:
        if own:
            try:
                db.engine.dispose()
            except Exception:
                pass
    audit(None, via, "products_publish", None, res)
    log(f"扫码枪商品信息发好了：{res['rows']} 个商品（{res['parts']} 段）")
    return res


# ===================================================================== 门店调货（第 1 期，2026-12-05）
def transfer_book(settings, me=None):
    """打开共享的调货单记录（订单跟踪文件夹里的 Trasferimenti (programma)；没设置文件夹抛错）"""
    import transfer_flow as TF
    if not TF.folder_of(settings):
        raise RuntimeError(tr("还没设置订单跟踪文件夹（采购订单跟踪 → 设置），调货单没地方记"))
    return TF.load(settings, me=me)


def transfers_create(settings, book, suggestions, via="desktop", min_sheet=None):
    """SELL OUT 调货建议 → 每对门店一张草稿（不调出 / 不调入的店去掉、已经在调的商品不再出、一张不到 € 50 不出）。
    → (新编号, 撤销步骤, 草稿)"""
    import transfer_flow as TF
    sheets = TF.from_suggestions(suggestions, settings, book, min_sheet)
    if not sheets:
        return [], [], []
    ids, undo = book.create_many(sheets)
    audit(book.me, via, "transfers_create", {"sheets": [(s["frm"], s["to"], len(s["lines"])) for s in sheets]},
          {"ids": ids, "value": round(sum(s["value"] for s in sheets), 2)})
    return ids, undo, sheets


def transfers_read_sheet(settings, path, frm=None, to=None, db=None):
    """手动调货单：上传的 Excel / CSV → 预览（transfer_import.build：合并同一个商品、配上数据库资料、每行要核对的问题）。
    数据库只读；连不上照样出预览（全部标「没核对商品资料」）。不改任何东西"""
    import transfer_import as TI
    got = TI.read_sheet(path)
    info, db_error = None, None
    try:
        info = transfers_lookup(settings, got["rows"], db=db)
    except Exception as e:                         # noqa: BLE001  数据库连不上：预览里每行标出来
        db_error = str(e)
    out = TI.build(got["rows"], frm, to, info)
    out.update(file=path, read=len(got["rows"]), has_stores=got["has_stores"], info=info, raw=got["rows"],
               db_error=db_error)
    return out


def transfers_lookup(settings, rows, db=None):
    """手动调货单的商品在数据库（只读）里按 EAN / 编号查：名称、大类、供应商、进价、各店库存（transfer_import.lookup）"""
    import transfer_import as TI
    own = db is None
    if own:
        import reorder_service as R
        db = R.make_db((settings or {}).get("db") or None)
    try:
        return TI.lookup(db, rows)
    finally:
        if own:
            try:
                db.engine.dispose()
            except Exception:
                pass


def transfers_manual(settings, book, sheets, note="", approve=True, via="desktop", today=None):
    """
    手动调货单（上传的调货单 / 手动加的商品，transfer_import.sheets_of 的结果）→ 每对门店一张。
    approve=True：直接「待拣货」（同步后调出店扫码枪上看得到）；False：草稿（在调货页再批准）。
    → (新编号, 撤销步骤)
    """
    import transfer_flow as TF
    sheets = [dict(s, note=(note or "").strip()[:120]) for s in sheets or [] if s.get("lines")]
    for s in sheets:
        if int(s["frm"]) == int(s["to"]):
            raise ValueError("调出、调入是同一家店")
        for x in s["lines"]:
            if not 0 < int(x["qty"]) <= TF.MAX_LINE_QTY:
                raise ValueError(f"{x.get('name') or x.get('code')}：件数 {x['qty']} 不对")
    if not sheets:
        return [], []
    ids, undo = book.create_many(sheets, src="manual")
    if approve:
        undo = undo + book.approve_many(ids, today=today)
    audit(book.me, via, "transfers_manual", {"sheets": [(s["frm"], s["to"], len(s["lines"])) for s in sheets],
                                             "approve": approve, "note": note},
          {"ids": ids, "value": round(sum(float(s.get("value") or 0) for s in sheets), 2)})
    return ids, undo


def transfer_settings(settings):
    """全部调货设置（「调货」页 →「调货设置」）：门店、SELL OUT 调货建议、调货单、订货时的调货（总仓采购 / DETERSIVO）"""
    import bal_actions as BA
    import transfer_flow as TF
    import transfers as TR
    so = (settings or {}).get("store_orders") or {}
    return {"no_out": sorted(TF.no_out(settings)), "no_in": sorted(TF.no_in(settings)),
            "suggest": BA.suggest_params(settings), "rules": TF.rules(settings),
            "so_transfer": TR.config(so.get("transfer")), "ws_transfer": TR.config(TR.wholesale_raw(settings))}


def transfer_settings_apply(settings, values, via="desktop"):
    """
    改调货设置（只改 values 里给了的块；不存文件，调用的人存 settings.json）。
    values = transfer_settings() 那样的字典（可以只给一部分；suggest / rules 里只给要改的键）。→ 改完的全部设置
    """
    import bal_actions as BA
    import transfer_flow as TF
    import transfers as TR
    v = dict(values or {})
    tf = TF.cfg(settings)
    before = transfer_settings(settings)
    for k in ("no_out", "no_in"):
        if k in v:
            tf[k] = sorted({int(x) for x in v[k] or []})
    if "suggest" in v:
        cur = dict(tf.get("suggest") or {})
        for k, x in (v["suggest"] or {}).items():
            if k in BA.SUGGEST_KEYS:
                f = float(x)
                if f < 0 or (k == "keep_share" and f > 1):
                    raise ValueError(f"{k} = {x} 不对")
                cur[k] = f
        tf["suggest"] = cur
    if "rules" in v:
        cur = dict(tf.get("rules") or {})
        for k, x in (v["rules"] or {}).items():
            if k in TF.RULE_KEYS:
                f = float(x)
                if f < 0:
                    raise ValueError(f"{k} = {x} 不对")
                cur[k] = f if k == "min_sheet" else int(f)
        tf["rules"] = cur
    if "so_transfer" in v:
        so = settings.setdefault("store_orders", {})
        so["transfer"] = dict(TR.config(so.get("transfer")), **(v["so_transfer"] or {}))
    if "ws_transfer" in v:
        settings["wholesale_transfer"] = dict(TR.config(TR.wholesale_raw(settings)), **(v["ws_transfer"] or {}))
    TF.configure(settings)
    after = transfer_settings(settings)
    if not via.endswith("preview"):                  # MCP 先在副本上试的不记
        audit(None, via, "transfer_settings", {k: after[k] for k in after if after[k] != before[k]})
    return after


def transfers_edit(book, tid, lines, note=None, via="desktop"):
    undo = book.edit(tid, lines, note)
    audit(book.me, via, "transfers_edit", {"id": tid, "lines": len(lines)})
    return undo


def transfers_approve(book, ids, via="desktop", today=None):
    """批准（下一次同步发到门店扫码枪）→ 撤销步骤"""
    undo = book.approve_many(list(ids), today=today)
    audit(book.me, via, "transfers_approve", {"ids": list(ids)}, {"approved": len(undo)})
    return undo


def transfers_cancel(book, ids, why="", via="desktop"):
    undo = book.cancel_many(list(ids), why=why)
    audit(book.me, via, "transfers_cancel", {"ids": list(ids), "why": why}, {"cancelled": len(undo)})
    return undo


def transfers_close(book, ids, why="", via="desktop"):
    """关单（接受差异 / 已经处理好了）。没走完的单门店那边一起关掉（下一次同步）"""
    undo = book.close_many(list(ids), why=why)
    audit(book.me, via, "transfers_close", {"ids": list(ids), "why": why}, {"closed": len(undo)})
    return undo


def transfers_undo(book, steps, via="desktop"):
    book.undo(steps)
    audit(book.me, via, "transfers_undo", {"steps": [list(x[:3]) for x in steps or []]})


def transfers_sync(settings, book, db=None, via="desktop", session=None, log=print, publish=True, today=None):
    """
    和门店扫码枪同步一次：① 取回门店的拣货 / 收货（平台事件，取到哪记在 settings["transfer_flow"]["cursor"]，
    调用的人负责存设置）② 数据库里认 DDT（db 给了才认；查不了只记日志）③ 四个数都对上的自动关单
    ④ 批准了的单整份发到平台（publish）。→ {"events", "ddt": [(编号, DDT)], "closed": [编号], "sent", "ddt_error"}
    """
    import transfer_flow as TF
    c = TF.cfg(settings)
    book.reload()
    events, nxt = TF.pull(settings, c.get("cursor") or 0, session=session)
    n = book.apply_events(events)
    c["cursor"] = int(nxt or 0)
    out = {"events": n, "ddt": [], "closed": [], "sent": None, "ddt_error": None}
    if db is not None:
        try:
            out["ddt"] = TF.match_ddt(book, db, today=today, log=log)
        except Exception as e:
            out["ddt_error"] = str(e)
            log(tr("⚠ 调货单的 DDT 这次没认（数据库查不了）：{0}", R.db_error_text(e)))
    out["closed"] = TF.auto_close(book)
    if publish:
        info = None
        if db is not None:                       # 分类名字 + DDT 清单要的商家编号 / 编码 / 库存（查不了照样发）
            try:
                info = TF.ddt_info(db, book)
            except Exception as e:               # noqa: BLE001
                log(tr("⚠ 调货单的分类名字 / DDT 清单资料这次没查到（照样发）：{0}", R.db_error_text(e)))
        out["sent"] = TF.push(settings, book, c["cursor"], session=session, info=info)
    audit(book.me, via, "transfers_sync", {"cursor": c["cursor"]},
          {"events": n, "ddt": out["ddt"], "closed": out["closed"], "sent": out["sent"]})
    return out


def transfers_from_order(settings, moves, label="", via="desktop", log=print, today=None, sync=True, session=None):
    """
    订货时算出来的门店间调货（生成订单 / DETERSIVO 开始比价，和导出的调货单 Excel 同一份）→ 调货单，直接「待拣货」
    （用户 2026-12-08：订货审核时看过了，不用再批；同一天同两家店合成一张）。sync = 记好以后马上和门店同步一次
    （发到扫码枪）。做不成只记日志、返回 error，不挡生成订单（Excel 调货单照样有）。
    → {"created", "merged", "skipped", "undo", "sent", "error"}
    """
    import transfer_flow as TF
    out = {"created": [], "merged": [], "skipped": [], "undo": [], "sent": None, "error": None}
    sheets = TF.from_order(moves)
    if not sheets:
        return out
    if (settings or {}).get("_dry_run"):
        log(tr("[演练] 订货时的调货不写进门店调货（{0} 张）", len(sheets)))
        return out
    try:
        book = transfer_book(settings)
        res = TF.add_order(book, sheets, label=label, today=today)
    except Exception as e:                      # noqa: BLE001  没设置订单跟踪文件夹 / 文件夹打不开
        out["error"] = str(e)
        log(tr("⚠ 订货时的调货没写进「门店调货」（只有 Excel 调货单）：{0}", e))
        return out
    out.update(res)
    audit(book.me, via, "transfers_from_order", {"label": label, "sheets": [(s["frm"], s["to"], len(s["lines"])) for s in sheets]},
          {"created": res["created"], "merged": res["merged"], "skipped": len(res["skipped"])})
    if res["created"] or res["merged"]:
        log(tr("✔ 门店调货：新开 {0} 张、并进 {1} 张（待拣货，门店扫码枪上看得到）", len(res["created"]), len(res["merged"])))
    for frm, to, name in res["skipped"][:10]:
        log(tr("⚠ 调货 {0} → {1}「{2}」今天已经在调（门店拣过了），这次没再出", TF.store_name(frm), TF.store_name(to), name))
    import booking_api as BA
    if sync and (res["created"] or res["merged"]) and BA.ready(settings):
        try:
            out["sent"] = transfers_sync(settings, book, via=via, session=session, log=log)["sent"]
        except Exception as e:                  # noqa: BLE001  平台没更新 / 连不上：下次「和门店同步」再发
            log(tr("⚠ 调货单这次没发到门店扫码枪（下次「和门店同步」再发）：{0}", e))
    return out


def transfers_export_ddt(settings, book, tid, path, db=None, via="desktop"):
    """导出 ERP 能导入的调货 Excel（格式照 ERP 导出的 1323361.xlsx）。数据库查不了也照导，商家编号用 SELL OUT 带来的"""
    import transfer_flow as TF
    t = book.trs[tid]
    prods, stock = {}, {}
    if db is not None:
        try:
            prods, stock = TF.ddt_extra(db, t)
        except Exception:
            pass
    TF.export_ddt(t, path, prods, stock)
    audit(book.me, via, "transfers_export_ddt", {"id": tid, "path": path})
    return path


# ===================================================================== 邮件（第 1 阶段：只读摸底）
def mail_password(address):
    import credentials
    import mail_client as MC
    return credentials.get(MC.cred_name(address))


def mail_save_account(settings, address, password=None, host=None, port=None, store=False):
    """加 / 改一个邮箱：地址、服务器存设置，安全密码存本机保管处（password=None 不改密码）"""
    import credentials
    import mail_client as MC
    address = (address or "").strip()
    if not address or "@" not in address:
        raise ValueError(tr("邮箱地址不对：{0}", address))
    box = settings.setdefault("mail", {}).setdefault("accounts", [])
    acc = next((a for a in box if (a.get("address") or "").lower() == address.lower()), None)
    if acc is None:
        acc = {"address": address}
        box.append(acc)
    acc["host"] = (host or acc.get("host") or MC.DEFAULT_HOST).strip()
    acc["port"] = int(port or acc.get("port") or MC.DEFAULT_PORT)
    if store is not False:                       # 门店：没写门店的信算哪家（None = 不设，几家店都管）
        acc["store"] = store or ""
    if password is not None:
        credentials.set(MC.cred_name(address), password)
    return acc


def mail_remove_account(settings, address):
    import credentials
    import mail_client as MC
    box = (settings.get("mail") or {}).get("accounts") or []
    settings.setdefault("mail", {})["accounts"] = [a for a in box if (a.get("address") or "").lower() != address.lower()]
    credentials.delete(MC.cred_name(address))


def mail_test(settings, address, smtp_factory=None):
    """测试连接：收信（IMAP）+ 发信（SMTP 只登录、不发信）。返回给人看的两行；有一样不行抛 mail_client.MailError"""
    import mail_client as MC
    recv = _imap_test(settings, address)
    acc = next(a for a in MC.accounts(settings) if a["address"].lower() == address.lower())
    try:
        send = _smtp_test(settings, acc, mail_password(address), smtp_factory)
    except MC.MailError as e:
        raise MC.MailError(recv + "\n" + str(e))
    return recv + "\n" + send


def _smtp_test(settings, acc, pw, smtp_factory=None):
    """发信服务器登录一下：密码被拒先换另一个阿里地址试，能登录就记进设置（以后发信用它）"""
    import smtplib
    import mail_client as MC
    import mail_send as MS
    host, port = MS.smtp_of(acc)
    try:
        MS.smtp_check(acc, pw, smtp_factory)
        return tr("✔ 发信：能登录 {0}（只测登录，没发信）", host)
    except smtplib.SMTPAuthenticationError:
        alt = MS.SMTP_ALT.get(host.lower())
        if alt:
            try:
                MS.smtp_check(acc, pw, smtp_factory, host=alt)
            except (smtplib.SMTPException, OSError):
                pass
            else:
                box = (settings.get("mail") or {}).get("accounts") or []
                for a in box:
                    if (a.get("address") or "").lower() == acc["address"].lower():
                        a["smtp"] = alt
                return tr("✔ 发信：能登录 {0}（发信服务器已改成它，只测登录，没发信）", alt)
        raise MC.MailError(tr("✘ 发信：{0} 拒绝了密码。收信能登录说明密码是对的，可能是这个邮箱没开 SMTP："
                              "请在阿里邮箱网页版「设置 → 客户端设置」里打开 SMTP，或者用网页版生成的安全密码再试", host))
    except (smtplib.SMTPException, OSError) as e:
        raise MC.MailError(tr("✘ 发信：连不上 {0}:{1}（{2}）。可能是网络 / 防火墙挡了 {1} 端口", host, port, e))


def _imap_test(settings, address):
    """收信测试：返回给人看的一句话；失败抛 mail_client.MailError"""
    import mail_client as MC
    acc = next(a for a in MC.accounts(settings) if a["address"].lower() == address.lower())
    pw = mail_password(address)
    try:
        nf, n = MC.test_account(acc, pw)
        return tr("✔ 收信：{0} 个文件夹，收件箱 {1} 封", nf, n)
    except MC.LoginFailed:
        why, host = MC.diagnose_login(acc, pw)               # 登录被拒：分清是密码不对还是没开 IMAP
    if why == "other_host":                                  # 换个服务器地址就行：直接改好
        mail_save_account(settings, address, None, host, acc["port"])
        nf, n = MC.test_account(dict(acc, host=host), pw)
        return tr("✔ 收信：{0} 个文件夹，收件箱 {1} 封（服务器已改成 {2}）", nf, n, host)
    if why == "no_imap":
        raise MC.MailError(tr("{0}：密码是对的（用 POP3 能登录，就是大家邮件软件现在收信的方式），但这个邮箱还没开 IMAP。"
                              "请在阿里邮箱网页版「设置」里打开 IMAP（客户端设置 / POP3·IMAP 那一项）；找不到的话请管理员在后台"
                              "给这个账号开通 IMAP。打开 IMAP 不影响大家现在用 POP3 收信。", address))
    if why == "bad_password":
        raise MC.MailError(tr("{0}：密码不对（用 POP3 也登录不了）。请重新填一次登录密码，或者用网页版生成的安全密码。", address))
    raise MC.MailError(tr("{0}：登录被拒，原因看不出来（POP3 服务器也连不上）。请检查网络，或者把这个提示发给管理员。", address))


def mail_survey(settings, out_dir, days=28, log=print, progress=None, cancel=None, actor=None, via="desktop"):
    """邮件摸底（只读）：所有设置了的邮箱，收件箱 + 已发送，最近 days 天的信头 → Excel。返回 (路径, 信数, 错误)"""
    import mail_client as MC
    from datetime import datetime
    accs = MC.accounts(settings)
    if not accs:
        raise RuntimeError(tr("还没设置邮箱（系统设置 → 邮箱）"))
    rows, summary, errors = MC.survey(accs, mail_password, days=days, log=log, progress=progress, cancel=cancel)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"邮件摸底_{datetime.now():%Y%m%d_%H%M}.xlsx")
    MC.write_survey(path, rows, summary, days)
    audit(actor or settings.get("user_name") or "", via, "mail_survey",
          {"mailboxes": [a["address"] for a in accs], "days": days}, {"mails": len(rows), "errors": len(errors)})
    return path, len(rows), errors


# ===================================================================== 邮件 → 订单跟踪（2026-11-07）
MAIL_TRACK_DAYS = 21


def _mail_ignored_path():
    from settings import app_dir
    return os.path.join(app_dir(), "cache", "mail_ignored.json")


def mail_ignored():
    """这台电脑点过「忽略」的建议（键的集合）"""
    import json
    try:
        with open(_mail_ignored_path(), encoding="utf-8") as f:
            return set(json.load(f))
    except (OSError, ValueError):
        return set()


def mail_ignore(keys):
    import json
    keys = mail_ignored() | set(keys)
    p = _mail_ignored_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        json.dump(sorted(keys), f, ensure_ascii=False)
    return len(keys)


def mail_tracking(settings, st=None, days=None, log=print, progress=None, cancel=None, actor=None, via="desktop",
                  factory=None, today=None):
    """
    读所有邮箱（收件箱 + 已发送）最近 days 天的信头（只读，读过的有缓存），对到订单跟踪 → 建议（还没改任何东西）。
    返回 {"suggest", "missing", "dups", "mails", "errors", "store"}
    """
    import mail_client as MC
    import mail_match as MM
    accs = MC.accounts(settings)
    if not accs:
        raise RuntimeError(tr("还没设置邮箱（系统设置 → 邮箱）"))
    st = st or tracking_store(settings)
    days = int(days or (settings.get("mail") or {}).get("track_days") or MAIL_TRACK_DAYS)
    from settings import app_dir
    mails, errors = MC.collect(accs, mail_password, days=days, cache_dir=os.path.join(app_dir(), "cache", "mail"),
                               log=log, progress=progress, cancel=cancel, factory=factory, today=today)
    own = {a["address"].lower() for a in accs}
    ign = mail_ignored()
    stores = {a["address"].lower(): a.get("store") for a in accs}
    import mail_send as MS
    for code, addr in MS.senders(settings).items():          # 门店自己的订单邮箱收到的信 = 这家店（2026-11-25）
        if code != "BMS" and not stores.get(addr.lower()):
            stores[addr.lower()] = code
    import mail_link as ML
    try:
        ks = ML.keys(settings)
    except Exception:
        ks = {}
    bodies = _bodies_load()

    def put(m, v):
        if isinstance(v, dict):                       # 正文 + 附件都读过（2026-11-25 起）
            m["body"], m["att_text"], m["_texts"] = v.get("b") or "", v.get("a") or "", True
        elif v is not None:
            m["body"] = v                             # 以前只读过正文
    for m in mails:
        put(m, bodies.get(_body_key(m)))
    res = MM.analyze(mails, st, own, stores, today=today, ignored=ign, ks=ks)
    # 确认 / 发货信是哪家店的单说不清 → 读正文和附件（PDF / Excel / Word，只读）看收货抬头和地址，再对一次
    tried = set()
    for _round in range(3):
        need = [e["row"] for e in res["events"] if (e.get("need_text") or e.get("need_body"))
                and _body_key(e["row"]) not in tried]
        if not need:
            break
        tried.update(_body_key(m) for m in need)
        got = 0
        for acc in accs:
            rows = [m for m in need if (m.get("mailbox") or "").lower() == acc["address"].lower()]
            if not rows:
                continue
            try:
                txt = MC.fetch_texts(acc, mail_password(acc["address"]), rows, factory=factory)
            except Exception as e:
                log(f"  ⚠ {acc['address']}：读正文 / 附件失败（{e}）")
                continue
            for m in rows:
                t = txt.get((m.get("folder"), str(m.get("uid"))))
                if t is not None:
                    bodies[_body_key(m)] = t
                    put(m, t)
                    got += 1
        if not got:
            break
        _bodies_save(bodies)
        log(tr("  读了 {0} 封确认 / 发货信的正文和附件，按收货抬头和地址认门店", got))
        res = MM.analyze(mails, st, own, stores, today=today, ignored=ign, ks=ks)
    res["dups"] = MM.dup_suggestions(st, ign)
    res["mails"], res["errors"], res["store"] = len(mails), errors, st
    audit(actor or st.me, via, "mail_tracking", {"mailboxes": [a["address"] for a in accs], "days": days},
          {"mails": len(mails), "suggest": len(res["suggest"]), "missing": len(res["missing"]), "dups": len(res["dups"]),
           "pending": len(res.get("pending") or []),
           "errors": len(errors)})
    return res


def _bodies_path():
    from settings import app_dir
    return os.path.join(app_dir(), "cache", "mail_bodies.json")


def _body_key(m):
    return f"{(m.get('mailbox') or '').lower()}|{m.get('folder')}|{m.get('uid')}"


def _bodies_load():
    import json
    try:
        with open(_bodies_path(), encoding="utf-8") as f:
            return dict(json.load(f))
    except (OSError, ValueError):
        return {}


def _bodies_save(d):
    import json
    p = _bodies_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    if len(d) > 2000:                                   # 只留最近的（附件文字占地方）
        d = dict(list(d.items())[-2000:])
    with open(p, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)


# ===================================================================== 订单窗口「邮件」页（2026-11-08）
VIEW_TEXT = 30000                                         # 看信时正文最多读这么多字


def order_mails(st, oid):
    """这张单的邮件（不连网，用本机缓存的信头）：[{"kind", "date", "subject", "from", "mail"}]，见 mail_match.related"""
    import mail_match as MM
    o = st.orders.get(oid) or {}
    return MM.related(o, _cached_mails())


def _acc_of(settings, mailbox):
    import mail_client as MC
    acc = next((a for a in MC.accounts(settings) if a["address"].lower() == (mailbox or "").lower()), None)
    if acc is None:
        raise RuntimeError(tr("这封信在 {0} 里，这个邮箱没在设置里", mailbox))
    pw = mail_password(acc["address"])
    if not pw:
        raise RuntimeError(tr("{0} 还没填密码（系统设置 → 邮箱）", acc["address"]))
    return acc, pw


def mail_view_body(settings, m, factory=None):
    """一封信的正文（只读：EXAMINE + BODY.PEEK，不会在 Foxmail 里变成已读）。读过的存在 cache/mail_bodies.json"""
    import mail_client as MC
    key = "view|" + _body_key(m)
    cache = _bodies_load()
    if key in cache:
        return cache[key]
    acc, pw = _acc_of(settings, m.get("mailbox"))
    got = MC.fetch_bodies(acc, pw, [m], factory=factory, max_bytes=400000, text_limit=VIEW_TEXT)
    text = got.get((m.get("folder"), str(m.get("uid"))))
    if text is None:
        raise RuntimeError(tr("服务器上找不到这封信了（可能被删了或挪了文件夹）"))
    cache[key] = text
    _bodies_save(cache)
    return text


def mail_attachment(settings, m, part, factory=None):
    """下载一封信的一个附件到 cache/mail_att/（只读），已经下过的直接用。part = [段号, 文件名, 编码, 大小]。返回路径"""
    import hashlib
    import mail_client as MC
    from settings import app_dir
    d = os.path.join(app_dir(), "cache", "mail_att", hashlib.sha1(_body_key(m).encode("utf-8")).hexdigest()[:12])
    import re as _re
    name = _re.sub(r'[\\/:*?"<>|\r\n]+', "_", part[1] or "allegato").strip() or "allegato"
    p = os.path.join(d, name)
    if os.path.exists(p) and os.path.getsize(p) > 0:
        return p
    acc, pw = _acc_of(settings, m.get("mailbox"))
    out = MC.download(acc, pw, [{"folder_raw": m.get("folder_raw") or "INBOX", "uid": m["uid"], "section": part[0],
                                 "encoding": part[2], "name": name}], d, factory=factory)
    return out[0]


# ===================================================================== BMS 凑单自动合成一张（2026-11-28）
def bms_autolink(settings, st, index=None, log=None, actor=None, via="desktop", today=None):
    """
    发出去的 BMS / nPDV 订单文件（06 RECORD CENTRALE ACQUISTI）每家店金额和 PIANO 手填的门店行一分不差 → 自动标 CEN，
    看板上合成一张 BMS 单（bms_check.autolink）。读文件用 cache/record_index.json 的缓存。返回标了的行
    """
    import bms_check as BC
    import order_record as REC
    root = REC.record_root(settings)
    if not root or not os.path.isdir(root):
        return []
    files = [f for f in REC.list_files(root, today=today, days=BC.SCAN_DAYS) if f.get("store") == "C"]
    own = index is None
    index = index or REC.Index(REC.cache_path())
    try:
        mails = _cached_mails()
    except Exception:
        mails = []
    try:
        items = BC.autolink(st, files, index, log, mails=mails)
    finally:
        if own:
            index.save()
    if items:
        audit(actor or st.me, via, "bms_autolink", {"files": sorted({a["file"] for a in items})},
              {"cen": [(a["id"], a.get("ref"), a.get("supplier"), a.get("amount")) for a in items]})
    return items


# ===================================================================== 发订单邮件（2026-11-07，第 3 阶段）
_MAIL_CACHE = {"sig": None, "rows": []}
_HIST_CACHE = {"key": None, "hist": None}


def _cached_mails():
    """各邮箱读过的信头缓存（cache/mail/*.json，邮件核对 / 报价检查时存的），不连网。
    文件没变（路径 + 大小 + 修改时间）就用内存里读好的（几 MB 的 JSON，2026-11-08 发订单窗口要快）"""
    import glob
    import json
    from settings import app_dir
    paths = sorted(glob.glob(os.path.join(app_dir(), "cache", "mail", "*.json")))
    sig = []
    for p in paths:
        try:
            stt = os.stat(p)
            sig.append((p, stt.st_size, stt.st_mtime_ns))
        except OSError:
            pass
    sig = tuple(sig)
    if sig == _MAIL_CACHE["sig"]:
        return _MAIL_CACHE["rows"]
    rows = []
    for p, _sz, _mt in sig:
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        for _label, fo in (d or {}).items():
            rows.extend((fo or {}).get("rows", {}).values())
    _MAIL_CACHE.update(sig=sig, rows=rows)
    return rows


def _sent_history(st, own):
    """以前发过的订单信（mail_send.sent_history），信头缓存和订单跟踪都没变就不重算"""
    import mail_send as MS
    mails = _cached_mails()
    key = (_MAIL_CACHE["sig"], id(st), len(st.orders), sum(len(h) for h in st.hist.values()), len(st.aliases), frozenset(own))
    if _HIST_CACHE["key"] != key:
        _HIST_CACHE.update(key=key, hist=MS.sent_history(mails, st, own))
    return _HIST_CACHE["hist"]


def _cached_body(m):
    """读过的正文（看信 / 发订单时存的），没有返回 None"""
    if not m or not m.get("uid"):
        return None
    t = _bodies_load().get("view|" + _body_key(m))
    return t if t and t.strip() else None


def order_mail_draft(settings, st, oid, fetch_body=True, factory=None, today=None):
    """
    要发的那封订单信：一起发的单（同一个订单文件）、发件邮箱、收件人、抄送、主题、正文、附件。
    正文：以前发给这家的最近一封订单信的正文，没有就用默认模板。读过的正文直接用（不连网）；
    还没读过的：fetch_body=True 时现在连邮箱读（只读），False 时先用模板、d["need_last"] = True，
    窗口打开后再在后台读（order_mail_last_body），窗口不用等
    """
    import mail_client as MC
    import mail_send as MS
    o = st.orders.get(oid)
    if not o:
        raise RuntimeError(tr("找不到这张单"))
    ids = MS.group_of(st, oid)
    stores = MS.stores_of(st, ids)
    accs = MC.accounts(settings)
    if not accs:
        raise RuntimeError(tr("还没设置邮箱（系统设置 → 邮箱）"))
    own = {a["address"].lower() for a in accs}
    hist = _sent_history(st, own)
    deter = all(MS.is_deter(st.orders[k]) for k in ids)     # DETERSIVO：一律 BMS 邮箱、五家店一封、不要确认 / 预约
    if MS.senders(settings):                   # 设了订单发件邮箱：严格照它，没设这家就不能发
        bad = MS.sender_problem(stores, settings, accs, deter=deter)
        if bad:
            raise RuntimeError(bad)
    acc = MS.sender_for(stores, accs, settings, deter=deter)
    if acc is None:
        raise RuntimeError(tr("没有能用的发件邮箱（系统设置 → 邮箱 → 订单发件邮箱）"))
    supplier = str(o.get("supplier") or "")
    to, to_src = MS.recipients(st, supplier, hist)
    name = None
    # 称呼：以前发给这家的订单信开头的名字（「Ciao Alessandro,」）；只认上次发给同一个收件地址的那封
    # （一家供应商好几个人时不会叫错人），读过的正文直接用，fetch_body 时没读过的现在读
    prev = MS.last_sent(hist, st, supplier, strict=True)
    if prev and not ({a.lower() for a in prev.get("to") or []} & {a.lower() for a in to}):
        prev = None
    if prev:
        text = _cached_body(prev)
        if text is None and prev and fetch_body:
            try:
                text = mail_view_body(settings, prev, factory=factory)
            except Exception:
                text = None
        name = MS.greet_name(text)
    # 2026-11-21：正文一律按订单数据填固定模板（不再照搬上一封信，以前常对不上）
    subject, body = MS.compose(supplier, [(k, st.orders[k]) for k in ids], settings, today, name=name)
    body_src = "template"
    resend = all(st.orders[k].get("resend") and st.orders[k].get("sent") for k in ids)
    if resend:                                 # 修改订单以后重发（2026-12-12）：主题 MODIFICA、正文写明替代上一封
        subject, body = MS.resend_text(subject, body, (o.get("sent") or {}).get("at"))
    last = MS.last_sent(hist, st, supplier, acc["address"])
    need_last = False
    files = []
    if deter:
        for k in ids:                          # 每家店一个订单文件：Ordine FOIANO MELONI 2211.xlsx
            f = str(st.orders[k].get("file") or "").strip()
            if f:
                files.append((f, MS.deter_attachment(st.orders[k], supplier, f, today), os.path.exists(f)))
    else:
        f = str(o.get("file") or "").strip()
        if f:
            files.append((f, MS.attachment_name(subject, f), os.path.exists(f)))
    cc = MS.saved_cc(st, supplier)              # 上次发信填的抄送（2026-12-04）；没存过 → 「已发送」里学到的
    if cc is None:
        cc = MS.usual_cc(hist)
    if deter:                                  # DETERSIVO 一定抄送 lucas@（2026-11-22 用户）
        cc += [a for a in MS.deter_cc(settings) if a.lower() not in {x.lower() for x in cc + to}]
    return {"ids": ids, "stores": stores, "supplier": supplier, "from": acc["address"], "accounts": accs,
            "from_locked": bool(MS.senders(settings)),
            "nos": {k: MS.order_no(k, st.orders[k]) for k in ids},
            "to": to, "to_src": to_src, "cc": cc, "subject": subject, "body": body, "body_src": body_src,
            "files": files, "last": last, "need_last": need_last,
            "size": MS.attach_size([(p, n_) for p, n_, ok in files if ok]),
            "amount": sum(float((st.orders.get(k) or {}).get("amount") or 0) for k in ids),
            "sent_before": [k for k in ids if (st.orders.get(k) or {}).get("sent")], "resend": resend}


def order_mail_last_body(settings, d, subject=None, factory=None):
    """窗口打开后在后台读上次那封订单信的正文（只读），换成这次的主题 / 日期。读不到返回 None"""
    import mail_send as MS
    last = d.get("last")
    if not last:
        return None
    t = mail_view_body(settings, last, factory=factory)
    if not t or not t.strip():
        return None
    return MS.body_from_last(t, last["subject"], subject or d["subject"], d["supplier"])


def send_order(settings, st, ids, frm, to, cc, subject, body, files, via="desktop", force=False,
               smtp_factory=None, imap_factory=None, today=None, buyer=None):
    """
    发订单邮件 → 这几张单变「已下单」（下单日期 = 今天）、收件人存进共享通讯录、记审计日志。
    files = [(路径, 附件名)]。已经发过的单不再发（force=True 才发）。发信失败抛错，什么都不改
    """
    import mail_client as MC
    import mail_send as MS
    if (settings or {}).get("_dry_run"):                # 演练（MCP / 演练窗口）：绝不发信
        raise RuntimeError(tr("演练模式不发信"))
    ids = [k for k in ids if k in st.orders]
    if not ids:
        raise RuntimeError(tr("找不到要发的单"))
    to = [a.strip() for a in to if a.strip()]
    cc = [a.strip() for a in cc if a.strip()]
    bad = [a for a in to + cc if not MS.valid_address(a)]
    if not to or bad:
        raise RuntimeError(tr("收件人不对：{0}", ", ".join(bad) or tr("没填")))
    sent_before = [k for k in ids if st.orders[k].get("sent") and not st.orders[k].get("resend")]
    if sent_before and not force:
        raise RuntimeError(tr("这几张单已经发过邮件了，不再重发"))
    accs = MC.accounts(settings)
    acc = next((a for a in accs if a["address"].lower() == (frm or "").lower()), None)
    if acc is None:
        raise RuntimeError(tr("发件邮箱不在设置里：{0}", frm))
    pw = mail_password(acc["address"])
    if not pw:
        raise RuntimeError(tr("{0} 还没填密码（系统设置 → 邮箱）", acc["address"]))
    for p, _n in files:
        if not os.path.exists(p):
            raise RuntimeError(tr("附件找不到：{0}", p))
    _check_attachments(files)
    sent_files, shrunk = MS.fit_attachments(files)          # 附件太大（WPS 存进了原图）：发出去的那份图片缩小
    msg = MS.build(acc["address"], to, cc, subject, body, sent_files)
    try:
        mid, saved = MS.send(acc, pw, msg, smtp_factory=smtp_factory, imap_factory=imap_factory)
    except Exception as e:
        raise RuntimeError(MS.send_error_text(e, sent_files)) from e
    supplier = str(st.orders[ids[0]].get("supplier") or "")
    n = MS.mark_sent(st, ids, {"to": to, "from": acc["address"], "subject": subject, "mid": mid}, today=today,
                     buyer=buyer)
    try:
        MS.save_contact(st, supplier, to, cc=cc)        # 抄送也记下来，下次不用重填（2026-12-04）
    except OSError:
        pass
    audit(st.me, via, "send_order", {"ids": ids, "from": acc["address"], "to": to, "cc": cc, "subject": subject,
                                     "files": [n_ for _p, n_ in files], "force": force},
          {"message_id": mid, "saved_in_sent": saved, "orders": n, "shrunk": shrunk})
    return {"mid": mid, "saved": saved, "n": n, "shrunk": shrunk}


def remind_draft(settings, st, oid, now=None):
    """
    催确认邮件草稿（不连网）：回复原来那封订单信。发件 = 原信的发件邮箱（不在设置里了就按门店的订单发件邮箱）；
    收件 = 原信的收件人（不是程序发的单：共享通讯录 / 以前发给这家的地址）；抄送 = 平时一起收订单信的同事；
    附件 = 订单文件（这台电脑上有的话，默认带上，供应商找不到原信也能看）
    """
    from datetime import datetime
    import mail_client as MC
    import mail_send as MS
    import order_tracking as OT
    o = st.orders.get(oid)
    if not o:
        raise RuntimeError(tr("找不到这张单"))
    if OT.status(o) != "ordered":
        raise RuntimeError(tr("这张单不是「已下单」（已经确认 / 发货 / 到货 / 取消了），不用催确认"))
    if MS.is_deter(o):
        raise RuntimeError(tr("DETERSIVO 批发商的单不要确认信，不用催"))
    ids = MS.remind_ids(st, oid)
    stores = MS.stores_of(st, ids)
    accs = MC.accounts(settings)
    if not accs:
        raise RuntimeError(tr("还没设置邮箱（系统设置 → 邮箱）"))
    own = {a["address"].lower() for a in accs}
    hist = _sent_history(st, own)
    sent = o.get("sent") or {}
    supplier = str(o.get("supplier") or "")
    acc = next((a for a in accs if a["address"].lower() == str(sent.get("from") or "").lower()), None) or \
        MS.sender_for(stores, accs, settings)
    if acc is None:
        raise RuntimeError(tr("没有能用的发件邮箱（系统设置 → 邮箱 → 订单发件邮箱）"))
    to = [a for a in (sent.get("to") or []) if MS.valid_address(a)]
    to_src = "sent" if to else ""
    if not to:
        to, to_src = MS.recipients(st, supplier, hist)
    cc = [a for a in MS.usual_cc(hist) if a.lower() not in {x.lower() for x in to}]
    body = MS.compose_reminder(supplier, [(k, st.orders[k]) for k in ids], now=now)
    files = []
    f = str(o.get("file") or "").strip()
    if f:
        files.append((f, MS.attachment_name(MS.remind_subject(o, oid, supplier).split(":", 1)[1].strip(), f), os.path.exists(f)))
    wd = OT.workdays_between(OT.sent_day(o), (now or datetime.now()).date())
    return {"ids": ids, "stores": stores, "supplier": supplier, "from": acc["address"], "accounts": accs,
            "to": to, "to_src": to_src, "cc": cc, "subject": MS.remind_subject(o, oid, supplier), "body": body,
            "files": files, "reply_to": sent.get("mid") or "", "wait_days": wd,
            "nos": {k: (st.orders[k].get("no") or MS.order_no(k, st.orders[k])) for k in ids},
            "reminders": list(o.get("reminders") or []),
            "amount": sum(float((st.orders.get(k) or {}).get("amount") or 0) for k in ids)}


def send_reminder(settings, st, ids, frm, to, cc, subject, body, files, reply_to=None, via="desktop",
                  smtp_factory=None, imap_factory=None):
    """发催确认邮件 → 每张单记下催过（reminders + 邮件进展），记审计日志。不改订单状态。发信失败抛错，什么都不改"""
    import mail_client as MC
    import mail_send as MS
    if (settings or {}).get("_dry_run"):                # 演练：绝不发信
        raise RuntimeError(tr("演练模式不发信"))
    ids = [k for k in ids if k in st.orders]
    if not ids:
        raise RuntimeError(tr("找不到这张单"))
    to = [a.strip() for a in to if a.strip()]
    cc = [a.strip() for a in cc if a.strip()]
    bad = [a for a in to + cc if not MS.valid_address(a)]
    if not to or bad:
        raise RuntimeError(tr("收件人不对：{0}", ", ".join(bad) or tr("没填")))
    accs = MC.accounts(settings)
    acc = next((a for a in accs if a["address"].lower() == (frm or "").lower()), None)
    if acc is None:
        raise RuntimeError(tr("发件邮箱不在设置里：{0}", frm))
    pw = mail_password(acc["address"])
    if not pw:
        raise RuntimeError(tr("{0} 还没填密码（系统设置 → 邮箱）", acc["address"]))
    for p, _n in files:
        if not os.path.exists(p):
            raise RuntimeError(tr("附件找不到：{0}", p))
    sent_files, _shrunk = MS.fit_attachments(files)
    msg = MS.build(acc["address"], to, cc, subject, body, sent_files, reply_to=reply_to or None)
    try:
        mid, saved = MS.send(acc, pw, msg, smtp_factory=smtp_factory, imap_factory=imap_factory)
    except Exception as e:
        raise RuntimeError(MS.send_error_text(e, sent_files)) from e
    n = MS.mark_reminded(st, ids, {"to": to, "from": acc["address"], "subject": subject, "mid": mid})
    audit(st.me, via, "send_reminder", {"ids": ids, "from": acc["address"], "to": to, "cc": cc, "subject": subject,
                                        "files": [n_ for _p, n_ in files], "reply_to": reply_to or ""},
          {"message_id": mid, "saved_in_sent": saved, "orders": n})
    return {"mid": mid, "saved": saved, "n": n}


def _check_attachments(files):
    """
    发信前最后一道检查（2026-11-22：发出去的单里多了以前比价留下的 93 行、€2,889）：DETERSIVO 订单文件里有
    程序这次没分给这家的数量 → 不发，列出来。主订单里同一个条码有好几行分给这家（订单文件只写得下一行，
    2026-12-06 MARLIA PETRILLO 少了 1 箱）→ 也不发。人手改的（AMBROSIO 那种）不拦，是有人特意改的
    """
    import order_edits as OE
    try:
        bad = [e for e in OE.send_check([p for p, _n in files]) if e.get("kind") in ("stale", "dup")]
    except Exception as e:                                   # 检查本身出错：照样不发，说清楚
        raise RuntimeError(tr("发信前核对订单文件没做成，先不发：{0}", e))
    if not bad:
        return
    old = [e for e in bad if e["kind"] == "stale"]
    dup = [e for e in bad if e["kind"] == "dup"]
    parts = []
    if old:
        lines = [tr("{0} · {1}：订单文件 {2:g} 箱，程序这次 {3:g} 箱", e["supplier"], e["desc"] or e["ean"], e["new"], e["old"])
                 for e in old[:12]]
        if len(old) > 12:
            lines.append(tr("还有 {0} 行", len(old) - 12))
        parts.append(tr("订单文件里有程序这次没分给这家的数量（以前比价留下的）：") + "\n" + "\n".join(lines))
    if dup:
        lines = [tr("{0} · {1}：主订单里有 {2} 行（合计 {3:g} 箱），订单文件只写了 {4:g} 箱",
                    e["supplier"], e["desc"] or e["ean"], len(e.get("dup_rows") or []), e["old"], e["new"])
                 for e in dup[:12]]
        if len(dup) > 12:
            lines.append(tr("还有 {0} 行", len(dup) - 12))
        parts.append(tr("主订单里同一个条码有好几行分给同一家，订单文件只写得下一行：") + "\n" + "\n".join(lines))
    raise RuntimeError(tr("没有发送。先到比价结果点「订单文件和程序对不上」，核对箱数后「同步进程序」，再发。")
                       + "\n\n" + "\n\n".join(parts))


def mail_apply(st, sugs, via="desktop"):
    """按选中的建议改订单跟踪：邮件进展（确认 / 发货 / 已下单）、合并重复的待登记、补登记。返回 (改了几张, 撤销用)"""
    import mail_match as MM
    upd = [s for s in sugs if s["kind"] in ("order", "confirm", "ship")]   # 「待处理邮件」选的单也在这里（field link）
    dup = [s for s in sugs if s["kind"] == "dup"]
    miss = [s for s in sugs if s["kind"] == "missing"]
    n1, u1 = MM.apply(st, upd) if upd else (0, [])
    n2, u2 = MM.merge_duplicates(st, dup) if dup else (0, [])
    n3, u3 = MM.add_missing(st, miss) if miss else (0, [])
    audit(st.me, via, "mail_apply", {"keys": [s["key"] for s in sugs]}, {"updated": n1, "merged": n2, "added": n3})
    return n1 + n2 + n3, u1 + u2 + u3


def mail_undo(st, items, via="desktop"):
    import mail_match as MM
    MM.undo(st, items)
    audit(st.me, via, "mail_undo", {"items": len(items)}, None)


# ===================================================================== 邮件里的批发商报价 → 2 供应商报价（2026-11-07）
def _prices_done_path():
    from settings import app_dir
    return os.path.join(app_dir(), "cache", "mail_prices_done.json")


def _prices_done():
    import json
    try:
        with open(_prices_done_path(), encoding="utf-8") as f:
            return list(json.load(f))
    except (OSError, ValueError):
        return []


def mail_price_lists(settings, root, days=None, log=print, progress=None, cancel=None, via="desktop", factory=None,
                     today=None):
    """
    读邮件（只读信头，有缓存）→ 每家批发商最新一封价目表信。root = DETERSIVO采购的工作文件夹。
    返回 {"found": [...], "mails": 信数, "errors": [...], "labels": [现在的报价名称]}；found 里 newer = 比现在那份新
    """
    import mail_client as MC
    import mail_prices as MP
    import workspace as W
    from settings import app_dir
    accs = [a for a in MC.accounts(settings) if mail_password(a["address"])]
    if not accs:
        raise RuntimeError(tr("还没设置邮箱或没填密码（系统设置 → 邮箱）"))
    cur = MP.current_files(settings, W.price_dir(root))
    days = int(days or (settings.get("mail") or {}).get("track_days") or MAIL_TRACK_DAYS)
    mails, errors = MC.collect(accs, mail_password, days=days, cache_dir=os.path.join(app_dir(), "cache", "mail"),
                               log=log, progress=progress, cancel=cancel, factory=factory, today=today)
    found = MP.find(mails, list(cur), {a["address"] for a in accs}, done=_prices_done(), current=cur)
    audit(settings.get("user_name") or "", via, "mail_price_lists", {"days": days},
          {"mails": len(mails), "new": [b["label"] for b in found if b["newer"]], "errors": len(errors)})
    return {"found": found, "mails": len(mails), "errors": errors, "labels": sorted(cur)}


def _count_price_items(path):
    """比价能从这份报价读出几个商品（读不了抛 ValueError，带缺哪几列）"""
    try:
        import pythoncom                     # 后台线程里可能要开 Excel（.xls 先转 .xlsx）
        pythoncom.CoInitialize()
    except Exception:
        pass
    import service
    return len(service.read_price_file(path, log=lambda *a: None))     # 读过的（现在那份）直接用缓存


def mail_import_prices(settings, root, picks, via="desktop", factory=None, check=None):
    """
    把选中的价目表附件放进「2 供应商报价」：下载（只读）→ 替换同一家的旧报价（旧的进 _旧文件，不删）→ 名称带到新文件。
    picks = mail_price_lists 的 found 里选中的。返回 (done = [(新文件名, 替换掉的旧文件名)], undo = 给 mail_undo_prices,
    skipped = [(名称, 原因)])。
    2026-11-07 用户第一次用：邮件里的原文件表头和比价要的不一样（MELONI barcode_pezzo / Prezzo、NEW GRIECO CODICI EAN、
    PETRILLO Vista 3%），比价读不了 → 只剩一家报价。所以放进去之前先用比价的读法读一遍（check），读不了 / 商品少一大半的不放、旧的留着。
    check(路径) → 能读出的商品数（读不了抛错），默认用 service._read_price_file；测试可以换
    """
    import json
    import shutil
    import tempfile
    import file_inbox as FI
    import mail_client as MC
    import mail_prices as MP
    import supplier_names as SN
    import workspace as W
    from settings import app_dir
    folder = W.price_dir(root)
    accs = {a["address"].lower(): a for a in MC.accounts(settings)}
    tmp = tempfile.mkdtemp(prefix="casate_listini_")
    bak = os.path.join(app_dir(), "cache", "mail_prices_undo", datetime_now_tag())
    try:
        plan, notes = [], []
        for b in picks:
            m = b["mail"]
            acc = accs.get((m.get("mailbox") or "").lower())
            if acc is None:
                raise RuntimeError(tr("找不到邮箱 {0}", m.get("mailbox")))
            sub = os.path.join(tmp, str(len(plan)))
            path = MC.download(acc, mail_password(acc["address"]),
                               [{"folder_raw": m.get("folder_raw") or m.get("folder"), "uid": m["uid"], "section": b["part"][0],
                                 "encoding": b["part"][2], "name": MP.file_name(b)}], sub, factory=factory)[0]
            if os.path.getsize(path) < 200:
                raise RuntimeError(tr("{0} 的附件下载下来是空的", b["label"]))
            try:                              # 改成操作员以前手动整理好的格式（用户 11-20：他们会在表格里操作）
                import quote_prepare as QP
                path, what = QP.prepare(path, os.path.join(sub, "ok"))
                if "只按值转" in what:
                    notes.append((b["label"], tr("Excel 打不开这份 .xls，只按数值整理（价格对，原来的颜色和公式没有了）")))
            except Exception as e:
                notes.append((b["label"], tr("没能整理成以前的格式，放的是原文件（程序照样读得了）：{0}", e)))
            plan.append({"src": path, "replace": b.get("current"), "auto": True, "_b": b})
        # 比价读得了才放：读不了的、商品比现在那份少一大半的不放（旧的留着）
        check = check or _count_price_items
        good, skipped = [], []
        for p in plan:
            b = p.pop("_b")
            try:
                n = check(p["src"])
            except Exception as e:
                skipped.append((b["label"], tr("比价读不了这份文件（{0}），要先手动整理表头", e)))
                try:                          # 留一份给维护的人看到底是什么格式（cache/mail_prices_failed）
                    fd = os.path.join(app_dir(), "cache", "mail_prices_failed")
                    os.makedirs(fd, exist_ok=True)
                    shutil.copy2(p["src"], os.path.join(fd, datetime_now_tag() + "_" + os.path.basename(p["src"])))
                except Exception:
                    pass
                continue
            old_n = None
            if b.get("current") and os.path.exists(os.path.join(folder, b["current"])):
                try:
                    old_n = check(os.path.join(folder, b["current"]))
                except Exception:
                    old_n = None
            if n < 20 or (old_n and n < old_n * 0.5):
                skipped.append((b["label"], tr("只读出 {0} 个商品（现在那份 {1} 个），看起来格式不对", n, old_n or "?")))
                continue
            good.append((p, b))
        if not good:
            raise RuntimeError(tr("没有放进去，原来的报价都留着：") + "\n" + "\n".join(f"· {l}：{w}" for l, w in skipped))
        plan, picks = [p for p, _b in good], [b for _p, b in good]
        old_labels = SN.labels(W.scan(root)["prices"], settings)
        undo = {"folder": folder, "new": [], "restore": [], "names": dict(settings.get("supplier_names") or {}),
                "ids": [(b["mail"].get("message_id") or "").strip() for b in picks]}
        os.makedirs(bak, exist_ok=True)
        for b in picks:                       # 撤销用：替换前的那份先复制一份
            cur = b.get("current")
            if cur and os.path.exists(os.path.join(folder, cur)):
                dst = os.path.join(bak, cur)
                shutil.copy2(os.path.join(folder, cur), dst)
                undo["restore"].append((cur, dst))
        done = FI.apply_suppliers(root, plan, folder=folder)
        undo["new"] = [n for n, _o in done]
        # 名称：替换的旧文件的名称带过来；新的一家（以前没有）直接用邮件认出的名称
        SN.carry_over(settings, done, old_labels)
        names = settings.setdefault("supplier_names", {})
        for (new, _old), b in zip(done, picks):
            if SN.label_of(new, settings) != b["label"]:
                names[new] = b["label"]
        ids = _prices_done() + [(b["mail"].get("message_id") or "").strip() for b in picks]
        p = _prices_done_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            json.dump([i for i in ids if i][-200:], f)
        audit(settings.get("user_name") or "", via, "mail_import_prices",
              {"labels": [b["label"] for b in picks]}, {"files": [n for n, _o in done]})
        undo["notes"] = notes
        return done, undo, skipped
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def datetime_now_tag():
    from datetime import datetime
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def mail_undo_prices(settings, undo, via="desktop"):
    """撤销 mail_import_prices：新放进来的挪进 _旧文件，原来那份放回去，供应商名称改回去，这几封信下次照样提示"""
    import json
    import shutil
    import workspace as W
    folder = undo["folder"]
    for n in undo["new"]:
        p = os.path.join(folder, n)
        if os.path.exists(p):
            W.archive(p, os.path.join(folder, W.OLD))
    for name, src in undo["restore"]:
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(folder, name))
    settings["supplier_names"] = dict(undo["names"])
    ids = [i for i in _prices_done() if i not in set(undo["ids"])]
    with open(_prices_done_path(), "w", encoding="utf-8", newline="") as f:
        json.dump(ids, f)
    audit(settings.get("user_name") or "", via, "mail_undo_prices", {"files": undo["new"]}, None)


# ===================================================================== Griglia：不做了的商品找替代品（2026-11-09）
def griglia_replacements(grid, quotes, fresh=None, struck=False):
    """
    Griglia「都不做了」的 → 这周报价里像的商品（griglia_replace.suggest），已经替代过（新商品在 Griglia 里）的不算。
    struck=True：只要 Griglia 里划了线的商品；"both"：批发商都没货的 + 划线的一起（窗口用这个，索引只建一次）
    """
    import griglia_replace as GR
    done = GR.load_done(os.path.dirname(grid["path"])) if grid.get("path") else {}
    return GR.suggest(grid, quotes, fresh=fresh, skip=GR.done_eans(done, grid), struck=struck)


GRID_BACKUPS = 5          # 本地备份（不带图片，几 MB）留最近 5 份


def _backup_griglia(target, backup_dir=None, url=None, log=None):
    """改之前：在程序文件夹 backup/griglia 存一份不带图片的备份（留最近 GRID_BACKUPS 份），返回备份路径"""
    import griglia_replace as GR
    from datetime import datetime
    bdir = backup_dir or GR.backup_dir()
    stem, ext = os.path.splitext(os.path.basename(target))
    bk = os.path.join(bdir, f"{stem}_{datetime.now():%Y%m%d_%H%M%S}{ext}")
    GR.light_copy(target, bk, url=url, log=log)
    olds = sorted(f for f in os.listdir(bdir) if f.startswith(stem + "_") and f.endswith(ext))
    for f in olds[:-GRID_BACKUPS]:
        try:
            os.remove(os.path.join(bdir, f))
        except OSError:
            pass
    return bk


def _edit_griglia_safely(target, sheet, edit, log=None):
    """
    用户 11-11：改完别的内容必须原封不动 → 先在本机临时副本上改（edit(副本路径, ops)），和原文件逐格比（内容 / 公式 / 删除线），
    只有 ops 里记的那几行变了才把副本放回去；核对不过原文件一个字都不动。返回 (edit 的结果, 比了几个格子)
    """
    import shutil
    import tempfile
    import griglia_replace as GR
    from datetime import datetime
    d, name = os.path.dirname(target), os.path.basename(target)
    st0 = os.stat(target)
    tmp_dir = tempfile.mkdtemp(prefix="casate_griglia_")
    work = os.path.join(tmp_dir, name)
    try:
        shutil.copy2(target, work)
        ops = []
        result = edit(work, ops)
        diffs, n_cells = GR.diff_cells(target, work, sheet, ops, limit=5000)
        if diffs:
            sample = "；".join(f"{c}：{GR._show(b)} → {GR._show(a)}" for c, b, a in diffs[:3])
            try:                                          # 全部不一样的格子写进 logs，方便查原因
                from settings import app_dir
                ld = os.path.join(app_dir(), "logs")
                os.makedirs(ld, exist_ok=True)
                with open(os.path.join(ld, f"griglia_check_{datetime.now():%Y%m%d_%H%M%S}.txt"), "w",
                          encoding="utf-8", newline="") as f:
                    f.write(f"{target}\nops={ops}\n")
                    for c, b_, a_ in diffs:
                        f.write(f"{c}\t{b_!r}\t{a_!r}\n")
            except Exception:
                pass
            if log:
                for c, b_, a_ in diffs[:200]:
                    log(f"⚠ Griglia 核对：{c} {b_!r} → {a_!r}")
            more = f"{len(diffs)}+" if len(diffs) >= 5000 else str(len(diffs))
            raise RuntimeError(tr("核对没通过：除了替换的那几行，还有 {0} 个格子变了（{1}），原文件没有改", more, sample))
        st1 = os.stat(target)
        if (st1.st_mtime, st1.st_size) != (st0.st_mtime, st0.st_size) or \
                os.path.exists(os.path.join(d, "~$" + name)):
            raise RuntimeError(tr("改的时候 Griglia 被别人打开或保存过（{0}），没有放回，请再试一次", name))
        tmp = target + ".casate_tmp"
        shutil.copy2(work, tmp)
        os.replace(tmp, target)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return result, n_cells


def griglia_add_replacements(grid, picks, by=None, via="desktop", excel=None, log=None, source=None, url=None,
                             backup_dir=None):
    """
    选好的替代品写进 Griglia（用户 11-09：Griglia 是从同步文件夹拿来的，就直接改同步文件夹那份，本地留备份）：
      改哪份：source（「换 Griglia…」时记下的原件，在同步文件夹）还在就改它，不然改工作文件夹「0 Griglia」那份；
      改之前：在程序文件夹 backup/griglia 存一份不带图片的备份（图片换成 =IMAGE 公式，几百 MB → 几 MB）；
      用 Excel 每个旧商品下面插一行新的、旧的字变灰；改完原件再复制回「0 Griglia」（程序读的那份跟着变）；
      记进「0 Griglia/_替代记录.json」（时间、谁、旧 → 新、哪个文件、第几行），界面「替换记录」看得到。
    picks = [(旧商品, 候选)]。返回 {"written": [(旧条码, 新商品所在行 或 None, 旧行挪到的行)], "backup": 备份路径, "file": 改的文件}
    """
    import shutil
    import griglia_replace as GR
    if source:
        GR.set_shared(source)
    from datetime import datetime
    path = grid["path"]
    target = source if source and os.path.isfile(source) else path
    by = by or os.environ.get("USERNAME") or os.environ.get("USER") or ""
    d, name = os.path.dirname(target), os.path.basename(target)
    if os.path.exists(os.path.join(d, "~$" + name)):
        raise RuntimeError(tr("Griglia 正被 Excel 打开着（{0}），请先关掉再加", name))
    bk = _backup_griglia(target, backup_dir, url, log)
    plan = GR.plan_rows(grid, picks)
    written, n_cells = _edit_griglia_safely(
        target, grid.get("sheet"), lambda work, ops: GR.write_rows(work, grid, plan, excel=excel, log=log, url=url, ops=ops),
        log)
    if os.path.normcase(os.path.abspath(target)) != os.path.normcase(os.path.abspath(path)):
        shutil.copy2(target, path)                       # 工作文件夹那份跟着更新（程序读的是它）
    gdir = os.path.dirname(path)
    done = GR.load_done(gdir)
    by_old = {o["ean"]: (o, c) for o, c in picks}
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    for old_ean, row, moved in written:
        o, c = by_old[old_ean]
        done[old_ean] = {"new": c["ean"], "name": c["name"], "old_name": o.get("name") or "", "at": now, "by": by,
                         "file": target, "row": row, "moved_to": moved, "in_grid": bool(c.get("in_grid")),
                         "struck": bool(o.get("struck")), "size": GR.change(o.get("name") or "", c["name"])[0],
                         "best": c.get("best"), "best_sup": c.get("best_sup"), "score": c.get("score"),
                         # 新旧价格对比（用户 11-18）：旧 = Griglia 里记的（最低价 PA MIGLIORE，没有用 PREZZO NETTO），新 = 这周报价最低
                         "old_price": GR.old_price_sup(o)[0], "old_sup": GR.old_price_sup(o)[1],
                         "old_pack": o.get("pack"), "pack": c.get("pack")}
    GR.save_done(gdir, done)
    audit(by, via, "griglia_add_replacements", {"file": target, "n": len(written), "backup": bk,
                                                "pairs": [[o, by_old[o][1]["ean"]] for o, _r, _m in written]}, None)
    return {"written": written, "backup": bk, "file": target, "checked": n_cells}


def deter_replacements(settings, rows, root, price_dir, log=None, quotes=None, grid=False):
    """
    DETERSIVO 缺货找替代（2026-12-06）：检查清单里要订、几家批发商都没报价的商品 → 这周报价里最相似的商品。
    rows = 检查清单的行（窗口里的 / MCP 的）；root = DETERSIVO 工作文件夹（读 Griglia、替代记录）；quotes 不给就现在读。
    返回 {"grid", "sugg": deter_replace.find 的结果, "pool": 这周报价全部商品（手动搜用）}。只读，可以在后台线程里跑
    """
    import deter_replace as DR
    import griglia_replace as GR
    log = log or (lambda *_a: None)
    if grid is False:
        import griglia as G
        try:
            grid = G.load_for(root) if root else None
        except Exception as e:
            grid = None
            log(tr("⚠ Griglia 读不了：{0}", e))
    GR.set_shared((settings.get("griglia") or {}).get("source") or "")
    if quotes is None:
        quotes = read_quotes(settings, price_dir, log) or {}
    sugg = DR.find(rows, grid, quotes)
    pool = GR.pool(grid or {"items": {}}, quotes)
    return {"grid": grid, "sugg": sugg, "pool": pool}


def deter_apply_replacements(settings, grid, picks, root=None, by=None, via="desktop", excel=None, log=None, url=None):
    """
    缺货找替代选好的 → 登记替代（下次检查门店清单自动换成替代商品去采购）：
      原商品在 Griglia 里的：照「找替代商品」替换进 Griglia（griglia_add_replacements：备份、副本上改、逐格核对、替代记录）；
      不在 Griglia 里的：只记替代记录（deter_replace.record），Griglia 文件不动。
    演练模式不登记（Griglia 和替代记录都是真的）。picks = [(原商品, 候选)]。
    返回 {"griglia": griglia_add_replacements 的结果 或 None, "recorded": 只记录的个数, "skipped": Griglia 里没找到的旧条码}
    """
    import deter_flow as DF
    import deter_replace as DR
    import griglia_replace as GR
    if DF.is_dry(settings):
        raise RuntimeError(tr("演练模式不能登记替代商品（Griglia 和替代记录是大家共用的真文件）"))
    by = by or os.environ.get("USERNAME") or os.environ.get("USER") or ""
    source = (settings.get("griglia") or {}).get("source") or ""
    GR.set_shared(source)
    picks = [(o, {k: v for k, v in c.items() if not k.startswith("_")}) for o, c in picks if c]
    in_g, out_g = DR.split(picks)
    if in_g and not grid:
        raise RuntimeError(tr("读不到 Griglia，替换不了 Griglia 里的商品"))
    res, skipped = None, []
    if in_g:
        res = griglia_add_replacements(grid, in_g, by=by, via=via, excel=excel, log=log, source=source, url=url)
        ok = {w[0] for w in res["written"]}
        skipped = [o["ean"] for o, _c in in_g if o["ean"] not in ok]
        DR.alias(DR.grid_dir_of(grid, root), res["written"], in_g, by)
    n = DR.record(DR.grid_dir_of(grid, root), out_g, by)
    audit(by, via, "deter_apply_replacements",
          {"griglia": len(res["written"]) if res else 0, "recorded": n,
           "pairs": [[o["ean"], c["ean"]] for o, c in picks]}, None)
    return {"griglia": res, "recorded": n, "skipped": skipped}


def griglia_restore_old(grid, olds, by=None, via="desktop", excel=None, log=None, source=None, url=None,
                        backup_dir=None):
    """
    用户 11-18：以前 Griglia 已停用的商品替换时是原地换掉的，原商品没留在最下面 → 从程序文件夹的备份里找到那一行，
    抄回 Griglia 最下面划线（和现在替换时一样）。改法和替换一样：先备份 → 临时副本上改 → 逐格核对 → 放回。
    olds = 旧条码。返回 {"restored": [(旧条码, 行号)], "missing": [备份里也找不到的旧条码], "backup", "file", "checked"}
    """
    import shutil
    import griglia_replace as GR
    if source:
        GR.set_shared(source)
    path = grid["path"]
    target = source if source and os.path.isfile(source) else path
    by = by or os.environ.get("USERNAME") or os.environ.get("USER") or ""
    d, name = os.path.dirname(target), os.path.basename(target)
    if os.path.exists(os.path.join(d, "~$" + name)):
        raise RuntimeError(tr("Griglia 正被 Excel 打开着（{0}），请先关掉再加", name))
    gdir = os.path.dirname(path)
    done = GR.load_done(gdir)
    backups = GR.list_backups(name, backup_dir)
    found = GR.find_in_backups(backups, grid, olds, excel=excel, log=log)
    missing = [o for o in olds if o not in found]
    if not found:
        return {"restored": [], "missing": missing, "backup": None, "file": target, "checked": 0}
    bk = _backup_griglia(target, backup_dir, url, log)
    items = [(o, (done.get(o) or {}).get("new"), found[o][0], found[o][1]) for o in olds if o in found]
    info = {}
    restored, n_cells = _edit_griglia_safely(
        target, grid.get("sheet"),
        lambda work, ops: GR.restore_rows(work, grid, items, excel=excel, log=log, url=url, ops=ops, info=info), log)
    if restored and os.path.normcase(os.path.abspath(target)) != os.path.normcase(os.path.abspath(path)):
        shutil.copy2(target, path)
    for o, row in restored:
        if o in done:
            done[o]["restored_to"] = row
            done[o]["moved_to"] = row
            price, sup = info.get(o, (None, ""))
            if done[o].get("old_price") is None and price is not None:
                done[o]["old_price"] = price
            if not done[o].get("old_sup") and sup:
                done[o]["old_sup"] = sup
    GR.save_done(gdir, done)
    audit(by, via, "griglia_restore_old", {"file": target, "rows": restored, "missing": missing, "backup": bk}, None)
    return {"restored": restored, "missing": missing, "backup": bk, "file": target, "checked": n_cells}


# ===================================================================== LUCAS定制采购：总仓采购 / 门店采购（2026-11-13，智能体用）
# 和页面（store_order_page）同一套计算：读 SCHEDA → 查数据库算建议箱数 → 调货 → 每家供应商模拟配货 → 生成订单文件 + 待登记。
# 页面照旧自己跑；这里是不开窗口的版本（智能体、命令行）。设置读同一份 settings（总仓采购 store_orders / 门店采购 store_pdv）
STORE_KINDS = {"central": "store_orders", "pdv": "store_pdv"}
STORE_TITLES = {"central": "总仓采购", "pdv": "门店采购"}


def _preview_key(sc, calc, lines, fill, pk):
    """起订量检查的模拟配货缓存键（界面线程和计算线程用同一个，计算线程算好的直接能用）"""
    import json
    import store_orders as S
    return (sc["path"], id(calc["demand"]), tuple(calc["stores"]),
            json.dumps(fill, sort_keys=True, default=str), json.dumps(pk, sort_keys=True),
            tuple(sorted((sid, tuple(sorted(ln.items()))) for sid, ln in lines.items())), json.dumps(S.sc_moq(sc), default=str))


def _plan_one(sc, calc, lines, fill, pk):
    import store_orders as S
    return S.plan_supplier(sc, calc["demand"], fill, calc["stores"], lines, "manual" if pk is not None else "auto", picks=pk)


def finish_compute(calc, tcfg, tfar, sup_cfg, fill, picks, log=None):
    """
    计算线程里做完原来在界面线程做的收尾（2026-11-07 用户：后台运行完跳回去会卡）：调货、复制建议箱数、
    每家供应商模拟配货一次（起订量检查的颜色）。结果放进 calc["_ui"]，界面线程只填表
    """
    import copy
    import datetime as _dt
    import store_orders as S
    calc.setdefault("date", _dt.date.today())    # 周销量按计算当天往回数
    note = None
    try:
        S.apply_transfers(calc, tcfg, tfar, sup_cfg)
        if calc.get("transfers"):
            note = tr("[总仓采购] 门店间调货：{0} 个商品", len(calc["transfers"]))
    except Exception as e:
        note = tr("[总仓采购] ⚠ 调货计算失败（按原来的建议订）：{0}", e)
    if note and log:
        log(note)
    colli = copy.deepcopy(calc["base"])
    cache = {}
    for sc in calc["schede"]:
        lines = colli.get(sc["path"], {})
        pk = picks.get(sc["path"])
        try:
            cache[_preview_key(sc, calc, lines, fill, pk)] = _plan_one(sc, calc, lines, fill, pk)
        except Exception:
            pass                                   # 界面线程到时候自己再算（会报出原来的错）
    calc["_ui"] = {"colli": colli, "pv": cache}
    return calc


def store_setup(settings, kind):
    """页面上那些设置（不开窗口）：文件夹、门店、凑单 / 调货 / 起订量手动修改、算法、销量周期"""
    import store_orders as S
    import transfers as TR
    if kind not in STORE_KINDS:
        raise ValueError(tr("不认识的采购类型：{0}", kind))
    key = STORE_KINDS[kind]
    cfg = settings.get(key) or {}
    central = settings.get("store_orders") or {}
    rcfg = settings.get("reorder") or {}
    pdv = kind == "pdv"
    fill = dict(S.DEFAULT_FILL, **((central if pdv else cfg).get("fill") or {}))
    fill["supplier_cfg"] = cfg.get("supplier_cfg") or {}
    if pdv:
        tcfg = dict(TR.config(None), enabled=False)
    else:
        tcfg = TR.config(cfg.get("transfer"))
    tfar = TR.excluded_stores(cfg.get("transfer"), fill.get("far_stores"))
    stores = [int(s) for s in (cfg.get("stores") or list(S.STORE_SHEETS))]
    return {"kind": kind, "key": key, "title": STORE_TITLES[kind], "pdv": pdv, "cfg": cfg,
            "folder": cfg.get("folder") or (S.PDV_DEFAULT_FOLDER if pdv else r"D:\CasaTe\采购配单"),
            "stores": stores, "fill": fill, "tcfg": tcfg, "tfar": tfar, "sup_cfg": cfg.get("supplier_cfg"),
            "moq_over": dict(cfg.get("moq_override") or {}), "skip": set(cfg.get("skip") or []),
            "days": [int(d) for d in (cfg.get("days") or rcfg.get("days") or R.DEFAULT_SALES_DAYS)],
            "cycle": int(cfg.get("cycle") or rcfg.get("cycle") or 30),
            "use_cfg": bool(cfg.get("use_supplier_cycles", True)), "algo": algo_params(settings),
            "source": "store_pdv" if pdv else "store_orders"}


def today_day(today=None):
    """今天是采购配单文件夹里的哪一天（周一…周五；周末返回 None）"""
    import datetime as _dt
    import store_orders as S
    wd = (today or _dt.date.today()).weekday()
    return S.DAY_FOLDERS[wd] if wd < len(S.DAY_FOLDERS) else None


def store_suppliers(settings, kind, day=None):
    """这一天（None = 全部）文件夹里的供应商：[{"name", "day", "path", "skipped"（页面上没勾）}]"""
    import store_orders as S
    su = store_setup(settings, kind)
    if not os.path.isdir(su["folder"]):
        raise RuntimeError(tr("{0}的文件夹不存在：{1}", tr(su["title"]), su["folder"]))
    out = []
    for d, p in S.list_schede(su["folder"], day):
        n = S.supplier_short_name(p)
        out.append({"name": n, "day": d, "path": p, "skipped": n in su["skip"]})
    return out


def _match_suppliers(rows, names):
    """按名字挑供应商（不分大小写，名字里包含也算）；names 为空 = 页面上勾着的那些"""
    if not names:
        return [r for r in rows if not r["skipped"]]
    want = [str(n).strip().upper() for n in names if str(n).strip()]
    got = [r for r in rows if any(w == r["name"].upper() for w in want)]
    rest = [w for w in want if not any(w == r["name"].upper() for r in got)]
    for w in rest:
        got += [r for r in rows if w in r["name"].upper() and r not in got]
    return got


def store_compute(settings, kind, day=None, suppliers=None, stores=None, log=print, progress=None, cancel=None,
                  actor=None, via="agent", db=None):
    """
    算建议箱数（只读：读 SCHEDA、查数据库，不写任何文件）。suppliers = 供应商名字（空 = 页面上勾着的），
    stores = 门店号（空 = 页面上选的）。返回 compute() 的 calc（带 _ui：建议箱数 + 每家模拟配货）
    """
    import store_orders as S
    su = store_setup(settings, kind)
    rows = _match_suppliers(store_suppliers(settings, kind, day), suppliers)
    if not rows:
        raise RuntimeError(tr("没有要算的供应商（{0} · {1}）", day or tr("全部"), ", ".join(suppliers or []) or tr("页面上勾着的")))
    stores = [int(s) for s in (stores or su["stores"])]
    transit = None
    try:
        import order_record as REC
        if REC.tracking_folder(settings) and REC.deduct_on(settings):
            transit = REC.cached(settings)
    except Exception as e:
        log(tr("⚠ 在途（RECORD ORDINE）读不了：{0}", e))
    own = db is None
    db = db or R.make_db(settings.get("db") or None)
    try:
        calc = S.compute(db, [(r["day"], r["path"]) for r in rows], stores, su["days"], su["cycle"], log=log,
                         transit=transit, use_supplier_cycles=su["use_cfg"], algo=su["algo"],
                         moq_overrides=su["moq_over"], progress=progress, cancel=cancel)
    finally:
        if own:
            try:
                db.engine.dispose()
            except Exception:
                pass
    finish_compute(calc, su["tcfg"], su["tfar"], su["sup_cfg"], su["fill"], {}, log=log)
    calc["_kind"] = kind
    audit(actor or "", via, "store_compute", {"kind": kind, "day": day, "suppliers": [r["name"] for r in rows],
                                              "stores": stores}, {"schede": len(calc["schede"]),
                                                                  "errors": len(calc.get("errors") or [])})
    return calc


def store_plans(settings, calc, colli=None, picks=None):
    """每家供应商现在的模拟配货（用 calc["_ui"]["colli"] 或给的 colli）：{路径: plan}"""
    su = store_setup(settings, calc.get("_kind") or "central")
    colli = colli if colli is not None else calc["_ui"]["colli"]
    out = {}
    for sc in calc["schede"]:
        pk = (picks or {}).get(sc["path"])
        out[sc["path"]] = _plan_one(sc, calc, colli.get(sc["path"], {}), su["fill"], pk)
    return out


def orderable(plan):
    """模拟配货里有门店会下单（直送 / 凑单够了），或 BMS 够起订量"""
    import store_orders as S
    return any(st["status"] in ("direct", "filled") for st in plan["stores"].values()) or S.bms_ordered(plan.get("bms"))


def store_summary(settings, calc, colli=None, picks=None):
    """
    给人 / 智能体看的结果：每家供应商一行 {name, day, moq, orderable, amount, colli, stores: {门店: {status, amount, colli}}, bms}
    （金额不含税）
    """
    import store_orders as S
    plans = store_plans(settings, calc, colli, picks)
    out = []
    for sc in calc["schede"]:
        pl = plans[sc["path"]]
        sts = {}
        amt = col = 0.0
        for sid, st in pl["stores"].items():
            if st["status"] == "none":
                continue
            sts[S.STORE_SHEETS[sid]] = {"status": S.status_text(S.STORE_SHEETS[sid], st["status"]),
                                        "amount": round(float(st.get("amount") or 0), 2), "colli": st.get("colli")}
            if st["status"] in ("direct", "filled"):
                amt += float(st.get("amount") or 0)
                col += float(st.get("colli") or 0)
        b = pl.get("bms")
        bms = None
        if b:
            bms = {"status": S.status_text(S.BMS, b["status"]), "amount": round(float(b.get("amount") or 0), 2),
                   "colli": b.get("colli")}
            if S.bms_ordered(b):
                amt += float(b.get("amount") or 0)
                col += float(b.get("colli") or 0)
        out.append({"name": sc["name"], "day": sc.get("day"), "path": sc["path"],
                    "moq": S.moq_label(S.sc_moq(sc), short=True), "orderable": orderable(pl),
                    "amount": round(amt, 2), "colli": col, "stores": sts, "bms": bms})
    return out


def store_lines(calc, supplier, store=None, colli=None, limit=200):
    """一家供应商的订货明细（建议 / 现在的箱数）：[{store, row, code, ean, name, pack, price, sugg, boxes}]"""
    import store_orders as S
    sc = _find_scheda(calc, supplier)
    colli = colli if colli is not None else calc["_ui"]["colli"]
    base = calc.get("base_sugg") or calc.get("base") or {}
    items = {it["row"]: it for it in sc.get("items") or []}
    out = []
    for sid, lines in (colli.get(sc["path"]) or {}).items():
        if store and int(store) != int(sid):
            continue
        for row, n in lines.items():
            sug = ((base.get(sc["path"]) or {}).get(sid) or {}).get(row)
            if not n and not sug:
                continue
            it = items.get(row) or {}
            out.append({"store": S.STORE_SHEETS.get(sid, sid), "store_id": sid, "row": row,
                        "code": S.item_code(it) if it else None,
                        "ean": it.get("ean"), "name": it.get("desc"), "pack": it.get("pack"), "price": it.get("price"),
                        "sugg": sug, "boxes": n})
    out.sort(key=lambda x: (str(x["store"]), -(x["boxes"] or 0)))
    return out[:limit]


def _find_scheda(calc, supplier):
    want = str(supplier or "").strip().upper()
    hits = [sc for sc in calc["schede"] if sc["name"].upper() == want] or \
        [sc for sc in calc["schede"] if want and want in sc["name"].upper()]
    if len(hits) != 1:
        raise RuntimeError(tr("供应商「{0}」对不上（这次算了：{1}）", supplier, "、".join(sc["name"] for sc in calc["schede"])))
    return hits[0]


def store_set_boxes(calc, supplier, store, row, boxes):
    """改一行的订货箱数（只改这次计算里的，生成订单时才写文件）。返回原来的箱数"""
    sc = _find_scheda(calc, supplier)
    colli = calc["_ui"]["colli"].setdefault(sc["path"], {}).setdefault(int(store), {})
    old = colli.get(row, 0)
    if not float(boxes).is_integer():
        # 2026-12-03 用户：小数箱数只有人手能填（凑 BMS 拼箱），程序任何时候都不填小数
        raise ValueError(tr("箱数要是整数：小数箱数只能在订货明细里人手填"))
    colli[row] = max(0, int(boxes))
    calc.setdefault("_edited", set()).add((sc["path"], int(store), row))
    return old


def store_allocate(settings, calc, suppliers=None, log=print, progress=None, actor=None, via="agent"):
    """
    生成订单文件（会写文件）：只生成订得起来的供应商（suppliers 给了就只这些），一家供应商一个订单文件、配货汇总、调货单，
    采购订单跟踪里每家供应商 × 每个去向一张「待登记」。返回 S.allocate 的结果 + tracked
    """
    import copy
    import store_orders as S
    import order_tracking as OT
    su = store_setup(settings, calc.get("_kind") or "central")
    plans = store_plans(settings, calc)
    if suppliers:
        chosen = [_find_scheda(calc, n) for n in suppliers]
    else:
        chosen = [sc for sc in calc["schede"] if orderable(plans[sc["path"]])]
    if not chosen:
        raise RuntimeError(tr("没有订得起来的供应商（都不够起订量）"))
    out_root = S.new_run_folder(S.output_root(su["folder"]))
    keep = {sc["path"] for sc in chosen}
    sub = dict(calc, schede=chosen)
    colli = {p: v for p, v in copy.deepcopy(calc["_ui"]["colli"]).items() if p in keep}
    edited = {k for k in calc.get("_edited") or set() if k[0] in keep}
    res = S.allocate(sub, colli, su["fill"], out_root, log=log, edited=edited, progress=progress)
    mv = S.generated_transfers(sub, res)          # 订货时的调货 → 门店调货（待拣货）
    if mv:
        res["transfer_flow"] = transfers_from_order(settings, mv, S.transfer_label(mv), via=via, log=log)
    try:
        res["tracked"] = OT.register_store_orders(settings, res["written"], source=su["source"], log=log)
    except Exception as e:
        log(tr("⚠ 订单跟踪没登记上：{0}", e))
        res["tracked"] = None
    tot = S.plan_totals(res["results"])
    audit(actor or "", via, "store_allocate", {"kind": su["kind"], "suppliers": [sc["name"] for sc in chosen],
                                               "out_root": out_root},
          {"files": len(S.written_files(res["written"])), "total": round(tot["total"], 2)})
    return res


# ===================================================================== 卸货预约平台（2026-11-21）
def booking_sync(settings, st, log=print, session=None, now=None, days=45):
    """
    没到货的单按订单号去预约平台查预约（承运商在网上约的、仓库在平台上改的），有变化就写进订单：
    o["booking"]、约好的日期写进预计到货。返回改了的 [(单号, 字段)]。没填密钥 → []
    """
    from datetime import datetime, timedelta
    import booking_api as BA
    import mail_send as MS
    import order_tracking as OT
    if not BA.ready(settings):
        return []
    now = now or datetime.now()
    oldest = (now.date() - timedelta(days=days)).isoformat()
    want = {}
    for oid, o in st.orders.items():
        if o.get("draft") or o.get("deleted") or o.get("state") == "cancelled":
            continue
        bk = o.get("booking") or {}
        if o.get("arrived") and bk.get("status") not in BA.LIVE:
            continue
        if str(o.get("date") or "")[:10] < oldest:
            continue
        # 平台上的预约只能按我们发给供应商的订单号找：程序发出过（单上有订单号）或已经有预约的才查
        # （2026-11-28：以前每张没到货的单都去查，八十多个单号一次，查的大多根本不可能有预约）
        if not (o.get("no") or o.get("gno") or bk):
            continue
        want[MS.order_no(oid, o).upper()] = oid
    if not want:
        return []
    found = BA.bookings_for(settings, list(want), session=session)
    changes = []
    for no, bs in found.items():
        oid = want.get(no)
        if not oid or not bs:
            continue
        f = BA.changes_from(st.orders[oid], BA.pick(bs), now=now)
        if f:
            changes.append((oid, f))
    if changes:
        st.set_many(changes, src="booking")
        for oid, f in changes:
            o = st.orders.get(oid) or {}
            log(f"预约平台：{o.get('supplier') or ''} · {OT.store_label(o)} → {BA.text(f.get('booking') or o.get('booking'))}")
    return changes


# ===================================================================== 订单文件搬到同步文件夹（2026-12-01）
# 用户：订单文件只有生成的那个人电脑上找得到。查订单跟踪：有一台电脑的总仓采购文件夹设在桌面的复制品里，
# 生成订单\…全在本机。这里把这台电脑上这种订单文件（连同那一次配货的整个文件夹）复制到同步文件夹，订单跟踪改指新位置
STRAY_MARK = "生成订单"


def stray_order_files(settings, st):
    """
    订单跟踪里、这台电脑上打得开、却不在同步文件夹里的程序生成的订单文件 →
    [{"oid", "src", "dst", "run_src", "run_dst"}]（dst = 同步文件夹里对应的位置；同步文件夹没设好 → []）
    """
    import re
    import sync_paths as SP
    r = SP.root(settings)
    if not r:
        return []
    shared = {k: SP.derived(r, rel) for k, _l, rel, _s in SP.FOLDERS}
    out = []
    for oid, o in st.orders.items():
        f = str(o.get("file") or "")
        if not f or SP.inside(f, r) or not os.path.isfile(f):
            continue
        parts = [x for x in re.split(r"[\\/]+", f) if x]
        if STRAY_MARK not in parts:
            continue
        i = parts.index(STRAY_MARK)
        base = shared.get("store_pdv" if o.get("origin") == "store_pdv" else "store_orders")
        if not base or not os.path.isdir(base) or len(parts) < i + 3:
            continue
        tail = parts[i:]                                  # 生成订单 / 日期 / 第NN次_HHMM / 星期 / 文件
        src_root = f[:len(f) - len(os.path.join(*parts[i:]))].rstrip("\\/")
        run = tail[:3]
        out.append({"oid": oid, "src": f, "dst": os.path.join(base, *tail),
                    "run_src": os.path.join(src_root, *run), "run_dst": os.path.join(base, *run)})
    return out


def move_stray_files(st, items, via="desktop", actor=None):
    """
    复制到同步文件夹（整次配货的文件夹一起复制，汇总文件也在；同步文件夹里已经有的不覆盖；本机原来的不删）→
    订单跟踪改指新位置。返回 (改了几张单, 撤销用 [(单号, 原来的路径)])
    """
    import shutil
    done_runs = set()
    for it in items:
        if it["run_src"] in done_runs:
            continue
        done_runs.add(it["run_src"])
        for dp, _dn, fns in os.walk(it["run_src"]):
            rel = os.path.relpath(dp, it["run_src"])
            tgt = os.path.normpath(os.path.join(it["run_dst"], rel))
            os.makedirs(tgt, exist_ok=True)
            for fn in fns:
                if fn.startswith("~$"):
                    continue
                q = os.path.join(tgt, fn)
                if not os.path.exists(q):
                    shutil.copy2(os.path.join(dp, fn), q)
    changes = [(it["oid"], {"file": it["dst"]}) for it in items if os.path.isfile(it["dst"])]
    undo = [(it["oid"], it["src"]) for it in items if os.path.isfile(it["dst"])]
    if changes:
        st.set_many(changes)
    audit(actor or st.me, via, "move_stray_files", {"runs": sorted(done_runs)}, {"orders": len(changes)})
    return len(changes), undo


def undo_move_stray(st, undo, via="desktop", actor=None):
    """撤销：订单跟踪改回原来的路径（同步文件夹里复制过去的文件留着，不删）"""
    if undo:
        st.set_many([(oid, {"file": p}) for oid, p in undo])
    audit(actor or st.me, via, "undo_move_stray_files", None, {"orders": len(undo)})


# ===================================================================== 同步订单文件里人手改的（2026-12-01）
def order_file_changes(st, days=30, today=None):
    """
    订单跟踪里最近 days 天总仓采购生成的订单文件，哪几家供应商的文件在 Excel 里存过（只看修改时间，不打开文件）
    → [{"meta": 记录路径, "supplier", "day", "files": [改过的文件]}]
    """
    from datetime import date, timedelta
    import order_resync as RS
    today = today or date.today()
    since = (today - timedelta(days=days)).isoformat()
    paths = sorted({str(o.get("file")) for o in st.orders.values()
                    if o.get("origin") == RS.SOURCE and o.get("file") and str(o.get("date") or "") >= since
                    and o.get("state") != "cancel"})
    out = []
    for mp in RS.metas_for(paths):
        try:
            m = RS.load_meta(mp)
        except (OSError, ValueError):
            continue
        ch = RS.changed_files(m)
        if ch:
            out.append({"meta": mp, "supplier": m["supplier"], "day": m.get("day"), "files": ch})
    return out


def order_file_scan(st, metas):
    """几家供应商一起读：[(scan 结果 或 None, 出错文字)]，每个结果多两项：blocked（不能自动改去向的）、resend（要重新发的去向）"""
    import order_resync as RS
    out = []
    for mp in metas:
        try:
            res = RS.scan(mp)
            res["blocked"] = RS.blocked(res, st)
            res["resend"] = RS.sent_changed(res, st)
            out.append((res, ""))
        except Exception as e:
            out.append((None, f"{os.path.basename(mp)}：{e}"))
    return out


def order_file_sync(st, res, via="desktop", actor=None):
    """同步一家供应商：重新生成要发的文件 + 汇总文件，订单跟踪的待登记跟着改（带审计）→ apply 的结果（含 undo）"""
    import order_resync as RS
    out = RS.apply(res, st, actor=actor or st.me)
    m = res["meta"]
    audit(actor or st.me, via, "order_file_sync",
          {"supplier": m["supplier"], "day": m.get("day"), "meta": m["_path"],
           "moves": [[str(a) for a in mv] for mv in res["moves"]], "cells": len(res["cells"])},
          {"files": [os.path.basename(p) for p in out["files"]], "orders": out["orders"]})
    return out


def order_file_sync_undo(st, undos, via="desktop", actor=None):
    import order_resync as RS
    for u in undos:
        RS.undo(u, st)
    audit(actor or st.me, via, "order_file_sync_undo", {"n": len(undos)}, None)


# ===================================================================== 修改订单（2026-12-12，order_edit）
def order_edit_load(st, meta=None, order_id=None, demand=None):
    """
    总仓采购生成的一家供应商 → 修改订单用的 state（只读：读订单文件、订单跟踪，不改东西）。
    meta = _programma 记录路径；或者 order_id = 订单跟踪里这次生成的任意一张单
    """
    import order_edit as OE
    if not meta:
        o = (st.orders.get(order_id) if st is not None else None) if order_id else None
        if o is None:
            raise RuntimeError(tr("找不到这张单"))
        if not OE.editable_order(o):
            raise RuntimeError(tr("只有总仓采购生成的单能用「修改订单」"))
        meta = OE.meta_for_order(o)
        if not meta:
            raise RuntimeError(tr("找不到这张单生成时的记录（订单文件夹里的 _programma），可能是旧版本生成的，或者文件夹搬走了"))
    return OE.load(meta, st, demand=demand)


def order_edit_apply(st, state, res, via="desktop", actor=None):
    """修改订单写进去：订单文件 + 汇总文件 + 订单跟踪 + 配货汇总表（带审计）→ order_edit.apply 的结果（含 undo）"""
    import order_edit as OE
    out = OE.apply(state, res, st, actor=actor or (st.me if st is not None else None))
    m = res["meta"]
    audit(actor or (st.me if st is not None else ""), via, "order_edit",
          {"supplier": m["supplier"], "day": m.get("day"), "meta": m["_path"],
           "moves": [[str(a) for a in mv] for mv in res["moves"]], "cells": len(res["cells"]),
           "resend": [str(k) for k in res.get("resend") or []]},
          {"files": [os.path.basename(p) for p in out["files"]], "orders": out["orders"], "warns": out.get("warns")})
    return out


def order_edit_undo(st, u, via="desktop", actor=None):
    import order_edit as OE
    OE.undo(u, st)
    audit(actor or (st.me if st is not None else ""), via, "order_edit_undo", {"meta": u.get("meta")}, None)


# ===================================================================== BMS 分货（2026-12-02 第一期；12-11 人工记录改成同步文件夹共享）
def bms_split_load(settings, today=None, log=print, progress=None, actor=None, via="desktop", st=None, db=None):
    """到了 BMS 的货 → 每张单的分货任务（bms_split.load；只读数据库 / 订单跟踪 / 订单文件，不改任何东西）"""
    import bms_split as B
    res = B.load(settings, db=db, st=st, today=today, log=log, progress=progress)
    audit(actor or settings.get("user_name") or "", via, "bms_split_load", {"today": str(res["today"])},
          {"tasks": len(res["tasks"]), "unmatched": len(res["unmatched"]), "errors": len(res["errors"])})
    return res


def bms_split_export(settings, task, path, actor=None, via="desktop"):
    """
    导出门店分货清单（意大利文 Excel）→ 存好以后逐行读回来和程序的分配核对（CLAUDE.md：生成文件 → 拿出去之前一定核对）。
    核对不过：删掉文件、抛错（不能当成没问题）
    """
    import bms_split as B
    blocked = [x for x in task["lines"] if x["A"] > 0 and B.level(x) == B.BLOCK]
    if blocked:
        raise RuntimeError(tr("有 {0} 个商品的件数明显不对（红字），先改好再导出：{1}", len(blocked),
                              "、".join(x["desc"][:30] for x in blocked[:3])))
    B.export(task, path)
    problems = B.check_export(task, path)
    audit(actor or settings.get("user_name") or "", via, "bms_split_export",
          {"order": task["id"], "supplier": task["order"].get("supplier"), "path": path},
          {"lines": len(task["lines"]), "per_store": task.get("per_store"), "problems": problems[:5]})
    if problems:
        try:
            os.remove(path)
        except OSError:
            pass
        raise RuntimeError(tr("导出的文件和程序的分配对不上，已删掉：{0}", "；".join(problems[:3])))
    return path


def _bms_notes(settings, notes=None, actor=None, edits=None, manual=None, links=None):
    """BMS 分货的人工记录：传了 notes 用它；传了本机文件路径（测试）→ 本机；不然 bms_split.notes_for（共享的）"""
    import bms_split as B
    import bms_split_notes as N
    if notes is not None:
        return notes
    if edits or manual or links:
        return N.LocalNotes(edits, manual, links, me=actor or "").reload()
    return B.notes_for(settings, me=actor or None)


def bms_split_set_cells(settings, task, cells, actor=None, via="desktop", notes=None):
    """
    改件数 / 确认（cells = [(商品 key, 门店号 / "bms" / "ok", 值)]）：记下来（同步文件夹，同事都看得到）并改好 task 上的数 → task。
    件数要是 0 以上的整数；确认的商品各店合计要等于到货（和页面上「确认选中商品」一样的检查）
    """
    import bms_split as B
    keys = {x["key"]: x for x in task["lines"]}
    clean = []
    for key, field, value in cells:
        if key not in keys:
            raise RuntimeError(tr("这张单没有这个商品：{0}", key))
        field = str(field)
        if field == "ok":
            value = bool(value)
        elif field == "bms" or field in B.STORES:
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise RuntimeError(tr("件数要是整数：{0}", value))
            if value < 0:
                raise RuntimeError(tr("件数不能是负的：{0}", value))
        else:
            raise RuntimeError(tr("不认识的格子：{0}（只能是门店号 1–5 / bms / ok）", field))
        clean.append((key, field, value))
    for key, field, value in clean:
        if field == "ok" and value:
            x = dict(keys[key])
            for k2, f2, v2 in clean:
                if k2 == key and f2 in B.STORES:
                    x["alloc"] = dict(x["alloc"], **{f2: v2})
            x["bms"] = x["A"] - sum(x["alloc"].values())
            if any(lv == B.BLOCK for lv, _f in B.checks(dict(x, acked=True))):
                raise RuntimeError(tr("{0}：各店合计和到货对不上（或件数是负的），先改好件数再确认", x["desc"]))
    n = _bms_notes(settings, notes, actor)
    before = {(k, f): ((n.edits.get(str(task["id"])) or {}).get(k) or {}).get(f) for k, f, _v in clean}
    n.set_cells(task["id"], clean)
    for key, field, value in clean:
        B.apply_edit(task, key, field, value)
    audit(actor or settings.get("user_name") or "", via, "bms_split_set_cells",
          {"order": task["id"], "supplier": task["order"].get("supplier"), "cells": clean[:50]},
          {"before": {f"{k}|{f}": v for (k, f), v in before.items()}})
    return task


def bms_split_clear(settings, task, keys=None, actor=None, via="desktop", notes=None):
    """恢复程序建议：去掉这张单（或这几个商品）手改的件数和确认 → 去掉了几个商品"""
    n = _bms_notes(settings, notes, actor)
    have = dict(n.edits.get(str(task["id"])) or {})
    gone = [k for k in have if not keys or k in keys]
    n.clear(task["id"], keys)
    audit(actor or settings.get("user_name") or "", via, "bms_split_clear",
          {"order": task["id"], "supplier": task["order"].get("supplier"), "keys": list(keys or [])},
          {"before": {k: have[k] for k in gone}})
    return len(gone)


def bms_split_manual_add(settings, receipt, plan, supplier="", actor=None, via="desktop", path=None, notes=None):
    """
    手动分货（用户 2026-12-03：程序对不上入库记录 / 分货单时，自己上传）：入库记录文件（CARICO 模板）+ 分货单（订单文件）。
    先读一遍两个文件（读不了就报错、不记）。共享记录：不在同步文件夹里的文件复制一份进去（同事电脑也打得开）→ 单号
    """
    import bms_split as B
    a = B.read_receipt(receipt, supplier)
    pl = B.read_plan(plan)
    if not pl["items"]:
        raise RuntimeError(tr("分货单里读不到商品（要有门店页 FOIANO / MARLIA…、GRIGLIA PER TUTTI PDV，或门店名做列名的表）"))
    n = _bms_notes(settings, notes, actor, manual=path)
    tid = "m:" + os.path.splitext(os.path.basename(receipt))[0]
    n.add_upload(tid, receipt, plan, supplier or a["supplier"])
    audit(actor or settings.get("user_name") or "", via, "bms_split_manual_add",
          {"receipt": receipt, "plan": plan, "supplier": supplier or a["supplier"]},
          {"id": tid, "lines": len(a["lines"]), "pcs": sum(x["qty"] for x in a["lines"]), "plan_items": len(pl["items"])})
    return tid


def bms_split_manual_remove(settings, task_id, actor=None, via="desktop", path=None, notes=None):
    """删掉一张手动分货（只删记录，不动入库记录 / 分货单文件）→ 删了几张"""
    n = _bms_notes(settings, notes, actor, manual=path)
    k = sum(1 for u in n.manual["uploads"] if u.get("id") == task_id)
    if k:
        n.remove_upload(task_id)
    audit(actor or settings.get("user_name") or "", via, "bms_split_manual_remove", {"id": task_id}, {"removed": k})
    return k


def bms_split_set_plan(settings, task, plan, actor=None, via="desktop", path=None, notes=None):
    """一张单换一个分货单（自动找的不对时）：先读一遍，读得到商品才记 → read_plan 的结果；plan=None 恢复自动找的"""
    import bms_split as B
    pl = None
    if plan:
        pl = B.read_plan(plan)
        if not pl["items"]:
            raise RuntimeError(tr("分货单里读不到商品（要有门店页 FOIANO / MARLIA…、GRIGLIA PER TUTTI PDV，或门店名做列名的表）"))
    n = _bms_notes(settings, notes, actor, manual=path)
    old = n.manual["plans"].get(str(task["id"]))
    n.set_plan(task["id"], plan)
    audit(actor or settings.get("user_name") or "", via, "bms_split_set_plan",
          {"order": task["id"], "supplier": task["order"].get("supplier"), "plan": plan},
          {"plan_items": len(pl["items"]) if pl else None, "before": old})
    return pl


def bms_split_set_stores(settings, task, stores, actor=None, via="desktop", path=None, notes=None):
    """
    指定一张 BMS 单是哪几家店凑的（过渡期同事做的订单文件五家店都在、程序认不出来时，用户 2026-12-05 GLOBO）。
    stores 空 / None = 恢复程序自己认的 → 记下的门店号列表
    """
    import bms_split as B
    st = sorted({str(s) for s in (stores or []) if str(s) in B.STORES})
    n = _bms_notes(settings, notes, actor, manual=path)
    old = n.manual["stores"].get(str(task["id"]))
    n.set_stores(task["id"], st)
    audit(actor or settings.get("user_name") or "", via, "bms_split_set_stores",
          {"order": task["id"], "supplier": task["order"].get("supplier"), "stores": st}, {"before": old})
    return st


def bms_split_link(settings, task, key, yes, actor=None, via="desktop", path=None, notes=None):
    """
    疑似换条码：人确认「是同一商品」（yes=True）/「不是同一商品」。以后的单子这个新编号 / 条码也按原商品认。
    不改数据库（程序只读）；要关联的新条码用 bms_split_export_links 导出给人去录 → links
    """
    import bms_split as B
    ln = next(x for x in task["lines"] if x["key"] == key)
    sw = ln.get("swap")
    if not sw:
        raise RuntimeError(tr("这一行没有疑似换条码"))
    lid = B.link_id(ln)
    if not lid:
        raise RuntimeError(tr("这一行没有商品编号也没有条码，记不了"))
    n = _bms_notes(settings, notes, actor, links=path)
    n.link(lid, B.link_rec(ln, sw, supplier=task["order"].get("supplier") or "", by=actor or ""), yes)
    audit(actor or settings.get("user_name") or "", via, "bms_split_link",
          {"order": task["id"], "new": lid, "old": sw.get("code") or sw.get("ean"), "yes": bool(yes)}, None)
    return n.links


def bms_split_unlink(settings, task, key, actor=None, via="desktop", path=None, notes=None):
    """取消「是同一商品」：这个商品下面换了条码到的那几行回到订单外商品"""
    ln = next(x for x in task["lines"] if x["key"] == key)
    ids = [sw["id"] for sw in ln.get("swap_in") or ()]
    n = _bms_notes(settings, notes, actor, links=path)
    n.unlink(ids)
    audit(actor or settings.get("user_name") or "", via, "bms_split_unlink", {"order": task["id"], "ids": ids}, None)
    return n.links


def bms_split_export_links(settings, out, actor=None, via="desktop", path=None, notes=None):
    """确认过的换条码 → Excel（给负责录数据的人在管理系统里关联新条码）→ 几条"""
    import bms_split as B
    n = B.export_links(_bms_notes(settings, notes, actor, links=path).links, out)
    audit(actor or settings.get("user_name") or "", via, "bms_split_export_links", {"path": out}, {"rows": n})
    return n


# ===================================================================== BMS 分货上扫码枪（2026-12-11）
def _bms_who(settings, actor):
    return actor or settings.get("user_name") or ""


def scanner_device_add(settings, name, kind="store", store=None, stores=None, actor=None, via="desktop", session=None):
    """
    新增扫码枪账号（存在预约平台）→ (扫码枪, 配对码)。kind="store"：一台一家店（store = "1"–"5" / "BMS"）；
    kind="manager"（2026-12-12 管理设备）：配对后在 stores（门店号，0 = BMS）之间切换，在哪家店做的事算哪家店。
    配对码 7 天有效、只能用一次；撤销 = 停用（scanner_device_off，马上不能用）再删除。
    """
    import scanner_catalog as SC
    name = str(name or "").strip()
    if not name:
        raise ValueError("要写名称")
    dev, code = SC.add_device(settings, name, store, session=session, kind=kind, stores=stores)
    audit(_bms_who(settings, actor), via, "scanner_device_add",
          {"name": name, "kind": kind, "store": store, "stores": stores}, {"id": dev.get("id")})
    return dev, code


def scanner_device_set(settings, device_id, name=None, store=None, stores=None, actor=None, via="desktop", session=None):
    """改名 / 换门店 / 管理设备改可以切换到的门店（配对不受影响）"""
    import scanner_catalog as SC
    dev = SC.update_device(settings, device_id, name, store, session=session, stores=stores)
    audit(_bms_who(settings, actor), via, "scanner_device_set",
          {"id": device_id, "name": name, "store": store, "stores": stores}, {"ok": True})
    return dev


def scanner_device_off(settings, device_id, active=False, actor=None, via="desktop", session=None):
    """停用（马上不能用，要再用得重新配对）/ 启用"""
    import scanner_catalog as SC
    dev = SC.set_active(settings, device_id, active, session=session)
    audit(_bms_who(settings, actor), via, "scanner_device_" + ("on" if active else "off"), {"id": device_id}, {"ok": True})
    return dev


def bms_scanner_send(settings, task, actor=None, via="desktop", notes=None, tasks=None, sync=True, session=None):
    """
    核对好的单发到 BMS 扫码枪（记在共享记录，下一次同步整份发到平台）。有红字 / 没确认的提示 / 凑单门店没确认 → 不发。
    tasks 给了（这一页读到的全部单）就马上同步一次 → {"sent", "sync"}；撤销 = bms_scanner_unsend
    """
    import bms_scanner as BS
    n = _bms_notes(settings, notes, actor)
    if not n.shared:
        raise RuntimeError(tr("扫码枪分货要先在设置里选订单跟踪文件夹（记录放同步文件夹，几台电脑都看得到）"))
    bad = BS.send_problems(task)
    if bad:
        raise RuntimeError(tr("这张单还不能发到扫码枪：{0}", "；".join(bad)))
    BS.split_out(task, n)                           # 各店 + 留 BMS ≠ 到了 → 这里就挡住
    n.send(task["id"])
    out = {"sent": str(task["id"]), "sync": None}
    audit(_bms_who(settings, actor), via, "bms_scanner_send", {"task": task["id"]})
    if sync and tasks is not None:
        out["sync"] = bms_scanner_sync(settings, tasks, actor=actor, via=via, notes=n, session=session)
    return out


def bms_scanner_unsend(settings, task, actor=None, via="desktop", notes=None, tasks=None, sync=True, session=None):
    """从扫码枪撤回（下一次同步平台上取消；扫码枪上打的勾留在共享记录里）"""
    n = _bms_notes(settings, notes, actor)
    n.unsend(task["id"])
    audit(_bms_who(settings, actor), via, "bms_scanner_unsend", {"task": task["id"]})
    out = {"unsent": str(task["id"]), "sync": None}
    if sync and tasks is not None:
        out["sync"] = bms_scanner_sync(settings, tasks, actor=actor, via=via, notes=n, session=session)
    return out


def bms_scanner_sync(settings, tasks, actor=None, via="desktop", notes=None, session=None, publish=True, save=True):
    """
    和 BMS 扫码枪同步一次（bms_scanner.sync）：取回扫码枪打的勾 / 改的件数 / 齐了的店，记进共享记录并套到 tasks 上；
    发出去的单整份发到平台。→ {"events", "closed", "sent"}
    """
    import bms_scanner as BS
    n = _bms_notes(settings, notes, actor)
    out = BS.sync(settings, n, tasks, session=session, publish=publish)
    if save:
        from settings import save_settings
        save_settings(settings)                      # 取到哪（cursor）
    audit(_bms_who(settings, actor), via, "bms_scanner_sync", {"cursor": BS.cfg(settings).get("cursor")},
          {"events": out["events"], "closed": out["closed"], "sent": out["sent"]})
    return out


def bms_scanner_export_ito(settings, task, stores, folder=None, actor=None, via="desktop", notes=None, db=None,
                           force=False, tasks=None, sync=True, session=None, prods=None, stock=None):
    """
    几家店的 ITO 清单（导入 ITO 做 DDT）：一店一个 Excel，写好逐行核对；记这几家店「DDT 在做」（扫码枪上锁住），
    每家店都生成了 → 这张单关掉。发到了扫码枪、扫码枪上还没「齐了」的店要 force（界面上先问）。
    → {"files": [(门店号, 路径)], "not_ready": [门店号], "closed", "sync"}；撤销 = bms_scanner_unddt
    """
    import bms_scanner as BS
    n = _bms_notes(settings, notes, actor)
    stores = [str(s) for s in stores]
    st = BS.state_of(n, task["id"])
    bad = [x for x in task["lines"] if B_level(x) == "block"]
    if bad:
        raise RuntimeError(tr("这张单有红字（{0}），先改好再生成清单", bad[0]["desc"]))
    not_ready = [s for s in stores if st["sent"] and not st["ready"].get(s)]
    if not_ready and not force:
        return {"files": [], "not_ready": not_ready, "closed": [], "sync": None}
    folder = folder or BS.ito_folder(settings)
    if not folder:
        raise RuntimeError(tr("没设置订单跟踪文件夹：清单放哪要自己选"))
    own = db is None and prods is None
    if own:
        import reorder_service as R
        db = R.make_db(settings.get("db") or None)
    try:
        files = BS.export_ito(task, stores, folder, db=db, prods=prods, stock=stock)
    finally:
        if own:
            try:
                db.engine.dispose()
            except Exception:                       # noqa: BLE001
                pass
    done = [s for s, _p in files]
    if done and n.shared:
        n.set_ddt(task["id"], done)
    closed = BS.auto_close([task], n) if n.shared else []
    audit(_bms_who(settings, actor), via, "bms_scanner_export_ito", {"task": task["id"], "stores": stores, "force": force},
          {"files": [p for _s, p in files], "closed": closed})
    out = {"files": files, "not_ready": not_ready, "closed": closed, "sync": None}
    if sync and tasks is not None and n.shared and st["sent"]:
        try:
            out["sync"] = bms_scanner_sync(settings, tasks, actor=actor, via=via, notes=n, session=session)
        except Exception as e:                      # noqa: BLE001  清单已经好了；扫码枪下次同步再锁
            out["sync_error"] = str(e)
    return out


def bms_scanner_unddt(settings, task, stores, actor=None, via="desktop", notes=None):
    """撤销「DDT 在做」（清单生成错了要重来）：这几家店扫码枪上又能改；关了的单重新打开（再发一次）"""
    n = _bms_notes(settings, notes, actor)
    n.unset_ddt(task["id"], stores)
    st = n.scan_of(task["id"])
    if st["closed"] and st["sent"]:
        n.send(task["id"])
    audit(_bms_who(settings, actor), via, "bms_scanner_unddt", {"task": task["id"], "stores": list(stores)})


def B_level(x):
    import bms_split as B
    return B.level(x)


# ===================================================================== 供应商 Griglia：写回 SCHEDA（2026-12-05 第 3 步）
SCHEDA_BACKUPS = 5        # 同步文件夹 Griglia programma\backup 里每份 SCHEDA 留最近 5 份写回前的备份（别的电脑也能撤销）


def write_scheda_cells(path, writes, excel=None):
    """用 Excel 打开 path，按 writes 改格子的值（只改值，不碰格式 / 图片），存盘。excel = 测试用的假 Excel"""
    own = excel is None
    if own:
        import pythoncom
        import win32com.client as win32
        pythoncom.CoInitialize()
        excel = win32.DispatchEx("Excel.Application")
        excel.Visible = False
        excel.DisplayAlerts = False
        excel.ScreenUpdating = False
    wb = None
    try:
        wb = excel.Workbooks.Open(os.path.abspath(path))
        for w in writes:
            wb.Worksheets(w["sheet"]).Cells(w["row"], w["col"]).Value = w["value"]
        wb.Save()
    finally:
        if wb is not None:
            try:
                wb.Close(SaveChanges=False)
            except Exception:
                pass
        if own:
            try:
                excel.Quit()
            except Exception:
                pass


def scheda_diff(before, after, writes, limit=200):
    """
    改之前 / 改之后两份 SCHEDA 每一页逐格比（内容、公式、删除线）：只有 writes 里那几格可以变，而且要变成要写的值。
    返回 ([(页!格子, 改之前, 改之后)], 比了几个格子)
    """
    import openpyxl
    import griglia_replace as GR
    import supplier_grid as SG
    from openpyxl.utils import get_column_letter
    wb = openpyxl.load_workbook(before, read_only=True)
    try:
        sheets = list(wb.sheetnames)
    finally:
        wb.close()
    wb = openpyxl.load_workbook(after, read_only=True)
    try:
        if list(wb.sheetnames) != sheets:
            return [("（页）", ", ".join(sheets), ", ".join(wb.sheetnames))], 0
    finally:
        wb.close()
    want = {(w["sheet"], w["row"], w["col"]): w for w in writes}
    out, n = [], 0
    for t in sheets:
        width = max([GR._data_width(before, t)] + [c for (s, _r, c) in want if s == t])
        b = GR._sheet_cells(before, t, width)
        a = GR._sheet_cells(after, t, width)
        n += len(b)
        for key in sorted(set(b) | set(a)):
            r, c = key
            w = want.get((t, r, c))
            bv, av = b.get(key, (None, False)), a.get(key, (None, False))
            if w is not None:
                ok = SG._same_cell(w["f"], av[0], w["value"]) and av[1] == bv[1]
            else:
                ok = bv == av
            if not ok:
                out.append(("%s!%s%d" % (t, get_column_letter(c), r), bv[0], av[0]))
                if len(out) >= limit:
                    return out, n
        for (s, r, c), w in want.items():           # 要写的格子原来是空的：上面没比到
            if s == t and (r, c) not in a and (r, c) not in b and w["value"] not in (None, ""):
                out.append(("%s!%s%d" % (t, get_column_letter(c), r), None, None))
    return out, n


def _scheda_backup(store, target):
    import shutil
    from datetime import datetime
    bdir = os.path.join(store, "backup")
    os.makedirs(bdir, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(target))
    bk = os.path.join(bdir, f"{stem}_{datetime.now():%Y%m%d_%H%M%S}{ext}")
    shutil.copy2(target, bk)
    olds = sorted(f for f in os.listdir(bdir) if f.startswith(stem + "_") and f.endswith(ext))
    for f in olds[:-SCHEDA_BACKUPS]:
        try:
            os.remove(os.path.join(bdir, f))
        except OSError:
            pass
    return bk


def scheda_writeback(settings, sid, by=None, via="desktop", excel=None, log=None, out=None, book=None):
    """
    把程序里改过的价格 / 箱规等写回这家供应商的 SCHEDA（用户 12-04：点「更新 SCHEDA」才写）：
      1. supplier_grid.plan_writeback 算出要改的格子（公式格、导入后 Excel 里改过的格子不动，列在 skipped）；
      2. 本机临时副本上用 Excel 改 → 逐页逐格核对：只有这几格变了、变成要写的值；
      3. out 给了 = 模拟：改好的副本存到 out，原文件不动；
      4. 不是模拟：原文件这段时间没人动过、没被 Excel 打开 → 先备份（同步文件夹 Griglia programma\\backup）→ 放回；
         记一条 writeback 记录（撤销用）→ 只重读这一家的 SCHEDA 存成新的导入（程序里这家「还没写回」清掉）。
    返回 {"plan", "checked", "out" 或 "backup" / "event"}
    """
    import shutil
    import tempfile
    import supplier_grid as SG
    book = book or SG.load(settings)
    if book is None:
        raise RuntimeError(tr("还没导入过供应商 Griglia"))
    s = book.by_id.get(sid)
    if s is None:
        raise RuntimeError(tr("没有这家供应商"))
    target = s["path"]
    by = by or settings.get("user_name") or os.environ.get("USERNAME") or ""
    d, name = os.path.dirname(target), os.path.basename(target)
    if not os.path.isfile(target):
        raise RuntimeError(tr("找不到 SCHEDA：{0}", target))
    if os.path.exists(os.path.join(d, "~$" + name)):
        raise RuntimeError(tr("SCHEDA 正被 Excel 打开着（{0}），请先关掉", name))
    plan = SG.plan_writeback(book, sid)
    res = {"plan": plan, "checked": 0, "file": target}
    if not plan["writes"]:
        return res
    st0 = os.stat(target)
    tmp_dir = tempfile.mkdtemp(prefix="casate_scheda_")
    work = os.path.join(tmp_dir, name)
    try:
        shutil.copy2(target, work)
        write_scheda_cells(work, plan["writes"], excel=excel)
        diffs, n = scheda_diff(target, work, plan["writes"])
        res["checked"] = n
        if diffs:
            if log:
                for c, b_, a_ in diffs:
                    log(f"⚠ SCHEDA 核对：{c} {b_!r} → {a_!r}")
            sample = "；".join(f"{c}：{b_!r} → {a_!r}" for c, b_, a_ in diffs[:3])
            raise RuntimeError(tr("核对没通过：除了要改的格子，还有 {0} 个格子不对（{1}），原文件没有改", len(diffs), sample))
        if out:
            shutil.copy2(work, out)
            res["out"] = out
            audit(by, via, "scheda_writeback_simulate", {"file": target, "out": out, "cells": len(plan["writes"])}, None)
            return res
        st1 = os.stat(target)
        if (st1.st_mtime, st1.st_size) != (st0.st_mtime, st0.st_size) or os.path.exists(os.path.join(d, "~$" + name)):
            raise RuntimeError(tr("改的时候 SCHEDA 被别人打开或保存过（{0}），没有放回，请再试一次", name))
        bk = _scheda_backup(book.store, target)
        tmp = target + ".casate_tmp"
        shutil.copy2(work, tmp)
        os.replace(tmp, target)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    st2 = os.stat(target)
    ev = SG.add_event(book.store, {"op": "writeback", "id": SG.new_id(), "sid": sid, "file": target, "backup": bk,
                                   "cells": len(plan["writes"]), "size": st2.st_size, "mtime": st2.st_mtime,
                                   "items": len({w["k"] for w in plan["writes"]})})
    SG.reimport_one(book.store, sid, target)
    audit(by, via, "scheda_writeback", {"file": target, "backup": bk, "cells": len(plan["writes"]),
                                        "skipped": len(plan["skipped"])}, None)
    res.update(backup=bk, event=ev)
    return res


def scheda_writeback_undo(settings, ev, by=None, via="desktop", store=None):
    """撤销一次写回：SCHEDA 写回以后没人再动过 → 用备份换回去、重读这一家；动过了就不自动撤销（说明备份在哪）"""
    import shutil
    import supplier_grid as SG
    store = store or SG.store_dir(settings)
    target, bk = ev["file"], ev["backup"]
    by = by or settings.get("user_name") or os.environ.get("USERNAME") or ""
    if not os.path.isfile(bk):
        raise RuntimeError(tr("找不到备份：{0}", bk))
    d, name = os.path.dirname(target), os.path.basename(target)
    st = os.stat(target)
    if abs(st.st_mtime - ev["mtime"]) > 2 or st.st_size != ev["size"]:
        raise RuntimeError(tr("写回以后 SCHEDA 又被改过，不能自动撤销。写回前的备份在：{0}", bk))
    if os.path.exists(os.path.join(d, "~$" + name)):
        raise RuntimeError(tr("SCHEDA 正被 Excel 打开着（{0}），请先关掉", name))
    tmp = target + ".casate_tmp"
    shutil.copy2(bk, tmp)
    os.replace(tmp, target)
    SG.add_event(store, {"op": "writeback_undo", "target": ev["id"], "sid": ev["sid"], "file": target})
    SG.reimport_one(store, ev["sid"], target)
    audit(by, via, "scheda_writeback_undo", {"file": target, "backup": bk}, None)
