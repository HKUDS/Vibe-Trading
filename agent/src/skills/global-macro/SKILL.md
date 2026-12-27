---
name: global-macro
description: "Macro releases, historical vintages and cross-asset allocation: dated revisions, Fed, PBOC and ECB policy, FX and economic cycles."
category: analysis
---
# Global Macro Analysis

## Historical releases and revisions

For a user's dated macro cutoff, preserve the specific statistic, unit, statistical period and release clock before interpreting the cycle. `get_macro_series` supports FRED `vintage_date` with daily precision and requires `FRED_API_KEY`. If it is unavailable, do not call a hidden tool or treat today's values as the old vintage. Public official releases and authorized local historical files remain valid evidence sources when actually obtained.

To save a reopenable record use the existing Projects `macro-vintages/v1`, not an ordinary unstructured note. Load research-projects, select/create an idea, then query `project(action="research",query="macro-vintages/v1")` and submit its fields with project_write action=research. Include series, source, license, unit, definition, zone, as_of and rows with period, published, retrieved, vintage and value. An official release's exact announced time can support its publication clock; a date alone cannot resolve same-day intraday availability. Set retrieved to the actual collection time. An old release collected today is a historical publication reconstruction, not proof of collection at the old decision time.

Read back result.selected, history and gaps. A BLS headline payroll change in thousands is different from the PAYEMS employment level. Keep later revisions in history while the earlier cutoff selects only its eligible version. Once the required official releases are obtained, save them and report unresolved data or permission fields; repeated full-text searches do not improve the cutoff calculation. Do not invent values, missing times or provider authorization to finish a preview.

## Overview

Builds a macro analysis framework from four dimensions: the domestic economic cycle, central-bank policy, exchange-rate regimes, and geopolitics. Covers China (PBOC), the United States (Fed), Europe (ECB) and Japan (BOJ). Outputs quantifiable macro factor signals to drive cross-asset allocation decisions. Core logic: macro cycles determine major asset direction, while micro-level timing is delegated to other skills.

## Core Concepts

### 1. Central Bank Policy Transmission Chain

```
Policy-rate changes → government bond yield curve → credit spreads → financing costs for the real economy → corporate earnings → equity valuation
```

**Monitoring framework for the three major central banks:**

| Central Bank | Core Indicators | Forward Signals | Lagging Confirmation |
|------|---------|---------|---------|
| Federal Reserve (Fed) | FFR, dot plot, SEP | CME FedWatch probabilities | nonfarm payrolls / CPI / PCE |
| European Central Bank (ECB) | Main refinancing rate | Eurozone PMI, HICP | credit growth |
| Bank of Japan (BOJ) | YCC band, policy rate | JPY exchange rate, JGB yields | core CPI |

#### Reading the Fed

**Sequence to watch**: FOMC statement → dot plot → Powell speech → meeting minutes

| Signal | Hawkish (tightening) | Dovish (easing) |
|------|-------------|-------------|
| Employment | "labor market remains tight" | "softening in labor market" |
| Inflation | "inflation remains elevated" | "inflation moving toward target" |
| Forward guidance | "further tightening may be appropriate" | "rate cuts could be appropriate" |
| Balance sheet | Faster / continued QT | Slower QT / hints of QE |

**Fed decision function**: core PCE > 2.5% → tightening bias; unemployment > 4.5% → easing bias; when the two conflict, focus on which deviation is larger

#### PBOC Toolbox

**Toolbox:**

| Tool | Signal Strength | Impact |
|------|---------|------|
| RRR cut | Strong | Releases long-term liquidity, bullish for equities and bonds |
| Rate cuts (MLF/LPR) | Strong | Reduces financing costs, bullish for growth stocks |
| OMO (reverse repo) | Medium | Short-term liquidity adjustment |
| PSL / relending | Medium | Targeted support (infrastructure / real estate) |
| Window guidance | Weak but effective | Directs credit allocation |

#### ECB

**Core variables**: HICP (harmonized CPI), Eurozone PMI, Germany-France yield spread
**Special feature**: large divergence among member economies, creating a "one size fits all" problem

**Historical transmission of Fed hiking / cutting cycles to China A-shares (empirical):**
- Late in a Fed hiking cycle (the last 1-2 hikes), China A-shares often have already priced it in, and the average drawdown of the CSI 300 narrows to -3%
- In the 3 months after the first Fed cut, the CSI 300 has averaged +8.2% (mean of the 2001 / 2007 / 2019 cycles)
- But rate cuts do not automatically mean gains. In 2008, cuts came with recession and China A-shares still fell

### 2. Exchange Rate Forecasting Framework

**Three-layer model:**

| Model | Applicable Horizon | Core Variables | Accuracy |
|------|---------|---------|------|
| Purchasing Power Parity (PPP) | 3-5 years | CPI gap between two countries | Long-term anchor |
| Interest Parity (UIP/CIP) | 3-12 months | rate differential + forward premium/discount | Medium-term direction |
| BEER model | 1-3 years | terms of trade + net foreign inflows + productivity | Equilibrium estimate |

**USD/CNY practical checklist:**
- China-US 10Y spread > 0: appreciation pressure on the RMB (capital inflows)
- China-US 10Y spread < -150bp: rising depreciation pressure on the RMB
- Net FX settlement surplus / deficit: directly reflects conversion direction of corporates and households
- PBOC fixing vs market expectation: signal that the countercyclical factor has been activated

### 3. Geopolitical Risk Assessment

**Quantitative approach (proxy for the GPR index):**

```python
# Geopolitical risk proxy indicators
risk_indicators = {
    "vix": "Fear index > 25 = high risk",
    "gold_oil_ratio": "Gold / oil > 25 = rising risk aversion",
    "usd_index": "DXY jump > 2% / week = capital flowing back to USD",
    "credit_spread": "IG spread > 150bp = credit tightening",
    "em_spread": "EMBI spread widening > 50bp / month = emerging-market stress"
}
```

**Typical asset impacts of geopolitical events (historical averages):**
- Local conflicts: gold +3-5%, oil +5-15%, equities -2-5%, with impact lasting 1-4 weeks
- Trade friction: affected sectors -10-20%, beneficiary substitute sectors +5-10%, lasting 3-6 months
- Financial sanctions: sanctioned-country currency -10-30%, commodity supply side hit

### 4. Global Capital Flow Tracking

**Key data sources:**
- EPFR fund flows: weekly net inflows into global equity / bond funds
- Northbound flows (Shanghai-Shenzhen-Hong Kong Stock Connect): daily, with net buying > 10 billion RMB in a day as a strong signal
- US Treasury TIC data: monthly, showing changes in foreign holdings of Treasuries
- FX reserve changes: quarterly, indicating central-bank asset allocation direction

**Northbound flow signal rules (China A-share practice):**

| Signal | Condition | Meaning |
|------|------|------|
| Strong buy | Net buying for 5 consecutive days and cumulative amount > 20 billion RMB | Foreign investors are building positions trendwise |
| Weak buy | Single-day net buying > 8 billion RMB | Short-term sentiment is bullish |
| Warning | Net selling for 5 consecutive days and cumulative amount > 15 billion RMB | Foreign investors are reducing positions trendwise |
| Neutral | Daily net flow within ±3 billion RMB | No directional signal |

### 5. Dollar Cycle and Emerging Markets

**Four-stage dollar cycle model:**

```
Strong-dollar phase (DXY rising) → capital outflows from emerging markets → EM currency depreciation → EM equities and bonds both sell off
Weak-dollar phase (DXY falling) → capital flows back into EM → EM currency appreciation → EM assets outperform developed markets
```

**Practical mapping:**
- DXY > 105 and trending up: underweight emerging markets (China A-shares / Hong Kong stocks), overweight USD assets
- DXY < 100 and trending down: overweight emerging markets, underweight USD assets
- DXY in the 100-105 range: allocate selectively based on fundamentals

### 6. Core Indicator System (China / US)

#### Growth Indicators

| Indicator | Frequency | Key Threshold | Data Source |
|------|------|----------|--------|
| GDP YoY | Quarterly | China >5% = normal, <4% = weak | National Bureau of Statistics |
| Manufacturing PMI | Monthly | >50 = expansion, <50 = contraction, 49-51 = borderline | NBS / Caixin |
| Industrial production | Monthly | >5% = normal | National Bureau of Statistics |
| Retail sales | Monthly | >8% = strong consumption | National Bureau of Statistics |
| Fixed asset investment | Monthly | Focus on infrastructure vs real-estate components | National Bureau of Statistics |

#### Inflation Indicators

| Indicator | Frequency | Key Threshold | Interpretation |
|------|------|----------|------|
| CPI YoY | Monthly | >3% = inflation pressure, <0% = deflation risk | Strongly affected by the pork cycle, so core CPI is more reliable |
| PPI YoY | Monthly | >0% = improving corporate profits, <0% = deflation transmission | Leads CPI by 3-6 months |
| Core CPI | Monthly | >2% = demand-driven inflation | Excludes food and energy |
| M2 YoY | Monthly | >10% = monetary easing | The M2-M1 spread reflects how active liquidity is |

#### Rates and FX

| Indicator | Meaning | Focus |
|------|------|--------|
| 1Y / 5Y LPR | Loan prime rate | Rate-cut signal |
| DR007 | Interbank 7-day repo rate | Funding tightness / looseness |
| 10Y government bond yield | Risk-free rate anchor | <2.5% = loose, >3.5% = tight |
| USD/CNY | Exchange rate | >7.3 = high depreciation pressure |
| US 10Y-2Y spread | Term spread | Inversion signals recession (leads by 12-18 months) |

### 7. Economic Cycle Positioning (Merrill Lynch Clock)


```
        GDP↑ + CPI↓           GDP↑ + CPI↑
        ┌─────────┐           ┌─────────┐
        │ Recovery │ ────→    │ Overheat│
        │          │           │         │
        └────┬────┘           └────┬────┘
             ↑                     │
             │                     ↓
        ┌────┴────┐           ┌────┴────┐
        │Recession│ ←────     │Stagflat │
        │         │           │         │
        └─────────┘           └─────────┘
        GDP↓ + CPI↓           GDP↓ + CPI↑
```

#### Asset Performance by Stage

| Stage | Best Asset | Second-Best Asset | Worst Asset | Typical Policy |
|------|----------|----------|----------|----------|
| Recovery | Equities (growth / small cap) | Commodities | Bonds | Monetary easing + fiscal stimulus |
| Overheat | Commodities (oil / copper) | Equities (cyclical / value) | Bonds | Hiking cycle begins |
| Stagflation | Cash / short-duration bonds | Gold | Equities | Policy dilemma |
| Recession | Bonds (long duration) | Gold | Equities / commodities | Rate cuts + quantitative easing |

#### China-Specific Adjustments

- **Real-estate cycle**: property sales / investment is a core variable in China's economy, and the policy response during downturns determines the turning point
- **Infrastructure offset**: when property is weak, infrastructure often strengthens (countercyclical adjustment), so track the pace of special-bond issuance
- **Export orientation**: external demand (US PMI / Eurozone PMI) affects manufacturing conditions
- **Policy-driven market**: tone-setting from Politburo meetings / the Central Economic Work Conference matters more than the data itself

## Analysis Framework

### Steps for Building a Macro Dashboard

1. **Data collection**: rates (US 10Y / China 10Y government bonds), FX (DXY / USD-CNY), commodities (gold / oil / copper), capital flows (northbound / EPFR)
2. **Cycle positioning**: growth and inflation trend (accelerating / decelerating / topping / bottoming) → clock stage (recovery / overheat / stagflation / recession) and early / mid / late; policy stance: hiking / cutting / pause? Strong-dollar or weak-dollar cycle?
3. **Policy impact**: policy events of the last 30 days, their intent (support growth / control inflation / contain risk), transmission to each asset and the lag (monetary 6-12 months, fiscal 3-6 months)
4. **Factor scoring**: score each macro factor from -2 to +2 (-2 = extremely bearish, +2 = extremely bullish)
5. **Asset mapping**: macro factor scores and clock stage → overweight / neutral / underweight for A-shares, Hong Kong, US equities, bonds, commodities and cash, plus style (growth vs value, large vs small) and sector (cyclical / defensive / growth) tilts

### Example Macro Factor Scoring

```python
macro_factors = {
    "fed_policy": +1,      # Hiking pause, dovish tilt
    "cny_pressure": -1,    # RMB depreciation pressure
    "geopolitical": 0,     # Neutral geopolitical risk
    "northbound_flow": +2, # Persistent net northbound buying
    "usd_cycle": -1,       # Stronger USD
}
# Composite score = sum(values) / len(values) = +0.2 → neutral to mildly bullish
```

## Output Format

```
## Macro Analysis Report

### Core Data Snapshot
| Indicator | Latest | Previous | Trend |
|------|--------|------|------|
| China PMI | 50.2 | 49.8 | ↑ |

### Cycle Positioning
- Economic cycle stage: [early recovery / mid-overheat / late stagflation / mid-recession] — basis in 2-3 sentences
- Federal Reserve: [late hiking / pause / early cutting]
- Dollar cycle: [strong / range-bound / weak]
- China monetary policy: [easing / neutral / tightening]

### Factor Scores (-2 ~ +2)
| Factor | Score | Basis |
|------|------|------|
| Central bank policy | +1 | Fed paused hiking and the market expects cuts this year |
| FX pressure | -1 | USD/CNY broke above 7.2 and FX settlement turned into deficit |
| Capital flows | +2 | Northbound net buying exceeded 20 billion RMB continuously |

### Asset Allocation Recommendations
- China A-shares: [overweight / neutral / underweight] — rationale
- Hong Kong stocks: [overweight / neutral / underweight] — rationale
- Gold: [overweight / neutral / underweight] — rationale
- US Treasuries: [overweight / neutral / underweight] — rationale

### Risk Warnings
- [specific risk events and potential impacts]
```

## Notes

- Macro analysis provides directional guidance, not precise timing. Leave timing to skills such as `technical-basic` or `volatility`
- Central-bank policy judgment should be based on official statements and meeting minutes. Do not over-interpret unofficial messages
- Exchange-rate forecasting has large errors. PPP deviations can persist for years, so use it for direction only, not exact levels
- Northbound flows contain noise (arbitrage / hedging), so persistence matters (at least 3 consecutive days in the same direction)
- Geopolitical shocks are usually short-lived (1-4 weeks) unless they change fundamentals (such as long-term sanctions or trade wars)
- Data timeliness: PMI is the timeliest (start of month), GDP the most delayed (quarter-end + 15 days); marginal change matters more than levels
- China: policy intent outweighs the data — Politburo / Central Economic Work Conference tone-setting has the highest priority
- Avoid hindsight: analyze with the information available at the time
- This framework is not investment advice and is for research backtesting only
