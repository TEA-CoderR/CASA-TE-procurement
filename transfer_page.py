"""
「调货」页（2026-12-08 用户：「调货我们桌面端可以单独弄个入口放在分析下面数据上面，这个界面你帮我好好设计一下，
然后要可以手动上传调货单，可以选择出货门店和入货门店之类的，因为有时候会有一些手动调货」）

  TransferPage          页头（新建调货单）+ 四张指标卡（待审批 / 待拣货 / 在路上 / 要处理）+ 调货单列表和明细
                        （store_transfer_dialog.TransferBoard：批准、取消、关单、导出 DDT（ITO）、和门店同步、撤销）
  ManualTransferDialog  新建手动调货单：选调出 / 调入门店 → 上传调货单（Excel / CSV）或一个个加商品 → 预览（图片、
                        库存、货值、要核对的）→ 建立（默认直接待拣货，发到调出店扫码枪）。业务：transfer_import + commands
"""
import os
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QMessageBox, QFileDialog, QWidget,
                               QComboBox, QLineEdit, QSpinBox, QCheckBox, QAbstractItemView)

from i18n import tr
import commands as C
import transfer_flow as TF
import transfer_import as TI


def T(k):
    import theme
    return theme.T(k)


def _n(v):
    if v is None:
        return ""
    return f"{int(v):,}" if float(v) == int(v) else f"{v:,.1f}"


STORE_IDS = (0, 1, 2, 3, 4, 5)


class TransferPage:
    def __init__(self, win, settings, ui):
        self.win, self.settings, self.ui = win, settings, ui
        self.board = None
        self.root = None
        self._synced = None
        self._synced_at = None

    # ------------------------------------------------------------------ 界面
    def build(self):
        from page_kit import Hero, Stat, kpi_row, button
        from store_transfer_dialog import flow_tip
        w = QWidget()
        self.root = w
        lay = QVBoxLayout(w)
        lay.setContentsMargins(28, 22, 28, 24)
        lay.setSpacing(16)
        self.hero = Hero(tr("门店调货"), "", tip=flow_tip())
        self.b_new = self.hero.add(button(tr("新建调货单"), self.new_manual, primary=True,
                                          tip=tr("手动调货：选调出 / 调入门店，上传调货单（Excel / CSV）或者一个个加商品")))
        lay.addWidget(self.hero)
        self.s_draft = Stat(tr("待审批"), "rules", "warn", tip=tr("SELL OUT 调货建议生成的草稿，批准了才发到门店"))
        self.s_pick = Stat(tr("待拣货"), "box", "accent", tip=tr("已经发到调出店扫码枪「Da preparare」，等门店拣货"))
        self.s_way = Stat(tr("在路上"), "truck", "accent", tip=tr("门店拣好了 / ITO 里开了 DDT，等调入店收货"))
        self.s_todo = Stat(tr("要处理"), "bell", "err", tip=tr("超时没动的、收到的和 DDT 对不上的"))
        lay.addLayout(kpi_row(self.s_draft, self.s_pick, self.s_way, self.s_todo))
        try:
            from store_transfer_dialog import TransferBoard
            self.board = TransferBoard(w, self.ui, self.settings, title=False, auto_sync=False)
        except Exception as e:                     # noqa: BLE001  还没设置订单跟踪文件夹
            self.board = None
            box = QLabel(tr("调货单记不了：{0}", e))
            box.setObjectName("Muted")
            box.setWordWrap(True)
            box.setAlignment(Qt.AlignCenter)
            lay.addWidget(box, 1)
            self.b_new.setEnabled(False)
            self._paint()
            return w
        from page_kit import Card
        card = Card(margins=(18, 14, 18, 14))
        card.v.addWidget(self.board, 1)
        lay.addWidget(card, 1)
        self.board.reloaded.connect(self._paint)
        self._paint()
        return w

    def _paint(self):
        if not self.board:
            for s in (self.s_draft, self.s_pick, self.s_way, self.s_todo):
                s.set("—")
            return
        today = self.board.today
        trs = self.board.book.all()
        by = {}
        for t in trs:
            by[TF.status(t)] = by.get(TF.status(t), 0) + 1
        late = sum(1 for t in trs if TF.status(t) in ("approved", "picked", "shipped") and TF.overdue(t, today))
        todo = TF.todo_count(self.board.book, today)
        self.s_draft.set(by.get("draft", 0), sub=tr("批准了才发到门店") if by.get("draft") else tr("没有要批准的"))
        self.s_pick.set(by.get("approved", 0), sub=tr("调出店扫码枪上拣货"))
        self.s_way.set(by.get("picked", 0) + by.get("shipped", 0),
                       sub=tr("已拣好 {0} · 在路上 {1}", by.get("picked", 0), by.get("shipped", 0)))
        self.s_todo.set(todo, color=T("err") if todo else None,
                        sub=(tr("超时 {0} · 有差异 {1}", late, by.get("diff", 0)) if todo else tr("都正常")))
        n_open = sum(v for k, v in by.items() if k not in ("closed", "cancelled"))
        last = (self.board.cfg.get("synced_at") or "")
        self.hero.set_sub(tr("{0} 张没走完", n_open) + (tr(" · 上次和门店同步 {0}", self._synced or last) if (self._synced or last) else ""))
        self.win.set_badge("transfers", todo or "")

    def restyle(self):
        for s in (self.s_draft, self.s_pick, self.s_way, self.s_todo):
            s.restyle()
        if self.board:
            self.board.ctl.render()
            self.board.lctl.render()
        self._paint()

    def shown(self):
        """切到这一页：十分钟内没同步过就和门店同步一次（取回拣货 / 收货）"""
        if not self.board:
            return
        if self._synced and (datetime.now() - self._synced_at).total_seconds() < 600:
            self.board.reload()
            return
        QTimer.singleShot(150, self._auto_sync)

    def _auto_sync(self):
        self.board.sync(quiet=True)
        self._synced_at = datetime.now()
        self._synced = self._synced_at.strftime("%H:%M")
        self._paint()

    def focus(self, ids=None, undo=None, what=None):
        """别的页面（SELL OUT 调货建议）生成了草稿：切过来选中那几张，可以撤销"""
        if not self.board:
            return
        if undo:
            self.board.show_undo(undo, what or tr("生成了 {0} 张草稿", len(undo)), ids)
        else:
            self.board.reload(ids)

    # ------------------------------------------------------------------ 新建
    def new_manual(self):
        if not self.board:
            return
        d = ManualTransferDialog(self.win, self.ui, self.settings, self.board.book)
        if d.exec() and d.created:
            ids, undo, approve = d.created
            what = tr("新建了 {0} 张手动调货单", len(ids)) + (tr("（待拣货）") if approve else tr("（草稿）"))
            self.board.show_undo(undo, what, ids)
            if approve:
                self.board.sync(quiet=True)            # 马上发到调出店扫码枪
            self.win.show_toast("✓ " + what)


class ManualTransferDialog(QDialog):
    COLS = ["品名", "Cod.Art.", "EAN", "调出 → 调入", "件数", "调出店库存", "调入店库存", "件价 €", "货值 €", "要核对"]
    NUM = (4, 5, 6, 7, 8)

    def __init__(self, parent, ui, settings, book):
        super().__init__(parent)
        self.ui, self.settings, self.book = ui, settings, book
        self.cfg = TF.cfg(settings)
        self.rows, self.info, self.res, self.file, self.db_error = [], None, None, None, None
        self.created = None
        self.view = "all"
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
        self.setWindowTitle(tr("新建调货单"))
        self.resize(1180, 720)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(12)
        title = QLabel(tr("新建调货单") + "  ⓘ")
        title.setObjectName("PageTitle")
        title.setStyleSheet("font-size:18px;")
        title.setToolTip(tr(
            "手动调货：先选调出、调入门店，再上传调货单或者一个个加商品。\n"
            "调货单：Excel（.xlsx / .xls）或 CSV，要有一列件数（件数 / 数量 / Pezzi / Qta）和一列 EAN 或编号（Cod.Art.）；\n"
            "写了调出 / 调入门店（调出门店 / 调入门店 / Da / A）的行按表格里的门店，没写的用上面选的。\n"
            "程序导出的调货单、SELL OUT 调货建议的 Excel 都可以直接上传。\n"
            "建立以后默认直接「待拣货」：同步后调出店扫码枪「Da preparare」里看得到；调入店订货把这些件数算在途。"))
        lay.addWidget(title)

        # ---- 门店 ----
        top = QHBoxLayout()
        top.setSpacing(8)
        self.c_from, self.c_to = self._store_box(), self._store_box()
        last = self.cfg.get("manual_last") or {}
        self._set_store(self.c_from, last.get("frm"))
        self._set_store(self.c_to, last.get("to"))
        top.addWidget(QLabel(tr("调出门店")))
        top.addWidget(self.c_from)
        sw = QPushButton("⇄")
        sw.setFixedWidth(40)
        sw.setToolTip(tr("调出、调入门店对换"))
        sw.clicked.connect(self._swap)
        top.addWidget(sw)
        top.addWidget(QLabel(tr("调入门店")))
        top.addWidget(self.c_to)
        top.addSpacing(16)
        top.addWidget(QLabel(tr("备注")))
        self.note = QLineEdit()
        self.note.setPlaceholderText(tr("例如：促销补货"))
        self.note.setMaxLength(120)
        top.addWidget(self.note, 1)
        lay.addLayout(top)
        self.c_from.currentIndexChanged.connect(self._stores_changed)
        self.c_to.currentIndexChanged.connect(self._stores_changed)

        # ---- 商品来源：上传 / 一个个加 ----
        src = QHBoxLayout()
        src.setSpacing(8)
        self.b_file = QPushButton(tr("上传调货单"))
        self.b_file.setToolTip(tr("Excel 或 CSV：一列件数 + 一列 EAN 或编号"))
        self.b_file.clicked.connect(self.pick_file)
        src.addWidget(self.b_file)
        self.file_l = QLabel("")
        self.file_l.setObjectName("Muted")
        src.addWidget(self.file_l)
        src.addStretch()
        self.e_code = QLineEdit()
        self.e_code.setPlaceholderText(tr("EAN 或编号"))
        self.e_code.setFixedWidth(180)
        self.e_code.returnPressed.connect(self.add_item)
        src.addWidget(self.e_code)
        self.e_qty = QSpinBox()
        self.e_qty.setRange(1, TF.MAX_LINE_QTY)
        self.e_qty.setValue(1)
        self.e_qty.setSuffix(tr(" 件"))
        self.e_qty.setFixedWidth(96)
        src.addWidget(self.e_qty)
        b_add = QPushButton(tr("添加商品"))
        b_add.setToolTip(tr("在数据库里按 EAN / 编号找到这个商品，加进下面的表"))
        b_add.clicked.connect(self.add_item)
        src.addWidget(b_add)
        lay.addLayout(src)

        # ---- 预览 ----
        from page_kit import Seg
        fb = QHBoxLayout()
        self.seg = Seg([("all", tr("全部")), ("review", tr("要核对")), ("block", tr("不调"))], "all",
                       tip=tr("要核对：调出店库存不够、货值大、表格里重复；不调：找不到商品、件数不对、门店不对"))
        self.seg.changed.connect(self._view)
        fb.addWidget(self.seg)
        fb.addStretch()
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        fb.addWidget(self.count)
        lay.addLayout(fb)
        from erp_widgets import TableSortFilter, StepperDelegate
        self.table = ui.make_table([tr(c) for c in self.COLS], stretch_col=9, numeric_cols=self.NUM)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        import product_images as PI
        PI.add_thumbs(self.table, 0, 2, settings)
        self.shown = []
        self.ctl = TableSortFilter(self.table, lambda: len(self.shown), self._text, self._fill, key=self._key, numeric=self.NUM)
        self.ctl.remember(self.cfg, "manual", lambda: self._save())
        StepperDelegate.install(self.table, 4, on_step=self._step)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.table.itemChanged.connect(self._typed)
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("显示 {0} / {1} 个商品", n, tot)))
        lay.addWidget(self.table, 1)
        self.empty = QLabel(tr("先选门店，再上传调货单（也可以把文件拖进来）或者在右上角一个个加商品"))
        self.empty.setObjectName("Muted")
        self.empty.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.empty, 1)
        self.setAcceptDrops(True)                   # 调货单文件可以直接拖进来

        # ---- 底下：合计 + 建立 ----
        bb = QHBoxLayout()
        self.sum_l = QLabel("")
        self.sum_l.setTextFormat(Qt.RichText)
        bb.addWidget(self.sum_l, 1)
        self.approve = QCheckBox(tr("直接发到门店") + " ⓘ")
        self.approve.setChecked(self.cfg.get("manual_approve", True) is not False)
        self.approve.setToolTip(tr("勾上：建好就是「待拣货」，同步后调出店扫码枪上看得到；不勾：建成草稿，在调货页再批准"))
        bb.addWidget(self.approve)
        ca = QPushButton(tr("取消"))
        ca.clicked.connect(self.reject)
        bb.addWidget(ca)
        from erp_widgets import CountButton
        self.b_ok = CountButton(tr("建立调货单"), 0)
        self.b_ok.setObjectName("Primary")
        self.b_ok.clicked.connect(self.create)
        bb.addWidget(self.b_ok)
        lay.addLayout(bb)
        from erp_widgets import fit_to_screen
        fit_to_screen(self)
        self._rebuild()

    # ------------------------------------------------------------------ 门店
    def _store_box(self):
        b = QComboBox()
        b.addItem(tr("选择门店"), None)
        for s in STORE_IDS:
            b.addItem(TF.store_name(s), s)
        b.setMinimumWidth(140)
        return b

    @staticmethod
    def _set_store(box, sid):
        i = box.findData(sid) if sid is not None else 0
        box.setCurrentIndex(max(0, i))

    def stores(self):
        return self.c_from.currentData(), self.c_to.currentData()

    def _swap(self):
        f, t = self.stores()
        self.c_from.blockSignals(True)
        self.c_to.blockSignals(True)
        self._set_store(self.c_from, t)
        self._set_store(self.c_to, f)
        self.c_from.blockSignals(False)
        self.c_to.blockSignals(False)
        self._stores_changed()

    def _stores_changed(self):
        self._rebuild()                             # 查数据库时各店库存都查了：换门店不用再查

    # ------------------------------------------------------------------ 数据
    def _save(self):
        import settings as ST
        ST.save_settings(self.settings)

    def _rebuild(self):
        f, t = self.stores()
        self.res = TI.build(self.rows, f, t, self.info)
        self.rows = TI.editable_rows(self.res["lines"])      # 和预览行一一对应（改件数用）
        lines = self.res["lines"]
        n_rev = sum(1 for x in lines if x["review"] and not x["block"])
        n_blk = sum(1 for x in lines if x["block"])
        self.seg.set_text("review", tr("要核对") + (f"  {n_rev}" if n_rev else ""))
        self.seg.set_text("block", tr("不调") + (f"  {n_blk}" if n_blk else ""))
        self.shown = [x for x in lines if self.view == "all" or (self.view == "block" and x["block"])
                      or (self.view == "review" and x["review"] and not x["block"])]
        self.table.blockSignals(True)
        self.ctl.render()
        self.table.blockSignals(False)
        self.table.setVisible(bool(lines))
        self.empty.setVisible(not lines)
        self.seg.setVisible(bool(lines))
        self.count.setVisible(bool(lines))
        sh = self.res["sheets"]
        pcs = sum(x["qty"] for s in sh for x in s["lines"])
        items = sum(len(s["lines"]) for s in sh)
        bits = [tr("{0} 张调货单 · {1} 个商品 · {2} 件 · € {3}", len(sh), items, f"{pcs:,}", f"{self.res['value']:,.2f}")] if sh else []
        if n_rev:
            bits.append(f"<span style='color:{T('warn')}'>" + tr("{0} 个要核对", n_rev) + "</span>")
        if n_blk:
            bits.append(f"<span style='color:{T('err')}'>" + tr("{0} 个不调", n_blk) + "</span>")
        if self.db_error:
            bits.append(f"<span style='color:{T('warn')}'>" + tr("数据库没连上，商品资料没核对") + "</span>")
        self.sum_l.setText(" · ".join(bits))
        self.sum_l.setToolTip(str(self.db_error or ""))
        self.b_ok.set_count(len(sh) or None)
        self.b_ok.setEnabled(bool(sh))

    def _view(self, k):
        self.view = k
        self._rebuild()

    # ---- 上传 ----
    EXTS = (".xlsx", ".xlsm", ".xls", ".csv")

    def dragEnterEvent(self, e):
        if any(u.toLocalFile().lower().endswith(self.EXTS) for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.toLocalFile().lower().endswith(self.EXTS):
                self.load_file(u.toLocalFile())
                return

    def pick_file(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("上传调货单"), self.cfg.get("manual_dir") or "",
                                              tr("调货单 (*.xlsx *.xlsm *.xls *.csv)"))
        if path:
            self.load_file(path)

    def load_file(self, path):
        self.cfg["manual_dir"] = os.path.dirname(path)
        f, t = self.stores()
        from erp_widgets import BusyDialog
        res, err = BusyDialog.run(self, tr("上传调货单"), tr("正在读调货单、在数据库里核对商品"),
                                  lambda: C.transfers_read_sheet(self.settings, path, f, t))
        if err:
            QMessageBox.warning(self, tr("上传调货单"), tr("读不了这个文件：{0}", err))
            return
        if not res["lines"]:
            QMessageBox.information(self, tr("上传调货单"), tr("文件里没有能读的行（要有件数和 EAN / 编号）"))
            return
        self.file, self.db_error = path, res.get("db_error")
        self.info = self._merge_info(self.info, res.get("info")) if res.get("info") else self.info
        self.rows = self.rows + TI.editable_rows(res["lines"])
        name = os.path.basename(path)
        self.file_l.setText(name + (tr(" · 按表格里写的门店") if res.get("has_stores") else ""))
        self.file_l.setToolTip(path)
        self._rebuild()

    @staticmethod
    def _merge_info(a, b):
        if not a:
            return b
        if not b:
            return a
        return {"by_ean": dict(a["by_ean"], **b["by_ean"]), "by_code": dict(a["by_code"], **b["by_code"])}

    # ---- 一个个加 ----
    def add_item(self):
        raw = self.e_code.text().strip()
        if not raw:
            self.e_code.setFocus()
            return
        ean, code = TI._ean(raw), TI._code(raw)
        row = {"ean": ean if len(ean) >= 8 else "", "code": code if len(ean) < 8 else "", "name": "", "qty": self.e_qty.value()}
        from erp_widgets import BusyDialog
        info, err = BusyDialog.run(self, tr("添加商品"), tr("正在数据库里找这个商品"),
                                   lambda: C.transfers_lookup(self.settings, [row]))
        if err:
            self.db_error = str(err)
        else:
            self.info = self._merge_info(self.info, info) or info
        self.rows.append(row)
        self.e_code.clear()
        self.e_qty.setValue(1)
        self._rebuild()
        self.e_code.setFocus()

    # ------------------------------------------------------------------ 表格
    def _text(self, i, c):
        x = self.shown[i]
        pair = f"{TF.store_name(x['frm']) if x['frm'] is not None else '?'} → {TF.store_name(x['to']) if x['to'] is not None else '?'}"
        why = "；".join(x["block"] or x["review"])
        return [x["name"] or tr("（不认识的商品）"), x["code"], x["ean"], pair, _n(x["qty"]), _n(x["stock_from"]),
                _n(x["stock_to"]), f"{x['price']:,.2f}" if x["price"] else "", f"{x['value']:,.2f}" if x["value"] else "",
                (tr("不调：") + why) if x["block"] else why][c]

    def _key(self, i, c):
        x = self.shown[i]
        return {4: x["qty"], 5: x["stock_from"] or 0, 6: x["stock_to"] or 0, 7: x["price"] or 0, 8: x["value"]}.get(c)

    def _fill(self, i, k):
        x = self.shown[i]
        self.ui.table_set_row(self.table, k, [self._text(i, c) for c in range(len(self.COLS))])
        for c in range(len(self.COLS)):
            it = self.table.item(k, c)
            fl = it.flags() & ~Qt.ItemIsEditable
            if c == 4 and (x["found"] or not self.info):    # 数据库里没有的商品改件数也调不了
                fl |= Qt.ItemIsEditable
            it.setFlags(fl)
        self.table.item(k, 0).setData(Qt.UserRole, x["i"])
        why = x["block"] or x["review"]
        if why:
            it = self.table.item(k, 9)
            it.setToolTip("\n".join(why))
            it.setForeground(QColor(T("err" if x["block"] else "warn")))
        if x["block"]:
            for c in (0, 1, 2, 3, 5, 6, 7, 8):
                self.table.item(k, c).setForeground(QColor(T("faint")))
        if x["review"] and any("库存" in r for r in x["review"]):
            self.table.item(k, 5).setForeground(QColor(T("warn")))
        if x["value"] >= TI.BIG_LINE_EUR:
            self.table.item(k, 8).setForeground(QColor(T("err")))
        if x["rows"]:
            self.table.item(k, 0).setToolTip(tr("调货单第 {0} 行", "、".join(str(r) for r in x["rows"][:6])))

    # ---- 改件数（等编辑框关了再改，见 CLAUDE.md）----
    def _step(self, item, v):
        i = self.table.item(item.row(), 0).data(Qt.UserRole)
        QTimer.singleShot(0, lambda: self._set_qty(i, v))

    def _typed(self, item):
        if item.column() != 4:
            return
        i = self.table.item(item.row(), 0).data(Qt.UserRole)
        try:
            v = int(float(str(item.text()).replace(",", "").strip() or 0))
        except ValueError:
            v = None
        QTimer.singleShot(0, lambda: self._set_qty(i, v))

    def _set_qty(self, i, v):
        if i is None or i >= len(self.rows):
            return
        if v is None or v < 0:
            self._rebuild()
            return
        self.rows[i]["qty"] = min(int(v), TF.MAX_LINE_QTY + 1)
        self.rows[i].pop("qty_bad", None)
        self._rebuild()

    # ------------------------------------------------------------------ 建立
    def create(self):
        sh = self.res["sheets"] if self.res else []
        if not sh:
            return
        approve = self.approve.isChecked()
        lines = self.res["lines"]
        n_rev = sum(1 for x in lines if x["review"] and not x["block"])
        n_blk = sum(1 for x in lines if x["block"])
        txt = "\n".join(tr("· {0} → {1}：{2} 个商品，{3} 件，€ {4}", TF.store_name(s["frm"]), TF.store_name(s["to"]),
                           len(s["lines"]), f"{sum(x['qty'] for x in s['lines']):,}", f"{s['value']:,.2f}") for s in sh[:12])
        more = []
        if n_rev:
            more.append(tr("⚠ {0} 个商品要核对（调出店库存不够 / 货值大 / 表格里重复），确认看过了再建。", n_rev))
        if n_blk:
            more.append(tr("{0} 个商品不调（找不到商品 / 件数不对 / 门店不对）。", n_blk))
        if self.db_error:
            more.append(tr("⚠ 数据库没连上：商品资料、库存都没核对。"))
        frm_no = sorted({s["frm"] for s in sh} & set(TF.no_out(self.settings)))
        if frm_no:
            more.append(tr("⚠ {0} 在门店设置里是「不调出」的门店。", "、".join(TF.store_name(s) for s in frm_no)))
        where = (tr("建好就是「待拣货」：马上发到调出店扫码枪「Da preparare」；调入店订货把这些件数算在途。")
                 if approve else tr("建成草稿：在调货页批准以后才发到门店。"))
        msg = tr("建立 {0} 张调货单？\n{1}\n\n{2}", len(sh), txt, where)
        if more:
            msg += "\n\n" + "\n".join(more)
        msg += "\n\n" + tr("做完可以撤销（门店还没拣的会从扫码枪上消失）。")
        if QMessageBox.question(self, tr("建立调货单"), msg) != QMessageBox.Yes:
            return
        try:
            ids, undo = C.transfers_manual(self.settings, self.book, sh, note=self.note.text(), approve=approve)
        except Exception as e:                     # noqa: BLE001
            QMessageBox.warning(self, tr("建立调货单"), tr("保存不了：{0}", e))
            return
        f, t = self.stores()
        self.cfg["manual_last"] = {"frm": f, "to": t}
        self.cfg["manual_approve"] = approve
        self._save()
        self.created = (ids, undo, approve)
        self.accept()
