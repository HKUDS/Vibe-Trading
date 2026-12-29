---
name: alpha-zoo
description: "Inspect a named formula or browse and bench Alpha101, GTJA 191, Qlib 158 and classical factors."
category: research
tools: [alpha_zoo, alpha_bench, factor_analysis, backtest]
---
# Alpha Zoo

For a named formula such as Alpha101 #101, call `alpha_zoo(action="get_alpha",alpha_id="alpha101_101")` for its implementation metadata, then load **factor-research** to save the requested bounded comparison in Projects. A comparison of one named factor against close-price ranking does not require listing all 101 formulas or rebuilding the long market CSV through quantlib. Keep the user's dates and holdout inside that window. The factor-research entry documents how a fixed rank(close) expression can be the baseline and #101 the added candidate.

Alpha #101 is `(close-open)/(high-low+0.001)`, without an implicit negative sign or outer rank. The author's [paper](https://arxiv.org/pdf/1601.00991) gives the formula on PDF page 15 and calls it a delay-1 momentum alpha on page 4. A library theme tag does not change its operations or sign. The comparison engine's cross-sectional ranking is a portfolio-construction step; do not describe it as part of the paper's formula. Any deliberate inverse is a separate candidate and must be labelled as such.

For historical short-cost replay, `alpha_bench` accepts `costs.locates` with one row per execution day and symbol. Example row `{"symbol":"AAPL.US","day":"2026-01-05","available":30,"rate":0.03,"recalled":false}`. Shares limit the short before participation and fees. Keep unknown availability or fee distinct from zero. A recall may remain pending. No broker locate is requested.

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

When the user asks about prebuilt cross-sectional alphas — Kakushadze 101, GTJA 191, Qlib 158, Fama-French / Carhart — or wants to bench a whole zoo on an investable universe (CSI 300, S&P 500, NIFTY 100, Hang Seng Index), this skill orients you. The zoo is the curated library; the bench is the evaluator.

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

## Reproduce a named formula in a research project

For Alpha101 #101 the expression is (close-open)/(high-low+0.001), with the constant in price units. Inspect alpha101_101 metadata and the available source before claiming equivalence. For a saved comparison against another factor use research-projects and factor-search/v1 with the named ID. Use a complete saved daily market_result, the original cost and a frozen holdout. Do not pass the long market CSV as a single-date-index matrix. Newly generated expressions use the bounded operator set described in factor-research. Preserve a source or implementation limitation when an operator is absent.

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
- **Lookahead is banned in the operator set.** `delta(df, d)` requires `d >= 1`; the negative-shift `Ref(df, -n)` form does not exist. The bundled operator checks enforce this before computation.
- **Benchmark universes are `csi300`, `sp500`, `nifty100`, and `hsi`.** Unknown universe names are rejected. `btc-usdt` is recognized but cannot be benched: it is single-asset, and cross-sectional IC needs at least two instruments.
- **Fundamental factors (`fund:*` columns) need `sp500`.** They use point-in-time SEC US filings. On other universes they are excluded and listed in `universe_excluded`; if every selected alpha needs them, the tool errors before loading data.
- **S&P 500 and NIFTY 100 results are survivorship-biased** because both universes use current constituents. Cite `meta.requested_instruments`, `meta.fetched_instruments`, `meta.missing_instruments` and `meta.data_availability` with any S&P 500 or NIFTY 100 ranking. HSI uses a dated official snapshot and also has survivorship bias. Include the roster date and price coverage.
- **Do not expose absolute filesystem paths in agent output.** The bench tool writes to `~/.vibe-trading/reports/` by default; refer to it by that shorthand, not by the resolved absolute path.
- **`alpha_zoo` is read-only.** `alpha_bench` writes a single HTML file per run — no scratch state elsewhere.

## Common Pitfalls

- Filter mismatch on `list_alphas`: theme / universe must match the alpha's declared metadata exactly (e.g. `equity_cn`, not `cn` or `china`).
- Calling `alpha_bench` with both `alpha_id` and `zoo` set — they are mutually exclusive; pick one.
- Empty registry (`loaded=0`) means no zoo modules are populated yet; treat it as "zoos pending W3 porting" rather than a bug.

## Reference

- Operator and formula inspection: use `alpha_zoo(action="get_alpha",alpha_id=...)` for registered metadata. The repository document `docs/alpha-zoo/spec.md` is not a bundled reader resource.
- Registry contract: `src/factors/registry.py` (frozen; do not modify)
- IC / layered NAV math: `src/factors/factor_analysis_core.py`
