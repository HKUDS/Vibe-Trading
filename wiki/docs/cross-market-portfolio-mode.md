# Opt-in cross-market USD portfolio mode

The additive `backtest.cross_market` ledger coordinates independent long-only
US, India and HK equity engines. Existing BaseEngine/CompositeEngine and CLI
defaults are unchanged. `run_single_market(engine, ...)` delegates to the exact
existing pipeline; the explicit USD mode is a separate API.

```python
config = {
    "markets": {"us": {"weight": 0.4}, "in": {"weight": 0.3}, "hk": {"weight": 0.3}},
    "rebalance": "weekly", "base_currency": "USD",
}
```

Pass matching `NativeSleeve` objects to `run_portfolio(config, sleeves, fx,
initial_usd, start, end)`. Each sleeve receives its original native equity
engine, zero initial cash, daily OHLCV bars indexed by explicit UTC opens,
`close_at` timestamps, a known-at UTC target matrix and the B3 calendar/session
hook. India continues to use IndiaEquityEngine's T+1 and price-band logic and
cost stack; this patch does not redefine its fees or implement an NSE calendar.
The HK opt-in `DatedHKEngine` supplies dated bilateral rounded stamp duty and
caller-provided board lots. Its warned missing-lot fallback is one share; the
original GlobalEquityEngine default is unaffected.

## Clock, capital and FX contract

- Weights are positive, finite and sum to one; rebalance is weekly, base is USD.
  Short/leverage/hedged portfolios are rejected rather than approximated.
- A UTC event union observes each open/close only when it occurs. Orders execute
  only at that sleeve's real eligible opens. Missing/closed bars cannot execute;
  their last observed mark is retained. No opening order sees its future close.
- Targets carry their information-availability instant. Only strictly earlier
  targets are usable at an open. The weekly capital budget is set from marks
  available at the first event of that ISO week, not a later US close.
- Cash transfers use positive local-units-per-USD observations indexed by
  `available_at`; divide local values to USD and multiply USD funding to local.
  The book forward-fills only prior available quotes and fails for missing/stale
  FX. The caller must source and document actual publication semantics.
- Donor sleeves reduce holdings through their native engine to free cash.
  Only free cash can transfer. Recipients wait for funds and their next own
  market open; later US sales cannot finance an earlier HK fill. Unallocated
  money stays in a USD reserve, with zero interest and no implicit borrowing.
- No FX spread/transfer fee model is invented. Those costs require a separately
  reviewed contract. The output explicitly describes unhedged marking.
- Output contains daily union-session USD equity, local/USD sleeve values,
  signed transfers with rates, cumulative contribution to return excluding
  capital flows, total return, max drawdown and zero-risk-free daily Sharpe.
  Annualisation is 252 observations/year. Terminal positions are marked; no
  out-of-session or settled-before-allowed terminal sales are synthesized.

## Review boundaries

This is daily long-only equity orchestration, not an intraday broker executor.
Calendar hooks are mandatory. Jamal must confirm the India B3 hook/interface;
the tests retain the native India cost and settlement model but do not assert
that a new NSE holiday inventory has been certified. No third-party board-lot
dataset or real price/credential artifact is bundled. No provider is contacted
by the engine and no broker, MCP, protected agent or deployment code is changed.

Run `pytest agent/tests/test_cross_market_portfolio_mode.py -q`. Synthetic
accounting fixtures are labelled as such; any dated empirical sample is a
separate research handoff and must disclose universe, adjustment and FX inputs.
Rollback consists of removing the additive modules and this documentation;
existing entry points remain intact. Contributions require DCO sign-off and
maintainer review before merge.

## Dated illustrative sample: November 29, 2026

The separate IndicatorLab research handoff uses 40% US / 30% India / 30% HK,
weekly funding, native engine costs and forward-only USD conversion. It contains
ten US names, ten NSE names and a dated 95-name HK snapshot, not historical full
S&P 500/NIFTY 100/HSI membership. With USD 1,000,000 initial capital, the
2016-01-01 through 2026-10-31 sample produced USD Sharpe 1.293 and total return
480.43%. The separate 2022-01-01 through 2026-10-31 sample produced Sharpe 0.918
and return 71.63%. Both are **provisional illustrations**, not the team's final
strategy or evidence of an investable edge.

The published India live-calendar map covers November 24 through December 31,
2026, outside this sample. The sample therefore uses observed vendor weekdays
at regular hours and excludes unverified weekend sessions. A reviewed historical
NSE session map and Jamal's interface acceptance remain necessary for joint B3/B6
acceptance. The caller's calendar hook supports explicit special sessions and
must reject dates outside reviewed coverage. India total-return-adjusted OHLC,
US split-adjusted OHLC plus dividend cash, HK cached nominal prices, current
historical lots and assumed next-UTC-day FX availability further limit direct
comparability. FX conversion spreads and personal taxes are not modeled.

Only aggregate derived results belong in the separate research handoff; no
vendor prices or private target arrays are included in this upstream patch.
