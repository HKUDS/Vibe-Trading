# Contributing to Vibe-Trading

Vibe-Trading is a natural-language finance research AI agent (FastAPI + ReAct
agent backend, Vite+React frontend, vectorized daily and options backtesting).
This guide covers contribution governance: the Developer Certificate of Origin
(DCO) sign-off requirement, the reviewer checklist for Alpha Zoo factor
contributions, and the quickstart for adding a new alpha.

For general project setup (`pip install -e ".[dev]"`, dev servers,
`pytest --ignore=agent/tests/e2e_backtest`), see the README. For bug reports
and feature requests, use the GitHub issue templates.

## The cleanup is complete

I ([@warren618](https://github.com/warren618)) welcome external pull requests
again. Thank you to everyone who helped find and fix bugs during the cleanup.

**Bug fixes come first.** You can submit a fix directly without opening an
issue or waiting for approval. Please focus on one problem, include steps to
reproduce it and add a regression test. Link any related issue. A reproducible
bug report is valuable even if you don't have a fix.

I also welcome repairs to existing data sources, compatibility fixes and
performance improvements. For performance changes, include before and after
measurements on the same workload.

**I only accept new features in the six areas of the [2027 H1 roadmap](guides/project.md#-roadmap).**
These are Workspace, Personal Agent, Connected Apps, Team Mode, Open Financial
Data and Real-time Voice. This restriction applies to new features, including
new markets, brokers, connectors, factors and data sources. Bug fixes are
welcome throughout the project.

[Open an issue](https://github.com/HKUDS/Vibe-Trading/issues/new/choose)
first. Describe the use case and proposed scope. Wait for me to confirm the
direction and mark the issue `accepted` before starting implementation.
Keep the PR within that agreed scope.

[Issues](https://github.com/HKUDS/Vibe-Trading/issues) are open for feedback
on v0.1.21. Include your installed version, platform, what you expected and
what happened. Remove credentials and account details from examples and logs.

Pull requests and pushes that change only root README files and documentation
images under `assets/` run the README link and repository safety checks. The
desktop app icon at `assets/icon.png`, any mixed code or configuration change,
and manually dispatched CI runs use the full test matrix.

The Web UI bounds API requests (including reading the response body) to two
minutes by default. Set `VITE_API_TIMEOUT_MS` in `frontend/.env.local` before
starting Vite or building the frontend to change this limit. Values above 2,147,483,647 ms
exceed the timer range and fall back to two minutes. Conversation-list
requests use at most 15 seconds so an unavailable backend shows a connection
error and a retry action promptly. Timed-out writes are never retried
automatically: the server may still be processing them, so check the current
state before repeating an action. These limits do not interrupt an accepted
agent run or its SSE stream. Factor submissions are the exception to the write
retry rule: the Web UI reuses a request ID, and the server returns the existing
job for an identical submission instead of starting another worker.

## Runtime cost and evidence handling

The agent exposes tool schemas on demand for registries of at least 16 tools.
The system prompt retains the complete catalog; `load_tools` only reveals exact
schemas and never executes a domain tool or changes its permissions. Schema
state belongs to one question and contributes to measured context usage.
`VIBE_TRADING_TOOL_LOADING=eager` restores full schemas for provider compatibility.
The discovery policy is packaged in `src/product/tool_loading.json`.

A direct lookup uses its tool contract. A normal backtest reports results,
validation warnings and limitations; additional attribution or optimization
follows the user's request. Price comparison checks run offline in
`agent/evals/price_check.py`. Live order gates are unchanged.
Web chat still generates a model-written summary title after
the first completed exchange, without overwriting a manual rename.

When local reading is available, the Agent redacts large results and saves them
in `tool-results/` in the session workspace or the standalone run directory.
Financial statement previews keep the complete page at `_result_file.path`.
Use `read_file` for other columns and `paging.next_offset` for older periods.
The bounded receipt names the original file
and readable parts; it does not imply that a sampled upstream response is complete.
Read failures retain explicit truncation rather than advertising an unavailable
file. Swarm uses the same model-window/context ceiling as the main agent and
saves old observations under pressure only after a successful request has seen
them. It stops if the next request still cannot fit. These files are run artifacts,
not a persistent market-data cache.

`llm_usage.json` includes provider-reported compaction, cancelled-response and
failed-stream usage. An identical usage trailer after the finish frame counts
only once. Auxiliary calls carry a `purpose`. The `call_index` field distinguishes
several calls in one iteration. Unavailable usage is emitted explicitly rather
than reported as zero. A goal's token budget stops further model/tool work once
reported usage reaches the limit; the last in-flight response can exceed it.
`LANGCHAIN_MAX_TOKENS` remains an optional output cap and is forwarded by both
DeepSeek adapters without changing the model or reasoning settings.

## Specialized analysis

In Factor Research, select one factor to evaluate only that factor, or several
to compare them. The full-zoo benchmark remains available; its result display
limit does not reduce computation. Readiness labels check configuration and
installed dependencies, not provider availability. CSI 300 requires Tushare
credentials and access; fundamental factors use US SEC data with point-in-time
filing dates and require the S&P 500 universe. Results report observed coverage,
missing symbols and current-constituent survivorship bias. A first large-universe
download can take minutes; later evaluations reuse the existing panel cache.

Factor benchmarks skip alphas with fewer than two IC observations and report
the reason. They do not rank an unestimable sample standard deviation as zero.

Analysis drafts and completed results survive navigation and reload in the same
browser tab. Factor progress reports data loading separately from computation;
Reconnect resumes the existing job or repeats its identical request ID. Running
jobs remain process-local: a server restart loses them, and completed server
snapshots expire after one hour when pruned. Completed results already stored in
the browser tab remain readable. Correlation matrix and regime analysis share
one price snapshot, report the actual overlapping sample and preserve either
successful result if the other cannot run. Options analysis marks old results
while parameters change, cancels superseded payoff requests and loads the
contract chain only when expanded.

Market-data fallback retries only symbols still missing, including empty frames
after resampling. Unavailable results include sanitized source attempts and
recovery actions; inspect symbol, venue, date range, interval, credentials and
optional dependencies before retrying. Explicit-only sources retain their
existing currency and fallback boundaries. Missing observations are never
replaced with invented prices or financial fields.

Standalone revalidation reuses the annualisation factor saved in the run card,
including the runner's corrections for actual bar spacing. For older cards
without that field, it reconstructs the factor from the saved configuration and
equity timestamps; the original per-symbol price indexes are not available.

For AI-assisted or automation-assisted contributions, also see
[`AGENT_CONTRIBUTOR_GUIDE.md`](AGENT_CONTRIBUTOR_GUIDE.md). It summarizes safe
local checks, higher-risk broker/MCP/credential surfaces, and the expected PR
risk notes for agent-authored changes.

## Keep internal documents local

The repository-root `docs/` directory holds local working notes and must not
be committed. Local agent instructions and memory files (`AGENTS.md`,
`AGENTS.override.md`, `CLAUDE.md`, `CLAUDE.local.md`, `MEMORY.md`,
`CODEX_MEMORY.md`, and `NOTES.md`) must also remain untracked at any depth.
Publish project documentation in `wiki/docs/` or the relevant source directory.

Before committing, run:

```bash
python tools/ci_private_files_gate.py
```

This check also runs through `bash tools/ci_grep_gates.sh` in CI on pushes and
pull requests. It reads the Git index, so force-adding an ignored document is
still rejected; ignored local files and public documentation are allowed.
It prints filenames only, never document contents. If a file was accidentally
staged, use `git rm --cached -- <path>` to stop tracking it while preserving the
local copy. This does not erase copies in previous commits.

## Developer Certificate of Origin (DCO)

Every commit in a community pull request MUST carry a `Signed-off-by:`
trailer. We do not require a CLA — the DCO is a lightweight per-commit
attestation that you wrote the code or have the right to submit it under
the project's MIT license. Maintainer-direct commits to `main` are not
subject to the trailer requirement (the maintainer's authorship is
already attested by the commit's author field), but community PRs are.

Sign your commits with `-s`:

```bash
git commit -s -m "feat(factors): add gtja191 alpha 042"
```

This appends a trailer like:

```
Signed-off-by: Your Name <you@example.com>
```

PRs without a `Signed-off-by:` on every commit will be asked to rebase and
resign. To fix an unsigned series, run
`git rebase --signoff <base-branch>` and force-push the branch.

### DCO 1.1 (full text)

```
Developer Certificate of Origin
Version 1.1

Copyright (C) 2004, 2006 The Linux Foundation and its contributors.
1 Letterman Drive
Suite D4700
San Francisco, CA, 94129

Everyone is permitted to copy and distribute verbatim copies of this
license document, but changing it is not allowed.


Developer's Certificate of Origin 1.1

By making a contribution to this project, I certify that:

(a) The contribution was created in whole or in part by me and I
    have the right to submit it under the open source license
    indicated in the file; or

(b) The contribution is based upon previous work that, to the best
    of my knowledge, is covered under an appropriate open source
    license and I have the right under that license to submit that
    work with modifications, whether created in whole or in part
    by me, under the same open source license (unless I am
    permitted to submit under a different license), as indicated
    in the file; or

(c) The contribution was provided directly to me by some other
    person who certified (a), (b) or (c) and I have not modified
    it.

(d) I understand and agree that this project and the contribution
    are public and that a record of the contribution (including all
    personal information I submit with it, including my sign-off) is
    maintained indefinitely and may be redistributed consistent with
    this project or the open source license(s) involved.
```

## Alpha PR Reviewer Checklist

This checklist applies to any PR adding or modifying files under
`agent/src/factors/zoo/**/*.py`. Reviewers MUST verify every box before
merging. Authors are strongly encouraged to self-check first.

- [ ] **Purity gate**: file passes `pytest agent/tests/factors/test_alpha_purity.py`
  (and the same AST gate enforced at runtime by `src.factors.registry.Registry`).
  The AST scan rejects any imports outside the allowlist
  (`pandas`, `numpy`, `scipy` excluding I/O/datasets/testing, `src.factors.base`,
  `__future__` annotations, bare `typing`, `math`), non-empty/non-docstring
  `zoo/**/__init__.py` files, function/class decorators, non-constant defaults,
  executable annotations, pandas/numpy/scipy I/O & deserialization helpers
  (`read_pickle`, `to_pickle`, `np.load`, `read_csv`, `to_csv`, etc.), private
  or dunder attribute access, frame/generator/coroutine introspection
  (`gi_frame`, `cr_frame`, `ag_frame`, `tb_frame`, `f_builtins`, `f_globals`),
  and any reference to forbidden names (`os`, `sys`,
  `subprocess`, `socket`, `urllib`, `requests`, `httpx`, `pathlib`, `Path`,
  `eval`, `exec`, `compile`, `__import__`, `open`, `getattr`, `setattr`,
  `delattr`, `dir`, `hasattr`, `globals`, `locals`, `vars`).
- [ ] **Lookahead gate**: file passes `pytest agent/tests/factors/test_lookahead.py`.
  No negative shifts, no forward leakage. `delta(df, d)` must have `d >= 1`.
- [ ] **`__alpha_meta__` present** with all required pydantic-validated fields:
  `id`, `theme`, `formula_latex`, `columns_required`, `universe`, `frequency`,
  `decay_horizon`, `min_warmup_bars`. Optional: `nickname`, `extras_required`,
  `requires_sector`, `notes`.
- [ ] **`compute(panel)` contract**: returns a DataFrame with the same shape
  as `panel["close"]`, NaN preserved at warmup / missing-data positions,
  no `+/-inf` values.
- [ ] **LaTeX matches code**: the `formula_latex` in `__alpha_meta__` and the
  formula in the module docstring describe what `compute()` actually does.
- [ ] **Per-zoo `LICENSE.md` updated** to cite the source paper / report and
  to state that formulas are mathematical facts, not subject to copyright,
  and that prose / tables / figures from papers and reports are not
  reproduced in this repo. Do NOT frame the bundled formulas using US
  affirmative-defense terminology — that is a litigation posture, not a
  license grant. State the mathematical-facts rationale instead.
- [ ] **Apache-2 attribution**: if the alpha is adapted from an Apache-2.0
  upstream (e.g. Microsoft Qlib), the file MUST carry a header of the form
  `# Adapted from <repo>@<commit-sha>:<path> (Apache-2.0). Copyright (c) <holder>.`
- [ ] **DCO**: every commit in the PR carries `Signed-off-by:`.

## Adding a New Alpha (Quickstart)

1. Pick the target zoo directory under `agent/src/factors/zoo/` (e.g.
   `gtja191/`, `alpha101/`, `qlib158/`, `academic/`).
2. Create `<alpha_id_short>.py` in that directory. Define `__alpha_meta__`
   (must satisfy the pydantic `AlphaMeta` schema in
   `agent/src/factors/registry.py`) and a pure `compute(panel)` function
   that imports only from `src.factors.base` plus the allowlisted stdlib /
   numpy / pandas / scipy.
3. Run the purity and lookahead gates locally:
   ```bash
   pytest agent/tests/factors/test_alpha_purity.py agent/tests/factors/test_lookahead.py -q
   ```
4. (Optional but recommended) Run a quick bench:
   ```bash
   vibe-trading alpha bench --zoo <zoo_id> --universe csi300 --period 2020-2025
   ```
5. Open a PR. Every commit must include `Signed-off-by:` (use
   `git commit -s`). Reviewers will walk the checklist above.

## Adding a Channel (Quickstart)

Channels ship through one authoring contract; the Web UI renders any channel's
configuration with no per-channel frontend code.

1. Create `agent/src/channels/<name>.py` with a `BaseChannel` subclass:
   implement `start`, `stop`, and `send` (abstract), and `default_config()`
   returning the stored config shape. The registry (`src/channels/registry.py`)
   auto-discovers the module; delivery receipts, retries and manager wiring come
   from the base class and manager.
2. Field metadata lives in `agent/src/channels/config_meta.py`. Hand-written
   `FIELD_HINTS[name]` entries supply labels and authoritative secret flags;
   channels without hand-written hints derive them from `default_config()` with
   type inference. Stored keys without a hand-written declaration use the
   `SECRET_KEY_RE` fail-safe. Declared secret flags are authoritative, including
   audited exceptions for benign path or timeout keys. If the platform has a credential endpoint, build the
   connection probe on `token_probe.py` rather than writing a new client (see
   `dingtalk_probe.py` for the pattern) and override `test_connection()`.
   Declare `hot_reload_noop_keys` only for writable fields consumed live from
   `self.config`. Such edits are revalidated and applied without reconnecting;
   connection settings and enable transitions still reload the adapter. A
   computed field is not writable (Signal's policies live under `dm`/`group`).
   Refresh copies only declared live fields into the current validated config,
   preserving connection state resolved during login (such as WeChat's server
   address). Do not replace the entire runtime config with the stored section.
   The Web UI reports the apply outcome. A failed hot swap that requires a full
   reset returns a bounded, sanitized reason and sends a best-effort notice to
   the changed channel's last outbound chat.
3. Run the authoring contract locally:
   ```bash
   pytest agent/tests/test_channel_authoring_contract.py -q
   ```
   It walks every discovered channel and fails when one breaks the recipe
   (abstracts unset, scalar config keys with no field hint, or an uncovered
   credential-shaped key that would leak unmasked into the form).
4. Open a PR with `Signed-off-by:` on every commit. Dict-valued config (e.g.
   per-group maps) stays file-configured by design; the generic form edits
   text/password/bool/list widgets only.

## Code Style

- Format with `black`; lint with `ruff` (config in `pyproject.toml`).
- Install both tools with the development extra: `pip install -e ".[dev]"`.
- Run them on the Python files you changed, for example:
  ```bash
  black --check agent/src/example.py agent/tests/test_example.py
  ruff check agent/src/example.py agent/tests/test_example.py
  ```
  The repository does not yet enforce a whole-tree Black or Ruff check, so
  avoid mixing unrelated formatting cleanup into a focused pull request.
- Type-annotate all public function and method signatures.
- Google-style docstrings (`Args:` / `Returns:` / `Raises:`).
- Keep files under 400 lines where practical, 800 hard cap.
- No hardcoded paths, secrets, or URLs — config via `.env`, YAML, or
  module-level constants.
- Delete unused code rather than commenting it out.

## Attribution

Do NOT add `Co-Authored-By:` trailers or AI-assistant attribution lines to
commit messages or PR descriptions. The DCO sign-off is the only required
trailer; keep commit metadata clean.

By contributing, you agree that your contributions are licensed under the
project's MIT license (see `LICENSE`).

## Broker Bring-up Checklist

Start with the user workflow in the issue, such as reading positions or placing
an order on a broker demo account. Reuse an existing transport when it already
serves that workflow across brokers. Account and position reads can also ship as
an [operator-installed read-only adapter](guides/portfolio-and-brokers.md#local-read-only-connectors).
Treat paper and live execution as separate increments with their own evidence.

A built-in SDK connector registers its profiles once and implements
`src/trading/connectors/<name>/sdk.py`. The registered profiles drive SDK
dispatch and the capability matrix.

Apply the relevant checks to each capability change. The generated matrix
records declared capabilities. Record runtime evidence separately.

- [ ] Declare each paper/live and read-only/trading profile separately in the
  connector's `profiles.py`. Do not transfer a paper permission into a live
  profile. Document sandbox versus local simulation and the structural runtime
  discriminator; without one, live placement must remain disabled.
- [ ] Declare only mapped capabilities. Record the actual read/quote endpoints,
  response shapes, currency, pagination, and unsupported asset coverage, with
  sanitized fixtures and source references. A listed quote capability is not
  proof that every position can be priced.
- [ ] Record supported order kinds and instrument classes from observed schemas
  or broker documentation; they are not inferred by the matrix. Test unsupported
  requests and malformed or incomplete replies fail closed.
- [ ] For options, record write-side tool argument names and types separately
  from read-side contract shapes. Keep unsupported shapes gated off; verify
  supported shapes through the existing mandate caps against priced notional
  (premium times multiplier), one audit event per decision, and red-first
  live-safety tests. Premium notional is not maximum loss or exercise exposure;
  validate those limits separately where the instrument requires them.
- [ ] Test live risk-increasing actions through the shared mandate gate,
  including account selection, limits, kill switch, and audit. Verify cancel,
  flatten, position management, and copy paths separately where implemented;
  placement coverage alone does not establish their coverage.
- [ ] Separate offline contract tests from authorized sandbox/live verification.
  State exactly which paths were exercised, when, and which remain unverified.
  Never commit credentials, account records, or unsanitized broker responses.
- [ ] Regenerate the README from the repository root and run the CI drift guard:
  ```bash
  PYTHONPATH=agent python -m src.trading.capability_matrix
  pytest agent/tests/test_capability_matrix.py -q
  ```
  Include the generated profile rows with the implementation and link the
  verification evidence from its issue.

### Public-source health lane

The **Public loader health** workflow runs weekly (Monday 04:17 UTC) and can
be dispatched manually. It is separate from offline PR tests. To reproduce:

```bash
python3.11 -m venv /tmp/vibe-loader-health-venv
/tmp/vibe-loader-health-venv/bin/python -m pip install -r tools/requirements-loader-health.txt
cd agent
/tmp/vibe-loader-health-venv/bin/python -m backtest.loader_health --output /tmp/loader-health.json
```

Use the isolated environment to keep optional SDK pins separate from the
application's dependency range. The canary imports the checkout's loader code
directly, without installing the full application dependency set.

Each active unauthenticated network loader has a liquid canary symbol. The
canary catalog records why it excludes local sources. Adding a public loader requires updating the
canary catalog, enforced by the offline test suite. Probes bypass the loader
cache and run with a temporary home and no inherited credentials. Each source
has a 120-second total subprocess deadline, including two attempts, and the
workflow has its own job deadline. Each canary probes one host once: `akshare` is
probed on Chinese futures (its Sina path, where it is the only network
source), because its A-share path is the Eastmoney host `eastmoney` already
probes and that host rate-limits a runner IP after one request. Reports contain only source identifiers and
validation metadata, never returned bars, raw exceptions, or account settings.

Missing dependencies, unavailable endpoints, connection failures, malformed
OHLCV, and bars older than 14 days fail the health lane; none become passing
skips. The one exception is a venue that refuses the runner's region: a
loader warning carrying both HTTP 451 and "restricted location" (Binance and
the ccxt probe, which reaches Binance, from GitHub's US runners) reports
`region_blocked` with that evidence and does not fail the lane. Any other
failure from the same source still does. A failed lane is an investigation
signal, not proof the provider itself is broken: holidays and upstream changes
need checking.
The 14-day window is a coarse freshness alarm, not a market-calendar guarantee.
Reports are retained for 30 days. No authenticated source or broker order path
is exercised.


### Grounding checks

`agent/src/agent/grounding/registry.py` declares each check's stable name,
issue codes, severity and execution phase. The gate walks identity, answer,
declaration, per-figure role and price-provenance checks in their original
order. All production checks currently block; `warn` and `log` findings are
recorded without changing the verdict. Severity is separate from the repair,
recovery and redaction decisions in `release.py`.

Add a predicate and registration, then a passing/failing answer pair in
`tests/test_grounding_registry.py`. The pair catalog is checked against the
runtime registry. Use sparse evidence fixtures. Validation artifacts retain
`fired_checks` and `check_findings` (name, severity, findings) from actual
predicate execution; shared issue codes do not imply that other roles fired.
Run the grounding suites before changing a predicate or its ordering.


### Agent loop boundaries

The session service, CLI, and child-agent tool construct `src.agent.runtime.AgentRuntime`.
It binds the callbacks used by `kernel/loop.py` and owns the run's setup and cleanup.
The product layer prepares authorized tool calls, tracks instrument identity and replay,
and redacts results before delivery. `kernel/tool_runner.py` runs bound calls, groups
adjacent reads and collects results in submission order. Each response's stream buffers
belong to `agent/loop_streaming.py`.

When moving a policy, update its callers and patch its defining module in tests.
Exercise loop, stream, cancellation, compaction and grounding behavior through the
same entry points used by the application.

## Connection-specific gateways and quote times

For a local IBKR or Futu connection, the connection center's Host and Port fields
are saved before Test runs. The saved address applies only to that connection's
checks and portfolio reads; existing broker configuration remains the fallback.
The CLI supports the same persisted address, for example:

```bash
vibe-trading connector setup ibkr-paper-local --connection-id my-gateway --host 127.0.0.1 --port 4002 --skip-check
```

Supply both `--host` and `--port`. Existing agent read tools select the saved
endpoint with `connection_id`. This does not enable order placement or change
the broker's paper/live account checks.

Robinhood portfolio quotes must match the requested symbol. For active,
previously traded instruments, the mapper selects the more recent timestamped
regular-hours or extended-hours trade and reports its as-of time. It does not
label an old print as live. Untraded or inactive instruments remain unpriced;
an invalid quote or mismatched settled-close symbol is surfaced as a pricing
error. Schema-based adapter tests do not replace authenticated broker validation.
