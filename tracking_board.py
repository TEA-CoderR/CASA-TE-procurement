"""
订单跟踪「看板」（2026-11-16 照设计稿 Orders 画板做）：
  · 五列：待登记 / 已下单 / 已确认 / 已发货 / 已到货（最近 ARRIVED_DAYS 天到的），每张单一张卡片（供应商 · 金额 / 门店 · 下单日期 / 一行提示）
  · 超期（发出后 7 个工作日还没到）/ 卡住了的单留在自己那一列，卡片左边一道红边、提示红字（2026-12-01 用户：已超期不单独一列）
  · 右边详情：状态胶囊、供应商、门店 · 下单日期、金额 / 箱数 / 预计到货、按状态的主按钮、进展时间线、订单明细 / 邮件
  · 顶上的本月小卡：已下单 / 预算、每周一根柱子、用了预算的百分比
业务判断（哪张单放哪一列、提示写什么、时间线走到哪）写成不依赖界面的函数（lane_of / card_hint / timeline / action_of），有测试。
"""
from datetime import date, timedelta

from PySide6.QtCore import Qt, Signal, QRectF, QSize, QPointF
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QFont, QFontMetrics
from PySide6.QtWidgets import (QWidget, QFrame, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QListWidget,
                               QListWidgetItem, QStyledItemDelegate, QStyle, QAbstractItemView, QSizePolicy,
                               QGridLayout, QToolButton, QToolTip, QScrollArea)

from i18n import tr

# 列：键、名字、颜色 token
LANES = (("draft", "待登记", "accent"), ("ordered", "已下单", "violet"), ("confirmed", "已确认", "cyan"),
         ("shipped", "已发货", "warn"), ("arrived", "已到货", "ok"))
ARRIVE_WD = 7             # 和 order_tracking.ARRIVE_WORKDAYS 一样（这里只用来写提示）
ARRIVED_DAYS = 14         # 「已到货」一列只放最近 14 天到的（更早的在列表里看）
LANE_TIPS = {
    "draft": "总仓采购 / 门店采购 / DETERSIVO采购生成的订单，还没发给供应商。点一张 →「发送订单邮件」",
    "ordered": "订单发出去了，还没收到供应商确认",
    "confirmed": "供应商确认了，还没发货",
    "shipped": "供应商发货了（收到 DDT）或部分到货，还没全部到",
    "arrived": "最近 14 天到货的单。超期 = 发出订单后 7 个工作日还没到，标在各列的卡片上（左边红边）",
}


def lane_of(r, today=None):
    """
    这张单放哪一列；取消的 / DETERSIVO 手填的 / 早就到了的不放。超期、卡住了的按走到哪一步放（2026-12-01 用户：已超期不单独一列）
    """
    s = r.get("status")
    if s in ("cancel", "void", "deter") or not s:
        return None
    if s == "arrived":
        arr = r.get("arrived")
        return "arrived" if arr and arr >= (today or date.today()) - timedelta(days=ARRIVED_DAYS) else None
    if s == "draft":
        return "draft"
    if s in ("shipped", "partial"):
        return "shipped"
    if s == "stuck":
        return "shipped" if r.get("shipped") or r.get("arrived") else "confirmed" if r.get("confirmed") else "ordered"
    if s in ("confirmed", "ordered"):
        return s
    return None


def is_alert(r):
    """卡片要标红的：超期了还没到，或者卡住了"""
    return bool(r.get("overdue") or r.get("status") == "stuck")


def remind_text(r):
    """催过几次：「已催 2 次 · 28/11」，没催过空"""
    rs = r.get("reminders") or []
    if not rs:
        return ""
    last = str(rs[-1].get("at") or "")[:10]
    return tr("已催 {0} 次", len(rs)) + (f" · {last[8:10]}/{last[5:7]}" if len(last) == 10 else "")


def _dm(d):
    return f"{d:%d/%m}" if d else ""


def _base_hint(r, lane):
    s = r.get("status")
    bk = r.get("booking") or {}
    if lane in ("shipped", "confirmed") and bk.get("status") in ("requested", "confirmed", "arrived", "unloading"):
        d = str(bk.get("date") or "")
        when = f"{d[8:10]}/{d[5:7]} {bk.get('time') or ''}".strip()
        return tr("预约卸货 {0}", when) + (f" · {bk['carrier']}" if bk.get("carrier") else ""), \
            ("warn" if bk.get("status") == "requested" else "accent")
    if lane == "shipped":
        if s == "partial":
            return tr("部分到货") + (f" · {_dm(r.get('arrived'))}" if r.get("arrived") else ""), "warn"
        return (tr("发货 {0}", _dm(r["shipped"])) if r.get("shipped") else tr("已发货")) + \
            (tr(" · 预计 {0}", _dm(r["expected"])) if r.get("expected") else ""), "muted"
    if lane == "confirmed":
        return (tr("确认信 {0}", _dm(r["confirmed"])) if r.get("confirmed") else tr("已确认")) + \
            (tr(" · 预计 {0}", _dm(r["expected"])) if r.get("expected") else ""), "muted"
    if lane == "ordered":
        n = r.get("wait_days") or 0               # 工作日（周末不算）：2 个工作日没确认黄、4 个红
        text = tr("邮件已发 · 等确认") if r.get("mails") or r.get("origin") == "mail" else tr("等确认")
        if n >= 1:
            text += tr(" {0} 个工作日", n)
        rt = remind_text(r)
        if rt:
            text += " · " + rt
        lv = r.get("wait_level") or (1 if r.get("pending") else 0)
        return text, ("err" if lv >= 2 else "warn" if lv else "muted")
    if lane == "arrived":
        import order_tracking as OT
        d0, arr = r.get("sent_day") or r.get("date"), r.get("arrived")
        n = OT.workdays_between(d0, arr) if d0 and arr else None
        text = tr("到货 {0}", _dm(arr)) + (tr(" · 用了 {0} 个工作日", n) if n is not None else "")
        late = bool(r.get("due") and arr and arr > r["due"] and not (r.get("expected_manual") and r.get("expected")
                                                                     and arr <= r["expected"]))
        return text, ("warn" if late else "muted")
    return "", "muted"


def card_hint(r, today=None):
    """卡片最下面一行：(文字, 颜色 token)。卡住了 / 超期的红字写在前面，后面照样写这一列平时的提示"""
    lane = lane_of(r, today)
    if lane == "draft":
        src = {"store_orders": tr("总仓采购"), "store_pdv": tr("门店采购"), "wholesale": tr("DETERSIVO采购")}.get(r.get("origin"))
        return (tr("{0}生成", src) if src else tr("还没发给供应商")), "muted"
    text, tone = _base_hint(r, lane)
    if r.get("status") == "stuck":
        return tr("卡住了") + (f" · {r['note']}" if r.get("note") else "") + (f" · {text}" if text else ""), "err"
    if r.get("overdue"):
        return tr("超期 {0} 个工作日", r.get("late_by") or 0) + (f" · {text}" if text else ""), "err"
    return text, tone


def lane_sort(lane, rs):
    """每一列里的顺序：要先处理的在上面（卡住了、超期久的最上面）"""
    far = date(9999, 1, 1)
    if lane == "draft":
        return sorted(rs, key=lambda r: (r.get("date") or far, r.get("supplier") or ""), reverse=True)
    if lane == "arrived":
        return sorted(rs, key=lambda r: (r.get("arrived") or date.min, r.get("supplier") or ""), reverse=True)
    alert = lambda r: (0 if r.get("status") == "stuck" else 1 if r.get("overdue") else 2, -(r.get("late_by") or 0))
    if lane == "ordered":
        return sorted(rs, key=lambda r: (alert(r), r.get("date") or far, r.get("supplier") or ""))
    return sorted(rs, key=lambda r: (alert(r), r.get("expected") or far, r.get("supplier") or ""))


def piano_text(r):
    """详情栏一行：这张单在 PIANO ACQUISTO MESILE 的哪一格 / 还没写进去（程序发的单发完自动写）"""
    if r.get("ref"):
        return tr("PIANO：{0}", r["ref"])
    if r.get("status") in ("draft", "void", "cancel") or r.get("origin") in ("excel", "group") or r.get("virtual"):
        return ""
    return tr("PIANO：还没写进去（Excel 没人打开时自动写）")


def action_of(r):
    """详情里的主按钮：(动作键, 按钮文字)"""
    lane = lane_of(r)
    if lane == "draft":
        return "send", tr("发送订单邮件")
    if r.get("resend") and lane in ("ordered", "confirmed"):          # 发出去以后修改过订单（2026-12-12）
        return "send", tr("重新发送订单邮件")
    if lane == "ordered":
        return "confirm", tr("标记供应商已确认")
    if lane == "confirmed":
        return "ship", tr("登记发货")
    if lane == "shipped":
        return "arrive", tr("确认收货")
    return None, ""


def order_editable(r):
    """详情里要不要「修改订单」：总仓采购生成、还没发货 / 到货 / 取消的（已发出的在窗口里锁住、可以解锁改箱数）"""
    return bool(r) and (r.get("origin") or "") == "store_orders" and bool(r.get("file")) and \
        r.get("status") in ("draft", "ordered", "confirmed", "stuck") and not r.get("shipped") and not r.get("arrived")


def changes_for(action, r, today=None):
    """主按钮要改的字段"""
    today = (today or date.today()).isoformat()
    if action == "confirm":
        return {"confirmed": today}
    if action == "ship":
        return {"shipped": today}
    if action == "arrive":
        f = {"arrived": today}
        if r.get("status") in ("partial", "stuck"):
            f["state"] = None
        return f
    return {}


def timeline(r, today=None):
    """进展：[(名字, 小字, 状态 done / now / late / todo)]，五步：生成 → 发出 → 确认 → 发货 → 到货"""
    today = today or date.today()
    s = r.get("status")
    origin = r.get("origin") or ""
    gen = {"store_orders": tr("总仓采购生成"), "store_pdv": tr("门店采购生成"), "wholesale": tr("DETERSIVO采购生成"),
           "excel": tr("Excel 手填"), "mail": tr("按邮件登记"), "app": tr("程序里登记")}.get(origin, tr("已登记"))
    sent = s != "draft"
    conf = bool(r.get("confirmed")) or s in ("shipped", "partial", "arrived")
    ship = bool(r.get("shipped")) or s in ("partial", "arrived")
    arr = s == "arrived"
    done = [True, sent, conf, ship, arr]
    subs = [gen, tr("下单 {0}", _dm(r.get("date"))) if sent else "",
            _dm(r.get("confirmed")) if r.get("confirmed") else (tr("已确认") if conf else ""),
            _dm(r.get("shipped")) if r.get("shipped") else (tr("已发货") if ship else ""),
            _dm(r.get("arrived")) if arr else ""]
    names = [tr("程序生成订单") if origin in ("store_orders", "store_pdv", "wholesale") else tr("登记订单"),
             tr("发给供应商"), tr("供应商确认"), tr("发货"), tr("到货")]
    out = []
    cur = next((i for i, d in enumerate(done) if not d), None)
    for i, n in enumerate(names):
        if done[i]:
            out.append((n, subs[i], "done"))
        elif i == cur:
            if s == "stuck":
                out.append((n, tr("卡住了") + (f" · {r['note']}" if r.get("note") else ""), "late"))
            elif r.get("overdue"):
                out.append((n, tr("超期 {0} 个工作日 · 还没收到", r.get("late_by") or 0), "late"))
            elif s == "partial" and i == 4:
                out.append((n, tr("部分到货"), "now"))
            elif i == 1:
                out.append((n, tr("等你发送"), "now"))
            else:
                out.append((n, tr("等待中") + (tr(" · 预计 {0}", _dm(r["expected"])) if i == 4 and r.get("expected") else ""),
                            "now"))
        else:
            out.append((n, "—", "todo"))
    return out


# =====================================================================
def _T(key):
    from theme import T
    return T(key)


def _dark():
    from theme import current
    return current() == "dark"


def _lane_bg():
    return _T("side") if _dark() else _T("track")


def _drawer_bg():
    return _T("side") if _dark() else _T("surface")


def _num_font(base, size=None, weight=QFont.DemiBold):
    from theme import NUM_FONT
    f = QFont(base)
    f.setFamilies([NUM_FONT] + list(base.families()))
    if size:
        f.setPixelSize(size)
    f.setWeight(weight)
    return f


def _money0(v):
    return f"€{float(v or 0):,.0f}"


class _CardDelegate(QStyledItemDelegate):
    """一张订单卡片：供应商 · 金额 / 门店 · 下单日期 / 提示"""
    H = 92

    def __init__(self, board, tok):
        super().__init__(board)
        self.board, self.tok = board, tok

    def sizeHint(self, opt, ix):
        return QSize(opt.rect.width(), self.H)

    def _fonts(self, font):
        """五种字体只建一次（以前每张卡片每次画都新建，卡顿记录里看板重画要 2 秒多）"""
        key = font.key()
        if getattr(self, "_fk", None) != key:
            base = QFont(font)
            f1 = QFont(base)
            f1.setPixelSize(13)
            f1.setWeight(QFont.DemiBold)
            f2 = QFont(base)
            f2.setPixelSize(12)
            f3 = QFont(base)
            f3.setPixelSize(11)
            self._f = (f1, _num_font(base, 12, QFont.Medium), f2, f3, _num_font(base, 11, QFont.Medium))
            self._fk = key
        return self._f

    def _hint(self, r):
        """卡片最下面一行，按这一行的数据记住（数据换了 set_rows 会清掉）"""
        c = self.board._hints
        k = r.get("id")
        if k not in c:
            c[k] = card_hint(r)
        return c[k]

    def paint(self, p, opt, ix):
        r = self.board.row(ix.data(Qt.UserRole))
        if r is None:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(opt.rect).adjusted(1.5, 1.5, -1.5, -9.5)
        sel = bool(opt.state & QStyle.State_Selected)
        hov = bool(opt.state & QStyle.State_MouseOver)
        lane = QColor(_T(self.tok))
        if sel:
            glow = QColor(lane)
            glow.setAlpha(40)
            p.setPen(QPen(glow, 4))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), 12, 12)
        p.setPen(QPen(lane if sel else QColor(_T("accent_ring") if hov else _T("border")), 1))
        p.setBrush(QColor(_T("hover") if (sel or hov) else (_T("surface2") if _dark() else _T("surface"))))
        p.drawRoundedRect(rect, 11, 11)
        if is_alert(r):                       # 超期 / 卡住了：左边一道红边（2026-12-01 已超期不单独一列，标在卡片上）
            path = QPainterPath()
            path.addRoundedRect(rect, 11, 11)
            p.save()
            p.setClipPath(path)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(_T("err")))
            p.drawRect(QRectF(rect.left(), rect.top(), 4, rect.height()))
            p.restore()
        inner = rect.adjusted(12, 10, -12, -10)
        f1, fn, f2, f3, fd = self._fonts(opt.font)
        amt = _money0(r.get("amount")) if r.get("amount") is not None else "—"
        p.setFont(fn)
        aw = QFontMetrics(fn).horizontalAdvance(amt)
        p.setPen(QColor(_T("head")))
        p.drawText(QRectF(inner.right() - aw, inner.top(), aw, 18), Qt.AlignRight | Qt.AlignVCenter, amt)
        p.setFont(f1)
        p.setPen(QColor(_T("text")))
        sup = QFontMetrics(f1).elidedText(r.get("supplier") or "", Qt.ElideRight, int(inner.width() - aw - 8))
        p.drawText(QRectF(inner.left(), inner.top(), inner.width() - aw - 8, 18), Qt.AlignLeft | Qt.AlignVCenter, sup)
        y2 = inner.top() + 22
        p.setPen(QColor(_T("muted")))
        p.setFont(fd)
        dt = _dm(r.get("date"))
        dw = QFontMetrics(p.font()).horizontalAdvance(dt)
        p.drawText(QRectF(inner.right() - dw, y2, dw, 16), Qt.AlignRight | Qt.AlignVCenter, dt)
        p.setFont(f2)
        p.drawText(QRectF(inner.left(), y2, inner.width() - dw - 8, 16), Qt.AlignLeft | Qt.AlignVCenter, r.get("store_name") or "")
        text, tone = self._hint(r)
        p.setFont(f3)
        p.setPen(QColor(_T(tone) if tone != "muted" else _T("muted")))
        p.drawText(QRectF(inner.left(), y2 + 20, inner.width(), 16), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(f3).elidedText(text, Qt.ElideRight, int(inner.width())))
        p.restore()


class _Lane(QFrame):
    def __init__(self, board, key, name, tok):
        super().__init__()
        self.key, self.tok = key, tok
        self.setObjectName("Lane")
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 12, 6, 6)
        v.setSpacing(8)
        h = QHBoxLayout()
        h.setContentsMargins(4, 0, 6, 0)
        h.setSpacing(8)
        self.dot = QLabel()
        self.dot.setFixedSize(8, 8)
        self.title = QLabel(tr(name))
        self.title.setObjectName("LaneTitle")
        self.title.setToolTip(tr(LANE_TIPS[key]))
        self.count = QLabel("0")
        self.count.setObjectName("LaneCount")
        h.addWidget(self.dot)
        h.addWidget(self.title)
        h.addStretch()
        h.addWidget(self.count)
        v.addLayout(h)
        self.list = QListWidget()
        self.list.setObjectName("LaneList")
        self.list.setFrameShape(QFrame.NoFrame)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setMouseTracking(True)
        self.list.setUniformItemSizes(True)
        self.list.setItemDelegate(_CardDelegate(board, tok))
        self.list.viewport().setAttribute(Qt.WA_Hover, True)
        v.addWidget(self.list, 1)
        self.empty = QLabel(tr("没有"))
        self.empty.setObjectName("Faint")
        self.empty.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        v.addWidget(self.empty)
        self.empty.hide()

    def restyle(self):
        c = _T(self.tok)
        self.dot.setStyleSheet(f"background:{c}; border-radius:4px;")


class OrderBoard(QWidget):
    """五列看板。selected(row) 选了一张单；opened(row) 双击一张单"""
    selected = Signal(object)
    opened = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows, self.by_id, self.sel_id = [], {}, None
        self._hints = {}
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        self.lanes = {}
        for key, name, tok in LANES:
            ln = _Lane(self, key, name, tok)
            ln.setMinimumWidth(160)
            ln.list.itemSelectionChanged.connect(lambda ln=ln: self._picked(ln))
            ln.list.itemDoubleClicked.connect(lambda it: self.opened.emit(self.row(it.data(Qt.UserRole))))
            self.lanes[key] = ln
            h.addWidget(ln, 1)
        self.restyle()

    def row(self, oid):
        return self.by_id.get(oid)

    def set_rows(self, rows):
        self.rows = list(rows)
        self.by_id = {r["id"]: r for r in self.rows}
        self._hints = {}
        groups = {k: [] for k, _n, _t in LANES}
        for r in self.rows:
            k = lane_of(r)
            if k:
                groups[k].append(r)
        keep = self.sel_id
        for k, ln in self.lanes.items():
            rs = lane_sort(k, groups[k])
            ln.list.blockSignals(True)
            ln.list.clear()
            for r in rs:
                it = QListWidgetItem()
                it.setData(Qt.UserRole, r["id"])
                it.setSizeHint(QSize(10, _CardDelegate.H))
                ln.list.addItem(it)
                if r["id"] == keep:
                    it.setSelected(True)
                    ln.list.setCurrentItem(it)
            ln.list.blockSignals(False)
            ln.count.setText(str(len(rs)))
            amt = sum(float(r.get("amount") or 0) for r in rs)
            ln.count.setToolTip(tr("{0} 张单 · {1}", len(rs), _money0(amt)))
            ln.empty.setVisible(not rs)
        if keep not in self.by_id or not lane_of(self.by_id[keep]):
            self.sel_id = None
            first = next((ln.list.item(0) for k, ln in self.lanes.items() if ln.list.count()), None)
            if first is not None:
                first.listWidget().setCurrentItem(first)     # 默认选最左边一列第一张
                return
            self.selected.emit(None)
        else:
            self.selected.emit(self.by_id[keep])

    def counts(self):
        return {k: ln.list.count() for k, ln in self.lanes.items()}

    def select_id(self, oid):
        """选中这张单（看得到的话）并滚到它；找不到返回 False"""
        for ln in self.lanes.values():
            for i in range(ln.list.count()):
                it = ln.list.item(i)
                if it.data(Qt.UserRole) == oid:
                    ln.list.setCurrentItem(it)
                    it.setSelected(True)
                    ln.list.scrollToItem(it)
                    return True
        return False

    def _picked(self, lane):
        its = lane.list.selectedItems()
        if not its:
            return
        oid = its[0].data(Qt.UserRole)
        for ln in self.lanes.values():
            if ln is not lane and ln.list.selectedItems():
                ln.list.blockSignals(True)
                ln.list.clearSelection()
                ln.list.blockSignals(False)
        self.sel_id = oid
        self.selected.emit(self.by_id.get(oid))

    def restyle(self):
        self.setStyleSheet(
            f"#Lane {{ background:{_lane_bg()}; border:1px solid {_T('line')}; border-radius:14px; }}"
            f"#LaneTitle {{ font-weight:600; color:{_T('text')}; }}"
            f"#LaneCount {{ color:{_T('muted')}; }}"
            f"#LaneList {{ background:transparent; outline:0; }}"
            f"#LaneList::item {{ background:transparent; border:0; }}")
        from theme import NUM_FONT
        for ln in self.lanes.values():
            ln.restyle()
            ln.count.setStyleSheet(f"font-family:\"{NUM_FONT}\"; color:{_T('muted')};")
            ln.list.viewport().update()


# =====================================================================
class _Timeline(QWidget):
    ROW = 50

    def __init__(self):
        super().__init__()
        self.steps = []
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_steps(self, steps):
        self.steps = steps
        self.setFixedHeight(self.ROW * len(steps))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        base = QFont(self.font())
        f1 = QFont(base)
        f1.setPixelSize(13)
        f1.setWeight(QFont.Medium)
        f2 = QFont(base)
        f2.setPixelSize(12)
        n = len(self.steps)
        for i, (name, sub, state) in enumerate(self.steps):
            y = i * self.ROW
            cx, cy = 7.0, y + 9.0
            col = QColor(_T("ok") if state == "done" else _T("err") if state == "late" else
                         _T("accent") if state == "now" else _T("border"))
            if i < n - 1:
                nxt_done = self.steps[i + 1][2] == "done"
                p.setPen(QPen(QColor(_T("ok") if (state == "done" and nxt_done) else _T("border")), 2))
                p.drawLine(QPointF(cx, cy + 10), QPointF(cx, y + self.ROW + 1))
            if state in ("now", "late"):
                halo = QColor(col)
                halo.setAlpha(55)
                p.setPen(Qt.NoPen)
                p.setBrush(halo)
                p.drawEllipse(QPointF(cx, cy), 10, 10)
            if state == "done":
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(cx, cy), 6, 6)
            else:
                p.setPen(QPen(col, 2))
                p.setBrush(QColor(_drawer_bg()))
                p.drawEllipse(QPointF(cx, cy), 5, 5)
            p.setFont(f1)
            p.setPen(QColor(_T("text") if state != "todo" else _T("faint")))
            p.drawText(QRectF(26, y, self.width() - 26, 18), Qt.AlignLeft | Qt.AlignVCenter, name)
            p.setFont(f2)
            p.setPen(QColor(_T("err") if state == "late" else _T("muted")))
            p.drawText(QRectF(26, y + 19, self.width() - 26, 16), Qt.AlignLeft | Qt.AlignVCenter,
                       QFontMetrics(f2).elidedText(sub, Qt.ElideRight, self.width() - 28))


class OrderDrawer(QFrame):
    """右边订单详情。act(行, 动作键) 点了主按钮；lines(行) 订单明细；mails(行) 邮件；edit(行) 编辑"""
    act = Signal(object, str)
    lines = Signal(object)
    mails = Signal(object)
    edit = Signal(object)
    photo = Signal(object)
    edit_order = Signal(object)

    def __init__(self):
        super().__init__()
        self.setObjectName("OrderDrawer")
        self.setFixedWidth(340)
        self.r = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(sa)
        body = QWidget()
        body.setObjectName("OrderDrawerBody")
        sa.setWidget(body)
        v = QVBoxLayout(body)
        v.setContentsMargins(22, 22, 22, 22)
        v.setSpacing(18)
        self.none = QLabel(tr("点左边一张单看详情"))
        self.none.setObjectName("Faint")
        self.none.setAlignment(Qt.AlignCenter)
        v.addWidget(self.none)
        self.box = QWidget()
        bv = QVBoxLayout(self.box)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.setSpacing(18)
        head = QVBoxLayout()
        head.setSpacing(8)
        top = QHBoxLayout()
        self.chip = QLabel("")
        top.addWidget(self.chip)
        self.alert = QLabel("")
        self.alert.setObjectName("DrawerAlert")
        self.alert.hide()
        top.addWidget(self.alert)
        top.addStretch()
        self.b_edit = QPushButton(tr("编辑"))
        self.b_edit.setObjectName("Link")
        self.b_edit.setCursor(Qt.PointingHandCursor)
        self.b_edit.setToolTip(tr("手动改日期、金额、状态、备注（特殊情况用；双击卡片也可以）"))
        self.b_edit.clicked.connect(lambda: self.r and self.edit.emit(self.r))
        top.addWidget(self.b_edit)
        head.addLayout(top)
        self.sup = QLabel("")
        self.sup.setObjectName("DrawerSup")
        self.sup.setWordWrap(True)
        head.addWidget(self.sup)
        self.sub = QLabel("")
        self.sub.setObjectName("DrawerSub")
        head.addWidget(self.sub)
        bv.addLayout(head)
        g = QGridLayout()
        g.setSpacing(8)
        self.tiles, self.tnames = [], []
        for i, name in enumerate((tr("金额"), tr("箱数"), tr("预计到货"))):
            f = QFrame()
            f.setObjectName("DrawerTile")
            fv = QVBoxLayout(f)
            fv.setContentsMargins(10, 9, 10, 9)
            fv.setSpacing(3)
            a = QLabel(name)
            a.setObjectName("TileName")
            self.tnames.append(a)
            b = QLabel("")
            b.setObjectName("TileVal")
            fv.addWidget(a)
            fv.addWidget(b)
            g.addWidget(f, 0, i)
            self.tiles.append(b)
        bv.addLayout(g)
        self.btn = QPushButton("")
        self.btn.setObjectName("Primary")
        self.btn.setMinimumHeight(42)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.clicked.connect(self._act)
        bv.addWidget(self.btn)
        # 2026-12-12：总仓采购生成的单直接改（和生成订单完成页的「修改订单」同一个窗口）
        self.b_order = QPushButton(tr("修改订单"))
        self.b_order.setMinimumHeight(36)
        self.b_order.setCursor(Qt.PointingHandCursor)
        self.b_order.setToolTip(tr("打开这家供应商这次生成的全部单（直送 + BMS），直接改箱数 / 去向，订单文件和订单跟踪跟着改"))
        self.b_order.clicked.connect(lambda: self.r and self.edit_order.emit(self.r))
        self.b_order.hide()
        bv.addWidget(self.b_order)
        self.b_remind = QPushButton(tr("发送催确认邮件"))
        self.b_remind.setMinimumHeight(36)
        self.b_remind.setCursor(Qt.PointingHandCursor)
        self.b_remind.clicked.connect(lambda: self.r and self.act.emit(self.r, "remind"))
        self.b_remind.hide()
        bv.addWidget(self.b_remind)
        tl = QVBoxLayout()
        tl.setSpacing(10)
        self.tl_title = QLabel(tr("进展 · 邮件自动更新"))
        self.tl_title.setObjectName("TileName")
        self.tl_title.setToolTip(tr("「邮件核对」读到订单信、确认信、DDT 会自动往下走；也可以点上面的按钮手动登记"))
        tl.addWidget(self.tl_title)
        self.tl = _Timeline()
        tl.addWidget(self.tl)
        bv.addLayout(tl)
        self.note = QLabel("")
        self.note.setObjectName("Muted")
        self.note.setWordWrap(True)
        bv.addWidget(self.note)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.b_lines = QPushButton(tr("订单明细"))
        self.b_lines.clicked.connect(lambda: self.r and self.lines.emit(self.r))
        self.b_mail = __import__("erp_widgets").CountButton(tr("邮件"))
        self.b_mail.clicked.connect(lambda: self.r and self.mails.emit(self.r))
        self.b_photo = QPushButton(tr("收货单照片"))
        self.b_photo.setToolTip(tr("门店收货时拍的送货单（bolla）照片"))
        self.b_photo.clicked.connect(lambda: self.r and self.photo.emit(self.r))
        for b in (self.b_lines, self.b_mail, self.b_photo):
            b.setCursor(Qt.PointingHandCursor)
            row.addWidget(b, 1)
        bv.addLayout(row)
        v.addWidget(self.box)
        v.addStretch()
        self.box.hide()
        self.action = None
        self.restyle()

    def _act(self):
        if self.r and self.action:
            self.act.emit(self.r, self.action)

    def show_row(self, r, lines_ok=None):
        self.r = r
        self.none.setVisible(r is None)
        self.box.setVisible(r is not None)
        if r is None:
            return
        lane = lane_of(r) or ("arrived" if r.get("status") == "arrived" else None)
        name, tok = next(((n, t) for k, n, t in LANES if k == lane), ("", "muted"))
        if r.get("status") in ("cancel", "void"):
            name = "已取消"
        elif r.get("status") == "deter":
            name = "DETERSIVO"
        self._tok = tok
        self.chip.setText(tr(name) if name else "")
        self.chip.setVisible(bool(name))
        alert = tr("卡住了") if r.get("status") == "stuck" else \
            tr("改过 · 要重发") if r.get("resend") and r.get("status") in ("ordered", "confirmed") else \
            tr("超期 {0} 个工作日", r.get("late_by") or 0) if r.get("overdue") else ""
        self.alert.setText(alert)
        self.alert.setVisible(bool(alert))
        self.sup.setText(r.get("supplier") or "")
        self.sup.setToolTip(r.get("raw_supplier") or "")
        self.sub.setText(f"{r.get('store_name') or ''} · " + tr("下单") + f" {r['date']:%d/%m/%Y}" if r.get("date")
                         else (r.get("store_name") or ""))
        amt = r.get("amount")
        self.tiles[0].setText(f"€{float(amt):,.2f}" if amt is not None else "—")
        c = r.get("colli")
        self.tiles[1].setText(f"{float(c):g}" if c not in (None, "") else "—")
        exp = r.get("expected")
        late = bool(r.get("overdue"))
        if r.get("status") == "arrived" and r.get("arrived"):
            self.tnames[2].setText(tr("到货"))
            self.tiles[2].setText(_dm(r["arrived"]))
            late = False
        else:
            self.tnames[2].setText(tr("预计到货"))
            self.tiles[2].setText((_dm(exp) + (" · " + tr("已过") if late else "")) if exp else "—")
        self.tiles[2].setProperty("late", late)
        self.tiles[2].setToolTip(tr("发出订单后第 {0} 个工作日，过了还没到就算超期", ARRIVE_WD) if exp and not r.get("expected_manual")
                                 else tr("手动填的预计到货") if exp else "")
        self.action, label = action_of(r)
        self.btn.setText(label)
        self.btn.setVisible(bool(self.action))
        self.b_order.setVisible(order_editable(r))
        rt = remind_text(r)
        self.b_remind.setVisible(bool(r.get("remind")))
        self.b_remind.setToolTip(tr("发出 {0} 个工作日还没收到确认：给供应商发一封催确认邮件（回复原来那封订单信，发之前先给你看）",
                                    r.get("wait_days") or 0) + ("\n" + rt if rt else ""))
        self.tl.set_steps(timeline(r))
        import receipt as RC
        rc = RC.last(r)
        import booking_api as BA
        bk = r.get("booking") or {}
        sh = r.get("shares") or {}
        import order_tracking as _OT
        share_txt = (tr("凑单：") + " · ".join(f"{_OT.STORE_NAMES.get(str(k), k)} €{float(v):,.2f}"
                                               for k, v in sorted(sh.items(), key=lambda kv: str(kv[0])))) \
            if r.get("group") and sh else ""
        txt = "\n".join(x for x in (piano_text(r), share_txt, rt, (tr("预约卸货：{0}", BA.text(bk)) if bk else ""),
                                   (tr("收货：{0}", RC.summary(rc)) if rc else ""), r.get("note") or "") if x)
        self.note.setText(txt)
        self.note.setVisible(bool(txt))
        self.note.setToolTip("\n".join(RC.summary(x) + (" · " + x["note"] if x.get("note") else "")
                                       for x in r.get("receipts") or []))
        n = len(r.get("mails") or [])
        self.b_mail.set_count(n)
        self.b_photo.setVisible(any(x.get("photo") and x.get("portal_id") for x in r.get("receipts") or []))
        self.b_lines.setEnabled(lines_ok is not False)
        self.b_lines.setToolTip("" if lines_ok is not False else tr("没找到这张单的订单文件"))
        self.restyle()

    def restyle(self):
        from theme import NUM_FONT
        tok = getattr(self, "_tok", "accent")
        c = QColor(_T(tok))
        soft = QColor(c)
        soft.setAlpha(36)
        edge = QColor(c)
        edge.setAlpha(110)
        rgba = lambda q: f"rgba({q.red()},{q.green()},{q.blue()},{q.alpha()})"
        self.setStyleSheet(
            f"#OrderDrawer {{ background:{_drawer_bg()}; border:0; border-left:1px solid {_T('line')}; }}"
            f"#OrderDrawerBody {{ background:{_drawer_bg()}; }}"
            f"#DrawerSup {{ font-size:20px; font-weight:700; color:{_T('text')}; }}"
            f"#DrawerSub {{ color:{_T('head')}; }}"
            f"#DrawerTile {{ background:{_T('surface2')}; border:1px solid {_T('line')}; border-radius:10px; }}"
            f"#TileName {{ font-size:11px; color:{_T('muted')}; }}"
            f"#TileVal {{ font-family:\"{NUM_FONT}\"; font-weight:600; color:{_T('text')}; }}"
            f"#TileVal[late=\"true\"] {{ color:{_T('err')}; }}"
            f"#DrawerAlert {{ padding:3px 10px; border-radius:11px; font-size:12px; font-weight:600; color:{_T('err')};"
            f" background:{_T('err_soft')}; }}")
        self.chip.setStyleSheet(f"padding:3px 10px; border-radius:11px; font-size:12px; font-weight:600; color:{c.name()};"
                                f" background:{rgba(soft)}; border:1px solid {rgba(edge)};")
        self.tl.update()


# =====================================================================
class _WeekBars(QWidget):
    clicked = Signal(int)

    def __init__(self):
        super().__init__()
        self.weeks, self.today, self.sel, self.hover = [], date.today(), None, None
        self.setMinimumHeight(40)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)

    def set(self, weeks, today, sel):
        self.weeks, self.today, self.sel = weeks, today, sel
        self.update()

    def _rects(self):
        n = max(1, len(self.weeks))
        gap = 6.0
        w = (self.width() - gap * (n - 1)) / n
        return [QRectF(i * (w + gap), 0, w, self.height()) for i in range(n)]

    def _at(self, pos):
        return next((i for i, r in enumerate(self._rects()) if r.contains(pos)), None)

    def mouseMoveEvent(self, e):
        i = self._at(e.position())
        if i != self.hover:
            self.hover = i
            self.update()
        if i is None or i >= len(self.weeks):
            QToolTip.hideText()
            return
        w = self.weeks[i]
        QToolTip.showText(e.globalPosition().toPoint(),
                          tr("第 {0} 周 {1:%d/%m}–{2:%d/%m}", i + 1, w["start"], w["end"]) + "\n" +
                          tr("{0} 张单 · €{1:,.0f}", w["n"], w["amount"]) + "\n" + tr("点一下：列表只看这一周"), self)

    def leaveEvent(self, _):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        i = self._at(e.position())
        if i is not None:
            self.clicked.emit(i)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        top = max([w["amount"] for w in self.weeks] + [0])
        for i, (r, w) in enumerate(zip(self._rects(), self.weeks)):
            future = w["start"] > self.today
            now = w["start"] <= self.today <= w["end"]
            sel = self.sel == (w["start"], w["end"])
            frac = (w["amount"] / top) if top else 0
            h = max(4.0, r.height() * (0.18 + 0.82 * frac)) if not future else r.height() * 0.24
            bar = QRectF(r.left(), r.bottom() - h, r.width(), h)
            if future and not w["n"]:
                p.setPen(QPen(QColor(_T("border")), 1, Qt.DashLine))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(bar.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
                continue
            col = QColor(_T("accent") if (now or sel) else _T("accent_ring"))
            if self.hover == i and not (now or sel):
                col = col.lighter(130)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(bar, 4, 4)


class MonthMini(QFrame):
    """顶上的本月小卡：「11 月已下单 / 预算」+ 金额、每周一根柱子、用了预算的百分比（接口和 MonthPanel 一样）"""
    week_clicked = Signal(object)
    month_step = Signal(int)
    budget_clicked = Signal()

    def __init__(self, ui=None):
        super().__init__()
        self.setObjectName("MonthMini")
        self.data, self.sel, self.tone = None, None, "ok"
        h = QHBoxLayout(self)
        h.setContentsMargins(16, 10, 16, 10)
        h.setSpacing(16)
        lv = QVBoxLayout()
        lv.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(2)
        self.prev, self.next = QToolButton(), QToolButton()
        for b, d, tip in ((self.prev, -1, tr("上个月")), (self.next, 1, tr("下个月"))):
            b.setText("‹" if d < 0 else "›")
            b.setAutoRaise(True)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedSize(16, 16)
            b.clicked.connect(lambda _=False, d=d: self.month_step.emit(d))
        self.lbl = QLabel("")
        self.lbl.setObjectName("MmLabel")
        top.addWidget(self.prev)
        top.addWidget(self.lbl)
        top.addWidget(self.next)
        top.addStretch()
        lv.addLayout(top)
        self.amt = QLabel("")
        self.amt.setObjectName("MmAmount")
        self.amt.setTextFormat(Qt.RichText)
        self.amt.setCursor(Qt.PointingHandCursor)
        self.amt.mousePressEvent = lambda _e: self.budget_clicked.emit()
        lv.addWidget(self.amt)
        lw = QWidget()
        lw.setLayout(lv)
        lw.setMinimumWidth(150)
        h.addWidget(lw)
        self.bars = _WeekBars()
        self.bars.clicked.connect(self._week)
        h.addWidget(self.bars, 1)
        self.pct = QLabel("")
        self.pct.setObjectName("MmPct")
        h.addWidget(self.pct)
        self.restyle()

    def _week(self, i):
        if not self.data or i >= len(self.data["weeks"]):
            return
        w = self.data["weeks"][i]
        key = (w["start"], w["end"])
        self.week_clicked.emit(None if self.sel == key else key)

    def show_month(self, data, year, month, scope, can_edit, sel=None, today=None):
        today = today or date.today()
        self.data, self.sel = data, sel
        self.lbl.setText(tr("{0} 月已下单 / 预算", month) if data["budget"] else tr("{0} 月已下单", month))
        self.lbl.setToolTip(tr("{0} 年 {1} 月 · {2}；不含待登记、已取消，不含税", year, month, scope))
        b = data["budget"]
        muted = _T("muted")
        txt = f"€{data['amount']:,.0f}"
        if b:
            txt += f" <span style='color:{muted}; font-size:12px; font-weight:500;'>/ {b:,.0f}</span>"
        else:
            txt += f" <span style='color:{muted}; font-size:12px; font-weight:500;'>· " + tr("{0} 张单", data["n"]) + "</span>"
        self.amt.setText(txt)
        self.amt.setToolTip((tr("点一下改这家店这个月的预算（不含税）") if can_edit else tr("各门店预算加起来；选一家门店可以改它的预算"))
                            + "\n" + tr("{0} 张单", data["n"]))
        if b:
            p = data["amount"] / b
            self.tone = "err" if p > 1 else "warn" if p >= 0.9 else "ok"
            self.pct.setText(f"{p:.0%}")
            self.pct.setToolTip(tr("超出 € {0:,.0f}", data["amount"] - b) if p > 1 else tr("还剩 € {0:,.0f}", b - data["amount"]))
        else:
            self.tone = "muted"
            self.pct.setText("—")
            self.pct.setToolTip(tr("没有预算"))
        self.bars.set(data["weeks"], today, sel)
        self.restyle()

    def restyle(self):
        from theme import NUM_FONT
        tone = _T(self.tone)
        self.setStyleSheet(
            f"#MonthMini {{ background:{_T('surface')}; border:1px solid {_T('line')}; border-radius:14px; }}"
            f"#MmLabel {{ font-size:11px; color:{_T('muted')}; }}"
            f"#MmAmount {{ font-family:\"{NUM_FONT}\"; font-size:16px; font-weight:600; color:{_T('text')}; }}"
            f"#MmPct {{ font-family:\"{NUM_FONT}\"; font-size:18px; font-weight:600; color:{tone}; }}"
            f"QToolButton {{ color:{_T('faint')}; font-size:13px; border:0; border-radius:8px; padding:0; }}"
            f"QToolButton:hover {{ color:{_T('accent')}; background:{_T('surface2')}; }}")
        self.bars.update()
