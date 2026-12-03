"""
一次性摸底（2026-12-03 用户：BMS 分货想把电子发票关联进来，先查邮箱里是不是都能收到对应的电子发票）。
只读：数据库只查、邮箱用 EXAMINE + BODY.PEEK（不改已读、不删不挪不发），只读少量 XML 附件到内存。
在发布 / 开发文件夹里运行：python tools/einvoice_survey.py [天数=90]；结果打印出来，另存 %TEMP%/einvoice_survey.json
"""
import json
import os
import re
import sys
import tempfile
from collections import Counter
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
INV_WORDS = re.compile(r"fattur|invoice|ft\.?\s*n|documento|sdi|fe_|cortesia", re.I)
SDI_NAME = re.compile(r"^IT\d{11}_\w+\.(xml|xml\.p7m)$", re.I)


def norm_inv(s):
    """发票号 → 只留数字和字母，去掉前面的 0（6417 / 0006417 / FT 6417/2025 都能对上 6417）"""
    s = str(s or "").upper()
    return [t.lstrip("0") for t in re.findall(r"[A-Z]*\d+", s) if t.lstrip("0")]


def main():
    st = load_settings()
    today = date.today()
    since = today - timedelta(days=DAYS)
    db = R.make_db(st.get("db") or None)
    arrivals = B.query_arrivals(db, since)
    print(f"BMS 入库单（{DAYS} 天）：{len(arrivals)} 张，有发票号的 {sum(1 for a in arrivals if a['invoice'])} 张")

    mails, errs = [], []
    for acc in MC.accounts(st):
        conn = None
        try:
            conn = MC.connect(acc, C.mail_password(acc["address"]))
            for raw, shown, flags in MC.folders(conn):
                if "\\noselect" in flags or re.search(r"trash|cestino|垃圾|已删除|spam|junk|draft|草稿", shown, re.I):
                    continue
                try:
                    got = MC.fetch_headers(conn, raw, since - timedelta(days=10))
                except Exception as e:
                    errs.append(f"{acc['address']} {shown}: {e}")
                    continue
                for r in got:
                    r["mailbox"], r["folder"], r["folder_raw"] = acc["address"], shown, raw
                mails.extend(got)
        except Exception as e:
            errs.append(f"{acc['address']}: {e}")
        finally:
            if conn is not None:
                MC.close(conn)
    print(f"邮件：{len(mails)} 封（{len({m['mailbox'] for m in mails})} 个邮箱）；出错：{errs[:5]}")

    def is_inv(m):
        names = " ".join(m.get("attachments") or [])
        return bool(INV_WORDS.search(m.get("subject") or "") or INV_WORDS.search(names) or
                    any(SDI_NAME.match(n) for n in m.get("attachments") or []))
    inv_mails = [m for m in mails if is_inv(m)]
    ext = Counter()
    for m in inv_mails:
        for n in m.get("attachments") or []:
            ext[("SDI-XML" if SDI_NAME.match(n) else n.lower().rsplit(".", 1)[-1][:8])] += 1
    print(f"像发票的邮件：{len(inv_mails)} 封；附件类型：{dict(ext.most_common(8))}")
    print("发得最多的发件人：", Counter(m["from"] for m in inv_mails).most_common(12))

    rows, by_kind = [], Counter()
    for a in sorted(arrivals, key=lambda a: a["date"]):
        keys = set(norm_inv(a["invoice"]))
        words = REC.name_words(a["supplier"])
        hit_num, hit_sup = [], []
        for m in mails:
            if not m.get("date"):
                continue
            dd = (m["date"].date() - a["date"]).days
            if dd < -45 or dd > 30:
                continue
            text = (m.get("subject") or "") + " " + " ".join(m.get("attachments") or [])
            toks = set(norm_inv(text))
            if keys and keys & toks and (len(max(keys, key=len)) >= 3):
                hit_num.append(m)
            elif words and REC.supplier_score(a["supplier"], REC.name_words((m.get("from_name") or "") + " " + m["from"] + " " + (m.get("subject") or ""))) >= 0.8 and is_inv(m):
                hit_sup.append(m)
        kind = "发票号对上" if hit_num else "只有供应商的发票邮件" if hit_sup else "没找到"
        by_kind[kind] += 1
        m = (hit_num or hit_sup or [None])[0]
        rows.append({"date": str(a["date"]), "supplier": a["supplier"], "invoice": a["invoice"], "lines": len(a["lines"]),
                     "pcs": sum(x["qty"] for x in a["lines"]), "kind": kind,
                     "mail": m and {"date": str(m["date"])[:10], "from": m["from"], "subject": m["subject"][:90],
                                    "folder": m["folder"], "mailbox": m["mailbox"], "att": m.get("attachments")[:4],
                                    "uid": m["uid"], "folder_raw": m["folder_raw"], "parts": m.get("parts")}})
    print("\n对得上的情况：", dict(by_kind))
    for r in rows:
        m = r["mail"] or {}
        print(f"{r['date']} | {r['supplier'][:22]:22} | 发票 {r['invoice'][:14]:14} | {r['pcs']:>5} 件 | {r['kind']}"
              + (f" | {m.get('date')} {m.get('from')} | {m.get('subject', '')[:50]} | {m.get('att')}" if m else ""))

    # 抽几个 XML 看能不能读出商品行和数量（只读到内存，不存盘）
    sample = [r for r in rows if r["mail"] and any(p[1].lower().endswith((".xml", ".p7m")) for p in r["mail"]["parts"] or [])][:6]
    print(f"\n抽 {len(sample)} 张 XML 发票核对数量：")
    accs = {a["address"]: a for a in MC.accounts(st)}
    for r in sample:
        m = r["mail"]
        p = next(p for p in m["parts"] if p[1].lower().endswith((".xml", ".p7m")))
        conn = None
        try:
            conn = MC.connect(accs[m["mailbox"]], C.mail_password(m["mailbox"]))
            data = MC.fetch_part(conn, m["folder_raw"], m["uid"], p[0], p[2])
            if p[1].lower().endswith(".p7m"):
                i, j = data.find(b"<?xml"), data.rfind(b"Body>")
                data = data[i:j + 5] if i >= 0 else data
            txt = data.decode("utf-8", "replace")
            num = re.findall(r"<Numero>([^<]+)</Numero>", txt)
            qty = [float(q) for q in re.findall(r"<Quantita>([^<]+)</Quantita>", txt)]
            codes = len(re.findall(r"<CodiceValore>", txt))
            print(f"  {r['supplier'][:22]} 发票 {r['invoice']} → XML 号 {num[:1]}，{len(qty)} 行，数量合计 {sum(qty):.0f}"
                  f"（入库 {r['pcs']} 件，{r['lines']} 行），带商品编码的行 {codes}")
        except Exception as e:
            print(f"  {r['supplier'][:22]} 读不了 XML：{e}")
        finally:
            if conn is not None:
                MC.close(conn)
    out = os.path.join(tempfile.gettempdir(), "einvoice_survey.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"rows": rows, "kinds": dict(by_kind), "ext": dict(ext), "errors": errs}, f, ensure_ascii=False, default=str)
    print("\n明细存在", out)


if __name__ == "__main__":
    main()
