"""
商品详情栏（右边那一栏）：检查门店订货清单、总仓 / 门店采购的订货明细共用。
2026-11-07 用户：审核时看不了那么多字，只留精华、看一眼就懂；各店库存五家都列、本店高亮。

从上往下：
  头    小图 + 名称 + 一行资料（等级 · 箱规 · 件价；门店 / 供应商 / 编号 / 条码在鼠标提示）+ 商品详情 ›
  结论  判断彩色小标签 + 金额；「清单 1 → 确定 0 箱」大字；最多 3 个短标签（整句原因在鼠标提示）；
        一排四个数 库存 · 在途 · 月销 · 够卖
  每月销量  近两年 1–12 月方框，标题旁一行「今年 n 件 · 同比」
  各店库存  最上面一行 BMS 仓库库存（2026-12-03），下面五家店一家一行，正在看的店浅蓝底加粗，没货的字变淡；
            点别的门店 → 左边列表切到那家店的同一个商品（2026-12-03 第 2 次），可以直接改箱数；
            这张订单没有那家店时只在详情栏看（上面一条「正在看 … · 回到本店」）
颜色都在 show_* 里按主题现取，换深浅色后下次选中一行就对了。
"""
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QScrollArea, QWidget, QFrame, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
                               QPushButton, QToolTip, QSizePolicy)

from i18n import tr
from theme import T, NUM_FONT

SOFT = {"ok": "ok_soft", "accent": "accent_soft", "warn": "warn_soft", "err": "err_soft", "info": "info_soft",
        "violet": "violet_soft", "cyan": "cyan_soft"}


def _css(w, css):
    """套样式，和上次一样就不套（2026-12-02 用户：订货明细上下翻卡顿 —— setStyleSheet 每次要重算整个样式，
    详情栏选中一行要套 30 多次，一次 2 毫秒以上，一行就要七八十毫秒）"""
    if getattr(w, "_css_now", None) != css:
        w.setStyleSheet(css)
        w._css_now = css


class _ClickRow(QFrame):
    """各店库存的一行：设了 pick 就能点（换成看那家店）。
    按下记住、松开在这一行里才算点了，等这次鼠标事件处理完再切（2026-12-04 用户：有时候点了没反应 ——
    以前按下就在这一行自己的鼠标事件里重画整个详情栏、换表格选中行）"""
    pick = None
    _down = False

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.pick:
            self._down = True
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._down:
            self._down = False
            fn = self.pick
            if fn and self.rect().contains(e.position().toPoint()):
                from PySide6.QtCore import QTimer
                QTimer.singleShot(0, fn)
            e.accept()
            return
        super().mouseReleaseEvent(e)


def _clear(lay):
    while lay.count():
        w = lay.takeAt(0).widget()
        if w:
            w.hide()              # 马上藏起来（deleteLater 要等下一轮才删，快速上下翻时旧标签会叠在新标签下面）
            w.deleteLater()


class MonthStrip(QWidget):
    """每月销量 · 今年（设计稿）：一排 12 个小方块，卖得越多蓝色越深，还没到的月份虚线框；下面 1月 / 6月 / 12月。
    鼠标停在一格上：这个月今年几件、去年同月几件。set_data / set_message / ytd 和 erp_widgets.MonthGrid 一样"""

    def __init__(self):
        super().__init__()
        self.data, self.year, self.cur_month, self.message = {}, None, None, ""
        self.setFixedHeight(46)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_data(self, values, keys):
        self.data = {k: float(v or 0) for k, v in zip(keys or [], values or [])}
        self.year, self.cur_month = (keys[-1] if keys else (None, None))
        self.message = ""
        self.update()

    def set_message(self, text):
        self.data, self.year, self.message = {}, None, text
        self.update()

    def ytd(self):
        if self.year is None:
            return None
        y, m = self.year, self.cur_month
        cur = sum(self.data.get((y, k), 0) for k in range(1, m + 1))
        prev = sum(self.data.get((y - 1, k), 0) for k in range(1, m + 1))
        full = sum(self.data.get((y - 1, k), 0) for k in range(1, 13))
        return cur, prev, full

    def _cell(self, k):
        gap = 4
        w = (self.width() - 11 * gap) / 12.0
        return QRectF(k * (w + gap), 0, w, 26)

    def mouseMoveEvent(self, e):
        if self.year is None:
            return
        for k in range(12):
            if self._cell(k).contains(e.position()):
                m = k + 1
                if m > self.cur_month:
                    break
                a, b = self.data.get((self.year, m), 0), self.data.get((self.year - 1, m), 0)
                QToolTip.showText(e.globalPosition().toPoint(),
                                  tr("{0} 月：今年 {1:g} 件 · 去年 {2:g} 件", m, a, b) +
                                  (tr("（到今天）") if m == self.cur_month else ""), self)
                return
        QToolTip.hideText()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = self.font()
        f.setPixelSize(10)
        p.setFont(f)
        if self.year is None:
            p.setPen(QColor(T("muted")))
            f.setPixelSize(12)
            p.setFont(f)
            p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap, self.message or "")
            p.end()
            return
        mx = max([self.data.get((self.year, m), 0) for m in range(1, 13)] + [1])
        acc = QColor(T("accent"))
        for k in range(12):
            r = self._cell(k)
            m = k + 1
            if m > self.cur_month:
                pen = QPen(QColor(T("border")), 1, Qt.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 5, 5)
                continue
            v = self.data.get((self.year, m), 0)
            c = QColor(acc)
            c.setAlphaF(0.12 + 0.88 * (v / mx))
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(r, 5, 5)
        p.setPen(QColor(T("faint")))
        y = QRectF(0, 30, self.width(), 14)
        p.drawText(y, Qt.AlignLeft | Qt.AlignVCenter, tr("1月"))
        p.drawText(y, Qt.AlignHCenter | Qt.AlignVCenter, tr("6月"))
        p.drawText(y, Qt.AlignRight | Qt.AlignVCenter, tr("12月"))
        p.end()


class ItemDrawer(QScrollArea):
    """照设计稿（2026-11-15）：头（64 图 / 两个字母的色块 + 名称 + 一行资料）· 结论卡 · 四个小方块 · 每月销量一排 · 各店库存"""

    def __init__(self, width=340, on_more=None):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFixedWidth(width)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        d = QWidget()
        d.setObjectName("Drawer")
        v = QVBoxLayout(d)
        v.setContentsMargins(20, 20, 20, 20)
        v.setSpacing(16)
        # 正在看别的门店（2026-12-03 用户：点各店库存里的别的门店，详情栏换成那家店的数据）
        self.viewbar = QFrame()
        self.viewbar.setObjectName("DrawerView")
        vb = QHBoxLayout(self.viewbar)
        vb.setContentsMargins(12, 6, 6, 6)
        vb.setSpacing(8)
        self.view_lbl = QLabel("")
        self.view_lbl.setWordWrap(True)
        self.view_back = QPushButton(tr("回到本店"))
        self.view_back.setObjectName("Link")
        self.view_back.setCursor(Qt.PointingHandCursor)
        self.view_back.clicked.connect(lambda: self._on_back() if self._on_back else None)
        vb.addWidget(self.view_lbl, 1)
        vb.addWidget(self.view_back, 0, Qt.AlignVCenter)
        self.viewbar.hide()
        self._on_back = None
        v.addWidget(self.viewbar)
        # 头
        head = QHBoxLayout()
        head.setSpacing(14)
        box = QFrame()
        box.setFixedSize(64, 64)
        self.ph = QLabel("", box)                 # 没有图：名字头两个字母
        self.ph.setGeometry(0, 0, 64, 64)
        self.ph.setAlignment(Qt.AlignCenter)
        self.img = QLabel(box)
        self.img.setGeometry(0, 0, 64, 64)
        self.img.setAlignment(Qt.AlignCenter)
        self.img.hide()
        head.addWidget(box, 0, Qt.AlignTop)
        hv = QVBoxLayout()
        hv.setSpacing(4)
        self.title = QLabel(tr("选中一行查看详情"))
        self.title.setWordWrap(True)
        self.sub = QLabel("")
        self.sub.setWordWrap(True)
        self.sub.setTextInteractionFlags(Qt.TextSelectableByMouse)     # 条码 / 编号能选中复制
        hv.addWidget(self.title)
        hv.addWidget(self.sub)
        self.more = None
        if on_more:
            self.more = QPushButton(tr("商品详情 ›"))
            self.more.setObjectName("Link")
            self.more.setStyleSheet("padding:0; font-size:12px;")
            self.more.setCursor(Qt.PointingHandCursor)
            self.more.setToolTip(tr("入库记录、每天销量、各店库存（双击表格里的商品也能打开）"))
            self.more.clicked.connect(on_more)
            hv.addWidget(self.more, 0, Qt.AlignLeft)
        hv.addStretch()
        head.addLayout(hv, 1)
        v.addLayout(head)
        # 结论卡
        self.dec = QFrame()
        self.dec.setObjectName("DrawerCard")
        dv = QVBoxLayout(self.dec)
        dv.setContentsMargins(16, 16, 16, 16)
        dv.setSpacing(12)
        top = QHBoxLayout()
        self.verdict = QLabel("")
        self.amount = QLabel("")
        top.addWidget(self.verdict)
        top.addStretch()
        top.addWidget(self.amount)
        dv.addLayout(top)
        self.boxes = QLabel("—")
        self.boxes.setTextFormat(Qt.RichText)
        dv.addWidget(self.boxes)
        tw = QWidget()
        tw.setFixedHeight(24)            # 没有标签时也留着这一行：结论卡高度不变，下面各店那几行不会上下跳（双击会点到旁边那家）
        self.tags = QHBoxLayout(tw)
        self.tags.setContentsMargins(0, 0, 0, 0)
        self.tags.setSpacing(6)
        dv.addWidget(tw)
        self.sep = QFrame()
        self.sep.hide()
        v.addWidget(self.dec)
        # 四个小方块
        g = QGridLayout()
        g.setHorizontalSpacing(8)
        self.stats = []
        self.tiles = []
        for i, lab in enumerate((tr("库存"), tr("在途"), tr("月销"), tr("够卖"))):
            tile = QFrame()
            tile.setObjectName("DrawerTile")
            tv = QVBoxLayout(tile)
            tv.setContentsMargins(10, 10, 6, 10)
            tv.setSpacing(3)
            a = QLabel(lab)
            b = QLabel("—")
            b.setTextFormat(Qt.RichText)
            tv.addWidget(a)
            tv.addWidget(b)
            g.addWidget(tile, 0, i)
            g.setColumnStretch(i, 1)
            self.stats.append((a, b))
            self.tiles.append(tile)
        v.addLayout(g)
        # 每月销量
        mv = QVBoxLayout()
        mv.setSpacing(8)
        hl = QHBoxLayout()
        self.months_title = QLabel(tr("每月销量 · 近两年"))
        self.months_title.setToolTip(tr("今年在上、去年在下，方框里是这个月卖了几件，卖得越多底色越深"))
        self.months_note = QLabel("")
        self.months_note.setMaximumWidth(width - 150)
        hl.addWidget(self.months_title)
        hl.addStretch()
        hl.addWidget(self.months_note)
        mv.addLayout(hl)
        from erp_widgets import MonthGrid       # 2026-11-16 用户：要近两年方框、数量写在方框里（MonthStrip 留着不用）
        self.months = MonthGrid()
        mv.addWidget(self.months)
        v.addLayout(mv)
        # 各店库存
        ov = QVBoxLayout()
        ov.setSpacing(6)
        self.stores_title = QLabel(tr("各店库存") + " ⓘ")
        self._stores_tip = tr("BMS 仓库和五家门店的库存、这次订几箱；蓝底是详情栏正在显示的门店")
        self.stores_title.setToolTip(self._stores_tip)
        ov.addWidget(self.stores_title)
        sw = QWidget()
        # 各店那几行要能点：里面的字不让全程序的「文字可选中」（erp_widgets.CopyHelper）做成可选 ——
        # 不然鼠标按在店名 / 数字上被文字拿去选中，这一行收不到，点了没反应（2026-12-04 用户电脑真鼠标复现：125 次 49 次没反应）
        sw.setProperty("noTextSelect", True)
        self.stores = QVBoxLayout(sw)
        self.stores.setContentsMargins(0, 0, 0, 0)
        self.stores.setSpacing(2)
        ov.addWidget(sw)
        # 凑 BMS 这个商品合计几箱、差几件凑满（2026-12-04 用户：用小数凑整箱时一眼看到）
        self.bms_note = QLabel("")
        self.bms_note.setWordWrap(True)
        self.bms_note.hide()
        ov.addWidget(self.bms_note)
        v.addLayout(ov)
        v.addStretch()
        d.setMaximumWidth(width)
        self.setWidget(d)
        self._paint_static()

    def _paint_static(self):
        """跟主题走的固定样式（每次选中一行都重套一次：换深浅色后马上对）"""
        key = tuple(T(k) for k in ("bg", "side", "surface2", "line", "border", "muted", "head"))
        if getattr(self, "_static_key", None) == key:
            return                                   # 主题没变：不重套（套样式很慢）
        self._static_key = key
        num = f'font-family:"{NUM_FONT}";'
        self.widget().setStyleSheet(
            f"#Drawer {{ background:{T('side') if T('bg') == '#070B14' else T('surface2')}; border:none; border-left:1px solid {T('line')}; }} "
            f"#DrawerCard {{ background:{T('surface2')}; border:1px solid {T('border')}; border-radius:14px; }} "
            f"#DrawerTile {{ background:{T('surface2')}; border:1px solid {T('line')}; border-radius:10px; }} "
            f"#DrawerView {{ background:{T('warn_soft')}; border:1px solid {T('warn')}; border-radius:10px; }}")
        self.view_lbl.setStyleSheet(f"font-size:12px; font-weight:600; color:{T('text')}; background:transparent;")
        self.title.setProperty("base", f"font-size:15px; font-weight:600; background:transparent;")
        self.sub.setStyleSheet(f"font-size:12px; color:{T('muted')}; background:transparent;")
        self.amount.setStyleSheet(f"{num} color:{T('head')}; background:transparent;")
        for a, b in self.stats:
            a.setStyleSheet(f"font-size:11px; color:{T('muted')}; background:transparent;")
        for lb in (self.months_title, self.stores_title):
            lb.setStyleSheet(f"font-size:12px; color:{T('muted')}; background:transparent;")
        self.months_note.setStyleSheet(f"{num} font-size:12px; color:{T('head')}; background:transparent;")

    # ---------- 头 ----------
    def show_head(self, name, short, tip="", ean=None, settings=None, red=False):
        import product_images as PI
        self._paint_static()
        self.title.setText(name or "")
        _css(self.title, "font-size:15px; font-weight:600; background:transparent;" + (f" color:{T(red if isinstance(red, str) else 'err')};" if red else ""))
        self.sub.setText(short or "")
        self.title.setToolTip(tip)
        self.sub.setToolTip(tip)
        letters = "".join(ch for ch in (name or "") if ch.isalnum())[:2].upper()
        self.ph.setText(letters)
        _css(self.ph, f"background:{T('accent_soft')}; color:{T('accent')}; border-radius:14px; "
                              f"font-size:18px; font-weight:700;")
        PI.set_label_image(self.img, ean, 64, settings)

    # ---------- 结论 ----------
    def show_decision(self, verdict, tok, amount, left, right, right_tok=None, extra=""):
        """left / right = (标签, 箱数)：例如 (清单, 1) → (确定, 0)；extra = 第二行小字（调货等）"""
        self.verdict.setText(verdict or "")
        self.verdict.setVisible(bool(verdict))
        _css(self.verdict, f"font-weight:500; font-size:12px; color:{T(tok)}; background:{T(SOFT.get(tok, 'track'))};"
                                   " border-radius:11px; padding:3px 10px;")
        self.amount.setText(f"€{amount:,.2f}" if amount and amount > 0 else "")
        big = f"font-family:'{NUM_FONT}'; font-size:26px; font-weight:600; color:{T('text')};"
        dim = f"font-size:14px; color:{T('muted')};"

        def n(v):          # 小数箱数（凑 BMS 拼箱）留两位：0.333333 → 0.33（以前整数格式显示成 0）
            if isinstance(v, (int, float)):
                return f"{v:,.0f}" if float(v).is_integer() else f"{round(v, 2):g}"
            return str(v)
        rc = T(right_tok) if right_tok else T("text")
        html = (f"<span style='{dim}'>{left[0]}</span> <span style='{big}'>{n(left[1])}</span>"
                f"<span style='font-size:22px; color:{T('accent')};'>&nbsp;→&nbsp;</span>"
                f"<span style='{dim}'>{right[0]}</span> <span style='{big} color:{rc};'>{n(right[1])}</span>"
                f" <span style='{dim}'>{tr('箱')}</span>")
        if extra:
            html += f"<br><span style='{dim}'>{extra}</span>"
        self.boxes.setText(html)

    def show_tags(self, tags, reasons):
        """最多 3 个短标签 [(文字, 颜色 token)]；整句原因放鼠标提示。标签控件重复用（不每次删了重建、重套样式）"""
        shown = [(t_, k_) for t_, k_ in tags[:3]] + ([(f"+{len(tags) - 3}", "muted")] if len(tags) > 3 else [])
        pool = self.__dict__.setdefault("_tag_pool", [])
        if not pool:
            _clear(self.tags)
            for _ in range(4):
                c = QLabel("")
                c.setCursor(Qt.WhatsThisCursor)
                c.hide()
                self.tags.addWidget(c, 0, Qt.AlignLeft)
                pool.append(c)
            self.tags.addStretch(1)
        bg = T('side_active') if T('bg') == '#070B14' else T('track')
        for k, c in enumerate(pool):
            if k >= len(shown):
                c.hide()
                continue
            text, tok = shown[k]
            col = T(tok) if tok in ("err", "warn") else T("head")
            c.setText(text)
            _css(c, f"color:{col}; background:{bg}; border-radius:6px; padding:3px 9px; font-size:12px;")
            c.setFixedSize(c.fontMetrics().horizontalAdvance(text) + 22, 24)
            c.setToolTip(reasons)
            c.show()
        self.dec.setToolTip(reasons)

    def show_stats(self, inv=None, transit_boxes=0, transit_pcs=0, monthly="", cover="", cover_tok=None,
                   cover_label=None, cover_tip=""):
        """一排四个数；inv 是 None = 数据库没有 → 全写 —"""
        (la, va), (lb, vb), (lc, vc), (ld, vd) = self.stats
        if inv is None:
            for _, b in self.stats:
                b.setText("—")
                _css(b, "")
            ld.setText(tr("够卖"))
            return
        unit = f"<span style='font-size:11px; font-weight:400; color:{T('muted')};'>%s</span>"
        base = f"font-family:'{NUM_FONT}'; font-size:15px; font-weight:600; background:transparent;"
        va.setText(f"{inv:g}")
        _css(vc, base)
        _css(va, base + (f"color:{T('warn')};" if inv < 0 else ""))
        va.setToolTip(tr("账面负数，计算时当 0") if inv < 0 else tr("件"))
        if transit_boxes:
            vb.setText(f"{transit_boxes:g}" + unit % tr("箱"))
        elif transit_pcs:
            vb.setText(f"{transit_pcs:g}" + unit % tr("件"))
        else:
            vb.setText("—")
        _css(vb, base + (f"color:{T('info')};" if transit_boxes or transit_pcs else f"color:{T('faint')};"))
        vb.setToolTip(tr("已经订了还没到货：{0:g} 件", transit_pcs) if transit_pcs else tr("没有在途"))
        vc.setText(monthly or "0")
        vc.setToolTip(tr("件 / 月"))
        ld.setText(cover_label or tr("够卖"))
        vd.setText((cover or "0") + unit % tr("天"))
        _css(vd, base + (f"color:{T(cover_tok)};" if cover_tok in ("err", "warn") else ""))
        vd.setToolTip(cover_tip)

    # ---------- 每月销量 ----------
    def months_message(self, text, note=""):
        self.months.set_message(text)
        self.months.setToolTip(note or "")
        self.months_note.setText("ⓘ" if note else "")      # 原因（常是数据库报错的原文）只放鼠标提示，不把英文报错摆在界面上
        self.months_note.setToolTip(note or "")

    def show_months(self, vals, keys):
        self.months.set_data(vals, keys)
        cur, prev, full = self.months.ytd()
        m = keys[-1][1]
        note = tr("今年 {0:g} 件", round(cur, 1)) + " · " + (tr("同比 {0:+.0%}", cur / prev - 1) if prev else tr("去年同期 0"))
        self.months_note.setText(note)
        self.months_note.setToolTip(tr("今年 1–{0} 月 {1:g} 件，去年同期 {2:g} 件，去年全年 {3:g} 件",
                                       m, round(cur, 1), round(prev, 1), round(full, 1)))

    # ---------- 正在看哪家店 ----------
    def show_viewing(self, name=None, home=None, on_back=None):
        """name = 正在看的别的门店（None = 看的就是本店，藏起那一条）；home = 这一行的门店；on_back = 点「回到本店」"""
        self._paint_static()
        self._on_back = on_back
        if not name:
            self.viewbar.hide()
            return
        self.view_lbl.setText(tr("正在看 {0} 的数据", name))
        self.view_lbl.setToolTip(tr("只是看，不改订货箱数；表格里选中的还是 {0} 这一行", home or ""))
        self.view_back.setToolTip(tr("回到 {0}（表格里选中的这一行的门店）", home or ""))
        self.viewbar.show()

    # ---------- 各店库存 ----------
    def _inv_w(self):
        """库存那一格的宽度：放得下「数据库没有」和「-1,234 件」，几行右边对齐"""
        f = self.font()
        f.setPointSizeF(max(f.pointSizeF(), 9.5))
        fm = QFontMetrics(f)
        return max(fm.horizontalAdvance(tr("数据库没有")), fm.horizontalAdvance("-12345 " + tr("件"))) + 6

    def show_bms_note(self, text="", tok="warn", tip=""):
        """各店库存下面一行：凑 BMS 的几家店这个商品合计几箱、差几件凑满整箱；text 空 = 不显示"""
        n = self.bms_note
        if not text:
            n.hide()
            return
        n.setText(text)
        n.setToolTip(tip)
        _css(n, f"background:{T(tok + '_soft')}; color:{T(tok)}; border-radius:8px; padding:6px 10px; "
                f"font-size:12px; font-weight:600;")
        n.show()

    def show_stores(self, rows, bms=None, on_pick=None, origin=None, route_tip=None, legend=""):
        """rows = [(店名, 库存件数 或 None（数据库没有）, 够卖天数文字, 这次订几箱, 是不是正在看的店[, 门店键[, 是不是本店[, 怎么订]]])]。
        bms = BMS 仓库库存件数（None = 没数据，不显示那一行）；on_pick(门店键) = 点了一家店（行里有门店键才能点）。
        第 7 项不给 = 正在看的就是本店。origin = 原来在审的门店键：那一行（不是正在看的时候）写「原来审的」（不加颜色）。
        第 8 项 = 这家店这次怎么订（ok / fill 直送 绿、bms_ok 凑 BMS 橙、short 这次不订 灰，和起订量检查表一样）：店名用这个颜色；
        route_tip(状态) → 鼠标提示里的一句；legend = 颜色说明（放在「各店库存」标题的鼠标提示）。
        每一行的控件重复用：只改文字，样式变了才重套（以前每选一行删掉重建五行、套十几次样式，上下翻很卡）"""
        pool = self.__dict__.setdefault("_store_pool", [])
        if not pool:
            _clear(self.stores)
            self._no_store = QLabel(tr("没有门店库存数据"))
            self._no_store.setObjectName("Faint")
            self._no_store.hide()
            self.stores.addWidget(self._no_store)
            self._bms_row = QFrame()
            h = QHBoxLayout(self._bms_row)
            h.setContentsMargins(10, 7, 10, 7)
            h.setSpacing(8)
            self._bms_n, self._bms_v = QLabel("BMS"), QLabel("")
            self._bms_v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self._bms_v.setMinimumWidth(self._inv_w())
            h.addWidget(self._bms_n, 1)
            h.addWidget(self._bms_v)
            self._bms_row.setToolTip(tr("BMS 仓库的库存（数据库里的 BMS 库存，和订单文件里 GIA.0 是同一个数）"))
            self._bms_row.hide()
            self.stores.insertWidget(0, self._bms_row)
        while len(pool) < len(rows):
            row = _ClickRow()
            h = QHBoxLayout(row)
            h.setContentsMargins(10, 7, 10, 7)
            h.setSpacing(8)
            # 店名 | 原来审的 · 订几箱 | 库存（最右边、右对齐，几家店上下对齐，2026-12-04 用户：库存放最后对齐，不然看着乱）
            n_, r_, v_ = QLabel(""), QLabel(""), QLabel("")
            r_.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            v_.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            v_.setMinimumWidth(self._inv_w())
            # 放不下时店名、中间那格先让（截掉），库存那格不被挤出右边（2026-12-04 真实屏幕 310 宽刚好塞满，没有余量）
            for lb in (n_, r_):
                lb.setMinimumWidth(24)            # 盖掉 QLabel 默认的「最小 = 整段字宽」，放不下时可以缩
            h.addWidget(n_, 1)
            h.addWidget(r_)
            h.addWidget(v_)
            self.stores.insertWidget(len(pool) + 1, row)
            pool.append((row, n_, r_, v_))
        dark = T('bg') == '#070B14'
        if bms is None:
            self._bms_row.hide()
        else:
            self._bms_v.setText(f"{bms:g} " + tr("件"))
            col = T("faint") if bms <= 0 else T("head")
            _css(self._bms_row, f"QFrame {{ background:transparent; border-bottom:1px solid {T('line')}; border-radius:0; }}")
            _css(self._bms_n, f"background:transparent; border:none; font-size:12px; font-weight:600; color:{T('text')};")
            _css(self._bms_v, f"background:transparent; border:none; font-family:'{NUM_FONT}'; font-size:12px; color:{col};")
            self._bms_row.show()
        for k, (row, n_, r_, v_) in enumerate(pool):
            if k >= len(rows):
                row.hide()
                row.pick = None
                continue
            name, inv, days, on, me = rows[k][:5]
            key = rows[k][5] if len(rows[k]) > 5 else None
            home = rows[k][6] if len(rows[k]) > 6 else me
            route = rows[k][7] if len(rows[k]) > 7 else None
            was = origin is not None and key == origin and not me
            empty = (inv is None or inv <= 0) and not on
            _css(row, f"QFrame {{ background:{T('accent_soft')}; border-radius:8px; }}" if me else
                 "QFrame { background:transparent; }")
            # 只有正在看的那家蓝字加粗有底色；本店没在看时只写「本店」两个字，颜色照普通行（第一眼分得清，2026-12-03 真实数据试过）
            col = ("#CFE0FF" if dark else T("accent")) if me else (T("faint") if empty else T("text"))
            wt = "font-weight:600;" if me else ""
            rfg = {"ok": "ok", "fill": "ok", "bms_ok": "warn", "bms_fail": "violet", "short": "muted"}.get(route)
            ncol = T(rfg) if rfg else col            # 店名：按这次怎么订上色；正在看的那家照样有底色、加粗
            nwt = "font-weight:600;" if me or route in ("ok", "fill", "bms_ok", "bms_fail") else ""
            # 2026-12-04 用户：「本店」两个字去掉（没用）；订几箱小数只留两位（0.333333 → 0.33）
            parts = []
            if was:
                parts.append(tr("原来审的"))
            elif me and not home:
                parts.append(tr("正在看"))
            if on:
                parts.append(tr("订 {0:g} 箱", round(on, 2)))
            n_.setText(name)
            _css(n_, f"background:transparent; font-size:12px; color:{ncol}; {nwt}")
            num = f"color:{col if me else (T('faint') if empty else T('head'))}; {wt}"
            r_.setText(" · ".join(parts))
            r_.setVisible(bool(parts))
            _css(r_, f"background:transparent; font-family:'{NUM_FONT}'; font-size:12px; {num}")
            v_.setText(tr("数据库没有") if inv is None else f"{inv:g} " + tr("件"))
            _css(v_, f"background:transparent; font-family:'{NUM_FONT}'; font-size:12px; {num}")
            tip = tr("够卖 {0} 天", days) if inv and inv > 0 and days else ""
            rt = route_tip(route) if route_tip and rfg else ""
            if rt:
                tip = rt + ("\n" + tip if tip else "")
            can = bool(on_pick) and key is not None and not me
            row.pick = (lambda k_=key: on_pick(k_)) if can else None
            row.setCursor(Qt.PointingHandCursor if can else Qt.ArrowCursor)
            if can:
                tip = (tip + "\n" if tip else "") + tr("点一下切到 {0} 的这个商品（左边列表也跟着切，可以直接改箱数）", name)
            if was:
                tip = tr("你原来在审 {0} 的单，点这里回去", name) + ("\n" + tip if tip else "")
            row.setToolTip(tip)
            row.show()
        self._no_store.setVisible(not rows and bms is None)
        self.stores_title.setToolTip(self._stores_tip + ("\n" + tr("点别的门店：左边列表切到那家店的这个商品，可以直接改箱数")
                                                         if on_pick else "") + ("\n" + legend if legend else ""))
