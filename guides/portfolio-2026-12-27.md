# Research updates · 23 additions through day 1

Start with [the existing research workflow](research-2026-12-26.md). Build the Web UI from the same checkout as the server. Open Projects → a hypothesis → Research. Save two dated quarterly materials, ask a question in the evidence grid, then follow the cited passage back to its revision. Use an explicit as-of timestamp. A correction must leave the original decision accessible.

To annotate a chart, use a strategy in the same project. Freeze dated observations with raw US daily bars, save a rule, run a single-symbol historical trial and open the chart in the resulting report. The panel, rule and trial are shared dependencies for this path. Portfolio review can already match a selected idea to direct and disclosed fund holdings. A saved target remains a research assumption.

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
