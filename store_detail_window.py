"""
门店配货 · 订货明细（独立窗口）
每个商品 × 门店：建议箱数、订货箱数（双击改）、金额、判断、等级、库存、销量、日均、目标库存 …
右侧详情栏：选中商品的关键数字、近 26 周销量曲线、「为什么建议这么多箱」、其他门店情况。
"""
import math
import os
from datetime import datetime

from PySide6.QtCore import Qt, QTimer, Signal, QObject, QEvent
from PySide6.QtGui import QColor, QFontMetrics, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QSizePolicy, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton, QComboBox,
                               QLineEdit, QFrame, QTableWidgetItem, QAbstractItemView, QHeaderView, QButtonGroup,
                               QScrollArea, QFileDialog, QMessageBox, QMenu, QDialog, QCheckBox, QProgressBar,
                               QStyledItemDelegate, QSpinBox, QAbstractSpinBox, QSlider, QApplication)

from i18n import tr
from settings import save_settings
from theme import T, num_font, NUM_FONT
from erp_widgets import ToolWindow, MonthGrid
import store_orders as S
from reorder_page import short_decision
import reorder_service as R
import forecast as F
import transfers as TR
import line_marks as LM
from erp_widgets import MARK_ROLE

ALL = "__all__"
# 明细表列（逻辑顺序）→ 显示顺序：常看、要改的列放前面
# 22~31 是和订单文件附加列一样的：月均、需求、GIA.0~GIA.5（各门店库存，0 = BMS）、GIA-period、period_sales
# 32 = 订后够卖（天）
# 默认列顺序（2026-10-19 重排，按看一行时的顺序）：
#   是哪个商品：门店、供应商、名称
#   要不要订：判断、等级
#   订多少：建议箱数、订货箱数 ✎、每箱件数、金额
#   够不够卖：本店库存、日均、库存够卖、订后够卖
#   编号：商品编号、条码
#   怎么算出来的：建议件数、目标库存、周期、件价
#   销量：30 / 60 / 90 / 180 天、月均、需求
#   各店库存：GIA.0 ~ GIA.5、GIA-period、period_sales
# 2026-10-20 加了 33 调货、34 变化、35 原因，审核时一眼看出：系统建议多少 → 调货少订多少 → 最后订多少、为什么：
#   门店 供应商 名称 | 判断 等级 | 建议箱数 调货 订货箱数 ✎ 变化 | 每箱件数 金额 | 本店库存 日均 库存够卖 订后够卖 | 原因
#   其他列默认藏起来（「显示哪些列」里打开）
# 2026-10-20 第二版（用户：要简洁、改前改后一眼看出）：
#   「判断」只写结论：不订 / 照建议订 / 多订 N 箱 / 少订 N 箱 / 建议调货（为什么建议放在鼠标提示里）
#   紧接着「原建议 → 订货箱数 → 调货」三列对比改前改后和调货件数；「变化」列默认藏起来（判断里已经写了）
# 2026-10-20 第三版：按用户自己排好的顺序做默认（调货只显示调进来的，从哪家调；调出的不显示）
#   条码 等级 周期 本店库存 日均 库存够卖 需求 每箱件数 | 建议 判断 订货箱数 调货 | 到货后够卖 件价 金额 原因
# 2026-10-21 加了 36 Codice Fornitore（供应商自己的货号，SCHEDA 里有这一列才有），默认放在条码后面
# 2026-11-03 加了 37 在途箱数（已经订了、还没到货的箱数，order_record；用户同一天定：从建议量里扣，store_orders.apply_transit），放在库存够卖后面
# 2026-11-26（用户：订单表效果一般，还是改列表，把订单文件里平时看的列放前面）加了 38 NO. · 39 Qtà Ordine ·
#   40 ULT. ARRIVO · 41 QTA ULT. ARR. · 42 ULT. VENDITA；前面一段照订单文件那一页的顺序、表头照文件写，后面是程序的
# 2026-12-01 加了 43 图片（Immagine）：和订单文件一样单独一列放在前面（以前画在条码格子左边）
_ORDER = [44, 1, 38, 43, 3, 36, 4, 5, 12, 16, 39, 13, 17, 6, 40, 41, 42, 22, 7, 8, 9, 10, 18,
          15, 2, 33, 37, 32, 11, 20, 19, 35, 0, 34, 14, 21, 23, 24, 25, 26, 27, 28, 29, 30, 31]
TRANSIT_K = 37
NO_K, QTA_K, ARR_K, ARRQ_K, SALE_K = 38, 39, 40, 41, 42
IMG_K = 43
MARK_K = 44               # 2026-12-10 颜色标记（line_marks）：一格写「● 红色」，按它排序 / 筛选
# 缩放（像 Excel，2026-12-01 用户：订货明细要能放大缩小）：100% 时正文 / 表头字号、小图大小（像素）
ZOOM_MIN, ZOOM_MAX, ZOOM_STEP = 0.6, 1.6, 0.1
FONT0, HEAD0, THUMB0 = 13, 12, 36
_LAYOUT_VER = 6           # 改了默认顺序就加 1：用户以前拖过的顺序作废一次，换成新的默认顺序
_EXTRA = list(range(22, 32))
TRANSFER_COL_K, CHANGE_COL_K, REASON_COL_K = 33, 34, 35
# 默认只显示审核要看的：门店 供应商 名称 判断 | 原建议 订货箱数 调货 | 金额 本店库存 库存够卖 订后够卖
# （原因放在「判断」的鼠标提示里；其他列在「更多 → 显示哪些列」里打开）
_DEFAULT_HIDDEN = [0, 34, 14, 21, 23, 20, 19, 35, 24, 25, 26, 27, 28, 29, 30, 31]


def _pieces_tip():
    return tr("订几件：双击直接填件数，程序换成箱数（例如每箱 60 件填 20 = 1/3 箱）。"
              "凑 BMS 拆箱时用：几家店的件数加起来要正好是整箱；直送门店只能整箱")


def _edit_tip():
    return tr("点 − / ＋ 改 1 箱，双击直接输入，0 = 不订。像 Excel：选中一行直接打数字就是改这一行的箱数，回车跳到下一行；"
              "选好几行按 Delete 清零，Ctrl+V 从 Excel 粘贴一列箱数，Ctrl+Z 撤销") + "\n" + \
        tr("凑 BMS 的门店可以填小数（例如 0.5），几家店加起来要是整箱；没拼成整箱的标红，改好才能配货")


def bms_stock(x):
    """BMS 仓库库存（件）：数据库 Negozio0_Giacenza（订单文件 GIA.0 同一个数，每家店读到的一样）；没有 → None"""
    g = (x or {}).get("gia_all")
    if not g:
        return None
    try:
        return float(g[0] or 0)
    except (TypeError, ValueError):
        return None


def parse_boxes(text):
    """
    从 Excel 复制来的一列箱数 → [箱数]（每行取第一格；空格子 = 0）。
    小数可以（凑 BMS 拼箱，2026-12-03）；有一格不是数字或是负数就整个不要：抛 ValueError(第几行, 原文)，不粘半截
    """
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()                              # Excel 复制的最后带一个换行
    out = []
    for k, line in enumerate(lines):
        cell = line.split("\t")[0].strip().replace("\u00a0", "").replace(" ", "")
        if not cell:
            out.append(0)
            continue
        try:
            v = float(cell.replace(",", "."))
        except ValueError:
            raise ValueError(k + 1, cell)
        if v < 0:
            raise ValueError(k + 1, cell)
        out.append(box_number(v))
    return out


def pieces_to_boxes(pieces, pack):
    """
    人手填的件数 → 箱数（2026-12-04 用户：凑 BMS 拆箱时直接填件数，程序换成箱数，省得自己算小数）。
    件数要是 0 或正整数，不是就 ValueError。整箱 → int；不是整箱 → 不取整的小数（20 件 ÷ 60 = 0.3333…，
    三家店各 20 件合计正好 1 箱；取整到 0.333 三家加起来就不是整箱了）。留 9 位（S.box_round），和写进订单文件、读回来的一样
    """
    p = float(str(pieces).strip().replace(",", ".") or 0) if isinstance(pieces, str) else float(pieces or 0)
    if p < 0 or not p.is_integer():
        raise ValueError(pieces)
    pack = float(pack or 1)
    if pack <= 0:
        pack = 1.0
    return S.box_round(p / pack)


def pieces_text(n, pack):
    """箱数 × 每箱件数 → 显示的件数（0.3333… 箱 × 60 = 19.99998 → 20）"""
    v = round(float(n) * float(pack or 1), 2)
    return f"{v:g}"


def box_number(v):
    """输入的箱数 → 整数就是 int，小数留 3 位（凑 BMS 拼箱：0.5、0.25）"""
    v = round(float(v), 3)
    return int(v) if v == int(v) else v


def big_boxes(n, pack, price, sugg):
    """
    粘贴 / 批量改的箱数要不要先让人看一眼（合理性检查，2026-11-22 准则）：
    这一行金额 ≥ €1,000，或者箱数 ≥ 10 且是建议的 3 倍以上（常见错：把件数当箱数粘进来）。返回原因，没问题返回空字符串
    """
    from order_check import BIG_LINE_EUR
    amt = n * float(pack or 1) * float(price or 0)
    if amt >= BIG_LINE_EUR:
        return tr("金额 €{0:,.0f}", amt)
    if n >= 10 and n >= 3 * max(1.0, float(sugg or 0)):
        return tr("{0:g} 箱，建议 {1:g} 箱", n, sugg or 0)
    return ""


class _ExcelKeys(QObject):
    """
    订货明细表格的键盘（像 Excel，2026-12-01 用户：同事喜欢在 Excel 里改）：
      选中一行直接打数字 = 改这一行的订货箱数；回车跳到下一行（委托的 closeEditor 那边处理）；
      Delete / Backspace = 选中的行清零；Ctrl+V = 从当前行往下粘贴一列箱数；Ctrl+Z = 撤销上一次改的箱数
    """

    def __init__(self, win):
        super().__init__(win.table)
        self.win = win

    def eventFilter(self, obj, e):
        w = self.win
        if e.type() != QEvent.KeyPress or w._loading or not w.detail:
            return False
        t = w.table
        if t.state() == QAbstractItemView.EditingState:
            return False                                  # 正在格子里打字：交给编辑框
        if e.matches(QKeySequence.Paste):
            w.paste_boxes()
            return True
        if e.matches(QKeySequence.Undo):
            w.undo_boxes()
            return True
        mods = e.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and not mods:
            w.clear_boxes()
            return True
        txt = e.text()
        if txt and txt.isdigit() and not mods:
            r = t.currentRow()
            if r >= 0 and t.currentColumn() not in (EDIT_COL, QTA_COL):   # 在「订几件」格子上打数字 = 填件数
                t.setCurrentCell(r, EDIT_COL)             # 跳到这一行的「Colli」，这个键照常交给表格 → 进编辑、打进这个数字
        return False


VERDICT_TOKEN = {"transfer": "ok", "more": "accent", "less": "warn", "none": "faint", "same": "text", "nodb": "err"}
# 这家店这次怎么订（和起订量检查表同一套颜色，2026-12-04 用户：用小数凑整箱时要在订货明细里就看得出哪几家是凑 BMS 的）
# 2026-12-04 用户第 2 次：凑 BMS 凑不成时那几家和别的「这次不订」一样灰，认不出来 → 单独用紫色「凑 BMS 没凑成」
ROUTE_FG = {"ok": "ok", "fill": "ok", "bms_ok": "warn", "bms_fail": "violet", "short": "muted"}
ROUTE_BG = {"ok": "ok_soft", "fill": "ok_soft", "bms_ok": "warn_soft", "bms_fail": "violet_soft", "short": "track"}
ROUTE_TEXT = {"ok": "直送（单独够起订量）", "fill": "凑单后直送", "bms_ok": "凑 BMS（BMS 订货后分货）",
              "bms_fail": "凑 BMS 没凑成（BMS 合起来还不够起订量，这次不下）", "short": "这次不订（不够起订量）"}


def route_tip(sup, state):
    """鼠标提示：供应商 · 这家店这次怎么订"""
    return f"{sup} · {tr(ROUTE_TEXT[state])}" if state in ROUTE_TEXT else ""


def route_legend():
    return tr("店名颜色 = 这个供应商这次怎么订：绿色 直送，橙色 凑 BMS，紫色 凑 BMS 没凑成，灰色 这次不订")


def _col(k):
    return _ORDER.index(k)


def _perm(vals):
    return [vals[k] for k in _ORDER]


EDIT_COL = _col(16)
QTA_COL = _col(QTA_K)              # Qtà Ordine（订几件）：也能填，填件数换成箱数
TRANSFER_COL = _col(33)
CHANGE_COL = _col(34)
REASON_COL = _col(35)
TRANSIT_COL = _col(TRANSIT_K)
AMOUNT_COL = _col(17)
AFTER_COL = _col(32)
DEC_COL = _col(2)
DI_ROLE = Qt.UserRole + 1       # 第 0 列存 detail 下标（排序后靠它找到行）
KEY_ROLE = Qt.UserRole + 2      # 排序用的值
_TIER_RANK = {"A": 0, "B": 1, "C": 2}
# 「看哪些」下拉框
VIEWS = (("order", "只看要订的"), ("all", "全部商品"), ("changed", "只看有变化的"), ("transfer", "只看调货"),
         ("edited", "只看手动改过的"), ("urgent", "只看紧急缺货"), ("many", "只看箱数多的"),
         ("oldrec", "只看入库记录有误"), ("marked", "只看标了颜色的"))


class _SortItem(QTableWidgetItem):
    def __lt__(self, other):
        a, b = self.data(KEY_ROLE), other.data(KEY_ROLE)
        if a is None or b is None:
            return (a is None) and (b is not None)
        try:
            return a < b
        except TypeError:
            return str(a) < str(b)


def _dec_rank(text):
    for mark, r in (("🔴", 0), ("🟡", 1), ("🟠", 2), ("🟢", 3)):
        if mark in (text or ""):
            return r
    return 4


def pack_warning(x, it):
    """数据库箱规和 SCHEDA 每箱件数不一样时的提醒（没问题返回空字符串）"""
    dbp = (x or {}).get("db_pack")
    try:
        dbp = float(dbp or 0)
    except (TypeError, ValueError):
        dbp = 0
    if x and dbp > 1 and abs(dbp - float(it["pack"] or 1)) > 1e-9:
        return tr("注意：数据库箱规是每箱 {0:g} 件，SCHEDA 是每箱 {1:g} 件，不一样，请核对。", dbp, it["pack"] or 1)
    return ""


def detail_tags(x, it, transit_boxes=0, moved_in=False, edited=False, marks=(), pack_diff=False, many=False,
                old_rec=None, urgent=None):
    """订货明细详情栏「为什么」的精华：几个短标签 [(文字, 颜色 token)]，最要紧的在前；整句在鼠标提示"""
    if not x:
        if it.get("nobar"):
            return [(tr("没有条码 · 手动填箱数"), "info")]
        return [(tr("重复编号"), "muted")] if it.get("dup_of") else [(tr("数据库没有"), "err")]
    out = []
    # 2026-11-26 用户：红色只表示紧急缺货（库存含在途够卖不到 7 天），入库有误改成橙色
    if urgent is not None:
        out.append((tr("紧急缺货 · 够卖 {0} 天", S.days_text(urgent)), "err"))
    if old_rec:                       # 2025-01-08 以前的入库记录是错的（2026-11-25 用户：订货明细也要标）
        from order_check import old_rec_short
        out.append((old_rec_short(old_rec), "warn"))
    if transit_boxes:
        out.append((tr("在途 {0:g} 箱", transit_boxes), "info"))
    if (x.get("sugg") or 0) <= 0 and S.slow_restock(x, it.get("pack")) is not None:
        out.append((tr("没货 · 补 1 箱"), "info"))
    if moved_in:
        out.append((tr("调货"), "ok"))
    if x.get("slow_from"):
        out.append((tr("最近卖慢了"), "warn"))
    for m in marks or ():
        out.append((m[1], "warn"))
    if many:
        out.append((tr("箱数多"), "warn"))
    if pack_diff:
        out.append((tr("箱规不一致"), "warn"))
    if edited:
        out.append((tr("手动改过"), "accent"))
    return out


class _UrgentDialog(QDialog):
    """紧急缺货调货：先列出来（商品 · 够卖几天 · 要几件 · 从哪家调几件），确认了才改"""
    COLS = ("商品", "够卖（天）", "要（件）", "从哪家调", "调几件", "备注")

    def __init__(self, parent, rows, settings):
        super().__init__(parent)
        from erp_widgets import TableSortFilter, fit_to_screen, CountButton
        self.setWindowTitle(tr("紧急缺货调货"))
        self.rows = rows
        ok = sum(1 for r in rows if r["frm"] is not None)
        v = QVBoxLayout(self)
        t1 = QLabel(tr("{0} 个紧急缺货商品，{1} 个可以从别的门店调 ⓘ", len(rows), ok))
        f = t1.font()
        f.setBold(True)
        t1.setFont(f)
        t1.setToolTip(tr("每个商品从「留够自己一个订货周期后多出来最多」的门店调，调的件数不超过这家店要的。"
                         "确认后写进调货（调货单里会有），这家店这次订货相应少订；可以撤销，也可以再双击「调货」格单独改"))
        v.addWidget(t1)
        from PySide6.QtWidgets import QTableWidget
        self.t = QTableWidget(0, len(self.COLS))
        self.t.setHorizontalHeaderLabels([tr(h) for h in self.COLS])
        self.t.verticalHeader().hide()
        self.t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.t.setSelectionBehavior(QAbstractItemView.SelectRows)
        hh = self.t.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setStretchLastSection(True)
        for c, w in enumerate((300, 80, 70, 110, 70, 160)):
            self.t.setColumnWidth(c, w)
        self.data = []
        for r in rows:
            self.data.append([r["it"]["desc"], S.days_text(r["days"]), f"{r['need']:g}",
                              S.STORE_SHEETS.get(r["frm"], "") if r["frm"] is not None else "",
                              f"{r['pieces']:g}" if r["frm"] is not None else "", r["note"], r])
        self.ctl = TableSortFilter(self.t, lambda: len(self.data), lambda i, c: str(self.data[i][c]), self._fill,
                                   numeric=(1, 2, 4))
        self.ctl.render()
        v.addWidget(self.t, 1)
        foot = QHBoxLayout()
        foot.addStretch()
        b_no = QPushButton(tr("取消") if ok else tr("关闭"))
        b_no.clicked.connect(self.reject)
        foot.addWidget(b_no)
        if ok:
            b_ok = CountButton(tr("安排调货"), ok)
            b_ok.setObjectName("Primary")
            b_ok.clicked.connect(self.accept)
            foot.addWidget(b_ok)
        v.addLayout(foot)
        self.resize(860, min(600, 170 + 34 * len(rows)))
        fit_to_screen(self)

    def _fill(self, i, k):
        d = self.data[i]
        r = d[6]
        for c in range(6):
            it = QTableWidgetItem(str(d[c]))
            if c in (1, 2, 4):
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if c == 1:
                it.setForeground(QColor(T("err")))
            if r["frm"] is None:
                it.setForeground(QColor(T("faint")))
            self.t.setItem(k, c, it)


class AddItemsDialog(QDialog):
    """
    加商品凑单：同一个供应商、同一家门店，把没被选进来（库存还够）但卖得快的商品加进订单，凑够起订箱数 / 金额。
    上面实时显示现在多少、起订量、还差多少；表格按日均销量从高到低排；「按销量推荐」一键补齐差额；
    改的都是「加几箱」，确认后才写进订货箱数（标成手动改过，可以「恢复建议值」）。
    """
    COLS = [tr("名称"), "EAN", tr("商品编号"), tr("等级"), tr("日均"), tr("本店库存"), tr("库存够卖（天）"), tr("已订（箱）"),
            tr("每箱件数"), tr("一箱 €"), tr("加（箱）") + " ✎", tr("订后够卖（天）"), tr("加的金额 €")]
    ADD = 10
    WIDTHS = (300, 130, 80, 50, 60, 70, 100, 70, 70, 70, 76, 100, 90)

    def __init__(self, win, path=None, sid=None):
        super().__init__(win)
        self.win, self.page = win, win.page
        self.adds = {}                     # {(路径, 门店, 行号): 加几箱}
        self.cands = []
        self._filling = False
        self.setWindowTitle(tr("加商品凑单"))
        self.resize(1320, 760)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 14)
        lay.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.c_sup = QComboBox()
        self.c_sup.setMinimumWidth(240)
        for sc in self.page.calc["schede"]:
            self.c_sup.addItem(f"{sc['name']}（{tr(sc.get('day') or '')}）", sc["path"])
        self.c_store = QComboBox()
        for k, name in S.STORE_SHEETS.items():
            if k in self.page.calc["stores"]:
                self.c_store.addItem(name, k)
        if path not in (None, ALL):
            self.c_sup.setCurrentIndex(max(0, self.c_sup.findData(path)))
        if sid not in (None, ALL):
            self.c_store.setCurrentIndex(max(0, self.c_store.findData(sid)))
        top.addWidget(QLabel(tr("供应商")))
        top.addWidget(self.c_sup)
        top.addSpacing(8)
        top.addWidget(QLabel(tr("门店")))
        top.addWidget(self.c_store)
        top.addSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("编号、条码或名称"))
        self.search.setMaximumWidth(200)
        top.addWidget(self.search)
        self.only_sell = QCheckBox(tr("只看卖得动的"))
        self.only_sell.setChecked(True)
        self.only_new = QCheckBox(tr("只看这次没订的"))
        top.addWidget(self.only_sell)
        top.addWidget(self.only_new)
        top.addStretch()
        lay.addLayout(top)
        self.state = QLabel("")
        self.state.setObjectName("Banner")
        self.state.setTextFormat(Qt.RichText)
        self.state.setWordWrap(True)
        lay.addWidget(self.state)
        # 提示消息就显示在这个窗口里（不用主窗口底部的提示，会被这个窗口挡住）
        nb = QHBoxLayout()
        nb.setSpacing(10)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.RichText)
        self.note_btn = QPushButton("")
        self.note_btn.setObjectName("Outline")
        self.note_btn.clicked.connect(self._note_action)
        self._note_cb = None
        nb.addWidget(self.note, 1)
        nb.addWidget(self.note_btn)
        self.note_box = QFrame()
        self.note_box.setLayout(nb)
        self.note_box.hide()
        lay.addWidget(self.note_box)
        self.table = self.page.ui.make_table(self.COLS, stretch_col=None, numeric_cols=tuple(range(4, 13)))
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)     # 列宽可以拖；名称默认够宽，鼠标停上去看全称
        hh.setStretchLastSection(False)
        for c, wd in enumerate(self.WIDTHS):
            need = hh.fontMetrics().horizontalAdvance(self.COLS[c]) + 28
            self.table.setColumnWidth(c, max(wd, need))
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.horizontalHeaderItem(6).setToolTip(tr("库存够卖 = 现在的库存按日均还能卖几天"))
        self.table.horizontalHeaderItem(11).setToolTip(tr("订后够卖 =（库存 + 已订和加的箱数 × 每箱件数）÷ 日均"))
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked |
                                   QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed)
        self.table.horizontalHeaderItem(self.ADD).setToolTip(tr("点 − / ＋ 改 1 箱，双击直接输入，0 = 不加"))
        self.table.itemChanged.connect(self._edited)
        from erp_widgets import StepperDelegate     # 加几箱：− / ＋ 点一下改 1 箱
        StepperDelegate.install(self.table, self.ADD)
        import product_images as PI
        PI.add_thumbs(self.table, 0, 1, self.page.settings)
        from erp_widgets import HeaderFilter        # 右键表头按列筛选（和搜索框、两个勾选一起生效）
        self._base_hide = {}
        self.hf = HeaderFilter(self.table, apply=self._filter,
                               base_hidden=lambda r: self._base_hide.get(r, False))
        lay.addWidget(self.table, 1)
        btns = QHBoxLayout()
        b_sug = QPushButton(tr("按销量推荐补齐起订量"))
        b_sug.setToolTip(tr("按日均销量从高到低排：卖得快、加了以后也不会压太久的排前面。「按销量推荐」只加加完后库存够卖不超过 {0} 天的商品（配货设置里的凑单天数）。",
                            int(self.page.fill_cfg().get("max_stock_days") or 60)))
        b_sug.setObjectName("Outline")
        b_sug.clicked.connect(self.suggest)
        b_clear = QPushButton(tr("清空这家的"))
        b_clear.clicked.connect(self.clear)
        btns.addWidget(b_sug)
        btns.addWidget(b_clear)
        btns.addStretch()
        cancel = QPushButton(tr("取消"))
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton(tr("加入订单"))
        self.ok.setObjectName("Primary")
        self.ok.clicked.connect(self.apply)
        btns.addWidget(cancel)
        btns.addWidget(self.ok)
        lay.addLayout(btns)
        self.c_sup.currentIndexChanged.connect(lambda _: self.load())
        self.c_store.currentIndexChanged.connect(lambda _: self.load())
        self.search.textChanged.connect(lambda _: self._filter())
        self.only_sell.toggled.connect(lambda _: self._filter())
        self.only_new.toggled.connect(lambda _: self._filter())
        self.load()

    # ---- 数据 ----
    def _sc(self):
        p = self.c_sup.currentData()
        return next((x for x in self.page.calc["schede"] if x["path"] == p), None)

    def _lines(self, sc, sid):
        return self.page.colli.get(sc["path"], {}).get(sid, {})

    def load(self):
        sc, sid = self._sc(), self.c_store.currentData()
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        self.cands = []
        if not sc or sid is None:
            self._update_state()
            return
        if sid not in sc["sheets"]:
            self.state.setText(tr("这个 SCHEDA 里没有 {0} 的页，这家店不能从这个供应商订货", S.STORE_SHEETS.get(sid, sid)))
            return
        self.cands = S.add_candidates(sc, sid, self.page.calc["demand"], self._lines(sc, sid))
        self._filling = True
        self.table.setRowCount(len(self.cands))
        for r, c in enumerate(self.cands):
            self._fill_row(r, c, sc, sid)
        self._filling = False
        self.table.setSortingEnabled(True)
        self._filter()
        self._update_state()

    def _fill_row(self, r, c, sc, sid):
        it = c["item"]
        add = self.adds.get((sc["path"], sid, c["row"]), 0)
        da = S.days_after(c, add)

        def days(v):
            return "∞" if v == float("inf") else f"{v:.0f}"

        ds = c.get("days_stock")
        total = c["ordered"] + add
        vals = [(it["desc"], it["desc"]), (str(it.get("ean") or ""), str(it.get("ean") or "")),
                (str(S.item_code(it)), str(S.item_code(it))),
                (c["tier"], _TIER_RANK.get(c["tier"], 9)), (f"{c['daily']:.2f}", c["daily"]), (f"{c['inv']:g}", c["inv"]),
                (S.days_text(ds), 1e12 if ds is None or math.isinf(ds) else ds),
                (f"{c['ordered']:g}" if c["ordered"] else "", c["ordered"]),
                (f"{it['pack']:g}", it["pack"]), (f"{c['box']:,.2f}", c["box"]), (f"{add:g}" if add else "", add),
                (days(da) if total else "", (1e12 if math.isinf(da) else da) if total else -1),
                (f"{add * c['box']:,.2f}" if add else "", add * c["box"])]
        for k, (text, key) in enumerate(vals):
            item = _SortItem(text)
            item.setData(KEY_ROLE, key)
            flags = item.flags() & ~Qt.ItemIsEditable
            if k == self.ADD:
                flags |= Qt.ItemIsEditable
                item.setToolTip(tr("点 − / ＋ 改 1 箱，双击直接输入，0 = 不加"))
                if add:
                    item.setForeground(QColor(T("accent")))
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)
            if k >= 3:
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            item.setFlags(flags)
            if k == 0:
                item.setData(DI_ROLE, c["row"])
                item.setToolTip(f"{it['desc']}\nEAN {it.get('ean') or '—'} · {tr('编号')} {S.item_code(it)}")
            self.table.setItem(r, k, item)
        if add and da > float(self.page.fill_cfg().get("max_stock_days") or 60):
            self.table.item(r, self.ADD + 1).setForeground(QColor(T("warn")))
            self.table.item(r, self.ADD + 1).setToolTip(tr("加完以后库存要很久才卖得完"))

    def _filter(self):
        q = self.search.text().strip().lower()
        sc, sid = self._sc(), self.c_store.currentData()
        by_row = {c["row"]: c for c in self.cands}
        base = {}
        for r in range(self.table.rowCount()):
            c = by_row.get(self.table.item(r, 0).data(DI_ROLE))
            if c is None:
                continue
            it = c["item"]
            added = self.adds.get((sc["path"], sid, c["row"]), 0) if sc else 0
            hide = False
            if self.only_sell.isChecked() and c["daily"] <= 0 and not added:
                hide = True
            if self.only_new.isChecked() and c["ordered"] > 0 and not added:
                hide = True
            if q and q not in f"{S.item_code(it)} {it.get('ean', '')} {it['desc']}".lower():
                hide = True
            base[r] = hide
            if not hide and self.hf.active():
                hide = not self.hf.accepts(r)
            self.table.setRowHidden(r, hide)
        self._base_hide = base

    def _edited(self, item):
        if self._filling or item.column() != self.ADD:
            return
        row = self.table.item(item.row(), 0).data(DI_ROLE)
        text = item.text().strip().replace(",", ".")
        try:
            n = float(text or 0)
            if n < 0 or n != int(n):
                raise ValueError
            n = int(n)
        except ValueError:
            self.msg(tr("箱数要填 0 或正整数"), "err")
            n = None
        # 等编辑框关掉以后再重画这一行（编辑中途换掉格子会让程序卡住）
        QTimer.singleShot(0, lambda: self._set_add(row, n))

    def _set_add(self, row, n):
        sc, sid = self._sc(), self.c_store.currentData()
        if not sc:
            return
        key = (sc["path"], sid, row)
        if n is not None:
            if n > 0:
                self.adds[key] = n
            else:
                self.adds.pop(key, None)
        self._refresh_row(row)
        self._update_state()

    def _refresh_row(self, row):
        sc, sid = self._sc(), self.c_store.currentData()
        c = next((x for x in self.cands if x["row"] == row), None)
        if c is None:
            return
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0) and self.table.item(r, 0).data(DI_ROLE) == row:
                sorting = self.table.isSortingEnabled()
                self.table.setSortingEnabled(False)
                self._filling = True
                self._fill_row(r, c, sc, sid)
                self._filling = False
                self.table.setSortingEnabled(sorting)
                break

    def _update_state(self):
        sc, sid = self._sc(), self.c_store.currentData()
        if not sc or sid is None:
            self.state.setText("")
            return
        items = {it["row"]: it for it in sc["items"]}
        cur = dict(self._lines(sc, sid))
        c0, a0 = S._totals(cur, items)
        new = dict(cur)
        n_add = 0
        for (p, s_, row), n in self.adds.items():
            if p == sc["path"] and s_ == sid:
                new[row] = new.get(row, 0) + n
                n_add += n
        c1, a1 = S._totals(new, items)
        mc, ma = sc.get("moq_colli") or 0, sc.get("moq_amount") or 0
        need = S.moq_label(S.sc_moq(sc), mark=False)
        ok = not math.isinf(mc) and S._satisfied(c1, a1, mc, ma)
        gap = []
        if mc and not math.isinf(mc) and c1 < mc:
            gap.append(tr("{0:g} 箱", mc - c1))
        if ma and a1 < ma:
            gap.append(f"€{ma - a1:,.2f}")
        txt = tr("<b>{0} · {1}</b>　现在 {2:g} 箱 / €{3:,.2f}　起订 {4}", S.STORE_SHEETS.get(sid, sid), sc["name"], c0, a0, need)
        if n_add:
            txt += tr("　→　加 {0:g} 箱后 <b>{1:g} 箱 / €{2:,.2f}</b>", n_add, c1, a1)
        txt += "　" + (tr("<b>✔ 够起订量</b>") if ok else tr("还差 <b>{0}</b>", tr(" 和 ").join(gap)) if gap else "")
        self.state.setText(txt)
        kind = "ok" if ok else "warn"
        self.state.setStyleSheet(f"background:{T(kind + '_soft')}; color:{T(kind)}; padding:8px 12px; border-radius:8px;")
        total = sum(self.adds.values())
        self.ok.setText(tr("加入订单（{0} 箱）", total) if total else tr("加入订单"))
        self.ok.setEnabled(bool(total))

    def msg(self, text, kind="info", action=None, callback=None):
        """在窗口里显示一条提示；action / callback：提示旁边的按钮"""
        self.note.setText(text)
        self.note_box.setStyleSheet(f"QFrame {{ background:{T(kind + '_soft')}; border-radius:8px; }}"
                                    f"QLabel {{ color:{T(kind)}; background:transparent; padding:6px 10px; }}")
        self._note_cb = callback
        self.note_btn.setVisible(bool(action))
        if action:
            self.note_btn.setText(action)
        self.note_box.show()

    def _note_action(self):
        cb, self._note_cb = self._note_cb, None
        self.note_btn.hide()
        if cb:
            cb()

    def _apply_suggestion(self, sc, sid, got):
        for row, n in got.items():
            key = (sc["path"], sid, row)
            self.adds[key] = self.adds.get(key, 0) + n
        self.load()
        self.msg(tr("已按销量推荐加 {0} 个商品、{1:g} 箱，表里标蓝的就是，可以再改。", len(got), sum(got.values())), "ok")

    # ---- 按钮 ----
    def suggest(self):
        sc, sid = self._sc(), self.c_store.currentData()
        if not sc or sid not in sc["sheets"]:
            return
        cur = dict(self._lines(sc, sid))
        for (p, s_, row), n in self.adds.items():
            if p == sc["path"] and s_ == sid:
                cur[row] = cur.get(row, 0) + n
        limit = float(self.page.fill_cfg().get("max_stock_days") or 60)
        got = S.suggest_fill(sc, sid, self.page.calc["demand"], cur, limit)
        if got == {}:
            self.msg(tr("已经够起订量了，不用再加。"), "ok")
            return
        if got:
            self._apply_suggestion(sc, sid, got)
            return
        # 天数限制内凑不齐：不管天数再推荐一次（还是先加加完最快卖完的），告诉用户要压多久
        loose = S.suggest_fill(sc, sid, self.page.calc["demand"], cur, float("inf"))
        if not loose:
            self.msg(tr("这家店在这个供应商卖得动的商品不够凑起订量，可以自己在表里加，或者让它并到 BMS。"), "warn")
            return
        cands = {c["row"]: c for c in self.cands}
        worst = max((S.days_after(cands[r], n) for r, n in loose.items() if r in cands), default=0)
        self.msg(tr("在「加完最多够卖 {0:g} 天」的限制内凑不齐：这家店这些商品库存都还很足。不管天数的话，推荐加 {1} 个商品、{2:g} 箱，加完最久要 <b>{3:.0f} 天</b>才卖得完。",
                    limit, len(loose), sum(loose.values()), worst), "warn",
                 tr("仍然按销量推荐"), lambda: self._apply_suggestion(sc, sid, loose))

    def clear(self):
        sc, sid = self._sc(), self.c_store.currentData()
        if not sc:
            return
        for key in [k for k in self.adds if k[0] == sc["path"] and k[1] == sid]:
            self.adds.pop(key)
        self.load()

    def apply(self):
        by_path = {sc["path"]: sc for sc in self.page.calc["schede"]}
        paths = set()
        for (path, sid, row), n in self.adds.items():
            sc = by_path.get(path)
            if not sc or n <= 0:
                continue
            cur = self.page.colli.get(path, {}).get(sid, {}).get(row, 0)
            self.page.set_qty(sc, sid, row, cur + n, refresh=False)
            paths.add(path)
        for p in paths:
            self.page.lines_changed(p)
        self.accept()


class DetailWindow(ToolWindow):
    months_ready = Signal(object)        # 近两年每月销量读好了（后台线程 → 界面）
    transit_ready = Signal(object)       # 在途读好了（order_record）
    oldrec_ready = Signal(object)        # 2025-01-08 以前有（错的）入库记录的商品读好了

    def __init__(self, page):
        super().__init__(page.win, tr("订货明细"), (1400, 860))
        self.page = page
        import reorder_service as _R
        self._m24, self._m24_state, self._m24_keys, self._m24_token = {}, {}, _R.month_keys(24), 0
        self.months_ready.connect(self._months_arrived)
        self.transit_ready.connect(self._transit_arrived)
        self.oldrec_ready.connect(self._oldrec_arrived)
        self._oldrec = {}             # (门店, 商品编号) → (最早那天, 几条, 合计件数)
        self.transit, self._tr_token = None, 0
        self.ui = page.ui
        self.detail = []
        self.pos = []
        self.sort_col, self.sort_order = 0, Qt.AscendingOrder
        self._filling = False
        self._shown = 0
        self.cur_di = None
        self._origin_sid = None              # 原来在审的门店（详情栏点别的店跳过去之前那家，2026-12-04 用户：会忘了原来在审哪家）
        self._drawer_view = None             # (选中的行, 正在看的别的门店)：详情栏点了各店库存里的别的门店（只是看）
        self._view_sid = None         # 详情栏现在显示的是哪家店
        self._loading = False         # 正在分批填表（填完前不筛选、不排序）
        self._load_token = 0
        self._pending_filter = None

        root = QWidget()
        root.setObjectName("Dialog")
        self.setCentralWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        # ---- 工具条（一行）----
        # 门店 | 供应商 | 搜索 | 看哪些（下拉） ……  加商品凑单 | 恢复建议值 | 更多 ▾（显示哪些列、导出 Excel）
        # 按钮少、筛选收进一个下拉框，一行放得下，窗口不会被撑得比屏幕宽
        bar = QFrame()
        bar.setObjectName("TopBar")
        tb = QHBoxLayout(bar)
        tb.setContentsMargins(16, 8, 16, 8)
        tb.setSpacing(8)
        # 2026-11-26 用户：同事更喜欢在订单文件里改 → 默认「订单表」（和 SCHEDA 一样的样子），原来的列表先留着
        from page_kit import Seg
        if not self.page.cfg.get("detail_list_v1"):      # 2026-11-26 用户：订单表效果一般，默认回到列表（一次）
            self.page.cfg["detail_view"] = "list"
            self.page.cfg["detail_list_v1"] = True
        self._view = self.page.cfg.get("detail_view", "list")
        self.view_seg = Seg([("sheet", tr("订单表")), ("list", tr("列表"))], self._view,
                            tip=tr("订单表 = 和订单文件一样的样子（一家供应商、一家店一页）；列表 = 全部商品一行一行"))
        self.view_seg.changed.connect(self.set_view)
        tb.addWidget(self.view_seg)
        tb.addSpacing(6)
        self._list_tools = []
        self.store_group = QButtonGroup(self)
        self.store_group.setExclusive(True)
        b = QPushButton(tr("全部门店"))
        b.setObjectName("Chip")
        b.setCheckable(True)
        b.setChecked(True)
        self.store_group.addButton(b)
        b.setProperty("sid", ALL)
        tb.addWidget(b)
        for sid, name in S.STORE_SHEETS.items():
            b = QPushButton(name)
            b.setObjectName("Chip")
            b.setCheckable(True)
            b.setProperty("sid", sid)
            b.setProperty("name", name)
            self.store_group.addButton(b)
            tb.addWidget(b)
        self._list_tools += list(self.store_group.buttons())
        self.store_group.buttonClicked.connect(lambda _b: self._filter())
        self.store_group.buttonClicked.connect(lambda _b: self._set_origin(None))   # 自己点门店按钮 = 换了要审的店
        for c in self.store_group.buttons():
            c.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)   # 文字长（英文）时不被挤掉
            bf = c.font()
            bf.setBold(True)       # 选中时是粗体，按粗体留宽度
            c.setMinimumWidth(QFontMetrics(bf).horizontalAdvance(c.text()) + 28)
        tb.addSpacing(6)
        self.f_sup = QComboBox()
        self.f_sup.setMinimumWidth(130)
        self.f_sup.setMaximumWidth(240)
        self.f_sup.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.f_sup.setMinimumContentsLength(10)
        self.f_sup.currentIndexChanged.connect(self._filter)
        self.f_sup.currentIndexChanged.connect(lambda _i: self._paint_chips())
        tb.addWidget(self.f_sup)
        self.f_text = QLineEdit()
        self.f_text.setPlaceholderText(tr("编号、条码或名称"))
        self.f_text.setMinimumWidth(90)
        self.f_text.setMaximumWidth(200)
        self.f_text.textChanged.connect(self._filter)
        tb.addWidget(self.f_text)
        # 看哪些：一个下拉框代替原来四个开关
        self.f_view = QComboBox()
        for key, text in VIEWS:
            self.f_view.addItem(tr(text), key)
        self.f_view.setToolTip(tr("只看要订的：订货箱数大于 0 的商品。只看紧急缺货：库存（含在途）够卖不到 7 天的商品，订不起来时可以安排调货"))
        self.f_view.currentIndexChanged.connect(self._filter)
        tb.addWidget(self.f_view)
        self._list_tools += [self.f_sup, self.f_text, self.f_view]
        tb.addStretch()
        b_add = QPushButton(tr("加商品凑单"))
        b_add.setToolTip(tr("同一个供应商、同一家店：把没被选进来但卖得快的商品加进订单，凑够起订箱数或金额"))
        b_add.clicked.connect(self.add_items)
        tb.addWidget(b_add)
        self.btn_reset = QPushButton(tr("恢复建议值"))
        self.btn_reset.setToolTip(tr("把当前筛选出来的行恢复成系统建议的箱数"))
        self.btn_reset.clicked.connect(self.reset_shown)
        tb.addWidget(self.btn_reset)
        self._list_tools.append(self.btn_reset)
        self.b_mark = QPushButton(tr("标颜色") + " ▾")
        self.b_mark.setToolTip(tr("给选中的行标颜色（像 Excel）：有问题、要核对的标出来；「标记」列可以按颜色排序、右键表头按颜色筛选。"
                                 "右键格子可以只标这一格"))
        self.b_mark.clicked.connect(lambda: self._mark_button_menu(self.b_mark))
        tb.addWidget(self.b_mark)
        self._list_tools.append(self.b_mark)
        more = QPushButton(tr("更多") + " ▾")
        more.setToolTip(tr("显示哪些列、导出 Excel"))
        more.clicked.connect(lambda: self._more_menu(more))
        tb.addWidget(more)
        v.addWidget(bar)
        # 载入进度：上万行分批填，窗口不卡；填完自动隐藏
        lb = QFrame()
        lh = QHBoxLayout(lb)
        lh.setContentsMargins(16, 6, 16, 6)
        lh.setSpacing(10)
        self.load_lbl = QLabel(tr("正在载入订货明细…"))
        self.load_lbl.setObjectName("Faint")
        self.load_bar = QProgressBar()
        self.load_bar.setTextVisible(False)
        self.load_bar.setFixedHeight(6)
        lh.addWidget(self.load_lbl)
        lh.addWidget(self.load_bar, 1)
        self.load_box = lb
        lb.hide()
        v.addWidget(lb)

        # ---- 表格 + 详情栏 ----
        mid = QHBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(0)
        d0 = (self.page.calc or {}).get("days") or [30, 60, 90, 180]
        # 和订单文件一样的列用文件里的表头（同事看惯了），中文意思放在鼠标提示里
        self.table = self.ui.make_table(_perm([tr("供应商"), tr("门店"), tr("判断"), "Cod.Art.", "Codice EAN",
                                               "Descrizione Prodotto", "GIA"] + [f"ROT.{n}d" for n in d0[:4]] +
                                              [tr("库存够卖（天）"), "PZ*COLLI", "PREZZO NETTO", tr("建议件数"), tr("建议（箱）"),
                                               "Colli", "IMPORTO", "Livello", tr("周期"), tr("日均"), tr("目标库存"),
                                               "MEDIA MENS.", tr("需求（件）")] + [f"GIA.{i}" for i in range(6)] +
                                              ["GIA-period", "period_sales", tr("到货后够卖（天）"),
                                               tr("调货"), tr("变化（箱）"), tr("原因"), "Codice Fornitore", tr("在途箱数"),
                                               "NO.", "Qtà Ordine", "ULT. ARRIVO", "QTA ULT. ARR.", "ULT. VENDITA",
                                               "Immagine", tr("标记")]),
                                        numeric_cols=[_col(k) for k in list(range(6, 18)) + [19, 20, 21, 32, 34, 37, 38, 39, 41]
                                                      + _EXTRA])
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed |
                                   QAbstractItemView.AnyKeyPressed)
        self.table.setFocusPolicy(Qt.StrongFocus)
        # 像 Excel：可以选好几行（Shift / Ctrl），Delete 清零、Ctrl+V 粘贴一列箱数
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        from erp_widgets import WrapHeader
        hh = WrapHeader.install(self.table)          # 列名放不下自动分行（最多 3 行）
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setStretchLastSection(False)
        import product_images as PI          # 图片单独一列（和订单文件一样放在前面），只下载看得见的行
        self._images = bool(self.page.settings.get("show_images", True))
        self.thumb = PI.ThumbDelegate(self.table, _col(4), THUMB0, self.page.settings) if self._images else None
        if self.thumb is not None:
            self.table.setItemDelegateForColumn(_col(IMG_K), self.thumb)
        self._zoom = 1.0
        for c, wd in enumerate(_perm((130, 104, 84, 76, 132, 270, 56, 50, 50, 50, 50, 62, 56, 62, 62, 66, 76, 72, 46, 46, 56, 56,
                                      56, 56, 54, 54, 54, 54, 54, 54, 70, 76, 80, 160, 110, 380, 96, 56,
                                      46, 60, 88, 66, 88, THUMB0 + 10, 76))):
            hdr = self.table.horizontalHeaderItem(c)
            need = hh.word_width(hdr.text() if hdr else "")       # 最长的一个词放得下就行，其余的分行
            self.table.setColumnWidth(c, max(wd, need))
        self.table.horizontalHeaderItem(EDIT_COL).setText("Colli ✎")
        for k, tip in ((38, tr("订单文件里的编号")), (IMG_K, tr("商品图片：鼠标停在图上看大图，双击看商品详情")), (3, tr("商品编号")), (4, tr("条码")), (5, tr("名称")),
                       (12, tr("每箱件数")), (39, tr("订几件 = 订货箱数 × 每箱件数")), (13, tr("件价")),
                       (17, tr("金额")), (6, tr("本店库存")), (40, tr("最后一次到货的日期")),
                       (41, tr("最后一次到货的件数")), (42, tr("最后一次卖出的日期")), (18, tr("销量等级")),
                       (7, tr("近 30 天销量")), (8, tr("近 60 天销量")), (9, tr("近 90 天销量")), (10, tr("近 180 天销量"))):
            self.table.horizontalHeaderItem(_col(k)).setToolTip(tip)
        self.table.horizontalHeaderItem(EDIT_COL).setToolTip(_edit_tip())
        self.table.horizontalHeaderItem(_col(18)).setToolTip(tr("销量等级：A 卖得快，B 一般，C 卖得慢"))
        self.table.horizontalHeaderItem(_col(15)).setToolTip(tr("系统按销量和库存算出来的箱数（调货、手动改之前），和「订货箱数」对比"))
        self.table.horizontalHeaderItem(DEC_COL).setToolTip(
            tr("这一行怎么处理：不订 / 照建议订 / 多订 / 少订（和原建议比）/ 建议调货。鼠标停在格子上看为什么"))
        self.table.horizontalHeaderItem(TRANSFER_COL).setToolTip(
            tr("门店间调货：从哪家门店调进几件（调进来的就少订）。双击可以改：选调出门店、调几件，或者不调（比如过季品）"))
        self.table.cellDoubleClicked.connect(self._edit_transfer)     # 双击「调货」：选调出门店、填件数
        self.table.cellDoubleClicked.connect(self._open_transit)      # 双击「在途箱数」：看是哪几张单、标到货
        self.table.cellDoubleClicked.connect(self._open_card)         # 双击商品编号 / 条码 / 名称：商品详情
        self.table.extra_menu = self._mark_menu                       # 右键格子：标颜色（在复制前面）
        self.table.horizontalHeaderItem(_col(MARK_K)).setToolTip(
            tr("颜色标记：点表头按颜色排序，右键表头按颜色筛选；鼠标停在格子上看是谁标的、备注"))
        LM.prune(self.page.cfg)
        self.table.horizontalHeaderItem(TRANSFER_COL).setText(tr("调货") + " ✎")
        self.table.horizontalHeaderItem(CHANGE_COL).setToolTip(tr("订货箱数 − 建议箱数，括号里是为什么变：调货 / 手动改"))
        self.table.horizontalHeaderItem(REASON_COL).setToolTip(tr("系统为什么这么建议：库存够卖几天、订货周期里大约卖多少"))
        self.table.horizontalHeaderItem(TRANSIT_COL).setToolTip(
            tr("在途箱数：已经订了、还没到货的箱数（采购订单跟踪里没到货的单 + RECORD ORDINE 里的订单文件）。"
               "订单跟踪设置里「建议量扣掉在途」打开时（默认）已经从建议里扣掉了；鼠标停在格子上看是哪几张单"))
        self.table.horizontalHeaderItem(_col(11)).setToolTip(tr("库存够卖 = 本店库存 ÷ 日均（账面库存是负数时按 0 算）。总仓采购、检查订货清单、DETERSIVO采购都是这个算法"))
        self.table.horizontalHeaderItem(AFTER_COL).setToolTip(
            tr("到货后够卖 =（库存 + 订的货 + 调进来的 − 调给别的店的）÷ 日均：这次订的货和调的货都到了以后能卖几天；超过凑单天数标黄，可能压货"))
        for k, tip in ((22, tr("月均：新算法 = 日均（加权 + 季节）× 30；原程序算法 = 最长周期销量 ÷ 月数（默认 180 天 ÷ 6）")),
                       (23, tr("需求：新算法 = 日均 × 要备的天数（订货周期 × 等级系数 + 到货天数），不含安全库存；原程序算法 = 90 天日均 × 订货周期")),
                       (24, tr("GIA.0 = BMS 总仓库存；GIA.1 ~ GIA.5 = 各门店库存")),
                       (30, tr("GIA-period = 本店库存（负数按 0）− period_sales")),
                       (31, tr("period_sales = 第 3 个周期（默认 90 天）的销量"))):
            self.table.horizontalHeaderItem(_col(k)).setToolTip(tip)
        for i in range(1, 6):
            self.table.horizontalHeaderItem(_col(24 + i)).setToolTip(
                tr("GIA.{0} = {1} 的库存", i, S.STORE_SHEETS.get(i, "")))
        # 列可以拖动换位置（例如把「每箱件数」拖到前面）；顺序和宽度记在 settings.json，下次打开照旧
        hh.setSectionsMovable(True)
        hh.setFirstSectionMovable(True)
        self._col_timer = QTimer(self)
        self._col_timer.setSingleShot(True)
        self._col_timer.setInterval(400)
        self._col_timer.timeout.connect(self._save_columns)
        self._restore_columns()
        hh.sectionMoved.connect(lambda *_: self._col_timer.start())
        hh.sectionResized.connect(lambda *_: self._col_timer.start())
        hh.setContextMenuPolicy(Qt.CustomContextMenu)
        hh.customContextMenuRequested.connect(self._header_menu)
        hh.setToolTip(tr("点表头排序；右键表头按这一列筛选；拖动表头可以换列的位置"))
        from erp_widgets import ColumnChooser
        self.cols = ColumnChooser(self.table, self.page.cfg, "detail_cols", _ORDER, lambda: save_settings(self.page.settings),
                                  _DEFAULT_HIDDEN, ver=5)
        hh.setSectionsClickable(True)
        hh.setSortIndicatorShown(True)
        hh.setSortIndicator(0, Qt.AscendingOrder)
        hh.sectionClicked.connect(self._sort_by)
        # 右键表头：按这一列筛选（像 Excel），和上面的门店按钮 / 搜索 / 「看哪些」一起生效
        from erp_widgets import HeaderFilter
        self._base_hide = {}
        self.hf = HeaderFilter(self.table, apply=self._filter, own_menu=False, sort=self._sort_menu,
                               base_hidden=lambda r: self._base_hide.get(r, False),
                               extra=[(tr("恢复默认列顺序"), self._reset_order),
                                      (tr("显示哪些列…"), lambda: self.cols.menu(self.hf.last_pos))])
        self.table.itemChanged.connect(self._cell_edited)
        from erp_widgets import StepperDelegate     # 订货箱数：− / ＋ 点一下改 1 箱（2026-11-07 用户）
        self._stepper = StepperDelegate.install(self.table, EDIT_COL)
        self._stepper.closeEditor.connect(self._editor_closed)       # 回车：跳到下一行（像 Excel）
        self._undo = []               # 改箱数的撤销记录：[[(明细下标, 原来的箱数), …], …]
        self._batch = False
        self._editing = False          # 正在改箱数（改完自己重画详情栏，routes_changed 不用再画一次）
        self._keys = _ExcelKeys(self)
        self.table.installEventFilter(self._keys)
        self.table.viewport().installEventFilter(self)              # Ctrl + 滚轮缩放
        # 选中一行 → 详情栏：按住方向键连翻时只画停下来的那一行（2026-12-02 用户：上下翻卡顿）
        self._sel_timer = QTimer(self)
        self._sel_timer.setSingleShot(True)
        self._sel_timer.setInterval(30)
        self._sel_timer.timeout.connect(lambda: self._select_row(self.table.currentRow()))
        self.table.currentCellChanged.connect(lambda r, c, pr, pc: self._row_changed(r))
        mid.addWidget(self.table, 1)
        mid.addWidget(self._build_drawer())
        mw = QWidget()
        mw.setLayout(mid)
        from PySide6.QtWidgets import QStackedWidget
        from order_sheet import OrderSheet
        self.sheet = OrderSheet(self)
        self.views = QStackedWidget()
        self.views.addWidget(self.sheet)
        self.views.addWidget(mw)
        v.addWidget(self.views, 1)

        # ---- 状态栏 ----
        sb = QFrame()
        sb.setObjectName("StatusBar")
        sh = QHBoxLayout(sb)
        sh.setContentsMargins(16, 7, 16, 7)
        self.status_l = QLabel("")
        self.status_l.setObjectName("StatusText")
        self.status_r = QLabel("")
        self.status_r.setObjectName("StatusText")
        sh.addWidget(self.status_l, 1)
        sh.addWidget(self.status_r)
        # 紧急缺货调货（2026-11-26 用户：起订量检查红格 = 这张单订不起来、里面有紧急缺货的商品 → 点进来只给这些商品调货）
        from erp_widgets import CountButton
        self.b_urgent = CountButton(tr("紧急缺货调货"), 0, tone="err")
        self.b_urgent.setToolTip(tr("给现在这家门店（和供应商）的紧急缺货商品安排调货：每个商品从多出来最多的门店调，"
                                    "先列出来确认，可以撤销。紧急缺货 = 库存（含在途）够卖不到 7 天"))
        self.b_urgent.clicked.connect(self.urgent_transfer)
        self.b_urgent.hide()
        self.b_urgent_undo = QPushButton(tr("撤销调货"))
        self.b_urgent_undo.setObjectName("Link")
        self.b_urgent_undo.clicked.connect(self.undo_urgent_transfer)
        self.b_urgent_undo.hide()
        self._urgent_undo = None
        sh.addWidget(self.b_urgent_undo)
        sh.addWidget(self.b_urgent)
        self.b_undo = QPushButton(tr("撤销"))
        self.b_undo.setObjectName("Link")
        self.b_undo.setToolTip(tr("撤销上一次改的箱数（Ctrl+Z）"))
        self.b_undo.clicked.connect(self.undo_boxes)
        self.b_undo.hide()
        sh.insertWidget(2, self.b_undo)
        # 右下角：详情栏开关 + 缩放（和 Excel 右下角一样）
        self._zoom_box = QWidget()
        zh = QHBoxLayout(self._zoom_box)
        zh.setContentsMargins(12, 0, 0, 0)
        zh.setSpacing(6)
        self.b_drawer = QPushButton(tr("详情栏"))
        self.b_drawer.setCheckable(True)
        self.b_drawer.setToolTip(tr("右边的商品详情栏：关掉后表格更宽，一屏看更多列"))
        self.b_drawer.toggled.connect(self._toggle_drawer)
        zh.addWidget(self.b_drawer)
        zh.addSpacing(6)
        b_out, b_in = QPushButton("−"), QPushButton("+")
        for b in (b_out, b_in):
            b.setFixedSize(28, 26)
            b.setStyleSheet("QPushButton { padding: 0; min-height: 0; font-size: 15px; font-weight: 600; }")
            b.setCursor(Qt.PointingHandCursor)
        b_out.setToolTip(tr("缩小（Ctrl −，或按住 Ctrl 滚滚轮）"))
        b_in.setToolTip(tr("放大（Ctrl +，或按住 Ctrl 滚滚轮）"))
        b_out.clicked.connect(lambda: self.zoom_by(-ZOOM_STEP))
        b_in.clicked.connect(lambda: self.zoom_by(ZOOM_STEP))
        self.zoom_slider = QSlider(Qt.Horizontal)
        self.zoom_slider.setRange(int(ZOOM_MIN * 100), int(ZOOM_MAX * 100))
        self.zoom_slider.setSingleStep(10)
        self.zoom_slider.setPageStep(10)
        self.zoom_slider.setFixedWidth(100)
        self.zoom_slider.setValue(100)
        self.zoom_slider.valueChanged.connect(lambda val: self.zoom_to(val / 100.0))
        self.zoom_lbl = QPushButton("100%")
        self.zoom_lbl.setFixedSize(54, 26)
        self.zoom_lbl.setStyleSheet("QPushButton { padding: 0; min-height: 0; }")
        self.zoom_lbl.setCursor(Qt.PointingHandCursor)
        self.zoom_lbl.setToolTip(tr("点一下回到 100%（Ctrl 0）"))
        self.zoom_lbl.clicked.connect(lambda: self.zoom_to(1.0))
        for x in (b_out, self.zoom_slider, b_in, self.zoom_lbl):
            zh.addWidget(x)
        sh.addWidget(self._zoom_box)
        self._list_tools.append(self._zoom_box)
        v.addWidget(sb)
        for seq, fn in ((QKeySequence.ZoomIn, lambda: self.zoom_by(ZOOM_STEP)), ("Ctrl+=", lambda: self.zoom_by(ZOOM_STEP)),
                        (QKeySequence.ZoomOut, lambda: self.zoom_by(-ZOOM_STEP)), ("Ctrl+0", lambda: self.zoom_to(1.0))):
            sc_ = QShortcut(QKeySequence(seq), self.table)
            sc_.setContext(Qt.WidgetWithChildrenShortcut)
            sc_.activated.connect(fn)
        _apply = self.cols.apply                      # 藏 / 显示图片列时行高跟着变
        self.cols.apply = lambda: (_apply(), self._apply_rows())
        show = self.page.cfg.get("detail_drawer", True)
        self.b_drawer.setChecked(bool(show))
        self.drawer.setVisible(bool(show))
        self._apply_zoom(float(self.page.cfg.get("detail_zoom") or 1.0), scale_cols=False)
        self.set_view(self._view, save=False)

    # ---------- 缩放（像 Excel）/ 详情栏开关 ----------
    def eventFilter(self, obj, e):
        if obj is self.table.viewport() and e.type() == QEvent.Wheel and e.modifiers() & Qt.ControlModifier:
            d = e.angleDelta().y()
            if d:
                self.zoom_by(ZOOM_STEP if d > 0 else -ZOOM_STEP)
            return True
        return super().eventFilter(obj, e)

    def zoom_by(self, d):
        self.zoom_to(self._zoom + d)

    def zoom_to(self, z):
        z = round(max(ZOOM_MIN, min(ZOOM_MAX, z)), 2)
        if abs(z - self._zoom) < 1e-6:
            return
        self._apply_zoom(z)
        self.page.cfg["detail_zoom"] = z
        self._col_timer.start()                       # 列宽跟着变了：和列宽一起记下来

    def _apply_zoom(self, z, scale_cols=True):
        """字号、表头、小图、行高按比例；列宽跟着放大缩小（记的是缩放后的列宽，重开程序不会再乘一次）"""
        t = self.table
        ratio = z / self._zoom if self._zoom else 1.0
        self._zoom = z
        hh = t.horizontalHeader()
        if scale_cols and abs(ratio - 1) > 1e-6:
            hh.blockSignals(True)
            for c in range(t.columnCount()):
                t.setColumnWidth(c, max(24, int(round(t.columnWidth(c) * ratio))))
            hh.blockSignals(False)
        px = max(8, int(round(FONT0 * z)))
        t.setStyleSheet(f"QTableWidget {{ font-size: {px}px; }} "
                        f"QTableWidget::item {{ padding: 0px {max(3, int(round(6 * z)))}px; }}")
        hh.set_metrics(max(8, int(round(HEAD0 * z))), max(3, int(round(6 * z))), max(3, int(round(7 * z))))
        if self.thumb is not None:
            self.thumb.size = max(16, int(round(THUMB0 * z)))
        self._apply_rows()
        pct = int(round(z * 100))
        self.zoom_lbl.setText(f"{pct}%")
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(pct)
        self.zoom_slider.blockSignals(False)

    def _apply_rows(self):
        """行高：显示图片时按小图高度，图片列藏起来（或设置里关了图片）就和 Excel 一样矮"""
        z = self._zoom
        img = self.thumb is not None and not self.table.isColumnHidden(_col(IMG_K))
        h = max(int(round(30 * z)), self.thumb.size + 6) if img else max(20, int(round(30 * z)))
        self.table.verticalHeader().setDefaultSectionSize(h)

    def _toggle_drawer(self, on):
        self.drawer.setVisible(on)
        if self.page.cfg.get("detail_drawer", True) != bool(on):
            self.page.cfg["detail_drawer"] = bool(on)
            save_settings(self.page.settings)
        if on and self.table.currentRow() >= 0:
            self._select_row(self.table.currentRow())

    # ---------- 像 Excel 一样改箱数：回车下一行 / Delete / 粘贴 / 撤销 ----------
    def _editor_closed(self, _editor, hint):
        from PySide6.QtWidgets import QAbstractItemDelegate
        if hint == QAbstractItemDelegate.SubmitModelCache:          # 回车（Tab 交给表格自己）
            QTimer.singleShot(0, self._next_row)

    def _next_row(self):
        t = self.table
        r = t.currentRow()
        for r2 in range(r + 1, t.rowCount()):
            if not t.isRowHidden(r2):
                t.setCurrentCell(r2, EDIT_COL)
                t.scrollToItem(t.item(r2, EDIT_COL))
                return

    def _target_rows(self):
        """选中的行（看得见的，按表格里的顺序）；没选就是当前行"""
        t = self.table
        rows = sorted({ix.row() for ix in t.selectionModel().selectedRows()} | ({t.currentRow()} if t.currentRow() >= 0 else set()))
        return [r for r in rows if not t.isRowHidden(r) and t.item(r, 0) is not None]

    def _set_many(self, changes, done_text):
        """changes = [(明细下标, 新箱数)]：一次改好几行（记撤销）。两行以上、或有箱数特别大的，先弹确认"""
        changes = [(i, n) for i, n in changes if self._cur(self.detail[i][0], self.detail[i][2], self.detail[i][1]["row"]) != n]
        if not changes:
            self.flash(tr("箱数没有变化"))
            return False
        big = []
        for i, n in changes:
            sc, it, sid = self.detail[i]
            why = big_boxes(n, it["pack"], it["price"], self._sugg(sc, sid, it["row"]))
            if why:
                big.append(f"· {S.STORE_SHEETS.get(sid, sid)} · {it['desc'][:40]} → {n:g} " + tr("箱") + f"（{why}）")
        if len(changes) > 1 or big:
            amt = sum((n - self._cur(self.detail[i][0], self.detail[i][2], self.detail[i][1]["row"]))
                      * self.detail[i][1]["pack"] * self.detail[i][1]["price"] for i, n in changes)
            msg = tr("改 {0} 行的订货箱数，金额变化 €{1:+,.2f}。只改这次的订货（还没生成订单文件），改完可以撤销。", len(changes), amt)
            if big:
                msg += "\n\n" + tr("⚠ 这几行箱数很大，请核对：") + "\n" + "\n".join(big[:8]) + \
                       ("\n…" if len(big) > 8 else "")
            if QMessageBox.question(self, tr("改订货箱数"), msg) != QMessageBox.Yes:
                return False
        self._apply_boxes(changes, done_text)
        return True

    def _apply_boxes(self, changes, done_text, record=True):
        olds = []
        paths = set()
        self._batch = True
        self._editing = True
        try:
            for i, n in changes:
                sc, it, sid = self.detail[i]
                olds.append((i, self._cur(sc, sid, it["row"])))
                self.page.set_qty(sc, sid, it["row"], n, refresh=False)
                paths.add(sc["path"])
                self._show_qty(i)
            for p in paths:
                self.page.lines_changed(p)
        finally:
            self._batch = False
            self._editing = False
        if record:
            self._push_undo(olds)
        self._update_status()
        if self.cur_di is not None:
            self._select_row(self.pos[self.cur_di])
        self.flash(done_text)

    def _push_undo(self, olds):
        self._undo.append(olds)
        del self._undo[:-50]
        self.b_undo.setVisible(True)

    def undo_boxes(self):
        if not self._undo or self._loading:
            self.flash(tr("没有可以撤销的"))
            return
        olds = self._undo.pop()
        self._apply_boxes(olds, tr("已撤销（{0} 行）", len(olds)), record=False)
        self.b_undo.setVisible(bool(self._undo))

    def clear_boxes(self):
        rows = self._target_rows()
        ch = [(self.table.item(r, 0).data(DI_ROLE), 0) for r in rows]
        self._set_many([c for c in ch if c[0] is not None], tr("已清零 {0} 行", len(ch)))

    def paste_boxes(self):
        """从 Excel 复制一列箱数：从当前行往下（看得见的行）一行一个；只复制了一个数、又选了好几行 → 选中的行都填这个数"""
        try:
            vals = parse_boxes(QApplication.clipboard().text())
        except ValueError as e:
            k, cell = e.args
            self.flash(tr("第 {0} 行「{1}」不是箱数（要 0 或正数），没有粘贴", k, cell))
            return
        if not vals:
            self.flash(tr("剪贴板里没有箱数"))
            return
        t = self.table
        sel = self._target_rows()
        if len(vals) == 1 and len(sel) > 1:
            rows = sel
            vals = vals * len(sel)
        else:
            start = t.currentRow()
            rows = [r for r in range(max(0, start), t.rowCount()) if not t.isRowHidden(r)][:len(vals)]
        if not rows:
            return
        ch = [(t.item(r, 0).data(DI_ROLE), n) for r, n in zip(rows, vals)]
        extra = len(vals) - len(rows)
        text = tr("已粘贴 {0} 行", len(rows)) + (tr("（多出来的 {0} 个下面没有行了，没粘）", extra) if extra > 0 else "")
        self._set_many([c for c in ch if c[0] is not None], text)

    def set_view(self, key, save=True):
        """订单表 / 列表（记住上次用的）"""
        self._view = key if key in ("sheet", "list") else "list"
        sheet = self._view == "sheet"
        self.views.setCurrentIndex(0 if sheet else 1)
        for w in self._list_tools:
            w.setVisible(not sheet)
        self.status_l.setVisible(not sheet)          # 「显示 n / 总数 行」是列表的
        if sheet and self.page.calc and not self.sheet.sc:
            self.sheet.reload()
        if save:
            self.page.cfg["detail_view"] = self._view
            save_settings(self.page.settings)

    # ---------- 列顺序 / 宽度（记住） ----------
    def _restore_columns(self):
        cfg = self.page.cfg
        if cfg.get("detail_columns_ver") != _LAYOUT_VER:
            cfg.pop("detail_columns", None)        # 默认顺序重排过：旧的拖动顺序不用了（列宽保留）
            cfg["detail_columns_ver"] = _LAYOUT_VER
            save_settings(self.page.settings)
        saved = cfg.get("detail_columns")
        if isinstance(saved, list) and saved and TRANSIT_K not in saved:   # 2026-11-03 新加的「在途」：插在库存够卖后面
            saved.insert(saved.index(11) + 1 if 11 in saved else len(saved), TRANSIT_K)
        if isinstance(saved, list) and saved and IMG_K not in saved:       # 2026-12-01 新加的「图片」：插在 NO. 后面（和订单文件一样）
            saved.insert(saved.index(NO_K) + 1 if NO_K in saved else 0, IMG_K)
        if isinstance(saved, list) and saved and MARK_K not in saved:      # 2026-12-10 新加的「标记」：放最前面
            saved.insert(0, MARK_K)
        if not cfg.get("detail_img_col_v1"):          # 2026-12-01 图片挪到自己一列：条码列以前加宽放图，宽度不要了
            (cfg.get("detail_widths") or {}).pop("4", None)
            cfg["detail_img_col_v1"] = True
        hh = self.table.horizontalHeader()
        hh.blockSignals(True)
        for field, wd in (cfg.get("detail_widths") or {}).items():
            try:
                c = _col(int(field))
            except ValueError:
                continue
            if wd and wd > 20:
                self.table.setColumnWidth(c, int(wd))
        order = [int(f) for f in (cfg.get("detail_columns") or []) if str(f).lstrip("-").isdigit() and int(f) in _ORDER]
        for v, field in enumerate(order):
            cur = hh.visualIndex(_col(field))
            if cur != v and 0 <= cur:
                hh.moveSection(cur, v)
        hh.blockSignals(False)

    def _save_columns(self):
        hh = self.table.horizontalHeader()
        n = self.table.columnCount()
        self.page.cfg["detail_columns"] = [_ORDER[hh.logicalIndex(v)] for v in range(n)]
        self.page.cfg["detail_widths"] = {str(_ORDER[c]): self.table.columnWidth(c) for c in range(n)}
        save_settings(self.page.settings)

    def _header_menu(self, pos):
        hh = self.table.horizontalHeader()
        if self._loading:
            self.flash(tr("还在载入，稍等一下"))
            return
        self.hf.menu(hh.logicalIndexAt(pos), hh.mapToGlobal(pos))

    def _reset_order(self):
        hh = self.table.horizontalHeader()
        hh.blockSignals(True)
        for c in range(self.table.columnCount()):
            cur = hh.visualIndex(c)
            if cur != c:
                hh.moveSection(cur, c)
        hh.blockSignals(False)
        self.page.cfg.pop("detail_columns", None)
        save_settings(self.page.settings)

    def _sort_menu(self, col, desc):
        if not self.detail or self._loading:
            return
        self.sort_col = col
        self.sort_order = Qt.DescendingOrder if desc else Qt.AscendingOrder
        self.table.setUpdatesEnabled(False)
        self._apply_sort()
        self.table.setUpdatesEnabled(True)
        self._filter()

    def _visual_cols(self):
        hh = self.table.horizontalHeader()
        return [hh.logicalIndex(v) for v in range(self.table.columnCount())]

    def _chip(self, text, on):
        b = QPushButton(text)
        b.setObjectName("Chip")
        b.setCheckable(True)
        b.setChecked(on)
        b.toggled.connect(self._filter)
        return b

    # ---------- 详情栏 ----------
    def _build_drawer(self):
        # 2026-11-07 用户：只留精华、看一眼就懂 → 和检查门店订货清单共用 item_drawer.ItemDrawer
        from item_drawer import ItemDrawer
        self._card = None
        self.drawer = ItemDrawer(350, on_more=lambda: self.open_card(self.cur_di) if self.cur_di is not None else None)
        return self.drawer

    def _open_card(self, r, c):
        """双击商品编号 / 条码 / 名称：打开商品详情窗口（入库记录、每天销量、各店库存，和检查清单同一个窗口）"""
        if c not in (_col(3), _col(4), _col(5), _col(IMG_K)):
            return
        item = self.table.item(r, 0)
        i = item.data(DI_ROLE) if item is not None else None
        if i is not None:
            self.open_card(i)

    def open_card(self, i):
        if i is None or not (0 <= i < len(self.detail)):
            return
        sc, it, sid = self.detail[i]
        code = str(it.get("db_code") or it["code"])
        if it.get("nobar"):
            self.flash(tr("没有条码的商品（例如展示架）在数据库里没有记录，没有商品详情"))
            return
        if code.startswith(S.DUP_PREFIX):
            self.flash(tr("重复编号的行没有自己的数据库记录，看上面那一行"))
            return
        from product_window import ProductWindow
        if self._card is None:
            self._card = ProductWindow(self, self.ui, self.page.settings)
        x = {"code": code, "ean": it.get("ean"), "name": it.get("desc"), "store": sid, "sup_name": sc.get("name"),
             "sup_code": it.get("sup_code") or ""}
        vals = self._m24.get((sid, code)) if self._m24_state.get(sid) == "done" else None
        self._card.show_item(x, (vals or [0.0] * len(self._m24_keys), self._m24_keys) if self._m24_state.get(sid) == "done" else None)

    def _row_changed(self, r):
        it = self.table.item(r, 0) if r >= 0 else None
        di = it.data(DI_ROLE) if it is not None else None
        if di is not None:
            self.cur_di = di                      # 选中的是哪一行马上记下（改箱数、商品详情用），详情栏稍后画
        self._sel_timer.start()

    def _select_row(self, r):
        if r < 0 or self.table.item(r, 0) is None:
            return
        di = self.table.item(r, 0).data(DI_ROLE)
        if di is None:
            return
        self.cur_di = di
        v = self._drawer_view if (self._drawer_view and self._drawer_view[0] == di) else None   # 换了一行 → 回到那一行的门店
        self._drawer_view = v
        self._render_drawer(di, v[1] if v else None)

    def _pick_store(self, osid):
        """
        详情栏各店库存里点了一家店（2026-12-03 用户第 2 次：左边列表也切到那家店的同一个商品，好直接改那家店的箱数、
        核对凑 BMS 的小数加起来是不是整箱）：门店按钮换成那家店（选的是「全部门店」就不换）、选中那一行，详情栏跟着换。
        箱数一格都不改。这张订单没有那家店（没有那一行）→ 只在详情栏看那家店的数据（上面一条「正在看 … · 回到本店」）
        """
        if self.cur_di is None or not (0 <= self.cur_di < len(self.detail)):
            return
        sc, it, home = self.detail[self.cur_di]
        if osid in (None, home):
            self._drawer_view = None
            self._render_drawer(self.cur_di)
            return
        i = self._index_of(sc["path"], osid, it["row"])
        if i is None or self._loading:
            self._drawer_view = (self.cur_di, osid)
            self._render_drawer(self.cur_di, osid)
            self.flash(tr("还在载入，稍等一下") if i is not None else
                       tr("这张订单没有 {0}，只能看这家店的数据", S.STORE_SHEETS.get(osid, osid)))
            return
        self.goto_row(i)

    def _set_origin(self, sid, render=True):
        """原来在审的门店：门店按钮名字前加「↩」，详情栏各店库存里那家店写「原来审的」。
        2026-12-04 用户：不用颜色（橙色现在是凑 BMS 的意思），有「原来审的」几个字就可以"""
        self._origin_sid = sid
        self._paint_chips()
        if render and getattr(self, "drawer", None) is not None and self.cur_di is not None and 0 <= self.cur_di < len(self.detail) \
                and not self._loading:
            self._render_drawer(self.cur_di, self._drawer_view[1] if self._drawer_view and self._drawer_view[0] == self.cur_di else None)

    def _focus_path(self):
        """门店按钮按哪家供应商上色：选了具体供应商 = 那家；全部供应商 = 选中那一行的供应商"""
        p = self.f_sup.currentData()
        if p not in (None, ALL):
            return p
        if self.cur_di is not None and 0 <= self.cur_di < len(self.detail):
            return self.detail[self.cur_di][0]["path"]
        return None

    def _route(self, path, sid):
        st = ((self.page.__dict__.get("route_states") or {}).get(path) or {}).get(sid)
        return st if st in ROUTE_FG else None

    def _paint_chips(self):
        """门店按钮：按这家供应商这次怎么订上色（绿 直送 / 橙 凑 BMS / 灰 这次不订）；原来在审的店名字前加「↩」。
        样式没变就不重套（每选一行都会调）"""
        path = self._focus_path()
        sup = ""
        if path is not None:
            for sc in (self.page.calc or {}).get("schede") or []:
                if sc["path"] == path:
                    sup = sc["name"]
                    break
        dark = T('bg') == '#070B14' or QColor(T('bg')).lightness() < 100
        for b in self.store_group.buttons():
            sid = b.property("sid")
            if sid in (None, ALL):
                continue
            name = b.property("name") or b.text()
            was = self._origin_sid is not None and sid == self._origin_sid
            text = ("↩ " + name) if was else name
            if b.text() != text:
                b.setText(text)
                bf = b.font()
                bf.setBold(True)
                b.setMinimumWidth(QFontMetrics(bf).horizontalAdvance(text) + 28)
            st = self._route(path, sid) if path is not None else None
            if st:
                fg, bg = T(ROUTE_FG[st]), T(ROUTE_BG[st])
                on = T("bg") if dark else "#FFFFFF"
                css = (f"QPushButton#Chip {{ color:{fg}; background:{bg}; border:1px solid {fg}; font-weight:600; }} "
                       f"QPushButton#Chip:checked {{ color:{on}; background:{fg}; border:1px solid {fg}; }}")
            else:
                css = ""
            if b.styleSheet() != css:
                b.setStyleSheet(css)
            tip = "\n".join(p for p in (tr("你原来在审 {0} 的单，点这里回去", name) if was else "",
                                         route_tip(sup, st), route_legend() if st else "") if p)
            if b.toolTip() != tip:
                b.setToolTip(tip)

    def _style_route(self, i, r):
        """列表「门店」格：按这家店这次怎么订上色（和起订量检查表一样）"""
        sc, it, sid = self.detail[i]
        cell = self.table.item(r, _col(1))
        if cell is None:
            return
        st = self._route(sc["path"], sid)
        f = cell.font()
        f.setBold(st in ("ok", "fill", "bms_ok", "bms_fail"))
        cell.setFont(f)
        if st:
            cell.setBackground(QColor(T(ROUTE_BG[st])))
            cell.setForeground(QColor(T(ROUTE_FG[st])))
            cell.setToolTip(route_tip(sc["name"], st) + "\n" + route_legend())
        else:
            cell.setData(Qt.BackgroundRole, None)
            cell.setData(Qt.ForegroundRole, None)
            cell.setToolTip("")

    def _bms_note(self, sc, it, here):
        """
        详情栏各店库存下面一行（2026-12-04 用户：用小数凑整箱时一眼看到）：凑 BMS 的几家店这个商品合计几箱、差几件凑满整箱；
        BMS 合起来不够起订量（这次不下）也写出来。→ (文字, 颜色, 鼠标提示)；不相关返回空文字
        """
        plan = (self.page.__dict__.get("_plans") or {}).get(sc["path"])
        b = (plan or {}).get("bms") or {}
        members = [s_ for s_ in (b.get("stores") or []) if s_ in sc["sheets"]]
        if not members:
            return "", "warn", ""
        ordered = S.bms_ordered(b)
        pack = float(it.get("pack") or 1)
        vals = {s_: self._cur(sc, s_, it["row"]) for s_ in members}
        vals = {s_: n for s_, n in vals.items() if n}
        lines, tok = [], ("warn" if ordered else "violet")
        if vals:
            total = S.box_round(sum(vals.values()))
            pcs = round(total * pack, 2)
            t = tr("凑 BMS 合计 {0:g} 箱（{1:g} 件）", round(total, 3), pcs)
            if not S.is_whole(total):
                t += tr("，差 {0:g} 件凑满整箱", round(pack - pcs % pack, 2))
                tok = "err"
            lines.append(t)
        if not ordered and (vals or here & set(members)):
            lines.append(tr("BMS 合计 {0:g} 箱 / €{1:,.0f}，不够起订 {2}",
                            round(b.get("colli") or 0, 3), b.get("amount") or 0, S.moq_label(S.sc_moq(sc), mark=False)))
        if not lines:
            return "", tok, ""
        tip = "\n".join(([tr("BMS 合起来不够起订量，这次不下")] if not ordered else []) + [tr("凑 BMS 的门店：{0}", "、".join(S.STORE_SHEETS.get(s_, s_) for s_ in members))] +
                         [f"{S.STORE_SHEETS.get(s_, s_)}  {round(n, 3):g} " + tr("箱") + f"（{pieces_text(n, pack)} " + tr("件") + "）"
                          for s_, n in vals.items()])
        return "\n".join(lines), tok, tip

    def routes_changed(self, paths):
        """起订量模拟变了（改了箱数、BMS 调整……）：这几家供应商的店名颜色重画；详情栏在改箱数时本来就会重画"""
        if not self.detail or self._loading:
            return
        rows = self.__dict__.get("_path_rows")
        if rows is None or sum(len(v) for v in rows.values()) != len(self.detail):
            rows = {}
            for i, (sc, _it, _s) in enumerate(self.detail):
                rows.setdefault(sc["path"], []).append(i)
            self._path_rows = rows
        for p in paths:
            for i in rows.get(p, ()):
                self._style_route(i, self.pos[i])
        self._paint_chips()
        if not self._editing and self.cur_di is not None and 0 <= self.cur_di < len(self.detail) \
                and self.detail[self.cur_di][0]["path"] in paths:
            self._render_drawer(self.cur_di, self._drawer_view[1] if self._drawer_view and self._drawer_view[0] == self.cur_di else None)

    def _index_of(self, path, sid, row):
        idx = getattr(self, "_di_index", None)
        if idx is None or len(idx) != len(self.detail):
            idx = {(sc["path"], s_, it["row"]): k for k, (sc, it, s_) in enumerate(self.detail)}
            self._di_index = idx
        return idx.get((path, sid, row))

    def goto_row(self, i):
        """列表切到第 i 行（明细里的序号）：门店按钮换成这一行的门店；被「看哪些 / 搜索 / 表头筛选」藏起来的就放开；选中、滚到中间"""
        sc, it, sid = self.detail[i]
        notes = []
        btn = self.store_group.checkedButton()
        if self._origin_sid is None:            # 第一次跳：记下原来在审的店（选了具体门店 = 那家；全部门店 = 选中那一行的店）
            cur = btn.property("sid") if btn is not None else ALL
            if cur in (None, ALL) and self.cur_di is not None and 0 <= self.cur_di < len(self.detail):
                cur = self.detail[self.cur_di][2]
            if cur not in (None, ALL) and cur != sid:
                self._set_origin(cur)
        elif sid == self._origin_sid:           # 回到原来在审的店：不用再标
            self._set_origin(None)
        if btn is not None and btn.property("sid") not in (None, ALL, sid):
            for b in self.store_group.buttons():
                if b.property("sid") == sid:
                    b.setChecked(True)
        sup = self.f_sup.currentData()
        if sup not in (None, ALL) and sup != sc["path"]:
            self.f_sup.blockSignals(True)
            self.f_sup.setCurrentIndex(max(0, self.f_sup.findData(sc["path"])))
            self.f_sup.blockSignals(False)
        self._filter()
        r = self.pos[i]
        if self.table.isRowHidden(r) and self.f_view.currentData() != "all":
            notes.append(self.f_view.currentText())
            self.f_view.blockSignals(True)
            self.f_view.setCurrentIndex(max(0, self.f_view.findData("all")))
            self.f_view.blockSignals(False)
            self._filter()
        if self.table.isRowHidden(r) and self.f_text.text().strip():
            notes.append(tr("搜索"))
            self.f_text.blockSignals(True)
            self.f_text.clear()
            self.f_text.blockSignals(False)
            self._filter()
        if self.table.isRowHidden(r) and self.hf.active():
            notes.append(tr("表头筛选"))
            self.hf.clear()                       # 会重新筛选、表头的筛选标记也去掉
        self._drawer_view = None
        self.table.setCurrentCell(r, EDIT_COL)
        self.table.scrollToItem(self.table.item(r, 0), QAbstractItemView.PositionAtCenter)
        self._select_row(r)
        name = S.STORE_SHEETS.get(sid, sid)
        self.flash(tr("已切到 {0} 的这个商品，可以直接改箱数", name) +
                   (tr("（这一行原来被「{0}」藏着，已放开）", "、".join(notes)) if notes else ""))

    def _render_drawer(self, di, view_sid=None):
        """画详情栏：di = 表格里选中的行；view_sid = 要看的别的门店（None = 这一行的门店）"""
        sc, it, home = self.detail[di]
        sid = view_sid if view_sid is not None else home
        self._view_sid = sid
        calc = self.page.calc
        dr = self.drawer
        code = it.get("db_code") or it["code"]
        x = calc["demand"].get(sid, {}).get(code)
        dr.show_viewing(S.STORE_SHEETS.get(sid, sid) if sid != home else None, S.STORE_SHEETS.get(home, home),
                        lambda: self._pick_store(None))
        # 头：名称 + 一行资料（等级 · 箱规 · 件价）；门店 / 供应商 / 编号 / 条码进鼠标提示
        short = [p for p in ((x or {}).get("tier") and tr("{0} 类", F.tier_label(x["tier"], x.get("xyz"))),
                             f"{it['pack']:g} " + tr("件/箱"),
                             f"€{it['price']:.2f}") if p]
        fc = f"Cod.Forn. {it['sup_code']}" if it.get("sup_code") else ""
        tip = "\n".join(p for p in (S.STORE_SHEETS[sid], sc["name"], S.item_code(it), it.get("ean") or "", fc) if p)
        # 2026-11-26 用户：图片下面要看得到条码、编号这些
        codes = " · ".join(p for p in (f"Cod.Art. {S.item_code(it)}" if S.item_code(it) else tr("没有条码"),
                                       f"Forn. {it['sup_code']}" if it.get("sup_code") else "") if p)
        dr.show_head(it["desc"], "\n".join(p for p in (" · ".join(short), f"EAN {it['ean']}" if it.get("ean") else "", codes) if p),
                     tip, it.get("ean"), self.page.settings)
        # 结论：判断 + 金额；建议 → 订货（大字）
        in_order = sid in sc["sheets"]
        n = self._cur(sc, sid, it["row"])
        sug = self._sugg(sc, sid, it["row"])
        kind, vt = self._verdict(sc, it, sid, n)
        tok = VERDICT_TOKEN.get(kind, "text")
        mi, mo = self._moves()
        k_ = (sc["path"], sid, it["row"])
        t_in = mi.get(k_)
        tb = self._transit_boxes(it, sid) if x and x.get("transit_info") else 0
        extra = "  ·  ".join(p for p in (
            tr("扣在途 {0:g} 箱", tb) if tb else "",
            tr("调进 {0} 件 ← {1}", t_in["pieces"], S.STORE_SHEETS.get(t_in["from"], t_in["from"])) if t_in else "") if p)
        if in_order:
            dr.show_decision(vt, tok, n * it["pack"] * it["price"], (tr("建议"), sug), (tr("订货"), n),
                             tok if kind not in ("same",) else None, extra)
        else:
            dr.show_decision(tr("这张订单没有这家店"), "muted", 0, (tr("建议"), "—"), (tr("订货"), "—"))
        # 为什么：短标签，整句原因在鼠标提示
        lines = self._reason_lines(sc, it, sid)
        edited = k_ in self.page.edited
        if edited:
            lines.append(tr("你手动改成了 {0:g} 箱", n))
        marks = self._marks(sc, it, sid, n)
        warn = pack_warning(x, it)
        reasons = "\n".join(["· " + l for l in lines] + ["⚠ " + m[2] for m in marks] + ([warn] if warn else []))
        orc = self._oldrec_of(it, sid)
        if orc:
            from order_check import old_rec_tip
            reasons = "⚠ " + old_rec_tip(orc, float(x.get("inv_raw", x["inv"]) or 0) if x else None) + "\n" + reasons
        ud = S.urgent_days(x)
        if ud is not None:
            reasons = "⚠ " + tr("紧急缺货：库存（含在途）只够卖 {0} 天，不到 {1} 天。这张单订不起来的话，可以从别的门店调货",
                                 S.days_text(ud), S.URGENT_DAYS) + "\n" + reasons
        dr.show_tags(detail_tags(x, it, self._transit_boxes(it, sid), bool(t_in), edited, marks, bool(warn),
                                 self._many(sug), orc, ud), reasons)
        # 四个数（够卖含在途；订了的是订后够卖）
        if x:
            moved = (t_in["pieces"] if t_in else 0) - sum(t["pieces"] for t in mo.get(k_, []))
            transit = float(x.get("transit") or 0)
            arrive = bool(n or moved > 0)
            v = S.cover_days(x, (n * it["pack"] + moved if arrive else 0) + transit)
            cyc = x.get("cycle")
            limit = float(self.page.fill_cfg().get("max_stock_days") or 60)
            ctok = "err" if (isinstance(cyc, (int, float)) and v is not None and v < cyc) else \
                ("warn" if arrive and v is not None and v > limit else None)
            ctip = (tr("不到一个订货周期（{0:g} 天），下次到货前可能卖断", cyc) if ctok == "err" else
                    tr("订完要很久才卖得完（超过 {0} 天），可能压货", int(limit)) if ctok == "warn" else "")
            try:
                mo_ = S.monthly_and_need(x, calc["days"])[0]
            except Exception:
                mo_ = (x.get("daily") or 0) * 30
            dr.show_stats(float(x.get("inv_raw", x["inv"]) or 0), self._transit_boxes(it, sid), transit,
                          f"{mo_:g}" if isinstance(mo_, (int, float)) else "", S.days_text(v), ctok,
                          tr("订后够卖") if arrive else tr("够卖"),
                          (ctip + "\n" if ctip else "") + tr("（库存 + 在途{0}）÷ 日均", tr(" + 订的") if arrive else "") +
                          (tr("；订货周期 {0:g} 天", cyc) if isinstance(cyc, (int, float)) else ""))
        else:
            dr.show_stats(None)
        self._show_months(sid, code, bool(x))
        # 各店库存：最上面 BMS 仓库，下面有数据的门店一家一行；正在看的店高亮，点别的店换成看那家店
        rows = []
        bms = None
        for osid in sorted(set(calc["stores"]) | {sid, home}):
            ox = calc["demand"].get(osid, {}).get(code)
            if bms is None and ox:
                bms = bms_stock(ox)
            if osid not in (sid, home) and not ox and osid not in sc["sheets"]:
                continue
            on = self._cur(sc, osid, it["row"]) if osid in sc["sheets"] else 0
            rows.append((S.STORE_SHEETS[osid], float(ox.get("inv_raw", ox["inv"]) or 0) if ox else None,
                         S.days_text(S.cover_days(ox)) if ox else "", on, osid == sid, osid, osid == home,
                         self._route(sc["path"], osid)))
        dr.show_stores(rows, bms, self._pick_store, origin=self._origin_sid,
                       route_tip=lambda st: route_tip(sc["name"], st), legend=route_legend())
        dr.show_bms_note(*self._bms_note(sc, it, {sid, home}))
        self._paint_chips()

    # ---------- 近两年每月销量（后台按门店读，只读数据库）----------
    def _show_months(self, sid, code, in_db=True):
        code = str(code)
        dr = self.drawer
        if not in_db or code.startswith(S.DUP_PREFIX):
            return dr.months_message(tr("数据库里没有这个商品"))
        st = self._m24_state.get(sid)
        if st is None:
            self._load_months([sid])
            st = "loading"
        if st == "loading":
            return dr.months_message(tr("正在读取…"))
        if st != "done":
            return dr.months_message(tr("没读到（数据库）"), str(st))
        dr.show_months(self._m24.get((sid, code)) or [0.0] * len(self._m24_keys), self._m24_keys)

    def _load_months(self, stores):
        """这几家门店这次订货明细里的商品，最近 24 个月每月销量（一家店一条查询，后台线程）"""
        import threading
        import reorder_service as R
        calc = self.page.calc or {}
        todo = [sid for sid in stores if self._m24_state.get(sid) is None]
        if not todo:
            return
        for sid in todo:
            self._m24_state[sid] = "loading"
        codes = {sid: [c for c in (calc.get("demand", {}).get(sid) or {}) if str(c).isdigit()] for sid in todo}
        dbs = self.page.settings.get("db") or None
        token = self._m24_token

        def work():
            try:
                db = R.make_db(dbs)
            except Exception as e:
                for sid in todo:
                    self.months_ready.emit((token, sid, None, str(e)))
                return
            for sid in todo:
                try:
                    self.months_ready.emit((token, sid, R.query_monthly_sales(db, sid, codes[sid]), None))
                except Exception as e:
                    self.months_ready.emit((token, sid, None, str(e)))
            try:
                db.engine.dispose()
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def _months_arrived(self, payload):
        import reorder_service as R
        token, sid, data, err = payload
        if token != self._m24_token:
            return
        if err:
            self._m24_state[sid] = err
        else:
            for c, by in data.items():
                self._m24[(sid, c)] = R.monthly_series(by, self._m24_keys)
            self._m24_state[sid] = "done"
        if self.cur_di is not None and 0 <= self.cur_di < len(self.detail):
            sc, it, _home = self.detail[self.cur_di]
            if self._view_sid == sid:
                x = self.page.calc["demand"].get(sid, {}).get(it.get("db_code") or it["code"])
                self._show_months(sid, it.get("db_code") or it["code"], bool(x))

    # ---------- 填表 ----------
    def _warn_boxes(self):
        """建议超过几箱标黄（算法设置「箱数提醒」，2026-11-07 用户定 6 箱；只提醒、不砍）。原程序算法不提醒"""
        try:
            from reorder_page import algo_params
            used = ((self.page.calc or {}).get("demand") or {}).get("_algo") or {}
            if used.get("engine") != "v2":
                return 0
            return float(algo_params(self.page.settings).get("warn_boxes") or 0)
        except Exception:
            return 0

    def _many(self, sug):
        n = getattr(self, "_warn_n", None)
        if n is None:
            n = self._warn_n = self._warn_boxes()
        return bool(n) and (sug or 0) > n

    def load(self):
        """
        填订货明细表。上万行（17 家供应商 × 5 家门店）一次填完要好几秒、窗口会卡住，
        所以分批填：每批 CHUNK 行，批与批之间让界面喘口气，上面显示进度条；填完再筛选、排序。
        """
        calc = self.page.calc
        stores = calc["stores"]
        d = calc["days"]
        self._warn_n = self._warn_boxes()
        for i in range(4):
            self.table.horizontalHeaderItem(_col(7 + i)).setText(f"ROT.{d[i]}d")
            self.table.horizontalHeaderItem(_col(7 + i)).setToolTip(tr("最近 {0} 天销量", d[i]))
        self.f_sup.blockSignals(True)
        self.f_sup.clear()
        self.f_sup.addItem(tr("全部供应商"), ALL)
        for sc in calc["schede"]:
            self.f_sup.addItem(f"{sc['name']}（{sc['day']}）", sc["path"])
        self.f_sup.blockSignals(False)
        self.setWindowTitle(tr("订货明细 — {0} 家供应商 · {1} 家门店", len(calc["schede"]), len(stores)))
        self._di_index = None
        self._path_rows = None
        self._drawer_view = None
        self._set_origin(None, render=False)     # 明细还是旧的：先不画详情栏

        self.detail = []
        self._mark_painted = set()
        import reorder_service as _R
        self._m24, self._m24_state, self._m24_keys = {}, {}, _R.month_keys(24)     # 重新配货：每月销量重新读
        self._m24_token += 1
        self._oldrec = {}
        self.sup_index = {sc["path"]: k for k, sc in enumerate(calc["schede"])}
        for sc in calc["schede"]:
            for it in sc["items"]:
                for sid in stores:
                    if sid in sc["sheets"]:
                        self.detail.append((sc, it, sid))
        t = self.table
        self._load_token += 1
        self._loading = True
        self._filling = True
        t.setSortingEnabled(False)
        t.setRowCount(0)
        t.setRowCount(len(self.detail))
        self.pos = list(range(len(self.detail)))
        self._num_cols = set(t._numeric)
        self._num_font = QFont()                 # 只定字体、不定字号：字号跟着表格缩放
        self._num_font.setFamily(NUM_FONT)
        self.load_bar.setRange(0, max(1, len(self.detail)))
        self.load_bar.setValue(0)
        self.load_box.setVisible(len(self.detail) > self.CHUNK)
        self._load_chunk(0, self._load_token)

    CHUNK = 300               # 行数多于这个才显示载入进度条
    BUDGET = 0.04             # 每批最多占界面 0.04 秒（按时间分批，电脑慢也不卡）

    def _load_chunk(self, start, token):
        if token != self._load_token:
            return                                  # 又重新载入了，这一批作废
        t = self.table
        # 按时间分批（2026-11-19 用户：算完以后还会卡一会）：以前固定 300 行一批，办公电脑上一批要 0.5 秒以上，
        # 后台预先载入时主窗口一顿一顿的；现在每批最多 BUDGET 秒，到点就让界面喘口气
        import time as _t
        t0 = _t.perf_counter()
        n = len(self.detail)
        end = start
        t.setUpdatesEnabled(False)
        while end < n and (end - start < 20 or _t.perf_counter() - t0 < self.BUDGET):
            self._fill_row(end)
            self._show_qty(end)
            end += 1
        t.setUpdatesEnabled(True)
        self.load_bar.setValue(end)
        self.load_lbl.setText(tr("正在载入订货明细… {0:,} / {1:,} 行", end, len(self.detail)))
        if end < len(self.detail):
            QTimer.singleShot(0, lambda: self._load_chunk(end, token))
            return
        self._finish_load()

    def _finish_load(self):
        self._loading = False
        if self._view == "sheet":
            self.sheet.reload()               # 订单表要 detail（商品详情）建好；数量本来就是 page.colli
        self._load_months(list(self.page.calc.get("stores") or []))      # 详情栏的近两年每月销量：后台先读好
        self._load_transit()                                               # 在途列：后台读
        self._load_oldrec()                                                # 入库记录有误：后台查
        self.load_box.hide()
        t = self.table
        t.setUpdatesEnabled(False)
        if self.sort_col != 0 or self.sort_order != Qt.AscendingOrder:
            self._apply_sort()
        t.setUpdatesEnabled(True)
        self._filling = False
        if self._pending_filter is not None:
            path, sid = self._pending_filter
            self._pending_filter = None
            self.set_filter(path, sid)
        else:
            self._filter()

    def _fill_row(self, i):
        """直接建好每一格（以前先建一遍再复制一遍，慢一倍）"""
        calc = self.page.calc
        d = calc["days"]
        t = self.table
        sc, it, sid = self.detail[i]
        x = calc["demand"].get(sid, {}).get(it.get("db_code") or it["code"])
        sug_c = self._orig(sc, sid, it["row"])          # 系统建议（调货之前、扣了在途）；调货少订的在「调货」「变化」两列
        sug_s = self._sugg(sc, sid, it["row"])          # 「建议（箱）」列：没扣在途
        # 库存够卖 = 库存 ÷ 日均（负库存按 0 算），和「订后够卖」、检查订货清单同一个算法
        inv_days = S.days_text(S.cover_days(x)) if x else ""
        vals = _perm([
            sc["name"], S.STORE_SHEETS[sid], short_decision(x["decision"]) if x else (tr("同上（重复编号）") if it.get("dup_of") else
                                                                       tr("没有条码") if it.get("nobar") else tr("数据库没有")),
            S.item_code(it), it["ean"], it["desc"],
            f"{x.get('inv_raw', x['inv']):g}" if x else "", *([f"{v:g}" for v in x["sales"]] if x else [""] * 4),
            inv_days or "", f"{it['pack']:g}", f"{it['price']:.3f}".rstrip("0").rstrip("."),
            f"{x['sugg']:,}" if x else "", f"{sug_s:g}" if sug_s else "", "", "",
            F.tier_label(x["tier"] or "", x.get("xyz")) if x else "",
            f"{x['cycle']:g}" if x and isinstance(x.get("cycle"), (int, float)) else "",
            f"{x['daily']:.2f}" if x and x.get("daily") else "",
            f"{x['target']:.0f}" if x and isinstance(x.get("target"), (int, float)) else ""] +
            self._extra_texts(x, sug_c, d) + ["", self._transfer_text(sc, it, sid), "",
                                              "；".join(self._reason_lines(sc, it, sid)), it.get("sup_code") or "",
                                              self._transit_text(it, sid)] + self._file_texts(it, x) + [""])
        keys = _perm(self._sort_keys(i, x, sug_c) + self._extra_keys(x, sug_c, d) +
                     [0.0, self._transfer_key(sc, it, sid), 0.0, vals[REASON_COL].lower(),
                      str(it.get("sup_code") or ""), self._transit_boxes(it, sid)] + self._file_keys(it, x) + [99])
        num_cols, nf = self._num_cols, self._num_font
        ro = Qt.ItemIsSelectable | Qt.ItemIsEnabled
        for c in range(len(vals)):
            item = _SortItem("" if vals[c] is None else str(vals[c]))
            if c in num_cols:
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                item.setFont(nf)
            item.setData(KEY_ROLE, keys[c])
            if c == EDIT_COL:
                item.setFlags(ro | Qt.ItemIsEditable)
                item.setToolTip(_edit_tip())
            elif c == QTA_COL:                    # 订几件：也能直接填（凑 BMS 拆箱按件数分，2026-12-04）
                item.setFlags(ro | Qt.ItemIsEditable)
                item.setToolTip(_pieces_tip())
            else:
                item.setFlags(ro)
            t.setItem(i, c, item)
        tier = (x["tier"] or "") if x else ""
        if tier:
            tc = t.item(i, _col(18))
            tc.setForeground(QColor(T("ok") if tier == "A" else T("accent") if tier == "B" else T("muted")))
            tc.setToolTip(tr(F.tier_tip(tier, x.get("xyz"))))
            f = tc.font()
            f.setBold(True)
            tc.setFont(f)
        t.item(i, 0).setData(DI_ROLE, i)
        self._style_urgent(i, i)
        self._style_transit(i, i)
        if self._oldrec:
            self._style_oldrec(i, i)
        self._style_transfer(i, i)
        self._style_route(i, i)
        self._style_mark(i, i)

    # ---------- 在途（已经订了、还没到货）----------
    def _transit_of(self, it, sid):
        import order_record as REC
        x = ((self.page.calc or {}).get("demand") or {}).get(sid, {}).get(it.get("db_code") or it.get("code"))
        if x and x.get("transit_info"):                 # 计算时已经扣掉的在途
            return x["transit_info"]
        return REC.lookup(self.transit, sid, it.get("ean"), it.get("db_code") or it.get("code"))

    def _transit_boxes(self, it, sid):
        """在途箱数这一格：扣过的显示扣了几箱（建议 − 在途 = 订货）；只显示的显示订单文件里的箱数"""
        x = ((self.page.calc or {}).get("demand") or {}).get(sid, {}).get(it.get("db_code") or it.get("code"))
        if x and x.get("transit_info"):
            return float(S.transit_boxes(x, it.get("pack")))
        t = self._transit_of(it, sid)
        return float(t["colli"]) if t else 0.0

    def _transit_text(self, it, sid):
        n = self._transit_boxes(it, sid)
        return f"{n:g}" if n else ""

    def _style_transit(self, i, r):
        import order_record as REC
        sc, it, sid = self.detail[i]
        tri = self._transit_of(it, sid)
        ti = self.table.item(r, TRANSIT_COL)
        if ti is None:
            return
        tb = self._transit_boxes(it, sid)
        ti.setText(f"{tb:g}" if tb else "")
        ti.setData(KEY_ROLE, tb)
        if tri:
            ti.setForeground(QColor(T("accent")))
            ti.setToolTip(tr("已经订了、还没到货 {0:g} 箱（{1:g} 件）：", tri["colli"], tri["pcs"]) + "\n" + REC.transit_text(tri)
                          + "\n" + tr("双击看订单、标到货"))
        else:
            ti.setToolTip("")

    def _load_transit(self):
        """采购订单跟踪里没到货的单 + RECORD ORDINE 订单文件 → 在途列（后台线程）"""
        import threading
        import order_record as REC
        if (self.page.calc or {}).get("transit") is not None:
            self.transit = self.page.calc["transit"]       # 计算订货量时已经读好（建议量里扣过了）
            return
        if not REC.tracking_folder(self.page.settings):
            return
        self._tr_token += 1
        token, settings = self._tr_token, self.page.settings

        def work():
            try:
                self.transit_ready.emit((token, REC.cached(settings), None))
            except Exception as e:
                self.transit_ready.emit((token, None, str(e)))
        threading.Thread(target=work, daemon=True).start()

    # ---------- 入库记录有误（2025-01-08 以前的入库记录是错的，和检查清单一样标出来）----------
    def _oldrec_of(self, it, sid):
        return self._oldrec.get((sid, str(it.get("db_code") or it["code"])))

    def _style_oldrec(self, i, r):
        """入库有误：判断后面写「入库有误 n 件」（橙色，_flags）；名称格鼠标提示。
        2026-11-26 用户：红色只表示紧急缺货，入库有误不再把名称标红"""
        from order_check import old_rec_tip
        sc, it, sid = self.detail[i]
        orc = self._oldrec_of(it, sid)
        if not orc:
            return
        cell = self.table.item(r, _col(5))
        if cell is not None:
            cell.setToolTip(f"{it['desc']}\n⚠ {old_rec_tip(orc)}")

    def _style_urgent(self, i, r):
        """紧急缺货（库存含在途够卖不到 7 天）：条码、名称红字加粗——全程序红色名称只表示这个"""
        sc, it, sid = self.detail[i]
        x = (self.page.calc or {}).get("demand", {}).get(sid, {}).get(it.get("db_code") or it["code"])
        ud = S.urgent_days(x)
        for c in (_col(4), _col(5)):
            cell = self.table.item(r, c)
            if cell is None:
                continue
            f = cell.font()
            f.setBold(ud is not None)
            cell.setFont(f)
            if ud is not None:
                cell.setForeground(QColor(T("err")))
            else:
                cell.setData(Qt.ForegroundRole, None)
        if ud is not None:
            cell = self.table.item(r, _col(5))
            if cell is not None:
                cell.setToolTip(f"{it['desc']}\n" + tr("紧急缺货：库存（含在途）只够卖 {0} 天", S.days_text(ud)))

    def _flags(self, it, sid, x):
        """判断后面最要紧的两种提醒：紧急缺货（红）、入库有误（橙）→ [(键, 短文字, 鼠标提示)]"""
        out = []
        ud = S.urgent_days(x)
        if ud is not None:
            out.append(("urgent", tr("紧急缺货"), tr("库存（含在途）只够卖 {0} 天，不到 {1} 天", S.days_text(ud), S.URGENT_DAYS)))
        orc = self._oldrec_of(it, sid)
        if orc:
            from order_check import old_rec_short, old_rec_tip
            out.append(("oldrec", old_rec_short(orc), old_rec_tip(orc)))
        return out

    def _load_oldrec(self):
        import threading
        import reorder_service as R
        calc = self.page.calc or {}
        stores = list(calc.get("stores") or [])
        codes = {sid: [c for c in (calc.get("demand", {}).get(sid) or {}) if str(c).isdigit()] for sid in stores}
        dbs = self.page.settings.get("db") or None
        token = self._m24_token

        def work():
            try:
                db = R.make_db(dbs)
            except Exception as e:
                self.oldrec_ready.emit((token, None, None, str(e)))
                return
            for sid in stores:
                if not codes[sid]:
                    continue
                try:
                    self.oldrec_ready.emit((token, sid, R.old_receipts(db, sid, codes[sid]), None))
                except Exception as e:
                    self.oldrec_ready.emit((token, sid, None, str(e)))
            try:
                db.engine.dispose()
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def _oldrec_arrived(self, payload):
        token, sid, data, err = payload
        if token != self._m24_token:
            return
        if err:
            self.page.win.log(tr("⚠ 旧入库记录没查到：{0}", err))
            return
        if not data:
            return
        for code, v in data.items():
            self._oldrec[(sid, str(code))] = v
        if self._loading:
            return                                    # 还在分批填：填的时候会标
        t = self.table
        was = self._filling
        self._filling = True
        t.setUpdatesEnabled(False)
        for r in range(t.rowCount()):
            it0 = t.item(r, 0)
            i = it0.data(DI_ROLE) if it0 is not None else None
            if i is not None and self.detail[i][2] == sid and self._oldrec_of(self.detail[i][1], sid):
                self._style_oldrec(i, r)
                self._show_qty(i)                       # 判断后面加「入库有误 n 件」
        t.setUpdatesEnabled(True)
        self._filling = was
        if self.cur_di is not None and self.detail[self.cur_di][2] == sid:
            r = self.pos[self.cur_di]
            self._select_row(r)

    def _transit_arrived(self, payload):
        token, res, err = payload
        if token != self._tr_token:
            return
        if err:
            self.page.win.log(tr("⚠ 在途（RECORD ORDINE）读不了：{0}", err))
            return
        self.transit = res
        if self._loading:
            return                                    # 还在分批填：填的时候会用新的
        t = self.table
        was = self._filling
        self._filling = True
        t.setUpdatesEnabled(False)
        for r in range(t.rowCount()):
            it0 = t.item(r, 0)
            i = it0.data(DI_ROLE) if it0 is not None else None
            if i is not None:
                self._style_transit(i, r)
        t.setUpdatesEnabled(True)
        self._filling = was

    def _style_transfer(self, i, r):
        """「调货」格（可以改件数）和跟着调货变的「原因」"""
        t = self.table
        sc, it, sid = self.detail[i]
        key = (sc["path"], sid, it["row"])
        mi = self._moves()[0]
        ov = (self.page.calc.get("transfer_overrides") or {}).get(key)
        ti = t.item(r, TRANSFER_COL)
        m = mi.get(key)
        ro = Qt.ItemIsSelectable | Qt.ItemIsEnabled
        if m:
            ti.setText(self._transfer_text(sc, it, sid) + ("  ✎" if m.get("manual") else ""))
            ti.setForeground(QColor(T("warn") if m.get("manual") else T("ok")))
            ti.setToolTip(self._transfer_tip(sc, it, sid) + "\n" + tr("双击修改：换调出门店、改件数或者不调"))
        elif ov is not None and not TR.norm_override(ov)["auto"]:   # 人工改成不调了（或者调出门店不够）
            o = TR.norm_override(ov)
            ti.setText(tr("不调") + "  ✎" if not o["pieces"] else tr("调不了 {0} 件", o["pieces"]))
            ti.setForeground(QColor(T("faint")))
            ti.setToolTip(tr("人工改过：双击重新选调出门店和件数；「恢复建议值」恢复系统算的调货"))
        else:                                   # 没调货的写「不调」
            ordered = bool(self._orig(sc, sid, it["row"]))
            ti.setText(tr("不调"))                 # 没调货的一律写「不调」
            ti.setForeground(QColor(T("faint")))
            ti.setToolTip(tr("双击：这个商品改成从别的门店调货") if ordered else "")
        ti.setFlags(ro)
        ti.setData(KEY_ROLE, self._transfer_key(sc, it, sid))
        ri = t.item(r, REASON_COL)
        ri.setForeground(QColor(T("muted")))
        lines = self._reason_lines(sc, it, sid)
        ri.setText("；".join(lines))
        why = "\n".join(lines)
        ri.setToolTip(why)
        t.item(r, DEC_COL).setToolTip(why)          # 鼠标停在「判断」上也能看为什么
        t.item(r, DEC_COL).setData(Qt.UserRole + 3, why)

    def _open_transit(self, r, c):
        """双击「在途箱数」：这个商品在途的是哪几张单（transit_dialog），到了没标的直接标到货 → 重新扣"""
        if c != TRANSIT_COL or not self.page.calc:
            return
        item = self.table.item(r, 0)
        i = item.data(DI_ROLE) if item is not None else None
        if i is None:
            return
        sc, it, sid = self.detail[i]
        t = self._transit_of(it, sid)
        if not t:
            return
        from transit_dialog import TransitOrdersDialog
        TransitOrdersDialog(self, self.page.settings, self.ui, f"{it['desc']} · {S.STORE_SHEETS.get(sid, sid)}", t,
                            on_change=self.page.reapply_transit,
                            tracking=getattr(self.page.win, "tracking", None)).exec()

    def _edit_transfer(self, r, c):
        """双击「调货」格：选从哪家门店调、调几件（或者不调）。只改这一行，别的行不跟着变"""
        if c != TRANSFER_COL or not self.page.calc:
            return
        item = self.table.item(r, 0)
        i = item.data(DI_ROLE) if item is not None else None
        if i is None:
            return
        sc, it, sid = self.detail[i]
        calc = self.page.calc
        colli = self._orig(sc, sid, it["row"])
        if not colli:
            self.flash(tr("这一行系统没建议订货，不用调货"))
            return
        code = it.get("db_code") or it["code"]
        d = calc["demand"].get(sid, {}).get(code) or {}
        cfg = self.page.transfer_cfg()
        far = set(self.page.transfer_far())
        src = calc.get("base_orig") or calc["base"]
        stores = []
        for s_ in calc.get("stores") or []:
            x = calc["demand"].get(s_, {}).get(code)
            if s_ == sid or not isinstance(x, dict):
                continue
            notes = []
            if s_ in far:
                notes.append(tr("不参与调货"))
            if src.get(sc["path"], {}).get(s_, {}).get(it["row"], 0) > 0:
                notes.append(tr("自己也要订"))
            stores.append({"sid": s_, "name": S.STORE_SHEETS.get(s_, str(s_)), "inv": x.get("inv_raw", x.get("inv")),
                           "daily": x.get("daily"), "surplus": TR.surplus(x, cfg.get("keep_cycles")),
                           "note": "、".join(notes)})
        if not stores:
            self.flash(tr("其他门店没有这个商品的库存数据"))
            return
        key = (sc["path"], sid, it["row"])
        m = self._moves()[0].get(key)
        need = d.get("need", d.get("sugg", 0)) or 0
        from erp_widgets import TransferEditDialog
        dlg = TransferEditDialog(self, it["desc"],
                                 tr("{0} 这次要 {1:g} 件，一箱 {2:g} 件，系统建议订 {3:g} 箱",
                                    S.STORE_SHEETS.get(sid, sid), float(need), it["pack"], colli),
                                 stores, (m["from"], m["pieces"]) if m else None, need, it["pack"], colli)
        if not dlg.exec() or dlg.value is None:
            return
        frm, pcs = dlg.value
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.page.set_transfer(key, {"from": frm, "pieces": pcs} if pcs else 0)
            self.refresh_transfers(rows={(sc["path"], it["row"])})
        finally:
            QApplication.restoreOverrideCursor()
        m = self._moves()[0].get(key)
        if pcs and not m:
            self.flash(tr("{0} 库存不够，这次调不了", S.STORE_SHEETS.get(frm, frm)))
        elif m:
            self.flash(tr("已改调货：{0} ← {1} {2} 件", S.STORE_SHEETS.get(sid, sid), S.STORE_SHEETS.get(m["from"], m["from"]),
                          m["pieces"]))
        else:
            self.flash(tr("已改调货：{0} {1}", S.STORE_SHEETS.get(sid, sid), tr("不调")))

    def refresh_transfers(self, rows=None):
        """调货重算以后：调货、原因、订货箱数刷新。rows = {(SCHEDA, 行号)}：只刷新这几个商品（各门店）的行，快"""
        if not self.detail or self._loading:
            return
        was = self._filling
        self._filling = True
        self.table.setUpdatesEnabled(False)
        for i in range(len(self.detail)):
            if rows is not None and (self.detail[i][0]["path"], self.detail[i][1]["row"]) not in rows:
                continue
            self._style_transfer(i, self.pos[i])
            self._style_transit(i, self.pos[i])
            self._show_qty(i)
        self.table.setUpdatesEnabled(True)
        self._filling = was
        self._filter()
        if self.cur_di is not None:
            self._select_row(self.pos[self.cur_di])

    # ---------- 调货 / 变化 ----------
    def _sugg(self, sc, sid, row):
        """「建议（箱）」列：系统建议的箱数，没扣在途（订货箱数 = 建议 − 在途箱数）"""
        calc = self.page.calc
        src = calc.get("base_sugg")
        if src is None:
            return self._orig(sc, sid, row)
        return src.get(sc["path"], {}).get(sid, {}).get(row, 0)

    def _orig(self, sc, sid, row):
        """系统建议的箱数（调货之前）"""
        calc = self.page.calc
        src = calc.get("base_orig") or calc["base"]
        return src.get(sc["path"], {}).get(sid, {}).get(row, 0)

    def _moves(self):
        """{(SCHEDA, 门店, 行): 调进来的}、{(SCHEDA, 门店, 行): [调出去的]}（按 calc["transfers"] 建一次，调货重算后自动换）"""
        ts = self.page.calc.get("transfers") or []
        if getattr(self, "_mv_src", None) is not ts:
            mi, mo = {}, {}
            for t in ts:
                mi[(t["path"], t["to"], t["row"])] = t
                mo.setdefault((t["path"], t["from"], t["row"]), []).append(t)
            self._mv_src, self._mv = ts, (mi, mo)
        return self._mv

    def _transfer_text(self, sc, it, sid):
        mi, mo = self._moves()
        t = mi.get((sc["path"], sid, it["row"]))
        if t:                                     # 短：← 从哪家 几件（详细的在鼠标提示里）
            return f"← {S.STORE_SHEETS.get(t['from'], t['from'])} {t['pieces']}" + tr("件")
        return ""                                 # 调出去的不显示（审核只要知道从哪调进来）

    def _reason_lines(self, sc, it, sid):
        """为什么：直白的几句话（「原因」列、鼠标提示、右边详情栏共用）"""
        calc = self.page.calc
        code = it.get("db_code") or it["code"]
        x = calc["demand"].get(sid, {}).get(code)
        if not x and it.get("dup_of"):
            first = next((y for y in sc["items"] if y["row"] == it["dup_of"]), None)
            return [tr("和「{0}」是同一个商品编号，销量和建议量只算在那一行；要订这一行（例如指定颜色）自己填箱数",
                       (first or {}).get("desc", "")[:30])]
        if not x and it.get("nobar"):
            return [tr("没有条码的商品（例如展示架），系统不算建议量；要订自己填箱数")]
        if not x:
            return [tr("数据库里找不到这个商品，没有建议量；需要的话手动填箱数")]
        tin = None
        t = self._moves()[0].get((sc["path"], sid, it["row"]))
        if t:
            dx = calc["demand"].get(t["from"], {}).get(code)
            have = max(0.0, dx.get("inv_raw", dx["inv"])) if dx else 0
            tin = {"name": S.STORE_SHEETS.get(t["from"], t["from"]), "pieces": t["pieces"], "inv": have,
                   "days": S.cover_days({"inv": have, "daily": dx.get("daily")}) if dx else None,
                   "saved": t["colli_before"] - t["colli_after"]}
        lines = R.plain_reason(x.get("inv_raw", x.get("inv")), x.get("daily"), x.get("cycle"), x.get("sugg"),
                               boxes=self._sugg(sc, sid, it["row"]) or None, target=x.get("target"), transfer=tin,
                               pack=it.get("pack"))
        sl = R.slow_line(x)
        if sl:
            lines.insert(0, sl)
        sb = S.slow_restock(x, it.get("pack")) if (x.get("sugg") or 0) <= 0 else None
        if sb is not None:
            lines.insert(0, tr("没货、近一年卖过，一箱 {0:g} 件按平时的速度够卖约 {1} 天（不到一年）：补 1 箱",
                               it.get("pack") or 0, S.days_text(sb)))
        tb = S.transit_boxes(x, it.get("pack"))
        if tb:
            lines.append(tr("在途 {0:g} 箱还没到货：订货箱数 = 建议 {1:g} − 在途 {0:g} = {2:g} 箱", tb,
                            self._sugg(sc, sid, it["row"]), self._orig(sc, sid, it["row"])))
        return lines

    def _marks(self, sc, it, sid, n=None):
        """判断后面的提醒（不改订多少）：新算法订了、一箱到货后要卖半年以上 → 慢销；库存是负数 → 库存不准"""
        x = self.page.calc["demand"].get(sid, {}).get(it.get("db_code") or it["code"])
        if not x:
            return []
        if n is None:
            n = self._cur(sc, sid, it["row"])
        mi, mo = self._moves()
        k_ = (sc["path"], sid, it["row"])
        moved = (mi[k_]["pieces"] if k_ in mi else 0) - sum(t_["pieces"] for t_ in mo.get(k_, []))
        v = S.cover_days(x, n * it["pack"] + moved + float(x.get("transit") or 0))
        return R.review_marks(x.get("target") is not None, n > 0, v, x.get("inv_raw", x.get("inv")))

    def _transfer_tip(self, sc, it, sid):
        mi, mo = self._moves()
        t = mi.get((sc["path"], sid, it["row"]))
        if t:
            return tr("调进 {0} 件 ← {1}，少订 {2} 箱", t["pieces"], S.STORE_SHEETS.get(t["from"], t["from"]),
                      t["colli_before"] - t["colli_after"])
        return ""

    def _transfer_key(self, sc, it, sid):
        mi, mo = self._moves()
        t = mi.get((sc["path"], sid, it["row"]))
        return float(t["pieces"]) if t else 0.0          # 只算调进来的

    def _change(self, sc, sid, row, n):
        """订货箱数比系统建议多 / 少几箱，为什么：(文字, 数字)"""
        orig = self._orig(sc, sid, row)
        after_tr = self.page.calc["base"].get(sc["path"], {}).get(sid, {}).get(row, 0)
        d = n - orig
        if not d:
            return "", 0.0, ""
        parts = []
        if after_tr != orig:
            parts.append(tr("调货 {0:+g}", after_tr - orig))
        if n != after_tr:
            parts.append(tr("手动 {0:+g}", n - after_tr))
        kind = "transfer" if n == after_tr else "manual"
        return f"{d:+g}", float(d), "，".join(parts), kind

    def _verdict(self, sc, it, sid, n=None):
        """(类别, 文字)：这一行「判断」显示什么"""
        x = self.page.calc["demand"].get(sid, {}).get(it.get("db_code") or it["code"])
        if n is None:
            n = self._cur(sc, sid, it["row"])
        return R.review_verdict(self._orig(sc, sid, it["row"]), n, bool(self._transfer_key(sc, it, sid)),
                                in_db=bool(x) or bool(it.get("nobar")))   # 没有条码的：不订 / 多订 n 箱（手动填的）

    def _k0(self, i):
        sc, it, sid = self.detail[i]
        return (self.sup_index[sc["path"]], it["row"], sid)

    def _more_menu(self, btn):
        m = QMenu(self)
        a_cols = m.addAction(tr("显示哪些列…"))
        a_exp = m.addAction(tr("导出 Excel"))
        pos = btn.mapToGlobal(btn.rect().bottomLeft())
        got = m.exec(pos)
        if got == a_cols:
            self.cols.menu(pos)
        elif got == a_exp:
            self.export()

    @staticmethod
    def _extra_vals(x, sug_c, days):
        """订单文件附加列里明细表还没有的那几项：月均、需求、GIA.0~5、GIA-period、period_sales"""
        v = S.extra_fields(x, sug_c, days)
        return None if v is None else [v[5], v[8]] + v[10:16] + [v[16], v[17]]

    def _file_texts(self, it, x):
        """订单文件里有、列表以前没有的几列：NO. · Qtà Ordine（_show_qty 填）· ULT. ARRIVO · QTA ULT. ARR. · ULT. VENDITA"""
        q = (x or {}).get("last_in_qty")
        return [str(it.get("no", "")), "", (x or {}).get("last_in") or "", f"{q:g}" if isinstance(q, (int, float)) and q else "",
                (x or {}).get("last_sale") or "", ""]          # 最后一个：图片列（没有文字）

    def _file_keys(self, it, x):
        def day(v):
            try:
                dd, mm, yy = str(v).split("/")
                return (int(yy), int(mm), int(dd))
            except (ValueError, AttributeError):
                return (0, 0, 0)
        no = it.get("no")
        q = (x or {}).get("last_in_qty")
        return [(float(no) if isinstance(no, (int, float)) else float(it["row"])), 0.0, day((x or {}).get("last_in")),
                float(q) if isinstance(q, (int, float)) else None, day((x or {}).get("last_sale")), str(it.get("ean") or "")]

    def _extra_texts(self, x, sug_c, days):
        v = self._extra_vals(x, sug_c, days)
        return [f"{n:g}" for n in v] if v else [""] * len(_EXTRA)

    def _extra_keys(self, x, sug_c, days):
        v = self._extra_vals(x, sug_c, days)
        return [float(n) for n in v] if v else [None] * len(_EXTRA)

    def _sort_keys(self, i, x, sug_c):
        sc, it, sid = self.detail[i]
        k0 = (self.sup_index[sc["path"]], it["row"], sid)        # 默认顺序：供应商 → SCHEDA 行 → 门店
        inv_days = S.cover_days(x) if x else None
        if isinstance(inv_days, (int, float)) and math.isinf(inv_days):
            inv_days = 1e12
        num = lambda v: float(v) if isinstance(v, (int, float)) else None
        return [k0, (sid,) + k0, (_dec_rank(x["decision"]) if x else 9, -(x["sugg"] if x else 0)) + k0,
                S.item_code(it), it["ean"], it["desc"].lower(),
                num(x.get("inv_raw", x["inv"])) if x else None, *([num(v) for v in x["sales"]] if x else [None] * 4),
                num(inv_days), float(it["pack"]), float(it["price"]),
                float(x["sugg"]) if x else None, float(self._sugg(sc, sid, it["row"])), 0.0, 0.0,
                (_TIER_RANK.get(x["tier"], 9),) + k0 if x else (9,) + k0,
                float(x["cycle"]) if x and isinstance(x.get("cycle"), (int, float)) else None,
                float(x["daily"]) if x and x.get("daily") else None,
                float(x["target"]) if x and isinstance(x.get("target"), (int, float)) else None]

    def _sort_by(self, col):
        if not self.detail or self._loading:
            return
        if col == self.sort_col:
            self.sort_order = Qt.DescendingOrder if self.sort_order == Qt.AscendingOrder else Qt.AscendingOrder
        else:
            self.sort_col = col
            self.sort_order = Qt.DescendingOrder if col in self.table._numeric else Qt.AscendingOrder
        self.table.setUpdatesEnabled(False)
        self._apply_sort()
        self.table.setUpdatesEnabled(True)
        self._filter()

    def _apply_sort(self):
        t = self.table
        was = self._filling
        self._filling = True
        t.sortItems(self.sort_col, self.sort_order)
        t.horizontalHeader().setSortIndicator(self.sort_col, self.sort_order)
        self.pos = [0] * len(self.detail)
        for r in range(t.rowCount()):
            self.pos[t.item(r, 0).data(DI_ROLE)] = r
        self._filling = was

    def _cur(self, sc, sid, row):
        return self.page.colli.get(sc["path"], {}).get(sid, {}).get(row, 0)

    def _show_qty(self, i):
        sc, it, sid = self.detail[i]
        r = self.pos[i]
        n = self._cur(sc, sid, it["row"])
        was = self._filling
        self._filling = True
        c = self.table.item(r, EDIT_COL)
        c.setText(f"{round(n, 3):g}" if n else "0")      # 1/3 箱显示 0.333（格子窄，0.333333 会被截断）
        c.setData(KEY_ROLE, float(n))
        f = c.font()
        f.setBold(n > 0)
        c.setFont(f)
        edited = (sc["path"], sid, it["row"]) in self.page.edited
        c.setForeground(QColor(T("warn") if edited else T("accent") if n > 0 else T("faint")))
        c.setBackground(QColor(T("warn_soft")) if edited else QColor(0, 0, 0, 0))
        frac = (getattr(self.page, "frac_marks", None) or {}).get((sc["path"], sid, it["row"]))
        if frac:                         # 小数箱数没拼成整箱（凑 BMS）：标红，改好才能配货
            c.setForeground(QColor(T("err")))
            c.setBackground(QColor(T("err_soft")))
            c.setToolTip("⚠ " + frac + "\n\n" + _edit_tip())
        elif c.toolTip().startswith("⚠"):
            c.setToolTip(_edit_tip())
        qc = self.table.item(r, _col(QTA_K))
        if qc is not None:
            qc.setText(pieces_text(n, it["pack"]) if n else "")
            qc.setData(KEY_ROLE, float(n * it["pack"]))
        amt = self.table.item(r, AMOUNT_COL)
        amt.setText(f"{n * it['pack'] * it['price']:,.2f}" if n else "")
        amt.setData(KEY_ROLE, n * it["pack"] * it["price"])
        # 订后够卖：随订货箱数一起变
        x = self.page.calc["demand"].get(sid, {}).get(it.get("db_code") or it["code"])
        mi, mo = self._moves()
        k_ = (sc["path"], sid, it["row"])
        moved = (mi[k_]["pieces"] if k_ in mi else 0) - sum(t_["pieces"] for t_ in mo.get(k_, []))
        v = S.cover_days(x, n * it["pack"] + moved + float((x or {}).get("transit") or 0))     # 在途到了也算
        af = self.table.item(r, AFTER_COL)
        af.setText(S.days_text(v))
        af.setData(KEY_ROLE, None if v is None else (1e12 if math.isinf(v) else v))
        limit = float(self.page.fill_cfg().get("max_stock_days") or 60)
        arrive = n or moved > 0
        af.setForeground(QColor(T("warn") if (arrive and v is not None and v > limit) else T("text") if arrive else T("muted")))
        # 判断：和原建议比，不订 / 照建议订 / 多订 / 少订 / 建议调货
        x_ = self.page.calc["demand"].get(sid, {}).get(it.get("db_code") or it["code"])
        orig = self._orig(sc, sid, it["row"])
        kind, vt = self._verdict(sc, it, sid, n)
        marks = self._flags(it, sid, x_) + self._marks(sc, it, sid, n)
        dc = self.table.item(r, DEC_COL)
        dc.setText(" · ".join([vt] + [m[1] for m in marks]))
        base = dc.data(Qt.UserRole + 3) or ""
        dc.setToolTip("\n".join([base] + ["⚠ " + m[2] for m in marks]) if marks else base)
        dc.setData(KEY_ROLE, (R.VERDICT_RANK.get(kind, 9), -abs(n - orig)) + self._k0(i))
        urgent = S.is_urgent(x_)
        dc.setForeground(QColor(T("err") if urgent else T("warn") if (marks and kind in ("same", "more"))
                                else T(VERDICT_TOKEN.get(kind, "text"))))
        f = dc.font()
        f.setBold(kind in ("transfer", "more", "less"))
        dc.setFont(f)
        oc = self.table.item(r, _col(15))
        sug = self._sugg(sc, sid, it["row"])            # 建议（箱）：没扣在途（订货箱数 = 建议 − 在途）
        oc.setText(f"{sug:g}" if sug else ("0" if n else ""))
        oc.setData(KEY_ROLE, float(sug))
        many = self._many(sug)
        oc.setForeground(QColor(T("warn") if many else T("muted") if orig == n else T("text")))
        oc.setBackground(QColor(T("warn_soft")) if many else QColor(0, 0, 0, 0))
        f = oc.font()
        f.setBold(many)
        oc.setFont(f)
        oc.setToolTip(tr("建议 {0:g} 箱，超过 {1:g} 箱：请看一眼要不要订这么多（只提醒，没有自动减少）",
                         sug, self._warn_n) if many else "")
        ch = self.table.item(r, CHANGE_COL)
        res = self._change(sc, sid, it["row"], n)
        txt, d = res[0], res[1]
        ch.setText(txt)
        ch.setData(KEY_ROLE, d)
        # 绿 = 调货少订的；蓝 / 橙 = 手动多订 / 少订
        ch.setForeground(QColor(T("ok") if (d and res[3] == "transfer") else T("accent") if d > 0
                                else T("warn") if d < 0 else T("faint")))
        ch.setToolTip(res[2])
        f = ch.font()
        f.setBold(bool(d))
        ch.setFont(f)
        self._filling = was

    def _cell_edited(self, item):
        if self._filling or item.column() not in (EDIT_COL, QTA_COL):
            return
        i = self.table.item(item.row(), 0).data(DI_ROLE)
        sc, it, sid = self.detail[i]
        text = item.text().strip().replace(",", ".")
        if item.column() == QTA_COL:
            # 填的是件数：换成箱数（等编辑框关掉再改，编辑中途换格子内容会让程序卡住）
            try:
                n = pieces_to_boxes(text, it["pack"])
            except ValueError:
                self.flash(tr("件数要填 0 或正整数"))
                QTimer.singleShot(0, lambda: self._show_qty(i))
                return
            QTimer.singleShot(0, lambda: self._apply_box(i, n))
            return
        try:
            n = float(text or 0)
            if n < 0:
                raise ValueError
            n = box_number(n)            # 小数可以（凑 BMS 拼箱）：没拼成整箱的会标红、不能配货
        except ValueError:
            self.flash(tr("箱数要填 0 或正数"))
            self._show_qty(i)
            return
        self._apply_box(i, n)

    def _apply_box(self, i, n):
        sc, it, sid = self.detail[i]
        old = self._cur(sc, sid, it["row"])
        if n != old and not self._batch:
            self._push_undo([(i, old)])
        self._editing = True
        try:
            self.page.set_qty(sc, sid, it["row"], n)
        finally:
            self._editing = False
        self._show_qty(i)
        self._update_status()
        if self.cur_di == i:
            self._select_row(self.pos[i])
        if n and not float(n).is_integer():
            self.flash(tr("{0} 件 = {1:g} 箱（每箱 {2:g} 件）", pieces_text(n, it["pack"]), round(n, 4), it["pack"]))

    def frac_changed(self, keys):
        """小数箱数检查结果变了的格子（page._frac_update）→ 重画列表里这几行（订单表看法改完自己会整页重画）"""
        if not self.detail or self._loading:
            return
        idx = getattr(self, "_di_index", None)
        if idx is None or len(idx) != len(self.detail):
            idx = {(sc["path"], sid, it["row"]): i for i, (sc, it, sid) in enumerate(self.detail)}
            self._di_index = idx
        for k in keys:
            i = idx.get(k)
            if i is not None:
                self._show_qty(i)

    def flash(self, text):
        """提示显示在这个窗口的状态栏（主窗口底部的提示会被这个窗口挡住）"""
        self.status_r.setText(text)
        self.status_r.setStyleSheet(f"color:{T('accent')}; font-weight:600;")
        if not hasattr(self, "_flash_timer"):
            self._flash_timer = QTimer(self)
            self._flash_timer.setSingleShot(True)
            self._flash_timer.timeout.connect(lambda: (
                self.status_r.setText(""),
                self.status_r.setStyleSheet("")))
        self._flash_timer.start(6000)

    def add_items(self):
        if not self.page.calc:
            return
        btn = self.store_group.checkedButton()
        sid = btn.property("sid") if btn else ALL
        path = self.f_sup.currentData()
        if (path in (None, ALL) or sid in (None, ALL)) and self.cur_di is not None:
            sc, _it, s2 = self.detail[self.cur_di]      # 没选具体的供应商 / 门店：用选中的那一行
            path = sc["path"] if path in (None, ALL) else path
            sid = s2 if sid in (None, ALL) else sid
        dlg = AddItemsDialog(self, path, sid)
        if dlg.exec():
            self.refresh_rows()
            n = sum(dlg.adds.values())
            self.flash(tr("已加入 {0} 箱（标成手动改过，可以「恢复建议值」）", n))

    # ---------- 颜色标记（line_marks）----------
    def _mark_key(self, i):
        sc, it, sid = self.detail[i]
        return LM.key(sc["name"], sid, S.item_code(it) or f"row{it['row']}")

    def _mark(self, i):
        return LM.get(self.page.cfg, self._mark_key(i))

    def _style_mark(self, i, r):
        """「标记」列的文字 + 标了颜色的格子画上颜色（画在别的底色上面，见 erp_widgets.MARK_ROLE）"""
        t = self.table
        e = self._mark(i)
        painted = self.__dict__.setdefault("_mark_painted", set())
        if not e and i not in painted:
            return                                  # 没标过（填表时「标记」格本来就是空的）
        if e:
            painted.add(i)
        else:
            painted.discard(i)
        mc = _col(MARK_K)
        for c in range(t.columnCount()):
            cell = t.item(r, c)
            if cell is None:
                continue
            if e and LM.covers(e, _ORDER[c]):
                col = QColor(*LM.RGB[e["c"]])
                col.setAlpha(48)
                cell.setData(MARK_ROLE, col)
            elif cell.data(MARK_ROLE) is not None:
                cell.setData(MARK_ROLE, None)
        cell = t.item(r, mc)
        if cell is None:
            return
        cell.setText(f"● {tr(LM.NAMES[e['c']])}" if e else "")
        cell.setData(KEY_ROLE, LM.sort_key(e))
        cell.setToolTip(LM.tip(e))
        if e:
            cell.setForeground(QColor(*LM.RGB[e["c"]]))
        else:
            cell.setData(Qt.ForegroundRole, None)
        f = cell.font()
        f.setBold(bool(e))
        cell.setFont(f)

    @staticmethod
    def _swatch(rgb):
        from PySide6.QtGui import QPixmap, QIcon
        pm = QPixmap(14, 14)
        pm.fill(QColor(*rgb))
        return QIcon(pm)

    def _mark_rows(self, idx=None):
        """要标的行（表格行号）：选中的；右键的那一行没选中就只标它"""
        rows = self._target_rows()
        if idx is not None and idx.isValid() and idx.row() not in rows:
            rows = [idx.row()]
        return [r for r in rows if self.table.item(r, 0) is not None]

    def _color_menu(self, menu, rows, fields):
        for k, name, rgb in LM.COLORS:
            a = menu.addAction(self._swatch(rgb), tr(name))
            a.triggered.connect(lambda _=False, k=k: self.set_marks(rows, k, fields))

    def _mark_menu(self, menu, idx):
        """右键格子：给这一格 / 整行标颜色、清除颜色（CopyHelper 的表格菜单调它）"""
        if not self.detail or self._loading or not idx.isValid():
            return False
        rows = self._mark_rows(idx)
        if not rows:
            return False
        n = len(rows)
        field = _ORDER[idx.column()]
        self._color_menu(menu.addMenu(tr("给这一格标颜色") if n == 1 else tr("给选中的 {0} 行的这一列标颜色", n)), rows, [field])
        self._color_menu(menu.addMenu(tr("整行标颜色") if n == 1 else tr("选中的 {0} 行整行标颜色", n)), rows, None)
        a = menu.addAction(tr("清除颜色"))
        a.setEnabled(any(self._mark(self.table.item(r, 0).data(DI_ROLE)) for r in rows))
        a.triggered.connect(lambda: self.clear_marks(rows))
        return True

    def _mark_button_menu(self, btn):
        if not self.detail or self._loading:
            self.flash(tr("还在载入，稍等一下"))
            return
        rows = self._mark_rows()
        if not rows:
            self.flash(tr("先选中要标颜色的行"))
            return
        m = QMenu(self)
        self._color_menu(m, rows, None)
        m.addSeparator()
        a = m.addAction(tr("清除颜色"))
        a.triggered.connect(lambda: self.clear_marks(rows))
        m.exec(btn.mapToGlobal(btn.rect().bottomLeft()))

    def set_marks(self, rows, color, fields=None, note=None, by=None):
        by = by or self.page.settings.get("user_name") or ""
        for r in rows:
            i = self.table.item(r, 0).data(DI_ROLE)
            LM.put(self.page.cfg, self._mark_key(i), color, fields, note, by)
        save_settings(self.page.settings)
        self.refresh_marks()
        self.flash(tr("已标{0}：{1} 行", tr(LM.NAMES[LM.color_key(color)]), len(rows)))

    def clear_marks(self, rows):
        n = 0
        for r in rows:
            i = self.table.item(r, 0).data(DI_ROLE)
            n += LM.clear(self.page.cfg, self._mark_key(i)) is not None
        save_settings(self.page.settings)
        self.refresh_marks()
        self.flash(tr("已清除颜色：{0} 行", n))

    def refresh_marks(self):
        """颜色标记变了（人手标的、AI 标的）→ 重画「标记」列和格子颜色"""
        if not self.detail or self._loading:
            return
        m = self.page.cfg.get(LM.CFG) or {}
        painted = self.__dict__.setdefault("_mark_painted", set())
        for i in range(len(self.detail)):
            if i in painted or (m and self._mark_key(i) in m):
                self._style_mark(i, self.pos[i])
        if self.f_view.currentData() == "marked":
            self._filter()

    def refresh_rows(self):
        """主窗口那边改了数（比如恢复建议值）→ 刷新显示"""
        if self._view == "sheet" and self.sheet.sc:
            self.sheet.render()
        if not self.detail or self._loading:
            return                                # 还在填表：填到的时候会用最新的箱数
        for i in range(len(self.detail)):
            self._show_qty(i)
        self._filter()

    def reset_shown(self):
        if not self.page.calc:
            return
        if self._loading:
            self.flash(tr("还在载入，稍等一下"))
            return
        n = 0
        ov = self.page.calc.get("transfer_overrides") or {}
        undo = [(sc["path"], sid, it["row"]) for i, (sc, it, sid) in enumerate(self.detail)
                if not self.table.isRowHidden(self.pos[i]) and (sc["path"], sid, it["row"]) in ov
                and not TR.norm_override(ov[(sc["path"], sid, it["row"])])["auto"]]
        if undo:                                    # 人工改过的调货也恢复成系统建议的
            self.page.reset_transfers(undo)
            self.refresh_transfers()
            n += len(undo)
        for i, (sc, it, sid) in enumerate(self.detail):
            key = (sc["path"], sid, it["row"])
            if self.table.isRowHidden(self.pos[i]) or key not in self.page.edited:
                continue
            base = self.page.calc["base"][sc["path"]].get(sid, {}).get(it["row"], 0)
            self.page.set_qty(sc, sid, it["row"], base, refresh=False)
            self._show_qty(i)
            n += 1
        self.page.lines_changed()
        self._update_status()
        self.flash(tr("已恢复 {0} 行", n))

    def set_filter(self, path=ALL, sid=ALL):
        self._set_origin(None)                  # 从起订量检查点进来：要审的就是这家店
        if self._view == "sheet" and path not in (None, ALL):
            if not self.sheet.sc:
                self.sheet.reload()
            self.sheet.select(path, sid)
        if self._loading:
            self._pending_filter = (path, sid)     # 填完表再筛选
            return
        self.f_sup.setCurrentIndex(max(0, self.f_sup.findData(path)))
        for b in self.store_group.buttons():
            if b.property("sid") == sid:
                b.setChecked(True)
        n = self._wait_urgent(path, sid)
        if n:
            # 这张单这次不订（起订量检查里的红格）：直接只看紧急缺货的商品，好给它们安排调货
            k = self.f_view.findData("urgent")
            self.f_view.blockSignals(True)
            self.f_view.setCurrentIndex(k)
            self.f_view.blockSignals(False)
            self.flash(tr("这张单这次不订：只看 {0} 个紧急缺货商品，点「紧急缺货调货」从别的门店调", n))
        self._filter()

    def _wait_urgent(self, path, sid):
        """这家供应商这家店这次不订（起订量不够）时，里面有几个紧急缺货商品；订了 / 没选具体的 → 0"""
        if path in (None, ALL) or sid in (None, ALL) or not self.page.calc:
            return 0
        sc = next((x for x in self.page.calc.get("schede") or [] if x["path"] == path), None)
        if sc is None:
            return 0
        try:
            plan = self.page._preview(sc)
        except Exception:
            return 0
        st = ((plan or {}).get("stores") or {}).get(sid) or {}
        if st.get("status") not in ("wait", "dropped"):
            return 0
        dem = self.page.calc.get("demand", {}).get(sid, {})
        return sum(1 for it in sc["items"] if S.is_urgent(dem.get(it.get("db_code") or it["code"])))

    def _urgent_plan(self):
        """
        现在这家门店（供应商筛选也算）的紧急缺货商品，每个从多出来最多的门店调多少：
        [{key, it, sc, need, days, frm, pieces, note}]；frm = None 表示调不了（note 写原因）
        """
        import transfers as TR
        btn = self.store_group.checkedButton()
        sid = btn.property("sid") if btn else ALL
        path = self.f_sup.currentData()
        calc = self.page.calc or {}
        if sid in (None, ALL) or not calc:
            return []
        cfg = self.page.transfer_cfg()
        far = set(self.page.transfer_far())
        moved_in = self._moves()[0]
        out = []
        for sc, it, s_ in self.detail:
            if s_ != sid or (path not in (None, ALL) and sc["path"] != path):
                continue
            code = it.get("db_code") or it["code"]
            x = calc["demand"].get(sid, {}).get(code)
            ud = S.urgent_days(x)
            if ud is None:
                continue
            key = (sc["path"], sid, it["row"])
            if key in moved_in:
                continue                                  # 已经在调了
            need = float(x.get("need", x.get("sugg", 0)) or 0)
            row = {"key": key, "it": it, "sc": sc, "need": need, "days": ud, "frm": None, "pieces": 0, "note": ""}
            if not self._orig(sc, sid, it["row"]):
                row["note"] = tr("系统没建议订货")
            elif need <= 0:
                row["note"] = tr("不缺")
            elif sid in far:
                row["note"] = tr("这家店不参与调货")
            else:
                best = None
                for d_ in calc.get("stores") or []:
                    if d_ == sid or d_ in far:
                        continue
                    xd = calc["demand"].get(d_, {}).get(code)
                    sur = TR.surplus(xd, cfg.get("keep_cycles"))
                    if sur > 0 and (best is None or sur > best[1]):
                        best = (d_, sur)
                if best is None:
                    row["note"] = tr("别的门店都没有多余的")
                else:
                    row["frm"], row["pieces"] = best[0], int(min(math.ceil(need), best[1]))
            out.append(row)
        return out

    def urgent_transfer(self):
        if not self.page.transfer_cfg().get("enabled"):
            self.flash(tr("门店间调货没启用（配货设置 ③）"))
            return
        rows = self._urgent_plan()
        if not rows:
            self.flash(tr("这家店没有要调货的紧急缺货商品"))
            return
        ok = [r for r in rows if r["frm"] is not None]
        if not _UrgentDialog(self, rows, self.page.settings).exec() or not ok:
            return
        changes = {r["key"]: {"from": r["frm"], "pieces": r["pieces"]} for r in ok}
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            before = self.page.set_transfers(changes)
            self.refresh_transfers(rows={(k[0], k[2]) for k in changes})
        finally:
            QApplication.restoreOverrideCursor()
        moved = self._moves()[0]
        done = sum(1 for k in changes if k in moved)
        self._urgent_undo = before
        self.b_urgent_undo.show()
        self.flash(tr("已安排 {0} 个紧急缺货商品调货", done) +
                   (tr("，{0} 个库存不够调不了", len(changes) - done) if done < len(changes) else ""))

    def undo_urgent_transfer(self):
        before, self._urgent_undo = self._urgent_undo, None
        self.b_urgent_undo.hide()
        if not before:
            return
        self.page.set_transfers(before, restore=True)
        self.refresh_transfers(rows={(k[0], k[2]) for k in before})
        self.flash(tr("已撤销紧急缺货调货"))

    def _paint_urgent_btn(self):
        btn = self.store_group.checkedButton()
        sid = btn.property("sid") if btn else ALL
        n = 0
        if sid not in (None, ALL) and self.page.calc and self.page.transfer_cfg().get("enabled"):
            path = self.f_sup.currentData()
            moved_in = self._moves()[0]
            dem = self.page.calc.get("demand", {}).get(sid, {})
            n = sum(1 for sc, it, s_ in self.detail if s_ == sid and (path in (None, ALL) or sc["path"] == path)
                    and (sc["path"], sid, it["row"]) not in moved_in
                    and self._orig(sc, sid, it["row"]) and S.is_urgent(dem.get(it.get("db_code") or it["code"])))
        self.b_urgent.set_count(n or None)
        self.b_urgent.setVisible(bool(n))

    def _filter(self, *_):
        if not self.detail or self._loading:
            return
        sup = self.f_sup.currentData()
        btn = self.store_group.checkedButton()
        store = btn.property("sid") if btn else ALL
        view = self.f_view.currentData()
        text = self.f_text.text().strip().lower()
        calc = self.page.calc
        shown = 0
        self.table.setUpdatesEnabled(False)
        base = {}
        hf = self.hf if self.hf.active() else None
        for i, (sc, it, sid) in enumerate(self.detail):
            key = (sc["path"], sid, it["row"])
            hide = (sup not in (None, ALL) and sc["path"] != sup) or (store not in (None, ALL) and sid != store)
            if not hide and view == "order":   # 2026-11-26 用户：只看要订的 = 订货箱数 > 0（以前 0 箱的也混进来）
                hide = self._cur(sc, sid, it["row"]) <= 0
            elif not hide and view == "changed":   # 判断是多订 / 少订 / 建议调货的
                hide = self._verdict(sc, it, sid)[0] not in ("transfer", "more", "less")
            elif not hide and view == "transfer":
                hide = not self._transfer_key(sc, it, sid)
            elif not hide and view == "edited":
                hide = key not in self.page.edited
            elif not hide and view == "many":
                hide = not self._many(self._sugg(sc, sid, it["row"]))
            elif not hide and view == "oldrec":
                hide = not self._oldrec_of(it, sid)
            elif not hide and view == "marked":
                hide = not self._mark(i)
            elif not hide and view == "urgent":    # 紧急缺货：库存（含在途）够卖不到 7 天（和起订量检查的红格一样算）
                hide = not S.is_urgent(calc["demand"].get(sid, {}).get(it.get("db_code") or it["code"]))
            if not hide and text:
                hide = text not in f"{S.item_code(it)} {it['ean']} {it['desc']}".lower()
            r = self.pos[i]
            base[r] = hide
            if not hide and hf is not None:
                hide = not hf.accepts(r)                # 右键表头的列筛选
            self.table.setRowHidden(r, hide)
            shown += not hide
        self._base_hide = base
        self.table.setUpdatesEnabled(True)
        self._shown = shown
        self._update_status()
        self._paint_urgent_btn()

    def _update_status(self):
        colli = amt = 0.0
        for i, (sc, it, sid) in enumerate(self.detail):
            if self.table.isRowHidden(self.pos[i]):
                continue
            n = self._cur(sc, sid, it["row"])
            colli += n
            amt += n * it["pack"] * it["price"]
        self.status_l.setText(tr("显示 {0} / {1} 行 · 已改 {2} 处 · 当前筛选合计 {3:g} 箱 · €{4:,.2f}",
                                 self._shown, len(self.detail), len(self.page.edited), round(colli, 2), amt))

    def export(self):
        if not self.detail:
            return
        if self._loading:
            self.flash(tr("还在载入，稍等一下"))
            return
        path, _ = QFileDialog.getSaveFileName(self, tr("导出 Excel"), os.path.join(
            self.page.folder.text(), f"订货明细_{datetime.now():%Y%m%d_%H%M}.xlsx"), tr("Excel 文件 (*.xlsx)"))
        if not path:
            return
        cols = [c for c in self._visual_cols() if not self.table.isColumnHidden(c) and c != _col(IMG_K)]   # 按现在看到的列导出（图片列没有文字）
        heads = [self.table.horizontalHeaderItem(c).text().replace(" ✎", "").replace(" ⏷", "") for c in cols]
        rows = [[self.table.item(r, c).text() for c in cols] for r in range(self.table.rowCount())
                if not self.table.isRowHidden(r)]
        from erp_widgets import report_book
        num = {k for k, c in enumerate(cols) if c in self._num_cols}
        wb = report_book(tr("订货明细"), heads, rows, numeric=num or None)
        try:
            wb.save(path)
            self.flash(tr("已导出"))
        except Exception as e:
            QMessageBox.critical(self, tr("导出"), tr("导出失败：{0}", e))
            return
        from erp_widgets import open_file
        open_file(self, path, tr("导出 Excel"))
