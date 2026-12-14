---
name: shadow-account
description: "Learn personal entry habits, validate a frozen strategy or track future shadow performance in Paper Trading."
category: analysis
tools: [paper_account, paper_trade]
---

# Shadow Account — 影子账户

用户提出模拟目标后，由 Agent 用 paper_trade 操作，paper_account 查询。只用本地模拟资金。按请求执行，历史分析本身不授权开户。缺关键信息只问缺项，禁止搜索本机、猜数字或调用券商。简洁报告请求的指标、阻塞和已完成的变更。

1. 首次导入必须省略 source_id 和 version，由服务生成；仅更新传已有 source_id。import 直接传 journal_path（uploads/...）、期初 cash、覆盖收盘 through、外部资金 flows。要求历史纪律复盘时同时传 include_review=true，直接读 review.windows。更新用同源 source_id 和完整文件。transfers 为开盘前已交收净股数。历史更正须明确授权 reconcile_from，另起跟踪。
2. accepted=false 就报告各期 reason 并结束，缺少的匹配数不可推断。不得用 bash 或读文件补查。accepted=true 才能继续。保存 source_id 和 version，已有版本查 strategies。报告入场规则直接引用 entry_rules 的比较符号，r1 为单日收益小数。入场学自记录，离场与仓位为假设。各期单列 matched/actual，±3 交易日一对一，窗口可能重叠。复盘用 review，真实与模拟收益分列。
3. backtest 传 source_id、version。跨市场用 target、当地 cash、港股 hk_lot_sizes。稳健性可传 robustness。below_minimum 表示不足一手，零成交须说明。回测仅作历史验证。旧报告的 shadow_pnl 属于历史模拟，不得计入前向业绩。前向对照只用启用后的共同收盘日。
4. 用户要求开启普通模拟才 create，传 label、base_currency、cash、稳定 request_id，绑定日频回测用 strategy_ref=run_id。要求未来影子用 track，传原 source_id、version、label、稳定 request_id，从最新真实资产独立运行。回执 paper.id 和 paper.comparison 已含账户及共同收盘状态。重试沿用原请求，禁止重复开账。
   外部账户只试算时用 simulate，将 market、account_state、from_date、to_date、orders 放入 simulation，不开账。核对回执用 reconcile，传原 account_state 和 result。要求保存为新账户时用 create，snapshot 传 cash 和 positions，勿同时传顶层 cash、positions。A 股 5 分钟撮合传 interval="5m"，限沪深单股，试算限单日，保存账户用 CNY，收盘后回放，策略仍按日生成信号。
5. 先用 paper_account(action="show", account_id=...) 查看 daily 最近结算及异常。后台按收盘日结算，仅异常时调用只读诊断模型。无 daily 记录不能断言任务运行中。用户要求更新时先核对来源，按需补传完整同源文件，需要手动结算才逐户 paper_trade(action="settle", account_id=...)，结算只传这两个字段，不传 request_id。用 show(account_id) 查结果，影子对照已在 comparison，也可用 paper_account(action="compare", account_id=...) 单独读取，普通账户没有共同收盘。无共同收盘不报收益。不同市场独立开账，combine 按共同日期汇总，披露断点。明确要求才 switch 版本或 stop 保留历史。不得自动跟单或下实盘订单。
