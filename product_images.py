"""
商品图片（2026-10-25）：按条码到公司图片服务器取主图
  https://img.casaete.top/prodotti/<条码>/01.webp   （有这个条码的文件夹就有图，只取第一张）

做法（不卡界面、不重复下载）：
  · 表格只在画到那一行时才要图（看得见的才下载），后台 4 个线程下载，下载完通知表格重画那一格；
  · 下载下来的图**按原图大小**存在程序目录 cache/images/ 里（原样存 webp；Qt 读不了 webp 才转成 PNG），
    下次打开直接读本地文件，不再联网；显示时按屏幕缩放（高分屏 ×1.5 / ×2）缩到正好的像素，不发糊；
  · 服务器上没有的（404）记一个标记，7 天内不再问；网络出错只在这次运行里不再试。
  · Qt 读不了 webp 时用 Pillow 转（打包时要带上 Pillow）。
设置：settings["show_images"]（默认开），settings["image_url"]（图片地址模板，默认上面那个）。

备用图（2026-12-02 用户「主图取不到就去 scheda 取，备用的、可能不清晰」）：
  主地址 404（服务器上没有这张主图）→ 再去 https://img.casaete.top/scheda/<条码>/01.webp 取。
  settings["image_backup"]（默认开）、settings["image_backup_url"]（备用地址模板，默认上面那个）。
  · 备用图单独存成 <条码>.b.webp / .b.png，主图永远优先；
  · 用着备用图的商品，每天（MISS_DAYS）回主地址再问一次（记在 <条码>.bchk 的修改时间），
    主图传上去以后自动换成主图、删掉备用图，不会让备用图长期占位；
  · 主地址被拒绝 / 限流 / 网络出错（不是 404）时不去取备用图，下次打开再试主图。

服务器更新了马上重新问（2026-12-02 用户「图传上去了，程序里还是没图，彻底解决」）：
  以前「没有图」记一天（<条码>.none），这一天里图传上服务器了也不会再问，表格里一直空着。
  现在图片服务器每次更新（CasaTeCopy 的 apply.sh）都会改 prodotti/_version.txt、scheda/_version.txt；
  程序用到图片时去看一眼（之后每 VERSION_MIN 分钟一次，很小的文件），和上次不一样 = 服务器上有新图：
  所有「没有图」的记号作废、用着备用图的回主地址再问，表格里空着的格子马上重新取。
  看不到版本文件（老服务器 / 网络问题）时照旧按一天过期。
"""
import os
import time
import threading
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Signal, Qt, QRect, QSize
from PySide6.QtGui import QImage, QPixmap, QPainter, QColor
from PySide6.QtWidgets import QStyledItemDelegate, QStyle, QStyleOptionViewItem, QApplication, QToolTip

DEFAULT_URL = "https://img.casaete.top/prodotti/{ean}/01.webp"
BACKUP_URL = "https://img.casaete.top/scheda/{ean}/01.webp"      # 主图取不到时的备用图（可能不清晰）
MEM_MB = 60               # 内存里缓存的小图最多多少 MB
MISS_DAYS = 1          # 服务器上没有图（404）：一天以后再问一次（图会陆续传上去）
MISS_VER = 2           # 2026-10-31：以前把 403（服务器拒绝 / 限流）也记成「没有图」7 天，作废一次重新问
VERSION_FILE = "_version.txt"   # 图片服务器每次更新都会改的小文件（在 prodotti/、scheda/ 下面）
VERSION_MIN = 10       # 程序开着时多少分钟看一次服务器有没有更新
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36 CasaTe-Procurement")
PREVIEW = 600          # 点详情栏的图放大看：最大多少
HOVER = 320            # 表格里鼠标停在小图上：弹出多大的图
SIZES = {"s": 40, "m": 64, "l": 96}     # 表格小图：小 / 中 / 大（settings["image_size"]，默认中）


def thumb_size(settings=None):
    return SIZES.get((settings or {}).get("image_size") or "m", SIZES["m"])


def row_height(settings=None, base=34):
    """表格行高：开了图片按小图大小加高，没开照旧"""
    s = settings or {}
    return max(base, thumb_size(s) + 8) if s.get("show_images", True) else base


def norm_ean(ean):
    s = str(ean or "").strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s if s.isdigit() and 6 <= len(s) <= 14 else ""


def candidates(ean):
    """服务器文件夹名可能是 13 位（数据库里去掉了前面的 0）：先原样，再补成 13 位"""
    e = norm_ean(ean)
    if not e:
        return []
    out = [e]
    if len(e) < 13:
        out.append(e.zfill(13))
    return out


def version_url(tmpl):
    """图片地址模板 → 同一个文件夹下的版本文件：…/prodotti/{ean}/01.webp → …/prodotti/_version.txt"""
    if not tmpl or "{ean}" not in tmpl:
        return None
    return tmpl.split("{ean}")[0] + VERSION_FILE


def backup_url(settings=None):
    """备用图地址：设置里关了返回 None"""
    s = settings or {}
    if not s.get("image_backup", True):
        return None
    return s.get("image_backup_url") or BACKUP_URL


_AUTO = object()


def excel_backup():
    """Excel 图片公式用的备用地址：跟着设置（程序里已经建了图片库就用它的，不然读 settings.json）"""
    if _STORE is not None:
        return _STORE.backup_url
    try:
        from settings import load_settings
        return backup_url(load_settings())
    except Exception:
        return BACKUP_URL


def image_formula(ean, url=None, size=48, backup=_AUTO):
    """
    Excel 的图片公式（不带开头的 =）：Excel 365 打开时自己按网址读图，文件里不放图。
    主地址读不到（服务器上没有 → 出错）就读备用地址，再读不到格子空着（2026-12-02 用户选「Excel 也加备用图」）。
    backup 不给 = 跟着设置；None = 不用备用图。
    """
    u = (url or DEFAULT_URL).format(ean=ean).replace('"', "")
    b = excel_backup() if backup is _AUTO else backup
    tail = '""'
    if b:
        bu = b.format(ean=ean).replace('"', "")
        if bu != u:
            tail = f'IFERROR(_xlfn.IMAGE("{bu}","",3,{size},{size}),"")'
    return f'IFERROR(_xlfn.IMAGE("{u}","",3,{size},{size}),{tail})'


def _decode(data):
    """图片字节 → QImage（先用 Qt，读不了 webp 再用 Pillow）"""
    img = QImage.fromData(data)
    if not img.isNull():
        return img
    try:
        from io import BytesIO
        from PIL import Image
        im = Image.open(BytesIO(data)).convert("RGBA")
        buf = BytesIO()
        im.save(buf, "PNG")
        img = QImage.fromData(buf.getvalue())
        return None if img.isNull() else img
    except Exception:
        return None


class ImageStore(QObject):
    ready = Signal(str)        # 某个条码的图准备好了（主线程收到）

    def __init__(self, cache_dir, url=DEFAULT_URL, enabled=True, backup_url=None):
        super().__init__()
        self.dir = cache_dir
        self._used = set()
        self.url = url or DEFAULT_URL
        self.enabled = enabled
        self.backup_url = backup_url or None         # None = 不用备用图
        self._ver = {}             # 条码 → 第几版图（主图换掉备用图后 +1，内存里的旧小图就不用了）
        self._rechecked = set()    # 这次打开程序已经安排过「回主地址再问一次」的条码
        self._checking = set()     # 正在回主地址再问（期间照样显示备用图）
        os.makedirs(self.dir, exist_ok=True)
        self._clear_old_misses()
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="img")
        self._pending, self._failed = set(), set()
        self._lock = threading.Lock()
        self._mem = {}             # (条码, 尺寸) → QPixmap
        self._mem_bytes = 0
        self._session = None
        self._watching = False     # 看服务器版本的后台线程开了没有（第一次要图的时候才开）

    def _clear_old_misses(self):
        """旧版本记下的「没有图」作废一次（有的其实是服务器临时拒绝，不是真没有）"""
        mark = os.path.join(self.dir, ".miss_ver")
        try:
            with open(mark, encoding="utf-8") as f:
                if f.read().strip() == str(MISS_VER):
                    return
        except OSError:
            pass
        try:
            for f in os.listdir(self.dir):
                if f.endswith(".none"):
                    try:
                        os.remove(os.path.join(self.dir, f))
                    except OSError:
                        pass
            with open(mark, "w", encoding="utf-8") as f:
                f.write(str(MISS_VER))
        except OSError:
            pass

    # ---------- 本地缓存 ----------
    def _png(self, ean):
        return os.path.join(self.dir, f"{ean}.png")

    def _raw(self, ean):
        return os.path.join(self.dir, f"{ean}.webp")

    def _bpng(self, ean):
        return os.path.join(self.dir, f"{ean}.b.png")

    def _braw(self, ean):
        return os.path.join(self.dir, f"{ean}.b.webp")

    def _bchk(self, ean):
        """用着备用图时：上次回主地址问的时间（看修改时间）"""
        return os.path.join(self.dir, f"{ean}.bchk")

    def _main_path(self, ean):
        for p in (self._raw(ean), self._png(ean)):
            if os.path.exists(p):
                return p
        return None

    def _backup_path(self, ean):
        for p in (self._braw(ean), self._bpng(ean)):
            if os.path.exists(p):
                return p
        return None

    def set_backup(self, url):
        """设置里开 / 关备用图：换了就把内存里记的（哪些没图、缩好的小图）清掉，重新按新设置取"""
        url = url or None
        if url == self.backup_url:
            return
        self.backup_url = url
        with self._lock:
            self._failed.clear()
            self._rechecked.clear()
            self._mem.clear()
            self._mem_bytes = 0

    def is_backup(self, ean):
        """现在显示的是备用图（没有主图、有备用图、备用图开着）"""
        e = norm_ean(ean)
        return bool(e and self.backup_url and not self._main_path(e) and self._backup_path(e))

    def _recheck_due(self, ean):
        p = self._bchk(ean)
        try:
            return not os.path.exists(p) or time.time() - os.path.getmtime(p) >= MISS_DAYS * 86400
        except OSError:
            return True

    def _maybe_recheck(self, ean):
        """显示的是备用图：每天回主地址问一次（主图传上去了就换掉备用图）。每次打开程序每个条码最多安排一次"""
        if ean in self._rechecked:
            return
        self._rechecked.add(ean)
        if not self._recheck_due(ean):
            return
        with self._lock:
            if ean in self._pending or ean in self._checking:
                return
            self._checking.add(ean)
        self._pool.submit(self._fetch, ean)

    def path(self, ean):
        """本地缓存的图（原图；没有主图时用备用图），没有返回 None"""
        cands = [self._raw(ean), self._png(ean)]
        if self.backup_url:
            cands += [self._braw(ean), self._bpng(ean)]
        for p in cands:
            if os.path.exists(p):
                if p not in self._used:            # 这次打开程序第一次用：摸一下，自动清理从最久没用的图删起
                    self._used.add(p)
                    import housekeeping
                    housekeeping.touch(p)
                return p
        return None

    def _miss(self, ean):
        return os.path.join(self.dir, f"{ean}.none")

    def has_cached(self, ean):
        return self.path(ean) is not None

    def known_missing(self, ean):
        p = self._miss(ean)
        try:
            return os.path.exists(p) and time.time() - os.path.getmtime(p) < MISS_DAYS * 86400
        except OSError:
            return False

    # ---------- 给界面用 ----------
    def pixmap(self, ean, size, dpr=None):
        """
        有图返回缩好的 QPixmap（按屏幕缩放 dpr 缩到实际像素，高分屏也清楚）；
        还没有返回 None（同时在后台去取，取到后发 ready）
        """
        e = norm_ean(ean)
        if not e or not self.enabled:
            return None
        if dpr is None:
            try:
                dpr = QApplication.primaryScreen().devicePixelRatio()
            except Exception:
                dpr = 1.0
        dpr = max(1.0, float(dpr or 1.0))
        key = (e, size, dpr, self._ver.get(e, 0))
        pm = self._mem.get(key)
        if pm is not None:
            return pm
        if e in self._failed or e in self._pending:
            return None                # 这次打开程序已经知道没有 / 正在下载：不再去查硬盘（表格每画一次都会问，2026-12-02 卡顿）
        p = self.path(e)
        if p:
            img = QImage(p)
            if img.isNull():
                return None
            px = int(round(size * dpr))
            if max(img.width(), img.height()) > px:
                img = img.scaled(px, px, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            pm = QPixmap.fromImage(img)
            pm.setDevicePixelRatio(dpr)
            # 内存里最多留约 MEM_MB 的小图（以前按张数 3000 张，大图 / 高分屏时能到几百 MB，2026-11-25 内存紧）
            nb = pm.width() * pm.height() * 4
            if self._mem_bytes + nb > MEM_MB * 1048576:
                self._mem.clear()
                self._mem_bytes = 0
            self._mem[key] = pm
            self._mem_bytes += nb
            if self.backup_url and ".b." in os.path.basename(p):
                self._maybe_recheck(e)              # 显示的是备用图：到时候回主地址再问
            return pm
        self.request(e)
        return None

    # ---------- 服务器更新了：作废「没有图」的记号 ----------
    def _ver_file(self):
        return os.path.join(self.dir, ".server_ver")

    def server_versions(self, get=None):
        """主图、备用图两个文件夹的版本文件内容（没有这个文件 = ""）；问不到（拒绝 / 网络出错）返回 None"""
        import requests
        get = get or (lambda u: requests.get(u, params={"t": int(time.time())}, timeout=6,
                                             headers={"User-Agent": UA, "Cache-Control": "no-cache"}))
        out = []
        for tmpl in (self.url, self.backup_url):
            u = version_url(tmpl)
            if not u:
                out.append("")
                continue
            try:
                r = get(u)
            except Exception:
                return None
            if r.status_code == 200:
                out.append((r.text or "").strip()[:200])
            elif r.status_code == 404:
                out.append("")
            else:
                return None
        return "|".join(out)

    def check_server(self, get=None):
        """服务器版本和上次记下的不一样 → 作废「没有图」，返回 True"""
        cur = self.server_versions(get)
        if cur is None:
            return False
        try:
            with open(self._ver_file(), encoding="utf-8") as f:
                old = f.read()
        except OSError:
            old = None
        if old == cur:
            return False
        try:
            with open(self._ver_file(), "w", encoding="utf-8") as f:
                f.write(cur)
        except OSError:
            pass
        if old is None and not cur.strip("|"):
            return False                   # 服务器还没有版本文件、以前也没记过：没法比，照旧按一天过期
        self.forget_missing()
        return True

    def forget_missing(self):
        """所有「没有图」作废、用备用图的回主地址再问；空着的格子和备用图的格子通知界面重画（重画时会重新取）"""
        again = set()
        try:
            for f in os.listdir(self.dir):
                if f.endswith(".none") or f.endswith(".bchk"):
                    _remove(os.path.join(self.dir, f))
                    again.add(f.rsplit(".", 1)[0])
                elif ".b." in f:
                    again.add(f.split(".", 1)[0])
        except OSError:
            pass
        with self._lock:
            again |= self._failed
            self._failed.clear()
            self._rechecked.clear()
            self._mem.clear()
            self._mem_bytes = 0
        for e in again:
            self.ready.emit(e)

    def _watch_server(self):
        while True:
            try:
                self.check_server()
            except Exception:
                pass
            time.sleep(VERSION_MIN * 60)

    def _start_watch(self):
        if self._watching:
            return
        self._watching = True
        threading.Thread(target=self._watch_server, name="img-version", daemon=True).start()

    def request(self, ean):
        e = norm_ean(ean)
        if not e or not self.enabled or e in self._failed or e in self._pending:
            return
        self._start_watch()
        if self.has_cached(e):
            return
        if self.known_missing(e):
            with self._lock:
                self._failed.add(e)    # 记在内存里：这次打开程序不再查硬盘
            return
        with self._lock:
            if e in self._pending or e in self._failed:
                return
            self._pending.add(e)
        self._pool.submit(self._fetch, e)

    # ---------- 后台下载 ----------
    def _http(self):
        if self._session is None:
            import requests
            s = requests.Session()
            s.headers["User-Agent"] = UA                  # 像浏览器一样（有的服务器 / 防火墙拒绝不认识的程序）
            s.headers["Accept"] = "image/webp,image/*,*/*;q=0.8"
            self._session = s
        return self._session

    def _get(self, tmpl, ean, raw, png):
        """按地址模板下载一张图存到 raw（Qt 能读的原样存）或 png（Pillow 转）。返回 ok / missing（404）/ error"""
        missing = False
        for name in candidates(ean):
            r = self._http().get(tmpl.format(ean=name), timeout=8)
            if r.status_code == 200 and r.content:
                if not QImage.fromData(r.content).isNull():
                    dst, other, data = raw, png, r.content         # Qt 能直接读：原样存（原图、最小）
                else:
                    img = _decode(r.content)                       # 只能用 Pillow 读：转成原尺寸 PNG
                    if img is None:
                        return "error"
                    dst, other, data = png, raw, None
                tmp = dst + ".tmp"
                if data is not None:
                    with open(tmp, "wb") as f:
                        f.write(data)
                else:
                    img.save(tmp, "PNG")
                os.replace(tmp, dst)
                _remove(other)
                return "ok"
            elif r.status_code == 404:                    # 真没有：再试补 0 的条码
                missing = True
                continue
            else:                                          # 服务器拒绝 / 限流 / 出错：不当成没有
                return "error"
        return "missing" if missing else "error"

    def _fetch(self, ean):
        ok = False
        try:
            res = self._get(self.url, ean, self._raw(ean), self._png(ean))
            if res == "ok":                                # 有主图了：备用图不要了
                ok = True
                for p in (self._braw(ean), self._bpng(ean), self._bchk(ean), self._miss(ean)):
                    _remove(p)
            elif res == "missing" and self.backup_url:     # 主图没有：用备用图
                had = self._backup_path(ean)
                b = "ok" if had else self._get(self.backup_url, ean, self._braw(ean), self._bpng(ean))
                if b == "ok":
                    with open(self._bchk(ean), "w") as f:   # 记下这次问过主地址，一天后再问
                        f.write("")
                    ok = not had                            # 新下载的备用图要通知界面重画
                elif b == "missing":
                    with open(self._miss(ean), "w") as f:
                        f.write("")
            elif res == "missing":                         # 真没有：记下来，一天内不再问
                with open(self._miss(ean), "w") as f:
                    f.write("")
        except Exception:
            pass
        finally:
            with self._lock:
                self._pending.discard(ean)
                self._checking.discard(ean)
                if ok:
                    self._ver[ean] = self._ver.get(ean, 0) + 1
                elif not self._main_path(ean) and not (self.backup_url and self._backup_path(ean)):
                    self._failed.add(ean)
        if ok:
            self.ready.emit(ean)


def _remove(p):
    try:
        if os.path.exists(p):
            os.remove(p)
    except OSError:
        pass


_STORE = None


def store(settings=None):
    """全程序共用一个（第一次用的时候按设置建）"""
    global _STORE
    if _STORE is None:
        from settings import app_dir
        s = settings or {}
        _STORE = ImageStore(os.path.join(app_dir(), "cache", "images"), s.get("image_url") or DEFAULT_URL,
                            bool(s.get("show_images", True)), backup_url(s))
    elif settings is not None:
        _STORE.enabled = bool(settings.get("show_images", True))
        _STORE.set_backup(backup_url(settings))
    return _STORE


class ThumbDelegate(QStyledItemDelegate):
    """
    表格里在格子左边画一张小图（条码取自 ean_col 那一列）。只画看得见的行，所以只下载看得见的商品的图。
    鼠标停在小图上弹出大图（HOVER）；双击小图放大看原图（preview）。size 不给 = 按设置的图片大小。
    """

    def __init__(self, view, ean_col, size=None, settings=None):
        super().__init__(view)
        self.view, self.ean_col, self.size = view, ean_col, size or thumb_size(settings)
        self.settings = settings
        hook_double_click(view, settings)
        self.store = store(settings)
        self.store.ready.connect(self._ready)

    def _ready(self, _ean):
        try:
            self.view.viewport().update()
        except RuntimeError:            # 表格已经关掉
            pass

    def paint(self, p, opt, idx):
        ean = self._ean(idx)
        w = opt.widget
        dpr = w.devicePixelRatioF() if w is not None and hasattr(w, "devicePixelRatioF") else None
        pm = self.store.pixmap(ean, self.size, dpr) if self.store.enabled else None
        if not self.store.enabled or not norm_ean(ean):
            return super().paint(p, opt, idx)
        r = opt.rect
        box = self.image_box(r)
        bg = QStyleOptionViewItem(opt)
        self.initStyleOption(bg, idx)
        w = opt.widget
        (w.style() if w else QApplication.style()).drawPrimitive(QStyle.PE_PanelItemViewItem, bg, p, w)   # 整格背景
        if pm is not None:
            pw, ph = pm.width() / pm.devicePixelRatio(), pm.height() / pm.devicePixelRatio()
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(int(box.left() + (self.size - pw) / 2), int(box.top() + (self.size - ph) / 2), pm)
        else:
            p.save()
            p.setPen(Qt.NoPen)
            c = QColor(opt.palette.mid().color())
            c.setAlpha(40)
            p.setBrush(c)
            p.drawRoundedRect(box, 4, 4)
            p.restore()
        o = QStyleOptionViewItem(opt)
        o.rect = r.adjusted(self.size + 10, 0, 0, 0)
        super().paint(p, o, idx)

    def _ean(self, idx):
        return idx.sibling(idx.row(), self.ean_col).data() if self.ean_col is not None else idx.data()

    def image_box(self, r):
        """格子 r 里小图画在哪"""
        return QRect(r.left() + 4, r.top() + (r.height() - self.size) // 2, self.size, self.size)

    def image_hit(self, rect, idx):
        """双击放大用：(小图所在的框, 条码, 标题)。只有图、没有文字的「图片」列，整格都算"""
        text = idx.data(Qt.DisplayRole) if self.ean_col is not None else ""
        box = rect if not str(text or "").strip() else self.image_box(rect).adjusted(-4, -4, 6, 4)
        return box, self._ean(idx), text

    def helpEvent(self, ev, view, opt, idx):
        """鼠标停在小图上：弹出大图（只用本机已经下载好的原图）"""
        try:
            e = norm_ean(self._ean(idx))
            p = self.store.path(e) if (self.store.enabled and e) else None
            if p and ev.pos().x() <= opt.rect.left() + self.size + 8:
                img = QImage(p)
                if not img.isNull():
                    k = min(1.0, HOVER / max(img.width(), img.height(), 1))
                    url = "file:///" + p.replace("\\", "/").lstrip("/")
                    from i18n import tr
                    note = tr("双击放大")
                    if self.store.is_backup(e):
                        note = tr("备用图，可能不清晰") + " · " + note
                    html = (f'<img src="{url}" width="{int(img.width() * k)}" height="{int(img.height() * k)}">'
                            f'<br><span style="color:gray">{note}</span>')
                    QToolTip.showText(ev.globalPos(), html, view)
                    return True
        except Exception:
            pass
        return super().helpEvent(ev, view, opt, idx)

    def sizeHint(self, opt, idx):
        s = super().sizeHint(opt, idx)
        return QSize(s.width() + self.size + 10, max(s.height(), self.size + 4))


def add_thumbs(table, name_col, ean_col, settings=None):
    """
    商品列表加小图（用户 11-18「这种列表都放缩略图」）：名称那一格左边画图（条码取 ean_col 那一列），行高跟着图片大小。
    设置里关了商品图片就不加。手动定宽的名称列加宽一张图的宽度
    """
    from PySide6.QtWidgets import QHeaderView
    s = settings or {}
    if not s.get("show_images", True):
        return None
    d = ThumbDelegate(table, ean_col, None, s)
    table.setItemDelegateForColumn(name_col, d)
    table.verticalHeader().setDefaultSectionSize(max(table.verticalHeader().defaultSectionSize(), row_height(s)))
    hh = table.horizontalHeader()
    if hh.sectionResizeMode(name_col) == QHeaderView.Interactive:
        table.setColumnWidth(name_col, table.columnWidth(name_col) + d.size + 10)
    return d


def set_label_image(label, ean, size=150, settings=None):
    """详情栏的大图：有图显示，没图藏起来；图还在下载时，下载完自动补上（只要还是同一个商品）"""
    st = store(settings)
    e = norm_ean(ean)
    label._img_ean = e
    label.clear()                 # 先清掉上一个商品的图（没图的商品不能还显示别人的图）
    if not st.enabled or not e:
        label.hide()
        return

    def show():
        if getattr(label, "_img_ean", None) != e:
            return
        pm = st.pixmap(e, size)
        if pm is not None:
            label.setPixmap(pm)
            label.show()
        else:
            label.clear()
            label.hide()
    pm = st.pixmap(e, size)
    if pm is not None:
        label.setPixmap(pm)
        label.show()
        return
    label.hide()
    if not getattr(label, "_img_hooked", False):
        label._img_hooked = True
        def relay(got, lb=label):
            try:
                getattr(lb, "_img_cb", lambda g: None)(got)
            except RuntimeError:          # 窗口已经关掉
                pass
        st.ready.connect(relay)
    label._img_cb = lambda got: show() if got == e else None
    if not getattr(label, "_img_click", False):        # 点一下放大看（原图，最大 600）
        label._img_click = True
        from i18n import tr
        label.setCursor(Qt.PointingHandCursor)
        label.setToolTip(tr("点一下放大"))
        label.mousePressEvent = lambda ev, lb=label: preview(lb, getattr(lb, "_img_ean", None), settings)


def _ev_pos(ev):
    """鼠标事件的位置（新旧 PySide6 写法不一样）"""
    return ev.position().toPoint() if hasattr(ev, "position") else ev.pos()


def _ev_global(ev):
    return ev.globalPosition().toPoint() if hasattr(ev, "globalPosition") else ev.globalPos()


class _DoubleClickImage(QObject):
    """
    装在表格的 viewport 上：双击落在某格的商品小图上 → 放大看大图，并把这次双击吃掉，
    表格自己的双击（打开商品详情、编辑、调货…）就不会再跟着打开第二个窗口（用户 12-02「双击图片会打开两个窗口」）。
    哪里算小图由那一格的委托的 image_hit(格子矩形, idx) → (框, 条码, 标题) 或 None 决定。
    （不能放在委托的 editorEvent 里：Qt 先发 doubleClicked / cellDoubleClicked，再问委托。）
    """

    def __init__(self, view, settings=None):
        super().__init__(view)
        self.view, self.settings = view, settings

    def eventFilter(self, obj, ev):
        from PySide6.QtCore import QEvent
        try:
            if ev.type() != QEvent.MouseButtonDblClick or ev.button() != Qt.LeftButton:
                return False
            v = self.view
            idx = v.indexAt(_ev_pos(ev))
            if not idx.isValid():
                return False
            d = v.itemDelegateForIndex(idx) if hasattr(v, "itemDelegateForIndex") else (
                v.itemDelegateForColumn(idx.column()) or v.itemDelegate())
            hit = getattr(d, "image_hit", None)
            got = hit(v.visualRect(idx), idx) if hit is not None else None
            if not got:
                return False
            box, ean, title = got
            return open_on_double_click(ev, box, ean, v, title, getattr(d, "settings", None) or self.settings)
        except Exception:
            return False


def hook_double_click(view, settings=None):
    """表格 / 列表开启「双击商品小图放大」（每个表格只装一次；委托要有 image_hit）"""
    try:
        if getattr(view, "_img_dbl", None) is None and hasattr(view, "viewport"):
            view._img_dbl = _DoubleClickImage(view, settings)
            view.viewport().installEventFilter(view._img_dbl)
    except Exception:
        pass


def open_on_double_click(ev, box, ean, view, title=None, settings=None):
    """
    所有表格 / 列表的商品小图共用（用户 12-02「所有列表的图片列里面的图片双击都需要可以放大」）：
    在 box 里左键双击 → 放大看原图，返回 True（这次双击就不再当成「打开商品 / 编辑」）。
    图还没下载好：鼠标旁边提示一句并开始下载。不在图上、没条码、关了图片 → False，照原来处理双击。
    由 _DoubleClickImage 调用：返回 True 时这次双击被吃掉，表格自己的双击不会再执行。
    """
    from PySide6.QtCore import QEvent, QTimer
    try:
        if ev.type() != QEvent.MouseButtonDblClick or ev.button() != Qt.LeftButton:
            return False
        st = store(settings)
        e = norm_ean(ean)
        if not st.enabled or not e or not box.contains(_ev_pos(ev)):
            return False
        if not st.path(e):
            from i18n import tr
            st.request(e)
            QToolTip.showText(_ev_global(ev), tr("这个商品还没有图片（图片服务器上没有，或者还在下载）"), view)
            return True

        def show():                               # 等这次鼠标事件处理完再弹窗（不在委托里开对话框的事件循环）
            try:
                preview(view, e, settings, title)
            except RuntimeError:                  # 表格已经关掉
                pass
        QTimer.singleShot(0, show)
        return True
    except Exception:
        return False


def preview(parent, ean, settings=None, title=None):
    """放大看商品图（按原图，最大 PREVIEW 像素、不超出屏幕，高分屏也清楚）。点一下图或按 Esc 关掉"""
    from PySide6.QtWidgets import QDialog, QVBoxLayout, QLabel
    from PySide6.QtGui import QGuiApplication
    st = store(settings)
    p = st.path(norm_ean(ean)) if ean else None
    if not p:
        return
    img = QImage(p)
    if img.isNull():
        return
    side = min(PREVIEW, max(img.width(), img.height()))
    try:
        scr = (parent.screen() if hasattr(parent, "screen") else None) or QGuiApplication.primaryScreen()
        av = scr.availableGeometry()
        side = min(side, max(120, av.height() - 120), max(120, av.width() - 80))      # 1366×768 笔记本上也放得下
    except Exception:
        pass
    pm = st.pixmap(ean, side, parent.devicePixelRatioF() if hasattr(parent, "devicePixelRatioF") else None)
    if pm is None:
        return
    dlg = QDialog(parent.window() if hasattr(parent, "window") else None)
    name = " ".join(str(title or "").split())
    t = f"{name} · {norm_ean(ean)}" if name else str(norm_ean(ean))
    if st.is_backup(ean):
        from i18n import tr
        t += " · " + tr("备用图，可能不清晰")
    dlg.setWindowTitle(t)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(12, 12, 12, 12)
    lb = QLabel()
    lb.setAlignment(Qt.AlignCenter)
    lb.setPixmap(pm)
    lay.addWidget(lb)
    lb.mousePressEvent = lambda ev: dlg.accept()
    dlg.exec()
