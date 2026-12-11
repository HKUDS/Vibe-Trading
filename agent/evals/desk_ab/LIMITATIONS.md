# Desk A/B evidence limitations

- Where offered, `get_stock_news` returns `本实验不提供新闻（无可证明的历史窗口）` across the applicable arms. The source available to this experiment cannot query and paginate a historical news window. The runners may therefore miss material events absent from the frozen SEC filings and price history.
- AAPL coverage uses the primary documents for four cutoff-eligible 10-Qs and one 10-K. For long filings, the pack retains the financial statements and MD&A, covering Part I Items 1 and 2 for 10-Qs and Items 7 and 8 for 10-Ks. SEC date-only records become available at the following midnight in New York. The pack excludes consolidated financial statement series, current fundamentals and current profiles because those interfaces do not provide point-in-time values.
- SPY is a benchmark ETF with price coverage. BTC-USDT and ETH-USDT have UTC daily and hourly spot bars in their registered windows. The pack excludes funding and open interest because the frozen spot tools lack the corresponding timestamped histories. Historical vendor revision logs for the bars were unavailable.

## Tool alignment

S replays the classic preset whitelist plus the explicit SEC and news grants in `tasks.yaml`. Its effective tool names appear in `worker_frozen_tools` events. D1 imports the runner from a detached worktree at `46d1e0808`, including its old planner, collect and refetch behavior. D2 offers archived handlers to the lead and each delegated step, with the step's role and mode defining its tool access. A works from the same compiled manual and archive with one agent and no delegation tool. The archive limits the data available across these workflows.

Dry-run plans show S, D1, D2, A and A= by default, with tool and budget disclosures for each case. Confirmed runs write those disclosures and the frozen input hash to `disclosure.json`. Select A= explicitly with `--arms` for confirmed runs. A= matches the union of D2 research tools and receipt-backed calculations, uses the D2 lead's file and skill scope, and omits delegation and evidence handoff. A= shares D2's token ceiling, report reserve and frozen input.

The run state pins the provider's public connection and generation settings and the runner, template and role revisions. S, D2, A, A= and the judges receive the same captured provider configuration. D1 receives that snapshot via stdin and checks it against the preregistered provider identity and pricing.

The two judges grade delivered, nonfailed reports after their citation syntax and renderer verification labels are normalized. Both provide four rubric scores and a `material_errors` list. Each finding quotes the claim and gives a reason and severity. Group counts sum independent judge findings by severity. An empty or failed report receives zero and counts toward the selected arm's scheduled denominator. Pending, missing, budget-skipped and ungraded reports have a null score. The original S/D2 release and four-arm completeness gates remain individually available. When A= is selected, the overall result requires the S/D2 release gate and the same completeness checks across all selected arms.

Timing separates runner preparation or process startup from execution. Worker counts use observed task or step identities and count retries as separate attempts. Request columns count adapter attempts with confirmed submission, measured usage receipts, confirmed unsent attempts, and ambiguous attempts. Columns are null where the engine journal cannot resolve that count. S records adapter attempts with no receipt as unknown and retains the measured lower bound. This instrumentation does not recover individual SDK retry dispatches.

D2 binds the run ID and experiment reservation in one write before launch, then imports cumulative receipts from the durable run journal during execution and on bounded resume. An open reservation keeps its budget capacity even when the ledger can report a measured lower bound. Unknown usage prevents further admissions until the attached run establishes final accounting.

## Batch budget

`run_arms --budget-tokens N` applies one persistent soft cap across waves and judges, alongside the per-wave caps and the 100M global limit. Supply the same batch cap on resume. Each cell reserves its ceiling before dispatch. Each judge reserves before submission. Admission failures are recorded as `skipped-budget`. Settled usage replaces the reservation, so smaller later cells can use the remaining capacity. Delivered reports can still be blinded after a budget skip when both judges fit.

When selecting S with a batch budget, pass `--classic-history PATH`. The JSON object must map each selected case's exact Classic preset ID to a measured, settled historical total for that preset. Keep the source receipts with the run documentation. Observed usage greater than 1.5 times that total triggers cancellation. S has no engine-level ceiling. Requests already in flight can exceed the allowance, and adapter callbacks may lack a final receipt. The batch summary exposes the accounted total, known actual tokens, open reservations, and the actual overrun when final usage is known.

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
