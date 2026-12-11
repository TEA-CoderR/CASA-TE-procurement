"""
BMS 分货实测（2026-12-03 用户「没测的全部测」）：在用户电脑上用真实数据库 / 订单跟踪 / 06 订单文件，把真实页面跑一遍。
只读：本机的分货记录（改的件数 / 换条码确认 / 手动分货）全部换到临时文件夹，设置不保存，数据库只查，不发任何东西。
导出的文件、截图也在临时文件夹。运行：python tools/bms_split_e2e.py [CARICO 文件]   （在程序文件夹里，PYTHONPATH=程序文件夹）
"""
import copy
import glob
import os
import shutil
import sys
import tempfile
import time
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.getcwd()
sys.path.insert(0, HERE)

from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

app = QApplication.instance() or QApplication(sys.argv)
import theme
import settings as ST

real_settings = ST.load_settings()
try:
    theme.set_theme("light")
    app.setStyleSheet(theme.build_qss())
except Exception:
    pass
import bms_split as B
import commands as C
import main as M
import bms_split_page as P
import product_images as PI

TMP = tempfile.mkdtemp(prefix="bms_e2e_")
for name in ("edits", "links", "manual"):
    p = os.path.join(TMP, f"{name}.json")
    setattr(B, f"{name}_path", (lambda p=p: p))
real_cache = B.plan_cache_path()
if os.path.exists(real_cache):
    shutil.copy(real_cache, os.path.join(TMP, "plans.json"))           # 复制一份读过的分货单（快），不动原来的
B.plan_cache_path = lambda: os.path.join(TMP, "plans.json")
import bms_split_notes as N                                              # 共享记录（同步文件夹）也换到临时文件夹
N.folder_of = lambda settings: os.path.join(TMP, "shared")
B.shared_marker_path = lambda: os.path.join(TMP, "shared.done")
ST.save_settings = lambda *a, **k: None                                 # 页面会记列宽：这次不存
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
WARN = []
QMessageBox.warning = staticmethod(lambda *a, **k: WARN.append(str(a[2] if len(a) > 2 else a)))
settings = copy.deepcopy(real_settings)
OK, BAD = [], []


def check(name, cond, detail=""):
    (OK if cond else BAD).append(f"{name}{'：' + detail if detail else ''}")
    print(("  ✓ " if cond else "  ✗ ") + name + (f"：{detail}" if detail else ""))


class Win(QMainWindow):
    def __init__(self):
        super().__init__()
        self.toasts = []

    def log(self, m):
        print("    日志：", m)

    def show_toast(self, m, *a, **k):
        self.toasts.append(m)
        print("    提示：", m)

    def notify(self, m):
        pass


def step(title, fn):
    print(f"\n== {title}")
    t0 = time.time()
    try:
        r = fn()
        print(f"  （{time.time() - t0:.1f} 秒）")
        return r
    except Exception as e:
        BAD.append(f"{title}：出错 {e}")
        print("  ✗ 出错：", e)
        traceback.print_exc()
        return None


def load():
    return B.load(settings, log=lambda m: None)


# 1. 读取
res = step("读取（真实数据库 + 订单跟踪 + 06 订单文件）", load)
if res is None:
    sys.exit(1)
tasks = res["tasks"]
swaps = [(t, x) for t in tasks for x in t["lines"] if x.get("swap")]
print(f"  {len(tasks)} 张单到了货，{len(res['unmatched'])} 张对不上，问题 {res['errors'][:3]}")
print(f"  疑似换条码 {len(swaps)} 个：")
for t, x in swaps[:20]:
    print(f"    {t['order']['supplier'][:16]} | {x['desc'][:34]} {x['code']} → {x['swap']['desc'][:34]} {x['swap']['code']} | {x['swap']['why']}")
check("读取成功", bool(tasks))

# 2. 页面 + 图片
win = Win()
pg = P.BmsSplitPage(win, settings, M._UI)
pg.refresh = lambda: None
win.setCentralWidget(pg.build())
win.resize(1366, 768)
pg._loaded((res, None))
app.processEvents()


def images():
    t = next((t for t in tasks if len(t["lines"]) >= 5), tasks[0])
    k = next(i for i, x in enumerate(pg.tasks) if x is t)
    row = pg.ctl_t.visible.index(k)
    pg.tl.selectRow(row)
    app.processEvents()
    st = PI.store(settings)
    eans = [B.image_ean(x, res.get("barcodes")) for x in t["lines"][:15]]
    for e in eans:
        st.request(e)
    end = time.time() + 25
    while time.time() < end and any(e and not st.has_cached(e) and not st.known_missing(e) and e not in st._failed for e in eans):
        app.processEvents()
        time.sleep(0.2)
    got = sum(1 for e in eans if e and st.has_cached(e))
    print(f"  {t['order']['supplier']}：前 {len(eans)} 个商品有图 {got} 个（没有条码 {sum(1 for e in eans if not e)} 个）")
    on = settings.get("show_images", True)
    check("商品列表有小图", (pg.thumbs is not None) == bool(on), "设置里图片开关" + ("开着" if on else "关着"))
    check("商品图片取得到", got > 0, f"{got}/{len(eans)}")
    win.grab().save(os.path.join(TMP, "1_列表.png"))


step("商品图片", images)


# 3. 疑似换条码：筛选、确认、导出、取消
def swap_flow():
    if not swaps:
        print("  这 90 天没有疑似换条码，跳过（逻辑已在测试里跑过）")
        return
    t, x = swaps[0]
    k = next(i for i, y in enumerate(pg.tasks) if y["id"] == t["id"])
    pg.tl.selectRow(pg.ctl_t.visible.index(k))
    app.processEvents()
    pg.seg.changed.emit("swap")
    pg.seg.set_current("swap")
    app.processEvents()
    r = next(r for r in range(pg.t.rowCount()) if (pg._cell_line(r) or {}).get("key") == x["key"])
    check("筛选「疑似换条码」能看到这一行", pg.t.item(r, 2).text() == "疑似换条码" or "EAN" in pg.t.item(r, 2).text())
    pg.t.selectRow(r)
    app.processEvents()
    check("选中后出现「是同一商品 / 不是同一商品」", not pg.b_same.isHidden() and not pg.b_notsame.isHidden())
    win.grab().save(os.path.join(TMP, "2_疑似换条码.png"))
    old_key = x["swap"]["key"]
    pg._swap(True)
    old = next(y for y in pg.cur["lines"] if y["key"] == old_key)
    check("确认后按原商品算到货", old["A"] > 0 and bool(old.get("swap_in")), f"{old['desc'][:30]} 到 {old['A']} 件，分 {old['alloc']}")
    out = os.path.join(TMP, "Nuovi_EAN.xlsx")
    n = C.bms_split_export_links(settings, out)
    check("导出要关联的新条码", n == 1 and os.path.exists(out), out)
    pg.seg.changed.emit("all")
    app.processEvents()
    r = next(r for r in range(pg.t.rowCount()) if pg._cell_line(r) is old)
    pg.t.selectRow(r)
    check("确认过的行出现「取消关联」", not pg.b_unlink.isHidden())
    pg._unlink()
    check("取消关联后回到疑似换条码", any(y.get("swap") for y in pg.cur["lines"]) and not B.load_links()["yes"])


step("疑似换条码", swap_flow)


# 4. 手动分货：用真实的一张入库单做一个 CARICO 文件 + 它的订单文件；也试用户给的 CARICO（有的话）
def write_carico(path, arrival):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "ITO-CARICO-TEST"
    ws.append(["商品编号", "商品条码", "商家编码", "商品名称", "入货价格", "销售价格", "数量"])
    for x in arrival["lines"]:
        ws.append([x["code"], x["ean"], x["sup_code"], x["desc"], x["price"], None, x["qty"]])
    wb.save(path)


def manual_flow():
    t = next((t for t in tasks if t["order"].get("file") and len(t["arrivals"]) == 1 and t["has_plan"]), None)
    if t is None:
        print("  没有一张单只有一张入库单又有订单文件，跳过")
        return
    sup = B.safe_name(t["order"]["supplier"])
    rc = os.path.join(TMP, f"CARICO-TEST{sup}.xlsx")
    write_carico(rc, t["arrivals"][0])
    d = P.ManualDialog(win, pg)
    d.e_rc.setText(rc)
    d.e_plan.setText(t["order"]["file"])
    d.e_sup.setText("TEST " + t["order"]["supplier"])
    d._go()
    check("手动分货对话框读得了两个文件", bool(d.result_id), d.result_id or "；".join(WARN[-1:]))
    res2 = load()
    m = next((x for x in res2["tasks"] if x["id"] == d.result_id), None)
    check("刷新后出现这张手动分货", m is not None)
    if m:
        same = m["per_store"] == t["per_store"]
        check("手动分货和自动对上的结果一样", same, f"手动 {m['per_store']} / 自动 {t['per_store']}")
        out = os.path.join(TMP, "Distribuzione_manuale.xlsx")
        try:
            C.bms_split_export(settings, m, out)
            check("手动分货导出门店分货清单并逐行核对", os.path.exists(out))
        except Exception as e:
            check("手动分货导出门店分货清单并逐行核对", "红字" in str(e), str(e))
    user = [p for p in glob.glob(os.path.join(os.path.expanduser("~"), "*", "CARICO*.xlsx"))
            + glob.glob(os.path.join(os.path.expanduser("~"), "Downloads", "**", "CARICO*.xlsx"), recursive=True)]
    if len(sys.argv) > 1:
        user = [sys.argv[1]] + user
    if user:
        a = B.read_receipt(user[0])
        print(f"  用户的 {os.path.basename(user[0])}：{len(a['lines'])} 行 {sum(x['qty'] for x in a['lines'])} 件，供应商猜成 {a['supplier']}")
        check("读得了用户给的 CARICO 文件", bool(a["lines"]))
    else:
        print("  电脑上没找到用户给的 CARICO 文件（下载 / 桌面），只用了程序做的那份")
    return t


auto = step("手动分货", manual_flow)


# 5. 更换分货单 / 恢复
def plan_flow():
    t = next((t for t in res["tasks"] if t["order"].get("file") and not t["order"].get("manual")), None)
    if t is None:
        return
    pl = C.bms_split_set_plan(settings, t, t["order"]["file"])
    check("更换分货单读得了文件", bool(pl and pl["items"]))
    res3 = load()
    t3 = next(x for x in res3["tasks"] if x["id"] == t["id"])
    check("刷新后这张单写着「手动指定的订单文件」", t3["order"].get("file_how") == "manual")
    C.bms_split_set_plan(settings, t3, None)
    res4 = load()
    t4 = next(x for x in res4["tasks"] if x["id"] == t["id"])
    check("恢复自动找的分货单", t4["order"].get("file_how") != "manual", t4["order"].get("file_how"))


step("更换分货单", plan_flow)

print(f"\n通过 {len(OK)} 项，没通过 {len(BAD)} 项")
for b in BAD:
    print("  ✗", b)
print("临时文件夹（截图、导出的文件）：", TMP)
