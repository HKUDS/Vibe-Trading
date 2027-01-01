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
| `/resume` | Clear the global kill switch after typing `yes` to re-enable live trading. To reopen a conversation, use `vibe-trading resume <session-id>` in your shell. |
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

In the web app, enter a question in Desk, review the saved plan and start the run from that page. Open a recent report to browse its recorded sources. A matching price in a source does not establish that every claim in the report was verified. The source path toggle changes the display only. Downloads retain the original Markdown.

To save research in a specific project, open the active project and choose **Ask the research assistant**. Edit the question before sending. The app pins the new session to that project before sending the request. Check the project's Notes list for the saved result.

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

## Continue on your phone

Open the same Web server on both devices. On your phone, choose a recent
conversation or tap **Sessions** in the top bar. The four shortcuts on the
start screen let you pick a prompt to edit before you send it. On a touch
keyboard, Return adds a line. Tap Send to submit.

Use the bottom tabs to check **Reports** or **Holdings** and tap **Chat**
to return to your conversation. If you scrolled up in a long answer,
the phone keeps your place while you check another tab. Scroll a wide
table sideways to read its remaining columns. In Reports, tap a linked
title to read the report, or expand its options to export it. In Holdings,
tap an instrument to see its breakdown. The question mark in the header
opens help where available. **More** opens the full menu, including
Settings. The phone layout keeps up to ten unsent drafts in memory, each
with its own conversation. Reloading the page discards them. Drafts do
not travel to another device.

Tap the model name above the input to switch models. In a conversation,
**Chat tools** lets you attach a project, compact the context or jump
between questions. The menu under a reply lets you copy it or start a
branch. If the connection drops during submission, check the conversation
and queued inputs before sending again.

While the page is visible, the session and sidebar streams reconnect after
60 seconds without data or a heartbeat. A reported connection failure uses
backoff. Hidden pages pause failed retries and check again on return. The
session stream resumes from the last known cursor. Reconnecting does not
resend a submitted message.

For a home-screen shortcut, open the site's HTTPS address in your phone
browser and choose **Add to Home Screen** or **Install**. The server needs
to stay online. This does not enable offline execution or push notifications.

### Sharing sessions and memory across devices

Start with **Desktop → Devices → Connect phone**. Desktop runs the server
on your own computer. No VPS is required. Keep the computer awake and
both devices on the same trusted private network.

1. Scan the QR or enter the displayed address in your phone browser. The
   address is temporary. If multiple networks are active, make sure the
   displayed private IPv4 address belongs to your trusted network.
2. The temporary HTTPS certificate is self-signed. Compare its SHA-256
   fingerprint in the browser certificate viewer with the value on Desktop
   before entering anything. Stop if you cannot verify it or it differs.
   If your browser cannot inspect the certificate, use a trusted HTTPS
   server as described below.
3. Enter the eight-digit code within three minutes. It works once, for
   one browser. The phone has **full operator access**, including trading
   controls. Use only your own trusted devices. Keep the sharing window
   open. You can minimize it.
4. **Stop sharing**, closing that window, restarting the local service or
   quitting Desktop disconnects the phone. Sessions last up to 12 hours.
   Pair again for another connection. Closing a connection does not undo
   actions already submitted. Clear site data to remove local traces.

For an always-on host, open its authenticated HTTPS site on each device.
A phone's `localhost` points to the phone. Keep one server per runtime
directory and keep development servers off the network.

Open the same session to continue its conversation. A new session has its
own transcript. When you save a preference with `remember`, future turns
on this host can recall it across sessions. Changes take effect when the
next relevant turn builds its context. Answers already being generated
keep their original context. Drafts, reading positions and browser
preferences stay on the device.

The Web client watches `GET /sessions/list/changes` while visible. The
stream uses the same authorization as the conversation stream, including
single-use tickets from `POST /auth/sse-ticket`. A `sessions.changed`
event on connect, reconnect or a list change tells the client to re-read
`GET /sessions`. The notification carries no titles or conversation data.

### Pin or archive a chat

Hover over a sidebar chat or focus it with the keyboard to pin or archive it.
Pinned chats appear above the date groups on every client using the same server.
Archiving clears the pin. Right-click a title or press F2 to rename it.
Touch devices show the actions directly. Open **Settings → Archived chats**
to read a conversation or restore it to the sidebar. Archived chats remain
searchable. Archiving does not delete messages or stop scheduled jobs.
Wait for running and queued turns to finish before archiving.

Desktop and Web clients on the same server share archive changes.
Use `GET /sessions?archived=true&limit=50&offset=0` to page through archived
chats, `PUT /sessions/{session_id}/pin?pinned=true` to pin a chat, and `PUT /sessions/{session_id}/archive?archived=true` to archive
one. Set `archived=false` to restore it. For offline use, close the service
before running `vibe-trading sessions archive ID` or
`vibe-trading sessions restore ID`. List archived chats with
`vibe-trading sessions archived`.

### Connect Desktop

If a server is already running, launch Desktop with `--choose-workspace`
to select it before starting any local backend. On macOS, with the app
closed, run `open -a Vibe-Trading --args --choose-workspace`. For an existing
loopback-only CLI server you can use `http://127.0.0.1:8899` on the same
computer. To share that CLI server with a phone, provide a trusted HTTPS
address or stop the CLI server and let Desktop host the same runtime.

From a local workspace choose **Devices → Open shared workspace** or
**Application → Open shared workspace** (Ctrl/Cmd+Shift+O).
On Windows press Alt to show the menu. Enter only the origin, such as
`https://research.example`. HTTP is allowed on loopback for development.
The new window has its own browser storage per origin and no desktop credential
bridge. Enter the server key in **Settings**. The local window and its data
stay separate. Closing a shared window keeps its browser settings. Clear the
server key in Settings before giving someone else access to this computer.
If the server goes offline, retry to reopen the last page. Desktop remembers
the selected origin and skips local startup on subsequent launches.
**Application → Use local workspace** clears that preference. Stop other
servers writing to the same local directory before switching.

For a browser-only shortcut serve the built frontend with SPA fallback and
bookmark `/connect`. Enter a trusted server origin once. Reopening the shortcut
returns you to that server. Use `/connect#change` to change it. This launcher
needs no local Python API. The selected server must serve its own UI and API.
Only the address is saved by the launcher. Authenticate on the destination.

### Bring two existing histories together

Stop both writers and back up both runtime roots. Run this **offline** on
trusted copies using absolute, canonical paths. Preview first. Review the
JSON counts, warnings, session IDs, conflicts and blockers before applying.

```sh
vibe-trading sessions merge /data/desktop /data/mobile --output /data/shared
vibe-trading sessions merge /data/desktop /data/mobile --output /data/shared --apply
```

The first input wins conflicting memory entries. Review the other versions
under `merge-conflicts/` and inspect `history-merge.json` in the new directory.
Identical sessions collapse into one. Divergent sessions with one ID get
distinct IDs. Pending turns, queued inputs and incompatible report files
block publication. A missing note on one device may have been deleted there.
Check imported notes and external paths before use. Treat the result as
private. Conversations and attachments may contain sensitive information.
Configure credentials, schedules and broker settings separately on the host.
Point a single server at the new directory with `VIBE_TRADING_HOME=/data/shared`.
The sources remain unchanged. This is a one-time merge.

The Desktop backend stays on loopback. For a separately hosted CLI server,
use a trusted private network with HTTPS and configure
`API_AUTH_KEY` on the server before connecting a proxy. Verify that an
unauthenticated request to `/sessions` returns 401. Enter the server key in
Settings on each trusted device. The key is stored in that browser and
grants the same operator access on every device. Keep it out of links.
Do not expose a development server or an unauthenticated loopback proxy.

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

## Reports and exports

Use **Clear filters** to clear the search, dates and status while keeping
the selected source and sort order. After opening a report, use Back to
return to that page of results. The list reloads from current records.
Backtest summaries can be reused in memory while the service runs.
Restarting the service rebuilds them on demand. Downloads still check the
selected version and access to the source.

Open **Reports** at `/reports`. Filter by source, status, date, symbol or text before paging. The **Completed** filter groups successful runs with finished reports. Each result retains its original execution status. A run can have readable artifacts even if its execution status is unknown. A dash means the metric was unavailable. Legacy runs without an artifact manifest are marked unverified. The detail view shows the number of equity observations and the annualization basis when recorded. Short samples do not earn a performance verdict.

Choose a file in the report row to get the original backtest CSV, a staged Agent PDF, committed Desk Markdown or a portfolio snapshot in CSV or analysis JSON. The detail page's metrics summary and filtered trade table are separate exports. Portfolio history can include partial reports. The value chart still excludes incomplete valuations.

A portfolio report is available only while the original sources are enabled and their connections still match the snapshot. Changing the selected account, endpoint, broker configuration file or stored vault credentials retires the old report. The same checks apply to the dashboard, value history, CSV and analysis JSON. A refresh creates a new snapshot and leaves older observations intact.

Snapshots without sufficient source information stay on disk. This includes earlier bindings that lacked the broker configuration used at the time. In a local terminal, run `vibe-trading portfolio recover`, select a snapshot ID and check every listed source against your account records. Confirm only if you know the original accounts match. This makes that one snapshot available to authorized portfolio readers. Recovery only adds missing verification to the separate binding record. It preserves the observation and requires any existing binding to match every field it recorded. If the source changed or you are unsure, leave the snapshot archived.

```bash
vibe-trading reports --source backtest --limit 30 --offset 0
vibe-trading reports --source backtest --id "$RUN_ID" --version "$VERSION" --part metrics --output metrics.csv
vibe-trading setup-status
```

Take the ID, version and part from the same listing. For a child run include `--variant "$VARIANT"`. Output files must be new. If an export fails, refresh the list and check the source and its permissions. Removed sources and changed versions never redirect to the latest report. The Agent's `scheduled_research` actions `reports` and `setup` return references and redacted diagnostics. Neither action sends messages.

Desk links opened from the catalog check the selected Markdown version before displaying a report and again on download. Reopen the catalog if that version changes. Executed symbols and dates in a backtest card take precedence over requested values.

Rolling Sharpe and attribution use the run card's annualisation basis. For mixed markets with an explicit null basis, they use the observed bar count and elapsed time. A missing basis or an incomplete window leaves a gap in rolling Sharpe. The performance tables include the first bar when starting capital can be established. For older reports without that information, the first available close is the baseline. Monthly and yearly returns use the selected time display for intraday bars.

The catalog excludes backtests with broken manifests before counting and paging. For a run with a manifest, metrics, charts and downloads use declared files only. Pinned views omit live runner logs and never reconstruct missing prices or look up current industries. A changed review file invalidates the selected version. Refreshing industry labels does not change that version. For an older manifest that includes the industry cache, a refresh leaves the archived file intact. The catalog uses the generation time in the run card when available, preserving offsets and fractional seconds. An archive with a different parent task status retains the original child result. Child reports can use names such as `AAPL.US`, `均线` and `buy and hold`. Quote names with spaces in the CLI. Search by the variant name or session question to find the verified archive even after the child is moved or damaged. Personal backtests use the symbols in their verified configuration. A pinned review still opens when another revision is unreadable. The project view reports the incomplete history and editing still requires a valid history. Older runs without manifests have a content fingerprint that detects subsequent changes but cannot verify their original provenance.

## Task notifications

Under **Settings → Task notifications**, add a named destination and choose
**Send test**. This sends a fixed message to that destination. Wait for its
receipt before enabling a category. A channel connection check alone cannot
confirm that a particular chat or mailbox accepts messages. Verification requires
a saved receipt for the current destination and channel settings. If credentials
change, reload the running adapter and send a new test. A result waiting for
routing shows as pending until the sender evaluates its notification rules.
The first existing file in the order `agent.json`, `agent.yaml`, `agent.yml`
is active. If no file exists or the active one is unreadable, pending deliveries
wait. Removing a destination from the active configuration revokes its pending
deliveries. Keep a single configuration file to avoid switching to an older
file during a manual replacement. For a partial send, check the confirmed part
count before retrying. A late receipt after the sender lease expires cannot
verify the destination.

- For Telegram, use the numeric chat ID and a bot token. For Discord, use the
  numeric channel ID and a bot that can post there. For Email, configure SMTP,
  grant consent and use one mailbox per destination. When you select multiple
  destinations for a rule, email domains are compared without regard to case.
  Save channel credentials separately in IM Channels. The Telegram sender needs the `telegram` extra.
- To send to a saved destination with inbound chat disabled, explicitly allow
  **Send only** on that destination. This starts no Telegram polling, Discord
  gateway or IMAP listener. Otherwise keep the corresponding chat adapter
  running. Feishu uses its running adapter.
- New category subscriptions start off. Choose immediate delivery or a daily
  digest for research results, items needing attention, or account settlements.
  A digest groups results by destination and rule at the selected local hour.
  New rules use the browser timezone and interface language. Editing recipients
  keeps the existing delivery language. A new rule applies to future results. When you only change the recipient list, existing recipients keep
  pending messages and new recipients get future events only. Removing a
  destination cancels unsent messages for it and removes it from saved rules.
  An empty task override stays off until you choose to inherit the category.
  Removing a destination also revokes pending briefings while the task is
  paused. Restoring the same recipient or reusing a deleted task's ID does
  not restore earlier deliveries. A send already in progress cannot be recalled.
  A paused task keeps pending briefings until it resumes or expires. If the
  address behind a saved destination changes, pick another destination or
  save with delivery off before selecting that destination again.
  In **Settings → Task notifications**, use **Browse earlier tasks** to
  find an older task and set its rule. Destinations with the same name
  show a short public reference so you can tell them apart without
  displaying their addresses.
- Open **Automations → Task inbox → Notification history** for results and
  receipts. Match the short code in a message to the event in the list.
  Research includes queued work, detached chat tasks and final Desk results.
  Paper and Shadow report settlements by business day and notify once when a
  settlement problem begins and again when it clears. A partial Desk result
  stays marked partial. If the sender cannot read a task result, check the
  original task and its storage before retrying. No delivery was attempted
  for that read failure.
- Open a result from notification history to return to its inbox task,
  research session or Desk run. For a scheduled failure before a session
  started, the link selects the original job. Paper and Shadow open the
  account's current view. The business day on the notification identifies
  the settlement. A missing or revoked result cannot open a replacement.

Authenticated clients can request `GET /api/notifications/events/{event}/result`
to recheck a link when the user opens it. The response contains a local
`href` or returns 404. `GET /api/inbox?ticket={id}` selects one inbox ticket
regardless of its position in the list. A missing ticket returns no items.

Leave the API running on the machine that owns the runtime directory. Closing
the browser is fine. An independent worker records results but cannot send
them by itself. While the host is offline, committed results wait for the
API to return. A source warning means the server cannot currently verify
all results. An unsaved chat task may be lost on restart.

The CLI uses the same API. Replace `team` with a saved destination reference
from the first command. Use `--local` for a read-only snapshot without an API.
Each history page contains up to 30 events. When `has_more` is true, use
`--offset 30`, then `--offset 60` to reach older receipts. The same pages
are available under **Automations → Task inbox → Notification history**.

```bash
export VIBE_TRADING_API_URL=http://127.0.0.1:8899
vibe-trading channels notifications
vibe-trading channels notifications --test team
vibe-trading channels notifications --rule '{"scope":"attention","mode":"instant","targets":["team"]}'
vibe-trading channels notifications --rule '{"scope":"settlement","mode":"daily","timezone":"Asia/Singapore","hour":18,"targets":["team"]}'
vibe-trading channels notifications --rule '{"scope":"research","mode":"off"}'
vibe-trading channels notifications --retry DELIVERY_ID
```

A resource rule such as `paper:ACCOUNT_ID` overrides its category. Use
`mode: "inherit"` without targets to resume the category preference. The
Agent can read a limited summary with `scheduled_research(action="notifications")`.
Ordinary notifications use fixed templates and omit prompts, holdings, balances,
raw errors and report content. A scheduled briefing with its own authorized
destination keeps its original content and format.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/api/notifications?limit=30&offset=0` | Read events, receipts, sender health, preferences and public destination labels |
| POST | `/api/notifications/targets` | Save a label, channel, target and optional `send_only` flag |
| DELETE | `/api/notifications/targets/{ref}` | Withdraw a saved destination |
| POST | `/api/notifications/rules` | Save a rule using the same JSON as the CLI |
| POST | `/api/notifications/test/{ref}` | Queue a fixed test message |
| POST | `/api/notifications/retry/{delivery_id}` | Retry an unsuccessful delivery or its digest without rerunning the task |

Use authenticated requests. Changes require settings write access. Delivery
times in this API are epoch seconds. A queued response means the server
recorded the request. `sent` requires a channel message ID. For SMTP,
`accepted` means the mail server accepted the message. Neither proves the
recipient read it. Check the destination before retrying an `unknown` or
`partial` send. Retrying can duplicate the whole message and requires
`--confirm-duplicate` or `{"confirm_duplicate":true}`. A revoked delivery
cannot be redirected by rebinding the target.

For email, a connection failure before submission or an explicit temporary
SMTP refusal (4xx) triggers a limited number of retries with increasing delays.
A permanent refusal (5xx) stops automatic retries. If the connection drops
during submission before the server confirms acceptance, the receipt stays
`unknown`. A failed sign-off after acceptance leaves the receipt `accepted`.

The sender rechecks portfolio weight alerts against the authorized sources
before sending. Removing a required source revokes the pending alert. Other
eligible items in the same digest can still be sent.

## Research task inbox

Open **Automations → Task inbox** to review outstanding decisions first, check the worker, and follow a task back to its conversation or backtest report. Scheduled research, tracking receipts and chat background activity keep their original owners. The Agent can inspect the feed with `scheduled_research(action="inbox")`. Use the UI, CLI or settings-authorized HTTP client to make changes.

For [portfolio weight rules](portfolio-and-brokers.md#research-a-change-in-portfolio-weight), sharing the breakdown with the Agent is optional. When a backtest completes, choose **Link to project** beside the result or a specific completed variant. Select the project and optionally a hypothesis. Each link points to that run, so you can compare alternatives without replacing the original evidence.

Start the worker on the same awake computer and with the same absolute `VIBE_TRADING_HOME` as the API. **Start worker** launches it separately. For a foreground process use `vibe-trading inbox worker`. Only one worker owns this queue, with two execution slots. **Finish and stop** or `vibe-trading inbox stop` drains running jobs and preserves the queue. During shutdown the worker continues to forward cancellation requests to active investigations. Neither installs a login service. Sleep suspends execution. After a reboot start the worker again. It marks abandoned jobs interrupted and takes queued jobs. Inspect any existing report before manually retrying a standalone task. A chat tool should be reconsidered in its conversation.

While online the worker also takes eligible duplex calls to stateless built-in research tools and backtests in session run directories. Closing the API leaves accepted jobs and their receipts intact. It can interrupt the conversation waiting for them. Check the inbox after reconnecting. The worker applies its own tool policy again. The worker can also take non-broker MCP tools explicitly listed in the operator's `readonlyTools` in `agent.json`. The worker resolves the server locally, checks the configuration fingerprint and rediscovers the matching tool schema without an interactive sign-in. Server hints alone do not qualify. Session-bound tools, broker calls, other writes and the recurring scheduler retain their original execution paths. A lost worker leaves interrupted work for inspection. It cannot resume an in-flight model call.

### US daily close alerts

Choose **Event rules → US daily close change**, enter a US ticker and a percentage, and choose the research to run. For a decline of at least 3%, select **Falls by at least** and type **3**. Approval is the default. With **auto**, the first check can immediately start the selected research, including potentially paid AI work. Results appear in the inbox. Configure external delivery separately in **Task notifications**.

With the inbox worker online, a new rule compares the two most recent completed US sessions with a 30-minute allowance after the close. Subsequent checks follow US trading days, including early closes. The comparison uses yfinance closes adjusted for dividends and splits. Intraday movements do not trigger alerts. On reconnect the worker checks the latest eligible pair only, skips days already processed and retries missing prices after 15 minutes. The follow-up study ends on the later session date. Pausing a rule stops future checks. The owner can still reopen verified completed price studies and backtests in notification history. Paused rules cannot authorize outbound delivery.

The equivalent CLI rule uses a signed percentage for `lte`. POST the same JSON to `/api/inbox/rules`. After the first check, `inbox status`, `GET /api/inbox` and the Agent inbox show the last check under `rules[].check`. This includes status, last successful trading date and percentage change, next check in Unix seconds and the matching task ID when available.

```bash
vibe-trading inbox subscribe '{"source":"local","topic":"close_return_pct","symbol":"MSFT.US","operator":"lte","threshold":-3,"mode":"review","kind":"research","days":365}'
```

### Alerts on completed research and portfolio changes

For example, from another terminal run

```bash
vibe-trading inbox subscribe '{"source":"local","topic":"return_pct","symbol":"AAPL.US","operator":"gte","threshold":8,"mode":"review","kind":"backtest","days":729}'
vibe-trading inbox submit '{"kind":"research","symbol":"AAPL.US","start":"2025-01-02","end":"2025-12-31"}'
vibe-trading inbox status
```

Other local rules evaluate completed research (first-to-last close return in percentage points, topic `return_pct`), single-symbol backtests (signed drawdown in percentage points, topic `drawdown_pct`) or [weight changes on Portfolio refresh](portfolio-and-brokers.md#research-a-change-in-portfolio-weight) (`portfolio_weight_pp`). They do not poll markets. Generated jobs cannot trigger another job. The standalone actions use yfinance US daily bars, with a fixed long/cash MA20/60 backtest, 150 calendar days of warm-up, USD 100,000 and 5 bps slippage. No order tools are available to an event.

Inbox research keeps the original start and end dates even when a worker runs later. Daily prices and Agent indicators use the selected instrument and source. Before computing indicators or saving a CSV, the tools require ordered, unique dates within the inclusive window and positive, finite closes. A weekend cutoff uses the last available bar without filling missing days. A short window can leave longer indicators unavailable. These checks do not establish that every session is present or that historical data has never been revised. The separate strategy backtest still uses its warm-up period.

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

For an event rule, set `kind` to `agent` and include the same `objective` in the subscription. Incoming events provide observations only. Rules determine eligibility and approval. The model chooses its next analysis after each observation. It can compare MA crossover periods, review daily prices and trailing indicators, price options, study payoff scenarios, evaluate cash flows, check financial calculations and call the quantitative library. Repeated tools can use different inputs. Identical normalized requests are suppressed within the same task. The configured `VIBE_TRADING_AGENT_MAX_ITERATIONS` (default 50) limits both model rounds and distinct tool calls per investigation. Model fees may apply. The built-in market tools use the requested ticker and cutoff. Local portfolio weight Agent rules also accept HKD listings and mainland SH/SZ equities. These use automatic market routing and the market’s native currency and costs. MA runs use a warm-up window and separate reports. Inspect each linked report before relying on a generated summary.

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
| `GET` | `/runs/{run_id}` | Run details. Pass the report’s `report_sha256` on this and subsequent tab requests to reject a changed report with HTTP 409 |
| `GET` | `/runs/{run_id}/code` | Strategy source. When a manifest exists, only listed source files are returned |
| `GET` | `/runs/{run_id}/factor` | Factor analysis for the selected report |
| `GET` | `/runs/{run_id}/attribution` | Return attribution for the selected report |
| `GET` | `/runs/{run_id}/positions/sectors` | Sector classification for the selected holdings |
| `GET` | `/runs/{run_id}/pine` | Multi-platform indicator export |
| `POST` | `/sessions` | Create session |
| `POST` | `/api/sessions/search` | Search indexed messages with `{"q":"valuation","limit":20}`. Returns session IDs and titles only. The query is limited to 500 characters and the result count to 50. |
| `GET` | `/api/system/llm-readiness` | Check model configuration without sending a prompt. Omit both parameters for the server default or pass `provider` and `model` for a conversation override. |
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
| `GET` | `/api/reports` | Filter by source, search, status, since or until (epoch seconds), order, limit and offset |
| `GET` | `/api/reports/{source}/{id}/export` | Download a named `part` at its exact `version`, with `variant` for a backtest child |
| `GET` | `/api/reports/{report_id}` | Existing generated PDF download |
| `GET` | `/api/portfolio/export.csv?snapshot_id={id}` | Export this authorized valuation. Omitting the ID requests the latest snapshot |
| `GET` | `/api/setup/status` | Local configuration checks with reason codes, timestamps and next actions |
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

### Market pulse and the research workspace

On the home page, headlines and daily index candles share a row. On narrow screens, switch between Market news and Market pulse above the feed. Headlines include publisher excerpts when available. The Chinese interface requests the China news feed. Other languages show SPY headlines. Each index has its own trading date. If any session lacks a valid open, high or low, the chart shows closing prices as a line. Select a chart to draft a question or select an index name to open its chart in the workspace.

The home timeline shows the three most recent results by publication time. Open Market news below Research projects in the sidebar, or press Cmd+K or Ctrl+K and search for news. Select Market news on the home page for the full feed or a headline to read its publisher excerpt and open the original. Each refresh requests up to 20 results from Eastmoney (财经 search, newest first) or Yahoo (SPY), removes duplicate URLs and sorts the results by publication time. This is a provider search, not a complete news archive. A selected story stays open when new results arrive. Open Market details using the globe icon to rotate the map, check market hours, look up company news or inspect SEC filing dates.

In Web and Desktop, select the speaker beside Market news to hear the latest three headlines and then new arrivals. Read aloud on a story plays just that item and replaces any ongoing broadcast. The player stays available across pages. Use Settings → Market pulse to start or stop the broadcast, change speed, include summaries or stop playback on navigation. Speech starts only on request and stops on reload. The microphone pauses playback during recording. The app uses a local system voice for Chinese or English, depending on the feed. If no matching local voice is available, install one on the device or try another browser. Hidden tabs pick up new headlines when they become visible again.

Public index snapshots can be reused for 30 seconds. Refresh bypasses that cache. Home index prices refresh every minute by default. Switch Auto off under Market pulse in Settings to stop periodic price requests. The choice is saved in this browser. Workspace chart refresh remains opt-in. Active news feeds and market clocks refresh once a minute. Timers skip hidden tabs and offline periods. Historical chat charts and selected prices stay fixed.

Switch between Chat and Research workspace above the conversation. Drag the divider or use Panel width. Drag a panel by its handle to reorder it or dock it beside another panel. The browser saves layout preferences. Returning to a conversation restores its symbol, chart range and evidence from memory for up to 20 conversations while the chat page stays mounted. Reloading clears those observations.

For supported daily close comparison tables, the agent checks the reported percentages against the current turn's market data summaries. A discrepancy adds a dated, sourced calculation below the original answer. Unverified session coverage is labelled. This check does not validate free-form claims or predictions.

### Voice input in chat and the research workspace

Install the optional model in the API server environment and download its weights once as the server user.

```bash
python -m pip install ".[voice]"
python -c "from faster_whisper.utils import download_model; download_model('small')"
```

Restart the server. In the main chat, click the microphone to dictate up to ten seconds. Click Stop recording to finish early or Cancel to discard the recording. The transcript is appended to the current draft for review. Existing attachments stay in place. Changing conversations discards pending dictation.

For a chart, open Research workspace → Voice chart on localhost or HTTPS and allow microphone access. Say a name or ticker in the interface language. Stop recording or wait ten seconds. Check the editable search term, choose Search, then select a listing to load its chart.

The browser sends mono 16 kHz signed 16-bit little-endian PCM to `POST /api/market/transcribe?language=en`. **Audio goes to your configured API server**, which may run on another machine. The server uses cached Whisper small on CPU, accepts one recording at a time and does not save the recording. The first request loads the model. Only the search step sends the edited term to the configured symbol resolver via `POST /api/market/symbols`. A recording never submits a chat message or order. Typed chart codes work without the voice extra.

### Migrating Swarm API clients to Desk

The old Swarm endpoints were removed in v0.1.21. Keep the same API authentication.

| Old request | Desk request |
|---|---|
| `GET /swarm/presets` | `GET /api/desk/presets` for summaries. Use `GET /api/desk/catalog` for exact IDs in `templates` and `definitions`. |
| `POST /swarm/runs` | `POST /api/desk/runs`. Replace `preset_name` with `definition_id` and keep the inputs in `user_vars`. |
| `GET /swarm/runs/{id}` | `GET /api/desk/runs/{id}`. Poll the returned `id` and read `status`, `tasks` and `final_report`. |

For example, send this JSON to `POST /api/desk/runs` to start the built-in committee.

```json
{"definition_id":"builtin/investment_committee","user_vars":{"target":"TSLA","market":"US"}}
```

For a migrated preset, use the exact `user/...` ID from the catalog. Filenames can be normalized.
If a role falls below the match threshold, migration now pauses for review. Check
`migration_report` in the catalog or `desk/migration_report.md` under the runtime directory.
Review the suggested role and outputs, then update the source and run `vibe-trading desk migrate`.
Previously published definitions remain available. Check their role assignments before reuse.

### Security defaults

For localhost development, `vibe-trading serve` keeps the browser workflow simple. For any non-local client, sensitive API endpoints require `API_AUTH_KEY`; use `Authorization: Bearer <key>` for JSON/upload requests. Browser EventSource streams are handled by the Web UI after you enter the same key once in Settings.

Shell-capable process tools (`bash` / `background_run` / `cancel_background`) are enabled only for the interactive local CLI. Every other surface — the HTTP/SSE API and the MCP server on **all** transports (stdio included) — keeps them off unless you explicitly opt in with `VIBE_TRADING_ENABLE_SHELL_TOOLS=1` (or pass `--enable-shell-tools` to `vibe-trading-mcp`). Transport type never implicitly grants shell access. `cancel_background` stops only the tracked task ID returned by `background_run`; broad Python process-name termination is refused because it could terminate Vibe-Trading itself. A background task and the notice that it finished belong to the session or Desk worker that started them: another conversation cannot list the task, read its output or cancel it, and only the owner is shown the result. Document and journal readers are limited to upload/import roots by default; place files under `~/.vibe-trading/uploads`, `~/.vibe-trading/runs`, `./uploads`, `./data` (or the legacy `agent/uploads` / `agent/runs`), or add a dedicated directory through `VIBE_TRADING_ALLOWED_FILE_ROOTS`. Sessions, runs, Desk runs, uploads, and the `sessions.db` index live under `~/.vibe-trading` (relocatable via the `VIBE_TRADING_HOME` shell environment variable); pre-existing history is moved there automatically on first run.

Generated backtest code runs as a local Python subprocess and can make network requests through the configured market-data loaders. Its environment is intentionally narrow: the runner keeps OS/Python basics, proxy/certificate settings, `VIBE_TRADING_ALLOWED_RUN_ROOTS`, and read-only market-data keys such as `TUSHARE_TOKEN`, `FMP_API_KEY`, `FRED_API_KEY`, and `VIBE_TRADING_IWENCAI_KEY`. It does not pass LLM provider keys, API auth tokens, shell-tool switches, broker trading secrets, or live/advisory toggles to generated strategy code by default.

### Web UI Settings

The interactive CLI offers model setup if you have saved only data credentials or a provider name. It keeps existing data settings. A legacy `OPENAI_MODEL` alone cannot start a chat. Going back drops answers from the steps you revisit. Cancelling clears the wizard draft. The wizard clears a previous reasoning level if the new provider or model does not accept it. In `vibe-trading init`, a blank API key cancels the setup. Use a base URL without embedded credentials, query parameters or fragments and enter the key separately.

Desktop associates encrypted model keys with their saved endpoints. Enter a replacement key or explicitly clear the old key when you change endpoints. If a restart interrupts the update, re-enter the key for the new address. Clearing Anthropic credentials also clears the fallback authentication token from the managed settings. Remove any separately exported values from your shell before restarting.

Start with **Settings → Setup checklist** or `vibe-trading setup-status`. The checklist highlights the next action, starting with the model. Optional services can be set up later. If a refresh fails, the page labels any previous results and clears them if access is denied.

Each check is independent. A broker is optional. The broker check reads local profile capabilities and account-selection requirements without opening a broker session. Model configuration and available data-source credentials do not prove remote availability. Inspect the market's fallback order under data sources.

For outbound email use **Test sending only (SMTP)** or POST `{"smtp_only": true}` to `/channels/email/test`. The ordinary connection check still requires IMAP and SMTP. Neither check sends mail or enables a channel. An explicit test from Notifications records provider acceptance for that target and configuration in the current sender process. The receipt does not prove delivery to a device. Check the sender heartbeat, queue and receipt history on the host running the API. A stopped listener makes its dependent targets unavailable. Direct send-only targets work independently of the listener. A separate CLI process cannot see that host's in-memory confirmation.

The Web UI Settings page lets local users update the LLM provider/model, base URL, generation parameters, reasoning effort, and optional market data credentials such as the Tushare token. Settings are persisted to `~/.vibe-trading/.env` (with migration from the legacy `agent/.env`); provider defaults are loaded from `agent/src/providers/llm_providers.json`. The same registry supplies CLI setup, first-launch onboarding, runtime capabilities, adapter selection and public Desk provider names. Electron derives its credential allowlist from the same catalog. Web Settings offers the registry's model candidates before online discovery. Existing environment variables, custom-provider vault storage and provider-specific compatibility behavior remain supported.

The LLM gateway runs inside the application process: `ChatLLM` → `llm.build_llm` → LangChain/provider adapter. `settings.py` supplies an immutable connection snapshot; `registry.py` reads connection defaults and protocol capabilities directly from the catalog, without loading credentials or SDKs. There is no separate gateway factory or HTTP service, and no automatic cross-provider fallback. `vibe-trading provider list` exposes the shared catalog; `provider doctor` includes the selected backend. Settings writes from CLI and Web share `SettingsStore`: confirmed CLI initialization replaces the file, while Web edits preserve unrelated settings; custom connection validation, testing and activation live in `providers/custom_profiles.py`; online model discovery lives in `providers/discovery.py`. Neither imports FastAPI. Each client keeps its resolved model, endpoint, credentials and generation options across later settings changes. `llm.py` owns construction, protocol compatibility and diagnostics directly; initialization never copies a provider key into `OPENAI_*`. Explicit legacy `OPENAI_*` fallbacks remain supported. OAuth/CLI stored credentials still refresh through their owning adapter. Learned request fallbacks are scoped to protocol, endpoint and model, and never replay an already-started stream. An ordinary OpenAI-compatible provider is declared in the catalog with its connection fields, optional capability flags, and setup/onboarding presentation metadata; a new protocol still needs an adapter and compatibility tests. Include `setup` and `onboarding` metadata to offer the provider in both CLI setup menus. Catalog edits take effect after restarting the backend/CLI; rebuild the Electron bundle so its credential allowlist includes the same catalog.

The `/ready` probe uses the runtime Codex login check and can renew an expiring token. Settings reads remain passive. `GET /settings/llm` and `GET /settings/data-sources` never create `agent/.env`, and they only return project-relative paths. Settings reads and writes can expose credential state or update credentials/runtime environment, so they require `API_AUTH_KEY` when configured. If `API_AUTH_KEY` is unset for dev mode, settings access is accepted only from loopback clients.

A provider's key and service URL stay together. Switching back restores its saved address. A provider without credentials needs its own key. The model picker and setup check recognize catalog aliases and use model inference when the provider is omitted. An explicit OpenAI gateway can serve a model named after another provider. Changing an endpoint with a saved key requires a key for the new endpoint or clearing the old one first. Desktop users should clear the old key and restart before changing the address. The settings and session pickers use the model and endpoint when offering reasoning levels.

If a named provider uses only legacy `OPENAI_*` settings, switching away moves its saved connection to that provider's own fields. Process-only keys stay in memory. Desktop migrates the encrypted key at startup. Restart Desktop if a legacy key still blocks a switch. Saving a custom provider leaves a separate OpenAI connection intact. When the working directory supplies the active `.env`, the first settings save preserves the selected model connection and recognized data settings. Other project credentials stay in that directory. Broker setup checks local SDK configuration and saved credential status without contacting the broker or unlocking the vault. If a vault update is interrupted, enter all required fields together and save again. A connection saved with vault credentials will ask you to unlock the vault or re-enter the credentials if they become unavailable. Connections that use only local configuration can continue to do so.

Setup checks the local Codex login without refreshing or clearing tokens. Opening the model picker requests account models for a current login. When the token needs a refresh, use the model list refresh button to request discovery. Saving data source priorities leaves unrelated credentials intact. Resetting a priority also removes a process-only override until the next restart. Stored priorities from older versions use the loader's migration rules. New orders must include each current source exactly once.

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
`end_at`, and `delivery`, plus an optional `project_id` for review notes. Once `end_at` passes, the retained job becomes
`expired` and is not dispatched again.

A scheduled research proposal shows the selected project ID when present.
Confirm the project, cadence and destination before accepting. A create
proposal cannot replace an existing job. Pause, resume and cancel proposals
identify the task as it was previewed, including its creation time, prompt,
project and delivery settings. New history entries alone do not invalidate
the preview. If those settings change, or the proposal predates these checks,
request a fresh proposal. The commit endpoint returns HTTP 409 on a conflict.

For a playbook, preview the project attachment without scheduling a run.

```bash
vibe-trading playbook create premarket-brief --project-id <project-id> --dry-run --json
```

Replace the placeholder with the project ID. Omit `--dry-run` to store the
job. The project receives each completed briefing as a note revision.
A project-bound CLI create requires an unused job ID. Edit an existing
job in Automations to keep its history.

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

Use a saved destination in Automations or supply a legacy admin target.
The SQLite scheduler records each completed briefing before releasing that
delivery to the [notification sender](#task-notifications). A channel outage
does not hold up later research once the handoff is durable. Project filing
and active research keep their own completion checks. The sender verifies the
original reply against its fingerprint and rechecks the destination and PDF
settings before sending. If the content changed, delivery stops. A protected
report cannot fall back to plaintext.

For a project review, the SQLite scheduler captures linked reports, studies and confirmed Paper history when it first observes the completed reply. Pausing or retrying the local note write preserves that evidence. Links added later and subsequent Paper closes belong to the next review. Open the filed revision to compare its original evidence with the current files. If the original links could not be captured, or a legacy pending job has no snapshot, the note has no link baseline. A mismatched snapshot stops filing. The pending evidence stays in local scheduler storage and is omitted from job listings and notifications.

Existing adapters remain available for scheduled briefings. An adapter that
returns without positive evidence can leave a send unconfirmed. Old SQLite
deliveries already in progress or with an uncertain previous attempt require
review. Previously successful deliveries are left alone. See the separate
JSON import instructions above when upgrading from the original file store.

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

Start with `vibe-trading project create "Trading costs" --question "Does the signal survive slippage?"`. Use the returned project ID for both ideas.

```bash
vibe-trading project idea "$PROJECT_ID" "Slippage reduces returns" --stage testing
vibe-trading project idea "$PROJECT_ID" "Price threshold" --kind strategy \
  --signal-definition "close > 10" --universe US --instrument AAPL.US --data-source bars.csv
```

Each call creates a user-owned record. The default kind is hypothesis. Use `--kind strategy` or `--kind factor` for a definition that can receive backtest metrics. Repeat `--instrument` and `--data-source` for multiple entries. These fields describe inputs without reading files or starting a run. Use the strategy ID as `idea_id` in the backtest configuration. To record the experiment against the hypothesis as well, run `vibe-trading project link "$HYPOTHESIS_ID" --study-id "$STUDY_ID" --report-sha256 "$DIGEST"` with the completed Lab report digest. Only the strategy that launched the run inherits its launch evidence.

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
