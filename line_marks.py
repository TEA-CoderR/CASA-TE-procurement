"""
订货明细的颜色标记（2026-12-10 用户：「右键单元格可以像 Excel 一样变颜色，有问题或者你拿不准的地方可以标出颜色给我看，然后可以按颜色筛选和排序」）。

一行（供应商 × 门店 × 商品）一个颜色：可以标整行，也可以只标几格（列号是订货明细的字段号，不是显示位置）；
可以带一句备注（鼠标停在格子上看，AI 标的写为什么拿不准）。记在设置里这一页的 color_marks（每台电脑自己的，不同步给同事），
60 天以后自动清掉。不依赖界面：订货明细窗口、MCP 工具都用这里的函数。
"""
from datetime import date, timedelta

# (颜色键, 名字, 填充 RGB)：顺序就是按颜色排序的顺序
COLORS = (("red", "红色", (220, 38, 38)), ("orange", "橙色", (234, 88, 12)), ("yellow", "黄色", (202, 138, 4)),
          ("green", "绿色", (22, 163, 74)), ("blue", "蓝色", (37, 99, 235)), ("purple", "紫色", (147, 51, 234)))
NAMES = {k: n for k, n, _rgb in COLORS}
RGB = {k: rgb for k, _n, rgb in COLORS}
RANK = {k: i for i, (k, _n, _rgb) in enumerate(COLORS)}
ALIASES = {n: k for k, n, _rgb in COLORS} | {n[0]: k for k, n, _rgb in COLORS}
KEEP_DAYS = 60
CFG = "color_marks"


def color_key(v):
    """red / 红色 / 红 → red；不认识 ValueError"""
    s = str(v or "").strip().lower()
    if s in RGB:
        return s
    k = ALIASES.get(str(v or "").strip())
    if k:
        return k
    raise ValueError(f"不认识的颜色：{v}（可以用：{'、'.join(NAMES.values())}）")


def key(supplier, store, code):
    return f"{str(supplier).strip().upper()}|{int(store)}|{str(code).strip()}"


def table(cfg):
    m = cfg.get(CFG)
    if not isinstance(m, dict):
        m = cfg[CFG] = {}
    return m


def get(cfg, k):
    m = (cfg or {}).get(CFG)
    return m.get(k) if isinstance(m, dict) else None


def put(cfg, k, color, fields=None, note=None, by=None, today=None):
    """标颜色：fields = 只标这几格（字段号）；None = 整行。同一行原来只标了几格、这次又标别的格子：合在一起（颜色用这次的）。
    返回原来的标记（撤销用）"""
    m = table(cfg)
    old = m.get(k)
    c = color_key(color)
    if fields is not None:
        fields = sorted({int(f) for f in fields})
        if old and old.get("f") is not None and old.get("c") == c:
            fields = sorted(set(old["f"]) | set(fields))
    e = {"c": c, "f": fields, "at": (today or date.today()).isoformat()}
    note = (note if note is not None else (old or {}).get("n")) or ""
    if note:
        e["n"] = str(note)[:300]
    if by:
        e["by"] = str(by)
    m[k] = e
    return dict(old) if old else None


def clear(cfg, k):
    """去掉颜色，返回原来的标记"""
    m = table(cfg)
    return m.pop(k, None)


def restore(cfg, k, old):
    if old:
        table(cfg)[k] = old
    else:
        table(cfg).pop(k, None)


def prune(cfg, today=None):
    """60 天以前标的清掉，返回清掉几个"""
    m = (cfg or {}).get(CFG)
    if not isinstance(m, dict):
        return 0
    cut = ((today or date.today()) - timedelta(days=KEEP_DAYS)).isoformat()
    old = [k for k, e in m.items() if not isinstance(e, dict) or str(e.get("at") or "") < cut]
    for k in old:
        m.pop(k, None)
    return len(old)


def label(e):
    """标记列显示的文字：「● 红色」；没标是空的"""
    return f"● {NAMES.get(e['c'], e['c'])}" if e else ""


def sort_key(e):
    """按颜色排序：红 → 紫，没标的排最后"""
    return RANK.get(e["c"], 99) if e else 99


def tip(e):
    if not e:
        return ""
    who = f"（{e['by']}，{e.get('at', '')}）" if e.get("by") else f"（{e.get('at', '')}）"
    return f"{NAMES.get(e['c'], e['c'])}{who}" + (f"\n{e['n']}" if e.get("n") else "")


def covers(e, field):
    """这一格要不要上色"""
    return bool(e) and (e.get("f") is None or int(field) in e["f"])
