---
name: risk-analysis
description: "Read-only TWAP, portfolio stress, rebalancing, options and income."
category: analysis
tools: [quantlib_call, portfolio_risk_xray, portfolio_summary]
---

组合归因、保护单和 TWAP 请先用 portfolio_summary 的只读组合复核。收到用户上传的组合归因或保护单 JSON 时直接用 portfolio_summary(review={"input_file":"uploads/name.json"})，不必分页抄数组、开账户或用普通 Paper 查项目账本。peer_view 是所选等权证券的行业分解，benchmark_gap 另列参照到实际基准的差额，realized_view 是历史主动收益回归，不能和行业贡献相加或当预测。For a saved Projects research basket, the project revision pins the isolated ledger. A paper_account list does not include it. For benchmark attribution use review={fields:"relative"} first. Pass relative.basket={idea,revision} with the full daily benchmark market_result and read the returned active return and ledger residual. Never substitute the last 30 rows for the full window. For a protected-order replay read review={fields:"simulation"}, then use the daily and finer receipts. Only use aggregate_detail=true when the user asks to derive a bar from intraday data.

If a tool fails, use the returned recovery instructions, its schema or this skill. Use project and report references for prior results. Keep shell calculations in this run. Never search the host or other sessions to debug a tool.

# Risk Measurement and Stress Testing

Use the relevant portfolio_summary review section: transfers for receipts, income for cash calendars, options for assignment, journal for FIFO and funds for ETF comparisons.

For TWAP, report buy progress from `bought` against `sum(schedule)`. Only `unfilled = 0` means all planned buys filled. A protective sell stops further buys. Count fills by `side`, and use `remaining = bought - sold` for the open position. A flat position can still have unfilled buys.

For an uploaded Portfolio review JSON containing simulation or saved basket relative, use portfolio_summary(review={input_file:"uploads/name.json"}) directly, without copying arrays, fetching new prices or creating accounts. For a protection replay first use the reported bar. Only when requested, pass aggregate_detail:true alongside input_file in review. Compare reported_bar and derived_bar, keep the volume gap, and report the trigger bar end separately from the simulated close fill. Mainland regular 5m bars end at 09:35–11:30 and 13:05–15:00. Preserve missing intervals as unknown.

For a local protection-order or TWAP comparison, fetch the requested complete daily and finer prices with get_market_data, max_rows=0, and preserve both receipts. Use portfolio_summary review.simulation for the actual protected single-order and sliced replay. Read review={fields:simulation} for the fields. Set simulation.market_result to the current daily _result_file.sha256, detail_result to the current finer _result_file.sha256 and detail_day to the coarse session being refined. Omit bars, source and detail when supplying those receipts. Keep symbol, currency, cash, quantity, slices, participation, take and stop from the user. Preserve the reported daily bar by default. Only if the user explicitly requests aggregation from the same fine feed, set simulation.aggregate_detail=true for that session with complete detail. Disclose that this is derived and preserve any discrepancy with reported OHLC and volume.

The replay compares the same protection rules and preserves the data's timestamp basis. Report returned triggers, fees, residual quantity and gaps. If coarse and fine OHLC or volume disagree, keep ambiguous_bar/incomplete_detail. When a protective exit stops later slices, preserve that result. Use the existing replay’s daily-close entries and the first two coarse bars for the default two-slice comparison, and state that schedule in the result. If the user specifies a different intraday schedule, check its supported order path before claiming an equivalent replay.

For a portfolio-page question about stress, rebalancing, costs, cash restrictions, candidate holdings or account limits, read the selected book and calculate through portfolio_summary. Start with review={"fields":"list"} when the required section is unclear, then request that section's current fields, such as review={"fields":"plan"}. Discovery is a separate read-only call. Fill the actual account and user terms, calculate, and verify the returned result. When the user asks to save or open a result, preserve the calculation receipt and selected account fingerprint.

Use the plan's own prices for trades and its shocks for the stress calculation. Do not move trading to shocked prices unless the user explicitly requests that timing. Obtain lot size and rounding from the candidate or account evidence. The ideal target, cash-only plan, limited-turnover plan and rounded feasible alternative can have different stress and residual deviation. Report each result under its returned plan name. A blocked or incomplete plan needs its reason and missing inputs.

Keep the returned alternative's constraint_basis. exposure_caps constrain direct plus ETF exposure, including the reported upper bound of missing disclosure. An unknown ETF weight is not zero. A conservative feasible result may hold more cash. Do not replace it with a hand-rounded table that omits the exposure constraint, or label that table engine verified. Preserve the requested soft target, the actual computed alternative and its residual gap separately. A direct-only draft is a different, unverified case until the product has calculated it under that explicit scope.

An optimizer result is a computed feasible draft for its stated objective. Do not call it the only feasible portfolio unless uniqueness was actually established; a different feasible portfolio can have a larger target gap.

An importable Portfolio input is the exact review object used for the successful calculation, with its returned snapshot_id when pinned. Save that object alone as JSON and put explanatory metadata in a separate report. Do not invent schema, starting_book, price_basis or singular candidate fields. Keep paper_marks and the plural candidates, including their source pins. Recalculate the saved object's actual content through portfolio_summary before claiming the file can reopen in Portfolio. Keep the same account and valuation basis; a changed fingerprint requires an explicit refresh.

To deploy at most a specified amount of existing cash without selling, set plan.new_cash to that cash budget and plan.no_sell=true. The budget includes fees and must already be captured in the account. Keep the user's turnover_limit separately, measured as gross buys plus sells divided by NAV. An actual additional deposit belongs in cash flows. Report the cash_only plan and its remaining deviation from the same calculation.

State each returned weight_basis in weight tables. A gross basis measures allocations against captured NAV and lists fees separately. Describe these as pre-fee allocation proportions. Actual post-fee weights and whole-share execution require the final revaluation or rounded-plan result.

For a stock and options portfolio use the review fields for options, joint and package as applicable. options_payoff gives a payoff study. To verify account cash, stock delivery, collateral, FX shocks and leg execution, calculate the corresponding portfolio review and inspect missing inputs. For 多腿成交 use portfolio_summary with review={fields:["package"]} to discover the inputs. Run review.package once per mode (atomic or sequential). net_limit is total dollars after multiplying leg prices by signed quantities and contract multipliers, excluding fees. Use marks with at inside the US session and quotes=[] if no reliable quotes were visible. Report status, fills, missing legs and unhedged intervals from each receipt. A daily paper_trade simulation cannot replay a package.

For real ETF holdings, keep disclosure time, public availability and uncovered exposure. A fund absent from the SEC N-PORT source needs an issuer disclosure or authorized local import. Keep its original identity and explain the source gap. Repeated symbol searches cannot establish missing fund holdings. Never put another ETF’s constituents into the selected fund’s actual exposure. A proxy can only be a separate, explicitly requested sensitivity.

For read-only transfers and income calendars, call portfolio_summary(review={...}) directly. Both sections work without any account, login, authorization change, order or Paper creation. Ask for missing receipt fields. Report a withdrawal shortfall as max(0, requested minus available), distinct from the signed balance.

For an existing local Paper account first send only review.paper_account using the selected ID. Reuse the same fields and put the paper-* fingerprint inside review.snapshot_id for follow-ups. Never send it as a top-level snapshot_id. If no verified close exists supply review.paper_marks with at, source, prices by symbol and rates in currency units per USD for the same instant. Keep manual marks labelled. Stop on changed balances and reload before continuing.

For a Paper book, never construct a snapshot identifier from the account ID. Start with review.paper_account and omit snapshot_id until the response returns its paper-* fingerprint. Read the fields for paper_marks when prices are missing. Set paper_marks.at to the current valuation instant, after account.created_at and the last fill. Record the historical price date in source. prices is a dictionary of symbol to numeric price, not a list of quote objects. Build plan targets and shocks from the returned book canonical IDs, such as US:AAPL, while paper_marks uses the holding symbol AAPL.US.

For Chinese delivery futures resolve each month with search_symbol first, e.g. RB2505.SHFE and RB2509.SHFE. Use the exact returned venue for get_market_data. A code identifies a contract only. Daily bars cannot establish the bid and ask at a roll.


For diversification, daily return correlation or portfolio volatility from tickers, call
`portfolio_risk_xray(symbols=["510300.SH","518880.SH"], start_date="2025-01-01", end_date="2025-12-31")`
directly with the requested dates and symbols. Omitted weights mean equal weights. Inspect return observations, exclusions, source and interval. Report signed correlation, not average absolute correlation. Stop when answered. No function search or duplicate bar fetch is needed.

For two closes, match currency, listing, date, session, unit and adjustment first. Round both independently at the same display precision before describing differences. USD 740.22998046875 and 740.23 both display as 740.23 at cents. Keep the raw observations and finer ticks available. A simulation fill and a closing mark are different observations.

## Transfer receipts without opening accounts

Use `portfolio_summary` with review.transfers. No Paper account, connection or account operation is needed. For example, after confirming both statements refer to the same transfer, use the following structure. Use the supplied terms only. If a fee is unavailable, request the missing field. A user scenario remains illustrative. Never label it broker verified.

```json
{"review":{"transfers":[{"reference":"T","lot":"L","lot_quantity":100,"lot_cost":20000,"confirmed":true,"destination":"B","origin":{"account":"A","receipt":"O1","day":"2026-12-21","source":"exercise","symbol":"AAPL.US","currency":"USD","quantity":100,"fee":0,"fx":1},"received":[{"account":"B","receipt":"I1","day":"2026-12-22","source":"exercise","symbol":"AAPL.US","currency":"USD","quantity":60,"fee":0,"fx":1}]}]}}
```

The example leaves 40 in transit and matches 12000 of cost. Append another verified receipt to received for completion. Repeating an identical receipt must not double the quantity. A transfer generates no sale or profit.

## Cash calendar and stress arithmetic

For a local 30-day example call the existing `portfolio_summary` with this review. Substitute the user's verified account alias, amounts, dates and receipts. Opening settled cash excludes these receipts. The payment is counted once. The remaining receivable is 40 and the withdrawal shortfall is 20. Use horizon 90 for a longer window.

```json
{"review":{"income":{
  "account":"account_1","settled_usd":0,"as_of":"2026-12-28","horizon":30,
  "events":[{"event":"d","kind":"dividend","source":"issuer","symbol":"DEMO.US","ex":"2026-12-24","pay":"2026-12-28","currency":"USD","status":"receivable","eligible":100,"unit_amount":1}],
  "receipts":[{"event":"d","source":"book","receipt":"payment","currency":"USD","amount":60,"fx":1,"at":"2026-12-28"}],
  "periods":[{"id":"withdraw","day":"2026-12-29","amount_usd":-80}]
}}}
```

For user-supplied or hypothetical cash terms, keep the stated assumptions. Do not start an external dividend lookup unless requested. If issuer evidence conflicts with a supplied payment date, report both sources and dates. Keep the stated scenario separate. Check ex-date, entitlement, declared payment date and broker credit date separately. Flag before_pay_date for reconciliation. A missing payment date stays unknown. Never invent a second event or change a date to silence a conflict.

For stress use the selected plan's own stress, delta, loss_reduction and loss_reduction_ratio in the portfolio review. Use the same returned values in prose and saved files. The ideal target is not the executed plan. Sum unrounded impacts in a common currency and round once at the end (784.919 becomes 784.92 USD). With two losses, reduction equals signed P&L after minus signed P&L before. Divide by the absolute original loss only when nonzero. For −17.66 to −16.25 the improvement is +1.41 or +7.98%. Never reverse that sign when exporting. Report any uncovered positions separately.

## Same-index funds and account capabilities

For two funds inspect portfolio_summary(review={"fields":"funds"}), then pass review.funds as two records. Keep annual fees in decimals, the same benchmark and matched total-return periods. Use periods=[] on both for a cost-only comparison. With one matched return, report tracking difference only. A last price cannot establish a spread.

Account capabilities are output under accounts for an existing review snapshot, including Paper. No accounts input or trade probe is needed. Inspect review.paper_marks for a dated scenario and pass it with the selected review.paper_account. Read declared, observed, reason and write_verified separately. An unverified limit is unknown.

## Pinned portfolio review

For a dated allocation set plan.active_risk with benchmark, source, as_of, weights, sectors, window, sector_cap and tracking_cap. Inspect missing inputs before interpreting a feasible alternative. Portfolio review also takes independent futures, package, transfers and income sections. Use dated bid and ask observations with explicit sizes for spread legs. Keep sequential exposure separate from atomic fills. Review expiration only on filled contracts. Verify a transfer from the original lot, both receipt IDs, currency, date, adjustment source and explicit confirmation. Keep partial transfers in transit. For a 30- or 90-day income calendar enter opening settled cash before the supplied receipts. Distinguish entitlement, payment and actual FX. Carry only post-snapshot flows into a new plan. Never submit an order, exercise or transfer.

For active risk, replace window with market_result from the current complete daily get_market_data JSON receipt. Fetch all portfolio and benchmark listings together on the same adjustment basis, with a prior close for the first return. The tool derives and preserves the common return window; do not copy hundreds of values. Its receipt and sector evidence must be available before the valuation timestamp, so refresh the selected book's marks after collecting them. This is an ex ante covariance estimate, not realized tracking error.

Benchmark weights describe the traded reference portfolio. For a SPY ETF benchmark, weights={US:SPY:1} is the actual reference, not a replacement stock basket. With AAPL/MSFT/SPY in the account, those three return series suffice for covariance; dated fractional ETF sector exposure handles industries separately. Do not invent a requirement for all 500 constituent return histories or claim an Agent record limit prevents this three-instrument calculation. A S&P index benchmark and SPY fund returns remain different reference choices.

An equity ETF needs sector_weights rather than one sector label: each listing has kind=equity_etf, as_of, available_at, source, fractional weights, cash and unknown. Equity stock kind=equity may use the same dated structure. Fractions are shares of instrument NAV, not automatically normalized shares of the equity sleeve. Keep cash and derivatives outside stock industries. An issuer's fund and index breakdown can differ and have different dates; missing NAV basis or residual coverage prevents sector optimization even if displayed sector percentages sum to 100. Preserve that gap rather than normalizing or setting unknown to zero.

For a new listing add candidates with a project revision pin, market-qualified symbol, quote currency, source, at, price, lot, account alias, eligible, settled_usd and minimum_fee_usd. Compare the ideal, rounded and fee-adjusted weights and inspect checks and residual exposure. Optional tree nodes use id, parent, share, listing and accounts. Use joint for verified leg overlays and flows for dated planned and actual cash. An equity selection requires run, report, start and end. Keep the chosen range narrow.

When the user asks for parent and child budgets, submit tree and verify returned hierarchy rows, account inheritance and leaf weights. Manually expanding percentages into plan.targets does not save an editable hierarchy. A multi-period cash plan needs a returned flows calculation, not only a file describing the arithmetic. Its legacy per-account/listing path cannot share the same account's settled cash between several separate schedules. Keep that restriction and report unsupported multi-listing plans instead of duplicating cash or calling a hand calculation the product result.

The account-level cash path uses one Schedule.listings array instead of listing; do not repeat the same account once per security. Planned deposits enter only the clearly labelled future projection at their scheduled date, while a dated receipt replaces that planned amount. The once path drafts on the first session after the snapshot; staged drafts use the cash-event dates. Schedule.sessions is the sale settlement lag, not the number of dates in the plan. For standard US listed equities from 2024-05-28 use the SEC T+1 basis (sessions=1), keeping exchange/bank holidays in the existing calendar; never guess 7 from a seven-day plan. Other lags are explicit assumptions, not verified market rules.

Call `portfolio_summary(review={"snapshot_id": ...})` for NAV coverage, excluded lots and read evidence. Keep basket weights separate. Use `review={"example": true}` for the input shape and replace synthetic assumptions with supplied records. Pin the same snapshot and pass `plan` with the user's targets, shocks and cost limits. Use `research.idea` with the selected revision or version to revisit the recorded rationale. State uncovered assets and unverified permissions. Do not infer an order from a target, retry an uncertain submission or issue a broker preview.

Use one review object and only the sections required for the question.

- Pass `disclosures` for dated, one-level equity ETF overlap. Use percentage points inside the disclosure. Other weights, shocks and returns are fractions. Request `close_check` only to verify a disputed close. Use `funds` for a matched total-return benchmark and period.
- For an independent raw Yahoo/Sina daily close check, close_check.sources uses [yfinance,sina]. The yfinance adapter restores Yahoo's split-adjusted historical share units before marking raw; the direct yahoo adapter's adjusted series is a different route. Preserve source_gaps and fallback flags. Both USD prices are rounded to cents for comparison while their original float values remain available; equal cents are not a one-cent disagreement.
- With `plan`, give `targets`, `shocks`, `turnover_limit` and `fee_bps`. New cash must already be in the snapshot. Compare each plan’s own stress and feasibility. For `budget`, pin each sleeve’s revision or dated binding. Check residual exposure and caps. Keep broker, Paper and backtest evidence separate.
- Save explicit research position recommendations through project_write research with target-review/v1, then pin that exact revision when combining them. A theme/v1 stock-pool revision may support two separately dated target recommendations; an ordinary note containing a percentage is not a formal target. Preserve validity, revocation, replacement and cooldown state before blending, and leave unused capital in cash when the selected inactive-target policy permits it.
- For 组合管理 → 执行对账 or the first deviation from a plan, use portfolio_summary with review={fields:["execution"]}, then calculate with review.execution. Align expected and actual on the same key and stage. Unknown timestamps, IDs or prices stay null. Save the successful review input itself for Portfolio import. A new paper_trade simulation cannot verify an existing execution.
- Use `execution` with matching versions and clocks, `imports` for enriched CSV, `history` for identity and raw actions, `journal` for lots and exits. A daily receipt with only trade_date leaves execution events' at null. Keep the date in the comparison key. Neither a scheduled close nor an order label establishes the observed fill time. Never invent an order ID or a pre-entry rule. Set `execution.use_import` only with a matched restart account and no existing actual fills. Supply measured depth for `tape`. Never manufacture depth from bars. `simulation` is local only.
- Use `options` only with verified delivery terms. `relative` requires period weights and returns for both sides. Factor and sector attribution are separate views. Never sum their contributions together.
- Review records may contain sensitive fields. Use anonymous stable identifiers and keep credentials out. Repeat identical inputs with `page_cursor` while `next_page_cursor` is present.

## Overview

Systematic risk-measurement methodology covering VaR/CVaR calculation, Monte Carlo simulation, stress-test design, and tail-risk analysis. It provides risk evaluation for backtest results and risk-control constraints for asset allocation.

The measures below are implemented once, with tests, in `src/quantlib/risk.py`. Call them; do not retype the formulas, because a hand-retyped VaR is where the sign convention silently flips.

Load the `quantlib-index` skill, then use `quantlib_call` with the indexed module `risk` function directly. Use `describe` only when the index lacks the needed signature. For Monte Carlo, call `monte_carlo_summary` with an explicit seed: it runs the simulation and returns statistics without sending an oversized path matrix through the tool boundary. For full-history observed VaR/ES, volatility and drawdown, `portfolio_risk_xray` fetches and computes the complete sample. Its long-only weights sum to 100%, so convert those asset-level results to NAV using the final position separately.

```python
from src.quantlib.risk import (
    historical_var, parametric_var, historical_cvar,
    max_drawdown_analysis, monte_carlo_gbm, analyze_mc_results, fit_gpd_tail,
)
```

### Sign convention

**A loss is a positive number**, uniformly, across every function in the module:

| Value | Reads as |
|------|------|
| `historical_var(...) == 0.028` | a 2.8% loss |
| `historical_cvar(...) == 0.042` | a 4.2% average loss in the tail |
| `max_drawdown_analysis(...)["max_drawdown"] == 0.325` | a 32.5% peak-to-trough decline |
| `analyze_mc_results(...)["var"] == 0.224` | a 22.4% loss |

Quantities that are *returns* rather than *losses* keep their natural sign and are named `*_return` (`mean_return`, `worst_5pct_return`, `best_5pct_return`), so a bad outcome there is negative. Report VaR to the user with the sign the user expects, but never re-derive it — flip it at the presentation layer only.

`cvar >= var` holds by construction whenever both come from the same sample at the same confidence level. If you ever compute a CVaR below its VaR, the tail mask is wrong.

This is *not* `cvar >= var >= 0`. The magnitudes are never clipped, so a sample whose tail contains no actual loss reports a **negative** loss — a gain. That is deliberate and informative; do not assert non-negativity on a VaR and do not clip it, or you destroy the distinction between "small loss" and "no loss at all".

## Risk Measurement Methods

### 1. VaR (Value at Risk)

**Definition**: the maximum expected loss over a given horizon at a specified confidence level.

#### Three Calculation Methods

| Method | Formula / Steps | Advantages | Disadvantages |
|------|----------|------|------|
| Historical simulation | Sort historical returns and take the quantile | No distribution assumption | Depends on historical samples |
| Parametric (normal) | `VaR = μ - z_α × σ` | Easy to compute | Assumes a normal distribution |
| Monte Carlo | Simulate N paths and take the quantile | Flexible | Computationally intensive |

#### Historical Simulation

Reads the loss straight off the sorted sample, so it inherits whatever fat tails the history actually had. `horizon` scales by the square-root-of-time rule, which is only valid under i.i.d. returns.

```python
historical_var(returns, confidence=0.95)              # 1-day 95% VaR
historical_var(returns, confidence=0.99, horizon=10)  # 10-day 99% VaR
```

The quantile is a *non-interpolating lower order statistic*: element `ceil((1 - confidence) * n) - 1` of the ascending-sorted returns, negated. The result is therefore always a return that was actually observed, never a blend of two neighbours.

#### Parametric (normal)

```python
parametric_var(returns, confidence=0.95)
```

Fits `mu` and the sample `sigma` (ddof=1) and returns `-(mu + z*sigma)` with `z = norm.ppf(1 - confidence)`. Needs at least 2 observations.

**Do not assume the parametric figure is the lower one.** The direction of the gap depends on the confidence level. A fat tail inflates the fitted `sigma`, which pushes the normal quantile *outward* at moderate confidence, where the empirical quantile is still sitting in the well-behaved body. Measured over 300 t(4) samples of 750 daily returns:

| Confidence | Parametric reads **above** historical |
|---|---|
| 90% | 100% of samples |
| 95% | 92.7% |
| 97.5% | 40.3% |
| 99% | 5.3% |

So the familiar "parametric understates risk" result only appears at 99% and deeper. At the 95% default it is normally the *higher* of the two, and that is not a sign your code is wrong. Quote both at 99% when the point is to expose the tail.

### 2. CVaR / ES (Conditional VaR / Expected Shortfall)

**Definition**: the average loss beyond the VaR threshold, more conservative than VaR.

```python
historical_cvar(returns, confidence=0.95)
historical_cvar(returns, confidence=0.99, horizon=10)
```

Averages the VaR order statistic together with everything worse than it (inclusive), which is the standard expected shortfall and is what makes `cvar >= var` structural rather than incidental.

**VaR vs CVaR comparison**:

| Metric | VaR(95%) | CVaR(95%) | Meaning |
|------|----------|-----------|------|
| Typical value | 2.1% | 3.4% | CVaR is usually 1.3-1.8x VaR |
| Subadditivity | Not satisfied | Satisfied | CVaR can be used for portfolio risk decomposition |
| Regulation | Basel II | Basel III | Regulatory trend is shifting toward CVaR |

### 3. Maximum Drawdown Analysis

```python
dd = max_drawdown_analysis(equity)   # equity = a strictly positive net-value Series
dd["max_drawdown"]        # 0.325 -> fell 32.5% below its running peak (POSITIVE)
dd["peak_date"], dd["trough_date"], dd["recovery_date"]
dd["recovered"]           # False when the series ends still underwater
```

Full return keys: `max_drawdown`, `peak_date`, `trough_date`, `recovery_date`, `recovered`, `peak_to_trough_periods`, `trough_to_recovery_periods`, `underwater_days`, `recovery_days`.

- Recovery means reaching the **peak** value again, not merely bouncing off the trough; `recovery_date` is None and `recovered` is False if it never happens. Revisiting the peak starts a new episode: its `peak_date` and underwater duration exclude an earlier, already recovered drawdown.
- `underwater_days` / `recovery_days` are calendar days and require a `DatetimeIndex`; on any other index they come back None and you should use the `*_periods` counts, which are always populated.
- Non-positive equity raises — a drawdown *ratio* is undefined at or below zero. Rebase a signed PnL series to a positive net value first.

### 4. Monte Carlo Simulation

#### Geometric Brownian Motion (GBM)

```python
paths = monte_carlo_gbm(
    s0=100.0, mu=0.10, sigma=0.20,   # mu/sigma are ANNUALISED
    n_steps=252, n_paths=10_000,
    seed=42,                          # keyword-only; required for a reproducible run
)
paths.shape        # (10000, 253) -- n_steps + 1 columns
paths[:, 0]        # exactly s0 on every path
```

**Always pass `seed`.** It is keyword-only so it cannot be supplied by accident, and leaving it None draws fresh OS entropy — the run is then unreproducible and the numbers in your report cannot be regenerated. Use `steps_per_year` if the step is not a 252-day trading day.

Column 0 is the starting price, so `paths[:, -1] / paths[:, 0] - 1` is the total return over the whole simulation. Terminal expectation is `s0 * exp(mu * n_steps / steps_per_year)`; the *median* sits lower, at `s0 * exp((mu - 0.5*sigma**2) * T)`, and that gap is the volatility drag, not a bug.

#### Simulation Result Analysis

```python
summary = analyze_mc_results(paths, confidence=0.95)
summary["var"], summary["cvar"]                 # positive loss magnitudes
summary["mean_return"], summary["prob_loss"]
summary["worst_5pct_return"], summary["best_5pct_return"]   # signed returns
```

`var` / `cvar` are computed with exactly the same order-statistic convention as `historical_var` / `historical_cvar`, so a simulated VaR and a historical VaR are directly comparable.

## Stress-Testing Framework

### Historical Scenario Stress Tests

| Scenario | Period | China A-share Drawdown | US Equity Drawdown | BTC Drawdown | 10Y Government Bonds |
|------|--------|---------|---------|---------|---------|
| 2008 financial crisis | 2008.01-2008.10 | -65% | -50% | N/A | yield ↓ 100bp |
| 2015 China equity crash | 2015.06-2015.08 | -45% | -10% | -20% | yield ↓ 50bp |
| 2018 trade war | 2018.01-2018.12 | -25% | -20% | -80% | yield ↓ 30bp |
| 2020 COVID shock | 2020.01-2020.03 | -15% | -35% | -50% | yield ↓ 80bp |
| 2022 hiking cycle | 2022.01-2022.10 | -20% | -25% | -65% | yield ↑ 200bp |

### Hypothetical Scenario Design

```python
STRESS_SCENARIOS = {
    'rate_shock_up_100bp': {
        'equity': -0.10,    # equities down 10%
        'bond_10y': -0.08,  # 10-year bonds down 8%
        'bond_2y': -0.02,   # short bonds down 2%
        'gold': +0.05,      # gold up 5%
        'btc': -0.15,       # BTC down 15%
    },
    'credit_crisis': {
        'equity': -0.25,
        'bond_10y': +0.05,  # government bonds act as a safe haven
        'credit_bond': -0.15,
        'gold': +0.10,
        'btc': -0.30,
    },
    'liquidity_dry_up': {
        'equity': -0.20,
        'bond_10y': -0.05,  # when liquidity is poor, everything falls
        'gold': -0.05,
        'btc': -0.40,
        'cash': 0.0,
    },
    'geopolitical_conflict': {
        'equity': -0.15,
        'bond_10y': +0.03,
        'gold': +0.15,
        'oil': +0.30,
        'btc': -0.20,
    },
}
```

### Stress-Test Implementation Steps

1. **Select a scenario**: either historical or hypothetical
2. **Apply shocks**: multiply scenario shocks by the current positions
3. **Compute portfolio loss**: `portfolio_loss = Σ(weight_i × shock_i × position_i)`
4. **Assess adequacy**: compare loss vs risk budget and whether stop-loss thresholds are triggered

## Tail-Risk Analysis (Extreme Value Theory, EVT)

### POT Method (Peaks Over Threshold)

```python
fit = fit_gpd_tail(returns, threshold_pct=5.0)   # keep the worst 5%
fit["shape_xi"]      # ξ>0 fat tail, ξ=0 exponential tail, ξ<0 bounded tail
fit["shape_stderr"]  # standard error of ξ -- quote ξ with it, never alone
fit["scale_sigma"]   # GPD scale parameter, not the mean excess loss
fit["sample_mean_excess"]  # observed mean loss beyond the threshold
fit["fitted_mean_excess"]  # fitted distribution mean; infinite when xi >= 1
fit["units"]         # explicit fraction units for each quantity
fit["tail_type"]     # "fat" | "exponential" | "bounded"
fit["threshold"], fit["n_exceedances"], fit["exceedance_rate"]
```

For comparisons of rates, use `quantlib_call` with module `units`, function
`compare_rates`, and an explicit `input_unit` (`decimal`, `percent`, or `bp`).
It returns the signed difference in decimals, percentage points and basis points.
Compare quantities on the same sign convention: VaR is a loss magnitude, while
the GPD threshold is a signed return. Use the unrounded tool values as operands.
The tool calculates a difference; it does not decide whether two metrics are comparable.

Exceedances are non-negative by construction (`threshold - return`, kept only where the return fell below the threshold), so the GPD location is pinned at zero. Letting `loc` float instead lets the optimiser absorb tail mass into a shifted origin and biases `shape_xi`.

**`tail_type` is decided against `shape_stderr`, not against exact zero.** A fitted `shape_xi` is a float and is never exactly `0.0`, so a bare `ξ > 0` test would call a genuinely exponential tail "fat" purely on the sign of estimation noise. `"fat"` therefore means `ξ > 2 × shape_stderr`, `"bounded"` means `ξ < -2 × shape_stderr`, and anything in between is `"exponential"` — indistinguishable from zero at this sample size. Measured over 200 refits, that 2σ band labels a truly exponential tail `"exponential"` 96.5% of the time while still catching `ξ = +0.40` and `ξ = -0.35` 100% of the time. A `shape_xi` of 0.03 with a `shape_stderr` of 0.02 is not evidence of a fat tail; get more exceedances before you call it one.

Threshold choice is the real judgement call: too high and there is nothing left to fit (fewer than 2 exceedances raises), too low and the EVT limit theorem no longer applies, so the fitted shape stops meaning anything. Check that `shape_xi` is stable across a few nearby `threshold_pct` values before quoting it.

### Tail-Risk Metrics

| Metric | Calculation | Meaning |
|------|------|------|
| Kurtosis | `returns.kurtosis()` | >3 indicates fat tails; China A-shares are often in the 4-8 range |
| Skewness | `returns.skew()` | <0 means left-skewed (large drops are more common than large rallies) |
| Tail ratio | worst 5% / best 5% | >1 means larger downside risk |
| Hill estimator | Tail index | `α<2` implies extremely fat tails |

## Analysis Framework

### Input Requirements

```
Required:
- Return series (daily or higher frequency) or net-value series
- Portfolio weights (if it is a portfolio)

Optional:
- Benchmark returns (for relative risk analysis)
- Risk budget / constraint settings
```

### Analysis Steps

1. **Data preprocessing**: compute returns, check missing values, and handle outliers
2. **Descriptive statistics**: mean / volatility / skewness / kurtosis / maximum drawdown
3. **VaR/CVaR calculation**: compare three methods at both 95% and 99% confidence levels
4. **Monte Carlo simulation**: 10,000 paths, output distribution statistics and VaR
5. **Stress testing**: at least 3 historical scenarios + 2 hypothetical scenarios
6. **Tail analysis**: fit GPD and determine tail type
7. **Risk-control recommendations**: provide concrete recommendations based on the results

## Output Format

Note the sign flip: the module returns losses as positive numbers, while the report below prints them the way a reader expects to see them (`max_drawdown 0.325` → `-32.5%`). Flip once, here at the presentation layer, and never inside a calculation.

```markdown
## Risk Analysis Report

### Core Risk Metrics
| Metric | Value |
|------|-----|
| Daily volatility | 1.85% |
| Annualized volatility | 29.3% |
| Maximum drawdown | -32.5% (2024.09.15 → 2024.11.20) |
| VaR(95%, 1D) | -2.8% |
| CVaR(95%, 1D) | -4.2% |
| Skewness | -0.45 |
| Kurtosis | 5.2 (fat tail) |

### Stress-Test Results
| Scenario | Portfolio Loss | Stop Triggered |
|------|---------|----------|
| 2020 COVID replay | -18.5% | No |
| Rates +100bp | -12.3% | No |
| Liquidity dry-up | -28.7% | Yes |

### Monte Carlo Simulation (252 days, 10000 paths)
| Statistic | Value |
|------|-----|
| Expected return | +8.2% |
| Loss probability | 35% |
| Worst 5% scenario | -22.4% |

### Risk-Control Recommendations
1. Recommend setting a portfolio stop-loss at -15%
2. Tail risk is elevated; consider allocating 5% to gold as a hedge
3. Correlations rise in stressed markets, so diversification benefits will be discounted
```

## Notes

1. **VaR is not the maximum loss**: VaR only says "with 95% probability, losses will not exceed X"; the remaining 5% can be far worse
2. **Normality assumption is dangerous**: financial returns are almost always fat-tailed, so parametric VaR underestimates risk **deep in the tail (99% and beyond)**. At 90–95% it usually reads *higher* than the historical figure, because the fat tail inflates the fitted sigma — see the table under "Parametric (normal)". Never cite a 95% parametric VaR as evidence that the normal fit is conservative
3. **History does not equal the future**: historical simulation fails when structural breaks occur (for example, the first negative oil price)
4. **Correlation is unstable**: correlation matrices observed in normal markets can collapse in crises (correlations trend toward 1)
5. **Monte Carlo seed**: always pass `seed=` to `monte_carlo_gbm` and quote it in the report, so the numbers can be regenerated; use at least 10,000 paths for stability
6. **Holding-period scaling**: the square-root-of-time rule only applies under i.i.d. returns; it becomes inaccurate under autocorrelation
7. **Risk in backtests**: `metrics.csv` already includes `max_drawdown` and `sharpe`; this skill provides deeper analysis
8. **Sign discipline**: every measure here returns a loss as a positive number. Do not re-derive a measure inline to "get the sign you want" — call the function and flip once when printing
