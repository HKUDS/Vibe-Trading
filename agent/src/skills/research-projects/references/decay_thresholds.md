# Decay Monitoring Thresholds

## State Machine

```
created → benching → active → monitoring → decayed → disabled
                        ↑           │
                        └───────────┘ (recovery: IC ratio > 0.7)
```

## Decay Signal Evaluation

Each metric is evaluated independently. The **worst** signal across all provided metrics determines the overall decay signal.

| Metric | Healthy | Warning | Decayed | Critical |
|--------|---------|---------|---------|----------|
| IC Ratio (rolling/baseline) | > 0.7 | 0.5 – 0.7 | 0.3 – 0.5 | < 0.3 |
| IR (rolling window) | > 1.0 | 0.5 – 1.0 | 0.1 – 0.5 | < 0.1 |
| IC Positive Ratio | > 55% | 45% – 55% | 35% – 45% | < 35% |
| Sharpe Ratio (strategy, rolling/baseline) | > 0.7 | 0.5 – 0.7 | 0.3 – 0.5 | < 0.3 |
| Sharpe (strategy, absolute; only when no Sharpe ratio) | > 1.0 | 0.5 – 1.0 | 0.0 – 0.5 | < 0.0 |

A strategy is judged against its own history: the Sharpe ratio is used when there are at least 10 finite Sharpe readings (so the oldest-5 and newest-5 windows are disjoint) and the baseline Sharpe is positive. Otherwise the absolute rolling Sharpe is used, so a strategy that has always lost money still reads CRITICAL.

## State Transition Rules

| Transition | Condition | Consecutive Requirement |
|------------|-----------|------------------------|
| active → monitoring | WARNING or worse | 3 consecutive scan readings |
| monitoring → decayed | DECAYED or worse | 2 consecutive scan readings |
| monitoring → active | HEALTHY | 1 reading (recovery) |
| decayed → disabled | CRITICAL | 3 consecutive readings — not reached by the scan, which covers only `active` and `monitoring` ideas; disable by hand with `project_write` action `disable` |
| disabled → active | Manual `project_write` action `enable` | — |

A reading is one decay snapshot, written by each applied scan. The scan needs at least 3 `initial`/`periodic` bench rows per idea; below that it reports `insufficient_data` and records nothing for the idea. A user-owned idea's transition is reported (`recommended_transition`, `held: user-owned`) and not applied by the model.

## Trigger Modes

1. **Manual**: Agent calls `project_write` with `action="scan"` (and optionally `universe`, `kind`, `project_id`, `dry_run`)
2. **Scheduled**: a scheduled-research job the user creates, whose prompt re-benches and runs the scan (see `scheduled_decay_scan.md`)

`alpha_bench` does not write decay snapshots, and the scan never runs a backtest: new readings come from idea-tagged backtests (`config.json` `idea_id` with `"bench_type": "periodic"`).

## Baseline Calculation

- Baseline = mean of the oldest 5 `initial`/`periodic` bench rows; rolling = mean of the newest 5 (`manual` rows are excluded)
- IC ratio = rolling_ic_mean / baseline_ic_mean; Sharpe ratio = rolling_sharpe / baseline_sharpe — each only with ≥ 10 finite readings and a positive baseline

## Configuration

All thresholds come from the `DecayThresholds` dataclass in `src/projects/decay.py` and apply to every idea; there are no per-idea overrides.
