# CLI, API and scheduled research

## 🖥 CLI Reference

The interactive TUI (`vibe-trading`) now uses a terminal-native transcript: a startup banner, prompt rule, previous-turn recap, live activity rail, Markdown/table rendering, and run timing all stay in the CLI. Non-interactive invocations such as `vibe-trading run`, pipes, and `--json` remain script-friendly.

```bash
vibe-trading               # interactive TUI, also available as vibe-trading chat
vibe-trading run -p "..."  # single run
vibe-trading serve         # API server
vibe-trading alpha list    # browse 478 pre-built alphas; show / bench / compare / export-manifest sub-commands available
vibe-trading playbook list # five scheduled-research templates; show / create sub-commands available
vibe-trading project list  # research projects; show / search / create / note / link / refresh / adapt / scan / attach sub-commands available
vibe-trading channels status --local  # inspect IM channel config and install hints
vibe-trading provider doctor  # print redacted provider/proxy/package diagnostics
vibe-trading provider list    # shared provider catalog as JSON (no credentials)
```

<details>
<summary><b>Slash commands inside TUI</b></summary>

| Command | Description |
|---------|-------------|
| `/help` | Show keyboard shortcuts and command list |
| `/model` | Switch LLM provider and model |
| `/compact` | Summarize the current session context |
| `/memory` | List, show, search, edit or forget memory; `/memory theses` lists theses |
| `/history` | List sessions. Resume from the shell with `vibe-trading resume <session_id>` |
| `/goal` | Start / inspect a finance research goal |
| `/search` | Full-text search across all sessions |
| `/desk` | Desk presets for committee, quant, and risk |
| `/skill` | List available skills |
| `/show` | Show prior run by id |
| `/clear` | Clear current conversation |
| `/pine` | `/pine <run_id>` shows an existing strategy.pine file |
| `/journal` | Analyze trade journal CSV |
| `/shadow` | [journal]  Ask about personal strategies and shadow tracking |
| `/export` | Use `/export md` or `/export json` to save the current conversation in the working directory. Existing files are kept. |
| `/fork` | Fork the current session from a turn |
| `/debug` | Toggle per-turn statistics |
| `/comps` | Comparable company analysis (peer multiples -> implied range) |
| `/dcf` | Discounted cash flow valuation with sensitivity grid |
| `/attrib` | Brinson-Fachler attribution (allocation vs selection) |
| `/memo` | Investment memo — thesis, variant view, scenarios, kill criteria |
| `/earnings` | Earnings review — surprise bridge from revenue to EPS |
| `/screen` | Systematic idea screen — hypothesis, funnel, survivor queue |
| `/playbook` | Scheduled research templates (list / run / schedule) |
| `/connector` | Trading connector profiles (status / start / halt) |
| `/halt` | Kill switch — halt ALL live trading now |
| `/resume` | Clear the kill switch (re-enable live trading) |
| `/data` | Data partner settings |
| `/quit` | Exit (also: q, exit, :q) |

</details>

<details>
<summary><b>Single run & flags</b></summary>

If the final text-only response contains tool-call markup, the agent gets one
additional text-only turn beyond its iteration cap to re-emit the answer. This
turn cannot execute tools or continue research, still obeys cancellation and
goal token budgets, and is included in usage and iteration counts. If it also
returns tool-call markup, the existing degraded fallback is returned.

```bash
vibe-trading run -p "Backtest BTC-USDT MACD strategy, last 30 days"
vibe-trading run -p "Analyze AAPL momentum" --json
vibe-trading run -f strategy.txt
echo "Backtest 000001.SZ RSI" | vibe-trading run
```

```bash
vibe-trading -p "your prompt"
vibe-trading --skills
vibe-trading desk presets
vibe-trading desk run investment_committee '{"target":"TSLA","market":"US"}'
vibe-trading list
vibe-trading show <run_id>
vibe-trading --code <run_id>
vibe-trading --pine <run_id>           # Export indicators (TradingView + TDX + MT5)
vibe-trading --trace <run_id>
vibe-trading --continue <run_id> "refine the strategy"
vibe-trading run -p "Re-test the idea on 2025 data" --project <project_id>   # work in a research project (pinned)
vibe-trading --upload report.pdf
```

`desk run` starts a Desk lead and prints the report when the run ends.
Use `desk inspect PRESET` to see inputs, `desk runs` to list runs, and `desk show RUN_ID` or `desk cancel RUN_ID` to inspect or stop one.
In chat, `/desk run` returns a run ID immediately. Use `vibe-trading desk compose "Compare two ETFs"` to save an editable workflow. MCP clients can use `run_desk` with action `roles`, `compose`, or `run` and `desk_runs` to list, inspect, read, or cancel runs.

Use `vibe-trading desk retry <id> --resume` or `/desk retry <id> --resume` to keep completed Desk steps.
Omit the resume flag for a fresh run. Agent and MCP clients can call
`desk_runs` with `action="retry"` or `action="resume"`.

```bash
vibe-trading alpha list --zoo gtja191 --limit 10
vibe-trading alpha show gtja191_171
vibe-trading alpha bench --zoo gtja191 --universe csi300 --period 2018-2025 --top 20
```

</details>

<details>
<summary><b>IM channels</b></summary>

IM channel adapters connect outside chat apps to the same session runtime used by the Web UI and CLI. Configure enabled adapters under `channels` in `~/.vibe-trading/agent.json`; SDK-backed adapters are optional extras, and missing SDKs report recovery hints instead of crashing the runtime.

**Telegram quick start (pip installation):** activate the same virtual environment
in both terminals, then upgrade the package and install its Telegram adapter:

```bash
python -m pip install -U "vibe-trading-ai[telegram]"
vibe-trading channels --help
```

Create a bot with `@BotFather`. Merge the following into
`~/.vibe-trading/agent.json`, replacing the token and sender ID (do not overwrite
other channel settings). `allow_from` accepts your numeric Telegram user ID or
username without `@`; listed senders do not need pairing approval.

```json
{
  "channels": {
    "telegram": {
      "enabled": true,
      "token": "YOUR_BOTFATHER_TOKEN",
      "allow_from": ["YOUR_TELEGRAM_USER_ID"]
    }
  }
}
```

Run `vibe-trading channels status --local` to check configuration and adapter
availability. Start `vibe-trading serve --port 8000` in terminal 1, then run
`vibe-trading channels start` in terminal 2 and send your bot a message.
For another port, set `VIBE_TRADING_API_URL` to that server's URL in terminal 2.
If `channels` is missing, check `python -m pip show vibe-trading-ai` in that
same environment and upgrade there; installing into one environment does not
update another environment's command. Missing SDK hints from `status --local`
mean the optional adapter still needs installation.

For long-running channel tasks, tune the central assistant-reply wait budget with `replyTimeoutS` (seconds, default `600`):

```json
{
  "channels": {
    "replyTimeoutS": 1800,
    "feishu": {
      "enabled": true
    }
  }
}
```

This controls how long the shared channel runtime waits for the agent session to produce an assistant message; adapter HTTP/socket timeouts remain adapter-specific.

```bash
vibe-trading channels status --local   # inspect config and missing SDK hints without API
vibe-trading channels status           # query the running API runtime
vibe-trading channels start            # start enabled adapters through the API
vibe-trading channels stop             # stop enabled adapters through the API
vibe-trading channels login weixin     # run an adapter login hook when needed
vibe-trading channels pairing --channel telegram list
```

Telegram long polling permits only one active `getUpdates` poller per bot
token. `vibe-trading serve` owns the channel runtime; it starts channels at
startup when `VIBE_TRADING_CHANNELS_AUTO_START=true`, and the Web UI controls
that same runtime. `vibe-trading channels start` sends a start request to the
running API server (`VIBE_TRADING_API_URL`, default
`http://127.0.0.1:8000`), so running it against that same server after
auto-start does not create another poller. Keep only one API server process
with a given Telegram bot token enabled. Separate server processes, or a CLI
configured to target a different server, each own a runtime and can conflict
when they use the same token.

`vibe-trading channels login feishu` saves the QR-authorized app credentials to
`~/.vibe-trading/agent.json` with owner-only file permissions before reporting
login success.

The built-in adapters cover `websocket`, `telegram`, `slack`, `discord`, `matrix`, `whatsapp`, `signal`, `qq`, `napcat`, `weixin`, `wecom`, `feishu`, `dingtalk`, `msteams`, `email`, and `mochat`. Use narrow extras such as `pip install "vibe-trading-ai[telegram]"`, or install the full channel set with `pip install "vibe-trading-ai[channels]"`.

**In-chat slash commands** (channel-agnostic, work in all 16 adapters):

| Command | Description |
|---------|-------------|
| `/new` | Reset the current session — the next message starts a fresh conversation |
| `/reset` | Alias for `/new` |
| `/newsession` | Alias for `/new` |
| `/pairing list` | Show pending sender-pairing requests (operators only) |

Commands are case-insensitive and must be sent as the entire message (e.g. `hello /new` is treated as a regular message, not a reset).

**Research projects in chats.** An IM session attaches to a [research project](research.md#research-projects) only when asked to; it is never attached by a save alone. In a group chat everyone shares one session, so an attached project applies to the whole chat: the agent works in it for every member's messages, and every member's saves go to it.

> **`/pairing` is operator-gated.** In-chat pairing-control commands are rejected unless the sender is listed as an operator — set `channels.operators` (cross-channel authority) or a channel section's own `operators` list in your channels config. With no operators configured, in-chat `/pairing` is refused (fail-closed) and pairing is managed only through the authenticated CLI (`vibe-trading channels pairing …`) and the auth-gated REST endpoint. This prevents any allow-listed group member from taking over pairing across channels.

**Configure from the Web UI**: the **IM Channels** panel on the Settings page configures channels without hand-editing files. Expand a channel to open its config panel: fields render from backend metadata, and secret values are never returned to the browser, only masked (`****` plus the last 4 characters). DingTalk is the first fully-guided channel: create an app at [open-dev.dingtalk.com](https://open-dev.dingtalk.com/), add the bot capability, enable Stream Mode (no public callback URL needed), copy the AppKey into Client ID and the AppSecret into Client Secret, then publish the app. QQ has joined it as a fully-guided channel: register a bot on the QQ Open Platform ([q.qq.com](https://q.qq.com/)), copy the AppID and AppSecret into the form, verify with **Test connection** before saving, then enable; no public callback URL is needed (WebSocket via the official botpy SDK). Email and WebSocket have joined as fully-guided channels: Email's **Test connection** probes the IMAP login, the mailbox folder and the SMTP login against your provider without sending anything, while WebSocket — a local server rather than a remote service — validates the TLS certificate/key material and the address availability on this machine; an address held by the already-running server reads as the expected state, not a failure. Saving a WebSocket config hot-swaps the server, so connected clients (including the Web UI chat) briefly disconnect and reconnect. Feishu has joined them as a fully-guided channel: create a custom app on the Feishu Open Platform ([open.feishu.cn](https://open.feishu.cn/), or [open.larksuite.com](https://open.larksuite.com/) for international Lark), add the bot capability, select the matching domain in the form, copy the App ID and App Secret, verify with **Test connection** before saving, then enable; no public callback URL is needed (WebSocket long connection via the official lark-oapi SDK). **Test connection** probes the values in the form before anything is saved and answers with an honest result code (`ok`, `invalid_credentials`, `network`, or `unsupported`). **Enable** applies immediately: a running channel runtime hot-swaps that one adapter with no process restart, and enabling auto-verifies credentials unless you explicitly choose **Enable anyway** after a failed check. Disabling a channel keeps its stored credentials, so re-enabling needs no re-entry. Only the built-in adapters are listed here; entry-points plugin channels remain file-configured.

Saves write the `channels.<name>` section of `~/.vibe-trading/agent.json` atomically. YAML config files are read-only for the web UI (JSON is required to edit from the browser), and the panel says so instead of failing. Channels without a dedicated guide render a generic form derived from their defaults.

</details>

## Keep chatting during a task

Web chat accepts follow-ups while a response or tool is running. In a terminal,
run `vibe-trading duplex` or resume with `vibe-trading duplex --session ID`.
Use one host per session directory. The regular terminal UI and scripted runs
keep their synchronous behavior.

- Send a correction at any time. The agent checks for new input before the
  next model request and before dispatching proposed calls. A reply already
  streaming can finish first. A correction cannot undo work already dispatched.
- Eligible market data, financial statements, document, paper and web lookups,
  backtests and delegated agent calls move to the background after five seconds
  or sooner on new input. The original worker keeps its deadline. Orders and
  unclassified tools stay in the foreground.
- The task strip above the composer and `/jobs` show active work. **Stop waiting**
  or `/cancel TASK_ID` suppresses an automatic reply for that task. A Python
  worker can still finish and write files. Check its output before retrying.
  `/cancel` stops the current session's work. `/quit` exits the terminal host.
- Closing a browser tab leaves a running API host in charge. Stopping the host
  or powering off its computer interrupts local work. Incomplete calls are
  never automatically resubmitted. Reopen the same session for saved results.
- The elapsed time beside a task starts when the tool begins. A completed
  backtest refreshes the card on the originating turn. The report can use
  evaluated dates, recorded data sources, signal delay and fills from the run.
  A fill is one execution. A closed trade can contain multiple executions.
  Large data responses use the same saved result files as foreground calls.
- When continuing after interruption, review saved artifacts and external
  state before repeating a write. A missing reply cannot establish failure.
- An idle chat groups nearby completions into one text-only update. This can
  incur an extra model call. Set `VIBE_TRADING_BACKGROUND_WAKE=0` to receive
  results on the next interaction. Set `VIBE_TRADING_BACKGROUND_AFTER_SECONDS=0`
  to disable automatic handoff. `VIBE_TRADING_BACKGROUND_LIMIT` defaults to four
  simultaneous background tasks per session (1–32). Overflow waits in the foreground.

## Research task inbox

Open **Automations → Task inbox** to review outstanding decisions first, check the worker, and follow a task back to its conversation or backtest report. Scheduled research, tracking receipts and chat background activity keep their original owners. The Agent can inspect the feed with `scheduled_research(action="inbox")`. Use the UI, CLI or settings-authorized HTTP client to make changes.

Start the worker on the same awake computer and with the same absolute `VIBE_TRADING_HOME` as the API. **Start worker** launches it separately. For a foreground process use `vibe-trading inbox worker`. Only one worker owns this queue, with two execution slots. **Finish and stop** or `vibe-trading inbox stop` drains running jobs and preserves the queue. Neither installs a login service. Sleep suspends execution. After a reboot start the worker again. It marks abandoned jobs interrupted and takes queued jobs. Inspect any existing report before manually retrying a standalone task. A chat tool should be reconsidered in its conversation.

While online the worker also takes eligible duplex calls to stateless built-in research tools and backtests in session run directories. Closing the API leaves accepted jobs and their receipts intact. It can interrupt the conversation waiting for them. Check the inbox after reconnecting. The worker applies its own tool policy again. The worker can also take non-broker MCP tools explicitly listed in the operator's `readonlyTools` in `agent.json`. The worker resolves the server locally, checks the configuration fingerprint and rediscovers the matching tool schema without an interactive sign-in. Server hints alone do not qualify. Session-bound tools, broker calls, other writes and the recurring scheduler retain their original execution paths. A lost worker leaves interrupted work for inspection. It cannot resume an in-flight model call.

For example, from another terminal run

```bash
vibe-trading inbox subscribe '{"source":"local","topic":"return_pct","symbol":"AAPL.US","operator":"gte","threshold":8,"mode":"review","kind":"backtest","days":729}'
vibe-trading inbox submit '{"kind":"research","symbol":"AAPL.US","start":"2025-01-02","end":"2025-12-31"}'
vibe-trading inbox status
```

Local rules evaluate completed research (first-to-last close return in percentage points) or single-symbol backtests (signed drawdown in percentage points, topic `drawdown_pct`). They do not poll markets. Generated jobs cannot trigger another job. The standalone actions use yfinance US daily bars, with a fixed long/cash MA20/60 backtest, 150 calendar days of warm-up, USD 100,000 and 5 bps slippage. No order tools are available to an event.

For external observations, subscribe with your own source and topic, for example `daily` and `return_pct`. Send `vibe-trading inbox event '<JSON>'` with source, topic, symbol, a stable key, numeric value, observed (Unix seconds), and optional as_of (YYYY-MM-DD). Repeat the identical payload to retrieve the same decision IDs. A changed payload under that key conflicts. The observation must be within the last 24 hours with at most 60 seconds of forward clock skew. The research window ends no later than the observation date, today or the supplied historical cutoff. Match operators are gte, lte and abs_gte. Rules default to review, one hour cooldown and two decisions per rolling 24 hours. Select auto explicitly for unattended research. Pausing affects future decisions.

HTTP clients read `GET /api/inbox?view=attention&offset=0&limit=30` (also all, active, history). POST the same JSON to `/api/inbox/tasks`, `/api/inbox/rules` or `/api/inbox/events`. POST controls to `/api/inbox/items/{id}/{action}` (approve, cancel, retry, pause, resume) or `/api/inbox/worker/{action}` (start, stop). The CLI accepts the item actions as `vibe-trading inbox <action> <id>`.

### Run on a server while the client is offline

Use [compose.research.yml](../compose.research.yml) on one always-on Linux host with Docker Compose. The API and independent research worker share a local named volume at the same absolute path. Submit work to the server before disconnecting. A laptop-only inbox stays on that laptop. Avoid network-mounted SQLite or multiple replicas.

Configure the server's own model and data environment using `agent/.env.example` as a reference. Set `VT_RESEARCH_ENV` to an absolute path to a private environment file outside the checkout or use the default `agent/.env`. Use only research credentials. Both containers read the file at startup. Desktop keychain entries stay on the desktop. An empty file allows a keyless backtest, while **Agent research** requires a working model provider. To update settings recreate both containers.

From the checkout on the server run

```bash
docker compose -f compose.research.yml build api
docker compose -f compose.research.yml up -d --no-build
docker compose -f compose.research.yml ps
docker compose -f compose.research.yml exec worker vibe-trading inbox status
```

The UI listens on server loopback port 8899. For a private single-user server, connect from the client with `ssh -N -L 8899:127.0.0.1:8899 user@server`, then open **http://127.0.0.1:8899/scheduled**. Keep the loopback binding. The compose file trusts the Docker loopback bridge. Do not publish it to untrusted clients. Stop the worker with `docker compose -f compose.research.yml stop worker` and resume with `docker compose -f compose.research.yml start worker`. The deployment manager owns start and stop in this mode. Retain the volume when upgrading. Reconnect to see the same receipts and reports. Closing the browser or disconnecting SSH leaves the server running. The host and Docker must remain available. Recurring schedules still use their own enablement settings.

### Ask a question when an event arrives

Select **Agent research** in New task or Event rules, enter a question and choose the review or automatic policy. For example, to run once from the CLI with the same runtime home as the worker

```bash
vibe-trading inbox submit '{"kind":"agent","symbol":"MSFT.US","start":"2024-01-02","end":"2025-12-31","objective":"Did MA20/60 outperform the benchmark? Check the data basis and explain the main limitation."}'
```

For an event rule, set `kind` to `agent` and include the same `objective` in the subscription. Incoming events provide observations only. Rules determine eligibility and approval. The model chooses its next analysis after each observation. It can compare MA crossover periods, review daily prices and trailing indicators, price options, study payoff scenarios, evaluate cash flows, check financial calculations and call the quantitative library. Repeated tools can use different inputs. Identical normalized requests are suppressed within the same task. The configured `VIBE_TRADING_AGENT_MAX_ITERATIONS` (default 50) limits both model rounds and distinct tool calls per investigation. Model fees may apply. The built-in market tools use the requested US ticker and cutoff. MA runs use a warm-up window and separate reports. Inspect each linked report before relying on a generated summary.

For extra research calculators, set `VIBE_TRADING_RESEARCH_MCP_TOOLS=risk/realized_vol` on the worker. Use a comma-separated list of exact server/remote names already enabled and declared read-only in `agent.json`. Only add trusted services suitable for unattended use. Each service can receive model-selected arguments including research data and must enforce its own input and data-access boundaries. Misconfigured entries block the investigation. No shell or order tool is offered.

**Tool calls** shows the history and elapsed time. Use **Add instructions** on a queued or running investigation. The model receives these at a safe request boundary. Cancel requests stop further analysis cooperatively, so a tool in progress can finish first. A message arriving after the last model request starts a linked follow-up, as does **Continue in a new task**. A follow-up retains the ticker, dates and a prior summary for context. It has its own budget and obtains fresh evidence.

```bash
vibe-trading inbox steer '{"id":"TASK_ID","message":"Compare MA10/40 and explain the difference in drawdown."}'
```

The authenticated API accepts `POST /api/inbox/items/{id}/steer` with `{"message":"..."}`. It returns the receiving task ID. Inspect `GET /api/inbox` for queued input count, parent task, tool history and completed variants. Acknowledgement confirms queueing. Check the new findings for the answer.

## 🌐 API Server

When updating clients, read portfolio refresh progress from `refresh.sources`
and the Alpha Zoo bench result count from `skipped`. Alpha comparison still
returns a `skipped` list and its `n_skipped` count. For optional execution
costs, see [Alpha Zoo cost replay](research.md).

```bash
vibe-trading serve --port 8899
```

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/runs` | List runs |
| `GET` | `/runs/{run_id}` | Run details |
| `GET` | `/runs/{run_id}/pine` | Multi-platform indicator export |
| `POST` | `/sessions` | Create session |
| `POST` | `/sessions/{id}/messages` | Send message |
| `GET` | `/sessions/{id}/background` | List active tasks in this session without arguments or results |
| `POST` | `/sessions/{id}/background/{task_id}/cancel` | Stop waiting for one task |
| `GET` | `/sessions/{id}/events` | SSE event stream |
| `POST` | `/upload` | Upload a document, data file, or image |
| `GET` | `/api/desk/presets` | List Desk presets |
| `POST` | `/api/desk/compose` | Save an editable workflow from a prompt and optional team proposal |
| `POST` | `/api/desk/runs` | Start Desk research from a saved definition and its revision |
| `GET` | `/api/desk/history` | List current and archived runs |
| `GET` | `/api/desk/runs/{id}` | Read a saved run |
| `POST` | `/api/desk/runs/{id}/cancel` | Cancel an active run |
| `POST` | `/api/desk/runs/{id}/retry?resume=true` | Resume a compatible incomplete run. Omit the query for a fresh attempt. |
| `GET` | `/api/desk/runs/{id}/report` | Download a committed Markdown report, including historical Desk runs |
| `GET` | `/api/desk/runs/{id}/events` | Desk SSE stream |
| `GET` | `/alpha/list` | List alphas (filter by zoo/theme/universe) |
| `GET` | `/alpha/{alpha_id}` | Alpha metadata + source code |
| `POST` | `/alpha/bench` | Start a bench job (returns `job_id`) |
| `GET` | `/alpha/bench/{job_id}/stream` | SSE progress stream |
| `GET` | `/settings/llm` | Read Web UI LLM settings |
| `PUT` | `/settings/llm` | Update local LLM settings |
| `GET` | `/settings/data-sources` | Read local data source settings |
| `PUT` | `/settings/data-sources` | Update local data source settings |
| `GET` | `/channels/status` | Read IM channel runtime and adapter status |
| `POST` | `/channels/start` | Start configured IM channel adapters |
| `POST` | `/channels/stop` | Stop configured IM channel adapters |
| `POST` | `/channels/pairing/command` | Run a sender-pairing command against the shared store |
| `POST` | `/scheduled-runs` | Create a scheduled research job (interval-ms or cron) |
| `GET` | `/scheduled-runs` | List scheduled jobs |
| `GET` | `/scheduled-runs/status` | Executor state and configured delivery targets |
| `GET` | `/scheduled-runs/{job_id}` | Read one scheduled job |
| `PATCH` | `/scheduled-runs/{job_id}` | Edit a job. Pass the reviewed job’s `revision` as a query parameter to reject stale edits with HTTP 409. |
| `DELETE` | `/scheduled-runs/{job_id}` | Cancel a job. Use `?revision=…` from the list or detail response to protect against ID reuse. |
| `POST` | `/scheduled-runs/{job_id}/automation` | Set `action` to `pause`, `resume` or `retry` and pass the reviewed `revision`. After a conflict, reload and review the job before retrying. |
| `POST` | `/scheduled-runs/proposals/{proposal_id}/commit` | Confirm an agent-proposed create/cancel |
| `POST` | `/scheduled-runs/proposals/{proposal_id}/discard` | Discard an agent proposal |
| `GET` | `/scheduled-runs/playbooks` | List the research templates |
| `GET` | `/scheduled-runs/playbooks/{slug}` | Show one template, with its variables |
| `POST` | `/scheduled-runs/playbooks/{slug}` | Schedule a job from a template |
| `POST` | `/sessions/{id}/cancel` | Stop the session's in-flight run (recorded as cancelled, not failed) |
| `POST` | `/sessions/{id}/title/auto` | Summarize the first exchange into a session title (never overwrites a manual rename) |
| `GET` · `PUT` | `/sessions/{id}/project` | Read, attach (pinned) or detach (`null`) the session's research project |
| `GET` | `/api/projects` | List research projects with idea, note and run counts ([more routes](#research-projects)) |
| `POST` | `/options/payoff` | Send `legs` and up to five named `alternatives`. Choose `baseline_index` for expiry and scenario deltas, and `expiry_spot_values` for exact expiry results. |
| `GET` | `/correlation/analysis` | Matrix for codes, days and method. Set `include_regime=true` for a timeline from the same prices. Configure corr_window, edge_threshold, smooth_window, enter_threshold and exit_threshold. |
| `GET` | `/agents.json` · `POST` `/v1/query` | OpenBB Workspace bridge — registered only with the optional `openbb` extra; `/v1/query` requires auth |

Interactive docs are available at `http://localhost:8899/docs` in keyless
loopback development mode. When `API_AUTH_KEY` is configured, `/docs` and
`/redoc` are disabled; authenticated tooling can fetch `/openapi.json` with an
`Authorization: Bearer <key>` header.

### Security defaults

For localhost development, `vibe-trading serve` keeps the browser workflow simple. For any non-local client, sensitive API endpoints require `API_AUTH_KEY`; use `Authorization: Bearer <key>` for JSON/upload requests. Browser EventSource streams are handled by the Web UI after you enter the same key once in Settings.

Shell-capable process tools (`bash` / `background_run` / `cancel_background`) are enabled only for the interactive local CLI. Every other surface — the HTTP/SSE API and the MCP server on **all** transports (stdio included) — keeps them off unless you explicitly opt in with `VIBE_TRADING_ENABLE_SHELL_TOOLS=1` (or pass `--enable-shell-tools` to `vibe-trading-mcp`). Transport type never implicitly grants shell access. `cancel_background` stops only the tracked task ID returned by `background_run`; broad Python process-name termination is refused because it could terminate Vibe-Trading itself. A background task and the notice that it finished belong to the session or Desk worker that started them: another conversation cannot list the task, read its output or cancel it, and only the owner is shown the result. Document and journal readers are limited to upload/import roots by default; place files under `~/.vibe-trading/uploads`, `~/.vibe-trading/runs`, `./uploads`, `./data` (or the legacy `agent/uploads` / `agent/runs`), or add a dedicated directory through `VIBE_TRADING_ALLOWED_FILE_ROOTS`. Sessions, runs, Desk runs, uploads, and the `sessions.db` index live under `~/.vibe-trading` (relocatable via the `VIBE_TRADING_HOME` shell environment variable); pre-existing history is moved there automatically on first run.

Generated backtest code runs as a local Python subprocess and can make network requests through the configured market-data loaders. Its environment is intentionally narrow: the runner keeps OS/Python basics, proxy/certificate settings, `VIBE_TRADING_ALLOWED_RUN_ROOTS`, and read-only market-data keys such as `TUSHARE_TOKEN`, `FMP_API_KEY`, `FRED_API_KEY`, and `VIBE_TRADING_IWENCAI_KEY`. It does not pass LLM provider keys, API auth tokens, shell-tool switches, broker trading secrets, or live/advisory toggles to generated strategy code by default.

### Web UI Settings

The Web UI Settings page lets local users update the LLM provider/model, base URL, generation parameters, reasoning effort, and optional market data credentials such as the Tushare token. Settings are persisted to `~/.vibe-trading/.env` (with migration from the legacy `agent/.env`); provider defaults are loaded from `agent/src/providers/llm_providers.json`. The same registry supplies CLI setup, first-launch onboarding, runtime capabilities, adapter selection and public Desk provider names. Electron derives its credential allowlist from the same catalog. Web Settings offers the registry's model candidates before online discovery. Existing environment variables, custom-provider vault storage and provider-specific compatibility behavior remain supported.

The LLM gateway runs inside the application process: `ChatLLM` → `llm.build_llm` → LangChain/provider adapter. `settings.py` supplies an immutable connection snapshot; `registry.py` reads connection defaults and protocol capabilities directly from the catalog, without loading credentials or SDKs. There is no separate gateway factory or HTTP service, and no automatic cross-provider fallback. `vibe-trading provider list` exposes the shared catalog; `provider doctor` includes the selected backend. Settings writes from CLI and Web share `SettingsStore`: confirmed CLI initialization replaces the file, while Web edits preserve unrelated settings; custom connection validation, testing and activation live in `providers/custom_profiles.py`; online model discovery lives in `providers/discovery.py`. Neither imports FastAPI. Each client keeps its resolved model, endpoint, credentials and generation options across later settings changes. `llm.py` owns construction, protocol compatibility and diagnostics directly; initialization never copies a provider key into `OPENAI_*`. Explicit legacy `OPENAI_*` fallbacks remain supported. OAuth/CLI stored credentials still refresh through their owning adapter. Learned request fallbacks are scoped to protocol, endpoint and model, and never replay an already-started stream. An ordinary OpenAI-compatible provider is declared in the catalog with its connection fields, optional capability flags, and setup/onboarding presentation metadata; a new protocol still needs an adapter and compatibility tests. Include `setup` and `onboarding` metadata to offer the provider in both CLI setup menus. Catalog edits take effect after restarting the backend/CLI; rebuild the Electron bundle so its credential allowlist includes the same catalog.

Settings reads are side-effect free: `GET /settings/llm` and `GET /settings/data-sources` never create `agent/.env`, and they only return project-relative paths. Settings reads and writes can expose credential state or update credentials/runtime environment, so they require `API_AUTH_KEY` when configured. If `API_AUTH_KEY` is unset for dev mode, settings access is accepted only from loopback clients.

The same Settings page includes an **IM Channels** panel for local operators. It polls `/channels/status`, shows configured/enabled/available/loaded/running states, surfaces adapter recovery hints, and can start or stop the configured channel runtime without going back to the terminal.

### Scheduled research

**Automations** shows the last business outcome, next expected update in your local time, worker availability, and recent history. New paper accounts, active forward shadows, new investment theses and confirmed research tasks run automatically while the service is online. Research can use paid models. Incident diagnosis requires separate consent for each account. Brazilian dataset sync still requires `VIBE_BR_SYNC_ENABLED=1`.

```bash
vibe-trading serve --port 8899
# Alternative for tracking and thesis reviews without an API
vibe-trading automation worker
# Inspect or change one task using the ID from status
vibe-trading automation status
vibe-trading automation pause paper:ACCOUNT_ID
vibe-trading automation resume thesis:AAPL
vibe-trading automation check paper:ACCOUNT_ID
```

Closing a browser leaves a running server alone. Desktop can minimize on close from the Application menu. Quit stops its service. When the host sleeps or shuts down, updates wait until restart. For always-on execution run the server on an always-on machine. The optional Compose profile starts a tracking-only process with `docker compose --profile tracking up -d tracking-worker`. Stop it with `docker compose --profile tracking stop tracking-worker`. Use one local runtime volume, never two independent copies of a ledger. External timers cannot be verified from the app.

Set `VIBE_TRADING_ENABLE_SCHEDULER=0` to opt out on a host, or `VIBE_TRADING_PAPER_AUTO_SETTLE=0` for Paper and Shadow only. Existing JSON research jobs are imported once into SQLite and paused for review. Existing theses and accounts without prior tracking consent stay paused. Resume from Automations. Pausing prevents new runs and leaves active work alone.

Before upgrading, stop older servers and external schedulers and back up the runtime directory. The first import preserves the JSON file. Pending or in-flight deliveries are marked failed with an unconfirmed delivery warning. Resuming schedules future runs only. Check the previous session and destination before manually forwarding an old briefing. Later changes live in SQLite only. If you roll back, restore the matching backup and review any deliveries since the backup before restarting timers.

Paper catches up in trading order. Reviews use closes on or before the 1/3/6 month horizons. Missed research slots more than one hour late are skipped. The default concurrency limit is two research sessions. An unverified outcome after 24 hours pauses the task. See `agent/.env.example` for overrides. Delivery retries use the existing briefing.

`GET /api/automations` accepts an optional exact `key`, `offset`, and `limit` (25 by default). Tracking timestamps are UTC epoch seconds. `POST /api/automations?key=paper:ACCOUNT_ID&action=check` acknowledges queued work. Other actions are `pause`, `resume`, `ai_on`, and `ai_off`. Use `POST /scheduled-runs/{id}/automation?action=pause` for research with `resume` or `retry` as alternatives. Research timestamps remain epoch milliseconds.

Then create jobs over REST. Send `schedule` as a JSON **string** containing an interval in milliseconds or a cron expression. For a six-hour interval, use `{"prompt":"Summarize market news","schedule":"21600000"}`. For wall-clock scheduling, use a five-field cron expression (`min hour dom mon dow`; each field takes `*`, `*/n`, numbers, comma lists, or low-high ranges like `1-5`). Cron runs on the wall clock of the job's optional `timezone` (an IANA key), so the cadence holds across DST transitions — a spring-forward gap time is skipped, and a fall-back ambiguous time runs once, at its first occurrence. Jobs without a `timezone` keep plain UTC semantics:

```bash
# every 6 hours (cron)
curl -X POST http://localhost:8899/scheduled-runs \
  -H "Content-Type: application/json" \
  -d '{"prompt":"Scan CSI300 for momentum breakouts and backtest the top 5","schedule":"0 */6 * * *"}'

# weekdays at 23:30 Auckland wall time — DST-proof
curl -X POST http://localhost:8899/scheduled-runs \
  -H "Content-Type: application/json" \
  -d '{"prompt":"Pre-open scan of NZX names","schedule":"30 23 * * 1-5","timezone":"Pacific/Auckland"}'

# list / cancel
curl http://localhost:8899/scheduled-runs
curl -X DELETE http://localhost:8899/scheduled-runs/<job_id>
```

Each fire runs the `prompt` through a fresh agent session (optional backtest parameters go in `config`), and jobs persist under `~/.vibe-trading/` so they survive restarts. With the scheduler explicitly disabled, the `/scheduled-runs` endpoints still record jobs but nothing fires. Add `-H "Authorization: Bearer <key>"` to each call when `API_AUTH_KEY` is set.

The agent sees exactly one scheduling tool, `scheduled_research`. Its read
actions inspect status/jobs/playbooks. `propose_pause`, `propose_resume`, `propose_check` (tracking only), `propose_create` and `propose_cancel`
only persist a short-lived confirmation proposal. They never mutate the job
store. Web renders a deterministic confirmation card, CLI asks `y/N`, and IM
conversations require an exact `confirm` (`确认`) or `cancel` (`取消`); only
that surface action calls the commit endpoint. Create drafts carry `title`, `source`, `schedule`,
`end_at`, and `delivery`. Once `end_at` passes, the retained job becomes
`expired` and is not dispatched again.

Scheduled delivery is channel-agnostic. Configure reusable opaque target refs
under `channels.deliveryTargets`; the agent tool and its confirmation surfaces
expose the ref, label, and channel but never the provider's raw chat/user id.
For Email PDF reports, an operator can set the private `pdf_password` field in
Settings → IM Channels → Email. The Automations page then offers optional PDF
protection only for PDF delivery. The password stays in Email channel config;
jobs persist only the protection boolean, and requesting protection without a
configured password is rejected.

For CLI playbooks, add `--protect-pdf` alongside `--delivery-format pdf` and
an Email destination, for example:

```bash
vibe-trading playbook create premarket-brief --delivery-target-ref research-email \
  --delivery-format pdf --protect-pdf
```

The existing direct REST/admin fields remain available for backward
compatibility:

```json
{
  "channels": {
    "deliveryTargets": {
      "research-team": {
        "label": "Research Team",
        "channel": "feishu",
        "target": "<provider chat or user id>"
      }
    }
  }
}
```

Any configured channel adapter can be selected. Delivery status is `accepted`
when an adapter succeeded without a provider receipt, and `sent` only when the
adapter returned a provider message id (currently implemented end to end for
Feishu). Failures remain retryable in the persisted outbox.

On the Web UI, scheduled jobs can be edited in place: prompt, cadence/timezone, and delivery settings are updated with `PATCH /scheduled-runs/{job_id}` without deleting the job, so its id and run history stay intact. A job that is currently running refuses edits until that dispatch finishes. Delivery remains operator-controlled: each channel adapter describes the destination label, placeholder, and input type, while the manual target field remains available. Adapters may also expose optional known-destination suggestions; selecting one only fills that same manual field. Telegram, for example, can suggest numeric private-chat ids already present in its local `allow_from` list, while usernames and wildcards are ignored.

**Five ready-to-schedule templates** ship with the scheduler — `premarket-brief`, `earnings-season-tracker`, `portfolio-checkup`, `a-share-money-flow`, `institutional-holdings-diff`. Each states the data a run needs in plain language instead of naming tools, so a template keeps working as the tool surface grows, and each is required to name a missing input rather than fill it from memory. Reach them from the CLI, over REST, or with `/playbook` in the TUI:

```bash
vibe-trading playbook list                     # the five templates
vibe-trading playbook show premarket-brief     # body, declared variables, suggested cadence
vibe-trading playbook create premarket-brief \
  --var home_market="US equities" --var watchlist="AAPL, MSFT, NVDA" \
  --timezone America/New_York

curl http://localhost:8899/scheduled-runs/playbooks
curl http://localhost:8899/scheduled-runs/playbooks/premarket-brief
curl -X POST http://localhost:8899/scheduled-runs/playbooks/premarket-brief \
  -H "Content-Type: application/json" \
  -d '{"variables":{"home_market":"US equities","watchlist":"AAPL, MSFT, NVDA"}}'
```

Posting `{}` schedules a template on its own suggested cadence with its declared defaults. The rendered body becomes the job prompt verbatim, and an undeclared variable is rejected rather than silently ignored.

### Research projects

[Research projects](research.md#research-projects) keep ideas, versioned notes and the runs behind them across sessions. Every route goes through the agent's `project` / `project_write` tools, so validation, the evidence gates and size limits are the same; a write over REST is the user's and the agent may read but not overwrite it. Reads need the API key; writes need the settings-write auth, which also rejects cross-site browser requests.

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/projects?status=active\|archived\|all` | Projects with idea, note and run counts |
| `GET` | `/api/projects/search` | Search projects, ideas (evidence-gated unless `gated=false`) or notes (`target`, `query`, filters) |
| `GET` | `/api/projects/{project_id}` | A project with its ideas, notes and links |
| `GET` | `/api/projects/ideas/{idea_id}` · `/decay-check` | An idea with runs, bench, decay and regime evidence; a decay recommendation |
| `GET` | `/api/projects/notes/{note_id}` · `/compare` · `/export` | A note and its revisions; compare two; export JSON or Markdown |
| `GET` | `/api/projects/linked?run_id=…\|study_id=…` | Projects that reference a run or a Research Lab study |
| `POST` · `PATCH` | `/api/projects` · `/api/projects/{project_id}` | Create; rename, edit the question, archive or restore |
| `POST` · `PATCH` | `/api/projects/{project_id}/ideas` · `/api/projects/ideas/{idea_id}` | Create or update an idea |
| `POST` | `/api/projects/{project_id}/notes` · `/api/projects/notes/{note_id}/revisions` | Save a note or a new revision |
| `POST` | `/api/projects/links` | Link runs, a memory thesis or a goal (body `id` names the project, idea or note) |
| `POST` | `/api/projects/ideas/{idea_id}/enable` · `/disable` · `/adapt` | Set the lifecycle; adapt a strategy under the evidence gates |
| `POST` | `/api/projects/evidence/refresh` · `/api/projects/scan` | Rebuild regime evidence from runs; decay-scan active and monitoring ideas |

`PUT /sessions/{id}/project` with `{"project_id": "prj_..."}` attaches a project to an idle session and pins it; `{"project_id": null}` detaches. It returns 409 while a turn is running or queued and 404 for an unknown project. `POST /sessions` accepts `config.attach_policy`: `auto` (the Web UI sends it) attaches the session on its first research save, and `explicit`, the default for any other client, attaches only on request. A scheduled job takes an optional `project_id`: each fire runs attached and pinned to it and saves its briefing as a new revision of the job's note.

## Research Lab

[Research Lab](research-lab.md) provides shared Web, CLI, Agent/MCP and REST
entry points for frozen-input cost scenarios, training-only parameter selection
and OOS/holdout execution, source/history audits and offline task replays.
Run `vibe-trading research-lab --help` or open `/research-lab`.

### Large historical datasets

`vibe-trading data history --help` exposes plan/create/run/status/rows, storage
quota and retention, pin/unpin, cancel, delete and prune. The same service backs
`/data/history/*`, the `history_data` Agent/MCP tool, and Settings → Historical
data storage. See [gateway limits and source coverage](../agent/src/data_gateway/README.md#persistent-minute-datasets).
