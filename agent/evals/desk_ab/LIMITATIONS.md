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

## Declared coverage gaps

The six verified `ab-20261211b` snapshots cover both cutoffs, `2026-10-07T00:00:00Z` and `2026-10-14T00:00:00Z`. Their `evidence.coverage.included` lists AAPL.US and SPY.US daily bars, their instrument identities and AAPL SEC filings and primary text for equity and committee. Crypto lists BTC-USDT and ETH-USDT OKX spot daily and hourly bars and exchange instrument identities. Both arms use the same archived evidence.

| Experiment | Need | Reason at both cutoffs |
| --- | --- | --- |
| Equity research | `market.macro_releases` | No macro releases or release calendar. |
| Equity research | `sector.classification` | No historical sector classification. |
| Equity research | `sector.fundamentals` | AAPL's SEC filings provide company data only. |
| Equity research | `stock.sector_constituents` | No point-in-time sector membership or constituent list. |
| Equity research | `sector.benchmark_history` | SPY covers the broad-market benchmark. The pack has no sector benchmark bars. |
| Equity research | `stock.candidate_statements`, `security.valuation`, `security.identity` | No cutoff-safe statement series, valuation fundamentals or archived historical profile. |
| Investment committee | `issuer.statements`, `security.valuation`, `issuer.events` | No cutoff-safe statement series, valuation fundamentals or reproducible news window. |
| Crypto research | `crypto.network_identity` | The available identities describe exchange instruments. No chain identity was archived. |
| Crypto research | `crypto.network_metrics` | No on-chain metrics. |
| Crypto research | `crypto.exchange_whale_flows` | No exchange wallet or whale flow series. |
| Crypto research | `crypto.stablecoin_supply` | No stablecoin supply series. |
| Crypto research | `defi.protocol_universe` | No historical protocol universe. |
| Crypto research | `defi.tvl_dex_lending` | No TVL, DEX activity or lending series. |
| Crypto research | `defi.protocol_revenue` | No historical protocol revenue. |
| Crypto research | `token.supply_unlocks` | No token supply or unlock schedules. |
| Crypto research | `crypto.funding_oi` | No timestamped funding or historical open interest. Both appear in `evidence.coverage.excluded`. |
| Crypto research | `crypto.derivatives_basis` | No derivatives prices or basis history. |
| Crypto research | `crypto.liquidations` | No derivatives liquidation history. |

Declared missing needs appear in the Desk report as unavailable at the cutoff. Undelivered evidence from a covered selection still blocks completion. The injected initial collector still has no manifest interface, so replay's manifest check applies to the frozen replay entry point.

The Classic replay grants in `tasks.yaml` form part of the case binding. Experiment records created with an earlier task plan require a new run ID and snapshots bound to the updated plan.
