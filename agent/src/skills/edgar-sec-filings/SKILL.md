---
name: edgar-sec-filings
description: "US SEC filings through get_sec_filings: 10-K, 10-Q, 8-K, proxies, Form 4 insiders, 13F holders and XBRL metrics, with a framework for reading them. United States only."
category: flow
tools: [get_sec_filings]
---
# SEC EDGAR Filing Analysis

## Overview

Analyze US public company filings from SEC EDGAR to extract fundamental insights, risk signals, and investment-relevant information. Covers annual reports (10-K), quarterly reports (10-Q), current events (8-K), proxy statements (DEF 14A), and insider transactions (Form 4).

This skill covers both fetching EDGAR data (the `get_sec_filings` tool and the bundled `sec_edgar_client` transport) and the analytical framework for interpreting filings.

## Filing Types and Investment Relevance

| Filing | Frequency | Key Content | Signal Value |
|--------|-----------|-------------|--------------|
| 10-K | Annual | Full-year financials, risk factors, MD&A, segment data | Comprehensive fundamental view |
| 10-Q | Quarterly | Quarterly financials, interim MD&A, legal updates | Trend confirmation / inflection detection |
| 8-K | Event-driven | Material events: M&A, CEO change, restatement, guidance | Catalyst / risk trigger |
| DEF 14A | Annual (proxy) | Executive comp, board composition, shareholder proposals | Governance quality signal |
| Form 4 | Within 2 days | Insider buys / sells | Insider conviction signal |
| 13F | Quarterly | Institutional holdings >$100M AUM | Smart money positioning |
| SC 13D/G | Event-driven | >5% ownership stake disclosure | Activist / strategic investor signal |

## EDGAR Data Access

Scope is the United States only: EDGAR has no coverage of A-shares, HK or other non-U.S. markets — use `data-routing` for those.

> Link convention: every link below that points into `references/` or `scripts/` is written **relative to this document** — the form GitHub resolves when someone opens the file in a browser. The `read_file` tool resolves the same string against the skill that owns it. Keep reference paths unique across skills: a path two skills both carry is reported as ambiguous rather than guessed.

### Preferred: the `get_sec_filings` tool

Preferred path — the `get_sec_filings` tool (read-only, throttled, returns strict JSON):

```json
{ "ticker": "AAPL", "form": "10-K", "limit": 5 }
```

```json
{ "ticker": "MSFT", "metric": "Revenues", "limit": 8 }
```

To quote a filing, pass its exact `accession_number` from the index to `get_sec_filings`. Add `item="1A"` for risk factors in a 10-K. The result includes ordered excerpts and their SEC citation. To look up a financial figure, use `metric` to request the XBRL series. See [the tool reference](references/get_sec_filings_tool.md) for both response formats and a runnable example.

### Script path

Call the `sec_edgar_client` transport directly when you need raw JSON the tool does not surface (e.g. company address, all units of a concept):

```python
from backtest.loaders.sec_edgar_client import cik_for, get_submissions, get_company_facts

cik = cik_for("AAPL")            # "0000320193", or None if not in the SEC table
submissions = get_submissions(cik)   # recent-filings index + company metadata
facts = get_company_facts(cik)       # all reported XBRL concepts
```

A runnable end-to-end example lives at [scripts/sec_filings_example.py](scripts/sec_filings_example.py).

### Parameter & Format Notes

- **Ticker**: U.S. equity symbol, case-insensitive (`AAPL`, `msft`). Resolved to a CIK via the SEC company-tickers table; an unlisted ticker returns an error envelope (tool) or `None` (`cik_for`).
- **CIK**: the SEC Central Index Key, normalized to a **zero-padded 10-digit** string (`320193` → `"0000320193"`). The submissions and companyfacts endpoints require the padded form; document URLs use the un-padded form.
- **Form**: SEC form type, case-insensitive (`10-K`, `10-Q`, `8-K`, `DEF 14A`, `4`). Omit to return all recent forms.
- **Metric**: an XBRL `us-gaap` concept name (`Revenues`, `NetIncomeLoss`, `Assets`, `StockholdersEquity`). Case-sensitive — these are exact taxonomy element names.
- **Dates**: SEC returns ISO `YYYY-MM-DD` strings (e.g. `2023-09-30`).
- **Return shape**: the tool returns a JSON-string envelope; the client returns decoded JSON (`dict`).

### Reference Docs

- [sec_edgar_client transport](references/sec_edgar_client.md) — `cik_for`, `get_submissions`, `get_company_facts`, CIK padding, throttle bucket, contact User-Agent.
- [get_sec_filings tool](references/get_sec_filings_tool.md) — parameters, success/error envelope, `filings[]` and `metric` field shapes.
- [Endpoints & rate limits](references/endpoints_and_limits.md) — the three public endpoints, secid/CIK rules, fair-access policy, env overrides.
- [Common forms & XBRL concepts](references/forms_and_concepts.md) — frequently used form types and us-gaap concept names.

### Scripts

- [End-to-end fetch example](scripts/sec_filings_example.py) — ticker → CIK → recent 10-Ks → a metric series, using the bundled client.

### Fetch Notes

- **Free, no API key**: EDGAR is public. The only requirement is a descriptive `User-Agent` carrying a contact address; the client ships a compliant default and honors the `VIBE_TRADING_SEC_UA` override.
- **Rate-limited by IP**: the SEC throttles per source IP and temporarily blocks clients that burst without a contact UA. Every request routes through the shared `backtest.loaders._http` throttle under the `"sec"` host bucket (≈0.12s spacing floor, overridable via `VIBE_TRADING_SEC_MIN_INTERVAL`). Do not bypass the client with raw `requests` loops.
- **United States only**: a non-U.S. symbol will not resolve to a CIK.
- **Transport, not a backtest loader**: `sec_edgar_client` is a thin REST client, not a `DataLoaderProtocol`. There is no `source: "sec_edgar"` backtest mode — EDGAR feeds the `get_sec_filings` tool, not the bar-loading layer.
- **Reporting lag**: filings appear after the company submits; XBRL companyfacts trail the filing. Insider (Form 4) and 13F latency caveats are below.

### Via yfinance (derived statements, insider and holder tables)

```python
from src.data_gateway.skill_sources import yahoo_ticker

ticker = yahoo_ticker("AAPL")

# Financial statements (derived from 10-K/10-Q)
income = ticker.financials           # Annual income statement
income_q = ticker.quarterly_financials  # Quarterly
balance = ticker.balance_sheet       # Balance sheet
cashflow = ticker.cashflow           # Cash flow statement

# Insider transactions (derived from Form 4)
insider = ticker.insider_transactions

# Institutional holders (derived from 13F)
institutions = ticker.institutional_holders
major = ticker.major_holders
```

## 10-K / 10-Q Analysis Framework

### I. Financial Statement Deep Dive

**Income Statement Focus:**
- Revenue growth rate: YoY and QoQ acceleration / deceleration
- Gross margin trend: expanding (pricing power) vs compressing (cost pressure)
- Operating leverage: SG&A as % of revenue declining = positive operating leverage
- R&D intensity: R&D / revenue ratio vs peers
- Non-recurring items: restructuring charges, impairments, one-time gains

**Balance Sheet Focus:**
- Cash & equivalents vs total debt: net cash / net debt position
- Current ratio and quick ratio: liquidity health
- Goodwill / intangibles as % of total assets: acquisition-driven growth risk
- Inventory days (for manufacturers / retailers): rising = demand weakness signal
- Accounts receivable days: rising = collection risk or channel stuffing

**Cash Flow Focus:**
- FCF = Operating CF - CapEx: true cash generation power
- FCF conversion = FCF / Net Income: >80% = high earnings quality
- CapEx intensity = CapEx / Revenue: rising = growth investment or maintenance burden
- Stock-based compensation: add back to get true cash earnings
- Buyback vs dividend: capital return strategy signal

### II. MD&A (Management Discussion & Analysis)

The MD&A section is the most qualitative and forward-looking part of the filing.

**Key extraction targets:**
1. **Revenue drivers**: which segments / geographies are growing, which are declining
2. **Margin commentary**: management explanation for margin changes
3. **Forward guidance language**: "expect", "anticipate", "believe" — tone shift detection
4. **Risk factor changes**: compare risk factors vs prior filing; NEW risks added = material change
5. **Liquidity and capital resources**: debt maturity schedule, credit facility availability

**Tone analysis signals:**
```python
# Simplified tone scoring
positive_words = ["growth", "improvement", "strong", "exceeded", "momentum", "opportunity"]
negative_words = ["challenging", "decline", "uncertainty", "headwind", "pressure", "risk"]
cautious_words = ["moderate", "cautious", "prudent", "measured", "selective"]

# Count frequency change vs prior filing
# Rising negative word count = deteriorating outlook
# Rising cautious words = management hedging
```

### III. Risk Factor Analysis

**Risk factor change detection (10-K vs prior 10-K):**

| Change Type | Signal | Action |
|-------------|--------|--------|
| New risk factor added | Material new risk identified | Deep dive on the specific risk |
| Risk factor removed | Risk resolved or deemed immaterial | Positive signal if genuine resolution |
| Language intensified | Risk escalating | Review exposure and hedging |
| Order changed (moved higher) | Risk priority elevated | Assess potential impact magnitude |

**Common risk categories for US equities:**
- Regulatory / legal risk (antitrust, FDA, patent expiry)
- Customer concentration (>10% revenue from single customer must be disclosed)
- Geographic concentration (China exposure, emerging market risk)
- Technology disruption risk
- Cybersecurity risk (new SEC mandate: material cybersecurity incidents must be disclosed in 8-K)
- Climate / ESG risk (increasingly required)

## 8-K Event Analysis

### Material Event Classification

| Event Type | 8-K Item | Typical Price Impact | Time Sensitivity |
|------------|----------|---------------------|------------------|
| Earnings pre-release | 2.02 | High | Immediate |
| M&A announcement | 1.01 | Very high | Immediate |
| CEO / CFO departure | 5.02 | Medium-high | Same day |
| Restatement | 4.02 | Very high (negative) | Immediate |
| Guidance revision | 7.01/8.01 | High | Same day |
| Credit agreement change | 1.01 | Low-medium | Monitor |
| Share repurchase program | 8.01 | Low positive | Background signal |
| Dividend change | 8.01 | Medium | Same day |

### 8-K Signal Rules

```python
# High-priority 8-K events
if item == "4.02":  # Restatement
    signal = "strong_negative"  # Restatements destroy trust
    action = "review_all_prior_financials"
elif item == "2.02" and surprise_direction == "negative":
    signal = "negative"  # Earnings pre-announcement miss
elif item == "5.02" and role in ["CEO", "CFO"]:
    signal = "uncertainty"  # C-suite departure = governance risk
elif item == "1.01" and event_type == "acquisition":
    signal = "evaluate"  # M&A: acquirer usually -2 to -5%, target +20-40%
```

## Insider Transaction Analysis (Form 4)

### Signal Framework

| Pattern | Signal | Confidence |
|---------|--------|------------|
| Cluster buying: 3+ insiders buying within 30 days | Strong bullish | High |
| CEO/CFO large open-market purchase (>$500K) | Bullish | High |
| Insider buying after price decline >20% | Contrarian bullish | Medium-high |
| Cluster selling at all-time highs | Neutral to mildly bearish | Low (may be pre-planned) |
| CFO selling >50% of holdings | Bearish | Medium |
| 10b5-1 plan sales | Neutral | Low (pre-programmed) |

**Key distinctions:**
- **Open-market purchases** (most informative): insider spending own money
- **10b5-1 plan sales** (least informative): pre-programmed, regulatory safe harbor
- **Option exercises + immediate sale**: often tax-driven, low signal value
- **Gift transactions**: ignore for signal purposes

```python
# Insider signal scoring
def score_insider_activity(transactions, lookback_days=90):
    buys = [t for t in transactions if t.type == "Purchase" and t.days_ago <= lookback_days]
    sells = [t for t in transactions if t.type == "Sale" and t.days_ago <= lookback_days]

    buy_value = sum(t.value for t in buys)
    sell_value = sum(t.value for t in sells)

    # Filter out 10b5-1 plan sales
    organic_sells = [s for s in sells if not s.is_10b5_1]

    if len(buys) >= 3 and buy_value > 1_000_000:
        return "strong_bullish"
    elif buy_value > sell_value * 2:
        return "bullish"
    elif len(organic_sells) >= 3 and sell_value > 5_000_000:
        return "bearish_watch"
    else:
        return "neutral"
```

## 13F Institutional Holdings Analysis

### Smart Money Tracking

**Key metrics:**
- Number of institutional holders: rising = broadening ownership base
- Top 10 holder concentration: >50% = concentrated, vulnerable to single-fund redemption
- New positions initiated this quarter: smart money entering
- Positions closed this quarter: smart money exiting
- Activist stakes (SC 13D): potential for corporate action catalyst

**Institutional quality tiers:**
1. **Tier 1 — Conviction signals**: Berkshire, Baupost, Greenlight, Pershing Square, Tiger Global
2. **Tier 2 — Trend signals**: BlackRock, Vanguard, Fidelity (flow-driven, less stock-picking signal)
3. **Tier 3 — Quantitative**: Renaissance, Two Sigma, Citadel (high turnover, less directional signal)

```python
# 13F change detection
def analyze_13f_changes(current_holders, prior_holders):
    new_positions = current_holders - prior_holders  # New entries
    closed_positions = prior_holders - current_holders  # Exits

    # Flag: multiple Tier 1 funds initiating
    tier1_new = [h for h in new_positions if h.tier == 1]
    if len(tier1_new) >= 2:
        signal = "strong_smart_money_accumulation"

    return signal
```

## Composite Filing Signal

### Scoring Template

```python
filing_score = {
    "financial_health": 0,       # -2 to +2: based on 10-K/10-Q financials
    "management_tone": 0,        # -2 to +2: MD&A sentiment shift
    "risk_factor_change": 0,     # -2 to +2: new risks vs resolved risks
    "insider_activity": 0,       # -2 to +2: net insider buying/selling
    "institutional_flow": 0,     # -2 to +2: 13F position changes
    "event_catalyst": 0,         # -2 to +2: recent 8-K impact
}
# Total range: -12 to +12
# > +6: strong fundamental bullish
# +2 to +6: mild bullish
# -2 to +2: neutral
# < -2: fundamental caution
```

## Output Format

```
## SEC Filing Analysis — [Ticker]

### Filing Summary
- **Latest 10-K/10-Q**: [date], [period]
- **Recent 8-K events**: [list material events]
- **Insider activity (90d)**: [net buy/sell summary]

### Financial Health
- Revenue trend: [accelerating / stable / decelerating]
- Margin trajectory: [expanding / stable / compressing]
- FCF conversion: [strong / adequate / weak]
- Balance sheet: [net cash / moderate leverage / high leverage]

### MD&A Tone Shift
- vs prior filing: [more optimistic / unchanged / more cautious]
- Key language changes: [specific quotes or paraphrases]

### Risk Factor Changes
- New risks: [list any new risk factors added]
- Intensified risks: [list risks with stronger language]
- Resolved risks: [list removed risk factors]

### Insider & Institutional Signals
- Insider net activity: [cluster buy / neutral / cluster sell]
- Institutional positioning: [accumulation / stable / distribution]

### Composite Signal
| Dimension | Score (-2~+2) | Basis |
|-----------|---------------|-------|
| Financial health | +1 | Revenue accelerating, margins stable |
| Management tone | -1 | More cautious language in MD&A |
| ... | ... | ... |

### Investment Implication
- Direction: [bullish / bearish / neutral]
- Confidence: [high / medium / low]
- Key monitoring: [next earnings date, upcoming 8-K triggers]
```

## Notes

- EDGAR filings are public and free; no API key required (rate limit: 10 requests/second with User-Agent header)
- 10-K/10-Q data is backward-looking; combine with forward guidance and analyst estimates for complete view
- Insider transaction data has a 2-business-day reporting lag; real-time insider data requires paid services
- 13F data is reported with a 45-day lag after quarter-end; positions may have already changed
- This framework is for research purposes only and does not constitute investment advice

For Form 4 and 4/A, select the exact recent accession with get_sec_filings, omit item, and inspect ownership and xml_url. Follow next_offset with the same issuer and accession. Preserve unknown amendment links. Use the research-projects ownership/v1 action for a requested project import.
