# Research Lab

See [Research revisions and strategy evidence](research-2026-12-26.md) for filing, forecast, factor and Paper workflows with runnable offline examples.

Open **Analysis → Research Lab** (`/research-lab`). The Web UI, CLI, authenticated
REST API and Agent/MCP `research_lab` tool execute the same persisted jobs.
For this checkout, activate the project environment with `source .venv/bin/activate`,
or invoke `./.venv/bin/vibe-trading` directly. An old console script in another
Python environment uses that environment’s dependencies.

A project link carries the original backtest card digest. The catalog, job submission and the frozen study inputs must agree. For costs, walk-forward or a single replay, use `--source-card-sha256 DIGEST` on the CLI or `source_card_sha256` in the API or tool request. Use the project's **run** digest here. A completed study has its own `report_sha256` for reopening that result. Personal ledger reports offer their own holding-period checks and omit the Lab shortcut because they do not export the required OHLCV snapshot.

Costs and parameter studies reuse a completed backtest's exported inputs and
strategy. Saved fundamental and event columns are replayed without refreshing
them. No model, live broker or price-provider call is part of a study.

A study records no chat session. When its source run is linked to a
[research project](research.md#research-projects), the finished study is linked
to the same projects, and the report and Run Detail show which projects those
are (`GET /api/projects/linked?study_id=...`). Studies of unlinked runs still
launch here. Use **Link to project** on the completed study to file it later. You can create a project here without leaving the study. Choose **Save** after creation to attach the displayed report version.
The project’s **Research evidence** section reopens the saved study. Opening
a report in Lab keeps the exact run selection. If its inputs are missing,
choose a source explicitly before starting a new experiment.

The backtest, Lab and Paper treat `local:` as a case-insensitive data routing prefix. For example, the signal engine receives `AAPL.US` for both `local:AAPL.US` and `LOCAL:AAPL.US`. The saved configuration keeps its original spelling. Attaching the strategy to Paper uses Paper's own price feed for subsequent sessions.

New jobs pin the submitted action, parameters and source run card when present. A queued job without its submission record fails before calculation or any Paper ledger update. Submit a fresh job to continue. Each new JSON report also stores `request_sha256`. When reading the report, Lab checks the action and parameters against that digest even if the job's own digest has been replaced. If the card changes before or during execution, the job fails and you can start a fresh study. New cost and walk-forward reports also record the source card digest in the archived JSON. A completed report retains its original parameters and result. Projects check the current source against that record before offering a link. Replacing a report or editing its parameters invalidates the link. After a worker interruption, recovery checks the report against the digest saved before the worker wrote the file. If the digest is missing, the job fails without linking the file to a project. Start a fresh study to reproduce the result. For older studies, a new explicit link records the inputs visible at link time. It cannot establish their identity at the original submission.

Keep JSON field names unique within each object. Lab, Projects, Reports and
Paper reject ambiguous evidence, including a repeated strategy parameter
inside a nested object. A matching file checksum cannot resolve which value
was intended. Restore the original configuration and report, or repeat the
backtest and link the new result.

The project shows how many files it checked for each record. A backtest checks
the files listed in its run card. A card without a manifest can only establish
the report identity. A study checks its frozen inputs and, for new cost and
walk-forward studies, each trial's card, outputs and visible price history.
Lab records the input manifest digest before the first scenario or fold
and checks it again before launching each trial. A duplicate artifact path
in the source card or a redirected input stops the study. Restore the
original files or start from a fresh backtest. Each trial stores its own
copy of the price window, even when that window spans the entire sample.
Editing one trial cannot overwrite the source snapshot through a shared
hard link. Allow disk space for one copy per full-window trial.

Before scoring a trial, Lab checks the engine's strategy digest against
the frozen parent strategy and the configuration digest against the exact
settings submitted for that trial. It checks the equity and metrics bytes
against the same card before using them to rank candidates. New reports
retain each submitted configuration digest for later project reviews.
Earlier reports can verify the configuration recorded by the engine but
cannot independently establish which settings Lab submitted.
Walk-forward checks also cover the sealed plan, selections and OOS equity.
Older studies can verify only the files with recorded digests. The count
covers the record itself and excludes its separately listed source run.

When a source file changes, the project disables dependent study and Paper
links. Idea details hide the affected metrics. Rebuilding evidence by idea
checks the linked backtests and excludes study directories. Restore the
original bytes or run a new backtest and link its report. These checks
establish file consistency, not trading performance or account authorization.

For a project review, use `research_lab(action="show", request={"job_id": study_id, "report_sha256": report_sha256})` with the values from an available project record. This checks the linked digest and the study files before returning results. A legacy report without an original digest has `report_hash_origin="read_time"` when its saved report matches its result. The read leaves the original record untouched. Large tool replies retain the report digest and summarize scenario returns or the separate holdout and out-of-sample returns.

Walk-forward jobs record the SHA-256 of the out-of-sample equity CSV. Downloads use the verified bytes. A changed CSV or a legacy CSV without a digest requires a new run. The JSON summary and fold table remain independently readable.

## From Alpha Zoo to a saved cash portfolio

Select one or more factors in **Alpha Zoo**, open **Build a strategy**, and
enter the universe, dates, sizing and trading assumptions. The same JSON goes
to authenticated `POST /alpha/strategy`, the CLI, or the `alpha_strategy`
argument of the Agent and MCP `backtest` tool.

```bash
vibe-trading alpha strategy --spec '{"alpha_ids":["alpha101_012","alpha101_101"],"codes":["AAPL.US","MSFT.US","GOOG.US","NVDA.US","AMZN.US","META.US"],"start_date":"2022-01-03","end_date":"2025-12-31","top_n":2,"rebalance":"weekly","adv_window":20,"max_participation":0.05,"slippage_bps":5,"impact_coefficient":0.01}'
```

The request creates a new run. Use `source=local` for the local data bridge.
Select a single daily cash market (US, mainland Chinese or Hong Kong equities)
with aligned OHLCV histories. List ETF codes in `etfs` and provide all Hong
Kong board lots in `hk_lot_sizes`, keyed by canonical codes such as `00700.HK`.
For US and Hong Kong stocks, choose `source=paper_raw` to load the same
native Yahoo share units and gross distributions as Paper. The run freezes
the OHLCV and ex-date terms. Supply `source=local` with **unadjusted** bars
and `actions` for your own event history. Applying splits to adjusted bars
double counts them. Other sources can differ from raw Paper prices.

For an independent check, pass `action_reference` with `local` or `paper_raw`.
Supply a separate source name in `source`, its manifest digest in
`source_sha256`, the complete `codes`, ISO `start` and `end` covering the
requested window, and `actions` in the same native units. Include every
split and gross dividend, including those on securities never held. Omit
delistings from this reference. An empty actions list declares zero events.
The run rejects missing, extra or conflicting events. A verified payment
date fills a missing date only after the event amounts match. The frozen
strategy pins the reference and Paper checks effective events independently
against its ledger. Verify the source and its coverage before supplying it.
The digest pins the declaration but cannot establish vendor independence.

Daily Python backtests evaluate each decision on the history available
through that close. Execution remains at the next open. Recomputing each
prefix can take quadratic time. Use deterministic strategies that depend only
on supplied inputs. External files and randomness can still break parity.

The default universe is fixed. To model historical membership, include the
union of all symbols in `codes` and provide complete, ordered snapshots.
The first snapshot must cover the start date. Each must have been known by
its effective day. These dates are declarations supplied by the researcher.
For example, the following fields can be included in a local strategy.

```json
{
  "membership": [
    {"day":"2024-04-01","known_on":"2024-03-28","members":["AAPL.US","MSFT.US"]},
    {"day":"2024-05-01","known_on":"2024-04-26","members":["AAPL.US","MSFT.US","NVDA.US"]}
  ],
  "actions": [
    {"symbol":"MSFT.US","day":"2024-05-15","cash":"0.75"},
    {"symbol":"NVDA.US","day":"2024-06-10","ratio":"10"},
    {"symbol":"NVDA.US","day":"2024-06-11","cash":"0.01","pay_date":"2024-06-28"}
  ]
}
```

Inactive names are masked before cross-sectional calculations. Signals use
only effective events through the decision close. Opening capacity expresses
prior volume in the current share units, including that morning's split.
Daily Alpha and Python stock backtests check each supported exchange calendar
(US, mainland China and Hong Kong) over the requested history, including
warm-up. A session missing from every symbol on an exchange fails the run.
Reload the missing history before retrying. Ordinary Python signals see only
completed bar prefixes at every frequency. The next bar executes the target.
For aligned, finite float64 bars the runner recognizes simple per-symbol
comparisons of an OHLCV column and its rolling, expanding or prefix mean.
It evaluates those with pandas windows, rechecking close numerical ties
against the original prefix mean. A simple loop over aligned symbols can
also use trailing rolling and exponentially weighted means with elementwise
comparisons and arithmetic. Centered windows and future shifts never qualify.
Other Python strategies run twice per prefix. Long minute histories can
therefore be expensive.

For ordinary Python and options strategies the runner starts each prefix
with a fresh strategy module, class and constructor arguments. Use the last
completed bar for time and a locally seeded generator for randomness. The
runner and Paper reject direct clock calls and unseeded draws. Avoid
`pd.Timestamp("09:30")`, which supplies the computer's current date. Use the
session date from history or parse a time with an explicit `%H:%M` format.
Both execution paths also
check the Python and NumPy global random states around decisions, including
indirect draws by libraries. Avoid using a source file path as a strategy
input. Check default arguments for a missing seed or an implicit current date.
Use scoped options such as `np.errstate` instead
of changing process-wide numerical settings. Each decision gets a fresh
decimal context, NumPy error and display defaults, and a private copy of
nested Python values in history columns. Explicit null seeds passed through
direct calls to module helpers, instance methods and inline lambdas are
checked too. The checks cover literal Series positions accessed with
`iat` or `iloc`. Dynamic dispatch can still hide implicit inputs.
Direct writes to pandas options or shared decimal templates are rejected.
The replay checks follow constant tuple and dictionary lookups and computed
attribute names. The runtime digest includes the runner, so rebind an old
custom strategy after regenerating its evidence when the digest changes. A scoped
Python audit hook catches file reads such as a dynamically supplied CSV during
a decision. Supply data through the versioned history. The runner compares
two fresh module instances with private inputs, including option instructions.
Bound Paper accounts compare decisions from two separate child processes
for custom strategies. Each child starts in a fresh directory with the same
frozen source and input bytes. A repeated JSON field in either decision
invalidates the result. When a Paper request has a deadline, interpreter
discovery, sandbox checks and both decisions share it. On timeout, check
the strategy runtime and retry. Paper discards the unverified decision.
For multiday `strategy_path` simulations, the child
rebuilds the strategy twice each day and passes the prior account state.
Keep persistent positions in the ledger. Module variables reset each day. A difference stops the decision with `non_reproducible_strategy`.
Backtest and Paper child processes use UTC, a common hash seed and the same
numerical thread limits. Exchange timestamps retain their explicit zones.
Each pinned Paper worker verifies its own runtime before loading strategy
code. Policy 3 retains the CPU architecture and execution code checks.
It also records `dependency_sha256` for resolved Python sources, bundled
native libraries and time zone package data. A local change can invalidate
a binding even if the installed distribution version stays the same.
Rerun and rebind strategies pinned to an older policy.
Python cash strategies receive the same five columns as Paper in open,
high, low, close, volume order. Vendor-specific columns are excluded.

New ordinary Python run cards include the runtime policy, Python, platform,
NumPy, pandas and SciPy versions, date handling and optional pandas backends.
QuantLib time series imports also pin statsmodels, arch, patsy, formulaic
and packaging. Strategies importing project math also pin
the source tree of `src.quantlib`. Factor imports pin both factor and math
sources. The ML example pins scikit-learn, joblib, Narwhals and threadpoolctl versions.
Paper accepts explicit imports of its three classifiers and StandardScaler.
Pass a fixed random_state for estimators and distribution draws. Avoid wall
clock literals and process identities. These checks cover known patterns.
Paper binding and Research Lab reject a
changed runtime. Restore those versions or run the backtest and bind again.
Older cards without this record remain unpinned. Repeated decisions can
coincide by chance. Native extensions, hidden imported state, and changes
in the host environment can still affect arbitrary Python.

### Use the Paper ledger for a Python stock strategy

To compare fills as well as signals, add the existing `cash_execution`
policy to the daily run's config. For example, use the following fields
with a `SignalEngine.generate` that returns one series per symbol.

```json
{
  "codes": ["MSFT.US", "AAPL.US"],
  "source": "local",
  "start_date": "2024-04-01",
  "end_date": "2024-04-30",
  "initial_cash": 100000,
  "engine": "daily",
  "interval": "1D",
  "warmup_bars": 5,
  "position_adjustment": "rebalance",
  "commission_min": 1,
  "commission_per_share": 0.005,
  "cash_execution": {
    "rebalance": "daily",
    "adv_window": 5,
    "slippage_bps": 5,
    "max_participation": 0.05,
    "impact_coefficient": 0.001
  }
}
```

Use aligned raw OHLCV from one supported Paper equity market with its
canonical symbols, dated `corporate_actions` and, when available, an
independent `action_reference`. Supply board lots for Hong Kong. The
warmup must cover the volume window. The cash ledger uses the engine fee
schedule, long-only whole shares or market lots, opening prices, prior
volume, dividend receivables and a final mark without a forced sale.
Choose the same starting cash and first eligible session when verifying a
fresh Paper account. Compare `execution.jsonl` and `account.csv` with its
actual fills and balances. Without this policy, ordinary vectorized runs
retain their own sizing, costs and terminal sale conventions. Matching
their signals alone does not establish identical fills or equity.

On US-only daily runs both paths accept top-level `commission_per_share`,
`commission_min` and sell-side `sec_fee_rate` (zero by default). The vector
engine supports fractional shares and sizes against slipped prices. A Python
cash run sizes whole shares at the open, applies volume limits and fits orders
to the cash available after each rounded fill. Its `slippage_bps` must agree
with the market setting if both are present (5 bps equals `slippage_us=0.0005`).
Use cash execution for explicit splits and dividends.

Walk-forward trials require enough actual sessions before each evaluation
date for the volume window. A saved Python cash account can also supply US
minute sizing, consolidation and shared cash. Minute sizing and shared cash
recompute weights from completed history and verify them
against saved targets. Minute fees, ticks and observed prices come from the
minute experiment. Check quantity, fill price and fees separately.

A bound Paper strategy checks each pinned split and dividend against the local
action ledger once effective. For `corporate_action_mismatch`, reconcile the
native bars and event amounts before resuming. A price alone cannot confirm
that all events were reported. Regenerate and validate pinned Alpha runs
when the execution implementation changes.
A cash dividend enters NAV as a receivable at the ex-date open. Add a verified
`pay_date` (YYYY-MM-DD) to the action to release it at the first local session
open on or after payment. Without that date it stays in
`fx.dividend_receivable_base` and cannot fund purchases, even after sale.
Fractional shares are paid at the close.
A retirement requires `delist=true` and explicit local `cash` per old share,
including zero for a write-off. It removes the position at that session's open
and blocks later orders. Removal from an index alone implies no cash payment.
`actions.jsonl` records applied entitlements, separately from market fills.
Use the ledger for total account performance as the trade list excludes
cash distributions. The benchmark and IC labels use total-return prices.
No historical index provider, withholding tax or pay-date inference is assumed.

Both ledgers use the engine schedule in `agent/src/paper/fees.yaml`.
The default US schedule has zero commission and zero SEC fee. A multiplier
on zero leaves it unchanged. To test positive fees, supply a market-specific
`fees` object, for example `{"commission_per_share":0.005,"commission_min":1}`
for a hypothetical USD schedule. Slippage and impact are separate.

The strategy standardizes factors across the universe. Choose `method=equal`,
`explicit` with a signed `weights` mapping, or `ic` / `icir` with a trailing
`window` of realized one-session IC observations. Scores require all selected
observations. Ties follow canonical symbol order. Each selected name receives
1 / `top_n` of cash equity before lot, volume and funding constraints.
Daily, weekly and monthly rebalancing uses the prior close's selection at the
next scheduled open. The previous `adv_window` daily share volumes determine
the cap. This estimates capacity without observing the opening auction.
A settled stock bar reporting zero volume cannot support a simulated fill.
Positive session volume does not determine the opening order quantity.
The unfilled quantity expires. A later rebalance computes a fresh target.

Run Detail shows the fill ratio by shares, fees and total adverse slippage.
The latter includes linear impact already in fill prices. In the run artifacts,
follow `scores.csv`, `factor_weights.csv`, `target_positions.csv`,
`execution.jsonl` and `account.csv`. Factor coverage, pairwise rank correlations
for multiple factors and available IC diagnostics describe the research sample.
For strict benchmarks with a training cutoff, use `top_by_training_t` in the
CLI JSON. The usual IR ranking includes the full sample.

Use the run ID and report digest to open **Research Lab**, link the report to
a project, or explicitly start a new Paper account. Supplying an existing
strategy or factor `idea_id` also records the backtest on that idea. Check
`bench_record.status` if supplied. Starting Paper uses the pinned strategy
with new observations. It does not transfer historical positions or returns.

```bash
vibe-trading research-lab costs RUN_ID --source-card-sha256 DIGEST \
  --initial-cash 100000 1000000 --fee-multipliers 1 --slippage-bps 0 10 --json
vibe-trading research-lab walk-forward RUN_ID --source-card-sha256 DIGEST \
  --parameter top_n=1,2 --train-bars 252 --test-bars 63 --holdout-bars 63 --json
```

For a baseline with unchanged cash, fees and slippage, `replay` compares the
account, execution and target files against the original manifest hashes.
Alpha portfolios also check the factor scores and weights.
A changed factor implementation or execution dependency requires a fresh run.
Costs and break-even intervals are measured separately for each cash level.

### Independent accounts in one reporting currency

Use the cost study's **Independent accounts** section, the `reporting` request
field, or CLI `--reporting` with JSON of this shape. Replace the placeholders
and provide enough dated quotes for the accounts' common history.

```json
{
  "base": "USD",
  "accounts": [{"run_id":"OTHER_RUN_ID","report_sha256":"OTHER_DIGEST"}],
  "rates": {"2025-01-02":{"HKD":7.8,"CNY":7.0}}
}
```

Values are currency units per USD. Only the primary account changes across
scenarios. Each trial's `consolidated.csv` records values at 23:59:59 UTC,
using Paper's latest common quote through two days earlier, with a seven-day
lookback from that cutoff. Missing or stale quotes fail the study. The return
is measured from the first overlapping close to the last. Local P&L is
translated at the new rate and FX P&L revalues the opening balance.

For cost studies and shared Paper, Lab and Projects check the primary run
and every comparison account. Lab checks the account order against the
saved report and counts each source card and its listed files once per
account in `source_check`. Run `vibe-trading research-lab show JOB_ID` to
inspect the result. If a comparison file changes while a job is queued,
the job fails before running trials. For a completed job, the original
report remains available by digest. Restore the exact source files or
run a new study before linking it to a project.

Choose **Consolidated CSV** beside a scenario to download its original
time series. Independent accounts include NAV, local P&L and FX P&L.
Shared cash exports include settlement events, fills and FX costs.
Scenario numbers follow report order starting at 1. Use 1 for shared Paper.
The export requires the saved report digest and rechecks both the source
accounts and the study files. A failed check leaves the historical JSON
readable but prevents CSV export.

```sh
vibe-trading research-lab show JOB_ID --report-sha256 DIGEST --accounts-csv 2 > scenario-2.csv
```

The same series is available from
`GET /api/research-lab/jobs/JOB_ID/report?format=consolidated_csv&scenario=2&report_sha256=DIGEST`.
For an Agent review use
`research_lab(action="show", request={"job_id":"JOB_ID","report_sha256":"DIGEST","accounts_csv":2})`.
The tool returns columns, complete rows and the CSV digest. When the
response includes `next_offset`, pass that value as `offset` for the next page.

By default the account balances stay separate. To replay them against one
settled balance, add the following example policy inside `reporting`.

```json
{
  "shared_cash": {
    "allocations": [0.5, 0.5],
    "fx_spread_bps": 5,
    "settlement_sessions": {
      "us": {"2024-04-01": 2, "2024-05-28": 1},
      "hk": {"2024-04-01": 2}
    }
  }
}
```

The primary scenario's initial cash is the entire starting capital in the
reporting currency. Supply one positive weight per portfolio in request
order, primary first, totaling one. Use at most one portfolio per market.
Sessions run in UTC order from each portfolio's first decision through
the common end. Supply a dated lag schedule for every market. A positive
lag reserves sale proceeds until the corresponding local trading day's open.
After opening corporate actions, the active market's holdings are revalued
at its opening prices. Other markets retain their latest known marks.
Allocations include pending proceeds and receivables in equity, while the
Paper ledger limits purchases to settled funds. Cash flows convert at the latest eligible common USD cross
with the selected adverse spread and minor-unit rounding. `consolidated.csv`
records available cash, pending amounts, releases, FX costs and fills.
The summary breaks out the dividend portion of `unsettled` as
`dividend_receivable_base`. Its `undated_dividend_base` and
`undated_dividend_count` identify payments still missing a verified date.
`pending_sales_base` is the sale-proceeds portion of `unsettled`. The two
portions reconcile to the unsettled balance before rounding. The displayed
amounts can differ from the total by one cent after independent rounding. These
amounts are already included in NAV. Each exported event also carries the
frozen `quote_date` and `units_per_usd` used for its conversion. The rate is
expressed in native currency units per USD and is kept as a decimal string so
replays do not depend on binary floating-point rounding. Older journals retain
the original entries and quote dates. Their exports leave the new sale,
dividend and exchange-rate columns blank.

### Continuing a funded Paper portfolio

In the cost study, select the primary daily Alpha run, choose the reporting
currency and the additional market accounts, and enter the shared cash policy.
Choose **Prepare shared Paper account** to review a JSON request under
**Execution replay**. Running it creates or advances a local simulation. The
same request works with the CLI, tool, MCP and API described below. For example,
save the complete reporting object above, including shared_cash, as reporting.json.
Use the original US and HK run IDs and SHA-256 values.

```sh
jq -n --arg run "$US_RUN" --arg pin "$US_SHA256" --slurpfile policy reporting.json \
  '{paper_id:"rotation-01",through:"2024-07-31",run_dir:$run,source_card_sha256:$pin,reporting:$policy[0],fetch_fx:true}' > paper.json
vibe-trading research-lab execution paper.json --json
```

Keep the lowercase `paper_id` and the pinned sources and funding terms. Move
`through` to the last fully published session to continue. The date is inclusive
in each market. Submit the request again after a restart. A repeated cutoff
does not trade twice. Use a new ID to change parameters or restart from cash.
No background schedule is installed. Calls use the local Paper ledger only.

For each opening in the original runs, shared Paper recomputes the verified
Alpha recipe from the history available before that session. It checks every
weight against the sealed targets before trading. A mismatch stops the advance.
New ledgers store targets only as their sessions are processed. Beyond the
original runs, Paper retrieves native history, including the market probe,
and computes new targets with the pinned strategy in its sandbox.
`fetch_fx` opts in to the Paper rate loader. Otherwise supply dated quotes in
`reporting.rates`. Stale quotes, missing prices, changes to sealed quotes or
a rewind fail the advance. Each restart checks the stored digest over the
ledger, target versions, fees, account state and journal before advancing.
Keep older unsealed ledgers for inspection and replay with a fresh ID and
current strategy pins. The digest detects accidental changes to local state.
Fills, portfolio state, pending proceeds and the settlement cursor commit in
one SQLite transaction under the runtime’s `paper/funded` directory. Each job
archives its own cumulative `consolidated.csv`. It can be reviewed after the
account advances. A historical catch-up uses simulated timestamps.

For inactive or delisted names the decision grid continues with the portfolio.
The target carried into the effective session was decided the prior day.
Retirement blocks execution at the open. The following target is zero. Explicit
delisting cash is credited on the supplied effective session. For a merger this
models the entitlement and does not certify a particular broker’s payout date.

### Minute bars, book depth and exchange-traded contracts

Install the optional simulator with Python 3.12–3.14 and
`pip install -e '.[execution]'`. Open **Execution replay** in Research Lab or
run `vibe-trading research-lab execution tape.json --json`. The same request
uses `action="execution"` in the research_lab tool, MCP and the authenticated
`POST /api/research-lab/jobs` envelope. A minimal USD example follows.

```json
{
  "symbol": "XYZ", "kind": "equity", "tick": 0.01,
  "initial_cash": 10000, "fee_per_unit": 0.01,
  "participation": 0.05, "slippage_bps": 2, "impact": 0.02,
  "observations": [
    {"at":"1733153400000000000","open":95,"prior_volume":3500,
     "decided_at":"1733153340000000000","target":20},
    {"at":"1733153460000000000","open":96,"prior_volume":3000,
     "decided_at":"1733153400000000000","target":0}
  ]
}
```

Use strictly ascending Unix nanosecond strings. A signed target is the
desired quantity after execution. Unfilled IOC quantities expire.
Bar simulation requires prior completed volume and rounds buys up and sells
down to the tick after slippage and impact. A known zero volume leaves the
order unfilled. Missing volume is an error. For buys the cash check reserves the full quantity at the
last required level plus fees. Fills settle at their individual prices. A refusal appears as `insufficient_cash`.
The tick, initial cash and per-unit fee accept up to eight decimal places.
For sub-cent inputs the simulator keeps eight-place USD precision locally.
For example, three shares at a fee of 0.0049 each cost 0.0147 in fees.
For US equities set `fee_per_unit` to zero and pass the same `fee_periods`
as the minute basket to use dated commissions, SEC fees and TAF. For example,
`"fee_periods":[{"effective":"2024-01-01","commission_per_share":"0.005","commission_min":"1"}]`
illustrates a minimum per order. Supply `month_to_date_shares` for prior fills
in the first New York calendar month. Each order uses the rate in force at the
snapshot and the volume executed before that order. Each partial fill pays the
change in the cumulative rounded charge. Inspect `fee_components` on executed
orders. On an execution tape a period can also specify
`clearing_per_share`, `pass_through_rate` as a fraction of commission,
`fee_decimals` (2–8, default 2) and `venue_per_share` (a map from venue
to a signed fee in dollars per share). A nonempty map requires a known
rate for each executed route. Rebates cannot fund the order in advance.
Choose rates from the account's actual schedule and liquidity role.
A matching charge at a reported price cannot verify the modeled fill.
For a visible depth replay, replace open and prior volume with best-first
`bids` and `asks` arrays of [price, quantity] pairs. Each observation is a
fresh snapshot. Omit bar impact, participation and slippage in depth mode.

For a saved next-session US equity cash run, provide `run_dir` and
`source_card_sha256`, use the symbol without .US and omit manual targets.
Set `initial_cash` to the original portfolio capital. For each consecutive
session supply at least one observation strictly after the opening auction.
The projection verifies independently computed weights against the saved
targets and rebuilds the portfolio from its initial capital. It sizes the order with an observed auction open when supplied,
otherwise the frozen daily open, applying lot, participation and cash limits.
Only opening execution uses that price. Later signals read the original
daily history even when a vendor's first minute differs from its daily open.
The minute engine trades the resulting target against its own inventory.
The original daily order and fill are retained for comparison only. Regenerate older runs
without `submitted` evidence. Split tapes around corporate actions. The minute
fill still depends on price, displayed capacity, prior volume, tick, fees and
remaining inventory. The report shows requested, submitted and filled amounts
separately. `fills_equal` compares filled quantities and direction.
Check `prices_equal` and `fees_equal` separately for execution costs.
Each row names the sizing source (observed auction or frozen open).
For same-direction bar fills, `price_difference` reconciles the per-share
change as `open_change + minute_execution - daily_execution`. Execution
includes the respective slippage, impact and tick rounding. These are
signed price differences. A higher price is adverse to a buyer. A missing
decomposition means no comparable pair of bar fills was available.
`net_cash_flow` covers that instrument alone. The linked tape’s
balance is starting capital plus this flow and excludes other holdings.

NautilusTrader compares batch and streaming fills, positions, fees and balances.
Inventory-dependent impact advances both simulations at target boundaries.
All contracts here are USD denominated. Use quoted nanosecond timestamps for
all nested events as well.

### Shared USD account on minute bars

Use the same **Execution replay** input or CLI with `kind=minute_basket`.
This path uses the Paper ledger and the backtest sizing and impact rules.
It requires no exchange simulator installation.

```json
{
  "kind": "minute_basket", "initial_cash": "1000.00",
  "participation": 0.05, "slippage_bps": 2, "impact": 0.004,
  "month_to_date_shares": 0,
  "fee_periods": [{
    "effective": "2024-01-01", "commission_per_share": "0.01",
    "commission_min": "1", "commission_cap_rate": "0.01",
    "tiers": [{"after": 100000, "per_share": "0.005"}],
    "sec_fee_rate": "0.00002", "sec_rounding": "ceil_cent",
    "taf_per_share": "0.0001", "taf_cap": "7"
  }],
  "bars": [
    {"at":"1733153400000000000","open":{"AAA":10,"BBB":5},"volume":{"AAA":1000,"BBB":2000}},
    {"at":"1733153460000000000","open":{"AAA":11,"BBB":5},"volume":{"AAA":900,"BBB":1800},
     "decided_at":"1733153400000000000","weights":{"AAA":"0.5","BBB":"0.5"}}
  ]
}
```

Supply 2–100 US symbols on each regular trading minute from the first
through the last bar, including shortened sessions. Limits are 50,000
minutes and 200,000 symbol observations. The first bar seeds prior volume.
Omit weights to hold. Each decision covers every symbol, sums to at most
one and must be stamped from the previous open up to but excluding this
open. The caller is responsible for signal causality. Orders use a single
opening valuation, prior minute volume, whole shares and a one-cent tick.
Sells fund buys immediately. Within each side, symbols trade alphabetically.
Cash-constrained buys scale together, including fees and tier changes.

Fee values above are illustrative. Supply complete schedules in ascending
effective-date order, covering the first bar. Each order uses the shares
already filled on both sides in the calendar month. A threshold crossed
inside an order affects the next order. A notional cap takes precedence
over the minimum. SEC and TAF amounts apply to sells. The default
`aggregate` rounds the combined fee to cents. `ceil_cent` first rounds the
SEC component up to a cent. Supply both TAF fields together.

The batch and fresh SQLite Paper journals record orders, fills, fee components,
cash, positions, opening marks and a digest covering every minute. For a
broker check supply fills or orders and use `positions` with all symbols
including zeros. These offline runs start flat. They omit corporate actions,
settlement delays, queue priority and routing. Avoid holding across an
unmodelled corporate action.

### US and Hong Kong minute replays with shared USD funding

Use **Execution replay** or `vibe-trading research-lab execution request.json --json`.
This example crosses the last two minutes in Hong Kong and the US open.
The tick sizes, funding assumptions and commission terms are illustrative.

```json
{
  "kind": "minute_portfolio",
  "initial_cash": "10000",
  "instruments": {
    "0700.HK": {"market": "hk", "tick": "0.20", "lot": 100},
    "MSFT": {"market": "us", "tick": "0.01", "lot": 1}
  },
  "participation": 0.1, "slippage_bps": 2, "impact": 0.003, "fx_spread_bps": 4,
  "fee_periods": [{"effective": "2024-01-01", "commission_per_share": "0.0035", "commission_min": "0.35"}],
  "settlement_sessions": {"us": {"2024-01-01": 1}, "hk": {"2024-01-01": 2}},
  "bars": [
    {"at": "1733126280000000000", "open": {"0700.HK": 300}, "volume": {"0700.HK": 50000}, "hkd_per_usd": "7.78"},
    {"at": "1733126340000000000", "open": {"0700.HK": 302}, "volume": {"0700.HK": 40000}, "hkd_per_usd": "7.78",
     "decided_at": "1733126280000000000", "weights": {"0700.HK": "0.50"}},
    {"at": "1733149800000000000", "open": {"MSFT": 410}, "volume": {"MSFT": 70000}, "hkd_per_usd": "7.79"},
    {"at": "1733149860000000000", "open": {"MSFT": 411}, "volume": {"MSFT": 60000}, "hkd_per_usd": "7.79",
     "decided_at": "1733149800000000000", "weights": {"MSFT": "0.50"}}
  ]
}
```

Use UTC nanosecond strings, one row per regular minute across active markets,
including shortened sessions and excluding lunch. Supply raw opens, native
share volumes. If the portfolio contains any Hong Kong instrument, provide
a contemporaneous HKD per USD quote on every row, including US hours.
For USD-only portfolios omit the quote and set `fx_spread_bps` to zero. Each
target covers the open market and uses the whole portfolio's USD value.
The last observed open marks closed markets. The first minute seeds local
volume. A decision must be at or after the previous local minute open and
strictly before execution. The caller is responsible for causal signals,
complete corporate actions, local board lots and valid ticks throughout the
window. A trade requiring an odd lot is rejected. Up to 50,000 minutes and
200,000 symbol observations fit in one request.

For completed Hong Kong sessions, both Yahoo loaders read one-minute bars
from Yahoo Chart in windows of up to eight days. The loader checks currency,
whole-share volumes and the exchange calendar. Post-session auction points
are excluded. A missing minute or unavailable volume invalidates the series.
A reported zero remains zero. Paging cannot extend the provider's retention.
If a full month exceeds the gateway deadline, request smaller date ranges
and use a continuation for each validated range. For older periods use an
archived trade-volume feed. Quote sizes cannot establish traded volume.

For HK one-minute bars Futu requests unadjusted prices with `AuType.NONE`
and follows the SDK history cursor, rejecting repeated cursors. Previously
cached default-adjusted minutes must be fetched again. A verified grid
certifies timestamps only. The loader retains the excluded auction share
counts by session in `hk_excluded_volume`. New caches also retain the number
of excluded observations for each date in `hk_auction_counts`. If dates
disagree, reload the minute history. For daily reconciliation subtract
both the retained minute volume and observed excluded volume from the
settled daily count. Revalidate the minute grid after slicing. If the two
sources use different share units around a split, convert only the daily
reference with a documented ratio for each session. Keep the signed
residual out of trading capacity. With a separate [Tushare hk_mins entitlement](https://tushare.pro/document/2?doc_id=304),
the Tushare loader requests up to 24 sessions per call. Both loaders
convert bar ends to opens, remove the opening auction and validate every
continuous minute. Tushare also excludes its closing auction at close
plus ten minutes. A failed page invalidates the symbol. Verify the
adjustment basis separately before using prices for execution.

The USD account converts enough for HKD purchases and sweeps residual HKD
to USD at the supplied spread. US fee periods use monthly executed shares.
Hong Kong uses the engine commission, dated stamp duty and exchange charges
from 2023, including the June 2025 settlement fee change. Set `is_etf` only
for an eligible instrument. For a Hong Kong ETF on the
[HKEX standard ETP spread table](https://www.hkex.com.hk/Products/Securities/Exchange-Traded-Products/Investors?sc_lang=en)
use `is_etf: true` and the minimum tick `0.001`. For an ordinary Hong Kong
stock, use `is_etf: false` and `tick: 0.001` for the Part A spread table,
including the [dated HKEX changes](https://www.hkex.com.hk/Services/Trading/Securities/Overview/Trading-Mechanism/Reduction-of-Minimum-Spreads)
on 4 August 2025 and 3 August 2026. The simulator selects the
applicable increment after impact and before rounding. Other tick settings
remain fixed. Restart affected studies from the first window to apply the table.
Set `settlement_sessions` by market and effective
date to reserve net sales until the specified later local session opens.
Omission permits immediate reuse. Pending sales count towards NAV. The model
counts local trading sessions, skipping Columbus Day and Veterans Day
bank closures for US sales. Hong Kong excludes half days until
[HKEX begins half-day settlement on 29 January 2027](https://www.hkex.com.hk/News/Market-Communications/2026/261127news?sc_lang=en).
Daily and minute shared cash use the same settlement calendar.
Trading still runs on those days. No broker credit or intraday bank cutoffs
are modeled. Restart older US or HK deferred-settlement histories from their first
session with a fresh job or Paper ID to apply the new calendar.

Include `actions` in the chunk covering the local ex-date opening. For example,
`{"symbol":"MSFT","ex_date":"2026-11-19","cash":"0.98","pay_date":"2026-12-10"}`
uses pre-event shares. Unpaid dividends count towards NAV and become spendable
at the first local opening on or after the payment date. Without a date they
remain outstanding. A split's `ratio` is new shares per old share. If the result
contains a fraction, supply `fractional_close` and include that session through
its close. Never apply the same split to both adjusted and raw prices.

For a continuation, retain the policy and initial capital, supply the next
consecutive rows, and set `previous` to the prior `job_id` and `report_sha256`.
The original SQLite ledger stays immutable. The next study checks its digest,
copies it, and resumes positions, settlement rights, prior volumes and fee tiers.
Compare the running `state_sha256` across partitionings. File digests identify a
particular study and can differ between independently created accounts.

Keep every earlier study directory. When you reopen a continuation,
`evidence_check` covers its own ledger and `source_check` follows the
`previous` references back to the first study. Each earlier step adds three
checks for the saved request, original report and SQLite ledger. If an earlier
file is missing or its evidence no longer agrees, the current report remains
readable. Projects and scheduled reviews mark the link unavailable. Restore
the original files or restart from the first segment before continuing.
The check reads saved data without replaying the strategy.

For statement reconciliation include native `currency` per fill, `positions`,
USD `balance`, `orders`, `conversions` (signed USD and HKD legs, `rate`, `at`),
and `receivables` (symbol, market, currency, ex_date, amount, pay_date).
With a settlement schedule include `pending_sales` grouped by release `at`
and currency with a positive `amount`. Use empty lists for confirmed zeroes.

For depth tapes, an optional `route` such as `{"venue":"ARCA","latency_ns":50000}`
applies to the whole tape. For equities you may instead give a route on every
snapshot. Each target executes against the first supplied snapshot of that
venue at or after arrival. Provide an ordered feed with distinct timestamps.
The venue and latency are inputs. This does not infer smart order routing,
hidden liquidity or actual broker latency. Match `venue` on fills and orders,
and `sent_at` and `arrived_at` on routed orders. Missing fields limit coverage.

### Compare a redacted broker statement

In the same execution JSON, add a `broker` object. It is used after simulation.
Omit account numbers, credentials and order identifiers. For example, a
USD statement with one purchase and no fee information can use

```json
{
  "currency": "USD",
  "fills": [{"symbol": "X", "at": "1733153400000000000", "quantity": 2, "price": "100.00"}],
  "position": 2
}
```

Use an entire window per supplied stream. Omitted streams are unchecked,
while `[]` means the broker observed zero events. Provide at least one of
`fills`, `orders` and `settlement`. Fills use signed integer quantity, decimal
price above zero and optional decimal `fee` on every row. Matching is exact at nanosecond
precision and preserves repeated fills regardless of input order. Supply
partial fills individually. Resolve corrections before export.

The default fill `time_basis` is `execution`. For a journal containing only
receipt or status times, mark every fill `receipt` or `status` respectively.
The report then lists `fills.execution_time` as unchecked even if every
amount agrees. Compare each time basis in a separate window. A delayed
report of a fill can arrive after an order's cancellation acknowledgement.
For otherwise identical fills, a simulated execution after the reported
receipt or status is a timing discrepancy (`fills.after_report`).

On a fill mismatch, `broker_check.fill_diagnostics` lists the compared
fields and counts unmatched records on both sides after excluding time,
then time and venue, then additionally price, fees or both. Each comparison
preserves duplicate counts. For equities with matching total shares by symbol,
side and currency, `simulation_minus_broker` shows gross cash, fees and net cash
differences by side in native currency for up to 20 groups. Purchases consume
cash. Higher fees reduce net cash. Missing fees leave fees and net cash null.
Different partial sizes set `different_fill_sizes` and still fail exact
matching. For one linked parent order, `fills_before_submission` counts
simulated fills earlier than the reported submission. Check `unchecked`
for missing evidence.

For a single account and a closed window, you can include a redacted
`order_id` on every order and corresponding fill, and an `execution_id`
on every fill. Use unique opaque strings scoped to that export. Split fills
share an order ID and have distinct execution IDs. Linked fills must agree
on symbol, side, timing, currency and total filled quantity. When aggregate
fills agree, the comparison also checks which order received each fill.
Immediate orders execute at their own snapshot. A resting order can fill later. A missing order journal
still means partial coverage. IDs check the integrity of the broker export
and do not set simulation inputs. Use native execution prices. Rounded
summary prices and averages inferred from net cash cannot certify fills.
Alpaca closed orders carry `execution_basis=order_summary` and can change
after an expiry notification. Use individual fills from trade updates
for reconciliation. Never substitute submission time for execution time.

When available, include a map of named decimal charges in `components`
on each basket fill. For dated execution fees, each fill exposes the change
in each unrounded component and each executed order exposes the cumulative
`fee_components`. A minimum commission already charged at the first price
level is not charged again on the next level. Compare each charge in its native currency before rounding the
total. Equal totals can hide a different commission or rebate. Keep the
posted `fee` on fills for the separate cash comparison. Omitted breakdowns
remain unchecked when the simulation provides them. A rejected order cannot
also report executions or a cancellation.

For orders
include `symbol`, `at`, signed `requested`, unsigned `submitted` and `filled`,
plus any `cancelled_at`, `cancelled`, `rejected` or `reason` (margin_liquidation).
Use `balance` for ending USD cash on the same portfolio basis, `position` for
the final active contract and `liquidation_pending` for outstanding forced exits.

Settlement uses `symbol`, New York expiry `day`, `status` (exercise, assignment,
expired or flat) and signed pre-expiry `contracts`. Optional `delivery`,
`delivered` and `legs` (same format as fills) cover the delivery terms,
signed shares and actual settlement postings. Early exercise and automatic
allocation across accounts are outside this expiry model.

`simulation_identical` compares batch and streaming. `broker_check` lists
checked and unchecked fields and the first unmatched records with counts.
Only `matched` covers the complete normalized scope. `partial` means that
supplied fields agreed and other evidence was absent. With a reference,
`identical` requires both simulator agreement and a complete match.
Match quality depends on independent inputs and
the reported window. No broker is contacted. CLI execution and review
return exit code 1 for discrepancies and 2 for incomplete broker coverage.
Without a reference, successful replay covers simulation only.

### Execution policies

* **Passive execution.** Supply one depth snapshot, a nonzero target and
  `passive` with `cancel_at`, integer `latency_ns` and ordered `trades`. Each
  trade supplies `at`, `price`, `size` and `aggressor` (buyer or seller).
  Aggregate all displayed orders at each price first. A post-only order joins
  the best same-side queue. Opposing prints consume the queue ahead. Keep
  the original timestamps. Cover at least one trade after cancel arrival.
  If order-level records confirm a reduction of an older order at the same
  price and side, supply it in `passive.ahead_cancellations` with `at` and
  `size`. Supply reductions in order between the snapshot and cancel arrival.
  When prints or reductions share a timestamp, include the original integer
  `sequence` on every tied event. For an event at `cancel_at + latency_ns`,
  also provide `passive.cancel_sequence` from the venue acknowledgement.
  Only earlier events at that timestamp can contribute to fills. Ambiguous
  ties are rejected. A reduction consumes queue priority
  without adding executable volume. Omit uncertain reductions. Prints alone
  cannot establish other traders’ cancellations or hidden liquidity.
  When a linked broker fill supplies a receipt or status timestamp, a
  simulated resting fill must also fall within the order lifetime. The
  receipt may arrive after a confirmed cancellation.
* **Futures.** Supply `underlying`, `multiplier`, `expiration` and `margin`.
  For new or increased exposure, NautilusTrader's standard margin model
  applies the requested fraction to the resulting contract notional.
  The replay checks marked equity after fees, including prior fills, and
  rechecks the new contract using realized cash after closing the old one.
  A rejected order records `insufficient_collateral`, `available` and
  `required`. Reduce exposure or fund the account. Reductions can still
  execute when equity falls below initial margin. Each observation also
  checks maintenance at the same margin fraction. A breach overrides the
  requested target with an exit, even without a new signal. The exit takes
  available depth or participation in each snapshot until flat. Look for
  `margin_liquidation` on orders and `liquidation_pending` on an unfinished
  exit. Forced closure cannot be rolled into a new contract.
  For each roll, end the old contract with a target of zero. Append an entry
  to `rolls` with a distinct `symbol`, later `expiration` and its own
  `observations`. Leave the first incoming target and decision absent.
  The first incoming observation must be at or after the outgoing close.
  Both legs incur fees and must fill completely. The next contract inherits
  signed exposure and realized cash. All legs share tick, multiplier and
  margin terms. Roll dates are supplied by the caller.
* **Options.** Use `call` or `put`, `underlying`, `strike`, `multiplier`
  and `expiration`. Optional `settlement` supplies `spot`, fixing time `at`
  after the last order and before expiry, and `delivery` of `physical` (stock)
  or `cash` (index). The simulator closes worthless contracts at zero and
  processes in-the-money exercise or short assignment. The report records
  settlement legs, signed shares, cash and equity at the fixing. A short
  stock delivery represents an open short. Margin venue balance is preserved
  separately. A new short option requires equity after fees covering the full
  strike times multiplier times contracts. The opening premium is offset by
  the marked liability. This simplified reserve does not bound short-call
  losses. Negative cash or negative equity at delivery fails settlement.
  To replace this reserve with a scenario calculation, set
  `portfolio_margin` to an object and supply the underlying `spot` and
  annualized decimal `iv` at each observation. The opening and maintenance
  checks use the same short-option scenarios as the options engine.
  The single-contract tape checks actual quotes and permits partial exits.
  Use a consistent `risk_free_rate` in both simulations. Early exercise,
  stochastic assignment, borrow costs and broker-specific liquidation
  schedules are outside this tape model.

### Options backtest margin

Set `options_config.margin_model` to `portfolio` to check all legs in one
open instruction together. The default `strategy` retains per-leg checks.
In `options_config.portfolio_margin` the defaults are `spot_range=0.15`,
`minimum_per_unit=0.375`, `volatility_shock=0` and `initial_factor=1`.
The shock is an absolute IV change, and the factor scales opening margin.
Set the same rate as the pricing engine if overriding the rate here.
The simulation nets theoretical P&L within each underlying and adds
requirements across underlyings. It uses the larger of scenario loss
and per-contract floors. A maintenance breach marks `liquidation_pending`
in equity.csv. The next tradable underlying close uses the model price
and commission to exit. Zero-volume bars delay the exit. Review trade
reasons and `margin_excess` alongside NAV. This research model draws on
[FINRA 4210(g)](https://www.finra.org/rules-guidance/rulebooks/finra-rules/4210).
Actual broker risk arrays, eligibility, offsets and liquidation prices can differ.

## Reusable inputs and execution costs

Run a backtest first, then select its saved run. Its run-card manifest must
still match the strategy and every exported OHLCV snapshot. A changed or
missing file is refused; rerun that backtest to create a new baseline. Replays
preserve the precision of saved prices, including in narrower trial windows.

Market-engine backtests also save the opening and closing prices of the external
benchmark they used. Research Lab replays those prices separately from the
portfolio. It selects the saved bars in each trial window without rebuilding
weekly or monthly bars. A trial with a declared external benchmark fails if its evaluation window does
not contain enough matching benchmark bars. Older runs without the reference file still replay
locally, but cannot verify the original external benchmark. Rerun the baseline
to capture it. The cost report records the benchmark used by each trial.

```bash
vibe-trading research-lab costs RUN_ID --fee-multipliers 1 2 3 --slippage-bps 0 5 --json
```

Each scenario actually reruns the ordinary market engine against the same
hash-verified data. The multiplier applies once to execution commissions and
transaction taxes, including minimum fees. Funding and borrow charges stay as
configured. Additional adverse slippage is applied before the venue's normal
slippage and tick rounding. Options support commission scenarios but reject
additional option slippage until that execution model exists. A break-even is
reported only as an observed sign-change bracket between measured scenarios;
position sizing can make the relationship nonlinear. There are at most 20
scenarios per request.

## Train, select, freeze, test

```bash
vibe-trading research-lab walk-forward RUN_ID \
  --parameter fast=10,20 --parameter slow=40,60 \
  --train-bars 252 --test-bars 63 --holdout-bars 63 --max-folds 4 \
  --objective sharpe --training rolling --json
```

The strategy's `SignalEngine.__init__` accepts these named scalar parameters.
The Web form discovers literal defaults and saved constructor parameters.
The bounded grid has at most 12 candidates and 12 folds. Training uses either
a rolling window or all prior observations; it selects only on training
Sharpe or return, with input-order tie breaking. The selection and plan are
written and hashed before testing. Both the supplied data map and trial-local snapshot files are truncated
before the strategy runs, so neither supplies later prices to a training trial. Prior prices remain
available for indicator warmup while execution begins at the evaluated window.
For BYMA runs that inferred a local share from vendor metadata, replay uses the
instrument kind recorded in the verified `byma_preparation.json`. Regenerate
older runs that lack a recorded or explicitly declared kind.

The source run's manifested equity dates define the evaluation calendar. Training covers
`train_bars` of that calendar, with earlier prices available for indicators. Every training
candidate and test fold must return equity for exactly its planned dates. Legacy runs without
a manifested equity artifact can use the price calendar when they declare no warm-up boundary.

Every test starts flat. Python and Alpha Zoo cash portfolios mark remaining positions at the
final close without assuming an exit. Other bar engines charge liquidation costs.
OOS returns are compounded across test windows, including each first bar.
The optional final holdout is excluded from every earlier training and test
window. It receives its own last training-only selection and is reported
separately from validation OOS returns. A fold limit may leave unused bars;
the report names them. This isolates parameter selection; it does not certify
that arbitrary user strategy code is causal within each provided window.
Options-portfolio selection is currently refused explicitly.

The older backtest validation output `walk_forward` remains compatible but is
labelled **Window consistency** in Web: it splits an existing equity curve,
includes the preceding boundary equity in each later window, and is not a
train-and-test parameter study. CLI revalidation uses the same correction.

## Factor source and history contracts

```bash
vibe-trading research-lab audit --json
vibe-trading research-lab audit --alpha-id gtja191_149 --json
```

The audit checks every registered factor against a reviewed source fingerprint,
minimum history and initialization policy, then executes deterministic synthetic
panels. Nested complete windows, recursive seeds, explicit partial coverage
and conditional samples are distinct. This is implementation verification,
not a claim of profitable factors or full published-formula equivalence.

Long GTJA windows are restored for 25/26/33/39/45/56/61/64/74/75/77/91/92/98.
Alpha149 fits the last **252 selected benchmark-down returns**, without
zero-filling up days. Alpha27/30 use geometric WMA weights; Alpha30 requires
observed MKT/SMB/HML panels and uses real multifactor residuals. All bundled
minimum histories are reconciled before the registry excludes the initial
ineligible prefix. Missing bars do not reset a recursive statistic's state.
The original report and operator interpretations are linked in the zoo's
[provenance note](../agent/src/factors/zoo/gtja191/LICENSE.md).

## Saved task replay

```bash
vibe-trading research-lab cases --json
vibe-trading research-lab replay /path/to/saved-run --case research.window_boundary.v1 --json
vibe-trading research-lab replay --bindings /path/to/bindings.json --json
```

There are 20 financial task cases alongside the existing identity case. Each
case owns its original prompt, expected measurements, execution restrictions,
provider-usage budget and elapsed-time bound. Run those prompts through the
normal Agent first, then evaluate the saved artifacts. The verifier itself
never runs a model, fetches prices, or rewrites a prompt to fit a case.
`bindings.json` is an array of `case_id`, `run_dir`, optional `trace_dir` objects;
each task must have its own corresponding saved run. The batch reports an
`evaluation_status` alongside `passed` and the individual results. The CLI
exits 0 when every case passes, 2 when coverage is incomplete but no case failed,
and 1 if any case failed or has an invalid artifact. Web evaluates a selected
saved run and task, displaying every verdict and coverage gap.

**Recheck replay inputs.** For a saved single-run replay, open the job in
Research Lab or run `vibe-trading research-lab show JOB_ID`. The
`source_check` compares the current inputs with the submission and the
completed report. This also works for an Agent run without a backtest card.
The evaluator compares the parsed run records, the selected turn's diagnostic
records, the bundled case files and the measurement files named by those
cases. With a specific turn ID, appending an unrelated turn leaves the check
unchanged. With no turn ID, the evaluator follows the latest turn. A missing
measurement that appears later changes the input set.

Keep the original files and directories inside each run. A symbolic link
to a measurement, request or trace is a redirection even when the target
has identical bytes inside that run. A redirected measurement produces an
invalid artifact verdict. For a previously filed replay, the source check
becomes unavailable until the original file is restored. The archived
report remains readable.

A replay also rejects duplicate JSON keys, duplicate CSV column names,
and a measured CSV row with extra or missing cells. Re-export the original
measurement with one value per field, then start a new replay. The source
check compares the saved inputs. The verdict determines whether the
measurements were usable.

The file count includes selected case definitions. It counts each measurement
path once, even if the case checks multiple fields in that file. An input
match can accompany a failed or incomplete evaluation. Check the recorded
verdict separately. When inputs change, the original JSON remains readable.
Restore the original sources to reproduce the check or start a new replay for
the new evidence. A strict CLI or Agent read with the original report digest
refuses changed sources. Legacy replays have no original input fingerprint.
Batch replay with `--bindings` returns an evaluation directly and does not
create a saved Lab job.

Numeric expectations read bounded JSON fields or CSV rows. Missing
measurements or timestamps stay `NOT_EVALUABLE`; malformed evidence is
`INVALID_ARTIFACT`. Wrong numbers, changed prompts, forbidden calls and exceeded
budgets fail. Synthetic pass/fail fixtures test the verifier; they are never
reported as live Agent performance. See the [harness schema](../agent/evals/harness/README.md).

## Find a completed study in Reports

Open **Reports → Research Lab** and choose **Full Report** to review the study
and its linked projects. **Export → Analysis** downloads the original JSON.
Listing studies does not resume jobs or run experiments. A legacy study marked
**Unverified** has a digest calculated at read time. It can detect later changes
but cannot establish which bytes existed when the experiment finished.

Lab, Projects and Reports compare the saved result with the archived JSON,
including the types of nested values. For example, a count of one cannot be
replaced by a Boolean flag. A job carrying a request digest in its result
requires the separate report even if the job loses its report digest.
Restore the original files or rerun the study. Older inline-only results
remain readable in Lab with unavailable file evidence.

```sh
vibe-trading reports --source research --search factor_audit
# Use run_id as JOB and version as SHA from the selected row.
vibe-trading reports --source research --id "$JOB" --version "$SHA" --part analysis --output study.json
```

Use `GET /api/reports?source=research` for the same catalog. The Agent can call
`scheduled_research(action="reports", report_source="research")` for references,
then `research_lab(action="show", request={"job_id": JOB, "report_sha256": SHA})`
to inspect one result. If export returns HTTP 409, refresh the list and check
the study's evidence before choosing another version.

## API and saved reports

- `GET /api/research-lab/catalog`: available runs, parameters and task prompts. A run with malformed saved metadata is skipped without hiding other runs.
- `POST /api/research-lab/jobs`: `{ "action": "cost_sensitivity|walk_forward|factor_audit|replay", "request": {...} }`.
- `GET /api/research-lab/jobs/{id}`: durable status, progress, request and result.
- `GET /api/research-lab/jobs/{id}/report`: completed JSON report.
- `GET /api/research-lab/jobs/{id}/report?format=oos_equity_csv`: the exact per-bar `return` and compounded `equity` produced by a completed walk-forward job. This is validation OOS only and excludes the separately reported holdout. Other job kinds return 422 instead of a generic file download. The Web report offers the same artifact as **OOS CSV** alongside the unchanged JSON download.
- `GET /api/research-lab/jobs/{id}/report?format=folds_csv`: a fold-level audit table generated from the same completed JSON report, so existing completed jobs do not need to rerun. Each validation or holdout row pairs the selected candidate and parameters with its training and test boundaries, plan, selection, strategy and input-manifest hashes, and available test metrics. The `phase` column keeps holdout separate from validation OOS. Missing optional metrics remain empty; non-finite values or mismatched plan hashes are rejected. The Web report exposes this as **Folds CSV** without changing either the JSON or OOS equity export.

### Recheck a saved study

Opening a completed job reads the saved report again. The Web page, job API,
CLI and Agent show a fresh `evidence_check`. The job's completion status records
the original execution. The check describes what can still be confirmed locally.

| Status | What was checked |
| --- | --- |
| `verified` | The declared Lab snapshot, trials and any sealed selections and OOS equity matched. The count covers files checked inside the study. |
| `report_only` | The report was readable but had no input manifest. A legacy `report_hash_origin=read_time` identifies the bytes observed now. |
| `unavailable` | A declared file is missing, redirected or changed, or a legacy archive lacks the report. Inspect the archive or rerun the study before using these results. |

**Factor audit inputs.** New audits record `audit_sha256` at submission,
check it before and after execution, and include it in the saved report.
Reopening a job checks the selected factor definitions, the audit code,
the registry, the shared operators and the warmup contracts. The count
in `source_check.checked_files` is the number of distinct selected factors
plus those four shared files. The fingerprint also covers the order of the
columns requested across the registry because the synthetic panel uses
that order to draw its inputs.

A changed input leaves the archived findings readable. A strict check
with the original digest fails, and Projects cannot reuse that study as
current evidence until the original inputs are restored. Earlier reports
without the fingerprint have no baseline for this check. A matching digest
establishes which local source files agree with the report. It does not
rerun the factor, verify installed dependencies or establish profitability.

If the study saved a source card digest, Lab also returns a separate
`source_check`. A verified source count includes the card itself and each
file listed in it. Projects counts the listed files separately from the card.
For example, one card with 13 files gives a Lab source count of 14.
A study can retain every frozen file after the original backtest changes.
In that case the study check stays verified and the source check shows
`unavailable`. The original report remains readable. Restore the source
files or run a new experiment before linking the study to a project or
exporting its CSVs. Jobs without a saved source digest make no claim about
the original backtest. These checks do not replace the Paper ledger checks
on a filed review.

To check a previous observation use `research-lab show JOB_ID --report-sha256 DIGEST`
or `research_lab(action="show", request={"job_id": "...", "report_sha256": "..."})`.
Use the digest saved in Projects or displayed when the report first opened.
A mismatch stops the read. An unpinned CLI inspection reports unavailable
evidence with exit code 2. The check does not rerun a strategy or verify its
investment assumptions.

The Web page passes `report_sha256` when linking the study or downloading
CSV files. Both CSV endpoints check the saved study and its pinned source,
even if the caller omits the digest. Pass the digest to reject a different
report version as well. A failed check returns HTTP 409. Older inline fold
tables with no separate report can still be exported without a digest
after format and plan validation. For an exact archive
copy, use `GET /api/research-lab/jobs/{id}/report?report_sha256=DIGEST`.
This returns the original JSON bytes when the digest matches, even if a
separate trial file has changed.

All routes use application authentication; submission uses settings-write
protection. The API admits two simultaneous workers. Saved jobs live under the
configured runs directory, and Web's `?job=...` URL recovers a report after a
reload. A second worker rechecks the job after acquiring its lock, so a delayed
request cannot rerun a finished study. If saving the final status fails, the
worker retries the status write once after checking any completed report.
If storage remains unavailable but the worker can rename its lock, reopening
the job after storage recovers checks the saved report against its original
digest even while the API process is still running. An interrupted job with
no committed report is marked failed. Check available space and permissions
before starting a new study.
CLI `research-lab show JOB_ID --json` reads the same result. Exit codes are
0 for completion/pass, 1 for execution/evaluation failure, and 2 for an invalid
request or incomplete evaluation. Agent results link the complete JSON when
tables exceed the tool output budget.
