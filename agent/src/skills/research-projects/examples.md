# Research Projects: Example Workflows

## Example 1: Paper to Factor

**Scenario**: Extracting a momentum factor from Jegadeesh and Titman (1993), "Returns to Buying Winners and Selling Losers."

### Phase 1: INGEST

```
read_document(paper_path="papers/jegadeesh_titman_1993.pdf")
```

Output: full text extracted. Classification: **factor-research**.

Key information extracted:
- Methodology: sort stocks by past 3-12 month returns, buy winners, sell losers
- Formula: `R_mom = cumulative_return(t-12, t-1)` with 1-month skip
- Variables: past returns, skip period, formation period
- Universe: US equities (NYSE/AMEX/NASDAQ)
- Reported performance: ~1% monthly excess return

### Phase 2: EXTRACT

Structured extraction:

```python
factor_def = {
    "name": "momentum_12_1",
    "formula_latex": "R_{mom} = \\prod_{i=t-12}^{t-1}(1 + r_i) - 1",
    "variables": {
        "formation_period": 12,
        "skip_period": 1,
        "return_type": "cumulative"
    },
    "columns_required": ["close"],
    "universe": "equity_us",
    "decay_horizon": 21
}
```

Deduplication check:

```
alpha_bench(zoo="academic", universe="equity_us", period="2015-2025")
```

Result: the existing `academic_carhart_mom` alpha has IC 0.92 with our formula. This is a variant (not a duplicate, since IC < 0.99), so we proceed with a note.

Look for an existing project on the topic before creating one:

```
project(action="search", target="projects", query="momentum")
```

Nothing matches, so create the project once for the paper, then register the factor in it. In a Web or interactive CLI session this first save also attaches the session to the new project:

```
project_write(
    action="save",
    target="project",
    name="Jegadeesh-Titman momentum",
    question="Does 12-1 momentum still earn excess returns in US equities?"
)
```

The result carries the project id (here `prj_5b0e9a41c2d7`).

```
project_write(
    action="save",
    target="idea",
    project_id="prj_5b0e9a41c2d7",
    kind="factor",
    title="momentum_12_1",
    universe="equity_us",
    signal_definition="Cross-sectional rank of the 12-month return, skipping month t-1",
    definition={"formula_latex": "R_{mom} = \\prod_{i=t-12}^{t-1}(1 + r_i) - 1", "columns_required": ["close"], "decay_horizon": 21, "source_paper": "Jegadeesh & Titman (1993)"},
    invalidation="Close variant of academic_carhart_mom (IC 0.92); differs only by the explicit 1-month skip"
)
```

The factor idea is `idea_8c41f07a2e95`.

### Phase 3: IMPLEMENT

```
project_write(
    action="save",
    target="idea",
    project_id="prj_5b0e9a41c2d7",
    kind="hypothesis",
    title="Jegadeesh-Titman 12-1 Momentum",
    thesis="Stocks with high cumulative returns over the past 12 months (skipping the most recent month) will continue to outperform in the next month.",
    universe="equity_us",
    signal_definition="Cross-sectional rank of 12-month cumulative return, skipping month t-1"
)
```

The hypothesis idea is `idea_2d6f93b0a1c8`. Write `runs/hyp_001/config.json` (`idea_id` records the run in the factor's bench history and links the run to it):

```json
{"codes": ["AAPL", "MSFT", "NVDA"], "start_date": "2015-01-01", "end_date": "2025-01-01",
 "source": "auto", "interval": "1D", "idea_id": "idea_8c41f07a2e95", "bench_type": "initial"}
```

Then write `runs/hyp_001/code/signal_engine.py` from the factor template, filling in the momentum computation:

```python
# Inside generate():
for symbol, df in data_map.items():
    # 12-1 momentum on daily bars: the return from 252 bars ago to 21 bars
    # ago. Skipping the most recent month means today's price never enters;
    # subtracting a 1-month return from a 12-month one does not do that.
    close = df["close"]
    mom_signal = close.shift(21) / close.shift(252) - 1
    signals[symbol] = mom_signal
```

```
backtest(run_dir="runs/hyp_001")
```

```
project_write(action="link", id="idea_2d6f93b0a1c8", runs=[{"run_dir": "runs/hyp_001"}])
```

### Phase 4: EVALUATE

```
factor_analysis(
    factor_csv="runs/hyp_001/artifacts/factor.csv",
    return_csv="runs/hyp_001/artifacts/return.csv",
    output_dir="runs/hyp_001/artifacts/analysis"
)
```

Results:
- IC mean: 0.042 (> 0.03 threshold)
- IR: 0.68 (> 0.5 threshold)
- IC positive ratio: 58% (> 55% threshold)

Verdict: **alive**. Register as active:

```
project_write(action="enable", id="idea_8c41f07a2e95")
project_write(action="save", target="idea", id="idea_2d6f93b0a1c8", stage="validated")
```

---

## Example 2: Paper to Strategy

**Scenario**: Implementing a mean-reversion strategy from Avramov and Chordia (2006), "Predicting Stock Returns Using Transaction Activity."

### Phase 1: INGEST

```
read_document(paper_path="papers/avramov_chordia_2006.pdf")
```

Output: full text extracted. Classification: **strategy**.

Key information extracted:
- Methodology: use order flow imbalance to predict short-term mean reversion
- Entry rule: buy when normalized order flow is below -2 standard deviations (heavy selling), sell when above +2 standard deviations
- Exit rule: hold for 5 trading days or exit when order flow normalizes
- Position sizing: equal-weight across selected stocks, max 10 positions
- Risk management: 5% stop-loss per position
- Universe: US equities, large-cap

### Phase 2: EXTRACT

Structured extraction:

```python
strategy_def = {
    "name": "order_flow_mean_reversion",
    # Rules are text, one rule per line.
    "entry_rules": (
        "normalized_order_flow < -2.0 (heavy selling, buy signal)\n"
        "normalized_order_flow > 2.0 (heavy buying, sell signal)"
    ),
    "exit_rules": (
        "hold_days >= 5 (time-based exit)\n"
        "abs(normalized_order_flow) < 0.5 (flow normalized, exit)\n"
        "position_pnl < -0.05 (stop-loss)"
    ),
    "position_sizing": "equal_weight, max_positions=10",
    "risk_management": {"stop_loss_pct": 0.05, "max_positions": 10},
    "universe": "equity_us",
    "columns_required": ["close", "volume"],
    "source_paper": "Avramov & Chordia (2006)"
}
```

Deduplication check:

```
project(action="search", target="ideas", gated=False, kind="strategy", universe="equity_us")
```

No existing strategy matches. Register:

```
project_write(
    action="save",
    target="idea",
    project_id="prj_71c3e08d94af",
    kind="strategy",
    title="order_flow_mean_reversion",
    universe="equity_us",
    signal_definition="Normalized volume-weighted price pressure over 20 days",
    definition={"entry_rules": strategy_def["entry_rules"], "exit_rules": strategy_def["exit_rules"], "position_sizing": "equal_weight", "columns_required": ["close", "volume"], "source_paper": "Avramov & Chordia (2006)"}
)
```

The project `prj_71c3e08d94af` was created for this paper as in Example 1; the strategy idea is `idea_4e7a19c05b32`. Rule lists are stored one rule per line.

### Phase 3: IMPLEMENT

```
project_write(
    action="save",
    target="idea",
    project_id="prj_71c3e08d94af",
    kind="hypothesis",
    title="Order Flow Mean Reversion",
    thesis="Stocks experiencing extreme order flow imbalances (measured by volume-weighted price pressure) will revert in the short term.",
    universe="equity_us",
    signal_definition="Buy when normalized volume-pressure is below -2 std, sell when above +2 std, hold 5 days"
)
```

The hypothesis idea is `idea_90b2c4d17e6f`. Write `runs/hyp_002/config.json` (`idea_id` records the run in the strategy's bench history):

```json
{"codes": ["AAPL", "MSFT", "NVDA"], "start_date": "2018-01-01", "end_date": "2025-01-01",
 "source": "auto", "interval": "1D", "idea_id": "idea_4e7a19c05b32", "bench_type": "initial"}
```

Then write `runs/hyp_002/code/signal_engine.py` from the strategy template, filling in the order flow logic:

```python
# Inside generate():
for symbol, df in data_map.items():
    # Volume-weighted price pressure as order flow proxy
    vwap_proxy = (df["volume"] * df["close"]).rolling(20).sum() / df["volume"].rolling(20).sum()
    price_pressure = (df["close"] - vwap_proxy) / df["close"].rolling(20).std()

    # Entry: extreme selling pressure -> buy signal
    buy_signal = (price_pressure < -2.0).astype(float)
    sell_signal = (price_pressure > 2.0).astype(float)

    # Hold for 5 days using a simple decay
    raw_signal = buy_signal - sell_signal
    signals[symbol] = raw_signal.rolling(5).max() * raw_signal
```

```
backtest(run_dir="runs/hyp_002")
```

```
project_write(action="link", id="idea_90b2c4d17e6f", runs=[{"run_dir": "runs/hyp_002"}])
```

### Phase 4: EVALUATE

Read `runs/hyp_002/artifacts/metrics.csv` and `run_card.json`:

Results:
- Sharpe ratio: 0.82 (> 0.5 threshold)
- Max drawdown: 18.3% (< 30% threshold)
- Win rate: 54%
- Profit factor: 1.35

Verdict: **alive**. Update status:

```
project_write(action="enable", id="idea_4e7a19c05b32")
project_write(action="save", target="idea", id="idea_90b2c4d17e6f", stage="validated")
```

The run's metrics are already on the strategy's linked run and bench row.

### Phase 5: MONITOR (later)

After several `periodic` re-benches (backtests whose `config.json` carries the idea's `idea_id` and `"bench_type": "periodic"`):

```
project_write(action="scan", universe="equity_us")
```

Output shows `order_flow_mean_reversion` with status "healthy" (all metrics above thresholds). The momentum factor from Example 1 shows "warning" on IC ratio (dropped to 0.62). No action needed yet: it moves to "monitoring" only after 3 consecutive readings at warning or worse.
