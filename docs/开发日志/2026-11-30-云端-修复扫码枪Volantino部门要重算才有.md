# 修复：扫码枪 VOLANTINO 部门要重新算才有 → 发布时自动补

- 谁：云端会话 · 分支 claude/project-thread-3ykh7p
- 用户的原话：2026-11-30「VOLANTINO 页面的分类还看不到」
- 原因：部门只在「重新算这一期 VOLANTINO」时写进去；之前算好存着的那一期没有部门，只点发布目录 → 扫码枪收到的还是没部门的。
- 改了什么：`scanner_catalog.fill_departments`：发布时（`with_volantino` 读存着的那一期）发现没有部门，就按条码查一次数据库分类补上、存回去；以后发布不再查。查不了照旧发（扫码枪不分组）。
- 测试：test_scanner_catalog.py::test_volantino_computed_before_departments_gets_them_on_publish
- **还没做 / 要别人做的**：发新版后发布一次扫码枪目录；扫码枪要是含 Prenotazione_Scarico #38 的 APK
