# DETERSIVO：演练窗口 + AI 一起审核、用户教的采购规则

- 谁：B · 分支 claude/project-thread-i44o67 · PR #67 #68 #69 + 这次的 PR
- 用户的原话 / 为什么要做：
  - 「我需要在界面上看你演练一遍…我也需要审核你做的对不对合不合理」→ 演练窗口
  - 「如果每次让你去采购，然后我去修改你的处理结果都这么复杂，那让你采购就没有意义了。…前期肯定需要我跟你一起采购，告诉你要注意哪些问题，比如库存是错误的，或者哪些是在促销当中，然后起订量是每个供应商每家店单独算的，因为都是直送门店的订单」
- 改了什么：
  - 演练窗口（`deter_test_ui` / `deter_flow.ui_prepare`）：另开一个程序，设置 / 比价历史（`CASATE_HISTORY_DIR`）/ Griglia（`CASATE_GRIGLIA_ROOT`）都指向副本，五家店都显示、报价看得到；不写真的 history。
  - `deter_rules.py`：用户教的规则存在真 DETERSIVO 工作文件夹 `_AI采购规则.json`（keep_list 促销 / 库存不对、cap_days、boxes、zero、note；可设到期日）。
  - `deter_flow.ai_review` + MCP `deter_review` / `deter_review_apply` / `deter_rules` / `deter_rule_add` / `deter_rule_remove`：只挑要人看的行给建议和理由，用户只改不对的。
  - 起订量：程序本来就是一家店一家店比价（`deter_flow.compare` 每个门店文件夹各跑一次 `run_process`），所以就是「每家店 × 每个供应商」，没改，写进规则的「程序本来的规矩」。
- 用真实数据核对的结果：演练窗口在发布电脑上用 11/29 清单走完 ①–⑤（€18,876，没发信、真实文件夹没动）；AI 审核还没在真实数据上跑过。
- 测试：test_deter_rules.py、test_mcp_deter.py
- **还没做 / 要别人做的**：
  - 界面里还看不到 AI 的建议和规则（只在 MCP / 对话里）；第 ② / ④ 步标签页打勾、第 ④ 步页面金额（凑成批发商整箱后）和 `deter_results` 合计（凑整箱前）两个说法要统一。
  - Claude 桌面版要重启一次，MCP 才用上新代码。
