# Vibe-Trading

The MIT-licensed desktop host lives here alongside the shared React UI and
FastAPI server. Build it on the target OS and architecture. The macOS DMG,
Linux AppImage and Debian package use a bundled CPython runtime. Users do
not need a system Python installation. The Windows packaging layer can assemble an unsigned
NSIS review artifact or require and verify Authenticode signing for a
publishable installer. Both use an isolated Python runtime and encrypted
credential storage. Settings includes signed Desktop updates and Web version
checks. Automatic Desktop installation requires a configured HTTPS release feed
and pinned publisher certificates; both remain unconfigured in this checkout.
See [UPDATE_SAFETY.md](UPDATE_SAFETY.md) for release setup, data retention and the
remaining signed Windows validation.

## What the shell does

- Enforces a single desktop application instance.
- By default starts one owned `vibe-trading serve` process through a parent-death
  watchdog. For the bundled macOS runtime, a small native process starts
  Python directly with `posix_spawn` and waits for kernel events. Other
  launch paths use Electron in Node mode. Both keep the local service tied
  to the lifetime of the desktop process.
- Selects a free loopback port and binds the backend to `127.0.0.1`.
- Generates a 256-bit authentication secret for each desktop process.
- Serves the shared UI from the stable `vibe-app://app/` origin. A session
  protocol handler streams API responses from the owned loopback server,
  keeping the secret out of page JavaScript and refusing redirects.
- Starts the local interface before unlocking credentials and starting Python.
  Drafts remain editable. The send control waits for readiness. Reads wait
  for the local health check, while early mutations are rejected. The shell
  never replays a write. The remote model endpoint is contacted on use.
- Remembers window bounds and the explicit keep-running preference. On first
  close of a local workspace without a saved choice, choose background, quit
  or cancel. Change the choice in the application menu. Restore
  via Dock on macOS, the tray on Windows or a minimized window on Linux.
  Quitting, restarting and installing an update check active work first.
  Stopping the local runner does not cancel orders already sent to a broker.
- Keeps the workspace mounted through service failures. A notice offers
  logs and manual retry. Retrying reuses the draft and window. A renderer
  crash offers a separate reload without restarting Python. Reopening the
  app focuses the existing window. Quitting interrupts the health poll.
  Save diagnostics exports timing, platform, version, error stage and retry
  count without console output, account details or credentials.
- Captures backend output in Electron's per-user log directory.
- Reports startup failures and exposes retry and log-folder actions.
- Requests authenticated graceful shutdown before asking the watchdog to
  terminate the owned process tree as a fallback.
- Exposes a strict update-handoff shutdown call that succeeds only after the
  owned backend PID, watchdog PID, and loopback listener are all gone. A failed
  handoff retains those identifiers for retry, and a TCP probe keeps a
  listening-but-unresponsive port fail-closed.
- Terminates the Python process tree if the Electron main process is killed
  without running JavaScript shutdown handlers.
- Localizes desktop-owned loading, status, error, dialog, and menu text in
  English, Simplified Chinese, Japanese, Korean, and Arabic, including RTL
  loading-page layout for Arabic.
- Keeps the local window on its own backend origin.
- **Devices → Connect phone** opens an optional, temporary HTTPS listener on
  one private IPv4 address. Pair one trusted phone and keep the sharing
  window open. Hiding the main window minimizes the paired panel.
  Closing the panel revokes the connection. Check the certificate
  fingerprint and operator-access warning in the [setup guide](../../guides/cli-and-api.md#sharing-sessions-and-memory-across-devices).
- Remembers the last shared origin. Remote startup skips the local service.
  Use `--choose-workspace` to select a host on first launch, or choose
  **Application → Use local workspace** to return to the built-in host.
- Opens a separate shared workspace from **Application → Open shared workspace**
  (Ctrl/Cmd+Shift+O). Use the same trusted HTTPS origin on Desktop and phone.
  See [device setup and offline history merge](../../guides/cli-and-api.md#connect-desktop).
  Run `npm run test:workspace` to check the remote window policy.

See [THREAT_MODEL.md](THREAT_MODEL.md) for the trust boundary and residual
risks. See [WINDOWS_PACKAGING.md](WINDOWS_PACKAGING.md) for the packaging-specific
boundary and build commands.

## Run from source

Use Node 22.22 or later. On macOS or Linux, install uv and run from the
repository root. The source launch uses the project virtual environment.
The package scripts build a separate interpreter from managed CPython 3.12
and install the hash-locked dependencies in `requirements-lock.txt`.
On macOS and Linux, the build stages Python under a private temporary
directory in `/tmp` and installs the project wheel by name. This keeps
the checkout path out of Python launchers and package metadata.
`scripts/check-build-paths.py` rejects the build home or checkout path
in staged runtime files and symlink targets before packaging.
On all three platforms, `scripts/prepare-bytecode.py` precompiles the API
imports and existing runtime caches with checked source hashes. Installer
timestamp changes then leave the caches usable. Python still checks the
source content and runs without writing into the signed application.

On macOS the staging step groups selected pure Python packages, including
OpenAI, CCXT, MCP, exchange calendars and tzdata, into one uncompressed
zipimport archive with source and checked bytecode. This reduces the number
of files sealed into each app. The allowlist in `scripts/compact-mac-runtime.py`
is checked by `scripts/check-mac-runtime.py` with imports, a time zone lookup
without the system database, a trading day check and an Excel round trip.
Fewer files do not guarantee faster macOS launch assessment.

The isolated macOS build inventories Pydantic plugins. If none are installed,
the bundled interpreter can skip scanning every distribution at startup.
An explicit plugin setting or a custom Python search path takes precedence.
The marker is absent from older runtimes and builds containing plugins.

Installed distribution metadata and licenses remain bundled. The build
leaves out the upstream tests for NumPy, Pandas, SciPy, scikit-learn and
Matplotlib. After dependency changes run
`npm run runtime:unix` to check the packaged imports in a fresh interpreter.
Keep SDKs that require on-disk resources or native extensions outside the archive.

```sh
uv venv --python 3.12
uv pip install -e .
(cd frontend && npm ci && npm run build)
cd desktop/electron
npm ci --ignore-scripts
npm start
```

Run `npm run installer:mac` on macOS or `npm run installer:linux` on Linux
from `desktop/electron`. Local macOS builds go to `release/local/`. Linux
builds go to `release/`. macOS and
Linux updates are manual. On Linux, saving or migrating secrets requires an
OS keyring. The basic text fallback is refused. Linux also requires a
working Chromium sandbox. In restricted containers a namespace error can
prevent startup. Run the full UI check on a native desktop host.

### macOS signing and Keychain

Install the Xcode Command Line Tools and Node with its headers. Local review
builds use an ad-hoc signature. The build verifies the complete app before
creating the DMG. Use `npm run installer:mac:release` for distribution. This
requires the Developer ID Application identity for `APPLE_TEAM_ID` and
electron-builder notarization credentials. It validates the team, bundle
identifier, stapled ticket and Gatekeeper assessment before packaging in
`release/distribution/`. Keep the team and bundle identifier stable for updates.

On macOS the desktop host uses the same provider configuration as the CLI.
It never initializes the legacy Electron credential vault or migrates your
dotenv file. Settings writes API keys in **plaintext** to
`~/.vibe-trading/.env` with mode `0600`. Use environment variables instead
to avoid saving new keys to disk. A key previously held only in the old
vault must be entered again. The old file and Keychain item are left intact.
The macOS main process disables optional Chromium cookie Keychain prompts.
A missing keychain cannot block the local service.

Run `node scripts/smoke-mac-keychain.mjs "/path/to/Vibe-Trading.app"` to
launch three times against an unreadable legacy vault in a temporary profile
with a mock keychain. The test checks authenticated API readiness, unchanged
CLI configuration, the untouched vault and the bundle seal.

### Startup benchmark

Run `npm run benchmark:startup` for a single hidden source launch with an
isolated profile. It measures elapsed milliseconds from spawning Electron
until the main process starts, the document loads, the composer mounts and
an inserted draft is echoed, the send button becomes enabled with the draft
intact, and the authenticated session list returns. Each run has a fresh
process and profile. File caches can still be warm. Measure the first launch
of a newly installed runtime separately from repeated launches.

The source benchmark reuses the Electron executable, including with
`VT_BENCH_BUNDLED=1`. To include the first load of the entire signed app on
macOS, run `VT_BENCH_FRESH_APP=1 node scripts/smoke-mac-keychain.mjs "/path/to/Vibe-Trading.app"`
on APFS. Each of three launches uses a new app copy with the same isolated
legacy test profile. The clock starts after copying, immediately before spawn.
`start` is the launcher's Unix time in milliseconds. `spawnReturnedMs` measures
when process creation returned to the parent. The child may still be waiting
for macOS launch assessment. `entryMs` marks the application entry point
before application imports, and `mainMs` includes those imports. Compare the
same copy on a second launch and correlate fresh-copy timestamps with macOS
system logs before attributing a delay to Electron or JavaScript.

Use `entryToSendMs` for the interval from the Electron application entry
point through a usable composer. It excludes the entire pre-entry interval,
including native startup. `backendMs` runs from service launch through the
health probe and update recovery confirmation. The renderer runs in parallel.

For the bundled macOS backend, Python records wall time and cumulative process
CPU milliseconds (`pythonCpuMs`) at interpreter entry, history preview dispatch,
HTTP stack import and API import. The main process also records watchdog launch,
Python spawn notification and the Uvicorn bind notice. IPC and buffering can
delay notifications, so Python may run before the spawn notice arrives.
The packaged Mac service waits for the bind notice or one second before its
first authenticated loopback probe. A missing log line cannot block startup.
The bundled Mac backend requires a complete 204 response from
`GET /_desktop/ready` using the launch credential. The public `/live` path
remains a liveness probe and cannot establish that the key matches. Other
hosts keep probing `/live` immediately for compatibility. A bind notice can
interrupt the retry delay. Redirects fail on both paths.

The Mac runtime build specializes two FastAPI files in its temporary wheel
installation before compiling checked bytecode. OpenAPI models use Pydantic
deferred construction with the upstream forward-reference rebuilds intact.
The two v1 compatibility checks avoid importing Pydantic v1 until a dependency
loads it. The application models keep their original settings. On dependency
upgrades, review the staging checks in `scripts/prepare-bytecode.py` and run
`runtime/backend/bin/python3.12 -IB scripts/test-bytecode.py` with the new build.
The source environment and requirements lock are untouched.

The desktop worker runs the same preflight checks as the CLI and emits plain
diagnostics without loading Rich for the terminal table. Each scheduled project
review checks the project root on a worker thread before loading the project
models. An absent root skips only that review. Existing stores still run their
normal checks, including file-based recovery when the index is missing.

Settings, session goals and historical data management each have a separate
desktop route group. The first matching request builds that group on a worker.
The full OpenAPI document waits for every group. Session creation, submission,
cancellation, live controls and data recovery stay on the startup path.
On a fresh profile the preview skips the session store and replay imports.

Run history, attribution, upload, channel and scheduled HTTP endpoints join
the existing deferred analysis group. Startup still runs scheduler and recovery
hooks. The first request to that group or to OpenAPI constructs the routes
under the existing lock before dispatch, including authentication dependencies.

`ms.interactive` marks the first controls. `ms.input` marks insertion of a
temporary draft. `ms.sendEnabled` checks the enabled send button, retained
draft and online local service. `ms.sessions` records an authenticated list
read and `readyMs` keeps that historical meaning. The probe requires a hidden
macOS test window, a disposable profile, the smoke output path and mock
keychain. It never submits the draft. This test excludes copying, download
quarantine, model setup and response time.

The `backendStart` and `healthy` timestamps bracket the local service launch
through the successful HTTP health probe. These phases overlap window creation
on macOS. Compare timestamps from the same run instead of adding them.
Set `VT_BENCH_HISTORY=1` to seed an on-disk session in the isolated profile
and time its actual sidebar row (`historyVisible`). The `sessions` timestamp
always measures the authenticated HTTP response, including with this flag.
Set `VT_BENCH_CREDENTIAL_MS=1000` for an artificial Windows or Linux key-store delay or
`VT_BENCH_STREAM=1` for 100,000 simulated EventSource deltas in the real
renderer. Timer P95 measures scheduling delay across 500-event batches.
Set `VT_BENCH_NAV=1` for a synthetic 176-turn thread. This checks that
the first message starts unmounted, then measures the time from clicking
its outline button until the message is visible in the Electron viewport.
Set `VT_BENCH_BUNDLED=1` to use the built runtime. The benchmark checks
startup request counts and an authenticated ticket POST. It also reports
the number and disk size of unique scripts loaded before the probes finish.
A mounted composer does not imply that a model has answered or even that
a provider is configured.

The Vite build emits a second document, `desktop.html`, for local Desktop's
root navigation. It preloads the chat module, its static imports and its CSS
alongside the locale. Deep links and older builds use `index.html`. The
research book loads when the workspace opens, in a separate Suspense boundary
so that loading it keeps the composer and its draft mounted. After rebuilding
the frontend, run `node scripts/test-desktop-protocol.mjs` from this directory
to check the packaged entry and its local assets.

The first session
list notification triggers a history read, with a one-second fallback after
service readiness if the stream stalls. The market overview waits for the
first list and service readiness. Analysis and workspace routes are built
on workers on demand. A market read does not initialize the authoring and
account APIs. OpenAPI still waits for all groups.
Data recovery and scheduler startup still run before readiness. When neither
preset location exists and Desk has no migration state, Desktop skips the
preset compiler. An old empty report and lock file can remain. Existing run
archives still undergo recovery. The notification worker checks for a newly
created archive on each scan.

On macOS, the local service starts alongside Chromium initialization after
the single-instance and shared-workspace checks. A saved remote skips local
startup. The bundled Python service can send up to 50 recent session IDs,
titles and timestamps to the trusted local page through a private pipe.
A disabled session runtime or a session switch in the selected dotenv file
suppresses the preview. Live data takes precedence. The preview never enables
sending, writes to disk, or starts a second session service.

Loopback HTTP and SSE on macOS use asyncio and h11 without an inbound WebSocket
server. The bundled macOS server uses Uvicorn's fallback reload supervisor
(reload stays off), PyYAML's Python loaders, and FastAPI's standard JSON
responses. Other consumers can still import orjson and watchfiles directly.
The listener log can wake the health probe early. Sending still requires a
successful HTTP probe. Outbound market WebSocket clients are independent. Provider discovery
loads HTTP clients on demand and custom endpoint setup joins the deferred routes.

For a local workspace, Desktop starts loading the chat runtime on a worker
on the first nonblank composer edit. The authenticated hint carries no text.
An immediate send also ensures the import completes off the API event loop.
Browsing history alone skips this import. Hidden or offline windows suspend
periodic market refreshes and check for stale data when they return.
The status panel pauses its display poll while hidden and refreshes on return.
Server execution, live limits and the halt mechanism remain active. Local
Desktop and loopback APIs remain usable when the browser reports no network.
The first homepage news read loads market routes separately from analysis APIs.
The packaged runtime includes bytecode for the first chat and tool catalog.
Options pricing, portfolio risk and spreadsheet export load their scientific
or spreadsheet libraries on demand, so the first use can take longer.

Run `npm run smoke:lifecycle` after building a runtime. The smoke test uses
a temporary profile and kills its own Electron process to verify cleanup.
Linux needs binutils for deb packaging and a graphical session or Xvfb for testing. For an unpacked build, point
`VIBE_TRADING_DESKTOP_ELECTRON_EXECUTABLE` at the application executable
and run `node scripts/smoke-parent-death.mjs`.

On Windows, start from a complete Vibe-Trading checkout.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .

cd frontend
npm ci
npm run build

cd ..\desktop\electron
npm ci
npm run runtime:win -- -Clean
npm run prepare:electron
npm start
```

`prepare:electron` uses bounded retries and the official checksum bundled with
the pinned Electron package, then installs the verified host runtime for
the source lifecycle tests. Windows packaging additionally requires a
current `7z.exe`; it treats the pinned GTK NSIS asset as an archive and never
executes its legacy self-extractor.

The installer command builds the isolated Python backend before Electron
packaging. It produces an unsigned local review installer and does not publish
or auto-update anything.

On macOS and Linux, run `npm run test:backend-watchdog` to check that
disconnecting the parent or requesting shutdown terminates the backend and
its descendants while an unrelated process stays alive. The Node test harness
exercises both watchdogs on macOS without launching the Electron UI.

The Windows lifecycle suite used by CI can be run from the same directory:

```powershell
npm run smoke:lifecycle
npm run test:update-safety
```

It verifies localized message parity, graceful shutdown, authentication, and
the parent-death path by force-terminating only the Electron main PID before
checking that the Python process and loopback listener are gone. Both graceful
and parent-death tests keep a separate Python sentinel alive throughout the
owned-process cleanup. The update-safety test exercises the rejection matrix
and every journal recovery phase without launching an installer, including
artifact mutation, concurrent journal creation, and failed-shutdown retry.

Backend resolution is intentionally narrow. It checks an explicit
`VIBE_TRADING_EXECUTABLE` override first, then exact application/resource
locations used by packaged builds. In source mode only, it may use
`.venv/bin/python` or `.venv\Scripts\vibe-trading.exe` from an ancestor containing this project's
`pyproject.toml` (`[project].name = "vibe-trading-ai"`). Its final fallback is
`vibe-trading` or `vibe-trading.exe` on `PATH`; arbitrary ancestor directories and the drive root
are never searched for executables. To select an explicit development backend:

```powershell
$env:VIBE_TRADING_EXECUTABLE = "C:\path\to\vibe-trading.exe"
npm start
```

## Review scope

The desktop lifecycle shell and Windows packaging are kept as separate review
layers. The packaging layer adds Electron Builder, an unsigned NSIS review
artifact, a checksum-pinned CPython 3.12.10 base runtime, and `safeStorage`
credential migration.

On Windows and Linux the LLM credential allowlist comes from `agent/src/providers/llm_providers.json`,
copied into `dist` at build time; new providers need no separate desktop entry.
The store also retains the non-LLM `TUSHARE_TOKEN` and `GILDATA_TOKEN` credentials.

It intentionally excludes:

- provider/model discovery and response metadata;
- optional IM adapters and personal WeChat pairing;
- broker-specific optional packages.

Distribute only a verified release build. Local review packages are for testing.
