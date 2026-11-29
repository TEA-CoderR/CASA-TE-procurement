"""
「门店订货明细」窗口（2026-11-28 B）：一次 DETERSIVO 比价（结果页 / 历史记录）里门店清单的每个商品——
订了没有、订几箱、在哪家订、件价金额、没用最低价的原因；没订到的写清楚为什么。
计算在 order_detail.build（不依赖界面，有测试）；这里只管显示。

  顶上：门店 · 时间 · 方案；每家批发商一张小卡（点一下只看这家），「没订到」一张卡
  中间：全部 / 已订 / 没订到 / 不订（分段按钮）+ 供应商下拉 + 搜索；表格照表格规范（TableSortFilter + remember）
  底下：导出 Excel · 关闭
窗口可以最大化。
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QLineEdit, QFrame,
                               QHeaderView, QGridLayout)

from i18n import tr
from theme import T
import order_detail as OD

# (固定编号, 列名, 宽度, 数字列)
COLS = [
    ("row", "行", 56, True),
    ("ean", "条码", 130, False),
    ("articolo", "商品", 240, False),
    ("want", "门店清单", 110, True),
    ("status", "状态", 76, False),
    ("flag", "要核对", 120, False),
    ("supplier", "供应商", 116, False),
    ("boxes", "订几箱", 70, True),
    ("pack", "每箱件数", 76, True),
    ("pieces", "订到件数", 76, True),
    ("unit", "件价 €", 76, True),
    ("amount", "金额 €", 86, True),
    ("reason", "原因", 196, False),
    ("extra", "比最低价多 €", 96, True),
    ("cheapest", "最低价供应商", 110, False),
    ("note", "备注", 170, False),
    ("days_now", "库存够卖（天）", 100, True),
    ("days_after", "订后够卖（天）", 100, True),
    ("brand", "生产商", 160, False),
]
F = {f: c for c, (f, *_r) in enumerate(COLS)}
DEFAULT_HIDDEN = ["pack", "pieces", "cheapest", "days_now", "days_after", "brand"]   # 1366 宽的屏幕放得下
NUM = tuple(c for c, (*_a, n) in enumerate(COLS) if n)
TIPS = {
    "want": "门店清单（主订单）里这个商品要几箱；按件数订货的行写「件」",
    "boxes": "写进这家批发商订单的箱数（按这家箱规换算过）",
    "pieces": "订几箱 × 这家每箱件数",
    "amount": "订单数量 × 这家的价格（和比价结果里每家的金额一样算）",
    "extra": "这家比最低价那家多花的钱（凑起订量、方案排除、手动改）",
    "reason": "没订到：为什么没订到；已订：为什么没用最低价",
    "days_after": "（库存 + 这次订到的件数）÷ 日均",
    "flag": "只订 1–2 件（箱规、数量可能填错）或单个商品金额 ≥ €300（≥ €1,000 红字），看一下是不是哪里出问题了",
}
CHECK, MISS_CARD = "__check__", "__missing__"       # 两张特殊的小卡（不是批发商）


def _fmt(v, dec=2):
    if v is None:
        return ""
    return f"{v:,.{dec}f}"


def _days(v):
    import store_orders as SO
    return SO.days_text(v)


class OrderDetailDialog(QDialog):
    def __init__(self, win, summary, settings, ui, save):
        super().__init__(win)
        self.settings, self.ui = settings, ui
        self.setWindowTitle(tr("门店订货明细"))
        # 可以最大化（用户 2026-11-28：表格大的窗口要能放大全屏）
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
        self.data = OD.build(summary, settings)
        self.lines = self.data["lines"]
        self.status = None
        self.setStyleSheet(  # 批发商小卡：和比价结果「方案对比」的卡一样（点一下 = 选中）
            f"QPushButton#OdCard {{ background:{T('surface')}; border:1px solid {T('line')}; border-radius:12px; "
            f"text-align:left; }}"
            f"QPushButton#OdCard:hover {{ border-color:{T('accent_ring')}; }}"
            f"QPushButton#OdCard:checked {{ background:{T('accent_soft')}; border:1px solid {T('accent')}; }}")

        v = QVBoxLayout(self)
        v.setContentsMargins(20, 16, 20, 14)
        v.setSpacing(10)

        # ---- 标题：门店 · 时间 · 方案 ----
        head = QHBoxLayout()
        t = QLabel(tr("门店订货明细") + "  ⓘ")
        t.setObjectName("Section")
        t.setToolTip(tr("这次比价门店清单里每个商品：订了没有、在哪家订、订几箱、多少钱；没订到的写着原因。"
                        "点上面一家批发商只看这家；右键表头可以按列筛选、选显示哪些列"))
        head.addWidget(t)
        head.addSpacing(10)
        sub = QLabel(self._subtitle(summary))
        sub.setObjectName("Muted")
        head.addWidget(sub)
        head.addStretch()
        v.addLayout(head)

        # ---- 每家批发商一张小卡 + 没订到 ----
        self.cards = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        items = [(sp["name"], sp["name"], tr("{0} 个商品 · {1:,.0f} 箱", sp["items"], sp["boxes"]),
                  "€" + _fmt(sp["amount"], 0), None) for sp in self.data["suppliers"]]
        cn = self.data["counts"]
        if cn["missing"] or cn["skipped"]:
            rs = cn["reasons"]
            items.append((MISS_CARD, tr("没订到"), " · ".join(f"{k} {n}" for k, n in rs.items()),
                          str(cn["missing"] + cn["skipped"]), "err"))
        if cn["check"]:
            parts = ([tr("只订 1–2 件 {0}", cn["few"])] if cn["few"] else []) + \
                    ([tr("金额 ≥ €{0} {1}", OD.BIG_EUR, cn["big"])] if cn["big"] else [])
            items.append((CHECK, tr("要核对"), " · ".join(parts), str(cn["check"]), "warn"))
        per_row = 5
        for k, (key, name, line, big, tone) in enumerate(items):
            b = self._card(key, name, line, big, tone)
            grid.addWidget(b, k // per_row, k % per_row)
        for c in range(per_row):
            grid.setColumnStretch(c, 1)
        v.addLayout(grid)

        # ---- 筛选条 ----
        bar = QHBoxLayout()
        bar.setSpacing(10)
        from page_kit import Seg
        self.seg = Seg([("all", tr("全部") + f"  {cn['total']}"), (OD.ORDERED, tr("已订") + f"  {cn['ordered']}"),
                        (OD.MISSING, tr("没订到") + f"  {cn['missing']}")] +
                       ([(OD.SKIPPED, tr("不订") + f"  {cn['skipped']}")] if cn["skipped"] else []) +
                       ([(CHECK, tr("要核对") + f"  {cn['check']}")] if cn["check"] else []), "all")
        self.seg.changed.connect(self._set_status)
        bar.addWidget(self.seg)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("搜商品、条码、供应商"))
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(240)
        bar.addWidget(self.search)
        bar.addStretch()
        self.count = QLabel("")
        self.count.setObjectName("Faint")
        bar.addWidget(self.count)
        v.addLayout(bar)

        # ---- 表格 ----
        unit_word = tr("件") if self.data["pieces_mode"] else tr("箱")
        heads = [tr(h) for _f, h, _w, _n in COLS]
        heads[F["want"]] = tr("门店清单（{0}）", unit_word)
        self.t = ui.make_table(heads, numeric_cols=NUM)
        hh = self.t.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setStretchLastSection(False)
        for c, (f, _h, wd, _n) in enumerate(COLS):
            self.t.setColumnWidth(c, wd)
            if f in TIPS:
                self.t.horizontalHeaderItem(c).setToolTip(tr(TIPS[f]))
        import product_images as PI
        PI.add_thumbs(self.t, F["articolo"], F["ean"], settings)
        from erp_widgets import TableSortFilter, ColumnFilterBox
        self.ctl = TableSortFilter(self.t, lambda: len(self.lines), self._text, self._fill, key=self._key,
                                   hide=self._hidden, numeric=NUM)
        self.ctl.rendered.connect(lambda n, tot: self.count.setText(tr("{0:,} / {1:,}", n, tot)))
        cfg = settings.setdefault("order_detail", {})
        self.ctl.remember(cfg, "lines", save, [f for f, *_r in COLS], default_hidden=DEFAULT_HIDDEN)
        self.search.textChanged.connect(lambda _: self.ctl.render())
        bar.insertWidget(2, ColumnFilterBox(self.ctl, F["supplier"], tr("供应商")))
        v.addWidget(self.t, 1)

        # ---- 底部 ----
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.total = QLabel("")
        self.total.setObjectName("Muted")
        foot.addWidget(self.total, 1)
        exp = QPushButton(tr("导出 Excel"))
        exp.setToolTip(tr("导出现在显示的行（按现在的筛选和顺序）"))
        exp.clicked.connect(lambda: self.ctl.export(self, tr("门店订货明细") + ".xlsx", tr("门店订货明细")))
        close = QPushButton(tr("关闭"))
        close.clicked.connect(self.reject)
        foot.addWidget(exp)
        foot.addWidget(close)
        v.addLayout(foot)
        self.total.setText(tr("采购总额 €{0:,.2f} · {1} 家批发商 · 门店清单 {2} 个商品，订了 {3} 个",
                              self.data["amount"], len(self.data["suppliers"]), cn["total"], cn["ordered"]))

        self.resize(1300, 780)
        from erp_widgets import fit_to_screen
        fit_to_screen(self)
        self.ctl.render()

    # ---- 顶上 ----
    def _subtitle(self, s):
        import history as H
        store = H._store_of(s) or ""
        when = ((s.get("_history") or {}).get("time") or "")[:16]
        if not when and s.get("history_id"):
            try:
                when = f"{H._time_of(s['history_id']):%Y-%m-%d %H:%M}"
            except Exception:
                when = ""
        parts = [x for x in (store, when, tr("方案「{0}」", tr(s["scenario"])) if s.get("scenario") else "",
                             s.get("main_file") or "") if x]
        return " · ".join(parts)

    def _card(self, key, name, line, big, tone):
        b = QPushButton()
        b.setObjectName("OdCard")
        b.setCheckable(True)
        b.setCursor(Qt.PointingHandCursor)
        b.setMinimumHeight(68)
        b.setToolTip(tr("只看没订到的（再点一下看全部）") if key == MISS_CARD else
                     tr("只看要核对的（再点一下看全部）") if key == CHECK else tr("只看这一家（再点一下看全部）"))
        h = QHBoxLayout(b)
        h.setContentsMargins(14, 8, 14, 8)
        vv = QVBoxLayout()
        vv.setSpacing(2)
        n = QLabel(name)
        n.setStyleSheet("font-weight:600;" + (f"color:{T(tone)};" if tone else ""))
        n.setAttribute(Qt.WA_TransparentForMouseEvents)
        lb = QLabel(line)
        lb.setObjectName("Faint")
        lb.setWordWrap(True)
        lb.setAttribute(Qt.WA_TransparentForMouseEvents)
        vv.addWidget(n)
        vv.addWidget(lb)
        h.addLayout(vv, 1)
        val = QLabel(big)
        val.setStyleSheet("font-size:16px; font-weight:700;" + (f"color:{T(tone)};" if tone else ""))
        val.setAttribute(Qt.WA_TransparentForMouseEvents)
        h.addWidget(val)
        b.clicked.connect(lambda on, k=key: self._pick_card(k, on))
        self.cards[key] = b
        return b

    def _pick_card(self, key, on):
        for k, b in self.cards.items():
            if k != key:
                b.setChecked(False)
        if key in (MISS_CARD, CHECK):         # 没订到 / 要核对
            self.ctl.set_filter(F["supplier"], None)
            self._set_status((OD.MISSING if key == MISS_CARD else CHECK) if on else "all")
            return
        self.status = None
        self.seg.set_current("all")
        self.ctl.set_filter(F["supplier"], {key} if on else None)

    def _set_status(self, k):
        self.status = None if k == "all" else k
        self.seg.set_current(k)
        self.ctl.render()

    # ---- 表格 ----
    def _text(self, i, c):
        x = self.lines[i]
        f = COLS[c][0]
        if f == "row":
            return str(x["row"])
        if f == "want":
            t = f"{x['want']:g}"
            if x["want_unit"] != (tr("件") if self.data["pieces_mode"] else tr("箱")):
                t += " " + x["want_unit"]
            return t
        if f == "status":
            return x["status_text"]
        if f == "flag":
            return "、".join(t for _k, t in x["flags"])
        if f in ("boxes", "pack", "pieces"):
            return "" if x[f] is None else f"{x[f]:g}"
        if f == "unit":
            return _fmt(x["unit"], 2)
        if f == "amount":
            return _fmt(x["amount"], 2) if x["status"] == OD.ORDERED else ""
        if f == "extra":
            return f"{x['extra']:+,.2f}" if x["extra"] else ""
        if f in ("days_now", "days_after"):
            return _days(x[f]) if (f == "days_now" or x["status"] == OD.ORDERED) else ""
        return str(x.get(f) or "")

    def _key(self, i, c):
        x = self.lines[i]
        f = COLS[c][0]
        if f in ("row", "want", "boxes", "pack", "pieces", "unit", "amount", "extra", "days_now", "days_after"):
            val = x.get(f)
            if f in ("days_now", "days_after") and val is not None and val == float("inf"):
                return 1e12
            return -1e12 if val is None else float(val)
        if f == "status":
            return {OD.MISSING: 0, OD.SKIPPED: 1, OD.ORDERED: 2}[x["status"]]
        if f == "flag":                       # 金额异常 → 金额大 → 只订几件 → 没问题
            ks = {k for k, _t in x["flags"]}
            return 0 if "huge" in ks else 1 if "big" in ks else 2 if ks else 3
        return None

    def _hidden(self, i):
        x = self.lines[i]
        if self.status == CHECK:
            if not x["flags"]:
                return True
        elif self.status and x["status"] != self.status:
            return True
        q = self.search.text().strip().lower()
        if q:
            hay = " ".join((x["articolo"], x["ean"], x["supplier"], x["brand"], x["reason"])).lower()
            return q not in hay
        return False

    def _fill(self, i, k):
        x = self.lines[i]
        vals = [self._text(i, c) for c in range(len(COLS))]
        self.ui.table_set_row(self.t, k, vals)
        self.t.item(k, F["articolo"]).setToolTip(f"{x['articolo']}\nEAN {x['ean']}" +
                                                  (f"\n{x['brand']}" if x["brand"] else ""))
        st = self.t.item(k, F["status"])
        if x["status"] == OD.MISSING:
            st.setForeground(QColor(T("err")))
            self.t.item(k, F["reason"]).setForeground(QColor(T("err")))
        elif x["status"] == OD.SKIPPED:
            st.setForeground(QColor(T("muted")))
        else:
            st.setForeground(QColor(T("ok")))
        for kind, _t in x["flags"]:
            col = QColor(T("err") if kind == "huge" else T("warn"))
            self.t.item(k, F["flag"]).setForeground(col)
            for c in ((F["pieces"], F["boxes"]) if kind == "few" else (F["amount"],)):
                it = self.t.item(k, c)
                it.setForeground(col)
                f_ = it.font()
                f_.setBold(True)
                it.setFont(f_)
        if x["flags"]:
            self.t.item(k, F["flag"]).setToolTip(tr(TIPS["flag"]))
        if x["extra"] and x["extra"] > 0.005:
            self.t.item(k, F["extra"]).setForeground(QColor(T("warn")))
        if x["want_orig"] is not None:
            it = self.t.item(k, F["want"])
            it.setForeground(QColor(T("accent")))
            it.setToolTip(tr("修改分配里改过：原来是 {0:g} {1}", x["want_orig"], x["want_unit"]))
        if x["note"]:
            self.t.item(k, F["note"]).setToolTip(x["note"])
        if x["reason"]:
            self.t.item(k, F["reason"]).setToolTip(x["reason"])


def open_dialog(win, summary, settings, ui, save):
    """打开（不挡主窗口，可以一边看比价结果一边看明细）"""
    from PySide6.QtWidgets import QMessageBox
    st = (summary or {}).get("state") or {}
    if not st.get("rows"):
        QMessageBox.information(win, tr("门店订货明细"), tr("这次结果里没有商品明细（太早的记录没有存）。"))
        return None
    old = getattr(win, "_order_detail_dlg", None)
    if old is not None:
        try:
            old.close()
        except RuntimeError:
            pass
    d = OrderDetailDialog(win, summary, settings, ui, save)
    d.setAttribute(Qt.WA_DeleteOnClose)
    win._order_detail_dlg = d
    d.show()
    return d
