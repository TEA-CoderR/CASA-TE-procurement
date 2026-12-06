# -*- coding: utf-8 -*-
"""
采购系统的 MCP 服务（2026-11-26）：Claude 桌面版按 claude_desktop_config.json 启动它（stdio），Claude 就能直接查程序里的数据。
协议：JSON-RPC 2.0，一行一条（MCP stdio 传输）；只实现 initialize / tools/list / tools/call / ping。不用第三方库。
工具在 mcp_tools.py（第 1 期全部只读）。安装：双击「MCP_install.bat」（= python mcp_server.py --install）。

stdout 只能写协议的消息：业务代码里的 print 一律改到 stderr（Claude 桌面版会把 stderr 记进它的 MCP 日志）。
"""
import json
import os
import sys
import traceback
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER_NAME = "casate-procurement"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")


def _out_stream():
    out = sys.stdout
    sys.stdout = sys.stderr                     # 别的代码 print 的东西不能混进协议
    return out


class Server:
    def __init__(self, out, settings=None):
        self.out = out
        self.ctx = {"settings": settings, "calc": {}, "mail": None, "actor": "Claude",
                    "started": datetime.now().isoformat(timespec="seconds"),
                    "log": lambda m: print(m, file=sys.stderr)}
        self.tools = None

    def _settings(self):
        if self.ctx["settings"] is None:
            from settings import load_settings
            self.ctx["settings"] = load_settings()
        return self.ctx["settings"]

    def _tools(self):
        if self.tools is None:
            import mcp_tools
            self.tools = mcp_tools.build_tools()
        return self.tools

    def call_tool(self, name, args):
        """
        采购程序窗口开着（mcp_bridge）→ 转给窗口做（用户看得到每一步）；没开 / 断了 → 在这里做。
        window_* 和演练开关（deter_test_*）一律在这里做；开了演练窗口以后自动改连演练窗口。→ (文字, 是不是出错)
        """
        import mcp_bridge as MB
        import mcp_tools
        if name not in MB.LOCAL:
            info = None
            try:
                info = MB.find(HERE, self.ctx.get("window") or "auto")
            except Exception:
                print(traceback.format_exc(), file=sys.stderr)
            if info:
                try:
                    return MB.call(info, name, args)
                except (OSError, ValueError) as e:
                    print(f"程序窗口没回答，改在 MCP 里做：{e}", file=sys.stderr)
        txt = mcp_tools.call(self._tools(), self.ctx, name, args)
        if name == "deter_test_ui":
            self.ctx["window"] = "test"             # 演练窗口几秒后打开：以后的工具都在演练窗口里做
            txt += "\n（以后的工具会转给演练窗口执行：窗口打开后 window_status 确认连上了；看完 window_use(\"auto\") 换回去）"
        elif name == "deter_test_stop" and self.ctx.get("window") == "test":
            self.ctx["window"] = "auto"
        return txt, False

    def send(self, msg):
        self.out.write(json.dumps(msg, ensure_ascii=False, default=str) + "\n")
        self.out.flush()

    def handle(self, msg):
        """一条消息 → 回复（通知没有回复，返回 None）"""
        mid, method = msg.get("id"), msg.get("method")
        if method is None:                       # 客户端的回复，不用管
            return None
        try:
            if method == "initialize":
                want = (msg.get("params") or {}).get("protocolVersion")
                res = {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                       "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": SERVER_NAME, "version": _version()},
                       "instructions": "CASA&TE 采购系统（意大利五家门店 + BMS 仓库）的数据：采购订单跟踪、销售数据库（只读）、日志、设置、"
                                       "同步文件夹里的 Excel，以及 DETERSIVO 采购全流程（deter_*：检查门店清单 → 改箱数 → 生成主订单 → 比价 → 结果 → 发订单邮件）。"
                                       "查数据都是只读的。会改共享数据 / 写文件 / 发信的操作都是两步：*_prepare（或正式模式的 deter_confirm / deter_compare）"
                                       "给出要做的事和确认号，**一定先给用户看、用户在对话里明确同意后**才 apply_change；订单跟踪的修改能 undo_change 撤销。"
                                       "测试用 deter_test_start 开演练：在副本上跑，绝不发信、不写共享文件。确认收货不能做。"
                                       "DETERSIVO 审核和用户一起做：先 deter_rules 看用户教过的规则，检查完用 deter_review 只把要人看的几行连同你的建议和理由"
                                       "做成短表给用户，用户只改不对的（deter_review_apply）；用户纠正时说出的规律用 deter_rule_add 记下来，下次自动照做。"
                                       "用户开着采购程序时，工具自动在那个窗口里执行（window_status 看）：用户看得到每一步，"
                                       "讨论某个商品先 window_show 切过去；检查 / 确认 / 比价都是窗口里点按钮，弹窗要用户在窗口里点。"}
            elif method == "ping":
                res = {}
            elif method == "tools/list":
                self._settings()
                res = {"tools": [t.spec() for t in self._tools()]}
            elif method == "tools/call":
                import mcp_tools
                p = msg.get("params") or {}
                self._settings()
                try:
                    txt, err = self.call_tool(p.get("name"), p.get("arguments") or {})
                    res = {"content": [{"type": "text", "text": txt}], "isError": err}
                except Exception as e:                     # 工具自己出错：照 MCP 规矩放进结果里，Claude 看得到原因
                    print(traceback.format_exc(), file=sys.stderr)
                    res = {"content": [{"type": "text", "text": f"出错：{type(e).__name__}: {e}"}], "isError": True}
            elif method.startswith("notifications/"):
                return None
            else:
                if mid is None:
                    return None
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"不支持：{method}"}}
        except Exception as e:
            print(traceback.format_exc(), file=sys.stderr)
            if mid is None:
                return None
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}
        if mid is None:
            return None
        return {"jsonrpc": "2.0", "id": mid, "result": res}

    def serve(self, inp):
        for line in inp:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "不是 JSON"}})
                continue
            batch = msg if isinstance(msg, list) else [msg]
            for m in batch:
                r = self.handle(m) if isinstance(m, dict) else None
                if r is not None:
                    self.send(r)


def _version():
    try:
        import theme
        return str(getattr(theme, "APP_VERSION", "") or "dev")
    except Exception:
        return "dev"


# ----------------------------------------------------------------------------- 安装进 Claude 桌面版
def config_paths():
    """Claude 桌面版的配置文件（普通安装在 %APPDATA%\\Claude；商店版在 Packages\\Claude_*\\LocalCache\\Roaming\\Claude）"""
    out = []
    ad = os.environ.get("APPDATA")
    if ad:
        out.append(os.path.join(ad, "Claude", "claude_desktop_config.json"))
    la = os.environ.get("LOCALAPPDATA")
    if la and os.path.isdir(os.path.join(la, "Packages")):
        for n in os.listdir(os.path.join(la, "Packages")):
            if n.lower().startswith("claude"):
                out.append(os.path.join(la, "Packages", n, "LocalCache", "Roaming", "Claude", "claude_desktop_config.json"))
    return out


def entry(python=None):
    py = python or sys.executable
    if py.lower().endswith("pythonw.exe"):
        py = py[:-len("pythonw.exe")] + "python.exe"
    return {"command": py, "args": [os.path.join(HERE, "mcp_server.py")], "env": {"PYTHONIOENCODING": "utf-8"}}


def install(paths=None, python=None):
    """把这个服务写进 Claude 桌面版的配置（别的服务留着；改之前备份一份）。返回写了哪几个文件"""
    import shutil
    from datetime import datetime
    done = []
    paths = paths or config_paths()
    for i, p in enumerate(paths):
        d = os.path.dirname(p)
        if not os.path.isdir(d):
            if i:                                # 商店版的文件夹不在就是没装商店版
                continue
            os.makedirs(d, exist_ok=True)        # %APPDATA%\Claude：商店版有时也读这里，没有就建

        cfg = {}
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                txt = f.read().strip()
            cfg = json.loads(txt) if txt else {}
            shutil.copy2(p, p + f".bak_{datetime.now():%Y%m%d_%H%M%S}")
        cfg.setdefault("mcpServers", {})[SERVER_NAME] = entry(python)
        with open(p, "w", encoding="utf-8", newline="") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        done.append(p)
    return done


def main():
    os.chdir(HERE)
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    if "--install" in sys.argv:
        done = install()
        if done:
            print("已经写进 Claude 桌面版的设置：\n  " + "\n  ".join(done))
            print("\n请完全退出 Claude 桌面版（右下角托盘图标 → 退出），再打开，就能用了。")
        else:
            print("没找到 Claude 桌面版的设置文件夹（%APPDATA%\\Claude）。请先装好 Claude 桌面版、打开一次再试。")
        if "--no-pause" not in sys.argv:
            input("\n按回车关闭…")
        return
    if "--list" in sys.argv:                     # 自己检查：列出工具
        import mcp_tools
        for t in mcp_tools.build_tools():
            print(t.name, "-", t.description[:60])
        return
    try:
        import sys as _s
        _s.stdin.reconfigure(encoding="utf-8")
    except Exception:
        pass
    out = _out_stream()
    try:
        out.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if os.name == "nt":
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception:
            pass
    Server(out).serve(sys.stdin)


if __name__ == "__main__":
    main()
