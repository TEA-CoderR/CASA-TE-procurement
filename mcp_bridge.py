# -*- coding: utf-8 -*-
"""
程序窗口和 MCP 连在一起（2026-12-06 用户：「我们不能一起调用同一个程序窗口？」）。

以前：Claude 用的 MCP 服务是另一个进程，自己读文件、自己算，用户开着的程序窗口看不到 AI 做了什么。
现在：程序开着时，窗口里起一个只在本机的小服务（127.0.0.1，随机端口 + 口令，登记在 %LOCALAPPDATA%\\CASATE_mcp\\<进程号>.json；
不管程序是源码跑的还是打包的 exe、装在哪个文件夹，MCP 服务都找得到），
MCP 服务（mcp_server.py）看到它活着，就把工具调用全部转给这个窗口执行 ——
  · AI 看的是窗口里的数据（检查结果 = 窗口第 ② 步那张表；用户在窗口里改的箱数 AI 马上读得到）；
  · AI 改箱数 → 窗口表格马上跟着变、存审核记录；AI 开始检查 / 确认 / 比价 = 窗口里点那个按钮（进度、确认弹窗都在窗口里，用户看得到、要用户点）；
  · window_show：AI 把窗口切到第几步、哪家店、哪个商品给用户看；
  · AI 做的每一步在窗口日志里写一行「[AI] …」。
演练窗口（deter_test_ui 开的，_dry_run）也一样登记（标着「演练」）。

本模块：窗口这边 Bridge（服务 + 在界面线程里做事），MCP 服务那边 find / call（找到活着的窗口、转发调用）。
"""
import json
import os
import secrets
import socket
import socketserver
import threading
import time

DIR_NAME = "CASATE_mcp"
CALL_TIMEOUT = 150          # 一次工具调用最多等几秒（工具自己最多等 45 秒后台任务）
UI_TIMEOUT = 20


def reg_dir():
    d = os.environ.get("CASATE_BRIDGE_DIR")
    if not d:
        import tempfile
        d = os.path.join(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), DIR_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def bridge_path(pid=None):
    return os.path.join(reg_dir(), f"{pid or os.getpid()}.json")


def _pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)      # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259                                          # STILL_ACTIVE
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# ============================================================================ MCP 服务这边
def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _rpc(info, msg, timeout=CALL_TIMEOUT):
    msg = dict(msg, token=info["token"])
    with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=timeout) as s:
        s.sendall((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    if not buf:
        raise ConnectionError("程序窗口没有回答")
    return json.loads(buf.decode("utf-8"))


def candidates(_app_dir=None):
    """本机登记过的窗口 → [(种类 正式 / 演练, 路径)]，新开的在前；进程已经没了的登记顺手删掉"""
    import glob
    out = []
    for p in glob.glob(os.path.join(reg_dir(), "*.json.tmp")):         # 以前版本留下的
        try:
            os.remove(p)
        except OSError:
            pass
    for p in sorted(glob.glob(os.path.join(reg_dir(), "*.json")), key=os.path.getmtime, reverse=True):
        info = _read(p)
        if not info or not _pid_alive(info.get("pid")):
            try:
                os.remove(p)
            except OSError:
                pass
            continue
        out.append(("演练" if info.get("dry") else "正式", p))
    return out


def alive(path):
    info = _read(path)
    if not info or not _pid_alive(info.get("pid")):
        return None
    try:
        r = _rpc(info, {"op": "ping"}, timeout=3)
    except (OSError, ValueError):
        return None
    if not r.get("ok"):
        return None
    info.update(r.get("info") or {})
    info["path"] = path
    return info


def find(app_dir, want="auto"):
    """want：auto（正式窗口优先，没有就最新的演练窗口）/ real / test / none → 活着的窗口信息 或 None"""
    if want == "none":
        return None
    cs = candidates(app_dir)
    if want == "auto":
        cs = [c for c in cs if c[0] == "正式"] + [c for c in cs if c[0] == "演练"]
    for kind, p in cs:
        if want == "real" and kind != "正式":
            continue
        if want == "test" and kind != "演练":
            continue
        info = alive(p)
        if info:
            info["kind"] = kind
            return info
    return None


def call(info, name, args):
    """转给窗口执行 → (文字, 是不是出错)"""
    r = _rpc(info, {"op": "call", "name": name, "args": args or {}})
    if r.get("ok"):
        return r.get("text") or "", False
    return r.get("error") or "程序窗口出错", True


# ============================================================================ 窗口这边
class _Worker:
    """一条一直活着的线程（工具里可能用 Excel：用过 COM 的线程不能退出）"""

    def __init__(self):
        import queue
        self.q = queue.Queue()
        self.t = threading.Thread(target=self._loop, name="mcp-bridge", daemon=True)
        self.t.start()

    def _loop(self):
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception:
            pass
        while True:
            fn, box, ev = self.q.get()
            try:
                box["r"] = fn()
            except BaseException as e:            # noqa: BLE001  工具的错原样回给 MCP
                box["e"] = e
            ev.set()

    def run(self, fn, timeout=CALL_TIMEOUT):
        box, ev = {}, threading.Event()
        self.q.put((fn, box, ev))
        if not ev.wait(timeout):
            raise TimeoutError("程序窗口做这件事超过时间了（还在做，过一会儿再看）")
        if "e" in box:
            raise box["e"]
        return box.get("r")


class Live:
    """MCP 工具要动窗口时调的几件事（mcp_deter 用 ctx["live"]）：都在界面线程里做"""

    def __init__(self, win, ui_call):
        self.win = win
        self.ui = ui_call            # ui(fn, wait=True) → 在界面线程里做 fn

    @property
    def oc(self):
        return self.win.order_check

    def kind(self):
        return "演练窗口" if (self.win_settings().get("_dry_run")) else "正式窗口"

    def win_settings(self):
        return getattr(self.oc, "settings", None) or {}

    def rows(self):
        oc = self.oc
        return oc.rows, oc.meta

    def running(self):
        return bool(getattr(self.win, "running", False) or self.oc.running or getattr(self.win, "_in_batch", False))

    def log(self, text):
        self.ui(lambda: self.win.log("[AI] " + text), wait=False)

    def check(self):
        def go():
            self.win.go_page("order")
            self.win._cmp_show(0)
            self.win.start_check()
        self.ui(go, wait=False)

    def refresh(self, toast=None, focus=None):
        """AI 改了箱数 → 表格重画；focus = (门店, 编号)：改完的那一行选中、滚到中间（按判断排序时它会换位置）"""
        def go():
            oc = self.oc
            if not oc.rows:
                return
            oc.freeze_transfers()
            oc._fill()
            oc._summary()
            oc._refresh_side()
            try:
                oc._plan_timer.start()
            except Exception:
                pass
            if focus:
                self._focus_row(focus[0], focus[1])
            if toast:
                self.win.show_toast(toast)
        self.ui(go)

    # ---- 总仓采购 / 门店采购（2026-12-10 用户：AI 改的箱数窗口里看不到 → 门店采购的工具直接用窗口里的计算、改窗口里的表）
    def store_page(self, kind):
        return getattr(self.win, "store_pdv" if kind == "pdv" else "store_orders", None)

    def store_calc(self, kind):
        """窗口里这一页现在的计算（就是用户看到的那一份）：箱数是复制出来的（只读用），没算过 None"""
        def go():
            p = self.store_page(kind)
            if p is None or not getattr(p, "calc", None):
                return None
            c = dict(p.calc)
            c["_ui"] = {"colli": {path: {sid: dict(lines) for sid, lines in st.items()} for path, st in (p.colli or {}).items()}}
            c["_edited"] = set(getattr(p, "edited", None) or ())
            c["_kind"] = kind
            c["_live"] = True
            return c
        return self.ui(go)

    def store_set_boxes(self, kind, changes):
        """
        （界面线程）改窗口里的订货箱数，和人手在订货明细里改一样：标成改过、起订量检查跟着变、订货明细窗口刷新、可以撤销。
        changes = [(供应商路径, 门店号, 行号, 箱数)] → [(供应商路径, 供应商名, 门店号, 行号, 原来, 现在)]
        """
        def go():
            p = self.store_page(kind)
            if p is None or not getattr(p, "calc", None):
                raise RuntimeError("窗口里这一页还没算过建议箱数")
            by_path = {sc["path"]: sc for sc in p.calc["schede"]}
            done, paths = [], set()
            for path, sid, row, n in changes:
                sc = by_path.get(path)
                if sc is None:
                    raise RuntimeError(f"窗口里的计算没有这家供应商（{path}），先在窗口里重新算一次")
                old = p.colli.get(path, {}).get(sid, {}).get(row, 0)
                if old == n:
                    continue
                p.set_qty(sc, sid, row, n, refresh=False)
                paths.add(path)
                done.append((path, sc["name"], sid, row, old, n))
            for path in paths:
                p.lines_changed(path)
            dw = getattr(p, "detail_win", None)
            if dw is not None and done:
                try:
                    olds = []
                    for path, _name, sid, row, old, _n in done:
                        i = dw._index_of(path, sid, row)
                        if i is not None:
                            olds.append((i, old))
                    if olds:
                        dw._push_undo(olds)
                    dw.refresh_rows()
                    dw._update_status()
                    dw.flash(f"Claude 改了 {len(done)} 行的订货箱数（可以撤销）")
                except RuntimeError:            # 窗口已经关了
                    pass
            if done:
                self.win.log(f"[AI] 改了 {len(done)} 行的订货箱数（{p.TITLE}）")
                try:
                    self.win.show_toast(f"Claude 改了 {len(done)} 行的订货箱数")
                except Exception:
                    pass
            return done
        return self.ui(go)

    def store_marks(self, kind, entries):
        """（界面线程）标颜色 / 清除：entries = [(行键, 颜色或 None, 备注)]；订货明细窗口跟着重画"""
        def go():
            import line_marks as LM
            from settings import save_settings
            p = self.store_page(kind)
            if p is None:
                raise RuntimeError("窗口里没有这一页")
            for k, color, note in entries:
                if color:
                    LM.put(p.cfg, k, color, None, note, "Claude")
                else:
                    LM.clear(p.cfg, k)
            save_settings(p.settings)
            dw = getattr(p, "detail_win", None)
            if dw is not None:
                try:
                    dw.refresh_marks()
                    dw.flash(f"Claude 标了 {len(entries)} 行的颜色")
                except RuntimeError:
                    pass
            self.win.log(f"[AI] 订货明细标颜色 {len(entries)} 行（{p.TITLE}）")
            return len(entries)
        return self.ui(go)

    def _store_result_folder(self, store):
        """这一批里这家店的比价文件夹（设置里这一批的 → 今天的文件夹）；没有 None"""
        import reorder_service as R
        import workspace as W
        st = self.win_settings() or {}
        f = ((st.get("wholesale_batch") or {}).get("stores") or {}).get(str(store))
        if f and os.path.isdir(f):
            return f
        try:
            f = os.path.join(R.batch_folder(self.win.ws_root()), W.STORES.get(int(store), str(store)))
        except Exception:
            return None
        return f if os.path.isdir(os.path.join(f, "ORDINE")) else None

    def _focus_row(self, store, code):
        """（界面线程）第 ② 步表格里选中这一行、滚到中间、右边详情跟着换；被筛掉了就改看全部 → 错误文字或 None"""
        oc = self.oc
        hit = [i for i, x in enumerate(oc.rows) if (store is None or x.get("store") == store)
               and str(code) in (str(x.get("code") or ""), str(x.get("ean") or ""))]
        if not hit:
            return "这家店的清单里没有这个商品"
        i = hit[0]
        if store is not None and oc._store_sel() not in (None, store):
            oc._pick_store(store)
        if oc.ctl.pos.get(i) is None and hasattr(oc, "view"):          # 被筛掉了：看全部
            oc.view.setCurrentIndex(max(0, oc.view.findData("all")))
        k = oc.ctl.pos.get(i)
        if k is None:
            return "表格里找不到这一行（可能被列筛选筛掉了）"
        from PySide6.QtWidgets import QAbstractItemView
        oc.ctl.ensure(k)
        oc.table.setCurrentCell(k, 0)
        oc.table.scrollTo(oc.table.model().index(k, 0), QAbstractItemView.PositionAtCenter)
        oc._cur_i = i
        oc._show_drawer(i)
        return None

    def confirm(self):
        def go():
            self.win.go_page("order")
            self.win._cmp_show(1)
            self.oc.confirm()
        self.ui(go, wait=False)
        return {"在窗口里": "已经在程序窗口里点了「确认，开始比价」：金额异常的商品会在窗口里弹出来要用户确认，"
                         "确认后窗口自己生成主订单并一家一家比价（进度在窗口里）。用 deter_status / deter_results 看做完没有。"}

    def compare(self, roots):
        self.ui(lambda: (self.win.go_page("order"), self.win.run_batch(list(roots), "", False)), wait=False)
        return {"在窗口里": f"已经在程序窗口里开始比价（{len(roots)} 家门店，进度在窗口里）。用 deter_results 看结果。"}

    def show_replacements(self, res, root):
        """MCP 查完缺货找替代：窗口的「缺货找替代」页也显示同一份结果"""
        def go():
            import deter_replace_page as P
            w = self.win
            w._ensure_all()
            w._repl_res = dict(res, root=root, settings=self.win_settings())
            P.show(w)
            w.go_page("search")
        self.ui(go, wait=False)

    def after_send(self):
        def go():
            try:
                __import__("deter_steps").refresh_send(self.win)
            except Exception:
                pass
        self.ui(go, wait=False)

    def goto(self, step=None, store=None, code=None):
        def go():
            w, oc = self.win, self.oc
            w.go_page("order")
            if step is not None:
                w._cmp_show(int(step))
            if step == 3 and store is not None:              # 第 ④ 步：换成这家店的比价结果（和点顶上门店一样）
                f = self._store_result_folder(store)
                if not f:
                    return "这家店今天还没有比价结果"
                w._show_store_result(f)
                w._cmp_show(3)
            elif store is not None and oc.rows:
                if oc._store_sel() != store:
                    oc._pick_store(store)
            if code and oc.rows:
                err = self._focus_row(store, code)
                if err:
                    return err
            w.showNormal() if w.isMinimized() else None
            w.raise_()
            w.activateWindow()
            return None
        return self.ui(go)


class Bridge:
    def __init__(self, win, settings):
        from PySide6.QtCore import QObject, Signal, Qt

        class _Inv(QObject):
            sig = Signal(object)

        self.win, self.settings = win, settings
        self._inv = _Inv()
        self._inv.sig.connect(self._run_ui, Qt.QueuedConnection)
        self.token = secrets.token_hex(16)
        self.path = bridge_path()
        self.server = None
        self.worker = None
        self.live = Live(win, self.ui)
        self.ctx = None
        self.tools = None
        self.calls = 0

    # ---------- 界面线程
    def _run_ui(self, job):
        fn, box, ev = job
        try:
            box["r"] = fn()
        except BaseException as e:                # noqa: BLE001
            box["e"] = e
        if ev is not None:
            ev.set()

    def ui(self, fn, wait=True, timeout=UI_TIMEOUT):
        if threading.current_thread() is threading.main_thread():
            return fn()
        box, ev = {}, (threading.Event() if wait else None)
        self._inv.sig.emit((fn, box, ev))
        if not wait:
            return None
        if not ev.wait(timeout):
            raise TimeoutError("程序窗口忙（可能有弹窗在等用户点），过一会儿再试")
        if "e" in box:
            raise box["e"]
        return box.get("r")

    # ---------- 工具
    def _make_ctx(self):
        import copy
        from datetime import datetime
        ctx = {"settings": self.settings, "calc": {}, "mail": None, "actor": "Claude",
               "started": datetime.now().isoformat(timespec="seconds"), "log": lambda m: None, "live": self.live}
        if self.settings.get("_dry_run"):                       # 演练窗口：工具也当演练（只改副本、不发信）
            sb = self.settings.get("_sandbox_root") or self.settings.get("wholesale_root")
            real = copy.deepcopy(self.settings)
            if self.settings.get("_real_wholesale_root"):
                real["wholesale_root"] = self.settings["_real_wholesale_root"]
            ctx["real_settings"] = real
            ctx["deter"] = {"sandbox": {"root": sb, "tracking": (self.settings.get("tracking") or {}).get("folder")}}
        return ctx

    def do_call(self, name, args):
        import mcp_tools
        if self.tools is None:
            self.tools = mcp_tools.build_tools()
            self.ctx = self._make_ctx()
        self.calls += 1
        if self.calls == 1:
            self.ui(lambda: self.win.show_toast("Claude 已经连上这个窗口：它做的每一步在日志里写「[AI] …」"), wait=False)
        return self.worker.run(lambda: mcp_tools.call(self.tools, self.ctx, name, args or {}))

    def info(self):
        try:
            title = self.ui(lambda: self.win.windowTitle(), timeout=3)
        except Exception:
            title = ""
        return {"title": title, "pid": os.getpid(), "dry": bool(self.settings.get("_dry_run")),
                "user": self.settings.get("user_name") or ""}

    # ---------- 服务
    def start(self):
        bridge = self

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    line = self.rfile.readline(4 * 1024 * 1024)
                    msg = json.loads(line.decode("utf-8"))
                    if not secrets.compare_digest(str(msg.get("token") or ""), bridge.token):
                        out = {"ok": False, "error": "口令不对"}
                    elif msg.get("op") == "ping":
                        out = {"ok": True, "info": bridge.info()}
                    elif msg.get("op") == "call":
                        try:
                            out = {"ok": True, "text": bridge.do_call(msg.get("name"), msg.get("args"))}
                        except Exception as e:      # noqa: BLE001
                            out = {"ok": False, "error": f"出错：{type(e).__name__}: {e}"}
                    else:
                        out = {"ok": False, "error": "不认识的请求"}
                except Exception as e:              # noqa: BLE001
                    out = {"ok": False, "error": f"请求读不懂：{e}"}
                self.wfile.write((json.dumps(out, ensure_ascii=False, default=str) + "\n").encode("utf-8"))

        class S(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = False

        self.server = S(("127.0.0.1", 0), H)
        self.worker = _Worker()
        threading.Thread(target=self.server.serve_forever, name="mcp-bridge-server", daemon=True).start()
        port = self.server.server_address[1]
        # 直接写（2026-12-06 用户电脑上 %LOCALAPPDATA% 的文件带加密属性，临时文件改名会报 WinError 17）；
        # 读的那边读到写了一半的文件只会当成没开（下次再找）
        with open(self.path, "w", encoding="utf-8", newline="") as f:
            json.dump({"port": port, "token": self.token, "pid": os.getpid(),
                       "started": time.strftime("%Y-%m-%d %H:%M:%S"), "dry": bool(self.settings.get("_dry_run"))}, f)
        return self

    def stop(self):
        try:
            info = _read(self.path)
            if info and info.get("token") == self.token:
                os.remove(self.path)
        except OSError:
            pass
        if self.server is not None:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:
                pass


# ============================================================================ MCP 服务那边的两个工具（不转给窗口）
LOCAL = ("window_status", "window_use", "deter_test_start", "deter_test_stop", "deter_test_ui")
WANT_ZH = {"auto": "自动（正式窗口优先，没开就用演练窗口）", "real": "只连正式窗口", "test": "只连演练窗口", "none": "不连窗口（MCP 自己做）"}


def _app_dir(ctx):
    if ctx.get("app_dir"):
        return ctx["app_dir"]
    from settings import app_dir
    return app_dir()


def window_status(ctx, args):
    want = ctx.get("window") or "auto"
    found = []
    for kind, p in candidates():
        info = alive(p)
        if info:
            found.append({"窗口": kind, "标题": info.get("title"), "谁": info.get("user"), "开着的程序": info.get("pid")})
    cur = find(_app_dir(ctx), want)
    return {"现在": (f"连着{cur['kind']}窗口：工具都在那个窗口里做，用户看得到每一步" if cur else "没连窗口：工具在 MCP 服务里做（用户在窗口里看不到）"),
            "设定": WANT_ZH.get(want, want), "本机开着的采购程序": found or "没有（用户打开采购程序后自动连上）"}


def window_use(ctx, args):
    want = str(args.get("which") or "auto").strip().lower()
    if want not in WANT_ZH:
        raise ValueError("which 只能是 auto / real / test / none")
    ctx["window"] = want
    return window_status(ctx, {})


def tools():
    from mcp_tools import Tool, _obj
    return [
        Tool("window_status", "看 MCP 现在连着哪个采购程序窗口（连着时所有工具都在那个窗口里执行：用户看得到 AI 的每一步，窗口里改的 AI 也读得到）。",
             _obj(), window_status),
        Tool("window_use", "选连哪个窗口：auto（默认：正式窗口优先，没开就用最新的演练窗口）/ real / test / none（不连窗口，MCP 自己在后台做）。",
             _obj({"which": {"type": "string", "enum": list(WANT_ZH)}}, ["which"]), window_use),
    ]
