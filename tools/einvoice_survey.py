"""
一次性摸底（2026-12-03 用户：BMS 分货想把电子发票 / DDT 关联进来，先查邮箱里是不是每张 BMS 到货都收得到）。
只读：数据库只查、邮箱用 EXAMINE + BODY.PEEK（不改已读、不删不挪不发），不下载附件。
第 2 版：DDT（送货单）也算；发票号要整段对上 + 供应商对得上 / 号够长；列出每个邮箱每个文件夹几封；找不到的按供应商汇总，
并看这家供应商这段时间有没有发过任何信。
运行：python tools/einvoice_survey.py [天数=90]；结果打印出来，另存 %TEMP%/einvoice_survey.json
"""
import json
import os
import re
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import date, timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import bms_split as B
import commands as C
import mail_client as MC
import order_record as REC
import reorder_service as R
from settings import load_settings

DAYS = int(sys.argv[1]) if len(sys.argv) > 1 else 90
INV = re.compile(r"fattur|invoice|\bft\b|\bfatt\b|fe_|cortesia|nota.?credito", re.I)
DDT = re.compile(r"\bddt\b|d\.d\.t|bolla|trasporto|packing|spedizion|delivery|lieferschein|\bbol\b|consegna|documento", re.I)
SDI_NAME = re.compile(r"^IT\d{11}_\w+\.(xml|xml\.p7m)$", re.I)
SKIP_FOLDER = re.compile(r"trash|cestino|垃圾|已删除|spam|junk|draft|草稿|bozze|deleted", re.I)
GENERIC = {"SRL", "SPA", "S", "R", "L", "P", "A", "SOC", "SOCIO", "GROUP", "ITALIA", "ITALY", "DI", "E", "C", "SAS", "SNC", "COOP",
           "UNICO", "CON", "INTERNATIONAL", "S.R.L.", "S.P.A."}


def inv_main(s):
    """发票号里最长的一段数字（6417 / 00/02617344 → 2617344 / 2026/15554A → 15554；年份 2025–2027 不算）"""
    nums = [t.lstrip("0") for t in re.findall(r"\d+", str(s or "")) if t.lstrip("0")]
    nums = [n for n in nums if not re.fullmatch(r"202[4-8]|2[4-8]", n)]
    return max(nums, key=len) if nums else ""


def tokens(text):
    return {t.lstrip("0") for t in re.findall(r"\d+", text) if t.lstrip("0")}


def sup_words(name):
    return [w for w in REC.name_words(name) if w.upper() not in GENERIC and len(w) >= 3]


def mail_text(m):
    dom = (m.get("from") or "").split("@")[-1]
    return " ".join([m.get("from_name") or "", dom.replace(".", " ").replace("-", " "), m.get("subject") or "",
                     " ".join(m.get("attachments") or [])])


def sup_hit(words, text):
    t = text.upper()
    return bool(words) and any(re.search(r"(?<![A-Z])" + re.escape(w.upper()), t) for w in words[:2])


def kind_of(m):
    text = (m.get("subject") or "") + " " + " ".join(m.get("attachments") or [])
    if any(SDI_NAME.match(n) for n in m.get("attachments") or []):
        return "SDI 电子发票"
    if INV.search(text):
        return "发票"
    if DDT.search(text):
        return "DDT"
    return ""


def main():
    st = load_settings()
    today = date.today()
    since = today - timedelta(days=DAYS)
    db = R.make_db(st.get("db") or None)
    arrivals = B.query_arrivals(db, since)
    print(f"BMS 入库单（{DAYS} 天）：{len(arrivals)} 张")

    mails, errs, per_folder = [], [], Counter()
    for acc in MC.accounts(st):
        conn = None
        try:
            conn = MC.connect(acc, C.mail_password(acc["address"]))
            for raw, shown, flags in MC.folders(conn):
                if "\\noselect" in flags or SKIP_FOLDER.search(shown):
                    continue
                try:
                    got = MC.fetch_headers(conn, raw, since - timedelta(days=30))
                except Exception as e:
                    errs.append(f"{acc['address']} {shown}: {e}")
                    continue
                for r in got:
                    r["mailbox"], r["folder"] = acc["address"], shown
                per_folder[(acc["address"], shown)] += len(got)
                mails.extend(got)
        except Exception as e:
            errs.append(f"{acc['address']}: {e}")
        finally:
            if conn is not None:
                MC.close(conn)
    mails = [m for m in mails if m.get("date")]
    print(f"邮件：{len(mails)} 封；出错：{errs[:5]}")
    print("读了哪些邮箱 / 文件夹：")
    for (a, f), n in sorted(per_folder.items()):
        print(f"  {a} · {f}：{n}")
    kinds = Counter(kind_of(m) or "其他" for m in mails)
    print("信的种类：", dict(kinds))

    rows, by_kind = [], Counter()
    for a in sorted(arrivals, key=lambda a: a["date"]):
        num = inv_main(a["invoice"])
        words = sup_words(a["supplier"])
        best, how = None, "没找到"
        cands = []
        for m in mails:
            dd = (m["date"].date() - a["date"]).days
            if dd < -25 or dd > 25:
                continue
            text = mail_text(m)
            s_ok = sup_hit(words, text)
            n_ok = bool(num) and len(num) >= 3 and num in tokens((m.get("subject") or "") + " " + " ".join(m.get("attachments") or []))
            k = kind_of(m)
            if n_ok and (s_ok or len(num) >= 5) and k:
                cands.append((0, abs(dd), m, "发票号对上 · " + k))
            elif s_ok and k:
                cands.append((1, abs(dd), m, "供应商的" + k + "（号对不上）"))
        if cands:
            cands.sort(key=lambda x: (x[0], x[1]))
            _, _, best, how = cands[0]
        else:
            any_mail = [m for m in mails if sup_hit(words, mail_text(m))]
            how = "这家这段时间有信，但没有发票 / DDT" if any_mail else "这家这段时间一封信都没有"
        by_kind[how.split(" · ")[0] if how.startswith("发票号") else how] += 1
        rows.append({"date": str(a["date"]), "supplier": a["supplier"], "invoice": a["invoice"],
                     "pcs": sum(x["qty"] for x in a["lines"]), "how": how,
                     "mail": best and {"date": str(best["date"])[:10], "from": best["from"], "mailbox": best["mailbox"],
                                       "folder": best["folder"], "subject": (best.get("subject") or "")[:80],
                                       "att": (best.get("attachments") or [])[:3]}})
    print("\n覆盖：", dict(by_kind))
    for r in rows:
        m = r["mail"] or {}
        print(f"{r['date']} | {r['supplier'][:22]:22} | 发票 {r['invoice'][:14]:14} | {r['how']}"
              + (f" | {m.get('date')} {m.get('from')} ({m.get('mailbox')}/{m.get('folder')}) | {m.get('subject', '')[:45]} | {m.get('att')}" if m else ""))
    miss = defaultdict(list)
    for r in rows:
        if not r["mail"]:
            miss[r["supplier"]].append(r["invoice"])
    print("\n找不到的供应商：")
    for s, invs in sorted(miss.items(), key=lambda x: -len(x[1])):
        print(f"  {s}：{len(invs)} 张（{', '.join(invs[:4])}）")
    out = os.path.join(tempfile.gettempdir(), "einvoice_survey.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"rows": rows, "cover": dict(by_kind), "folders": {f"{a}|{b}": n for (a, b), n in per_folder.items()},
                   "errors": errs}, f, ensure_ascii=False, default=str)
    print("\n明细存在", out)


if __name__ == "__main__":
    main()
