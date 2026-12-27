---
name: web-reader
description: "Read a web page or document URL as Markdown with read_url (sent to r.jina.ai). Use when the user gives a link."
category: tool
tools: [read_url]
---
# Web Reading

## Purpose

Converts any URL into clean Markdown text, removing ads, navigation, styling, and other distractions. Suitable for:
- Reading API documentation (`tushare`, `OKX`, `yfinance`, and similar)
- Reading technical articles and blogs
- Retrieving research reports and announcements
- Reading GitHub README / Wiki pages

## Usage

**Call the `read_url` tool directly (do not use bash + requests, call the tool directly):**

```
read_url(url="https://tushare.pro/document/2?doc_id=27")
```

Returns JSON:
```json
{
  "status": "ok",
  "title": "Page title",
  "url": "Original URL",
  "content": "Page content in Markdown format",
  "length": 12345
}
```

## Notes

- Content longer than 8000 characters is paged. Continue with the same URL, the returned `snapshot`, and `offset=next_offset`; stop when `next_offset` is null. This keeps CFO guidance and later Q&A reachable without refetching a different page version. Read the passages needed for the user's question and keep missing sections explicit.
- `captured_at` identifies the retained capture, while `retrieved_at` is the host's current read receipt. Neither is the publisher's release time. A heading with an event date alone does not establish when the transcript was first published.
- `source_result.sha256` references the full original retained by this authorized run for quote verification. It differs from the page `snapshot` and from an uploaded file's SHA; do not interchange them. For a saved call-guidance or call-stream original proof use that current-run source_result reference.
- Dynamically rendered SPA pages may return only skeleton HTML
- Chinese content is supported normally

## Privacy & freshness

- **Third-party dependency:** `read_url` forwards the full target URL
  (including any query string) to the external Jina Reader service
  (`r.jina.ai`). Do **not** pass URLs containing credentials, tokens, or
  private/internal addresses — they would leave this host.
- **Caching/staleness:** results may be a cached snapshot, not live data.
  When stale, the JSON includes `"cached": true`; pass `no_cache=true` to
  force a fresh fetch (slower). Use `no_cache=true` only when a prior result
  explicitly reported `"cached": true` or the task genuinely requires newer
  data. Do **not** use it merely because context compaction removed a prior
  payload or because that payload was restored by replay; in that case consume
  the restored evidence and continue the analysis.
- **Bash fallback caveat:** if a site blocks the reader (e.g. HTTP 451) a
  manual `bash + requests` fetch is possible, but it **bypasses this
  tool's URL safety guard and the Jina layer** — use sparingly and never
  for internal/authenticated URLs.

## Common Usage

### Read API Documentation
```
read_url(url="https://tushare.pro/document/2?doc_id=27")
```

### Read Technical Articles
```
read_url(url="https://blog.example.com/quantitative-trading-guide")
```

### Retrieve GitHub Project Information
```
read_url(url="https://github.com/PaddlePaddle/PaddleOCR")
```
