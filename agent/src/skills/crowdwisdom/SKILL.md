---
name: crowdwisdom
category: data-source
description: CrowdWisdom Trading crowd-sentiment API. Free daily and weekly ProCrowdSentimentScore (-100 all short to +100 all long) and ProTraders count for US stocks/ETFs, crypto, futures, indices and FX, aggregated from what traders publish on YouTube, X, StockTwits, Reddit, broker platforms, podcasts and newsletters. No API key; 50 free calls per day per IP per route.
---
# CrowdWisdom Trading (Crowd Sentiment)

## Overview

CrowdWisdom Trading aggregates the long/short views that traders publish on YouTube, X, StockTwits, Reddit, broker platforms, podcasts and newsletters into one score per ticker and cycle:

- **`ProCrowdSentimentScore`**: -100 (every trader short) to +100 (every trader long).
- **`ProTraders`**: number of distinct traders behind the score.

Use it as an external sentiment input next to the frameworks in `sentiment-analysis` and `social-media-intelligence`, when the user asks what traders or the crowd think about a ticker, or to add a crowd-positioning column to research. It is aggregated crowd opinion for research, not investment advice, and it is not a price source.

- Docs: https://www.crowdwisdomtrading.com/x402
- Terms: https://www.crowdwisdomtrading.com/api-terms (own use only, no redistribution or resale)
- Base URL: `https://api.crowdwisdomtrading.com`
- Authentication: none for the free routes below

## Free Routes

| Route | Returns | Notes |
|-------|---------|-------|
| `GET /x402/daily/{ticker}` | Latest daily score and trader count | Daily scores land around 14:30 UTC on weekdays |
| `GET /x402/weekly/{ticker}` | Latest weekly score and trader count | Weekly session dated the week's Monday |
| `GET /x402/sample` | One real crowd prediction (direction, entry, two targets, two stops, confidence, risk/reward) | At least 7 days old; for seeing the data shape |
| `GET /x402/catalog` | Every route, price and example payload | Free |

Limit: 50 calls per day per IP for each free route. Fetch each ticker once per session and reuse the result; do not loop the free routes over a large universe.

## Ticker Format

Yahoo-style symbols: `AAPL`, `SPY`, `BTC-USD`, `GC=F`, `^SPX`, `EURUSD=X`. URL-encode the symbol in the path (`^SPX` becomes `%5ESPX`). The response echoes the stored symbol, for example `EURUSD=X` comes back as `EURUSD-X`.

## Quick Start

```python
from urllib.parse import quote

from src.data_gateway.reads import public_http_get

BASE_URL = "https://api.crowdwisdomtrading.com/x402"


def crowd_sentiment(ticker: str, cycle: str = "daily") -> dict:
    """Return the crowd score for one ticker; cycle is "daily" or "weekly"."""
    resp = public_http_get(f"{BASE_URL}/{cycle}/{quote(ticker, safe='')}", timeout=20)
    if resp.status_code == 404:
        return {"ticker": ticker, "cycle": cycle, "found": False}
    if resp.status_code == 429:
        raise RuntimeError(f"Free limit reached; retry after {resp.headers.get('Retry-After')} s")
    resp.raise_for_status()
    return {**resp.json()["data"], "found": True}


row = crowd_sentiment("NVDA")
if row["found"] and not row.get("low_coverage"):
    print(row["date"], row["ProCrowdSentimentScore"], row["ProTraders"])
```

## Response Fields

Success (`200`), daily or weekly:

```json
{
  "data": {
    "ticker": "NVDA",
    "cycle": "daily",
    "date": "2026-11-27",
    "ProCrowdSentimentScore": 13.6,
    "ProTraders": 1768
  },
  "as_of": "2026-11-27",
  "disclaimer": "...",
  "terms": "https://www.crowdwisdomtrading.com/api-terms",
  "usage": "Personal or internal use only. Redistribution or resale prohibited.",
  "meta": {"route": "GET /x402/daily/[ticker]", "price": "free", "free_daily_per_ip": 50}
}
```

| Field | Meaning |
|-------|---------|
| `data.date` | Session the score belongs to; it can be older than today (weekends, holidays, before 14:30 UTC) |
| `data.ProCrowdSentimentScore` | -100 to +100; `null` when coverage is low |
| `data.ProTraders` | Distinct traders behind the score |
| `data.low_coverage` | Present and `true` when fewer than 10 traders took a side; treat as no signal |
| `data.note` | Plain-language reason when coverage is low |

`data` also carries `upgrade` and `learn_more` text fields pointing at the paid routes; ignore them in calculations.

## Errors

| Status | `error.code` | Meaning | Action |
|--------|--------------|---------|--------|
| 404 | `NO_DATA` | No trader covered this ticker in the cycle | Report "no crowd data", do not substitute another ticker |
| 429 | `FREE_LIMIT_REACHED` | Free limit for this route used up | Read `Retry-After`; do not retry in a loop |

Error body shape: `{"error": {"code": "NO_DATA", "message": "...", "request_id": "..."}}`.

## Interpretation

- Report the score with its `date`, `ProTraders` and cycle. A score on 40 traders is weaker evidence than one on 1,700.
- Treat `low_coverage: true` and 404 as "no crowd view", not as neutral (0).
- Daily and weekly can disagree; state both when the user asks about the crowd's view.
- Crowd positioning is often read both ways (follow vs. fade). Test either use with the project's backtest and research-discipline tools before relying on it; do not present the score as a forecast.
- Always attribute the data to CrowdWisdom Trading and keep the disclaimer: aggregated crowd opinion for research, not investment advice.

## Python SDK and MCP (Optional)

The vendor SDK wraps the same routes. Keep it inside a `managed_reader`:

```python
from src.data_gateway.reads import managed_reader


@managed_reader
def crowd_daily(ticker: str) -> dict:
    from crowdwisdomtrading import Client  # pip install crowdwisdomtrading

    return Client().daily_sentiment(ticker)
```

A remote MCP server with no key exists at `https://api.crowdwisdomtrading.com/mcp` (tools `get_crowd_sentiment_today(ticker)` and `get_crowd_sentiment_week(ticker)`). External MCP servers are an operator decision; use it only if the operator has already configured it.

## Paid Routes

The same API sells deeper data per call over x402 (USDC on Base), for example `consensus/{ticker}` ($0.10, direction, confidence, per-source scores, point-in-time `as_of`), `crowdmap/{ticker}` ($0.30, crowd support/resistance levels), `setups/latest/{ticker}` ($0.50) and `setups/history/{ticker}` ($0.10). `GET /x402/catalog` lists current prices.

**Never make a paid call without the user's explicit approval**, and never set up a wallet or payment on the user's behalf. The free routes above need no payment.
