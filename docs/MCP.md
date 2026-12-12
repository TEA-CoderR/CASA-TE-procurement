# 采购系统的 MCP 服务（2026-11-26）

让 Claude（桌面版 / 连到这台电脑的云端会话）直接查程序里的数据，不用截图、不用传文件。

## 安装（每台电脑一次）
**推荐（2026-11-26 在 XH 电脑上试过能用）**：Claude 设置 → Desktop app → Extensions，把 `CASATE采购系统.mcpb` 拖进去点安装。
mcpb 就是一个 zip：manifest.json（server.mcp_config 直接写 python.exe 和 mcp_server.py 的绝对路径）+ 占位的 server/launch.py；别的电脑路径不一样要改 manifest 重新打包（2026-11-28 程序文件夹搬到 `D:\CasaTe\CASA_TE_PROCUREMENT`，重新打了 `CASATE采购系统(D盘).mcpb`：Extensions 里先删旧的再装这个）。
改 claude_desktop_config.json 的老办法不稳：Claude 开着时写进去，退出时会被它自己的保存盖掉（要先退出 Claude 再双击 MCP_install.bat）。

老办法：
1. 双击程序文件夹里的 `MCP_install.bat`（= `python mcp_server.py --install`）：把这个服务写进 Claude 桌面版的设置
   `%APPDATA%\Claude\claude_desktop_config.json`（商店版在 `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude`），
   别的 MCP 服务留着，改之前备份一份 `.bak_时间`。
2. 完全退出 Claude 桌面版（托盘图标 → 退出）再打开。设置 → 开发者里能看到 casate-procurement。

服务用这台电脑的 Python 从源代码跑（`mcp_server.py`），读的是程序文件夹里同一份 settings.json、日志、本机保存的密码（credentials，DPAPI）。

## 有哪些工具（第 1 期全部只读）
- `tracking_summary` / `order_get` / `orders_list`：采购订单跟踪统计、一张单的全部字段和修改记录、按条件查单
- `db_query`：只读 SQL（只许一条 SELECT / SHOW / DESCRIBE / EXPLAIN，自动加 LIMIT，最多 500 行；数据库账号本来也是只读的）
- `log_tail`：procurement / stall / hang / crash / audit 日志最后几行，可按文字筛
- `settings_view`：设置（密码 / 令牌 / 密钥去掉）
- `files_list` / `excel_peek`：只在程序文件夹、同步文件夹、订单跟踪 / DETERSIVO / 总仓 / 门店采购文件夹里看；settings.json 这类有密码的文件不给看
- `supplier_grid_sheet`：品牌供应商 Griglia（全部 SCHEDA 导进程序的那份 + 程序里的改动）：列出供应商 / 一家的商品表，列和 SCHEDA 原表一样（2026-12-10）
- 采购助手里不改数据的工具：overview、store_list_suppliers、store_compute、store_result、store_supplier_lines、store_set_boxes / store_set_boxes_many（窗口开着就改窗口里的订货明细，没连窗口只改这次计算的内存）、mail_check（邮箱只读）、order_mail_preview

## 第 2 期：能改订单跟踪（2026-11-26 用户：「可以添加改的权限，我不想动手」）
都是两步：`*_prepare` 只列出要改哪几张、改完会怎样，返回一个确认号 → Claude 给用户看，**用户在对话里说可以** → `apply_change(确认号)` 才改；
做完能 `undo_change(确认号)` 撤销（只限这次连接里做的）。确认号 30 分钟有效、只能用一次；执行时按当时的数据再核一遍（例如作废只作废那时还该作废的）。
- `drafts_void_prepare`：作废旧的待登记（规则和程序里一样，`OT.stale_drafts`）
- `drafts_restore_prepare`：作废的恢复成待登记
- `orders_update_prepare`：已下单 / 供应商已确认 / 卡住了 / 恢复正常 / 取消 / 只加备注
- `mail_apply_prepare`：按 mail_check 的建议改（先在同一次连接里 mail_check）

改的人记成「本机用户 · Claude」，写在订单跟踪文件夹里单独一个日志文件（log_<电脑>_<用户 · Claude>.jsonl），不和程序抢同一个文件；程序会自动读到，PIANO Excel 程序下次同步时写进去。每次都记审计（via = mcp）。
**不给**：确认收货 / 部分收货（一定要门店的人点、选卸货人）、改 Griglia / 门店清单（发邮件、生成订单第 3 期起两步确认）。每次调用写一条审计（logs/audit.jsonl，via = mcp）。

## 第 3 期：DETERSIVO 采购全流程 + 演练（2026-12-05 用户：「把整个程序可以用的功能都加进 MCP…让 AI 全面接管程序，从明天的 DETERSIVO 订货开始」）
业务在 `deter_flow.py`（不依赖界面，和界面同一套函数），MCP 工具在 `mcp_deter.py`：
- `deter_status`：模式（演练 / 正式）、工作文件夹里的门店清单 / 报价 / 扣减文件、谁在做、最近的比价、流程提示
- `deter_check`（② 检查门店清单，后台做，返回任务号）→ `deter_check_lines`（show = review / order / noquote / big / edited / all）→ `deter_set_boxes`（改确定箱数，内存里）
- `deter_confirm`（③ 生成各店采购主订单、调货、门店报告）→ `deter_compare`（④ 比价分配，后台做；方案对比按推荐）→ `deter_results` / `deter_result_lines`
- `deter_send_list`（⑤ 要发的订单邮件 + 发前逐行核对 + PIANO 下单人写法）→ `deter_send_prepare`（buyer = 下单人）
- `deter_history`（以前每一天每家店的金额）、`deter_job`（看后台任务进度）
- 正式模式：`deter_confirm` / `deter_compare` / `deter_send_prepare` 只返回要做的事 + 确认号，用户同意后 `apply_change`
- **演练**：`deter_test_start`（可 `stores`、`lists_from`）把门店清单、扣减文件、订单跟踪（修改记录 + 供应商通讯录）复制到程序文件夹 `mcp_sandbox\DETERSIVO_时间`，
  之后每一步直接在副本上做；报价 / Griglia / 数据库读真的（只读）；`settings["_dry_run"]`：不写扫码枪平台、不存历史；**所有发信都挡住**
  （`deter_send_prepare` 只显示会发什么、`order_mail_send_prepare` 报错）。演练期间所有工具看到的订单跟踪都是副本。`deter_test_stop` 换回正式。
- `deter_test_ui`：另开一个程序窗口看演练（标题【演练窗口 · 副本数据 · 不会发信】；设置、比价历史、Griglia 都指向副本，见 `deter_flow.ui_prepare`）。
- **AI 一起审核 + 用户教的规则**（2026-12-05 用户：「前期需要我跟你一起采购，告诉你要注意哪些问题…起订量是每个供应商每家店单独算的」）：
  `deter_rules`（看规则）→ 检查完 `deter_review`（只挑单行 ≥ €1,000 / 订完够卖一年以上 / 规则管到的行，每行给建议箱数 + 一句理由，先按规则再按程序判断）
  → 用户只说哪几行不对 → `deter_review_apply`（accept / overrides）。用户纠正时说出的规律 `deter_rule_add`（两步）记进
  真 DETERSIVO 工作文件夹 `_AI采购规则.json`（同步文件夹，几台电脑共用；演练也写这一份），`deter_rule_remove` 删。规则：`deter_rules.py`。
- 采购助手里会改数据的另两个也接进来了（两步）：`store_generate_orders_prepare`（总仓 / 门店采购生成订单）、`order_mail_send_prepare`（发订单邮件）。
- 还没接的（以后照 CLAUDE.md「每个新功能都要同时接进 MCP」补）：Griglia 编辑 / 替代商品、门店申请、扫码枪、预约平台、SELLOUT、订单文件改动同步、邮件核对之外的邮箱操作、设置修改。
- 界面里的 `order_check.confirm` 还是自己那份写法（和 `deter_flow.write_batch` 一样）；以后界面改调 deter_flow。MCP 正式模式不写 settings.json（`wholesale_batch`、审核记录不存），界面「批发商比价」按文件夹认最新结果。

## 第 4 期：程序窗口和 MCP 连在一起（2026-12-06 用户：「我们不能一起调用同一个程序窗口？」）
- 采购程序打开时起一个本机小服务（`mcp_bridge.Bridge`：127.0.0.1 随机端口 + 口令，登记在 `%LOCALAPPDATA%\CASATE_mcp\<进程号>.json`；
  设置 `mcp_bridge: false` 可关）。MCP 服务（`mcp_server.Server.call_tool`）找到活着的窗口就把工具调用转给窗口执行，窗口没开 / 没回答才自己做。
- 窗口里执行时 `ctx["live"]`（`mcp_bridge.Live`）：检查结果就是窗口第 ② 步那张表（用户在窗口里改的 AI 读得到）；改箱数后窗口表格马上重画、
  日志写「[AI] …」；`deter_check` = 窗口里点「开始」；`deter_confirm` = 窗口里点「确认，开始比价」（金额异常弹窗要用户在窗口里点，确认后窗口自己比价）；
  `deter_compare` = 窗口 `run_batch`；`window_show`（step / store / code）把窗口切到某一步、某家店、选中某个商品。
- `window_status` / `window_use`（auto 正式优先 · real · test · none）、`deter_test_*` 一律在 MCP 服务里做；`deter_test_ui` 打开演练窗口后自动改连演练窗口
  （演练窗口的 ctx 当演练：只改副本、不发信；规则和报价读真的工作文件夹 `_real_wholesale_root`）。
- 测试 test_mcp_bridge.py。
- 总仓采购 / 门店采购（2026-12-10 用户：「我程序里面为什么没有看到你的改动」）：窗口开着、这一页算过 → `store_compute` 不另算、直接用窗口那一份，
  `store_result` / `store_supplier_lines` 读窗口里的箱数，`store_set_boxes` / `store_set_boxes_many` 用 `Live.store_set_boxes` 改窗口里的表
  （和人手改一样：标成改过、起订量检查跟着变、订货明细刷新、窗口里可以撤销）；有一行对不上一行都不改。窗口开着时 `store_generate_orders` 不做（请用户在窗口里点生成订单）。测试 test_agent.py。
- `store_mark_lines`（2026-12-10）：订货明细标颜色（红 / 橙 / 黄 / 绿 / 蓝 / 紫，「清除」去掉）+ 备注；窗口开着直接标在窗口里（`Live.store_marks`），没开记在本机设置 `color_marks`（不同步给同事，60 天自动清）。只改本机设置、不改订单，所以不用两步。`store_supplier_lines` 多一列「颜色标记」。测试 test_line_marks.py。

## 第 5 期：缺货找替代（2026-12-06 用户：「直接把之前的缺失查找换成这个功能」）
- `deter_replacements`（只读）：检查结果里要订、几家批发商都没报价的商品 → 这周报价里最相似的（和 Griglia「找替代商品」同一套打分），
  结论 可以换（≥ 80%）/ 要人看 / 找不到 + 前 3 个候选；连着窗口时结果也显示在窗口的「缺货找替代」页。
- `deter_replace_prepare`（两步）：picks = [{index, ean}] → 确认号 → `apply_change`：原商品在 Griglia 里的替换进 Griglia（备份、逐格核对），
  不在的只记替代记录（`no_grid`）；之后重新 `deter_check` 才换进去。演练模式不能登记（Griglia 和替代记录是真的）。
- 业务：`deter_replace.py` + `commands.deter_replacements / deter_apply_replacements`；测试 test_deter_replace.py。

## 第 6 期：门店调货（2026-12-08）
- `transfers_list` / `transfer_get`（只读）：调货单（状态、来源 SELL OUT / 订货、件数、货值、超时 / 对不上的）和每一行四个数（批准 / 拣了 / DDT / 收到）。
- `transfers_action_prepare`（两步）：approve / cancel / close → 确认号 → `apply_change`；取消订货来的单会写「调入店少订了，要另外补订」。
- `transfers_sync_prepare`（两步）：和门店扫码枪同步（取回拣货 / 收货、认 DDT、对上的关单、批准的单发到平台）。
- `transfer_settings_get`（只读）/ `transfer_settings_prepare`（两步）：全部调货设置：不调出 / 不调入的门店、SELL OUT 调货建议（suggest：调出店够卖天数、留几天销量、至少留库存比例 / 件数、调入店补货天数、一行至少 €）、调货单（rules：一张至少 €、几天拣好、超时标红天数）、总仓采购 / DETERSIVO 订货时的调货（so_transfer / ws_transfer）。只给要改的块；返回改前 / 改后。业务：`commands.transfer_settings / transfer_settings_apply`；测试 test_transfer_settings.py。
- `transfer_manual_prepare`（两步）：手动调货单。file = Excel / CSV 路径（件数 + EAN 或编号；写了 Da / A 门店列的按表格）或 lines = [{ean / code, qty}]；from / to = 调出 / 调入门店；approve = false 建成草稿（默认直接待拣货）。预览列出挡住的行（找不到商品、件数不对、门店不对）和要核对的行（调出店库存不够、一行 ≥ € 1,000、件数 ≥ 500）。业务：`transfer_import.py` + `commands.transfers_read_sheet / transfers_manual`；测试 test_transfer_import.py。
- 订货时的调货不用单独调：`store_generate_orders` / `deter_confirm` 生成订单时自动写成「待拣货」的调货单（`commands.transfers_from_order`）。
- 演练模式下写操作都挡住（调货单是真的共享记录）。业务：`transfer_flow.py` + `commands.transfers_*`；测试 test_mcp_transfer.py。

## 第 7 期：BMS 分货的修改（2026-12-11，`mcp_bms.py`）
- 只读（以前就有，在 `agent_tools`）：`bms_split_list`（到了货的 BMS 单）、`bms_split_detail`（每个商品：**商品键**、分货单、到了、建议、已调拨、手改过 / 已确认、疑似换条码）。
- 两步（改的是同步文件夹 `订单跟踪文件夹\Distribuzione BMS (programma)` 里共享的记录，同事电脑都看得到；`apply_change` 后能 `undo_change`）：
  - `bms_split_set_prepare`：changes = [{item, store, qty}]（store = 1–5 / FOIANO… / BMS），confirm = [item…]；确认的商品各店合计要等于到货，不然挡住。
  - `bms_split_reset_prepare`（恢复程序建议）、`bms_split_stores_prepare`（凑单门店，空列表 = 恢复程序认的）、`bms_split_plan_prepare`（换分货单 / 恢复自动找的）、
    `bms_split_link_prepare`（疑似换条码 same / not_same / unlink）、`bms_split_manual_prepare` / `bms_split_manual_remove_prepare`（手动分货）。
- 直接做（只写本机 Excel）：`bms_split_export`（门店分货清单，导出后逐行核对，红字不导出）、`bms_split_export_links`（要在管理系统里关联的新条码）。
- item = 商品键 / 编号 / 条码；order = 单号 / 供应商名。准备之前先套上同事刚写的记录（`mcp_bms._res`）。演练模式下写操作都挡住。
- 程序窗口开着、看着 BMS 分货页时每 20 秒看一眼共享记录，AI 改的会自己套上（`bms_split_page._sync_notes`）。
- **扫码枪分货（2026-12-11）**：只读 `bms_scanner_status`（发到扫码枪的单、每家店放好了多少 / 齐了 / ITO 清单生成了、扫码枪上问办公室的话）；
  两步 `bms_scanner_send_prepare`（核对好的单发到 BMS 扫码枪，withdraw=true 撤回；有红字 / 没确认的不能发）、`bms_scanner_sync_prepare`（取回扫码枪的事件，扫码枪上改的件数直接算数）、
  `bms_scanner_ito_prepare`（一店一个 ITO 清单 Excel，导入 ITO 做 DDT；没齐的店要用户同意 force=true；生成后扫码枪上这几家店锁住，撤销 = 解锁）。
  业务：`bms_scanner.py` + `commands.bms_scanner_*`；平台 `/api/erp/bms-splits`、`/api/erp/bms-split-events`；测试 test_bms_scanner.py、test_mcp_bms.py。
- 业务：`bms_split_notes.py`（共享记录）+ `commands.bms_split_*`；测试 test_mcp_bms.py、test_bms_split_notes.py。

## 第 8 期：修改订单（2026-12-12，`mcp_order_edit.py`）
- 和界面「修改订单」同一套（总仓采购生成订单完成页 / 采购订单跟踪详情）。业务：`order_edit.py` + `commands.order_edit_*`。
- 只读 `store_order_edit_view`：order = 单号（总仓采购生成的任意一张）或 supplier = 供应商名（最近一次生成的）→ 每家店去向（直送 / BMS / 不订）、
  每张单箱数金额 / 够不够起订量 / 是否已发给供应商（已发的锁住）、每个订了的商品每家店几箱。同事在 Excel 里改过没同步的也算进去。
- 两步 `store_order_edit_prepare`：changes = [{store, ean / code / row, boxes}]（0 = 不订这个商品），dest = {门店: direct / bms / none}，
  unlock = [门店 / BMS]（已发给供应商的单：只能改箱数、不能改去向、不能改成 0 箱，改完订单跟踪标 resend，要重新发送订单邮件）。
  有挡住的（小数箱数不对、负数、已发出没解锁、改了已发出的去向）不给确认号；要审核的（多了 10 倍、单个商品 ≥ €1,000、不够起订量）列出来。
  `apply_change` 前重新读一遍，格子数对不上就不写；写：订单文件 + 汇总文件（先备份到 `_programma\_备份`）、订单跟踪、配货汇总表；能 `undo_change`。
  演练模式下挡住。测试 test_mcp_order_edit.py、test_order_edit.py。

### 门店端订单跟踪第 2 期 / 扫码枪商品信息（2026-12-08，`mcp_portal.py`）
- `portal_order_bookings`（只读）：门店在门店端 / 扫码枪上约了卸货的在途单（日期、上午 / 下午、谁约的）和门店手动加的单。
- `portal_receipt_photo`（只读）：receipt = 收货记录的 portal_id → 门店收货拍的 bolla 照片存成 JPEG，返回路径。
- `products_publish_prepare`（两步）：全部商品（名称、价格、特价、各门店库存）马上发到预约平台（扫码枪首页扫码的商品信息页）；平时每天早上自动发。
- 门店约的卸货、门店手动加的单、收货多记的（照片 / 板数 / 箱数 / 金额 / 收货人）在「和门店同步」时自动写进订单跟踪（`commands.portal_apply_bookings` / `portal_apply_receipts`），不用单独调。测试 test_portal_stage2.py。

## 第 9 期：扫码枪账号 · 管理设备（2026-12-12，`mcp_scanner.py`）
- 只读：`scanner_devices`（全部扫码枪：编号、名称、类型 门店扫码枪 / 管理设备、门店 = 管理设备现在在哪家店、可以切换到、状态、最后在线、最新目录）、`scanner_switches`（一台管理设备的切换记录：时间、从哪家店、到哪家店）。
- 两步（改的是预约平台上的扫码枪账号）：`scanner_device_add_prepare`（kind = store + store，或 kind = manager + stores，不给 = 5 家店 + BMS；用户同意后返回配对码）、`scanner_device_set_prepare`（改名 / 门店扫码枪换店 / 管理设备改可以切换到）、`scanner_device_off_prepare`（停用 / 启用）。
- 演练模式下写操作都挡住（账号是真的）。业务：`commands.scanner_device_add / scanner_device_set / scanner_device_off` + `scanner_catalog`；测试 test_mcp_scanner.py。

## 代码
- `mcp_server.py`：JSON-RPC 2.0 一行一条（MCP stdio），initialize / tools/list / tools/call / ping；stdout 只写协议，别的 print 都改到 stderr。
- `mcp_tools.py`：工具（不依赖界面）。以后加工具：写一个 `fn(ctx, args)` → 放进 `build_tools()`；会改数据的先和用户商量怎么确认。
- 测试 test_mcp.py。

