"""Import one issuer-bound SEC item as immutable project source material."""

import json
import re

from backtest.loaders import sec_edgar_client as sec

from .research_schemas import SECTION
from .store import now_iso
from .thesis_review import instant


def filing_section(store, idea, payload):
    """Resolve a selected SEC accession and item without copying model text.

    Args:
        store: Project store used for the first receipt and immutable content.
        idea: Owning hypothesis with its authorized issuer universe.
        payload: Exactly subject, sec_accession and item from the SEC index.

    Returns:
        The existing filing-section source shape with original visible passages.

    Raises:
        ValueError: The issuer, source, chronology or selected item is uncertain.
    """
    from requests import RequestException
    from src.tools.sec_filings_tool import _parse_filings
    from src.tools._sec_filing_text import iter_passages, item_number

    if set(payload) != {"subject", "sec_accession", "item"}:
        raise ValueError("Supply only subject, sec_accession and item. Keep manual source excerpts in a separate revision.")
    symbol, accession = payload["subject"], payload["sec_accession"]
    if (idea.kind != "hypothesis" or not isinstance(symbol, str)
            or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}\.US", symbol)
            or idea.instruments and symbol not in idea.instruments):
        raise ValueError("choose a qualified US issuer inside this hypothesis")
    if not isinstance(accession, str) or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        raise ValueError("choose the issuer's indexed SEC accession")
    item = item_number(payload["item"])
    try:
        cik = sec.cik_for(symbol[:-3])
        if not cik:
            raise ValueError("unknown SEC issuer")
        index = sec.get_submissions(cik)
        if int(index.get("cik", -1)) != int(cik) or symbol[:-3] not in index.get("tickers", []):
            raise ValueError("SEC submissions issuer differs from the selected listing")
        filings = _parse_filings(index, None, cik, accession_number=accession)
        if len(filings) != 1 or filings[0]["form"] not in ("10-Q", "10-K", "10-Q/A", "10-K/A", "8-K", "8-K/A"):
            raise ValueError("choose an indexed issuer HTML filing, not ownership XML or an unrelated accession")
        filing = filings[0]
        if not filing.get("accepted_at") or not filing.get("document_url"):
            raise ValueError("filing lacks a precise SEC acceptance or primary document URL")
        html = sec.get_primary_document(filing["document_url"])
    except RequestException as exc:
        raise ValueError("SEC source unavailable. Retry later or import an authorized dated local original.") from exc
    received = now_iso()
    if instant(filing["accepted_at"]) > instant(received):
        raise ValueError("filing is not yet available at the receipt time")
    # The primary document is immutable here. Paging the Agent view would
    # reparse the entire filing once per four passages.
    body = "\n".join(text for _, text in iter_passages(html, item))
    if not body.strip():
        raise ValueError("selected item has no readable original passages")
    result = dict(subject=symbol, section="Item " + item, url=filing["document_url"],
                  available_at=filing["accepted_at"], retrieved_at=received,
                  method="SEC indexed primary HTML / item passages", excerpt=body, complete=True)
    # Keep the first actual receipt on retry. A same-accession source rewrite is
    # a conflict, never a fresh revision masquerading as the original filing.
    for revision in store.list_notes(idea.project_id):
        if revision.idea_id != idea.idea_id or revision.schema != SECTION:
            continue
        prior = json.loads(revision.content).get("input", {})
        if (prior.get("subject"), prior.get("url"), prior.get("section"), prior.get("method")) != (
                symbol, result["url"], result["section"], result["method"]):
            continue
        if any(prior.get(key) != result[key] for key in ("available_at", "excerpt", "complete")):
            raise ValueError("indexed source content differs from its saved original. Keep the prior evidence and verify the SEC edition.")
        return prior
    return result
