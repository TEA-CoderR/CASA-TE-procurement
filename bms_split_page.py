# -*- coding: utf-8 -*-
"""
BMS 分货（2026-12-02 第一期，替换旧的「分货数据处理」）：
BMS 到了货 → 对到哪张订单（订单文件 = 分货单）→ 每家店分几件（照分货单；少到 / 多到 / 换款按规则建议，标出来要人看）
→ 导出门店分货清单（意大利文，导出后逐行核对）。数据库只读；改的件数、确认等人工记录记在同步文件夹（bms_split_notes，同事都看得到）。
业务逻辑都在 bms_split.py（有测试），这里只有界面。
"""
import os
import threading
from datetime import date

from PySide6.QtCore import Qt, QObject, Signal, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QHeaderView, QMessageBox,
                               QFileDialog, QDialog, QAbstractItemView)

import bms_split as B
from i18n import tr

NOTES_POLL_MS = 20000
from theme import T

LIST_HEADS = ["供应商", "状态"]            # 到货日期、件数在鼠标提示里（列表要窄，右边才放得下五家店）
LINE_HEADS = ["商品", "条码", "情况", "每箱", "订", "到"] + [B.STORE_SHORT[s] for s in B.STORES] + \
    ["留 BMS", "已调拨", "提示"]
C_STORE0 = 6                       # 第一家店那一列
C_BMS, C_DONE, C_NOTE = C_STORE0 + 5, C_STORE0 + 6, C_STORE0 + 7
STATE_TONE = {B.TODO: "accent", B.REVIEW: "warn", B.PARTLY: "info", B.DONE: "ok"}
KIND_TONE = {B.OK: "faint", B.SHORT: "warn", B.OVER: "warn", B.EXTRA: "accent", B.MISSING: "faint"}


EAN_ROLE = Qt.UserRole + 31          # 商品格里记着取图用的条码（条码列可能显示的是编号）


def _add_thumbs(table, settings):
    """商品名左边画小图（用户 12-03「BMS 分货列表没有图片什么都看不到」）。
    只画看得见的行、后台下载、本机缓存（product_images）；设置里关了商品图片就不加，返回 None"""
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


class _Sig(QObject):
    done = Signal(object)
    scan = Signal(object)            # 和扫码枪同步完（后台线程）


SCAN_POLL_MS = 60000                 # 有单在扫码枪上分的时候，看着这一页每分钟和扫码枪同步一次


class BmsSplitPage:
    def __init__(self, win, settings, ui):
        self.win, self.settings, self.ui = win, settings, ui
        self.res, self.tasks, self.cur = None, [], None
        self.thumbs = None
        self.notes = None              # 人工记录（bms_split_notes）：读完数据才有
        self.view = "all"
        self.page = None
        self.running = False
        self.sig = _Sig()
        self.sig.done.connect(self._loaded)
        self.sig.scan.connect(self._scan_synced)
        self.scan_busy = False

    def _me(self):
        cfg = self.settings.get("tracking") or {}
        return (cfg.get("me") or self.settings.get("user_name") or "").strip()

    # ------------------------------------------------------------------ 页面
    def build(self):
        from page_kit import Hero, Card, Stat, Seg, kpi_row, button
        from erp_widgets import TableSortFilter, CountButton, StepperDelegate
        import settings as ST
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(28, 22, 28, 20)
        lay.setSpacing(14)
        self.hero = Hero(tr("BMS 分货"), tr("还没读取"), tip=tr(
            "BMS 到了货，程序把入库单对到订单文件（分货单），算好每家店分几件：照分货单分；少到的按比例、整箱优先；"
            "多到的按各店订的比例加；供应商换的款先补原款没到的店。要人看的标出来，确认后导出门店分货清单。"
            "只读数据库；改的件数、确认记在同步文件夹，同事电脑也看得到"))
        self.b_manual = self.hero.add(button(tr("手动分货"), self._manual, tip=tr(
            "程序对不上入库记录或分货单时用：选入库记录文件（管理系统导出的 CARICO：商品编号 / 商品条码 / 商家编码 / "
            "商品名称 / 入货价格 / 数量）和分货单（订单文件），照同样的规则算每家店分几件")))
        self.b_refresh = self.hero.add(button(tr("刷新"), lambda: self.refresh(), primary=True,
                                              tip=tr("重新读订单跟踪、BMS 入库 / 调拨记录和订单文件")))
        lay.addWidget(self.hero)

        self.k_todo = Stat(tr("待分货"), "box", "accent", tip=tr("到了货、还没调拨、程序算好了的单"))
        self.k_review = Stat(tr("要你看的"), "bell", "warn", tip=tr("有少到 / 多到 / 换款 / 对单没把握的单，确认后再分"))
        self.k_partly = Stat(tr("部分已调拨"), "truck", "info", tip=tr("BMS 已经调了一部分给门店"))
        self.k_done = Stat(tr("已调拨"), "check", "ok", tip=tr("到货后 {0} 天内 BMS 调给门店的件数够了", B.DONE_DAYS))
        lay.addLayout(kpi_row(self.k_todo, self.k_review, self.k_partly, self.k_done))

        body = QHBoxLayout()
        body.setSpacing(14)
        # ---- 左：到了货的单
        left = Card(tr("BMS 到货"), tip=tr("最近 {0} 天下单、已经入库的 BMS 单；没分完的排前面", B.ORDER_DAYS),
                    margins=(16, 12, 16, 12))
        left.setFixedWidth(300)            # 1366 宽的屏幕上右边五家店的加减器要放得下
        self.b_unmatched = left.add_head(CountButton(tr("对不上订单"), None, tone="warn"))
        self.b_unmatched.setObjectName("Link")
        self.b_unmatched.setToolTip(tr("BMS 入库了、但找不到对应订单文件的入库单"))
        self.b_unmatched.clicked.connect(self._show_unmatched)
        self.search_t = QLineEdit()
        self.search_t.setPlaceholderText(tr("供应商 / 发票"))
        self.search_t.setClearButtonEnabled(True)
        self.search_t.textChanged.connect(lambda _t: self.ctl_t.render())
        left.v.addWidget(self.search_t)
        self.tl = self.ui.make_table([tr(h) for h in LIST_HEADS])
        self.tl.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for c, wd in enumerate((132, 108)):
            self.tl.setColumnWidth(c, wd)
        self.tl.itemSelectionChanged.connect(self._pick)
        self.ctl_t = TableSortFilter(self.tl, lambda: len(self.tasks), self._t_text, self._t_fill,
                                     hide=self._t_hidden, key=self._t_key)
        cfg = self.settings.setdefault("bms_split_cols", {})
        save = lambda: ST.save_settings(self.settings)
        self.ctl_t.remember(cfg, "tasks", save, list(range(len(LIST_HEADS))))
        left.v.addWidget(self.tl, 1)
        body.addWidget(left)

        # ---- 右：一张单的分货
        right = Card("", margins=(16, 12, 16, 12))
        head = QHBoxLayout()
        head.setSpacing(8)
        tv = QVBoxLayout()
        tv.setSpacing(2)
        self.d_title = QLabel(tr("选一张单"))
        self.d_title.setObjectName("Section")
        self.d_sub = QLabel("")
        self.d_sub.setObjectName("Faint")
        self.d_sub.setTextFormat(Qt.RichText)
        self.d_sub.setWordWrap(True)
        tv.addWidget(self.d_title)
        tv.addWidget(self.d_sub)
        head.addLayout(tv, 1)
        self.b_file = button(tr("打开订单文件"), self._open_file, tip=tr("用 Excel 打开这张单的订单文件（分货单）"))
        self.b_stores = button(tr("凑单门店"), self._set_stores, tip=tr(
            "这张 BMS 单是哪几家店凑的：同事做的订单文件五家店都在、有的店是直接送门店的时候，在这里勾选，"
            "只按这几家店的分货单分（同事电脑也一样，可以恢复）"))
        self.b_reset = button(tr("恢复程序建议"), self._reset, tip=tr("去掉这张单上手改的件数和确认，回到程序算的"))
        self.b_export = button(tr("导出门店分货清单"), self._export, primary=True,
                               tip=tr("意大利文 Excel：总表（拣货用）+ 每家店一页；存好后逐行和程序的分配核对，对不上就不留文件"))
        from page_kit import more_menu
        self.b_more, self.acts = more_menu([
            (tr("更换分货单"), self._change_plan, tr("程序找的订单文件不对：自己选这张单的分货单（同事电脑也一样）")),
            (tr("恢复自动找的分货单"), self._auto_plan, tr("去掉手动换的分货单，回到程序按供应商和日期找的")),
            (tr("删除这张手动分货"), self._remove_manual, tr("只删这张手动分货的记录，不动文件")),
            None,
            (tr("导出要关联的新条码"), self._export_links,
             tr("确认过「是同一商品」的换条码汇总成 Excel，给负责录数据的人在管理系统里把新条码关联到原商品（程序只读数据库，不自己加）")),
        ])
        # 扫码枪（2026-12-11）：核对好 →「发到扫码枪」；BMS 扫码枪上放好 / 改件数 / 齐了 →「生成 ITO 清单」导入 ITO 做 DDT
        self.b_scan = CountButton(tr("发到扫码枪"), None)
        self.b_scan.setObjectName("Primary")
        self.b_scan.clicked.connect(self._scan_main)
        self.acts_scan = {}
        self.b_more.menu().addSeparator()
        for name, fn, tip in ((tr("和扫码枪同步"), lambda: self._scan_sync(quiet=False),
                               tr("取回 BMS 扫码枪上放好的 / 改的件数 / 齐了的店，发出去的单再发一次（有单在扫码枪上时每分钟自动同步）")),
                              (tr("从扫码枪撤回"), self._scan_unsend, tr("这张单不在扫码枪上分了（扫码枪上打的勾留着，再发会接着用）"))):
            a = self.b_more.menu().addAction(name)
            a.setToolTip(tip)
            a.triggered.connect(fn)
            self.acts_scan[name] = a
        self.b_export.setObjectName("")
        for b in (self.b_file, self.b_stores, self.b_reset, self.b_more, self.b_export, self.b_scan):
            head.addWidget(b, 0, Qt.AlignTop)
        right.v.addLayout(head)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.seg = Seg([("all", tr("全部商品")), ("review", tr("要你看的")), ("diff", tr("和分货单不一样")),
                        ("swap", tr("疑似换条码"))], self.view,
                       tip=tr("疑似换条码：到货的商品认不出来，但和订了没到的商品名称很像 / 供应商货号一样，可能是换了条码"))
        self.seg.changed.connect(self._set_view)
        from PySide6.QtWidgets import QSizePolicy
        self.seg.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        bar.addWidget(self.seg)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("商品 / 条码"))
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(110)          # 选中疑似换条码时工具条多两个按钮：搜索框让出位置，筛选的字不被切
        self.search.setMaximumWidth(200)
        self.search.textChanged.connect(lambda _t: self.ctl.render())
        bar.addWidget(self.search)
        bar.addStretch()
        self.b_same = button(tr("是同一商品"), lambda: self._swap(True), tip=tr(
            "选中的疑似换条码：到的就是订的那个商品，只是换了条码 → 按原商品照分货单分；以后的单子也这样认（同事电脑也一样）"))
        self.b_notsame = button(tr("不是同一商品"), lambda: self._swap(False), tip=tr(
            "选中的疑似换条码：不是同一个商品（例如换了颜色 / 尺寸）→ 照订单外商品分，以后不再标"))
        self.b_unlink = button(tr("取消关联"), self._unlink, tip=tr("选中的商品：去掉「是同一商品」，换了条码到的那几件回到订单外商品"))
        self.b_ack = button(tr("确认选中商品"), self._ack,
                            tip=tr("核对过了：这几行的少到 / 多到 / 换款提示不再算要看的（红字核对后也能确认）"))
        for b in (self.b_same, self.b_notsame, self.b_unlink, self.b_ack):
            bar.addWidget(b)
        self.b_same.hide()
        self.b_notsame.hide()
        self.b_unlink.hide()
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        bar.addWidget(self.count)
        right.v.addLayout(bar)

        self.t = self.ui.make_table([tr(h) for h in LINE_HEADS],
                                    numeric_cols=tuple(range(3, C_DONE + 1)))
        self.t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for c, wd in enumerate([170, 136, 92, 52, 50, 50] + [104] * 5 + [58, 70, 260]):
            self.t.setColumnWidth(c, wd)
        self.t.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.t.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        for s_i in range(5):
            StepperDelegate.install(self.t, C_STORE0 + s_i, on_step=self._stepped)
        self.t.itemChanged.connect(self._typed)
        self.t.itemSelectionChanged.connect(self._sel_changed)
        # 商品名左边小图（用户 12-03「BMS 分货列表没有图片什么都看不到」）：只画看得见的行、后台下载、本机缓存；设置里关了图片就不加
        self.thumbs = _add_thumbs(self.t, self.settings)
        self.ctl = TableSortFilter(self.t, lambda: len(self._lines()), self._text, self._fill,
                                   hide=self._hidden, key=self._key, numeric=tuple(range(3, C_DONE + 1)))
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("{0:,} / {1:,}", n, tot)))
        # 每箱 / 已调拨 / 提示默认不显示（在鼠标提示里；已调拨和建议不一样的格子底色变黄；右键表头「显示哪些列」可以打开）；
        # 条码默认显示（用户 12-05「这个列表需要显示产品条码」，ver=2 让以前藏起来的设置作废一次）
        self.ctl.remember(cfg, "lines", save, list(range(len(LINE_HEADS))), default_hidden=(3, C_DONE, C_NOTE), ver=2)
        if self.t.columnWidth(1) < 136:           # 13 位条码放得下（以前藏着时记的宽度太窄）
            self.t.setColumnWidth(1, 136)
        # 商品列铺满剩下的宽度（12-03 实测：加了小图以后 1366 宽的屏幕上表格比卡片宽，最右边的列要横着拖）；
        # 最窄留一张图 + 120 像素的名字；用户自己拖过就照用户的
        from erp_widgets import FillColumn
        self.fill0 = FillColumn(self.t, 0, min_w=120 + ((self.thumbs.size + 10) if self.thumbs is not None else 0),
                                last_w=58, cfg=cfg, key="lines_fill_user", save=save)
        right.v.addWidget(self.t, 1)
        body.addWidget(right, 1)
        lay.addLayout(body, 1)

        w.showEvent = lambda e: (QWidget.showEvent(w, e), self._on_show())
        self.page = w
        self._show(None)
        # 同事（或 AI 通过 MCP）改了共享记录：看着这一页的时候每 20 秒看一眼，有变化就套上（不重读数据库）
        self._notes_timer = QTimer(w)
        self._notes_timer.setInterval(NOTES_POLL_MS)
        self._notes_timer.timeout.connect(self._sync_notes)
        self._notes_timer.start()
        self._scan_timer = QTimer(w)
        self._scan_timer.setInterval(SCAN_POLL_MS)
        self._scan_timer.timeout.connect(lambda: self._scan_sync(quiet=True))
        self._scan_timer.start()
        return w

    def _on_show(self):
        if self.res is None and not self.running:
            QTimer.singleShot(0, self.refresh)
        else:
            QTimer.singleShot(0, self._sync_notes)

    def _sync_notes(self):
        """共享记录有别人新写的 → 重新合一遍、不读数据库重算每张单；别人换了分货单 / 加了手动分货要重读文件 → 提示刷新"""
        n = self.notes
        if n is None or not self.res or self.running or self.page is None or not self.page.isVisible():
            return
        if self.t.state() == QAbstractItemView.EditingState:
            return                                   # 正在改格子：等下一次
        try:
            if not n.changed():
                return
            before = (repr(n.manual.get("uploads")), repr(n.manual.get("plans")))
            n.reload()
        except OSError:
            return
        if (repr(n.manual.get("uploads")), repr(n.manual.get("plans"))) != before:
            self.win.show_toast(tr("同事换了分货单或加了手动分货：点「刷新」重新读"), ms=8000,
                                action=(tr("刷新"), self.refresh))
        for k, t in enumerate(self.tasks):
            t["order"]["stores_set"] = list(n.manual["stores"].get(str(t["id"])) or [])
            self.tasks[k] = B.rebuild(t, self.res.get("ctx") or {}, n.edits, n.links)
        self.res["tasks"] = self.tasks
        if self.cur:
            self.cur = next((t for t in self.tasks if t["id"] == self.cur["id"]), None)
        self._paint_kpis()
        self.ctl_t.render()
        if self.cur:
            self._after_change()
            self._sel_changed()
        else:
            self._show(None)

    # ------------------------------------------------------------------ 读数据（后台线程 + 分步骤进度）
    def refresh(self):
        from erp_widgets import TaskDialog
        import commands as C
        if self.running:
            return
        self.running = True
        self.b_refresh.setEnabled(False)
        steps = [tr("订单跟踪"), tr("数据库：BMS 入库和调拨"), tr("订单文件（分货单）"), tr("商品条码"), tr("对单"),
                 tr("门店库存和销量")]
        dlg = TaskDialog(self.win, tr("读取 BMS 分货"), tr("最近 {0} 天的 BMS 单 · 只读", B.ORDER_DAYS), steps,
                         cancellable=False)
        dlg.went_background.connect(lambda: self.win.show_toast(tr("在后台读取，读完会显示在 BMS 分货页")))
        dlg.show()
        log = self.win.log
        me = self._me()

        def progress(i, _text, detail=None, frac=None):
            for j in range(i):
                dlg.post_step(j, "done", "", "")
            dlg.post_step(i, "running", "", detail or "")      # 读分货单时显示「第几个 / 共几个 · 文件名」
            dlg.post_progress(5 + (i + (frac or 0)) * 15)

        def work():
            try:
                res = C.bms_split_load(self.settings, log=log, progress=progress, actor=me)
                for j in range(len(steps)):
                    dlg.post_step(j, "done", "", "")
                dlg.post_progress(100)
                dlg.post_finished(True, tr("{0} 张单到了货", len(res["tasks"])))
                self.sig.done.emit((res, None))
            except Exception as e:
                import traceback
                import reorder_service as R
                log(tr("❌ BMS 分货读取失败：{0}", e))
                log(traceback.format_exc())
                msg = R.db_error_text(e)
                dlg.post_finished(False, msg)
                self.sig.done.emit((None, msg))
        threading.Thread(target=work, name="bms-split-load", daemon=True).start()

    def _loaded(self, payload):
        res, err = payload
        self.running = False
        self.b_refresh.setEnabled(True)
        if err:
            self.hero.set_sub(tr("读取失败：{0}", err))
            return
        self.res = res
        self.tasks = res["tasks"]
        self.notes = res.get("notes") or B.notes_for(self.settings, me=self._me())   # 读数据时已经读好（没有：测试）
        keep = getattr(self, "_pending_pick", None) or (self.cur["id"] if self.cur else None)
        self._pending_pick = None
        self._paint_kpis()
        self.ctl_t.render()
        row = next((k for k, i in enumerate(self.ctl_t.visible) if self.tasks[i]["id"] == keep), 0 if self.tasks else None)
        if row is not None and self.ctl_t.visible:
            self.tl.selectRow(row)
        else:
            self._show(None)
        if res["errors"]:
            self.win.log(tr("⚠ BMS 分货：{0}", "；".join(res["errors"][:5])))

    def _paint_kpis(self):
        n = {s: 0 for s in B.STATE_TEXT}
        for t in self.tasks:
            n[t["state"]] += 1
        self.k_todo.set(n[B.TODO])
        self.k_review.set(n[B.REVIEW])
        self.k_partly.set(n[B.PARTLY])
        self.k_done.set(n[B.DONE])
        um = len(self.res["unmatched"]) if self.res else 0
        self.b_unmatched.set_count(um or None)
        today = self.res["today"] if self.res else date.today()
        self.hero.set_sub(tr("{0} 张单到了货 · {1} 张对不上订单的入库单 · {2:%d/%m} 读取",
                             len(self.tasks), um, today))

    # ------------------------------------------------------------------ 左边：单子列表
    def _t_hidden(self, i):
        q = self.search_t.text().strip().lower()
        if not q:
            return False
        t = self.tasks[i]
        hay = " ".join([t["order"]["supplier"]] + [a.get("supplier") or "" for a in t["arrivals"]]
                       + [a.get("invoice") or "" for a in t["arrivals"]])
        return q not in hay.lower()

    def _t_text(self, i, c):
        t = self.tasks[i]
        if c == 0:
            return t["order"]["supplier"]
        if c == 1:
            import bms_scanner as BS
            if self.notes is not None and BS.state_of(self.notes, t["id"])["sent"]:
                return tr("扫码枪分完") if BS.state_of(self.notes, t["id"])["closed"] else tr("扫码枪分货中")
            return tr(B.STATE_TEXT[t["state"]])
        return ""

    def _t_key(self, i, c):
        t = self.tasks[i]
        if c == 1:
            return [B.REVIEW, B.TODO, B.PARTLY, B.DONE].index(t["state"]) * 100000 - \
                (t["first_arrival"] or date.min).toordinal() % 100000
        return None

    def _t_fill(self, i, k):
        from main import table_set_row
        t = self.tasks[i]
        table_set_row(self.tl, k, [self._t_text(i, c) for c in range(len(LIST_HEADS))])
        arr = "、".join(f"{a['date']:%d/%m} " + (tr("发票 {0}", a["invoice"]) if a.get("invoice") else "")
                       for a in t["arrivals"])
        tip = tr("下单 {0:%d/%m/%Y} · 入库 {1}", t["order"]["date"], arr) + "\n" + \
            tr("到了 {0:,} 件 · 分货单 {1:,} 件", t["arrived"], t["planned"])
        if t["review"]:
            tip += "\n" + tr("要你看的 {0} 个", t["review"])
        for c in range(len(LIST_HEADS)):
            it = self.tl.item(k, c)
            if it is not None:
                it.setToolTip(tip)
        it = self.tl.item(k, 0)
        if it is not None and t["state"] in (B.TODO, B.REVIEW):
            f = it.font()
            f.setBold(True)
            it.setFont(f)
        it = self.tl.item(k, 1)
        if it is not None:
            tone = "err" if t["blocks"] else STATE_TONE[t["state"]]
            it.setForeground(QColor(T(tone)))

    def _pick(self):
        rows = self.tl.selectionModel().selectedRows() if self.tl.selectionModel() else []
        if not rows:
            return
        k = rows[0].row()
        if 0 <= k < len(self.ctl_t.visible):
            self._show(self.tasks[self.ctl_t.visible[k]])

    # ------------------------------------------------------------------ 右边：一张单
    def _lines(self):
        return self.cur["lines"] if self.cur else []

    def _show(self, t):
        self.cur = t
        on = t is not None
        for b in (self.b_file, self.b_stores, self.b_reset, self.b_export, self.b_ack, self.b_more, self.b_scan):
            b.setEnabled(on)
        self._paint_scan()
        self._sel_changed()
        if on:
            man = bool(t["order"].get("manual"))
            self.acts[tr("删除这张手动分货")].setEnabled(man)
            self.acts[tr("恢复自动找的分货单")].setEnabled(not man and t["order"].get("file_how") == "manual")
        if not on:
            self.d_title.setText(tr("选一张单"))
            self.d_sub.setText(tr("左边选一张到了货的 BMS 单"))
            self.ctl.render()
            return
        self._paint_head()
        self.b_file.setEnabled(bool(t["order"].get("file")))
        self.ctl.render()

    def _paint_head(self):
        t = self.cur
        o = t["order"]
        self.d_title.setText(f"{o['supplier']} · {tr(B.STATE_TEXT[t['state']])}")
        how = {"manual": tr("手动分货：上传的入库记录 + 分货单") if o.get("manual") else tr("手动指定的订单文件"), "program": tr("程序生成的订单文件"), "auto": tr("按供应商和日期找到的订单文件"),
               "folder": tr("06 文件夹里的订单文件（订单跟踪里没有这张单）")}.get(o.get("file_how"), "")
        inv = "、".join(f"{a['date']:%d/%m}" + (f" · {a['invoice']}" if a.get("invoice") else "") for a in t["arrivals"])
        per = " · ".join(f"{B.STORE_SHORT[s]} {n:,}" for s, n in t["per_store"].items() if n)
        parts = [tr("下单 {0:%d/%m}", o["date"]), tr("入库 {0}", inv), tr("到了 {0:,} 件 · 分货单 {1:,} 件", t["arrived"], t["planned"])]
        if t.get("planned_all", t["planned"]) > t["planned"] and t.get("stores_how") != "plan":
            parts[-1] += tr("（全部 {0:,}）", t["planned_all"])
        if per:
            parts.append(per + (tr(" · 留 BMS {0:,}", t["bms_left"]) if t["bms_left"] else ""))
        if t["done_pcs"]:
            parts.append(tr("已调拨 {0:,} 件", t["done_pcs"]))
        sub = " · ".join(parts)
        st = " · ".join(B.STORE_SHORT.get(s, s) for s in t.get("stores") or [])
        if st:
            sub += "<br>" + tr("凑单门店：{0}", st) + "（" + {"manual": tr("手动指定"), "tracking": tr("订单跟踪"),
                                                         "plan": tr("分货单上的门店")}.get(t.get("stores_how"), "") + "）"
        if t.get("stores_guess"):
            sub += " <span style='color:{0}'>{1}</span>".format(T("warn"), tr(
                "到货像是 {0} 凑的，点「凑单门店」改", " · ".join(B.STORE_SHORT[s] for s in t["stores_guess"])))
        if how:
            sub += f"<br>{how}" + (f"：{os.path.basename(o['file'])}" if o.get("file") else "")
        if not t.get("sure", True):
            sub += "<br><span style='color:{0}'>{1}</span>".format(
                T("warn"), tr("对单没把握：同一家供应商有几张差不多的单，先打开订单文件核对是不是这张"))
        if not t.get("has_plan"):
            sub += "<br><span style='color:{0}'>{1}</span>".format(T("err"), tr("读不到分货单：每家店分几件要你自己定"))
        import bms_scanner as BS
        import html as _h
        if self.notes is not None:
            stt = BS.status_text(t, self.notes)
            if stt:
                sub += "<br><b>" + _h.escape(tr(stt)) + "</b>"
            for q in BS.state_of(self.notes, t["id"])["notes"][-3:]:
                desc = next((x["desc"] for x in t["lines"] if x["key"] == q["key"]), "")
                sub += "<br><span style='color:{0}'>{1}</span>".format(T("warn"), _h.escape(tr(
                    "扫码枪 {0}（{1}）：{2}", q["by"], desc or "—", q["text"])))
        self.d_sub.setText(sub)
        self._paint_scan()

    def _set_view(self, k):
        self.view = k
        self.ctl.render()

    def _hidden(self, i):
        x = self._lines()[i]
        if self.view == "review" and not B.level(x):
            return True
        if self.view == "diff" and x["alloc"] == {s: n for s, n in x["planned"].items()} and not x["bms"]:
            return True
        if self.view == "swap" and not (x.get("swap") or x.get("swap_from") or x.get("swap_in")):
            return True
        q = self.search.text().strip().lower()
        return bool(q) and q not in f"{x['desc']} {x['ean']} {x['code']} {x['sup_code']}".lower()

    def _text(self, i, c):
        x = self._lines()[i]
        if c == 0:
            return x["desc"]
        if c == 1:
            return x["ean"] or B.image_ean(x, (self.res or {}).get("barcodes")) or x["code"]
        if c == 2:
            if x.get("swap"):
                return tr("疑似换条码")
            return tr(B.KIND_TEXT[x["kind"]]) + (tr("（换了条码）") if x.get("swap_in") else "")
        if c == 3:
            return str(x["pack"]) if x["pack"] > 1 else ""
        if c == 4:
            return f"{x['P']:,}" if x["P"] else ""
        if c == 5:
            return f"{x['A']:,}" if x["A"] or x["P"] else ""
        if C_STORE0 <= c < C_BMS:
            s = B.STORES[c - C_STORE0]
            n = x["alloc"].get(s, 0)
            return str(n) if n or s in x["planned"] else ""
        if c == C_BMS:
            return str(x["bms"]) if x["bms"] else ""
        if c == C_DONE:
            d = sum(x["done"].values())
            return f"{d:,}" if d else ""
        if c == C_NOTE:
            return "；".join(f for lv, f in x["flags"] if lv != B.INFO or not B.level(x))
        return ""

    def _key(self, i, c):
        x = self._lines()[i]
        if c == 2:
            return [B.EXTRA, B.OVER, B.SHORT, B.OK, B.MISSING].index(x["kind"])
        if c == 3:
            return x["pack"]
        if c == 4:
            return x["P"]
        if c == 5:
            return x["A"]
        if C_STORE0 <= c < C_BMS:
            return x["alloc"].get(B.STORES[c - C_STORE0], 0)
        if c == C_BMS:
            return x["bms"]
        if c == C_DONE:
            return sum(x["done"].values())
        return None

    def _fill(self, i, k):
        from main import table_set_row
        x = self._lines()[i]
        t = self.t
        b = t.signalsBlocked()
        t.blockSignals(True)
        table_set_row(t, k, [self._text(i, c) for c in range(len(LINE_HEADS))])
        lv = B.level(x)
        it = t.item(k, 0)
        if it is not None:
            it.setData(Qt.UserRole, x["key"])
            if self.thumbs is not None:
                it.setData(EAN_ROLE, B.image_ean(x, (self.res or {}).get("barcodes")))
            extra = [x["ean"] or x["code"], x["sup_code"], tr("每箱 {0} 件", x["pack"]) if x["pack"] > 1 else ""]
            it.setToolTip("\n".join([x["desc"], " · ".join(v for v in extra if v)] + [f for _lv, f in x["flags"]]))
            if lv:
                it.setForeground(QColor(T("err" if lv == B.BLOCK else "warn")))
        it = t.item(k, 2)
        if it is not None:
            it.setForeground(QColor(T("warn" if x.get("swap") else KIND_TONE[x["kind"]])))
            tip = [f for _lv, f in x["flags"]]
            if x["acked"]:
                tip.append(tr("已确认") + (f" · {x['by']}" if x["by"] else ""))
                it.setText(it.text() + " ✓")
            it.setToolTip("\n".join(tip))
        for s_i, s in enumerate(B.STORES):
            c = C_STORE0 + s_i
            it = t.item(k, c)
            if it is None:
                continue
            n, p = x["alloc"].get(s, 0), x["planned"].get(s, 0)
            done = x["done"].get(s)
            if x["A"] > 0:
                it.setFlags(it.flags() | Qt.ItemIsEditable)
            else:
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            tip = [tr("分货单 {0} 件", p) if p else tr("分货单上这家店没有"), B.boxes_text(n, x["pack"])]
            if done is not None:
                tip.append(tr("已调拨 {0} 件", done))
            it.setToolTip(" · ".join(v for v in tip if v))
            if n != p:
                it.setForeground(QColor(T("accent")))
                f = it.font()
                f.setBold(True)
                it.setFont(f)
            if done is not None and done != n:
                it.setBackground(QColor(T("warn_soft")))
        it = t.item(k, C_BMS)
        if it is not None and x["bms"]:
            it.setForeground(QColor(T("err" if x["bms"] < 0 else "warn")))
        it = t.item(k, C_NOTE)
        if it is not None:
            it.setToolTip("\n".join(f for _lv, f in x["flags"]))
        t.blockSignals(b)

    # ------------------------------------------------------------------ 改件数 / 确认
    def _cell_line(self, row):
        it = self.t.item(row, 0)
        key = it.data(Qt.UserRole) if it is not None else None
        return next((x for x in self._lines() if x["key"] == key), None)

    def _stepped(self, item, new):
        x = self._cell_line(item.row())
        if x is None:
            return
        s = B.STORES[item.column() - C_STORE0]
        old = x["alloc"].get(s, 0)
        step = B.unit_of(x["planned"], x["pack"]) if x["planned"] else (x["pack"] if x["pack"] > 1 else 1)
        v = max(0, old + step if new > old else old - step)
        self._set(x, s, v)

    def _typed(self, item):
        c = item.column()
        if not C_STORE0 <= c < C_BMS:
            return
        x = self._cell_line(item.row())
        if x is None:
            return
        try:
            v = int(float(item.text().strip() or 0))
        except ValueError:
            QTimer.singleShot(0, self.ctl.render)
            return
        s = B.STORES[c - C_STORE0]
        if v != x["alloc"].get(s, 0):
            QTimer.singleShot(0, lambda: self._set(x, s, max(0, v)))     # 编辑框关掉以后再重画这一行

    @property
    def edits(self):
        return self.notes.edits if self.notes is not None else {}

    def _links(self):
        return self.notes.links if self.notes is not None else {"yes": {}, "no": {}}

    def _set(self, x, s, v):
        import commands as C
        try:
            C.bms_split_set_cells(self.settings, self.cur, [(x["key"], s, v)], actor=self._me(), notes=self.notes)
        except Exception as e:          # noqa: BLE001  同步文件夹写不了
            QMessageBox.warning(self.win, tr("BMS 分货"), tr("改的件数存不了：{0}", e))
            return
        self._after_change()

    def _ack(self):
        rows = sorted({i.row() for i in self.t.selectionModel().selectedRows()}) if self.t.selectionModel() else []
        xs = [x for x in (self._cell_line(r) for r in rows) if x is not None]
        if not xs:
            self.win.show_toast(tr("先在表格里选中要确认的商品"))
            return
        bad = [x for x in xs if any(lv == B.BLOCK for lv, f in B.checks(dict(x, acked=True)))]
        if bad:
            QMessageBox.warning(self.win, tr("确认选中商品"), tr(
                "这几个商品各店合计和到货对不上（或件数是负的），先改好件数再确认：\n{0}",
                "\n".join("· " + x["desc"] for x in bad[:8])))
            return
        import commands as C
        try:
            C.bms_split_set_cells(self.settings, self.cur, [(x["key"], "ok", True) for x in xs], actor=self._me(),
                                  notes=self.notes)
        except Exception as e:          # noqa: BLE001
            QMessageBox.warning(self.win, tr("BMS 分货"), str(e))
            return
        self._after_change()
        self.win.show_toast(tr("已确认 {0} 个商品", len(xs)))

    def _reset(self):
        t = self.cur
        if not t or not (self.edits.get(str(t["id"])) or any(x["edited"] or x["acked"] for x in t["lines"])):
            self.win.show_toast(tr("这张单没有手改过"))
            return
        if QMessageBox.question(self.win, tr("恢复程序建议"),
                                tr("去掉 {0} 这张单上手改的件数和确认，回到程序算的？（同事电脑上也会变回去）",
                                   t["order"]["supplier"])) != QMessageBox.Yes:
            return
        import commands as C
        try:
            C.bms_split_clear(self.settings, t, actor=self._me(), notes=self.notes)
        except Exception as e:          # noqa: BLE001
            QMessageBox.warning(self.win, tr("BMS 分货"), str(e))
            return
        for x in t["lines"]:
            x["alloc"] = {s: n for s, n in x["suggested"].items() if n or s in x["planned"]}
            x["bms"] = x["A"] - sum(x["alloc"].values())
            x["edited"] = x["acked"] = False
            x["by"] = ""
            x["flags"] = B.checks(x)
        B.finish(t)
        self._after_change()

    # ------------------------------------------------------------------ 扫码枪
    def _paint_scan(self):
        import bms_scanner as BS
        t = self.cur
        if not hasattr(self, "b_scan"):
            return
        st = BS.state_of(self.notes, t["id"]) if (t and self.notes is not None) else None
        if not st or not st["sent"] or st["closed"]:
            self.b_scan.setText(tr("发到扫码枪"))
            self.b_scan.set_count(None)
            self.b_scan.setToolTip(tr("核对好了（没有要看的、没有红字）→ 发到 BMS 扫码枪：扫一件看到每家店几件，放好打勾；"
                                      "件数不对在扫码枪上直接改，这里马上看得到"))
        else:
            ready = [s for s, p in BS.progress(t, self.notes).items() if p["ready"] and not p["ddt"]]
            self.b_scan.setText(tr("生成 ITO 清单"))
            self.b_scan.set_count(len(ready) or None)
            self.b_scan.setToolTip(tr("扫码枪上齐了的店：一店一个 Excel（导入 ITO 做 DDT），生成后扫码枪上这家店就不能再改"))
        on = bool(st and st["sent"] and not st["closed"])
        self.acts_scan[tr("从扫码枪撤回")].setEnabled(on)

    def _scan_main(self):
        import bms_scanner as BS
        t = self.cur
        if not t:
            return
        st = BS.state_of(self.notes, t["id"]) if self.notes is not None else None
        if st and st["sent"] and not st["closed"]:
            return self._scan_ito()
        self._scan_send()

    def _scan_send(self):
        import bms_scanner as BS
        import commands as C
        from erp_widgets import BusyDialog
        t = self.cur
        bad = BS.send_problems(t)
        if bad:
            QMessageBox.information(self.win, tr("发到扫码枪"), tr("这张单还不能发：") + "\n· " + "\n· ".join(tr(b) for b in bad))
            return
        per = " · ".join(f"{B.STORE_SHORT[s]} {n:,}" for s, n in t["per_store"].items() if n)
        r = QMessageBox.question(self.win, tr("发到扫码枪"), tr(
            "{0}：{1} 个商品发到 BMS 扫码枪（{2}）。\n仓库扫一件就看到每家店几件；扫码枪上改的件数直接算数，这里也会变。"
            "\n记在同步文件夹，同事电脑也看得到；可以撤回。", t["order"]["supplier"], len(t["lines"]), per))
        if r != QMessageBox.Yes:
            return
        res, err = BusyDialog.run(self.win, tr("发到扫码枪"), tr("正在发到平台"),
                                  lambda: C.bms_scanner_send(self.settings, t, actor=self._me(), notes=self.notes, tasks=self.tasks))
        if err:
            QMessageBox.warning(self.win, tr("发到扫码枪"), str(err))
            self._after_change()
            return
        self.win.log(tr("BMS 分货：{0} 发到扫码枪", t["order"]["supplier"]))
        self._after_change()
        self.win.show_toast(tr("已发到 BMS 扫码枪"), ms=8000, action=(tr("撤销"), self._scan_unsend))

    def _scan_unsend(self):
        import commands as C
        from erp_widgets import BusyDialog
        t = self.cur
        if not t:
            return
        _r, err = BusyDialog.run(self.win, tr("从扫码枪撤回"), tr("正在发到平台"),
                                 lambda: C.bms_scanner_unsend(self.settings, t, actor=self._me(), notes=self.notes, tasks=self.tasks))
        if err:
            QMessageBox.warning(self.win, tr("从扫码枪撤回"), str(err))
        self._after_change()

    def _scan_sync(self, quiet=True):
        """后台和扫码枪同步（取回 + 再发）；quiet = 定时的：没有单在扫码枪上 / 页面没在看就不做"""
        import bms_scanner as BS
        import commands as C
        if self.scan_busy or self.running or not self.res or self.notes is None or not getattr(self.notes, "shared", False):
            return
        if quiet and (self.page is None or not self.page.isVisible()
                      or not any(BS.is_open(self.notes, t["id"]) for t in self.tasks)):
            return
        import booking_api as BA
        if not BA.ready(self.settings):
            if not quiet:
                QMessageBox.information(self.win, tr("和扫码枪同步"), tr("还没设置预约平台（设置 → 预约平台）"))
            return
        self.scan_busy = True
        tasks, notes, me = self.tasks, self.notes, self._me()

        def work():
            try:
                out = C.bms_scanner_sync(self.settings, tasks, actor=me, notes=notes)
                self.sig.scan.emit((out, None, quiet))
            except Exception as e:                    # noqa: BLE001
                self.sig.scan.emit((None, str(e), quiet))
        threading.Thread(target=work, name="bms-scanner-sync", daemon=True).start()

    def _scan_synced(self, payload):
        out, err, quiet = payload
        self.scan_busy = False
        if err:
            self.win.log(tr("⚠ BMS 扫码枪同步没成功：{0}", err))
            if not quiet:
                QMessageBox.warning(self.win, tr("和扫码枪同步"), err)
            return
        if out["events"] or not quiet:
            self.win.log(tr("BMS 扫码枪：取回 {0} 条", out["events"]))
        if self.cur:
            self._after_change()
            self._sel_changed()
        else:
            self.ctl_t.render()
        if not quiet:
            self.win.show_toast(tr("和扫码枪同步好了：取回 {0} 条", out["events"]))

    def _scan_ito(self):
        import bms_scanner as BS
        import commands as C
        from erp_widgets import BusyDialog, open_file
        t = self.cur
        dlg = ItoDialog(self.win, t, BS.progress(t, self.notes))
        if dlg.exec() != QDialog.Accepted or not dlg.stores:
            return
        stores = dlg.stores
        prog = BS.progress(t, self.notes)
        not_ready = [s for s in stores if not prog[s]["ready"]]
        force = False
        if not_ready:
            r = QMessageBox.question(self.win, tr("生成 ITO 清单"), tr(
                "{0} 在扫码枪上还没「齐了」，确定照程序现在的件数生成？", " · ".join(B.STORE_NAMES[s] for s in not_ready)))
            if r != QMessageBox.Yes:
                return
            force = True
        res, err = BusyDialog.run(self.win, tr("生成 ITO 清单"), tr("正在读商家编码 / BMS 库存（只读）、写清单并逐行核对"),
                                  lambda: C.bms_scanner_export_ito(self.settings, t, stores, actor=self._me(), notes=self.notes,
                                                                   force=force, tasks=self.tasks))
        if err:
            QMessageBox.warning(self.win, tr("生成 ITO 清单"), str(err))
            return
        files = res["files"]
        for s, p in files:
            self.win.log(tr("BMS 分货：{0} 的 ITO 清单 {1}", B.STORE_NAMES[s], p))
        self._after_change()
        if files:
            open_file(self.win, os.path.dirname(files[0][1]))
            done = [s for s, _p in files]
            self.win.show_toast(tr("生成了 {0} 张 ITO 清单（扫码枪上这几家店不能再改）", len(files)), ms=10000,
                                action=(tr("撤销"), lambda: (C.bms_scanner_unddt(self.settings, t, done, actor=self._me(),
                                                                                notes=self.notes), self._after_change())))

    def _after_change(self):
        self._paint_head()
        self._paint_kpis()
        self.ctl.render()
        self.ctl_t.render()

    # ------------------------------------------------------------------ 按钮
    def _open_file(self):
        from erp_widgets import open_file
        f = self.cur and self.cur["order"].get("file")
        if f:
            open_file(self.win, f)

    def _export(self):
        from erp_widgets import BusyDialog, open_file
        import commands as C
        t = self.cur
        if not t:
            return
        if t["review"]:
            r = QMessageBox.question(self.win, tr("导出门店分货清单"), tr(
                "还有 {0} 个要你看的（黄字 / 红字），确定照现在的件数导出？", t["review"]))
            if r != QMessageBox.Yes:
                return
        cfg = self.settings.setdefault("bms_split", {})
        name = f"Distribuzione_BMS_{B.safe_name(t['order']['supplier'])}_{(t['first_arrival'] or date.today()):%d%m}.xlsx"
        d = cfg.get("export_dir") or os.path.expanduser("~")
        path, _f = QFileDialog.getSaveFileName(self.win, tr("导出门店分货清单"), os.path.join(d, name), "Excel (*.xlsx)")
        if not path:
            return
        cfg["export_dir"] = os.path.dirname(path)
        import settings as ST
        ST.save_settings(self.settings)
        _r, err = BusyDialog.run(self.win, tr("导出门店分货清单"), tr("正在生成并逐行核对"),
                                 lambda: C.bms_split_export(self.settings, t, path, actor=self._me()))
        if err:
            QMessageBox.warning(self.win, tr("导出门店分货清单"), str(err))
            return
        self.win.log(tr("BMS 分货：导出 {0}（{1}）", os.path.basename(path), t["order"]["supplier"]))
        open_file(self.win, path)

    # ------------------------------------------------------------------ 疑似换条码
    def _sel_lines(self):
        rows = sorted({i.row() for i in self.t.selectionModel().selectedRows()}) if self.t.selectionModel() else []
        return [x for x in (self._cell_line(r) for r in rows) if x is not None]

    def _sel_changed(self):
        xs = self._sel_lines() if self.cur else []
        sw = any(x.get("swap") for x in xs)
        self.b_same.setVisible(sw)
        self.b_notsame.setVisible(sw)
        self.b_unlink.setVisible(any(x.get("swap_in") for x in xs))

    def _swap(self, yes):
        import commands as C
        xs = [x for x in self._sel_lines() if x.get("swap")]
        if not xs:
            self.win.show_toast(tr("先在表格里选中标着「疑似换条码」的商品"))
            return
        if yes:
            msg = "\n".join(f"· {x['desc']}  →  {x['swap']['desc']}" for x in xs[:10])
            if QMessageBox.question(self.win, tr("是同一商品"), tr(
                    "确认到的就是订的商品（换了条码）？按原商品照分货单分，以后的单子这个新条码也这样认（同事电脑也这样认，"
                    "不改数据库；新条码要在管理系统里关联，可以「导出要关联的新条码」）：\n{0}", msg)) != QMessageBox.Yes:
                return
        try:
            for x in xs:
                C.bms_split_link(self.settings, self.cur, x["key"], yes, actor=self._me(), notes=self.notes)
        except Exception as e:
            QMessageBox.warning(self.win, tr("BMS 分货"), str(e))
            return
        self._rebuild_cur()
        self.win.show_toast(tr("已记下 {0} 个：是同一商品", len(xs)) if yes else tr("已记下 {0} 个：不是同一商品", len(xs)))

    def _unlink(self):
        import commands as C
        xs = [x for x in self._sel_lines() if x.get("swap_in")]
        if not xs:
            return
        for x in xs:
            C.bms_split_unlink(self.settings, self.cur, x["key"], actor=self._me(), notes=self.notes)
        self._rebuild_cur()
        self.win.show_toast(tr("已取消 {0} 个商品的换条码关联", len(xs)))

    def _set_stores(self):
        """指定这张 BMS 单是哪几家店凑的（用户 12-05：过渡期遗留单，程序认不出来，例如 GLOBO 是 FI / SM / SC 凑的）"""
        import commands as C
        t = self.cur
        if not t:
            return
        dlg = StoresDialog(self.win, t)
        if dlg.exec() != QDialog.Accepted:
            return
        old = list(t["order"].get("stores_set") or [])
        new = dlg.chosen

        def apply(stores, toast=True):
            k = next((i for i, x in enumerate(self.tasks) if x["id"] == t["id"]), None)
            if k is None or not self.res:
                return
            cur = self.tasks[k]
            C.bms_split_set_stores(self.settings, cur, stores, actor=self._me(), notes=self.notes)
            cur["order"]["stores_set"] = list(stores or [])
            n = B.rebuild(cur, self.res.get("ctx") or {}, self.edits, self._links())
            self.tasks[k] = n
            if self.cur and self.cur["id"] == n["id"]:
                self.cur = n
                self._sel_changed()
            self._after_change() if self.cur else (self._paint_kpis(), self.ctl_t.render())
            if toast:
                txt = " · ".join(B.STORE_SHORT[s] for s in n["stores"])
                self.win.show_toast(tr("{0}：按 {1} 重新分货了", n["order"]["supplier"], txt),
                                    ms=6000, action=(tr("撤销"), lambda: apply(old, False)))
        apply(new)

    def _rebuild_cur(self):
        """改了换条码确认以后只重算这一张（不重读数据库）"""
        if not self.cur or not self.res:
            return
        t = B.rebuild(self.cur, self.res.get("ctx") or {}, self.edits, self._links())
        k = next(i for i, x in enumerate(self.tasks) if x["id"] == self.cur["id"])
        self.tasks[k] = t
        self.cur = t
        self._after_change()
        self._sel_changed()

    def _export_links(self):
        from erp_widgets import open_file
        import commands as C
        if not self._links()["yes"]:
            self.win.show_toast(tr("还没有确认过「是同一商品」的换条码"))
            return
        cfg = self.settings.setdefault("bms_split", {})
        d = cfg.get("export_dir") or os.path.expanduser("~")
        path, _f = QFileDialog.getSaveFileName(self.win, tr("导出要关联的新条码"),
                                               os.path.join(d, f"Nuovi_EAN_BMS_{date.today():%d%m}.xlsx"), "Excel (*.xlsx)")
        if not path:
            return
        try:
            n = C.bms_split_export_links(self.settings, path, actor=self._me(), notes=self.notes)
        except Exception as e:
            QMessageBox.warning(self.win, tr("导出要关联的新条码"), str(e))
            return
        self.win.log(tr("BMS 分货：导出要关联的新条码 {0} 条 → {1}", n, os.path.basename(path)))
        open_file(self.win, path)

    # ------------------------------------------------------------------ 手动分货 / 换分货单
    def _pick_file(self, title, key):
        cfg = self.settings.setdefault("bms_split", {})
        path, _f = QFileDialog.getOpenFileName(self.win, title, cfg.get(key) or os.path.expanduser("~"),
                                               "Excel (*.xlsx *.xlsm)")
        if path:
            cfg[key] = os.path.dirname(path)
        return path

    def _manual(self):
        dlg = ManualDialog(self.win, self)
        if dlg.exec() != QDialog.Accepted:
            return
        self.win.log(tr("BMS 分货：手动分货 {0}", dlg.result_id))
        self._pending_pick = dlg.result_id
        self.refresh()

    def _change_plan(self):
        from erp_widgets import BusyDialog
        import commands as C
        t = self.cur
        if not t:
            return
        path = self._pick_file(tr("选这张单的分货单（订单文件）"), "plan_dir")
        if not path:
            return
        _pl, err = BusyDialog.run(self.win, tr("更换分货单"), tr("正在读分货单"),
                                  lambda: C.bms_split_set_plan(self.settings, t, path, actor=self._me(), notes=self.notes))
        if err:
            QMessageBox.warning(self.win, tr("更换分货单"), str(err))
            return
        self._pending_pick = t["id"]
        self.refresh()

    def _auto_plan(self):
        import commands as C
        t = self.cur
        if t:
            C.bms_split_set_plan(self.settings, t, None, actor=self._me(), notes=self.notes)
            self._pending_pick = t["id"]
            self.refresh()

    def _remove_manual(self):
        import commands as C
        t = self.cur
        if not t or not t["order"].get("manual"):
            return
        if QMessageBox.question(self.win, tr("删除这张手动分货"), tr(
                "删除 {0} 这张手动分货？（入库记录和分货单文件不动）", t["order"]["supplier"])) \
                != QMessageBox.Yes:
            return
        C.bms_split_manual_remove(self.settings, t["id"], actor=self._me(), notes=self.notes)
        self.refresh()

    def _show_unmatched(self):
        if not self.res:
            return
        UnmatchedDialog(self.win, self.ui, self.res["unmatched"]).exec()

    def restyle(self):
        if self.page is not None:
            self.ctl_t.render()
            self.ctl.render()
            if self.cur:
                self._paint_head()


class ItoDialog(QDialog):
    """选几家店生成 ITO 清单：齐了、还没生成的默认勾上"""

    def __init__(self, win, task, prog):
        super().__init__(win)
        from PySide6.QtWidgets import QCheckBox, QPushButton
        from erp_widgets import fit_to_screen
        self.setWindowTitle(tr("生成 ITO 清单"))
        self.stores = []
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(8)
        h = QLabel(tr("{0} · 选门店", task["order"]["supplier"]) + " ⓘ")
        h.setObjectName("Section")
        h.setToolTip(tr("一店一个 Excel（门店调货导出 DDT 同一个格式，库存是 BMS 的），放在同步文件夹「Distribuzione BMS (programma)\\DDT」，"
                        "导入 ITO 做 DDT。写好后逐行和程序的分配核对，对不上就不留文件"))
        v.addWidget(h)
        self.boxes = {}
        for s, p in prog.items():
            if not p["pieces"]:
                continue
            state = tr("DDT 已生成") if p["ddt"] else tr("齐了") if p["ready"] else tr("还差 {0} 个商品", p["todo"])
            cb = QCheckBox(f"{B.STORE_NAMES[s]} · {tr('{0} 个商品 · {1:,} 件', p['products'], p['pieces'])} · {state}")
            cb.setChecked(bool(p["ready"]) and not p["ddt"])
            self.boxes[s] = cb
            v.addWidget(cb)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton(tr("取消"))
        cancel.clicked.connect(self.reject)
        ok = QPushButton(tr("生成清单"))
        ok.setObjectName("Primary")
        ok.clicked.connect(self._go)
        row.addWidget(cancel)
        row.addWidget(ok)
        v.addLayout(row)
        fit_to_screen(self)

    def _go(self):
        self.stores = [s for s, cb in self.boxes.items() if cb.isChecked()]
        self.accept()


class UnmatchedDialog(QDialog):
    """BMS 入库了、找不到订单文件的入库单（订单跟踪里没记 / 订单文件不在 06 文件夹 / 供应商换得太多）"""

    def __init__(self, win, ui, arrivals):
        super().__init__(win)
        from erp_widgets import fit_to_screen, TableSortFilter
        from page_kit import button
        self.setObjectName("Dialog")
        self.setWindowTitle(tr("对不上订单的入库单"))
        self.rows = arrivals
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)
        tip = QLabel(tr("这些入库单找不到对应的订单文件，分货要你自己定。把订单文件放进 06 文件夹（或在订单跟踪里登记）后点「刷新」"))
        tip.setObjectName("Faint")
        tip.setWordWrap(True)
        v.addWidget(tip)
        heads = [tr("入库"), tr("供应商"), tr("发票"), tr("商品数"), tr("件数")]
        self.t = ui.make_table(heads, numeric_cols=(3, 4))
        self.t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        for c, wd in enumerate((70, 260, 140, 70, 80)):
            self.t.setColumnWidth(c, wd)
        self.ctl = TableSortFilter(self.t, lambda: len(self.rows), self._text, self._fill, key=self._key)
        v.addWidget(self.t, 1)
        h = QHBoxLayout()
        h.addStretch()
        h.addWidget(button(tr("关闭"), self.accept))
        v.addLayout(h)
        self.resize(680, 520)
        fit_to_screen(self)
        self.ctl.render()

    def _text(self, i, c):
        a = self.rows[i]
        return [f"{a['date']:%d/%m}" if a.get("date") else "", a.get("supplier") or "", a.get("invoice") or "",
                str(len(a["lines"])), f"{sum(x['qty'] for x in a['lines']):,}"][c]

    def _key(self, i, c):
        a = self.rows[i]
        if c == 0:
            return (a.get("date") or date.min).toordinal()
        if c == 3:
            return len(a["lines"])
        if c == 4:
            return sum(x["qty"] for x in a["lines"])
        return None

    def _fill(self, i, k):
        from main import table_set_row
        table_set_row(self.t, k, [self._text(i, c) for c in range(5)])


class StoresDialog(QDialog):
    """勾选凑这张 BMS 单的门店（短标签 + 勾选框，说明放鼠标提示）"""

    def __init__(self, win, task):
        super().__init__(win)
        from erp_widgets import fit_to_screen
        from page_kit import button
        from PySide6.QtWidgets import QCheckBox
        self.setObjectName("Dialog")
        self.setWindowTitle(tr("凑单门店") + " · " + task["order"]["supplier"])
        self.chosen = None
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)
        lab = QLabel(tr("哪几家店凑的这张 BMS 单") + "  ⓘ")
        lab.setObjectName("Section")
        lab.setToolTip(tr("只按勾上的店的分货单分；没勾的店订的商品不算这张单的（到了就算订单外商品）。"
                          "同事电脑也一样，可以恢复成程序自己认的"))
        v.addWidget(lab)
        guess = task.get("stores_guess") or []
        cur = guess or task.get("stores") or []
        planned = {}
        for x in task["lines"]:
            for s, n in x["planned"].items():
                planned[s] = planned.get(s, 0) + n
        self.boxes = {}
        for s in B.STORES:
            cb = QCheckBox(f"{B.STORE_SHORT[s]}  {B.STORE_NAMES[s]}")
            cb.setChecked(s in cur)
            if s in planned:
                cb.setToolTip(tr("分货单上这家店 {0} 件", planned[s]))
            cb.toggled.connect(self._changed)
            self.boxes[s] = cb
            v.addWidget(cb)
        if guess:
            g = QLabel(tr("已按到货推测勾好") + "  ⓘ")
            g.setObjectName("Faint")
            g.setToolTip(tr("只订给某一家店的商品，这次一件都没到 / 到得很少的店不勾"))
            v.addWidget(g)
        h = QHBoxLayout()
        b_auto = button(tr("恢复程序认的"), self._auto, tip=tr("去掉手动指定，回到订单跟踪写的 / 分货单上的门店"))
        b_auto.setEnabled(bool(task["order"].get("stores_set")))
        h.addWidget(b_auto)
        h.addStretch()
        h.addWidget(button(tr("取消"), self.reject))
        self.b_ok = button(tr("重新分货"), self._go, primary=True)
        h.addWidget(self.b_ok)
        v.addLayout(h)
        self._changed()
        fit_to_screen(self)

    def _changed(self, *_a):
        self.b_ok.setEnabled(any(cb.isChecked() for cb in self.boxes.values()))

    def _auto(self):
        self.chosen = []
        self.accept()

    def _go(self):
        self.chosen = [s for s, cb in self.boxes.items() if cb.isChecked()]
        self.accept()


class ManualDialog(QDialog):
    """手动分货：入库记录文件 + 分货单 + 供应商名 → 先读一遍两个文件，读得到才记下来"""

    def __init__(self, win, page):
        super().__init__(win)
        from erp_widgets import fit_to_screen
        from page_kit import button
        from PySide6.QtWidgets import QGridLayout
        self.setObjectName("Dialog")
        self.setWindowTitle(tr("手动分货"))
        self.page, self.result_id = page, None
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(12)
        g = QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(10)
        self.e_rc, self.e_plan, self.e_sup = QLineEdit(), QLineEdit(), QLineEdit()
        for e in (self.e_rc, self.e_plan):
            e.setReadOnly(True)
            e.setMinimumWidth(360)
        rows = [(tr("入库记录") + "  ⓘ", self.e_rc, tr("管理系统导出的入库记录（CARICO）：要有「商品编号」或「商品条码」，和「数量」；"
                                                    "商家编码、商品名称、入货价格有就一起读"), "rc"),
                (tr("分货单") + "  ⓘ", self.e_plan, tr("这批货的订单文件：门店页 FOIANO / MARLIA…、GRIGLIA PER TUTTI PDV，"
                                                   "或门店名做列名的表都能读"), "plan"),
                (tr("供应商"), self.e_sup, tr("显示在左边列表里的名字；默认按入库记录的文件名猜"), None)]
        for r, (lab, e, tip, key) in enumerate(rows):
            l = QLabel(lab)
            l.setToolTip(tip)
            e.setToolTip(tip)
            g.addWidget(l, r, 0)
            g.addWidget(e, r, 1)
            if key:
                g.addWidget(button(tr("选择文件"), lambda k=key: self._pick(k)), r, 2)
        v.addLayout(g)
        h = QHBoxLayout()
        h.addStretch()
        h.addWidget(button(tr("取消"), self.reject))
        self.b_ok = button(tr("开始分货"), self._go, primary=True)
        self.b_ok.setEnabled(False)
        h.addWidget(self.b_ok)
        v.addLayout(h)
        fit_to_screen(self)

    def _pick(self, key):
        if key == "rc":
            p = self.page._pick_file(tr("选入库记录文件"), "receipt_dir")
            if p:
                self.e_rc.setText(p)
                if not self.e_sup.text().strip():
                    self.e_sup.setText(B.receipt_supplier(p))
        else:
            p = self.page._pick_file(tr("选分货单（订单文件）"), "plan_dir")
            if p:
                self.e_plan.setText(p)
        self.b_ok.setEnabled(bool(self.e_rc.text() and self.e_plan.text()))

    def _go(self):
        from erp_widgets import BusyDialog
        import commands as C
        rc, pl, sup = self.e_rc.text(), self.e_plan.text(), self.e_sup.text().strip()
        tid, err = BusyDialog.run(self, tr("手动分货"), tr("正在读入库记录和分货单"),
                                  lambda: C.bms_split_manual_add(self.page.settings, rc, pl, sup, actor=self.page._me(), notes=self.page.notes))
        if err:
            QMessageBox.warning(self, tr("手动分货"), str(err))
            return
        self.result_id = tid
        self.accept()
