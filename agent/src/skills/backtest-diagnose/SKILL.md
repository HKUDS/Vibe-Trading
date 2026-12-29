---
name: backtest-diagnose
description: "Diagnose a failed or underperforming backtest, find the root cause and fix it. Use when a backtest errors or its results look wrong."
category: tool
tools: [backtest, project_write, research_lab]
---

# Backtest Diagnosis

For an existing report's startup-date sensitivity, short-history or future-data question, use the saved run's Research Lab `walk_forward` with `history_audit=true`. Use only the unchanged strategy constructor parameter candidate when the user requests a diagnostic rather than parameter selection. The `strategy-generate` section **Inspect an existing strategy before continuing** documents the request fields. This produces saved boundary, prefix and history checks; chart inspection alone cannot answer the question. For capital scaling use the existing `cost_sensitivity` scenarios and `initial_cash` rather than editing the original run.

Keep any separately rerun cases in direct child directories of the current run, such as `full_warmup` and `short_warmup`, so the report catalog can open both pinned variants. Keep the original report and source files unchanged.

For a report verification package use `read_run_artifact(run_dir=selected_run, artifact="verification")`. It verifies the card and declared files, then returns the same allowlisted report-only package shown in strategy stages. Save or pass the returned `json` unchanged to `verify-report/v1` when requested. Its digest verifies report integrity; it contains no licensed prices or strategy text and cannot rerun an experiment. Research Lab `replay` is for registered replay cases, not an exporter for an arbitrary report.

For a correction to report wording alone, inspect the selected document and the exact original receipt fields needed for that claim. A study's `input_hashes.source_card_sha256` identifies its source card; source metadata establishes whether a volume unit was recorded. Preserve an unknown historical unit rather than infer it from a different or newer quote receipt. Save a corrected copy and read it back. Do not rerun the strategy or audit every other ledger when the user only asked to fix the source pin or a unit statement; the broader diagnostic steps below apply to an actual backtest error or disputed calculation.

For a small correction in a large text report, `edit_file(path=original,old_text=exact_unique_text,new_text=correction,output_path=new_same_suffix_path)` creates an unused copy under the existing write policy and preserves the original. Then edit that copy for any additional targeted changes. Keep edits small instead of regenerating an unchanged long document. Copies refuse symbolic links, existing targets and credential-bearing text; authenticated Web downloads still require a current-run safe report with no private paths. Remove private machine paths explicitly in a shareable copy, retaining source report links and digests.

## Overview

Use this skill when a user reports that a backtest failed, raised an error, or produced poor results.

## Diagnostic Workflow

1. **Read existing artifacts**: use `read_file` to inspect `artifacts/metrics.csv`, `equity.csv`, and `trades.csv`
2. **Read the code**: use `read_file` to inspect `code/signal_engine.py` and `config.json`
3. **Classify the issue**: determine the root cause using the error taxonomy below
4. **Apply the fix**: use `edit_file` to modify the code, then rerun the backtest
5. **Verify the fix**: use `read_file` to inspect the new `metrics.csv`

## Error Taxonomy

### Runtime Errors (`exit_code != 0`)

| Error Type | Common Cause | Fix |
|---------|---------|---------|
| KeyError | DataFrame column-name mismatch | Check the actual column names in `data_map` |
| IndexError | Empty data or insufficient length | Add length checks |
| TypeError | Incorrect signal type | Ensure the return value is `pd.Series` |
| ImportError | Package or optional extra not installed | Do not install packages from a run. Rewrite the strategy with installed libraries, or tell the user which package or extra is missing |

### Logic Bugs (Backtest Succeeds but Results Are Abnormal)

1. **Zero trades** (`trade_count=0`): signal-logic bug. Conditions are too strict, so the signal stays at 0. Check whether entry and exit logic is reasonable, and inspect the signal series to confirm it is not all zeros.
2. **Late trades** (first trade occurs more than 2 years after the backtest start): data-filtering bug. The lookback window may be too long, or the initial data segment may have been dropped. Shorten the window or check whether `dropna` is too aggressive.
3. **Capital utilization < 50%** (mostly in cash): position-sizing bug. Signal triggers may be too sparse, or the position-sizing logic may be wrong.
4. **Open position at the end** (a position still exists when the backtest ends): exit-timing bug. Forced liquidation may be missing, or exit logic does not cover the final segment.
5. **Unexpected excess return**: check `benchmark_label` in the run metrics and the warnings in `run_card.json`. An omitted benchmark uses the evaluated symbols’ equal-weight returns. Set `"benchmark": "auto"` to request a market reference, or supply an explicit ticker. If no common default applies or the reference lacks usable data, the run records the equal-weight fallback. Either benchmark is bought at the open of the first evaluated bar (each basket symbol at its first traded open), the price the engine fills the strategy at, and held to the last close, so a fully invested strategy differs from buy-and-hold on that bar only by its costs.

### Data Errors

| Symptom | Root Cause | Fix |
|------|------|---------|
| No data fetched | Invalid API token or code issue | Check `config.json` |
| Too little data | Date range too narrow | Expand the date range |

### Data-Source Error Ignore List

If you encounter the following keywords, **do not modify the code**. The problem is on the data-provider side:
- a provider-side "no data available" response
- `rate limit`
- `API limit`
- `daily limit`
- `Information` (common in Tushare API responses)

These issues require the user to check the API token, switch data sources, or wait for the quota to reset.

## Hard-Gate Checklist

1. `artifacts/metrics.csv` exists and is non-empty
2. `artifacts/equity.csv` exists and is non-empty
3. `trade_count > 0` (`0` trades means a signal bug)
4. The equity series contains no `NaN`
5. `exit_code == 0`

## Evidence hookup

This Hard-Gate Checklist is also the evidence ingestion gate for research-project regime evidence: a run failing any gate produces **no evidence rows** — never partial rows — and is skipped with a stable machine-readable token (`hard-gate:exit-nonzero`, `hard-gate:metrics-missing`, `hard-gate:zero-trades`, `hard-gate:equity-empty`, `hard-gate:equity-nan`). Diagnose and fix the failing gate as usual, rerun the backtest, then repopulate the evidence cache with `project_write` action `refresh_evidence` so the fixed run becomes queryable evidence. See the `research-projects` skill for the manifest format and the full gate list.

## Fixing Principles

- Use **edit_file** to make precise code fixes (old_text must match exactly once: add surrounding context, or pass replace_all=true) instead of rewriting the entire file with `write_file`, unless the structure is fundamentally broken
- Fix the bug only, do not change strategy logic unless the user explicitly asks
- Fix one issue at a time, and rerun the backtest immediately after each fix
- Limit yourself to at most 3 repair iterations

## Post-Fix Validation Rules

After modifying `signal_engine.py`, you must confirm:
1. **AST syntax passes**: `bash("python -c \"import ast; ast.parse(open('code/signal_engine.py').read()); print('OK')\"")`
2. **Contains `class SignalEngine`**: the file must define `class SignalEngine`
3. **Contains `def generate`**: the class must contain a `def generate` method
4. **Rerun the backtest**: after the fix, rerun the backtest and verify the results

## `action_items` Writing Rules

After diagnosis, output actionable improvement suggestions:
- Format: `"Change X from A to B"` or `"Add X logic in signal_engine.py"`
- Be specific about parameter values, filenames, and function names
- Provide at least 2 items
- Examples:
  - `"Change RSI threshold from 30 to 25 in signal_engine.py line 42"`
  - `"Add signals = signals.fillna(0) after signal calculation to prevent NaN propagation"`
  - `"Add a volume filter: skip buy signals when volume is below the 20-day average"`
