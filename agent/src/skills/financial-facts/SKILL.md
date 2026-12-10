---
name: financial-facts
description: "Saves an issuer's statements as a cited financial-facts/v1 note in a research project. Use only when the user explicitly asks for machine-readable financial facts."
category: analysis
tools: [project_write, project]
---

# Structured financial facts

Use this skill only for an explicit request for structured issuer financial statements or a versioned financial-facts note. Investigate the issuer with the available source tools, then call `project_write` with `action: "save"`, `target: "note"`, the `project_id` (or the note's `id` to revise it), `data_as_of`, and `facts` set to a JSON object following `financial-facts/v1`. Pass the object itself, not a JSON string. Narrative research is a note with a Markdown `body` instead of `facts`.

## Document shape

```json
{
  "schema_version": "financial-facts/v1",
  "subject": "Example Corp (EXMP)",
  "sources": [{"id": "fy25-10k", "url": "https://issuer.example/10-k-2025.pdf"}],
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

Before saving, check required fact keys and date fields, then report requested-versus-saved coverage and unresolved cells. Call `project_write` before claiming persistence. If it returns an error, report the error and do not claim success. The tool validates structure, not the accuracy or authenticity of cited statements. A `verified` label is an evidence assertion and is not an independent audit. To correct a saved note, save again with its `id`: that appends a revision, and `project` action `compare` shows what changed.
