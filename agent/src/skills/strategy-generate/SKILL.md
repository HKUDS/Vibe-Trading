---
name: strategy-generate
description: "Create and backtest strategies; inspect saved reports, larger-capital capacity, execution costs, startup sensitivity and Paper compatibility."
category: strategy
tools: [backtest, read_run_artifact, project, project_write, research_lab, portfolio_summary]
---

For a completed run, answer follow-ups from its artifacts unless the user changes parameters. Report total_return, sharpe, max_drawdown, trade_count, validation warnings and limitations when available. Only run attribution on request.

If a tool fails, use the returned recovery instructions, its schema or this skill. Use project and report references for prior results. Keep shell calculations in this run. Never search the host or other sessions to debug a tool.

For an editable rule on an existing historical research panel (including 月末、超预期、事件有效期), use project(action=research,id=idea_id,query=index). Follow editable_rule on that strategy. Keep all numeric conditions in tests, use the exact extra keys in fields.metrics, and keep the user's text. The event field already uses the frozen event window. Set previous for a rule comparison. Run panel-trial/v1 on the chosen revision. Missing prior consensus cannot be filled with a newer estimate. No custom Python or price lookup is necessary.

For a saved native daily cash report, larger capital or capacity means `research_lab(action="cost_sensitivity")` with each scenario's `initial_cash`, not another round of strategy generation. A legacy report without `cash_execution` cannot establish volume-constrained capacity: retain its incompatible result and choose a supported cash report. Startup dates, short warm-up and prefix leakage checks mean `research_lab(action="walk_forward")` with `history_audit=true`. Read **Inspect an existing strategy before continuing** for the request fields before reading the long config reference. Use `list_backtest_runs(scope="all")` when the selected report belongs to an earlier session; keep its original run directory and report digest.

If a comparison needs separate backtests, put each in a **direct child** of the current run (for example `full_warmup` and `short_warmup`). The report catalog exposes these as pinned variants. Deep experiment directories are not selectable report variants. Preserve the original run and return the actual report references from each result.

For an existing report's portable integrity package use `read_run_artifact(run_dir=selected_run, artifact="verification")` and preserve the returned `json` and digest. This exports the same report-only package as strategy stages. It does not include licensed prices or source code and cannot rerun the experiment; local experiment recovery is a separate requested workflow.

## Inspect an existing strategy before continuing

For an existing report's Paper compatibility, call `paper_account(action="preview",strategy_ref=RUN_ID,report_sha256=EXACT_CARD_DIGEST)` before any account mutation. The native CLI equivalent is `paper preview --strategy-ref RUN_ID --report-sha256 DIGEST`; Web uses the same read-only loader from the report's Paper link. If no pin is supplied, the preview returns its observed card digest. Inspect `version`, `symbols` and `differences`: compatibility does not establish identical price basis, slippage, fees or future input availability. An empty account list or a recent moving average is not this preflight. Keep account creation and automatic settlement off when the user requested preview only.

The Portfolio page's equivalent is `portfolio_summary(review={"preflight":{"run":"RUN_ID","report":"RUN_CARD_SHA256"}})`. Take both values from the selected saved report. Its `version` identifies the report's signal definition; `strategy_version` identifies the frozen Paper source/config, matching `paper_account.preview.version`. Read `compatible`, `replay_only` or `panel_required`, its reason, and `differences`. A compatible loader result with different execution terms is not an identical replay. Neither preview creates an account or requires one. Keep historical windows labelled as replay. Only an explicit request for a saved simulation authorizes account creation.

For larger-capital and execution-cost checks use research_lab(action="cost_sensitivity",request={run_dir,source_card_sha256,scenarios}). Each scenario has name, fee_multiplier, extra_slippage_bps and optional initial_cash. Keep identical prices and the original strategy. Inspect capacity in the result for volume, settlement and rounding constraints. Missing unit evidence remains a limitation.

For a saved strategy's startup and prefix diagnostics use the existing research_lab walk_forward with history_audit=true and only the unchanged constructor parameter candidate. Keep train_bars, test_bars, holdout_bars and max_folds explicit. This reruns sealed source data with different prefixes and shorter history and compares raw signals, scores and targets. A mismatch is evidence to inspect. A clean finite test cannot establish that arbitrary strategy code is free of every form of future-data leakage. Read the report and return to the original run rather than guessing from chart shape.


## Mainland ETF daily crossover with a holding benchmark

Label any past test window as historical replay, including out-of-sample periods. Check the exchange clock. Forward Paper evidence starts only with decisions prospectively recorded after the actual account and strategy version binding. Report unobserved sessions as pending.

For a single mainland equity ETF such as 510300.SH, use the two files below, then call `backtest` in this run. No engine source inspection is needed. Replace dates and costs with the user's values. These are illustrative inputs for an ETF-only simulation with 3 bp commission per side, CNY 5 minimum, 5 bp slippage per side and zero stamp tax and transfer fee. This daily China A engine reads `commission_rate`, not generic `commission`. It uses stock-style trading constraints. Do not apply these fee assumptions to a mixed stock basket. Supply a warm-up start at least 60 sessions earlier and set `evaluation_start_date` to the requested first date. Omit `warmup_bars` when using this boundary.

`config.json`

```json
{"source":"auto","codes":["510300.SH"],"start_date":"2024-09-01","evaluation_start_date":"2025-01-01","end_date":"2025-12-31","interval":"1D","engine":"daily","position_adjustment":"hold","initial_cash":100000,"commission_rate":0.0003,"commission_min":5,"slippage":0.0005,"stamp_tax":0,"transfer_fee":0}
```

`code/signal_engine.py`

```python
class SignalEngine:
    def generate(self, data_map):
        result = {}
        for code, frame in data_map.items():
            close = frame["close"]
            result[code] = (close.rolling(20).mean() > close.rolling(60).mean()).astype(float)
        return result
```

The signal is evaluated at close for the next open. Omitting `benchmark` uses the one-symbol basket bought at the first traded open in the evaluation window. Verify `benchmark_equity` in equity.csv, fees in fills.jsonl, dates and adjustment. This holding benchmark is gross. For net holding under identical costs, run a separate constant-long engine with the same inputs. Keep both run IDs and sources. Disclose any additive adjustment warning and avoid describing the result as a reinvested total return. Never call a fallback ticker the requested external benchmark.

## Daily Alpha Zoo portfolios

For a long-only daily basket in one US, mainland Chinese or HK equity market, call
`backtest(alpha_strategy={"alpha_ids":["alpha101_012","alpha101_101"],"codes":["AAPL.US","MSFT.US","GOOG.US"],"start_date":"2023-01-03","end_date":"2025-12-31","top_n":1,"rebalance":"weekly"})`.
Use verified identifiers and a complete aligned OHLCV panel. Set explicit ETF symbols and HK board lots where applicable.
Specify signed weights with method `explicit` or use `equal`, `ic` or `icir`. Include the chosen project idea_id when known.
Keep the returned run_id and report_sha256 for Research Lab and Paper. Inspect execution.jsonl and account.csv.
A factor screen or in-sample result alone cannot establish out-of-sample performance.

## Workflow

1. **Requirements parsing**: parse user intent, extract instrument codes, time range, and strategy logic, then write `config.json`
2. **Strategy design**: think through the 5 questions of data / signal / position sizing / backtest / validation
3. **Strategy coding**: write `code/signal_engine.py` (following the `SignalEngine` contract)
4. **Syntax check**: `bash("python -c \"import ast; ast.parse(open('code/signal_engine.py').read()); print('OK')\"")`
5. **Run backtest**: call the `backtest` tool (built into the engine; no need to write `run_backtest.py`)
6. **Evaluate results**: use the backtest tool's structured metrics, validation and artifact summary. Read `artifacts/metrics.csv` or targeted rows with `read_run_artifact` only when the requested evidence is missing from that summary. Judge by the review criteria and report failures honestly.
7. **Fix implementation errors**: repair code/contract errors and rerun to verify. Poor returns in a correctly implemented strategy are a valid result: report them and stop. Change the strategy or test additional candidates only when the user requested optimization or comparison, within their specified scope. Deeper attribution and robustness research are performed when requested, not added to every backtest.

**You only need to write `signal_engine.py` and `config.json`. The `backtest` tool automatically handles data loading and backtest execution.**

## Adapting a registered strategy

1. Read the parent with `project` action `get` and its `idea_...` id for its description and computed regime definitions. A stale, disabled, decayed or inadequately evidenced parent cannot be adapted.
2. Call `project_write` action `adapt` with the parent's `id`, `name`, `universe` and a `config` with explicit source, codes and date window. Only name, universe and optional position sizing may change. Signal definition, entry and exit rules remain the parent's. Missing inputs require a question, never a fabricated metric or threshold.
3. Use the returned assigned `run_dir` and seeded `config.json`. Generate the child's `code/signal_engine.py` from its description using the contract below; never copy a parent run's metrics. Preserve the bound codes, dates and `strategy_adaptation` metadata. Record model provenance through the normal write tool.
4. Call `backtest(run_dir=...)` (the seeded config records the child's first bench), inspect its artifacts, then `project_write` action `refresh_evidence` with `runs=[{"strategy_id": "<child idea id>", "run_dir": "<assigned>"}]` and `evidence_scope="strategies"`. This updates only successful named strategies and preserves the parent's evidence. Refresh refuses a different run or changed config/code/results against the run card.
5. Read the child's evidence and report its actual quality, cost and decay warnings. A successful backtest is not adequate regime evidence or independent approval. An unchanged mathematical signal can legitimately generate identical code for another universe; hashes establish provenance, not semantic correctness of generated Python.

## Requirements Parsing

Extract the following from the user's description:
- **Instrument codes**: process them according to the normalization rules below
- **Time range**: honor the requested dates. If both dates are missing for daily, weekly or monthly bars, default to **10 years back from today** and tell the user the default start and end dates. For intraday bars or an incomplete range, ask for the missing dates before running. Use the interval limits below to suggest a practical range.
- **Indicator warm-up**: a long lookback (MA200, a 252-day z-score) needs bars from *before* the requested period. Move `start_date` back to load them **and declare the boundary with `evaluation_start_date` or `warmup_bars`** — the requested period is what gets graded, and undeclared warm-up bars are graded too. Silently backdating `start_date` by a year turns a 10-year backtest into an 11-year one that still calls itself 10 years: the extra year's trades, CAGR and benchmark all enter the report, the run succeeds, and the numbers look internally consistent
- **Strategy logic**: entry / exit conditions and indicator parameters

**If critical information is missing, you must ask the user instead of guessing:**
- Instrument not specified → ask which instrument they want to backtest (offer several popular suggestions)
- Strategy description is vague (for example, "help me build a strategy") → provide 2-3 strategy directions for the user to choose from
- Mixed markets but not clearly specified → confirm the data source

**Write `config.json` first, then write code.** `config.json` must be placed in the root of `run_dir`.

## Strategy Design

Before writing code, think through these 5 questions:

1. **Data requirements**: what fields are needed (basic OHLCV only, daily valuation fields such as `pe/pb/roe`, or statement fields such as `income_total_revenue` / `fina_indicator_roe`?), data frequency (daily), and market (which determines the data source)
2. **Signal logic**: what are the entry conditions? What are the exit conditions? Direction (long / short / long-short)? Are there filters (volume, trend confirmation, and so on)?
3. **Position management**: equal-weight allocation or scaling in/out? Risk control (stop-loss, maximum position)? In portfolio strategies, once top N names are selected, each weight = 1/N
4. **Backtest parameters**: time range, initial capital (default 1,000,000), market-specific commission and slippage (see the engine settings below)
5. **Validation checklist**: signal consistency (no NaN signals), position check (normalized to prevent leverage), and completeness of generated artifacts

There is no need to output a JSON design document. Express these design decisions directly in code.

## `SignalEngine` Contract

```python
class SignalEngine:
    def generate(self, data_map: Dict[str, pd.DataFrame]) -> Dict[str, pd.Series]:
        """
        Args:
            data_map: code -> DataFrame (columns: open, high, low, close, volume, DatetimeIndex)
                     If config.extra_fields is specified, pe, pb, roe, and similar daily_basic columns will also be present.
                     If config.fundamental_fields is specified, PIT-safe statement columns such as
                     income_total_revenue, income_n_income, and fina_indicator_roe will also be present.
        Returns:
            code -> signal Series, value range [-1.0, 1.0]
            1.0 = fully long, 0.5 = half position, 0.0 = flat, -1.0 = fully short
            Portfolio strategy: selected stocks split weights equally (for example top 10 -> each 0.1)
            Legacy integer signals {-1, 0, 1} remain compatible (treated as -100% / 0% / 100%)
        """
```

**Hard constraints:**
- The signal `Series` index must align exactly with the input `DataFrame` index
- Include all required imports (`numpy`, `pandas`, and so on)
- Do not hardcode dates or stock codes (read them from `config.json`)
- Do not include an `if __name__ == "__main__"` block
- Pure pandas / numpy implementation, with no external signal libraries
- Output plain Python code, not Markdown fences
- Set each bar's signal from data up to that bar's close, and do not shift it yourself. The engine already delays signals by one bar: a signal set on bar `t` is filled at the open of bar `t+1`. A strategy that shifts its own signal (`.shift(1)`, or `signal[i]` taken from the condition at `i - 1`) fills every trade one bar later than intended, even when a "next open" rule is described

## Quality Checklist

Self-check after writing `signal_engine.py`:
- [ ] All imports are included (`numpy`, `pandas`, `typing`, and so on)
- [ ] No undefined variables
- [ ] Signal logic is consistent with the strategy description
- [ ] Boundary handling: for empty data or insufficient history before the lookback window, use `fillna(0)` or skip
- [ ] Portfolio strategy: once N stocks are selected, each weight = 1/N (for example top 10 → each 0.1), unselected names = 0
- [ ] Signal values stay within `[-1.0, 1.0]`
- [ ] The signal is not shifted: the engine fills a signal set on bar `t` at the open of bar `t+1`

### Verify execution timing before reporting performance

A successful backtest confirms execution, not fidelity to the requested rule.
Independently calculate the first entry and exit conditions from the input bars,
then compare their expected next-bar dates with `artifacts/fills.jsonl` (read the
actual artifact path returned by the backtest). Check any additional cases where
the strategy changes state. A condition true at Tuesday's close normally fills
at Wednesday's open, not Thursday's. Explain legitimate differences from market
closures, price limits, insufficient cash or other engine execution rules.
If the strategy added a second delay to implement "next open", remove that
extra delay, rerun, and report only the corrected run's metrics. Do not remove
indicator lookbacks or an explicitly requested delay merely because they use
`shift`. When comparing return figures with another implementation, align the
input prices, execution prices, position sizing, fees and evaluation window as
well as the fill dates; matching dates alone does not establish equal returns.

The runner rejects detected shifts forwarded to returned targets with
`signal_timing_double_delay`. Fix the strategy rather than changing configuration
to bypass that error. Only when the user's rule explicitly intends extra delayed
decisions, declare the extra bars in `intentional_signal_delay_bars`; the engine
still adds its normal next-open delay, and the run card discloses the extra lag.

## Instrument Code Normalization

- 6-digit China A-share codes → automatically append suffix: codes starting with `600/601/603` → `.SH`, all others → `.SZ`
- US stocks: uppercase letters + `.US`, such as `AAPL.US` (`yfinance` converts automatically)
- Hong Kong stocks: digits + `.HK`, such as `700.HK` (`yfinance` converts automatically)
- Canadian stocks: Yahoo ticker + `.TO` for TSX or `.V` for TSXV, such as `TD.TO` or `PNG.V`
- Spot cryptocurrencies: `BTC-USDT` format (OKX spot pairs, **must use the hyphen `-`, not slash `/`**)
  - For spot, the user may write `BTC/USDT`, but `config.json` must use `"BTC-USDT"`

## Cryptocurrency Notes

- **Spot**: use `BTC-USDT` with `"source": "okx"`.
- **USDT-margined perpetuals**: use `BTC-USDT-PERP` with `"source": "ccxt"` and `CCXT_EXCHANGE=binance`. Keep the contract suffix. If contract bars are unavailable, report the gap instead of substituting spot bars.
- Set `extra_fields` to `null` for both.
- **Data format**: `DataLoader` has already normalized the output to match China A-shares exactly: `open, high, low, close, volume` + `DatetimeIndex`
- **No special handling needed in strategy code**: `signal_engine.py` should be written the same way as for China A-shares; do not add extra data conversion for OKX

## Market Detection and Data Sources

| Pattern | Market | source | Extra Fields |
|------|------|--------|----------|
| `^\d{6}\.(SZ\|SH\|BJ)$` | China A-shares | tushare | `extra_fields`: pe, pb, pe_ttm, ps_ttm, dv_ttm, total_mv, circ_mv, roe; `fundamental_fields`: income/balancesheet/cashflow/fina_indicator |
| `^[A-Z]+\.US$` | US stocks | yfinance | - |
| `^\d{3,5}\.HK$` | Hong Kong stocks | yfinance | - |
| `^[A-Z0-9&.-]+\.(TO\|V)$` | Canadian stocks (TSX / TSXV) | yahoo / yfinance | - |
| `^[A-Z]+-USDT$` | Crypto spot | okx | - |
| `^[A-Z0-9]+-USDT-PERP$` | Crypto perpetual | ccxt (Binance) | - |

**`extra_fields` selection logic**: only China A-shares (`tushare`) support daily valuation fields. If the strategy needs `PE/PB/ROE` and similar daily_basic fields, specify them in `config.json.extra_fields` and `DataLoader` will retrieve them automatically. Hong Kong, US, Canadian stocks, and crypto do not support `extra_fields`.

**`fundamental_fields` selection logic**: use this for China A-share financial statement pre-filters. The runner queries `income`, `balancesheet`, `cashflow`, and/or `fina_indicator` through the Tushare fundamental provider, then merges rows into daily bars only after their announcement/disclosure date. Output columns are prefixed by table name, for example `income_total_revenue`, `income_n_income`, `balancesheet_total_hldr_eqy_exc_min_int`, and `fina_indicator_roe`. **Daily frames only**: an announcement date carries no time of day, so on an intraday frame a filing would be visible from the first bar of its own announcement day. A sub-daily interval plus `fundamental_fields` is rejected outright; set `"fundamental_subdaily": "next_day"` to run it anyway under the conservative rule that day D's announcement becomes visible at the first bar of D+1.

## `config.json` Format

```json
{
  "source": "auto",
  "codes": ["000001.SZ"],
  "start_date": "2016-03-18",
  "end_date": "2026-03-18",
  "warmup_bars": 0,
  "interval": "1D",
  "initial_cash": 1000000,
  "commission": 0.001,
  "extra_fields": null,
  "fundamental_fields": null,
  "optimizer": null,
  "optimizer_params": {},
  "engine": "daily",
  "position_adjustment": "rebalance",
  "rebalance_mask": null,
  "rebalance_tolerance": 0.05,
  "validation": null
}
```

- `source`: `"auto"` (recommended, auto-select by code format) / `"tushare"` / `"yfinance"` / `"okx"` / `"akshare"` / `"ccxt"`
  - `"auto"` supports mixed instruments. For example, `["000001.SZ", "BTC-USDT"]` will be automatically routed to `tushare` and `okx`
  - Futures codes (e.g. `"IF2406.CFFEX"`, `"ESZ4"`) and forex pairs (e.g. `"EUR/USD"`) are also auto-routed
- `interval`: candlestick interval, default `"1D"`. Supported values: `"1m"` / `"5m"` / `"15m"` / `"30m"` / `"1H"` / `"4H"` / `"1D"` / `"1W"` / `"1M"` (weekly and monthly bars are built from daily ones; `"1M"` is a month, `"1m"` a minute)
  - The annualization factor for minute backtests is inferred automatically from `source` (252 trading days for China A-shares, 365 calendar days for crypto)
  - Minute backtests can be very data-heavy. Recommended limits are no more than 30 days for `1m`, or 1 year for `1H`
- `warmup_bars`: how many leading bars exist only to prime the indicators. They are loaded and fed to `SignalEngine.generate()`, then excluded from trades, the equity curve, the benchmark and every metric. Default `0` grades the whole loaded window.
  - Use it whenever you widen `start_date` for an indicator's lookback. `start_date` is the **data** window; `start_date` plus `warmup_bars` is the **evaluation** window, and the report describes the second one.
  - Size it from the longest lookback in the strategy, plus a margin: MA200 needs at least 200 daily bars, a 252-day rolling z-score needs 252. Then set `start_date` far enough back to supply them.
  - `evaluation_start_date` (`"YYYY-MM-DD"`) is the same instruction stated as a date, for when the user names the period rather than the lookback. Declare one or the other — declaring both is rejected.
- `extra_fields`: China A-shares can use values such as `["pe", "pb", "roe"]`; other markets should use `null`
- `fundamental_fields`: optional China A-share statement fields, such as `{"income": ["total_revenue", "n_income"], "fina_indicator": ["roe"]}`; use `null` unless the strategy needs financial statement pre-filtering
- `optimizer`: optional, one of `"equal_volatility"` / `"risk_parity"` / `"mean_variance"` / `"max_diversification"` / `"turnover_aware"` / `null` (equal-weight by default)
- `optimizer_params`: optimizer parameters, such as `{"lookback": 60}`. `mean_variance` additionally supports `{"risk_free": 0.0}`; `turnover_aware` supports `{"risk_aversion": 1.0, "turnover_penalty": 0.5}` (L1 penalty on weight changes; tune to data frequency)
- `engine`: backtest engine, default `"daily"`. For options strategies, set `"options"` (requires `OptionsSignalEngine`)
- `position_adjustment`: **always state this explicitly** — the two modes produce different books from the same signals, and neither is right for every strategy.
  - `"rebalance"` executes every target change with market fills and weighted-average entry accounting. It also re-sizes whenever the held weight has drifted from the target, and a strategy restates its target on every bar, so a constant target means a fill on every bar: measured on a 40-bar rising series, a constant 20% target produced **40 fills instead of 1**, with the fees, slippage and transaction taxes that follow. Use `rebalance_mask` when the strategy has its own execution cadence.
  - `"hold"` keeps a same-direction position until it exits or reverses, so the weight drifts with price and a requested resize is **not executed**. Dropped requests are counted in the report as `dropped_target_adjustment_count`, with the first twenty listed, so a rebalance count that does not match the trade log is explained rather than silent.
  - Rule of thumb: `"rebalance"` when the target weight itself carries the strategy (optimizers, risk budgets, continuous scaling); `"hold"` when entries and exits carry it and the weight in between is incidental.
- `rebalance_mask`: optional execution schedule used only under `"rebalance"`. Use a pandas offset alias such as `"MS"`, `"W-FRI"`, or `"QS"`, or an explicit ISO-date list such as `["2026-01-02", "2026-02-02"]`. Each period/date selects the first aligned trading bar on or after it; ordinary bars HOLD even when the dense target is zero. An alias must not be finer than the aligned bar interval; `W-FRI` starts a Friday-anchored period and normally executes on the following Monday. Omit it to preserve every-bar execution. Do not combine it with `"hold"`.
- `rebalance_tolerance`: drift band around the target, as a fraction of it, used only under `"rebalance"`. A resize executes once the held weight has moved further than this from its target; a **changed** target breaches any sane band on its own, so target changes always execute. Default `0.0` means no band, and then the resize test is decided by the slippage width alone — measured on a constant 20% target over 60 bars, `0.0` produced 60 fills, `0.02` produced 12, and `0.05` produced 5 while the weight never left 0.21. Use `rebalance_mask`, not tolerance, to express a strategy's execution cadence. `0.05` is a reasonable starting point, not a recommendation with evidence behind it — it is your modelling choice and the report records the value the run used.
- `idea_id`: optional. Set it only when the run benches a strategy or factor idea of a research project; the backtest then records its metrics in that idea's bench history and links the run to it. `bench_type` (`"initial"` / `"periodic"` / `"manual"`, default `"manual"`) states whether the run counts towards decay monitoring, which reads only `initial` and `periodic` runs. Omit both for exploratory runs.
- `initial_cash`: default 1,000,000
- `commission`: market-specific, not a universal cost knob. For US stocks/ETFs,
  remove nonzero `commission`: the US engine refuses it because it is unused.
  Use `slippage_us` for per-side execution-price slippage (`0.0005` = 5 bps;
  default `0.0005`). US fees default to zero. Set `commission_per_share`,
  `commission_min` and sell-side `sec_fee_rate` on single-market US runs.
  For Python cash runs, keep `cash_execution.slippage_bps` consistent with
  `slippage_us` if both are supplied. Read the backtest result's
  `execution_costs` for the rates actually applied, including extra slippage.
  Cite metrics with the returned `metric_sources`; never copy a sample `rp/` path.
- Crypto: `commission` sets both fee sides unless `maker_rate` / `taker_rate` explicitly override that side. Bare spot pairs such as `BTC-USDT` do not pay funding by default. Perpetuals such as `BTC-USDT-PERP` include funding by default. Only a nonzero explicit `funding_rate` also opts a bare pair into a perpetual proxy assumption. `crypto_funding_pnl` in metrics reports the signed funding actually applied, separately from trade P&L.
- `hk_lot_sizes`: optional, Hong Kong only — `{"00700.HK": 100, "02800.HK": 500}`. HK board lots are set per issuer, so without this table every HK order is rounded to 100 shares and a name whose real lot is smaller than its target trades zero times. Codes match with or without leading zeros. Every symbol with no configured lot size uses 100 shares and is listed under `lot_assumptions` in the metrics, including runs without a table. Reports must identify these as assumptions rather than verified exchange lots.
- Argentina (BYMA `.BA` codes, e.g. `"YPFD.BA"`): use `"source": "yahoo"` and keep `"engine": "daily"`; `.BA` codes select the BYMA engine. Local shares can take their kind from Yahoo's descriptor (ARS, one-share lots as an assumption). Declare `ar_tick_table` as `"2024-07-04"`, `"2025-09-08-leader"` (leader panel / CEDEARs) or `"2025-09-08-general"`, or an instrument-specific `tick_table` / positive `tick_size`. These are explicit rule assumptions: choose the applicable table/panel for the window and split runs across rule changes; panel membership and effective dates are not inferred. `commission` is the brokerage rate; `ar_exchange_fee_rate`, `ar_fixed_fee` and `ar_slippage` add costs. Settlement is T+2 (T+1 from 2024-05-27) counted in observed trading sessions, an approximation rather than an official calendar. Settlement is not a ban on reselling acquired shares; CEDEAR credit dates still restrict exits, including terminal liquidation. `artifacts/cash_ledger.csv` reports each fill's cash flow and settlement session (`beyond_loaded_data` past the last bar). **CEDEARs** (e.g. `"AAPL.BA"`) must be declared: `"ar_instruments": {"AAPL.BA": {"kind": "cedear", "underlying": "AAPL", "ratio_history": [{"effective_date": "YYYY-MM-DD", "ratio": "20", "credit_date": "YYYY-MM-DD"}]}}`, with ratios from the issuer's notices. A `BYMA backtest configuration incomplete` error lists every missing key at once: ask the user for them rather than guessing. Report the `ar_data_basis` metric's labels (declared / vendor / assumption).
- `validation`: optional statistical validation after backtest completes. Omit to skip. Example:
  ```json
  "validation": {
    "monte_carlo": {"n_simulations": 1000},
    "bootstrap": {"n_bootstrap": 1000, "confidence": 0.95},
    "walk_forward": {"n_windows": 5}
  }
  ```
  - `monte_carlo`: permutation test — shuffles trade order to compute p-value (is Sharpe significantly better than random?)
  - `bootstrap`: resamples daily returns to compute Sharpe 95% confidence interval
  - `walk_forward`: splits equity curve into N windows, checks performance consistency
  - Each key is optional — include only the validations you want
  - Can also run standalone on past results: `python -m backtest.validation <run_dir>`

## Review Criteria

### Hard Gates (any failure → `passed=false`)

1. `artifacts/metrics.csv` exists and is non-empty
2. `artifacts/equity.csv` exists and is non-empty
3. `exit_code == 0` (backtest exits normally)
4. The `equity` column in `equity.csv` contains no `NaN` values
5. `trade_count > 0` (zero trades = signal bug)

### Scoring Rules

- Successful backtest + complete artifacts + at least 1 trade → `score ≥ 60` → **passed**
- Poor return / low Sharpe alone should not push the score below 60; they are optimization suggestions only
- `score ≥ 60` = `passed=true`

### Bug Categories (reduce the score)

1. **Zero trades** (`trade_count=0`): signal-logic bug, conditions may be too strict
2. **Late first trade** (first trade > 2 years after backtest start): data-filtering bug or overly long lookback window
3. **Capital utilization < 50%**: position-management bug, portfolio is flat most of the time
4. **Open position at the end** (positions still open when backtest ends): exit-signal timing bug
5. **Double delay** (`signal_engine.py` shifts its own signal): every fill lands one bar later than the strategy describes, because the engine already fills a signal set on bar `t` at the open of bar `t+1`

### `action_items` Format

If improvements are needed after evaluation, write `action_items`:
- Format: `"Change X from A to B"` or `"Add X logic in signal_engine.py"`
- Must be specific down to parameter values, file names, and function names
- At least 2 items
- Examples:
  - `"Change short MA from 5 to 10 days to reduce whipsaw signals"`
  - `"Add stop-loss: force close when loss exceeds 5%"`
  - `"Add volume filter in signal_engine.py: only trigger buy on high volume"`

## Cross-Market Strategies

When the user requests a backtest with codes from **different markets** (e.g. `["000001.SZ", "BTC-USDT"]`):
- Set `source: "auto"` in `config.json`
- The `CompositeEngine` handles calendar alignment, shared capital, and per-market rules automatically
- Use volatility-adjusted weights so high-vol assets (crypto) don't dominate the risk budget
- See the [cross-market-strategy](../cross-market-strategy/SKILL.md) skill for per-market parameters, vol-adjustment, and example code

## Supporting Files

- [examples.md](examples.md) — example call sequence

## Post-backtest attribution

Run this section only when the user requests attribution, robustness analysis, or a comprehensive research report. A request to run a backtest ends with its results, validation warnings, and limitations. Strategy correctness and SignalEngine compliance take priority.

Classify the strategy before selecting layers. An at-risk strategy has Sharpe ≤ 0.5 or MaxDD ≥ 40% and uses Layer 1 plus Layer 4 for failure diagnosis. A sub-optimal strategy has Sharpe ≤ 1.0 or MaxDD ≥ 20% and uses all applicable layers. A healthy strategy uses Layer 1 plus Layer 2 for scalability. If the user explicitly requests full analysis, run all four layers.

### Layer 1 — Trade Attribution

If `artifacts/trades.csv` exists, read exit rows when an `event` column exists. Include zero-PnL exits. Only files without `event` use the legacy `pnl != 0` convention. Report top-five winners and losers with code, side, timestamp, PnL, return, holding days, and reason. Check profitability after removing the top five winners. Break down exit reasons by count, total PnL, average PnL, and win rate. Group holding periods into short (<3 days), medium (3–20 days), and long (>20 days).

### Layer 2 — Beta Regression

Keep the requested buy-and-hold series as the primary benchmark when specified. For a market comparison longer than 60 trading days, fetch the separate market benchmark with `get_market_data`. Use CSI 300 (`000300.SH`) for A-shares, S&P 500 (`SPY`) for US equities, and BTC (`BTC-USDT`) for crypto. For mixed markets, use the majority market by trade count or an equal-weighted composite when no market exceeds 50%. Compute strategy daily returns from `artifacts/equity.csv` and report annualized alpha, beta, R², and alpha t-statistic. If `|t| < 2`, state that returns are not statistically distinguishable from benchmark exposure. Load `performance-attribution` for comprehensive factor attribution.

### Layer 3 — Regime Analysis

For a backtest longer than one year with benchmark data, load `correlation-analysis` and follow its regime classification rules. Report trades, win rate, total PnL, and average PnL per trade for each regime. Flag when one regime contributes more than 60% of total profit.

### Layer 4 — Monte Carlo Permutation Test

If `artifacts/validation.json` contains `monte_carlo`, report actual Sharpe, its p-value, actual maximum drawdown, and its p-value. When a p-value exceeds 0.05, state that performance is not statistically distinguishable from random trade ordering.

Before output, check that every conclusion is tied to an artifact or tool result, layers do not contradict each other, and the strategy's primary risk is disclosed. Load `backtest-diagnose` for code-level diagnosis when strategy logic bugs are suspected.
