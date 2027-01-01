"""Versioned quarterly material collection and extractive evidence grids."""

from datetime import UTC, date, datetime, timedelta
import json
import re
from pydantic import Field, model_validator
from .thesis_case import _Model, Text, _ref, FACTS
from .thesis_review import instant
from .trained import digest
from .updates import _subject
from src.portfolio.paper_book import Marks

QUARTER = "quarter-material/v1"
GRID = "evidence-grid/v1"
DOCS = ("call-stream/v1", FACTS, "filing-section/v1", "call-guidance/v1", "news-editions/v1", QUARTER)


class Material(_Model):
    kind: Text
    source: Text
    version: Text
    published: Text | None = Field(default=None, description="Verified publication instant with timezone, or null when the original provides only a date. Never invent midnight.")
    published_date: Text | None = Field(default=None, description="Original publication date YYYY-MM-DD, if its exact instant is unknown.")
    received: Text
    excerpt: str = Field(min_length=1, max_length=24000)
    partial: bool = False

    @model_validator(mode="before")
    @classmethod
    def publication_precision(cls, value):
        if not isinstance(value, dict):
            return value
        result = dict(value)
        raw = result.get("published")
        if raw == "unknown":
            result["published"] = None
        elif isinstance(raw, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            day = date.fromisoformat(raw).isoformat()
            if result.get("published_date") not in (None, day):
                raise ValueError("conflicting material publication date precision")
            result.update(published=None, published_date=day)
        return result


class Quarter(_Model):
    instrument: Text
    period_end: Text = Field(description="Issuer fiscal period end, YYYY-MM-DD, from the original filing index.")
    due: Text = Field(description="User's material-check deadline as an ISO timestamp with a timezone offset.")
    required: list[Text] = Field(min_length=1, max_length=12, description=(
        "Required kinds, usually filing, release, call. Missing kinds remain explicit; do not postpone saving until all exist."
    ))
    cik: str = Field(default="", description=(
        "For a US issuer, numeric SEC CIK from get_sec_filings. The service fetches matching original 10-Q/10-K "
        "materials itself with original acceptance and current receipt. Use local=[] initially; do not page the entire filing first."
    ))
    local: list[Material] = Field(default_factory=list, max_length=12)
    previous: Text | None = None


def collect(store, idea, data):
    """Resolve SEC submissions before acquiring the project note lock."""
    from backtest.loaders.sec_edgar_client import get_submissions, get_primary_document
    from src.tools._sec_filing_text import _blocks
    from requests import RequestException

    d = Quarter.model_validate(data)
    _subject(idea, d.instrument)
    if idea.kind != "hypothesis" or date.fromisoformat(d.period_end) > instant(d.due).date():
        raise ValueError("select issuer and a quarter before the material deadline")
    old = {}
    if d.previous:
        prev = json.loads(_ref(store, idea, d.previous, QUARTER).content)
        if any(prev["input"][k] != data[k] for k in ("instrument", "period_end")):
            raise ValueError("different issuer or period")
        old = {(r["kind"], r["version"]): r for r in prev["result"]["materials"]}
    fetched = []
    error = None
    if d.cik:
        if not re.fullmatch(r"[0-9]{1,10}", d.cik) or not d.instrument.endswith(".US"):
            raise ValueError("SEC requires a US listing and numeric CIK")
        try:
            index = get_submissions(d.cik)
            if d.instrument[:-3] not in index["tickers"] or int(index["cik"]) != int(d.cik):
                raise ValueError("CIK and issuer differ")
            recent = index["filings"]["recent"]
            for i, period in enumerate(recent["reportDate"]):
                if period != d.period_end or recent["form"][i] not in ("10-Q", "10-K", "10-Q/A", "10-K/A"):
                    continue
                accession = recent["accessionNumber"][i]
                if ("filing", accession) in old:
                    continue
                url = f"https://www.sec.gov/Archives/edgar/data/{int(d.cik)}/{accession.replace('-', '')}/{recent['primaryDocument'][i]}"
                html = get_primary_document(url)
                body = "\n".join(t for t, _, link in _blocks(html) if not link and len(t) > 100)
                fetched.append(
                    Material(
                        kind="filing",
                        version=accession,
                        source=url,
                        published=recent["acceptanceDateTime"][i],
                        received=datetime.now(UTC).isoformat(),
                        excerpt=body[:10000],
                        partial=True,
                    )
                )
                if len(fetched) >= 3:
                    break
        except (RequestException, OSError, TimeoutError) as exc:
            error = (
                "permission"
                if getattr(getattr(exc, "response", None), "status_code", 0) in (401, 403)
                else "source_unavailable"
            )
    return dict(**data, imported=[v.model_dump() for v in fetched], issue=error)


def quarter(store, idea, data):
    """Keep original receipts and report missing, late and corrected materials."""
    from src.tools.doc_reader_tool import _truncate

    d = Quarter.model_validate({k: v for k, v in data.items() if k not in ("imported", "issue")})
    data.update(d.model_dump())
    _subject(idea, d.instrument)
    items = {}
    if d.previous:
        prior = json.loads(_ref(store, idea, d.previous, QUARTER).content)
        items = {(r["kind"], r["version"]): r for r in prior["result"]["materials"]}
    added = []
    for m in [*d.local, *(Material.model_validate(v) for v in data.get("imported", []))]:
        received = instant(m.received)
        published = instant(m.published) if m.published else None
        published_day = date.fromisoformat(m.published_date) if m.published_date else None
        # A date-only label has no known zone. Reject dates that cannot yet
        # exist even at UTC+14, without silently treating the label as UTC.
        if (
            received > datetime.now(UTC)
            or published and published > received
            or published_day and published_day > (received + timedelta(hours=14)).date()
            or published_day and published and published_day != published.date()
            or not m.excerpt.strip()
        ):
            raise ValueError("check publication and receipt times")
        k = m.kind, m.version
        if k in items:
            if any(items[k].get(f) != getattr(m, f) for f in ("published", "published_date", "source", "excerpt")):
                raise ValueError("assign a new version to a correction")
            continue
        if _truncate(m.excerpt)[1]:
            raise ValueError("select a shorter cited passage")
        items[k] = m.model_dump()
        added.append(k)
    rows = []
    for kind in dict.fromkeys([*d.required, *(k[0] for k in items)]):
        versions = [v for (t, _), v in items.items() if t == kind]
        clock = "received" if any(not v.get("published") for v in versions) else "published"
        versions.sort(key=lambda v: (instant(v[clock]), v["version"]))
        last = versions[-1] if versions else {}
        rows.append(
            dict(
                kind=kind,
                versions=len(versions),
                version=last.get("version"),
                source=last.get("source"),
                published=last.get("published"),
                published_date=last.get("published_date"),
                received=last.get("received"),
                clock=clock,
                time_issue="unknown_publication_time" if last and not last.get("published") else None,
                late=instant(last["received"]) > instant(d.due) if last else None,
                partial=last.get("partial"),
                issue=data.get("issue") if kind == "filing" else None,
                status="missing" if not versions else "corrected" if len(versions) > 1 else "received",
            )
        )
    return dict(
        rows=rows,
        materials=list(items.values()),
        added=added,
        status="incomplete" if any(r["issue"] or not r["versions"] for r in rows) else "complete",
    )


def document(store, idea, ref):
    rev = store.get_revision(ref)
    if not rev or rev.project_id != idea.project_id or rev.schema not in DOCS:
        raise ValueError("select project source revisions")
    doc = json.loads(rev.content)
    d = doc.get("input", doc)
    return rev, d.get("instrument", d.get("subject")), doc, d


def passages(schema, doc, d, at):
    from .disclosure import _paragraphs

    if schema == FACTS:
        for s in d["sources"]:
            if (
                not s.get("retrieved_at")
                or not s.get("available_at")
                or max(instant(s["retrieved_at"]), instant(s["available_at"])) > at
            ):
                continue
            for f in d["facts"]:
                if f["source_id"] == s["id"] and f["verification_status"] == "verified":
                    yield dict(
                        published=s["available_at"],
                        received=s["retrieved_at"],
                        quote=s.get("excerpt", ""),
                        metric=f["metric"],
                        value=f["value"],
                        locator=s["id"],
                        source=s["url"],
                        unit=f["unit"],
                        currency=f.get("currency"),
                    )
        return
    if schema in ("call-guidance/v1", "call-stream/v1"):
        lines = d["passages"]
        if schema == "call-guidance/v1":
            usable = {r["index"] for r in doc["result"]["rows"]
                      if r.get("reader_check") in (None, "provided_excerpt", "verified")}
            lines = [p for i, p in enumerate(lines) if i in usable]
        if schema == "call-stream/v1":
            lines = {p["locator"]: p for p in doc["result"]["history"] if instant(p["retrieved"]) <= at}.values()
        for p in lines:
            if p.get("status") == "partial" or p.get("reader_check") not in (None, "provided_excerpt", "verified"):
                continue
            if instant(p["retrieved"]) <= at and p["quote"] and p["quote"] in p["excerpt"]:
                yield dict(
                    published=p["published"],
                    received=p["retrieved"],
                    quote=p["quote"],
                    locator=p["locator"],
                    speaker=p["speaker"],
                    role=p["role"],
                    source=p["source"],
                    version=p["revision"],
                )
        return
    if schema == "filing-section/v1":
        parts = [
            dict(**d, received=d["retrieved_at"], published=d["available_at"], source=d["url"], version=d["section"])
        ]
    elif schema == QUARTER:
        parts = doc["result"]["materials"]
    else:
        parts = [dict(**r, source=d["source"]) for r in doc["result"]["editions"]]
    visible = {}
    for p in parts:
        if instant(p["received"]) > at or p.get("published") and instant(p["published"]) > at:
            continue
        k = p.get("kind", "body")
        visible.setdefault(k, []).append(p)
    for versions in visible.values():
        clock = "received" if any(not p.get("published") for p in versions) else "published"
        p = max(versions, key=lambda p: (instant(p[clock]), p["version"]))
        if p.get("status") == "withdrawn":
            continue
        for i, line in enumerate(_paragraphs(p)):
            yield dict(
                published=p.get("published"),
                published_date=p.get("published_date"),
                received=p["received"],
                clock=clock,
                time_issue=["unknown_publication_time"] if not p.get("published") else [],
                quote=line,
                locator=f"{p['version']}#{i + 1}",
                source=p["source"],
                version=p["version"],
            )


class Question(_Model):
    question: Text
    terms: list[Text] = Field(min_length=1, max_length=20)
    metric: str = ""


class Grid(_Model):
    revisions: list[Text] = Field(min_length=1, max_length=40)
    questions: list[Question] = Field(min_length=1, max_length=12)
    as_of: Text
    previous: Text | None = None
    edits: dict[str, Text] = Field(default_factory=dict)


def grid(store, idea, data):
    """Extract cited sentences or verified facts. Edits never overwrite citations."""
    d = Grid.model_validate(data)
    at = instant(d.as_of)
    if len(set(d.revisions)) != len(d.revisions) or len({q.question for q in d.questions}) != len(d.questions):
        raise ValueError("duplicate sources or questions")
    old = {}
    if d.previous:
        prior = json.loads(_ref(store, idea, d.previous, GRID).content)["result"]
        old = {r["key"]: r for r in prior["rows"]}
    rows = []
    for n, ref in enumerate(d.revisions):
        rev, symbol, doc, entry = document(store, idea, ref)
        evidence = list(passages(rev.schema, doc, entry, at))
        for q in d.questions:
            key = digest([ref, q.model_dump(), evidence])
            if key in old:
                row = dict(old[key], reused=True)
            else:
                hits = [
                    p
                    for p in evidence
                    if (not q.metric or p.get("metric") == q.metric)
                    and (q.metric or any(w.casefold() in p["quote"].casefold() for w in q.terms))
                ]
                answers = [p for p in hits if p.get("role") != "analyst"]
                neg = {bool(re.search(r"\b(no|not|never|denied)\b|并未|没有|并非", p["quote"], re.I)) for p in answers}
                status = (
                    "conflict"
                    if len(neg) > 1 or len({p.get("value") for p in answers}) > 1
                    else "verified"
                    if answers
                    else "question"
                    if hits
                    else "missing"
                )
                row = dict(
                    key=key,
                    revision=ref,
                    idea=rev.idea_id,
                    symbol=symbol,
                    question=q.question,
                    answer=[p["quote"] for p in answers[:3]],
                    evidence=hits[:5],
                    status=status,
                    reused=False,
                    value=answers[0].get("value") if status == "verified" else None,
                )
                if d.previous:
                    prev = next(
                        (
                            x
                            for x in old.values()
                            if x.get("slot") == n and x["symbol"] == symbol and x["question"] == q.question
                        ),
                        None,
                    )
                    if prev and prev.get("manual"):
                        row.update(manual=prev["manual"], needs_review=True)
            if key in d.edits:
                row.update(manual=d.edits[key], needs_review=False)
            rows.append(dict(row, slot=n))
    if set(d.edits) - {r["key"] for r in rows}:
        raise ValueError("refresh the grid before editing")
    return dict(
        rows=rows, recomputed=sum(not r["reused"] for r in rows), version=digest([q.model_dump() for q in d.questions])
    )


class Link(_Model):
    revision: Text = Field(description="Actual saved source revision from this project, such as quarter-material, call-stream, filing-section or financial-facts; not an accession or source label.")
    supplier: Text
    customer: Text
    name: Text = Field(description="Exact counterparty-name fragment present in the cited quotation. Keep supplier/customer as separately verified exchange-qualified listings, not this display name.")
    start: date | None = Field(default=None, strict=False, description="Disclosed relationship validity start YYYY-MM-DD, not the source publication date. If the source gives no validity interval, leave both start and end null.")
    end: date | None = Field(default=None, strict=False, description="Disclosed relationship validity end YYYY-MM-DD, or null together with start. Never invent a contract termination date.")
    locator: str = Field(default="", description="Existing source paragraph locator if known. Otherwise omit it: the host resolves one unique exact quotation inside the pinned source. Multiple matches require selecting a locator.")
    quote: Text
    percent: float | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def validity_interval(self):
        if (self.start is None) != (self.end is None):
            raise ValueError("provide both disclosed relationship dates or leave both null when unknown")
        return self


class Network(_Model):
    instrument: Text
    as_of: Text
    links: list[Link] = Field(min_length=1, max_length=40)
    snapshot_id: str = ""
    paper_account: Text | None = None
    paper_marks: Marks | None = None
    listings: list[dict] = Field(default_factory=list, max_length=100)


def relations(store, idea, data):
    """Validate one-hop statements and reverse lookup, without propagating loss estimates."""
    from src.portfolio.review_history import Listing
    from src.portfolio.review_market import identity
    from src.portfolio.service import PortfolioService

    d = Network.model_validate(data)
    _subject(idea, d.instrument)
    at = instant(d.as_of)
    captured = (
        PortfolioService().review(dict(snapshot_id=d.snapshot_id or None, paper_account=d.paper_account,
                                       paper_marks=d.paper_marks.model_dump(mode="json") if d.paper_marks else None))
        if d.snapshot_id or d.paper_account or d.paper_marks else None
    )
    if captured and instant(captured["as_of"]) > at:
        raise ValueError("future holdings")
    listings = [Listing.model_validate(v) for v in d.listings]

    def resolve(ticker, day):
        if not identity(ticker):
            raise ValueError("use exchange-qualified symbols")
        if not listings:
            return ticker
        options = [v.security for v in listings if v.symbol == ticker and v.start <= day <= v.end]
        if len(options) != 1:
            raise ValueError("ambiguous_listing_interval")
        return options[0]

    rows = []
    selected = resolve(d.instrument, at.date())
    for link in d.links:
        rev, issuer, doc, entry = document(store, idea, link.revision)
        keys = [resolve(v, link.start or at.date()) for v in [link.supplier, link.customer]]
        if (
            issuer not in (link.supplier, link.customer)
            or keys[0] == keys[1]
            or selected not in keys
            or link.start and link.end < link.start
        ):
            raise ValueError("invalid relationship identity")
        matches = list(
            (
                p
                for p in passages(rev.schema, doc, entry, at)
                if (not link.locator or p["locator"] == link.locator)
                and link.quote in p["quote"]
                and link.name in link.quote
                and p.get("role") != "analyst"
            )
        )
        if len(matches) > 1:
            raise ValueError("quotation matches multiple visible source paragraphs; select locator from: "
                             + ", ".join(p["locator"] for p in matches[:10]))
        p = matches[0] if matches else None
        if not p:
            raise ValueError("select a visible exact quotation and counterparty name from the pinned source; "
                             "if its paragraph locator is unknown, omit locator for unique exact matching")
        if link.percent is not None and link.percent not in [float(n) for n in re.findall(r"(\d+(?:\.\d+)?)\s*[%％]", link.quote)]:
            raise ValueError("select a visible quotation and disclosed percentage")
        active = link.start <= at.date() <= link.end if link.start else None
        related = keys[1 - keys.index(selected)]

        def held(key):
            if not captured:
                return None
            return [
                r["id"]
                for r in captured["book"]["rows"]
                if r["symbol"] and resolve(r["symbol"], instant(captured["as_of"]).date()) == key
            ]

        rows.append(
            dict(
                **dict(link.model_dump(mode="json"), locator=p["locator"]),
                issuer=issuer,
                source=p["source"],
                active=active,
                issue="unknown_validity" if active is None else None,
                direct=held(selected),
                related=related,
                holdings=held(related) if active else None,
                potential_holdings=held(related) if active is None else None,
            )
        )
    return dict(rows=rows, status="review", snapshot_id=captured["snapshot_id"] if captured else d.snapshot_id,
                paper_account=d.paper_account, holdings_as_of=captured["as_of"] if captured else None)
