"""
DETERSIVO 缺货找替代（2026-12-06 用户：「表格里面看太麻烦了，能不能直接在程序里面加这个功能，就直接把之前的缺失查找换成这个功能」）。

这周门店清单里要订、几家批发商都没有报价的商品 → 在这周报价里找最相似的商品（和 Griglia「找替代商品」同一套打分，
griglia_replace.suggest），选好以后登记替代：
  · 原商品在 Griglia 里：照「找替代商品」替换进 Griglia（commands.griglia_add_replacements：备份、逐格核对、记替代记录）；
  · 原商品不在 Griglia 里（门店清单里有、Griglia 没有）：只记替代记录（no_grid），不动 Griglia 文件。
登记过的，下次检查门店清单时自动换成替代商品去采购（griglia_replace.substitutes / apply_substitutes）。
不依赖界面：页面（deter_replace_page）、MCP（mcp_deter）都调这里 + commands。
"""
import os
from datetime import datetime

import griglia_replace as GR

# 结论：可以换（相似度 ≥ SURE）/ 要看（有相似的，但不够像）/ 找不到
OK, LOOK, NONE = "ok", "look", "none"
VERDICT_ZH = {OK: "可以换", LOOK: "要人看", NONE: "找不到"}


def _clean(v):
    try:
        from utils import clean_ean
        return clean_ean(v) or ""
    except Exception:
        return str(v or "").strip()


def _store_name(sid):
    try:
        import workspace as W
        return W.STORES.get(int(sid), str(sid))
    except (TypeError, ValueError):
        return str(sid or "")


def boxes_of(x):
    """这一行要订几箱：确定箱数；没有就用门店清单的"""
    f = x.get("fbox")
    return int(f if f is not None else (x.get("lbox") or 0) or 0)


def missing(rows):
    """
    检查清单的行里要订（箱数 > 0）、几家批发商都没报价的商品，按条码合起来：
    [{ean, name, code, in_grid, need: {门店名: 箱数}, boxes}]，箱数多的在前
    """
    out = {}
    for x in rows or []:
        if x.get("in_quote") or boxes_of(x) <= 0:
            continue
        e = _clean(x.get("ean")) or "#" + str(x.get("code") or "")
        m = out.setdefault(e, {"ean": e, "name": x.get("name") or "", "code": str(x.get("code") or ""),
                               "in_grid": x.get("in_grid"), "need": {}, "boxes": 0})
        s = _store_name(x.get("store"))
        m["need"][s] = m["need"].get(s, 0) + boxes_of(x)
        m["boxes"] += boxes_of(x)
        if x.get("in_grid"):
            m["in_grid"] = True
    return sorted(out.values(), key=lambda m: (-m["boxes"], m["name"]))


def stores_text(m):
    return " · ".join(f"{s} {n}" for s, n in sorted((m.get("need") or {}).items()))


def _grid_item(grid, m):
    """原商品在 Griglia 里的那一行（按条码，或按我们的编号）：(Griglia 条码, 那一行) 或 (None, None)"""
    if not grid:
        return None, None
    items, struck = grid.get("items") or {}, grid.get("struck") or {}
    e = m["ean"]
    if e not in items and e not in struck:
        e = (grid.get("by_code") or {}).get(m.get("code") or "") or e
    if e in items:
        return e, items[e]
    if e in struck:
        return e, dict(struck[e], struck=True)
    return None, None


def find(rows, grid, quotes, fresh=None):
    """
    缺货的商品 → 每个最多 TOP 个替代候选（和 Griglia「找替代商品」一样的打分）。
    返回 [{"old": 原商品, "cands": [候选], "verdict": ok/look/none}]；原商品带 need（门店要几箱）/ boxes / in_grid（Griglia 里那一行的
    row、价格等也带上，替换进 Griglia 要用）、list_ean（门店清单里的条码，和 Griglia 的不一样时登记两个）。
    候选的 in_grid = 新商品 Griglia 里已经有
    """
    real = (grid or {}).get("items") or {}
    items = {}
    for m in missing(rows):
        if m["ean"].startswith("#"):
            continue                                       # 没有条码：找不了
        ge, gi = _grid_item(grid, m)
        old = dict(gi or {})
        old.update(ean=ge or m["ean"], name=m["name"] or old.get("name") or "", need=m["need"], boxes=m["boxes"],
                   code=m["code"] or old.get("code") or "", in_grid=bool(gi), list_ean=m["ean"])
        items[old["ean"]] = old
    pg = {"items": items, "struck": (grid or {}).get("struck") or {}}
    sugg = GR.suggest(pg, quotes or {}, fresh=fresh)
    for r in sugg:
        name = r["old"].get("name") or ""
        for c in r["cands"]:
            c["in_grid"] = c["ean"] in real
            c["size_ok"], c["size_why"] = GR.size_check(name, c["name"])
        # 默认选的：相似度够、规格也对得上的排第一（2026-12-06 用户：400 g 换 2000 g 完全不行）
        good = [c for c in r["cands"] if sure(name, c, r["old"].get("brand"))]
        if good and r["cands"][0] is not good[0]:
            r["cands"] = good[:1] + [c for c in r["cands"] if c is not good[0]]
        r["verdict"] = verdict(r)
    sugg.sort(key=lambda r: ({OK: 0, LOOK: 1, NONE: 2}[r["verdict"]], -r["old"]["boxes"], r["old"].get("name") or ""))
    return sugg


def sure(old_name, c, brand=None):
    """
    这个候选能不能直接换（2026-12-06 用户：只要非常明确的）：相似度 ≥ 80%，
    规格对得上（几个装一样、同一种单位相差不超过 25%），品牌一样，名字里的编号（染发 4.54 / 8.01、型号）不冲突
    """
    if not c or c["score"] < GR.SURE:
        return False
    ok = c.get("size_ok")
    if ok is None:
        ok = GR.size_check(old_name, c["name"])[0]
    if not ok or not GR.same_brand(old_name, c["name"], brand):
        return False
    ca, cb = GR.codes(old_name), GR.codes(c["name"])
    return not (ca and cb and not ca & cb)


def verdict(r):
    """可以换 = 第一个候选能直接换（sure）；有候选但不够明确 = 要人看；没有 = 找不到"""
    cs = r.get("cands") or []
    if not cs:
        return NONE
    return OK if sure(r["old"].get("name") or "", cs[0], r["old"].get("brand")) else LOOK


def counts(sugg):
    out = {OK: 0, LOOK: 0, NONE: 0}
    for r in sugg:
        out[r.get("verdict") or verdict(r)] += 1
    return out


def record(grid_dir, picks, by="", now=None):
    """
    原商品不在 Griglia 的替代：只记替代记录（no_grid = 新商品不用在 Griglia 里也算数），Griglia 文件不动。
    picks = [(原商品, 候选)]。返回记了几个
    """
    if not picks:
        return 0
    done = GR.load_done(grid_dir)
    at = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    for o, c in picks:
        rec = {"new": c["ean"], "name": c["name"], "old_name": o.get("name") or "", "at": at, "by": by,
               "no_grid": True, "via": "deter", "size": GR.change(o.get("name") or "", c["name"])[0],
               "best": c.get("best"), "best_sup": c.get("best_sup"), "score": c.get("score"), "pack": c.get("pack")}
        done[o["ean"]] = rec
    GR.save_done(grid_dir, done)
    return len(picks)


def alias(grid_dir, written, picks, by="", now=None):
    """
    Griglia 里按编号认出来的原商品（门店清单的条码和 Griglia 的不一样）：替换进 Griglia 以后，门店清单那个条码也记一条，
    下次检查清单才换得上。written = griglia_add_replacements 的 written
    """
    ok = {w[0] for w in written or []}
    extra = [(o, c) for o, c in picks if o["ean"] in ok and o.get("list_ean") and o["list_ean"] != o["ean"]]
    if not extra:
        return 0
    done = GR.load_done(grid_dir)
    at = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    for o, c in extra:
        done[o["list_ean"]] = {"new": c["ean"], "name": c["name"], "old_name": o.get("name") or "", "at": at, "by": by,
                               "via": "deter", "same_as": o["ean"]}
    GR.save_done(grid_dir, done)
    return len(extra)


def split(picks):
    """[(原商品, 候选)] → (原商品在 Griglia 里的, 不在的)"""
    return [p for p in picks if p[0].get("in_grid")], [p for p in picks if not p[0].get("in_grid")]


def grid_dir_of(grid, root=None):
    """替代记录放哪：Griglia 所在的「0 Griglia」；没有 Griglia 就放工作文件夹的「0 Griglia」"""
    if grid and grid.get("path"):
        return os.path.dirname(grid["path"])
    import griglia as G
    d = G.grid_dir(root or "")
    os.makedirs(d, exist_ok=True)
    return d
