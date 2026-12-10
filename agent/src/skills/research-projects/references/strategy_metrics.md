# Strategy Evaluation Metrics

This document defines strategy-specific evaluation metrics that supplement the factor-focused IC/IR metrics in `decay_thresholds.md`. Factor-type artifacts use IC ratio, IR, and IC positive ratio as primary metrics. Strategy-type artifacts use risk-adjusted return metrics as defined below.

## 1. Strategy Evaluation Metrics

### 1.1 Primary Metrics

| Metric | Formula | Healthy | Warning | Decayed | Critical |
|--------|---------|---------|---------|---------|----------|
| Sharpe Ratio | (R - Rf) / sigma | > 1.0 | 0.5 - 1.0 | 0.0 - 0.5 | < 0.0 |
| Sortino Ratio | (R - Rf) / sigma_downside | > 1.5 | 1.0 - 1.5 | 0.5 - 1.0 | < 0.5 |
| Calmar Ratio | Annual Return / Max Drawdown | > 2.0 | 1.0 - 2.0 | 0.0 - 1.0 | < 0.0 |
| Max Drawdown | peak-to-trough decline | < 15% | 15% - 25% | 25% - 40% | > 40% |

### 1.2 Secondary Metrics

| Metric | Formula | Healthy | Warning | Decayed | Critical |
|--------|---------|---------|---------|---------|----------|
| Win Rate | winning trades / total trades | > 55% | 45% - 55% | 35% - 45% | < 35% |
| Profit Factor | gross profit / gross loss | > 1.5 | 1.2 - 1.5 | 1.0 - 1.2 | < 1.0 |
| Avg Trade Duration | mean holding period in bars | per strategy type | -- | -- | -- |

### 1.3 Metric Definitions

**Sharpe Ratio**: The excess return per unit of total risk. Uses annualized return minus the risk-free rate, divided by annualized standard deviation of returns. The primary metric for strategy health assessment.

```
Sharpe = (R_annual - Rf_annual) / sigma_annual
```

Where R_annual is the annualized portfolio return, Rf_annual is the annualized risk-free rate, and sigma_annual is the annualized standard deviation of daily returns multiplied by sqrt(252).

**Sortino Ratio**: Similar to Sharpe but penalizes only downside volatility. More appropriate for strategies with asymmetric return distributions.

```
Sortino = (R_annual - Rf_annual) / sigma_downside_annual
```

Where sigma_downside is the standard deviation of negative daily returns only.

**Calmar Ratio**: Annualized return divided by the maximum drawdown over the evaluation period. Captures the return-to-drawdown tradeoff.

```
Calmar = R_annual / |MaxDD|
```

Where MaxDD is the largest peak-to-trough decline expressed as a negative decimal.

**Max Drawdown**: The largest peak-to-trough decline in portfolio value during the evaluation period.

```
MaxDD = min over t of (V_t - max(V_0..V_t)) / max(V_0..V_t)
```

**Win Rate**: The fraction of closed trades that produced a positive return.

```
Win Rate = count(trades with PnL > 0) / count(all closed trades)
```

**Profit Factor**: The ratio of total gross profit to total gross loss across all closed trades.

```
Profit Factor = sum(positive PnL) / |sum(negative PnL)|
```

**Avg Trade Duration**: The mean number of bars (trading days) between entry and exit across all closed trades. This metric has no universal threshold; it is evaluated relative to the strategy's stated holding horizon.

### 1.4 Evaluation Priority

When evaluating a strategy backtest, check metrics in this order:

1. **Sharpe Ratio** -- primary gate; must exceed 0.5 for the artifact to be considered alive
2. **Max Drawdown** -- risk tolerance gate; must be below 30% for the artifact to be considered alive
3. **Sortino Ratio** -- secondary confirmation of risk-adjusted performance
4. **Win Rate and Profit Factor** -- additional context for strategy characterization

A strategy fails the minimum threshold if Sharpe < 0.5 OR Max Drawdown > 30%.

## 2. Strategy Decay Monitoring

### 2.1 How Strategy Decay Differs from Factor Decay

Factor decay and strategy decay use different primary signals:

| Aspect | Factor Decay | Strategy Decay |
|--------|-------------|----------------|
| Primary metric | IC ratio (rolling / baseline) | Sharpe ratio (rolling / baseline); absolute rolling Sharpe when no baseline comparison is possible |
| What decays | Predictive power of the factor | Risk-adjusted return of the strategy |
| Detection speed | Fast (IC is computed per period) | Slower (Sharpe requires return accumulation) |
| Additional signals | IC positive ratio drop | Drawdown depth increase, win rate drop, trade frequency change |

### 2.2 Strategy-Specific Decay Signals (planned, not evaluated by the tools)

`project_write` action `scan` and `project` action `decay_check` evaluate only the Sharpe signal today. These additional signals are worth checking by hand:

| Signal | Description | Threshold |
|--------|-------------|-----------|
| Increasing drawdown depth | Rolling max drawdown is deepening over successive windows | Each window deeper than the last for 3+ windows |
| Decreasing win rate | Rolling win rate is declining | Drop of > 10 percentage points from baseline |
| Increasing trade frequency | Number of trades per period is rising without return improvement | > 50% increase in trade count with flat or lower Sharpe |
| Decreasing profit factor | Rolling profit factor is declining | Drop below 1.0 (net losing) |

### 2.3 Strategy State Transition Rules

Strategies use the same state machine as factors (`DecayEvaluator.should_transition`), applied to the strategy signal from `decay_thresholds.md`:

| Transition | Condition | Consecutive Requirement |
|------------|-----------|------------------------|
| active -> monitoring | WARNING or worse | 3 consecutive readings |
| monitoring -> decayed | DECAYED or worse | 2 consecutive readings |
| monitoring -> active | HEALTHY | 1 reading (recovery) |
| decayed -> disabled | CRITICAL | 3 consecutive readings |
| disabled -> active | Manual enable via `project_write` action `enable` | -- |

The signal is the Sharpe ratio (rolling / baseline, thresholds 0.7 / 0.5 / 0.3) when at least 10 finite Sharpe readings exist and the baseline is positive; otherwise the absolute rolling Sharpe (1.0 / 0.5 / 0.0). A steady Sharpe of 0.8 therefore stays HEALTHY, and a fall from 3.0 to 1.1 reads DECAYED. Drawdown conditions are planned, not implemented.

### 2.4 Combined Metric Evaluation

When several metrics are passed to `evaluate_decay`, the worst signal determines the overall state, so one deteriorating metric cannot be masked by others. For strategies the tools currently pass only the Sharpe signal.

## 3. Benchmark Comparison

Strategy metrics should be evaluated in context by comparing against relevant benchmarks.

### 3.1 Required Benchmarks

| Benchmark | Purpose | When to Use |
|-----------|---------|-------------|
| Buy-and-hold | Baseline return of the target universe | Always |
| Risk-free rate | Reference for Sharpe/Sortino computation | Always |
| Equal-weight portfolio | Naive diversification baseline | Multi-instrument strategies |

### 3.2 Optional Benchmarks

| Benchmark | Purpose | When to Use |
|-----------|---------|-------------|
| Existing strategies in same category | Relative performance comparison | When similar strategies exist in the store |
| Market index (SPY, CSI 300, etc.) | Broad market comparison | Universe-specific |
| Inverse strategy | Check if the strategy is just shorting the market | When Sharpe is negative |

### 3.3 Comparison Metrics

When comparing a strategy against a benchmark, compute:

- **Excess return**: Strategy annual return minus benchmark annual return
- **Information ratio**: Excess return divided by tracking error (standard deviation of excess returns)
- **Beta**: Strategy return sensitivity to benchmark return
- **Alpha**: Strategy return minus (Rf + Beta * (Benchmark return - Rf))

A strategy with positive excess return and Information Ratio > 0.5 provides value beyond the benchmark.

## 4. Rolling Window Configuration

The tools do not use calendar windows. Baseline and rolling Sharpe are the means of the oldest 5 and newest 5 `initial`/`periodic` bench rows; `manual` reruns are excluded. Horizon-specific windows (60/120/252 trading days) and minimum trade counts are planned, not implemented — check the trade count of a backtest by hand before trusting its Sharpe.

## 5. Configuration

All thresholds in this document come from the `DecayThresholds` dataclass in `src/projects/decay.py`. They apply to every idea: there are no per-idea threshold overrides.
