"""一个同步文件夹管全部（2026-11-21）+ 设置检查"""
import os

import sync_paths as SP


def _tree(tmp_path, *rels):
    root = tmp_path / "SynologyDrive" / "SynologyDrive"
    for rel in rels:
        (root / rel).mkdir(parents=True)
    return str(root)


ALL = [rel for _k, _l, rel, _s in SP.FOLDERS]


def test_found_and_empty_or_missing_folders_filled(tmp_path):
    root = _tree(tmp_path, *ALL)
    assert SP.find_root(home=str(tmp_path), drives=[]) == os.path.normpath(root)
    own = tmp_path / "altrove"
    own.mkdir()
    s = {"store_orders": {"folder": str(own)}, "tracking": {"folder": str(tmp_path / "non esiste")}}
    changed = SP.apply(s, home=str(tmp_path), drives=[])
    assert s["sync_root"] == os.path.normpath(root)
    assert s["store_orders"]["folder"] == str(own)                       # 单独设置、文件夹在 → 不动
    assert s["tracking"]["folder"].endswith("02 Calendario ordine e Piano acquisti mesile")   # 不在了 → 换成同步文件夹里的
    assert s["wholesale_root"].endswith("Ordine DETERSIVI") and s["tracking"]["record"].endswith("01 RECORD ORDINE")
    assert "store_orders" not in changed and "tracking" in changed
    st = {x["key"]: x for x in SP.status(s)}
    assert st["store_orders"]["own"] and not st["deter"]["own"] and all(x["ok"] for x in st.values())
    assert SP.apply(s, home=str(tmp_path), drives=[]) == []              # 第二次什么都不改


def test_change_root_moves_derived_but_not_own(tmp_path):
    a = _tree(tmp_path / "a", *ALL)
    b = _tree(tmp_path / "b", *ALL)
    own = tmp_path / "mio"
    own.mkdir()
    s = {}
    SP.apply(s, new_root=a)
    SP.set_own(s, "store_pdv", str(own))
    SP.apply(s, new_root=b, force=True)
    assert s["wholesale_root"].startswith(os.path.normpath(b)) and s["store_pdv"]["folder"] == os.path.normpath(str(own))
    SP.set_own(s, "store_pdv", "")                                       # 恢复
    assert s["store_pdv"]["folder"].startswith(os.path.normpath(b))


def test_not_a_sync_folder_and_nothing_found(tmp_path):
    assert not SP.looks_like_root(str(tmp_path))
    s = {}
    assert SP.apply(s, home=str(tmp_path), drives=[]) == [] and "sync_root" not in s


def test_setup_check_required_items(tmp_path, monkeypatch):
    monkeypatch.setenv("CASATE_CRED_DIR", str(tmp_path / "cred"))
    import setup_check as SC
    root = _tree(tmp_path, *ALL)
    s = {}
    miss = {x["key"] for x in SC.missing_required(s, db_ok=False)}
    assert miss == {"db", "sync"}
    SP.apply(s, new_root=root)
    assert {x["key"] for x in SC.missing_required(s, db_ok=True)} == set()
    opt = {x["key"]: x for x in SC.items(s, True) if not x["need"]}
    assert set(opt) == {"mail", "booking", "agent"} and not opt["booking"]["ok"]


# ---------- 2026-12-01：订单文件只有生成的那个人电脑上找得到 ----------
def test_find_root_single_synologydrive_level(tmp_path):
    root = tmp_path / "SynologyDrive"
    (root / ALL[0]).mkdir(parents=True)
    assert SP.find_root(home=str(tmp_path), drives=[]) == os.path.normpath(str(root))


def test_local_path_maps_other_pc_paths(tmp_path):
    root = _tree(tmp_path, *ALL)
    f = os.path.join(root, ALL[0], "生成订单", "20261201", "第03次_1301", "周二", "Ordine_X_FOIANO_0112.xlsx")
    os.makedirs(os.path.dirname(f))
    open(f, "w").close()
    other = "C:\\Users\\matteo\\SynologyDrive\\2 Griglia per gli ordini\\04 Griglia per gli ordine Centrale Aquisti" \
            "\\生成订单\\20261201\\第03次_1301\\周二\\Ordine_X_FOIANO_0112.xlsx"
    assert os.path.normcase(SP.local_path(other, root)) == os.path.normcase(f)
    assert SP.local_path(f, root) == f                                   # 本来就在
    desk = "C:\\Users\\marco\\Desktop\\采购配单 - Copia\\生成订单\\x.xlsx"
    assert SP.local_path(desk, root) == desk                             # 不在同步文件夹：换不过来，原样
    assert SP.local_path("", root) == ""


def test_outside_lists_order_folders_not_in_sync(tmp_path):
    root = _tree(tmp_path, *ALL)
    desk = tmp_path / "Desktop" / "copia"
    desk.mkdir(parents=True)
    s = {"store_orders": {"folder": str(desk)}}
    SP.apply(s, new_root=root)
    assert [x["key"] for x in SP.outside(s)] == ["store_orders"]
    SP.set_own(s, "store_orders", "")
    assert SP.outside(s) == []


def test_stray_order_files_copied_and_repointed(tmp_path):
    import commands as CMD
    import order_tracking as OT
    root = _tree(tmp_path, *ALL)
    s = {}
    SP.apply(s, new_root=root)
    run = tmp_path / "Desktop" / "copia" / "生成订单" / "20261130" / "第01次_1000"
    (run / "周一").mkdir(parents=True)
    f = run / "周一" / "Ordine_X_FOIANO_3011.xlsx"
    f.write_bytes(b"x")
    (run / "周一" / "Riepilogo_X_3011.xlsx").write_bytes(b"y")
    st = OT.Store(str(tmp_path / "track"), me="t", host="h")
    oid = st.add({"store": "1", "supplier": "X", "date": "2026-11-30", "file": str(f), "origin": "store_orders"})
    st.add({"store": "2", "supplier": "Y", "date": "2026-11-30", "file": str(tmp_path / "nope.xlsx")})
    items = CMD.stray_order_files(s, st)
    assert [it["oid"] for it in items] == [oid]
    n, undo = CMD.move_stray_files(st, items, actor="t")
    st.reload()
    new = st.orders[oid]["file"]
    assert n == 1 and SP.inside(new, root) and os.path.isfile(new)
    assert os.path.isfile(os.path.join(os.path.dirname(new), "Riepilogo_X_3011.xlsx"))   # 整次配货一起搬
    assert f.exists()                                                     # 原来的不删
    assert CMD.stray_order_files(s, st) == []
    CMD.undo_move_stray(st, undo, actor="t")
    st.reload()
    assert st.orders[oid]["file"] == str(f)
