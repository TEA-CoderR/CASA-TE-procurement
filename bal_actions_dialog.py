"""
SELL OUT 采销平衡的三个窗口（2026-12-05 第 ② ③ 步，业务逻辑在 bal_actions.py）：
  SetActionsDialog       设置采销动作：列出等级建议要动的「门店 × 供应商」，勾上的设动作（写进同步文件夹，全部门看得到）
  ActionsListDialog      采销动作：现在生效的，到复查日的标出来；解除 / 延长一个月
  TransferSuggestDialog  调货建议：压货的店里够卖很久的商品 → 快卖断的店，导出意大利文 Excel 给门店
"""
import math
from datetime import date

from PySide6.QtCore import Qt, QDate
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QDateEdit, QMessageBox,
                               QFileDialog, QAbstractItemView)
from PySide6.QtGui import QColor

from i18n import tr
import bal_actions as BA
import transfer_flow as TF


def T(k):
    import theme
    return theme.T(k)


def _store_name(s):
    import sellout as SO
    return SO.NAMES.get(s, str(s))


def _pct(v):
    return "—" if v is None else f"{v * 100:+.1f}"


def _eur(v):
    return "—" if v is None else f"{v:,.0f}"


def _dmy(iso):
    try:
        d = date.fromisoformat(str(iso)[:10])
        return f"{d:%d/%m/%Y}"
    except (TypeError, ValueError):
        return "—"


def _title(lay, text, tip=None):
    t = QLabel(tr(text) + ("  ⓘ" if tip else ""))
    t.setObjectName("PageTitle")
    t.setStyleSheet("font-size:18px;")
    if tip:
        t.setToolTip(tip)
    lay.addWidget(t)
    return t


def _base(dlg, title, w, h):
    # 2026-12-10 用户：调货建议窗口要能放大到全屏（标题栏加最大化按钮，双击标题栏也能放大）
    dlg.setWindowFlags(dlg.windowFlags() | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
    dlg.setWindowTitle(tr(title))
    dlg.resize(w, h)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(22, 18, 22, 16)
    lay.setSpacing(10)
    return lay


def _fit(dlg):
    from erp_widgets import fit_to_screen
    fit_to_screen(dlg)


# =====================================================================
class SetActionsDialog(QDialog):
    """候选 = bal_actions.candidates(...)；勾上的保存。返回后 self.saved = 撤销用的步骤（None = 没保存）"""
    COLS = ["", "门店", "供应商", "等级", "采销平衡", "库存增减 €", "动作", "现在的动作"]

    def __init__(self, parent, ui, cands, book, period_note="", only_sup=None):
        super().__init__(parent)
        import sellout as SO
        self.SO = SO
        self.book, self.ui = book, ui
        self.rows = [dict(x) for x in cands]
        for x in self.rows:
            x["cur"] = book.find(x["store"], x["sup"])
        # 默认勾：压货的（暂停 / 只补紧急），还没有同样动作的；留意断货的默认不勾
        self.checked = {i for i, x in enumerate(self.rows)
                        if x["action"] in BA.HOLD and not (x["cur"] and x["cur"]["action"] == x["action"])}
        self.saved = None
        lay = _base(self, "设置采销动作", 1040, 640)
        _title(lay, "设置采销动作", tr(
               "按采销平衡的等级建议：压货严重 → 暂停进货，在压货 → 只补紧急，库存在减少 → 留意断货。\n"
               "以「一家门店 × 一家供应商」为单位；勾上的保存进同步文件夹，全部门同事订货时都会看到。\n"
               "暂停进货 / 只补紧急：总仓采购、门店采购算完箱数后，这家店这家供应商只留紧急缺货的商品（库存 + 在途够卖不到 7 天），"
               "别的默认不订（可以在订货明细里改回来）；还在订的，生成订单前要确认。不会自动删商品。\n"
               "到复查日首页会提醒：回到平衡就解除，还在压货就延长。"))
        sub = QLabel(period_note)
        sub.setObjectName("Muted")
        sub.setWordWrap(True)
        lay.addWidget(sub)
        bar = QHBoxLayout()
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        bar.addWidget(QLabel(tr("选中的行改成")))
        for k, n, _t in BA.ACTIONS:
            b = QPushButton(tr(n))
            b.setToolTip(tr(BA.ACTION_TIP[k]))
            b.clicked.connect(lambda _=False, k=k: self._set_action(k))
            bar.addWidget(b)
        bar.addSpacing(16)
        for text, on in ((tr("全选"), True), (tr("全不选"), False)):
            b = QPushButton(text)
            b.setObjectName("Link")
            b.clicked.connect(lambda _=False, on=on: self._check_all(on))
            bar.addWidget(b)
        bar.addStretch()
        bar.addWidget(self.count)
        lay.addLayout(bar)
        self.table = ui.make_table([tr(c) for c in self.COLS], stretch_col=2, numeric_cols=(4, 5))
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.horizontalHeaderItem(0).setToolTip(tr("勾上的保存"))
        from erp_widgets import TableSortFilter, ColumnFilterBox
        self.ctl = TableSortFilter(self.table, lambda: len(self.rows), self._text, self._fill, key=self._key,
                                   numeric=(4, 5))
        if only_sup is not None:
            name = next((x["sup_name"] for x in self.rows if x["sup"] == only_sup), None)
            if name:
                self.ctl.filters[2] = {name}
        fb = QHBoxLayout()
        fb.addWidget(ColumnFilterBox(self.ctl, 1, tr("门店")))
        fb.addSpacing(12)
        fb.addWidget(ColumnFilterBox(self.ctl, 3, tr("等级")))
        fb.addStretch()
        lay.addLayout(fb)
        lay.addWidget(self.table, 1)
        self.table.itemChanged.connect(self._changed)
        self.ctl.rendered.connect(lambda *_: self._count())
        bb = QHBoxLayout()
        bb.addWidget(QLabel(tr("复查日")))
        self.until = QDateEdit()
        self.until.setCalendarPopup(True)
        self.until.setDisplayFormat("dd/MM/yyyy")
        u = BA.default_until()
        self.until.setDate(QDate(u.year, u.month, u.day))
        self.until.setToolTip(tr("到这一天首页提醒复查（默认 30 天后）；动作不会自己结束，要人解除"))
        bb.addWidget(self.until)
        bb.addStretch()
        cancel = QPushButton(tr("取消"))
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton(tr("保存采销动作"))
        self.ok.setObjectName("Primary")
        self.ok.clicked.connect(self._save)
        bb.addWidget(cancel)
        bb.addWidget(self.ok)
        lay.addLayout(bb)
        self._filling = False
        self.ctl.render()
        _fit(self)

    def _text(self, i, c):
        x = self.rows[i]
        cur = x["cur"]
        return ["", _store_name(x["store"]), x["sup_name"], tr(self.SO.BAL_NAME.get(x["lv"], "")), _pct(x["bal"]),
                _eur(x["chg"]), tr(BA.ACTION_NAME.get(x["action"], "")),
                (tr(BA.ACTION_NAME.get(cur["action"], "")) + " · " + tr("到 {0}", _dmy(cur.get("until")))) if cur else ""][c]

    def _key(self, i, c):
        x = self.rows[i]
        if c == 4:
            return -1e9 if x["bal"] is None else x["bal"]
        if c == 5:
            return x["chg"] or 0.0
        if c == 0:
            return 0 if i in self.checked else 1
        return None

    def _fill(self, i, k):
        self._filling = True
        self.ui.table_set_row(self.table, k, [self._text(i, c) for c in range(len(self.COLS))])
        it = self.table.item(k, 0)
        it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
        it.setCheckState(Qt.Checked if i in self.checked else Qt.Unchecked)
        it.setData(Qt.UserRole, i)
        x = self.rows[i]
        tone = {"err": "err", "warn": "warn", "ok": "ok", "accent": "accent", "violet": "violet"}.get(
            self.SO.BAL_TONE.get(x["lv"]), None)
        if tone:
            self.table.item(k, 3).setForeground(QColor(T(tone)))
            self.table.item(k, 4).setForeground(QColor(T(tone)))
        at = BA.ACTION_TONE.get(x["action"])
        if at:
            self.table.item(k, 6).setForeground(QColor(T(at)))
        self.table.item(k, 6).setToolTip(tr(BA.ACTION_TIP.get(x["action"], "")))
        self._filling = False

    def _changed(self, it):
        if self._filling or it.column() != 0:
            return
        i = it.data(Qt.UserRole)
        if i is None:
            return
        if it.checkState() == Qt.Checked:
            self.checked.add(i)
        else:
            self.checked.discard(i)
        self._count()

    def _count(self):
        self.count.setText(tr("勾了 {0} / {1} 个", len(self.checked), len(self.rows)))
        self.ok.setEnabled(bool(self.checked))

    def _sel(self):
        out = []
        for k in sorted({ix.row() for ix in self.table.selectedIndexes()}):
            it = self.table.item(k, 0)
            if it is not None and it.data(Qt.UserRole) is not None:
                out.append(it.data(Qt.UserRole))
        return out

    def _set_action(self, a):
        sel = self._sel()
        if not sel:
            QMessageBox.information(self, tr("设置采销动作"), tr("先在表格里选中要改的行（可以按住 Ctrl / Shift 多选）"))
            return
        for i in sel:
            self.rows[i]["action"] = a
            self.checked.add(i)
        self.ctl.render()

    def _check_all(self, on):
        vis = set(self.ctl.visible)
        if on:
            self.checked |= vis
        else:
            self.checked -= vis
        self.ctl.render()

    def _save(self):
        pick = [self.rows[i] for i in sorted(self.checked)]
        if not pick:
            return
        q = self.until.date()
        until = date(q.year(), q.month(), q.day())
        n = {k: sum(1 for x in pick if x["action"] == k) for k, *_r in BA.ACTIONS}
        repl = sum(1 for x in pick if x["cur"])
        msg = tr("保存 {0} 个采销动作（复查日 {1:%d/%m/%Y}）：", len(pick), until) + "\n" + \
            "\n".join(f"· {tr(nm)}：{n[k]}" for k, nm, _t in BA.ACTIONS if n[k]) + "\n\n" + \
            tr("· 记在同步文件夹（订单跟踪文件夹里的「{0}」），全部门同事都看得到", BA.DIR) + "\n" + \
            tr("· 暂停进货 / 只补紧急：以后总仓采购、门店采购算完箱数，这些店 × 供应商只留紧急缺货的商品，别的默认不订；"
               "还在订的生成订单前要确认") + "\n" + \
            (tr("· 其中 {0} 个已经有动作，旧的先解除、换成新的", repl) + "\n" if repl else "") + \
            tr("· 保存后可以撤销，也可以在「采销动作」里解除")
        if QMessageBox.question(self, tr("设置采销动作"), msg) != QMessageBox.Yes:
            return
        try:
            self.saved = self.book.set_many(pick, until)
        except Exception as e:
            QMessageBox.warning(self, tr("设置采销动作"), tr("保存不了：{0}", e))
            return
        self.n_saved = len(pick)
        self.accept()


# =====================================================================
class ActionsListDialog(QDialog):
    """现在生效的采销动作。now = {(门店, 供应商): (采销平衡, 等级)}（这次 SELL OUT 算出来的，可能没有）"""
    COLS = ["门店", "供应商", "动作", "开始", "复查日", "设的时候", "现在", "库存增减 €（设的时候）", "谁设的"]

    def __init__(self, parent, ui, book, now=None, on_change=None):
        super().__init__(parent)
        import sellout as SO
        self.SO, self.ui, self.book, self.now = SO, ui, book, now or {}
        self.on_change = on_change
        self.today = date.today()
        lay = _base(self, "采销动作", 1060, 600)
        _title(lay, "采销动作", tr(
               "全部门的采销动作（同步文件夹里的记录，所有电脑合起来）。到复查日的红字排在最上面：\n"
               "「现在」= 这次 SELL OUT 查出来的采销平衡（要查的时间段、门店包括这家店才有）；回到平衡就解除，还在压货就延长一个月。"))
        bar = QHBoxLayout()
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        self.b_end = QPushButton(tr("解除"))
        self.b_end.setToolTip(tr("选中的动作结束：以后订货不再按它少订"))
        self.b_end.clicked.connect(self._end)
        self.b_ext = QPushButton(tr("延长一个月"))
        self.b_ext.setToolTip(tr("选中的动作复查日改成今天起 30 天后"))
        self.b_ext.clicked.connect(self._extend)
        self.b_undo = QPushButton(tr("撤销"))
        self.b_undo.setObjectName("Link")
        self.b_undo.clicked.connect(self._undo)
        self.b_undo.hide()
        self._last = None
        bar.addWidget(self.b_end)
        bar.addWidget(self.b_ext)
        bar.addWidget(self.b_undo)
        bar.addStretch()
        bar.addWidget(self.count)
        lay.addLayout(bar)
        self.table = ui.make_table([tr(c) for c in self.COLS], stretch_col=1, numeric_cols=(5, 6, 7))
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.horizontalHeaderItem(6).setToolTip(tr("这次 SELL OUT 查出来的采销平衡（时间段、门店不包括这家店就空着）"))
        from erp_widgets import TableSortFilter, ColumnFilterBox
        self.rows = []
        self.ctl = TableSortFilter(self.table, lambda: len(self.rows), self._text, self._fill, key=self._key,
                                   numeric=(5, 6, 7))
        fb = QHBoxLayout()
        fb.addWidget(ColumnFilterBox(self.ctl, 0, tr("门店")))
        fb.addSpacing(12)
        fb.addWidget(ColumnFilterBox(self.ctl, 2, tr("动作")))
        fb.addStretch()
        lay.addLayout(fb)
        lay.addWidget(self.table, 1)
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("显示 {0} / {1} 个", n, tot)))
        bb = QHBoxLayout()
        bb.addStretch()
        close = QPushButton(tr("关闭"))
        close.clicked.connect(self.accept)
        bb.addWidget(close)
        lay.addLayout(bb)
        self.reload()
        _fit(self)

    def reload(self):
        self.rows = sorted(self.book.active(), key=lambda a: (not self._due(a), a.get("until") or "", a["store"],
                                                               a["sup_name"]))
        self.ctl.render()

    def _due(self, a):
        try:
            return date.fromisoformat(str(a.get("until"))[:10]) <= self.today
        except (TypeError, ValueError):
            return False

    def _text(self, i, c):
        a = self.rows[i]
        nv = self.now.get((a["store"], a["sup"]))
        return [_store_name(a["store"]), a["sup_name"], tr(BA.ACTION_NAME.get(a["action"], "")), _dmy(a.get("start")),
                _dmy(a.get("until")) + ("  " + tr("到期") if self._due(a) else ""),
                _pct(a.get("bal")), _pct(nv[0]) if nv else "", _eur(a.get("chg")), a.get("by") or ""][c]

    def _key(self, i, c):
        a = self.rows[i]
        if c in (3, 4):
            return str(a.get("start" if c == 3 else "until") or "")
        if c == 5:
            return a.get("bal") if a.get("bal") is not None else -1e9
        if c == 6:
            nv = self.now.get((a["store"], a["sup"]))
            return nv[0] if nv and nv[0] is not None else -1e9
        if c == 7:
            return a.get("chg") or 0.0
        return None

    def _fill(self, i, k):
        self.ui.table_set_row(self.table, k, [self._text(i, c) for c in range(len(self.COLS))])
        a = self.rows[i]
        self.table.item(k, 0).setData(Qt.UserRole, a["id"])
        at = BA.ACTION_TONE.get(a["action"])
        if at:
            self.table.item(k, 2).setForeground(QColor(T(at)))
        self.table.item(k, 2).setToolTip(tr(BA.ACTION_TIP.get(a["action"], "")))
        if self._due(a):
            self.table.item(k, 4).setForeground(QColor(T("err")))
        nv = self.now.get((a["store"], a["sup"]))
        if nv:
            tone = self.SO.BAL_TONE.get(nv[1])
            if tone in ("err", "warn", "ok", "accent", "violet"):
                self.table.item(k, 6).setForeground(QColor(T(tone)))
            self.table.item(k, 6).setToolTip(tr(self.SO.BAL_NAME.get(nv[1], "")))
        if a.get("note"):
            self.table.item(k, 1).setToolTip(a["note"])

    def _sel(self):
        ids = []
        for k in sorted({ix.row() for ix in self.table.selectedIndexes()}):
            it = self.table.item(k, 0)
            if it is not None and it.data(Qt.UserRole):
                ids.append(it.data(Qt.UserRole))
        return ids

    def _do(self, what, fn):
        ids = self._sel()
        if not ids:
            QMessageBox.information(self, tr("采销动作"), tr("先在表格里选中要改的动作（可以按住 Ctrl / Shift 多选）"))
            return
        if QMessageBox.question(self, tr("采销动作"), tr("{0} {1} 个采销动作？全部门同事都会看到；做完可以撤销。", what, len(ids))) \
                != QMessageBox.Yes:
            return
        try:
            self._last = fn(ids)
        except Exception as e:
            QMessageBox.warning(self, tr("采销动作"), tr("保存不了：{0}", e))
            return
        self.b_undo.show()
        self.reload()
        if self.on_change:
            self.on_change()

    def _end(self):
        self._do(tr("解除"), lambda ids: self.book.end_many(ids))

    def _extend(self):
        self._do(tr("延长一个月"), lambda ids: self.book.extend_many(ids, BA.default_until()))

    def _undo(self):
        if not self._last:
            return
        try:
            self.book.undo(self._last)
        except Exception as e:
            QMessageBox.warning(self, tr("采销动作"), tr("撤销不了：{0}", e))
            return
        self._last = None
        self.b_undo.hide()
        self.reload()
        if self.on_change:
            self.on_change()


# =====================================================================
class TransferSuggestDialog(QDialog):
    """调货建议：rows = bal_actions.transfer_suggestions(...)"""
    # 2026-12-10 用户：「要能判断调出门店和调入门店的销售数据，直观看到为什么进行这对调货」→ 两边的销量、库存、调前 / 调后够卖几天 + 原因；
    # 双击一行打开商品详情（和订货明细一样）
    COLS = ["调出门店", "调入门店", "供应商", "Cod.Art.", "EAN", "品名", "件数", "货值 €",
            "调出店销量", "调出店库存", "调出店够卖（天）", "调出店调后够卖（天）",
            "调入店销量", "调入店库存", "调入店够卖（天）", "调入店调后够卖（天）", "调货原因",
            # 2026-12-10 用户「再加点有价值的信息，我可以选择放进去列表」：下面这些默认不显示，「显示的列」里勾
            "件价 €", "部门", "调出店每天卖", "调入店每天卖", "调出店进货", "调入店进货", "调出店销售率", "调入店销售率",
            "调出店销售额 €", "调入店销售额 €", "调出店调后库存", "调入店调后库存", "各店合计库存", "各店合计销量", "季末"]
    NUM = tuple(range(6, 16)) + tuple(range(17, 31))
    KEYS = {6: "qty", 7: "value", 8: "frm_sold", 9: "frm_stock", 10: "frm_days", 11: "frm_after",
            12: "to_sold", 13: "to_stock", 14: "to_days", 15: "to_after",
            17: "price", 19: "frm_daily", 20: "to_daily", 21: "frm_pq", 22: "to_pq", 23: "frm_rate", 24: "to_rate",
            25: "frm_sv", 26: "to_sv", 27: "frm_left", 28: "to_left", 29: "all_stock", 30: "all_sold"}
    FIELDS = ["frm", "to", "sup", "code", "ean", "name", "qty", "value", "frm_sold", "frm_stock", "frm_days", "frm_after",
              "to_sold", "to_stock", "to_days", "to_after", "why",
              "price", "dept", "frm_daily", "to_daily", "frm_pq", "to_pq", "frm_rate", "to_rate", "frm_sv", "to_sv",
              "frm_left", "to_left", "all_stock", "all_sold", "season_end"]
    HIDDEN = ("ean",) + tuple(FIELDS[17:])

    def __init__(self, parent, ui, rows, settings, note="", period=""):
        super().__init__(parent)
        self.ui, self.ts, self.settings, self.period = ui, list(rows), settings, period
        self.created, self.created_undo = [], None   # 生成了的调货单编号 / 撤销步骤（关掉以后接着打开「门店调货」）
        lay = _base(self, "调货建议", 1180, 680)
        P = BA.suggest_params(settings)                  # 「调货设置」里改的
        _title(lay, "调货建议", tr(
               "压货的店（采销动作 / 等级是在压货、压货严重的门店 × 供应商）里够卖 {0} 天以上的商品，\n"
               "调给同一个商品够卖不到 {1} 天、而且卖得动的店：调出店自己留够 {2} 天的销量、至少留现在库存的 {5:g}%（最少 {6:g} 件，不搬空），调入店补到够卖 {3} 天；\n"
               "一行货值不到 € {4:g} 不调。销量按这次 SELL OUT 的时间段算，库存是现在的。\n"
               "「生成调货单」：表格里显示的行每对门店一张草稿（不调出 / 不调入的门店去掉，一张不到 € {7} 不出），在「门店调货」里审批后发到门店扫码枪。",
               f"{P['donor_days']:g}", f"{P['need_days']:g}", f"{P['keep_days']:g}", f"{P['fill_days']:g}",
               P["min_value"], round(P["keep_share"] * 100), P["keep_min"], f"{TF.rules(settings)['min_sheet']:g}") +
               ("\n" + tr("季节货（圣诞等）不看压货：每家店都能调出，天数都按到季末还剩几天算（圣诞货算到 24/12），季末一过不再调。")
                if P.get("season") else ""))
        tot = sum(x["value"] for x in self.ts)
        sub = QLabel(tr("{0} 行 · {1:,.0f} 件 · 货值 €{2:,.0f}", len(self.ts), sum(x["qty"] for x in self.ts), tot) +
                     (" · " + note if note else ""))
        sub.setObjectName("Muted")
        sub.setWordWrap(True)
        lay.addWidget(sub)
        bar = QHBoxLayout()
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        self.table = ui.make_table([tr(c) for c in self.COLS], stretch_col=5, numeric_cols=self.NUM)
        nd = next((x.get("days") for x in self.ts if x.get("days")), None)
        tips = {8: tr("调出店这次 SELL OUT 时间段（{0} 天）卖了几件", nd or "—"),
                12: tr("调入店这次 SELL OUT 时间段（{0} 天）卖了几件", nd or "—"),
                10: tr("调出店现在的库存按这段时间的销量够卖几天（∞ = 这段时间一件没卖）"),
                11: tr("调出店调走以后还够卖几天"),
                14: tr("调入店现在的库存够卖几天（0 = 没货了）"),
                15: tr("调入店收到以后够卖几天"),
                16: tr("为什么建议这一行：压货的店多出来的货，或者季节货按到季末算"),
                17: tr("一件的进价（货值 = 件数 × 件价）"),
                18: tr("商品的部门（门店拣货按部门排）"),
                19: tr("调出店这段时间平均每天卖几件"), 20: tr("调入店这段时间平均每天卖几件"),
                21: tr("调出店这段时间进了几件"), 22: tr("调入店这段时间进了几件"),
                23: tr("调出店销售率 = 这段时间卖了几件 ÷ 进了几件（低 = 进多了卖不动）"),
                24: tr("调入店销售率 = 这段时间卖了几件 ÷ 进了几件（高 = 进的都卖掉了）"),
                25: tr("调出店这段时间的销售额"), 26: tr("调入店这段时间的销售额"),
                27: tr("调出店调走以后剩几件"), 28: tr("调入店收到以后有几件"),
                29: tr("这次看的所有门店现在的库存加起来"), 30: tr("这次看的所有门店这段时间卖的加起来"),
                31: tr("季节货的季末（之后不再调）")}
        for c, t in tips.items():
            h = self.table.horizontalHeaderItem(c)
            if h is not None:
                h.setToolTip(t)
        import product_images as PI
        PI.add_thumbs(self.table, 5, 4, settings)
        from erp_widgets import TableSortFilter, ColumnFilterBox
        self.ctl = TableSortFilter(self.table, lambda: len(self.ts), self._text, self._fill, key=self._key,
                                   numeric=self.NUM)
        self.cfg = TF.cfg(settings)
        self.ctl.remember(self.cfg, "suggest_table", self._save, self.FIELDS, default_hidden=self.HIDDEN, ver=2)
        self.table.doubleClicked.connect(lambda ix: self.open_item(ix.row()))
        self.table.setToolTip(tr("双击一行打开商品详情"))
        bar.addWidget(ColumnFilterBox(self.ctl, 0, tr("调出门店")))
        bar.addSpacing(12)
        bar.addWidget(ColumnFilterBox(self.ctl, 1, tr("调入门店")))
        bar.addSpacing(12)
        bar.addWidget(ColumnFilterBox(self.ctl, 2, tr("供应商")))
        bar.addStretch()
        bar.addWidget(self.count)
        cols = QPushButton(tr("显示的列"))           # 2026-12-10 用户：和别的列表一样自己选显示哪些列（右键表头也可以）
        cols.setToolTip(tr("选择表格显示哪些列（例如上面已经选了门店 / 供应商，就可以不显示这几列），下次打开照旧"))
        cols.clicked.connect(lambda: self.ctl._chooser.menu(cols.mapToGlobal(cols.rect().bottomLeft())))
        bar.addWidget(cols)
        exp = QPushButton(tr("导出调货建议"))
        exp.setToolTip(tr("导出现在表格里显示的行（意大利文，每家调出门店一页，给门店拣货）"))
        exp.clicked.connect(self.export)
        bar.addWidget(exp)
        mk = QPushButton(tr("生成调货单"))
        mk.setObjectName("Primary")
        mk.setToolTip(tr("表格里显示的行，每对门店生成一张调货单草稿（只有采购部看得到，批准以后才发到门店）"))
        mk.clicked.connect(self.make_sheets)
        bar.addWidget(mk)
        lay.addLayout(bar)
        lay.addWidget(self.table, 1)
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("显示 {0} / {1} 行", n, tot)))
        bb = QHBoxLayout()
        bb.addStretch()
        close = QPushButton(tr("关闭"))
        close.clicked.connect(self.accept)
        bb.addWidget(close)
        lay.addLayout(bb)
        self.ctl.render()
        self.table.setColumnWidth(2, min(self.table.columnWidth(2), 170))   # 供应商名字很长，别把品名后面的列挤出去
        _fit(self)

    @staticmethod
    def _days(v):
        if v is None:
            return "—"
        return "∞" if v == math.inf else f"{v:,.0f}"

    @staticmethod
    def _num(v):
        return "—" if v is None else f"{v:,.0f}"

    @staticmethod
    def why(x):
        se = x.get("season_end")
        if se:
            return tr("季节货 · 按到季末（{0}）算", f"{se:%d/%m}")
        if (x.get("to_days") or 0) < 1:
            return tr("压货店多出来的 · 调入店没货了")
        return tr("压货店多出来的 · 调入店快卖完")

    def _text(self, i, c):
        x = self.ts[i]
        return [_store_name(x["frm"]), _store_name(x["to"]), x["sup_name"] or "", str(x["code"] or ""), str(x["ean"] or ""),
                x["name"] or "", f"{x['qty']:,}", f"{x['value']:,.2f}",
                self._num(x.get("frm_sold")), f"{x['frm_stock']:,.0f}", self._days(x["frm_days"]), self._days(x.get("frm_after")),
                self._num(x.get("to_sold")), f"{x['to_stock']:,.0f}", self._days(x["to_days"]), self._days(x.get("to_after")),
                self.why(x), f"{x.get('price') or 0:,.2f}", x.get("dept") or "",
                self._dec(x.get("frm_daily")), self._dec(x.get("to_daily")),
                self._num(x.get("frm_pq")), self._num(x.get("to_pq")), self._pct(x.get("frm_rate")), self._pct(x.get("to_rate")),
                self._num(x.get("frm_sv")), self._num(x.get("to_sv")), self._num(x.get("frm_left")), self._num(x.get("to_left")),
                self._num(x.get("all_stock")), self._num(x.get("all_sold")),
                f"{x['season_end']:%d/%m/%Y}" if x.get("season_end") else ""][c]

    @staticmethod
    def _dec(v):
        return "—" if v is None else f"{v:,.2f}"

    @staticmethod
    def _pct(v):
        return "—" if v is None else f"{v * 100:,.0f}%"

    def _key(self, i, c):
        x = self.ts[i]
        k = self.KEYS.get(c)
        if k:
            v = x.get(k)
            if v is None:
                return -1
            return 1e12 if v == math.inf else v
        return None

    def _save(self):
        import settings as ST
        ST.save_settings(self.settings)

    def open_item(self, k):
        """双击 → 商品详情（和订货明细、SELL OUT 一样的 ProductWindow）"""
        i = self.ctl.row_at(k)
        if i is None:
            return
        x = self.ts[i]
        from product_window import ProductWindow
        if getattr(self, "_card", None) is None:
            self._card = ProductWindow(self, self.ui, self.settings)
        self._card.show_item({"code": x["code"], "ean": x["ean"], "name": x["name"], "sup_name": x["sup_name"],
                              "store": None})

    def _fill(self, i, k):
        self.ui.table_set_row(self.table, k, [self._text(i, c) for c in range(len(self.COLS))])
        x = self.ts[i]
        se = x.get("season_end")
        self.table.item(k, 5).setToolTip((x["name"] or "") + ("\n" + tr("季节货 · 按到季末（{0}）算", f"{se:%d/%m}") if se else ""))
        if x["to_days"] < 3:
            self.table.item(k, 14).setForeground(QColor(T("err")))
        nd = x.get("days") or 0
        self.table.item(k, 16).setToolTip(tr(
            "{0}：{1} 天卖了 {2} 件，库存 {3} 件，够卖 {4} 天 → 调走 {5} 件后够卖 {6} 天\n"
            "{7}：{1} 天卖了 {8} 件，库存 {9} 件，够卖 {10} 天 → 收到后够卖 {11} 天",
            _store_name(x["frm"]), nd, self._num(x.get("frm_sold")), f"{x['frm_stock']:,.0f}", self._days(x["frm_days"]),
            x["qty"], self._days(x.get("frm_after")), _store_name(x["to"]), self._num(x.get("to_sold")),
            f"{x['to_stock']:,.0f}", self._days(x["to_days"]), self._days(x.get("to_after"))))

    def make_sheets(self):
        import commands as C
        import transfer_flow as TF
        rows = [self.ts[i] for i in self.ctl.visible]
        if not rows:
            return
        try:
            book = C.transfer_book(self.settings)
        except Exception as e:
            QMessageBox.warning(self, tr("生成调货单"), str(e))
            return
        sheets = TF.from_suggestions(rows, self.settings, book)
        if not sheets:
            QMessageBox.information(self, tr("生成调货单"), tr(
                "没有能生成的调货单：每对门店合计不到 € {0:g}、门店设置了不调出 / 不调入，或者这些商品已经在调货单里了",
                TF.rules(self.settings)["min_sheet"]))
            return
        txt = "\n".join(f"· {_store_name(s['frm'])} → {_store_name(s['to'])}：{len(s['lines'])} " + tr("个商品") +
                        f"，€{s['value']:,.0f}" for s in sheets[:12])
        more = tr("\n……还有 {0} 张", len(sheets) - 12) if len(sheets) > 12 else ""
        if QMessageBox.question(self, tr("生成调货单"), tr(
                "生成 {0} 张调货单草稿？\n{1}{2}\n\n草稿只有采购部看得到；在「门店调货」里批准后才发到门店。可以撤销（删掉草稿）。",
                len(sheets), txt, more)) != QMessageBox.Yes:
            return
        try:
            ids, self.created_undo, _s = C.transfers_create(self.settings, book, rows)
        except Exception as e:
            QMessageBox.warning(self, tr("生成调货单"), tr("保存不了：{0}", e))
            return
        self.created = ids
        self.accept()

    def export(self):
        rows = [self.ts[i] for i in self.ctl.visible]
        if not rows:
            return
        path, _ = QFileDialog.getSaveFileName(self, tr("导出调货建议"), f"Trasferimenti_{date.today():%d%m%Y}.xlsx",
                                              tr("Excel 文件 (*.xlsx)"))
        if not path:
            return
        import sellout as SO
        from erp_widgets import BusyDialog, open_file
        _r, err = BusyDialog.run(self, tr("导出调货建议"), tr("正在写 Excel"),
                                 lambda: BA.export_transfers(rows, path, SO.NAMES, self.period))
        if err:
            QMessageBox.critical(self, tr("导出"), tr("导出失败：{0}", err))
            return
        open_file(self, path, tr("导出调货建议"))
