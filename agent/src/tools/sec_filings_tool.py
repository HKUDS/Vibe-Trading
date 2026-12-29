"""Read-only U.S. SEC filing index, cited document excerpts and XBRL series.

The U.S. SEC publishes free, no-auth JSON for every reporting company: a recent
filing index (10-K / 10-Q / 8-K and friends) and the full set of XBRL financial
concepts the company has reported. This tool wraps both behind the project's
BaseTool contract and the frozen, IP-throttled SEC client so the agent never
hits ``sec.gov`` un-throttled and never re-implements provider plumbing.

The tool can return:

* a list of recent filings (optionally filtered to one ``form`` such as 10-K),
  each with accession number, filing/report dates, and the primary document URL.
  Timezone-aware SEC acceptance timestamps are included when available;
* bounded passages from one indexed HTML document when an accession is selected;
* when ``metric`` is given, the reported time series for a single us-gaap
  concept (e.g. ``Revenues``, ``NetIncomeLoss``) drawn from XBRL companyfacts.

Markets: United States only. A ticker that the SEC table does not list returns
an error envelope.
"""

from __future__ import annotations


import json
import re
from datetime import datetime
from functools import partial
from typing import Any, Dict, List, Optional

from backtest.loaders import sec_frames
from backtest.loaders.sec_edgar_client import (
    cik_for,
    get_company_facts,
    get_primary_document,
    get_submissions,
)
from src.tools._result_paging import clamp_limit
from src.tools.tool_errors import tool_error as _error
from src.agent.tools import BaseTool
from src.data_gateway.reads import public_data_read
from src.tools._result_paging import fit_records
from src.tools._sec_filing_text import extract_excerpts, item_number
from src.utils.numeric import optional_float as _to_number

# Hard caps so a long filing history or metric series cannot bloat the payload.
_MAX_LIMIT = 40
_DEFAULT_LIMIT = 20
_clamp_limit = partial(clamp_limit, default=_DEFAULT_LIMIT, maximum=_MAX_LIMIT)
SEC_RECENT_INDEX_LIMITATION = (
    f"SEC acquisition reads at most {_MAX_LIMIT} recent submissions matching each form. "
    "Pagination stays inside that window and cannot reach older SEC submissions index files."
)

# SEC primary-document URLs are built from the un-padded CIK + the accession
# number with its dashes stripped.
_DOC_BASE = "https://www.sec.gov/Archives/edgar/data"


class SecFilingsTool(BaseTool):
    """List filings, read one selected filing, or look up an XBRL metric series."""

    name = "get_sec_filings"
    description = (
        "Fetch U.S. SEC EDGAR data for a public company: a list of recent "
        "filings (10-K / 10-Q / 8-K, etc.) with accession number, filing and "
        "report dates, and the primary-document URL; or, when 'metric' is given, "
        "the reported XBRL us-gaap financial series for that concept (e.g. "
        "Revenues, NetIncomeLoss, Assets). Pass a listed accession_number to "
        "read citable excerpts from that filing, optionally scoped to an SEC item. "
        "Markets: United States only. "
        'Example: {"ticker": "AAPL", "form": "10-K", "limit": 5}.'
    )
    catalog_summary = (
        "Fetch SEC EDGAR filing lists, XBRL financial series and citable filing excerpts for "
        "US-listed companies only."
    )
    parameters = {
        "type": "object",
        "properties": {
            "ticker": {
                "type": "string",
                "description": (
                    "U.S. equity ticker, case-insensitive (e.g. 'AAPL', 'msft'). "
                    "Resolved to a CIK via the SEC company-tickers table."
                ),
            },
            "form": {
                "type": "string",
                "description": (
                    "Optional SEC form type to filter the filing list, "
                    "case-insensitive (e.g. '10-K', '10-Q', '8-K'). Omit to "
                    "return all recent forms."
                ),
            },
            "metric": {
                "type": "string",
                "description": (
                    "Optional XBRL us-gaap concept name (e.g. 'Revenues', "
                    "'NetIncomeLoss', 'Assets'). When set, the response also "
                    "carries the reported time series for that concept."
                ),
            },
            "accession_number": {
                "type": "string",
                "description": "Read HTML or Form 4/4-A ownership XML by indexed accession. Amendments require a verified original.",
            },
            "item": {
                "type": "string",
                "description": "Optional SEC item number within the selected filing, e.g. '1A' or '2.02'.",
            },
            "find": {
                "type": "string",
                "description": "Literal in indexed HTML passages, e.g. Intelligent Cloud. Omit find with source_offset as offset for context.",
            },
            "offset": {
                "type": "integer",
                "description": (
                    "Zero-based index of the first filing, or the first passage "
                    "within the selected document or item. Pass paging.next_offset "
                    "with the same selection to continue."
                ),
            },
            "limit": {
                "type": "integer",
                "description": (
                    f"Maximum number of most-recent filings and metric points to "
                    f"return (1-{_MAX_LIMIT}). Defaults to {_DEFAULT_LIMIT}. "
                    "Document pages return up to four passages."
                ),
                "default": _DEFAULT_LIMIT,
            },
        },
        "required": ["ticker"],
    }

    @public_data_read()
    def execute(self, **kwargs: Any) -> str:
        """Resolve the ticker and return indexed filings, facts or a cited excerpt.

        Args:
            **kwargs: ``ticker`` (required U.S. symbol), optional ``form`` filter,
                optional ``metric`` (us-gaap concept), ``limit`` and ``offset``.
                Supply ``accession_number`` for document mode and optionally
                ``item`` to select a numbered section.

        Returns:
            A JSON string envelope. On success:
            ``{"ok": true, "market": "US", "source": "sec_edgar",
            "paging": {...}, "data": {"ticker", "cik", "filings": [...],
            "metric": {...}}}`` (``metric`` present only when requested).
            ``filings`` is paged: read ``paging.next_offset`` to continue.
            Document results carry ``data.filing``, ``data.excerpts`` and
            ``data.truncated`` for the selected document or item. Continue with
            the top-level ``paging.next_offset``.
            On failure:
            ``{"ok": false, "error": str}``.
        """
        ticker = kwargs.get("ticker")
        if not isinstance(ticker, str) or not ticker.strip():
            return _error("'ticker' is required and must be a non-empty U.S. symbol")
        ticker = ticker.strip().upper()

        form = kwargs.get("form")
        form_filter = form.strip().upper() if isinstance(form, str) and form.strip() else None

        metric = kwargs.get("metric")
        metric_name = metric.strip() if isinstance(metric, str) and metric.strip() else None

        accession = kwargs.get("accession_number")
        item = kwargs.get("item")
        find = kwargs.get("find")
        if find is not None:
            if not accession or not isinstance(find, str) or not 1 <= len(find.strip()) <= 120:
                return _error("find requires accession_number and a literal of 1-120 characters")
            find = find.strip()
        if accession is not None:
            if not isinstance(accession, str) or not re.fullmatch(
                r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession
            ):
                return _error(
                    "accession_number must be a dashed SEC accession from the filing index"
                )
            if metric_name:
                return _error(
                    "Request the filing document and XBRL metric in separate calls"
                )
        if item is not None:
            if accession is None:
                return _error("item requires accession_number")
            try:
                item = item_number(item)
            except ValueError as exc:
                return _error(str(exc))

        limit = _clamp_limit(kwargs.get("limit", _DEFAULT_LIMIT))
        try:
            offset = max(int(kwargs.get("offset") or 0), 0)
        except (TypeError, ValueError, OverflowError):
            return _error("offset must be an integer")

        try:
            cik = cik_for(ticker)
        except Exception as exc:  # noqa: BLE001 - surface any fetch failure as envelope
            return _error(f"SEC ticker lookup failed: {exc}")
        if not cik:
            return _error(f"ticker '{ticker}' not found in the SEC company table (US only)")

        try:
            submissions = get_submissions(cik)
        except Exception as exc:  # noqa: BLE001 - surface any fetch failure as envelope
            return _error(f"SEC submissions request failed: {exc}")

        filings = _parse_filings(
            submissions, form_filter, cik, accession_number=accession
        )
        if accession is not None:
            if not filings:
                return _error(
                    f"Accession {accession} was not found in the matching recent filings for {ticker}"
                )
            filing = filings[0]
            citation = {
                key: filing[key]
                for key in ("form", "filing_date", "accession_number", "document_url", "accepted_at")
                if key in filing
            }
            data = {"ticker": ticker, "cik": cik, "filing": citation, "item": item}
            qualified = ticker if ticker.endswith(".US") else ticker + ".US"
            hints = {}
            if citation["form"] in ("10-Q", "10-K", "10-Q/A", "10-K/A"):
                hints["project_hint"] = (
                    "For requested structured financial records, use the existing hypothesis idea_id, not project_id: "
                    "project_write(action=research,id=idea_id,config={schema:financial-facts/v1,input:{subject:"
                    + qualified + ",sec_accession:" + accession + "}}). "
                    "This reads this exact filing's income, cash flow, balance points and diluted shares when reported. "
                    "It retains quarterly versus YTD units. Reimport if an older snapshot lacks balance fields; "
                    "do not recreate them through metric-window or full-document paging."
                )
            if citation["form"] in ("10-Q", "10-K", "10-Q/A", "10-K/A", "8-K", "8-K/A"):
                hints["material_hint"] = (
                    "To save an original SEC item for comparison or an evidence matrix use "
                    "project_write(action=research,id=idea_id,config={schema:filing-section/v1,input:{subject:"
                    + qualified + ",sec_accession:" + accession + ",item:"
                    + (item or "the selected SEC item number") + "}}). "
                    "The service preserves the full selected item, first receipt and SEC acceptance without copying its pages."
                )
            try:
                if not citation["document_url"]:
                    raise ValueError(
                        "The submissions index has no primary document URL"
                    )
                if not citation["filing_date"] or not citation["form"]:
                    raise ValueError(
                        "The submissions index lacks the form or filing date required for a citation"
                    )
                if citation["form"] in ("4", "4/A"):
                    from src.projects.updates import indexed_ownership
                    from src.tools._result_paging import page_metadata

                    if find or item is not None:
                        raise ValueError("Omit item for ownership transactions" if not find else
                                         "find only applies to HTML filings")
                    _, ownership, raw = indexed_ownership(ticker, cik, citation)
                    rows = ownership.pop("rows")
                    page = rows[offset:offset + min(10, limit)]
                    data.update(ownership=dict(ownership, rows=page), xml_url=raw)
                    hints["project_hint"] = (
                        "For a requested reusable ownership record, use the existing hypothesis idea_id: "
                        "project_write(action=research,id=idea_id,config={schema:ownership/v1,input:{instrument:"
                        + qualified + ",sec_accession:" + accession + "}}). "
                        "The service imports this indexed XML and original acceptance; read back its actual revision ID."
                    )
                    hints["reaction_hint"] = (
                        "If the user asks for a saved event-reaction study, first save that ownership record, "
                        "then discover project(action=research,query=event-reaction/v1). Supply the returned "
                        "ownership revision, qualified instrument/benchmark and market_result from one complete "
                        "daily get_market_data receipt. The host derives paired returns and first later session; "
                        "do not hand-assemble Series/DataFrame arrays or treat the trade date as publication."
                    )
                    return json.dumps(dict(ok=True, market="US", source="sec_edgar",
                                           paging=page_metadata(len(rows), offset, len(page)), data=data, **hints))
                html = get_primary_document(citation["document_url"])
                document = extract_excerpts(html, item, offset=offset, limit=limit, find=find)
                if find:
                    data["find"] = find
                data.update(
                    excerpts=document["excerpts"], truncated=document["truncated"]
                )
            except (
                Exception
            ) as exc:  # noqa: BLE001 - preserve the filing citation on read failure
                return json.dumps(
                    {
                        "ok": False,
                        "source": "sec_edgar",
                        "error": str(exc),
                        "data": data,
                        **hints,
                    }
                )
            return json.dumps(
                {
                    "ok": True,
                    "market": "US",
                    "source": "sec_edgar",
                    "paging": document["paging"],
                    "data": data,
                    **hints,
                },
                ensure_ascii=False,
            )

        metric_block: Dict[str, Any] | None = None
        if metric_name is not None:
            try:
                facts = get_company_facts(cik)
            except Exception as exc:  # noqa: BLE001 - surface any fetch failure as envelope
                return _error(f"SEC companyfacts request failed: {exc}")
            metric_block = _parse_metric(facts, metric_name, limit)

        # The filing index is the bulk of this envelope — 12,077 of 12,190
        # characters for a bare AAPL call, i.e. the default request already
        # overflowed the result budget and lost its tail without saying so.
        def _build(page: List[Any], paging: Dict[str, Any]) -> Dict[str, Any]:
            data: Dict[str, Any] = {"ticker": ticker, "cik": cik, "filings": page}
            if metric_block is not None:
                data["metric"] = metric_block
            if any(f.get("form") in ("10-Q", "10-K", "10-Q/A", "10-K/A") for f in page):
                data["project_hint"] = (
                    "For requested structured facts use project_write action=research with idea id, "
                    "config.schema=financial-facts/v1 and input={subject:qualified symbol,sec_accession:accession_number}. "
                    "One filing per revision. No need to page the entire filing."
                )
            return {
                "ok": True,
                "market": "US",
                "source": "sec_edgar",
                "paging": paging,
                "data": data,
            }

        return fit_records(filings, offset, _build, max_records=limit)


def _parse_filings(
    submissions: Any,
    form_filter: Optional[str],
    cik: str,
    *,
    accession_number: str | None = None,
) -> List[Dict[str, Any]]:
    """Extract recent filings from a submissions payload, newest first.

    The SEC submissions document stores the recent filing index as parallel
    arrays under ``filings.recent`` (``form``, ``accessionNumber``,
    ``filingDate``, ``reportDate``, ``primaryDocument``, ...). A row whose form
    does not match ``form_filter`` is skipped; a malformed row never aborts the
    batch.

    Args:
        submissions: Decoded submissions JSON.
        form_filter: Upper-cased form type to keep, or ``None`` for all forms.
        cik: The company CIK, used to build primary-document URLs.
        accession_number: Match this exact accession across the recent index, when supplied.

    Returns:
        A list of normalized filing dicts (already newest-first from the SEC),
        capped at ``_MAX_LIMIT``.
    """
    recent = _recent_block(submissions)
    if recent is None:
        return []

    forms = recent.get("form") or []
    accessions = recent.get("accessionNumber") or []
    filing_dates = recent.get("filingDate") or []
    acceptance_times = recent.get("acceptanceDateTime") or []
    report_dates = recent.get("reportDate") or []
    primary_docs = recent.get("primaryDocument") or []
    descriptions = recent.get("primaryDocDescription") or []

    out: List[Dict[str, Any]] = []
    for idx, raw_form in enumerate(forms):
        form_type = str(raw_form).strip() if raw_form is not None else ""
        if form_filter is not None and form_type.upper() != form_filter:
            continue
        accession = _at(accessions, idx)
        if accession_number is not None and accession != accession_number:
            continue
        row = {
            "form": form_type or None,
            "accession_number": accession,
            "filing_date": _at(filing_dates, idx),
            "report_date": _at(report_dates, idx) or None,
            "primary_document": _at(primary_docs, idx) or None,
            "description": _at(descriptions, idx) or None,
            "document_url": _document_url(cik, accession, _at(primary_docs, idx)),
        }
        accepted = _at(acceptance_times, idx)
        if accepted:
            try:
                if datetime.fromisoformat(accepted).utcoffset() is not None:
                    row["accepted_at"] = accepted
            except ValueError:
                pass  # A malformed source timestamp supplies no intraday availability.
        out.append(row)
        if accession_number is not None or len(out) >= _MAX_LIMIT:
            break
    return out


def _recent_block(submissions: Any) -> Optional[Dict[str, Any]]:
    """Return the ``filings.recent`` mapping from a submissions payload, or ``None``."""
    if not isinstance(submissions, dict):
        return None
    filings = submissions.get("filings")
    if not isinstance(filings, dict):
        return None
    recent = filings.get("recent")
    return recent if isinstance(recent, dict) else None


def _document_url(cik: str, accession: Optional[str], primary_doc: Optional[str]) -> Optional[str]:
    """Build the SEC primary-document URL, or ``None`` when parts are missing.

    Args:
        cik: Padded or un-padded CIK; leading zeros are dropped for the URL.
        accession: Accession number like ``0000320193-23-000106``.
        primary_doc: Primary document filename within the filing.

    Returns:
        A fully-qualified ``sec.gov`` document URL, or ``None``.
    """
    if not accession or not primary_doc:
        return None
    cik_digits = str(cik).lstrip("0") or "0"
    accession_nodash = str(accession).replace("-", "")
    return f"{_DOC_BASE}/{cik_digits}/{accession_nodash}/{primary_doc}"


def _parse_metric(facts: Any, metric_name: str, limit: int) -> Dict[str, Any]:
    """Extract one us-gaap concept's reported series from a companyfacts payload.

    XBRL companyfacts nest as ``facts.us-gaap.<Concept>.units.<Unit>`` -> a list
    of points (``{start?, end, val, fy, fp, form, accn, filed, frame?}``). We
    surface the most populated unit, deduplicated to one point per ``(start,
    end)`` span, sorted oldest first and truncated to the most recent ``limit``.
    Each point carries its span so a year-to-date frame can never be read as a
    quarter.

    Args:
        facts: Decoded companyfacts JSON.
        metric_name: The us-gaap concept name to look up.
        limit: Maximum number of most-recent points to return.

    Returns:
        ``{"concept", "unit", "label", "points": [...]}``; ``unit`` and
        ``points`` are empty when the concept is absent or carries no data.
    """
    base: Dict[str, Any] = {"concept": metric_name, "unit": None, "label": None, "points": []}
    if not isinstance(facts, dict):
        return base
    gaap = (facts.get("facts") or {}).get("us-gaap")
    if not isinstance(gaap, dict):
        return base
    concept = gaap.get(metric_name)
    if not isinstance(concept, dict):
        return base

    base["label"] = concept.get("label")
    units = concept.get("units")
    if not isinstance(units, dict) or not units:
        return base

    unit_key, rows = sec_frames.pick_unit(units)
    base["unit"] = unit_key

    points = [p for p in (_normalize_point(r) for r in rows) if p is not None]
    # A period is filed once and then repeated as a comparative in every later
    # filing, so keeping each vintage both inflates the series and pushes real
    # history out of ``limit``. Identity is the ``(start, end)`` span; the
    # newest filing wins so a restatement is what surfaces.
    latest: Dict[tuple[Any, Any], Dict[str, Any]] = {}
    for point in points:
        key = (point["start"], point["end"])
        prior = latest.get(key)
        if prior is None or str(point["filed"] or "") >= str(prior["filed"] or ""):
            latest[key] = point
    points = sorted(
        latest.values(),
        key=lambda point: (str(point["end"] or ""), str(point["start"] or "")),
    )
    base["points"] = points[-limit:] if limit > 0 else points
    return base


def _normalize_point(row: Any) -> Optional[Dict[str, Any]]:
    """Map one XBRL fact row to our metric point, or ``None`` if unusable.

    A row without both a value and an end date carries no signal and is dropped.

    Args:
        row: One element of a unit's fact list.

    Returns:
        ``{end, val, start, period_days, period_type, filed, fiscal_year,
        fiscal_period, form, accession, frame}`` or ``None``.
    """
    if not isinstance(row, dict):
        return None
    end = row.get("end")
    val = _to_number(row.get("val"))
    if not end and val is None:
        return None
    days = sec_frames.span_days(row)
    return {
        "end": end,
        "val": val,
        # Without the span a nine-month year-to-date figure is indistinguishable
        # from the quarter ending the same day, and both are reported under the
        # same fiscal_period on the same 10-Q.
        "start": row.get("start"),
        "period_days": days,
        "period_type": sec_frames.classify_span(days),
        "filed": row.get("filed"),
        "fiscal_year": row.get("fy"),
        "fiscal_period": row.get("fp"),
        "form": row.get("form"),
        "accession": row.get("accn"),
        "frame": row.get("frame"),
    }


def _at(seq: Any, idx: int) -> Optional[str]:
    """Return ``seq[idx]`` as a stripped string, or ``None`` when out of range/empty."""
    if not isinstance(seq, list) or idx >= len(seq):
        return None
    value = seq[idx]
    if value is None:
        return None
    text = str(value).strip()
    return text or None
