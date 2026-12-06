"""
DETERSIVO「缺货找替代」页（2026-12-06 用户：「表格里面看太麻烦了，能不能直接在程序里面加这个功能，就直接把之前的缺失查找
换成这个功能，这个缺失查找是旧程序遗留下来的，一点用没有」）。原来的「缺失查找」页（missing_page / matcher）不用了。

  页头：大标题 + 一句话（缺货 n 个 · 可以换 a · 要人看 b · 找不到 c）+ 右边 开始查找 · 重新检查清单
  内容：和 Griglia「找替代商品」同一个界面（griglia_replace_dialog.ReplaceDialog，deter=True 放进页面里）：
        左边一行一个缺货商品（小图 · 门店 · 箱数 · 替代成 · 规格 · 相似度 · 最低价），右边原商品 → 替代成两张卡 + 候选、
        可以在这周报价里搜；勾好点「登记替代」（Griglia 里有的替换进 Griglia，没有的只记替代记录，都先确认）
  数据：检查门店清单的结果（DETERSIVO 第 ② 步的表格）里要订、几家批发商都没报价的商品；业务在 deter_replace / commands。
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout, QMessageBox

from i18n import tr
from theme import T

TIP = ("这周门店清单里要订、几家批发商都没有报价的商品，在这周报价里找最相似的（名字、品牌、规格、条码前缀）。\n"
       "相似度 ≥ 80%、而且规格对得上（几个装一样、相差不超过 25%）的先勾上，都要看一眼再登记。\n"
       "登记替代：原商品在 Griglia 里的，照「找替代商品」替换进 Griglia；不在 Griglia 里的，只记替代记录。\n"
       "登记以后再检查一次门店清单，这些商品就换成替代商品去比价。")


def qss():
    return ""


def build(win):
    """建页面，返回 QWidget（main.MainWindow._page_missing 调）"""
    from page_kit import Hero, button
    from erp_widgets import EmptyState
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(28, 24, 28, 20)
    lay.setSpacing(14)
    hero = Hero(tr("缺货找替代"), tr("还没有查找。先检查门店清单，再点「开始查找」。"), tip=tr(TIP))
    win._repl_hero = hero
    win._repl_btn_recheck = hero.add(button(tr("重新检查清单"), lambda: _recheck(win),
                                            tip=tr("登记了替代商品以后，再检查一次门店清单，替代商品才会换进去")))
    win._repl_btn_recheck.hide()
    win._repl_btn_find = hero.add(button(tr("开始查找"), lambda: run(win), primary=True))
    lay.addWidget(hero)
    empty = EmptyState("search", tr("还没有查找结果"), tr(TIP))
    b = button(tr("开始查找"), lambda: run(win), primary=True)
    empty.buttons.addWidget(b, 0, Qt.AlignHCenter)
    lay.addWidget(empty, 1)
    win._repl_empty = empty
    win._repl_lay = lay
    win._repl_view = None
    win._miss_page = w
    return w


def _rows(win):
    oc = getattr(win, "order_check", None)
    return list(getattr(oc, "rows", None) or []), oc


def run(win):
    """开始查找：后台读报价、算候选（会用 Excel 读个别报价 → excel_call）"""
    import commands as CMD
    import workspace as W
    from erp_widgets import BusyDialog, excel_call
    rows, oc = _rows(win)
    if not rows:
        QMessageBox.information(win, tr("缺货找替代"), tr("还没有检查门店清单。先在 DETERSIVO 采购第 ② 步检查清单，再来查找。"))
        return
    if oc is not None and getattr(oc, "running", False):
        QMessageBox.information(win, tr("缺货找替代"), tr("门店清单还在检查，检查完再查找。"))
        return
    root = win.ws_root() if hasattr(win, "ws_root") else ""
    pdir = W.price_dir(root) if root else ""
    settings = getattr(oc, "settings", None) or {}
    res, err = BusyDialog.run(win, tr("缺货找替代"), tr("正在读这周报价、找相似的商品…"),
                              lambda: excel_call(lambda: CMD.deter_replacements(settings, rows, root, pdir, log=win.log)))
    if err:
        QMessageBox.warning(win, tr("缺货找替代"), tr("查找失败：{0}", err))
        return
    win._repl_res = dict(res, root=root, settings=settings)
    show(win)
    win.log(tr("✔ 缺货找替代：{0}", summary(res["sugg"])))


def summary(sugg):
    import deter_replace as DR
    c = DR.counts(sugg)
    return tr("缺货 {0} 个 · 可以换 {1} · 要人看 {2} · 找不到 {3}", len(sugg), c[DR.OK], c[DR.LOOK], c[DR.NONE])


def show(win):
    import griglia_replace_dialog as RD
    res = getattr(win, "_repl_res", None)
    if not res:
        return
    sugg = res["sugg"]
    old = win._repl_view
    if old is not None:
        win._repl_lay.removeWidget(old)
        old.deleteLater()
        win._repl_view = None
    if not sugg:
        win._repl_hero.set_sub(tr("这周要订的商品都有报价，没有缺货的。"))
        win._repl_empty.show()
        return
    win._repl_hero.set_sub(summary(sugg))
    win._repl_empty.hide()
    v = RD.ReplaceDialog(win._miss_page, res["settings"], res["grid"] or {"items": {}, "struck": {}, "path": ""},
                         sugg, res["pool"], deter=True)
    v.root = res.get("root")
    v.on_applied = lambda r, picks: _applied(win, r, picks)
    win._repl_lay.addWidget(v, 1)
    win._repl_view = v
    v.show()


def _applied(win, r, picks):
    g = r.get("griglia") or {}
    n_g = len(g.get("written") or [])
    n = n_g + (r.get("recorded") or 0)
    win.log(tr("缺货找替代：登记了 {0} 个替代商品（替换进 Griglia {1} 个，只记录 {2} 个）", n, n_g, r.get("recorded") or 0)
            + (tr("，Griglia 备份：{0}", g.get("backup")) if g.get("backup") else ""))
    done = {o["ean"] for o, _c in picks} - set(r.get("skipped") or [])
    res = win._repl_res
    res["sugg"] = [x for x in res["sugg"] if x["old"]["ean"] not in done]
    show(win)
    win._repl_btn_recheck.show()
    win._repl_btn_recheck.setObjectName("Primary")
    win._repl_btn_recheck.style().unpolish(win._repl_btn_recheck)
    win._repl_btn_recheck.style().polish(win._repl_btn_recheck)
    win.show_toast(tr("登记了 {0} 个替代商品。重新检查门店清单以后换进去", n),
                   action=(tr("重新检查清单"), lambda: _recheck(win)))


def _recheck(win):
    if QMessageBox.question(win, tr("重新检查清单"),
                            tr("重新检查一次门店清单：登记过的商品换成替代商品，再读一次报价。\n"
                               "审核过的箱数照上次的（审核记录），清单改过的才要重新审。确定？")) != QMessageBox.Yes:
        return
    win._repl_btn_recheck.hide()
    win.go_page("order")
    win._cmp_show(0)
    win.start_check()


def restyle(win):
    v = getattr(win, "_repl_view", None)
    if v is not None:
        v.update()
    _ = T
