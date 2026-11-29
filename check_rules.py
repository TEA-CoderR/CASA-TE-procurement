"""
检查门店订货清单的业务规则（不依赖界面）：建议箱数（init_boxes）、断货补算、虚库存、少订上限、
问题分类（_problem / _situation）、门店报告（write_problem_report）。
2026-11-06 第 0 阶段从 order_check.py 原样搬过来（order_check 照旧能用这些名字），命令行 / 以后的服务器也用。
"""
import math
from datetime import datetime

from i18n import tr
import reorder_service as R
import volantino_plan as VP


def list_boxes(x, pk=None):
    """门店清单要几箱（按审核用的箱）。扫码枪清单写了门店看到的箱规（list_pack）、和审核的箱规不一样时
    按件数换算（门店点 2 箱 × 56 = 112 件 = 112 箱 × 1）；手做的清单照旧 = 清单上的数（门店的箱就是审核的箱，
    2026-11-22 VIT BOBINA DOPPIA 60 箱不能按数据库 56 件折成 3360 件）"""
    pk = _pk(x) if pk is None else pk
    lp = float(x.get("list_pack") or 0)
    if lp > 0 and pk > 0 and abs(lp - pk) > 1e-9:
        return int(math.ceil(float(x.get("file_pcs") or 0) / pk - 1e-9))
    return int(math.ceil(float(x.get("file_qty") or 0) - 1e-9))


def _pk(x):
    try:
        v = float(x.get("pack") or 0)
    except (TypeError, ValueError):
        return 0.0
    return v if v == v and v > 0 else 0.0


def PROB_KINDS_TIPS():
    """待核对窗口的标签页（顺序 = 显示顺序）和鼠标提示"""
    return (("noquote", tr("在我们的 Griglia 里，但这周几家批发商的报价里都没有：比价时会缺失。可能批发商不做了、断货，或者要向别处订")),
            ("nogrid_noq", tr("非 Griglia 商品（多半是门店发来的别的区域的商品），批发商报价里也没有：比价时会缺失")),
            ("nogrid", tr("非 Griglia 商品（多半是门店发来的别的区域的商品），但批发商有报价：比价能分出去，要不要订你决定")))


def _prob_title(kind, n, has_grid=True):
    """标签页名字：短、一眼看懂"""
    if kind == "noquote":
        return tr("Griglia 商品 · 批发商都没有（{0}）", n) if has_grid else tr("批发商都没有（{0}）", n)
    return tr("非 Griglia 商品（{0}）", n)


def _issue(x):
    """系统算不了的原因（待核对窗口「备注」列）：nodb 数据库里没有 / nopack 不知道每箱几件；能算返回 None。
    这两种都说明哪家批发商报价里都没有（报价里有就会补上箱规），所以归在「批发商都没有」的页里"""
    if not x.get("in_db", True):
        if not (x.get("quote_sup") and _pk(x) > 0):
            return "nodb"
    elif _pk(x) <= 0:
        return "nopack"
    return None


def _situation(x):
    """「情况」列：待核对的商品属于哪一类（和待核对窗口的页一样）；正常的空着"""
    if x.get("repl"):
        return tr("停售 · 已换成替代商品")
    k = _problem(x)
    if k == "noquote":
        return tr("Griglia 商品 · 批发商都没有") if x.get("in_grid") else tr("批发商都没有")
    return {"nogrid_noq": tr("非 Griglia 商品 · 批发商都没有"), "nogrid": tr("非 Griglia 商品 · 批发商有")}.get(k, "")


def _edited(x):
    """手动改过确定箱数：和系统建议比（系统算不了的和门店清单比）"""
    base = x.get("sbox") if x.get("sbox") is not None else x.get("lbox")
    return base is not None and x.get("fbox") is not None and x["fbox"] != base


def _issue_text(x):
    return {"nodb": tr("数据库没有"), "nopack": tr("没有箱规")}.get(_issue(x), "")


def _problem(x):
    """
    要单独核对的商品（不在主表格，在「⚠ 待核对」窗口）：按「在不在 Griglia × 批发商有没有」分三页，每个商品只在一页。
    数据库没有 / 没有箱规的（_issue）一定是批发商都没有的，放进对应的「批发商都没有」页，备注列写原因（用户 2026-11-01）。
    数据库没有但报价里找得到的（补上了箱规、件价）留在主表格。其他返回 None
    """
    no_q = x.get("in_quote") is False or _issue(x) is not None
    if x.get("in_grid") is False:                     # 不在 Griglia：多半是门店没注意发来的别的区域的商品
        return "nogrid_noq" if no_q else "nogrid"
    if no_q:
        return "noquote"                              # 在 Griglia（或没放 Griglia）、几家批发商报价里都没有：比价时会成为缺失
    return None


# 待核对窗口的标签页（2026-11-01 用户：两个「非 Griglia」页合成一页，单独一列「批发商」体现区别）
def PROB_TABS():
    return (("noquote", tr("在我们的 Griglia 里，但这周几家批发商的报价里都没有：比价时会缺失。可能批发商不做了、断货，或者要向别处订")),
            ("nogrid", tr("非 Griglia 商品（多半是门店发来的别的区域的商品）：「批发商」列 = 这周报价里有没有。有的比价能分出去，要不要订你决定；都没有的比价时会缺失")))


def _tab_of(kind):
    """_problem 的细分 → 待核对窗口的哪一页"""
    return "nogrid" if kind in ("nogrid", "nogrid_noq") else kind


def _report_rows(rows, store):
    """发给门店的报告里这家店的商品：(① Griglia 商品停售, ② 非 Griglia 商品)。
    ① 用户 2026-11-01 又要回来、放在最上面；2026-11-11 起换成了替代商品的（x["repl"]）也在这里、排前面（右边写替代商品），
       没找到替代商品的（这周批发商都没有）排后面、右边标红；
    ② 批发商有货的排前面，再按品牌供应商有没有、名称"""
    mine = [x for x in rows if x.get("store") == store]
    a = sorted((x for x in mine if x.get("repl") or _problem(x) == "noquote"),
               key=lambda y: (not y.get("repl"), str((y.get("repl") or {}).get("old_name") or y.get("name") or "").lower()))
    b = sorted((x for x in mine if not x.get("repl") and _tab_of(_problem(x)) == "nogrid"),
               key=lambda y: (_problem(y) == "nogrid_noq", not y.get("brand"), str(y.get("name") or "").lower()))
    return a, b


def report_name(store, when=None):
    """发给门店的报告文件名（意大利文）：Articoli_da_verificare_FOIANO_0111.xlsx；store = None：五家店合成一个
    Articoli_da_verificare_0111.xlsx"""
    if store is None:
        return f"Articoli_da_verificare_{(when or datetime.now()):%d%m}.xlsx"
    return f"Articoli_da_verificare_{R.STORES.get(store, store)}_{(when or datetime.now()):%d%m}.xlsx"


def _advice(x):
    """门店报告「Consiglio」列：(文字, 颜色)。品牌供应商有 → 建议直接向它订（用户 2026-11-01）"""
    if x.get("brand"):
        return f"Ordinare direttamente da {x['brand']}", "GREEN"
    if _problem(x) != "nogrid_noq":
        return "Sconsigliato: articolo fuori Griglia", "AMBER"
    return "Non disponibile: non ordinare", "RED"


def _moq_it(m):
    """起订量写成意大利文（门店报告用）：「10 colli / € 300」；没有起订量 —"""
    m = m or {}
    parts = []
    if m.get("colli"):
        parts.append(f"{float(m['colli']):g} colli")
    if m.get("amount"):
        parts.append(f"€ {float(m['amount']):,.0f}".replace(",", "."))
    if m.get("pallets"):
        parts.append(f"{float(m['pallets']):g} bancali")
    if m.get("multiple"):
        parts.append(f"multipli di {float(m['multiple']):g} colli")
    return " / ".join(parts) or "—"


def direct_summary(xs):
    """
    门店报告右边的统计（2026-11-11 用户）：清单里非 Griglia、品牌供应商（直厂）SCHEDA 里有的商品，按直厂汇总
    → [{"sup", "sku", "colli", "amount", "moq", "moq_text", "ok": True / False / None（按板没填每板几箱，要人看）, "short"}]，
    够起订量的在前、要人看的中间、不够的最后，同一类金额多的在前。箱数 = 门店清单要的箱数；金额 = 箱数 × SCHEDA 每箱件数 × SCHEDA 件价（SCHEDA 没价格的用报价的）
    """
    import store_orders as SO
    g = {}
    for x in xs:
        sup = x.get("brand")
        if not sup:
            continue
        d = g.setdefault(sup, {"sup": sup, "sku": 0, "colli": 0, "amount": 0.0, "moq": x.get("brand_moq") or {}})
        n = int(x.get("lbox") or 0)
        pack = float(x.get("brand_pack") or 0) or _pk(x) or 1.0
        price = float(x.get("brand_price") or 0) or float(x.get("price") or 0)
        d["sku"] += 1
        d["colli"] += n
        d["amount"] += n * pack * price
    out = []
    for d in g.values():
        m = d["moq"]
        colli, amt = SO.moq_effective(m)
        d["moq_text"] = _moq_it(m)
        if colli == math.inf:
            d["ok"], d["short"] = None, ""
        else:
            miss_c = max(0.0, colli - d["colli"])
            miss_a = max(0.0, amt - d["amount"])
            d["ok"] = not (miss_c > 0 or miss_a > 0)
            d["short"] = " · ".join(([f"{miss_c:g} colli"] if miss_c > 0 else []) +
                                    ([f"€ {miss_a:,.0f}".replace(",", ".")] if miss_a > 0 else []))
        out.append(d)
    # 用户 11-11：够起订量的（Sì）在前，Da verificare 中间，No – mancano 最后；同一类金额大的在前
    out.sort(key=lambda d: ({True: 0, None: 1, False: 2}[d["ok"]], -d["amount"], d["sup"]))
    return out


def write_problem_report(rows, path, store=None, url=None, when=None, sources=None, stores=None):
    """
    发给门店的意大利文报告（2026-11-01 用户：格式漂亮、颜色、不要无关的数据、IMAGE 函数读我们网站的图片、文件要小）。
    一家店一个工作表（store = None：每家有待核对商品的店各一页），每页：
      标题（门店 · 日期）
      ① Articoli Griglia non disponibili dai grossisti questa settimana：Foto EAN Cod.Art. Descrizione Fornitore Colli richiesti
         + 右边替代商品，和左边一一对应：Foto · EAN · Cod. Art. · Descrizione alternativo · Grossista · Colli ordinati（2026-11-11：找过替代商品、自动换成替代商品采购的
         写在右边；没找到的右边六格红底）
      ② Articoli non in Griglia – si consiglia di non ordinarli, salvo urgenze; altrimenti ordinarli dai fornitori diretti：
         … Colli ordinati、Disp. grossisti、Disp. fornitore diretto、Consiglio、NOTA（空着，人工写）
         右边一张小表（2026-11-11）：直厂能订的商品按供应商汇总 SKU / 箱数 / 金额 / 起订量 / 够不够（direct_summary）
    stores = [门店…]：这几家店每家一页（没有要写的商品也有一页，写「Nessun articolo da verificare」）——
      确认开始比价时自动生成的汇总文件用（2026-11-15 用户：不要一家店一个文件，一个文件汇总五个表）
    照片 = =IMAGE("https://img.casaete.top/prodotti/<EAN>/01.webp","",3,48,48)（Excel 365 打开时自己读，文件里不放图）。
    每段是一个 Excel 表格（自带筛选按钮，一页里两段都能筛）。这家店没有要写的商品返回 None
    """
    from openpyxl import Workbook
    from xlsx_report import XL_FONT
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo
    import product_images as PI
    url = url or PI.DEFAULT_URL
    when = when or datetime.now()
    every = stores is not None
    stores = list(stores) if every else [store] if store is not None else \
        sorted({x.get("store") for x in rows if x.get("repl") or _tab_of(_problem(x)) in ("nogrid", "noquote")},
               key=lambda v: v or 0)
    wb = Workbook()
    wb.remove(wb.active)
    INK, MUTED, LINE = "1F2A37", "6B7280", "D9DEE5"
    # 一种颜色只表示一件事（2026-11-11 用户：颜色还不明确，重新设计）：
    #   蓝 = 替代商品（这次订的就是它）  红 = 没有替代 / 订不到  绿 = 可以订（直厂 / 够起订量）
    #   黄 = 不建议 / 要人看  浅黄 = 留给人手写  灰 = 原商品、表头等普通信息
    BLUE, BLUE_BG, BLUE_HEAD = "1D4ED8", "EFF6FF", "2563EB"
    COLORS = {"GREEN": ("DCFCE7", "166534"), "AMBER": ("FEF3C7", "92400E"), "RED": ("FEE2E2", "B91C1C"),
              "BLUE": (BLUE_BG, BLUE), "NOTE": ("FFFBEB", "854D0E")}
    SEC_BG = "334E68"             # 两段的标题条：同一个深灰蓝（段落本身不带意思）
    thin = Side(style="thin", color=LINE)
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
    right = Alignment(horizontal="right", vertical="center", indent=1)
    # A–K 两段商品；L 空一列；M–R 右边直厂统计
    # A–F 原商品；① 段 G–L 替代商品（和左边一一对应：照片 · 条码 · 编号 · 名称 · 批发商 · 箱数）；
    # ② 段到 K（NOTA）；M 空一列；N–S 右边直厂统计
    widths = (9, 16, 10, 36, 20, 10, 12, 16, 14, 36, 24, 12, 3, 24, 7, 8, 12, 20, 18)
    ncol = 12
    S0 = 14                       # 直厂统计从 N 列开始
    IMG = 48                      # 照片显示 48 × 48 像素
    names = " · ".join(str(s) for s in (sources or []) if str(s).strip())
    who = names or "i nostri grossisti"
    base = ["Foto", "EAN", "Cod. Art.", "Descrizione", "Fornitore", "Colli richiesti"]
    sec_a = dict(title="Articoli Griglia non disponibili dai grossisti questa settimana",
                 note=f"Non presenti nei listini di questa settimana di {who}. Se c'è un articolo alternativo è stato ordinato "
                      f"quello (a destra); le righe in rosso non hanno ancora un'alternativa.",
                 heads=base + ["Foto alternativo", "EAN alternativo", "Cod. Art. alternativo", "Descrizione alternativo",
                                "Grossista", "Colli ordinati"])
    sec_b = dict(title="Articoli non in Griglia – si consiglia di non ordinarli, salvo urgenze; "
                       "altrimenti ordinarli il più possibile dai fornitori diretti",
                 note=f"Disp. grossisti = presente nei listini di questa settimana di {who}. "
                      f"Disp. fornitore diretto = presente nelle schede d'ordine dei fornitori diretti.",
                 heads=base + ["Colli ordinati", "Disp. grossisti", "Disp. fornitore diretto", "Consiglio", "NOTA"])
    n_tab = 0

    def cell(ws, r, c, v, bold=False, ink=INK, bg=None, al=None, fmt=None, size=10):
        dc = ws.cell(r, c, v)
        dc.border = box
        dc.alignment = al or center
        dc.font = Font(name=XL_FONT, size=size, color=ink, bold=bold)
        if bg:
            dc.fill = PatternFill("solid", fgColor=bg)
        if fmt:
            dc.number_format = fmt
        return dc

    def band(ws, r, c1, c2, text, size, ink, bg=None, h=24, bold=True):
        ws.merge_cells(start_row=r, start_column=c1, end_row=r, end_column=c2)
        c = ws.cell(r, c1, text)
        c.font = Font(name=XL_FONT, size=size, bold=bold, color=ink)
        if bg:
            c.fill = PatternFill("solid", fgColor=bg)
        c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
        ws.row_dimensions[r].height = max(ws.row_dimensions[r].height or 0, h)

    for sid in stores:
        parts = _report_rows(rows, sid)
        if not any(parts):
            if every:                                # 汇总文件：这家店也有一页，写明没有要核对的
                ws = wb.create_sheet(str(R.STORES.get(sid, sid))[:31])
                ws.sheet_view.showGridLines = False
                for i, w in enumerate(widths[:ncol], 1):
                    ws.column_dimensions[get_column_letter(i)].width = w
                band(ws, 1, 1, ncol, f"Articoli da verificare – {R.STORES.get(sid, sid)}", 16, "FFFFFF", "1F3A5F", 32)
                band(ws, 2, 1, ncol, f"CASA&TE · {when:%d/%m/%Y} · 0 articoli", 10, MUTED, h=20, bold=False)
                band(ws, 4, 1, ncol, "Nessun articolo da verificare questa settimana.", 11, "166534", "DCFCE7", 26)
            continue
        summ = direct_summary(parts[1])
        last_c = S0 + 5 if summ else ncol
        ws = wb.create_sheet(str(R.STORES.get(sid, sid))[:31])
        ws.sheet_view.showGridLines = False
        for i, w in enumerate(widths[:last_c], 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        band(ws, 1, 1, last_c, f"Articoli da verificare – {R.STORES.get(sid, sid)}", 16, "FFFFFF", "1F3A5F", 32)
        band(ws, 2, 1, last_c, f"CASA&TE · {when:%d/%m/%Y} · {sum(len(p) for p in parts)} articoli", 10, MUTED,
             h=20, bold=False)
        # 第 3 行颜色说明（图例）
        ws.cell(3, 1, "Legenda").font = Font(name=XL_FONT, size=9, bold=True, color=MUTED)
        ws.cell(3, 1).alignment = center
        for c_, txt, tone in ((2, "Alternativa ordinata", "BLUE"),
                              (4, "Nessuna alternativa / non disponibile", "RED"),
                              (5, "Sì / fornitore diretto", "GREEN"),
                              (10, "Sconsigliato / da verificare", "AMBER"),
                              (11, "Da compilare", "NOTE")):
            bg, ink = COLORS[tone]
            cell(ws, 3, c_, txt, bold=True, ink=ink, bg=bg, size=9)
        ws.row_dimensions[3].height = 28
        ws.freeze_panes = "A4"                       # 标题和图例一直看得到
        r = 5
        for sec, xs in ((sec_a, parts[0]), (sec_b, parts[1])):
            if not xs:
                continue
            heads = sec["heads"]
            cols = len(heads)
            top = r
            band(ws, r, 1, cols, f"{sec['title']}  ({len(xs)})", 12, "FFFFFF", SEC_BG, 26)
            r += 1
            band(ws, r, 1, cols, sec["note"], 9, MUTED, h=28, bold=False)
            r += 1
            if sec is sec_a:              # 分组表头：左边门店要的原商品（灰）/ 右边替代商品（蓝）
                band(ws, r, 1, 6, "Articolo richiesto dal negozio", 10, INK, "E5E7EB", 22)
                band(ws, r, 7, 12, "Articolo alternativo – ordinato al suo posto", 10, "FFFFFF", BLUE_HEAD, 22)
                for c_ in (1, 7):
                    ws.cell(r, c_).alignment = center
                r += 1
            hr = r
            for j, h in enumerate(heads, 1):
                bg, ink = "F3F4F6", INK
                if sec is sec_a and j >= 7:
                    bg, ink = "DBEAFE", BLUE                        # 右边六列：替代商品
                elif sec is sec_b and j == 11:
                    bg, ink = "FDE68A", "854D0E"                    # NOTA：留给人手写
                cell(ws, r, j, h, bold=True, bg=bg, ink=ink)
            ws.row_dimensions[r].height = 30
            r += 1
            for k, x in enumerate(xs):
                rp = x.get("repl") or {}
                ean = PI.norm_ean(rp.get("old_ean") or x.get("ean"))
                vals = [f'=IFERROR(_xlfn.IMAGE("{url.format(ean=ean)}","",3,{IMG},{IMG}),"")' if ean else "",
                        ean or str(x.get("ean") or ""), str(rp.get("old_code") or x.get("code") or ""),
                        str(rp.get("old_name") or x.get("name") or ""),
                        str(x.get("sup_name") or ("" if rp else x.get("quote_sup")) or ""), int(x.get("lbox") or 0)]
                tags = {}
                if sec is sec_a:
                    if rp:
                        ne = PI.norm_ean(x.get("ean"))
                        vals += [f'=IFERROR(_xlfn.IMAGE("{url.format(ean=ne)}","",3,{IMG},{IMG}),"")' if ne else "",
                                 ne or str(x.get("ean") or ""), str(rp.get("new_code") or ""),
                                 str(x.get("name") or ""), str(x.get("quote_sup") or ""), int(x.get("fbox") or 0)]
                        tags = {j: "BLUE" for j in range(7, 13)}  # 找到替代商品：右边六格浅蓝
                    else:
                        vals += [None, None, None, "Nessuna alternativa trovata", None, None]
                        tags = {j: "RED" for j in range(7, 13)}   # 没找到替代商品：右边六格红底
                else:
                    # 批发商都订不到的：比价时哪家都分不出去（进缺失报告），门店一件也收不到 → 订的箱数写 0
                    can = _problem(x) != "nogrid_noq"
                    adv, tone = _advice(x)
                    vals += [int(x.get("fbox") or 0) if can else 0, "Sì" if can else "No",
                             "Sì" if x.get("brand") else "No", adv, None]
                    tags = {8: "GREEN" if can else "RED", 9: "GREEN" if x.get("brand") else "RED", 10: tone}
                zebra = "FAFBFC" if k % 2 else None
                for j, v in enumerate(vals, 1):
                    bg, ink, bold = zebra, INK, j == 4
                    if j in tags:
                        bg, ink = COLORS[tags[j]]
                        bold = tags[j] != "BLUE" or j in (8, 10)   # 替代商品：条码、名称加粗
                    elif sec is sec_b and j == 11:
                        bg, ink = COLORS["NOTE"]                   # NOTA：人工写，浅黄
                    cell(ws, r, j, v, bold=bold, ink=ink, bg=bg, al=left if j in (4, 5, 10, 11) else center)
                ws.row_dimensions[r].height = 42          # 放得下 48 像素的照片
                r += 1
            # 每段一个 Excel 表格：自带筛选按钮（一页两段都能筛；工作表的「筛选」一页只能有一个），照片列不放进去
            n_tab += 1
            t = Table(displayName=f"Articoli{n_tab}", ref=f"B{hr}:{get_column_letter(cols)}{r - 1}")
            t.tableStyleInfo = TableStyleInfo(name="TableStyleLight1", showRowStripes=False)
            ws.add_table(t)
            if sec is sec_b and summ:
                _direct_table(ws, summ, top, S0, cell, band, right)
            r += 1
        band(ws, r, 1, 11, "Foto: si caricano da internet in Excel 365.", 9, MUTED, h=16, bold=False)
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_options.horizontalCentered = True
        ws.page_margins.left = ws.page_margins.right = 0.4
    if not wb.sheetnames:
        return None
    wb.save(path)
    return path


def _direct_table(ws, summ, top, c0, cell, band, right):
    """② 右边：直厂能订的商品按供应商汇总（标题 · 说明 · 表头 · 每家一行 · 合计）"""
    # 绿 = 可以直接向直厂订（和左边「Fornitore diretto / Sì」同一个颜色）
    band(ws, top, c0, c0 + 5, f"Ordinabili dai fornitori diretti  ({sum(d['sku'] for d in summ)})", 12, "FFFFFF", "15803D", 26)
    band(ws, top + 1, c0, c0 + 5, "Articoli di questa lista presenti nelle schede d'ordine dei fornitori diretti: "
                                  "si possono ordinare direttamente, senza passare dall'ordine DETERSIVI.", 9, "6B7280",
         h=28, bold=False)
    r = top + 2
    for j, h in enumerate(("Fornitore diretto", "SKU", "Colli", "Importo", "Minimo d'ordine", "Minimo raggiunto"), c0):
        cell(ws, r, j, h, bold=True, bg="DCFCE7", ink="166534")
    r += 1
    from openpyxl.styles import Alignment
    left = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
    eur = '€ #,##0.00'
    for k, d in enumerate(summ):
        z = "FAFBFC" if k % 2 else None
        cell(ws, r, c0, d["sup"], bold=True, bg=z, al=left)
        cell(ws, r, c0 + 1, d["sku"], bg=z)
        cell(ws, r, c0 + 2, d["colli"], bg=z)
        cell(ws, r, c0 + 3, round(d["amount"], 2), bg=z, al=right, fmt=eur)
        cell(ws, r, c0 + 4, d["moq_text"], bg=z, al=left)
        if d["ok"] is None:
            txt, bg, ink = "Da verificare", "FEF3C7", "92400E"
        elif d["ok"]:
            txt, bg, ink = "Sì", "DCFCE7", "166534"
        else:
            txt, bg, ink = f"No – mancano {d['short']}", "FEE2E2", "B91C1C"
        cell(ws, r, c0 + 5, txt, bold=True, bg=bg, ink=ink, al=left)
        r += 1
    cell(ws, r, c0, "Totale", bold=True, bg="F3F4F6", al=left)
    cell(ws, r, c0 + 1, sum(d["sku"] for d in summ), bold=True, bg="F3F4F6")
    cell(ws, r, c0 + 2, sum(d["colli"] for d in summ), bold=True, bg="F3F4F6")
    cell(ws, r, c0 + 3, round(sum(d["amount"] for d in summ), 2), bold=True, bg="F3F4F6", al=right, fmt=eur)
    cell(ws, r, c0 + 4, None, bg="F3F4F6")
    cell(ws, r, c0 + 5, None, bg="F3F4F6")
    return r


def _can_transfer(x):
    """能算调货的：数据库里有（有其他门店的库存、销量）而且知道每箱几件"""
    return bool(x.get("in_db", True)) and _pk(x) > 0


def _set_box(x, boxes):
    """确定箱数 → fbox；final = 件数（箱数 × 每箱件数；没有箱规的就是箱数）"""
    b = max(0, int(boxes or 0))
    x["fbox"] = b
    pk = _pk(x)
    x["final"] = int(round(b * pk)) if pk > 0 else b


def store_reason(x):
    """门店在扫码枪上写的「为什么还要订」（紧急的、替代商品的说明不算）；没有返回空字符串"""
    r = str(x.get("list_reason") or "").strip()
    if not r or x.get("urgent") or r.lower().startswith("sostituisce"):
        return ""
    return r


def is_new_item(x):
    """
    新品保护：180 天里从没卖过，或者 180 天的销量全是最近 60 天卖的（两个月前还没开始卖）→ 新品 / 刚补上货。
    这种商品销量数据还说明不了什么，按门店清单订
    """
    s = x.get("sales") or []
    if len(s) < 4 or not all(isinstance(v, (int, float)) for v in s[:4]):
        return False
    return float(s[3]) <= 0 or float(s[3]) - float(s[1]) <= 0


# 2026-11-07 用户定：尽可能少砍门店清单（采购部常常又加回去），只有库存真的多才砍：
#   现在库存够卖 < 照清单天数 → 照清单订，一箱不砍；两个天数之间 → 最多砍掉清单的 max_cut；
#   ≥ 可不订天数 → 才按系统建议（可以少很多 / 不订）。以前按「订货周期」算，周期变成 14 天检查间隔后会砍得更多
# 2026-11-07 第二次（用户：600 个里每次 200 多个不订太多，库存真的多太多才砍；要按 ABC 分开，不能一条线）：
#   按等级各一对天数：A 90 / 180、B 60 / 120、C 45 / 90（够卖不到前一个照清单；超过后一个才可以不订；中间最多砍 max_cut）
#   卖得好的（A）门店要就尽量给，卖得慢的（C）库存多了先砍。没等级的按 B
REVIEW_DEFAULTS = {"max_cut": 0.5,
                   "keep_a": 90.0, "free_a": 180.0,
                   "keep_b": 60.0, "free_b": 120.0,
                   "keep_c": 45.0, "free_c": 90.0}


def review_rules(cfg=None):
    """检查清单少砍的规则（DETERSIVO采购「设置」里改）：按 ABC 各自的天数——库存够卖几天以下照清单；几天以上才可以不订；
    中间最多砍几成。返回 {"max_cut", "keep_a" …, "free_c"}，用 review_days_for(rr, 等级) 取一个商品的那一对"""
    c = dict(REVIEW_DEFAULTS)
    for k in c:
        try:
            if cfg and cfg.get(k) is not None:
                c[k] = float(cfg[k])
        except (TypeError, ValueError):
            pass
    return c


def review_days_for(rr, tier):
    """(照清单天数, 可不订天数)：按等级；没等级 / 认不出的按 B"""
    t = (tier or "B").strip().upper()[:1]
    t = t.lower() if t in ("A", "B", "C") else "b"
    keep, free = rr["keep_" + t], rr["free_" + t]
    return keep, max(keep, free)


def a_transit_short(x, transit_pcs, rr):
    """A 类、（库存 + 在途）够卖的天数还不到 A 类「照清单」天数（默认 90 天）→ True：这一行不扣在途"""
    if (x.get("tier") or "").strip().upper()[:1] != "A":
        return False
    d = x.get("daily0") if x.get("daily0") is not None else x.get("daily")
    d = max(float(d or 0), float(x.get("slow_from") or 0))
    if d <= 0:
        return False
    keep_d, _free = review_days_for(rr, "A")
    return (max(0.0, float(x.get("inv0") or 0)) + max(0.0, float(transit_pcs or 0))) / d < keep_d


def _cover_now(x):
    """现在的库存够卖几天（负库存当 0；没销量但有库存 = 无限；都没有 = 0）"""
    d = x.get("daily0") if x.get("daily0") is not None else x.get("daily")
    # 规则 A（最近卖慢了按最近 4 周算）会让日均变小、够卖天数变大 → 检查清单判断要不要砍时还按原来的加权日均，
    # 免得砍掉更多门店要的货（2026-11-07 用户：尽量少砍门店清单）
    d = max(float(d or 0), float(x.get("slow_from") or 0))
    inv = max(0.0, float(x.get("inv0") or 0))
    if d <= 0:
        return float("inf") if inv > 0 else 0.0
    return inv / d


URGENT_DAYS = 7            # 和总仓采购一样（store_orders.URGENT_DAYS）：库存含在途够卖不到 7 天 = 紧急缺货


def urgent_days(x):
    """紧急缺货：库存（负数当 0）+ 在途，按日均够卖不到 URGENT_DAYS 天 → 返回天数，不是返回 None。
    没销量 / 卖得很慢的不算（store_orders.sells_enough）。2026-11-26 用户：检查清单紧急缺货也标红"""
    if not x.get("in_db", True):
        return None
    d = x.get("daily0") if x.get("daily0") is not None else x.get("daily")
    d = max(float(d or 0), float(x.get("slow_from") or 0))
    if d * 14 < 1 - 1e-9:                     # 卖得很慢（14 天卖不到 1 件）没货也不算紧急，和 store_orders 一样
        return None
    have = max(0.0, float(x.get("inv0") or 0)) + max(0.0, float(x.get("transit_pcs") or 0))
    cd = have / d
    return cd if cd < URGENT_DAYS else None


PHANTOM_MIN_DAYS = 7          # 至少这么多天没卖才算（周末、关门几天很正常）
PHANTOM_UNITS = 3.0          # 按平时的速度，这段时间本该卖出 3 件以上（真有货却一件不卖的概率 ≈ e^-3 ≈ 5%）


def censored_info(x):
    """
    断货补算：门店点名要、库存只剩一点（≤ 2 件或不到一个月的量）、最近 ≥ 2 周一件没卖，
    而过去一年明明在卖 —— 最近的 0 多半是因为货架上没货（卖不了），不是卖不动了。
    这时加权日均被这几周的 0 拉得很低（月销 0.2、够卖 182 天），会被错判成「不用订」→ 按过去一年的平均日销算。
    返回 {"long": 一年平均日销, "weeks": 连续几周没卖, "orig": 原来的日均} 或 None
    """
    if not x.get("in_db", True) or float(x.get("file_qty") or 0) <= 0:
        return None
    long_ = float(x.get("long_daily") or 0)
    weeks = int(x.get("zero_weeks") or 0)
    orig = float((x.get("daily0") if x.get("daily0") is not None else x.get("daily")) or 0)
    inv = max(0.0, float(x.get("inv0") or 0))
    if long_ <= 0 or weeks < 2 or orig >= long_ or inv > max(2.0, long_ * 30):
        return None
    return {"long": long_, "weeks": weeks, "orig": orig}


def phantom_info(x, today=None):
    """
    虚库存（账面有货、货架上没货）：门店点名要、账面还有货，但按平时的卖法早该卖出几件了，却一件都没卖。
    返回 {"days": 几天没卖, "expect": 这段时间本该卖几件} 或 None。
    标准：没卖的天数 ≥ max(7 天, 3 件 ÷ 日均) —— 真有货的话这么久一件不卖的可能只有 5% 左右；
      快销品几天不卖就可疑，慢销品要很久不卖才算，不会误判。
    """
    from datetime import date, datetime as _dt
    if not x.get("in_db", True) or float(x.get("file_qty") or 0) <= 0:
        return None
    inv = float(x.get("inv0") or 0)
    d = x.get("daily0") if x.get("daily0") is not None else x.get("daily")
    d = max(float(d or 0), float(x.get("long_daily") or 0))     # 用一年平均：断货时加权日均被拉低
    ls = x.get("last_sale")
    if inv <= 0 or d <= 0 or not ls:
        return None
    try:
        last = ls if isinstance(ls, date) else _dt.strptime(str(ls)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    days = ((today or date.today()) - last).days
    if days >= max(PHANTOM_MIN_DAYS, PHANTOM_UNITS / d):
        return {"days": days, "expect": d * days}
    return None


# 清单明显写错（2026-11-22 用户定 B）：清单比系统建议多 MUCH_X 倍以上、而且订完够卖超过 MUCH_DAYS 天
# → 自动砍到够卖「可不订」天数（A 180 / B 120 / C 90），至少 1 箱；x["cut_much"] = (清单箱数, 砍到几箱, 原来够卖几天)
MUCH_X = 10
MUCH_DAYS = 365


def _cut_far_too_much(x, sys_, pk, transit, rr):
    x.pop("cut_much", None)
    if x.get("urgent") or x.get("protect") == "new" or not x.get("sbox") or pk <= 0:
        return
    if x["lbox"] < MUCH_X * max(int(sys_ or 0), 1):
        return
    d = x.get("daily0") if x.get("daily0") is not None else x.get("daily")
    d = max(float(d or 0), float(x.get("slow_from") or 0))
    if d <= 0:
        return
    inv = max(0.0, float(x.get("inv0") or 0))
    days = (inv + transit + x["sbox"] * pk) / d
    if days <= MUCH_DAYS:
        return
    free_d = review_days_for(rr, x.get("tier"))[1]
    cap = max(1, int(math.ceil((free_d * d - inv - transit) / pk - 1e-9)))
    if cap < x["sbox"]:
        x["cut_much"] = (x["sbox"], cap, days)
        x["sbox"] = cap


def init_boxes(rows, units=None, algo=None, rules=None):
    """
    检查结果按箱算（2026-10-25 用户定）：门店清单的数量一律是箱（lbox）；
      sys_box 系统算出来的箱数；sbox 建议箱数 = 系统算的，但**不多于门店清单**（先不做多订）；
      系统算出来要订（哪怕不到一箱）就至少 1 箱，不因为凑不成整箱砍成 0；
      新品（is_new_item）按门店清单订（protect = "new"）；fbox 确定箱数默认 = 建议；数据库没有 / 没有箱规的 = 清单。
    units 不再用（以前分箱 / 件）；algo：新算法参数（凑整箱用 forecast.to_packs）
    2026-10-25 第二次（用户定）：
      A 类保护：A 类商品、库存不够卖一个订货周期、门店要了 → 至少 1 箱（protect = "a_low"）；
      少订有上限：清单要的数量有它的原因（促销、陈列、门店知道的情况），系统最多砍掉清单的 max_cut（默认一半），
        除非现在的库存已经够卖 free_cut_cycles 个订货周期以上（库存明显多）才可以砍得更多 / 不订（limited = True 表示被这条拦住了）
    2026-11-07（用户：尽可能少砍门店清单，采购部常常又加回去；只有库存真的多才砍，少量库存保留）改成按「现在库存够卖几天」：
      < keep_days（30）天 → 照清单（kept = True）；keep_days ~ free_days（60）天 → 最多砍掉 max_cut（limited = True）；
      ≥ free_days 天 → 按系统建议。没销量、库存不到一箱的也算库存少。cover_now = 用来判断的够卖天数
    2026-11-07 第二次：天数按 ABC 分开（review_days_for：A 90 / 180、B 60 / 120、C 45 / 90），x["review_days"] = 这一行用的那一对
    2026-11-03：在途（x["transit_pcs"]，已经订了还没到货）最后从建议箱数里扣（在途件数 ÷ 每箱件数，整箱扣；transit_cut = 扣了几箱）
    """
    import forecast as F
    v2 = bool(algo) and algo.get("engine") == "v2"
    rr = review_rules(rules)
    for x in rows:
        pk = _pk(x)
        for k in ("daily0", "daily"):                  # 断货补算改过日均的：重新整理前先还原
            if k + "_orig" in x:
                x[k] = x.pop(k + "_orig")
        x["lbox"] = list_boxes(x, pk)
        x.pop("protect", None)
        if not (x.get("in_db", True) and pk > 0):
            x["sbox"] = x["sys_box"] = None
            _set_box(x, x["lbox"])
            continue
        sugg = float(x.get("suggested") or 0)
        if v2 and x.get("daily") is not None:
            sys_ = F.to_packs(sugg, pk, float(x.get("inv0") or 0), float(x.get("daily") or 0), algo,
                              tier=x.get("tier") or "C", cycle=x.get("cycle"))
        else:
            sys_ = int(math.ceil(sugg / pk - 1e-9))
        if sugg > 0 and sys_ <= 0:
            sys_ = 1                                   # 系统也说要订：至少 1 箱
        if sys_ <= 0 and float(x.get("inv0") or 0) <= 0 and x["lbox"] > 0:
            sys_ = 1                                   # 店里已经没货、门店又点名要：至少 1 箱（缺货保护）
            x["protect"] = "empty"
        cyc = float(x.get("cycle") or 30) or 30.0
        # 断货补算：日均按过去一年平均（原来的记在 *_orig，循环开头已经还原）
        cz = censored_info(x)
        x["censored"] = cz
        if cz:
            for k in ("daily0", "daily"):
                x[k + "_orig"] = x.get(k)
                x[k] = cz["long"]
            need = cz["long"] * cyc - max(0.0, float(x.get("inv0") or 0))
            if need > 0:
                sys_ = max(sys_, int(math.ceil(need / pk - 1e-9)), 1)
        cover = _cover_now(x)
        if math.isinf(cover) and max(0.0, float(x.get("inv0") or 0)) < pk:
            cover = 0.0                                # 没销量、库存还不到一箱：算「库存少」，照清单
        ph = phantom_info(x)
        x["phantom"] = ph
        tier = (x.get("tier") or "")
        if ph and tier in ("A", "B"):
            # 虚库存：账面的货多半已经没了 → 库存当 0 重新算这一个周期要几箱（A 类直接相信门店清单）
            d = float((x.get("daily0") if x.get("daily0") is not None else x.get("daily")) or 0)
            need = max(1, int(math.ceil(d * cyc / pk - 1e-9)))
            sys_ = max(sys_, x["lbox"] if tier == "A" else need)
            x["protect"] = "phantom"
            cover = 0.0                                # 少订上限也按没货算
        if sys_ <= 0 and x["lbox"] > 0 and (x.get("tier") or "") == "A" and cover < cyc:
            sys_ = 1                                   # A 类、库存不够卖一个周期、门店要：至少 1 箱
            x["protect"] = "a_low"
        x["sys_box"] = sys_
        x.pop("limited", None)
        x.pop("kept", None)
        x["cover_now"] = cover
        if is_new_item(x):
            x["protect"] = "new"
            x["sbox"] = x["lbox"]
        elif store_reason(x) and sys_ < x["lbox"]:
            # 2026-11-22 用户：系统不订的，门店在扫码枪上说了原因（促销 / 多了陈列 / 客人要 / 库存不对）→ 照门店清单，
            # 一定要审核（判断后面「门店说明」）
            x["protect"] = "store"
            x["sbox"] = x["lbox"]
        else:
            sb = min(sys_, x["lbox"])                  # 先不多订：最多订到门店清单的箱数
            keep_d, free_d = review_days_for(rr, x.get("tier"))
            x["review_days"] = (keep_d, free_d)
            if sb < x["lbox"] and cover < keep_d:
                sb = x["lbox"]                         # 库存不多：照门店清单，一箱不砍
                x["kept"] = True
            elif sb < x["lbox"] and cover < free_d:
                floor = int(math.ceil(x["lbox"] * (1 - rr["max_cut"]) - 1e-9))
                if sb < floor:
                    sb = floor                         # 库存够一阵子但不算多：最多砍掉 max_cut
                    x["limited"] = True
            x["sbox"] = sb
        # 在途（已经订了还没到货，order_record；2026-11-03 用户：从建议量里扣）：整箱扣，零头不扣
        x.pop("transit_cut", None)
        x.pop("transit_kept_a", None)
        tp = float(x.get("transit_pcs") or 0)
        if tp > 0 and x["sbox"] and a_transit_short(x, tp, rr):
            # 2026-11-25 用户：A 类商品库存 + 在途还不够 A 类「照清单」天数 → 照门店清单订、不扣在途（在途到了也不够卖）
            x["transit_kept_a"] = True
        elif tp > 0 and x["sbox"] and not VP.transit_done(x.get("list_reason")):    # VOLANTINO 备货已经扣过在途的不再扣
            cut = min(x["sbox"], int(tp / pk + 1e-9))
            if cut > 0:
                x["sbox"] -= cut
                x["transit_cut"] = cut
        _cut_far_too_much(x, sys_, pk, tp, rr)
        _set_box(x, x["sbox"])
