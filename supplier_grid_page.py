# -*- coding: utf-8 -*-
"""
Griglia → 供应商 Griglia（2026-12-04 第 1 步：全部供应商的 SCHEDA 导入程序；12-05 第 2 步：在程序里改）。数据见 supplier_grid.py。

  页头：几家供应商 · 几个商品 · 什么时候导入的；右边 导入检查（n）· 改动记录（n）· ⋯ · 从 SCHEDA 导入
  导入以后 SCHEDA 改过 / 新加的：页头下面一行提示 +「重新导入」
  左边：供应商列表（总仓采购 / 门店采购 → 星期 → 供应商，带商品数、要核对的数），能搜
  右边：选中供应商的名字 · 公司 · 起订量（供应商资料 / 打开 SCHEDA 按钮）；全部商品 / 要核对的；商品表（带图片）
第 2 步：表格里双击格子改（品名 / 条码 / Cod.Art. / 货号 / 箱规 / 件价）→ 黄底「没保存」→「保存改动」先过合理性检查、
写生效日期，存进改动记录（蓝底 = 程序里改了、还没写回 SCHEDA）；批量改价、导入供应商价目表也走同一个保存窗口；
改动记录窗口里按一次保存撤销。SCHEDA（Excel）一个格子都不改，写回 SCHEDA 是第 3 步。
12-10「原表 / 精简」两种看法（用户：品牌供应商 Griglia 也要和原文件一样，像 DETERSIVO 那样）：原表 = 照这家 SCHEDA 商品页的列、
顺序、表头（NO. · Immagine · Cod.Art. … IMPORTO，表头上面一条 DETTAGLIO ORDINE），图片画在 Immagine 列；
看几家供应商时用标准的 11 列，后面加 供应商 · 订货日。精简 = 以前那几列。
"""
import os
import threading

from PySide6.QtCore import Qt, QObject, Signal, QTimer, QDate
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QHeaderView, QTreeWidget,
                               QTreeWidgetItem, QDialog, QAbstractItemView, QMessageBox, QPushButton, QCheckBox,
                               QComboBox, QDoubleSpinBox, QDateEdit, QFileDialog)

import supplier_grid as SG
from i18n import tr
from theme import T

HEADS = ["商品", "条码", "Cod.Art.", "供应商货号", "箱规", "件价", "箱价", "供应商", "订货日", "要核对"]
C_PACK, C_PRICE, C_BOX, C_SUP, C_DAY, C_MARK = 4, 5, 6, 7, 8, 9
EAN_ROLE = Qt.UserRole + 31
ALL = "__all__"
COL_FIELD = {0: "desc", 1: "ean", 2: "code", 3: "sup_code", C_PACK: "pack", C_PRICE: "price"}   # 能改的列
N0 = len(HEADS)                   # 前面是精简看法的列，后面是原表的列（编号 "o:" + 表头）
O_WIDTH = {"NO.": 44, "COD.ART.": 76, "CODICE FORNITORE": 100, "CODICE EAN": 136, "DESCRIZIONE PRODOTTO": 280,
           "PZ*COLLI": 80, "COLLI": 56, "QTÀ ORDINE": 90, "PREZZO NETTO": 104, "IMPORTO": 96}
O_ROW = 48                        # 原表的行高（SCHEDA 是 35 磅 ≈ 47 像素）；图片跟着小一点
O_IMG = 40
ZOOM_MIN, ZOOM_MAX, ZOOM_STEP = 0.6, 1.6, 0.1   # 缩放（和 DETERSIVO 商品目录一样）
FONT0, HEAD0 = 13, 12
O_NUM = {"NO.", "PZ*COLLI", "COLLI", "QTÀ ORDINE"}


class _Sig(QObject):
    done = Signal(object)


def _money(v):
    if v in (None, ""):
        return ""
    s = f"{v:,.4f}".rstrip("0").rstrip(".")
    if "." not in s:
        s += ".00"
    elif len(s.split(".")[1]) == 1:
        s += "0"
    return "€" + s


def _n(v):
    if v in (None, ""):
        return ""
    return f"{int(v):,}" if float(v) == int(v) else f"{v:g}"


def _show(f, v):
    """一个字段的值给人看：件价 €、箱规数字、空的写「空」"""
    if v in (None, ""):
        return tr("空")
    if f == "price":
        return _money(v)
    if f == "pack":
        return _n(v)
    return str(v)


def _pct(old, new):
    try:
        if old and new is not None and float(old):
            return "%+.1f%%" % ((float(new) - float(old)) / float(old) * 100)
    except (TypeError, ValueError):
        pass
    return ""


class SupplierGridPage:
    def __init__(self, win, settings, ui):
        self.win, self.settings, self.ui = win, settings, ui
        self.book = None
        self.rows = []               # 现在列表里的商品（选中的供应商 / 全部）
        self.sid = ALL
        self.view = "all"
        self.mode = ((settings or {}).get("supplier_grid_cols") or {}).get("view") or "excel"   # 原表 / 精简
        self.okeys, self.ocols, self._built = [], {}, None
        self.thumbs2 = None
        self._zoom = 1.0
        self._pend_ratio = {}         # 缩放时藏着的列：显示出来时再按这个比例改宽度
        self._px = FONT0
        self._fids = []
        self.page = None
        self.thumbs = None
        self.running = False
        self.pending = {}            # 改了还没保存的：(供应商 id, 商品键) → {"it": 商品, "ch": {字段: 新值}}
        self.sig = _Sig()
        self.sig.done.connect(self._imported)

    # ------------------------------------------------------------------ 页面
    def build(self):
        from page_kit import Hero, Card, Seg, button, more_menu
        from erp_widgets import TableSortFilter, CountButton, FillColumn
        import settings as ST
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(28, 22, 28, 20)
        lay.setSpacing(14)
        self.hero = Hero(tr("品牌供应商 Griglia"), tr("还没导入"), tip=tr(
            "全部品牌供应商（总仓采购 + 门店采购）的 SCHEDA 读进程序：一家供应商一份商品资料。"
            "价格、箱规在这里改（双击格子），保存进改动记录；SCHEDA 现在不改，以后点「更新 SCHEDA」再写回"))
        self.b_issues = self.hero.add(CountButton(tr("导入检查"), None, tone="warn"))
        self.b_issues.setToolTip(tr("读不了的文件、门店页和汇总页不一样、件价 / 箱规可疑、同一条码好几行、两家供应商都有"))
        self.b_issues.clicked.connect(self._show_issues)
        self.b_hist = self.hero.add(CountButton(tr("改动记录"), None))
        self.b_hist.setToolTip(tr("程序里改过的价格、箱规等：谁、什么时候、怎么改的，可以按一次保存撤销。"
                                  "数字 = 改了还没写回 SCHEDA 的商品（订货现在还是照 SCHEDA）"))
        self.b_hist.clicked.connect(self._show_history)
        self.b_more, _acts = more_menu([
            (tr("重新读改动记录"), self._refresh, tr("读别的电脑刚保存的改动")),
            (tr("撤销上一次更新 SCHEDA"), self._undo_writeback, tr("选中的供应商最近一次写回 SCHEDA：用写回前的备份换回去（写回以后 SCHEDA 没人再改过才行）")),
            (tr("打开数据文件夹"), self._open_store, tr("程序存导入数据和改动记录的文件夹（同步文件夹里的 Griglia programma）")),
        ])
        self.hero.add(self.b_more)
        self.b_import = self.hero.add(button(tr("从 SCHEDA 导入"), self._import, primary=True, tip=tr(
            "读总仓采购（周一…周五）和门店采购文件夹里全部 SCHEDA，存一份进程序。只读 Excel，不改文件；"
            "大约要一两分钟")))
        lay.addWidget(self.hero)

        self.changed_bar = QWidget()
        cb = QHBoxLayout(self.changed_bar)
        cb.setContentsMargins(0, 0, 0, 0)
        cb.setSpacing(8)
        self.changed_lbl = QLabel("")
        self.changed_lbl.setObjectName("Faint")
        self.b_reimport = button(tr("重新导入"), self._import, name="Link")
        cb.addWidget(self.changed_lbl)
        cb.addWidget(self.b_reimport)
        cb.addStretch()
        self.changed_bar.hide()
        lay.addWidget(self.changed_bar)

        body = QHBoxLayout()
        body.setSpacing(14)
        # ---- 左：供应商
        left = Card(tr("供应商"), tip=tr("按总仓采购 / 门店采购、订货星期分组；数字 = 商品数，⚠ = 要核对的"),
                    margins=(16, 12, 16, 12))
        left.setFixedWidth(300)
        self.search_s = QLineEdit()
        self.search_s.setPlaceholderText(tr("供应商"))
        self.search_s.setClearButtonEnabled(True)
        self.search_s.textChanged.connect(self._filter_tree)
        left.v.addWidget(self.search_s)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(2)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.setRootIsDecorated(True)
        self.tree.itemSelectionChanged.connect(self._pick)
        left.v.addWidget(self.tree, 1)
        body.addWidget(left)

        # ---- 右：商品
        right = Card("", margins=(16, 12, 16, 12))
        head = QHBoxLayout()
        head.setSpacing(8)
        tv = QVBoxLayout()
        tv.setSpacing(2)
        self.d_title = QLabel(tr("全部供应商"))
        self.d_title.setObjectName("Section")
        self.d_sub = QLabel("")
        self.d_sub.setObjectName("Faint")
        self.d_sub.setWordWrap(True)
        tv.addWidget(self.d_title)
        tv.addWidget(self.d_sub)
        head.addLayout(tv, 1)
        self.b_batch = button(tr("批量改价"), self._batch, tip=tr(
            "选中的商品（没选就是列表里看得到的全部）件价一起涨 / 降几个百分点，或者件价 / 箱规改成一个数。先在表格里黄底预览，"
            "点「保存改动」才存"))
        self.b_pl = button(tr("导入价目表"), self._pricelist, tip=tr(
            "供应商发来的新价目表（Excel / CSV）和这家供应商的商品逐个对：涨价、降价、箱规变了、新商品、价目表里没有；"
            "勾选要改的再保存"))
        self.b_write = CountButton(tr("更新 SCHEDA"), None)
        self.b_write.setToolTip(tr("把程序里改过的件价、箱规等写进这家供应商的 SCHEDA（订货用的 Excel）。写之前列出每一个要改的格子"
                                   "给你确认；先在副本上改、逐格核对，再放回；写之前备份，可以撤销"))
        self.b_write.clicked.connect(self._writeback)
        self.b_info = button(tr("供应商资料"), self._show_info,
                             tip=tr("SCHEDA ANAGRAFICA 那一页：公司、联系人、邮箱、付款、起订量（可以改）"))
        self.b_open = button(tr("打开 SCHEDA"), self._open_scheda, tip=tr("用 Excel 打开这家供应商的 SCHEDA（只看，程序不改）"))
        for b in (self.b_batch, self.b_pl, self.b_write, self.b_info, self.b_open):
            head.addWidget(b, 0, Qt.AlignTop)
        right.v.addLayout(head)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.seg = Seg([("all", tr("全部商品")), ("warn", tr("要核对的"))], self.view, tip=tr(
            "要核对的：件价 / 箱规可疑或没写、门店页和汇总页不一样"))
        self.seg.changed.connect(self._set_view)
        from PySide6.QtWidgets import QSizePolicy
        self.seg.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        bar.addWidget(self.seg)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("商品 / 条码 / 编号 / 货号"))
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(260)
        self.search.textChanged.connect(lambda _t: self.ctl.render())
        bar.addWidget(self.search)
        bar.addStretch()
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        bar.addWidget(self.count)
        self.mode_seg = Seg([("excel", tr("原表")), ("simple", tr("精简"))], self.mode, tip=tr(
            "原表 = 和这家供应商的 SCHEDA 一样的列、顺序和表头（看几家供应商时用标准的 SCHEDA 列，后面加供应商、订货日）；"
            "精简 = 只放常看的几列。两种看法都能双击格子改件价、箱规等"))
        self.mode_seg.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.mode_seg.changed.connect(self._set_mode)
        bar.addWidget(self.mode_seg)
        from PySide6.QtWidgets import QMenu
        self.b_freeze = QPushButton(tr("冻结列"))
        self.b_freeze.setObjectName("Chip")
        self.b_freeze.setCursor(Qt.PointingHandCursor)
        self.b_freeze.setToolTip(tr("左右滚的时候前面几列不动（和 Excel「冻结窗格」一样）"))
        self._freeze_menu = QMenu(self.b_freeze)
        self._freeze_menu.aboutToShow.connect(self._fill_freeze_menu)
        self.b_freeze.setMenu(self._freeze_menu)
        bar.addWidget(self.b_freeze)
        right.v.addLayout(bar)

        # 改了还没保存：一行提示 + 保存改动 / 放弃改动
        self.pend_bar = QWidget()
        pb = QHBoxLayout(self.pend_bar)
        pb.setContentsMargins(10, 6, 10, 6)
        pb.setSpacing(8)
        self.pend_lbl = QLabel("")
        pb.addWidget(self.pend_lbl)
        pb.addStretch()
        self.b_discard = button(tr("放弃改动"), self._discard)
        self.b_save = button(tr("保存改动"), self._save_pending, primary=True, tip=tr(
            "先做合理性检查（件价 / 箱规变太多、和别家同一条码差很多倍、条码不对），写生效日期，再存进改动记录"))
        pb.addWidget(self.b_discard)
        pb.addWidget(self.b_save)
        self.pend_bar.hide()
        right.v.addWidget(self.pend_bar)

        self.t = self.ui.make_table([tr(h) for h in HEADS], numeric_cols=(C_PACK, C_PRICE, C_BOX))
        from erp_widgets import BandHeader                 # 原表：表头上面一条分组（和 SCHEDA 第 4 行 DETTAGLIO ORDINE 一样）
        self.t.setHorizontalHeader(BandHeader(self.t))
        self.t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for c, wd in enumerate([300, 136, 76, 110, 58, 76, 80, 150, 64, 200]):
            self.t.setColumnWidth(c, wd)
        self.t.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.t.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.t.itemChanged.connect(self._cell_edited)
        self.thumbs = _add_thumbs(self.t, self.settings)
        self.ctl = TableSortFilter(self.t, lambda: len(self.rows), self._text, self._fill, hide=self._hidden,
                                   key=self._key, numeric=(C_PACK, C_PRICE, C_BOX), lazy=True)
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("{0:,} / {1:,}", n, tot)))
        cfg = self.settings.setdefault("supplier_grid_cols", {})
        save = lambda: ST.save_settings(self.settings)
        self.fill0 = FillColumn(self.t, 0, min_w=160 + ((self.thumbs.size + 10) if self.thumbs is not None else 0),
                                last_w=200, cfg=cfg, key="items_fill_user", save=save)
        # 原表的列和「记住列」在第一次读到数据时建（_ensure_cols：每家供应商的表头合起来）
        right.v.addWidget(self.t, 1)
        right.v.addLayout(self._zoom_bar())
        self._setup_freeze_zoom()
        body.addWidget(right, 1)
        lay.addLayout(body, 1)
        self.page = w
        self.reload()
        return w

    # ------------------------------------------------------------------ 数据
    def reload(self):
        """读最近一次导入 + 全部改动记录（小文件，很快）；读不了在页头写原因。没保存的改动丢掉（调用方先问过）"""
        try:
            self.book = SG.load(self.settings)
        except Exception as e:
            self.book = None
            self.hero.set_sub(tr("导入的数据读不了：{0}", e))
        self.pending = {}
        self._paint_all()
        if self.book is not None and self.book.stale:
            self.win.show_toast(tr("有 {0} 处程序里改的，后来 SCHEDA 里又被改成别的值：照 SCHEDA。看「改动记录」",
                                   len(self.book.stale)), 6000)

    def _refresh(self):
        if not self._ask_drop_pending(tr("重新读改动记录")):
            return
        self.reload()
        self.win.show_toast(tr("改动记录读好了"))

    def _ask_drop_pending(self, title):
        """有改了还没保存的：问要不要丢掉；返回 True = 可以继续"""
        if not self.pending:
            return True
        return QMessageBox.question(self.win, title, tr(
            "有 {0} 个商品改了还没保存，继续会丢掉这些改动。继续吗？", len(self.pending))) == QMessageBox.Yes

    def _paint_all(self):
        self._ensure_cols()
        b = self.book
        if b is None:
            if not SG.roots(self.settings):
                self.hero.set_sub(tr("没有找到总仓采购 / 门店采购的 SCHEDA 文件夹，先在采购页面选好文件夹"))
            elif "读不了" not in self.hero.sub.text():
                self.hero.set_sub(tr("还没导入：点右上角「从 SCHEDA 导入」"))
            self.b_issues.set_count(None)
            self.b_hist.set_count(None)
            self.pending = {}
            self._paint_pending()
            self.tree.clear()
            self.rows = []
            self.ctl.render()
            self._paint_head()
            self.changed_bar.hide()
            return
        n_items = len(b.items)
        who = b.imp.get("user") or ""
        self.hero.set_sub(tr("{0} 家供应商 · {1:,} 个商品 · {2} 从 SCHEDA 导入{3}", len(b.suppliers), n_items, b.when,
                             f"（{who}）" if who else ""))
        self.b_issues.set_count(b.warn_count() or None)
        self.b_hist.set_count(b.pending_count() or None)
        self._paint_pending()
        self._fill_tree()
        self._check_changed()
        self._pick()

    def _check_changed(self):
        """导入以后 SCHEDA 改过 / 新加的文件（只看大小和修改时间，不打开文件）"""
        if self.book is None:
            self.changed_bar.hide()
            return
        try:
            ch = self.book.changed_files(settings=self.settings)
        except Exception:
            ch = []
        if not ch:
            self.changed_bar.hide()
            return
        names = "\n".join(f"{k}：{f}" for k, f in ch[:30]) + ("\n…" if len(ch) > 30 else "")
        self.changed_lbl.setText(tr("导入以后有 {0} 个 SCHEDA 文件改过或新加了，程序里看到的还是导入时的样子", len(ch)))
        self.changed_lbl.setToolTip(names)
        self.changed_bar.show()

    def _fill_tree(self):
        b = self.book
        self.tree.blockSignals(True)
        self.tree.clear()
        top = QTreeWidgetItem([tr("全部供应商"), f"{len(b.items):,}"])
        top.setData(0, Qt.UserRole, ALL)
        self.tree.addTopLevelItem(top)
        groups = {}
        order = {d: i for i, d in enumerate(SG.SO.DAY_FOLDERS)}
        for s in sorted(b.suppliers, key=lambda s: (s["kind"] != "central", order.get(s["day"], 9), s["name"].upper())):
            g = groups.get(s["kind"])
            if g is None:
                n = sum(len(x["items"]) for x in b.suppliers if x["kind"] == s["kind"])
                g = QTreeWidgetItem([tr(SG.KIND_TEXT[s["kind"]]), f"{n:,}"])
                g.setData(0, Qt.UserRole, "kind:" + s["kind"])
                self.tree.addTopLevelItem(g)
                groups[s["kind"]] = g
                g._days = {}
            dg = g._days.get(s["day"])
            if dg is None:
                dg = QTreeWidgetItem([tr(s["day"] or "—"), ""])
                dg.setData(0, Qt.UserRole, "day:%s:%s" % (s["kind"], s["day"]))
                g.addChild(dg)
                g._days[s["day"]] = dg
            warns = b.sup_warns(s["id"])
            it = QTreeWidgetItem([s["name"], (f"⚠ {warns}  " if warns else "") + f"{len(s['items']):,}"])
            it.setData(0, Qt.UserRole, s["id"])
            it.setToolTip(0, "\n".join(v for v in (s["name"], s.get("company"), s.get("file")) if v))
            if warns:
                it.setForeground(1, QColor(T("warn")))
                it.setToolTip(1, tr("{0} 个要核对的", warns))
            it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            dg.addChild(it)
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setExpanded(True)
            self.tree.topLevelItem(i).setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
        self.tree.blockSignals(False)
        self._select_sid(self.sid)
        self._filter_tree()

    def _select_sid(self, sid):
        def walk(it):
            if it.data(0, Qt.UserRole) == sid:
                return it
            for j in range(it.childCount()):
                r = walk(it.child(j))
                if r:
                    return r
            return None
        for i in range(self.tree.topLevelItemCount()):
            hit = walk(self.tree.topLevelItem(i))
            if hit:
                self.tree.blockSignals(True)
                self.tree.setCurrentItem(hit)
                self.tree.blockSignals(False)
                return
        self.sid = ALL

    def _filter_tree(self):
        q = self.search_s.text().strip().lower()

        def walk(it):
            kids = [walk(it.child(j)) for j in range(it.childCount())]
            mine = not q or q in it.text(0).lower() or q in (it.toolTip(0) or "").lower()
            show = mine if not kids else (any(kids) or (mine and it.data(0, Qt.UserRole) != ALL))
            if it.data(0, Qt.UserRole) == ALL:
                show = True
            it.setHidden(not show)
            if q and kids:
                it.setExpanded(True)
            return show and it.data(0, Qt.UserRole) != ALL
        for i in range(self.tree.topLevelItemCount()):
            walk(self.tree.topLevelItem(i))

    def _pick(self):
        it = self.tree.currentItem()
        sid = it.data(0, Qt.UserRole) if it is not None else ALL
        self.sid = sid or ALL
        b = self.book
        if b is None:
            self.rows = []
        elif self.sid == ALL:
            self.rows = b.items
        elif self.sid.startswith("kind:"):
            k = self.sid[5:]
            self.rows = [x for x in b.items if b.by_id[x["sup"]]["kind"] == k]
        elif self.sid.startswith("day:"):
            _, k, d = self.sid.split(":", 2)
            self.rows = [x for x in b.items if b.by_id[x["sup"]]["kind"] == k and b.by_id[x["sup"]]["day"] == d]
        else:
            self.rows = [x for x in b.items if x["sup"] == self.sid]
        self._paint_head()
        self._apply_cols()
        self.ctl.render()
        if getattr(self, "_last_sid", None) != self.sid:     # 换了一家：回到左上角（不带着上一家滚到的位置）
            self._last_sid = self.sid
            self.t.scrollToTop()
            self.t.horizontalScrollBar().setValue(0)

    def _cur_sup(self):
        return (self.book.by_id.get(self.sid) if self.book else None)

    def _paint_head(self):
        s = self._cur_sup()
        self.b_info.setEnabled(s is not None)
        self.b_open.setEnabled(s is not None)
        self.b_pl.setEnabled(s is not None)
        self.b_batch.setEnabled(self.book is not None)
        n = sum(1 for it in (s or {}).get("items") or () if it.get("orig")) if s else 0
        self.b_write.set_count(n or None)
        self.b_write.setEnabled(bool(n))
        if s is None:
            it = self.tree.currentItem()
            self.d_title.setText(it.text(0) if it is not None and self.book else tr("全部供应商"))
            self.d_sub.setText(tr("选左边一家供应商看它的资料") if self.book else "")
            return
        from store_orders import moq_text
        bits = [s.get("company") or "", tr(SG.KIND_TEXT[s["kind"]]) + (" · " + tr(s["day"]) if s.get("day") else "")]
        try:
            mq = moq_text(s.get("moq") or {})
        except Exception:
            mq = ""
        if mq and mq != "无":
            bits.append(tr("起订 {0}", mq))
        mail = next((v for k, v in s.get("anagrafica") or [] if k.upper().startswith("EMAIL") and v), "")
        if mail:
            bits.append(mail)
        self.d_title.setText(s["name"])
        self.d_sub.setText(" · ".join(b for b in bits if b))
        self.d_sub.setToolTip(s["file"])

    def _set_view(self, k):
        self.view = k
        self._apply_cols()
        self.ctl.render()

    # ------------------------------------------------------------------ 原表的列
    def _ensure_cols(self):
        """原表的列 = 标准 SCHEDA 的 11 列 + 有的供应商多出来的列（按表头认）；列变了才重建，顺带「记住列」"""
        from PySide6.QtWidgets import QTableWidgetItem
        import settings as ST
        info = {}
        for c in SG.std_layout()["cols"]:
            info[c["key"]] = c
        for s in (self.book.suppliers if self.book else ()):
            s["_kj"] = {c["key"]: j for j, c in enumerate(SG.layout(s)["cols"])}
            for c in SG.layout(s)["cols"]:
                info.setdefault(c["key"], c)
        keys = list(info)
        if self._built == tuple(keys):
            return
        t = self.t
        t.setColumnCount(N0 + len(keys))
        num = set(t._numeric)
        for n, k in enumerate(keys):
            c = info[k]
            col = N0 + n
            hi = QTableWidgetItem(c["name"])
            tip = tr("SCHEDA 原来的列 · {0}", c["group"] or "") if c["name"] else \
                tr("SCHEDA 里 {0} 列没有表头", c["letter"])
            if c["f"]:
                tip += "\n" + tr("双击格子可以改（和精简看法里改的是同一个）")
            hi.setToolTip(tip)
            if c["f"] in ("pack", "price") or c["fmt"] == "money" or k in O_NUM:
                num.add(col)
                hi.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            t.setHorizontalHeaderItem(col, hi)
            t.setColumnWidth(col, max(O_WIDTH.get(k, 100), self._head_w(hi.text())))
        t._numeric = num
        self.ctl.numeric = set(self.ctl.numeric) | {N0 + n for n, k in enumerate(keys)
                                                    if info[k]["f"] in ("pack", "price") or info[k]["fmt"] == "money"
                                                    or k in O_NUM}
        self.ctl.titles = [t.horizontalHeaderItem(c).text() for c in range(t.columnCount())]
        self.okeys, self.ocols = keys, {N0 + n: info[k] for n, k in enumerate(keys)}
        self.t.horizontalHeader().set_bands({N0 + n: (info[k]["group"] or SG.STD_GROUP) for n, k in enumerate(keys)})
        ofids = ["o:" + k for k in keys]
        fids = list(range(N0)) + ofids
        cfg = self.settings.setdefault("supplier_grid_cols", {})
        save = lambda: ST.save_settings(self.settings)
        if "items2_columns" not in cfg:                    # 第一次：原表的列排在前面（精简看法的列藏着，不影响）
            cfg["items2_columns"] = ofids + list(range(N0))
            cfg["items2_columns_ver"] = 1
        self.ctl.remember(cfg, "items2", save, fids, default_hidden=(C_BOX,), ver=1)
        self.ctl._chooser.forced = self._forced
        img = next((N0 + n for n, k in enumerate(keys) if info[k]["img"]), None)
        self._fids = fids
        if img is not None and self.thumbs is not None and self.thumbs2 is None:
            self.thumbs2 = _add_thumbs(t, self.settings, col=img)
            self.thumbs2.size = min(self.thumbs2.size, O_IMG)
            t.setColumnWidth(img, max(t.columnWidth(img), self.thumbs2.size + 16, self._head_w(info[keys[img - N0]]["name"])))
        self._img_col = img
        self._desc_col = N0 + keys.index("DESCRIZIONE PRODOTTO") if "DESCRIZIONE PRODOTTO" in keys else None
        self._price_col = next((N0 + n for n, k in enumerate(keys) if info[k]["f"] == "price"), None)
        self._built = tuple(keys)
        self._copy_thumbs()
        self._apply_cols()

    # ------------------------------------------------------------------ 冻结列 / 缩放（和 DETERSIVO 商品目录一样）
    def _zoom_bar(self):
        from PySide6.QtWidgets import QSlider
        foot = QHBoxLayout()
        foot.setSpacing(6)
        hint = QLabel(tr("Ctrl + 滚轮缩放"))
        hint.setObjectName("Faint")
        foot.addStretch()
        foot.addWidget(hint)
        b_out, b_in = QPushButton("−"), QPushButton("+")
        for b in (b_out, b_in):
            b.setFixedSize(30, 28)
            b.setStyleSheet("QPushButton { padding: 0; min-height: 0; font-size: 16px; font-weight: 600; }")
            b.setCursor(Qt.PointingHandCursor)
        b_out.setToolTip(tr("缩小（Ctrl −）"))
        b_in.setToolTip(tr("放大（Ctrl +）"))
        b_out.clicked.connect(lambda: self.zoom_by(-ZOOM_STEP))
        b_in.clicked.connect(lambda: self.zoom_by(ZOOM_STEP))
        self.zoom_slider = QSlider(Qt.Horizontal)
        self.zoom_slider.setRange(int(ZOOM_MIN * 100), int(ZOOM_MAX * 100))
        self.zoom_slider.setSingleStep(10)
        self.zoom_slider.setPageStep(10)
        self.zoom_slider.setFixedWidth(120)
        self.zoom_slider.setValue(100)
        self.zoom_slider.valueChanged.connect(lambda v: self.zoom_to(v / 100.0))
        self.zoom_lbl = QPushButton("100%")
        self.zoom_lbl.setFixedSize(60, 28)
        self.zoom_lbl.setStyleSheet("QPushButton { padding: 0; min-height: 0; }")
        self.zoom_lbl.setCursor(Qt.PointingHandCursor)
        self.zoom_lbl.setToolTip(tr("点一下回到 100%（Ctrl 0）"))
        self.zoom_lbl.clicked.connect(lambda: self.zoom_to(1.0))
        for x in (b_out, self.zoom_slider, b_in, self.zoom_lbl):
            foot.addWidget(x)
        return foot

    def _setup_freeze_zoom(self):
        from PySide6.QtGui import QKeySequence, QShortcut
        from griglia_catalog_page import FrozenCols, _WheelZoom
        t = self.t
        self._keys = QObject(t)                    # FrozenCols 要（DETERSIVO 的粘贴 / 清空，这里不用）
        t.viewport().installEventFilter(_WheelZoom(self))
        self.frozen = FrozenCols(self)
        t.horizontalScrollBar().rangeChanged.connect(lambda *_a: self._fix_hscroll())   # Qt 算错了就马上改回来
        self.frozen.MAX_SHARE = 0.85               # 冻住的列最多占八成五（先把品名缩窄，还放不下才少冻几列；品名一定要冻住）
        f0 = self.fill0
        _fit0 = f0.fit

        def fit0(force=False):                     # 精简：商品列铺满；原表：最后一列不铺满（60% 时 IMPORTO 被拉得很宽）
            if self.mode == "simple":
                return _fit0(force)
            hh = t.horizontalHeader()
            hh.setStretchLastSection(False)
            vis = [hh.logicalIndex(v) for v in range(t.columnCount())]
            vis = [c for c in vis if not t.isColumnHidden(c)]
            if vis:                                 # 以前铺满时被拉宽的最后一列放回原来的宽度（不然往右滚到底是一大片空白）
                last = vis[-1]
                k = self.okeys[last - N0] if last >= N0 and last - N0 < len(self.okeys) else None
                want = int(round(O_WIDTH.get(k, 100) * self._zoom)) if k else int(round(110 * self._zoom))
                if t.columnWidth(last) > want * 1.5:
                    t.setColumnWidth(last, want)
            self._fix_hscroll()
        f0.fit = fit0
        for seq, fn in ((QKeySequence.ZoomIn, lambda: self.zoom_by(ZOOM_STEP)), ("Ctrl+=", lambda: self.zoom_by(ZOOM_STEP)),
                        (QKeySequence.ZoomOut, lambda: self.zoom_by(-ZOOM_STEP)), ("Ctrl+0", lambda: self.zoom_to(1.0))):
            sc = QShortcut(QKeySequence(seq), t)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
        self._apply_zoom(float(self._cfg().get("zoom") or 1.0), scale_cols=False, render=False)

    def _cfg(self):
        return self.settings.setdefault("supplier_grid_cols", {})

    def _save(self):
        import settings as ST
        ST.save_settings(self.settings)

    def zoom_by(self, d):
        self.zoom_to(self._zoom + d)

    def zoom_to(self, z):
        z = round(max(ZOOM_MIN, min(ZOOM_MAX, z)), 2)
        if abs(z - self._zoom) < 1e-6:
            return
        self._apply_zoom(z)
        self._cfg()["zoom"] = z
        self._save()

    def _img_sizes(self):
        """(原表 Immagine 列的图, 精简商品列的图, 行高)，按现在的缩放"""
        import product_images as PI
        z = self._zoom
        base = getattr(self, "_thumb0", None) or (self.thumbs.size if self.thumbs is not None else 0)
        self._thumb0 = base
        if self.mode != "simple":
            img = max(18, int(round(O_IMG * z)))
            return img, max(18, int(round(base * z))), max(20, int(round(O_ROW * z)))
        rowh = int(round((PI.row_height(self.settings) if self.thumbs is not None else 38) * z))
        return max(18, int(round(O_IMG * z))), max(18, int(round(base * z))), max(20, rowh)

    def _apply_zoom(self, z, scale_cols=True, render=True):
        """字号、表头、图片、行高按比例；列宽跟着放大缩小（记的是缩放后的宽度，重开程序不会再乘一次）"""
        t = self.t
        ratio = z / self._zoom if self._zoom else 1.0
        self._zoom = z
        if scale_cols and abs(ratio - 1) > 1e-6:
            pend = self._pend_ratio
            for c in range(t.columnCount()):
                if t.isColumnHidden(c):                    # 藏着的列读不到宽度：等它显示出来再乘（不然变成 28）
                    pend[c] = pend.get(c, 1.0) * ratio
                else:
                    t.setColumnWidth(c, max(28, int(round(t.columnWidth(c) * ratio))))
        self._px = max(8, int(round(FONT0 * z)))
        t.setStyleSheet(f"QTableWidget::item {{ padding: 2px {max(3, int(round(8 * z)))}px; }}")
        t.horizontalHeader().setStyleSheet(
            f"QHeaderView::section {{ font-size: {max(8, int(round(HEAD0 * z)))}px; "
            f"padding: {max(3, int(round(9 * z)))}px {max(3, int(round(8 * z)))}px; }}")
        self._row_h()
        pct = int(round(z * 100))
        self.zoom_lbl.setText(f"{pct}%")
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(pct)
        self.zoom_slider.blockSignals(False)
        if render and self.book is not None:
            self.ctl.render()

    def _fix_hscroll(self):
        """
        左右滚动条的范围按现在看得见的列重算（12-10 用户电脑上截图：原表往右滚到底一片空白 —— 滚动条最大值还是
        按藏起来的列（JAVYK 那 36 列）和还没摆好时很窄的表格算的，Qt 没有重算）
        """
        if getattr(self, "_fixing", False):
            return
        t = self.t
        self._fixing = True
        try:
            hh = t.horizontalHeader()
            vis = [c for c in range(t.columnCount()) if not t.isColumnHidden(c)]
            # 最右边那一列的右边线（按表头上实际的位置算；JAVYK 只加宽度会差 100 像素）
            total = max([hh.sectionPosition(c) + hh.sectionSize(c) for c in vis] +
                        [sum(t.columnWidth(c) for c in vis)])
            mx = max(0, total - t.viewport().width())
            hb = t.horizontalScrollBar()
            if hb.maximum() != mx:
                hb.setRange(0, mx)
                hb.setPageStep(t.viewport().width())
        finally:
            self._fixing = False

    def freeze_fit(self, cols, avail):
        """冻住的列放不下：先把品名缩窄（最窄 150 × 缩放，鼠标停上去看全名），不要让品名掉出冻结（往右滚就被切成半截）"""
        if not self._fids:
            return
        try:
            dc = self._fids.index("o:DESCRIZIONE PRODOTTO")
        except ValueError:
            return
        if dc not in cols:
            return
        t = self.t
        over = sum(t.columnWidth(c) for c in cols) - avail
        w = t.columnWidth(dc)
        nw = max(int(round(150 * self._zoom)), int(w - over))
        if nw < w:
            t.setColumnWidth(dc, nw)

    def freeze_fid(self):
        """冻到哪一列（那一列的编号）；None = 不冻结。默认：原表冻到品名（SCHEDA 冻结的是整张表的列，放不下），精简不冻（列少放得下）"""
        if not self._fids:
            return None
        v = self._cfg().get("freeze_" + self.mode, "default")
        if v == "default":
            v = "o:DESCRIZIONE PRODOTTO" if self.mode != "simple" else None
        return v if v in self._fids else None

    def set_freeze(self, fid):
        self._cfg()["freeze_" + self.mode] = fid
        self._save()
        self.frozen.later()

    def _freeze_note(self, n):
        want = self.freeze_fid()
        if want is None:
            self.b_freeze.setText(tr("冻结列"))
            return
        self.b_freeze.setText(tr("冻结 {0} 列", n) if n else tr("冻结列"))
        tip = tr("左右滚的时候前面几列不动（和 Excel「冻结窗格」一样）")
        c = self._fids.index(want)
        if not n or (self.frozen.fids and self.frozen.fids[-1] != want):
            tip += "\n" + tr("表格太窄，想冻到「{0}」放不下，只冻了前 {1} 列。收起分类栏 / 详情栏或缩小一点就能多冻几列",
                              self.t.horizontalHeaderItem(c).text(), n)
        self.b_freeze.setToolTip(tip)

    def _fill_freeze_menu(self):
        m = self._freeze_menu
        m.clear()
        if not self._fids:
            return
        t, hh = self.t, self.t.horizontalHeader()
        cur = t.currentIndex()
        if cur.isValid() and not t.isColumnHidden(cur.column()):
            name = t.horizontalHeaderItem(cur.column()).text()
            m.addAction(tr("冻结到选中的这一列「{0}」", name),
                        lambda f=self._fids[cur.column()]: self.set_freeze(f))
            m.addSeparator()
        want = self.freeze_fid()
        n = 0
        for vis in range(t.columnCount()):
            c = hh.logicalIndex(vis)
            if t.isColumnHidden(c):
                continue
            a = m.addAction(tr("冻结到「{0}」", t.horizontalHeaderItem(c).text() or "—"),
                            lambda f=self._fids[c]: self.set_freeze(f))
            a.setCheckable(True)
            a.setChecked(self._fids[c] == want)
            n += 1
            if n >= 8:
                break
        m.addSeparator()
        m.addAction(tr("不冻结"), lambda: self.set_freeze(None))

    def _double(self, ix, view=None):
        """冻住的那几列上双击：图片 → 放大看；能改的格子 Qt 自己打开编辑框"""
        c, k = ix.column(), ix.row()
        if c != getattr(self, "_img_col", None) or self.thumbs2 is None:
            return
        i = self.ctl.row_at(k)
        if i is None:
            return
        import product_images as PI
        PI.preview(self.win, self.rows[i]["ean"], self.settings)

    def _copy_thumbs(self):
        """冻住的小表格要自己的小图（取图用的条码在格子的 EAN_ROLE 里，不是格子的字）"""
        import product_images as PI
        fz = self.frozen
        fz.thumbs = []
        for c in range(self.t.columnCount()):
            d = self.t.itemDelegateForColumn(c)
            if isinstance(d, PI.ThumbDelegate):
                nd = _Thumb(fz.v, c, d.size, self.settings)
                fz.v.setItemDelegateForColumn(c, nd)
                fz.thumbs.append(nd)
            else:
                fz.v.setItemDelegateForColumn(c, None)

    def _head_w(self, text):
        """表头文字放得下的宽度（表头是粗体，右对齐的数字列表头以前被截掉左边）"""
        from PySide6.QtGui import QFont, QFontMetrics
        f = QFont(self.t.horizontalHeader().font())
        f.setBold(True)
        return QFontMetrics(f).horizontalAdvance(text or "") + 30

    def _row_h(self):
        """行高：原表照 SCHEDA（矮一点、图小一点），精简照设置里的图片大小；都乘缩放"""
        img, simg, h = self._img_sizes()
        if self.thumbs2 is not None:
            self.thumbs2.size = img
        if self.thumbs is not None:
            self.thumbs.size = simg
        fz = getattr(self, "frozen", None)
        if fz is not None:
            for d in fz.thumbs:
                d.size = img if d.ean_col == getattr(self, "_img_col", None) else simg
        hh = self.t.horizontalHeader()
        if hasattr(hh, "set_bands") and hh.bands:
            hh.set_bands(hh.bands, max(16, int(round(22 * self._zoom))))
            if fz is not None:
                fz.v.horizontalHeader().set_bands(hh.bands, hh.band_h)
        vh = self.t.verticalHeader()
        if vh.defaultSectionSize() != h:
            vh.setDefaultSectionSize(h)
        if fz is not None:
            fz.later()

    def _set_mode(self, m):
        self.mode = m
        import settings as ST
        self.settings.setdefault("supplier_grid_cols", {})["view"] = m
        ST.save_settings(self.settings)
        self._apply_cols()
        self.ctl.render()

    def _shown_sups(self):
        if self.book is None:
            return []
        s = self._cur_sup()
        if s is not None:
            return [s]
        return list({x["sup"]: self.book.by_id[x["sup"]] for x in self.rows}.values())

    def _forced(self):
        """程序自己藏的列（用户「显示哪些列」里选了也不显示）：精简看法藏原表的列；原表看法藏精简的列，
        一家供应商只显示它 SCHEDA 里有的列，几家一起看用标准的 11 列 + 供应商 · 订货日"""
        ofids = ["o:" + k for k in self.okeys]
        if self.mode == "simple":
            return set(ofids)
        sups = self._shown_sups()
        keep = set()
        if len(sups) != 1:
            keep |= {C_SUP, C_DAY}
        if self.view == "warn":
            keep.add(C_MARK)
        hide = {f for f in range(N0) if f not in keep}
        if len(sups) == 1:
            have = set(sups[0].get("_kj") or {c["key"] for c in SG.layout(sups[0])["cols"]})
        else:
            have = {c["key"] for c in SG.std_layout()["cols"]}
        return hide | {"o:" + k for k in self.okeys if k not in have}

    def _apply_cols(self):
        ch = getattr(self.ctl, "_chooser", None)
        if ch is None:
            return
        ch.apply()
        t = self.t
        for c, r in list(self._pend_ratio.items()):
            if c < t.columnCount() and not t.isColumnHidden(c):
                t.setColumnWidth(c, max(28, int(round(t.columnWidth(c) * r))))
                self._pend_ratio.pop(c, None)
        self._row_h()
        if self.mode != "simple":
            self._order_like_scheda()
        if self.fill0 is not None:
            QTimer.singleShot(0, self.fill0.fit)
        QTimer.singleShot(0, self._fix_hscroll)
        QTimer.singleShot(150, self._fix_hscroll)
        self.frozen.later()

    def _order_like_scheda(self):
        """一家供应商：原表的列照它 SCHEDA 从左到右的顺序摆（CENTURY 那一列空表头夹在中间）。
        只在这几列现在占着的位置里换顺序，别的列不动；不记进设置（换回别家还是原来的顺序）"""
        sups = self._shown_sups()
        if len(sups) != 1:
            return
        hh = self.t.horizontalHeader()
        want = [N0 + self.okeys.index(c["key"]) for c in SG.layout(sups[0])["cols"] if c["key"] in self.okeys]
        slots = sorted(hh.visualIndex(c) for c in want)
        if [hh.logicalIndex(v) for v in slots] == want:
            return
        hh.blockSignals(True)
        try:
            for v, c in zip(slots, want):
                cur = hh.visualIndex(c)
                if cur != v:
                    hh.moveSection(cur, v)
        finally:
            hh.blockSignals(False)
        hh.viewport().update()

    def _field(self, x, c):
        """第 c 列这个商品能改的字段（不能改 None）"""
        if c < N0:
            return COL_FIELD.get(c)
        oc = self._ocol(x, c)
        return oc["f"] if oc else None

    def _ocol(self, x, c):
        """原表第 c 列在这个商品的供应商 SCHEDA 里是哪一列：(列的资料)；这家没有这一列 None"""
        k = self.okeys[c - N0] if 0 <= c - N0 < len(self.okeys) else None
        s = self.book.by_id.get(x["sup"]) if self.book else None
        if k is None or s is None:
            return None
        j = (s.get("_kj") or {}).get(k)
        if j is None:
            return None
        oc = dict(SG.layout(s)["cols"][j])
        oc["j"] = j
        return oc

    def _otext(self, x, c):
        oc = self._ocol(x, c)
        if oc is None:
            return ""
        s = self.book.by_id[x["sup"]]
        return SG.cell_text(oc, SG.cell_value(s, x, oc["j"], self._val))

    # ------------------------------------------------------------------ 表格
    def _hidden(self, i):
        x = self.rows[i]
        if self.view == "warn" and not any(m in SG.ISSUE_WARN for m in x["marks"]):
            return True
        q = self.search.text().strip().lower()
        if not q:
            return False
        s = self.book.by_id[x["sup"]] if self.book else {}
        return q not in f"{x['desc']} {x['ean']} {x['code']} {x['sup_code']} {s.get('name', '')}".lower()

    def _val(self, x, f):
        """格子里的值：改了还没保存的用新值"""
        p = self.pending.get((x["sup"], x["k"]))
        if p is not None and f in p["ch"]:
            return p["ch"][f]
        return x.get(f)

    def _box(self, x):
        return (self._val(x, "price") or 0) * (self._val(x, "pack") or 0) or None

    def _text(self, i, c):
        x = self.rows[i]
        s = self.book.by_id[x["sup"]]
        if c >= N0:
            return self._otext(x, c)
        if c in (0, 1, 2, 3):
            return self._val(x, COL_FIELD[c]) or ""
        if c == C_PACK:
            return _n(self._val(x, "pack"))
        if c == C_PRICE:
            return _money(self._val(x, "price"))
        if c == C_BOX:
            return _money(self._box(x))
        if c == C_SUP:
            return s["name"]
        if c == C_DAY:
            return tr(s["day"]) if s.get("day") else ""
        if c == C_MARK:
            return " · ".join(tr(SG.ISSUE_TEXT[m]) for m in x["marks"])
        return ""

    def _key(self, i, c):
        x = self.rows[i]
        if c >= N0:
            oc = self._ocol(x, c)
            if oc is None:
                return None
            v = SG.cell_value(self.book.by_id[x["sup"]], x, oc["j"], self._val)
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        if c == C_PACK:
            return self._val(x, "pack") or 0
        if c == C_PRICE:
            return self._val(x, "price") or 0
        if c == C_BOX:
            return self._box(x) or 0
        if c == C_DAY:
            s = self.book.by_id[x["sup"]]
            return SG.SO.DAY_FOLDERS.index(s["day"]) if s.get("day") in SG.SO.DAY_FOLDERS else 9
        return None

    def _fill(self, i, k):
        from main import table_set_row
        x = self.rows[i]
        t = self.t
        b = t.signalsBlocked()
        t.blockSignals(True)
        table_set_row(t, k, [self._text(i, c) for c in range(t.columnCount())])
        it = t.item(k, 0)
        img = getattr(self, "_img_col", None)
        if img is not None and self.thumbs2 is not None and t.item(k, img) is not None:
            t.item(k, img).setData(EAN_ROLE, x["ean"])
        dcol = getattr(self, "_desc_col", None)
        if dcol is not None and t.item(k, dcol) is not None:
            t.item(k, dcol).setToolTip(self._val(x, "desc") or "")
        pc = getattr(self, "_price_col", None)            # 原表件价照 SCHEDA 显示两位小数：更多位的在鼠标提示写全
        pv = self._val(x, "price")
        if pc is not None and t.item(k, pc) is not None and pv is not None and abs(pv * 100 - round(pv * 100)) > 1e-6:
            t.item(k, pc).setToolTip(tr("件价 {0}（SCHEDA 显示两位小数）", SG.eur(pv)))
        if it is not None:
            if self.thumbs is not None:
                it.setData(EAN_ROLE, x["ean"])
            it.setToolTip("\n".join(v for v in (x["desc"], " · ".join(
                v for v in (x["ean"], x["code"] and "Cod.Art. " + x["code"], x["sup_code"] and tr("货号 {0}", x["sup_code"]))
                if v)) if v))
        it = t.item(k, C_MARK)
        if it is not None and x["marks"]:
            warn = any(m in SG.ISSUE_WARN for m in x["marks"])
            it.setForeground(QColor(T("warn" if warn else "faint")))
            s = self.book.by_id[x["sup"]]
            it.setToolTip("\n".join(f"{tr(SG.ISSUE_TEXT[y['kind']])}：{y['text']}" for y in s.get("issues") or []
                                    if y.get("k") == x["k"]))
        for c, bad in ((C_PRICE, x["price"] is None or "oddprice" in x["marks"]),
                       (C_PACK, x["pack"] is None or "bigpack" in x["marks"])):
            it = t.item(k, c)
            if it is not None and bad:
                it.setForeground(QColor(T("warn")))
        # 能改的列：黄底 = 改了还没保存；蓝底 = 程序里改过、还没写回 SCHEDA
        pend = (self.pending.get((x["sup"], x["k"])) or {}).get("ch") or {}
        orig = x.get("orig") or {}
        for c in range(t.columnCount()):
            it = t.item(k, c)
            if it is None:
                continue
            f = self._field(x, c)
            if f is None:
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                continue
            if f in pend:
                it.setBackground(QColor(T("warn_soft")))
                it.setToolTip(tr("改了还没保存（现在是 {0}）", _show(f, x.get(f))))
            elif f in orig or x.get("added"):
                it.setBackground(QColor(T("info_soft")))
                last = next((h for h in reversed(x.get("hist") or []) if h["f"] in (f, "add")), None)
                if x.get("added"):
                    tip = tr("程序里新加的商品，还没写进 SCHEDA")
                else:
                    tip = tr("程序里改过：SCHEDA 里是 {0}，还没写回", _show(f, orig[f]))
                if last:
                    tip += "\n" + tr("{0} · {1} · 生效 {2}", (last["t"] or "")[:16].replace("T", " "), last["who"],
                                      last.get("eff") or "")
                it.setToolTip(tip)
        px = self._px
        if px != FONT0:                                   # 缩放：每一格的字号
            for c in range(t.columnCount()):
                it = t.item(k, c)
                if it is not None:
                    f = it.font()
                    f.setPixelSize(px)
                    it.setFont(f)
        t.blockSignals(b)

    # ------------------------------------------------------------------ 操作
    def _import(self):
        if self.running:
            return
        if not self._ask_drop_pending(tr("从 SCHEDA 导入")):
            return
        from erp_widgets import TaskDialog
        srcs = SG.sources(self.settings)
        if not srcs:
            QMessageBox.information(self.win, tr("从 SCHEDA 导入"), tr(
                "总仓采购 / 门店采购文件夹里没有找到 SCHEDA。先在「采购」页面选好这两个文件夹。"))
            return
        store = SG.store_dir(self.settings)
        if QMessageBox.question(self.win, tr("从 SCHEDA 导入"), tr(
                "读 {0} 个 SCHEDA 文件，存一份进程序（{1}）。\n\n只读 Excel，不改任何 SCHEDA；"
                "以前导入的那份留着。大约要一两分钟。", len(srcs), store)) != QMessageBox.Yes:
            return
        self.running = True
        self.b_import.setEnabled(False)
        dlg = TaskDialog(self.win, tr("从 SCHEDA 导入"), tr("{0} 个文件", len(srcs)),
                         [tr("读 SCHEDA"), tr("存进程序")], cancellable=True)
        dlg.went_background.connect(lambda: self.win.show_toast(tr("在后台导入，完成后会提醒")))
        dlg.show()
        log = self.win.log

        def work():
            try:
                dlg.post_step(0, "running", f"0 / {len(srcs)}", "")

                def prog(i, n, name):
                    dlg.post_step(0, "running", f"{i} / {n}", name)
                    dlg.post_progress(int(i * 90 / max(n, 1)))
                snap = SG.read_all(srcs, prog, cancel=lambda: dlg.cancel_event.is_set())
                dlg.post_step(0, "done", f"{len(srcs)} / {len(srcs)}", "")
                dlg.post_step(1, "running", "", "")
                ev = SG.save_import(store, snap)
                book = SG.Book(SG.load_base(store, ev), ev, SG.read_events(store), store)
                dlg.post_step(1, "done", "", "")
                dlg.post_progress(100)
                msg = tr("导入了 {0} 家供应商、{1:,} 个商品；要核对的 {2} 个", len(book.suppliers), len(book.items),
                         book.warn_count())
                dlg.post_finished(True, msg)
                log(tr("[供应商 Griglia] {0}", msg))
                self.sig.done.emit((book, None))
            except Exception as e:
                import traceback
                log(tr("❌ 供应商 Griglia 导入失败：{0}", e))
                log(traceback.format_exc())
                dlg.post_finished(False, str(e))
                self.sig.done.emit((None, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _imported(self, res):
        book, err = res
        self.running = False
        self.b_import.setEnabled(True)
        if book is not None:
            self.book = book
            self.pending = {}
            self._paint_all()
            self.win.show_toast(tr("导入好了：{0} 家供应商、{1:,} 个商品", len(book.suppliers), len(book.items)))

    # ------------------------------------------------------------------ 改（第 2 步）
    def _cell_edited(self, item):
        """双击格子改完：等编辑框关掉再记（马上重画这一行会让 Qt 卡住，见 CLAUDE.md）"""
        r, c, text = item.row(), item.column(), item.text()
        QTimer.singleShot(0, lambda: self._apply_cell(r, c, text))

    def _apply_cell(self, r, c, text):
        i = self.ctl.row_at(r)
        if i is None or self.book is None:
            return
        x = self.rows[i]
        f = self._field(x, c)
        if f is None:
            return
        if text == self._text(i, c):
            return
        try:
            v = SG.parse_value(f, text)
        except ValueError as e:
            self.win.show_toast(str(e), 4000)
            self.ctl.update_row(i)
            return
        self._set_pending(x, f, v)
        self.ctl.update_row(i)
        self._paint_pending()

    def _set_pending(self, x, f, v):
        key = (x["sup"], x["k"])
        p = self.pending.setdefault(key, {"it": x, "ch": {}})
        if SG.same(x.get(f), v):
            p["ch"].pop(f, None)
        else:
            p["ch"][f] = v
        if not p["ch"]:
            self.pending.pop(key, None)

    def _pending_changes(self):
        return [(p["it"], f, v) for p in self.pending.values() for f, v in p["ch"].items()]

    def _paint_pending(self):
        n = len(self.pending)
        if not n:
            self.pend_bar.hide()
            return
        self.pend_bar.setStyleSheet("background:%s;border-radius:8px;" % T("warn_soft"))
        self.pend_lbl.setStyleSheet("background:transparent;color:%s;font-weight:600;" % T("warn"))
        self.pend_lbl.setText(tr("{0} 个商品改了还没保存（黄底的格子）", n))
        self.pend_bar.show()

    def _discard(self):
        if not self.pending:
            return
        self.pending = {}
        self._paint_pending()
        self.ctl.render()
        self.win.show_toast(tr("改动放弃了"))

    def _save_pending(self):
        ch = self._pending_changes()
        if not ch:
            return
        if self._commit(ch, [], tr("保存改动"), tr("在表格里改")):
            self.pending = {}
            self._paint_pending()
            self.ctl.render()

    def _commit(self, changes, adds, title, why):
        """保存窗口（合理性检查 + 生效日期 + 说明）→ 写改动记录；状态栏给「撤销」。返回 True = 存了"""
        b = self.book
        if b is None or (not changes and not adds):
            return False
        dlg = SaveDialog(self.win, b, changes, adds, title, why, self.settings)
        if dlg.exec() != QDialog.Accepted:
            return False
        evs, batch = SG.make_events(b, changes, adds, why=dlg.why(), eff=dlg.eff())
        if not evs:
            self.win.show_toast(tr("没有要改的（和现在一样）"))
            return True
        try:
            SG.save_events(b, evs)
        except Exception as e:
            QMessageBox.warning(self.win, title, tr("存不进改动记录：{0}", e))
            return False
        n = len({(e["sid"], e.get("k") or e.get("item", {}).get("k")) for e in evs})
        self.win.log(tr("[供应商 Griglia] {0}：{1} 个商品（{2}）", title, n, dlg.why()))
        self.b_hist.set_count(b.pending_count() or None)
        self._paint_head()
        self.ctl.render()
        if any(e["op"] == "add" for e in evs):
            self._fill_tree()
            self._pick()
        self.win.show_toast(tr("存好了：{0} 个商品。SCHEDA 还没改", n), 6000,
                            action=(tr("撤销"), lambda: self._undo(batch, ask=False)))
        return True

    def _undo(self, batch, ask=True):
        b = self.book
        if b is None:
            return
        rows = [h for h in b.history() if h["batch"] == batch and not h["undone"]]
        if not rows:
            self.win.show_toast(tr("这次保存已经撤销了"))
            return
        if ask and QMessageBox.question(self.win, tr("撤销"), tr(
                "撤销 {0} 保存的 {1} 处改动（{2} 个商品），回到改之前的值。\n\n别的电脑打开程序后也会看到撤销了。",
                (rows[0]["t"] or "")[:16].replace("T", " "), len(rows), len({h["k"] for h in rows}))) != QMessageBox.Yes:
            return
        if not self._ask_drop_pending(tr("撤销")):
            return
        try:
            SG.undo(b, batch)
        except Exception as e:
            QMessageBox.warning(self.win, tr("撤销"), tr("撤销不了：{0}", e))
            return
        self.reload()
        self.win.log(tr("[供应商 Griglia] 撤销了 {0} 处改动", len(rows)))
        self.win.show_toast(tr("撤销了 {0} 处改动", len(rows)))

    def _sel_items(self):
        """表格里选中的商品；只选了一行或没选 → None"""
        rows = sorted({ix.row() for ix in self.t.selectionModel().selectedRows()})
        if len(rows) < 2:
            return None
        return [self.rows[i] for i in (self.ctl.row_at(r) for r in rows) if i is not None]

    def _batch(self):
        if self.book is None:
            return
        items = self._sel_items()
        scope = tr("选中的 {0} 个商品", len(items or []))
        if items is None:
            items = [self.rows[i] for i in self.ctl.visible]
            scope = tr("列表里看得到的 {0} 个商品", len(items))
        if not items:
            self.win.show_toast(tr("列表里没有商品"))
            return
        n_sup = len({x["sup"] for x in items})
        if n_sup > 1:
            scope += tr("（{0} 家供应商）", n_sup)
        dlg = BatchDialog(self.win, scope)
        if dlg.exec() != QDialog.Accepted:
            return
        field, mode, value = dlg.result_args()
        try:
            ch = SG.batch_changes(items, field, mode, value)
        except ValueError as e:
            QMessageBox.warning(self.win, tr("批量改价"), str(e))
            return
        for x, f, v in ch:
            self._set_pending(x, f, v)
        self.ctl.render()
        self._paint_pending()
        self.win.show_toast(tr("{0} 个商品改好了（黄底），看一下再点「保存改动」", len({id(x) for x, _f, _v in ch})), 5000)

    def _pricelist(self):
        s = self._cur_sup()
        if s is None or self.book is None:
            self.win.show_toast(tr("先在左边选一家供应商"))
            return
        start = self.settings.get("supplier_grid_pl_dir") or os.path.dirname(s["path"])
        path, _ = QFileDialog.getOpenFileName(self.win, tr("选 {0} 的价目表", s["name"]), start,
                                              "Excel / CSV (*.xlsx *.xlsm *.xls *.csv)")
        if not path:
            return
        self.settings["supplier_grid_pl_dir"] = os.path.dirname(path)
        from erp_widgets import BusyDialog
        pl, err = BusyDialog.run(self.win, tr("导入价目表"), tr("正在读 {0}", os.path.basename(path)),
                                 lambda: SG.read_pricelist(path))
        if err is not None:
            QMessageBox.warning(self.win, tr("导入价目表"), tr("价目表读不了：{0}", err))
            return
        dlg = PricelistDialog(self.win, self.book, s, path, pl, self.settings)
        if dlg.exec() != QDialog.Accepted:
            return
        changes, adds = dlg.picked()
        self._commit(changes, adds, tr("导入价目表"), tr("价目表 {0}", os.path.basename(path)))

    def _show_history(self):
        if self.book is None:
            self.win.show_toast(tr("还没导入"))
            return
        r = self.t.currentRow()
        i = self.ctl.row_at(r) if r >= 0 and len(self.t.selectionModel().selectedRows()) == 1 else None
        x = self.rows[i] if i is not None else None
        HistoryDialog(self.win, self.book, self.settings, sup=self._cur_sup(), item=x, on_undo=self._undo).exec()

    # ------------------------------------------------------------------ 写回 SCHEDA（第 3 步）
    def _writeback(self):
        s = self._cur_sup()
        if s is None or self.book is None:
            return
        if self.pending:
            QMessageBox.information(self.win, tr("更新 SCHEDA"), tr("有改了还没保存的格子，先点「保存改动」或「放弃改动」"))
            return
        from erp_widgets import BusyDialog
        plan, err = BusyDialog.run(self.win, tr("更新 SCHEDA"), tr("正在看 {0} 要改哪些格子", s["file"]),
                                   lambda: SG.plan_writeback(self.book, s["id"]))
        if err is not None:
            QMessageBox.warning(self.win, tr("更新 SCHEDA"), tr("SCHEDA 读不了：{0}", err))
            return
        dlg = WritebackDialog(self.win, s, plan, self.settings)
        if dlg.exec() != QDialog.Accepted or not plan["writes"]:
            return
        self._run_writeback(s, out=dlg.sim_path)

    def _run_writeback(self, s, out=None):
        import commands as CMD
        from erp_widgets import BusyDialog, excel_call, open_file
        book, settings = self.book, self.settings
        res, err = BusyDialog.run(self.win, tr("更新 SCHEDA"), tr("正在改 {0}（副本上改、逐格核对）", s["file"]),
                                  lambda: excel_call(lambda: CMD.scheda_writeback(settings, s["id"], book=book, out=out,
                                                                                    log=self.win.log)))
        if err is not None:
            self.win.log(tr("❌ 更新 SCHEDA 失败：{0}", err))
            QMessageBox.warning(self.win, tr("更新 SCHEDA"), str(err))
            return
        n = len(res["plan"]["writes"])
        if out:
            self.win.log(tr("[供应商 Griglia] 模拟更新 {0}：{1} 个格子，副本 {2}", s["name"], n, out))
            open_file(self.win, out)
            return
        self.win.log(tr("[供应商 Griglia] 更新了 {0} 的 SCHEDA：{1} 个格子，备份 {2}", s["name"], n, res.get("backup")))
        ev = res.get("event")
        self.reload()
        self.win.show_toast(tr("{0} 的 SCHEDA 改好了：{1} 个格子", s["name"], n), 8000,
                            action=(tr("撤销"), lambda: self._undo_writeback(ev)))

    def _undo_writeback(self, ev=None):
        import commands as CMD
        from erp_widgets import BusyDialog
        if self.book is None:
            return
        if ev is None:
            s = self._cur_sup()
            if s is None:
                self.win.show_toast(tr("先在左边选一家供应商"))
                return
            evs = SG.read_events(self.book.store)
            undone = {e.get("target") for e in evs if e.get("op") == "writeback_undo"}
            ev = next((e for e in reversed(evs) if e.get("op") == "writeback" and e.get("sid") == s["id"]
                       and e.get("id") not in undone), None)
            if ev is None:
                self.win.show_toast(tr("{0} 还没有更新过 SCHEDA", s["name"]))
                return
        if QMessageBox.question(self.win, tr("撤销更新 SCHEDA"), tr(
                "用 {0} 写回前的备份换回 {1}（{2} 个格子回到原来的值）。程序里改的会变回「还没写回」。",
                (ev.get("t") or "")[:16].replace("T", " "), os.path.basename(ev["file"]), ev.get("cells"))) != QMessageBox.Yes:
            return
        _r, err = BusyDialog.run(self.win, tr("撤销更新 SCHEDA"), tr("正在换回备份"),
                                 lambda: CMD.scheda_writeback_undo(self.settings, ev, store=self.book.store))
        if err is not None:
            QMessageBox.warning(self.win, tr("撤销更新 SCHEDA"), str(err))
            return
        self.win.log(tr("[供应商 Griglia] 撤销了 {0} 的更新 SCHEDA", os.path.basename(ev["file"])))
        self.reload()
        self.win.show_toast(tr("撤销好了：{0} 换回了写回前的样子", os.path.basename(ev["file"])))

    def _open_store(self):
        from theme import open_path
        d = SG.store_dir(self.settings)
        if d and os.path.isdir(d):
            open_path(d)
        else:
            self.win.show_toast(tr("还没导入过，没有数据文件夹"))

    def _open_scheda(self):
        s = self._cur_sup()
        if not s:
            return
        from erp_widgets import open_file
        open_file(self.win, s["path"])

    def _show_info(self):
        s = self._cur_sup()
        if not s:
            return
        dlg = InfoDialog(self.win, s)
        if dlg.exec() != QDialog.Accepted or not dlg.changes():
            return
        ch = dlg.changes()
        lines = "\n".join(f"{k}：{o or tr('空')} → {n or tr('空')}" for k, o, n in ch)
        if QMessageBox.question(self.win, tr("供应商资料"), tr(
                "改 {0} 的资料：\n\n{1}\n\n存进改动记录，别的电脑也看得到；SCHEDA 里的 ANAGRAFICA 还没改。", s["name"], lines)
        ) != QMessageBox.Yes:
            return
        batch = SG.new_id()
        ev = {"op": "sup", "id": SG.new_id(), "batch": batch, "sid": s["id"],
              "ch": [{"f": k, "old": o, "new": n} for k, o, n in ch], "why": tr("改供应商资料")}
        try:
            SG.save_events(self.book, [ev])
        except Exception as e:
            QMessageBox.warning(self.win, tr("供应商资料"), tr("存不进改动记录：{0}", e))
            return
        self._paint_head()
        self.win.show_toast(tr("{0} 的资料存好了", s["name"]), 5000,
                            action=(tr("撤销"), lambda: self._undo(batch, ask=False)))

    def _show_issues(self):
        if self.book is None:
            self.win.show_toast(tr("还没导入"))
            return
        IssuesDialog(self.win, self.book, self.settings, on_pick=self._goto).exec()

    def _goto(self, sid, k=None):
        """从导入检查跳到这家供应商（有商品就选中那一行）"""
        if not sid or self.book is None or sid not in self.book.by_id:
            return
        self.search.clear()
        self.view = "all"
        self.seg.set_current("all")
        self._select_sid(sid)
        self._pick()
        if k:
            for i, x in enumerate(self.rows):
                if x["k"] == k and i in self.ctl.pos:
                    r = self.ctl.pos[i]
                    if hasattr(self.ctl, "ensure"):
                        self.ctl.ensure(r)
                    self.t.selectRow(r)
                    self.t.scrollToItem(self.t.item(r, 0), QAbstractItemView.PositionAtCenter)
                    break

    def restyle(self):
        if self.page is not None:
            self._paint_all()


def _Thumb(view, col, size, settings):
    """小图：取图用的条码在这一格的 EAN_ROLE 里（ean_col = 画图的这一列）"""
    import product_images as PI

    class Thumb(PI.ThumbDelegate):
        def _ean(self, idx):
            return idx.sibling(idx.row(), self.ean_col).data(EAN_ROLE) or ""
    return Thumb(view, col, size, settings)


def _add_thumbs(table, settings, col=0):
    """商品名左边画小图（取图用的条码记在商品格的 EAN_ROLE 里）；设置里关了商品图片就不加"""
    import product_images as PI
    s = settings or {}
    if not s.get("show_images", True):
        return None
    d = _Thumb(table, col, None, s)
    table.setItemDelegateForColumn(col, d)
    vh = table.verticalHeader()
    vh.setDefaultSectionSize(max(vh.defaultSectionSize(), PI.row_height(s)))
    return d


def _buttons(v, *btns):
    """对话框底下一排按钮：左边次要的，右边 取消 / 主要的"""
    h = QHBoxLayout()
    h.setSpacing(8)
    left = True
    for b in btns:
        if b is None:
            h.addStretch()
            left = False
            continue
        h.addWidget(b)
    if left:
        h.addStretch()
    v.addLayout(h)
    return h


def _faint(text):
    lab = QLabel(text)
    lab.setObjectName("Faint")
    lab.setWordWrap(True)
    return lab


class InfoDialog(QDialog):
    """供应商资料：SCHEDA ANAGRAFICA 那一页；双击「内容」改，保存进改动记录（SCHEDA 第 3 步再写回）"""

    def __init__(self, win, sup):
        super().__init__(win)
        from erp_widgets import fit_to_screen
        from main import make_table, table_set_row
        from page_kit import button
        self.setObjectName("Dialog")
        self.setWindowTitle(tr("供应商资料 · {0}", sup["name"]))
        self.resize(640, 660)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        t = QLabel(sup.get("company") or sup["name"])
        t.setObjectName("Section")
        v.addWidget(t)
        v.addWidget(_faint(sup["file"]))
        self.rows = [(k, v_ or "") for k, v_ in sup.get("anagrafica") or [] if k]
        self.orig = dict(sup.get("ana_orig") or {})
        tb = self.tb = make_table([tr("项目"), tr("内容")])
        tb.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        tb.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        tb.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        tb.setRowCount(len(self.rows))
        for i, (k, val) in enumerate(self.rows):
            table_set_row(tb, i, [k, val])
            it = tb.item(i, 0)
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            if k in self.orig:
                tb.item(i, 1).setBackground(QColor(T("info_soft")))
                tb.item(i, 1).setToolTip(tr("程序里改过：SCHEDA 里是 {0}，还没写回", self.orig[k] or tr("空")))
        v.addWidget(tb, 1)
        v.addWidget(_faint(tr("双击「内容」改；SCHEDA 里的 ANAGRAFICA 暂时不改")))
        b_close = QPushButton(tr("取消"))
        b_close.clicked.connect(self.reject)
        b_save = button(tr("保存"), self.accept, primary=True)
        _buttons(v, None, b_close, b_save)
        fit_to_screen(self)

    def changes(self):
        """[(项目, 原来, 改成)]"""
        out = []
        for i, (k, val) in enumerate(self.rows):
            it = self.tb.item(i, 1)
            new = (it.text() if it is not None else val).strip()
            if new != str(val).strip():
                out.append((k, val, new))
        return out


class SaveDialog(QDialog):
    """
    保存改动之前：几个商品、几家供应商、件价平均涨跌；红的（不能存）/ 黄的（勾「看过了」才能存）；
    改动明细表（带图）；生效日期、说明
    """

    def __init__(self, win, book, changes, adds, title, why, settings):
        super().__init__(win)
        from erp_widgets import fit_to_screen, TableSortFilter
        from main import make_table
        from page_kit import button
        self.setObjectName("Dialog")
        self.setWindowTitle(title)
        self.resize(980, 640)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        n, avg = SG.summary(changes)
        sups = {it["sup"] for it, _f, _v in changes} | {sid for sid, _a in adds}
        head = tr("改 {0} 个商品", n) if n else ""
        if adds:
            head += ("，" if head else "") + tr("新加 {0} 个商品", len(adds))
        head += tr(" · {0} 家供应商", len(sups))
        if avg is not None:
            head += tr(" · 件价平均 {0:+.1f}%", avg)
        lab = QLabel(head)
        lab.setObjectName("Section")
        v.addWidget(lab)
        red, yellow = SG.check(book, changes, adds)
        if n + len(adds) >= SG.MANY:
            yellow.insert(0, tr("一次改 {0} 个商品（{1} 家供应商：{2}）", n + len(adds), len(sups), "、".join(
                sorted((book.by_id.get(x) or {}).get("name", x) for x in sups)[:6]) + ("…" if len(sups) > 6 else "")))
        self.red, self.yellow = red, yellow
        for lines, tone, head_txt in ((red, "err", tr("不能存（先改好）")), (yellow, "warn", tr("请核对"))):
            if not lines:
                continue
            box = QLabel()
            box.setWordWrap(True)
            box.setTextInteractionFlags(Qt.TextSelectableByMouse)
            shown = lines[:12]
            more = tr("\n…还有 {0} 条", len(lines) - 12) if len(lines) > 12 else ""
            box.setText(f"{head_txt}：\n" + "\n".join("· " + x for x in shown) + more)
            box.setToolTip("\n".join(lines))
            box.setStyleSheet("background:%s;color:%s;border-radius:8px;padding:8px 10px;" % (T(tone + "_soft"), T(tone)))
            v.addWidget(box)
        self.ok_box = QCheckBox(tr("看过了，照这样改"))
        if yellow and not red:
            v.addWidget(self.ok_box)
        # 改动明细
        self.rows = []
        for it, f, val in changes:
            if SG.same(it.get(f), val):
                continue
            self.rows.append({"desc": it.get("desc") or "", "ean": it.get("ean") or "",
                              "sup": (book.by_id.get(it["sup"]) or {}).get("name", ""), "f": f,
                              "old": it.get(f), "new": val})
        for sid, a in adds:
            self.rows.append({"desc": a.get("desc") or "", "ean": a.get("ean") or "",
                              "sup": (book.by_id.get(sid) or {}).get("name", ""), "f": "add", "old": None,
                              "new": a.get("price")})
        heads = [tr("商品"), tr("条码"), tr("供应商"), tr("改什么"), tr("原来"), tr("改成"), tr("变化")]
        self.t = make_table(heads, numeric_cols=(4, 5, 6))
        self.t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for c, wd in enumerate((300, 124, 150, 90, 90, 90, 80)):
            self.t.setColumnWidth(c, wd)
        _add_thumbs(self.t, settings)
        self.ctl = TableSortFilter(self.t, lambda: len(self.rows), self._text, self._fill, lazy=True)
        v.addWidget(self.t, 1)
        form = QHBoxLayout()
        form.setSpacing(8)
        form.addWidget(QLabel(tr("生效日期")))
        self.d_eff = QDateEdit(QDate.currentDate())
        self.d_eff.setCalendarPopup(True)
        self.d_eff.setDisplayFormat("yyyy-MM-dd")
        self.d_eff.setToolTip(tr("供应商的新价格从哪天开始算（价格历史里看得到）"))
        form.addWidget(self.d_eff)
        form.addSpacing(12)
        form.addWidget(QLabel(tr("说明")))
        self.e_why = QLineEdit(why)
        self.e_why.setToolTip(tr("例如：2027 价目表、供应商邮件 12-05 通知涨价"))
        form.addWidget(self.e_why, 1)
        v.addLayout(form)
        v.addWidget(_faint(tr("保存后程序里马上改，别的电脑也看得到；SCHEDA（订货用的 Excel）暂时不改")))
        b_cancel = QPushButton(tr("取消"))
        b_cancel.clicked.connect(self.reject)
        self.b_ok = button(tr("保存"), self.accept, primary=True)
        _buttons(v, None, b_cancel, self.b_ok)
        self.ok_box.toggled.connect(lambda _b: self._can())
        self._can()
        self.ctl.render()
        fit_to_screen(self)

    def _can(self):
        self.b_ok.setEnabled(not self.red and (not self.yellow or self.ok_box.isChecked()) and bool(self.rows))

    def _text(self, i, c):
        x = self.rows[i]
        if c == 0:
            return x["desc"]
        if c == 1:
            return x["ean"]
        if c == 2:
            return x["sup"]
        if c == 3:
            return tr(SG.FIELD_TEXT.get(x["f"], x["f"]))
        if c == 4:
            return "" if x["f"] == "add" else _show(x["f"], x["old"])
        if c == 5:
            return _show("price" if x["f"] == "add" else x["f"], x["new"])
        if c == 6:
            return _pct(x["old"], x["new"]) if x["f"] in SG.NUM_FIELDS else ""
        return ""

    def _fill(self, i, k):
        from main import table_set_row
        table_set_row(self.t, k, [self._text(i, c) for c in range(7)])
        it = self.t.item(k, 0)
        if it is not None:
            it.setData(EAN_ROLE, self.rows[i]["ean"])
            it.setToolTip(self.rows[i]["desc"])

    def eff(self):
        return self.d_eff.date().toString("yyyy-MM-dd")

    def why(self):
        return self.e_why.text().strip()


class BatchDialog(QDialog):
    """批量改价：件价涨 / 降几个百分点，或者件价 / 箱规改成一个数（先黄底预览，再点保存改动）"""
    MODES = (("up", "件价涨"), ("down", "件价降"), ("price", "件价改成"), ("pack", "箱规改成"))

    def __init__(self, win, scope):
        super().__init__(win)
        from erp_widgets import fit_to_screen
        from page_kit import Seg, button
        self.setObjectName("Dialog")
        self.setWindowTitle(tr("批量改价"))
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(12)
        lab = QLabel(scope)
        lab.setObjectName("Section")
        v.addWidget(lab)
        self.mode = "up"
        self.seg = Seg([(k, tr(t)) for k, t in self.MODES], self.mode)
        self.seg.changed.connect(self._set_mode)
        v.addWidget(self.seg)
        h = QHBoxLayout()
        self.spin = QDoubleSpinBox()
        self.spin.setRange(0, 100000)
        self.spin.setMinimumWidth(140)
        self.unit = QLabel("")
        h.addWidget(self.spin)
        h.addWidget(self.unit)
        h.addStretch()
        v.addLayout(h)
        v.addWidget(_faint(tr("改好以后表格里黄底，看一下再点「保存改动」")))
        b_cancel = QPushButton(tr("取消"))
        b_cancel.clicked.connect(self.reject)
        self.b_ok = button(tr("改好看一下"), self._ok, primary=True)
        _buttons(v, None, b_cancel, self.b_ok)
        self._set_mode(self.mode)
        fit_to_screen(self)

    def _set_mode(self, k):
        self.mode = k
        if k in ("up", "down"):
            self.spin.setDecimals(1)
            self.spin.setRange(0, 90 if k == "down" else 500)
            self.spin.setValue(5)
            self.unit.setText("%")
        elif k == "price":
            self.spin.setDecimals(4)
            self.spin.setRange(0, 100000)
            self.spin.setValue(1)
            self.unit.setText(tr("€ / 件"))
        else:
            self.spin.setDecimals(0)
            self.spin.setRange(0, 100000)
            self.spin.setValue(6)
            self.unit.setText(tr("件 / 箱"))

    def _ok(self):
        if self.spin.value() <= 0:
            QMessageBox.information(self, tr("批量改价"), tr("要大于 0"))
            return
        self.accept()

    def result_args(self):
        v = self.spin.value()
        return {"up": ("price", "pct", v), "down": ("price", "pct", -v), "price": ("price", "set", v),
                "pack": ("pack", "set", int(v))}[self.mode]


def _col_name(c):
    s = ""
    c += 1
    while c:
        c, r = divmod(c - 1, 26)
        s = chr(65 + r) + s
    return s


class PricelistDialog(QDialog):
    """
    供应商价目表 ↔ 这家供应商的商品：列对应（自动认，可以改）、一箱的价格 / 折扣、分标签页（涨价 / 降价 / 箱规变了 /
    价目表里的新商品 / 价目表里没有 / 一样 / 对不准）、勾选要改的
    """
    CHECKABLE = ("up", "down", "pack", "new")
    HEADS = ["商品", "条码", "供应商货号", "件价", "价目表件价", "变化", "箱规", "价目表箱规", "价目表行"]

    def __init__(self, win, book, sup, path, pl, settings):
        super().__init__(win)
        from erp_widgets import fit_to_screen, TableSortFilter, CountButton
        from main import make_table
        from page_kit import Seg, button
        import settings as ST
        self.book, self.sup, self.path, self.pl, self.settings = book, sup, path, pl, settings
        self.setObjectName("Dialog")
        self.setWindowTitle(tr("导入价目表 · {0}", sup["name"]))
        self.resize(1180, 720)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(8)
        t = QLabel(os.path.basename(path))
        t.setObjectName("Section")
        t.setToolTip(path)
        top.addWidget(t, 1)
        self.c_sheet = QComboBox()
        self.c_sheet.addItems(pl["sheets"])
        self.c_sheet.setCurrentText(pl["sheet"])
        self.c_sheet.setToolTip(tr("价目表的哪一页"))
        self.c_sheet.currentTextChanged.connect(self._sheet)
        if len(pl["sheets"]) > 1:
            top.addWidget(QLabel(tr("页")))
            top.addWidget(self.c_sheet)
        v.addLayout(top)
        # 列对应
        m = QHBoxLayout()
        m.setSpacing(6)
        self.c_cols = {}
        for f in SG.PL_FIELDS:
            m.addWidget(QLabel(tr(SG.FIELD_TEXT[f])))
            cb = QComboBox()
            cb.setMinimumWidth(130)
            cb.setMaximumWidth(200)
            m.addWidget(cb)
            m.addSpacing(6)
            self.c_cols[f] = cb
        m.addStretch()
        v.addLayout(m)
        o = QHBoxLayout()
        o.setSpacing(10)
        self.ck_box = QCheckBox(tr("价格是一箱的"))
        self.ck_box.setToolTip(tr("价目表写的是整箱的价格：程序除以箱规算件价"))
        self.sp_disc = QDoubleSpinBox()
        self.sp_disc.setRange(0, 90)
        self.sp_disc.setDecimals(1)
        self.sp_disc.setSuffix(" %")
        self.sp_disc.setToolTip(tr("价目表价格上再减几个百分点（供应商给我们的折扣）"))
        self.ck_pack = QCheckBox(tr("箱规也照价目表改"))
        self.ck_pack.setChecked(True)
        o.addWidget(self.ck_box)
        o.addWidget(QLabel(tr("折扣")))
        o.addWidget(self.sp_disc)
        o.addWidget(self.ck_pack)
        o.addStretch()
        v.addLayout(o)
        # 分类 + 搜索
        bar = QHBoxLayout()
        self.kind = "up"
        self.seg = Seg([(k, tr(t)) for k, t in SG.PL_KINDS], self.kind)
        self.seg.changed.connect(self._set_kind)
        bar.addWidget(self.seg)
        bar.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("商品 / 条码 / 货号"))
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(220)
        self.search.textChanged.connect(lambda _t: self.ctl.render())
        bar.addWidget(self.search)
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        bar.addWidget(self.count)
        v.addLayout(bar)
        self.tip = _faint("")
        v.addWidget(self.tip)
        self.t = make_table([tr(h) for h in self.HEADS], numeric_cols=(3, 4, 5, 6, 7, 8))
        self.t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for c, wd in enumerate((330, 124, 110, 80, 96, 70, 60, 86, 70)):
            self.t.setColumnWidth(c, wd)
        _add_thumbs(self.t, settings)
        self.t.itemChanged.connect(self._ticked)
        self.ctl = TableSortFilter(self.t, lambda: len(self.rows), self._text, self._fill, hide=self._hidden,
                                   key=self._key, numeric=(3, 4, 5, 6, 7, 8))
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("{0:,} / {1:,}", n, tot)))
        cfg = settings.setdefault("supplier_grid_cols", {})
        self.ctl.remember(cfg, "pricelist", lambda: ST.save_settings(settings), list(range(len(self.HEADS))))
        v.addWidget(self.t, 1)
        b_all = button(tr("全选"), lambda: self._tick_all(True))
        b_none = button(tr("全不选"), lambda: self._tick_all(False))
        b_exp = button(tr("导出 Excel"), lambda: self.ctl.export(self, tr("价目表核对 {0}", sup["name"])))
        b_cancel = QPushButton(tr("取消"))
        b_cancel.clicked.connect(self.reject)
        self.b_ok = CountButton(tr("改选中的"), None)
        self.b_ok.setObjectName("Primary")
        self.b_ok.setToolTip(tr("勾了的：涨价 / 降价改件价，箱规变了改箱规，新商品加进这家供应商。下一步先核对再保存"))
        self.b_ok.clicked.connect(self._ok)
        _buttons(v, b_all, b_none, b_exp, None, b_cancel, self.b_ok)
        self.on = {}
        self._fill_cols()
        for w in (self.ck_box, self.ck_pack):
            w.toggled.connect(lambda _b: self._match())
        self.sp_disc.valueChanged.connect(lambda _v: self._match())
        self._match()
        fit_to_screen(self)

    def _fill_cols(self):
        heads = self.pl["heads"]
        for f, cb in self.c_cols.items():
            cb.blockSignals(True)
            cb.clear()
            cb.addItem(tr("（没有）"), None)
            for c, h in enumerate(heads):
                cb.addItem(f"{_col_name(c)} · {h}" if h else _col_name(c), c)
            c = self.pl["cols"].get(f)
            cb.setCurrentIndex(0 if c is None else c + 1)
            cb.blockSignals(False)
            if not getattr(cb, "_hooked", False):
                cb.currentIndexChanged.connect(lambda _i: self._match())
                cb._hooked = True

    def _sheet(self, name):
        from erp_widgets import BusyDialog
        pl, err = BusyDialog.run(self, tr("导入价目表"), tr("正在读 {0}", name), lambda: SG.read_pricelist(self.path, name))
        if err is not None:
            QMessageBox.warning(self, tr("导入价目表"), str(err))
            return
        self.pl = pl
        self._fill_cols()
        self._match()

    def _cols(self):
        return {f: cb.currentData() for f, cb in self.c_cols.items() if cb.currentData() is not None}

    def _match(self):
        cols = self._cols()
        if "price" not in cols or not ({"ean", "sup_code"} & set(cols)):
            self.res = []
            self.tip.setText(tr("在上面选好「件价」和「条码」或「供应商货号」是哪一列"))
        else:
            self.res = SG.match_pricelist(self.book, self.sup["id"], self.pl, cols, box_price=self.ck_box.isChecked(),
                                          discount=self.sp_disc.value())
            self.tip.setText("")
        old = self.on
        self.on = {}
        for x in self.res:
            if x["kind"] in self.CHECKABLE:
                key = (x["kind"], x["row"])
                self.on[key] = old.get(key, x["kind"] != "new")
        cnt = {}
        for x in self.res:
            cnt[x["kind"]] = cnt.get(x["kind"], 0) + 1
        for k, t in SG.PL_KINDS:
            self.seg.set_text(k, f"{tr(t)} {cnt.get(k, 0):,}")
        if not cnt.get(self.kind):
            first = next((k for k, _t in SG.PL_KINDS if cnt.get(k)), self.kind)
            self.seg.set_current(first)
            self.kind = first
        self._set_kind(self.kind)

    def _set_kind(self, k):
        self.kind = k
        self.rows = [x for x in self.res if x["kind"] == k]
        tips = {"up": tr("勾了的改件价"), "down": tr("勾了的改件价"), "pack": tr("勾了的改箱规（件价也一样照价目表）"),
                "new": tr("价目表里有、程序里这家供应商没有的商品；勾了的加进来"),
                "missing": tr("程序里有、价目表里没有：可能停产了，也可能价目表只是一部分。程序不动它们"),
                "same": tr("件价、箱规都一样"),
                "unsure": tr("价目表一行对上我们好几个商品（同一条码好几种包装），程序不知道是哪个，请在表格里手改")}
        if self.tip.text() == "" or k in tips:
            self.tip.setText(tips.get(k, "") if self.res else self.tip.text())
        self.ctl.render()
        self._count()

    def _count(self):
        self.b_ok.set_count(sum(1 for v in self.on.values() if v) or None)
        self.b_ok.setEnabled(any(self.on.values()))

    def _hidden(self, i):
        q = self.search.text().strip().lower()
        if not q:
            return False
        x = self.rows[i]
        return q not in f"{x['desc']} {x['ean']} {x['sup_code']}".lower()

    def _text(self, i, c):
        x = self.rows[i]
        vals = [x["desc"] or x.get("note", ""), x["ean"], x["sup_code"], _money(x["old_price"]), _money(x["new_price"]),
                _pct(x["old_price"], x["new_price"]) if x["kind"] in ("up", "down") else "",
                _n(x["old_pack"]), _n(x["new_pack"]), str(x["row"] or "")]
        return vals[c]

    def _key(self, i, c):
        x = self.rows[i]
        if c == 5:
            o, n = x["old_price"], x["new_price"]
            return (n - o) / o if o and n else 0
        return {3: x["old_price"], 4: x["new_price"], 6: x["old_pack"], 7: x["new_pack"], 8: x["row"]}.get(c)

    def _fill(self, i, k):
        from main import table_set_row
        x = self.rows[i]
        b = self.t.signalsBlocked()
        self.t.blockSignals(True)
        table_set_row(self.t, k, [self._text(i, c) for c in range(len(self.HEADS))])
        it = self.t.item(k, 0)
        it.setData(EAN_ROLE, x["ean"] or (x["it"] or {}).get("ean") or "")
        it.setToolTip(x.get("note") or x["desc"])
        key = (x["kind"], x["row"])
        if key in self.on:
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if self.on[key] else Qt.Unchecked)
            it.setData(Qt.UserRole + 40, key)
        for c, (o, n) in ((4, (x["old_price"], x["new_price"])), (7, (x["old_pack"], x["new_pack"]))):
            if o is not None and n is not None and not SG.same(o, n):
                self.t.item(k, c).setForeground(QColor(T("err" if (c == 4 and n > o) else "ok" if c == 4 else "warn")))
        self.t.blockSignals(b)

    def _ticked(self, item):
        key = item.data(Qt.UserRole + 40)
        if key is None or item.column() != 0:
            return
        self.on[tuple(key)] = item.checkState() == Qt.Checked
        self._count()

    def _tick_all(self, on):
        for i in self.ctl.visible:
            x = self.rows[i]
            key = (x["kind"], x["row"])
            if key in self.on:
                self.on[key] = on
        self.ctl.render()
        self._count()

    def _ok(self):
        if any(self.on.values()):
            self.accept()

    def picked(self):
        rows = [x for x in self.res if self.on.get((x["kind"], x["row"]))]
        return SG.pricelist_changes(self.book, self.sup["id"], rows, take_pack=self.ck_pack.isChecked())


class HistoryDialog(QDialog):
    """改动记录 / 价格历史：这个商品 · 这家供应商 · 全部 · 被 SCHEDA 改掉的；按一次保存撤销"""
    HEADS = ["商品", "改了什么", "原来", "改成", "变化", "生效日期", "供应商", "保存时间", "谁", "怎么改的", "状态"]

    def __init__(self, win, book, settings, sup=None, item=None, on_undo=None):
        super().__init__(win)
        from erp_widgets import fit_to_screen, TableSortFilter
        from main import make_table
        from page_kit import Seg, button
        import settings as ST
        self.book, self.sup, self.item, self.on_undo = book, sup, item, on_undo
        self.setObjectName("Dialog")
        self.setWindowTitle(tr("改动记录"))
        self.resize(1180, 660)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        self.all = book.history()
        scopes = []
        if item is not None:
            scopes.append(("item", tr("这个商品")))
        if sup is not None:
            scopes.append(("sup", tr("这家供应商")))
        scopes.append(("all", tr("全部")))
        if book.stale:
            scopes.append(("stale", tr("被 SCHEDA 改掉的 {0}", len(book.stale))))
        self.scope = scopes[0][0]
        top = QHBoxLayout()
        self.seg = Seg(scopes, self.scope)
        if book.stale:
            self.seg.btns["stale"].setToolTip(tr("程序里改了以后，有人在 SCHEDA 里又改成别的值、重新导入了：现在照 SCHEDA"))
        self.seg.changed.connect(self._set_scope)
        top.addWidget(self.seg)
        self.sub = QLabel("")
        self.sub.setObjectName("Faint")
        top.addWidget(self.sub)
        top.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("商品 / 条码 / 供应商"))
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(220)
        self.search.textChanged.connect(lambda _t: self.ctl.render())
        top.addWidget(self.search)
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        top.addWidget(self.count)
        v.addLayout(top)
        self.t = make_table([tr(h) for h in self.HEADS], numeric_cols=(2, 3, 4))
        self.t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for c, wd in enumerate((280, 90, 84, 84, 70, 92, 140, 128, 80, 180, 80)):
            self.t.setColumnWidth(c, wd)
        _add_thumbs(self.t, settings)
        self.ctl = TableSortFilter(self.t, lambda: len(self.rows), self._text, self._fill, hide=self._hidden, lazy=True,
                                   numeric=(2, 3, 4))
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("{0:,} / {1:,}", n, tot)))
        cfg = settings.setdefault("supplier_grid_cols", {})
        self.ctl.remember(cfg, "history", lambda: ST.save_settings(settings), list(range(len(self.HEADS))))
        self.t.itemSelectionChanged.connect(self._sel)
        v.addWidget(self.t, 1)
        self.b_undo = button(tr("撤销这次保存"), self._undo, tip=tr(
            "选中那一行是哪次保存的，那次保存的全部改动一起撤销（回到改之前的值）"))
        b_exp = button(tr("导出 Excel"), lambda: self.ctl.export(self, tr("Griglia 改动记录")))
        b_close = QPushButton(tr("关闭"))
        b_close.clicked.connect(self.accept)
        _buttons(v, self.b_undo, b_exp, None, b_close)
        self._set_scope(self.scope)
        fit_to_screen(self)

    def _set_scope(self, k):
        self.scope = k
        b = self.book
        if k == "stale":
            self.rows = [{"t": x["ev"].get("t"), "eff": x["ev"].get("eff"), "sid": x["item"]["sup"], "k": x["item"]["k"],
                          "desc": x["item"].get("desc") or "", "ean": x["item"].get("ean") or "", "f": x["f"],
                          "old": x["new"], "new": x["now"], "who": x["ev"].get("user") or "",
                          "why": x["ev"].get("why") or "", "batch": None, "undone": False, "stale": True}
                         for x in b.stale]
            self.sub.setText(tr("原来 = 程序里改的，改成 = SCHEDA 现在的（照 SCHEDA）"))
        elif k == "item" and self.item is not None:
            self.rows = [h for h in self.all if h["sid"] == self.item["sup"] and h["k"] == self.item["k"]]
            self.sub.setText(self.item.get("desc") or "")
        elif k == "sup" and self.sup is not None:
            self.rows = [h for h in self.all if h["sid"] == self.sup["id"]]
            self.sub.setText(self.sup["name"])
        else:
            self.rows = list(self.all)
            self.sub.setText("")
        self.ctl.render()
        self._sel()

    def _hidden(self, i):
        q = self.search.text().strip().lower()
        if not q:
            return False
        x = self.rows[i]
        return q not in f"{x['desc']} {x['ean']} {self._sup(x)} {x['why']}".lower()

    def _sup(self, x):
        return (self.book.by_id.get(x["sid"]) or {}).get("name", x["sid"] or "")

    def _text(self, i, c):
        x = self.rows[i]
        f = x["f"]
        bare = f[4:] if f.startswith("sup:") else f
        if c == 0:
            return x["desc"] or (tr("供应商资料") if f.startswith("sup:") else "")
        if c == 1:
            return bare if f.startswith("sup:") else tr(SG.FIELD_TEXT.get(f, f))
        if c == 2:
            return "" if f == "add" else _show(bare, x["old"])
        if c == 3:
            return _show("price" if f == "add" else bare, x["new"])
        if c == 4:
            return _pct(x["old"], x["new"]) if f in SG.NUM_FIELDS else ""
        if c == 5:
            return x.get("eff") or ""
        if c == 6:
            return self._sup(x)
        if c == 7:
            return (x["t"] or "")[:16].replace("T", " ")
        if c == 8:
            return x["who"]
        if c == 9:
            return x["why"]
        if c == 10:
            return tr("照 SCHEDA") if x.get("stale") else tr("已撤销") if x["undone"] else tr("已保存")
        return ""

    def _fill(self, i, k):
        from main import table_set_row
        x = self.rows[i]
        table_set_row(self.t, k, [self._text(i, c) for c in range(len(self.HEADS))])
        it = self.t.item(k, 0)
        if it is not None:
            it.setData(EAN_ROLE, x["ean"])
            it.setToolTip(x["desc"])
        if x["undone"]:
            for c in range(len(self.HEADS)):
                cell = self.t.item(k, c)
                if cell is not None:
                    cell.setForeground(QColor(T("faint")))

    def _cur(self):
        r = self.t.currentRow()
        i = self.ctl.row_at(r) if r >= 0 else None
        return self.rows[i] if i is not None else None

    def _sel(self):
        x = self._cur()
        self.b_undo.setEnabled(bool(x and x.get("batch") and not x["undone"] and self.on_undo))

    def _undo(self):
        x = self._cur()
        if not x or not x.get("batch") or x["undone"] or not self.on_undo:
            return
        self.accept()
        self.on_undo(x["batch"])


class WritebackDialog(QDialog):
    """更新 SCHEDA 之前：要改的每一个格子（页 · 格子 · 列 · 商品 · 原来 · 改成）、不改的格子和原因"""

    def __init__(self, win, sup, plan, settings):
        super().__init__(win)
        from erp_widgets import fit_to_screen, TableSortFilter
        from main import make_table
        from page_kit import Seg, button
        self.plan, self.sim_path = plan, None
        self.setObjectName("Dialog")
        self.setWindowTitle(tr("更新 SCHEDA · {0}", sup["name"]))
        self.resize(1080, 660)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        w = plan["writes"]
        head = QLabel(tr("{0}：改 {1} 个格子（{2} 个商品，{3} 页）", sup["file"], len(w), len({x["k"] for x in w}),
                         len({x["sheet"] for x in w})))
        head.setObjectName("Section")
        head.setWordWrap(True)
        v.addWidget(head)
        notes = []
        if plan["skipped"]:
            notes.append(tr("{0} 个格子不改（见「不改的格子」）", len(plan["skipped"])))
        if plan["adds"]:
            notes.append(tr("程序里新加的 {0} 个商品还不会写进去，要在 Excel 里手加", len(plan["adds"])))
        if plan["sup"]:
            notes.append(tr("供应商资料的改动还不会写进 ANAGRAFICA"))
        if notes:
            box = QLabel("\n".join("· " + x for x in notes))
            box.setWordWrap(True)
            box.setStyleSheet("background:%s;color:%s;border-radius:8px;padding:8px 10px;" % (T("warn_soft"), T("warn")))
            v.addWidget(box)
        tabs = [("w", tr("要改的格子") + f" {len(w):,}")]
        if plan["skipped"]:
            tabs.append(("s", tr("不改的格子") + f" {len(plan['skipped']):,}"))
        self.kind = "w"
        self.seg = Seg(tabs, "w")
        self.seg.changed.connect(self._set_kind)
        from PySide6.QtWidgets import QSizePolicy
        self.seg.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        v.addWidget(self.seg)
        self.heads = [tr("商品"), tr("页"), tr("格子"), tr("列"), tr("原来"), tr("改成"), tr("说明")]
        self.t = make_table(self.heads, numeric_cols=(4, 5))
        self.t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for c, wd in enumerate((280, 160, 64, 120, 90, 90, 420)):
            self.t.setColumnWidth(c, wd)
        _add_thumbs(self.t, settings)
        self.rows = []
        self.ctl = TableSortFilter(self.t, lambda: len(self.rows), self._text, self._fill, lazy=True)
        v.addWidget(self.t, 1)
        v.addWidget(_faint(tr("先在本机副本上改、逐格核对（别的格子一个都不能变）才放回；放回前备份到同步文件夹 Griglia programma\\backup，"
                              "改完可以撤销。只改值，不改格式。请先关掉这份 SCHEDA")))
        b_sim = button(tr("先生成副本看看"), self._sim, tip=tr("把改好的样子存成另一个文件打开给你看，原来的 SCHEDA 不动"))
        b_cancel = QPushButton(tr("取消"))
        b_cancel.clicked.connect(self.reject)
        b_ok = button(tr("更新 SCHEDA"), self.accept, primary=True)
        b_ok.setEnabled(bool(w))
        b_sim.setEnabled(bool(w))
        _buttons(v, b_sim, None, b_cancel, b_ok)
        self._set_kind("w")
        fit_to_screen(self)

    def _set_kind(self, k):
        self.kind = k
        self.rows = self.plan["writes"] if k == "w" else self.plan["skipped"]
        self.t.setColumnHidden(6, k == "w")          # 要改的格子没有「说明」
        self.ctl.render()

    def _text(self, i, c):
        x = self.rows[i]
        f = x["f"]
        if c == 0:
            return x["desc"]
        if c == 1:
            return x["sheet"]
        if c == 2:
            return x.get("addr") or ""
        if c == 3:
            return x.get("head") or tr(SG.FIELD_TEXT.get(f, f))
        if c == 4:
            return _show(f, x["old"])
        if c == 5:
            return _show(f, x["new"])
        if c == 6:
            return x.get("why") or ""
        return ""

    def _fill(self, i, k):
        from main import table_set_row
        table_set_row(self.t, k, [self._text(i, c) for c in range(len(self.heads))])
        it = self.t.item(k, 0)
        if it is not None:
            it.setData(EAN_ROLE, (self.rows[i]["k"].split("|")[0] if not self.rows[i]["k"].startswith(("#", "~")) else ""))
        it = self.t.item(k, 6)
        if it is not None:
            it.setToolTip(self.rows[i].get("why") or "")

    def _sim(self):
        import tempfile
        stem, ext = os.path.splitext(os.path.basename(self.plan["file"]))
        self.sim_path = os.path.join(tempfile.gettempdir(), f"{stem}_模拟{ext}")
        self.accept()


class IssuesDialog(QDialog):
    """导入检查：一种问题一个分段（带个数），表格 供应商 · 条码 · 商品 · 说明；双击跳到那家供应商"""

    def __init__(self, win, book, settings, on_pick=None):
        super().__init__(win)
        from erp_widgets import fit_to_screen, TableSortFilter
        from page_kit import Seg
        from main import make_table
        import settings as ST
        self.book, self.on_pick = book, on_pick
        self.setObjectName("Dialog")
        self.setWindowTitle(tr("导入检查"))
        self.resize(1080, 640)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        self.all = book.issues()
        cnt = {}
        for x in self.all:
            cnt[x["kind"]] = cnt.get(x["kind"], 0) + 1
        kinds = [k for k, _, _ in SG.ISSUES if cnt.get(k)]
        self.kind = next((k for k in kinds if k in SG.ISSUE_WARN), kinds[0] if kinds else None)
        top = QHBoxLayout()
        self.seg = Seg([(k, f"{tr(SG.ISSUE_TEXT[k])} {cnt[k]:,}") for k in kinds], self.kind)
        for k in kinds:
            self.seg.btns[k].setToolTip(tr(SG.ISSUE_TIP[k]))
        self.seg.changed.connect(self._set_kind)
        top.addWidget(self.seg)
        top.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("供应商 / 条码 / 商品"))
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(220)
        self.search.textChanged.connect(lambda _t: self.ctl.render())
        top.addWidget(self.search)
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        top.addWidget(self.count)
        v.addLayout(top)
        self.tip = QLabel("")
        self.tip.setObjectName("Faint")
        v.addWidget(self.tip)
        self.t = make_table([tr("供应商"), tr("条码"), tr("商品"), tr("说明")])
        self.t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for c, wd in enumerate((170, 124, 280, 460)):
            self.t.setColumnWidth(c, wd)
        self.t.doubleClicked.connect(lambda _i: self._go())
        self.ctl = TableSortFilter(self.t, lambda: len(self.rows), self._text, self._fill, hide=self._hidden)
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("{0:,} / {1:,}", n, tot)))
        cfg = settings.setdefault("supplier_grid_cols", {})
        self.ctl.remember(cfg, "issues", lambda: ST.save_settings(settings), [0, 1, 2, 3])
        v.addWidget(self.t, 1)
        h = QHBoxLayout()
        from page_kit import button
        self.b_go = button(tr("查看这家供应商"), self._go, tip=tr("关掉这个窗口，左边选中这家供应商、表格里选中这个商品"))
        self.b_export = button(tr("导出 Excel"), lambda: self.ctl.export(self, tr("导入检查")))
        h.addWidget(self.b_go)
        h.addWidget(self.b_export)
        h.addStretch()
        b = QPushButton(tr("关闭"))
        b.clicked.connect(self.accept)
        h.addWidget(b)
        v.addLayout(h)
        self._set_kind(self.kind)
        fit_to_screen(self)

    def _set_kind(self, k):
        self.kind = k
        self.rows = [x for x in self.all if x["kind"] == k]
        self.tip.setText(tr(SG.ISSUE_TIP.get(k, "")))
        self.ctl.render()

    def _hidden(self, i):
        q = self.search.text().strip().lower()
        if not q:
            return False
        x = self.rows[i]
        return q not in f"{x.get('sup', '')} {x.get('ean', '')} {x.get('desc', '')} {x.get('text', '')}".lower()

    def _text(self, i, c):
        x = self.rows[i]
        return [x.get("sup") or "", x.get("ean") or "", x.get("desc") or x.get("file") or "", x.get("text") or ""][c]

    def _fill(self, i, k):
        from main import table_set_row
        table_set_row(self.t, k, [self._text(i, c) for c in range(4)])
        it = self.t.item(k, 3)
        if it is not None:
            it.setToolTip(self.rows[i].get("text") or "")

    def _go(self):
        r = self.t.currentRow()
        if r < 0 or r >= len(self.ctl.visible):
            return
        x = self.rows[self.ctl.visible[r]]
        if self.on_pick and x.get("sid"):
            self.accept()
            self.on_pick(x["sid"], x.get("k"))
