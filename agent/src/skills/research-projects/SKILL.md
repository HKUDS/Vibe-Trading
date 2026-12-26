---
name: research-projects
description: "Keep research in projects: find and reuse ideas, notes and runs, read regime evidence before recommending a stored strategy, turn a paper into factors or strategies, adapt them and scan for decay."
category: research
tools: [read_document, factor_analysis, backtest, alpha_bench, project, project_write]
---

# Research Projects

## Purpose

A research project collects work on one research question across sessions. It holds:

- **ideas**: hypotheses, strategies and factors, each with a `stage` (exploring, testing, validated, rejected, monitoring). Strategies and factors also carry a `lifecycle` (created → benching → active → monitoring → decayed → disabled), a definition, governance fields, bench history, decay history and per-regime evidence;
- **notes**: versioned research write-ups. Each save appends a revision with its data-as-of date, evidence and verification status; `financial-facts/v1` documents are notes too (see the `financial-facts` skill);
- **links**: edges from ideas and notes to the runs, memory theses, goals and parent ideas (`derived_from`) they rest on.

`project` reads (search, get, compare, export, decay_check, research) and changes nothing. `project_write` writes (save, link, attach, detach, adapt, refresh_evidence, enable, disable, scan, research). Child agents and Desk steps (formerly Swarm nodes) get only `project`.

**A saved record is earlier work, not evidence for this turn.** A note, a stage or a bench row says what someone concluded or measured when it was saved. Report it with its date, and re-run or re-fetch what the current answer depends on. Never present a stored figure as newly verified.

**Never recommend a strategy whose supporting regime evidence is missing or insufficient.** Every claim that a strategy works in a regime must come from a computed, reproducible backtest stored as evidence, never from curation, a stage label or inference. Report trades, date coverage, breakeven and warnings verbatim; insufficient or marginal evidence is never a recommendation.

## Reproduce a thesis or inspect a strategy

Use `project(action="research", id=idea_id)` to read exact revisions, dated observations and strategy stages. Use `project_write(action="research", id=idea_id, config={"schema": schema, "input": payload})` for a requested filing. Financial documents also require an outer `as_of` timestamp. Always inspect the returned gaps and refer to the exact revision. Never submit a computed result on the user's behalf.

- For `financial-facts/v1` include collection method, excerpt, available_at and retrieved_at in each cited source. Preserve sections, scale, currency, scope and period. For a correction supply the outer `previous` financial revision ID.
- For `thesis-case/v1` cite supporting and opposing passages by revision, source ID in locator, exact quote and side. Include claim, alternative, issuer in instrument, as_of, valuation_date, currency, scale, facts and mapped opening fields. Declare future quarterly test windows with start, end and due timestamps. A stress case requires basis, baseline_basis, a base-first set of annual gross-margin paths, opening, drivers and DCF inputs. Use kind direction and empty scenarios if magnitude is unknown. Do not invent inputs.
- Use `filing-section/v1` for text alone. Supply subject, HTTPS url, section, method, available_at, retrieved_at, excerpt (one paragraph per line) and complete. For a standalone `disclosure-comparison/v1` supply revisions, as_of and optional numeric claims. With reconstruction true, label the result retrospective. Never assume a later retrieval proves availability to the strategy.
- For `thesis-review/v1` send case_ref, observations and as_of with optional peers and claims. Show the operating outcome separately from the price review. A new thesis needs review_ref, the reviewed facts and a reason. Include `thesis:note_ID_rN` in a Desk goal to recompute an accessible case before synthesis.
- To test an investor's valuation on a hypothesis, use `thesis-strategy/v1`. Supply `case_ref` and `scenario` for a saved DCF, or `symbol, claim, risk, source, available, eps, multiple` for annual EPS times the investor's assumed P/E. Both require ISO dates `start, end` after the information cutoff, integer `cash` in trading currency, and percentages `entry, full, cap, review_loss`. Hong Kong also requires `lot_size`. Never guess the multiple or enter prices or returns. Read `trials` and separate historical backtest and cash-reset replay from forward paper performance.
- If asked to start a simulation, use the replay run and its exact report hash with `paper_trade`, then link the paper account to the **derived strategy** using project_write action link. Keep automatic settlement off unless requested. On the original hypothesis file `strategy-feedback/v1` with `test` (the exact trial revision), the investor's `decision` (keep, revise, pause), `updated_claim` and `reason`. A decision records a view only. Carry its revision in `prior_feedback` on the next test. A repeat on the same dates measures sensitivity. Missing closes give no forward return.
- For strategies show every stage with its definition, version, benchmark, dates, costs and exclusions. Keep overlapping samples separate. A failed or changed record confers no evidence. A forward-pair/v1 suggestion cannot switch a strategy.
- Use macro-vintages/v1 for supplied, licensed historical observations, factor-increment/v1 for date-stamped local panels, data-coverage/v1 for gap analysis and desk-comparison/v1 for paired offline receipts. For an empty comparison input return the task catalog. Only the owner can confirm research-watch/v1. Never create a schedule from a preview.

- Use `event-forecast/v1` with event, probability, closes, an explicit binary rule, source and locator. For `event-outcome/v1`, supply the forecast revision in `forecast`, result (yes, no or cancelled), published, source and locator.
- Use `verify-report/v1` with the exported report package as input. Supply an independently saved `expected_sha256` when available.

## When to Use

- **Before saving anything** → search first (see Find before you save)
- **Save a conclusion, a hypothesis or a write-up** → `project_write` action `save`, `target` `idea` or `note`
- **What strategies and factors exist** → `project` action `search`, `target: "ideas"`, `gated: false` (`scope` `ideas`, `zoo` or `all`; `kind`, `stage`, `lifecycle`, `universe`, `project_id`, `query` filter the ideas)
- **Which strategy fits a regime or threshold** ("what works in bear markets?", "anything with Sharpe above 1?") → `project` action `search`, `target: "ideas"` with the evidence gates (default `gated: true`) and `regime`, `min_sharpe`, ...
- **The evidence behind one strategy** → `project` action `get` with its `idea_...` id (or an `alpha_zoo:<id>`)
- **Earlier notes** → `project` action `search`, `target: "notes"` (`query`, `subject`, `universe`, `idea_id`, `goal_id`, `session_id`, `run_id`); `get` a note for its revision list; `compare` two revisions; `export` a series or a range as JSON or Markdown
- **Populate or refresh evidence** ("turn my backtest runs into evidence", "the evidence is stale") → `project_write` action `refresh_evidence` with `id` (rebuilds that idea from its linked runs), `runs`, or `manifest_path`
- **A paper or research report to implement** → Paper to factor or strategy, below
- **Adapt a stored strategy** to a new universe, name or sizing while keeping its signal fixed → Adaptation, below
- **Check decay, disable or enable** → Decay monitoring, below
- **Write and backtest a new strategy** → `strategy-generate`; browse or bench bundled alphas → `alpha-zoo`

## Find before you save

1. Search for an existing project: `project` action `search`, `target: "projects"`, `query` set to the topic. Also search ideas (`target: "ideas"`, `gated: false`, `query`) and notes for the same subject.
2. If one matches, reuse it: save into its `project_id`, revise an existing note with its `id` (a new revision, not a new note), and update an existing idea with its `id` instead of creating a near-duplicate.
3. Only when nothing fits, create a project with `project_write` action `save`, `target: "project"`, a short `name` and the research `question`.

A note whose content and provenance match a revision already in the project returns that revision instead of a copy. A user-written idea or note (saved from the Web page, the CLI or the API) can be read but not overwritten; save a new note that refers to it.

Instrument tags go in `instruments`, never `symbols`.

## Sessions and projects

A session works on at most one project at a time; a project collects work from many sessions.

- **Unattached session.** A new idea or note must name its project: pass `project_id`, or create the project first. In the Web chat and the interactive CLI, the first successful save attaches the session to the project it wrote into, and the reply carries `session_project` ("saved to project X"). Other sessions (one-shot `vibe-trading run`, `--continue`, API clients, IM channels) attach only on an explicit `attach`.
- **Attached session.** The system prompt names the project. A save without `project_id` goes to it. Load the two tools with `load_tools(names=["project", "project_write"])` when they are not exposed yet; they then stay loaded for the session.
- **Switching.** A save naming a different existing `project_id` switches an unpinned session to that project. Switching is explicit, never inferred from what the user is talking about.
- **Pinned.** When the user attaches the session (Web, CLI, `--project`) or a scheduled job runs with a project target, the attach is pinned. Every write into another project is refused, creating a new project included, and the model can neither detach nor unpin it. Ask the user to detach if the work belongs elsewhere.
- **attach / detach.** `project_write` action `attach` with a `prj_` id, or `detach`, change an unpinned attach when the user asks for it.
- **Shared chats.** In an IM group chat the session is shared, so an attached project applies to everyone in that chat.

## Linking runs

A run is linked to a project only in these cases:

1. **Idea-tagged backtest.** `config.json` carries `idea_id` (a strategy or factor idea) and optionally `bench_type`: `"initial"` for the first evaluation, `"periodic"` for scheduled re-benches, `"manual"` (default) for anything else, which decay monitoring ignores. Use a fresh directory for each new result. The tool checks the run card against the launch inputs and metrics, then links the report before recording a bench row in the idea's history. Inspect `bench_record` after every run. It says `recorded`, `skipped` (failed run, no trades, missing metrics, or the same measurement already stored) or `failed` (for example an unknown `idea_id`), with a `reason`. It does not attach the session.
2. **`project_write` action `link`** with the idea or note `id` and `runs: [{run_dir}]` (metrics are read from `run_card.json`), a `thesis_symbol` or a `goal_id`. Any finished run under the run roots can be linked, including one from an earlier session that the user names; the edge records which session produced it.
3. A Research Lab study of an already linked run.

Nothing else is linked, attached or not: a plain backtest gets no edge until a link names it.

## Reviewing linked evidence

Start with `project(action="get", id=project_id)` for the pinned project. If it is missing, stop. When reviewing a specific scheduled run, read its exact `project_revision` from run history with `project(action="get", id=project_revision)`. Check the returned project and session against that firing. A plain note ID returns the latest version and lists references for earlier scheduled revisions. If an exact reference fails, report the gap. Distinguish prior conclusions from newly checked observations. Skip unavailable entries in `research` and report the gaps. Load `research_lab` and `paper_account` as needed.

- For each available study, call `research_lab(action="show", request={"job_id": study_id, "report_sha256": report_sha256})` with that entry’s values. Treat a mismatch as a gap. Keep validation and holdout returns separate. For factor audits, check source_check before describing the definitions as unchanged. Without audit_sha256 report that there is no historical input baseline. A synthetic audit provides no return evidence.
- For each explicitly linked simulation, use `paper_account(action="show", account_id=account_id)`. Cite the date and currency of the latest confirmed close. Exclude hindsight, provisional and gap rows. For longer series use `paper_account(action="history", account_id=account_id)`, newest first. Follow `next_offset` when a page contains `rows`. Never bridge a pending or invalid close. Compare returns only over aligned periods.
- Cite source IDs and dates in the briefing. Do not trade, advance a simulation or schedule another job during a read-only review. A scheduled briefing is filed by the scheduler.

## Gated search

`project` action `search` with `target: "ideas"` applies these gates unless `gated: false`:

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `regime` | none | `bear_market`, `bull_market` or `structural`; omit for all regimes |
| `min_sharpe` | none | Minimum Sharpe on the evidence rows |
| `min_evidence_quality` | `adequate` | `adequate` \| `marginal` \| `insufficient` \| `any`. `any` only removes the quality floor; rows must still pass the other gates |
| `min_trades` | 10 | Minimum executed-trade count for evidence to count |
| `cost_feasible` | true | Keep only rows that clear the cost screen. Fail-closed: an unverifiable breakeven (`null`, see Multi-position caveat) is excluded; set `false` to inspect such rows with their warnings |
| `include_stale` | false | Keep stale evidence (see Decay & Freshness Contract), sorted after fresh rows; relaxes the staleness gate only |
| `scope` | `all` | `ideas`, `zoo` or `all` |
| `limit` | 20 | Maximum rows |

`project` action `get` on an idea returns every evidence row for it, unfiltered, with its runs, bench and decay history and a governance readout. It is the inspection surface.

## Evidence Row Contract

Every row is self-describing — the metadata travels with the numbers:

| Field | Meaning |
|-------|---------|
| `evidence_stage` | Pipeline stage that produced the row: `hypothesis` \| `backtest` \| `holdout` \| `shadow` \| `live_canary` \| `retired`. The harness writes only `backtest` today; the other stages are reserved. A row answers "backtest evidence exists; no holdout/shadow/live evidence exists yet" — never more than the stage it carries |
| `provenance` | The reproducible backtest run directory the row was computed from (`artifacts/trades.csv` + `artifacts/equity.csv` inside it) |
| `regime_definition` | JSON naming the regime-labeling parameters used (rolling benchmark window, bear/bull thresholds, Sharpe annualization) |
| `breakeven_fee_bps` | Sizing-corrected cost breakeven, or `null` when the cost screen is unverifiable (see Multi-position caveat) |
| `decay_status` | Freshness verdict computed at read time: `fresh` \| `aging` \| `stale`. Never stored |
| `evidence_age_days` | Days since the end of the row's latest evidence window; the number that drives `decay_status` |
| `staleness_days` | Days since the row's `last_verified` timestamp. Reported only — never gates anything |
| `warnings` | Stable machine-readable prefixes: `insufficient-trades:`, `short-coverage:`, `cost-sensitive:`, `borderline-evidence:`, `multi-position-breakeven:`, `stale-evidence:`, `aged-evidence:`, `idea-lifecycle:` |

## Evidence Thresholds

Evidence quality is derived from the computed rows, not asserted:

| Condition | Flag | Meaning |
|-----------|------|---------|
| Trade count < 10 | `insufficient` | Too few trades to say anything; the row carries no claim |
| Coverage < 2 years | `marginal` | Real but short sample; report with the caveat, not as proof |
| Breakeven < 5 bps | `cost_sensitive` | Gross edge is thinner than realistic per-trade costs |
| Right at a boundary (e.g. exactly 10 trades) | borderline caveat | Report the raw numbers alongside the flag; the flag alone is not the story |

Rows flagged `insufficient` or `marginal` are returned so the caller can see the gap — they are **flagged, never recommended**.

## Cost Screen

The feasibility screen uses the sizing-corrected breakeven, in basis points:

```
breakeven_bps = ln(1 + g) / (2 · n · s) · 10⁴
```

where `g` is the gross edge over the evidence window, `n` is the number of trades, and `s` is the average position sizing. A sub-5 bps breakeven reads as `cost_sensitive`.

The catalog deliberately **does not report an `estimated_net_sharpe`**: a net Sharpe needs concrete cost assumptions, and any choice would present an unverified estimate as evidence. The breakeven tells the caller how much per-trade cost the gross edge tolerates and leaves the cost assumption to them.

## Multi-position caveat

`breakeven_fee_bps` is exact only for strategies holding **one position at a time**. The aggregate form has **no closed form for multi-sleeve / multi-name strategies**: measured error is 1.1–6.5x versus per-position accounting, and not a constant factor.

The harness therefore **refuses to store an aggregate breakeven**: any run that held more than one concurrent position — or whose artifacts make concurrency undetectable — gets `breakeven_fee_bps = null` on every row, plus a `multi-position-breakeven:` warning.

- `cost_feasible=true` (default) is **fail-closed**: a null breakeven is not a pass, and such rows are excluded from default results.
- The rows are not lost: search with `cost_feasible=false` or call `project` action `get` to see them with their warnings.

## Decay & Freshness Contract

Every returned row carries a freshness verdict computed from the evidence itself at read time. The verdict measures how old the evidence window is, not how the strategy is performing; performance decay is what Decay monitoring below tracks.

| `decay_status` | Condition | Meaning |
|----------------|-----------|---------|
| `fresh` | age < 90 days | Evidence window is current; the row participates in recommendations |
| `aging` | 90 ≤ age < 180 days | Still returned and recommendable, with an `aged-evidence:` warning |
| `stale` | age ≥ 180 days, or window unparseable | Excluded from default recommendations; inspectable via `include_stale: true` or `project` action `get` |

The 90/180-day thresholds encode a quarterly re-backtest cadence. Exact-threshold ages take the stricter side. `last_verified` and `staleness_days` are reported but never gate: a refresh over unchanged artifacts bumps `last_verified` without moving the evidence window, and gating on it would keep old evidence "fresh" forever. A row whose window cannot be parsed is `stale`.

| Prefix | Where it appears | Meaning |
|--------|------------------|---------|
| `stale-evidence:` | row warnings | Window end missing/unparseable or at least 180 days old |
| `aged-evidence:` | row warnings | Window end at least 90 days old |
| `idea-lifecycle:` | row warnings / `lifecycle_note` | The idea is decayed or disabled; excluded from recommendations regardless of freshness |
| `hard-gate:*` | refresh envelope `skipped` list | The run failed an ingestion hard gate and produced no rows |

`include_stale` controls the staleness gate only; it never affects lifecycle exclusions. A decayed or disabled idea is never recommended; it stays inspectable with `project` action `get`.

## Populating & Refreshing Evidence

The evidence cache is populated through `project_write` action `refresh_evidence`, with exactly one of:

- `id`: an idea; its linked runs are used and only its rows are replaced;
- `runs`: `[{strategy_id, run_dir}]`;
- `manifest_path`: a JSON object with a `runs` array, or a bare array of the same specs.

```json
{
  "runs": [
    {"strategy_id": "idea_3f9a1c2b7d40", "run_dir": "~/.vibe-trading/runs/20260701-123456-abcdef", "position_size": 0.25},
    {"strategy_id": "alpha_zoo:gtja191_171", "run_dir": "~/.vibe-trading/runs/20260702-234567-bcdef0"}
  ]
}
```

`evidence_scope: "strategies"` replaces only the named rows; `"all"` (the default for `runs` and `manifest_path`) rebuilds the cache from the given specs. There is no auto-discovery of runs. Each `run_dir` must resolve inside the runtime runs root or `VIBE_TRADING_ALLOWED_RUN_ROOTS`; entries outside are skipped with `path-outside-allowed-roots:`. Expect tens of runs, not thousands.

Every run passes five hard gates before it can produce evidence rows — one-to-one with the `backtest-diagnose` skill's Hard-Gate Checklist, in this order:

1. Run status is `success` (`state.json`) → else `hard-gate:exit-nonzero`
2. `artifacts/metrics.csv` exists non-empty → else `hard-gate:metrics-missing`
3. `trade_count > 0` → else `hard-gate:zero-trades`
4. `artifacts/equity.csv` exists non-empty → else `hard-gate:equity-empty`
5. The equity series contains no NaN/non-finite value → else `hard-gate:equity-nan`

A failing run produces **no rows** and is listed in `skipped` with its token. The rebuild is atomic.

**Keeping evidence fresh:** re-backtest over a recent window (the window end is what `evidence_age_days` measures), `refresh_evidence` naming the new run or the idea's `id`, then search again. Refreshing over unchanged artifacts can never move the window forward.

**Honest empty.** With no computed evidence for a regime, `get` returns an honest empty for it and the gated search never fabricates rows to satisfy a filter. An empty result is an answer: no computed evidence exists. After an upgrade the cache may be empty until the first refresh. Never relax a threshold or narrate from a scenario tag instead.

`project` writes nothing. `refresh_evidence` writes only the disposable cache at `projects/_evidence/` under the runtime root, from local run artifacts: no network, no credentials, no broker paths.

## Paper to factor or strategy

Use this workflow when the user brings a paper or research report to implement. Run the phases in order when the request spans several of them.

### Phase 1: INGEST

1. `read_document(paper_path)` extracts the text. Check `ocr_quality`: `degraded` → warn that some pages could not be read; `no_ocr_engine` → suggest `pip install rapidocr_onnxruntime` or `VIBE_TRADING_OCR_ENGINE=llm-vision` (a vision-capable model through the configured provider); `text_density < 100` → ask the user to verify formulas by hand.
2. Classify the paper: **factor-research** (cross-sectional factors with formulas), **strategy** (entry/exit rules, sizing, risk management) or **mixed**.
3. Extract methodology, formulas (keep LaTeX), variable definitions and data requirements, universe and period, and the performance the paper reports. The paper's numbers are the paper's claim, never our result.

### Phase 2: EXTRACT

1. **Factors**: `name`, `formula_latex`, `variables`, `columns_required`, `universe`, `decay_horizon` (holding period in trading days).
2. **Strategies**: `name`, `entry_rules`, `exit_rules`, `position_sizing`, `risk_management`, `universe`, `columns_required`. See [the strategy extraction guide](references/strategy_extraction_guide.md).
3. **Deduplicate**: run `alpha_bench` against the bundled alphas and search ideas (`project` action `search`, `target: "ideas"`, `gated: false`, `query` set to the name or theme). A Pearson IC above 0.99 with an existing alpha is a duplicate: stop. 0.90–0.99 may be a variant worth keeping with a note.
4. **Save**: find or create the paper's project (Find before you save). Save each factor or strategy with `target: "idea"`, `kind` (`factor` or `strategy`), `title`, `universe`, `signal_definition`, and the paper fields under `definition` (`formula_latex`, `columns_required`, `decay_horizon`, `entry_rules`, `exit_rules`, `position_sizing`, `source_paper`, `source_url`, `theme`). It starts with lifecycle `created`. Governance fields go under `governance`; giving any of them requires `intended_use` and `limitations`.

### Phase 3: IMPLEMENT

1. Save the paper's claim as a hypothesis idea in the same project (`kind: "hypothesis"`, `title`, `thesis`, `universe`, `signal_definition`, `invalidation`).
2. Write `config.json` in a new run directory with `codes`, `start_date`, `end_date`, `source`, `"interval": "1D"`, the factor or strategy idea's `idea_id` and `"bench_type": "initial"`.
3. Write `code/signal_engine.py` from `templates/factor_signal_engine.py` (factors) or `templates/strategy_signal_engine.py` (strategies). Check it parses: `python -c "import ast; ast.parse(open('code/signal_engine.py').read())"`.
4. `backtest(run_dir)`; confirm `bench_record.status` is `recorded`. If not, fix the config and run again.
5. Link the run to the hypothesis: `project_write` action `link`, the hypothesis `id`, `runs: [{run_dir}]`.

### Phase 4: EVALUATE

1. **Factors**: `factor_analysis` with the factor and return CSVs. Alive needs IC mean > 0.03, IR > 0.5 and IC positive ratio > 55%.
2. **Strategies**: read `artifacts/metrics.csv` and `run_card.json`. Alive needs Sharpe > 0.5 and max drawdown < 30%; report win rate and profit factor as context. See [strategy metrics](references/strategy_metrics.md).
3. **Alive**: `project_write` action `enable` on the idea (factors may also be added to `factors/zoo/`), and set the hypothesis `stage` to `validated` (`save` with its `id`).
4. **Dead**: `project_write` action `disable` with a `reason` stating what failed (for example "IC mean 0.012, below 0.03"), and set the hypothesis `stage` to `rejected`.

These thresholds judge one backtest. They are not regime evidence: populate that with `refresh_evidence` before recommending the strategy.

## Adaptation

`project_write` action `adapt` creates a child strategy idea from a parent: `id` (the parent), the child's `name` and `universe`, a backtest `config` (explicit `source`, `codes`, `start_date`, `end_date`) and an optional `position_sizing`. Only name, universe and sizing change; the signal, entry and exit descriptions stay the parent's.

- It requires adequate, fresh evidence that belongs to the parent and refuses disabled or decayed parents. Read the parent with `project` action `get` first.
- The child starts unvalidated, with no metrics and no inherited sign-off. Never report the parent's performance as the child's.
- The reply assigns a run directory whose `config.json` carries the child's `idea_id`. Load `strategy-generate` and follow its adaptation workflow: write the child's code in that run, backtest it (this records the child's first bench), then `refresh_evidence` with `runs: [{strategy_id: <child idea id>, run_dir: <assigned run>}]` and `evidence_scope: "strategies"`, which replaces only the child's rows.

## Decay monitoring

- `project_write` action `scan` (optional `universe`, `kind`, `project_id`; `dry_run: true` reports without recording) evaluates every strategy and factor idea in `active` or `monitoring` that has at least 3 `initial`/`periodic` bench rows; the others are reported as `insufficient_data`. It records one decay snapshot per idea and applies the transitions the readings warrant. A pinned session scans only its own project.
- `project` action `decay_check` with one idea `id` recommends a transition without applying it.
- A user-owned idea is never moved by the model's scan: its snapshot is recorded and the transition is reported as `recommended_transition` with `held: user-owned`.
- Transitions (see [decay thresholds](references/decay_thresholds.md)): `active` → `monitoring` after 3 consecutive readings at WARNING or worse; `monitoring` → `decayed` after 2 consecutive readings at DECAYED or worse; `monitoring` → `active` after one HEALTHY reading. The scan does not revisit decayed ideas, so disabling stays manual (`project_write` action `disable` with a `reason`); `enable` is the only manual way back to `active`.
- The scan never runs a backtest. New readings come from idea-tagged backtests with `bench_type: "periodic"`.
- **Periodic scanning** is a scheduled-research job the user creates, whose prompt re-benches and runs the scan; no built-in job does it. See [the scheduled decay scan reference](references/scheduled_decay_scan.md). Summarize a scan with `templates/decay_report.md`.

## SignalEngine Contract

The generated `signal_engine.py` must satisfy the backtest runner contract:

```python
class SignalEngine:
    def __init__(self):
        """No-arg constructor. All parameters must have defaults."""
        ...

    def generate(self, data_map: dict[str, pd.DataFrame]) -> dict[str, pd.Series]:
        """
        Args:
            data_map: symbol -> DataFrame (columns: open, high, low, close, volume,
                      DatetimeIndex). May include extra fields from config.extra_fields
                      or config.fundamental_fields.
        Returns:
            symbol -> signal Series (float, clipped to [-1.0, 1.0])
            1.0 = fully long, 0.5 = half position, 0.0 = flat, -1.0 = fully short
        """
        ...
```

- Class named `SignalEngine`; constructor takes no arguments.
- Signal index aligns exactly with the input DataFrame index.
- All imports included (numpy, pandas, typing); no hardcoded dates or codes; no `if __name__ == "__main__"` block; pure pandas/numpy.

## Common Pitfalls

- **Formula hallucination.** Cross-check every extracted formula against the document text. If the notation is unclear, ask the user.
- **Template mismatch.** Strategy ideas need the strategy template (entry/exit/position logic); the factor template compiles but produces meaningless strategy signals.
- **Look-ahead.** Factor values use data from day T and earlier; returns from T+1 onward. Never shift by a negative amount.
- **Decay baseline.** At least 3 `initial`/`periodic` benches are needed before a scan can judge an idea; `manual` runs never count.
- **Duplicate projects.** A new project for every session scatters the work; search first and reuse.
- **Stored claims as fresh facts.** A validated stage or an old note is not a current measurement; say when it was saved.

## Quality Checklist

- [ ] Searched for an existing project, idea and note before saving
- [ ] Paper type classified; formula matches the paper text
- [ ] Deduplication check passed (IC < 0.99 against existing alphas)
- [ ] SignalEngine parses; backtest completed; `bench_record` recorded
- [ ] IC/IR or Sharpe judged against the thresholds; stage and lifecycle set
- [ ] No strategy recommended without adequate, fresh regime evidence

## References

- [Decay thresholds and state machine](references/decay_thresholds.md)
- [Strategy metrics](references/strategy_metrics.md)
- [Strategy extraction guide](references/strategy_extraction_guide.md)
- [Scheduled decay scan](references/scheduled_decay_scan.md)
- Worked examples: `examples.md`
- Templates: `templates/factor_signal_engine.py`, `templates/strategy_signal_engine.py`, `templates/decay_report.md`
- Base operators for factor computation: `src/factors/base.py`
