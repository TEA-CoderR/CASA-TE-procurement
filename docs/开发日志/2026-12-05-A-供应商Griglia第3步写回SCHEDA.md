# 2026-12-05 A：供应商 Griglia 第 3 步——更新 SCHEDA（程序里改的写回 Excel）

- 谁：A · 分支 claude/project-thread-dbgu3y
- 用户原话：「做吧」（第 3 步写回 SCHEDA；用户 12-04 定：点「更新 SCHEDA」才写）
- 改了什么：
  - `supplier_grid.plan_writeback`：一家供应商里程序改过的商品（it["orig"]），在导入时记下的每一页 / 每一行，找 品名 / 条码 / Cod.Art. / 货号 / 箱规 / 件价 那一格 → 要写的格子。不写的（列出原因）：公式格；格子现在的值不是导入时的值（导入后 Excel 里改过，或这一页本来就和主页不一样）；这一行已经不是这个商品（插 / 删过行）。新加的商品、供应商资料（ANAGRAFICA）还不写，确认窗口里写明。
  - `commands.scheda_writeback`：本机临时副本上用 Excel 改值（只改值，不改格式）→ `scheda_diff` 每一页逐格比（内容、公式、删除线），只有要写的格子变、而且变成要写的值 → 原文件这段时间没被打开 / 保存过 → 备份到同步文件夹 `Griglia programma\backup`（每份 SCHEDA 留 5 份）→ 放回 → 记 `writeback` 记录 → `reimport_one` 只重读这一家、存成新的导入（这家「还没写回」清掉）。`out=` = 模拟：改好的副本另存，原文件不动。`scheda_writeback_undo`：写回后 SCHEDA 没人动过才用备份换回、重读这一家。
  - 界面：供应商 Griglia 右上「更新 SCHEDA（n）」→ 确认窗口（要改的格子：商品 · 页 · 格子 · 列 · 原来 · 改成；不改的格子 + 原因）→「先生成副本看看」/「更新 SCHEDA」；改完状态栏「撤销」，⋯ 里「撤销上一次更新 SCHEDA」。
- 用真实数据模拟（用户电脑，Griglia programma 复制到临时文件夹，原 SCHEDA 没动）：AREXONS 改 4 处（3 个件价 +5%、1 个箱规 12 → 6）→ 6 页 × 4 = 24 个格子（J6 / J7 / J8 / G9），不改的 0；用 Excel 在副本上改、核对 6,765 个格子只有这 24 个变了；读回全部是新值；原 SCHEDA 修改时间和大小没变。模拟文件留在用户电脑 %TEMP%。
- 测试：test_supplier_grid.py +2（计划 / 模拟 / 真写 / 备份 / 重读 / 撤销；核对不过不放回）。云端全部测试和 main 一样。
- **还没做 / 要人做的**：用户打开模拟文件看 IMPORTO 公式、格式；新加商品、供应商资料写回还没做；真写只在用户自己点「更新 SCHEDA」时发生。
