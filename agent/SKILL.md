---
name: vibe-trading
version: 0.1.20
description: Professional finance research toolkit — backtesting (13 engines + benchmark comparison panel), factor analysis, Alpha Zoo (478 pre-built alphas across qlib158/alpha101/gtja191/academic/fundamental), options pricing, 86 finance skills, 31 multi-agent swarm teams, Trade Journal analyzer, and Shadow Account (extract → backtest → render) across 25 market-data sources (tushare, yfinance, okx, binance, akshare, baostock, tencent, ccxt, futu, mt5, local, eastmoney, sina, yahoo, pykrx, india_broker, longbridge, nobitex, wallex, b3_cotahist, plus optional-key finnhub/alphavantage/tiingo/fmp/gildata).
dependencies:
  python: ">=3.11,<3.15"
  pip:
    - vibe-trading-ai
env:
  - name: TUSHARE_TOKEN
    description: "Tushare API token for China A-share data (optional — HK/US/Canada/crypto work without any key)"
    required: false
  - name: OPENAI_API_KEY
    description: "OpenAI-compatible API key — only needed for run_desk (multi-agent teams). All other tools work without it."
    required: false
  - name: LANGCHAIN_MODEL_NAME
    description: "LLM model name for run_desk (e.g. deepseek/deepseek-v4-pro). Only needed if using run_desk."
    required: false
mcp:
  command: vibe-trading-mcp
  args: []
---

# Vibe-Trading

Professional finance research toolkit with AI-powered backtesting (13 engines), multi-agent teams, 86 specialized skills, the **Alpha Zoo** (478 pre-built quantitative alphas across qlib158 / alpha101 / gtja191 / academic / fundamental with one-line CLI benchmarking), and the Shadow Account loop — extract your implicit trading rules from a journal, backtest them across A股/港股/美股/crypto, then see where they would have served you better.

## Setup

```bash
pip install vibe-trading-ai
```

> **Package name vs commands:** The PyPI package is `vibe-trading-ai`. Once installed, you get:
>
> | Command | Purpose |
> |---------|---------|
> | `vibe-trading` | Interactive CLI / TUI |
> | `vibe-trading serve` | Launch FastAPI web server |
> | `vibe-trading-mcp` | Start MCP server (for Claude Desktop, OpenClaw, Cursor, etc.) |

Add to your agent's MCP config:

```json
{
  "mcpServers": {
    "vibe-trading": {
      "command": "vibe-trading-mcp"
    }
  }
}
```

### API Key Requirements

Core research MCP tools work with zero API keys for HK/US/Canada/crypto. After `pip install`, backtesting, market data, factor analysis, options pricing, chart patterns, web search, document reading, trade journal analysis, shadow-account extraction/backtest/report, the Alpha Zoo (478 pre-built alphas), and all 86 skills are ready to use. IBKR tools require a local TWS / IB Gateway session; `run_desk` requires an LLM key.

| Feature | Key needed | When |
|---------|-----------|------|
| HK/US/Canada equities & crypto | None | Always free (yfinance / yahoo + OKX) |
| China A-share data | None | Free via akshare / baostock / tencent / sina / eastmoney fallback (`TUSHARE_TOKEN` optional for premium quality) |
| Premium US fundamentals/quotes | `FINNHUB_API_KEY` / `ALPHAVANTAGE_API_KEY` / `TIINGO_API_KEY` / `FMP_API_KEY` | Only for optional-key providers (graceful fallback to free sources) |
| Background research desk (`run_desk`) | `OPENAI_API_KEY` + `LANGCHAIN_MODEL_NAME` | Desk runs the playbook with a lead agent and research workers |

## What You Can Do

### Personal strategies and forward shadow accounts

1. Import a complete trade journal, opening cash, external flows and coverage date with `paper_trade(action="import")`. Inspect `paper_account(action="strategies")` for learned entry rules, exit and sizing assumptions and two holdout checks.
2. With the selected source and version, request `review` for historical discipline replay or `backtest` for original-market, transfer and robustness experiments. Neither is required to start a simulation.
3. Use `create` for ordinary simulation or `track` to start from reconciled current holdings. Read daily settlement status with `paper_account(action="show")` and use `paper_account(action="compare")` for common closes. Real trades never trigger simulated orders.
4. Check the last automatic settlement before requesting a manual update. A missing journal update limits the comparison to shared closes.

### Backtesting
Create and run quantitative strategies across 13 engines (ChinaA, GlobalEquity, IndiaEquity, KoreaEquity, VietnamEquity, BrazilEquity, ArgentinaEquity, TaiwanEquity, Crypto, ChinaFutures, GlobalFutures, Forex, cross-market Composite) plus an options portfolio engine, with 25 market-data sources (auto-detect + ordered fallback):
- **HK/US equities** via yfinance / yahoo (free, no API key); optionally via **Longbridge** historical OHLCV (`longbridge`, requires the optional SDK and `LONGBRIDGE_APP_KEY` / `LONGBRIDGE_APP_SECRET` / `LONGBRIDGE_ACCESS_TOKEN`). To force it for a run, set `"source": "longbridge"` in `config.json`.
- **Canada equities (TSX/TSXV)** via yahoo / yfinance using Yahoo's canonical `<TICKER>.TO` (TSX, e.g. `TD.TO`) or `<TICKER>.V` (TSXV, e.g. `PNG.V`) suffixes — free, no API key. The GlobalEquity engine uses CAD identity, whole-share orders, configurable Canadian commission/slippage, and the TSX/TSXV price-increment grid.
- **India equities (NSE/BSE)** via yahoo / yfinance using `<SYMBOL>.NS` (NSE, e.g. `RELIANCE.NS`) or `<SCRIP>.BO` (BSE, e.g. `500325.BO`) — free, no API key. The `IndiaEquityEngine` models T+1 delivery, no overnight shorts (set `allow_short` for intraday), configurable circuit bands, 1-share lots, and the STT/stamp-duty/exchange/GST cost stack. Optionally back-fill from your live broker via the `india_broker` source (Shoonya/Dhan; requires broker login).
- **Korea equities (KRX: KOSPI/KOSDAQ)** via pykrx using `<CODE>.KS` (KOSPI, e.g. `005930.KS`) or `<CODE>.KQ` (KOSDAQ, e.g. `247540.KQ`) — free, no API key (`pip install "vibe-trading-ai[krx]"`; yahoo/yfinance fallback needs no extra). pykrx serves **daily bars only** (an intraday request falls through to another source) and its adjusted series is Naver-backed rather than a verbatim KRX print. The `KoreaEquityEngine` models same-day round trips (no T+1), the ±30% daily price limit measured from the previous close and quantized to the KRX tick grid, tick-rounded fills, the 0.20% sell-side transaction tax (2026 rate), and 1-share lots. It is **long-only**: `allow_short` is refused, because KRX covered-short and uptick rules cannot be enforced on daily bars.
- **Vietnam equities (HOSE)** via yahoo / yfinance using `<TICKER>.VN` (e.g. `VIC.VN`) — no API key. Yahoo officially lists HOSE but not HNX or UPCOM; those venues are unsupported and need the `local` source. yfinance is an unofficial Yahoo client, so availability is best-effort and subject to Yahoo's personal-use terms. The `VietnamEquityEngine` approximates the formal T+2 settlement cycle — shares bought on day T normally become sellable during the afternoon session on T+2, informally called T+1.5 — as a two-bar hold on daily data (`vn_settlement_bars` covers scenario testing and future rule changes). It applies HOSE's normal ±7% band around the reference price, rounding the ceiling down and the floor up to the 10/50/100-VND tick grid, and uses 100-share round lots; odd-lot trading is not modelled. Costs are configurable brokerage plus, for individual investors, 0.1% sell-side personal income tax on gross proceeds. It is **long-only**, because operational cash-equity short selling is not generally available in Vietnam.
- **Taiwan equities (TWSE/TPEx)** via yahoo / yfinance using `<CODE>.TW` (TWSE, e.g. `2330.TW`) or `<CODE>.TWO` (TPEx, e.g. `6488.TWO`) — no API key. yfinance is an unofficial Yahoo client, so availability is best-effort and subject to Yahoo's personal-use terms, and Yahoo's series are dividend-adjusted, which moves prices off the exchange tick grid. The `TaiwanEquityEngine` applies the ±10% daily price limit around the previous close (ceiling floored and floor ceiled onto the tick grid), 1000-share board lots (odd-lot trading is not modelled), a brokerage fee (0.1425% standard rate, configurable discount, NT$20 minimum per leg) and a sell-side securities transaction tax (0.3% for stocks, 0.1% for ETFs). Shares bought on day T may be sold on the next bar, so there is no settlement hold. It is **long-only**, because margin and short selling are not modelled.
- **Cryptocurrency** via OKX or CCXT/100+ exchanges (free, no API key)
- **China A-shares** via AKShare / baostock / tencent / sina / eastmoney (free, no API key) — `TUSHARE_TOKEN` optional for premium quality
- **Futures, forex, macro** via AKShare (free, no API key)
- **HK & A-share equities** via Futu (broker login required, optional)
- **Local CSV/parquet bars** via the `local` loader (offline, no network)
- **Data partner: [Gildata](https://www.gildata.com/products/datamap)** — financial queries, stock screening, security search candidates and Shannon portfolio diagnosis each require a token and explicit opt-in.
- **Premium US data** via optional-key finnhub / alphavantage / tiingo / fmp (graceful fallback to free sources)

Factors: the Alpha101 and QLib158 zoos are tagged for the `equity_in` and `equity_kr` universes, so they compute on NSE/BSE and KRX bars (the GTJA191 zoo stays China-only). Live/paper India trading uses the Shoonya / Dhan connectors (paper + read-only live; live order placement is structurally disabled because those brokers expose no paper/live switch). Live/paper Korea equity trading uses the **KIS** connector (한국투자증권; genuine 모의투자 paper sandbox on a separate host/port from 실전투자 live, plus read-only live — no mandate-gated live-trade profile yet). Live/paper Korea crypto trading uses the **Upbit** connector (KRW markets; paper + read-only live — no runtime paper/live discriminator, so live order placement is structurally disabled, same as Shoonya/Dhan). Read-only Korea/US equity access is also available via the **Toss Securities** connector (토스증권) — no verified sandbox, so order placement always refuses, same as Trading 212.

Example workflow:
1. Use `list_skills()` to discover strategy patterns
2. Use `load_skill("strategy-generate")` for the strategy creation guide
3. Use `write_file()` to create `config.json` and `code/signal_engine.py`
4. Use `backtest()` to run and get metrics (Sharpe, return, drawdown, etc.)

### Multi-Agent Swarm Teams
31 pre-built agent teams for complex research:
- **Investment Committee**: bull/bear debate → risk review → PM decision
- **Global Equities Desk**: A-share + HK/US + crypto → global strategist
- **Crypto Trading Desk**: funding/basis + liquidation + flow → risk manager
- **Earnings Research Desk**: fundamentals + revisions + options → earnings strategist
- **Macro/Rates/FX Desk**: rates + FX + commodities → macro PM
- **Quant Strategy Desk**: screening → factor research → backtest → risk audit
- **Risk Committee**: drawdown, tail risk, regime analysis
- **Research**: source collection → requested calculations → report; task tools and selected evidence enforce the handoff
- And 23 more specialized teams

Use `list_swarm_presets()` to find a built-in research playbook. `run_desk` accepts the research request and returns a run ID and panel link immediately. Use `desk_runs` to list runs, check status, read the report and evidence, or cancel. `run_swarm` is a launch alias.

For a collection → calculation → report workflow, select `research` and pass
`data_request`, `analysis_request` and `report_request` in `variables`: data
coverage in the first, the requested calculations in the second, the report
question, audience and language in the third. All three are required; a run that
lacks one is refused before any task starts, and none is inferred by copying the
whole question into every task. Collection has no shell or calculation tool; the
editor has only `read_file` and `write_file`. The analyst delivers `metrics.json`
and `compute.py`; the runtime copies `metrics.json` into the editor's workspace,
and the editor receives the metrics, the computation source, the collected source
metadata and the successful shell record whose output hash matches the metric
file. A missing execution record stays an explicit gap. This preset skips the
run-level recent-price prefetch and gets its data through the collection task.

A preset task can narrow `tools` within its agent's whitelist (`[]` means no
tools; omitted inherits; a tool outside the agent's list is refused when the run
is built). `input_from: {alias: task_id}` keeps the full report-and-evidence
handoff. To hand over only selected evidence instead:

```yaml
input_from:
  data:
    task: collect
    kinds: [observation]
  results:
    task: analyze
    files:
      - {path: metrics.json, copy_to: metrics.json, execution: true}
      - compute.py
```

`kinds` picks recorded tool observations (inherited sources included),
`calculation` (the producer's own shell and `quantlib_call` records) and
`analysis` (every file the producer wrote); `files` names producer-workspace
files. Kinds and files are additive. A selected alias never receives the
producer's prose report. A missing kind or file is listed under `unavailable`,
never replaced by another source. `copy_to` copies the file into the consumer's
workspace and refuses to overwrite a changed copy or a runtime path;
`execution: true` binds the file to a successful shell record of its current
hash, and a missing record is a gap, not a rerun. Selected values arrive within
the tool-result size budget; a larger value keeps its file reference. The full
copy of every upstream observation, calculation and file stays in
`upstream/audit.json`. These record provenance, not semantic verification.
Selectors are checked before dispatch (unknown task, task not upstream in the
DAG, path outside the workspace). `read_file` and `__data_ref__` select one JSON
value with an RFC 6901 `pointer`; a pointer that names nothing is an error, never
the whole document. `/swarm inspect research` or
`vibe-trading --swarm-inspect research` shows the task tools, input bindings,
prefetch setting and DAG without a model call.

### Alpha Zoo (478 pre-built alphas)
One-line cross-sectional IC / IR / alive-reversed-dead categorisation across five bundled zoos:
- **qlib158** (154 alphas) — Microsoft Qlib's `Alpha158` feature handler, Apache-2.0 with pinned commit SHA.
- **alpha101** (101 alphas) — Kakushadze (2015) "101 Formulaic Alphas" (arXiv:1601.00991), written from the paper appendix.
- **gtja191** (191 alphas) — Guotai Junan 2014 "191 Short-period Trading Alpha Factors" research report.
- **academic** (12 factors) — Fama-French 5 + Carhart momentum + Jegadeesh reversal + George-Hwang 52-week-high + Amihud illiquidity + Harvey-Siddique skew + Frazzini-Pedersen betting-against-beta (price-based proxies) + a correlation-rewiring stability score (from the in-repo correlation-regime skill).
- **fundamental** (20 factors) — PIT-safe earnings yield, ROE, gross profitability and asset growth, plus ten SEC XBRL additions: book-to-market, FCF yield, accruals, ROA, CFO yield, operating margin, cash-to-assets, leverage, revenue growth and earnings growth, from daily fundamental panels; three CN A-share daily-valuation factors (PB, PS_TTM, dividend yield) fed by the ``val:*`` panel namespace from tushare daily_basic; and three industry-neutralized variants of those CN value factors, z-scored within Shenwan L1 peers against a PIT SW2021 industry tag from tushare index_member_all (membership is point-in-time; the SW2021 taxonomy itself is retroactive).

Each alpha ships with `__alpha_meta__` (formula LaTeX + theme + universe + warmup + columns required), guarded by an AST purity gate + 300-row lookahead sentinel test. Use the `vibe-trading alpha {list,show,bench,compare,export-manifest}` CLI, the `/alpha/*` REST routes (browser at `/alpha-zoo`), or compose multi-factor signals via `ZooSignalEngine.from_zoo(...)`.

### Finance Skills (86)
Comprehensive knowledge base covering:
- Technical analysis (candlestick, Elliott wave, Ichimoku, SMC, harmonic, chanlun)
- Quantitative methods (factor research, ML strategy, pair trading, multi-factor)
- Risk management (VaR/CVaR, stress testing, hedging)
- Options (Black-Scholes, Greeks, multi-leg strategies, payoff diagrams)
- HK/US equities (SEC filings, earnings revisions, ETF flows, ADR/H-share arbitrage)
- Crypto trading desk (funding rates, liquidation heatmaps, stablecoin flows, token unlocks, DeFi yields)
- Behavioral finance, trade journal diagnostics, shadow account
- Macro analysis, credit research, sector rotation, and more

Use `load_skill(name)` to access full methodology docs with code templates.

### Research projects
A research project keeps ideas (hypotheses, strategies, factors), versioned notes and the runs behind them across sessions, under `~/.vibe-trading/projects/`. Over MCP, `project` searches ideas with their per-regime evidence (evidence-gated by default: a strategy with missing or insufficient regime evidence is never recommended), reads notes and compares or exports their revisions; `project_write` only adapts a stored strategy or rebuilds its evidence from local runs. Projects, ideas and notes are created from the Web UI (`/projects`), the `vibe-trading project` CLI or a chat session. Load the `research-projects` skill for the workflow.

## Available MCP Tools (87)

| Tool | Description | API Key |
|------|-------------|---------|
| `list_skills` | List all 86 finance skills | None |
| `load_skill` | Load full skill documentation | None |
| `start_research_goal` | Create an auditable research goal | None |
| `get_research_goal` | Read the current research goal | None |
| `add_goal_evidence` | Attach evidence to a research goal | None |
| `update_research_goal` | Edit a research goal's objective or summary in place | None |
| `update_research_goal_status` | Update goal lifecycle status | None |
| `research_lab` | Frozen-input cost scenarios, training-only parameter selection and OOS/holdout, factor contracts and offline task replay | None |
| `backtest` | Run vectorized backtest engine | None* |
| `paper_account` | Inspect personal strategies, simulations, NAV history and forward comparisons | None |
| `paper_trade` | Import journals, review or test strategies, manage simulations and settle forward shadow accounts | None* |
| `paper_trade_step` | Deterministic paper matching; optional caller IDs and scheduled cancellation for single-day cn_a 5m orders-mode research; never places real orders | None* |
| `paper_trade_reconcile` | Independently replay paper fills, fees, positions and NAV continuity | None* |
| `factor_analysis` | IC/IR analysis + layered backtest | None* |
| `alpha_zoo` | Browse bundled alpha metadata and registry health | None |
| `alpha_bench` | Benchmark one alpha or a complete zoo | None* |
| `analyze_options` | Black-Scholes price + Greeks | None |
| `analyze_options_payoff` | Multi-leg expiry payoff + spot/IV scenarios | None |
| `compare_options_strategies` | Compare named option strategies on shared expiry and spot/IV grids | None |
| `pattern_recognition` | Detect chart patterns (H&S, double top, etc.) | None |
| `get_market_data` | Fetch OHLCV data (auto-detect + ordered fallback across 25 sources) | None* |
| `get_fund_flow` | Capital fund-flow (main/retail net inflow) | None* |
| `get_dragon_tiger` | Dragon-tiger list (龙虎榜) top buyer/seller seats | None* |
| `get_northbound_flow` | Northbound (Stock Connect) net flow | None* |
| `get_southbound_flow` | Southbound (Stock Connect) net buy into HK (Eastmoney/HKEX) | None |
| `get_margin_trading` | Margin trading & short-selling balances | None* |
| `get_block_trades` | Block-trade (大宗交易) records | None* |
| `get_shareholder_count` | Shareholder-count history per symbol | None* |
| `get_lockup_expiry` | Restricted-share lockup release schedule | None* |
| `get_sector_info` | Sector / industry constituents & performance | None* |
| `get_research_reports` | Sell-side analyst research reports | None* |
| `get_stock_news` | Market & company news headlines | None* |
| `get_sec_filings` | SEC EDGAR filings (10-K/10-Q/8-K, etc.) | None |
| `get_financial_statements` | Income / balance / cash-flow statements | None* |
| `history_data` | Plan/resume quota-bounded historical datasets through compatible market/interval routes; unsampled pages with explicit coverage status | None |
| `get_options_chain` | Options chain (strikes, IV, OI, Greeks) | None* |
| `get_stock_profile` | Valuation, analyst estimates & institutional holdings (US/HK) | None |
| `screen_market` | Market screener with fundamental/technical filters | None* |
| `search_symbol` | Symbol / ticker search across markets | None |
| `get_macro_series` | FRED macroeconomic series | FRED_API_KEY |
| `get_fund_nav` | Chinese off-exchange fund NAV history | GILDATA_TOKEN + fund_nav opt-in |
| `get_cn_macro_series` | China macro/industry EDB series (NL query) | GILDATA_TOKEN + macro_series opt-in |
| `get_cn_announcements` | A-share/HK/fund announcement search (NL query) | GILDATA_TOKEN + announcements opt-in |
| `search_broker_reports` | Broker research search over the Juyuan library (NL query) | GILDATA_TOKEN + broker_reports opt-in |
| `iwencai_search` | A-share natural-language research search | IWENCAI_KEY |
| `web_search` | Search the web via DuckDuckGo | None |
| `read_url` | Fetch web page as Markdown | None |
| `read_document` | Extract text from PDF/DOCX/XLSX/PPTX/images | None |
| `write_file` | Write files (config, strategy code) | None |
| `read_file` | Read file contents, or one JSON value by RFC 6901 pointer | None |
| `read_run_artifact` | Structured run-artifact reads (rows / downsample / meta) | None |
| `list_backtest_runs` | Discover earlier backtest runs (paged, per session or all) and their `run_dir`s | None |
| `project` | Read research projects: evidence-gated idea search, per-regime evidence, versioned notes (search / get / compare / export / decay_check) | None |
| `project_write` | Adapt a stored strategy or rebuild its regime-evidence cache (`adapt` / `refresh_evidence` only); writes only the research-project store, never an order | None |
| `analyze_trade_journal` | Parse broker CSV → profile + behavior diagnostics | None |
| `extract_shadow_strategy` | Legacy reports only. Distill 3-5 if-then rules from profitable roundtrips | None |
| `run_shadow_backtest` | Legacy reports only. Multi-market backtest + delta-PnL attribution | None* |
| `render_shadow_report` | Legacy reports only. HTML/PDF shadow report (8 sections + charts) | None |
| `scan_shadow_signals` | Legacy reports only. Today's symbols matching the shadow's cadence | None |
| `list_swarm_presets` | List multi-agent team presets | None |
| `run_desk` | Start a background research run | LLM key |
| `run_swarm` | Compatibility alias for `run_desk` | LLM key |
| `desk_runs` | List, inspect, read or cancel Desk runs | None |
| `cancel_swarm` | Request cooperative cancellation by run ID | None |
| `get_swarm_status` | Poll swarm run status without blocking | None |
| `get_run_result` | Get final report and task summaries | None |
| `list_runs` | List recent swarm runs with metadata | None |
| `reap_stale_runs` | Finalize stale swarm runs | None |
| `retry_run` | Re-run a failed/stale swarm run | LLM key |
| `trading_connections` | List selectable connector profiles | None |
| `trading_select_connection` | Select the default connector profile | None |
| `trading_check` | Check connector readiness | Connector app/OAuth |
| `trading_account` | Read account summary from selected connector | Connector app/OAuth |
| `trading_positions` | Read positions from selected connector | Connector app/OAuth |
| `trading_orders` | Read open orders from selected connector | Connector app/OAuth |
| `trading_quote` | Read a quote snapshot from selected connector | Connector app/OAuth |
| `trading_history` | Read historical bars from selected connector | Connector app/OAuth |
| `get_institutional_holdings` | SEC 13F-HR holdings by manager/ticker + quarter-over-quarter position diffs | None |
| `etf_holdings` | ETF look-through — SEC N-PORT (US) and full-book A-share fund reports | None |
| `prediction_market` | Event-contract search/market/history as labelled implied probability | None |
| `research_papers` | arXiv + OpenAlex search/read with source-anchored claim extraction | None |
| `quantlib_call` | Pure-compute finance math: 235 read-only callables across 25 modules (311 library exports) | None |
| `cashflow_performance` | XIRR / MOIC / DPI / TVPI / TWR / Modified Dietz over dated cash flows | None |
| `orderbook_depth` | Crypto L2 ladder — spread bps, depth imbalance, impact cost | None |
| `sentiment` | Local lexicon text scoring + crypto Fear & Greed Index | None |
| `technical_indicators` | RSI / MACD / Bollinger / SMA / EMA through the existing loaders | None* |
| `get_fundamentals` | PIT-safe SEC fundamentals panels (filed-date anchored) | None |

<sub>*A-share symbols require `TUSHARE_TOKEN`. HK/US/Canada/crypto are free. Trading connector rows use the selected connector profile, e.g. IBKR local TWS/Gateway or Robinhood MCP OAuth.</sub>

## Quick Start

```bash
pip install vibe-trading-ai
```

That's it — no API keys needed for HK/US/Canada/crypto markets. Start using `backtest`, `get_market_data`, `analyze_options`, `analyze_trade_journal`, `paper_trade`, `web_search`, the **Alpha Zoo** (`vibe-trading alpha bench --zoo gtja191 --universe csi300 --period 2018-2025`), and all 86 skills immediately.

## Loading Tools from External MCP Servers

The built-in agent can load tools from your own external MCP servers in addition to its local toolset.

> **Note:** This is the *MCP client* path — the opposite of the MCP plugin listed above. The plugin above makes Vibe-Trading's tools available to your agents. This section lets Vibe-Trading's own agent call tools from *your* servers.

### Setup

Create `~/.vibe-trading/agent.json`:

```json
{
  "mcpServers": {
    "my-server": {
      "command": "uvx",
      "args": ["my-mcp-server"],
      "toolTimeout": 30,
      "enabledTools": ["*"]
    }
  }
}
```

Ordinary external MCP tools appear automatically in every `vibe-trading run` / `vibe-trading chat` call. They are injected after local tools under stable names: `mcp_<server>_<tool>`. Live-broker MCP servers are consumed through the connector-scoped `trading_*` tools instead of exposing raw `mcp_<broker>_*` tools to the agent.

### Official IBKR MCP read-only probe

Add Interactive Brokers' official MCP endpoint as a read-only external server:

```json
{
  "mcpServers": {
    "ibkr": {
      "type": "streamableHttp",
      "url": "https://api.ibkr.com/v1/api/mcp-public",
      "auth": {
        "type": "oauth",
        "scopes": ["mcp.read"],
        "clientName": "Vibe-Trading",
        "cacheDir": "~/.vibe-trading/live/ibkr/oauth"
      },
      "enabledTools": ["*"]
    }
  }
}
```

Authorize it with `vibe-trading connector authorize ibkr-live-official-mcp-readonly`. The wildcard is accepted
only for this `mcp.read` probe. Generic `trading_account` and `trading_positions`
calls stay disabled until IBKR publishes stable read tool names that Vibe-Trading
can map safely; `mcp.write` requires an explicit tool allowlist and live
order-guard handling. If IBKR issues a pre-registered OAuth client, add
`clientId` and `clientSecret` inside `auth`.

### Official eToro Public API MCP (discovery + dev)

eToro ships a hosted MCP at `https://mcp.public-api.etoro.com` with live OpenAPI
route discovery (`get-all-routes`, `get-route-spec`) and optional execution
(`execute-read`, `execute-write`). Use it for **API exploration and codegen** —
production agent trading in Vibe-Trading goes through the built-in `etoro-*`
connector profiles and `trading_*` / `etoro_*` tools (mandate gate on live writes).

Add to `~/.vibe-trading/agent.json` (credentials on the connection, not in chat):

```json
{
  "mcpServers": {
    "etoro-public-api": {
      "type": "streamableHttp",
      "url": "https://mcp.public-api.etoro.com",
      "headers": {
        "x-api-key": "YOUR_PUBLIC_API_KEY",
        "x-user-key": "YOUR_USER_KEY"
      },
      "enabledTools": ["get-all-routes", "get-route-spec", "execute-read"]
    }
  }
}
```

Omit `execute-write` unless you want the MCP to place trades directly (bypasses
Vibe-Trading's live mandate gate). Install skill:
`https://mcp.public-api.etoro.com/skill`

### Trading connector profiles

The public trading surface is connector-first. Choose a connector profile, then
paper/live is just an attribute under that connector.

```bash
pip install "vibe-trading-ai[ibkr]"
vibe-trading connector list
vibe-trading connector use ibkr-paper-local
vibe-trading connector configure ibkr-paper-local --yes
vibe-trading connector check
vibe-trading connector account
vibe-trading connector positions
vibe-trading connector orders
vibe-trading connector quote AAPL
vibe-trading connector history AAPL --duration "30 D" --bar-size "1 day"
```

Live-runner model spending is independent of mandate trade limits. Operators
configure it through Runtime / the chat runner panel, or
`vibe-trading connector runner-settings --profile robinhood-live-mcp`
(`--file settings.json` saves settings while stopped). Defaults are one model
decision every 15 minutes, 26 decisions and 1,000,000 reported tokens per UTC day,
with fresh conversation context per decision. A once-daily time and IANA timezone
are optional. Dollar limits require operator-supplied input/output prices and are
estimates, not provider billing guarantees. Usage is checked after each response;
budget exhaustion or missing usage activates the existing kill switch. The agent
must not edit this operator state or raise its own spending limits.

Default ports are TWS paper `7497`, IB Gateway paper `4002`, TWS live-readonly
`7496`, and IB Gateway live-readonly `4001`.

### Config fields

| Field | Required | Default | Description |
|-------|----------|---------|-------------|
| `type` | stdio: no, HTTP: yes | inferred only for stdio | Transport type. Use `sse` or `streamableHttp` for URL-based servers. |
| `command` | stdio: yes | — | Executable to launch |
| `args` | no | `[]` | Command arguments |
| `env` | no | `{}` | Extra env vars for the subprocess |
| `url` | HTTP: yes | — | Remote SSE / streamable HTTP endpoint URL |
| `headers` | no | `{}` | Extra HTTP headers for SSE / streamable HTTP servers |
| `toolTimeout` | no | `30` | Seconds before a tool call is cancelled |
| `enabledTools` | no | `["*"]` | Allowlist of remote tool names. `["*"]` enables all |

For URL-based transports, `type` is required. The agent no longer guesses between SSE and streamable HTTP from the URL suffix.

### Per-session override (API)

> **Security — disabled by default.** `mcpServers` defines subprocess `command`/`args`/`env` and is therefore restricted to operator-level trust. API callers **cannot** inject MCP server definitions through `POST /sessions` unless the server operator explicitly opts in.

To enable session-level MCP injection, set the environment variable on the server before starting the agent:

```bash
export ALLOW_SESSION_MCP_SERVERS=1
```

With the opt-in active, pass `mcpServers` inside `session.config` to extend or replace the global config for that session only:

```json
{
  "config": {
    "mcpServers": {
      "research": {
        "command": "uvx",
        "args": ["research-mcp"],
        "enabledTools": ["search"]
      }
    }
  }
}
```

Without `ALLOW_SESSION_MCP_SERVERS=1`, any `mcpServers` key in `session.config` is silently stripped before config loading. The global operator config on disk (`~/.vibe-trading/agent.json`) is always respected regardless of this flag.

### v1 limits

- **Transport:** stdio, SSE, and streamable HTTP.
- **Execution:** serial only. MCP tools never enter the parallel readonly path.
- **Surfaces:** tools only. Resources and prompts are not exposed.
- **Swarm:** MCP tools are excluded from Swarm worker registries in v1.
- **Hot reload:** not supported. Restart the process to pick up config changes.

### Failure handling

| Case | Behavior |
|------|----------|
| Missing config file | falls back to empty config — no MCP servers loaded |
| Invalid config file | logs a warning and falls back to empty config |
| Server fails to start | that server is skipped; local tools and other servers still load |
| Tool call times out | returns a normalized error payload instead of raising |
| Two server names collide after sanitization | deterministic hash suffix appended; operator warning emitted |



## Examples

**Backtest a MACD strategy on Apple:**
> Backtest AAPL with MACD crossover strategy (fast=12, slow=26, signal=9) for 2024

**Analyze my trade journal and build a Shadow Account:**
> Learn from uploads/trades.csv with 100000 USD opening cash, no external flows and coverage through 2026-09-30. Show me the holdout diagnostics and the opening balances before starting any forward tracking.

**Run an investment committee review:**
> Use run_desk with investment_committee preset to evaluate NVDA. Variables: target=NVDA.US, market=US

**Factor analysis on CSI 300:**
> Run factor_analysis on CSI 300 stocks using pe_ttm factor from 2023 to 2024

**Options analysis:**
> Use analyze_options: spot=100, strike=105, 90 days, vol=25%, rate=3%

**Multi-leg options payoff:**
> Use analyze_options_payoff for a 95/105 bull call spread at spot 100 with 30 days remaining: long one 95 call at premium 8, short one 105 call at premium 3, multiplier 100, commission rate 0.001.
