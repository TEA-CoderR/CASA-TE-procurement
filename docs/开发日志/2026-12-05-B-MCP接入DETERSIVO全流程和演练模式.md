# 2026-12-05 B：MCP 接入 DETERSIVO 采购全流程 + 演练模式；新功能都要接进 MCP

- 谁：B · 分支 claude/project-thread-i44o67 · PR #66
- 用户的原话：「先给整个程序可以用的功能都加进 MCP 协议里面，这个可以写进设计准则里面，每次新功能都要加进 MCP 协议，因为我准备让 AI 全面接管程序，就从这个星期明天的 DETERSIVO 订货开始测试……先拿上周的门店清单测试一下整个流程」

## 改了
- `deter_flow.py`（新，不依赖界面）：DETERSIVO 五步的业务函数，和界面同一套（commands.run_check / check_rules / reorder_service / service.run_process）：
  status、check、set_boxes、big_lines（和界面 _big_lines 一样：≥ €1,000 或够卖 > 1 年且 ≥ €100）、transfer_plan、write_batch（= order_check.confirm 的 work）、compare（方案按推荐）、result_of / result_lines、batch_drafts、history；
  演练副本 sandbox_create（门店清单、扣减文件、订单跟踪修改记录 + 供应商通讯录复制到 程序文件夹\mcp_sandbox\DETERSIVO_时间）+ test_settings（tracking.folder 换成副本、_dry_run）。
- `mcp_deter.py`（新）：deter_status / deter_test_start / deter_test_stop / deter_check / deter_check_lines / deter_set_boxes / deter_confirm / deter_compare / deter_job / deter_results / deter_result_lines / deter_send_list / deter_send_prepare / deter_history。
  检查清单、生成主订单、比价放一条一直活着的后台线程（COM，不退出），工具等 45 秒，没做完返回任务号。正式模式下 confirm / compare / send 返回确认号，用户同意后 apply_change。
- `mcp_tools.py`：接入上面的工具；采购助手的 store_generate_orders / order_mail_send 变成 *_prepare 两步；apply_change 按 kind 分派；app_info 显示 DETERSIVO 模式。演练模式下发信、生成总仓订单一律挡住。
- `service.py`：settings["_dry_run"] 时不存历史、不写扫码枪平台（只改了 run_process 最后几行）。
- `CLAUDE.md`「以后一律这样」加：每个新功能都要同时接进 MCP。`docs/MCP.md` 加第 3 期。

## 用真实数据核对（用户电脑 dev-B 文件夹，演练，11-29 的五份门店清单 + 这周报价）
- deter_check 39 秒：估算 FOIANO €4,341 · MARLIA €7,949 · S.FILIPPO €1,703 · S.MARCO €3,448 · S.CONCORDIO €3,464；金额异常 5 行（S.MARCO SVELTO PIATTI 15 箱 €315 够卖 3332 天）。
- deter_confirm 2 秒：五家店主订单 101 / 159 / 249 / 237 / 138 个商品。
- deter_compare 约 140 秒：FOIANO €3,888（缺 45）· MARLIA €6,740（缺 55）· S.FILIPPO €1,636（缺 1）· S.MARCO €3,400（缺 3）· S.CONCORDIO €3,257（缺 19）；四家 MEGA CASH 起订没达标；每家 4 份订单文件。
- deter_send_list：4 封（MEGA CASH €7,544 / MELONI €5,407 / NEW GRIECO €3,067 / PETRILLO €2,945）。dev-B 的 settings.json 没有邮箱，邮件内容没准备出来（发信准备要在发布文件夹的 MCP 上看）。
- 真工作文件夹「1 门店清单」跑前跑后文件一样，没被挪走；没发信，共享订单跟踪没动。
- 测出来改的：deter_check_lines show=review 以前几乎全列（691 行），改成只列程序改了箱数 / 要订没报价 / 门店报库存 / 上次没到 / 数据库没有；deter_send_prepare 一封准备不了不再整个出错。

- 测试：test_mcp_deter.py（11 个）、test_mcp.py
- **还没做 / 要别人做的**：
  - 合并后发布文件夹要更新，Claude 桌面版完全退出再开（MCP 才用新代码，app_info 看）。
  - 发信准备（收件人 / 正文）没在有邮箱的设置上跑过；第一次正式发前先 deter_send_list 看一遍。
  - 界面的 order_check.confirm 还是自己那份写法，以后改调 deter_flow.write_batch。MCP 正式模式不存审核记录、不写 settings 的 wholesale_batch。
  - 还没接进 MCP 的：Griglia 编辑 / 替代商品、门店申请、扫码枪、预约平台、SELLOUT、BMS 分货的修改、订单文件改动同步、设置修改。
