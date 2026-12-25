# Research workflows and examples

See [Research revisions and strategy evidence](research-2026-12-26.md) for filing, forecast, factor and Paper workflows with runnable offline examples.

## ⚡ Quick Example

```bash
# After CLI installation and provider setup
# Natural-language research
vibe-trading run -p "Backtest a BTC-USDT 20/50 moving-average strategy for 2024, summarize return and drawdown, then export the report"

# Bench a pre-built alpha zoo (one line)
vibe-trading alpha bench --zoo gtja191 --universe csi300 --period 2018-2025 --top 20
```

For a trade journal, [attach the broker export or pass its uploaded path](#upload--analyze-documents).

## 🧪 Research Workflow

Most runs follow the same evidence path: route the request, load the right market context, execute tools, validate outputs, and keep the artifacts inspectable.

The agent stops with a visible recovery request after eight consecutive tool-call
iterations without a new successful observation. Repeating the same read result
or a failed call does not reset this budget. An identical call is refused from
its SECOND failure onward — one retry after a transient failure (a rate limit, a
network blip, a tool timeout) still runs — until a successful state-changing tool
executes or a new run starts; changed arguments can always execute. The recovery
asks for an artifact path or permission to rerun the missing research step, and
the run remains failed even if older metrics exist. This guard is separate from
the wall-clock activity watchdog.

| Layer | What happens |
|-------|--------------|
| **Plan** | Selects the relevant finance skills, tools, data sources, and a Desk (formerly swarm) preset when useful. |
| **Ground** | Pulls A-shares, HK/US/Canada/UK equities, crypto, futures, forex, documents, or web context through the available loaders. |
| **Execute** | Generates testable strategy code, runs tools, and uses the matching backtest engine or analysis workflow. |
| **Validate** | Adds metrics, benchmark comparison, Monte Carlo, Bootstrap, Walk-Forward, run cards, and warnings where applicable. |
| **Deliver** | Returns reports, artifacts, tool traces, and exports for TradingView, TDX, MetaTrader 5, MCP clients, or later sessions. |

### Research projects

**Since the 2026-12 release (#2518).** A research project collects the work on one research question across sessions:

- **ideas**: hypotheses, strategies and factors. A hypothesis carries its thesis, universe, signal definition and a `stage` (exploring, testing, validated, rejected, monitoring). A strategy or factor also carries its definition, governance fields, bench history, decay history, per-regime evidence and a `lifecycle` (created, benching, active, monitoring, decayed, disabled);
- **notes**: dated write-ups with immutable revisions (below). Structured `financial-facts/v1` documents are notes too;
- **links**: from ideas and notes to the runs, memory theses, goals and parent ideas they rest on.

Projects replace the hypothesis registry, the strategy store (SDM), strategy discovery and research artifacts, and their data lives in files under `~/.vibe-trading/projects/`. The first start after an upgrade imports the old hypotheses, SDM strategies and factors, regime evidence and research artifacts into a project named "Imported", with revision numbers and hashes unchanged. The old stores are left in place and no longer written.

**Projects page.** `/projects` in the Web UI lists projects with their idea, note and run counts. A project shows its question, ideas with stage, lifecycle and evidence, notes with their revisions (compare any two and export JSON or Markdown) and linked runs; Run Detail shows the projects that reference a run. Research Lab keeps its own page, and a finished study of a linked run is linked to the same projects.

#### Follow an experiment through Paper

Create a project with a question and add a hypothesis or strategy. Attach it to a
research session and record the dataset, dates and limitations in a note. A
backtest whose configuration names the strategy's `idea_id` records its bench.
In Reports, Run Detail or a completed Lab study, choose **Link to project** and
optionally select an idea. An already completed study can be linked later.

The evidence picker also offers **New project** and opens its creation form
when no active project exists. Enter a name and optional question, choose
**Create project**, check the selected destination and choose **Save**. If filing
fails, retry Save on that project. Creating it alone shares no evidence.

Open **Research evidence** in Projects to inspect the report, rerun an experiment
on its saved inputs or open Paper setup. Run Detail carries the selected report
digest into chart, strategy, factor, attribution and position-sector reads.
Backtest reads also recheck files listed in the run card. If any source changes,
reopen the project and review it before continuing. Paper checks the strategy,
report and manifest again after its trial and data lookup, before saving a new
account or strategy binding.

In Paper trading, **Link to project** preselects the original active project and
hypothesis when they still match. Confirm the destination and save. The review
shortcut then opens scheduling without enabling a job. An existing account can
be linked when it is visible, its source report already belongs to the project
and its frozen strategy agrees with the local run and manifest. Older reports
without the required strategy manifest need a fresh backtest.

Paper links identify both the attachment's `binding_id` and strategy digest.
Reattaching identical code creates a different binding and invalidates the old
link. Project progress counts only confirmed exchange closes with a decision
from that binding and version, excluding provisional and hindsight valuations.
The last eligible date appears alongside the count. A changed report, hidden
account or mismatched binding makes its evidence unavailable. A project link
does not validate a strategy or grant trading authority.

```bash
vibe-trading project link <idea-id> --run-id <run-id>
vibe-trading project link <idea-id> --study-id <lab-job-id> --report-sha256 <report-digest>
vibe-trading project link <idea-id> --paper-account-id <account-id> --binding-id <binding-id> --strategy-version <sha256>
vibe-trading project show <project-id>
```

For Paper linkage through the CLI, Agent or API, read
`GET /api/paper-accounts/{account_id}` and find the `versions` row for the current
`binding_id`. Send that ID and its `sha256` as `binding_id` and `version` with
`paper_account_id`. Omitting both chooses the current attachment at save time.
The Web picker pins the attachment you viewed.

The app Agent uses `project_write(action="link", id=..., runs=[...])`. Each item
names one `run_id`, `study_id` or `paper_account_id`. Include the observed
`report_sha256` for a run or study to reject a replacement before linking. The
CLI accepts `--report-sha256` with one run or study. Send the same `id` and `runs`
to `POST /api/projects/links`. Read the `research` list through
`project(action="get", id=...)` or `GET /api/projects/{project_id}`. The MCP
project writer remains limited to adaptation and evidence refresh.

#### File and recheck inbox investigations

In the task inbox, expand a completed Agent investigation and choose **Link to
project**. Select the project and optional idea, review the text and save. The
user-owned note starts unverified. Project Agents can read its question and
conclusion, which may discuss holdings. Evidence records its ticket, dates,
model, tool names, trigger and backtest variants. Raw transcripts, steering
messages, account identifiers from event keys and the separate portfolio weight
breakdown are omitted by default. The note survives a paused subscription.

For a local portfolio investigation that has a shared breakdown, optionally
select **Save the four weight contributions**. Changing the destination clears
that choice. The server checks both snapshot fingerprints and reproduces the
figures under the active rule and current account selection. If this fails, or
an older investigation has no fingerprint, file the standard findings without
the breakdown. Adding contributions does not alter an earlier note.

The CLI accepts
`vibe-trading project link <project-or-idea-id> --investigation-id <ticket-id>`.
Use `--include-weight-effects` to share the checked contributions, or add
`"include_weight_effects":true` to the API item. The server accepts no supplied
amounts. Saved `weight_effects` contains percentage-point contributions named
`price`, `fx`, `inventory` and `denominator`. `weight_reconciliation` compares
their sum with the observed change within 0.000001 percentage points and lists
the largest contributors by absolute value. These values remain readable by
project Agents and exports after the rule is paused. A match checks arithmetic
and cannot establish the model's explanation of the cause.

An API link can pin the receipt shown by `GET /api/inbox`.

```json
{"id":"<project-or-idea-id>","runs":[{"investigation_id":"<ticket-id>","receipt_sha256":"<digest>"}]}
```

Send this body to `POST /api/projects/links`. The CLI reads the current completed
receipt. Filing an investigation requires an owner action. Backtest variants
with recorded report hashes are verified and linked to the note. Restore an
original changed report before filing. Older variants without a hash lack this
comparison baseline.

Each new completed inbox result has a SHA-256 receipt covering its ticket,
request, subscription, event and result. A changed result becomes unavailable
for follow-ups, local signals and project filing. Restore the original record
or start a fresh investigation. Older results retain their existing checks.
These digests detect inconsistent records and cannot authenticate a database
rewritten together with its digests.

The returned project link opens the exact filed revision, including when a
repeated save finds an earlier copy. **Open latest revision** selects later
edits. **Investigation note** in version history opens a particular revision
read-only. `linked[0].project_revision` works with the exact read and export
commands below. A missing or changed revision fails the lookup.

Opening a filed investigation rechecks each source independently. The same
`investigation_check` is returned by `vibe-trading project show <note-id>`,
`GET /api/projects/notes/<note-id>` and `project(action="get", id="<note-id>")`.

| Check | Recorded scope |
| --- | --- |
| `receipt` | Original completed task inputs, result and trigger. |
| `note_text` | Selected question and conclusion against the original text, after a matching receipt. An owner correction may change this while the receipt still matches. |
| `details` and `changed_fields` | Filed symbol, dates, model, tools, parent investigation, event, weight change and variants. Diagnostics name differing fields without copying private original values. |
| `market_files` | Saved JSON and CSV bytes from successful daily market-data and technical-indicator calls. Missing or redirected files are unavailable. Older receipts can have no baseline. |
| `prior_receipts` | Follow-up ancestors, their saved excerpt, daily market files and successful backtest reports, files and parameter variants. |
| `snapshots` | Opening and closing portfolio observations against the receipt, including when separate contributions remain private. |
| `reports` | Each pinned backtest's project link, report and manifest files. A legacy report without a manifest checks only its report bytes. |

A portfolio follow-up must retain the same subscription and observation through
its ancestor chain. A broken chain can still allow filing standard findings,
but prevents sharing the four contributions and starting a new follow-up.
Restore the original records or begin from a new observation.

For portfolio weight signals, compare the model's prose with
`weight_change.observed_weight_change_percentage_points` and
`weight_change.equivalent_basis_points`. The latter is a decimal string. A
paused rule, missing snapshot or incompatible account configuration can make
the snapshot check unavailable even with an intact receipt. These reads fetch
no private account data or model response. They do not save a revision, update
exports or mark a conclusion verified. Inspect the current evidence separately.

#### Check strategy definitions and linked reports

A backtest that resolves a declared project strategy or factor records its
definition digest as `launch_sha256`. Before writing the bench measurement,
Projects verifies the manifest against the launch configuration, strategy
source and one metrics row with a positive whole trade count. It links the
report first. An unavailable, replaced or unlinkable report stays out of decay
history. Use a fresh run directory and retain earlier results.

Each verified run directory retains its launch definition and report digest,
including when a duplicate metric adds no new decay observation. Refreshing it
checks that version. Relinking the same run to its idea restores the launch
comparison. A definition changed before write leaves the report intact and
returns a failed `bench_record`. Renaming an idea or advancing its stage does
not change its definition.

Inspect `launch_matches` on the run, bench history or scheduled review. Lab and
Paper inherit that comparison only for an unambiguous matching idea, run and
report. A Lab study must have captured the source-card digest in its original
inputs. Linking to another idea or adding a digest afterward cannot establish
the launch version. Definition mismatches are excluded from automatic evidence
refresh and decay checks. Older unversioned records keep their previous
behavior. This compares the declared idea and cannot certify that strategy
code implements the thesis.

Decay history records each scan's definition. `definition_matches` is true for
the current definition, false for another and null for an unversioned scan.
Only matching scans count toward consecutive warnings or recovery. Editing a
definition does not itself change lifecycle. Each definition can record the
same bench metrics once, even across copied run directories. Unversioned
measurements still block duplicates across versions.

Refreshed regime evidence also records the current definition. A linked run
with a conflicting launch is refused. An unlinked run's stamp identifies only
the definition at refresh. After editing an idea, old rows with
`definition_matches: false` no longer support recommendations or adaptations,
including with `include_stale`. Rerun and refresh. Legacy unversioned rows retain
their original eligibility.

#### Schedule and reopen a project review

**Schedule review** opens an editable question asking the Agent to check linked
backtests, Lab studies and confirmed Paper closes against the hypothesis and
previous review. Edit the prompt and cadence before saving. Delivery defaults
to local only. Include `project_id` in
`scheduled_research(action="propose_create", draft=...)` to preview the target.
A pinned session cannot propose another project. Confirmation rechecks that it
exists and never infers a target from the current chat. See the
[CLI preview and confirmation rules](cli-and-api.md).

Each completed briefing for a continuously attached job becomes an unverified
revision of the same note. Old citations do not carry forward. The scheduler
captures the text, evidence checks and UTC data-as-of date when it first sees
the completed reply, before any delayed filing. `briefing_observed_at` records
that time in epoch milliseconds. A failed channel send does not discard local
filing. Changing or removing the target leaves an old pending reply unfiled in
the new project. Older queued sessions without a recorded project binding also
stay unfiled.

In **Reports → Filed review → Full Report** or **Automations → Run history →
Filed review**, open the exact original revision. The report catalog includes
scheduled revisions of active projects. Other notes and archived projects stay
in Projects. **Open latest revision** selects the current series for editing.
History links retain the original project when a job moves, and the note's
revision list remains available after a run leaves the short automation history.

```sh
vibe-trading reports --source review
# Use the ID and version returned together by that catalog.
vibe-trading reports --source review --id "$ID" --version "$VERSION" --part markdown --output review.md
```

`GET /api/reports?source=review` returns the same catalog. The Agent uses
`scheduled_research(action="reports", report_source="review")` and passes the
returned `next_offset` as `report_offset` for older pages. Catalog Markdown
exports contain the selected body. Use Projects for evidence and version
history. On HTTP 409, refresh the catalog and inspect the original project.

SQLite run history records `filed_project_id` and `project_revision`. The API
returns up to ten runs and CLI/Agent automation status up to five. Copy the
complete reference, including the digest after `@`, to reopen or export it.

```text
vibe-trading project show <project_revision>
GET /api/projects/notes/<project_revision>
project(action="get", id="<project_revision>")
```

```sh
vibe-trading project export "$ref" --format json > review.json
vibe-trading project export "$ref" --format markdown > review.md
```

The Agent accepts `project(action="export", id=ref, format="json")` and HTTP
uses `GET /api/projects/notes/{ref}/export?format=json`. An exact reference
exports one revision with its project links and full `project_revision`. It
cannot be combined with a range. The result includes content, filename, media
type and SHA-256. A plain note ID selects the latest version for reading and
the series for export. Missing or altered pinned content is never replaced by
a newer version.

If a later revision is damaged, open the original filing. An intact selected
revision remains readable with `revision_history_incomplete` and can be exported
alone. Comparing revisions, exporting a series or adding a revision requires
one project, consecutive files, predecessor identities and intact content and
provenance hashes. Duplicate JSON keys or repeated metadata make evidence
ambiguous. Restore the original files before using those operations. An
interrupted search-index rebuild retries from files on the next indexed search.

Open **Project links at filing** to compare the pinned evidence with fresh
local checks. The note preserves report digests, verified file counts, Lab
request and replay fingerprints, and Paper version and confirmed-close counts.
Paper review links open the source backtest and contain no account ID or
balance. Older links may lack a baseline. An older Paper link can inherit a
unique report pin already present when it was linked, provided its files and
binding still agree. Later availability cannot establish earlier access.

`note.review_links` is the filed snapshot. `review_checks`, keyed by edge ID,
is the current check. Reopening refreshes those checks without running a job,
settling Paper or changing the note. Exports preserve the filed snapshot.

| Status | Meaning |
| --- | --- |
| `matches` | Pinned evidence still agrees within its recorded scope. |
| `extended` | Original Paper history agrees and `new_confirmed_sessions` followed it. |
| `changed` | Identity or previously recorded history differs. |
| `unavailable` | Original links or files cannot be verified. |
| `no_baseline` | Comparable evidence was absent at filing. |
| `invalid_revision` | The selected revision failed its integrity checks. |

New Lab filings pin `request_sha256`. Factor audits also pin `audit_sha256`
and `audit_files`. Replays pin `replay_sha256` and available `replay_files`.
Projects compares current inputs, definitions and saved files against those
fingerprints. Replaced symlinks are unavailable. Restore files at their recorded
locations to check them again. Older filings retain their original scope.

Reviews linked directly to an idea save its ID, title, stage and
`idea_definition_sha256`, covering thesis, universe, instruments, signals,
sources, invalidation conditions and strategy rules. The link copies no thesis
or code. Inspect `review_checks[edge_id].idea_status` separately from report
status, and `current_stage` for a stage change. **Open current idea** shows the
current definition. A matching report can accompany a changed hypothesis.
Project-level links and titles do not infer an idea or establish its launch
version.

A review also captures the exact revision of each latest owner-filed
investigation in the project and its local check outcomes. Open that link to
inspect the original question, receipt, snapshots and reports. It copies no
account amounts, ticket ID or investigation text into the link. The briefing
itself may still discuss them. `investigation_revision` opens the pinned source.
In `review_checks`, `status` compares against filing and `current_status`
describes that investigation today. A failed baseline cannot be established
retroactively. A paused portfolio rule or incompatible configuration can make
snapshots unavailable while receipts remain intact.

#### Check Paper evidence and performance

Paper pins the run reference and report card when attaching a strategy, even
when `report_sha256` is omitted. Pass the digest you viewed to reject a
replacement before attachment. A later report cannot supply missing attachment
evidence. Settlement continues from the frozen strategy if report files go
offline. Older receipts retain their previous checks.

New bindings also fingerprint currency, interval, isolation level, rules and
fees, instrument metadata and applicable Hong Kong board lots. Settlement
checks these and each decision's fee settings before booking fills. An altered
execution fingerprint pauses settlement and makes project evidence unavailable.
The active binding must resolve to one version, with the recorded execution
mode implied by source and configuration. Decisions must reference that version.

Links pin the attachment event, timestamp, strategy version and original report
through `attachment_sha256`. Relinking cannot overwrite that fingerprint.
Reviewing **Paper strategy attachment** compares the event without copying it
into the note. Key order and JSON spacing do not affect this digest. Relinking
compatible legacy bindings establishes a baseline for future reviews only.

Project performance starts at the first eligible confirmed close after
attachment and ends at the last. It excludes the initial funding-to-first-close
move and requires two closes. If an expected first target is missing after
settlement, the calculation flags that date rather than shifting its start.
Future targets do not count as missing valuations. Transfers adjust their own
session's opening capital.

`performance_start`, `paper_return` and `paper_drawdown` expose the result. Return
and drawdown are decimal fraction strings, with `"0.05"` representing 5%.
After a full withdrawal or reinvestment following total loss, `paper_periods`
replaces full-window figures with funded periods and separate unfunded days.
Each funded entry's `twr` and `max_drawdown` are numeric fractions. Transfer
corrections can change the current calculation. Use the exact filed revision
to read the original figures.

Missing, unsettled, excluded or unreconciled closes, negative opening capital
and nonzero closing value without capital withhold performance.
`performance_gap` and `performance_gap_date` identify the issue. Counts and
fingerprints remain available. A basket for another binding excludes that
session, even when both bindings have receipts or identical code.

The following fingerprints retain dated local evidence without exposing raw
targets, fills, holdings, account amounts or identifiers in a review link.

| Field or schema | Recorded scope |
| --- | --- |
| `confirmed_sha256` | Confirmed sessions, strategy targets and versions, calculation time, fee settings, balances, FX, benchmark close and isolation level for the selected binding and currency. |
| `paper-closes-v2` and later | Closing holdings and fills. `holding_sessions` includes explicit empty records. `recorded_fills` counts partial executions separately and excludes hindsight entries. |
| `paper-closes-v3` and later | Orders dated by ledger session, including unfilled and rejected orders. `recorded_orders` counts an order once even with multiple fills. |
| `paper-closes-v4` | Corporate postings for splits, dividends, fractional cash and delistings on confirmed exchange dates. `recorded_corporate_events` counts postings, independently of later feed revisions. |
| `transfers_sha256` and `transfer_details_sha256` | Applied net transfers and separate cash/security instructions and posting events. A same-value replacement can change the transfer check. |
| `baskets_sha256` | Basket receipt version and opening timestamp, including absence. `recorded_baskets` counts receipts even with no fill. A skipped rebalance needs no receipt. |

New filings use v4. Earlier schemas keep their original scope, and the first
new-schema filing establishes a baseline. Holdings checks reconcile saved
quantities, prices, currencies and conversions to invested value. A conflict
withholds performance. Decision checks enforce the bound interface and universe,
long-only weights, order quantities and unique personal rankings with usable
prices. Duplicate JSON fields in decisions, holdings, FX or in-kind transfers
also invalidate attribution. A decision error can leave the independent account
balance visible. Settlement stops when a prepared decision changes.

`basket_version_gap` identifies the first confirmed date whose receipt uses a
different strategy. Invalid opening timestamps or strategy orders without an
original receipt also block performance and settlement. Original order IDs
determine their session even after rescheduling. Check the binding, target and
receipt before resuming. Filed evidence remains intact.

`review_checks[edge_id].changed_sections` names current differences since filing.
The archived link's comma-separated `changed_sections` compares that filing
with its previous review. Groups include `sessions`, `targets`, `nav`,
`holdings`, `orders`, `fills`, `corporate`, `transfers` and `baskets`. Transfer
instructions and postings appear together under transfers. Changes beyond the
original interval do not count as corrections. A changed order can affect both
orders and its linked fills. A fingerprint verifies stored history and cannot
establish that prices or fills were accurate.

For the same binding, strategy and report, `compared_revision` and
`compared_identity` name the original baseline. When its history remains a
prefix of current history, `new_confirmed_sessions` counts extra closes,
including zero. Missing, backfilled or changed earlier closes can instead set
`confirmed_history_changed`. Other schemas, bindings or missing baselines omit
the comparison. Projects selects the recorded baseline when its links agree.

In **Revision comparison**, select two review revisions to compare their filed
Paper evidence. Ordinary drafts have no snapshot and do not imply tracking
stopped. The CLI and API select previous-to-latest by default.

```text
vibe-trading project compare <note-id> --from-revision 2 --to-revision 3 --format markdown
GET /api/projects/notes/<note-id>/compare?from_revision=2&to_revision=3
project(action="compare", id="<note-id>", from_revision=2, to_revision=3)
```

Keep both `identity_hash` values to reproduce the selection. CLI options
`--from-identity` and `--to-identity`, or API/Agent `from_identity` and
`to_identity`, reject replaced revisions. Projects includes them automatically.
`paper_comparison` pairs identical project edges. Only a later review that
recorded the earlier revision's prefix check can report added closes. Reversed
pairs and skipped baselines show `no_baseline`. A changed prefix shows `changed`.
These comparisons read archived records and do not recheck the current ledger.

#### Recover a delayed project filing

If attachment fails at dispatch, research may run without a project. Automations
shows a warning and history records `project_attachment_failed: true`. There
is no note to retry for that run. Fix the project before the next firing.

For an attached completed run, inspect filing status below the project link and
in **Run history**. `GET /scheduled-runs`, `vibe-trading automation status
<job_id>` and `scheduled_research(action="get_job", job_id=...)` return the same
`run_history` fields.

| `project_filing` | Meaning |
| --- | --- |
| `pending` | Local writing is outstanding. `filing_retry_at`, when present, gives the earliest retry in epoch milliseconds. |
| `filed` | The note was saved or its original revision recovered after restart. |
| `failed` | Filing exhausted its attempt limit. Read the original session to recover the briefing. |
| `cancelled` | The target changed before filing. That reply will not be filed in the new project. |

SQLite filings count local `filing_attempts` and recheck the original reply's
digest. Retries run no model and do not resend an already delivered briefing.
Pending filing holds the next scheduled run until success or exhaustion.
Pausing the job suspends retries. The scheduler must run for them to proceed.

The default limit is three attempts with exponential delay starting at one
minute. `VIBE_TRADING_SCHEDULER_MAX_CONSECUTIVE_FAILURES`,
`VIBE_TRADING_SCHEDULER_RETRY_BASE_DELAY_MS` and
`VIBE_TRADING_SCHEDULER_RETRY_MAX_DELAY_MS` configure these retries too.

The scheduler retains its last successful revision even after it leaves short
history, so another job or manual edit cannot move that baseline. Older jobs
recover it from matching history where possible, or retain their earlier latest
review behavior. A missing, moved or damaged original note waits for recovery.
Restore its folder and revisions in the same project before the retry limit.
The scheduler never creates a substitute or reuses a missing revision number.
Changing the target starts a separate series.

If a restart lost the filing receipt after saving the note, recovery can find
the original revision without the session. It checks project, session, UTC
date, saved text and frozen links. Later replies or edits cannot replace that
revision. Recovery sends nothing to a channel and cannot add evidence absent
when the briefing completed. Older records without filing metadata have unknown
filing status.

**Sessions.** A chat session works on at most one project at a time.

- In the Web chat and the interactive CLI, the first research save attaches the session to the project it went to, and the chat shows "saved to project X". Asking questions or running a plain backtest attaches nothing.
- Other sessions (one-shot `vibe-trading run`, `--continue`, API clients, IM channels, the Python SDK) attach only when asked to.
- You can attach or detach the session yourself from the Web chat, with `vibe-trading project attach|detach`, or with `--project` on `vibe-trading run`, `--continue` and `--session-chat`. Your attach is *pinned*: the agent cannot save into another project, create a new one, or detach until you do. A scheduled-research job with a project target runs each fire attached and pinned to it, and saves each briefing as a new revision of the job's note.
- In an IM group chat the session is shared, so an attached project applies to everyone in the chat.
- A run is linked to a project only when its `config.json` carries an `idea_id` (the backtest then records a bench for that idea), when a save or link names it (the agent may link only runs its own session produced), or when it is a Research Lab study of a linked run. The agent treats saved records as earlier work, not as evidence for the current answer, and never recommends a stored strategy whose regime evidence is missing or insufficient (the `research-projects` skill).

**Agent tools.** `project` reads (search, get, compare, export, decay_check) and `project_write` writes (save, link, attach, detach, adapt, refresh_evidence, enable, disable, scan). Child agents and Desk steps get only `project`.

**CLI.** `vibe-trading project list | show | compare | export | search | create | archive | note | link | refresh | adapt | scan | enable | disable | attach | detach`; run `vibe-trading project --help` for the arguments. A CLI write is yours: the agent can read it but not overwrite it.

**REST and MCP.** See [the API reference](cli-and-api.md#research-projects) and [the MCP tools](mcp.md).

#### Notes

A note keeps immutable revisions with their subject, universe, data-as-of date, evidence references, verification status, and optional idea, goal, session or run links. Repeating identical content and provenance returns the existing revision; changed evidence or a new data-as-of date appends a linked revision instead of overwriting the old conclusion. Historical content is never presented as newly revalidated.

The agent saves a note with `project_write` action `save` and `target: "note"` (a `financial-facts/v1` document goes in `facts` and is validated). It reads notes with `project`: `search` (`target: "notes"`), `get` (a note with its revision list), `compare` (any two revisions, in either direction) and `export`.

The comparison returns a unified content diff of at most 400 lines, explicit LF/CRLF styles when line endings change, evidence additions, removals and pure reorderings without assuming evidence IDs, and changed provenance fields. Comparison is read-only: it neither modifies the revisions nor revalidates their research.

A series export includes every revision in chronological order, or a from/to range of them, with evidence, verification state and lineage links. JSON and Markdown are deterministic for the same stored series: no export timestamp is inserted, and every export carries a filename, media type, exact content and its SHA-256 digest. Export does not revalidate historical claims or alter their verification status. In Markdown exports each original revision is shown verbatim in a fenced block, so HTML, unfinished fences and headings inside saved research cannot hide the generated sections. JSON keeps the original content unchanged.

A comparison can be exported too (`compare` with a `format`): JSON contains the same comparison object; Markdown includes both revision identities, content hashes and line counts, the unified diff, evidence changes and metadata changes. If the diff exceeds 400 generated lines the report says so and keeps the full-content hashes and line counts; use a series export when the complete text is required.


## 💡 Examples

### Strategy & Backtesting

**Personal strategies** live under Paper trading → Personal strategies. Import
a complete journal with opening cash and dated external flows. Check the learned
entries and the assumed exits and sizing. Choose historical replay, original or
cross-market backtesting, a new ordinary simulation, or a forward shadow account
from the latest reconciled source. A shadow account follows its frozen strategy
independently. Compare only shared closes after activation. See the
[CLI examples and data requirements](../agent/src/paper/README.md).

**Daily paper trading** is available in the Web sidebar (`/paper-trading`),
`vibe-trading paper`, and the authenticated `/api/paper-accounts` API. Ask the agent to set up an account with starting cash and optional holdings.
With automatic settlement enabled, completed daily bars update the ledger
without model calls. Check fills, rejections and NAV history in the dashboard. Strategy history stops before the
execution date, and each day receives the ledger after preceding fills. The
agent/MCP tool `paper_trade` supports new accounts from external opening cash and positions, unsaved simulations and reconciliation.

**Five-minute A-share simulation.** Saved CNY accounts can use `interval="5m"` to match orders chronologically after the session closes. Strategy signals and NAV remain daily. With `action="simulate"`, each five-minute replay covers one
completed session and matches bar by bar against its 48 continuous five-minute
bars. The 09:30 label is the opening
call-auction print, single-priced on 4 of 5 probed days, and is excluded by
policy; labels in 09:15-09:25 or from 14:57 up to but not including 15:00 are
auction-window anomalies, and 15:00 is a continuous bar. The 5m leg uses Tushare
`stk_mins`, separate from the daily chain, which serves daily bars only. It
accepts one order symbol per step: the measured provider budget is 1
call/minute, 1 call/hour and 2 calls/day, and a refused call still consumes the
daily budget. Its default `volume_share` model shares available bar volume
across orders in submission order and permits partial fills, each with its
own commission. Explicit `all_or_none` requires a complete fill within one
bar's remaining volume. `path_model` selects `bar_median` or `bar_close` for
market orders. Resting limits follow the price rules in the paper guide.
Strategy mode requires a non-empty `UNIVERSE`. `session`,
`path_model` and `fill_model` default to the daily behaviour, so every existing
call is unchanged; `session` is a coherence selector only (`cn_a` requires
`market="cn_a"`) and does not change the day boundary.

Known limits: a mid-range zero-calendar (HK/US) weekday with no bar for any
symbol is inferred closed (`market_closed_inferred` with a warning) with no NAV
row, its orders reject `suspended` and positions carry the last available close
forward; an all-market zero bar on the target day is `PAPER_DATA_NOT_READY`
(retryable), and
a saved account advance reports `committed: false` instead of moving the
watermark. The provider's bar count is authoritative: a partial session still
fills with its `N/48` coverage warning. Payload faults fail closed: off-grid
labels (for example a 1m payload served as 5m) and all-NaN continuous bars are
`PAPER_DATA_NOT_READY`, while a zero-volume session is a halt. A 5m step with no
orders issues no `stk_mins` request and follows the 1d valuation contract: it
needs the target daily bar and values from that day's closes. Saved five-minute
accounts use the same CLI, API and Agent account surfaces as daily accounts,
with daily signals and NAV.

Execution uses raw prices (Tencent raw for A-shares/HK, raw-capable US providers;
Tushare `stk_mins` for the A-share 5m leg). A-shares require a complete ClickHouse
calendar. Unavailable data/calendar and
unverified split-like events fail visibly without committing a saved ledger;
price/volume ratios never authorize multiplying a position. Saved accounts
book supported dated splits and gross dividends from observed terms. One-off
simulations retain their fail-closed corporate-action checks. See the
[paper-trading guide](../agent/src/paper/README.md) for CLI/API examples and model limits.

Daily-engine backtests report engine-specific unused settings in the run-card
warnings. For example, crypto reads `maker_rate` and `taker_rate`, so supplying
the A-share `commission_rate` setting warns instead of silently implying that
it configured crypto fees. Shared runner/loader settings and keys read by a
composite engine's selected sub-engines remain accepted. This conservative
source-reader check does not trace conditional branches inside an engine and
does not change options-engine configuration handling.

Average holding period includes completed same-bar trades (zero bars). The
existing `avg_holding_days` compatibility key reports the engine's holding-bar
measure; it is not a conversion to calendar days.

Standalone revalidation (`python -m backtest.validation <run_dir>`) runs all
three validation tools using saved `config.json` validation parameters; missing
parameters use the existing defaults. This includes simulation counts, seeds,
bootstrap confidence, and walk-forward window count.

New BaseEngine `artifacts/trades.csv` files include an `event` column:
`entry` marks an opening row and `exit` marks a completed trade, including
zero-PnL exits. Validation and research-project evidence readers use this marker.
Files without it retain legacy loading; their zero-PnL exits remain ambiguous.
The separate options-engine trade format is unchanged. Validation also recovers entry dates from
matching adjacent `entry`/`exit` rows, so walk-forward trade counts and win rates
retain entry-window attribution after reload. Unmarked or unmatched rows keep
the legacy timestamp fallback.

```bash
# Moving average crossover on US equities
vibe-trading run -p "Backtest a 20/50-day moving average crossover on AAPL for the past year, show Sharpe ratio and max drawdown"

# RSI mean-reversion on crypto
vibe-trading run -p "Test RSI(14) mean-reversion on BTC-USDT: buy below 30, sell above 70, last 6 months"

# Multi-factor strategy on A-shares
vibe-trading run -p "Backtest a momentum + value + quality multi-factor strategy on CSI 300 constituents over 2 years"

# After backtesting, export to TradingView / TDX / MetaTrader 5
vibe-trading --pine <run_id>
```

For calendar-triggered partial rebalancing, keep the strategy signal dense and
select execution bars in `config.json`:

```json
{
  "position_adjustment": "rebalance",
  "rebalance_mask": "MS"
}
```

Backtest run cards record the provider and model that wrote `config.json` and
`code/signal_engine.py`. Set `model_training_cutoff` in `config.json` to an
ISO date to record the model's cutoff; a window ending earlier is marked as
potentially exposed, and an unset cutoff is treated as unknown and exposed.
For strict factor benchmarks, pass `--training-cutoff YYYY-MM-DD` to
`vibe-trading alpha bench --strict` to place the out-of-sample segment strictly
after the cutoff.

`MS` executes the aligned target on the first observed trading bar of each
month. Weekly/quarterly pandas offset aliases (for example `W-FRI` and `QS`) and
explicit ISO date lists are also accepted. An alias must not be finer than the
aligned bar interval. Period aliases select the first observed bar in each
period; `W-FRI` starts a Friday-anchored week and therefore normally executes
on the following Monday, not on Friday itself. Omit `rebalance_mask` to
preserve the existing every-bar rebalance behavior. A mask is deliberately
incompatible with `position_adjustment="hold"`.

**Bench a pre-built alpha zoo** (one line):
```bash
vibe-trading alpha bench --zoo gtja191 --universe csi300 --period 2018-2025 --top 20
```

For an optional cost replay, choose a single zoo and pass the starting capital
in local currency and the annual borrow rate as a decimal.

```bash
vibe-trading alpha bench --zoo alpha101 --universe sp500 --period 2020-2025 --costs '{"capital":100000,"borrow_rate":0.03}'
```

The Web bench takes the rate as a percentage (3 for 3%). The REST bench and
`alpha_bench` tool accept the same `costs` object as the CLI. The replay selects
the highest-IR factor over the sample, targets 50% long the top fifth and 50%
short the bottom fifth, and trades at the next close. It rebalances daily
regardless of IC horizon. The default participation cap is 10% of trailing
20-day average traded value. Partial fills carry forward. Gross and net
returns use the same achieved weights. Net returns include slippage, linear
impact and short borrow. The final positions are marked to market.
`meta.cost_replay` reports assumptions and capped orders. This is an in-sample
diagnostic even with `--strict`. It leaves the original ranking unchanged.

Bench results also carry `meta.data_availability`, a field-level contract for
the loaded inputs. It records the market adapter, venue, currency, calendar,
observed window, serving source, validation coverage, and an explicit status:
`verified`, `assumed`, `unknown`, or `failed`. Date-only fundamental filings
remain `unknown` when the source does not expose a publication timestamp, even
when the bench applies its protective one-bar lag; consumers must not treat
them as PIT-safe. New markets can register an adapter without changing this
wire shape.

Bench results also carry `meta.research`, the versioned factor-research run
contract (`factor-research.run/v1`). It records the declared research stage,
factor IDs, input lineage, transformations and evaluation settings so a result
can be traced from Alpha Zoo inputs through later research steps. The CLI can
label a run with `--research-stage`, for example:

```bash
vibe-trading alpha bench --zoo gtja191 --universe csi300 --period 2018-2025 \
  --research-stage factor_screening
```

The v1 contract is additive provenance metadata. Its `explore`, `strict` and
`locked` values describe research intent; they do not by themselves reject
unknown data or enforce a locked test set. Those checks remain separate from
the existing availability contract until a future policy layer enables them.

**Browse the catalogue** and inspect a single alpha:
```bash
vibe-trading alpha list --zoo gtja191 --theme reversal --limit 10
vibe-trading alpha show gtja191_171
```

**Compose a multi-factor signal** from the zoo (Python):
```python
from src.skills.multi_factor.zoo_signal_engine import ZooSignalEngine
engine = ZooSignalEngine.from_zoo(["gtja191_171", "gtja191_111", "gtja191_163"])
panel = ...  # your wide OHLCV panel
signal = engine.compute_signal(panel)
```

Correlation market inference recognizes explicit crypto pairs; bare equity tickers such as `ABNB` and `SOL` use the US equity data chain.

### Trade journal fees

Journal PnL includes recorded fees. When one fill closes a position and opens
an opposite position, its fee is split by quantity between the two legs.
Profile win rate and the average-win/average-loss ratio use the resulting net
PnL of FIFO matched portions; those portions are not necessarily whole orders.

Generic journals accept a complete `datetime` column or separate `date` and
`time` columns (case-insensitive). Split columns are combined before sorting
and FIFO matching; Excel date serials and time fractions are supported.
A complete `datetime` column takes precedence when all three are present.
Journal analysis rejects missing or invalid dates in any parsed record,
including dividends, before applying filters. Correct those dates and retry.
Buy/sell records also require finite, positive quantities before any filter is
applied; correct missing or invalid quantities and retry. Cash dividends may
have zero quantity.
Rows with equal timestamps retain their source-file order for FIFO matching.
This preserves the supplied sequence; it does not reconstruct missing fill order.

### Market Research

```bash
# Equity deep-dive
vibe-trading run -p "Research NVDA: earnings trend, analyst consensus, option flow, and key risks for next quarter"

# Macro analysis
vibe-trading run -p "Analyze the current Fed rate path, USD strength, and impact on EM equities and gold"

# Crypto on-chain
vibe-trading run -p "Deep dive BTC on-chain: whale flows, exchange balances, miner activity, and funding rates"
```

<a name="swarm-workflows"></a>

### Desk Workflows

In **Desk**, enter a research question and choose **Build my team**. The
configured model chooses roles, modes, dependencies and report headings. This
saves a new workflow and opens the canvas. You can change the task, drag in
more roles and save another revision before starting research. Each new plan
gets its own ID. Existing workflows and completed reports stay unchanged.

For manual setup, open **Desk → Start from scratch**, enter a workflow ID and choose **Create workflow**.
This creates a saved workflow with a required `goal` input, collection and report
endpoints. Drag a role between stages to run it later, or into a stage to run it
alongside the other roles. You can also add roles with the keyboard and change
their stage in the inspector. Mark the roles needed for a complete report.

In chat, try “Build a team to compare two ETFs. Assess fees and drawdown
in parallel, then have a reviewer check both. Save it for me to edit.”
The agent can call `run_desk(action="roles")` and submit its own proposal
with `action="compose"`. The response includes `editor_url` and `preset_name`.
To research the saved task, call `run_desk` with that preset name and omit
the prompt. By default the lead coordinates the team and delivers the report. Choosing an existing preset directly skips composition.

The CLI command `vibe-trading desk compose "Compare ETF fees and drawdowns"`
and `POST /api/desk/compose` with a `prompt` use the same planner. Automatic
planning normally makes one separately budgeted model request. When only percentage
values change or you repeat the same question, Desk can copy an unedited plan
generated with the same model and role catalog. This skips planning, creates a
new editable ID and uses the new question. All research runs again. Plans with
execution overrides, file handoffs or numbers in the title or headings are
excluded. The API and agent receipt identify the source as `reused_from`.
Providing an explicit `proposal` always uses your graph and skips planning. Only catalog roles and modes are accepted.
For a price comparison, the planner prefers a single analyst who can access
prices. For a contested decision it can add a reviewer. You can change the
seats and dependencies before running the saved workflow.

#### Choosing an author and allowing collaboration

Select **Final report author** on the canvas to give a specialist the final
turn. The host schedules the required research and its prerequisites in waves.
By default, the author contributes a research note, then writes the report using the same
role and model settings. The author receives the team findings, open gaps,
workflow changes and report handoffs. There is no second editorial pass.
A two-sided debate needs a separate author or individually named seats.

An analyst without delivery duties only does research. To have a separate
chair judge the findings without writing an earlier research note, select a
terminal author and check **Author only writes the report**. The proposal uses
`synthesis_only: true` alongside `deliver_by`. The author needs a separate
research contributor, cannot belong to a blind pair, produce research handoffs
or be an upstream dependency. Direct prerequisites become required.
The author can still read the evidence and report files.

For a self-contained task, **Use only the facts in the task** sets
`supplied_only: true`. This disables data retrieval, file tools and external
calculation tools for the whole team. Peer discussion and local arithmetic
checks remain available. Clear the option before adding file or evidence
handoffs. The planner can choose both options. Review them before launching
a saved team on a different task.

On adaptive desks, a specialist can request an independent calculation when
competing estimates fall on opposite sides of a limit. This uses the run’s
existing research budget. The host evaluates arithmetic expressions in visible
analyst notes and passes the results to the next reader. A successful check
confirms the arithmetic only. The analyst still needs to justify the inputs,
dates, units and formula. Fixed plans and locked seats retain their restrictions.

For example, save the following as `committee.json` and run
`vibe-trading desk compose "Review an ETF allocation" --proposal committee.json`.
The API and the `run_desk` tool accept the same object as `proposal`.

```json
{
  "title": "Allocation committee",
  "seats": [
    {"id": "fund", "role": "fund_selection", "mode": "etf"},
    {"id": "risk", "role": "portfolio_risk", "mode": "drawdown"},
    {"id": "review", "role": "independent_review", "after": ["fund", "risk"]}
  ],
  "sections": ["Evidence", "Vote"],
  "decision": "Vote",
  "deliver_by": "review",
  "adaptive": true,
  "locked": ["fund"]
}
```

New compositions default to adaptive collaboration. Saved definitions without
`adaptive` keep their original fixed graph. You can change the setting, lock a
seat and its connections, drag roles and save a new revision before starting.
Use explicit dependencies for mandatory reviews. A model chooses whether to
use an optional consultation, even when the task describes a preferred team.

During live research, eligible seats and the coordinator can use `collaborate`.

- `inspect` lists the run's seats, status, dependencies, locks and role catalog.
- `invite` gives a catalog specialist a question. `consult` sends a follow-up to
  an existing role in a separate, metered turn. It includes that seat's earlier
  note if complete. Either action can pass selected visible `evidence_ids`.
  The requester can read the reply and its original evidence. Other readers
  receive a consultation receipt through the requester. They need a separate
  grant for raw evidence.
- `revise` replaces an unstarted seat's `after` list. Desk checks for cycles and
  protects locked connections, blind openings, rebuttal prerequisites and
  declared file and evidence handoffs.

For a narrow question, set `brief: true` on an invitation or consultation for
one model request without tools. Set `independent: true` to omit previous
answers and limit explicit evidence sharing to observations or computations.
Ask a neutral question because its text and the original task remain visible.
Inspect shows the caller’s evidence and the run’s charged tokens and ceiling.

A visible analyst note can include a paired test, for example
`SCENARIO net | USD | Q2 | given | 120-40 | 120-65 | >= 75`.
Desk compares both decimal results before rounding. The source is `given`
or a list of evidence IDs. Missing references remain unresolved. The
handoff also carries open questions, disputes and rejected hypotheses marked
`OPEN`, `DISPUTE` and `REJECTED`. These remain analyst statements.
The host checks only complete visible lines and never promotes a calculation
to an observed fact. Review the actual inputs, units and period separately.

Consultations draw from research allocations. The report reserve, host policy,
role tool restrictions, deadlines and cancellation still apply. The defaults in
`lead.yaml` allow ten additional turns for specialists, three levels of delegation
and 24 graph changes. Blind openings and frozen replays cannot initiate changes.
Review **Workflow changes** on the run page or `workflow_changes` in the run
payload. Changes stay with the run and its checkpoint. The saved template is
unchanged.

When the lead delegates dependent steps together with `share_daily_closes`,
a reviewer can receive dated closes, units, source references and computed
changes from completed direct inputs. This does not grant raw record access
or pass prices across blind openings. In a batch where each reviewer has a
direct price collector, Desk can shift some of the reviewers’ surplus budget
to collection while preserving the minimum per seat and the report reserve.
For required steps, Desk can use scheduling slack to meet the minimum if
every remaining seat still fits after reserving tokens for the lead,
coordination and the report.

For daily comparisons, specify a single date range such as
`2026-10-20 through 2026-10-21`. Desk uses a complete pair for those dates
and rejects conflicting observations for a shared endpoint. Multiple
ranges do not select a preferred pair. For a requested figures register,
Desk computes named returns and spreads from full-precision prices.
It fills matching formula placeholders and corrects a one-unit rounding
difference at the fourth decimal place, including matching metric links.
The verification record retains the model draft alongside any calculated
version. The verifier independently checks the displayed figures.

For example, this API body gives the reviewer both upstream results.

```json
{
  "prompt": "Compare ETF fees and drawdowns",
  "proposal": {
    "title": "ETF review",
    "seats": [
      {"id": "fees", "role": "fund_selection", "mode": "etf"},
      {"id": "risk", "role": "portfolio_risk", "mode": "drawdown"},
      {"id": "review", "role": "independent_review", "after": ["fees", "risk"]}
    ],
    "sections": ["Fees", "Drawdowns", "Limitations"]
  }
}
```

A new Bull–Bear Debate starts with independent openings. Drag **Cross-rebuttal**
onto that debate or check its box to let each side respond to the other.
For two roles paired in the editor, either checkbox controls both seats.
Add an independent risk review in a later stage if you want it. It receives the
latest round you selected. Existing debates without an explicit round count
keep two rounds. Copy a built-in template to edit it without changing the original.

The API creates a blank workflow with `POST /api/desk/definitions?definition_id=user%2Fmy_research`.
Use the returned revision when saving edits. For a native debate set
`parameters.rounds` to 1 or 2. For a pair in `playbook.blind_pairs`, set
`playbook.pair_rounds` using the first seat ID as the key. Saved workflows
use the same role permissions and run budgets as templates.

For a two-session comparison, Desk checks the two daily closes, recomputes
signed returns and subtracts unrounded returns to get percentage-point
differences. The instruments must share the dates, session basis, currency
and adjustment. A first page with more history can support the comparison
only if it contains both consecutive calendar days through the requested
end date for each instrument. Conflicting observations remain unverified.

In reports with a `figures` block, repeat a verified measurement as
`[+1.2300%](#daily_return)` using the entry's ID, signed value, unit and
precision. An adjacent tag such as `+1.2300% [#daily_return](#daily_return)`
also works when its label and target agree. A price can cite its original
field directly. A general citation to a table cannot verify which asset or session a price describes.
A verified measurement does not certify the surrounding argument.

```bash
# Run your saved workflow after adding roles
vibe-trading desk run user/my_research '{"goal":"Compare the two investment theses"}'

# Bull/bear debate on a stock
vibe-trading desk run investment_committee '{"target":"TSLA","market":"US"}'

# Quant strategy from screening to backtest
vibe-trading desk run quant_strategy_desk '{"universe": "S&P 500", "horizon": "3 months"}'

# Crypto desk: funding + liquidation + flow → risk manager
vibe-trading desk run crypto_trading_desk '{"asset": "ETH-USDT", "timeframe": "1w"}'

# Global macro portfolio allocation
vibe-trading desk run macro_rates_fx_desk '{"focus": "Fed pivot impact on EM bonds"}'

# Resume a failed, cancelled or partial Desk run from its last verified steps.
vibe-trading desk retry <run_id> --resume
```

Omit `--resume` for a fresh attempt. Both commands allocate a new run ID and
a new budget. The source run keeps its original costs and files. Resume restores
the saved plan and role bindings, verifies evidence and artifact hashes, and
skips completed roles whose inputs are still current. A failed blind seat can
repeat without seeing its peers' answers. A changed role binding or damaged
checkpoint prevents reuse. A classic Swarm archive with the original agents
and tasks can also resume in Desk. Imported summaries count as analysis.
Archives without the required state remain readable. If the classic preset
still resolves to a Desk definition, it can start again from the beginning.

In the editor, select a role or the report step and open **Execution settings**.
Set a model on the configured provider, an iteration limit, a timeout in seconds
and a retry limit. Blank fields inherit the run defaults. Retries cover requests
known to have failed before submission. All roles share the run budget.

In a saved definition, `budget_override` accepts `tokens`, `requests` and
`seconds`. A run must leave room for the report reserve. A research node
shares its limits across attempts, consultations and debate seats within the run. Time starts
at its first attempt. Pending requests count at their serialized upper bound
until usage arrives. The report node caps the lead, including coordination.
A designated author also keeps its own limits during delivery. The collect
placeholder has no agent, so set its limits on the research nodes or the run.

Use **Upstream files** on a dependent step to select files from a direct
predecessor. Paths are workspace-relative. Require a receipt for calculated
outputs. Copying a script does not execute it. Blind peers cannot exchange files.
An operator-enabled legacy Python step can run an authored script in a required
offline sandbox. General shell commands remain unavailable. For authored
backtests, write `compute/config.json` and `compute/code/signal_engine.py` and
supply market evidence IDs. Desk builds the frozen manifest itself. The worker
gets a separate directory containing only the strategy, configuration and frozen
inputs. The report reads delivered files relative to the run directory.

Migrated custom MCP tools require an explicit tool name and an operator-configured
server. Desk checks the child tool policy and admits only read-only remote tools.
A missing or denied tool is reported on the affected role.

The lead and roles with compute access
can use `backtest_declarative` for long-only buy-and-hold or moving-average
crossovers on complete price observations they can read. The isolated worker
returns a receipt for the calculated metrics.

The lead can assign an optional analyst before a required review or include
both in one batch. Desk protects the budget for outstanding required steps.
Independent roles can work in parallel. Blind openings stay separate.
A review waits for its required inputs. If a specialist fails or returns
a partial answer, the reviewer receives the gap and the report still lists
any incomplete required work.

For the built-in investment committee, the bull and bear research independently.
After both openings succeed, the lead can inspect their evidence and send
both rebuttals, the independent review and the chair decision in one batch.
The two rebuttals can run together. The reviewer waits for both, then the
chair weighs the objections. The lead writes the report and distinguishes
a reason to review the decision from evidence that would reverse it.

Desk tracks which versions each reviewer received. A revised input or a
newly supplied optional input puts affected reviews and downstream decisions
back on the unfinished list. Independent conclusions remain valid. A team
with no mandatory roles needs at least one completed specialist contribution
for a complete report. The lead can still deliver a partial report with gaps.

A reviewer can read both sides of a long debate in one request. Desk returns a
first page for each side and a separate continuation offset for each unfinished
answer. Numeric observations stay intact. A role must still have access to every
requested source.

When all required work is current and the next input alone is likely to
exhaust the lead's research allowance, the lead writes from available
evidence and names remaining gaps. The usual admission checks still apply.

The lead and its children share one token limit. Set
`VIBE_TRADING_DESK_LIVE_TOKEN_LIMIT` to a positive integer to lower the default
live limit of 1,000,000 tokens. Tighter playbook limits still apply. Before sending
each model request, Desk reserves the serialized input size in bytes plus provider
overhead and the maximum output. Pending requests count against the limit.
If the final report would exceed the limit, Desk can reduce its output allowance
once before sending it. The new request must pass the same budget check.
Desk keeps the evidence in that request and never resends a submitted report.
A missing receipt keeps its reservation unless the request was demonstrably
unsent. If the provider reports more tokens than reserved, Desk stops admitting
requests. Provider-side formatting can change, so this limit cannot guarantee a
particular invoice. Using the protected report reserve yields a partial report.

Desk keeps each attempt in `nodes/<attempt_id>/` and seals exported artifacts in
`nodes/.handoffs/`. Legacy reports under `artifacts/<agent_id>/<task_id>/` remain
in the same run archive. Old custom YAMLs are backed up before migration. Review
the migration report for unknown tools, unmatched roles and local edits.

### Cross-Session Memory

Memory is a folder of plain files in `~/.vibe-trading/memory/`:

- `USER.md` holds your profile and standing rules. Only you edit it, and every
  session reads it.
- `notes/` holds preferences, rules, facts, views and context the agent saved.
  Each note records when it was saved, by whom, and which tools ran before it.
  Facts are flagged STALE after 90 days, context notes after 30, views after 14.
- `theses/` holds one investment thesis per instrument. The entry price is
  fetched when the thesis is opened. Reviews at 1, 3 and 6 months compare the
  return with the market's benchmark using only closes up to each review date.
- `journal/` keeps one line per finished turn; a new session sees the last few.

A recalled note is shown to the agent as a saved note, not as evidence, and
figures in it are fetched again before use. Notes and theses you wrote or
edited cannot be changed by the agent, and text that looks like a credential or
a card number is never stored.

```bash
# Write your standing rules
vibe-trading memory edit profile

# Save a preference and open a thesis in chat
vibe-trading run -p "Remember: I prefer RSI-based strategies, max 10% drawdown, hold period 5–20 days"
vibe-trading run -p "Record a thesis on NVDA: data-center demand keeps growing; invalidated if data-center revenue shrinks two quarters in a row"

# Later sessions recall them when they are relevant
vibe-trading run -p "Build a strategy that fits my risk profile"

# Inspect
vibe-trading memory list
vibe-trading memory theses
```

Each new thesis gets its own 1/3/6-month review schedule. Use **Automations**
to check the next review, pause tracking or resume an older thesis. Reviews
require a running server or tracking worker. You can also request one in chat.

### Upload & Analyze Documents

In Web chat, attach a broker export or earnings report and send your question in the same message. The picker, drag-and-drop and clipboard paste support up to five files per message.

From the CLI, upload the file first. The command prints its saved path with a generated filename.

```bash
vibe-trading --upload trades_export.csv
```

For example, if the printed path ends in `uploads/012345abcdef.csv`, use the following prompt. Replace the example filename with the one your upload returned.

```bash
vibe-trading run -p "Read uploads/012345abcdef.csv, profile my trading behavior and compare it with my shadow strategy."
```

For an earnings report, upload the PDF and use its returned path in the same way. Figures quoted in the answer are not checked against the document automatically, so compare the numbers you rely on with the file.
