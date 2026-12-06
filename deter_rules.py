# -*- coding: utf-8 -*-
"""
DETERSIVO 采购规则（AI 和用户一起采购时，用户教的规律记在这里，以后每次审核都用）。
2026-12-05 用户：「前期肯定需要我跟你一起采购，告诉你要注意哪些问题，比如库存是错误的，或者哪些是在促销当中，
然后起订量是每个供应商每家店单独算的，因为都是直送门店的订单」。

不依赖界面。文件：真的 DETERSIVO 工作文件夹\\_AI采购规则.json（同步文件夹，几台电脑 / 几个 AI 都看同一份；演练也读写这一份）
  {"version": 1, "rules": [{"id": 3, "text": "用户的原话 / 说明", "store": 4 或 null, "code": "商品编号" 或 null, "ean": 条码 或 null,
     "name_has": ["品名里包含的字"...], "action": 见 ACTIONS, "boxes": 固定箱数, "days": 够卖天数,
     "until": "2026-12-31" 或 null（到期后不用）, "added": 时间, "by": 谁}]}

规则怎么用（propose）：只看「要人看的行」（金额异常 / 订完够卖一年以上），AI 先按规则、再按程序判断给出建议箱数 + 一句理由；
用户只改不对的，改的时候说的规律再用 add 记下来 → 下次同样的情况 AI 自己会做对。
"""
import json
import math
import os
import shutil
from datetime import date, datetime

FILE = "_AI采购规则.json"

ACTIONS = {
    "keep_list": "照门店清单订（促销 / 铺货 / 门店库存不对等）",
    "cap_days": "砍到够卖 days 天（不填 days 按等级的「可不订」天数）",
    "boxes": "固定订 boxes 箱",
    "zero": "不订",
    "note": "只是提醒（不改箱数，审核时给 AI 看）",
}

# 程序本来就这样做的规矩（不用写进文件，审核时一起给 AI 看）
BUILTIN_NOTES = [
    "起订量按「每家门店 × 每个供应商」单独算：DETERSIVO 的订单都是批发商直送门店，五家店不能合起来凑起订量（程序比价时就是一家店一家店算的）。",
    "比价分配里不能有没达起订量的供应商（2026-12-06 用户：「没达到起订量送不了货」）：程序推荐方案时先排除有没达标供应商的方案，"
    "设好的方案都不行就自动再排除没达标的供应商重算（买不到的商品记为缺失）。结果里还有「没达起订量」的门店，一定先告诉用户、不能发那家的订单。",
]


def path_for(root):
    return os.path.join(root, FILE) if root else ""


def load(root):
    p = path_for(root)
    if not p or not os.path.isfile(p):
        return {"version": 1, "rules": []}
    with open(p, encoding="utf-8") as f:
        d = json.load(f)
    d.setdefault("rules", [])
    return d


def _save(root, d):
    p = path_for(root)
    if not p:
        raise RuntimeError("找不到 DETERSIVO 工作文件夹，规则没地方存")
    if os.path.isfile(p):
        shutil.copy2(p, p + ".bak")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def _today(today=None):
    return today or date.today()


def active(rules, today=None):
    t = _today(today).isoformat()
    return [r for r in rules if not r.get("until") or str(r["until"])[:10] >= t]


def clean(rule):
    """检查、整理一条新规则 → 规则（不合格抛 ValueError）"""
    r = {k: rule.get(k) for k in ("text", "store", "code", "ean", "name_has", "action", "boxes", "days", "until")}
    r["text"] = str(r.get("text") or "").strip()
    if not r["text"]:
        raise ValueError("规则要写清楚是什么（text，用用户的原话）")
    act = r.get("action") or "note"
    if act not in ACTIONS:
        raise ValueError(f"action 只能是：{', '.join(ACTIONS)}")
    r["action"] = act
    if act == "boxes":
        if r.get("boxes") in (None, ""):
            raise ValueError("action = boxes 要写 boxes（几箱）")
        r["boxes"] = int(r["boxes"])
    if r.get("days") not in (None, ""):
        r["days"] = float(r["days"])
    if r.get("store") not in (None, ""):
        r["store"] = int(r["store"])
    nh = r.get("name_has")
    if isinstance(nh, str):
        nh = [nh]
    r["name_has"] = [str(s).strip() for s in (nh or []) if str(s).strip()] or None
    if r.get("until"):
        datetime.strptime(str(r["until"])[:10], "%Y-%m-%d")
        r["until"] = str(r["until"])[:10]
    if act != "note" and not (r.get("code") or r.get("ean") or r.get("name_has") or r.get("store")):
        raise ValueError("会改箱数的规则要说清楚管哪些商品（code / ean / name_has / store），不能管全部商品")
    return {k: v for k, v in r.items() if v not in (None, "", [])}


def add(root, rule, by=""):
    d = load(root)
    r = clean(rule)
    r["id"] = max([int(x.get("id") or 0) for x in d["rules"]] + [0]) + 1
    r["added"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    if by:
        r["by"] = by
    d["rules"].append(r)
    _save(root, d)
    return r


def remove(root, rid):
    d = load(root)
    keep = [r for r in d["rules"] if int(r.get("id") or 0) != int(rid)]
    if len(keep) == len(d["rules"]):
        raise KeyError(f"没有第 {rid} 条规则")
    gone = [r for r in d["rules"] if int(r.get("id") or 0) == int(rid)][0]
    d["rules"] = keep
    _save(root, d)
    return gone


def describe(r):
    who = []
    if r.get("store"):
        who.append(f"门店 {r['store']}")
    if r.get("code"):
        who.append(f"编号 {r['code']}")
    if r.get("ean"):
        who.append(f"条码 {r['ean']}")
    if r.get("name_has"):
        who.append("品名含「" + "／".join(r["name_has"]) + "」")
    act = ACTIONS.get(r.get("action"), r.get("action"))
    if r.get("action") == "boxes":
        act = f"固定订 {r.get('boxes')} 箱"
    elif r.get("action") == "cap_days" and r.get("days"):
        act = f"砍到够卖 {r['days']:g} 天"
    s = f"#{r.get('id')} {r.get('text')}（{' · '.join(who) or '所有商品'} → {act}"
    if r.get("until"):
        s += f"，到 {r['until']}"
    return s + "）"


# ============================================================================ 对一行用规则
def _spec(r):
    """越具体越先用：指定商品 + 门店 > 指定商品 > 品名关键字 + 门店 > 品名关键字 > 只有门店"""
    item = 2 if (r.get("code") or r.get("ean")) else (1 if r.get("name_has") else 0)
    return item * 2 + (1 if r.get("store") else 0)


def matches(r, x):
    if r.get("store") and int(r["store"]) != int(x.get("store") or 0):
        return False
    if r.get("code") and str(r["code"]).strip() != str(x.get("code") or "").strip():
        return False
    if r.get("ean"):
        eans = {str(x.get("ean") or "").strip(), str(((x.get("repl") or {}).get("old_ean")) or "").strip()}
        if str(r["ean"]).strip() not in eans:
            return False
    if r.get("name_has"):
        n = str(x.get("name") or "").lower()
        if not all(k.lower() in n for k in r["name_has"]):
            return False
    return True


def rule_for(rules, x, today=None):
    """这一行要用的规则（会改箱数的里最具体的一条）+ 提醒类的规则"""
    hit = [r for r in active(rules, today) if matches(r, x)]
    box = sorted([r for r in hit if r.get("action") != "note"], key=_spec, reverse=True)
    notes = [r for r in hit if r.get("action") == "note" and (r.get("code") or r.get("ean") or r.get("name_has") or r.get("store"))]
    return (box[0] if box else None), notes


def _daily(x):
    d = x.get("daily0") if x.get("daily0") is not None else x.get("daily")
    d = float(d or 0)
    if x.get("censored"):
        d = max(d, float(x.get("long_daily") or 0))
    return d


def boxes_for_days(x, days):
    """够卖 days 天要几箱（扣掉现在的库存和在途；不够一箱也算 0）"""
    import check_rules as CR
    pk = CR._pk(x)
    d = _daily(x)
    if pk <= 0:
        return None
    if d <= 0:
        return 0
    need = days * d - max(0.0, float(x.get("inv0") or 0)) - float(x.get("transit_pcs") or 0)
    return max(0, int(math.ceil(need / pk - 1e-9)))


def _fmt_days(v):
    if v is None:
        return "—"
    if v == float("inf"):
        return "没有销量"
    return f"{v:,.0f} 天"


def propose(x, amount, days, rules, today=None, review_cfg=None):
    """
    一行「要人看的」→ {"boxes": 建议箱数, "reason": 一句理由, "by": "规则 #n" / "程序判断"}
    days = 照现在的箱数到货后够卖几天（deter_flow.arrive_days）
    """
    import check_rules as CR
    cur = int(x.get("fbox") or 0)
    lbox = int(x.get("lbox") or 0)
    r, notes = rule_for(rules, x, today)
    tail = ("；另外记着：" + "；".join(n.get("text") for n in notes)) if notes else ""
    if r:
        act = r["action"]
        if act == "keep_list":
            b = lbox
        elif act == "zero":
            b = 0
        elif act == "boxes":
            b = int(r.get("boxes") or 0)
        else:   # cap_days
            dd = r.get("days") or CR.review_days_for(CR.review_rules(review_cfg), x.get("tier"))[1]
            b = boxes_for_days(x, dd)
            b = cur if b is None else min(cur, b)
        return {"boxes": b, "reason": f"按你定的规则：{r.get('text')}{tail}", "by": f"规则 #{r.get('id')}"}

    inv = float(x.get("inv0") or 0)
    d = _daily(x)
    month = d * 30
    why = CR.store_reason(x)
    if x.get("stock_report"):
        return {"boxes": cur, "reason": f"门店报了库存不对（{x.get('stock_report')}），库存数不可信，照现在的箱数{tail}", "by": "程序判断"}
    if why:
        return {"boxes": cur, "reason": f"门店写了原因：{why}，照门店要的订{tail}", "by": "程序判断"}
    if days is not None and days != float("inf") and days > 365 and d > 0:
        free_d = CR.review_days_for(CR.review_rules(review_cfg), x.get("tier"))[1]
        b = boxes_for_days(x, free_d)
        b = cur if b is None else min(cur, b)
        extra = "，标了「新品保护」但店里已经有货、一直卖得慢" if x.get("protect") == "new" and inv > 0 else ""
        return {"boxes": b, "reason": f"店里有 {inv:g} 件、月销 {month:.1f} 件，照 {cur} 箱订完够卖 {_fmt_days(days)}{extra}；"
                                      f"建议 {b} 箱（够卖约 {free_d:g} 天）。如果是促销 / 铺货 / 库存不对请告诉我{tail}",
                "by": "程序判断"}
    return {"boxes": cur, "reason": f"金额大但正常：月销 {month:.1f} 件，订完够卖 {_fmt_days(days)}{tail}", "by": "程序判断"}
