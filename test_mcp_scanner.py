"""MCP 的扫码枪账号（2026-12-12 管理设备）：只读列表 / 切换记录；新增 / 改 / 停用要确认号；演练模式挡住"""
import pytest

import mcp_scanner as MSC
import mcp_tools as MT
import scanner_catalog as SC

DEVS = [{"id": 3, "name": "TC22 MARLIA", "kind": "store", "entityCode": 2, "stores": [], "active": True, "paired": True,
         "lastSeenAt": "2026-12-12T10:12:00Z"},
        {"id": 7, "name": "Gestione · Luca", "kind": "manager", "entityCode": 2, "currentStore": 2,
         "currentSince": "2026-12-12T10:05:00Z", "stores": [1, 2, 3, 4, 5, 0], "active": True, "paired": True}]


@pytest.fixture
def ctx(monkeypatch):
    import commands as C
    calls = []
    monkeypatch.setattr(C, "audit", lambda *a, **k: calls.append(("audit", a[2])))
    monkeypatch.setattr(SC, "devices", lambda st, session=None: (DEVS, None))
    monkeypatch.setattr(SC, "switches", lambda st, i, session=None: [{"at": "2026-12-12T10:05:00Z", "from": 1, "to": 2},
                                                                   {"at": "2026-12-12T08:50:00Z", "from": None, "to": 1}])

    def add(st, name, store, session=None, kind="store", stores=None):
        calls.append(("add", name, kind, store, stores))
        return {"id": 9, "name": name, "kind": kind, "stores": stores or [], "pairExpiresAt": "2026-12-19T10:00:00Z"}, "K7RM4QXA"

    def upd(st, i, name=None, store=None, session=None, stores=None):
        calls.append(("set", i, name, store, stores))
        return dict(next(d for d in DEVS if d["id"] == i), stores=stores or [])

    def act(st, i, on, session=None):
        calls.append(("active", i, on))
        return dict(next(d for d in DEVS if d["id"] == i), active=on)
    monkeypatch.setattr(SC, "add_device", add)
    monkeypatch.setattr(SC, "update_device", upd)
    monkeypatch.setattr(SC, "set_active", act)
    return {"settings": {}, "calls": calls}


def test_list_and_switches(ctx):
    r = MSC.scanner_devices(ctx, {})
    assert r["共"] == 2 and r["管理设备"] == 1
    m = next(x for x in r["扫码枪"] if x["类型"] == "管理设备")
    assert m["门店"] == "现在在 MARLIA" and m["可以切换到"] == "全部门店和 BMS"
    sw = MSC.scanner_switches(ctx, {"id": 7})
    assert sw["切换记录"][0] == {"时间": "2026-12-12 10:05", "从": "FOIANO", "到": "MARLIA"}
    assert sw["切换记录"][1]["从"] == "（配对后第一次选）"
    assert "没有切换记录" in MSC.scanner_switches(ctx, {"id": 3})["说明"]


def test_add_manager_needs_ticket(ctx):
    p = MSC.scanner_device_add_prepare(ctx, {"name": "Gestione · Luca", "kind": "manager", "stores": ["MARLIA", "bms", 5]})
    assert p["可以切换到"] == "MARLIA · S.CONCORDIO · BMS" and "预约平台" in p["下一步"]
    assert not [c for c in ctx["calls"] if c[0] == "add"]                   # 只准备：没新增
    r = MT.apply_change(ctx, {"ticket": p["确认号"]})
    assert r["配对码"] == "K7RM-4QXA"
    assert ("add", "Gestione · Luca", "manager", None, [2, 5, 0]) in ctx["calls"]
    with pytest.raises(RuntimeError):
        MSC.scanner_device_add_prepare(ctx, {"name": "X", "kind": "manager", "stores": ["ROMA"]})
    with pytest.raises(RuntimeError):
        MSC.scanner_device_add_prepare(ctx, {"name": "TC22", "kind": "store"})     # 门店扫码枪要写哪家店
    p = MSC.scanner_device_add_prepare(ctx, {"name": "TC22 BMS 2", "store": "BMS"})
    MT.apply_change(ctx, {"ticket": p["确认号"]})
    assert ("add", "TC22 BMS 2", "store", "BMS", None) in ctx["calls"]


def test_set_and_off(ctx):
    p = MSC.scanner_device_set_prepare(ctx, {"id": 7, "stores": ["MARLIA", "BMS"]})
    assert p["改前"]["可以切换到"] == "全部门店和 BMS" and p["改后"]["可以切换到"] == "MARLIA · BMS"
    MT.apply_change(ctx, {"ticket": p["确认号"]})
    assert ("set", 7, None, None, [2, 0]) in ctx["calls"]
    with pytest.raises(RuntimeError):
        MSC.scanner_device_set_prepare(ctx, {"id": 7})                           # 没有要改的
    p = MSC.scanner_device_off_prepare(ctx, {"id": 7})
    assert p["改成"] == "停用"
    r = MT.apply_change(ctx, {"ticket": p["确认号"]})
    assert ("active", 7, False) in ctx["calls"] and "停用" in r["结果"]


def test_test_mode_blocks_writes(ctx, monkeypatch):
    import mcp_deter as MD
    monkeypatch.setattr(MD, "is_test", lambda c: True)
    with pytest.raises(RuntimeError, match="演练"):
        MSC.scanner_device_add_prepare(ctx, {"name": "G", "kind": "manager"})
    assert MSC.scanner_devices(ctx, {})["共"] == 2                         # 只读照样能用


def test_tools_registered():
    names = {t.name for t in MT.build_tools()}
    assert {"scanner_devices", "scanner_switches", "scanner_device_add_prepare", "scanner_device_set_prepare",
            "scanner_device_off_prepare"} <= names
