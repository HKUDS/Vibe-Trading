---
name: alpha-zoo
description: "Browse and bench the bundled alpha libraries (Alpha101, GTJA 191, Qlib 158, Fama-French). Use to list alphas, read an alpha's metadata or run IC/IR on a whole zoo."
category: research
tools: [alpha_zoo, alpha_bench, factor_analysis, backtest]
---
# Alpha Zoo

## Daily Alpha Zoo portfolios

For a long-only daily basket in one US, mainland Chinese or HK equity market, call
`backtest(alpha_strategy={"alpha_ids":["alpha101_012","alpha101_101"],"codes":["AAPL.US","MSFT.US","GOOG.US"],"start_date":"2023-01-03","end_date":"2025-12-31","top_n":1,"rebalance":"weekly"})`.
Use verified identifiers and a complete aligned OHLCV panel. Set explicit ETF symbols and HK board lots where applicable.
For raw local bars, supply `actions` with verified ex-dates and dividend `pay_date` when known.
For `local` or `paper_raw`, use `action_reference` only with a complete independent source. Supply source, source_sha256, codes, start, end and actions in native units. Never copy the primary feed or invent missing reference events. Resolve mismatches before interpreting performance.
Unscheduled dividends remain receivables. Check the exchange calendar even when all symbols align.
Specify signed weights with method `explicit` or use `equal`, `ic` or `icir`. Include the chosen project idea_id when known.
Keep the returned run_id and report_sha256 for Research Lab and Paper. Inspect execution.jsonl and account.csv.
A factor screen or in-sample result alone cannot establish out-of-sample performance.

## Purpose

When the user asks about prebuilt cross-sectional alphas — Kakushadze 101, GTJA 191, Qlib 158, Fama-French / Carhart — or wants to bench a whole zoo on an investable universe (CSI 300, S&P 500, NIFTY 100), this skill orients you. The zoo is the curated library; the bench is the evaluator.

## Tools Available

| Tool | When to use |
|------|------|
| `alpha_zoo` | Browse the library. `action=list_alphas` to enumerate (filterable by zoo / theme / universe), `action=get_alpha` for one alpha's metadata, `action=health` for registry load status. |
| `alpha_bench` | Run IC / IR on one alpha or a whole zoo over a universe + period. Emits an HTML report. |
| `factor_analysis` | Ad-hoc factor evaluation from a user-supplied factor CSV + return CSV. Use this when the user has their own factor (not in the zoo). |

## Decision Tree

- "list all momentum alphas" → `alpha_zoo` with `action=list_alphas, theme=momentum`.
- "show me gtja191_001" → `alpha_zoo` with `action=get_alpha, alpha_id=gtja191_001`.
- "bench all of GTJA 191 on CSI 300 from 2020 to 2024" → `alpha_bench` with `zoo=gtja191, universe=csi300, period=2020-2024`.
- "bench Alpha101 on NIFTY 100 for 2024" → `alpha_bench` with `zoo=alpha101, universe=nifty100, period=2024-2024`.
- "is the registry healthy" → `alpha_zoo` with `action=health` — surfaces `loaded`, `failed`, and per-error reasons.
- User uploads `my_factor.csv` → `factor_analysis` (zoo tools are for prebuilt alphas only).

## Zoo Inventory

| Zoo | Description | Approx. count |
|------|------|------|
| `kakushadze101` | Formulaic alphas from Kakushadze's 2015 paper. Mix of momentum, reversal, volume, and microstructure. | ~101 |
| `gtja191` | Guotai Junan 191 alphas — A-share focused cross-sectional factors. | ~191 |
| `qlib158` | Microsoft Qlib's 158 alpha factors — features tuned for ML pipelines. | ~158 |
| `classical` | Fama-French 3/5-factor + Carhart momentum. | <10 |

Counts are nominal; check `alpha_zoo action=health` for the live count currently loaded.

## Constraints

- **No per-stock per-date factor values are surfaced to the agent.** IC results are aggregate stats (mean / std / IR / positive-ratio); the HTML report shows top-N by IR plus formulas, never the underlying panel.
- **Lookahead is banned in the operator set.** `delta(df, d)` requires `d >= 1`; the negative-shift `Ref(df, -n)` form does not exist. See `docs/alpha-zoo/spec.md` for the full operator catalogue.
- **Benchmark universes are `csi300`, `sp500`, and `nifty100`.** Unknown universe names are rejected. `btc-usdt` is recognized but cannot be benched: it is single-asset, and cross-sectional IC needs at least two instruments.
- **Fundamental factors (`fund:*` columns) need `sp500`.** They use point-in-time SEC US filings. On other universes they are excluded and listed in `universe_excluded`; if every selected alpha needs them, the tool errors before loading data.
- **S&P 500 and NIFTY 100 results are survivorship-biased** because both universes use current constituents. Cite `meta.requested_instruments`, `meta.fetched_instruments`, `meta.missing_instruments` and `meta.data_availability` with any S&P 500 or NIFTY 100 ranking.
- **Do not expose absolute filesystem paths in agent output.** The bench tool writes to `~/.vibe-trading/reports/` by default; refer to it by that shorthand, not by the resolved absolute path.
- **`alpha_zoo` is read-only.** `alpha_bench` writes a single HTML file per run — no scratch state elsewhere.

## Common Pitfalls

- Filter mismatch on `list_alphas`: theme / universe must match the alpha's declared metadata exactly (e.g. `equity_cn`, not `cn` or `china`).
- Calling `alpha_bench` with both `alpha_id` and `zoo` set — they are mutually exclusive; pick one.
- Empty registry (`loaded=0`) means no zoo modules are populated yet; treat it as "zoos pending W3 porting" rather than a bug.

## Reference

- Operator catalogue: `docs/alpha-zoo/spec.md`
- Registry contract: `src/factors/registry.py` (frozen; do not modify)
- IC / layered NAV math: `src/factors/factor_analysis_core.py`
