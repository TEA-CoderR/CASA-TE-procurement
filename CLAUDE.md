# 给 AI 助手（Claude Code 等）的项目说明

这个项目之前主要是和 Claude 一起开发的。接手的人继续用 AI 助手时，助手会自动读这个文件。

**2026-11-28 起两个人（A、B，两个 Claude 账号，同一台电脑）一起开发，规矩见 `docs/协作开发.md`。**

## 每次开始先做（两个账号的 Claude 都一样）
1. 弄清楚自己是 A 还是 B、在哪个分支 / 文件夹（A = `dev-a` / `CASATE-dev-A`，B = `dev-b` / `CASATE-dev-B`）。不知道就问用户。**不要在 `main`、不要在 发布文件夹 `D:\CasaTe\CASA_TE_PROCUREMENT`里改代码**（那里只用来发布）。
2. `git fetch origin` → `git merge origin/main`（拿到对方已经合进来的）。
3. 看对方做了什么：`docs/开发日志/` 里新的文件（`git log --since=… -- docs/开发日志` 或按文件名日期）、GitHub 上开着的 Pull Request（`gh pr list` 或网页）。对方 Draft PR 里写着要改的文件，先别碰；要碰先问用户。
4. 开始一件新事：提交一次推到自己的分支，开一个 Draft PR（标题开头写【A】或【B】+ 做什么，说明 = 要改哪些文件）。两个人用的是同一个 GitHub 账号，GitHub 上只能靠【A】/【B】看出是谁做的。

## 做完一件事
1. 再 `git merge origin/main`，跑 `python -m pytest -q test_*.py`（全部通过）、改了界面文字跑 `python tools/check_translations.py`。
2. 在 `docs/开发日志/` 新建一个文件 `日期-A或B-一句话.md`（格式见那里的 `README.md`）。**不要再往本文件写「最近改动」。**
3. 推到自己的分支，PR 改成 Ready、合并进 `main`（普通合并，不要 Squash）。要对方看的（业务规则、会改共享数据、公共组件）在 PR 里写明、等用户点头再合。
4. 云端会话：不要再把文件复制进 发布文件夹 `D:\CasaTe\CASA_TE_PROCUREMENT`。要在电脑上试，就在自己的开发文件夹里 `git pull`。

## 规则
- **先读 `交接文档.md`**（代码地图、业务规则、发布流程、安全）和 **`docs/工作方法.md`**（这台电脑的路径、怎么用真实数据核对、怎么修共享数据、现在等着做的事），业务细节在 `docs/`。
- 用户是中文使用者：回复用中文，用业务语言解释，少用技术术语。
- 界面文字一律 `tr("中文原文")`，新增文字在 `translations.py` 末尾补英 / 意翻译：**A 加在 `# ==== A 新加的翻译写在这一行上面 ====` 那行上面，B 加在 B 那行上面**（两个人分开写，合并不冲突）；改完运行 `python tools/check_translations.py`。
- **界面要简洁（用户明确要求，2026-10-22）**：设置窗口、对话框只放短标签（几个字）+ 输入框 / 勾选框；说明文字一律放鼠标提示（tooltip，标题后加 ⓘ），不要在界面上放一段段说明。新加界面先想能不能少一个字、少一个按钮。
- **界面要美观（用户明确要求，2026-10-28「设计的时候考虑美观，给我记住」）**：动手前先想整体布局再加东西：同类按钮合成一个（例如几种问题商品 → 工具条上一个「⚠ 待核对（n）」+ 窗口里分标签页，不要一排按钮）；任何东西都不能超出屏幕（按 1366 宽的笔记本屏幕设计，弹窗用 `erp_widgets.fit_to_screen`）；名字短、用业务话、一眼看懂（「其他区域 · 批发商都没有」，不要「不在 Griglia · 没报价」这种绕口的）；对齐、间距一致，颜色用主题。
- **用词要一看就懂（用户明确要求，2026-11-11「不做了 / 已划线这样的表达很难理解，放入准则，之后思考要考虑容不容易理解」）**：每个状态 / 列名 / 按钮名，先问自己「没看过说明的同事能不能一眼懂？」。写清楚**是什么状态、为什么**，用业务里的正式说法：「批发商都没货」（不要「都不做了」）、「Griglia 已停用」（不要「已划线」——划线是 Excel 里的样子，不是意思）、「相似度」（不要「像不像」）、「原商品」（不要「不做了的」）。不用口语缩写、不用只有写程序的人才懂的叫法（Excel 格式、内部键名、「情况」这种空泛的词）；同一个东西全程序只用一个叫法。
- **表格一律按这套做（用户明确要求，2026-10-28「列表以后都按之前好的经验」）**：用 `erp_widgets.TableSortFilter`（点表头排序、右键表头按列筛选 / 搜索这一列）；列宽可以手动拖（TableSortFilter 第一次填好数据后自动把按内容量宽的列改成可拖，最宽 420；自己设宽度的表用 `QHeaderView.Interactive`）；调用 `ctl.remember(cfg, key, save, fields)` → 列可以拖动换位置、顺序 / 宽度 / 显示哪些列记在设置里，右键表头有「显示哪些列…」「恢复默认列宽和顺序」；列多时默认只显示要看的。数字列右对齐，搜索框 + 「n / 总数」。参考 `griglia_page._tab`、`order_check`。
- **要认商品的列表一律放商品图片（用户明确要求，2026-12-03「每个有必要放图片的列表都要把图片放进去！BMS 分货列表没有图片什么都看不到」）**：凡是一行一个商品、要靠看来认是哪个商品的列表（订货明细、分货、收货、比价结果、改动核对……），商品名那一格左边一律画小图：`product_images.add_thumbs(表格, 商品名列, 条码列, settings)`；条码列可能显示编号 / 没有条码的，照 `bms_split_page._add_thumbs` 把取图用的条码记在格子里（不要拿内部编号去取图）。图只画看得见的行、后台下载、本机缓存，不会让大表格变慢；跟着设置里的「商品图片」开关和图片大小；主图取不到自动用备用图（鼠标提示写明）；鼠标停在小图上看大图、双击放大。新做的商品列表交付前先问自己「这里看得到图吗？」。
- **操作要看得见、改数据要先确认（用户明确要求，2026-11-04「谁会知道点击右键，交互设计很差劲」）**：窗口里的操作都做成按钮摆出来（右键菜单只当快捷方式，和按钮一样）；按钮名用专业业务用语（确认收货、部分收货、查看订单明细，不要「已到货」「看订了哪些商品」这种大白话）；会改订单 / 共享数据的操作先弹确认（写明改哪几张、改完会怎样、谁能看到），做完状态栏写结果并给「撤销」；读大文件、重算、打开 Excel 一律用 `erp_widgets.BusyDialog.run` / `open_file` 显示进度。参考 `transit_dialog.py`。
- **凡是会卡住的地方都要有加载进度条（用户明确要求，2026-11-18「这是这个程序的通病，写进设计规范里面」）**：用户点了以后界面超过约 0.3 秒没反应的，一律要看得见在做什么、做到哪了：能放后台线程的放后台 + `erp_widgets.BusyDialog.run`（不知道多久）/ `TaskDialog`（分步骤、有百分比，可后台运行）；会用 Excel 的放 `run_excel_job` / `excel_call`；只能在界面线程做的（改样式、建页面、填大表格）拆成几步用 `erp_widgets.StepsDialog.run(win, 标题, [(说明, 函数)…])`（每步之间画一下进度）或 `BgTaskPill.set_manual`（顶栏小进度，不挡操作）。另外：别在定时刷新里重建控件 / `setStyleSheet`（只改文字和数字，样式只在换颜色后套一次，参考 `deter_steps.render_compare`）；别再往 QApplication 上 installEventFilter，要全程序看事件就 `app._event_hub.add(处理者, 事件类型)`（`erp_widgets.AppEventHub`）；页面的 `restyle()` 只重画颜色，不重新读数据。
- **按钮要正式（用户明确要求，2026-11-18「详细对比… / 差异商品（n）这种按钮不正式，全都换正式的」）**：不要一行蓝字当按钮（`#Link` 现在画成小号描边按钮，次要操作照用它）；按钮上的数字不要写成「（n）」，用 `erp_widgets.CountButton(文字, n)` / `set_count(n)`（右边圆角数字徽章）；按钮名不加「…」，用正式业务叫法（「发送此订单」「更改位置」「报价与数据库核对」，不要「发送这一封…」「换位置…」）。菜单项、正在进行的状态文字（「同步中…」）可以带「…」。
- **数量 / 金额一定要有合理性检查（用户明确要求，2026-11-22「MARLIA €42,404 这种问题千万不能出现，写进程序设计准则」）**：凡是会变成订单数量 / 金额的数据（门店清单箱数、数据库箱规、报价箱规、换算后的箱数、件价），都不能只因为「算出来了」就照用，要和别的来源互相核对，对不上就**标出来、算要审核**，明显离谱的自动挡住：① 两个来源差很多倍（例如数据库箱规 ≥ 3 倍于每家批发商的箱规，`price_check.PACK_FAR`）→ 不信大的那个、标「箱规不一致」；② 订完够卖的天数远超常理（清单 ≥ 系统 10 倍且 > 365 天自动砍，`check_rules.MUCH_X / MUCH_DAYS`；超过等级「可不订」天数标「订太多」）；③ 单个商品金额特别大（≥ €1,000，`order_check.BIG_LINE_EUR` / `service.BIG_LINE_EUR`）→ 开始比价前弹窗列出来、比价结果「要你看的」最上面红字。以后新加的换算 / 新数据来源也要先想：如果这个数错了十倍、一百倍，程序会不会照样把订单发出去？会的话就要加一道检查。改完用真实数据（同步文件夹的比价结果 / 主订单）把每家店扫一遍金额最大、够卖最久的行。**发给供应商的文件，发之前一定和程序的分配逐行核对**（2026-11-22 用户「这么重要的事，程序怎么能犯这么低级的错误」：以前比价留下的 93 行 €2,889 跟着订单发出去了）：`commands._check_attachments` → `order_edits.send_check`，对不上（程序没分给这家的数量）就不发；核对做不成（读不了文件 / 找不到比价记录）也不发，不能当成没问题。以后新加「生成文件 → 发出去」的路，也要加这一道。
- **新外壳（用户 2026-11-15 第 2 轮）**：左边图标栏 `MainWindow.RAIL`（新页面要放进某个入口的列表）+ 顶栏下面的标签 `#TabStrip`；颜色一律 `T()`，深浅两套都要看。
- **以浅色为主（用户明确要求，2026-11-19「以后程序都是用浅色系为主，现在以设计浅色系为主」）**：默认浅色（`main.py` 的 `ui_light_v3` 每台电脑切一次），深色留着可以切。设计、截图检查先看浅色，再确认深色没坏。表格格子里「普通颜色」不要写死 `T("text")`（换主题不会跟着变），用 `setData(Qt.ForegroundRole, None)`；页面要有 `restyle()`（换主题时重画颜色，不重读数据）。等级 A / B / C 不用彩色（彩色都已经有意思了）。
- **企业级界面规范（用户 2026-11-15「其他所有界面做成世界级企业系统」）**：全局样式 `theme.build_qss()`（页面标题 22 粗 / 区块 15 / 正文 13 / 表头 12 粗；卡片 `#Panel` 白底细边 + 底边深一点、圆角 12；按钮高 34：`Primary` 实心、普通白底灰边、`Link` 蓝字；输入框白底灰边聚焦蓝边；标签页下划线式；新颜色 canvas / border / head / hover / side2 / side_line / accent_ring）。（2026-11-15 第 3 轮起总仓 / 门店采购也照新样式，`FROZEN_PAGES` 空了；`theme.freeze` 留着备用。）**设计稿**在 claude.ai「CASA&TE 采购系统 · 新界面设计」，用户要求界面和它一模一样。新页面照新规范做，首页参考 `dashboard_page`（指标卡带彩色小图标、入口方块 `#Tile`、列表行 `#ListRow`）。
- 颜色用 `theme.T("token")`，不要写死；页面提供 `restyle()`。耗时操作用 `erp_widgets.TaskDialog` + 线程 + Signal（参考 `import_page.py` 的 `start()`）。
- 业务逻辑写成不依赖界面的函数并加测试；改动后跑 `python -m pytest -q test_*.py`（应全部通过）。
- `store_orders.plan_supplier` 同时决定起订量检查表的颜色和实际配货结果，改它就是改业务规则，先和用户确认。
- 新增 .py 模块要加进 `采购系统v2.5.spec` 的 `hiddenimports`。
- 保持文件原来的换行符（.py 是 LF）；Python 写文件用 `newline=""` 或二进制方式。
- 绝对不要提交密码、令牌、`settings.json`、`publish_config.json`、`update_config.json`、真实业务 Excel。数据库只读，程序不写库。
- **发布时同步公司统一设置（用户 2026-10-28 定）**：`publish_update.py` 打包前调用 `company_sync.sync()`，把发布人这台电脑的 settings.json 里业务规则、算法参数、起订规则、供应商名称、各表格的列顺序 / 显示哪些列 / 列宽写进 `company_defaults.py`（内容变了版本 + 1），同事更新后第一次打开时套用一次（`settings.apply_company_defaults`，个人的文件夹 / 数据库 / 语言 / 深浅色等不动；像路径的值、带 password / token 的键一律不同步，见 `company_sync.SKIP_TOP / SKIP_IN`）。不要手改 company_defaults.py；新加的设置项如果是个人的，要加进 SKIP 名单。
- 发布新版本用 `publish_update.bat`（会检查 git、改版本号、打包、提交、推送、建 Release），不要手动改 `theme.APP_VERSION` 后单独发布。
- 表格里可以直接编辑的格子（QStyledItemDelegate）：`setModelData` 里不要马上重画这一行（`table_set_row` 会换掉正在编辑的格子 → Qt 回头读新格子拿不到行号 → 程序卡住闪退）。先取出值，用 `QTimer.singleShot(0, ...)` 等编辑框关掉再更新；`setEditorData` 拿到的行号是 None 时直接 return。参考 `main.py` 的 `QtyDelegate` / `SupplierComboDelegate`。
- 发布只在 发布文件夹 `D:\CasaTe\CASA_TE_PROCUREMENT`（`main`）做、只由一个人做（默认 A）；发布前两个人要发的都已经合进 `main`。公司统一设置来自这个文件夹的 `settings.json`。
- 开发文件夹里跑程序连的是真实的同步文件夹 / 邮箱 / 预约平台：会改共享数据的按钮点了就是真改了，试之前在 PR / 开发日志里写清楚。

## 以后一律这样（以前踩过的坑，原记录在 `docs/开发日志/00-历史记录-到2026-11-28.md`）
- 测试绝不写真实的用户文件：`conftest.py` 自动把 settings.json / 密码保管处换成临时的（2026-11-29 有个测试把真实 settings.json 盖掉，用户重启后邮箱地址全没了）；别的真实文件（同步文件夹、logs 以外）自己用 tmp_path。
- 新业务动作先写进 `commands.py`（带审计），界面、命令行、采购助手、MCP 都调它；不要把业务步骤写在界面的线程函数里。采购助手加功能：commands 里写好 → `agent_tools.py` 加一个工具（会改数据的 write=True + confirm_text 写清楚改什么、谁能看到）。
- **每个新功能都要同时接进 MCP（用户明确要求，2026-12-05「每次新功能都要加进 MCP 协议，因为我准备让 AI 全面接管程序」）**：界面上能做的事，AI 通过 MCP 也要能做。做法：业务步骤写成不依赖界面的函数（`commands.py` 或像 `deter_flow.py` 这样的模块）→ 在 `mcp_tools.py`（或 `mcp_deter.py` 这样的分模块，放进 `build_tools()`）加工具 → `test_mcp*.py` 加测试 → `docs/MCP.md` 的工具清单补上。只读的直接给；会写共享文件 / 改订单跟踪 / 发信的一律两步（返回确认号，用户在对话里同意后 `apply_change`），演练模式（`deter_test_start`）下只改副本、发信一律挡住。交付前先问自己「AI 能不能不开界面把这件事做完？」，不能就还没做完。
- 藏列一律走 `ColumnChooser`（`remember` 的 forced）；自己 `setColumnHidden` 以后马上要改列宽 / `resizeColumnToContents` 的，先 `erp_widgets.settle_header(表格.horizontalHeader())`：不然 Qt 表头把藏着的列也算进位置，表格右边一大片空白、滚动条变长（2026-12-12 品牌供应商 Griglia）。
- 用 Excel（win32com）的后台活一律 `erp_widgets.run_excel_job` / `excel_call`，不要 `threading.Thread(...).start()`，也别让用过 COM 的线程退出（会卡死）。
- 用户电脑上 COM 打开的可能是 **WPS**：别用 Find 的方向 / End 这类 WPS 不一样的功能，读出值在程序里算。
- 程序改用户的共享 Excel：临时副本上改 → 逐格核对（`griglia_replace.diff_cells`）→ 原文件没被动过才放回。核对误报就在 `_cmp_value` / `_sheet_cells` 里统一写法，别放松核对。
- 只读查询用 `reorder_service.read_sql_retry`；弹给用户的数据库报错都过 `db_error_text`。遇到 2013 Lost connection 先用 MCP db_query 发一条 2 KB 的 `SELECT LENGTH('xxx…')`（大查询被 VPN 丢包，见 `big_query_blocked`）。
- 订单跟踪数单数一律 `OT.units`（BMS 凑单算一张）；往 PIANO 写下单人一律过 `OT.piano_buyer`（不写「采购部」）。
- 显示中的窗口不要改 modality，要改先 hide；对话框里别用 done / accept / reject / close / exec 当属性名。
- lazy 表格（`TableSortFilter(lazy=True)`）读 `table.item(k, c)` 前先 `ctl.ensure(k)`；要整张表的内容用数据（ctl.text / ctl.visible）。
- 加页面：别在别的页面没建好时碰它的控件，从外面调页面方法前先 `win._ensure_all()`；新页面用 `page_kit`（Hero / Stat / Card / Seg）。DETERSIVO `_cmp_show` 编号：0 收集 · 1 审核 · 2 比价 · 3 结果 · 4 发送。
- 商品详情栏用 `item_drawer.ItemDrawer`；能改箱数的列用 `StepperDelegate.install`；表格一列铺满用 `erp_widgets.FillColumn`（别用 Stretch）；按钮上的数字用 `CountButton`。
- 导出用 `xlsx_report`（意大利文给门店 / 供应商的），存好就 `erp_widgets.open_file` 打开。
- 用 `product_images.set_label_image` 又要自己处理点击，先设 `label._img_click = True`。
- 自己处理鼠标点击的一块（QFrame 重写 mousePressEvent）里面放 QLabel：给这一块设 `setProperty("noTextSelect", True)`，不然全程序的「文字可选中」（CopyHelper）会把里面的字做成可选，点在字上没反应（2026-12-04 订货明细详情栏各店库存）。
- 订单文件路径：订单跟踪读进来时已换成本机同步文件夹里的（`sync_paths.local_path`）；新加记路径 / 打开别人电脑生成的文件的地方也用它。总仓采购生成订单会写 `_programma\供应商_日月.json`（程序写进去的箱数 / 去向），「订单文件改动」靠它同步人手改的（`order_resync`），新加生成订单文件的路也要写。
- 读人手改过的订单文件（箱数）一律按商品认行（编号 / EAN / 货号 + 品名），不按行号：同事会删掉没订的行、删右边数据列、改抬头（2026-12-04 ZAMBETTI，`store_orders.read_colli`）。发订单信附件超过 8 MB 自动缩图（WPS 存过会把原图存进去，`mail_send.fit_attachments`）。
- 扫码枪（Prenotazione_Scarico 仓库）加功能：`Guide.kt` 的 RELEASES 最上面加一版（新 id）+ 截图页。

## 开发记录
- 每件事一个文件，在 `docs/开发日志/`（新的看文件名日期）。2026-11-28 以前的全部在 `docs/开发日志/00-历史记录-到2026-11-28.md`。

