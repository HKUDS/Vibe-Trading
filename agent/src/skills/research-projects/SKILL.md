---
name: research-projects
description: "Manage ideas and revisions. Preview event sequences, rerun filing workflows, annotate equity charts and inspect trial recovery."
category: research
tools: [project, project_write, read_document, factor_analysis, backtest, alpha_bench]
---

If a tool fails, use the returned recovery instructions, its schema or this skill. Use project and report references for prior results. Keep shell calculations in this run. Never search the host or other sessions to debug a tool.

# Research Projects

Search with `project(action="search")` before creating a project. For filing workflows, event sequences, chart annotations and trial recovery, use `project_write(action="research")` with the existing idea and revision. Keep previews read-only.

For a saved reverse valuation use the original revision as inverse_of. The Projects three-statement/DCF adapter fixes capital_structure_basis=target, discounting_convention=mid_year and terminal_value_method=perpetuity_growth. Each valuation.inverse.rows price and error already comes from repricing that solution through this same original adapter. Use the persisted result for the root check. Keep every other saved input, currency, scale and diluted-share basis fixed. Choosing another discounting convention to match a price changes the model. An additional quantlib reconstruction is unnecessary; if independently requested, use these exact conventions and the tool's __assumption__ envelopes. Label a model baseline price used for self-checking as a model value. Missing historical comparisons do not block an independent range check. Mark them as missing and finish the available calculation before searching again.

If search misses a known idea, list saved projects before guessing attachment paths. Read foreign evidence in its owning project. Never bypass revision ownership.

For a fixed holding-period exit comparison, first freeze a new note on the strategy (project_write save, target note). The body is JSON {"schema":"basket-exit-plan/v1","panel":"…","rules":["…"],"symbol":"…","entry_day":"YYYY-MM-DD","quantity":10,"sessions":3,"phase":"open","fee_schedule":"legacy_v1","source":"user hypothesis"}. Use actual selected revisions. Then run basket-replay/v1 with exit_plan set to the returned revision, one stock and one rule with top_n=1. An explicit exit_on changes the simulated exit only. Check the journal via portfolio_summary. The plan predates local execution only. Do not describe this as an ex-ante prediction.

For a dated roster from a selected historical panel (换样名单、跨期成员核对), use project_write(action=research,id=idea_id,config={schema:"theme/v1",input:{panel:revision_id,source:panel_source,tests:[{metric:"member",op:"eq",value:1}],cutoffs:[...]}}). Use the requested exchange close instants or later cutoffs on those days. Read history and missing members in that result. A price coverage record alone cannot establish membership. Preserve unknown dates before the first sourced effective day. Leave saved search results and holdouts alone.

For a historical constituent factor test (历史成员因子增量), start with a project and a factor idea. Use project_write(action=research) on that idea for each step. Save raw daily prices as panel-part/v1 using the current market_result JSON digest. Save a separate panel-part/v1 for dated member records with the actual source, public and receipt times. Combine both revisions in history-panel/v1. Reuse its revision as panel in factor-search/v1. Omit bars, source, membership and theme from that search. Check coverage at the signal date and preserve unknown members. Keep the holdout closed during development. Read each needed schema directly. No CSV transcription or paper-replication workflow is needed.

When recalling counterexamples from a saved call or thesis, pin its exact revision. Use project_write(action=research,id=idea_id,config={schema:"claim-recall/v1",input:{revision,as_of:"now",query}}). Use the comparable revision with verified bounds and outcome. Report historical context only. Keep records with no actuals distinct from failures.

To record a portfolio weight or 仓位假设 for combination use project_write(action=research,id=idea_id,config={schema:"target-review/v1",input:{symbol,day,mode:"absolute",weight:0.08,valid_until,source,revision}}). Read the idea's existing supporting revision first (e.g. theme/v1, NOT a plain note or project ID). Two user assumptions can cite the same evidence, with separate sources. Record before valuing Paper. Then use the **returned target revisions** in review.budget.sleeves[].pin with share per sleeve and plan alongside budget. Keep hypothesis separate from actual strategy outputs. For replacement or revocation set replaces to the old target revision and keep revision as the underlying evidence.

For retrospective decisions on an existing shared basket, use project_write(action=research,id=idea_id,config={schema:"decision-review/v1",input:{basket:revision,target:0.05,source:"user's retrospective scenario"}}). Omit day and symbol for the first joint pick. This directly compares original, manual and hold paths and the first observable difference. No need to read the full panel or create another account.

For an investment hypothesis that must reopen in a project, start with project(action=research,query="thesis-case/v1"). Use the selected hypothesis and project_write(action=research,id=idea_id,config={schema:"thesis-case/v1",input:...}). For a US 10-K with constant scenarios use annual_revision, the saved financial-facts revision. It binds the cited metrics, fills verified opening values and diluted shares in millions, and runs the existing linked statements and DCF. Specify only explicit opening assumptions. Read back valuation.gaps, per_share and delta on the saved revision. Separate quantlib calls and ordinary notes do not save a working project valuation.

## Thesis review

After importing the next financial-facts revision, call project_write(action=research,id=idea_id,config={schema:"thesis-review/v1",input:{case_ref:original_thesis_revision,observations:[new_fact_revision],as_of:current_time_with_zone}}). Inspect alignment.test and valuation.impact separately. Use the existing revisions without re-reading every SEC section. The test may still be pending when an interim filing arrives.

## Follow the selected revision

For A-share earnings ranges (业绩预告、修正、快报和年报), use one financial-facts/v1 revision per original, then disclosure-comparison/v1 on the same hypothesis. Do not replace official records with a note. Read the fields for financial-facts/v1 first. Set config.as_of to the research cutoff, subject to the qualified listing. Use one common metric, period, scope and definition. Preserve source page, original unit (万元 or 千元), short quote and stage. Put stage=forecast or amendment, range=[low,high], verification_status=partial and value=null on the same fact. For flash and final use the verified scalar. For a date-only mainland publication supply source.available_date and null available_at. Retain the real offset-aware retrieved_at. Comparison admits such a publication only after that Shanghai day has ended. Use reconstruction=true for historical public views; never claim contemporaneous capture. Keep missing revisions unknown.

For year-over-year risk factors, section changes and cross-document questions, start with project(action=research,id=idea_id,query=index). Reuse saved sources. For new 10-Q or 10-K sections use filing-section/v1 with just subject, sec_accession and item. Save disclosure-comparison/v1 with revisions, as_of and terms (e.g. ["tariff","single source"]) to see matched passages including unchanged. Numeric claims require financial facts. For an evidence-grid/v1 use questions with terms in the source language. Save first, read back relevant cells. No manual copying of whole reports.

Historical symbol changes, splits and identities (历史代码、拆股沿革) use portfolio_summary(review={fields:"history"}) then review.history, not a plain note.

Before claiming a test has run, verify the returned research-inquiry/v1 evaluation revision, its status and evidence. An explanatory note with structured_research=false never changes the inquiry. If a final quarter has no discrete report, derive_quarter=true on evaluation supports annual minus matching nine-month flow amounts. Keep both original periods visible.

For research-inquiry/v1 use YYYY-MM-DD for window start and end, but timestamps with explicit timezone for due and as_of. Ratios use 0.18 vs 0.10 and tolerance 0.01 for 18% vs 10% ±1 point. Dependencies and anomaly use actual observed keys (revenue, not derived revenue_growth), financial-facts revision, period_end and scope. Keep original facts. A prediction can be revenue_growth even when its factual dependency is revenue.
Only for an explicit historical reconstruction by public disclosure time set baseline.reconstruction=true. Keep the baseline facts separate from later observations. Use metric=gross_margin, definition=gross_profit/revenue to calculate from verified US GAAP amounts in one quarterly filing. Match its exact fiscal start, end and scope. Cite the formula separately from the raw amounts. A reconstruction cannot count as a prospective forecast. Never substitute today's local collection for an earlier receipt.

For monthly retraining or drift (按月重训、漂移), use project_write(action=research,id=idea_id,config={schema:"rolling-model/v1",input:{action:"preview",rule:{revision,windows,samples,points,window_size,drift,cooldown}}}). Get the existing trained revision and fields from project first. Check failed windows in the preview. Do not launch a shell, create an account, or enable a schedule. If required limits or dated inputs are missing, report exactly which ones.

For a quarterly actual and four forecast cells prefer operating-sheet/v1 with only input={workbook_path,sheet,anchor:{cell,metric,period_end,scope,currency,unit},roll:{facts:financial-facts revision,cells,growth}}. For consolidated group sales in millions of dollars use metric=revenue, scope=consolidated, currency=USD, unit=millions. Set roll.valuation to a comparable saved valuation revision for a four-quarter revenue sensitivity. Keep its valuation date fixed and disclose any difference in fiscal windows. For a user-confirmed segment remapping, keep the original label in anchor.scope and use roll.scope for the exact reported scope with roll.confirm_scope=true. The anchor is the single actual cell. Do not repeat it in cells. Use config.save_preview=true if the user asked to save. For other workbook tasks use the full sheet schema. On a request to save a preview use config.save_preview=true. Copy the exact reporting metric, definition, scope, currency and dates from the existing financial-facts revision. Use unit=millions for a table in USD millions. Enter the fact revision ID in roll.facts. A worksheet preview listing the old cells alone does not roll forecasts. Only the owner confirms the copy.

For a watch list, create a monitoring idea with title, project_id and instruments. Omit id on creation. Always show a requested preview via research-watch/v1 on the returned idea ID with input={rule:the user's rule}. Do not enable anything.

Never infer zero slippage from zero fees. Report actual first and last fills from the saved execution evidence. Monthly decisions can have daily size adjustments. Shared historical simulation uses a project ledger. Reuse a selected strategy and panel. If the user wants a new study, save a project then project_write(action=save,target=idea,kind=strategy,project_id,title,universe,instruments). Pin the raw price receipt and dated membership with panel-part/v1, then history-panel/v1. Save a panel-rule/v1 per rule. Run basket-replay/v1 with rules=[{revision,share,top_n,rank_by}], cash and through. Continue with previous on the same inputs. Do not create a manual paper_trade account. Read only the next schema you need and check its receipt before the next step.

For public US income and cash flow statements use the 10-Q or 10-K accession from get_sec_filings. Save each via project_write action=research on the idea, config={schema:"financial-facts/v1",input:{subject:"AAPL.US",sec_accession:accession}}. Reuse those revisions. Do not loop over 8-K releases or copy companyfacts arrays. Keep cumulative operating_cash_flow_ytd separate from stand-alone quarterly cash flow. Do not fabricate quarterly consensus.

For multi-strategy replay and historical research use a strategy idea. Read a single pinned revision with project research query equal to its ID. Large outputs give a labeled summary, the full-read request and a repeat input when available. For a saved historical model-pair use input={replay:comparison revision}. Never retransmit a ledger.

For US OHLCV use get_market_data 1D raw with max_rows=0. Write panel-part/v1 with just input.market_result = _result_file.sha256 (JSON, not CSV). Each receipt holds up to 240 total bars. Optional securities maps qualified symbols to verified historical security IDs. The receipt supplies session-close publication for reconstruction and the real import time for received. Never invent a point-in-time universe from prices. Use separate dated membership records and history-panel/v1 with clock published for historical reconstruction, current if only a current list is available. Then pin panel-rule/v1 for each editable rule, and basket-replay/v1 on the same strategy. For preflight inspect the actual eligibility result.

To train a daily next-close model on a strategy, use trained-model/v1 with `market_result` and ordered `prediction_dates` instead of copying rows. Features come from the preceding trading day. Use timezone-aware through < start < end, end exclusive. To verify the saved version, use the same schema and just `{"revision":"<trained revision>","repeat_predictions":true}`. Check the version and contribution rows.

For a product record, discover inputs with `project(action="research",query="list")` then query the exact schema, e.g. `query="ownership/v1"` for SEC Form 4. Omit id for discovery. Select the right idea kind first. For an existing idea use `project(action="research",id=...,query="index")`, then replace query with the chosen revision ID. Large histories automatically show this index. Use query="full" for the complete history. Preserve selected revisions. For structured records call project_write(action="research",id=...,config={schema,input}). Verify the returned schema and revision. A saved note, an accepted draft and a measured result are different. Report missing data or an unusable record explicitly.

- For an earnings call use call-guidance/v1 and quote the exact management range. Continue long documents with read_url and its snapshot. For both call schemas set each passage source to the exact URL and reader_snapshot to the current read_url source_result.sha256. Check reader_check before reporting verification. If unavailable, reread the original. Never reconstruct a quote. For an update use call-stream/v1. With no source passage the range is unknown.
- For consensus revisions use consensus-history/v1. Each row has vintage, value, published, retrieved and optional licensed contributors. Use null for an unknown release time. Check usable and result.selected. Never substitute received or observed as field names, or infer analyst changes from aggregate totals.
- For an uploaded workbook use operating-sheet/v1 with input.workbook_path pointing to the authorized xlsx and the normal sheet mappings. Preview first. Leave formulas without verified cached results unknown. Never infer a sum from adjacent cells.
- For an event followed by price conditions use sequence-alert/v1 preview. Use evidence-workflow/v1 for repeatable document checks. Use chart-note/v1 for an annotation tied to a selected trial range. For recover-trial/v1 first select an existing panel trial. Ask for missing references before switching to another workflow.

### Test two explanations

Use research-inquiry/v1 on the same hypothesis. Plan before reading outcomes. Set action=plan. Pin exactly one starting point, either case_ref to an existing thesis revision or baseline={instrument,as_of,claim,alternative,facts:[revision],window:[{start,end,due}]} for research without a valuation. Missing evidence or windows can defer a plan. Supply dependencies=[{statement,revision,metric,scope,period}] pointing to a verified fact from that case, and expectations=[{metric,material,scope,definition,claim,alternative,tolerance}]. Values are ratios. To start with a measured anomaly include anomaly in the same dependency format. Use the highest ranked distinct predictions or explain a deferred plan. For action=evaluate supply plan and review revisions from the same case. For baseline only use plan, observations:[revision] and as_of without review. A ratio sensitivity cannot imply an equity value without a valuation model. Check historical, outcome and affected. A follow-up requires the revised thesis and previous assessment. For action=scenario supply assessment, kind (fact, assumption or scope), field, value and rationale. Keep simulated inputs separate from reported facts.

For guidance against a reported segment use project_write action=research on the selected hypothesis for both records. A plain financial note with a URL lacks the as-of clock. Save financial-facts/v1 with the exact instrument as subject, period, scope and definition. Source fields include method, available_at, retrieved_at and the original excerpt. Only use a documented retrieval as a conservative availability bound if requested, and label it accordingly. Then cite that revision in call-guidance/v1 facts, copying the exact metric, scope and definition. Use the literal quoted unit for guidance. Check actual, actual_issue, latest and inside before reporting a comparison.

### Train or search directly from saved daily bars

For an existing history-panel use its revision as panel. Do not page through the underlying panel-part notes. For trained-model/v1 set symbol, ordered features, label next_close_return and the training cutoff. Omit samples. For theme/v1 supply the panel, source, tests and dated cutoffs and omit rows. Keep historical membership filters. For a top-N historical basket set member eq 1 and the total sleeve weight on panel-rule/v1, then set rank_by, top_n and capital share per rule on basket-replay/v1.

For a bounded historical price study request get_market_data interval 1D and max_rows=0. Pass the current run's _result_file.sha256 as input.market_result. Do not copy the arrays or pass the CSV digest. Keep price adjustment and raw volume units. For large historical panels, dated membership, events or fundamental features use the pinned panel path below.

* trained-model/v1 takes market_result, symbol, name, ordered features such as ["close","volume"], penalty, through, start and end. This shortcut derives next_close_return with the next exchange close as label_at. Set through to the last available training label. Use timestamped through < start < end. The latter two are prediction bounds. Check the returned training status before using a revision.
* factor-search/v1 takes market_result, base, candidates, train_bars, holdout_bars, budget and cost_bps. For example base=["alpha101_101"], candidates=["alpha101_002"], formulas=[{"field":"close","operator":"rank","scale":1,"window":2}]. Keep one observation per symbol and session. Do not feed multi-symbol CSV rows to a single time series or discard repeated dates across symbols. Review attempts before resuming. A price-only universe is a research sample and proves no historical membership.


For a valuation comparison use the saved baseline and revised DCF artifacts and the existing per-share bridge. State both values and their units. Use the original positive value as denominator for percentage changes. Keep reported OCF less capex separate from FCFF discounted at WACC and FCFE discounted at the cost of equity. See valuation-model.

## Choose the existing research action

For these requests use `project_write(action="research", id="<idea>", config={"schema":"<schema>","input":{...}})`. List existing revisions first with `project(action="research",id="<idea>")`. Never invent IDs or dates. If an input is missing, state exactly which input and why. A preview does not enable scheduling, notifications or orders.

- For a rerunnable earnings review use `evidence-workflow/v1`, input `{"action":"preview","rule":{"grid":"<evidence-grid revision>","notify":false}}`. Start from the saved matrix on the same idea. It pins the existing Desk steps. If missing, collect the dated quarterly materials and evidence-grid questions first. Do not compose a parallel Desk preset or substitute a note.
- For a guidance cut followed by consecutive daily closes below a level, use `sequence-alert/v1`, input `{"action":"preview","rule":{"revision":"<call-guidance revision>","within":5,"consecutive":2,"below":90,"freshness":2,"require_held":false,"source":"<close source>","closes":[{"day":"2025-08-05","close":89,"received":"2025-08-05T20:00Z"},{"day":"2025-08-06","close":88,"received":"2025-08-06T20:00Z"}]}}`. Replace these illustrative values. Use US sessions, actual receipt time and a verified event. If holdings are required, keep require_held true and supply snapshot_id on each close. Never disable a requested condition. A missing or stale observation is unknown. This is a review preview, not a Paper trade.
- For experiment recovery use `recover-trial/v1`. It needs an actual panel-trial revision and license reference. Export with `{"action":"export","trial":"<revision>","license":"<authorized reference>"}`. Inspect with the same fields, action inspect, manifest and checksum. Report returned gaps. Only the owner can rerun. To start from scratch, first build panel-part → history-panel → panel-rule → panel-trial as below. A missing generic backtest config cannot be recovered from a report alone. Use strategy-generate for a new generic backtest and never claim it is the original trial.

## Annotate a selected chart with chart-note/v1

Read the existing strategy via `project(action="research", id="<idea>")`. Use the pinned panel-trial/v1 revision, never the rule or a bare symbol. Use only the user-selected window of 1–120 actual daily equity marks. Call `project_write(action="research", id="<idea>", config={"schema":"chart-note/v1","input":{"trial":"<trial revision>","start":"2026-09-04","end":"2026-09-11","day":"2026-09-09","text":"Review the first verified difference","evidence":"<matching stage-diff revision>","threshold":0.05,"action":"suggest"}})`. Substitute the actual dates, remove evidence if absent and omit threshold for a plain note. A divergence must match the day and version. The threshold is a drawdown fraction against the running peak of the selected **equity** series starting at the selection's first point. It is not a price level or a daily high. Report the returned point, source version, hits and any missing coverage. Only the owner may confirm a view or an alert.

The daily panel path requires native raw bars and the New York exchange clock. An adjusted series, one quote, or a chart with no trial cannot support this annotation. Preserve the user's adjustment basis. Explain what is missing and request a matching selection or use an explicitly authorized raw series and a new trial. Never claim a saved drawing or active alert from a suggestion.

## Watchlist preview without scheduling

An editable screening rule, historical roster or numerical cutoffs require project_write action=research, schema=theme/v1 on the idea. For raw daily price screens pass only input={market_result:JSON SHA256, tests:[{metric:"close",op:"ge",value:200}], cutoffs:["2025-01-31T21:00Z"]} with the requested thresholds and actual close instants. Save each changed condition as a new revision. Verify result.history and members and reopen the earlier revision. A prose note cannot store a screen. Use research-watch/v1 for following an already selected list.

When asked to preview a quarterly review list, use the existing idea (for example kind=hypothesis, stage=monitoring) with its verified instruments, for example AAPL.US and MSFT.US. Call
`project_write(action="research", id="<returned idea ID>", config={"schema":"research-watch/v1","input":{"rule":"Each quarter when the issuer files, review revenue growth, operating margin and cash generation. Flag a year-on-year decline or a restatement for review. Mark missing data unknown."}})`.
Adapt the rule to the user's metrics. Show members, additions, removals and the proposed trigger for each company. Omit account and theme for idea.instruments. This preview neither saves a watch revision nor creates a task. Stop after preview if requested. Only the owner can confirm the exact current preview, and scheduling or delivery needs a separate explicit decision. Use quarter-material/v1 only for actual material collection with verified dates. Never invent due dates or pass date ranges in date fields.

## Follow a revision

Use the exchange clock and recorded account and version binding time. Retrospective runs, including out-of-sample tests and backfills, are historical replay. Count only decisions actually recorded forward after binding as prospective Paper evidence. Split mixed windows and leave unobserved sessions pending.

Use the existing project research command for all schemas below. Select `quarter-material/v1` with instrument, period_end, required, due, optional cik and local excerpts. Use `evidence-grid/v1` with revisions, questions (question, terms, metric) and as_of. Save a short official excerpt first. When only a date is known use local[].published=null and published_date=YYYY-MM-DD. Then pin this revision, the exact quote and locator in `supply-links/v1`. Leave link.start and end both null if the relationship term is not disclosed. Do not infer contract dates from publication or keep paging filings for a time the source does not give. For `event-reaction/v1`, specify instrument, source, benchmark, revisions, clock, as_of and dated asset and benchmark returns. Do not infer execution from a closing mark.

Use `prediction-change/v1` with left and right trained revisions and first and second points. Compare two recorded stages using `stage-diff/v1` with left, right, start and end. For `rolling-model/v1` and `sequence-alert/v1` submit a preview rule only. Owners confirm schedules and cross-project derivations in Projects.

## Portfolio-linked research

Read `project(action="research", id=IDEA)`. For a requested save use `project_write(action="research", id=IDEA, config={"schema": SCHEMA, "input": INPUT})`. Preserve returned revision IDs. Portfolio review accepts `research` with `idea`, optional `revision`, or `version`, `binding` and `day`. Consult risk-analysis before interpreting any exposure.

- Use `call-guidance/v1` for cited passages with speakers and exact quotes, `consensus-history/v1` for vintages with fiscal definition, publication and collection times, `news-editions/v1` for event revisions, `ownership/v1` for user-supplied Form 4 XML. An amendment requires an explicit replacement link. Preserve original wording. Keep analytical questions out of management commitments.
- `operating-sheet/v1` previews user-selected plain workbooks. Leave final confirmation to the user. `claim-recall/v1` is historical context. `evidence-impact/v1` previews compound checks with dated revisions. Only confirm the returned digest after review. Never change the original valuation or imply a dispatch. A `target-review/v1` records a user assumption with a source, revision, qualified symbol, day, absolute or increment mode and fractional weight.
- `theme/v1` saves dated screening evidence. Preserve strict comparisons with `op=gt` or `lt`. Verify an absent session via `data-coverage/v1` with market, symbol, source, start=end=the requested day and observed=[] before assuming an exchange closure or a provider gap. Pin its revision with `theme` in watch or factor inputs. `short-cost/v1` models borrow and recall. `cooldown/v1` checks decisions against independent stop conditions without changing live state.
- `trained-model/v1` trains or reloads numeric parameters with ordered features. Keep model identity, expiry and runtime. `model-pair/v1` compares two frozen local model revisions on the same calendar or reads a registered Paper pair. Separate historical results and pending sessions. No autonomous LLM trading. `factor-search/v1` saves the budget, attempts and frozen panel. Resume with `{"resume":REVISION,"budget":2}`. Only finalize when requested. The final holdout may be used once.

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

An editable screening rule, historical roster or numerical cutoffs require project_write action=research, schema=theme/v1 on the idea. For raw daily price screens pass only input={market_result:JSON SHA256, tests:[{metric:"close",op:"ge",value:200}], cutoffs:["2025-01-31T21:00Z"]} with the requested thresholds and actual close instants. Save each changed condition as a new revision. Verify result.history and members and reopen the earlier revision. A prose note cannot store a screen. Use research-watch/v1 for following an already selected list.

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

## Follow a dated panel

For public US income and cash flow statements use the 10-Q or 10-K accession from get_sec_filings. Save each via project_write action=research on the idea, config={schema:"financial-facts/v1",input:{subject:"AAPL.US",sec_accession:accession}}. Reuse those revisions. Do not loop over 8-K releases or copy companyfacts arrays. Keep cumulative operating_cash_flow_ytd separate from stand-alone quarterly cash flow. Do not fabricate quarterly consensus.

For a numeric screen with dated additions and removals use theme/v1 directly. Pass market_result, tests and cutoffs. See the Watchlist section. research-watch/v1 previews monitoring an existing list. Neither needs a strategy or index constituents.

Use project_write with action research and a config containing schema and input. Save panel-part/v1 records in groups of up to 240. Keep security, symbol, kind, day, source, published, received and version. Bar rows require raw OHLCV. Member rows have sector, membership flag and optional exit_return. Pin parts, revisions, metric, source, units, historical membership and clock in history-panel/v1. Use surprise for the difference against a matching estimate available strictly before disclosure. The latest estimate may include later revisions.

On a strategy in that project save panel-rule/v1 with panel, text and weight. Verify parsed conditions, signal date and lagged target. Pass revision, symbol and cash to panel-trial/v1. Use panel-batch/v1 for independent trials before holdout_start. Only the owner can run panel-paper/v1 in Projects. For historical replay, check probe_required and select a same-project panel with raw daily SPY.US for calendar checks if absent. Do not add SPY to the selection rules. Default mode replay is historical. For a requested local forward observation, bind only at a received latest close. Advance with previous and a successor panel. Never infer a zero target from missing data. Attach paper, decision and a dated portfolio review to panel-review/v1. Collect gaps and show references. Keep broker accounts separate.

### Daily updates and local comparisons

Use the same research action. For panel-feed/v1 preview a rule containing panel, parts, event_mode (pulse or state), event_sessions, metrics, freshness and missing (hold, pause or exclude). The owner selects any local directory, history job or explicit Yahoo listing and confirms scheduling. Show publication and receipt separately. Do not append to an old decision when an input changed.

For basket-replay/v1 supply panel, through, cash, participation and rules. Each rule has a revision, rank_by (close, volume, surprise, fundamental, estimate, event or a panel metric), top_n, share and optional pause. Shares sum to one. Use flows with stable IDs and actual receipt IDs, dividends with day and pay, conversions with old_symbol, new_symbol, ratio, day and source. Review partial fills, unsettled amounts and per-rule cash. Use compare for an independent historical simulation and previous for continuation. Pin paper and symbol in panel-review/v1 for a basket. Follow the saved review with decision-review/v1, panel, through and outcome. An imported outcome needs dated execution evidence and exact fill IDs.

Use operating-sheet/v1 roll only with a verified fact and explicit copy review. Use call-stream/v1 for authorized incremental passages and consensus-history/v1 contributors for anonymized revision decomposition. Factor-search formulas accept a numeric scale, window, OHLCV field and an allowlisted operator. Chart-note proposals use trial, start, end, day and text. Only the user saves views, migrates alerts and enables schedules. Recover-trial/v1 supports reference inspection with manifest and checksum. Leave rerun to the owner. A missing observation or local license must not be fabricated.

For a public call transcript, follow read_url next_offset using the same URL and snapshot. Locate the actual CFO remarks and distinguish questions from guidance. If the fingerprint changes restart the document. For ownership/v1 pass instrument (e.g. AAPL.US), sec_accession from the issuer index, and replaces only for a verified 4/A link. Local original XML remains supported.

For trained-model/v1 use distinct ordered features. through is the last available training label time, start and end are the subsequent prediction validity window. Use timestamps with offsets, e.g. through 2025-03-31T20:00:00Z, start 2025-04-01T13:30:00Z, end 2025-05-01T13:30:00Z. Never move a label backward to meet a cutoff.

For numerical claim checks on saved SEC Companyfacts, stay inside the requested project. Use a hypothesis and disclosure-comparison/v1 with revisions, as_of and claims. Each claim has revision, issuer, metric, end (period_end), scope, definition, currency, op (eq, gt, lt), value in normalized units, citation="xbrl", quote="". Use the actual fact revision even for a deliberately mismatched issuer. For a direction comparison the threshold is the earlier normalized amount. A missing metric cannot be verified. Cite observed SEC tags, dates and values, never fabricate an excerpt. Do not read external filings when restricted to the selected evidence.

A saved shared basket uses a project ledger separate from ordinary Paper accounts. For a pause check use cooldown/v1 with just basket (basket revision), rule (exact revision within the basket), losses, drawdown and cooldown. For a historical decision review use decision-review/v1 with basket, target (combined NAV fraction), source (user's hypothetical rationale), optional symbol, day (signal day) and through (original cutoff). Omitting day selects the first joint recommendation. Check control, differences and feasibility. Never transcribe the ledger, treat a replay as actual execution or mix review/panel/outcome into the basket request.

When the research thesis cites an already saved SEC Companyfacts cell, the citation uses the exact stored source_section starting us-gaap: as quote and source_id (accession) as locator. Include its financial-facts revision under facts and keep separate for and against entries. Never invent prose for a numeric filing. Distinguish annual and quarterly amounts. In a simplified model, disclose any user-specified balancing proxy as an assumption; do not map it as an accounting fact. A historical valuation date is distinct from the current as_of cutoff.

For a new portfolio candidate select a research revision that explicitly covers the security, such as a saved theme/v1 selection. Use pin={idea,revision} from the receipt. Ordinary Markdown notes, idea titles and revision numbers alone do not establish eligibility. Supply binding only for an existing Paper decision. If the evidence arrived after the selected Paper marks, refresh the dated marks and recalculate against the new fingerprint. Never backdate the evidence.

For a selected shared basket, use project(action=research,id=idea_id,query="audit:note_..._r1") with the saved revision to check the complete recorded period. Use the returned first_partial, first_cross, first_paused and first_blocked and state the coverage limit for corporate events. Simulation fees are separate from broker receipts. A sleeve's dividend is cash paid on that session alone. For the full period use corporate_cash.paid_usd and its per-source totals. The dated changes list is capped at six. Distinguish supplied_dividends from effective dividends and keep unpaid rights out of available cash.
