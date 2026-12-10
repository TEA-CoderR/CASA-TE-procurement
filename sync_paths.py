"""
一个同步文件夹管全部（2026-11-21 用户：文件位置是不是只要一个同步文件夹就够了）。

大家用的都是 Synology Drive 同步盘：D:\\SynologyDrive\\SynologyDrive（盘符不一定是 D）。程序要用的文件夹都在它下面、
名字是固定的，所以每台电脑只要知道同步文件夹在哪（自动找，找不到才让人选一次），其余的按固定的相对位置算出来：
  总仓采购   2 Griglia per gli ordini\\04 Griglia per gli ordine Centrale Aquisti   settings store_orders.folder
  门店采购   2 Griglia per gli ordini\\03 Griglia per gli ordini PDV                settings store_pdv.folder
  DETERSIVO  Ordine DETERSIVI                                                       settings wholesale_root
  订单跟踪   2 Griglia per gli ordini\\02 Calendario ordine e Piano acquisti mesile  settings tracking.folder
  订单明细   2 Griglia per gli ordini\\01 RECORD ORDINE                             settings tracking.record
原来的设置键照用（别的代码不用改）：程序每次打开时把「空着 / 文件夹不在了」的那几项按同步文件夹填上；
用户单独选过、而且文件夹在的不动（= 单独设置）。不依赖界面。
"""
import os
import re
import time

SYNC_NAME = os.path.join("SynologyDrive", "SynologyDrive")

# (键, 叫法, 相对同步文件夹的位置, 设置里存在哪)
FOLDERS = (
    ("store_orders", "总仓采购", os.path.join("2 Griglia per gli ordini", "04 Griglia per gli ordine Centrale Aquisti"),
     ("store_orders", "folder")),
    ("store_pdv", "门店采购", os.path.join("2 Griglia per gli ordini", "03 Griglia per gli ordini PDV"), ("store_pdv", "folder")),
    ("deter", "DETERSIVO", "Ordine DETERSIVI", ("wholesale_root",)),
    ("tracking", "订单跟踪", os.path.join("2 Griglia per gli ordini", "02 Calendario ordine e Piano acquisti mesile"),
     ("tracking", "folder")),
    ("record", "订单明细", os.path.join("2 Griglia per gli ordini", "01 RECORD ORDINE"), ("tracking", "record")),
)


def _isdir(p):
    return bool(p) and os.path.isdir(p)


def looks_like_root(p):
    """是同步文件夹：里面至少有一个程序要用的文件夹"""
    return _isdir(p) and any(_isdir(os.path.join(p, rel)) for _k, _l, rel, _s in FOLDERS)


def find_root(home=None, drives=None):
    """
    自动找同步文件夹：各个盘符下 / 用户文件夹下的 SynologyDrive\\SynologyDrive，或者只有一层 SynologyDrive
    （2026-12-01 查订单跟踪：同事电脑上是 D:\\SynologyDrive\\2 Griglia… 和 C:\\Users\\…\\SynologyDrive\\2 Griglia…）；找不到 None
    """
    home = home or os.path.expanduser("~")
    if drives is None:
        drives = [f"{c}:\\" for c in "DEFGHCIJKLMNOPQRSTUVWXYZ"] if os.name == "nt" else []
    for base in list(drives) + [home]:
        for name in (SYNC_NAME, "SynologyDrive"):
            p = os.path.join(base, name)
            if looks_like_root(p):
                return os.path.normpath(p)
    return None


# ---------- 别的电脑记下的路径 → 这台电脑的（2026-12-01 用户：订单文件只有生成的那个人电脑上找得到） ----------
# 订单跟踪里记的是生成那台电脑上的整条路径；每台电脑同步文件夹的位置不一样，按同步文件夹里第一层的文件夹名换过来
TOP_NAMES = ("2 Griglia per gli ordini", "Ordine DETERSIVI")
_ROOT = {"path": ""}


def set_root(path):
    """程序打开时记下这台电脑的同步文件夹（local_path 用）"""
    _ROOT["path"] = path if _isdir(path) else ""
    _CACHE.clear()


def local_path(path, root_dir=None):
    """
    别的电脑上的路径 → 这台电脑上同一个文件（在同步文件夹里才换得过来）。本来就在 / 换不过来 → 原样返回。
    例：C:\\Users\\matteo\\SynologyDrive\\2 Griglia per gli ordini\\04 …\\x.xlsx → D:\\SynologyDrive\\SynologyDrive\\2 Griglia…\\x.xlsx
    """
    if not path:
        return path
    p = str(path)
    key = (p, root_dir or _ROOT["path"])
    hit = _CACHE.get(key)
    now = time.monotonic()
    if hit and now - hit[1] < CACHE_SEC:
        return hit[0]
    out = _local_path(p, root_dir)
    if len(_CACHE) > 20000:
        _CACHE.clear()
    _CACHE[key] = (out, now)
    return out


# 订单跟踪每次刷新都要把几百张单的文件路径换一遍，每个都去同步文件夹（网络盘）问一次「在不在」：
# 2026-12-10 卡顿记录，订单跟踪刷新在界面线程里停 2.2 秒。查过的记 CACHE_SEC 秒
CACHE_SEC = 300
_CACHE = {}


def _local_path(p, root_dir=None):
    if os.path.exists(p):
        return p
    r = root_dir or _ROOT["path"]
    if not r:
        return p
    parts = [x for x in re.split(r"[\\/]+", p) if x]
    low = [x.casefold() for x in parts]
    for name in TOP_NAMES:
        k = name.casefold()
        if k in low:
            q = os.path.join(r, *parts[low.index(k):])
            if os.path.exists(q):
                return q
    return p


def inside(path, root_dir):
    """path 在同步文件夹里面"""
    if not path or not root_dir:
        return False
    a = os.path.normcase(os.path.normpath(os.path.abspath(path)))
    b = os.path.normcase(os.path.normpath(os.path.abspath(root_dir)))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


SHARED_KEYS = ("store_orders", "store_pdv", "deter")    # 会生成订单文件的：一定要在同步文件夹里（别人才看得到）


def outside(settings):
    """会生成订单文件、却不在同步文件夹里的那几项 [{key, label, path}]（同步文件夹没设好 → []，那边另外提示）"""
    r = root(settings)
    if not r:
        return []
    return [x for x in status(settings) if x["key"] in SHARED_KEYS and x["ok"] and not inside(x["path"], r)]


def _get(settings, path):
    d = settings
    for k in path[:-1]:
        d = (d or {}).get(k) or {}
    return (d or {}).get(path[-1]) or ""


def _set(settings, path, value):
    d = settings
    for k in path[:-1]:
        d = d.setdefault(k, {})
    d[path[-1]] = value


def root(settings):
    r = (settings or {}).get("sync_root") or ""
    return r if _isdir(r) else ""


def derived(root_dir, rel):
    return os.path.normpath(os.path.join(root_dir, rel)) if root_dir else ""


def status(settings):
    """每个文件夹现在用的是哪里：[{key, label, path, derived, own（单独设置的）, ok（文件夹在）}]"""
    r = root(settings)
    out = []
    for key, label, rel, spath in FOLDERS:
        cur = _get(settings, spath)
        d = derived(r, rel)
        own = bool(cur) and (not d or os.path.normcase(os.path.normpath(cur)) != os.path.normcase(d))
        out.append({"key": key, "label": label, "path": cur or d, "derived": d, "own": own, "ok": _isdir(cur or d)})
    return out


def apply(settings, new_root=None, force=False, home=None, drives=None):
    """
    记下同步文件夹（new_root；没给就用设置里的，再没有就自动找），把空着 / 文件夹不在了的几项按它填上。
    force = 换了同步文件夹：原来在旧同步文件夹下面算出来的也换成新的（单独设置在别处的不动）。
    → 改了哪几项 [键]；同步文件夹找不到返回 []（什么都不改）
    """
    old = root(settings)
    r = new_root or old or find_root(home, drives)
    if not _isdir(r):
        return []
    r = os.path.normpath(r)
    changed = []
    if (settings.get("sync_root") or "") != r:
        settings["sync_root"] = r
        changed.append("sync_root")
    for key, _label, rel, spath in FOLDERS:
        cur = _get(settings, spath)
        d = derived(r, rel)
        if not _isdir(d):
            continue
        under_old = bool(cur) and bool(old) and os.path.normcase(os.path.normpath(cur)).startswith(os.path.normcase(old))
        if not _isdir(cur) or (force and under_old):
            if os.path.normcase(os.path.normpath(cur or "")) != os.path.normcase(d):
                _set(settings, spath, d)
                changed.append(key)
    return changed


def set_own(settings, key, path):
    """单独设置一个文件夹（path 空 = 恢复按同步文件夹算）"""
    for k, _label, rel, spath in FOLDERS:
        if k == key:
            _set(settings, spath, os.path.normpath(path) if path else derived(root(settings), rel))
            return True
    return False
