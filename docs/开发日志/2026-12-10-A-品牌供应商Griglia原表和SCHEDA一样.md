# 品牌供应商 Griglia 加「原表」看法：和 SCHEDA 一样的列

- 谁：A · 分支 claude/project-thread-dbgu3y · PR #79
- 用户的原话：「这个品牌供应商 Griglia 帮我改成也和原文件一样，就像 DETERSIVO 里面那样，和原文件一致」
- 改了什么：
  - 商品表右上角「原表 / 精简」（默认原表，记在 settings `supplier_grid_cols.view`）。原表 = 这家 SCHEDA 商品页的列、顺序、表头
    （NO. · Immagine · Cod.Art. · Codice Fornitore · Codice EAN · Descrizione Prodotto · PZ*COLLI · Colli · Qtà Ordine · PREZZO NETTO · IMPORTO），
    表头上一条 DETTAGLIO ORDINE（照 SCHEDA 第 4 行，BandHeader），图片画在 Immagine 列，金额照「#,##0.00 €」两位小数（件价更多位写在鼠标提示），
    行高 48（SCHEDA 35 磅）。CENTURY 多一列空表头、JAVYK 47 列带分组，照它们自己的列和顺序。看几家供应商：标准 11 列 + 供应商 · 订货日。
  - 两种看法都能双击改（同一份改动 → 保存 / 写回 SCHEDA 不变）。精简 = 以前的列。
  - 导入时多记：`sup["layout"]`（每列表头、分组、列字母、程序认的字段、金额格式、图片列）+ 每个商品 `raw`（程序不认的格子：NO.、Colli、Qtà、IMPORTO、JAVYK 后面的列）。
    门店采购几页 GRIGLIA 按表头对上。12-10 以前的导入没有这些：照标准 11 列显示（NO. / Colli / Qtà / IMPORTO 空着），重新导入就完整。
  - 函数：`supplier_grid._layout / std_layout / cell_value / cell_text / sheet`；界面 `supplier_grid_page._ensure_cols / _forced / _order_like_scheda`。
    列的记忆换成新键 `items2`（精简看法以前拖过的列宽不再沿用，回到默认）。
  - MCP：`supplier_grid_sheet`（只读：列出供应商 / 一家的原表）。
- 用真实数据核对：用户电脑上 96 份 SCHEDA 在内存里读（没存进同步文件夹）：94 份标准 11 列、CENTURY 12 列、JAVYK 47 列；15,507 个商品；导入数据 gz 0.83 MB。
  截图对过 AREXONS / CENTURY / JAVYK / 全部 / 精简：列、顺序、表头、DETTAGLIO ORDINE、图片、值和 Excel 一样；修了表头被截、列太窄、GLOBO 箱规设成欧元格式（箱规永远按数量）、LAMPA 件价没设欧元格式。
- 测试：test_supplier_grid.py::test_original_layout_*、test_mcp_supplier_grid_sheet
- **还没做 / 要别人做的**：
  - 要点一次「从 SCHEDA 导入」（或「重新导入」）才看得到 NO. / Colli / Qtà / IMPORTO 的值和 CENTURY / JAVYK 的特殊列。
  - 没做冻结列（JAVYK 原表冻结到 W 列）和缩放；原表 11 列在 1366 宽的屏幕上要左右滚一点。
  - 发布新版本后同事才看得到。
