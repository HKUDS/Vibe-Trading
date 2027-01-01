# Community verification · 22 open cases from December 26–29, 2026

[中文指南](community-verification-2026-12-27.zh.md) · [Report a result](#report) · [Release snapshot](https://github.com/HKUDS/Vibe-Trading/tree/30accc2bdba99a27b91a76a8223b1df18f91ae41)

**Pick one case for which you already have evidence.** If you have two versions of the same announcement, try [48](#case48). If you already track a Paper strategy, start with the [shared setup](#paper-setup). You can report a discrepancy or a missing prerequisite without writing code, buying data or sharing private records.

The original review verified 77 of 99 scenarios on the available samples. Cases 10 and 52 were outside that count. For 02, 03, 26 and 96–98, the team verified account creation, strategy binding and reopening. All six still need later observations. The numbers below match the original cases.

| What you have | Cases | Count |
|---|---|---:|
| A prediction saved before disclosure, or a strategy bound before a forward window | [01 Valuation](#case01), [05 Thesis](#case05), [17 Probability](#case17), [02 Timing](#case02), [03 Stages](#case03), [26 Paired versions](#case26) | 6 |
| Historical snapshots, filings, or original execution and transfer records | [30 Settlement](#case30), [35 Fills](#case35), [40 Consensus](#case40), [48 News](#case48), [51 Borrow](#case51), [80 Options](#case80), [86 Risk](#case86), [88 Analysts](#case88), [89 Transcripts](#case89), [90 Futures](#case90), [91 Spreads](#case91), [93 Transfers](#case93) | 12 |
| An existing authorized account snapshot and local counters | [32 Read-only account checks](#case32) | 1 |
| Your own full trading history and later independent Shadow observations | [96 First difference](#case96), [97 Attribution](#case97), [98 Replay](#case98) | 3 |

## Before you start

Keep the original records intact. Use offline imports and isolated simulation. For [32](#case32), only the account holder should inspect an existing local read-only snapshot. Never open a broker connection, grant access, send or retry an order, move money, or enable automatic settlement or external notifications for these checks.

**Private data stays local.** Only use records you have permission to analyze. Enter sensitive details in local forms. Give a model only an approved, redacted summary. Never send credentials, account IDs, raw statements, personal names or restricted text or quotes to a model or GitHub. A public GitHub comment shows your username.

1. Follow [installation from source](installation.md). Build the frontend and install the CLI from the same commit. Record `git rev-parse HEAD`, app version, platform, time zone and model. For the original test conditions select Doubao Seed 2.1 Pro (`doubao-seed-2-1-pro-260915`) in Settings. Results from another model or an API-only run are useful supplementary evidence. Label them accordingly.
2. For a new simulation, use a separate directory. Save the path securely. On macOS or Linux, run the following once in your installed environment. For longer observations use a persistent private directory that survives restarts. Case 32 stays in its existing authorized environment. Never copy authorization files.

```sh
export VIBE_TRADING_HOME="$(mktemp -d "$HOME/vibe-verification.XXXXXXXX")"
printf '%s\n' "$VIBE_TRADING_HOME"
export VIBE_TRADING_ENABLE_SCHEDULER=0 VIBE_TRADING_PAPER_AUTO_SETTLE=0
export VIBE_TRADING_CHANNELS_AUTO_START=0
vibe-trading serve --port 8899
```

3. Open <http://localhost:8899>. On restart, set `VIBE_TRADING_HOME` to the saved path, repeat the three disabling settings and start the server. Keep the same account and project. Select the project, strategy or portfolio first. Start with the natural-language question for your case. Check which tool actually ran and inspect its result and source before comparing the UI.
4. Record publication time, market time, receipt time and decision cutoff separately, including time zones. Preserve date-only precision. A later download can reconstruct public history but cannot establish earlier local receipt. Never backdate a prediction, change the clock, edit the database or invent fills. Run missing, duplicate and out-of-order controls on copies.
5. Check the main action on desktop and at about 390 px wide. Save permitted revisions, refresh, reopen from the list and follow the source links. For a read-only calculation, reselect the same snapshot and rerun the redacted inputs. Compare amounts, units, timestamps and statuses against an independent calculation. Include one negative check.

Optional cross-checks in the same environment include `vibe-trading project research IDEA`, `vibe-trading paper show ACCOUNT`, `vibe-trading paper history ACCOUNT` and `vibe-trading portfolio review --file FILE`. Substitute local values. See [Research](research-2026-12-26.md) and [Portfolio](portfolio-2026-12-27.md).

**Decide the outcome.** A pass requires complete evidence, correct model routing and agreement between the independent check, backend result and reopened UI. A refusal with missing inputs verifies a safeguard only. Report an unexplained refusal with complete inputs, a duplicate, a wrong value or a missing saved result as a failure. Otherwise record the missing evidence. A different issuer, period or newly registered window is a comparable reproduction. It cannot settle the original event. You never need another person's project ID.

## Disclosures and forward observation

### <a id="case01"></a>01 · What changed the valuation?

**Bring** Microsoft's FY2025 annual baseline, the report through September 30, 2025 and the official FY2027 Q3 consolidated statements covering January–March 2027. The original observation cutoff was set to May 31, 2027 at 20:00 UTC+08. It does not predict the release date.

> Compare the latest Microsoft filing with my saved valuation. Separate a new quarter from a correction. Hold assumptions fixed and isolate the change from reported facts first.

1. In Projects, open the Microsoft thesis and valuation. Pin all three statements, currency, scale, assumptions and per-share value. If necessary save a baseline from the same annual report.
2. Import the issuer or SEC filing into the same thesis. Keep period, quotation or table location, publication and receipt times. Save one revision changing only comparable facts, then another changing one assumption.
3. **Pass if** only matching periods and definitions qualify as corrections. Keep quarters and years separate. Equal values after unit conversion contribute zero. At consistent precision, baseline plus fact impact plus assumption impact equals the final value. Preserve the annual report. If no new field maps to the model, leave recalculation open.

### <a id="case05"></a>05 · Did the evidence contradict the thesis?

**Bring** a timestamped prediction saved before the disclosure in [01](#case01) and the same quarter's consolidated gross margin. The original threshold was strictly below 65%, with the same cutoff.

> Review my original Microsoft margin condition. Keep the threshold fixed and show the lines and numbers that support or contradict it.

1. Open the prediction revision. Check creation time, quarter, scope and operator. Keep a pre-release review. For a new prediction choose a future quarter.
2. Review from the original thesis. Divide consolidated gross profit by revenue before rounding. Select the evidence twice. Save any genuine restatement as a new revision.
3. **Pass if** below 0.65 gives `met` and 0.65 or above gives `failed`. A failed prediction can be a correct software result. Missing evidence gives `pending` before the cutoff and `unknown` at expiry. Repeats add no duplicate result. Keep both revisions traceable. Reject substitutes from other quarters or segments.

### <a id="case17"></a>17 · Score a forecast at the right time

**Bring** the original 70% forecast that Microsoft's FY2027 Q2 revenue growth would exceed 15% year over year, the filing for the quarter ending December 31, 2026 and its verifiable release time. The forecast closes February 1, 2027 at 16:00 UTC−05.

> Check my 70% forecast against Microsoft's revenue growth. Wait for an eligible outcome, then show the single-event score and sample size.

1. Check the original `event-forecast/v1` probability, metric, operator and closing time in Projects. Register any new test before closing and before the outcome becomes known.
2. Recompute growth from matching quarters a year apart. Link the original forecast, source location and publication time in `event-outcome/v1`. The current route requires creation before close and close ≤ publication ≤ now. If publication precedes close, keep the refusal. Never substitute download time.
3. **Pass if** exactly 15% counts as no. The Brier score `(0.70 − outcome)²` is 0.09 for yes or 0.49 for no. Exclude unsettled and cancelled events, count repeats once and omit a market comparison without a contemporaneous quote. One score cannot establish overall calibration.

### <a id="paper-setup"></a>Shared Paper setup for 02, 03 and 26

The original SPY reports used unadjusted 2025 daily bars, 80 warm-up sessions and moving averages of 20/60 and 10/60. Each version had an independent USD 100,000 Paper account, zero commission under the simulation fee schedule, 1 bp slippage and execution at the next session's open. The registered window was December 28, 2026 through January 29, 2027.

Create two strategies in Projects, varying only the fast average. In each backtest report check ETF identity, price source and adjustment, calendar, costs, execution time, version and validity. Use the report's Paper action with automatic settlement off. Keep incompatible older reports and rerun comparable versions if identity or execution metadata is missing. **Register [26](#case26) before the first session.** If the window has started, choose a new common future window. Prior scores cannot transfer.

### <a id="case02"></a>02 · Did a decision exist before the open?

**Bring** the [bound account](#paper-setup), its initial target, the first actual close after binding and the full decision history.

> Was this SPY decision made before the open? Show binding, decision, cutoff, fill and close times separately.

1. Check the target and timestamp in Paper before the commitment cutoff. After close data arrives, settle manually. Open that date in the project's strategy stages and check the next target.
2. Compare with a historical replay and an actual late calculation. If needed use an independent account for the missed cutoff. Keep the paired accounts intact.
3. **Pass if** binding ≤ decision < cutoff, versions match and any fills follow the agreed execution window. Reconcile targets, orders, fees, cash and equity. A zero target can produce no fill. A “settled” status alone cannot confirm a fill or the timing of a decision. Exclude late calculations, changed versions and retrospective trades from forward results.

### <a id="case03"></a>03 · Compare stages for one frozen strategy

**Bring** the [same strategy version](#paper-setup), its backtest, sealed holdout and at least two comparable forward closes.

> Separate backtest, holdout and post-binding simulation for this SPY version. Flag overlapping dates and gaps in the evidence.

1. Start a traceable backtest from the strategy. Lock walk-forward validation and holdout in Research Lab. Link the report, experiment and [02](#case02) account. Keep the launch settings, version and report digest.
2. Settle each session manually. Compare stage dates, benchmark, fees and equity against the report and Paper history. Reopen and check duplicate and other-version references.
3. **Pass if** each stage can be recomputed using its own dates, capital and costs. Explain overlaps and exclusions, deduplicate repeats and exclude late or different-version records. Keep the three return series separate. A few closes cannot establish long-term performance.

### <a id="case26"></a>26 · Compare two versions over one window

**Bring** the [registered pair](#paper-setup) and the full completed window with at least 20 common sessions. Check for missing dates even if 20 sessions exist.

> Compare the two SPY versions I locked in advance. Flag the candidate for review only if it leads by more than one percentage point. Keep both bindings unchanged.

1. Open `forward-pair/v1`. Verify two distinct versions and bindings, common dates, 20-session minimum and 0.01 threshold. Follow [02](#case02) every day without external flows or binding changes.
2. Reopen after the UTC date passes the end date. For each account compute final equity divided by first-day equity minus one. Subtract the original return from the candidate return. Check dates, currencies, daily fee schedules and flows.
3. **Pass if** the open window is `pending`. For a complete comparable pair, a lead strictly above 0.01 gives `review`, otherwise `retain`. Missing closes, changed versions, external funding or different fee schedules must explain why a comparison is unavailable. Neither account switches automatically.

## Historical data and original receipts

### <a id="case30"></a>30 · Cash versus physical option settlement

**Bring** a cash-settled contract whose terms were verified by expiry, the corresponding index data and official settlement value. Check the exchange's morning or afternoon fixing. The earlier AAPL checks covered a covered call, worthless expiry and a cash-secured put.

> Take this index option and a covered equity option to expiry in simulation. Show changes in shares, cash, collateral and any shortfall.

1. In Portfolio, open option settlement. Record contract ID, market-qualified underlying, currency, strike, expiry, call or put, signed contract count, multiplier, source and when you verified the terms. Enter opening shares and cash. Preserve the actual verification time even if you obtained the record later.
2. Use the official settlement value and compare the physical case separately. On a copy remove the multiplier or mark the settlement type unknown.
3. **Pass if** cash settlement changes no shares. A call changes cash by `signed contracts × multiplier × max(settlement − strike, 0)`. Reverse the difference for a put. Physical delivery exchanges stock at the strike without paying intrinsic value twice. Missing terms give `unverified_contract`. Keep scenario margin separate from documented assignment.

### <a id="case35"></a>35 · Reconstruct fills across a disconnect

**Bring** exports from two brokers or independent native sources showing orders, partial fills, cancellations, disconnect boundaries, cursors and positions after recovery. The prior three simulated fills cannot establish this. Historical exports suffice without a live feed.

> Reconstruct these receipts separately by account. What filled or was cancelled on each side of the disconnect? Flag uncertain events. Reconcile only.

1. In Portfolio, open execution events. Import each source with its own mapping. Generic CSV uses `datetime,symbol,side,quantity,price,fee`. For Futu retain `Date,Time,Symbol,Quantity,Price` and the original side and fee columns. Where supported by the originals, include `source,account,environment,currency,order_id,order_qty,event,fill_id,event_id,received_at,sequence`. Use fill IDs for fills and event IDs for cancellations. Set source time zone, receipt cutoff and cursor.
2. Run before and after a late receipt, entering the outage, recovery time and position snapshot. Try shuffled, duplicated and gapped copies. Restart and import the complete originals again.
3. **Pass if** each statement reconciles by unique filled quantity, fees, outstanding or cancelled amounts and restored inventory. Order and duplicates leave totals unchanged. Late fills enter only after receipt. Conflicting IDs, gaps and missing recovery snapshots stay visible. Without a cursor, continuity is unproven. Never resend.

### <a id="case40"></a>40 · Reconstruct consensus estimates as of a date

**Bring** three distinct revisions with publication and receipt times from one source on one basis. Repeated captures of Microsoft FY2028 EPS of 24.27576 for the year ending June 30, 2028 establish only one value.

> Before and after each Microsoft EPS revision, show what was public and what my system had actually received.

1. Open Projects → thesis → consensus history (`consensus-history/v1`). Fix the security, fiscal period, EPS definition, currency, unit and source. Supply `vintage`, `value`, `published` and `retrieved` for each revision. Preserve unknown publication precision.
2. Test cutoffs before first publication, between successive revisions, after a release but before receipt and after the final receipt. Compare with saved snapshots. Reopen an earlier cutoff.
3. **Pass if** each view selects its latest eligible version independently. No late version leaks backward and duplicate IDs add no revision. A current snapshot, trailing 7/30/90-day summary, missing publication time or repeat scrape cannot establish three distinct revisions.

### <a id="case48"></a>48 · Trace an announcement through corrections

**Bring** the original and revised text of one announcement with source timestamps. An issuer archive, saved RSS delivery or permitted web capture may suffice. The December 17, 2026 Apple Newsroom sample contained only an update. A withdrawal requires an explicit notice.

> What did Apple's original announcement say? Which sentence changed? Reconstruct publication and receipt separately and show which theses need review.

1. In Projects, open news editions (`news-editions/v1`). Use the same source and event ID for the original, update and any documented withdrawal. Record each URL, quotation, version and time precision.
2. Check before correction, between release and receipt, then after receipt. Open the affected review and trace it to the sentence. Import the same revision again.
3. **Pass if** the two views reflect their own clocks. For example, a correction published at 11:00 and received at 11:05 appears only in the public view at 11:03. Repeats add no event. A withdrawal preserves earlier text. A date alone cannot establish intraday timing, and a missing page cannot prove withdrawal.

### <a id="case51"></a>51 · Reconcile borrow availability, rates and recalls

**Bring** authorized daily AAPL loan inventory, annualized rates and recall records for March 2025 or a comparable period. Short interest and short volume cannot establish borrowable quantity.

> For a target short of 100 shares, apply daily borrow and trading capacity first. Show actual exposure and fees. Distinguish unavailable stock, missing data and recalls.

1. Use a long/short strategy or factor in Projects → short costs (`short-cost/v1`) or Alpha Zoo cost replay. Set capital, currency, participation rate and periods per year. Enter daily price, absolute target, borrowable shares, annualized rate, recalls and average daily traded value.
2. Include a supply constraint, rate change and recall. On separate copies remove availability, remove the rate and test a documented zero.
3. **Pass if** from flat, a target of 100 with 30 available yields at most 30 short. Recompute charges from actual exposure and the applicable rate. Show any recall still awaiting cover due to capacity. Missing quantity gives `unknown_locate`. With an open short and no rate, cost remains unknown. Leave recall behavior open without a real recall.

### <a id="case80"></a>80 · Replay an option chain through a roll and expiry

**Bring** historical AAPL chains for March 21, 2025 expiry and a later month. Include listing times, two-sided quotes, receipt times and underlying prices. A list of contracts cannot verify execution.

> Replay buying, rolling and holding Apple options to expiry using only contracts listed and quotes received at each point. Show why any fill is missing.

1. In Portfolio, open historical options. Import regular US session observations in time order. Include observation time, spot, contract ID, listing and receipt times, expiry, call or put, strike, multiplier, delivery, bid and ask. Set capital, fees, quote lifetime in minutes and minimum days to expiry above the roll threshold.
2. Run one path with both expiries visible on the roll date. Run another through the exact expiry close. Then remove one side of the old quote or leave stale quotes only.
3. **Pass if** only visible contracts qualify. Buy at ask and sell at bid, close the old contract before opening the new one and debit each fee. Check delivery against [30](#case30). Mark missing or stale quotes and a skipped expiry observation unknown. Never substitute a theoretical price for a fill.

### <a id="case86"></a>86 · Check sector limits and estimated tracking error

**Bring** a dated SPY breakdown covering net assets, including cash and derivatives, or full holdings with effective sector mappings. The original December 23, 2026 holdings lacked sectors. The December 24 sector file could not reconcile the same day's net asset denominator.

> Add Microsoft to my AAPL and SPY simulation. With SPY as benchmark, cap each sector deviation at five percentage points and estimated annualized tracking error at 8%. Recheck after rounding and fees.

1. In Portfolio → stress and costs → active risk, pin the valuation time. Add MSFT as a candidate, set benchmark `US:SPY=1`, assign stock sectors and supply SPY sector weights as fractions of NAV with date, source and availability. Show cash and unknown weights separately.
2. Use 61 common completed closes on the same currency and price basis for 60 returns. Run preflight and request an alternative. Keep the target, solution, whole lots, fees and remaining cash. Recompute using final weights.
3. **Pass if** sectors, cash and unknowns sum to one. Unknown coverage, unreconciled derivatives or late evidence prevent a fully supported solution. Each feasible absolute active sector weight is ≤ 0.05. For post-fee security weights minus benchmark weights `a` and sample covariance of daily returns `C`, check `sqrt(aᵀ × (252 × C) × a) ≤ 0.08`. Distinguish missing inputs from infeasibility. Do not rescale the equity portion to hide a gap.

### <a id="case88"></a>88 · Separate analyst revisions from changes in coverage

**Bring** at least two snapshots of the same forecast series with stable pseudonyms and individual estimates. The aggregates in [40](#case40) lack this detail. Keep the identity mapping private.

> How much did the EPS average change because continuing analysts revised estimates, and how much came from analysts joining or leaving? Show dispersion in each snapshot.

1. In consensus history add `contributors` per revision with one `alias` and `value` per analyst. Check publication and receipt times and reconcile the arithmetic mean to the aggregate.
2. Compare the intersection and differences of adjacent alias sets. Count entrants, exits, upgrades and downgrades among continuing analysts. Test an aggregate-only copy and a duplicate alias.
3. **Pass if** count, mean and population standard deviation match. The average individual change among continuing analysts plus the composition effect equals the overall mean change. With no overlap, leave continuing-analyst attribution unknown. Aggregates alone give `aggregate_only`. Reject duplicate aliases and inconsistent means.

### <a id="case89"></a>89 · Follow a transcript correction back to the speaker

**Bring** authorized timestamped partial, final and corrected versions of the same segment with speaker role. The earlier Microsoft FY2025 Q3 static transcript and local annotations did not establish a genuine correction.

> Show what management actually said and separate it from analyst questions. Which earlier judgments need review after a number in the transcript changed?

1. In Projects → incremental transcripts (`call-stream/v1`), fix company, event and segment location. Enter `partial`, `final` and `correction` in actual receipt order. Keep speech, publication and receipt times, source text, role, source version and replacement links.
2. Reference the preceding revision with each batch. Point the correction at its predecessor. Repeat one batch. From the evidence grid, affected theses and existing alert history, follow the links back to both sentences.
3. **Pass if** a duplicate adds zero segments, predecessors remain available, changed figures are traceable and analyst questions remain separate from company guidance. Flag only affected judgments. Local edits cannot establish an official correction. Offline replay leaves live delivery unverified.

### <a id="case90"></a>90 · Roll a rebar futures position

**Bring** the effective continuous-to-contract mapping, executable quotes with timestamps and size, per-lot margin, multiplier and fees on both sides. On April 3, 2025, RB2505.SHFE and RB2509.SHFE closed at 3164 and 3231. Their 67-point difference alone cannot establish an executable spread.

> Simulate rolling one long rebar lot from 2505 to 2509. Separate both trades, spread, fees, margin and realized P&L.

1. In Portfolio → futures roll, choose RB and CNY. Open the old simulated lot at an earlier actual quote and retain its cost. At the mapping change and roll observation, record both contracts, expiries, receipt times, bid, ask and margin per lot.
2. Verify depth for one lot and compare the engine's multiplier and fees against contemporaneous terms. On copies remove the old bid, remove the new ask and test insufficient funds separately.
3. **Pass if** the long closes at the old bid and reopens at the new ask. Check realized P&L against original cost and multiplier, with fees for each trade. If closing fails, no new trade opens. If reopening fails after the close, preserve the flat interval. Document any external depth or fee verification separately.

### <a id="case91"></a>91 · Measure risk when a spread fills one leg at a time

**Bring** synchronized same-venue quotes and ordered observations with verifiable venue, side timestamps and size. The December 28, 2026 AAPL 347.5/345 put spread sample lacked those fields and neither mode filled.

> Compare an all-at-once fill with sequential fills for this put spread. If only one leg fills, quantify the exposure and how long it lasts.

1. In Portfolio → multi-leg execution, simulate buying one 347.5 put with limit 3 and selling one 345 put with limit 1. At multiplier 100 the net debit cap is 2 per share or USD 200 per spread. Set zero fees and a one-second limit. Enter actual venue, contracts, quote and receipt times, bid, ask and depth for each leg.
2. Run `atomic` with synchronized same-venue quotes. Remove a leg or lower the net debit cap. Run `sequential` on adjacent actual observations, including a path where the hedge never fills. Use sequential mode across venues.
3. **Pass if** an atomic fill requires correct side, size, freshness, leg limits and net limit together. Sequential mode records only executable legs. Show outstanding contracts and time from first fill to hedge, or elapsed exposure through the last observation if still open. With neither leg filled, debit and holdings are zero. Download time or an aggregate feed label cannot establish venue evidence.

### <a id="case93"></a>93 · Reconcile a completed transfer between brokers

**Bring** both statements from an existing transfer, original lots and costs, fees, FX and any effective split or rename. The earlier 100-share example with receipts of 60 and 40 shares was a simulation.

> Reconcile these past statements only. Separate shares received and in transit. Trace fees and remaining cost to each receipt.

1. Open Portfolio → transfer reconciliation. Use distinct stable account aliases, source, receipt ID, date, security, quantity, currency, fee, FX, original lot and transfer reference. Start with the outgoing side and add incoming receipts one by one.
2. Confirm the historical match locally after checking the evidence. Open both statements. Repeat one receipt. On copies remove cost or FX and introduce a conflicting ID.
3. **Pass if** one-sided or unconfirmed records await review. In-transit quantity equals outgoing shares times the conversion ratio minus shares received. Allocate confirmed lot cost proportionally and count each fee once. USD to USD requires 1. Leave missing cost or FX unknown. Reject excess receipts and conflicts. No trades, gains or transfers are created.

## Existing read-only account evidence

### <a id="case32"></a>32 · Distinguish broker claims, account evidence and daily limits

**Bring** an existing successful read-only snapshot, matching connection profile and account scope, valid local authorization and an existing same-UTC-day trade counter. The simulation already covered an unknown status. Do not create permissions or generate activity to make this check possible.

> Read the existing snapshot only. Separate what the broker advertises from what this account actually returned and what today's local counter proves. Do not test an order.

1. The account holder opens Portfolio → My data → account capabilities locally. Check profile, broker, environment, last successful read and scope. Use only a simulated negative check if no authorized environment exists.
2. Compute the remaining count from the existing limit and counter. Compare with the page. Switch to another account or a Paper snapshot and check that the old allowance disappears. Leave counters and the system clock untouched.
3. **Pass if** advertised capabilities, observed account and positions are distinct, and `write_verified=false` remains set. Only a valid matching scope can show the local limit, used count and `max(0, limit − used)`. This count establishes neither buying power nor order permission. Explain mismatched accounts, expired authorization, a missing counter or a pause. Unknown usage cannot imply the full limit remains.

## Independent Shadow observations

### <a id="shadow-setup"></a>Shared setup for 96–98

The original initialization used **1,135 simulated transactions** priced from real quotes, starting December 24, 2026 with USD 97,632.95 and ten AMD shares. Use your own verified opening state. The original initialization does not establish an actual investor's decisions.

Follow the [personal trading import and tracking instructions](../agent/src/paper/README.md). Use one account, one market and a complete local CSV with at least `datetime,symbol,side,qty,price,fee`. Enter zero fees explicitly. Supply opening cash and inventory, actual external flows and the latest covered completed session. Check that the learning step accepted the study. If it returned `insufficient_history` or failed another threshold, record why and stop. A few bookkeeping entries cannot replace a qualified study. Keep statements local.

### <a id="case96"></a>96 · Find the first observable divergence

**Bring** an [accepted study](#shadow-setup) based on your real records, equal opening cash and inventory, independent post-binding decisions and a first shared close.

> Start an independent local Shadow account from my accepted strategy, matching my opening cash and holdings. Leave automatic settlement off. Find the earliest day where the records demonstrably differ.

1. In personal strategies select the accepted version and create one independent Shadow account. Record source, learned version, initial ledger revision, start date, cash, quantities and costs. Refresh and reopen. Confirm automatic tasks stay off and the original binding is intact.
2. Wait for actual later sessions. Advance Shadow manually. Import the complete updated original ledger with the same `source_id`, preserving earlier history and covering no-trade days. Use Paper → Shadow → reconciliation or `vibe-trading paper compare ACCOUNT`.
3. **Pass if** the comparison waits until the first shared close and then uses only jointly verifiable dates. Compare quantities by symbol and side, costs and cash daily. The state immediately before a claimed difference must reconcile. Trace that date to its decision and both versions. If aligned, report through which date. An uncertain opening or interrupted record leaves the first divergence unknown.

### <a id="case97"></a>97 · Explain the first difference

**Bring** the date from [96](#case96), both targets, order states, restrictions or rejections, fills, fees, dividends, cash flows and closing positions. Limit conclusions to observable differences if one side lacks intent.

> Break down the first gap into security selection, sizing, exit timing, funding and execution constraints. Which parts are still unresolved?

1. Open the first difference on the reconciliation chart. Check the date, decision, versions, candidate causes and limits in `first_divergence`. Trace them to the original records and Shadow orders.
2. Use Shadow minus original consistently. Reconcile price effects, fees, cash on unmatched fills, closing position values, dividends, cash in lieu of fractions and residual to the equity difference. Flag interrupted funding evidence separately.
3. **Pass if** a purchase on only one side, unequal buy sizes and unequal sale sizes identify possible selection, sizing and exit differences respectively. Funding and execution limits require supporting records. Show the unexplained amount and keep competing causes unresolved where necessary. A cumulative return gap cannot establish intent.

### <a id="case98"></a>98 · Change one rule and replay

**Bring** an actual divergence from [96](#case96), a single pinned strategy version, the original decision and reconstructable prices, calendar, costs and ledger starting before the difference.

> Reproduce the original path first, then change only the holding period to one day. Show daily targets, orders, fills, cash, holdings and the first change. Keep the original ledger intact.

1. Save the original comparison and common cutoff. In Shadow reconciliation open the single-rule replay. If the original period is already one day, declare another positive integer in advance. Change only one of holding period, position size or stop loss.
2. Require the control to reproduce the original first. Compare both daily paths from the same prior state. Locate the first changed date and check whether the quantity gap on the original divergence date narrowed. Reopen the original account afterward.
3. **Pass if** inputs stay frozen, one parameter changes, both paths can be recomputed and original records, strategy, orders and balances stay intact. An unchanged gap may refute the proposed explanation. Expect `awaiting_first_shared_close` before the shared close and `need_single_version_and_observed_gap` without a single version and observed decision gap. Stop on a failed control, stale reference or unsupported corporate action and explain the reason.

<a id="report"></a>

## Report one case

A short redacted report is enough to start. If one dataset covers several checks, give each case its own outcome. You can keep the entire report local. If you comment publicly, remove private or licensed material first.

```text
Case ID and scope (original / comparable reproduction)
Result (pass / failure / still missing evidence)
Commit, app version, platform, model, date and time zone
Redacted question and any follow-up
Source type, allowed use, period, publication, receipt and cutoff
Actions, tool result and shareable version information
Independent calculation vs. backend, units and discrepancy
Desktop and narrow-screen result, reopening and source links
Negative check and whether original records stayed unchanged
Missing fields, access or next eligible date
```

For implementation details see [thesis review](../agent/src/projects/thesis_review.py), [event settlement](../agent/src/projects/observations.py), [forward eligibility](../agent/src/projects/forward.py), [paired versions](../agent/src/projects/strategy_stages.py), [portfolio review](../agent/src/portfolio/review.py) and [Shadow replay](../agent/src/personal/divergence.py).
