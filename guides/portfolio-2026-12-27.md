# Research updates · 49 additions through day 2

Start with [the existing research workflow](research-2026-12-26.md). Build the Web UI from the same checkout as the server. Open Projects → a hypothesis → Research. Save two dated quarterly materials, ask a question in the evidence grid, then follow the cited passage back to its revision. Use an explicit as-of timestamp. A correction must leave the original decision accessible.

To annotate a chart, use a strategy in the same project. Freeze dated observations with raw US daily bars, save a rule, run a single-symbol historical trial and open the chart in the resulting report. The panel, rule and trial are shared dependencies for this path. Portfolio review can already match a selected idea to direct and disclosed fund holdings. A saved target remains a research assumption.

On day 2, reopen the original grid. Build a point-in-time panel, inspect historical membership, compare rules and open a daily trial in Paper. Verify the version, clock and fees. Keep historical replay separate from newly bound forward observations. Use Portfolio → review for event imports, lot selection, depth replay, simulated protection and transfer reconciliation. A transfer review records no order. Allocation, relative attribution and Shadow replay follow on day 3.

## Entry points

Use `project(action="research", query="list")` for available schemas and `portfolio_summary(review={"fields":"list"})` for active sections. The same inputs work with `GET` or `POST /api/projects/ideas/{idea_id}/research` and `POST /api/portfolio/review`. The example below uses a synthetic read-only snapshot.

```sh
vibe-trading portfolio review --sample
vibe-trading project research "$HYPOTHESIS" --file frontend/src/components/projects/examples/news.json
```

[Community checks for the available workflows](community-verification-2026-12-27.zh.md) need external observations. Local examples do not establish long-term results.

## 第一天 · 主观投资（23 项）

| ID | Try this | Check |
| --- | --- | --- |
| 39 | Call guidance. Enter or import a cited passage for each quarter, role, event, revision, locator, original wording and bounds. | Expand the quotation. Management guidance, analyst questions and missing text remain distinct. Attach matching facts and an original review to check the actual. |
| 40 | Consensus history. Supply three dated vintages, a license, zone and consistent fiscal terms. | Publication reconstruction and locally collected observations are separate. For model prediction pin the consensus revision and use the last feature `consensus:instrument:metric:period_end`. |
| 45 | Preview an evidence review with several conditions and a fixed cutoff. Reconfirm the same preview. | Check affected revisions, features, optional snapshot and ticket. Identical evidence does not create a second review. No message is dispatched. |
| 48 | Save initial news at 09:00 and correction at 11:00 received at 11:05. | At 10:00 both views show the initial text. At 11:03 the reconstructed public view differs from the local one. A withdrawal retains the earlier text. |
| 50 | Choose a local plain XLSX, sheet, cells, periods, units and segment definitions. Preview, confirm and download a new copy. | The copy adds a Review sheet and stores verified financial facts. Original cells remain untouched. Unverified formulas and unsupported workbook parts block unsafe mappings or export. |
| 54 | Recall historical claims by security, metric, definition, scope, currency and visible date. | Inspect unique cases, adverse outcomes and original text. Memory is context only. |
| 55 | Import a local SEC ownership XML and a matching amendment with explicit accession references. | The sample replaces 100 shares with 90. Grants, gifts, exercises and derivatives are excluded from directional totals. An uncertain replacement leaves totals unknown. |
| 56 | Select dated source revisions in Evidence matrix. Add questions and terms or a fact metric. | The three-issuer fixture yields 18 cells. Replacing one report recomputes three. Keep manual annotations separate from quoted passages. |
| 57 | Open Event study beside a published or received revision. Import daily returns as `day,asset,benchmark`, or add `suspended,at` for timestamped data. | The Friday September 4 after-close event uses September 8. Close reactions, intraday partial windows and next eligible opens are distinct. |
| 58 | Collect a quarter by US listing, numerical CIK and exact period end, or add local excerpts. Use Resume to supplement. | [AAPL June 27 report](https://www.sec.gov/Archives/edgar/data/320193/000032019326000020/aapl-20260627.htm) was fetched using CIK 320193. A partial excerpt leaves the call missing. |
| 59 | Select a quoted relationship in a grid. Confirm both parties, dates, customer or supplier name and optional disclosed share. | One-hop reverse lookup lists direct and related holdings. An unstated percentage stays unknown. |
| 68 | On a saved equity chart choose two dates and verify the report. Or select a grid cell. Preview the draft. | Only the chosen marks or cell and return reference enter the draft. Sending requires a separate user action. |
| 69 | Select a cut, pending evidence review or quarterly receipt. Set a close threshold, freshness, consecutive sessions and dated holdings requirement. | An omitted close interrupts the streak. An explicitly enabled hit creates a deduplicated review ticket. Pause stops checks. |
| 72 | Select growth, capital expenditure ratio or gross margin. Specify price, units, shares and interval. Reprice the roots in the original three-statement model. | The solver checks sampled brackets. It can miss a tangency between samples. |
| 74 | Pin issue and expiry days. Replace or revoke an assumption and review it on the original decision date. | The original revision stays available. Portfolio budget application follows on day 3. |
| 77 | Preview the earnings Desk workflow, then enable only if wanted. Change one of two documents. The affected grid and summary refresh, retaining the other result. | Deterministic evidence checks and local inbox receipts. No autonomous external delivery. |
| 84 | Operating worksheet, roll four quarters | Select a verified fact and five distinct numeric inputs on one sheet. Confirm any segment remapping, inspect the actual and four forecast deltas, then confirm the copy. Formula cells cannot be overwritten. The workbook test preserves a formula and a manual note. No spreadsheet recalculation is certified. |
| 87 | Trial → chart selection → chart annotation | Save an approved view against its sealed report. A numeric drawdown from the selected window's running high can be previewed as a pinned alert. Pause the old alert before migrating and inspect added and removed days. A historical hit is a local review ticket. The chart uses raw US daily observations and New York time. Free text remains a note. |
| 88 | Consensus history, add contributor details | An anonymous panel changing from A/B to B/C shows A exiting and C entering separately from B's change. Aggregate-only snapshots cannot identify revisions by contributor. |
| 89 | Incremental call transcript | Import licensed passages as interim, final and corrected editions. Inspect speaker role, timestamp, predecessor and alert reference. Duplicate passages are ignored. Open the evidence grid or review the statement against holdings and watchlists. No live transcript subscription is included. |
| 99 (E2.1) | In Projects open a cited thesis. Link verified facts to particular claims. Enter each competing prediction, material needed, ratio tolerance, definition and reporting scope. Save **Compare explanations**. | Intersecting bands cannot separate the explanations. An uninformative test or missing dependencies results in deferral. The ranking prefers a fresh test after an inconclusive result, comparable history and wider separation. |
| 99 (E2.2) | Start from the thesis or from a measured anomaly in a linked financial fact. Open the chosen review and test against the saved plan. Revise the thesis, select **Next test** and repeat. | The pinned quarterly window uses the mean of comparable ratios. A missing observation stays unknown. Existing disclosures evaluated after publication are historical. Follow the revision links to the original quotes, the earlier test and the revised thesis. |
| 100 (E2.3) | Include a correction to a prior period alongside a new quarter in that review. Inspect dependencies by revision, metric, dates and scope. | Only affected claims go back for review. A later period appears separately. The original judgment remains readable. |
| 101 (E2.4) | From an assessment select **Local scenario**. Change one opening value, the first forecast year of the selected driver, or the scope. Enter the rationale. | A value or assumption runs through the original valuation bridge. Inspect per-share changes and the forecast, terminal and equity components. A scope change tests the evidence only. A missing comparable scope remains unknown. |

<a id="quantamental-research"></a>

## 第二天 · 量化研究与模拟交易（26 项）

**December 28 · Quantamental Research** connects a cited claim to a rule you can test. For example, did revenue beat expectations when the company reported higher sales in the Americas?

1. In the hypothesis, select the verified passage in the evidence grid. Check its source, publication time and receipt time. A matching passage supplies an event flag. Inspect the quote yourself to check what management actually said.
2. Build a historical panel with that grid revision, dated revenue and consensus figures, membership and raw daily bars. Use the same fiscal period, units and currency. If the last estimate before disclosure was 95 and reported revenue was 100, the surprise is 5. A later estimate of 105 cannot change it.
3. In the strategy, try `surprise > 0 and event >= 1`. Set the event duration and target weight explicitly. Check the signal date and execution date, then run a historical trial. For a supported trial, open Paper and compare the inputs, orders, fills and cash against the same strategy version.
4. Follow the revision links back to the passage and review the original explanation. A historical replay measures agreement on that window. Forward observations start only after binding.

**从原文到信号再回到原观点。** 例如，管理层提到美洲销售增长，当期收入是否也超过了披露前的预期？在证据矩阵核对原句，把该修订作为事件加入历史面板。用同财期、同单位的数据计算预期差，设定事件有效期和目标仓位，检查信号日与实际成交日。用同一版本回放模拟交易，发现偏差时沿修订记录回查原文。历史回放和绑定后的前向观察分开记录。

| ID | Try this | Check |
| --- | --- | --- |
| 07 | Align signal, target, order, fill and NAV by version, clock, capital and event key. | Unknown records stay separate from the first confirmed difference. Restart compares open orders and positions without sending anything. |
| 35 | Import enriched generic or Futu CSV. Replay out of order with a late duplicate and cancellation. | Six of ten filled, fee 0.6, four cancelled. Supply cursor, sequence, disconnect times and recovery positions to check continuity. A missing cursor leaves continuity unknown. This is offline reconstruction. |
| 37 | Set `lots` to a map from sell ID to opening ID, or keep FIFO. Replay two buys and three sells across a split and a reporting boundary. | Earlier matches consume inventory once. Inspect remaining quantity, price and allocated fee. No tax calculation. |
| 38 | Simulate one entry or sliced entries against the same bars. Replay the ordered prefix after a restart. | Protect filled quantity only. A simultaneous high/low trigger, unknown cancel or suspension never implies a second fill. The optional tape path uses observed depth. |
| 41 | Train, reload and retrain a numeric ridge model with a fitted scaler, ordered features and label times. Optionally pin an existing Lab backtest. | Parameter changes, future labels, wrong feature order and out-of-window predictions fail. A numerical retraining failure retains the previous reference. The saved model is numeric JSON. |
| 42 | Compare two local model revisions on a common US calendar with separate simulated order books. | Inspect response states, calls, fills, costs and drawdown. Changed or late decisions lose eligibility. An existing forward Paper pair uses separate bindings and the original version checks. No autonomous LLM contest. |
| 43 | Run the search fixture, resume with a new attempt budget, then explicitly finalize. | Inspect failed and duplicate candidates, feedback rounds, formula fingerprints and the frozen holdout. A sealed panel cannot be scored again in this project. |
| 47 | Supply effective listing intervals, issuer keys and raw corporate events. Include an old ticker assigned later to another issuer. | Rename and exchange require explicit links. Splits, payment dates, receivables and delisting are recorded once. Missing distribution basis is unknown. The history summary uses average cost. Trade matching uses the chosen lots. |
| 49 | Edit a theme screen against a local dated panel. Save a watchlist or use the theme revision in a factor experiment. | Missing values have their own reason. Changing the rule leaves prior rosters intact. |
| 51 | Short availability. Enter dated limits and rates, or provide locates in Alpha Zoo cost replay. | A target of 100 with 30 available reaches at most 30. Zero, missing, recall and changes of rate have different effects. This does not enable live shorting. |
| 53 | Trading cooldown. Use a local pair, a daily Paper simulation or dated decisions. Resume from the last revision. | Losses, drawdown, invalid data and optional decay have independent timers. New risk may be blocked while an exit is permitted. |
| 60 | Preview rolling retraining from a trained model. Supply cutoffs, completion times, decision points and mature labels. | Three windows exercise failure, expiry and late completion. Enabled runs record actual completion. Historical catch-up is labelled separately. Outputs are local simulation targets. |
| 61 | From a model pair select two observations and two training revisions. | Baseline plus contributions equals each forecast. The input and model changes sum to the prediction difference. |
| 62 | Select same-version daily runs and a common date window in First divergence. | A revised close first changes inputs. A per-unit fee alone first changes fees. Missing stages remain gaps. |
| 63 | Select a saved factor attempt from another project, then validate the destination panel. | Reuse requires matching computation and context. Overlapping reserved dates block independent final scoring. |
| 70 | Reopen 100 × 60 raw observations and filter 60 dates. A release of 100 against 95 gives a surprise of 5 even when a later estimate is 105. | Each version pins its clock, metric, units and sources. The same reference can feed a theme, factor search, model and strategy. |
| 71 | Replay seven sessions with one fill. Compare inputs, targets, fees, cash and NAV, reopen, then extend by one session. | The native continuation uses one US daily listing and SPY bars. Replay and bound local observation have separate ledgers. No real forward elapsed period was measured. |
| 75 | Run two US symbols, two intervals and two cost settings. Open individual reports, including failures and no-trade cells. | Separate Lab trials per symbol. A reserved date limits the grid. |
| 76 | Compare a daily rule with a monthly revision. A match before the first month end stays in cash. September 30 signals apply October 1. | Numeric AND comparisons in English or Chinese, with explicit edits. Unparsed text fails. |
| 78 | Import dated member rows with stable security ID, sector, ticker and exit return. Inspect listing conflicts, missing returns and current-only status. | A current roster cannot enter a historical trial. Single-listing continuation rejects corporate exits requiring separate treatment. |
| 79 | Supply a full session of finer bars for an ambiguous protective exit. Reverse their order and compare exits. | Incomplete or mismatched evidence leaves the ambiguity in place. |
| 81 | Projects, `panel-feed/v1` | A Friday after-close event configured for two trading sessions survives the September 7 US holiday, is visible September 8 and 9, then expires. A delayed correction creates a successor panel. Duplicate delivery leaves the checkpoint unchanged. Each field shows its effective date, known time, edition and source. |
| 82 | Projects, `basket-replay/v1` | The 100-security, 43-session case uses two monthly top-five rules. Cash, price marks and fees are shared. Suspended sales leave inventory. Choose hold or pause for missing inputs. Exclusion must be explicit. The original single-listing trial remains available. |
| 83 | Expand a basket day and individual sleeves | A demand of +100 and −60 crosses 60 internally. A net fill of 25 leaves 15 outstanding. External fills follow the declared sleeve order. Fees follow external fills. The shared ledger checks cash and units. A pause applies before netting and follows a month-end signal to the next open. Idle funds, outstanding sale proceeds, withdrawals and margin are withheld. |
| 85 | Factor search, add expressions | Select a field and a permitted transformation. Scaling a two-day mean produces a duplicate. A three-day window reports rank correlation and overlap. Comparisons exclude the holdout. Cross-project derivation requires a selected ancestor. |
| 93 | Portfolio → transfer reconciliation | Match both account receipts to the source lot, expand the statement entries and confirm. A transfer of 20 before a 2-for-1 split with 30 received leaves 10 in transit. Missing basis or FX stays unknown. No sale, transfer or gain is generated. |
