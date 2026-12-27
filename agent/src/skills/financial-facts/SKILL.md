---
name: financial-facts
description: "Saves an issuer's statements as a cited financial-facts/v1 note in a research project. Use only when the user explicitly asks for machine-readable financial facts."
category: analysis
tools: [project_write, project]
---

# Structured financial facts

Use this skill only for an explicit request for structured issuer financial statements or a versioned financial-facts note. For a public US 10-Q or 10-K, first get the accession with get_sec_filings(ticker, form). Use the selected project or create a project and a hypothesis for the qualified instrument if requested. For each period immediately call project_write(action="research", id=idea_id, config={"schema":"financial-facts/v1","input":{"subject":"AAPL.US","sec_accession":accession}}) with the real subject and accession. Check returned facts, units, revision and source. This imports the filed USD XBRL without copying or paging the whole filing. Separate operating_cash_flow_ytd and capex_ytd from stand-alone quarters. Use manual evidence for missing fields or passages.

For a segment reclassification, use get_sec_filings with each accession and find="Intelligent Cloud" (replace with the actual segment), then find="recast". Omit find and use the returned source_offset as offset to check nearby headers and years. Search matches text passages only. Preserve the original and recast comparative cells separately, with their own publication dates. Distinguish a change of basis for one period from a change in sales between periods.

The same import includes filed balance points (cash, short investments, current and noncurrent long debt, PPE, receivables, inventory, payables, equity) and the weighted-average diluted share count for the selected period when the actual XBRL provides them. Reimport the same accession when an older saved snapshot lacks these fields; preserve the old revision. Do not use the latest 40-metric window or page the whole filing to recreate these already supported observations. Missing short_debt stays missing, never zero. long_term_debt_total and long_debt are distinct: the former can include the current portion and must not be added to current_debt again. USD values are unscaled dollars; diluted_shares uses shares with currency=null. Quarter and YTD points remain separate. The bridge does not infer net working capital, future taxes, payouts or a WACC decomposition for a DCF.

For forecast / amendment / flash / final disclosure comparison, also load research-projects and query `disclosure-comparison/v1` before writing. Use one existing hypothesis in the project. Register each original disclosure as facts with the same metric, fiscal period, scope, definition and currency; keep the original unit (`万元` and `千元` are supported). A preliminary range is one fact with `stage:"forecast"` (or `amendment`), `value:null`, `range:[low,high]` and `verification_status:"partial"`, not two unrelated lower/upper metrics. A realized amount uses `stage:"final"` and its reported value. Sources carry the short original excerpt, actual reading method, host `retrieved_at` and verified `available_at`; leave the public instant unknown when only a date is supported. Then save `disclosure-comparison/v1` with those actual fact revisions, an aware analysis cutoff and the chosen reconstruction view. Read back its `comparison.announcements` and gaps. A separate financial-facts note of hand-calculated differences is not that server-computed comparison. Unknown source instants can prevent historical alignment; report that gap rather than inventing midnight or silently relabeling a hand calculation as the formal result.

For this comparison, each final history row's `comparison_range` contains `inside`, `minus_low` and `minus_high` against its referenced earlier interval. There is no `range_checks` field. A forecast-to-amendment midpoint, percentage change or any other arithmetic not returned by the engine must be identified as an additional calculation with its operands, never attributed to a nonexistent engine output.

When the user wants to **compare a guidance range with an actual**, save the actual via project_write(action="research", id=idea_id, config={schema:"financial-facts/v1", as_of:cutoff, input:document}). Use the exact qualified symbol as subject. Put method, available_at, retrieved_at and excerpt **inside each source**. URL and data_as_of alone do not establish visibility. Use a conservative retrieval bound only if requested and mark that limitation. Copy the actual's exact metric, definition and scope to call-guidance/v1, cite its revision in facts, and keep the spoken unit. Read the original transcript again in this run to bind its receipt. Use the same verbatim management sentence for quote and excerpt when surrounding paragraphs are discontinuous. A null actual, latest or inside is not a successful comparison.

Keep the source unit unchanged. A monetary unit may include its matching declared ISO currency before or after the scale, such as `USD millions` or `million USD`; that is a scale label, not FX. Report the conversion direction explicitly: millions to billions divides the number by 1,000; billions to millions multiplies by 1,000. Use the returned actual_raw, actual_unit and comparison value instead of an ambiguous “×1,000 conversion” statement.

For a stand-alone note only, investigate the issuer with the available source tools, then call `project_write` with `action: "save"`, `target: "note"`, the `project_id` (or the note's `id` to revise it), `data_as_of`, and `facts` set to a JSON object following `financial-facts/v1`. Pass the object itself, not a JSON string. Narrative research is a note with a Markdown `body` instead of `facts`.

For an explicitly requested annual-minus-nine-month reconstruction, pass cumulative_income=true in the same SEC import input for the selected 10-Q. This adds revenue_ytd, gross_profit_ytd, operating_income_ytd and net_income_ytd when those cumulative contexts actually exist. Single-quarter observations keep their original metric names and dates. The default import is unchanged. Never copy a quarter into a nine-month period. For a research-only final-quarter gross-margin plan, evaluate the original plan using the annual and interim fact revisions with derive_quarter=true. The result identifies four source components and the as-reported subtraction. Original facts and the original prediction remain immutable. Review a later restatement as its own source version.

A source available_at is an exact timestamp with an offset. A filed date from a company-concept record is a date, and cannot be copied to available_at. For a filed SEC statement use the matching accession's actual accepted_at from the original filing index. If only a publication date is known, keep available_at=null and available_date=YYYY-MM-DD. Only a known source IANA zone permits conservative day-level comparison. An unknown zone remains missing. These comparison boundaries do not authorize intraday strategy inputs.

## Document shape

```json
{
  "schema_version": "financial-facts/v1",
  "subject": "EXMP.US",
  "sources": [{"id": "fy25-10k", "url": "https://issuer.example/10-k-2025.pdf",
               "available_at": "2026-02-09T21:15:00Z", "retrieved_at": "2026-02-10T10:00:00Z",
               "method": "Annual filing, consolidated statement", "excerpt": "Net revenue 1,998"}],
  "facts": [{
    "metric": "revenue", "period_kind": "duration",
    "period_start": "2025-01-01", "period_end": "2025-12-31", "as_of_date": null,
    "scope": "consolidated GAAP", "definition": "Total net revenue as reported",
    "value": 1998, "currency": "USD", "unit": "millions",
    "source_id": "fy25-10k", "source_section": "Consolidated Statements of Operations", "source_page": 52,
    "verification_status": "verified"
  }]
}
```

- Every fact carries `metric`, `period_kind`, `scope`, `definition`, `verification_status`, `value`, `currency`, `unit`, `source_id` and `source_section`. `source_page` is optional.
- `period_kind` is `duration` (income and cash-flow items: `period_start` and `period_end` as ISO dates, `as_of_date` null) or `instant` (balance-sheet stocks: `as_of_date`, with both period dates null).
- `verification_status` is `verified`, `partial` or `unavailable`. `currency` is an ISO code, null only when the unit is not money (shares, percent, ratio).
- Each source has an `id` that facts cite as `source_id` and an HTTPS `url`. The sources become the note revision's evidence.

## Evidence contract

Include original issuer or regulatory HTTPS document URLs, exact statement sections or pages, reporting currency and unit, accounting scope, and ISO period dates. Do not duplicate the same stock when a quarter and fiscal year end share an instant. Distinguish reported and derived metrics. For derived values, include the formula and operands in `definition`.

Never invent missing figures. Use `partial` or `unavailable` when evidence is inadequate. For an explicit matrix of periods and metrics, enumerate expected cells first and investigate every cell. Represent missing requested cells as `verification_status: unavailable`, `value: null`, `source_id: null`, and `source_section: null`, with a definition explaining whether the filing was not retrieved, the metric was absent, or the search failed. Do not mark uninvestigated cells verified. Do not invent reporting dates. If the date cannot be established, disclose the coverage gap in the narrative. Store one fact for duplicate quarter and year-end balance-sheet instants and explain their shared identity in the summary.

For local PDFs, keep the full original file and cite the short relevant passage and page; do not copy the full report into a tool argument. Save one disclosure stage at a time when comparing a forecast with a later annual report. Use `read_document.collected_at` only as the local acquisition clock. A date printed on the document is a publication date of unknown intraday precision unless another original source establishes the time; never invent midnight or reuse the local read time as the public release time.

Before saving, check required fact keys and date fields, then report requested-versus-saved coverage and unresolved cells. Call `project_write` before claiming persistence. If it returns an error, report the error and do not claim success. The tool validates structure, not the accuracy or authenticity of cited statements. A `verified` label is an evidence assertion and is not an independent audit. To correct a saved note, save again with its `id`: that appends a revision, and `project` action `compare` shows what changed.
