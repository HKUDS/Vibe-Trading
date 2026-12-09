---
name: strategy-discovery
description: "Which stored strategies and alphas exist and how they perform by regime, with evidence freshness. Use for questions about existing strategies, not for writing new ones."
category: research
tools: [project, project_write]
---

# Strategy Discovery

## Purpose

Strategy Discovery answers two questions: **what strategies exist**, and **what state are they in**. Strategies and factors are ideas inside research projects; Alpha Zoo alphas sit beside them. The `project` tool searches both and answers with computed per-regime evidence instead of labels, reporting the freshness of that evidence on every row.

Every claim that a strategy works in a regime must come from a computed, reproducible backtest stored as evidence, never from curation or inference. **Never recommend a strategy whose supporting regime evidence is missing or insufficient.** Report trades, date coverage, breakeven and warnings verbatim; insufficient or marginal evidence is never a recommendation.

`project` reads and changes nothing. `project_write` action `refresh_evidence` rebuilds only the disposable evidence cache; action `adapt` writes a new child idea and its run binding (see Description-driven adaptation). To create or register strategies, use `strategy-dev-manager`, `strategy-generate` and `alpha-zoo`.

## When to Use

- **What strategies exist** → `project` action `search`, `target: "ideas"`, `gated: false` (`scope` `ideas`, `zoo` or `all`; `kind`, `stage`, `lifecycle`, `universe`, `project_id`, `query` filter the ideas)
- **Which strategy fits a regime or threshold** ("what works in bear markets?", "anything with Sharpe above 1?") → `project` action `search`, `target: "ideas"` with the evidence gates (default `gated: true`) and `regime`, `min_sharpe`, ...
- **The evidence behind one strategy** → `project` action `get` with its `idea_...` id (or an `alpha_zoo:<id>`)
- **Populate or refresh evidence** ("turn my backtest runs into evidence", "the evidence is stale") → `project_write` action `refresh_evidence` with `id` (rebuilds that idea from its linked runs), `runs`, or `manifest_path`. This is not strategy creation
- **Adapt a registered strategy** to a new universe, name or sizing while keeping its signal fixed → `project_write` action `adapt`, then load `strategy-generate`, write and backtest the child in the bound `run_dir`, and refresh the child's evidence with `evidence_scope: "strategies"`
- **Create, backtest or register** a strategy → not this skill; route to `strategy-generate` / `strategy-dev-manager` / `alpha-zoo`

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
| `evidence_stage` | Pipeline stage that produced the row: `hypothesis` \| `backtest` \| `holdout` \| `shadow` \| `live_canary` \| `retired`. The harness writes only `backtest` today (it computes over backtest artifacts); the other stages are reserved. A row answers "backtest evidence exists; no holdout/shadow/live evidence exists yet" — never more than the stage it carries |
| `provenance` | The reproducible backtest run directory the row was computed from (`artifacts/trades.csv` + `artifacts/equity.csv` inside it). The run directory holds the config and signal engine that produced the figures, so every row is traceable to a reproducible artifact |
| `regime_definition` | JSON naming the regime-labeling parameters used (rolling benchmark window, bear/bull thresholds, Sharpe annualization) — the definition travels with the data, not hidden in code constants |
| `breakeven_fee_bps` | Sizing-corrected cost breakeven, or `null` when the cost screen is unverifiable (see Multi-position caveat) |
| `decay_status` | Freshness verdict computed at read time: `fresh` \| `aging` \| `stale` (see Decay & Freshness Contract). Never stored — derived from the evidence window on every query |
| `evidence_age_days` | Days since the end of the row's latest evidence window; the number that drives `decay_status` |
| `staleness_days` | Days since the row's `last_verified` timestamp. Reported only — never gates anything (see Decay & Freshness Contract) |
| `warnings` | Stable machine-readable prefixes: `insufficient-trades:`, `short-coverage:`, `cost-sensitive:`, `borderline-evidence:`, `multi-position-breakeven:`, `stale-evidence:`, `aged-evidence:`, `idea-lifecycle:` |

## Evidence Thresholds

Evidence quality is derived from the computed rows, not asserted:

| Condition | Flag | Meaning |
|-----------|------|---------|
| Trade count < 10 | `insufficient` | Too few trades to say anything; the row carries no claim |
| Coverage < 2 years | `marginal` | Real but short sample; report with the caveat, not as proof |
| Breakeven < 5 bps | `cost_sensitive` | Gross edge is thinner than realistic per-trade costs |
| Right at a boundary (e.g. exactly 10 trades) | borderline caveat | Report the raw numbers alongside the flag; the flag alone is not the story |

Rows flagged `insufficient` or `marginal` are returned so the caller can see the gap — they are **flagged, never recommended**. Filtering them out is what `min_evidence_quality` and `min_trades` are for.

## Cost Screen

The feasibility screen uses the sizing-corrected breakeven, in basis points:

```
breakeven_bps = ln(1 + g) / (2 · n · s) · 10⁴
```

where `g` is the gross edge over the evidence window, `n` is the number of trades, and `s` is the average position sizing. A strategy is cost-feasible only when its breakeven is thick enough (`cost_feasible=true` keeps the passing rows; a sub-5 bps breakeven reads as `cost_sensitive` above).

The catalog deliberately **does not report an `estimated_net_sharpe`**. A net Sharpe requires picking concrete cost assumptions, and any choice there would present an unverified estimate as evidence. The honest number is the breakeven itself — it tells the caller how much per-trade cost the gross edge tolerates, and leaves the cost assumption to them.

## Multi-position caveat

`breakeven_fee_bps` is exact only for strategies holding **one position at a time**. Per the #969 discussion (sergio12S), the aggregate form has **no closed form for multi-sleeve / multi-name strategies** — the portfolio break-even equation needs per-sleeve returns and trade counts, which aggregate figures do not contain; measured error is 1.1–6.5x versus per-position accounting, and the error is not a constant factor.

The harness therefore **refuses to store an aggregate breakeven**: any run that held more than one concurrent position — or whose artifacts make concurrency undetectable — gets `breakeven_fee_bps = null` on every row, plus a stable `multi-position-breakeven:` warning. A null is a better answer than a number that is wrong by a factor between 1.1 and 6.5.

Consequences for queries:

- `cost_feasible=true` (default) is **fail-closed**: a null breakeven means the cost screen is unverifiable, which is not a pass — such rows are excluded from default results.
- The rows are not lost: query with `cost_feasible=false` or call `project` action `get` to see them with their warnings.
- Single-position runs keep the exact sizing-corrected breakeven and are unaffected.

## Decay & Freshness Contract

Every returned row carries a freshness verdict computed from the evidence itself at read time — never from model memory, never persisted. The verdict is **freshness-derived**, not performance-derived: it measures how old the evidence window is, not how the strategy is performing. Performance decay (degraded results measured on holdout/shadow/live evidence) arrives with holdout/shadow-stage rows — that ladder is reserved, and no such rows exist yet. Until then, the honest signal is window recency.

Vocabulary and thresholds, applied to `evidence_age_days` (days since the end of the row's latest evidence window):

| `decay_status` | Condition | Meaning |
|----------------|-----------|---------|
| `fresh` | age < 90 days | Evidence window is current; the row participates in recommendations |
| `aging` | 90 ≤ age < 180 days | Window is older than one re-backtest cycle; the row is still returned and recommendable, with an `aged-evidence:` warning |
| `stale` | age ≥ 180 days, or window unparseable | The row is excluded from default recommendations; inspectable via `include_stale: true` or `project` action `get` |

The 90/180-day thresholds encode the documented **quarterly re-backtest cadence**: a window end more than 90 days old means at least one scheduled re-backtest cycle was missed; more than 180 days means at least two. Exact-threshold ages take the stricter side (`age >= 180` ⇒ stale, else `age >= 90` ⇒ aging, else fresh).

`evidence_age_days` is the only field that drives the verdict. `last_verified` and its derived `staleness_days` are **reported on every row but never gate** — a refresh over unchanged artifacts bumps `last_verified` without moving the evidence window, and gating on it would let a no-op refresh keep old evidence "fresh" forever.

Fail-closed: a row whose evidence window cannot be parsed is `stale`. An unparseable window is never relaxed into a guess.

Stable machine-readable prefixes:

| Prefix | Where it appears | Meaning |
|--------|------------------|---------|
| `stale-evidence:` | row warnings | Window end is missing/unparseable or at least 180 days old; the row is excluded from default recommendations |
| `aged-evidence:` | row warnings | Window end is at least 90 days old; the row is returned but flagged for re-backtest |
| `idea-lifecycle:` | row warnings / `lifecycle_note` | The idea is decayed or disabled; excluded from recommendations regardless of freshness |
| `hard-gate:*` | refresh envelope `skipped` list | The run failed one of the ingestion hard gates and produced no evidence rows (see Populating & Refreshing Evidence) |

`include_stale` (on the gated search, default `false`) controls the staleness gate only: `true` surfaces staleness-excluded rows with their `stale-evidence:` warnings, sorted after non-stale rows. It does not relax any other gate, and it never affects lifecycle exclusions. Aging rows are never excluded — they carry `aged-evidence:` warnings.

Lifecycle mirroring: for rows of an idea, the catalog reads the idea's lifecycle. `decayed` or `disabled` ideas are excluded from default recommendations regardless of evidence freshness, with the `idea-lifecycle:` prefix, and counted separately in the envelope; they remain inspectable via `project` action `get`. A decayed or disabled idea is never recommended.

## Populating & Refreshing Evidence

The evidence cache is populated and refreshed through `project_write` action `refresh_evidence`. There is no auto-discovery of runs — population is manifest-first, because runs carry no stable strategy identity of their own (directory names are timestamp+uuid, and an auto-derived id would orphan its rows on every rerun).

Manifest format — a JSON object with a `runs` array, or a bare JSON array of the same specs:

```json
{
  "runs": [
    {"strategy_id": "idea_3f9a1c2b7d40", "run_dir": "~/.vibe-trading/runs/20260701-123456-abcdef", "position_size": 0.25},
    {"strategy_id": "alpha_zoo:gtja191_171", "run_dir": "~/.vibe-trading/runs/20260702-234567-bcdef0"}
  ]
}
```

Each `run_dir` must resolve inside the runtime runs root or `VIBE_TRADING_ALLOWED_RUN_ROOTS`; entries outside are skipped with `path-outside-allowed-roots:` while the rest still process. Expect manifests in the tens of runs, not thousands — a full rebuild must complete within the tool timeout.

Every run passes five hard gates before it can produce evidence rows — one-to-one with the `backtest-diagnose` skill's Hard-Gate Checklist, in this order:

1. Run status is `success` (`state.json`) → else `hard-gate:exit-nonzero` (a missing `state.json` fails onto the same token)
2. `artifacts/metrics.csv` exists non-empty → else `hard-gate:metrics-missing`
3. `trade_count > 0` → else `hard-gate:zero-trades`
4. `artifacts/equity.csv` exists non-empty → else `hard-gate:equity-empty`
5. The equity series contains no NaN/non-finite value → else `hard-gate:equity-nan`

A run failing any gate produces **no evidence rows** — never partial rows — and is reported in the envelope's `skipped` list with its stable token. The rebuild is atomic: either all computed rows replace the cache in one transaction, or the prior cache survives intact.

**Periodic recipe** (this is what keeps evidence fresh):

1. Re-backtest the strategy over a **recent window** — the window end is what `evidence_age_days` measures
2. `project_write` action `refresh_evidence` naming the new run (or the idea's `id`, which uses its linked runs)
3. `project` action `search` — the rows now carry the moved window

Refreshing over unchanged artifacts is legal but limited: it re-verifies and bumps `last_verified`, and can never move the evidence window forward. That is why the recipe starts with a re-backtest, and why `last_verified` never gates.

**Scheduling**: the re-backtest + refresh cadence can run through the existing `/scheduled-runs` mechanism — no new scheduler exists, and its semantics apply. The executor is off by default (`VIBE_TRADING_ENABLE_SCHEDULER=1` enables it); a job status of COMPLETED means the run was enqueued, and FAILED jobs are terminal after repeated failures — check job status rather than assuming a cadence is alive.

**After an upgrade**: the evidence cache is disposable by contract — any cache schema drift drops it, so an upgraded install can start with an empty store. `refresh_evidence` is how it is repopulated; an empty result is the expected state until the first refresh (see Honest-Empty Semantics).

## Honest-Empty Semantics

The catalog refuses regime assessments without computed evidence. With no backtest evidence for a regime, `project` action `get` returns an honest empty for it instead of a guess, and the gated search never fabricates rows to satisfy a filter.

An empty result is an answer, not an error: no computed evidence exists for the request. The population path is `project_write` action `refresh_evidence` (see Populating & Refreshing Evidence). Until a refresh has run, an empty store is the expected state after a fresh install or an upgrade. Never relax a threshold or narrate from a scenario tag instead.

## Composition Guarantee

- **`project` is read-only**: it reads ideas, Alpha Zoo and the evidence cache and modifies nothing.
- **`refresh_evidence` writes only the disposable cache**: it rebuilds evidence rows from local run artifacts and nothing else. It never writes ideas, Alpha Zoo or the runs it reads; no network, no credentials, no broker paths.
- **The cache is disposable**: it lives at `projects/_evidence/evidence.db` under the runtime root and is rebuildable from run artifacts.

## Description-driven adaptation

`project_write` action `adapt` takes the parent strategy's `id`, the child's `name` and `universe`, a backtest `config` (explicit `source`, `codes`, `start_date`, `end_date`) and an optional `position_sizing`. It requires adequate, fresh evidence that belongs to the parent and refuses disabled or decayed parents. Read the parent with `project` action `get` first. Only name, universe and sizing change; the signal, entry and exit descriptions stay fixed. The child starts unvalidated, with no metrics and no inherited sign-off.

Load `strategy-generate` and follow its adaptation workflow: generate the child's code in the assigned run, backtest it (the bound config records the child's first bench), then `project_write` action `refresh_evidence` with `runs: [{strategy_id: <child idea id>, run_dir: <assigned run>}]` and `evidence_scope: "strategies"`. That replaces only the child's rows, never the whole cache. Never report the parent's performance as the child's.
