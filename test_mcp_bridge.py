"""程序窗口和 MCP 连在一起（2026-12-06）：窗口开着时 MCP 的工具转给窗口执行，AI 和用户看的是同一份数据"""
import json
import os
import sys
import types

import pytest

if "win32com" not in sys.modules:
    _w = types.ModuleType("win32com")
    _c = types.ModuleType("win32com.client")
    _w.client = _c
    sys.modules["win32com"] = _w
    sys.modules["win32com.client"] = _c

import mcp_bridge as MB
import mcp_deter as MD
from test_mcp_deter import _ctx, _row


class FakeLive:
    def __init__(self, rows, meta):
        self._rows, self._meta = rows, meta
        self.did = []

    def kind(self):
        return "正式窗口"

    def rows(self):
        return self._rows, self._meta

    def running(self):
        return False

    def log(self, t):
        self.did.append(("log", t))

    def check(self):
        self.did.append(("check",))

    def refresh(self, toast=None, focus=None):
        self.did.append(("refresh", toast, focus))

    def confirm(self):
        self.did.append(("confirm",))
        return {"在窗口里": "ok"}

    def compare(self, roots):
        self.did.append(("compare", roots))
        return {"在窗口里": "ok"}

    def after_send(self):
        self.did.append(("sent",))

    def goto(self, step, store, code):
        self.did.append(("goto", step, store, code))


def test_live_tools_use_window_rows_and_buttons(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, monkeypatch)
    rows = [_row(1, "A", 2), _row(4, "B", 3)]
    lv = FakeLive(rows, {"stores": [1, 4], "snap": None, "files": {}})
    ctx["live"] = lv
    r = MD.deter_check(ctx, {})                                   # 检查 = 窗口里点「开始」
    assert ("check",) in lv.did and "在窗口里" in r
    MD.deter_set_boxes(ctx, {"store": "S.MARCO", "code": "B", "boxes": 1})
    assert rows[1]["fbox"] == 1                                  # 改的就是窗口那张表
    assert any(d[0] == "refresh" for d in lv.did) and any("B" in str(d) for d in lv.did if d[0] == "log")
    rows[0]["fbox"] = 7                                          # 用户在窗口里改的 AI 读得到（窗口只改 fbox，不打 edited）
    lines = MD.deter_check_lines(ctx, {"show": "all"})["行"]
    assert any(l["确定箱数"] == 7 and l["判断"] == "多订 5 箱" for l in lines)
    ed = MD.deter_check_lines(ctx, {"show": "edited"})["行"]
    assert {l["编号"] for l in ed} == {"A", "B"}
    assert any(d[0] == "refresh" and d[2] == (4, "B") for d in lv.did if len(d) > 2)   # 改完那一行在窗口里选中
    with pytest.raises(RuntimeError):                            # 连着窗口不开演练
        MD.deter_test_start(ctx, {})
    MD.window_show(ctx, {"step": 2, "store": "MARLIA", "code": "A"})
    assert ("goto", 1, 2, "A") in lv.did
    assert MD._do_confirm(ctx) == {"在窗口里": "ok"} and ("confirm",) in lv.did


def test_live_without_check_says_so(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, monkeypatch)
    ctx["live"] = FakeLive([], {})
    with pytest.raises(RuntimeError, match="窗口里还没检查"):
        MD.deter_check_lines(ctx, {})
    assert "程序窗口" in MD.deter_status(ctx, {})


def test_bridge_round_trip_and_server_forwards(tmp_path, monkeypatch):
    monkeypatch.setenv("CASATE_BRIDGE_DIR", str(tmp_path / "reg"))

    class W:
        order_check = types.SimpleNamespace(settings={}, rows=[], meta={}, running=False)

        def windowTitle(self):
            return "CASA&TE"

        def show_toast(self, t):
            pass

    b = MB.Bridge(W(), {"user_name": "XH"})
    b.ui = lambda fn, wait=True, timeout=0: None                  # 测试里没有界面线程
    b.start()
    try:
        assert os.path.exists(b.path)
        info = MB.find(None, "auto")
        assert info and info["kind"] == "正式" and info["pid"] == os.getpid()
        assert MB.find(None, "test") is None
        txt, err = MB.call(info, "settings_view", {})
        assert not err and "XH" in txt
        txt, err = MB.call(info, "没有这个工具", {})
        assert err and "没有这个工具" in txt
        import mcp_server
        srv = mcp_server.Server(open(os.devnull, "w"), settings={"user_name": "LOCAL"})
        txt, err = srv.call_tool("settings_view", {})
        assert "XH" in txt                                       # 转给窗口了（不是 MCP 自己的设置）
        srv.ctx["window"] = "none"
        assert "LOCAL" in srv.call_tool("settings_view", {})[0]
        st = json.loads(srv.call_tool("window_status", {})[0])
        assert st["本机开着的采购程序"][0]["窗口"] == "正式"
    finally:
        b.stop()
    assert not os.path.exists(b.path)
    with open(MB.bridge_path(999999), "w") as f:                 # 进程没了的登记：找的时候删掉
        json.dump({"pid": 999999, "port": 1, "token": "x"}, f)
    assert MB.find(None) is None and not os.path.exists(MB.bridge_path(999999))


def test_step4_store_folder_for_window_show(tmp_path):
    """window_show 第 ④ 步 + 门店：找这家店这一批的比价文件夹（设置里这一批的优先，没有用今天的）"""
    import reorder_service as R
    f = tmp_path / "4" / "S.FILIPPO"
    (f / "ORDINE").mkdir(parents=True)
    st = {"wholesale_batch": {"stores": {"3": str(f)}}}

    class W:
        order_check = types.SimpleNamespace(settings=st)

        def ws_root(self):
            return str(tmp_path)
    lv = MB.Live(W(), None)
    assert lv._store_result_folder(3) == str(f)
    st["wholesale_batch"] = {}
    day = R.batch_folder(str(tmp_path))
    os.makedirs(os.path.join(day, "S.FILIPPO", "ORDINE"))
    assert lv._store_result_folder(3) == os.path.join(day, "S.FILIPPO")
    assert lv._store_result_folder(4) is None
