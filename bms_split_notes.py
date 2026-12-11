# -*- coding: utf-8 -*-
"""
BMS 分货的人工记录（2026-12-11 用户选「共享记录 + 接进 MCP」）：改的件数、确认、手动分货、换分货单、凑单门店、换条码确认。

以前（第一期）记在每台电脑自己的 cache\\bms_split_*.json，同事电脑看不到。现在记在同步文件夹（订单跟踪文件夹）里
「Distribuzione BMS (programma)」，和门店调货一样：每台电脑每个人只往自己的 bs_电脑_人.jsonl 后面加（只加不改），
读的时候按时间合起来 → 同一个格子谁最后改算谁的，几个人同时改也不会互相盖掉整个文件。

- 手动分货上传的入库记录 / 分货单：不在同步文件夹里的（下载文件夹、桌面）复制一份到 files\\，别的电脑才打得开；
  在同步文件夹里的记原路径，读的时候 sync_paths.local_path 换成这台电脑的（同事改了分货单也跟着变）。
- 没设置订单跟踪文件夹的电脑照旧记在本机（LocalNotes），和以前一样。
- 第一次用共享记录时把这台电脑以前本机记的搬过去一次（import 事件），本机的文件不删（cache 里留一个已搬过的标记）。

扫码枪分货（2026-12-11 用户「1 可以，2 在扫码枪上要可以直接改，3 DDT 是我们这边生成门店清单导入 ITO」）也记在这里：
  send / unsend（发到 / 撤回 BMS 扫码枪）、scan（扫码枪的事件：放好了 / 改件数 / 某店齐了 / 问办公室，按平台事件号去重；
  改件数直接变成 edit，by 写扫码枪上的名字）、ddt / unddt（这家店的 ITO 清单生成了 = DDT 在做）、close（这张单扫码枪分完了）。
  scan {"tasks": {单号: {sent, placed {商品 key: [门店号]}, ready {门店号: {by, at}}, ddt {门店号: 日期}, notes [...], closed}},
        "pids": {平台事件号}}

读出来的三份数据和以前的本机文件一样的格式（bms_split.build_task / load 不用改）：
  edits  {单号: {商品 key: {门店号 / "bms" / "ok": 值, by, at}}}
  manual {"uploads": [{id, receipt, plan, supplier, by, at}], "plans": {单号: 分货单路径}, "stores": {单号: [门店号]}}
  links  {"yes": {到货标识: {...}}, "no": {到货标识|订的 key: {...}}}

不 import PySide6。
"""
import json
import os
import re
import shutil
import socket
from datetime import datetime

DIR = "Distribuzione BMS (programma)"
FILES = "files"
PREFIX = "bs_"


def _safe(s):
    return re.sub(r"[^\w.-]+", "_", str(s or "?")).strip("_")[:40] or "x"     # 中文名留着（采购部）


def _now():
    return datetime.now().isoformat(timespec="microseconds")


def empty():
    return {}, {"uploads": [], "plans": {}, "stores": {}}, {"yes": {}, "no": {}}


def empty_scan():
    return {"tasks": {}, "pids": set()}


def scan_task(scan, tid):
    return scan["tasks"].setdefault(str(tid), {"sent": None, "placed": {}, "ready": {}, "ddt": {}, "notes": [], "closed": None})


SCANNER = "（扫码枪）"


def _scan_event(p, edits, scan, at):
    """平台上 BMS 扫码枪的一条事件（bms_split_event）→ 扫码枪状态；改件数直接记成人工修改（不用办公室再改一次）"""
    tid = str(p.get("extId") or "")
    if not tid:
        return
    st = scan_task(scan, tid)
    k, key = p.get("kind"), p.get("lineKey")
    stores = [str(s) for s in p.get("stores") or ()]
    who = str(p.get("byName") or "") + SCANNER
    if k in ("placed", "unplaced") and key:
        cur = set(st["placed"].get(key) or ())
        cur = cur | set(stores) if k == "placed" else cur - set(stores)
        if cur:
            st["placed"][key] = sorted(cur)
        else:
            st["placed"].pop(key, None)
        if k == "unplaced":
            for s in stores:
                st["ready"].pop(s, None)
    elif k == "qty" and key:
        alloc = {str(s): int(n) for s, n in (p.get("alloc") or {}).items()}
        c = edits.setdefault(tid, {}).setdefault(key, {})
        for s in ("1", "2", "3", "4", "5"):
            if s in alloc or s in c or s in stores:
                c[s] = int(alloc.get(s, 0))
        c["bms"] = int(p.get("bms") or 0)
        c["cnt"] = int(p.get("counted") or 0)
        c.pop("ok", None)                      # 件数变了：要不要再看由提示决定
        c["by"], c["at"] = who, at
        left = [s for s in st["placed"].get(key) or () if s not in stores]
        if left:
            st["placed"][key] = left
        else:
            st["placed"].pop(key, None)
        for s in stores:
            st["ready"].pop(s, None)
    elif k == "ready":
        for s in stores:
            st["ready"][s] = {"by": str(p.get("byName") or ""), "at": at}
    elif k == "unready":
        for s in stores:
            st["ready"].pop(s, None)
    elif k == "note":
        st["notes"].append({"key": key or "", "text": str(p.get("text") or ""), "by": str(p.get("byName") or ""), "at": at})


# ===================================================================== 改数据（共享 / 本机都用这几个）
def put_link(links, lid, rec, yes):
    """确认「是同一商品」（yes）/「不是」：和 bms_split.set_link 一样的规则"""
    ok = rec.get("old_key")
    if yes:
        links["yes"][lid] = rec
        links["no"].pop(f"{lid}|{ok}", None)
    else:
        links["no"][f"{lid}|{ok}"] = rec
        if (links["yes"].get(lid) or {}).get("old_key") == ok:
            links["yes"].pop(lid, None)


def apply_event(e, edits, manual, links, scan=None):
    """一条记录 → 改三份数据 + 扫码枪状态（读的时候按时间一条条放）"""
    k = e.get("e")
    by, at = e.get("by") or "", str(e.get("t") or "")[:19]
    if scan is None:
        scan = empty_scan()
    if k == "scan":                            # 扫码枪的事件（几台电脑都取回同一条：按平台事件号只算一次）
        for p in e.get("evs") or ():
            pid = int(p.get("id") or 0)
            if pid and pid in scan["pids"]:
                continue
            scan["pids"].add(pid)
            _scan_event(p, edits, scan, str(p.get("at") or at)[:19])
    elif k == "send":
        st = scan_task(scan, e["task"])
        st["sent"], st["closed"] = {"by": by, "at": at}, None
    elif k == "unsend":
        scan_task(scan, e["task"])["sent"] = None
    elif k == "close":
        scan_task(scan, e["task"])["closed"] = {"by": by, "at": at, "why": e.get("why") or ""}
    elif k == "ddt":
        st = scan_task(scan, e["task"])
        for s in e.get("stores") or ():
            st["ddt"][str(s)] = e.get("day") or at[:10]
    elif k == "unddt":
        st = scan_task(scan, e["task"])
        for s in e.get("stores") or ():
            st["ddt"].pop(str(s), None)
    elif k == "edit":                            # 改件数 / 确认：cells = [[商品 key, 门店号 / bms / ok, 值]]
        d = edits.setdefault(str(e["task"]), {})
        for key, field, value in e.get("cells") or ():
            c = d.setdefault(key, {})
            c[str(field)] = value
            c["by"], c["at"] = by, at
    elif k == "clear":                         # 恢复程序建议：一张单（key 空）或几个商品
        if e.get("keys"):
            for key in e["keys"]:
                (edits.get(str(e["task"])) or {}).pop(key, None)
        else:
            edits.pop(str(e["task"]), None)
    elif k == "upload":                        # 手动分货（同一个单号再传 = 换掉）
        u = {"id": e["id"], "receipt": e.get("receipt") or "", "plan": e.get("plan") or "",
             "supplier": e.get("supplier") or "", "by": by, "at": at}
        manual["uploads"] = [u] + [x for x in manual["uploads"] if x.get("id") != e["id"]]
    elif k == "remove":
        manual["uploads"] = [x for x in manual["uploads"] if x.get("id") != e["id"]]
    elif k == "plan":                          # 换分货单（plan 空 = 恢复自动找的）
        tid = str(e["task"])
        up = next((x for x in manual["uploads"] if x.get("id") == tid), None)
        if up is not None:
            if e.get("plan"):
                up["plan"] = e["plan"]
        elif e.get("plan"):
            manual["plans"][tid] = e["plan"]
        else:
            manual["plans"].pop(tid, None)
    elif k == "stores":                        # 凑单门店（空 = 恢复程序认的）
        if e.get("stores"):
            manual["stores"][str(e["task"])] = [str(s) for s in e["stores"]]
        else:
            manual["stores"].pop(str(e["task"]), None)
    elif k == "link":
        put_link(links, e["lid"], dict(e.get("rec") or {}, by=by, at=at), bool(e.get("yes")))
    elif k == "unlink":
        for lid in e.get("lids") or ():
            links["yes"].pop(lid, None)
    elif k == "unno":                          # 撤销「不是同一商品」
        links["no"].pop(e.get("key"), None)
    elif k == "import":                        # 一台电脑以前本机记的（只补没有的，不盖别人已经记的）
        for tid, d in (e.get("edits") or {}).items():
            tgt = edits.setdefault(str(tid), {})
            for key, c in (d or {}).items():
                tgt.setdefault(key, c)
        m = e.get("manual") or {}
        have = {x.get("id") for x in manual["uploads"]}
        manual["uploads"] += [u for u in m.get("uploads") or () if u.get("id") not in have]
        for tid, p in (m.get("plans") or {}).items():
            manual["plans"].setdefault(str(tid), p)
        for tid, s in (m.get("stores") or {}).items():
            manual["stores"].setdefault(str(tid), list(s))
        lk = e.get("links") or {}
        for lid, rec in (lk.get("yes") or {}).items():
            links["yes"].setdefault(lid, rec)
        for k2, rec in (lk.get("no") or {}).items():
            links["no"].setdefault(k2, rec)


class _Base:
    shared = False
    where = ""

    def __init__(self):
        self.edits, self.manual, self.links = empty()
        self.scan = empty_scan()

    # ---- 改（子类管怎么存）----
    def _do(self, evs):
        raise NotImplementedError

    def set_cells(self, task_id, cells):
        """cells = [(商品 key, 门店号 / "bms" / "ok", 值)]"""
        cells = [[k, str(f), v] for k, f, v in cells]
        if cells:
            self._do([{"e": "edit", "task": str(task_id), "cells": cells}])

    def clear(self, task_id, keys=None):
        self._do([{"e": "clear", "task": str(task_id), "keys": list(keys or [])}])

    def add_upload(self, tid, receipt, plan, supplier=""):
        self._do([{"e": "upload", "id": tid, "receipt": self._keep(receipt, tid), "plan": self._keep(plan, tid),
                   "supplier": supplier}])
        return tid

    def remove_upload(self, tid):
        self._do([{"e": "remove", "id": tid}])

    def set_plan(self, task_id, plan):
        self._do([{"e": "plan", "task": str(task_id), "plan": self._keep(plan, task_id) if plan else ""}])

    def set_stores(self, task_id, stores):
        self._do([{"e": "stores", "task": str(task_id), "stores": [str(s) for s in stores or ()]}])

    def link(self, lid, rec, yes):
        self._do([{"e": "link", "lid": lid, "rec": rec, "yes": bool(yes)}])

    def unlink(self, lids):
        if lids:
            self._do([{"e": "unlink", "lids": list(lids)}])

    # ---- 扫码枪（只有共享记录才有：同步文件夹里，几台电脑都看得到）----
    def send(self, task_id):
        self._do([{"e": "send", "task": str(task_id)}])

    def unsend(self, task_id):
        self._do([{"e": "unsend", "task": str(task_id)}])

    def close(self, task_id, why=""):
        self._do([{"e": "close", "task": str(task_id), "why": why}])

    def set_ddt(self, task_id, stores, day=None):
        self._do([{"e": "ddt", "task": str(task_id), "stores": [str(s) for s in stores], "day": day or _now()[:10]}])

    def unset_ddt(self, task_id, stores):
        self._do([{"e": "unddt", "task": str(task_id), "stores": [str(s) for s in stores]}])

    def add_scan(self, events):
        """平台取回的扫码枪事件 → 记下没记过的（按事件号）→ 新的几条"""
        new = [dict(p, at=str(p.get("at") or "")) for p in events or () if int(p.get("id") or 0) not in self.scan["pids"]]
        if new:
            self._do([{"e": "scan", "evs": new}])
        return len(new)

    def scan_of(self, task_id):
        return self.scan["tasks"].get(str(task_id)) or {"sent": None, "placed": {}, "ready": {}, "ddt": {}, "notes": [],
                                                         "closed": None}

    def _keep(self, path, tid):
        return path

    def path(self, p):
        """记下的路径 → 这台电脑上能打开的"""
        return p


# ===================================================================== 本机（没设置订单跟踪文件夹的电脑，和第一期一样）
class LocalNotes(_Base):
    where = "这台电脑"

    def __init__(self, edits_path=None, manual_path=None, links_path=None, me="?"):
        super().__init__()
        self.paths = (edits_path, manual_path, links_path)
        self.me = me or "?"

    def reload(self):
        import bms_split as B
        ep, mp, lp = self.paths
        self.edits = B.load_edits(ep) if ep else {}
        self.manual = B.load_manual(mp) if mp else {"uploads": [], "plans": {}, "stores": {}}
        self.links = B.load_links(lp) if lp else {"yes": {}, "no": {}}
        return self

    def changed(self):
        return False

    def _do(self, evs):
        import bms_split as B
        for e in evs:
            e.setdefault("t", _now())
            e.setdefault("by", self.me)
            apply_event(e, self.edits, self.manual, self.links, self.scan)
        ep, mp, lp = self.paths
        kinds = {e["e"] for e in evs}
        if ep and kinds & {"edit", "clear"}:
            B.save_edits(self.edits, ep)
        if mp and kinds & {"upload", "remove", "plan", "stores"}:
            B.save_manual(self.manual, mp)
        if lp and kinds & {"link", "unlink"}:
            B.save_links(self.links, lp)


# ===================================================================== 共享（同步文件夹）
class SharedNotes(_Base):
    shared = True

    def __init__(self, folder, me="?", host=None):
        super().__init__()
        self.folder = folder
        self.me = me or "?"
        host = host or os.environ.get("COMPUTERNAME") or socket.gethostname()
        self.file = os.path.join(folder, f"{PREFIX}{_safe(host)}_{_safe(self.me)}.jsonl")
        self.where = "同步文件夹（同事电脑都看得到）"
        self._sig = None

    def _files(self):
        try:
            return sorted(os.path.join(self.folder, f) for f in os.listdir(self.folder)
                          if f.startswith(PREFIX) and f.endswith(".jsonl"))
        except OSError:
            return []

    def signature(self):
        out = []
        for p in self._files():
            try:
                st = os.stat(p)
                out.append((os.path.basename(p), st.st_size, st.st_mtime_ns))
            except OSError:
                pass
        return tuple(out)

    def changed(self):
        return self.signature() != self._sig

    def events(self):
        evs = []
        for p in self._files():
            try:
                with open(p, encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            e = json.loads(line)
                        except ValueError:
                            continue                     # 同步到一半的最后一行：下次再读
                        if isinstance(e, dict) and e.get("e") and e.get("t"):
                            evs.append(e)
            except OSError:
                continue
        return sorted(evs, key=lambda e: str(e["t"]))

    def reload(self):
        sig = self.signature()
        self.edits, self.manual, self.links = empty()
        self.scan = empty_scan()
        for e in self.events():
            try:
                apply_event(e, self.edits, self.manual, self.links, self.scan)
            except (KeyError, TypeError, ValueError):
                continue                                 # 坏的一行不影响别的
        self._sig = sig
        return self

    def _do(self, evs):
        os.makedirs(self.folder, exist_ok=True)
        t = _now()
        for e in evs:
            e["t"], e["by"] = t, self.me
        with open(self.file, "a", encoding="utf-8", newline="") as f:
            for e in evs:
                f.write(json.dumps(e, ensure_ascii=False, default=str) + "\n")
        for e in evs:
            apply_event(e, self.edits, self.manual, self.links, self.scan)
        self._sig = self.signature()

    # ---- 文件 ----
    def _keep(self, path, tid):
        """不在同步文件夹里的文件复制一份到 files\\（别的电脑才打得开）→ 记 files/名字；在同步文件夹里的记原路径"""
        if not path or in_sync(path) or not os.path.isfile(path):
            return path
        d = os.path.join(self.folder, FILES)
        os.makedirs(d, exist_ok=True)
        name = f"{_safe(str(tid).replace(':', '-'))}_{datetime.now():%y%m%d%H%M%S}_{os.path.basename(path)}"
        shutil.copy2(path, os.path.join(d, name))
        return FILES + "/" + name

    def path(self, p):
        if not p:
            return p
        if str(p).startswith(FILES + "/"):
            return os.path.join(self.folder, FILES, str(p)[len(FILES) + 1:])
        try:
            import sync_paths
            return sync_paths.local_path(p)
        except Exception:                                # noqa: BLE001
            return p

    # ---- 以前本机记的搬过来（每台电脑一次）----
    def import_local(self, edits, manual, links, marker=None):
        """→ 搬了几条（三份加起来）；搬过了（有标记）/ 本机没有记录 → 0"""
        if marker and os.path.exists(marker):
            return 0
        n = sum(len(v) for v in (edits or {}).values()) + len((manual or {}).get("uploads") or ()) + \
            len((manual or {}).get("plans") or {}) + len((manual or {}).get("stores") or {}) + \
            len((links or {}).get("yes") or {}) + len((links or {}).get("no") or {})
        if n:
            m = dict(manual or {})
            m["uploads"] = [dict(u, receipt=self._keep(u.get("receipt"), u.get("id")), plan=self._keep(u.get("plan"), u.get("id")))
                            for u in m.get("uploads") or ()]
            m["plans"] = {k: self._keep(p, k) for k, p in (m.get("plans") or {}).items()}
            self._do([{"e": "import", "edits": edits or {}, "manual": m, "links": links or {}}])
        if marker:
            os.makedirs(os.path.dirname(marker), exist_ok=True)
            with open(marker, "w", encoding="utf-8", newline="") as f:
                f.write(f"{_now()} {n}\n")
        return n


def in_sync(path):
    """路径在同步文件夹里（有「2 Griglia per gli ordini」/「Ordine DETERSIVI」这一层）"""
    import sync_paths
    low = [x.casefold() for x in re.split(r"[\\/]+", str(path or "")) if x]
    return any(n.casefold() in low for n in sync_paths.TOP_NAMES)


def folder_of(settings):
    """共享记录放哪：订单跟踪文件夹\\Distribuzione BMS (programma)；没设置 / 打不开 → None（记在本机）"""
    f = ((settings or {}).get("tracking") or {}).get("folder") or ""
    return os.path.join(f, DIR) if f and os.path.isdir(f) else None


def marker_path():
    from settings import app_dir
    return os.path.join(app_dir(), "cache", "bms_split_shared.done")
