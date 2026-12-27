---
name: ml-strategy
description: "Train or reload saved local models; preview rolling retraining, drift and expiry; build sklearn walk-forward signals."
category: strategy
tools: [project, project_write]
---
# Machine-Learning Predictive Strategy

## Existing local model and rolling preview

For a saved model, use the existing Projects research records before the generated-code example below. `trained-model/v1` trains and reloads the frozen parameters and standardizer; `rolling-model/v1` computes rolling retraining, drift, failures and expiry without needing shell access or creating an account. Read its current fields with `project(action="research",query="rolling-model/v1")`, then use the selected enabled strategy idea as `project_write` research.id.

For a preview submit `config={"schema":"rolling-model/v1","input":{"action":"preview","rule":{...}}}`. The rule has `revision` (the trained-model revision), `windows` with `through,start,end,finished`, real ordered `samples` when available, `points` with `at,values,nav,current`, `window_size,drift,cooldown`, and optional explicitly selected `restore`. Samples from the original frozen model are already included; do not duplicate them. Labels must be known by each training cutoff, and `through < start < end`. Use prior-session inputs for an opening prediction. Keep hypothetical NAV/current assumptions distinct from broker positions.

For an OHLCV model, prefer `rule.market_result` from the current complete daily receipt instead of copying arrays. Include the original cutoff's preceding known bar in the requested analysis window and keep the original provider, adjustment, currency and volume unit. Supply points only as `{at,nav,current}`; the host builds their previous-session inputs and the new labels at actual exchange-close instants, including DST. It preserves the original ordered features and either `next_close_return` or the existing `next observed close change in USD` label. Unknown volume units remain unknown. It saves both source references and rejects incompatible quote bases, missing sessions and unsupported label definitions. Use the explicit sourced-sample path for other features or labels, without guessing them.

Read the returned `runs`, `rows`, `scope` and `status`. Missing new labels or a failed retrain are outcomes to preserve in this formal preview, not a reason to replace it with a written plan or hand-computed z-scores. Past windows are historical replay; a retained expired artifact cannot be restored as a valid model. Preview leaves schedules off. Enabling or ticking a schedule requires the owner's explicit action in Projects; never enable one to finish a preview request.

## Purpose

Use sklearn machine-learning models (`RandomForest` / `GradientBoosting` / `Ridge`) to predict the direction of future returns and generate trading signals. Walk-forward training is used to avoid future data leakage, and feature engineering extracts useful factors from OHLCV data.

## Signal Logic

1. **Validate input**: check OHLCV columns, minimum row count, NaN ratio — skip symbols that fail
2. **Feature engineering**: build multi-dimensional factors from raw OHLCV data (momentum, volatility, RSI, moving-average ratios, volume ratio, and more). All features are sanitized (inf removed, division-by-zero guarded)
3. **Label construction**: future N-day return > 0 is the positive class (`1`), < 0 is the negative class (`0`)
4. **Walk-forward training**: use an expanding or sliding window, train on historical data only, and roll forward day by day for prediction
5. **Signal generation**: map `predict_proba[:, 1]` to `[-1.0, 1.0]`, or use discrete signals from `predict` in `{-1, 0, 1}`. Output is guaranteed clean (no NaN, clipped to range)

## Complete SignalEngine Example

This is the recommended full pipeline. Copy and customise — safety is built in.

```python
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier, GradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from src.quantlib.indicators import compute_bollinger, compute_rsi


def validate_data(df: pd.DataFrame, min_rows: int = 300) -> bool:
    """Check that OHLCV data meets minimum quality for ML training.

    Args:
        df: DataFrame with DatetimeIndex.
        min_rows: Minimum number of rows required.

    Returns:
        True if data is usable.
    """
    required = {"open", "high", "low", "close", "volume"}
    if not required.issubset(df.columns):
        return False
    if len(df) < min_rows:
        return False
    if df["close"].isnull().mean() > 0.2:
        return False
    return True


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    """Build a machine-learning feature matrix from OHLCV data.

    All features are guarded against division-by-zero and sanitized
    (inf replaced with NaN) so downstream code never sees inf values.

    Args:
        df: DataFrame containing open, high, low, close, and volume columns.

    Returns:
        DataFrame with feature columns prefixed by 'f_'.
    """
    c = df["close"]
    v = df["volume"]
    ret = c.pct_change(fill_method=None)

    features = pd.DataFrame(index=df.index)
    features["f_ret_5d"] = c.pct_change(5, fill_method=None)
    features["f_ret_20d"] = c.pct_change(20, fill_method=None)
    features["f_vol_20d"] = ret.rolling(20).std()
    features["f_ma_ratio"] = c / c.rolling(20).mean()
    features["f_volume_ratio"] = v / v.rolling(20).mean()

    features["f_rsi_14"] = compute_rsi(c, flat_value=100.0)
    bands = compute_bollinger(c)
    width = (bands["bb_upper"] - bands["bb_lower"]).replace(0, np.nan)
    features["f_bb_position"] = (c - bands["bb_lower"]) / width

    # Intraday features
    features["f_high_low_ratio"] = (df["high"] - df["low"]) / c
    features["f_close_open_ratio"] = (c - df["open"]) / df["open"]
    features["f_skew_20d"] = ret.rolling(20).skew()

    # Sanitize: replace all inf with NaN (NaN handled by walk-forward)
    features = features.replace([np.inf, -np.inf], np.nan)
    return features


def walk_forward_predict(
    features: pd.DataFrame,
    labels: pd.Series,
    min_train_size: int = 252,
    retrain_freq: int = 20,
    model_type: str = "random_forest",
    window_type: str = "expanding",
    sliding_size: int = 504,
    prediction_horizon: int = 5,
) -> pd.Series:
    """Walk-forward training and prediction to avoid future data leakage.

    Args:
        features: Feature matrix aligned with labels by row index.
        labels: Binary labels (0/1), representing the direction of future N-day returns.
        min_train_size: Minimum training-set size in trading days.
        retrain_freq: Retrain the model every N days.
        model_type: One of "random_forest" / "gradient_boosting" / "ridge".
        window_type: "expanding" uses all history; "sliding" uses a fixed lookback.
        sliding_size: Lookback window size when window_type is "sliding".
        prediction_horizon: Number of bars each target label looks ahead.

    Returns:
        Predicted signal series with range [-1.0, 1.0], no NaN values.
    """
    predictions = pd.Series(0.0, index=features.index)
    model = None
    scaler = None

    if prediction_horizon < 1:
        raise ValueError("prediction_horizon must be >= 1")

    for i in range(min_train_size, len(features)):
        # Retrain every retrain_freq days
        if model is None or (i - min_train_size) % retrain_freq == 0:
            # A label at row t is observable only once t + horizon <= i.
            train_stop = max(0, i - prediction_horizon + 1)
            start = (
                max(0, train_stop - sliding_size)
                if window_type == "sliding"
                else 0
            )
            X_train = features.iloc[start:train_stop].values
            y_train = labels.iloc[start:train_stop].values

            # Drop rows with NaN
            valid = ~(np.isnan(X_train).any(axis=1) | np.isnan(y_train))
            X_train = X_train[valid]
            y_train = y_train[valid]

            # Too few rows, or a single class (a sustained one-directional
            # trend, which crashes fit()/predict_proba() on every model type
            # below): skip the retrain. The previous model keeps serving; before
            # the first model there is no prediction.
            if len(X_train) >= 50 and len(np.unique(y_train)) >= 2:
                # Standardization: fit only on training set
                scaler = StandardScaler()
                X_train = scaler.fit_transform(X_train)

                # Build the model
                if model_type == "random_forest":
                    model = RandomForestClassifier(
                        n_estimators=100, max_depth=5, random_state=42,
                    )
                elif model_type == "gradient_boosting":
                    model = GradientBoostingClassifier(
                        n_estimators=100, max_depth=3, learning_rate=0.05,
                        random_state=42,
                    )
                elif model_type == "ridge":
                    model = LogisticRegression(C=1.0, random_state=42)  # L2 is the default; sklearn 1.10 removed `penalty`
                else:
                    raise ValueError(f"Unsupported model_type: {model_type}")

                model.fit(X_train, y_train)

        if model is None:
            continue

        # Predict today
        X_today = features.iloc[i : i + 1].values
        if np.isnan(X_today).any():
            predictions.iloc[i] = 0.0
            continue

        X_today = scaler.transform(X_today)

        if hasattr(model, "predict_proba"):
            prob = model.predict_proba(X_today)[0, 1]
            predictions.iloc[i] = prob * 2 - 1  # [0,1] -> [-1,1]
        else:
            predictions.iloc[i] = float(model.predict(X_today)[0])

    # Output contract: no NaN, clipped to [-1, 1]
    predictions = predictions.fillna(0.0).clip(-1.0, 1.0)
    return predictions


class SignalEngine:
    """Complete ML strategy with built-in data validation and safety."""

    def generate(self, data_map: dict) -> dict:
        """Generate signals for each symbol.

        Args:
            data_map: code -> OHLCV DataFrame.

        Returns:
            code -> signal Series in [-1.0, 1.0].
        """
        signals = {}
        for code, df in data_map.items():
            if not validate_data(df):
                if not validate_data(df, min_rows=0):
                    raise ValueError(f"Missing or invalid OHLCV for {code}")
                signals[code] = pd.Series(0.0, index=df.index)
                continue

            features = build_features(df)
            prediction_horizon = 5
            future_returns = (
                df["close"].shift(-prediction_horizon) / df["close"] - 1
            )
            labels = (future_returns > 0).astype(float).where(future_returns.notna())
            signal = walk_forward_predict(
                features,
                labels,
                prediction_horizon=prediction_horizon,
            )
            signals[code] = signal

        return signals
```

## Feature Engineering Reference

The table below lists all default features. Add or remove features as needed — `build_features()` is the customisation point.

| Feature Name | Formula | Meaning |
|--------|---------|------|
| ret_5d | `close.pct_change(5, fill_method=None)` | Past 5-day return (short-term momentum) |
| ret_20d | `close.pct_change(20, fill_method=None)` | Past 20-day return (medium-term momentum) |
| vol_20d | `returns.rolling(20).std()` | 20-day volatility |
| rsi_14 | `compute_rsi(close, flat_value=100.0)` | SMA-seeded Wilder RSI |
| ma_ratio | `close / close.rolling(20).mean()` | Degree of deviation from the 20-day moving average |
| volume_ratio | `volume / volume.rolling(20).mean()` | Volume ratio (current volume vs 20-day average) |
| bb_position | `(close - bb_lower) / (bb_upper - bb_lower)` | Population standard deviation, missing on zero bandwidth |
| high_low_ratio | `(high - low) / close` | Intraday range ratio |
| close_open_ratio | `(close - open) / open` | Intraday return |
| skew_20d | `returns.rolling(20).skew()` | Return skewness |

## Model Selection Guide

| Model | Advantages | Disadvantages | Applicable Scenario |
|------|------|------|---------|
| RandomForestClassifier | Hard to overfit, robust to hyperparameters, can output feature importance | Weaker at capturing trend-style features | Default first-choice model, medium data size |
| GradientBoostingClassifier | High accuracy, captures complex nonlinear relationships | Easy to overfit, slow to train, requires careful tuning | Sufficient data and tuning experience |
| Ridge / LogisticRegression | Fast training, interpretable, difficult to overfit | Captures only linear relationships | Fast baseline, few features, small dataset |

## Parameters

| Parameter | Default | Description |
|------|--------|------|
| model_type | `"random_forest"` | Model type: `random_forest` / `gradient_boosting` / `ridge` |
| min_train_size | 252 | Minimum training-set size (starting length of the expanding window) |
| retrain_freq | 20 | Retraining frequency (every N trading days) |
| prediction_horizon | 5 | Prediction horizon (future N-day return) |
| n_estimators | 100 | Number of trees for tree-based models |
| max_depth | 5 | Maximum tree depth (prevents overfitting) |
| threshold | 0.0 | Signal filtering threshold (`abs(signal) < threshold` is set to 0) |
| window_type | `"expanding"` | Training window: `expanding` (all history) or `sliding` (fixed lookback) |
| sliding_size | 504 | Lookback size for sliding window (2 years of trading days) |

## Common Pitfalls

The pipeline code above already handles data leakage, standardization leakage, inf/NaN propagation, and retraining frequency. The following pitfalls still require your judgement:

1. **Overfitting**: trees that are too deep (`max_depth > 10`), too many features, or too small a training set. Keep `max_depth=3~5` and feature count `< 15`
2. **Class imbalance**: in bull markets the up/down ratio may be 7:3, so the model may prefer predicting the majority class. Use `class_weight="balanced"` or SMOTE if needed
3. **Look-ahead bias (non-leakage form)**: computing features from today's close and predicting today's signal. Make sure features use only data from T-1 and earlier

## Signal Convention

- `predict_proba[:, 1]` mapped through `prob * 2 - 1` to `[-1.0, 1.0]` (continuous-strength signal)
- Or discrete signals from `predict()` in `{-1, 0, 1}` (short, neutral, long)
- Positive values = bullish direction, negative values = bearish direction, absolute value = confidence strength
- Output is guaranteed: no NaN, no inf, clipped to `[-1.0, 1.0]`
