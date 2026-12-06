# -*- coding: utf-8 -*-
"""
MCP 工具：DETERSIVO 采购全流程（2026-12-05 用户：「把整个程序可以用的功能都加进 MCP 协议…让 AI 全面接管程序，
从明天的 DETERSIVO 订货开始测试；先拿上周的门店清单测试整个流程」）。业务都在 deter_flow.py（不依赖界面）。

两种用法：
- **演练**（deter_test_start）：门店清单 / 扣减文件 / 订单跟踪复制一份到程序文件夹 mcp_sandbox\\…，整个流程在副本上跑，
  每一步直接做（只改副本）；报价、Griglia、数据库读真的（只读）；不写扫码枪平台、不存历史；**任何发信都挡住**。
  演练期间所有 MCP 工具看到的「订单跟踪」都是副本（orders_list 等），deter_test_stop 换回真的。
- **正式**（没开演练）：工作文件夹是设置里真的 DETERSIVO 文件夹；会写文件 / 登记订单跟踪 / 发信的步骤
  （deter_confirm、deter_compare、deter_send_prepare）都只先给出要做什么 + 确认号，用户在对话里同意后 apply_change 才做。

要几分钟的活（检查清单、比价）放在一条一直活着的后台线程里做（用 Excel，线程不退出，和界面一样）：
工具先等一会儿，没做完就返回任务号，用 deter_job 看进度。
"""
import os
import queue
import threading
import time
import traceback

WAIT = 45                       # 工具等后台任务最多几秒（MCP 客户端一次调用不要等太久）
STORE_IDS = {"FOIANO": 1, "MARLIA": 2, "S.FILIPPO": 3, "SFILIPPO": 3, "S.MARCO": 4, "SMARCO": 4,
             "S.CONCORDIO": 5, "SCONCORDIO": 5}
VERDICT_ZH = {"none": "不订", "less": "少订", "more": "多订", "same": "照清单订", "nodb": "数据库没有", "transfer": "建议调货"}


# ============================================================================ 后台线程
class _Worker:
    """一条一直活着的线程，按顺序做（用过 COM 的线程退出会卡死，CLAUDE.md）"""

    def __init__(self):
        self.q = queue.Queue()
        self.t = None
        self.lock = threading.Lock()

    def submit(self, fn):
        with self.lock:
            if self.t is None:
                self.t = threading.Thread(target=self._loop, name="mcp-deter", daemon=True)
                self.t.start()
        self.q.put(fn)

    def _loop(self):
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception:
            pass
        while True:
            fn = self.q.get()
            try:
                fn()
            except BaseException:
                traceback.print_exc()


WORKER = _Worker()


def _S(ctx):
    return ctx.setdefault("deter", {})


def _running(ctx):
    return [j for j in (ctx.get("deter_jobs") or {}).values() if j["state"] in ("排队", "进行中")]


def start_job(ctx, name, fn, wait=WAIT):
    """fn(log) 放到后台做 → 等 wait 秒；做完了返回结果，没做完返回任务号"""
    busy = _running(ctx)
    if busy:
        raise RuntimeError(f"还有任务在做：{busy[0]['id']}（{busy[0]['name']}），用 deter_job 看，做完再开始下一步")
    jobs = ctx.setdefault("deter_jobs", {})
    jid = f"{name}-{len(jobs) + 1}"
    j = {"id": jid, "name": name, "state": "排队", "log": [], "t0": time.time(), "t1": None, "result": None, "error": None}

    def log(m):
        j["log"].append(str(m))
        try:
            import sys
            print(f"[{jid}] {m}", file=sys.stderr)
        except Exception:
            pass

    def run():
        j["state"] = "进行中"
        try:
            j["result"] = fn(log)
        except Exception as e:
            j["error"] = f"{type(e).__name__}: {e}"
            log(traceback.format_exc())
        finally:
            j["t1"] = time.time()
            j["state"] = "出错" if j["error"] else "完成"
    jobs[jid] = j
    WORKER.submit(run)
    end = time.time() + max(0, wait)
    while time.time() < end and j["state"] in ("排队", "进行中"):
        time.sleep(0.3)
    return job_view(j)


def job_view(j, lines=25):
    out = {"任务号": j["id"], "做什么": j["name"], "状态": j["state"],
           "用了几秒": round((j["t1"] or time.time()) - j["t0"]), "最近的过程": [l for l in j["log"] if "Traceback" not in l][-lines:]}
    if j["state"] == "完成":
        out["结果"] = j["result"]
    elif j["state"] == "出错":
        out["出错"] = j["error"]
    else:
        out["下一步"] = f"还没做完，过一会儿调用 deter_job(job=\"{j['id']}\") 看"
    return out


def deter_job(ctx, args):
    jobs = ctx.get("deter_jobs") or {}
    jid = str(args.get("job") or "").strip()
    if not jid:
        if not jobs:
            return {"任务": "没有"}
        jid = list(jobs)[-1]
    j = jobs.get(jid)
    if not j:
        raise RuntimeError(f"没有这个任务号：{jid}（有：{', '.join(jobs) or '无'}）")
    wait = min(max(int(args.get("wait") or 20), 0), WAIT)
    end = time.time() + wait
    while time.time() < end and j["state"] in ("排队", "进行中"):
        time.sleep(0.3)
    return job_view(j, lines=int(args.get("lines") or 25))


# ============================================================================ 模式 / 文件夹
def _real_settings(ctx):
    return ctx.get("real_settings") or ctx["settings"]


def _live(ctx):
    """程序窗口连着 MCP（mcp_bridge）：工具在窗口里执行，ctx["live"] 能动窗口"""
    return ctx.get("live")


def _no_live(ctx, what):
    if _live(ctx):
        raise RuntimeError(f"现在连着程序窗口（{_live(ctx).kind()}），{what}在 MCP 服务那边做：用 window_use(\"none\") 断开窗口再试")


def is_test(ctx):
    return bool(_S(ctx).get("sandbox"))


def mode_text(ctx):
    sb = _S(ctx).get("sandbox")
    if sb:
        return f"演练（副本在 {sb['root']}；只改副本，不发信、不写共享的订单跟踪）"
    return "正式（真的 DETERSIVO 工作文件夹；写文件 / 登记 / 发信都要用户确认）"


def _root(ctx):
    import deter_flow as DF
    sb = _S(ctx).get("sandbox")
    if sb:
        return sb["root"]
    r = DF.real_root(ctx["settings"])
    if not r:
        raise RuntimeError("找不到 DETERSIVO 工作文件夹（设置里的 wholesale_root）")
    return r


def _price_dir(ctx):
    """报价：演练也读真的（只读）"""
    import deter_flow as DF
    import workspace as W
    r = DF.real_root(_real_settings(ctx))
    return W.price_dir(r) if r else ""


def _sid(v):
    if v in (None, ""):
        return None
    s = str(v).strip().upper().replace(" ", "")
    if s.isdigit():
        return int(s)
    if s in STORE_IDS:
        return STORE_IDS[s]
    for k, n in STORE_IDS.items():
        if s in k or k in s:
            return n
    raise ValueError(f"不认识的门店：{v}（FOIANO / MARLIA / S.FILIPPO / S.MARCO / S.CONCORDIO 或 1–5）")


def _sname(sid):
    import workspace as W
    return W.STORES.get(int(sid), str(sid)) if sid not in (None, "") else ""


def _mark(ctx, what):
    if is_test(ctx):
        return
    try:
        import workspace as W
        s = ctx["settings"]
        W.mark_working(_root(ctx), (s.get("user_name") or os.environ.get("USERNAME") or "") + " · Claude", what)
    except Exception:
        pass


# ============================================================================ 总览 / 演练开关
def deter_status(ctx, args):
    import deter_flow as DF
    S = _S(ctx)
    out = {"模式": mode_text(ctx)}
    out.update(DF.status(_root(ctx), _price_dir(ctx)))
    lv = _live(ctx)
    if lv:
        out["程序窗口"] = {"连着": lv.kind(), "正在做": "是（检查 / 比价进行中）" if lv.running() else "没有",
                       "说明": "工具都在这个窗口里做：用户看得到每一步，窗口里改的箱数你也读得到；window_show 切给用户看"}
        try:
            _rows(ctx)
        except RuntimeError:
            S.pop("rows", None)
    if S.get("rows") is not None:
        out["检查结果（内存里）"] = _check_summary(ctx)["各门店"]
    if S.get("batch"):
        out["这一批的门店文件夹"] = S["batch"]["stores"]
    out["流程"] = ("① deter_status 看文件 → ② deter_check 检查门店清单、deter_check_lines 看明细、deter_set_boxes 改确定箱数 → "
                 "③ deter_confirm 生成各店主订单 → ④ deter_compare 比价分配 → deter_results / deter_result_lines 看结果 → "
                 "⑤ deter_send_list 看要发的订单邮件、deter_send_prepare 发送。演练：先 deter_test_start。")
    return out


def deter_test_start(ctx, args):
    import deter_flow as DF
    from settings import app_dir
    _no_live(ctx, "开演练")
    if _running(ctx):
        raise RuntimeError("还有任务在做，做完再开演练")
    real = _real_settings(ctx)
    src = DF.real_root(real)
    if not src:
        raise RuntimeError("找不到 DETERSIVO 工作文件夹（设置里的 wholesale_root）")
    stores = [_sid(s) for s in args.get("stores") or []] or None
    lists_from = str(args.get("lists_from") or "").strip() or None
    if lists_from:
        import mcp_tools
        mcp_tools._check_path({"settings": real}, lists_from)
        if not os.path.isdir(lists_from):
            raise RuntimeError(f"不是文件夹：{lists_from}")
    sb = DF.sandbox_create(real, src, os.path.join(app_dir(), DF.SANDBOX_DIR), stores=stores, lists_from=lists_from)
    ctx["real_settings"] = real
    ctx["settings"] = DF.test_settings(real, sb)
    ctx["deter"] = {"sandbox": sb}
    ctx["calc"] = {}                         # 别的工具记着的结果是按真的设置算的：清掉
    for k in ("mail", "drafts", "bms"):
        ctx.pop(k, None)
    return {"模式": mode_text(ctx), "复制的门店清单": sb["lists"], "复制的扣减文件": sb["elim"],
            "订单跟踪副本": f"{sb['tracking']}（{sb['tracking_files']} 个文件）",
            "说明": "报价、Griglia 读真的（只读）；数据库只读。演练期间 orders_list 这些工具看到的订单跟踪也是副本。"
                  "下一步 deter_check。做完 deter_test_stop 换回正式。"}


def deter_test_stop(ctx, args):
    _no_live(ctx, "结束演练")
    if _running(ctx):
        raise RuntimeError("还有任务在做，做完再结束演练")
    sb = _S(ctx).get("sandbox")
    if not sb:
        return {"模式": mode_text(ctx), "说明": "本来就不是演练"}
    ctx["settings"] = _real_settings(ctx)
    ctx.pop("real_settings", None)
    ctx["deter"] = {}
    ctx["calc"] = {}
    for k in ("mail", "drafts", "bms"):
        ctx.pop(k, None)
    return {"模式": mode_text(ctx), "演练的文件留着": sb["root"]}


def deter_test_ui(ctx, args):
    """另开一个采购程序窗口，界面上看到的都是演练副本（发不了信、写不了扫码枪平台）"""
    import subprocess
    import sys
    import credentials
    import deter_flow as DF
    from settings import app_dir
    _no_live(ctx, "开演练窗口")
    sb = _S(ctx).get("sandbox")
    if not sb:
        raise RuntimeError("还没开演练（先 deter_test_start）")
    info = DF.ui_prepare(_real_settings(ctx), sb, credentials.cred_path())
    env = dict(os.environ, **info["env"])
    py = sys.executable
    if py.lower().endswith("python.exe"):
        w = py[:-len("python.exe")] + "pythonw.exe"
        py = w if os.path.exists(w) else py
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([py, os.path.join(app_dir(), "main.py")], cwd=app_dir(), env=env, creationflags=flags,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    return {"打开了": "演练窗口（标题写着【演练窗口 · 副本数据 · 不会发信】）",
            "看到的": f"DETERSIVO 工作文件夹 = {sb['root']}；订单跟踪 = 副本；批发商比价 = 副本里今天的结果",
            "挡住的": "邮箱、预约平台的密码没给 → 发不了信、写不了扫码枪平台；PIANO 不会写（副本里没有 PIANO）",
            "说明": "演练窗口里可以照常点「开始」「确认」「比价」看每一步；改设置只改副本的设置。看完关掉这个窗口就行。"}


# ============================================================================ ② 检查门店清单
def deter_check(ctx, args):
    import deter_flow as DF
    S = _S(ctx)
    root, pd_ = _root(ctx), _price_dir(ctx)
    stores = [_sid(s) for s in args.get("stores") or []] or None
    assign = {str(k): _sid(v) for k, v in (args.get("assign") or {}).items()}
    settings = ctx["settings"]
    lv = _live(ctx)
    if lv:
        if lv.running():
            raise RuntimeError("程序窗口里还有任务在做（检查 / 比价），做完再开始")
        lv.check()
        lv.log("开始检查门店清单")
        return {"在窗口里": "已经在程序窗口里点了「开始」检查门店清单（进度在窗口里；认不出门店的清单窗口会问用户）。"
                          "过一会儿用 deter_status 看检查完没有，再 deter_review / deter_check_lines。"}
    _mark(ctx, "检查门店清单")

    def work(log):
        rows, meta, unknown = DF.check(settings, root, pd_, stores=stores, log=log, assign=assign)
        S.update(rows=rows, meta=meta, unknown=unknown, batch=None)
        return _check_summary(ctx)
    return start_job(ctx, "检查门店清单", work)


def _rows(ctx):
    S = _S(ctx)
    lv = _live(ctx)
    if lv:                                       # 窗口里的检查结果（用户在窗口里改的箱数也在里面）
        rows, meta = lv.rows()
        if not rows:
            raise RuntimeError("程序窗口里还没检查门店清单（deter_check 会在窗口里点「开始」）"
                               + ("：窗口正在检查，过一会儿再看" if lv.running() else ""))
        S["rows"], S["meta"] = rows, meta
        return rows, meta
    if S.get("rows") is None:
        raise RuntimeError("还没检查门店清单，先 deter_check")
    return S["rows"], S["meta"]


def _check_summary(ctx):
    import collections
    import deter_flow as DF
    rows, meta = _rows(ctx)
    moves, _nf = [], {}
    try:
        moves, _nf = DF.transfer_plan(ctx["settings"], rows, meta)
    except Exception:
        pass
    mi, _mo = DF.move_maps(moves)
    per = []
    for sid in meta["stores"]:
        xs = [x for x in rows if x.get("store") == sid]
        cnt = collections.Counter(VERDICT_ZH.get(x.get("verdict"), x.get("verdict")) for x in xs)
        per.append({"门店": _sname(sid), "商品": len(xs), "清单箱数": sum(x.get("lbox") or 0 for x in xs),
                    "确定箱数": sum(x.get("fbox") or 0 for x in xs), "要订的商品": sum(1 for x in xs if (x.get("fbox") or 0) > 0),
                    "估算金额": round(sum(DF.line_amount(x, mi) for x in xs), 2), "判断": dict(cnt),
                    "报价里都没有": sum(1 for x in xs if (x.get("fbox") or 0) > 0 and not x.get("in_quote")),
                    "不在 Griglia": sum(1 for x in xs if x.get("in_grid") is False),
                    "人改过": sum(1 for x in xs if x.get("edited")),
                    "清单文件": os.path.basename((meta.get("files") or {}).get(sid) or "")})
    big = DF.big_lines(rows, moves)
    return {"模式": mode_text(ctx), "各门店": per,
            "金额异常的商品（生成主订单前一定要给用户看）": [_big(x, a, v) for x, a, v in big[:30]],
            "门店间调货": {"商品": len(moves), "少订箱数": sum(m["colli_before"] - m["colli_after"] for m in moves)},
            "认不出门店的清单（用 assign 说明是哪家）": _S(ctx).get("unknown") or [],
            "报价": meta.get("quote_labels"),
            "下一步": "deter_check_lines 看明细（show=review 看要审核的），deter_set_boxes 改确定箱数，都好了 deter_confirm"}


def _big(x, a, v):
    return {"门店": _sname(x.get("store")), "编号": x.get("code"), "商品": x.get("name"), "确定箱数": x.get("fbox"),
            "每箱": x.get("pack"), "金额": round(a, 2), "到货后够卖天数": round(v) if v not in (None, float("inf")) else None}


def _verdict_text(x):
    """和窗口「判断」列一样，按现在的确定箱数算（人在窗口里改了箱数，存着的 verdict 不会跟着变）"""
    try:
        import reorder_service as R
        return R.review_verdict(x.get("lbox"), x.get("fbox"), False, x.get("in_db", True), None, "照清单订")[1]
    except Exception:
        return VERDICT_ZH.get(x.get("verdict"), x.get("verdict"))


def _line(x, a=None):
    import check_rules as CR
    out = {"编号": x.get("code"), "条码": x.get("ean"), "商品": x.get("name"), "门店": _sname(x.get("store")),
           "清单箱数": x.get("lbox"), "系统建议箱数": x.get("sbox"), "确定箱数": x.get("fbox"), "每箱件数": x.get("pack"),
           "件价": x.get("price"), "最便宜的报价": x.get("quote_sup"), "判断": _verdict_text(x),
           "库存": x.get("inv0"), "日均": round(float(x["daily0"]), 2) if x.get("daily0") is not None else None,
           "在途件数": x.get("transit_pcs"), "等级": x.get("tier") or x.get("abc"),
           "在 Griglia": x.get("in_grid"), "有报价": x.get("in_quote"), "数据库有": x.get("in_db", True)}
    if a is not None:
        out["金额"] = round(a, 2)
    for k, name in (("protect", "保护"), ("list_reason", "门店写的原因"), ("stock_report", "门店报库存不对"),
                    ("deter_missing", "上次没到")):
        if x.get(k):
            out[name] = x.get(k)
    if x.get("edited") or CR._edited(x):
        out["改过"] = "AI / 人改过" if x.get("ai_reason") or x.get("edited") else "人在窗口里改过"
    try:
        r = CR.store_reason(x)
        if r:
            out["门店写的原因"] = r
    except Exception:
        pass
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def deter_check_lines(ctx, args):
    import check_rules as CR
    import deter_flow as DF
    rows, meta = _rows(ctx)
    sid = _sid(args.get("store"))
    show = str(args.get("show") or "review")
    q = str(args.get("search") or "").strip().lower()
    xs = [x for x in rows if sid is None or x.get("store") == sid]
    moves, _nf = DF.transfer_plan(ctx["settings"], rows, meta)
    mi, _mo = DF.move_maps(moves)
    if show == "review":
        xs = [x for x in xs if (x.get("fbox") or 0) != (x.get("lbox") or 0)                 # 程序改了门店清单的箱数
              or ((x.get("fbox") or 0) > 0 and not x.get("in_quote"))                        # 要订但几家都没报价
              or x.get("stock_report") or x.get("deter_missing") or x.get("in_db") is False]
    elif show == "order":
        xs = [x for x in xs if (x.get("fbox") or 0) > 0]
    elif show == "noquote":
        xs = [x for x in xs if (x.get("fbox") or 0) > 0 and not x.get("in_quote")]
    elif show == "big":
        big = {id(x) for x, _a, _v in DF.big_lines(rows, moves)}
        xs = [x for x in xs if id(x) in big]
    elif show == "edited":                              # 人在窗口里改的（只改了确定箱数）也算
        xs = [x for x in xs if x.get("edited") or CR._edited(x)]
    if q:
        xs = [x for x in xs if q in str(x.get("name") or "").lower() or q in str(x.get("code") or "") or q in str(x.get("ean") or "")]
    xs = sorted(xs, key=lambda x: -DF.line_amount(x, mi))
    lim = max(1, min(int(args.get("limit") or 80), 400))
    return {"门店": _sname(sid) if sid else "全部", "看哪些": show, "共几行": len(xs),
            "行": [_line(x, DF.line_amount(x, mi)) for x in xs[:lim]]}


def deter_set_boxes(ctx, args):
    import deter_flow as DF
    rows, _meta = _rows(ctx)
    if _S(ctx).get("batch"):
        raise RuntimeError("已经生成主订单了：要改箱数就重新 deter_check（或在比价结果里改分配）")
    changes = args.get("changes") or [{"store": args.get("store"), "code": args.get("code"), "boxes": args.get("boxes")}]
    done = []
    for c in changes:
        x, old = DF.set_boxes(rows, _sid(c.get("store")), c.get("code"), int(c.get("boxes")))
        done.append({"门店": _sname(x.get("store")), "商品": x.get("name"), "编号": x.get("code"), "原来": old, "现在": x["fbox"],
                     "金额": round(DF.line_amount(x), 2)})
    _live_edited(ctx, done)
    return {"改了": done, "说明": "只改了这次检查的结果（内存里），deter_confirm 时才写进主订单"}


# ============================================================================ AI 一起审核 + 用户教的规则
def _rules_root(ctx):
    """规则文件放真的 DETERSIVO 工作文件夹（演练也用这一份：演练时教的规则正式采购也要用）"""
    import deter_flow as DF
    r = DF.real_root(_real_settings(ctx))
    if not r:
        raise RuntimeError("找不到 DETERSIVO 工作文件夹（设置里的 wholesale_root），规则没地方存")
    return r


def _rules(ctx):
    import deter_rules as DR
    try:
        return DR.load(_rules_root(ctx))["rules"]
    except Exception:
        return []


def deter_rules(ctx, args):
    import deter_rules as DR
    root = _rules_root(ctx)
    d = DR.load(root)
    act = DR.active(d["rules"])
    return {"规则文件": DR.path_for(root), "程序本来的规矩": DR.BUILTIN_NOTES,
            "用户教的规则（在用的）": [DR.describe(r) for r in act],
            "已过期": [DR.describe(r) for r in d["rules"] if r not in act] or None,
            "怎么用": "审核时 deter_review 会自动套用；用户纠正你的时候说出的规律（促销、库存不对、某类商品怎么订…）用 deter_rule_add 记下来"}


def deter_review(ctx, args):
    import deter_flow as DF
    import deter_rules as DR
    rows, meta = _rows(ctx)
    sid = _sid(args.get("store"))
    moves = []
    try:
        moves, _nf = DF.transfer_plan(ctx["settings"], rows, meta)
    except Exception:
        pass
    rules = _rules(ctx)
    props = DF.ai_review(rows, moves, rules, ctx["settings"].get("reorder") or {})
    if sid:
        props = [p for p in props if p["x"].get("store") == sid]
    S = _S(ctx)
    S["review"] = props
    lines = []
    for i, p in enumerate(props, 1):
        x = p["x"]
        lines.append({"序号": i, "门店": _sname(x.get("store")), "商品": x.get("name"), "编号": x.get("code"),
                      "清单箱数": x.get("lbox"), "现在箱数": x.get("fbox"), "我建议": p["boxes"],
                      "金额": f"€{p['amount']:,.0f}" + (f" → €{p['new_amount']:,.0f}" if p["boxes"] != (x.get("fbox") or 0) else ""),
                      "够卖": DR._fmt_days(p["days"]) + (f" → {DR._fmt_days(p['new_days'])}" if p["boxes"] != (x.get("fbox") or 0) else ""),
                      "理由": p["reason"], "依据": p["by"]})
    xs = [x for x in rows if sid is None or x.get("store") == sid]
    edited = [x for x in xs if (x.get("fbox") or 0) != (x.get("lbox") or 0)]
    return {"要你看的": lines,
            "其余的行": {"程序按审核规则改了箱数的": len(edited), "要订但几家都没报价的": sum(1 for x in xs if (x.get("fbox") or 0) > 0 and not x.get("in_quote")),
                     "说明": "这些按程序的审核规则（ABC 够卖天数、新品 / 缺货保护、门店写的原因）处理，要看就 deter_check_lines"},
            "规则": [DR.describe(r) for r in DR.active(rules)] + DR.BUILTIN_NOTES,
            "下一步": "把「要你看的」整理成一张短表给用户（门店、商品、现在 → 建议、一句理由），请用户只说哪几行不对；"
                    "然后 deter_review_apply（accept = 全部照建议 / 列出序号，overrides = 用户改的）。"
                    "用户纠正时说的规律（这是促销、库存不对、这类商品…）用 deter_rule_add 记下来，下次自动照做。"}


def deter_review_apply(ctx, args):
    import deter_flow as DF
    rows, _meta = _rows(ctx)
    S = _S(ctx)
    if S.get("batch"):
        raise RuntimeError("已经生成主订单了：要改箱数就重新 deter_check（或在比价结果里改分配）")
    props = S.get("review")
    if props is None:
        raise RuntimeError("先 deter_review")
    acc = args.get("accept")
    if acc in (None, "all", "全部", True):
        pick = set(range(1, len(props) + 1))
    else:
        pick = {int(i) for i in (acc or [])}
    over = {}
    for o in args.get("overrides") or []:
        if o.get("index") is not None:
            over[int(o["index"])] = int(o["boxes"])
    done = []
    for i, p in enumerate(props, 1):
        if i not in pick and i not in over:
            continue
        x = p["x"]
        b = over.get(i, p["boxes"])
        if b == (x.get("fbox") or 0):
            continue
        _x, old = DF.set_boxes(rows, x.get("store"), x.get("code") or x.get("ean"), b)
        x["ai_reason"] = "用户改的" if i in over else p["reason"]
        done.append({"序号": i, "门店": _sname(x.get("store")), "商品": x.get("name"), "原来": old, "现在": b,
                     "金额": round(DF.line_amount(x), 2), "依据": "用户改的" if i in over else p["by"]})
    _live_edited(ctx, done)
    others = [c for c in (args.get("changes") or [])]
    if others:
        done += deter_set_boxes(ctx, {"changes": others})["改了"]
    return {"改了": done or "没有要改的（建议和现在一样）", "说明": "只改了这次检查的结果（内存里），deter_confirm 时才写进主订单"}


def _live_edited(ctx, done):
    lv = _live(ctx)
    if not lv or not done:
        return
    for d in done[:20]:
        lv.log(f"改箱数 {d.get('门店')} · {d.get('商品')}：{d.get('原来')} → {d.get('现在')}")
    last = done[-1]
    lv.refresh(f"Claude 改了 {len(done)} 个商品的箱数（日志里有明细）", focus=(_sid(last.get("门店")), last.get("编号")))


def window_show(ctx, args):
    lv = _live(ctx)
    if not lv:
        raise RuntimeError("没连着程序窗口（用户打开采购程序后自动连上；window_status 看）")
    step = args.get("step")
    names = {"收集文件": 0, "审核清单": 1, "比价分配": 2, "比价结果": 3, "下单发送": 4, "发送": 4}
    if isinstance(step, str) and not step.strip().isdigit():
        step = names.get(step.strip())
    elif step is not None:
        step = int(step) - 1 if int(step) >= 1 else 0          # 用户说的第 1–5 步
    sid = _sid(args.get("store"))
    err = lv.goto(step, sid, args.get("code"))
    if err:
        raise RuntimeError(err)
    return {"窗口": f"已切到{'第 ' + str(step + 1) + ' 步' if step is not None else ''}"
                    f"{' · ' + _sname(sid) if sid else ''}{' · 商品 ' + str(args.get('code')) if args.get('code') else ''}"}


def deter_rule_add(ctx, args):
    import mcp_tools as MT
    import deter_rules as DR
    a = dict(args)
    a["store"] = _sid(a.get("store"))
    r = DR.clean(a)
    root = _rules_root(ctx)
    return MT._ticket(ctx, "deter_rule_add", {"rule": r}, {
        "操作": "记下一条 DETERSIVO 采购规则（以后每次审核 AI 都照这条做）", "规则": DR.describe(dict(r, id="新")),
        "存在": DR.path_for(root), "谁能看到": "同步文件夹里的规则文件：几台电脑、几个 AI 都用这一份；不改任何订单",
        "说明": "用户说出这条规律就是同意，直接 apply_change"})


def deter_rule_remove(ctx, args):
    import mcp_tools as MT
    import deter_rules as DR
    rid = int(args.get("id"))
    hit = [r for r in DR.load(_rules_root(ctx))["rules"] if int(r.get("id") or 0) == rid]
    if not hit:
        raise RuntimeError(f"没有第 {rid} 条规则")
    return MT._ticket(ctx, "deter_rule_remove", {"id": rid}, {"操作": "删掉一条 DETERSIVO 采购规则", "规则": DR.describe(hit[0])})


# ============================================================================ 缺货找替代（2026-12-06）
def _cand_view(c):
    return {"条码": c["ean"], "名称": c["name"], "相似度": f"{round(c['score'] * 100)}%",
            "规格": None, "最低件价": c.get("best"), "最便宜的批发商": c.get("best_sup"),
            "几家有货": c.get("n"), "在 Griglia": bool(c.get("in_grid"))}


def deter_replacements(ctx, args):
    """要订、几家批发商都没报价的商品 → 这周报价里最相似的商品（和窗口「缺货找替代」页一样）"""
    import commands as C
    import deter_flow as DF
    import deter_replace as DR
    import griglia_replace as GR
    rows, _meta = _rows(ctx)
    root = DF.real_root(_real_settings(ctx)) or _root(ctx)            # Griglia、替代记录：演练也读真的（只读）
    res = C.deter_replacements(_real_settings(ctx), rows, root, _price_dir(ctx))
    S = _S(ctx)
    S["repl"] = dict(res, root=root)
    lv = _live(ctx)
    if lv and hasattr(lv, "show_replacements"):
        lv.show_replacements(res, root)
    sugg = res["sugg"]
    show = args.get("show") or "all"
    lim = int(args.get("limit") or 80)
    out = []
    for i, r in enumerate(sugg):
        if show != "all" and r["verdict"] != show:
            continue
        o = r["old"]
        cs = []
        for c in r["cands"][:3]:
            v = _cand_view(c)
            v["规格"] = GR.change(o.get("name") or "", c["name"])[0] or None
            cs.append(v)
        out.append({"序号": i, "原商品": o.get("name"), "条码": o["ean"], "门店": DR.stores_text(o), "箱数": o.get("boxes"),
                    "原商品在 Griglia": bool(o.get("in_grid")), "结论": DR.VERDICT_ZH[r["verdict"]], "候选": cs})
        if len(out) >= lim:
            break
    c = DR.counts(sugg)
    return {"缺货商品": len(sugg), "可以换（相似度 ≥ 80%）": c[DR.OK], "要人看": c[DR.LOOK], "找不到": c[DR.NONE],
            "明细": out, "在窗口里": "已经显示在「缺货找替代」页" if lv else None,
            "下一步": "整理成短表给用户看（规格不一样的要特别说），用户定了哪些换，用 deter_replace_prepare：picks = [{index, ean（候选条码，"
                    "不填 = 第一个候选）}]"}


def deter_replace_prepare(ctx, args):
    import deter_replace as DR
    import mcp_tools as MT
    rep = _S(ctx).get("repl")
    if not rep:
        raise RuntimeError("先 deter_replacements 查找")
    if is_test(ctx):
        raise RuntimeError("演练模式不能登记替代商品（Griglia 和替代记录是大家共用的真文件）")
    sugg = rep["sugg"]
    picks, view = [], []
    for p in args.get("picks") or []:
        i = int(p.get("index"))
        if not 0 <= i < len(sugg):
            raise RuntimeError(f"没有序号 {i}")
        r = sugg[i]
        e = str(p.get("ean") or "").strip()
        c = next((c for c in r["cands"] if c["ean"] == e), None) if e else (r["cands"][0] if r["cands"] else None)
        if c is None and e:
            hit = [x for x in rep["pool"] if x["ean"] == e]
            if hit:
                import griglia_replace as GR
                c = GR.rescore(r["old"], hit[0])
        if c is None:
            raise RuntimeError(f"序号 {i}（{r['old'].get('name')}）没有这个替代商品 {e}")
        picks.append([i, c["ean"]])
        view.append({"原商品": r["old"].get("name"), "替代成": c["name"], "相似度": f"{round(c['score'] * 100)}%",
                     "怎么登记": "替换进 Griglia" if r["old"].get("in_grid") else "只记替代记录（原商品不在 Griglia）"})
    if not picks:
        raise RuntimeError("picks 是空的")
    n_g = sum(1 for v in view if v["怎么登记"] == "替换进 Griglia")
    return MT._ticket(ctx, "deter_replace", {"picks": picks}, {
        "操作": f"登记 {len(picks)} 个替代商品", "明细": view,
        "改完会": (f"{n_g} 个替换进 Griglia（同步文件夹里的原件，先备份、逐格核对，同事都看得到）；" if n_g else "")
                + "其余只记替代记录。以后门店清单里再有这些商品，检查清单时自动换成替代商品去比价；这次要重新 deter_check。"})


def _do_replace(ctx, args):
    import commands as C
    rep = _S(ctx).get("repl")
    if not rep:
        raise RuntimeError("查找结果没了，重新 deter_replacements")
    picks = []
    for i, e in args["picks"]:
        r = rep["sugg"][i]
        c = next((c for c in r["cands"] if c["ean"] == e), None)
        if c is None:
            hit = [x for x in rep["pool"] if x["ean"] == e]
            import griglia_replace as GR
            c = GR.rescore(r["old"], hit[0]) if hit else None
        if c:
            picks.append((r["old"], c))
    res = C.deter_apply_replacements(_real_settings(ctx), rep["grid"], picks, root=rep["root"],
                                     by=(ctx["settings"].get("user_name") or "") + " · Claude", via="mcp")
    g = res.get("griglia") or {}
    if _live(ctx):
        _live(ctx).log(f"登记了 {len(picks) - len(res.get('skipped') or [])} 个替代商品")
    return {"替换进 Griglia": len(g.get("written") or []), "只记替代记录": res.get("recorded"),
            "Griglia 里没找到（没登记）": res.get("skipped") or None, "Griglia 备份": g.get("backup"),
            "下一步": "重新 deter_check（窗口里会重新检查门店清单），替代商品才换进去"}


# ============================================================================ ③ 确认 → 生成主订单
def _confirm_preview(ctx):
    import deter_flow as DF
    rows, meta = _rows(ctx)
    folders = DF.store_folders(_root(ctx), rows, meta["stores"])
    if not folders:
        raise RuntimeError("这几家门店这次都不用订货")
    s = _check_summary(ctx)
    return {"操作": "确认检查清单，生成各门店的采购主订单", "模式": mode_text(ctx),
            "会建的门店文件夹": {_sname(k): v for k, v in folders.items()},
            "各门店": [{k: p[k] for k in ("门店", "要订的商品", "确定箱数", "估算金额")} for p in s["各门店"] if p["要订的商品"]],
            "金额异常的商品": s["金额异常的商品（生成主订单前一定要给用户看）"], "门店间调货": s["门店间调货"],
            "改完会": "4 比价结果\\今天\\门店 里写主订单、复制报价和扣减文件、调货单、门店报告；用过的门店清单和扣减文件挪进 _已处理 / _已用；"
                   + ("演练：只在副本里。" if is_test(ctx) else "扫码枪清单的门店会在扫码枪上看到最后定了几箱。")}


def _do_confirm(ctx):
    import deter_flow as DF
    S = _S(ctx)
    rows, meta = _rows(ctx)
    if _live(ctx):
        _live(ctx).log("确认检查清单（在窗口里点「确认，开始比价」）")
        return _live(ctx).confirm()
    root, pd_, settings = _root(ctx), _price_dir(ctx), ctx["settings"]
    lists = list((meta.get("files") or {}).values())
    _mark(ctx, "比价分配")

    def work(log):
        res = DF.write_batch(settings, rows, meta, root, pd_, lists=lists, log=log)
        S["batch"] = res["batch"]
        return {"生成了主订单": [{"门店": _sname(sid), "文件夹": r, "商品": n, "没条码没写进去": k} for sid, r, n, k in res["made"]],
                "门店间调货": len(res["moves"]), "这一天的文件夹": res["day_dir"], "问题": res["problems"],
                "下一步": "deter_compare 比价分配（所有门店一家一家比）"}
    return start_job(ctx, "生成主订单", work)


def deter_confirm(ctx, args):
    import mcp_tools as MT
    if _S(ctx).get("batch") and not args.get("again"):
        raise RuntimeError("这次检查已经生成过主订单了；要重新生成先 deter_check 再来（或 again=true）")
    p = _confirm_preview(ctx)
    if is_test(ctx):
        return _do_confirm(ctx)
    return MT._ticket(ctx, "deter_confirm", {}, p)


# ============================================================================ ④ 比价
def _batch_roots(ctx, stores=None):
    import deter_flow as DF
    import workspace as W
    b = _S(ctx).get("batch")
    if b:
        roots = {int(k): v for k, v in b["stores"].items()}
    else:                                   # 没在这次连接里生成：用今天的文件夹
        import reorder_service as R
        day = R.batch_folder(_root(ctx))
        roots = {}
        for sid, n in W.STORES.items():
            p = os.path.join(day, n)
            if os.path.isdir(os.path.join(p, "ORDINE")):
                roots[sid] = p
    if stores:
        roots = {k: v for k, v in roots.items() if k in stores}
    if not roots:
        raise RuntimeError("没有能比价的门店文件夹（先 deter_confirm 生成主订单）")
    return roots


def _do_compare(ctx, stores=None):
    import deter_flow as DF
    roots = _batch_roots(ctx, stores)
    settings = ctx["settings"]
    if _live(ctx):
        _live(ctx).log("开始比价：" + "、".join(_sname(k) for k in sorted(roots)))
        return _live(ctx).compare([r for _k, r in sorted(roots.items())])
    _mark(ctx, "比价分配")

    def work(log):
        out = []
        for sid, r in sorted(roots.items()):
            log(f"===== {_sname(sid)} =====")
            try:
                sm = DF.compare(settings, r, log=log)
            except Exception as e:
                out.append({"门店": _sname(sid), "出错": f"{type(e).__name__}: {e}"})
                continue
            if not sm:
                out.append({"门店": _sname(sid), "出错": "取消了"})
            elif not sm.get("ok"):
                out.append({"门店": _sname(sid), "出错": sm.get("error")})
            else:
                res = DF.summarize(sm, r)
                out.append({k: res[k] for k in ("门店", "方案", "合计金额", "没达起订量的供应商（送不了货，不能发）", "各供应商", "起订量提醒", "金额异常的商品（发前一定核对）",
                                                 "缺失（几家都没报价）", "订单文件")})
        return {"各门店": out, "下一步": "deter_results 看详细，deter_send_list 看要发的订单邮件"}
    return start_job(ctx, "比价分配", work)


def deter_compare(ctx, args):
    import mcp_tools as MT
    stores = [_sid(s) for s in args.get("stores") or []] or None
    roots = _batch_roots(ctx, stores)
    if is_test(ctx):
        return _do_compare(ctx, stores)
    return MT._ticket(ctx, "deter_compare", {"stores": stores}, {
        "操作": "比价分配（最低价、凑起订量、方案对比按推荐）", "模式": mode_text(ctx),
        "门店": {_sname(k): v for k, v in roots.items()},
        "改完会": "每家店的 Ordini 里生成给各批发商的订单文件；采购订单跟踪里登记「待登记」（同事都看得到，以前没发的同店待登记会被取代）；"
               "门店扫码枪上看得到比价结果。不会发邮件。"})


# ============================================================================ 结果
def deter_results(ctx, args):
    import deter_flow as DF
    stores = [_sid(s) for s in args.get("stores") or []] or None
    out = []
    for sid, r in sorted(_batch_roots(ctx, stores).items()):
        out.append(DF.result_of(r) or {"门店": _sname(sid), "文件夹": r, "说明": "还没比价"})
    return {"模式": mode_text(ctx), "各门店": out}


def deter_result_lines(ctx, args):
    import deter_flow as DF
    sid = _sid(args.get("store"))
    if not sid:
        raise RuntimeError("要给 store")
    r = _batch_roots(ctx, [sid]).get(sid)
    rows = DF.result_lines(r, supplier=args.get("supplier"), limit=max(1, min(int(args.get("limit") or 150), 500)))
    return {"门店": _sname(sid), "行数": len(rows), "商品": rows}


def deter_history(ctx, args):
    import deter_flow as DF
    root = DF.real_root(_real_settings(ctx))
    return {"工作文件夹": root, "以前的比价": DF.history(root, days=int(args.get("days") or 45))}


# ============================================================================ ⑤ 发订单
def _send_drafts(ctx):
    import commands as C
    import deter_flow as DF
    st = C.tracking_store(ctx["settings"])
    roots = list(_batch_roots(ctx).values())
    return st, DF.batch_drafts(st, roots)


def deter_send_list(ctx, args):
    import commands as C
    import mail_send as MS
    st, ds = _send_drafts(ctx)
    seen, out = set(), []
    with_mail = args.get("mail", True)
    for oid, o in ds:
        if oid in seen:
            continue
        ids = MS.group_of(st, oid)
        seen.update(ids)
        item = {"单号": oid, "一起发的单": ids, "供应商": o.get("supplier"),
                "门店": [_sname(st.orders[k].get("store")) if str(st.orders[k].get("store")).isdigit() else st.orders[k].get("store")
                       for k in ids],
                "金额": round(sum(float(st.orders[k].get("amount") or 0) for k in ids), 2)}
        if with_mail:
            try:
                d = C.order_mail_draft(ctx["settings"], st, oid, fetch_body=False)
                ctx.setdefault("drafts", {})[oid] = d
                item.update({"发件": d.get("from"), "收件": d.get("to") or "（没有收件人 ⚠）", "抄送": d.get("cc"),
                             "主题": d.get("subject"), "附件": [f[1] for f in d.get("files") or []]})
                try:
                    C._check_attachments([(f[0], f[1]) for f in d.get("files") or [] if f[2]])
                    item["发前核对"] = "订单文件和程序的分配一致"
                except Exception as e:
                    item["发前核对"] = f"⚠ 不能发：{e}"
            except Exception as e:
                item["邮件"] = f"⚠ 准备不了：{e}"
        out.append(item)
    return {"模式": mode_text(ctx), "要发的订单邮件": out, "封数": len(out),
            "下单人（PIANO Ordine Da 的写法，发信时要给 buyer）": _buyers(st),
            "下一步": "演练：到这里为止，不会发。" if is_test(ctx) else "deter_send_prepare(order_ids=[…], buyer=…) 准备发送，用户同意后 apply_change"}


def _buyers(st):
    try:
        import order_tracking as OT
        return OT.buyers(st)[:8]
    except Exception:
        return []


def deter_send_prepare(ctx, args):
    import commands as C
    import mcp_tools as MT
    import mail_send as MS
    ids = [str(i) for i in (args.get("order_ids") or ([args["order_id"]] if args.get("order_id") else []))]
    if not ids:
        raise RuntimeError("要给 order_ids（deter_send_list 返回的单号）")
    buyer = str(args.get("buyer") or "").strip()
    st = C.tracking_store(ctx["settings"])
    mails = []
    for oid in ids:
        try:
            d = C.order_mail_draft(ctx["settings"], st, oid, fetch_body=True)
        except Exception as e:                       # 一封准备不了不影响别的（例如这台电脑没设邮箱）
            mails.append({"ids": [oid], "supplier": (st.orders.get(oid) or {}).get("supplier"), "from": None, "to": [],
                          "cc": [], "subject": "", "body": "", "files": [], "problem": f"邮件准备不了：{e}",
                          "stores": None, "amount": (st.orders.get(oid) or {}).get("amount"), "sent_before": None})
            continue
        to = args.get("to") or d.get("to") or []
        cc = args.get("cc") if args.get("cc") is not None else (d.get("cc") or [])
        to = [to] if isinstance(to, str) else list(to)
        cc = [cc] if isinstance(cc, str) else list(cc)
        files = [(f[0], f[1]) for f in d.get("files") or []]
        problem = None
        if not to:
            problem = "没有收件人"
        elif not all(f[2] for f in d.get("files") or []):
            problem = "附件不在这台电脑上"
        else:
            try:
                C._check_attachments(files)
            except Exception as e:
                problem = str(e)
        mails.append({"ids": d["ids"], "supplier": d["supplier"], "from": d["from"], "to": to, "cc": cc,
                      "subject": args.get("subject") or d["subject"], "body": args.get("body") or d["body"],
                      "files": files, "problem": problem, "stores": d.get("stores"), "amount": d.get("amount"),
                      "sent_before": d.get("sent_before")})
    view = [{"供应商": m["supplier"], "门店": m["stores"], "金额": round(float(m["amount"] or 0), 2), "发件": m["from"],
             "收件": m["to"], "抄送": m["cc"], "主题": m["subject"], "附件": [n for _p, n in m["files"]],
             "正文": m["body"][:1200], "不能发": m["problem"], "已经发过": m["sent_before"] or None} for m in mails]
    if is_test(ctx):
        return {"模式": mode_text(ctx), "演练：不会发": "下面是正式时会发的内容（发前核对也做了）", "邮件": view}
    ok = [m for m in mails if not m["problem"] and not m["sent_before"]]
    if not ok:
        return {"能发的": 0, "邮件": view}
    if not buyer:
        raise RuntimeError(f"要给 buyer（下单人，写进 PIANO 的 Ordine Da）：例如 {', '.join(_buyers(st)) or 'Lucas'}")
    return MT._ticket(ctx, "deter_send", {"mails": ok, "buyer": buyer}, {
        "操作": f"发 {len(ok)} 封订单邮件给供应商（发出去撤不回）", "下单人": buyer, "邮件": [v for v, m in zip(view, mails) if m in ok],
        "先不发": [v for v, m in zip(view, mails) if m not in ok] or None,
        "改完会": "供应商收到邮件；这些单变「已下单」（下单日期 = 今天），程序下次同步写进 PIANO（下单人如上），同事都看得到。"})


# ============================================================================ apply_change 执行（mcp_tools.apply_change 调用）
def apply(ctx, kind, args):
    if kind == "deter_confirm":
        if is_test(ctx):
            raise RuntimeError("现在是演练模式，这个确认号是正式模式的：重新准备")
        return _do_confirm(ctx)
    if kind == "deter_compare":
        if is_test(ctx):
            raise RuntimeError("现在是演练模式，这个确认号是正式模式的：重新准备")
        return _do_compare(ctx, args.get("stores"))
    if kind == "deter_send":
        if is_test(ctx):
            raise RuntimeError("演练模式不发信")
        import commands as C
        st = C.tracking_store(ctx["settings"])
        done, bad = [], []
        for m in args["mails"]:
            try:
                r = C.send_order(ctx["settings"], st, m["ids"], m["from"], m["to"], m["cc"], m["subject"], m["body"],
                                 [tuple(f) for f in m["files"]], via="mcp", buyer=args.get("buyer"))
                done.append({"供应商": m["supplier"], "门店": m["stores"], "已下单": r.get("n"), "存进已发送": r.get("saved")})
            except Exception as e:
                bad.append({"供应商": m["supplier"], "没发出去": str(e)})
        if _live(ctx):
            for d in done:
                _live(ctx).log(f"发了订单：{d['供应商']}（{d['门店']}）")
            _live(ctx).after_send()
        return {"发了": done, "没发": bad or None, "说明": "已发的单变「已下单」；PIANO 程序下次同步时写进去"}
    if kind == "deter_rule_add":
        import deter_rules as DR
        r = DR.add(_rules_root(ctx), args["rule"], by=(ctx["settings"].get("user_name") or "") + " · Claude")
        return {"记下了": DR.describe(r), "说明": "下次 deter_review 自动照这条做"}
    if kind == "deter_replace":
        if is_test(ctx):
            raise RuntimeError("演练模式不能登记替代商品")
        return _do_replace(ctx, args)
    if kind == "deter_rule_remove":
        import deter_rules as DR
        r = DR.remove(_rules_root(ctx), args["id"])
        return {"删了": DR.describe(r)}
    raise KeyError(kind)


KINDS = ("deter_confirm", "deter_compare", "deter_send", "deter_rule_add", "deter_rule_remove", "deter_replace")


# ============================================================================ 工具清单
def tools():
    from mcp_tools import Tool, _obj
    stores = {"type": "array", "items": {"type": "string"}, "description": "门店：FOIANO / MARLIA / S.FILIPPO / S.MARCO / S.CONCORDIO（或 1–5）；不填 = 全部"}
    store = {"type": "string", "description": "门店：FOIANO / MARLIA / S.FILIPPO / S.MARCO / S.CONCORDIO（或 1–5）"}
    real = "正式模式下只准备、返回确认号（用户同意后 apply_change）；演练模式直接在副本上做。"
    return [
        Tool("deter_status", "DETERSIVO 采购：现在的模式（演练 / 正式）、工作文件夹里的门店清单 / 供应商报价 / 扣减文件、谁在做、"
             "最近的比价结果、这次检查 / 这一批的进度，以及全流程该调哪些工具。", _obj(), deter_status),
        Tool("deter_test_start", "开始 DETERSIVO 演练：把门店清单（默认真工作文件夹「1 门店清单」里现在的；lists_from = 从别的文件夹拿，"
             "例如 1 门店清单\\_已处理\\日期）、扣减文件、订单跟踪复制一份到程序文件夹 mcp_sandbox，之后整个流程都在副本上跑："
             "不写共享文件、不登记真的订单跟踪、不写扫码枪平台、绝不发信。报价 / Griglia / 数据库读真的（只读）。",
             _obj({"stores": stores, "lists_from": {"type": "string"}}), deter_test_start),
        Tool("deter_test_ui", "在程序界面上看演练：另开一个采购程序窗口（标题有【演练窗口】），DETERSIVO 工作文件夹、订单跟踪、比价结果都是演练副本；"
             "邮箱和预约平台密码不给，发不了信、写不了扫码枪平台。用户要在界面上审核每一步时用。", _obj(), deter_test_ui),
        Tool("deter_test_stop", "结束演练，换回正式（演练的文件留在 mcp_sandbox）。", _obj(), deter_test_stop),
        Tool("deter_check", "② 检查门店清单（和程序里「开始」一样：查数据库销量 / 库存 / 在途、读报价、Griglia、按审核规则算建议箱数和确定箱数）。"
             "要一两分钟：没做完返回任务号，用 deter_job 看。只读，不写文件。assign = {清单文件名: 门店} 给认不出门店的清单。",
             _obj({"stores": stores, "assign": {"type": "object"}}), deter_check),
        Tool("deter_check_lines", "看检查结果的明细（金额大的在前）：show = review（要审核的：不是照清单订、没报价、门店报库存不对、保护、上次没到）/ "
             "order（要订的）/ noquote（要订但几家都没报价）/ big（金额异常）/ edited（人改过的）/ all；search = 品名 / 编号 / 条码。",
             _obj({"store": store, "show": {"type": "string", "enum": ["review", "order", "noquote", "big", "edited", "all"]},
                   "search": {"type": "string"}, "limit": {"type": "integer"}}), deter_check_lines),
        Tool("deter_set_boxes", "改确定箱数（只改这次检查的结果，deter_confirm 时写进主订单）。一行：store + code（商品编号或条码）+ boxes；"
             "几行：changes = [{store, code, boxes}]。", _obj({"store": store, "code": {"type": "string"}, "boxes": {"type": "integer"},
                                                         "changes": {"type": "array", "items": {"type": "object"}}}), deter_set_boxes),
        Tool("deter_review", "AI 一起审核（检查完、确认前用）：只挑要人看的行（单行 ≥ €1,000 / 订完够卖一年以上 / 用户规则管到的），"
             "每行给建议箱数 + 一句理由（先按用户教过的规则，再按程序判断），还列出在用的规则。把结果整理成短表给用户，用户只说哪几行不对。",
             _obj({"store": store}), deter_review),
        Tool("deter_review_apply", "照 deter_review 的建议改箱数：accept = \"all\" 或序号列表；overrides = [{index, boxes}] 用户改的；"
             "changes = [{store, code, boxes}] 别的行。只改这次检查的结果（内存里）。",
             _obj({"accept": {}, "overrides": {"type": "array", "items": {"type": "object"}},
                   "changes": {"type": "array", "items": {"type": "object"}}}), deter_review_apply),
        Tool("window_show", "把程序窗口切给用户看（连着窗口时）：step = 第几步（1 收集文件 / 2 审核清单 / 3 比价分配 / 4 比价结果 / 5 下单发送），"
             "store = 门店，code = 商品编号或条码（第 2 步里选中这一行、右边显示详情）。讨论某个商品时先切过去，用户就在窗口里看到。",
             _obj({"step": {}, "store": store, "code": {"type": "string"}}), window_show),
        Tool("deter_rules", "看用户教过的 DETERSIVO 采购规则（促销、库存不对、某类商品怎么订…）和程序本来的规矩（起订量按每家店每个供应商算）。"
             "每次采购开始先看一遍。", _obj(), deter_rules),
        Tool("deter_rule_add", "记下一条用户教的采购规则（存在同步文件夹，以后每次审核都用）：text = 用户的原话；管哪些商品：store / code / ean / "
             "name_has（品名包含的字）；action = keep_list（照清单订：促销 / 铺货 / 库存不对）/ cap_days（砍到够卖 days 天）/ boxes（固定几箱）/ "
             "zero（不订）/ note（只是提醒）；until = 到哪天（促销结束）。返回确认号，用户说出这条规律就算同意，apply_change。",
             _obj({"text": {"type": "string"}, "store": store, "code": {"type": "string"}, "ean": {"type": "string"},
                   "name_has": {"type": "array", "items": {"type": "string"}},
                   "action": {"type": "string", "enum": ["keep_list", "cap_days", "boxes", "zero", "note"]},
                   "boxes": {"type": "integer"}, "days": {"type": "number"}, "until": {"type": "string"}}, ["text", "action"]), deter_rule_add),
        Tool("deter_rule_remove", "删掉一条采购规则（id 看 deter_rules）。返回确认号。", _obj({"id": {"type": "integer"}}, ["id"]), deter_rule_remove),
        Tool("deter_replacements", "缺货找替代（检查完、确认前用）：要订、几家批发商都没报价的商品，在这周报价里找最相似的（和 Griglia「找替代商品」"
             "同一套打分）。每个给结论（可以换 = 相似度 ≥ 80% / 要人看 / 找不到）和前 3 个候选；连着窗口时结果也显示在「缺货找替代」页。"
             "show = ok / look / none / all。只读。", _obj({"show": {"type": "string", "enum": ["ok", "look", "none", "all"]},
                                                        "limit": {"type": "integer"}}), deter_replacements),
        Tool("deter_replace_prepare", "登记替代商品：picks = [{index（deter_replacements 的序号）, ean（替代商品条码，不填 = 第一个候选）}]。"
             "原商品在 Griglia 里的替换进 Griglia（备份、逐格核对），不在的只记替代记录；以后检查清单自动换。返回确认号，用户同意后 apply_change，"
             "然后重新 deter_check。演练模式不能登记。", _obj({"picks": {"type": "array", "items": {"type": "object"}}}, ["picks"]),
             deter_replace_prepare),
        Tool("deter_confirm", "③ 确认检查清单：各门店生成采购主订单（4 比价结果\\今天\\门店）、复制报价和扣减文件、门店间调货、门店报告。"
             "先把「金额异常的商品」给用户看。" + real, _obj({"again": {"type": "boolean"}}), deter_confirm),
        Tool("deter_compare", "④ 比价分配：各门店一家一家比价（最低价、凑起订量、方案对比按推荐），生成给批发商的订单文件、订单跟踪待登记。"
             "要几分钟：没做完返回任务号，用 deter_job 看。" + real, _obj({"stores": stores}), deter_compare),
        Tool("deter_job", "看后台任务（检查清单 / 生成主订单 / 比价）的进度和结果。job 不填 = 最近一个；wait = 最多等几秒。",
             _obj({"job": {"type": "string"}, "wait": {"type": "integer"}, "lines": {"type": "integer"}}), deter_job),
        Tool("deter_results", "比价结果：每家门店的方案、合计金额、各供应商金额、起订量达标情况、金额异常的商品、缺失商品、订单文件。",
             _obj({"stores": stores}), deter_results),
        Tool("deter_result_lines", "一家门店比价后每个商品分给哪家批发商、几箱、件价、金额（supplier = 只看这家）。",
             _obj({"store": store, "supplier": {"type": "string"}, "limit": {"type": "integer"}}, ["store"]), deter_result_lines),
        Tool("deter_send_list", "⑤ 这一批要发的订单邮件（同一家批发商五家店一封）：发件、收件、抄送、主题、附件，以及发前核对"
             "（订单文件和程序的分配逐行对）；还有 PIANO 下单人的写法。只看不发。", _obj({"mail": {"type": "boolean"}}), deter_send_list),
        Tool("deter_send_prepare", "准备发 DETERSIVO 订单邮件：order_ids = deter_send_list 的单号（每封一个）；buyer = 下单人（PIANO Ordine Da）；"
             "to / cc / subject / body 不填用准备好的。演练模式只显示会发什么，绝不发；正式模式返回确认号，用户同意后 apply_change 才发。",
             _obj({"order_ids": {"type": "array", "items": {"type": "string"}}, "buyer": {"type": "string"},
                   "to": {"type": "array", "items": {"type": "string"}}, "cc": {"type": "array", "items": {"type": "string"}},
                   "subject": {"type": "string"}, "body": {"type": "string"}}, ["order_ids"]), deter_send_prepare),
        Tool("deter_history", "以前的 DETERSIVO 比价：每一天、每家门店的合计金额、各供应商金额、订单文件数（days = 看最近几天，默认 45）。",
             _obj({"days": {"type": "integer"}}), deter_history),
    ]
