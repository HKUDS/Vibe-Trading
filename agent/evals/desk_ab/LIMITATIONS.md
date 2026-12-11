# Desk A/B evidence limitations

- Where offered, `get_stock_news` returns `本实验不提供新闻（无可证明的历史窗口）` across the applicable arms. The source available to this experiment cannot query and paginate a historical news window. The runners may therefore miss material events absent from the frozen SEC filings and price history.
- AAPL coverage uses the primary documents for four cutoff-eligible 10-Qs and one 10-K. For long filings, the pack retains the financial statements and MD&A, covering Part I Items 1 and 2 for 10-Qs and Items 7 and 8 for 10-Ks. SEC date-only records become available at the following midnight in New York. The pack excludes consolidated financial statement series, current fundamentals and current profiles because those interfaces do not provide point-in-time values.
- SPY is a benchmark ETF with price coverage. BTC-USDT and ETH-USDT have UTC daily and hourly spot bars in their registered windows. The pack excludes funding and open interest because the frozen spot tools lack the corresponding timestamped histories. Historical vendor revision logs for the bars were unavailable.

## Tool alignment

S replays the classic preset whitelist plus the explicit SEC and news grants in `tasks.yaml`. Its effective tool names appear in `worker_frozen_tools` events. D1 imports the runner from a detached worktree at `46d1e0808`, including its old planner, collect and refetch behavior. D2 offers archived handlers to the lead and each delegated step, with the step's role and mode defining its tool access. A works from the same compiled manual and archive with one agent and no delegation tool. The archive limits the data available across these workflows.

The run state binds the selected arms and stores per-case wall time, usage, charges and the runner outcome. The blind judges score only reports that were delivered, and the gate recomputes required metrics from the frozen facts. The old S/D2 quality and cost thresholds remain in the gate when both arms are selected.

## Declared coverage gaps

The six registered snapshots cover both cutoffs, `2026-10-07T00:00:00Z` and `2026-10-14T00:00:00Z`. Their `evidence.coverage.included` lists AAPL.US and SPY.US daily bars, their instrument identities and AAPL SEC filings and primary text for equity and committee. Crypto lists BTC-USDT and ETH-USDT OKX spot daily and hourly bars and exchange instrument identities. Each selected arm uses the same archived evidence for its case.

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

D1 checks whether its collector delivered the covered selections. D2 and A record the evidence they fetched, apply cutoff validation at tool execution and mark unsupported figures when rendering the report. The blind review can identify omissions independently of a runner verdict.

The Classic replay grants in `tasks.yaml` form part of the case binding. Experiment records created with an earlier task plan require a new run ID and snapshots bound to the updated plan.
