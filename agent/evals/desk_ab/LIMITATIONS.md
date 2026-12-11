# Desk A/B evidence limitations

- Where offered, `get_stock_news` returns `本实验不提供新闻（无可证明的历史窗口）` in both arms. The source available to this experiment cannot query and paginate a historical news window. Either arm may therefore miss material events absent from the frozen SEC filings and price history.
- AAPL coverage uses the primary documents for four cutoff-eligible 10-Qs and one 10-K. For long filings, the pack retains the financial statements and MD&A, covering Part I Items 1 and 2 for 10-Qs and Items 7 and 8 for 10-Ks. SEC date-only records become available at the following midnight in New York. The pack excludes consolidated financial statement series, current fundamentals and current profiles because those interfaces do not provide point-in-time values.
- SPY is a benchmark ETF with price coverage. BTC-USDT and ETH-USDT have UTC daily and hourly spot bars in their registered windows. The pack excludes funding and open interest because the frozen spot tools lack the corresponding timestamped histories. Historical vendor revision logs for the bars were unavailable.

## Tool alignment

These are the direct model tools for the built-in templates and full evidence pack, subject to the caller's deny policy. Classic uses its effective preset whitelist plus the explicit SEC and news grants in `tasks.yaml`. Desk uses the role or seat's declared needs and the handlers bound to the case cutoff.

| Experiment | Frozen Classic task | Direct Classic tools | Desk node or seat | Direct Desk tools |
| --- | --- | --- | --- | --- |
| Equity research | `task-macro`, `task-sector` | `write_file`, `get_market_data`, `search_symbol` | `macro`, `sector` | `get_market_data` |
| Equity research | `task-stock` | `write_file`, `get_market_data`, `search_symbol`, `get_sec_filings` | `stock` | `get_market_data`, `get_sec_filings` |
| Equity research | `task-aggregate` | `write_file` | `report` | None |
| Investment committee | `task-bull`, `task-bear` | `write_file`, `get_market_data`, `search_symbol`, `get_sec_filings`, `get_stock_news` | `bull_bear_debate` (both seats) | `get_market_data`, `get_sec_filings`, `get_stock_news` |
| Investment committee | `task-risk`, `task-decision` | `write_file`, `get_market_data`, `search_symbol` | `independent_review`, `chair_decision` | `get_market_data` |
| Crypto research | `task-onchain` | `write_file`, `get_market_data`, `search_symbol` | `onchain_analyst` | `get_market_data` |
| Crypto research | `task-defi` | `write_file` | `defi_analyst` | None |
| Crypto research | `task-sentiment` | `write_file`, `get_market_data`, `search_symbol` | `crypto_sentiment_analyst` | None |
| Crypto research | `task-alpha` | `write_file` | `alpha_synthesizer` | `get_market_data` |

Classic's `write_file` writes to its local workspace and its `search_symbol` replays recorded responses. The effective tools for each Classic worker attempt appear in the run's `worker_frozen_tools` events.

Historical Desk collect uses the model planner with cutoff-bound, read-only replay. It publishes the OHLCV and SEC pages it fetches as citable ledger records. The planner sees the number of rows collected, the number remaining and the next offset for each query. Coverage depends on its selected date windows and completed pages. The frozen pack's excluded financial series, fundamentals and news remain unavailable. Role tool replies can support analysis, with citations assigned to evidence published through collect or scoped refetch.

Both arms lack the excluded statements, valuation and news sources. A required Desk need explicitly excluded by the bound pack appears in the report as unavailable at the cutoff and permits completion. Missing evidence from covered sources still prevents completion.

The Classic replay grants in `tasks.yaml` form part of the case binding. Experiment records created with an earlier task plan require a new run ID and snapshots bound to the updated plan.
