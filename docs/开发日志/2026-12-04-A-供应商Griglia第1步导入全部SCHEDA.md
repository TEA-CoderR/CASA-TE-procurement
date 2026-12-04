# 2026-12-04 A：供应商 Griglia 第 1 步——全部供应商的 SCHEDA 导入程序（只看）

- 谁：A · 分支 claude/project-thread-dbgu3y
- 用户原话：「现在我们程序里面只有DETERSIVO的GRIGLIA，我想把其他供应商的GRIGLIA也全部导进去，这样更方便我们之后对这些供应商产品信息的修改，比如说价格变动，箱规变动，我们都可以第一时间修改，你帮我好好重新设计一下GRIGLIA模块」。方案见 claude.ai「Griglia 模块重新设计方案（全部供应商）」，用户 12-04 选「按方案开始第 1 步」，方案最后五件事「都按你的建议做」：
  1. 订货 SCHEDA（04 总仓 / 03 门店）为准，供应商档案（3 SCHEDA OGNI FORNITORI）以后只补品牌 / 分类 / PVP / 哪家店卖；
  2. 写回 SCHEDA 要点「更新 SCHEDA」才写，不自动；
  3. 同一条码在两家供应商两家都留；
  4. 格式不标准的（Rotolificio、SAIS 季节单、VARTA）先不导入，列在导入检查里；
  5. 存在同步文件夹「2 Griglia per gli ordini\Griglia programma」。
- 改了什么：
  - 新 `supplier_grid.py`（不依赖界面）：`sources` = 总仓采购 / 门店采购页读的同一批 SCHEDA（`store_orders.list_schede`）；`read_scheda` 一份 SCHEDA → 一家供应商（商品按第一张门店页 / GRIGLIA 几页读，五家门店页 + 汇总页 GRIGLIA PER TUTTI PDV 的行号都记着，以后写回用；ANAGRAFICA 整页；起订量 `read_moq`）；商品键 = 条码（没有用编号 / 货号 + 品名）+ 供应商货号（HENKEL 同一条码几种包装）。导入检查 `ISSUES`：文件读不了 · 没导入的文件（备份 / 同一家第二份）· 门店页和汇总页不一样 · 同一条码好几行 · 两家供应商都有 · 没写件价 · 件价可疑（< €0.05）· 没写箱规 · 箱规可疑（> 1000）· 没有条码。`save_import` 存 `base\suppliers_<时间>_<电脑>.json.gz` + 每台电脑自己的 `log_<电脑>_<用户>.jsonl`（op import）；`Book.changed_files` 按大小 + 修改时间看导入后 SCHEDA 改过 / 新加 / 不见了的。
  - 新 `supplier_grid_page.py`：Griglia 入口新标签「供应商 Griglia」（`grid_sup`）。页头 导入检查（n）· ⋯（打开数据文件夹）· 从 SCHEDA 导入（TaskDialog 一个文件一个文件走进度，可后台）；导入后 SCHEDA 改过的一行提示 +「重新导入」；左边供应商树（总仓 / 门店 → 星期 → 供应商，商品数、⚠ 要核对数，能搜）；右边供应商名 · 公司 · 起订 · 邮箱，「供应商资料」（ANAGRAFICA）、「打开 SCHEDA」；全部商品 / 要核对的；商品表带图片（TableSortFilter lazy + remember + FillColumn）。导入检查窗口一种问题一个分段，双击跳到那家供应商那一行，能导出 Excel。
  - main.py 加页面，spec 加两个模块，translations 加 A 的翻译。
  - **只读 SCHEDA，不改任何 Excel**；只在 Griglia programma 里新建文件。
- 用真实数据核对：用户电脑上拷了 19 个文件（04 / 03 各几家 + 档案 HENKEL）在云端跑：总仓抽查的 13 个文件五家门店页商品、件价、箱规完全一样；PTS SRL 14 个商品没写件价 / 箱规（原表就是空的）；HENKEL 174 行里 83 行是同一条码不同包装。在用户电脑上只读跑了全部 96 个（没存）：9.3 秒，95 家供应商、14,087 个商品，没有读不了的文件（PTS 备份跳过）；要核对 63 个：VISCIO 汇总页比门店页多 37 个商品（门店页没有 → 总仓采购订不到这 37 个）、PTS 14 个 + COSWELL 6 个 + Clementoni 1 个没写件价、TENDANCE 5 个件价 €0.01；COSWELL 品名里有 Excel 换行 `_x000b_` → `_clean_desc` 清掉。测试版程序从 worktree `D:\CasaTe\CASATE-griglia-test` 打开过，没报错。
- 测试：test_supplier_grid.py（4 个）。全部测试：云端 652 过，4 个失败（test_min_order、test_product_requests::big_query、test_speed 两个，main 上一样失败，云端缺包）、5 个文件云端缺 win32com 收不进来，跟这次无关。界面 offscreen 跑过（1366 宽截图看了）。
- **还没做 / 要别人做的**：
  - 第 2 步：程序里改（格子 / 批量 / 导入供应商价目表 / 价格历史 / 改动记录 + 撤销 / 合理性检查）。
  - 第 3 步：写回 SCHEDA（副本 → 逐格核对 → 放回 + 备份），先拿一家模拟给用户看。
  - 和供应商档案（3 SCHEDA OGNI FORNITORI）对比、补品牌 / 分类 / PVP / ATTIVO：还没做。
  - 04 根目录的几个文件（UMBRAPLAST、VARTA、MAGICA MACCIONI、集中采购模版、Rotolificio、SAIS INVERNALE）不在星期文件夹里，总仓采购页也不读，这次不导入。
