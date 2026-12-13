---
name: shadow-account
description: "Learn personal entry habits, validate a frozen strategy or track future shadow performance in Paper Trading."
category: analysis
tools: [paper_account, paper_trade, analyze_trade_journal, extract_shadow_strategy, run_shadow_backtest, render_shadow_report, scan_shadow_signals]
---

# Shadow Account — 影子账户

## 个人策略与未来跟踪

1. 查看已有版本用 `paper_account(action="strategies")`。导入时用 `paper_trade(action="import", journal_path=..., cash=..., through=...)`。需要同一来源的完整导出、首笔之前的现金、最后覆盖的收盘日及所有外部资金流水（flows 按交易日汇总）。向用户核对缺项。更新提供原 source_id 和完整新文件。原始明细留在本地。直接传入上传接口给出的 uploads/ 路径，不用 shell 搜索文件。
2. 区分学得的入场条件与离场、仓位假设。两期检验衡量行为模仿，不能证明未来收益。未通过时说明原因，不启动跟踪。
3. 可选历史检验用 `paper_trade` 的 backtest 或 review，传 source_id 和 version。robustness 检验持有期和分段表现。跨市场另传当时已知的 target 列表和目标币种 cash。只在用户要求模拟时用 run_id 作 create 的 strategy_ref。
4. 用户明确选择后，track 用 source_id、version、label 和稳定的 request_id 从最新余额和持仓开始。使用 settle 显式结算，读取用 `paper_account(action="compare", account_id=...)`。独立执行，仅比较共同有效收盘，差异不能直接解读为纪律损失。switch 需要 account_id 和新版本，stop 停止跟踪并保留历史。

5. 以同标的前后 3 个交易日为窗口，按一对一命中报告精确率、召回率与 F1。检验区间可能重叠，不能合并累计。回测中 below_minimum 表示预算不足一个最小交易单位。零成交须单列，不能据此判断策略优劣。
6. transfers 为开盘前已交收的股票净划转，按交易日、标的填写有符号股数。缺乏可核对数量或前收盘时先补证据。更正旧记录需显式选择 reconcile_from，保留原始来源和前向曲线，重新核对后另开跟踪。
7. 不同市场分别导入、开账、结算。需要合并对照时用 paper_trade(action="combine", account_ids=[...], base_currency="USD")，只合并独立账户的共同估值，不共享购买力。汇率或流水断点必须披露。

## 旧版历史报告兼容

以下工具仅用于旧版研究和报告。旧版筛选盈利交易的规则不能作为新策略使用，历史差额也不能视为前向业绩。

1. `extract_shadow_strategy(journal_path=...)`
   - 返回 `shadow_id` + 3-5 条人话规则
   - 向用户 confirm："这些规则像你本人吗？" 如果用户说"不像"，提高 `min_support` 重跑
2. `run_shadow_backtest(shadow_id=..., journal_path=...)`
   - 返回 per-market 指标 + `delta_pnl` + attribution breakdown
   - 默认四市场并跑（china_a/hk/us/crypto）
3. `render_shadow_report(shadow_id=...)`
   - 生成 HTML + PDF（weasyprint 失败时自动降级成 HTML-only）
   - 返回 `html_path` / `pdf_path` / `delta_pnl`
4. （可选）`scan_shadow_signals(shadow_id=...)` — 今日落在影子入场窗口的标的列表（研究用）

旧版报告中的盈利规则、分类与残差均是历史假设，不代表用户的动机或未来可实现的回报。需要新跟踪时重新导入并执行两期检验。这里没有实盘下单入口。
