# DETERSIVO 没入库的单也算在途（扫码枪 / VOLANTINO / 检查清单 / 总仓采购都扣）

- 谁：云端 Claude · 分支 claude/project-thread-kigrs4
- 用户的原话：2026-11-30「谁说 DETERSIVO 的单不算在途，不单是七天，没入库的全都要算在途，算在途没有 DETERSIVO 和非 DETERSIVO 的说法」。
  起因：S.MARCO 扫码枪 VOLANTINO 建议箱数没扣 11-29 刚比价下的单（LISTERINE、FOXY、LABELLO 等 8 个还建议再订 1 箱）。
- 改了什么：
  - `order_record.deter_transit`：DETERSIVO 比价的确认订单（程序「4 比价结果」+ RECORD 07，下单不超过 60 天，连今天），每个商品看这家店数据库入库（caricolistalist CA）：下单那天以后有供应商送货 = 到了，没有 = 在途（件数 = COLLI × CASSA_DB）。`compute` 把它加进在途（`add_lines`），所以扫码枪门店数据 / VOLANTINO 建议、总仓 / 门店采购、检查清单都扣。
  - 检查清单用 `for_check`：① 3 天内刚比完价的单不扣（重新检查 / 重新比价的就是这张单，不能扣自己）② 「上周没到的」已经勾进扣减文件的商品不扣（比价时扣减文件还会再扣一次）。
  - `read_deter_order` 多读 CodArticolo / CASSA_DB；`deter_candidates` 加 `min_days`。
  - 查不了数据库 → 日志「⚠ 在途：DETERSIVO 订单没算进去」，其他在途照旧。
- 用真实数据核对的结果：见 PR。
- 测试：test_order_record.py::test_deter_orders_not_received_are_in_transit、::test_deter_order_reads_code_and_pack
- **还没做 / 要别人做的**：
  - 要发布新版本 + 发布一次扫码枪目录，扫码枪上才看得到扣过的建议。
  - 「上周没到的」手动勾选以后可以不用了（程序按入库自动判断），按钮先留着。
  - 批发商一直没送的商品会在途 60 天（和别的单一样的规则），在途列 / 鼠标提示能看到是哪天哪家的单。
