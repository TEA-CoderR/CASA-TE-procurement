# 2026-12-05 A：Griglia 重新排版——DETERSIVO 和品牌供应商分开，分类改用 SELL OUT 的 ERP 大中小类

- 谁：A · 分支 claude/project-thread-dbgu3y · PR #61
- 用户原话：「Griglia的这个地方非常乱，帮我重新排一下版，现在是一点都不明确，DETERSIVO的Griglia的几个页面和其他供应商的Griglia页面放在了一块，然后Griglia分类这个可以删掉！我要的是分类直接放进DETERSIVO的Griglia里面，重新按照我们SELLOUT里面的大中小三类，那个是更准确的分类」
- 改了什么：
  - 图标栏还是一个「Griglia」入口（用户在卡片上选「一个入口，里面再分两块」）：点开的小菜单分两段，小标题「DETERSIVO」下面 商品目录 · 门店申请 · 改动记录 · 统计，小标题「品牌供应商」下面 供应商 Griglia（`MainWindow.RAIL_GROUPS` / `FLY_LABEL`，顶栏小标写「Griglia / DETERSIVO ▾」或「Griglia / 品牌供应商 ▾」）。页面标题改成 DETERSIVO 商品目录 / DETERSIVO 改动记录 / DETERSIVO 统计 / 品牌供应商 Griglia。「Griglia 分类」页（CategoryPage）和三级下拉（CatPicker）删掉。
  - 分类 = 数据库 prodotti 的 Categoria / Sottocategoria + categorie 表，和 SELL OUT 一样（`sellout.category_tree` + 小类名「中类 - 小类」拆开）。`griglia_db.db_categories` 按 Cod.Art.（没有的按条码查编号）只读查；存 DETERSIVO Griglia 数据文件夹 `erp_cats.json`（只有程序读，没连数据库的电脑也看得到）；打开商品目录时超过 12 小时或有新商品没查过就后台重读，⋯ 里「更新分类」手动读。查不到的 = 「未分类」。
  - 商品目录：分类树、大类 / 中类 / 小类三列、详情栏用 ERP 分类；编辑商品里分类只看（要改在 ERP 里改）；批量修改去掉「分类」；原表两套 CAT 对不上不再算导入问题。
  - **没动**：Griglia Excel（含 CAT.1 / 2 / 3 三列）一格不改；导出 Excel、DETERSIVO 统计、新品类别推测（griglia.category_mapper）还是用原表的 CAT 列。
- 用真实数据核对（用户电脑，只读，没存）：DETERSIVO Griglia 2,787 个商品，数据库读分类 1.4 秒；有分类 2,741，未分类 46（13 个没 Cod.Art.，33 个是新编号 355xxx、ERP 里还没分类）。大类：CURA PERSONE 1450 · DETERSIVI E CURACASA 1142 · ANIMALI 113 · 其他 36。只到大类 485、到中类 1,765、三级都有 491。抽 3 个和 SELL OUT 写法对过，一样。发现 ERP 里本身分错的（例：BOROTALCO 沐浴露在 DETERSIVI E CURACASA）要在 ERP 里改。
- 测试：test_griglia_db.py 改 1 个 + 加 1 个（ERP 分类拆法、存 / 读、未分类、过期重读）。用户电脑全部测试 748 过 2 跳过，test_speed_ui 单独 5 过。
- **还没做 / 要人做的**：用户在测试版里看排版、第一次点商品目录会写 erp_cats.json；ERP 里分错 / 没分的商品要在 ERP 里改；导出 Excel 和统计要不要也换成 ERP 分类，等用户定。
