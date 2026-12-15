---
name: candlestick
description: "Signal engine for 13 directional candlestick patterns with a composite score. Use to backtest candlestick signals."
category: strategy
---
# Candlestick Pattern Recognition

## Purpose

The example scores 13 directional patterns. Doji and spinning top are neutral and contribute no points.

### Single-Candle Patterns (3)
| Pattern | Signal | Description |
|------|------|------|
| Hammer | Bullish | Long lower shadow with a small body at the top |
| Inverted Hammer | Bullish | Long upper shadow with a small body at the bottom |
| Shooting Star | Bearish | Long upper shadow with a small body at the bottom (appears after an uptrend) |

### Double-Candle Patterns (6)
| Pattern | Signal |
|------|------|
| Bullish Engulfing | Bullish |
| Bearish Engulfing | Bearish |
| Bullish Harami | Bullish |
| Bearish Harami | Bearish |
| Piercing Line | Bullish |
| Dark Cloud Cover | Bearish |

### Triple-Candle Patterns (4)
| Pattern | Signal |
|------|------|
| Morning Star | Bullish |
| Evening Star | Bearish |
| Three White Soldiers | Bullish |
| Three Black Crows | Bearish |

## Signal Logic

Bullish patterns score +1, bearish patterns score -1. Go long when the total score is > 0, go short when it is < 0, and stand aside when it equals 0.

## Parameters

| Parameter | Default | Description |
|------|--------|------|
| shadow_ratio | 2.0 | Ratio of shadow length to body length |

## Signal Convention

- `1` = long, `-1` = short, `0` = stand aside
