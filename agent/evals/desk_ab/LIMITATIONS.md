# Desk A/B evidence limitations

- Where offered, `get_stock_news` returns `本实验不提供新闻（无可证明的历史窗口）` in both arms. The source available to this experiment cannot query and paginate a historical news window. Either arm may therefore miss material events absent from the frozen SEC filings and price history.
- AAPL coverage uses the primary documents for four cutoff-eligible 10-Qs and one 10-K. For long filings, the pack retains the financial statements and MD&A, covering Part I Items 1 and 2 for 10-Qs and Items 7 and 8 for 10-Ks. SEC date-only records become available at the following midnight in New York. The pack excludes consolidated financial statement series, current fundamentals and current profiles because those interfaces do not provide point-in-time values.
- SPY is a benchmark ETF with price coverage. BTC-USDT and ETH-USDT have UTC daily and hourly spot bars in their registered windows. The pack excludes funding and open interest because the frozen spot tools lack the corresponding timestamped histories. Historical vendor revision logs for the bars were unavailable.

## SEC and news tool alignment

| Experiment | Frozen Classic task | Desk node or seat | `get_sec_filings` | `get_stock_news` |
| --- | --- | --- | --- | --- |
| Equity research | `task-stock` | `stock` | Frozen index and primary text | Unavailable |
| Investment committee | `task-bull` | `bull_bear_debate` / `bull` | Frozen index and primary text | Offline refusal |
| Investment committee | `task-bear` | `bull_bear_debate` / `bear` | Frozen index and primary text | Offline refusal |
| Equity research and investment committee | Other tasks | Other nodes | Unavailable as a direct tool | Unavailable |
| Crypto research | All tasks | All nodes | Unavailable | Unavailable |

The table covers direct SEC and news tool calls. Both arms use the same evidence pack. Desk controls other research tools through each role's data requirements, and Classic uses each task's effective preset whitelist for other replay tools. Classic records the complete tool list for each worker attempt in `worker_frozen_tools` events in the run's `events.jsonl`.

The Classic replay grants in `tasks.yaml` form part of the case binding. Experiment records created with an earlier task plan require a new run ID and snapshots bound to the updated plan.
