"""商品图片（product_images.py）：条码整理、服务器文件夹名、没有图的标记"""
import os
import time

import product_images as PI


def test_norm_ean_and_candidates():
    assert PI.norm_ean(" 8002910029470 ") == "8002910029470"
    assert PI.norm_ean(8002910029470.0) == "8002910029470"
    assert PI.norm_ean("ABC") == "" and PI.norm_ean(None) == "" and PI.norm_ean("123") == ""
    assert PI.candidates("8002910029470") == ["8002910029470"]
    assert PI.candidates("83887775320") == ["83887775320", "0083887775320"]     # 数据库去掉了前面的 0
    assert PI.DEFAULT_URL.format(ean="8002910029470") == "https://img.casaete.top/prodotti/8002910029470/01.webp"


def test_missing_marker_expires(tmp_path):
    st = PI.ImageStore(str(tmp_path), enabled=True)
    assert not st.known_missing("8002910029470")
    p = st._miss("8002910029470")
    open(p, "w").close()
    assert st.known_missing("8002910029470")
    old = time.time() - (PI.MISS_DAYS + 1) * 86400
    os.utime(p, (old, old))
    assert not st.known_missing("8002910029470")                                 # 过了 7 天再问一次


def test_thumb_size_and_row_height():
    import product_images as PI
    assert PI.thumb_size({}) == 64
    assert PI.thumb_size({"image_size": "s"}) == 40
    assert PI.thumb_size({"image_size": "l"}) == 96
    assert PI.row_height({"image_size": "l"}) == 104
    assert PI.row_height({"show_images": False, "image_size": "l"}) == 34
    assert PI.row_height({"image_size": "s"}) == 48


def test_403_not_marked_missing_and_old_markers_cleared(tmp_path):
    d = str(tmp_path)
    open(os.path.join(d, "8002910029470.none"), "w").close()          # 旧版本记下的「没有图」
    st = PI.ImageStore(d, enabled=True)
    assert not os.path.exists(os.path.join(d, "8002910029470.none"))  # 作废一次
    PI.ImageStore(d, enabled=True)                                     # 第二次打开不再清

    class R:
        def __init__(self, code):
            self.status_code, self.content = code, b""

    class S:
        def __init__(self, code):
            self.code = code

        def get(self, url, timeout=0):
            return R(self.code)
    st._session = S(403)
    st._fetch("8002910029471")
    assert not st.known_missing("8002910029471")                       # 服务器拒绝：不当成没有图
    st._session = S(404)
    st._fetch("8002910029472")
    assert st.known_missing("8002910029472")                           # 真没有：记一天


def test_double_click_thumb_opens_preview_only(tmp_path, monkeypatch):
    """双击表格里的小图 → 只放大看大图（表格自己的双击，例如打开商品详情，不能也跟着开）；双击名称文字 → 照原来"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem
    from PySide6.QtGui import QImage, QColor
    from PySide6.QtCore import Qt, QPoint
    from PySide6.QtTest import QTest
    app = QApplication.instance() or QApplication([])
    st = PI.ImageStore(str(tmp_path), enabled=True)
    monkeypatch.setattr(PI, "_STORE", st)
    ean = "8002910029470"
    img = QImage(50, 50, QImage.Format_RGB32)
    img.fill(QColor("red"))
    img.save(st._png(ean))
    shown, opened = [], []
    monkeypatch.setattr(PI, "preview", lambda parent, e, settings=None, title=None: shown.append((e, title)))
    t = QTableWidget(1, 2)
    t.setItem(0, 0, QTableWidgetItem("SAPONE"))
    t.setItem(0, 1, QTableWidgetItem(ean))
    t.setColumnWidth(0, 300)
    t.verticalHeader().setDefaultSectionSize(48)
    t.setItemDelegateForColumn(0, PI.ThumbDelegate(t, 1, 40, {}))
    t.cellDoubleClicked.connect(lambda k, c: opened.append((k, c)))
    t.resize(500, 200)
    t.show()
    app.processEvents()
    r = t.visualRect(t.model().index(0, 0))

    def dbl(x):
        p = QPoint(r.left() + x, r.center().y())
        QTest.mouseClick(t.viewport(), Qt.LeftButton, Qt.NoModifier, p)
        QTest.mouseDClick(t.viewport(), Qt.LeftButton, Qt.NoModifier, p)
        app.processEvents()

    dbl(20)                                                             # 小图上：只放大
    assert shown == [(ean, "SAPONE")] and opened == []
    dbl(200)                                                            # 名称文字上：照原来（不放大）
    assert shown == [(ean, "SAPONE")] and opened == [(0, 0)]
    t.item(0, 0).setText("")                                            # 只有图的「图片」列：整格都算
    dbl(200)
    assert len(shown) == 2 and opened == [(0, 0)]
    t.close()


def _png_bytes():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QImage, QColor
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    img = QImage(8, 8, QImage.Format_RGB32)
    img.fill(QColor("red"))
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


class _Srv:
    """假的图片服务器：{网址: 字节}，没有的回 404；down=True 全部回 503"""

    def __init__(self, files=None):
        self.files, self.down, self.asked = dict(files or {}), False, []

    def get(self, url, timeout=0):
        self.asked.append(url)

        class R:
            pass
        r = R()
        if self.down:
            r.status_code, r.content = 503, b""
        elif url in self.files:
            r.status_code, r.content = 200, self.files[url]
        else:
            r.status_code, r.content = 404, b""
        return r


def test_backup_image_used_when_main_missing_and_replaced_later(tmp_path):
    """主图 404 → 取 scheda 备用图；一天后回主地址再问，主图传上去了就换成主图、删掉备用图"""
    e = "8002910029470"
    main, back = PI.DEFAULT_URL.format(ean=e), PI.BACKUP_URL.format(ean=e)
    st = PI.ImageStore(str(tmp_path), enabled=True, backup_url=PI.BACKUP_URL)
    got = []
    st.ready.connect(got.append)
    st._session = _Srv({back: _png_bytes()})
    st._fetch(e)
    assert st.path(e) == st._braw(e) and st.is_backup(e) and got == [e]
    assert not st.known_missing(e)                                     # 有备用图：不算「没有图」
    assert not st._recheck_due(e)                                      # 今天刚问过主地址

    # 一天内：显示备用图，不回主地址问
    st._session = _Srv({main: _png_bytes()})
    assert st.pixmap(e, 30, 1.0) is not None
    st._pool.shutdown(wait=True)
    assert st._session.asked == [] and st.is_backup(e)

    # 一天后（新打开程序）：显示备用图的同时回主地址问，主图有了 → 换成主图
    old = time.time() - (PI.MISS_DAYS + 1) * 86400
    os.utime(st._bchk(e), (old, old))
    st2 = PI.ImageStore(str(tmp_path), enabled=True, backup_url=PI.BACKUP_URL)
    st2._session = _Srv({main: _png_bytes()})
    assert st2.pixmap(e, 30, 1.0) is not None                          # 先照样显示备用图
    st2._pool.shutdown(wait=True)
    assert st2._session.asked == [main]
    assert st2.path(e) == st2._raw(e) and not st2.is_backup(e)
    assert not os.path.exists(st2._braw(e)) and not os.path.exists(st2._bchk(e))
    assert st2._ver.get(e) == 1                                        # 内存里的旧小图不再用


def test_backup_recheck_main_still_missing_keeps_backup(tmp_path):
    e = "8002910029470"
    back = PI.BACKUP_URL.format(ean=e)
    st = PI.ImageStore(str(tmp_path), enabled=True, backup_url=PI.BACKUP_URL)
    st._session = _Srv({back: _png_bytes()})
    st._fetch(e)
    old = time.time() - (PI.MISS_DAYS + 1) * 86400
    os.utime(st._bchk(e), (old, old))
    st._session = _Srv({})
    st._fetch(e)                                                       # 回主地址问：还是没有
    assert st._session.asked == [PI.DEFAULT_URL.format(ean=e)]         # 备用图已经有了，不重新下载
    assert st.is_backup(e) and not st._recheck_due(e) and e not in st._failed


def test_backup_not_tried_when_server_refuses_or_switched_off(tmp_path):
    e = "8002910029470"
    back = PI.BACKUP_URL.format(ean=e)
    st = PI.ImageStore(str(tmp_path), enabled=True, backup_url=PI.BACKUP_URL)
    st._session = _Srv({back: _png_bytes()})
    st._session.down = True
    st._fetch(e)                                                       # 主地址出错（不是 404）：不去取备用图
    assert st.path(e) is None and not st.known_missing(e)
    off = PI.ImageStore(str(tmp_path / "off"), enabled=True)            # 设置里关了备用图
    off._session = _Srv({back: _png_bytes()})
    off._fetch(e)
    assert off.path(e) is None and off.known_missing(e) and back not in off._session.asked
    # 两个都没有：记「没有图」，一天内不再问
    st._session = _Srv({})
    st._fetch("8002910029471")
    assert st.known_missing("8002910029471")


def test_backup_setting_and_switching_hides_backup(tmp_path):
    assert PI.backup_url({}) == "https://img.casaete.top/scheda/{ean}/01.webp"
    assert PI.backup_url({"image_backup": False}) is None
    assert PI.backup_url({"image_backup_url": "https://x/{ean}.webp"}) == "https://x/{ean}.webp"
    e = "8002910029470"
    st = PI.ImageStore(str(tmp_path), enabled=True, backup_url=PI.BACKUP_URL)
    st._session = _Srv({PI.BACKUP_URL.format(ean=e): _png_bytes()})
    st._fetch(e)
    assert st.path(e)
    st.set_backup(None)                                                # 关掉：不再显示备用图
    assert st.path(e) is None and not st.is_backup(e)
    st.set_backup(PI.BACKUP_URL)
    assert st.path(e) == st._braw(e)


def test_short_ean_backup_tries_padded_folder(tmp_path):
    e = "83887775320"
    st = PI.ImageStore(str(tmp_path), enabled=True, backup_url=PI.BACKUP_URL)
    st._session = _Srv({PI.BACKUP_URL.format(ean=e.zfill(13)): _png_bytes()})
    st._fetch(e)
    assert st.is_backup(e)


def test_excel_image_formula_falls_back_to_backup():
    """Excel 图片公式：主地址读不到读备用地址；关了备用图只读主地址"""
    f = PI.image_formula("8002910029470", None, 48, backup=PI.BACKUP_URL)
    assert f == ('IFERROR(_xlfn.IMAGE("https://img.casaete.top/prodotti/8002910029470/01.webp","",3,48,48),'
                 'IFERROR(_xlfn.IMAGE("https://img.casaete.top/scheda/8002910029470/01.webp","",3,48,48),""))')
    assert PI.image_formula("8002910029470", None, 40, backup=None) == \
        'IFERROR(_xlfn.IMAGE("https://img.casaete.top/prodotti/8002910029470/01.webp","",3,40,40),"")'
    assert "scheda" in PI.image_formula("8002910029470")             # 默认跟着设置（默认开）


def test_server_update_clears_missing(tmp_path):
    """服务器更新了（版本文件变了）：「没有图」作废、界面收到重画通知；没变化不动；问不到不动"""
    assert PI.version_url(PI.DEFAULT_URL) == "https://img.casaete.top/prodotti/_version.txt"
    assert PI.version_url(PI.BACKUP_URL) == "https://img.casaete.top/scheda/_version.txt"
    assert PI.version_url("") is None
    st = PI.ImageStore(str(tmp_path), enabled=True, backup_url=PI.BACKUP_URL)

    class R:
        def __init__(self, code, text=""):
            self.status_code, self.text = code, text
    vers = {"prodotti": "1", "scheda": "1"}

    def get(u):
        return R(200, vers["prodotti" if "/prodotti/" in u else "scheda"])
    got = []
    st.ready.connect(got.append)
    st.check_server(get)                                       # 第一次：记下版本
    open(st._miss("8006330010155"), "w").close()               # 一天内不再问的「没有图」
    st._failed.add("8006330010155")
    assert st.known_missing("8006330010155")
    assert not st.check_server(get)                            # 没变：不动
    assert st.known_missing("8006330010155")
    vers["scheda"] = "2"                                       # 传了一批采购表图片上去
    assert st.check_server(get)
    assert not st.known_missing("8006330010155") and "8006330010155" not in st._failed
    assert "8006330010155" in got                              # 表格那一格重画 → 重新取
    assert not st.check_server(lambda u: R(403))               # 服务器拒绝：看不出来，不动
    open(st._miss("8006330010156"), "w").close()
    assert not st.check_server(lambda u: (_ for _ in ()).throw(OSError("offline")))
    assert st.known_missing("8006330010156")


def test_no_version_files_keeps_old_behaviour(tmp_path):
    st = PI.ImageStore(str(tmp_path), enabled=True, backup_url=PI.BACKUP_URL)

    class R:
        status_code, text = 404, ""
    open(st._miss("8006330010667"), "w").close()
    assert not st.check_server(lambda u: R())                  # 老服务器还没有版本文件：照旧
    assert st.known_missing("8006330010667")
