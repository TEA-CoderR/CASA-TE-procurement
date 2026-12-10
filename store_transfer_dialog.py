"""
门店调货（第 1 期，2026-12-05；业务逻辑在 transfer_flow.py，动作在 commands.transfers_*）

  StoreTransferDialog   上面：所有调货单（状态、拣货、DDT、收货、要处理的）；下面：选中那张的每一行（四个数对账）
                        批准 / 取消 / 关单 / 导出 DDT / 和门店同步；草稿可以直接改件数。改完都能撤销
  TransferSettingsDialog 哪些门店可以调出 / 调入（FOIANO 默认只调入）
"""
from datetime import date

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QMessageBox, QFileDialog,
                               QAbstractItemView, QSplitter, QWidget, QCheckBox, QGridLayout, QInputDialog)

from i18n import tr
import transfer_flow as TF
import commands as C


def T(k):
    import theme
    return theme.T(k)


def _sn(s):
    return TF.store_name(s)


def _dm(v):
    d = TF._date(v)
    return f"{d:%d/%m}" if d else ""


def _num(v):
    return "" if v is None else f"{v:,}"


def flow_tip():
    return tr(
        "调货单从三个地方来：SELL OUT「调货建议」（草稿，要批准）、订货时算出来的调货、手动新建（上传调货单 / 一个个加）。\n"
        "批准以后 → 调出店扫码枪「Da preparare」拣货、写几板几箱 → 在 ITO 开调货 DDT（「导出 DDT」的 Excel 可以导入 ITO）\n"
        "→ 跟 BMS 的车送 → 调入店扫码枪「In arrivo」确认收货。\n"
        "程序每次同步：取回门店拣货 / 收货，在数据库里认 DDT，批准 / 拣了 / DDT / 收到 四个数对上就自动关单。\n"
        "批准了还没开 DDT 的，调入店订货时算在途（不再向供应商订）。\n"
        "收到的和 DDT 不一样：在 ITO 补更正单，或者把 DDT 改成实际收到的数量，再同步一次；也可以「接受差异关单」。")


class TransferBoard(QWidget):
    """调货单列表 + 选中那张的每一行 + 动作（门店调货页、旧的「门店调货」窗口都用它）。reloaded：列表刷新了（页面更新指标卡）"""
    reloaded = Signal()
    COLS = ["编号", "调出门店", "调入门店", "状态", "商品数", "件数", "货值 €", "拣货", "DDT", "收货", "要处理", "批准人", "建立", "来源"]
    LCOLS = ["品名", "Cod.Art.", "EAN", "部门", "批准", "拣了", "少拣原因", "DDT", "收到", "坏了", "货值 €"]
    NUM = (4, 5, 6)
    LNUM = (4, 5, 7, 8, 9, 10)

    def __init__(self, parent, ui, settings, book=None, focus=None, undo=None, title=True, auto_sync=True):
        super().__init__(parent)
        self.ui, self.settings = ui, settings
        self.book = book or C.transfer_book(settings)
        self.cfg = TF.cfg(settings)
        self.today = date.today()
        self.rows, self.lines, self.cur = [], [], None
        self._last, self._last_what = None, ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(*((22, 18, 22, 16) if title else (0, 0, 0, 0)))
        lay.setSpacing(10)
        title_w = QLabel(tr("门店调货") + "  ⓘ")
        title_w.setObjectName("PageTitle")
        title_w.setStyleSheet("font-size:18px;")
        title_w.setToolTip(flow_tip())
        if title:
            lay.addWidget(title_w)

        # ---- 工具条 ----
        from erp_widgets import CountButton
        bar = QHBoxLayout()
        self.b_approve = CountButton(tr("批准"), 0)
        self.b_approve.setObjectName("Primary")
        self.b_approve.setToolTip(tr("选中的草稿批准，同步后发到调出店的扫码枪（批准以后不能再改件数，要改先取消）"))
        self.b_approve.clicked.connect(self.approve)
        self.b_cancel = QPushButton(tr("取消调货单"))
        self.b_cancel.setToolTip(tr("选中的调货单不调了：门店扫码枪上同步后消失（已经收到货的不能取消，用「关单」）"))
        self.b_cancel.clicked.connect(self.cancel)
        self.b_close = QPushButton(tr("接受差异关单"))
        self.b_close.setToolTip(tr("差异已经处理好（或者就按这样），选中的调货单结束"))
        self.b_close.clicked.connect(self.close_sel)
        self.b_ddt = QPushButton(tr("导出 DDT"))
        self.b_ddt.setToolTip(tr("选中的调货单导出 ITO 能导入的 Excel，在 ITO 里开调货 DDT（拣好了的按拣的件数，没拣的按批准的件数）"))
        self.b_ddt.clicked.connect(self.export_ddt)
        self.b_sync = QPushButton(tr("和门店同步"))
        self.b_sync.setToolTip(tr("取回门店扫码枪的拣货 / 收货，在数据库里认 DDT，把批准了的调货单发到门店"))
        self.b_sync.clicked.connect(self.sync)
        self.b_set = QPushButton(tr("调货设置"))
        self.b_set.setToolTip(tr("哪些门店可以调出 / 调入、调货建议的天数和留货、调货单超时、订货时的调货"))
        self.b_set.clicked.connect(self.open_settings)
        self.b_undo = QPushButton(tr("撤销"))
        self.b_undo.setObjectName("Link")
        self.b_undo.clicked.connect(self.undo)
        self.b_undo.hide()
        for b in (self.b_approve, self.b_cancel, self.b_close, self.b_ddt):
            bar.addWidget(b)
        bar.addWidget(self.b_undo)
        bar.addStretch()
        self.msg = QLabel("")
        self.msg.setObjectName("Muted")
        bar.addWidget(self.msg)
        bar.addWidget(self.b_sync)
        bar.addWidget(self.b_set)
        lay.addLayout(bar)

        from erp_widgets import TableSortFilter, ColumnFilterBox
        fb = QHBoxLayout()
        self.table = ui.make_table([tr(c) for c in self.COLS], stretch_col=10, numeric_cols=self.NUM)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.ctl = TableSortFilter(self.table, lambda: len(self.rows), self._text, self._fill, key=self._key,
                                   numeric=self.NUM)
        self.ctl.remember(self.cfg, "list", lambda: self._save())
        fb.addWidget(ColumnFilterBox(self.ctl, 3, tr("状态")))
        fb.addSpacing(12)
        fb.addWidget(ColumnFilterBox(self.ctl, 1, tr("调出门店")))
        fb.addSpacing(12)
        fb.addWidget(ColumnFilterBox(self.ctl, 2, tr("调入门店")))
        fb.addStretch()
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        fb.addWidget(self.count)
        lay.addLayout(fb)
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("显示 {0} / {1} 张", n, tot)))
        self.table.itemSelectionChanged.connect(self._pick)

        # ---- 下面：这一张的每一行 ----
        low = QWidget()
        ll = QVBoxLayout(low)
        ll.setContentsMargins(0, 6, 0, 0)
        hd = QHBoxLayout()
        self.head = QLabel("")
        self.head.setObjectName("Section")
        hd.addWidget(self.head)
        hd.addStretch()
        self.issue = QLabel("")
        self.issue.setWordWrap(True)
        hd.addWidget(self.issue, 1)
        ll.addLayout(hd)
        self.ltab = ui.make_table([tr(c) for c in self.LCOLS], stretch_col=0, numeric_cols=self.LNUM)
        import product_images as PI
        PI.add_thumbs(self.ltab, 0, 2, settings)
        self.lctl = TableSortFilter(self.ltab, lambda: len(self.lines), self._ltext, self._lfill, key=self._lkey,
                                    numeric=self.LNUM)
        self.lctl.remember(self.cfg, "lines", lambda: self._save())
        from erp_widgets import StepperDelegate
        StepperDelegate.install(self.ltab, 4, on_step=self._step)
        self.ltab.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.ltab.itemChanged.connect(self._typed)
        ll.addWidget(self.ltab, 1)

        sp = QSplitter(Qt.Vertical)
        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(self.table)
        sp.addWidget(top)
        sp.addWidget(low)
        sp.setSizes([360, 340])
        lay.addWidget(sp, 1)
        self.reload(focus)
        if undo:                                   # 刚从调货建议生成的草稿：可以撤销（删掉）
            self._last, self._last_what = undo, tr("生成了 {0} 张草稿", len(undo))
            self.b_undo.show()
            self.msg.setText(self._last_what)
        if not undo and auto_sync:
            QTimer.singleShot(300, lambda: self.sync(quiet=True))     # 打开就取一次门店的拣货 / 收货

    def show_undo(self, steps, what, focus=None):
        """外面做的动作（新建手动调货单）也能在这里撤销"""
        self._done(steps, what, focus)

    # ------------------------------------------------------------------ 数据
    def _save(self):
        import settings as ST
        ST.save_settings(self.settings)

    def reload(self, focus=None):
        sel = focus or self._sel()
        if self.book.changed():
            self.book.reload()
        order = {"diff": 0, "draft": 1, "picked": 2, "approved": 3, "shipped": 4, "received": 5, "closed": 6, "cancelled": 7}
        self.rows = sorted(self.book.all(), key=lambda t: (order.get(TF.status(t), 9), not TF.overdue(t, self.today),
                                                          str(t["created"])))
        self.rows = [t for t in self.rows if TF.status(t) not in ("closed", "cancelled")
                     or (self.today - (TF._date(t["created"]) or self.today)).days <= 30]
        self.ctl.render()
        self.b_approve.set_count(sum(1 for t in self.rows if t["state"] == "draft"))
        if sel:
            self._select(sel)
        else:
            self._pick()
        self.reloaded.emit()

    def _select(self, ids):
        ids = set(ids if isinstance(ids, (list, tuple, set)) else [ids])
        self.table.clearSelection()
        mode = self.table.selectionMode()
        self.table.setSelectionMode(QAbstractItemView.MultiSelection)
        for k in range(self.table.rowCount()):
            i = self.ctl.row_at(k)
            if i is not None and self.rows[i]["id"] in ids:
                self.table.selectRow(k)
        self.table.setSelectionMode(mode)
        self._pick()

    def _sel(self):
        out = []
        for k in sorted({ix.row() for ix in self.table.selectedIndexes()}):
            i = self.ctl.row_at(k)
            if i is not None:
                out.append(self.rows[i]["id"])
        return out

    # ------------------------------------------------------------------ 上面的表
    def _todo(self, t):
        xs = []
        od = TF.overdue(t, self.today)
        if od:
            xs.append(od)
        if t["state"] == "approved" and t["received"] is not None:
            xs += TF.issues(t)
        if t.get("closed_why"):
            xs.append(t["closed_why"])
        return "；".join(xs)

    def _text(self, i, c):
        t = self.rows[i]
        st = TF.status(t)
        pk = ""
        if t["picked"] is not None:
            got = sum(int(p.get("qty") or 0) for p in t["picked"])
            pk = tr("{0} 件 · {1} 箱 · {2}", got, t["colli"] or 0, t["picked_by"] or "")
            if t.get("pallets"):
                pk += tr(" · {0} 板", t["pallets"])
        rc = ""
        if t["received"] is not None:
            rc = tr("{0} · {1}", _dm(t["received_at"]), t["received_by"] or "")
        return [t["id"], _sn(t["frm"]), _sn(t["to"]), tr(TF.STATUS[st][0]), str(len(t["lines"])),
                _num(TF.pieces(t)), f"{TF.value(t):,.2f}", pk,
                (t["ddt"] or "") + (f" · {_dm(t['ddt_on'])}" if t["ddt_on"] else ""), rc, self._todo(t),
                t["approved_by"] or "", _dm(t["created"]), TF.source_text(t)][c]

    def _key(self, i, c):
        t = self.rows[i]
        return {4: len(t["lines"]), 5: TF.pieces(t), 6: TF.value(t), 12: str(t["created"])}.get(c)

    def _fill(self, i, k):
        self.ui.table_set_row(self.table, k, [self._text(i, c) for c in range(len(self.COLS))])
        t = self.rows[i]
        st = TF.status(t)
        self.table.item(k, 3).setForeground(QColor(T(TF.STATUS[st][1])))
        todo = self._todo(t)
        if todo:
            self.table.item(k, 10).setToolTip(todo.replace("；", "\n"))
            if TF.overdue(t, self.today) or st == "diff":
                self.table.item(k, 10).setForeground(QColor(T("err")))
        if t.get("note"):
            self.table.item(k, 0).setToolTip(t["note"])

    # ------------------------------------------------------------------ 下面的表
    def _pick(self):
        ids = self._sel()
        self.cur = self.book.trs.get(ids[0]) if len(ids) == 1 else None
        t = self.cur
        self.lines = TF.per_line(t) if t else []
        if t:
            self.head.setText(tr("{0} → {1} · {2}", _sn(t["frm"]), _sn(t["to"]), tr(TF.STATUS[TF.status(t)][0])))
            iss = TF.issues(t) if t["received"] is not None or t["ddt"] else []
            self.issue.setText("；".join(iss[:2]) + (tr("；还有 {0} 条", len(iss) - 2) if len(iss) > 2 else ""))
            self.issue.setToolTip("\n".join(iss))
            self.issue.setStyleSheet(f"color:{T('err')};")
        else:
            self.head.setText(tr("选中一张调货单看每个商品") if not ids else tr("选中了 {0} 张", len(ids)))
            self.issue.setText("")
        self.ltab.blockSignals(True)
        self.lctl.render()
        self.ltab.blockSignals(False)
        draft = bool(t and t["state"] == "draft")
        self.ltab.setToolTip(tr("草稿：批准件数可以直接改（点 − / ＋，或者双击输入；0 = 这一行不调）") if draft else "")

    def _ltext(self, i, c):
        x = self.lines[i]
        ln = x["line"]
        v = x["asked"] * float(ln.get("price") or 0)
        return [ln.get("name") or "", str(ln.get("code") or ""), str(ln.get("ean") or ""), ln.get("dept") or "",
                _num(x["asked"]), _num(x["picked"]), tr(TF.REASON_ZH.get(x["reason"], "")) if x["reason"] else "",
                _num(x["ddt"]), _num(x["got"]), _num(x["damaged"]) if x["damaged"] else "", f"{v:,.2f}"][c]

    def _lkey(self, i, c):
        x = self.lines[i]
        return {4: x["asked"], 5: x["picked"] or 0, 7: x["ddt"] or 0, 8: x["got"] or 0, 9: x["damaged"],
                10: x["asked"] * float(x["line"].get("price") or 0)}.get(c)

    def _lfill(self, i, k):
        self.ui.table_set_row(self.ltab, k, [self._ltext(i, c) for c in range(len(self.LCOLS))])
        x = self.lines[i]
        editable = bool(self.cur and self.cur["state"] == "draft")
        for c in range(len(self.LCOLS)):
            it = self.ltab.item(k, c)
            fl = it.flags() & ~Qt.ItemIsEditable
            if c == 4 and editable:
                fl |= Qt.ItemIsEditable
            it.setFlags(fl)
        self.ltab.item(k, 0).setData(Qt.UserRole, x["i"])
        self.ltab.item(k, 0).setToolTip(x["line"].get("name") or "")
        err = QColor(T("err"))
        if x["picked"] is not None and x["picked"] < x["asked"]:
            self.ltab.item(k, 5).setForeground(QColor(T("warn")))
        if x["ddt"] is not None and x["got"] is not None and x["got"] != x["ddt"]:
            self.ltab.item(k, 8).setForeground(err)
        elif x["ddt"] is not None and x["picked"] is not None and x["ddt"] != x["picked"]:
            self.ltab.item(k, 7).setForeground(err)
        if x["damaged"]:
            self.ltab.item(k, 9).setForeground(err)

    # ---- 草稿改件数（等编辑框关了再改，见 CLAUDE.md）----
    def _step(self, item, v):
        i = item.data(Qt.UserRole) if item.column() == 0 else self.ltab.item(item.row(), 0).data(Qt.UserRole)
        QTimer.singleShot(0, lambda: self._set_qty(i, v))

    def _typed(self, item):
        if item.column() != 4:
            return
        i = self.ltab.item(item.row(), 0).data(Qt.UserRole)
        try:
            v = int(float(str(item.text()).replace(",", "").strip() or 0))
        except ValueError:
            v = None
        QTimer.singleShot(0, lambda: self._set_qty(i, v))

    def _set_qty(self, i, v):
        t = self.cur
        if not t or t["state"] != "draft" or i is None:
            return
        if v is None or v < 0:
            self._pick()
            return
        lines = [dict(x) for x in t["lines"]]
        if lines[i]["qty"] == v:
            return
        lines[i]["qty"] = int(v)
        if not any(int(x["qty"]) > 0 for x in lines):
            QMessageBox.information(self, tr("门店调货"), tr("一行都不调了：不要这张单就用「取消调货单」"))
            self._pick()
            return
        try:
            steps = C.transfers_edit(self.book, t["id"], lines)
        except Exception as e:
            QMessageBox.warning(self, tr("门店调货"), str(e))
            self._pick()
            return
        self._done(steps, tr("改了件数"), [t["id"]])

    # ------------------------------------------------------------------ 动作
    def _done(self, steps, what, focus=None):
        self._last, self._last_what = steps, what
        self.b_undo.setVisible(bool(steps))
        self.msg.setText(what)
        self.reload(focus)

    def _need(self, ids, title):
        if not ids:
            QMessageBox.information(self, title, tr("先在上面的表里选中调货单（可以按住 Ctrl / Shift 多选）"))
        return bool(ids)

    def approve(self):
        ids = [i for i in self._sel() if self.book.trs[i]["state"] == "draft"]
        if not ids:
            ids = [t["id"] for t in self.rows if t["state"] == "draft"]
        if not self._need(ids, tr("批准")):
            return
        ts = [self.book.trs[i] for i in ids]
        txt = "\n".join(f"· {_sn(t['frm'])} → {_sn(t['to'])}：{len(t['lines'])} " + tr("个商品") + f"，€{TF.value(t):,.0f}"
                        for t in ts[:12])
        if QMessageBox.question(self, tr("批准"), tr(
                "批准 {0} 张调货单？\n{1}\n\n同步后调出店的扫码枪「Da preparare」里看得到；调入店订货把这些件数算在途。\n"
                "做完可以撤销（门店还没拣的会从扫码枪上消失）。", len(ids), txt)) != QMessageBox.Yes:
            return
        try:
            steps = C.transfers_approve(self.book, ids)
        except Exception as e:
            QMessageBox.warning(self, tr("批准"), tr("保存不了：{0}", e))
            return
        self._done(steps, tr("批准了 {0} 张", len(steps)), ids)
        self.sync(quiet=True)

    def cancel(self):
        ids = [i for i in self._sel() if self.book.trs[i]["state"] in ("draft", "approved")
               and self.book.trs[i]["received"] is None]
        if not self._need(ids, tr("取消调货单")):
            return
        picked = sum(1 for i in ids if self.book.trs[i]["picked"] is not None)
        warn = tr("\n其中 {0} 张门店已经拣好了：要告诉门店把货放回去。", picked) if picked else ""
        lines = pcs = 0
        for i in ids:                              # 订货时的调货：调入店那几箱是少订的，取消了就缺货
            n, q = TF.from_order_lines(self.book.trs[i])
            lines, pcs = lines + n, pcs + q
        if lines:
            warn += tr("\n⚠ 其中 {0} 个商品（{1} 件）是订货时算的调货：调入店已经少订了这些，取消后要另外补订。", lines, pcs)
        why, ok = QInputDialog.getText(self, tr("取消调货单"),
                                       tr("取消 {0} 张调货单？门店扫码枪上同步后消失。{1}\n原因（可以不写）：", len(ids), warn))
        if not ok:
            return
        steps = C.transfers_cancel(self.book, ids, why=why.strip())
        self._done(steps, tr("取消了 {0} 张", len(steps)), ids)
        self.sync(quiet=True)

    def close_sel(self):
        ids = [i for i in self._sel() if self.book.trs[i]["state"] == "approved" and self.book.trs[i]["received"] is not None]
        if not self._need(ids, tr("接受差异关单")):
            return
        why, ok = QInputDialog.getText(self, tr("接受差异关单"),
                                       tr("{0} 张调货单按现在这样结束？\n怎么处理的（例如：已在 ERP 补更正单）：", len(ids)))
        if not ok:
            return
        steps = C.transfers_close(self.book, ids, why=why.strip() or tr("接受差异"))
        self._done(steps, tr("关了 {0} 张", len(steps)), ids)
        self.sync(quiet=True)

    def undo(self):
        if not self._last:
            return
        try:
            C.transfers_undo(self.book, self._last)
        except Exception as e:
            QMessageBox.warning(self, tr("撤销"), tr("撤销不了：{0}", e))
            return
        self._last = None
        self.b_undo.hide()
        self.msg.setText(tr("已撤销：{0}", self._last_what))
        self.reload()
        self.sync(quiet=True)

    def export_ddt(self):
        ids = [i for i in self._sel() if self.book.trs[i]["state"] == "approved"]
        if len(ids) != 1:
            QMessageBox.information(self, tr("导出 DDT"), tr("选中一张已经批准的调货单"))
            return
        t = self.book.trs[ids[0]]
        import os
        name = f"DDT_{_sn(t['frm'])}-{_sn(t['to'])}_{date.today():%d%m%Y}.xlsx".replace("/", "-").replace(" ", "")
        path, _ = QFileDialog.getSaveFileName(self, tr("导出 DDT"), os.path.join(self.cfg.get("last_dir") or "", name),
                                              tr("Excel 文件 (*.xlsx)"))
        if not path:
            return
        self.cfg["last_dir"] = os.path.dirname(path)
        self._save()
        from erp_widgets import BusyDialog, open_file

        def job():
            db = None
            try:
                import reorder_service as R
                db = R.make_db(self.settings.get("db") or None)
            except Exception:
                db = None
            return C.transfers_export_ddt(self.settings, self.book, t["id"], path, db=db)
        _r, err = BusyDialog.run(self, tr("导出 DDT"), tr("正在写 Excel"), job)
        if err:
            QMessageBox.critical(self, tr("导出 DDT"), tr("导出失败：{0}", err))
            return
        open_file(self, path, tr("导出 DDT"))

    def sync(self, quiet=False):
        from erp_widgets import BusyDialog

        def job():
            db = None
            try:
                import reorder_service as R
                db = R.make_db(self.settings.get("db") or None)
            except Exception:
                db = None
            return C.transfers_sync(self.settings, self.book, db=db)
        res, err = BusyDialog.run(self, tr("和门店同步"), tr("正在取回门店扫码枪的拣货 / 收货、认 DDT"), job)
        self._save()                                   # 取到第几条记在设置里
        if err:
            s = str(err)
            if "404" in s or "NOT_FOUND" in s:
                s = tr("预约平台还没更新到有调货的版本（要先上线）")
            prev = self.msg.text() if quiet and not self.msg.text().startswith("⚠") else ""
            self.msg.setText((prev + " · " if prev else "") + tr("⚠ 没同步：{0}", s))
            if not quiet:
                QMessageBox.warning(self, tr("和门店同步"), tr("没同步上：{0}", s))
            self.reload()
            return
        bits = [tr("门店新动作 {0} 条", res["events"])]
        if res["ddt"]:
            bits.append(tr("认出 DDT {0} 张", len(res["ddt"])))
        if res["closed"]:
            bits.append(tr("自动关单 {0} 张", len(res["closed"])))
        if res.get("ddt_error"):
            bits.append(tr("DDT 没认（数据库查不了）"))
        self.cfg["synced_at"] = date.today().isoformat()
        self.msg.setText(tr("已同步：") + "，".join(bits))
        self.reload()

    def open_settings(self):
        d = TransferSettingsDialog(self, self.settings)
        if d.exec():
            self._save()
            self.reload()                              # 超时标红的天数可能改了


class StoreTransferDialog(QDialog):
    """旧入口（SELL OUT 生成草稿以后）用的窗口：里面就是 TransferBoard"""

    def __init__(self, parent, ui, settings, book=None, focus=None, undo=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
        self.setWindowTitle(tr("门店调货"))
        self.resize(1260, 760)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.board = TransferBoard(self, ui, settings, book=book, focus=focus, undo=undo)
        lay.addWidget(self.board, 1)
        bb = QHBoxLayout()
        bb.setContentsMargins(22, 0, 22, 16)
        bb.addStretch()
        cl = QPushButton(tr("关闭"))
        cl.clicked.connect(self.accept)
        bb.addWidget(cl)
        lay.addLayout(bb)
        from erp_widgets import fit_to_screen
        fit_to_screen(self)


class TransferSettingsDialog(QDialog):
    """
    调货设置（2026-12-10 用户：「我们用的调货设置…有的话也可以加这里面去方便一起设置」）。全公司统一，发布时同步给同事。
      门店        哪些店可以调出 / 调入                         settings["transfer_flow"] no_out / no_in
      调货建议    SELL OUT 调货建议的天数、留货、门槛             settings["transfer_flow"]["suggest"]（bal_actions.suggest_params）
      调货单      一张最少多少钱、几天要拣好、超时标红的天数      settings["transfer_flow"]["rules"]（transfer_flow.rules）
      订货时调货  总仓采购 / DETERSIVO 订货时算的调货（少订一箱）  settings["store_orders"]["transfer"] / settings["wholesale_transfer"]
    """

    def __init__(self, parent, settings):
        super().__init__(parent)
        import sellout as SO
        import bal_actions as BA
        from PySide6.QtWidgets import QTabWidget, QDoubleSpinBox, QSpinBox, QDialogButtonBox
        from store_order_page import TransferBox, _form_rows
        self.settings = settings
        self.setWindowTitle(tr("调货设置"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 16)
        lay.setSpacing(10)
        t = QLabel(tr("调货设置") + "  ⓘ")
        t.setObjectName("Section")
        t.setToolTip(tr("所有调货规则都在这里。全公司统一，发布新版本时同步给同事"))
        lay.addWidget(t)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        def page():
            w = QWidget()
            v = QVBoxLayout(w)
            v.setContentsMargins(4, 14, 4, 4)
            v.setSpacing(10)
            return w, v

        def num(val, lo, hi, dec=0, suffix=""):
            b = QDoubleSpinBox() if dec else QSpinBox()
            if dec:
                b.setDecimals(dec)
            b.setRange(lo, hi)
            b.setValue(val if dec else int(round(val)))
            if suffix:
                b.setSuffix(suffix)
            b.setFixedWidth(110)
            return b

        # ---- 门店 ----
        w, v = page()
        g = QGridLayout()
        g.setHorizontalSpacing(24)
        g.addWidget(QLabel(tr("门店")), 0, 0)
        h1, h2 = QLabel(tr("可以调出") + " ⓘ"), QLabel(tr("可以调入") + " ⓘ")
        h1.setToolTip(tr("不勾的门店：调货建议里不从这家店调出"))
        h2.setToolTip(tr("不勾的门店：调货建议里不调给这家店"))
        g.addWidget(h1, 0, 1)
        g.addWidget(h2, 0, 2)
        nout, nin = TF.no_out(settings), TF.no_in(settings)
        self.boxes = {}
        for r, (sid, name) in enumerate(SO.STORES, start=1):
            a, b = QCheckBox(), QCheckBox()
            a.setChecked(sid not in nout)
            b.setChecked(sid not in nin)
            g.addWidget(QLabel(name), r, 0)
            g.addWidget(a, r, 1, alignment=Qt.AlignCenter)
            g.addWidget(b, r, 2, alignment=Qt.AlignCenter)
            self.boxes[sid] = (a, b)
        g.setColumnStretch(3, 1)
        v.addLayout(g)
        v.addStretch()
        tabs.addTab(w, tr("门店"))

        # ---- SELL OUT 调货建议 ----
        w, v = page()
        P = BA.suggest_params(settings)
        g = QGridLayout()
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(8)
        self.sg = {"donor_days": num(P["donor_days"], 1, 3650, suffix=tr(" 天")),
                   "keep_days": num(P["keep_days"], 0, 3650, suffix=tr(" 天")),
                   "keep_share": num(P["keep_share"] * 100, 0, 100, suffix=" %"),
                   "keep_min": num(P["keep_min"], 0, 1000, suffix=tr(" 件")),
                   "need_days": num(P["need_days"], 1, 365, suffix=tr(" 天")),
                   "fill_days": num(P["fill_days"], 1, 365, suffix=tr(" 天")),
                   "min_value": num(P["min_value"], 0, 100000, 2)}
        self.sg["min_value"].setPrefix("€ ")
        self.season_box = QCheckBox(tr("按到季末算"))
        self.season_box.setChecked(bool(P.get("season")))
        _form_rows(g, [
            (tr("调出店够卖至少"), self.sg["donor_days"], tr("调出店这个商品够卖这么多天以上才调出（这段时间一件没卖、还有库存的也算）")),
            (tr("调出店留够销量"), self.sg["keep_days"], tr("调出店自己留够这么多天的销量，多的才调")),
            (tr("调出店至少留库存"), self.sg["keep_share"], tr("调出店至少留现在库存的这么多，不把架子搬空")),
            (tr("调出店至少留"), self.sg["keep_min"], tr("调出店每个商品至少留这么多件")),
            (tr("调入店够卖不到"), self.sg["need_days"], tr("调入店这个商品够卖不到这么多天才补（而且这些天里卖得掉 1 件）")),
            (tr("调入店补到够卖"), self.sg["fill_days"], tr("补到够卖这么多天")),
            (tr("一行至少"), self.sg["min_value"], tr("一行调货的货值（件数 × 进价）太少不值得拣货")),
            (tr("季节货"), self.season_box, tr("圣诞、复活节等季节货：不看采销平衡，每家店都能调出；调出店留够卖到季末的量（也照上面至少留库存、至少留几件），"
                                              "调入店补到够卖到季末；季末一过不再调（圣诞货算到 24/12）")),
        ])
        v.addLayout(g)
        v.addStretch()
        tabs.addTab(w, tr("调货建议"))

        # ---- 调货单 ----
        w, v = page()
        R = TF.rules(settings)
        g = QGridLayout()
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(8)
        self.rl = {"min_sheet": num(R["min_sheet"], 0, 100000, 2), "due_days": num(R["due_days"], 1, 60, suffix=tr(" 天")),
                   "late_pick": num(R["late_pick"], 1, 60, suffix=tr(" 天")),
                   "late_ddt": num(R["late_ddt"], 1, 60, suffix=tr(" 天")),
                   "late_recv": num(R["late_recv"], 1, 60, suffix=tr(" 天"))}
        self.rl["min_sheet"].setPrefix("€ ")
        _form_rows(g, [
            (tr("一张调货单至少"), self.rl["min_sheet"], tr("调货建议生成草稿时，一对门店合计不到这么多不出（拣货、开单、上车的人工）")),
            (tr("批准后几天拣好"), self.rl["due_days"], tr("门店扫码枪上写的拣货期限")),
            (tr("没拣标红"), self.rl["late_pick"], tr("批准这么多天还没拣：标红、算要处理")),
            (tr("没开 DDT 标红"), self.rl["late_ddt"], tr("拣好这么多天还没在 ITO 开 DDT：标红")),
            (tr("没收货标红"), self.rl["late_recv"], tr("开了 DDT 这么多天调入店还没收货：标红")),
        ])
        v.addLayout(g)
        v.addStretch()
        tabs.addTab(w, tr("调货单"))

        # ---- 订货时的调货 ----
        import store_orders as STO
        import transfers as TR
        so = settings.get("store_orders") or {}
        far = (dict(STO.DEFAULT_FILL, **(so.get("fill") or {}))).get("far_stores") or []
        w, v = page()
        cap = QLabel(tr("总仓采购") + "  ⓘ")
        cap.setObjectName("Section")
        cap.setToolTip(tr("总仓采购配货时：要的件数远小于一箱，从别的门店调多出来的货，少订一箱（和「配货设置」里的是同一个）"))
        v.addWidget(cap)
        self.box_so = TransferBox(TR.config(so.get("transfer")), far)
        v.addWidget(self.box_so)
        v.addStretch()
        tabs.addTab(w, tr("总仓采购订货"))
        w, v = page()
        cap = QLabel(tr("DETERSIVO 采购") + "  ⓘ")
        cap.setObjectName("Section")
        cap.setToolTip(tr("DETERSIVO 订货比价时的门店间调货（和总仓采购分开设，默认不启用；和规则页「门店间调货」是同一个）"))
        v.addWidget(cap)
        self.box_ws = TransferBox(TR.wholesale_raw(settings), far)
        v.addWidget(self.box_ws)
        v.addStretch()
        tabs.addTab(w, tr("DETERSIVO 订货"))

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setText(tr("保存"))
        bb.button(QDialogButtonBox.Cancel).setText(tr("取消"))
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.setMinimumWidth(560)

    def values(self):
        """{transfer_flow 里的: …, so_transfer, ws_transfer}（不存，_ok 存）"""
        import transfers as TR
        so = self.settings.get("store_orders") or {}
        sug = {k: float(b.value()) for k, b in self.sg.items()}
        sug["keep_share"] = round(sug["keep_share"] / 100.0, 4)
        sug["season"] = 1.0 if self.season_box.isChecked() else 0.0
        rl = {k: float(b.value()) if k == "min_sheet" else int(b.value()) for k, b in self.rl.items()}
        return {"no_out": sorted(s for s, (a, _b) in self.boxes.items() if not a.isChecked()),
                "no_in": sorted(s for s, (_a, b) in self.boxes.items() if not b.isChecked()),
                "suggest": sug, "rules": rl,
                "so_transfer": self.box_so.transfer_values(TR.config(so.get("transfer"))),
                "ws_transfer": self.box_ws.transfer_values(TR.wholesale_raw(self.settings))}

    def _ok(self):
        C.transfer_settings_apply(self.settings, self.values())
        self.accept()
