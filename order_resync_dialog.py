"""
订单文件改动窗口（采购订单跟踪顶栏「订单文件改动」，有改动时才出现）。规则在 order_resync.py。
上面：哪几家供应商的订单文件在 Excel 里改过（勾选）；下面：选中那家改了什么（去向、每个商品的箱数、要审核的红字）。
「同步选中的」先确认（改哪些文件、订单跟踪哪几张单、谁看得到），做完状态栏能撤销。
"""
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                               QAbstractItemView, QHeaderView, QMessageBox)

from i18n import tr
from theme import T
import store_orders as S
import order_resync as RS

DEST = {RS.DEST_DIRECT: "直送", RS.DEST_BMS: "BMS", None: "不订"}


def _store(sid):
    return S.STORE_SHEETS.get(sid, str(sid))


def _moves(res):
    return "；".join(f"{_store(sid)} {tr(DEST.get(a, a))} → {tr(DEST.get(b, b))}" for sid, a, b in res["moves"])


def _totals(res):
    out = []
    for key, t in res["totals"].items():
        nm = "BMS" if key == S.BMS else _store(key)
        out.append(f"{nm} {t['colli']:g} · €{t['amount']:,.0f}")
    return "；".join(out)


class OrderResyncDialog(QDialog):
    HEADS = [(tr("供应商"), 190), (tr("生成日期"), 90), (tr("去向改了"), 230), (tr("箱数改了"), 80),
             (tr("同步后"), 300), (tr("要审核"), 70)]
    CELLS = [(tr("门店"), 100), (tr("商品"), 300), (tr("程序写的"), 80), (tr("文件里"), 80), (tr("改在哪个文件"), 300)]

    def __init__(self, page, results, on_done=None):
        super().__init__(page.win)
        self.page, self.st, self.on_done = page, page.st, on_done
        self.items = [r for r, _e in results if r is not None]
        self.errors = [e for r, e in results if r is None]
        self.checked = {i for i, r in enumerate(self.items) if r["changed"] and not r["blocked"]}
        self.setWindowTitle(tr("订单文件改动"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinMaxButtonsHint)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 14)
        h = QLabel(tr("订单文件改动") + "  ⓘ")
        h.setObjectName("Section")
        h.setToolTip(tr("同事在 Excel 里改了总仓采购生成的订单文件：\n"
                        "· 箱数：直送文件、BMS 文件、汇总文件（Riepilogo）里哪个改都算；同一格几个文件都改了，用最后存的\n"
                        "· 直送 ↔ BMS：只在汇总文件的汇总页改门店名上面那一格（DIRETTO / BMS；空 = 这次不订）\n"
                        "· 认商品不认行号：要发的文件里没订的商品整行删掉、右边数据列删掉、抬头改成门店的都可以；删掉的商品 = 不订\n"
                        "同步 = 订单跟踪的待登记跟着改（金额、箱数）；要发的文件里箱数已经对的不重写（同事改的都留着），"
                        "对不上的才按改好的内容重新生成；原来的文件先备份，能撤销。\n"
                        "已经发给供应商的单不自动改去向；只改了箱数的，同步后要重新发。"))
        lay.addWidget(h)
        from erp_widgets import TableSortFilter, fit_to_screen
        self.t = QTableWidget(0, len(self.HEADS))
        self._setup(self.t, self.HEADS)
        self.ctl = TableSortFilter(self.t, lambda: len(self.items), self._text, self._fill, key=self._key, numeric=(3, 5))
        self.t.itemChanged.connect(self._changed)
        self.t.itemSelectionChanged.connect(self._show_detail)
        lay.addWidget(self.t, 2)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.cells = []
        self.c = QTableWidget(0, len(self.CELLS))
        self._setup(self.c, self.CELLS)
        self.cctl = TableSortFilter(self.c, lambda: len(self.cells), self._ctext, self._cfill, numeric=(2, 3))
        lay.addWidget(self.c, 3)
        row = QHBoxLayout()
        self.b_open = QPushButton(tr("打开汇总文件"))
        self.b_open.setToolTip(tr("在 Excel 里打开选中那家的汇总文件（Riepilogo），去向在汇总页门店名上面改"))
        self.b_open.clicked.connect(self._open)
        row.addWidget(self.b_open)
        row.addStretch(1)
        close = QPushButton(tr("关闭"))
        close.clicked.connect(self.reject)
        row.addWidget(close)
        from erp_widgets import CountButton
        self.b_sync = CountButton(tr("同步选中的"), 0)
        self.b_sync.setObjectName("Primary")
        self.b_sync.clicked.connect(self._sync)
        row.addWidget(self.b_sync)
        lay.addLayout(row)
        self.ctl.render()
        if self.items:
            self.t.selectRow(0)
        self._update_buttons()
        self.resize(1100, 680)
        fit_to_screen(self)

    @staticmethod
    def _setup(t, heads):
        t.setHorizontalHeaderLabels([h for h, _w in heads])
        t.verticalHeader().setVisible(False)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        hh = t.horizontalHeader()
        for c, (_h, w) in enumerate(heads):
            hh.setSectionResizeMode(c, QHeaderView.Interactive)
            t.setColumnWidth(c, w)
        hh.setStretchLastSection(True)

    # ---- 上面：供应商 ----
    def _text(self, i, c):
        r = self.items[i]
        m = r["meta"]
        vals = [m["supplier"], str(m.get("day") or ""), _moves(r) or "—", str(len(r["cells"])) if r["cells"] else "—",
                _totals(r), str(len(r["flags"]) + len(r["blocked"])) if (r["flags"] or r["blocked"]) else ""]
        return vals[c]

    def _key(self, i, c):
        r = self.items[i]
        if c == 3:
            return len(r["cells"])
        if c == 5:
            return len(r["flags"]) + len(r["blocked"])
        return self._text(i, c).lower()

    def _fill(self, i, k):
        self.t.blockSignals(True)
        r = self.items[i]
        for c in range(self.t.columnCount()):
            it = QTableWidgetItem(self._text(i, c))
            if c == 0:
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked if i in self.checked else Qt.Unchecked)
                it.setData(Qt.UserRole, i)
                if r["blocked"]:
                    it.setFlags(it.flags() & ~Qt.ItemIsUserCheckable)
                    it.setToolTip("\n".join(r["blocked"]))
            if c in (3, 5):
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if c == 5 and (r["flags"] or r["blocked"]):
                it.setForeground(QColor(T("err")))
            if c == 4:
                it.setToolTip("\n".join(RS.summary_text(r)))
            self.t.setItem(k, c, it)
        self.t.blockSignals(False)

    def _changed(self, it):
        if it.column() != 0:
            return
        i = it.data(Qt.UserRole)
        if i is None:
            return
        (self.checked.add if it.checkState() == Qt.Checked else self.checked.discard)(i)
        self._update_buttons()

    def _current(self):
        k = self.t.currentRow()
        i = self.ctl.row_at(k) if k >= 0 else None
        return self.items[i] if i is not None else None

    # ---- 下面：选中那家改了什么 ----
    def _show_detail(self):
        r = self._current()
        self.cells = list(r["cells"]) if r else []
        self._by_row = {it["row"]: it for it in r["sc"]["items"]} if r else {}
        lines = []
        if r:
            for x in r["blocked"]:
                lines.append(f"<span style='color:{T('err')}'>⛔ {x}</span>")
            for x in r["flags"]:
                lines.append(f"<span style='color:{T('err')}'>⚠ {x}</span>")
            for x in r["warns"]:
                lines.append(f"<span style='color:{T('warn')}'>· {x}</span>")
            nf = sum(1 for b in r["bad"] if b.get("fraction"))
            if len(r["bad"]) > nf:
                lines.append(f"<span style='color:{T('warn')}'>· " + tr("{0} 格写的不是箱数（文字、负数），不改", len(r["bad"]) - nf)
                             + "</span>")
            if nf:
                lines.append(f"<span style='color:{T('warn')}'>· " + tr("{0} 格小数箱数没拼成整箱（只有凑 BMS 的门店能填小数，几家店合计要整箱），不改", nf)
                             + "</span>")
            if r["resend"]:
                lines.append(f"<span style='color:{T('warn')}'>· " + tr("已经发给供应商的单箱数改了：同步后要重新发（{0}）",
                                                                         "、".join("BMS" if k == S.BMS else _store(k)
                                                                                  for k in r["resend"])) + "</span>")
        self.note.setText("<br>".join(lines))
        self.note.setVisible(bool(lines))
        self.cctl.render()
        self.b_open.setEnabled(r is not None)

    def _ctext(self, i, c):
        x = self.cells[i]
        it = self._by_row.get(x["row"]) or {}
        vals = [_store(x["sid"]), f"{it.get('ean') or ''} {it.get('desc') or ''}".strip(), f"{x['old']:g}",
                f"{x['new']:g}", os.path.basename(x["file"])]
        return vals[c]

    def _cfill(self, i, k):
        for c in range(self.c.columnCount()):
            it = QTableWidgetItem(self._ctext(i, c))
            if c in (2, 3):
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if c == 4:
                it.setToolTip(self.cells[i]["file"])
            self.c.setItem(k, c, it)

    def _update_buttons(self):
        n = len(self.checked)
        self.b_sync.setEnabled(n > 0)
        self.b_sync.set_count(n)

    def _open(self):
        r = self._current()
        if r is None:
            return
        from erp_widgets import open_file
        open_file(self, os.path.join(r["meta"]["_folder"], r["meta"]["files"]["summary"]))

    # ---- 同步 ----
    def _sync(self):
        picked = [self.items[i] for i in sorted(self.checked)]
        if not picked:
            return
        moves = sum(len(r["moves"]) for r in picked)
        flags = [f"{r['meta']['supplier']}：{x}" for r in picked for x in r["flags"]]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning if flags else QMessageBox.Question)
        box.setWindowTitle(tr("同步订单文件"))
        box.setText(tr("把 {0} 家供应商订单文件里的改动同步进程序？", len(picked)))
        txt = tr("· 要发给供应商的文件：箱数已经对的不动（同事改的抬头、删掉的行都留着），对不上的按改好的内容重新生成；汇总文件跟着改（原来的先备份；改成 BMS 的门店原来的直送文件挪到 _Sostituiti，不删）\n"
                 "· 订单跟踪的待登记跟着改：金额、箱数；改了去向的 {0} 家店：新的去向新建待登记、原来的删掉\n"
                 "· 订单跟踪是共享的，所有同事都会看到；做完状态栏可以「撤销」", moves)
        if flags:
            txt += "\n\n" + tr("要审核：") + "\n" + "\n".join(flags[:10]) + ("\n…" if len(flags) > 10 else "")
        box.setInformativeText(txt)
        ok = box.addButton(tr("同步"), QMessageBox.AcceptRole)
        box.addButton(tr("取消"), QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not ok:
            return
        from erp_widgets import BusyDialog
        import commands as CMD

        def work():
            done, errs = [], []
            for r in picked:
                try:
                    done.append((r["meta"]["supplier"], CMD.order_file_sync(self.st, r)))
                except Exception as e:
                    errs.append(f"{r['meta']['supplier']}：{e}")
            return done, errs
        res, err = BusyDialog.run(self, tr("同步订单文件"), tr("正在同步 {0} 家供应商的订单文件…", len(picked)), work)
        if err:
            QMessageBox.warning(self, tr("同步订单文件"), tr("没同步成：{0}", err))
            return
        done, errs = res
        if errs:
            QMessageBox.warning(self, tr("同步订单文件"), "\n".join(errs))
        if self.on_done:
            self.on_done(done)
        self.accept()
