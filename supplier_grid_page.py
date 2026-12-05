# -*- coding: utf-8 -*-
"""
Griglia → 供应商 Griglia（2026-12-04 第 1 步：全部供应商的 SCHEDA 导入程序，只看）。数据见 supplier_grid.py。

  页头：几家供应商 · 几个商品 · 什么时候导入的；右边 导入检查（n）· ⋯（打开数据文件夹）· 从 SCHEDA 导入
  导入以后 SCHEDA 改过 / 新加的：页头下面一行提示 +「重新导入」
  左边：供应商列表（总仓采购 / 门店采购 → 星期 → 供应商，带商品数、要核对的数），能搜
  右边：选中供应商的名字 · 公司 · 起订量（供应商资料 / 打开 SCHEDA 按钮）；全部商品 / 要核对的；商品表（带图片）
第 1 步只读 SCHEDA，不改任何 Excel；改价格 / 箱规是第 2 步。
"""
import os
import threading

from PySide6.QtCore import Qt, QObject, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QHeaderView, QTreeWidget,
                               QTreeWidgetItem, QDialog, QAbstractItemView, QMessageBox, QPushButton)

import supplier_grid as SG
from i18n import tr
from theme import T

HEADS = ["商品", "条码", "Cod.Art.", "供应商货号", "箱规", "件价", "箱价", "供应商", "订货日", "要核对"]
C_PACK, C_PRICE, C_BOX, C_SUP, C_DAY, C_MARK = 4, 5, 6, 7, 8, 9
EAN_ROLE = Qt.UserRole + 31
ALL = "__all__"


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


class SupplierGridPage:
    def __init__(self, win, settings, ui):
        self.win, self.settings, self.ui = win, settings, ui
        self.book = None
        self.rows = []               # 现在列表里的商品（选中的供应商 / 全部）
        self.sid = ALL
        self.view = "all"
        self.page = None
        self.thumbs = None
        self.running = False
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
        self.hero = Hero(tr("供应商 Griglia"), tr("还没导入"), tip=tr(
            "全部品牌供应商（总仓采购 + 门店采购）的 SCHEDA 读进程序：一家供应商一份商品资料。"
            "现在只看、不改 Excel；以后价格、箱规在这里改，程序再写回 SCHEDA"))
        self.b_issues = self.hero.add(CountButton(tr("导入检查"), None, tone="warn"))
        self.b_issues.setToolTip(tr("读不了的文件、门店页和汇总页不一样、件价 / 箱规可疑、同一条码好几行、两家供应商都有"))
        self.b_issues.clicked.connect(self._show_issues)
        self.b_more, _acts = more_menu([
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
        left.setFixedWidth(280)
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
        self.b_info = button(tr("供应商资料"), self._show_info,
                             tip=tr("SCHEDA ANAGRAFICA 那一页：公司、联系人、邮箱、付款、起订量"))
        self.b_open = button(tr("打开 SCHEDA"), self._open_scheda, tip=tr("用 Excel 打开这家供应商的 SCHEDA（只看，程序不改）"))
        for b in (self.b_info, self.b_open):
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
        right.v.addLayout(bar)

        self.t = self.ui.make_table([tr(h) for h in HEADS], numeric_cols=(C_PACK, C_PRICE, C_BOX))
        self.t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for c, wd in enumerate([300, 124, 76, 110, 58, 76, 80, 150, 64, 200]):
            self.t.setColumnWidth(c, wd)
        self.t.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.thumbs = _add_thumbs(self.t, self.settings)
        self.ctl = TableSortFilter(self.t, lambda: len(self.rows), self._text, self._fill, hide=self._hidden,
                                   key=self._key, numeric=(C_PACK, C_PRICE, C_BOX), lazy=True)
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("{0:,} / {1:,}", n, tot)))
        cfg = self.settings.setdefault("supplier_grid_cols", {})
        save = lambda: ST.save_settings(self.settings)
        self.ctl.remember(cfg, "items", save, list(range(len(HEADS))), default_hidden=(C_BOX,))
        self.fill0 = FillColumn(self.t, 0, min_w=160 + ((self.thumbs.size + 10) if self.thumbs is not None else 0),
                                last_w=200, cfg=cfg, key="items_fill_user", save=save)
        right.v.addWidget(self.t, 1)
        body.addWidget(right, 1)
        lay.addLayout(body, 1)
        self.page = w
        self.reload()
        return w

    # ------------------------------------------------------------------ 数据
    def reload(self):
        """读最近一次导入（小文件，很快）；读不了在页头写原因"""
        try:
            self.book = SG.load(self.settings)
        except Exception as e:
            self.book = None
            self.hero.set_sub(tr("导入的数据读不了：{0}", e))
        self._paint_all()

    def _paint_all(self):
        b = self.book
        if b is None:
            if not SG.roots(self.settings):
                self.hero.set_sub(tr("没有找到总仓采购 / 门店采购的 SCHEDA 文件夹，先在采购页面选好文件夹"))
            elif "读不了" not in self.hero.sub.text():
                self.hero.set_sub(tr("还没导入：点右上角「从 SCHEDA 导入」"))
            self.b_issues.set_count(None)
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
            it.setToolTip(0, "\n".join(v for v in (s.get("company"), s.get("file")) if v))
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
        self.ctl.render()

    def _cur_sup(self):
        return (self.book.by_id.get(self.sid) if self.book else None)

    def _paint_head(self):
        s = self._cur_sup()
        self.b_info.setEnabled(s is not None)
        self.b_open.setEnabled(s is not None)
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
        self.ctl.render()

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

    def _box(self, x):
        return (x["price"] or 0) * (x["pack"] or 0) or None

    def _text(self, i, c):
        x = self.rows[i]
        s = self.book.by_id[x["sup"]]
        if c == 0:
            return x["desc"]
        if c == 1:
            return x["ean"]
        if c == 2:
            return x["code"]
        if c == 3:
            return x["sup_code"]
        if c == C_PACK:
            return _n(x["pack"])
        if c == C_PRICE:
            return _money(x["price"])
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
        if c == C_PACK:
            return x["pack"] or 0
        if c == C_PRICE:
            return x["price"] or 0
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
        table_set_row(t, k, [self._text(i, c) for c in range(len(HEADS))])
        it = t.item(k, 0)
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
        t.blockSignals(b)

    # ------------------------------------------------------------------ 操作
    def _import(self):
        if self.running:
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
                book = SG.Book(SG.load_base(store, ev), ev)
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
            self._paint_all()
            self.win.show_toast(tr("导入好了：{0} 家供应商、{1:,} 个商品", len(book.suppliers), len(book.items)))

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
        if s:
            InfoDialog(self.win, s).exec()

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


def _add_thumbs(table, settings):
    """商品名左边画小图（取图用的条码记在商品格里）；设置里关了商品图片就不加"""
    import product_images as PI
    s = settings or {}
    if not s.get("show_images", True):
        return None

    class Thumb(PI.ThumbDelegate):
        def _ean(self, idx):
            return idx.sibling(idx.row(), 0).data(EAN_ROLE) or ""

    d = Thumb(table, 0, None, s)
    table.setItemDelegateForColumn(0, d)
    vh = table.verticalHeader()
    vh.setDefaultSectionSize(max(vh.defaultSectionSize(), PI.row_height(s)))
    return d


class InfoDialog(QDialog):
    """供应商资料：SCHEDA ANAGRAFICA 那一页（只看）"""

    def __init__(self, win, sup):
        super().__init__(win)
        from erp_widgets import fit_to_screen
        from main import make_table, table_set_row
        self.setObjectName("Dialog")
        self.setWindowTitle(tr("供应商资料 · {0}", sup["name"]))
        self.resize(620, 640)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        t = QLabel(sup.get("company") or sup["name"])
        t.setObjectName("Section")
        v.addWidget(t)
        sub = QLabel(sup["file"])
        sub.setObjectName("Faint")
        v.addWidget(sub)
        rows = [(k, v_) for k, v_ in sup.get("anagrafica") or [] if v_]
        tb = make_table([tr("项目"), tr("内容")])
        tb.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        tb.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        tb.setWordWrap(True)
        tb.setRowCount(len(rows))
        for i, (k, val) in enumerate(rows):
            table_set_row(tb, i, [k, val])
        tb.resizeRowsToContents()
        v.addWidget(tb, 1)
        note = QLabel(tr("没填的项目不显示。现在只看，以后在这里改"))
        note.setObjectName("Faint")
        v.addWidget(note)
        h = QHBoxLayout()
        h.addStretch()
        b = QPushButton(tr("关闭"))
        b.clicked.connect(self.accept)
        h.addWidget(b)
        v.addLayout(h)
        fit_to_screen(self)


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
