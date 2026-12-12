"""
修改订单窗口（2026-12-12，设计稿在项目文件「生成订单后修改订单-设计」）。规则在 order_edit.py。
入口：总仓采购生成订单完成页「修改订单」/ 每行「修改」；采购订单跟踪详情「修改订单」（总仓采购生成的单）。

上面：每家店一张卡片（去向 直送 / BMS / 不订、箱数金额、够不够起订量、订单跟踪状态；已发出的锁住，可以「解锁修改」），BMS 单一张卡片。
中间：搜索 + 看法（订了的 / 全部商品 / 改过的 / 要核对）+ 商品表（商品图、每家店一列 − / ＋ 改箱数，改过的格子标黄）。
下面：改了几处、采购总额改前 → 改后；恢复为打开时 / 取消 / 确认并重新写入（先弹确认：改哪些文件、订单跟踪哪几张、要审核的）。
"""
import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton, QTableWidget,
                               QTableWidgetItem, QAbstractItemView, QHeaderView, QMessageBox, QLineEdit, QFrame,
                               QStyledItemDelegate, QDoubleSpinBox, QAbstractSpinBox)

from i18n import tr
from theme import T
import store_orders as S
import order_edit as OE

SIDS = list(S.STORE_SHEETS)
VIEWS = (("ordered", "订了的"), ("all", "全部商品"), ("changed", "改过的"), ("check", "要核对"))
# 列：商品、EAN、编号、箱规、件价、5 家店、合计箱、金额、要核对
C_NAME, C_EAN, C_CODE, C_PACK, C_PRICE = 0, 1, 2, 3, 4
C_STORE0 = 5
C_TOT, C_AMT, C_FLAG = C_STORE0 + len(SIDS), C_STORE0 + len(SIDS) + 1, C_STORE0 + len(SIDS) + 2


def _num(v):
    return f"{v:g}" if v else "0"


class _BoxDelegate(QStyledItemDelegate):
    """双击门店格子直接输入箱数（编辑框关掉以后再改，见 CLAUDE.md QtyDelegate 那条）"""

    def __init__(self, dlg):
        super().__init__(dlg.t)
        self.dlg = dlg

    def createEditor(self, parent, opt, idx):
        sb = QDoubleSpinBox(parent)
        sb.setDecimals(3)
        sb.setRange(0, 99999)
        sb.setButtonSymbols(QAbstractSpinBox.NoButtons)
        sb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        return sb

    def setEditorData(self, sb, idx):
        i = idx.data(Qt.UserRole)
        if i is None:
            return
        sb.setValue(float(self.dlg.boxes(i, self.dlg.col_sid[idx.column()]) or 0))
        sb.selectAll()

    def setModelData(self, sb, model, idx):
        sb.interpretText()
        i, sid, q = idx.data(Qt.UserRole), self.dlg.col_sid.get(idx.column()), sb.value()
        if i is not None and sid is not None:
            QTimer.singleShot(0, lambda: self.dlg.set_boxes(i, sid, q))


class _Card(QFrame):
    """一家店（或 BMS 单）的卡片"""

    def __init__(self, dlg, key):
        super().__init__()
        from page_kit import Seg
        self.dlg, self.key = dlg, key
        self.setObjectName("Panel")
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(6)
        top = QHBoxLayout()
        self.name = QLabel(OE.key_name(key) if key != S.BMS else tr("BMS 单"))
        self.name.setStyleSheet("font-weight:700;")
        top.addWidget(self.name)
        top.addStretch()
        from erp_widgets import chip
        self.state = chip("", "gray")
        top.addWidget(self.state)
        v.addLayout(top)
        self.seg = None
        if key != S.BMS:
            self.seg = Seg([("direct", tr("直送")), ("bms", tr("BMS")), ("none", tr("不订"))], "none",
                           tip=tr("这家店这次的单怎么走：直送 = 供应商直接送到门店；BMS = 并进 BMS 那张单，BMS 收货后分货；不订 = 这次不订"))
            self.seg.setFixedHeight(32)
            self.seg.changed.connect(lambda k: dlg.set_dest(key, k))
            v.addWidget(self.seg)
        self.amt = QLabel("—")
        from theme import NUM_FONT
        self.amt.setStyleSheet(f"font-family:'{NUM_FONT}'; font-size:15px; font-weight:600;")
        v.addWidget(self.amt)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setStyleSheet("font-size:11px;")
        v.addWidget(self.note)
        self.unlock = QPushButton(tr("解锁修改"))
        self.unlock.setObjectName("Link")
        self.unlock.setToolTip(tr("这张单已经发给供应商了。解锁以后只能改箱数（不能改直送 / BMS），写入后订单跟踪标「改过 · 要重发」，"
                                  "要重新发送订单邮件"))
        self.unlock.clicked.connect(lambda: dlg.unlock(key))
        self.unlock.hide()
        v.addWidget(self.unlock)
        v.addStretch()


class OrderEditDialog(QDialog):
    def __init__(self, parent, settings, st, state, focus=None, on_done=None):
        super().__init__(parent)
        self.settings, self.st, self.state, self.on_done = settings, st, state, on_done
        self.focus = focus                                  # 从订单跟踪点进来的那张单（订单键），那一列标蓝
        self.result_out = None
        self.lines0 = {sid: dict(v) for sid, v in state["lines"].items()}     # 打开时的（带上了 Excel 里改的）
        self.dest0 = dict(state["dest"])
        self.lines = {sid: dict(v) for sid, v in state["lines"].items()}
        self.dest = dict(state["dest"])
        self.unlocked = set()
        self.view = "ordered"
        self.res = None
        items = state["items"]
        self.rows = sorted(items)
        self.base_total = sum(t["amount"] for t in OE.totals(state, state["base"], state["dest0"]).values())
        m = state["meta"]
        self.setWindowTitle(tr("修改订单") + f" — {m['supplier']}")
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 14)
        lay.setSpacing(10)
        # 标题
        h = QHBoxLayout()
        t = QLabel(tr("修改订单") + f" · {m['supplier']}")
        t.setObjectName("PageTitle")
        t.setStyleSheet("font-size:20px;")
        h.addWidget(t)
        sub = QLabel(tr("生成于 {0} · 起订 {1}", m.get("day") or "", S.moq_label(S.sc_moq(state["sc"]), mark=False)) + "  ⓘ")
        sub.setObjectName("Muted")
        sub.setToolTip(tr("直接改这次生成的订单：每家店的去向（直送 / BMS / 不订）、每个商品订几箱。\n"
                          "确认后重新写订单文件和汇总文件（原来的先备份），订单跟踪的单、配货汇总表跟着改，做完可以撤销。\n"
                          "程序不会重新配货（不改配货规则），只按你改的写；不够起订量、数量离谱的会标出来。\n"
                          "已经发给供应商的单默认锁住：解锁后只能改箱数，改完要重新发送订单邮件。"))
        h.addWidget(sub)
        h.addStretch()
        from erp_widgets import chip
        self.head_chip = chip("", "accent")
        h.addWidget(self.head_chip)
        lay.addLayout(h)
        # Excel 里改过、还没同步的：已经带进来
        ex = state["excel"]
        n_ex = len(ex["cells"]) + len(ex["moves"])
        if n_ex or ex["warns"]:
            b = QLabel(("· " + tr("同事在 Excel 里改过 {0} 处、还没同步：已经带进来（黄色格子），确认后一起写进去", n_ex) if n_ex else "")
                       + "".join("<br>· " + x for x in ex["warns"]))
            b.setWordWrap(True)
            b.setStyleSheet(f"background:{T('warn_soft')}; color:{T('warn')}; border-radius:8px; padding:6px 10px;")
            lay.addWidget(b)
        # 卡片
        g = QGridLayout()
        g.setSpacing(10)
        self.cards = {}
        for k, sid in enumerate(SIDS + [S.BMS]):
            c = _Card(self, sid)
            self.cards[sid] = c
            g.addWidget(c, 0, k)
            g.setColumnStretch(k, 6 if sid == S.BMS else 5)
        lay.addLayout(g)
        # 工具条
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("搜索 EAN、品名、编号"))
        self.search.setFixedWidth(260)
        self.search.textChanged.connect(lambda _t: self.ctl.render())
        bar.addWidget(self.search)
        from page_kit import Seg
        self.seg = Seg([(k, tr(v)) for k, v in VIEWS], "ordered",
                       tip=tr("订了的 = 现在有箱数的商品；全部商品 = 这家供应商 SCHEDA 里的全部（要加商品就在这里改箱数）；"
                              "改过的 = 和程序上次写进去的不一样的；要核对 = 数量 / 金额要看一下的"))
        self.seg.changed.connect(self._set_view)
        bar.addWidget(self.seg)
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        bar.addWidget(self.count)
        bar.addStretch()
        exp = QPushButton(tr("导出 Excel"))
        exp.clicked.connect(lambda: self.ctl.export(self, f"修改订单_{m['supplier']}.xlsx", tr("修改订单")))
        bar.addWidget(exp)
        lay.addLayout(bar)
        # 表格
        heads = [tr("商品"), "EAN", tr("编号"), tr("箱规"), tr("件价")] + [S.STORE_SHEETS[s] for s in SIDS] + \
            [tr("合计箱"), tr("金额 €"), tr("要核对")]
        self.t = QTableWidget(0, len(heads))
        self.t.setHorizontalHeaderLabels(heads)
        self.t.verticalHeader().setVisible(False)
        self.t.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.t.setSelectionMode(QAbstractItemView.SingleSelection)
        self.t.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        hh = self.t.horizontalHeader()
        for c in range(len(heads)):
            hh.setSectionResizeMode(c, QHeaderView.Interactive)
        widths = {C_NAME: 300, C_EAN: 120, C_CODE: 80, C_PACK: 56, C_PRICE: 64, C_TOT: 64, C_AMT: 84, C_FLAG: 200}
        for c, w in widths.items():
            self.t.setColumnWidth(c, w)
        self.col_sid = {C_STORE0 + k: sid for k, sid in enumerate(SIDS)}
        for c in self.col_sid:
            self.t.setColumnWidth(c, 104)
        hh.setStretchLastSection(True)
        self.t.setColumnHidden(C_CODE, True)
        from erp_widgets import StepperDelegate, TableSortFilter
        base = _BoxDelegate(self)
        for c, sid in self.col_sid.items():
            StepperDelegate.install(self.t, c, base=base,
                                    value=lambda idx: float(self.boxes(idx.data(Qt.UserRole), self.col_sid[idx.column()]) or 0)
                                    if idx.data(Qt.UserRole) is not None else 0.0,
                                    on_step=lambda idx, q: idx.data(Qt.UserRole) is not None and
                                    self.set_boxes(idx.data(Qt.UserRole), self.col_sid[idx.column()], q))
        import product_images as PI
        PI.add_thumbs(self.t, C_NAME, C_EAN, settings)
        self.ctl = TableSortFilter(self.t, lambda: len(self.rows), self._text, self._fill, key=self._key, hide=self._hidden,
                                   numeric=tuple(range(C_PACK, C_AMT + 1)))
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("显示 {0} / {1}", n, tot)))
        try:
            cfg = settings.setdefault("order_edit", {})
            from settings import save_settings
            self.ctl.remember(cfg, "cols", lambda: save_settings(settings))
        except Exception:
            pass
        lay.addWidget(self.t, 1)
        # 下面
        foot = QHBoxLayout()
        self.n_chip = chip("", "warn")
        foot.addWidget(self.n_chip)
        self.total_lbl = QLabel("")
        self.total_lbl.setObjectName("Muted")
        foot.addWidget(self.total_lbl)
        foot.addStretch()
        b_reset = QPushButton(tr("恢复为打开时"))
        b_reset.setToolTip(tr("去掉这次在窗口里改的（同事在 Excel 里改的照样带着）"))
        b_reset.clicked.connect(self._reset)
        foot.addWidget(b_reset)
        b_cancel = QPushButton(tr("取消"))
        b_cancel.clicked.connect(self.reject)
        foot.addWidget(b_cancel)
        from erp_widgets import CountButton
        self.b_ok = CountButton(tr("确认并重新写入"), 0)
        self.b_ok.setObjectName("Primary")
        self.b_ok.clicked.connect(self._apply)
        foot.addWidget(self.b_ok)
        lay.addLayout(foot)
        self.resize(1320, 780)
        from erp_widgets import fit_to_screen
        fit_to_screen(self)
        self._refresh(full=True)

    # ------------------------------------------------------------- 数据
    def boxes(self, i, sid):
        return (self.lines.get(sid) or {}).get(self.rows[i], 0) if i is not None else 0

    def _base(self, sid, row):
        return (self.state["base"].get(sid) or {}).get(row, 0)

    def _key_of(self, sid):
        return OE.key_of(sid, self.dest.get(sid))

    def _locked(self, sid):
        k = self._key_of(sid)
        k0 = OE.key_of(sid, self.state["dest0"].get(sid))
        sent = self.state["sent"]
        return any(x in sent and x not in self.unlocked for x in (k, k0) if x is not None)

    def _sent_key(self, sid):
        k0 = OE.key_of(sid, self.state["dest0"].get(sid))
        return k0 if k0 in self.state["sent"] else None

    def set_boxes(self, i, sid, q):
        if i is None or sid is None or self._locked(sid):
            return
        q = max(0.0, float(q))
        q = int(q) if q.is_integer() else round(q, 9)
        row = self.rows[i]
        ln = self.lines.setdefault(sid, {})
        if q:
            ln[row] = q
        else:
            ln.pop(row, None)
        self._refresh(rows=[i])

    def set_dest(self, sid, k):
        k = None if k == "none" else k
        if self._sent_key(sid) is not None:
            self.cards[sid].seg.set_current({"direct": "direct", "bms": "bms"}.get(self.dest.get(sid), "none"))
            QMessageBox.information(self, tr("修改订单"), tr("{0} 的单已经发给供应商了，不能改直送 / BMS（要改先在采购订单跟踪处理这张单）",
                                                             OE.store_name(sid)))
            return
        if k:
            self.dest[sid] = k
        else:
            self.dest.pop(sid, None)
        self._refresh(full=True)

    def unlock(self, key):
        nm = OE.key_name(key)
        if QMessageBox.question(self, tr("解锁修改"),
                                tr("{0} 的单已经发给供应商了。\n\n解锁以后只能改箱数，不能改直送 / BMS，也不能改成 0 箱"
                                   "（要取消请到采购订单跟踪取消）。\n写入后订单跟踪这张单标「改过 · 要重发」，要重新发送订单邮件给供应商。\n\n解锁？",
                                   nm)) != QMessageBox.Yes:
            return
        self.unlocked.add(key)
        self._refresh(full=True)

    # ------------------------------------------------------------- 表格
    def _row_vals(self, i):
        row = self.rows[i]
        it = self.state["items"][row]
        vals = [it.get("desc") or "", str(it.get("ean") or ""), str(S.item_code(it) or ""), _num(it.get("pack")),
                f"{float(it.get('price') or 0):.2f}"]
        tot = amt = 0.0
        flags = []
        for sid in SIDS:
            n = self.boxes(i, sid)
            vals.append(_num(n) if n else "")
            if n and self.dest.get(sid):
                tot += n
                amt += n * (it.get("pack") or 1) * (it.get("price") or 0)
            old = self._base(sid, row)
            if n != old:
                flags += [f"{S.STORE_SHEETS[sid]} {x}" for x in OE.cell_flags(self.state, sid, row, old, n)]
        vals += [_num(tot) if tot else "", f"{amt:,.2f}" if amt else "", "；".join(flags)]
        return vals, flags

    def _text(self, i, c):
        return self._row_vals(i)[0][c]

    def _key(self, i, c):
        v = self._text(i, c)
        if C_PACK <= c <= C_AMT:
            try:
                return float(v.replace(",", "")) if v else 0.0
            except ValueError:
                return 0.0
        return v.lower()

    def _hidden(self, i):
        row = self.rows[i]
        q = self.search.text().strip().lower()
        if q:
            it = self.state["items"][row]
            if q not in f"{it.get('desc') or ''} {it.get('ean') or ''} {S.item_code(it) or ''}".lower():
                return True
        if self.view == "all":
            return False
        has = any((self.lines.get(s) or {}).get(row) for s in SIDS)
        if self.view == "ordered":
            return not has and not any(self._base(s, row) for s in SIDS)
        if self.view == "changed":
            return not any((self.lines.get(s) or {}).get(row, 0) != self._base(s, row) for s in SIDS)
        return not self._row_vals(i)[1]

    def _fill(self, i, k):
        vals, flags = self._row_vals(i)
        row = self.rows[i]
        bold = QFont(self.t.font())
        bold.setBold(True)
        for c, v in enumerate(vals):
            it = QTableWidgetItem(v)
            it.setData(Qt.UserRole, i)
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            if C_PACK <= c <= C_AMT:
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter if c not in self.col_sid else Qt.AlignCenter)
            if c in self.col_sid:
                sid = self.col_sid[c]
                n, old, n0 = self.boxes(i, sid), self._base(sid, row), (self.lines0.get(sid) or {}).get(row, 0)
                if not self._locked(sid):
                    it.setFlags(it.flags() | Qt.ItemIsEditable)
                else:
                    it.setForeground(QColor(T("faint")))
                    it.setToolTip(tr("已经发给供应商了（锁住）：要改先点上面卡片里的「解锁修改」"))
                if not self.dest.get(sid) and n:
                    it.setForeground(QColor(T("faint")))
                    it.setToolTip(tr("这家店去向是「不订」，这几箱不会写进订单"))
                if n != old:
                    it.setBackground(QColor(T("warn_soft")))
                    it.setFont(bold)
                    tip = tr("原来 {0:g} 箱", old)
                    if n0 != old and n == n0:
                        tip += tr("（同事在 Excel 里改的）")
                    days = OE.cover_after(self.state, sid, row, n)
                    if days is not None and days != float("inf"):
                        tip += "\n" + tr("订后够卖 {0:.0f} 天", days)
                    it.setToolTip(tip)
                elif not it.toolTip():
                    days = OE.cover_after(self.state, sid, row, n)
                    if days is not None and days != float("inf"):
                        it.setToolTip(tr("订后够卖 {0:.0f} 天", days))
            if c == C_FLAG and flags:
                it.setForeground(QColor(T("err")))
                it.setToolTip("\n".join(flags))
            if c == C_NAME:
                it.setToolTip(f"{v}\nEAN {vals[C_EAN]} · {vals[C_CODE]}")
                if not any(self._base(s, row) for s in SIDS) and any((self.lines.get(s) or {}).get(row) for s in SIDS):
                    it.setForeground(QColor(T("accent")))
                    it.setToolTip(it.toolTip() + "\n" + tr("新加的商品（原来不在订单里）"))
            self.t.setItem(k, c, it)

    def _set_view(self, k):
        self.view = k
        self.ctl.render()

    # ------------------------------------------------------------- 刷新
    def _refresh(self, rows=None, full=False):
        self.res = OE.build(self.state, self.lines, self.dest, self.unlocked)
        if full or rows is None:
            self.ctl.render()
        else:
            ks = [k for k in range(self.t.rowCount()) if self.ctl.row_at(k) in set(rows)]
            for k in ks:
                self._fill(self.ctl.row_at(k), k)
        self._paint_cards()
        self._paint_headers()
        n = len(self.res["cells"]) + len(self.res["moves"])
        n_mine = sum(1 for sid in set(self.lines) | set(self.lines0) for r in
                     set(self.lines.get(sid) or {}) | set(self.lines0.get(sid) or {})
                     if (self.lines.get(sid) or {}).get(r, 0) != (self.lines0.get(sid) or {}).get(r, 0)) + \
            sum(1 for sid in set(self.dest) | set(self.dest0) if self.dest.get(sid) != self.dest0.get(sid))
        from erp_widgets import set_chip
        set_chip(self.n_chip, tr("改了 {0} 处", n), "warn")
        self.n_chip.setVisible(bool(n))
        new_total = sum(t["amount"] for t in self.res["totals"].values())
        d = new_total - self.base_total
        self.total_lbl.setText(tr("采购总额 €{0:,.2f} → €{1:,.2f}（{2}€{3:,.2f}）", self.base_total, new_total,
                                  "+" if d >= 0 else "−", abs(d)) if abs(d) >= 0.005 else
                               tr("采购总额 €{0:,.2f}", new_total))
        self.b_ok.set_count(n or None)
        self.b_ok.setEnabled(bool(n) and not self.res["errors"])
        self.b_ok.setToolTip("\n".join(self.res["errors"][:8]) if self.res["errors"] else "")
        self.seg.set_text("ordered", tr("订了的"))
        self.seg.set_text("changed", tr("改过的") + (f" {n_mine}" if n_mine else ""))
        n_flag = len(self.res["flags"])
        self.seg.set_text("check", tr("要核对") + (f" {n_flag}" if n_flag else ""))
        self._n_mine = n_mine

    def _paint_headers(self):
        for c, sid in self.col_sid.items():
            hi = self.t.horizontalHeaderItem(c)
            d = self.dest.get(sid)
            f = hi.font()
            f.setBold(self.focus is not None and (self._key_of(sid) == self.focus or sid == self.focus))
            hi.setFont(f)
            hi.setForeground(QColor(T("accent") if f.bold() else T("head") if d else T("faint")))
            hi.setToolTip(tr("去向：{0}", tr(OE.DEST_TEXT[d])) + ("\n" + tr("点进来的那张单") if f.bold() else ""))

    def _paint_cards(self):
        res = self.res
        orders = self.state["orders"]
        sent = self.state["sent"]
        n_draft = sum(1 for o in orders.values() if not o["sent"])
        from erp_widgets import set_chip
        set_chip(self.head_chip, tr("{0} 张待登记，可以改", n_draft) if not sent else
                 tr("{0} 张待登记 · {1} 张已发出（锁住）", n_draft, len(sent)), "accent" if not sent else "warn")
        for key, c in self.cards.items():
            if key == S.BMS:
                t = res["totals"].get(S.BMS)
                stores = "、".join(OE.store_name(s) for s in (t or {}).get("stores", []))
                c.name.setText(tr("BMS 单") + (f"（{stores}）" if stores else ""))
                c.name.setToolTip(stores)
            else:
                t = res["totals"].get(key) if self.dest.get(key) == OE.DIRECT else None
                c.seg.set_current({"direct": "direct", "bms": "bms"}.get(self.dest.get(key), "none"))
            # 订单跟踪的状态
            okey = key if key == S.BMS else (key if self.dest.get(key) == OE.DIRECT else None)
            o = orders.get(okey) if okey is not None else None
            if key != S.BMS and self.dest.get(key) == OE.BMS_DEST:
                set_chip(c.state, tr("在 BMS 单里"), "warn")
            elif o is None:
                set_chip(c.state, tr("新单") if t else tr("没有单"), "accent" if t else "gray")
            elif o["sent"]:
                set_chip(c.state, tr("已发出") + (" · " + tr("已解锁") if okey in self.unlocked else " 🔒"), "ok")
            else:
                set_chip(c.state, tr("待登记"), "gray")
            # 金额 / 起订量
            box = sum((self.lines.get(key) or {}).values()) if key != S.BMS else 0
            if t:
                c.amt.setText(tr("{0:g} 箱 · €{1:,.2f}", t["colli"], t["amount"]))
                c.amt.setStyleSheet(c.amt.styleSheet().split("color:")[0] + f"color:{T('warn') if key == S.BMS else T('text')};")
                gap = OE.moq_gap(self.state, t)
                c.note.setText(("✓ " + tr("够起订量")) if t["ok"] else ("⚠ " + tr("不够起订量：{0}", gap)))
                c.note.setStyleSheet(f"font-size:11px; color:{T('ok') if t['ok'] else T('err')};")
            elif key != S.BMS and self.dest.get(key) == OE.BMS_DEST:
                bt = res["totals"].get(S.BMS)
                sh = (bt or {}).get("shares", {}).get(key)
                c.amt.setText(tr("{0:g} 箱 · €{1:,.2f}", box, sh or 0) if box else "—")
                c.note.setText(tr("算进 BMS 那张单"))
                c.note.setStyleSheet(f"font-size:11px; color:{T('muted')};")
            else:
                c.amt.setText("—")
                ign = res["ignored"].get(key) if key != S.BMS else None
                c.note.setText(tr("填了 {0:g} 箱，去向是「不订」不会写进订单", ign) if ign else
                               tr("加了箱数再选去向") if key != S.BMS else tr("没有门店并进 BMS"))
                c.note.setStyleSheet(f"font-size:11px; color:{T('warn') if ign else T('faint')};")
            sk = key if key == S.BMS else self._sent_key(key)
            c.unlock.setVisible(sk is not None and sk in sent and sk not in self.unlocked and (key == S.BMS or sk == key))
            if c.seg is not None:
                c.seg.setEnabled(self._sent_key(key) is None)
            focus = self.focus is not None and (key == self.focus or (key != S.BMS and self._key_of(key) == self.focus
                                                                      and self.focus != S.BMS))
            c.setStyleSheet(f"#Panel {{ border:2px solid {T('accent')}; }}" if focus else "")

    # ------------------------------------------------------------- 按钮
    def _reset(self):
        self.lines = {sid: dict(v) for sid, v in self.lines0.items()}
        self.dest = dict(self.dest0)
        self.unlocked = set()
        self._refresh(full=True)

    def _apply(self):
        res = self.res
        if res["errors"]:
            QMessageBox.warning(self, tr("修改订单"), "\n".join(res["errors"][:10]))
            return
        if not res["changed"]:
            return
        pt = OE.plan_text(self.state, res)
        m = res["meta"]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning if res["flags"] else QMessageBox.Question)
        box.setWindowTitle(tr("修改订单"))
        box.setText(tr("把 {0} 的订单按改好的重新写入？", m["supplier"]))
        txt = tr("订单文件（原来的先备份到 _programma\\_备份）：") + "\n" + "\n".join("· " + x for x in pt["files"])
        txt += "\n\n" + tr("采购订单跟踪（共享，所有同事都看得到；PIANO 程序下次同步时写进去）：") + "\n" + \
            ("\n".join("· " + x for x in pt["orders"]) if pt["orders"] else "· " + tr("金额、箱数都没变"))
        txt += "\n\n" + tr("配货汇总表：这家的几行跟着改，旁边写「已修改 日期 时间」。做完状态栏可以「撤销」。")
        if res["resend"]:
            txt += "\n\n" + tr("已经发给供应商、这次改了的：{0}。写完要重新发送订单邮件（订单跟踪里标「改过 · 要重发」）。",
                               "、".join(OE.key_name(k) for k in res["resend"]))
        if res["flags"]:
            txt += "\n\n" + tr("要审核：") + "\n" + "\n".join("· " + x for x in res["flags"][:10]) + \
                ("\n…" if len(res["flags"]) > 10 else "")
        if res["warns"]:
            txt += "\n\n" + "\n".join("· " + x for x in res["warns"])
        box.setInformativeText(txt)
        ok = box.addButton(tr("重新写入"), QMessageBox.AcceptRole)
        box.addButton(tr("取消"), QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not ok:
            return
        from erp_widgets import BusyDialog
        import commands as CMD
        st, state = self.st, self.state
        out, err = BusyDialog.run(self, tr("修改订单"), tr("正在重新写入 {0} 的订单文件…", m["supplier"]),
                                  lambda: CMD.order_edit_apply(st, state, res))
        if err:
            QMessageBox.warning(self, tr("修改订单"), tr("没写成：{0}", err))
            return
        self.result_out = out
        if out.get("warns"):
            QMessageBox.information(self, tr("修改订单"), "\n".join(out["warns"]))
        if self.on_done:
            self.on_done(out, res)
        self.accept()


def open_edit(parent, settings, st, meta=None, order_id=None, focus=None, demand=None, on_done=None):
    """读好（后台 + 进度）再打开窗口。on_done(out, res) 写完以后调。返回窗口（读不了 → None，已经弹过提示）"""
    from erp_widgets import BusyDialog
    import commands as CMD
    state, err = BusyDialog.run(parent, tr("修改订单"), tr("正在读这次生成的订单文件…"),
                                lambda: CMD.order_edit_load(st, meta=meta, order_id=order_id, demand=demand))
    if err:
        QMessageBox.warning(parent, tr("修改订单"), tr("打不开：{0}", err))
        return None
    if focus is None and order_id and st is not None:
        for k, o in state["orders"].items():
            if o["id"] == order_id:
                focus = k
    dlg = OrderEditDialog(parent, settings, st, state, focus=focus, on_done=on_done)
    dlg.exec()
    return dlg


def toast_undo(win, st, out, supplier, after=None):
    """写完：状态栏提示 + 「撤销」"""
    import commands as CMD

    def undo():
        try:
            CMD.order_edit_undo(st, out["undo"])
        except Exception as e:
            QMessageBox.warning(win, tr("修改订单"), tr("撤销没成功：{0}", e))
            return
        if after:
            after(True)
        win.show_toast(tr("已撤销修改订单：{0}", supplier))
    msg = tr("✓ {0} 已重新写入：{1} 个文件、订单跟踪 {2} 张", supplier, len(out["files"]), out["orders"])
    if out.get("resend"):
        msg += tr(" · 要重新发送：{0}", "、".join(OE.key_name(k) for k in out["resend"]))
    win.show_toast(msg, 10000, action=(tr("撤销"), undo))
    if after:
        after(False)
