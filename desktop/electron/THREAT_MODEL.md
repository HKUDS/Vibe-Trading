# Desktop Process-Boundary Threat Model

## Scope

This document covers the Electron main process, its sandboxed renderer, and the
single Vibe-Trading Python process started by the shell. The host also covers local credential encryption, migration, and
injection into that owned Python process. Auto-update, optional messaging
adapters, personal WeChat pairing, broker configuration, and release ownership
remain outside this change.

Dormant update-safety primitives are in scope only as a reviewable boundary:
they inspect a caller-supplied local artifact, apply a fail-closed policy, and
record/recover a staged attempt. No release feed, downloader, installer launch,
or default-enabled updater exists.

## Assets

- The per-launch API authentication secret.
- Local Vibe-Trading sessions, reports, configuration, and research data,
  including research projects (`~/.vibe-trading/projects/`), which the
  authenticated API can read and write.
- Any credentials already present in the environment inherited by the Python
  process.
- LLM, Tushare, and Gildata credentials managed by the desktop host.
- The integrity of the executable selected as the backend.
- The ability to invoke authenticated local API routes.
- Future update publisher policy, release digest metadata, and the integrity of
  a staged installer.
- The pending-update journal used to distinguish completed and interrupted
  attempts.

## Trust boundaries

```text
Electron main process
  |-- owns random API secret
  |-- owns safeStorage encryption/decryption
  |-- selects backend executable and starts watchdog
  |-- serves bundled assets and proxies authenticated requests to one loopback origin
  |
  +--> sandboxed renderer
  |      no Node.js, isolated context, deny-by-default permissions
  |      can use the authenticated local API through normal page requests
  |      can set or clear allowlisted credentials, but cannot read them
  |
  +--> backend parent-death watchdog
         |-- inherits the launch secret and decrypted credentials only to pass them to Python
         |-- exits without spawning Python if the parent is already gone
         |-- monitors Electron IPC disconnect and parent PID liveness
         +--> Python backend
                binds 127.0.0.1:<random-port>
                receives API_AUTH_KEY through its child environment
                receives decrypted credentials through its child environment
```

The renderer is trusted to perform the same application actions as the web UI,
but it is not given the raw authentication secret. A renderer compromise can
still call authenticated API routes through the Electron session and is
therefore security-significant.

## Controls

### Loopback and authentication

- The backend is launched with `--host 127.0.0.1`.
- A free ephemeral port is selected for every backend start.
- The secret is 32 cryptographically random bytes encoded with Base64URL.
- The secret exists only in Electron main-process memory and the owned
  watchdog/Python child environments. It is not written to logs,
  configuration, or renderer storage.
- The isolated renderer session handles `vibe-app://app/`. It serves only the
  UI entry and allowlisted asset paths locally. API calls preserve the owned
  loopback authority, add credentials in the main process and reject redirects.
  A failed startup or restart invalidates pending requests.
- Health and shutdown requests are authenticated.
- A new desktop process receives a new secret, so any stale value is invalid
  after exit.

### Local renderer

- `nodeIntegration` is disabled.
- `contextIsolation` and Chromium sandboxing are enabled.
- The preload exposes status, error, retry, log-folder, backend-restart, and
  allowlisted credential-write operations. Credential values are never
  returned to the renderer.
- Browser permission checks and requests are denied by default.
- New windows are denied; safe HTTP(S) links are opened in the system browser.
- In-window navigation is restricted to the local app origin.
- Developer tools are unavailable when Electron reports a packaged build.
- Renderer traffic uses an isolated persistent Electron partition rather than
  the default browser session.

### Shared workspace

The application menu and the local Devices dialog open the address prompt.
The last validated origin is stored in the app profile. Remote-only startup
uses this origin without initializing the local Python service or vault. The prompt accepts an
HTTPS origin or loopback HTTP and has a dedicated preload. Its submit
handler belongs to that window's main frame. Each origin opens in a
separate persistent browser partition without a desktop preload or
automatic authorization. The window blocks off-origin requests, new
windows, device permissions and subframe navigation to other origins.
It can display a local retry page when the host goes offline.

Use only a trusted host. Its Web app has access to its own browser storage,
including any server key saved through Settings. That key grants operator
access on the selected server. The local credential store remains separate.
A local credential initialization failure blocks local backend startup
while leaving the shared workspace menu available.

### Temporary phone access

Sharing starts only after explicit action in a native dialog. The Python
service stays on loopback. A separate HTTPS listener binds one private IPv4
address with an ephemeral certificate. Verify the SHA-256 fingerprint out of
band. The QR contains only the address. A wrong network interface, a
misleading certificate or an unverified fingerprint can compromise access.
Only use trusted private networks and trusted devices.

A single-use code allows five attempts in three minutes. Success sets a
Secure, HttpOnly, SameSite=Strict host cookie. Cookies are shared across
ports, so other HTTPS services on that host must also be trusted. Requests
must match the listener Host. Writes must present its exact Origin.
Only selected headers reach the desktop protocol handler, which attaches
the service credential. The phone gets operator access including settings
and trading controls. Existing mandate checks still apply. Closing the
window, stopping the service or session expiry closes connections. This
does not erase browser data or roll back accepted operations.

### Backend executable resolution

- `VIBE_TRADING_EXECUTABLE`, when it names an existing file, is an explicit
  operator override and takes precedence.
- Packaged-runtime discovery checks only exact paths anchored to Electron's
  application and resources directories, including fixed `app` and `resources`
  subtrees. It does not walk their ancestors.
- Source-mode discovery is disabled for packaged applications. During source
  development, an ancestor is accepted only when its `pyproject.toml` contains
  `[project].name = "vibe-trading-ai"`; only that marked root's
  `.venv/bin/python` or `.venv\Scripts\vibe-trading.exe` is eligible.
- The final fallback checks non-empty `PATH` entries for `vibe-trading` or `vibe-trading.exe`.
- No generic executable candidate is evaluated while walking ancestors, and
  the filesystem drive root is never treated as a source-project root.

### Process lifecycle

- Only one desktop application instance is allowed.
- Standard output and standard error are appended to a per-user Electron log.
- Startup waits for authenticated health success and reports early process exit
  with a bounded log tail.
- Electron starts a small watchdog before the Python backend. The watchdog
  verifies that the Electron main PID is alive before spawning Python.
- The bundled macOS watchdog checks its actual parent PID before launch.
  It monitors the parent and service with `kqueue` and a private lifetime
  pipe. The service receives a separate history pipe and no control pipe.
  The supervisor retains the child PID until process group cleanup finishes
  and checks start times before terminating individual descendants.
- Other launches use Node IPC and poll the exact parent PID. On IPC disconnect
  or parent death, Windows uses `taskkill /T /F`.
- On macOS and Linux the backend runs in its own process group. The watchdog
  uses process ancestry to include workers that started new sessions. A worker
  that leaves the group and loses its parent before discovery may survive.
  The watchdog never selects processes by executable name.
- Normal shutdown first calls the authenticated backend shutdown route. If the
  backend remains alive, Electron asks the watchdog to terminate it and finally
  retains process-tree termination as a bounded fallback.
- The automated parent-death smoke test terminates only the Electron main PID,
  then independently verifies that both the Python PID and loopback listener
  are gone.
- Graceful update handoff returns structured evidence for the exact owned
  backend PID, watchdog PID, and listener. The listener check probes TCP rather
  than HTTP responsiveness. It fails closed if any remains and retains the
  ownership state for a later cleanup retry.
- Graceful and parent-death tests each start an unrelated Python sentinel and
  verify that it remains alive; termination commands are always PID-scoped and
  never use an image name such as `python.exe`.

### Dormant update verification and recovery

- Candidate release and installed versions must be valid semantic versions,
  and the candidate must be strictly newer.
- The artifact SHA-256 must match caller-supplied release metadata before its
  signature is considered.
- The production Authenticode adapter holds a read-only Windows file lock that
  denies writers and deletion while it hashes and inspects the same artifact.
  Its locked digest and a post-inspection digest must both match release
  metadata.
- Windows Authenticode status must be `Valid`; unsigned and invalid signatures
  are rejected with stable codes.
- Publisher identity uses an explicit allowlist of SHA-256 hashes of signer
  certificate raw bytes. Subject display names alone are not trusted.
- No publisher is currently configured. An empty allowlist is itself a policy
  error, so these primitives cannot silently trust the first certificate seen.
- A pending-attempt journal is fsynced to a same-directory temporary file. Its
  first publication uses an atomic hard-link create-if-absent operation, so two
  concurrent begins cannot replace one another; later phase changes use the
  existing same-directory rename path. It records only a simple staged `.exe`
  file name, not an arbitrary deletion path.
- On the next launch, an attempt that still reports the old version discards
  the staged candidate and requires a fresh download and verification. A
  successful target version clears the journal. Any third version or malformed
  journal is left untouched for explicit operator intervention.
- The allowed phase order is `verified` -> `backend-stopped` ->
  `installer-launched`. A future updater must call the strict backend shutdown
  path before recording `backend-stopped`, and must re-hash the verified
  artifact immediately before installer launch.
- PowerShell host discovery and Authenticode inspection have hard timeouts; a
  hung host rejects the candidate rather than blocking Electron indefinitely.

### Credential storage

- The macOS host bypasses the legacy credential vault entirely. Settings use
  the authenticated local API and the CLI dotenv writer. API keys saved
  through Settings are plaintext at rest in the user's `0600` dotenv file.
  Existing encrypted vaults remain untouched. The optional native module
  disables process-local Keychain prompts for Chromium. It handles no secrets.
- Windows and Linux check credential names against a fixed allowlist and
  use Electron `safeStorage`. These vaults contain ciphertext, credential
  names, endpoint bindings and migration metadata.
- The macOS distribution path requires Developer ID and notarization. A local
  ad-hoc signature verifies bundle integrity without authenticating a publisher.
- Writes use a same-directory temporary file followed by rename.
- On Windows and Linux existing supported values in `~/.vibe-trading/.env`
  are migrated once; the corresponding plaintext field is removed after the
  encrypted store has been persisted.
- Decrypted values are injected only into the owned backend child environment.
- On Windows and Linux desktop secure mode prevents settings API writes from copying injected
  secrets back into dotenv.
- The credential smoke test uses an isolated temporary profile and verifies
  migration, persistence, plaintext removal, allowlisting, replacement, and
  clearing.

## Residual risks

- Renderer script injection can exercise the authenticated API even though it
  cannot read the raw secret.
- A local administrator, debugger, or process with equivalent user privileges
  may inspect the Electron, watchdog, or Python process and its environment.
- Port discovery closes the probe socket before Python binds it. Another local
  process can win that race, causing startup failure; it does not receive the
  authentication secret.
- The development override `VIBE_TRADING_EXECUTABLE` trusts the explicitly
  selected executable. Users must not point it at untrusted code.
- The `PATH` fallback trusts the desktop process environment and normal Windows
  executable-path integrity. A process able to alter that environment can
  select the backend that receives the launch secret.
- A compromised renderer can overwrite or clear an allowlisted credential even
  though it cannot retrieve the current value.
- `safeStorage` protects data at rest for the current Windows user; it does not
  protect against malware, a debugger, or another process already executing
  with equivalent user privileges.
- Migration cannot erase plaintext that may remain in backups, filesystem
  history, crash dumps, or external logs.
- The child inherits both the desktop process environment and decrypted
  credentials required by the backend.
- Forceful tree termination can interrupt in-progress local work after the
  graceful shutdown timeout.
- The verification policy receives its expected digest and certificate
  allowlist from a future trusted release configuration. Feed ownership and
  metadata authenticity are unresolved, so no runtime caller is wired today.
- Recovery proves safe journal and staged-file handling. It does not claim to
  roll back an installer that has already partially modified application files;
  the signed end-to-end NSIS test remains required.
- The review installer is deliberately unsigned and unpublished. This change
  does not provide a signing identity, installer reputation, update
  authenticity, or an official HKUDS release channel.

## Non-goals

- Protecting against a fully compromised Windows account or administrator.
- Exposing the Python service directly on the network or providing an Internet relay.
- Managing broker, exchange, or IM credentials.
- Exposing credential values back to the renderer.
- Publishing releases, choosing a signing identity, or updating the
  application.
