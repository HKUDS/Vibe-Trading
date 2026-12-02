# get_sec_filings — agent tool

Tool name: `get_sec_filings` (class `SecFilingsTool`, module `src.tools.sec_filings_tool`)

Read-only tool that wraps the `sec_edgar_client` transport behind the project's `BaseTool` contract. One call answers two questions: a list of recent filings, and (optionally) the reported XBRL us-gaap series for one financial concept. Auto-discovered via the tool registry; the agent never touches `sec.gov` un-throttled.

Markets: United States only.

## Parameters

| Name | Type | Required | Default | Description |
|------|------|----------|---------|-------------|
| `ticker` | string | yes | — | U.S. equity ticker, case-insensitive (`AAPL`, `msft`). Resolved to a CIK via the SEC company-tickers table. |
| `form` | string | no | all forms | SEC form type filter, case-insensitive (`10-K`, `10-Q`, `8-K`). Omit to return every recent form. |
| `metric` | string | no | — | XBRL `us-gaap` concept name (`Revenues`, `NetIncomeLoss`, `Assets`). When set, the response also carries that concept's reported series. Case-sensitive. |
| `limit` | integer | no | `20` | Maximum filings per page and most-recent metric points. Clamped to `1..40`. A document page contains at most four passages. |
| `offset` | integer | no | `0` | Zero-based index in the filing list or in the selected document's passages. Pass `paging.next_offset` to continue. |

## Success envelope

```json
{
  "ok": true,
  "market": "US",
  "source": "sec_edgar",
  "data": {
    "ticker": "AAPL",
    "cik": "0000320193",
    "filings": [
      {
        "form": "10-K",
        "accession_number": "0000320193-23-000106",
        "filing_date": "2023-11-03",
        "report_date": "2023-09-30",
        "primary_document": "aapl-20230930.htm",
        "description": "10-K",
        "document_url": "https://www.sec.gov/Archives/edgar/data/320193/000032019323000106/aapl-20230930.htm"
      }
    ],
    "metric": {
      "concept": "Revenues",
      "unit": "USD",
      "label": "Revenues",
      "points": [
        {
          "end": "2023-09-30",
          "val": 383285000000.0,
          "fiscal_year": 2023,
          "fiscal_period": "FY",
          "form": "10-K",
          "accession": "0000320193-23-000106",
          "frame": "CY2023"
        }
      ]
    }
  }
}
```

- `source` is the literal `"sec_edgar"` — it tags the data origin in the envelope; it is **not** a backtest `source` value (EDGAR is not a bar loader).
- `filings` is newest-first (as the SEC returns it), filtered to `form` when given, capped at 40.
- `metric` is present only when the `metric` parameter is supplied. The tool picks the unit bucket with the most rows; `points` is the most-recent `limit` entries. `unit` / `points` are empty when the concept is absent or carries no data.
- `document_url` is `null` when the SEC row lacks an accession number or primary-document filename.

## Error envelope

```json
{ "ok": false, "error": "ticker 'XYZ' not found in the SEC company table (US only)" }
```

Returned for: missing/blank `ticker`; a ticker absent from the SEC table; or any underlying fetch failure (ticker lookup, submissions, or companyfacts). A single failing fetch yields an error envelope rather than raising.

## Examples

```json
{ "ticker": "AAPL", "form": "10-K", "limit": 5 }
```

```json
{ "ticker": "NVDA", "metric": "NetIncomeLoss", "limit": 12 }
```

```json
{ "ticker": "TSLA", "form": "8-K", "limit": 10 }
```

## Read and cite a primary document

Call the tool with `ticker` and an exact dashed `accession_number` from the
issuer's recent submissions index. An optional `form` must match the selected
filing. Add `item` to select the first matching SEC item, such as `1A` or
`2.02`. Use a separate call for XBRL metrics.

The response's `data.filing` holds the form, filing date, accession number
and original SEC document URL. Each entry in `data.excerpts` contains visible
body text and the nearest recognized heading. Printed form-and-page footers
are skipped. A numbered-item read stops at the report's standard Exchange Act
signing attestation. Whole-document reads include the signature block.
Use the parent item number for a lettered subpart. For example, `9.01`
includes numbered exhibit entries under `Item 9.01(d). Exhibits`.
Long paragraphs continue in passages of up to 700 characters,
with sentence and word boundaries preserved where possible.

Each page contains up to four passages in document order. When
`data.truncated` is true, call the tool again with the same ticker, accession
and item, passing the top-level `paging.next_offset` as `offset`. The offset
counts passages in that selection. The last page has `paging.complete=true`
and `paging.next_offset=null`. An unavailable
item, missing document, unsupported format or failed request returns `ok: false`.
The reader accepts HTML primary documents of up to 12 MiB from SEC Archives.

For a keyless live example, run the following from the repository's `agent/`
directory. It lists Apple's latest 10-K and reads Item 1A through the agent tool.
Set `VIBE_TRADING_SEC_UA` to your descriptive SEC contact User-Agent as needed.
Pass `--accession` with the printed accession and `--offset` with the
returned `next_offset` to read the next page of the same filing.

```sh
python -m src.skills.sec-edgar.scripts.filing_text_example
```

## Notes

- `get_sec_filings` is an agent + CLI tool. For deeper interpretation (reading MD&A, scoring insider/8-K signals), pair it with the `edgar-sec-filings` methodology skill, which delegates here for fetching.
- The tool surfaces a compact subset; for raw fields (company address, every unit of a concept) call the `sec_edgar_client` functions directly.
