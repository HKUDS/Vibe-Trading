"""Versioned local announcements, ownership filings and dated screen evidence."""

from datetime import date, datetime, UTC
import json
from typing import Literal
from pydantic import Field
from .thesis_case import Text, _Model
from .thesis_review import instant
from .trained import digest


def _subject(idea, symbol):
    if idea.instruments and symbol not in idea.instruments:
        raise ValueError("instrument outside idea")


class Edition(_Model):
    version: Text
    published: Text | None = Field(default=None, description="Exact public timestamp with zone; null if not available.")
    published_date: Text | None = Field(default=None, description="Original date-only label, without inventing a time.")
    received: Text
    status: Literal["initial", "update", "withdrawn", "observed"]
    excerpt: Text


class News(_Model):
    instrument: Text
    source: Text
    event: Text
    editions: list[Edition] = Field(min_length=1, max_length=100)
    cutoffs: list[Text] = Field(min_length=1, max_length=100)


def news(store, idea, data):
    """Keep both publisher chronology and the view possible on this device."""
    from src.tools.stock_news_tool import _snippet

    d = News.model_validate(data)
    _subject(idea, d.instrument)
    def timed(v):
        if v.published and len(v.published) == 10:
            day = date.fromisoformat(v.published).isoformat()
            if v.published_date and v.published_date != day:
                raise ValueError("publication date conflicts with the source label")
            v = v.model_copy(update=dict(published=None, published_date=day))
        if v.published_date:
            date.fromisoformat(v.published_date)
        received = instant(v.received)
        if received > datetime.now(UTC) or v.published and instant(v.published) > received:
            raise ValueError("conflicting edit or invalid time")
        return v

    known = {}
    for note in store.list_notes(idea.project_id):
        if note.schema == "news-editions/v1" and note.idea_id == idea.idea_id:
            old = News.model_validate(json.loads(note.content)["input"])
            if (d.instrument, d.source, d.event) == (old.instrument, old.source, old.event):
                known.update({v.version: timed(v) for v in old.editions})
    for raw in d.editions:
        v = timed(raw)
        if v.version in known:
            old = known[v.version]
            # A replay may express the same instant with a different UTC offset.
            original = {"received": old.received}
            if (
                old.published
                and v.published
                and instant(v.published) == instant(old.published)
            ):
                original["published"] = old.published
            backdated = instant(v.received) < instant(old.received)
            if backdated or v.model_copy(update=original) != old:
                raise ValueError("conflicting edit or earlier receipt for the same version")
        else:
            known[v.version] = v
    history = sorted(known.values(), key=lambda v: instant(v.received))
    precise = sorted((v for v in history if v.published), key=lambda v: instant(v.published))
    if len({instant(v.published) for v in precise}) != len(precise) or any(v.status == "initial" for v in precise[1:]):
        raise ValueError("ambiguous news history")
    gaps = [dict(version=v.version, reason="unknown_publication_time", published_date=v.published_date)
            for v in history if not v.published]

    def pick(cutoff, field):
        if field == "published":
            from datetime import timedelta

            if any(not v.published and (not v.published_date
                   or date.fromisoformat(v.published_date) <= cutoff.date() + timedelta(days=1)) for v in history):
                return None
            visible = [v for v in precise if instant(v.published) <= cutoff]
        else:
            visible = [v for v in history if instant(v.received) <= cutoff]
        if visible:
            v = visible[-1]
            return dict(version=v.version, status=v.status, excerpt=_snippet(v.excerpt),
                        published=v.published, published_date=v.published_date, received=v.received)

    # Persist normalized precision and the first actual receipt. Repeated deliveries
    # of one unchanged version do not create a second publisher revision.
    data["editions"] = [r.model_dump(exclude_none=True) for r in history]
    return dict(
        status="incomplete" if gaps or not precise or precise[0].status != "initial" else "recorded",
        editions=[r.model_dump() for r in history], gaps=gaps,
        rows=[dict(as_of=c, observed=pick(instant(c), "received"), reconstruction=pick(instant(c), "published"))
              for c in d.cutoffs],
    )


class Filing(_Model):
    accession: str = Field(pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")
    published: Text
    received: Text
    xml: Text
    replaces: Text | None = None


class Ownership(_Model):
    instrument: Text
    cik: str = Field(pattern=r"^[0-9]{1,10}$")
    as_of: Text
    filings: list[Filing] = Field(min_length=1, max_length=20)


class Indexed(_Model):
    instrument: Text
    sec_accession: str = Field(pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")
    replaces: str = ""


def collect_ownership(store, idea, data):
    """Resolve an indexed US filing, preserving the first observed receipt."""
    from src.tools.sec_filings_tool import _parse_filings, cik_for, get_submissions

    request = Indexed.model_validate(data)
    _subject(idea, request.instrument)
    if not request.instrument.endswith(".US"):
        raise ValueError("choose a US issuer")
    ticker = request.instrument[:-3]
    try:
        cik = cik_for(ticker)
        rows = _parse_filings(get_submissions(cik), None, cik, accession_number=request.sec_accession) if cik else []
        if len(rows) != 1:
            raise ValueError("choose one recent SEC accession for this issuer")
        result, _, _ = indexed_ownership(ticker, cik, rows[0])
    except OSError as exc:
        raise ValueError("SEC unavailable. Retry or import the original local XML.") from exc
    entry = result["filings"][0]
    if request.replaces:
        entry["replaces"] = request.replaces
    for note in store.list_notes(idea.project_id):
        if note.idea_id == idea.idea_id and note.schema == "ownership/v1":
            old = json.loads(note.content)["input"]
            if old["instrument"] == request.instrument and old["cik"] == str(cik):
                for prior in old["filings"]:
                    if prior["accession"] == request.sec_accession:
                        entry["received"] = prior["received"]
                        result["as_of"] = old["as_of"]
    return result


def form4(store, idea, data):
    """Keep the raw XML, retaining ambiguous amendments outside eligible totals."""
    d = Ownership.model_validate(data)
    _subject(idea, d.instrument)
    files = list(d.filings)
    for note in store.list_notes(idea.project_id):
        if note.idea_id == idea.idea_id and note.schema == "ownership/v1":
            old = Ownership.model_validate(json.loads(note.content)["input"])
            if old.instrument == d.instrument and old.cik == d.cik:
                files += old.filings
    return _transactions(d, files)


def _transactions(d, files, expected_form=None):
    from defusedxml.ElementTree import fromstring
    from xml.etree.ElementTree import ParseError
    from src.tools.sec_filings_tool import _DOC_BASE

    active = {}
    seen = {}
    gaps = []
    rows = []
    for f in sorted(files, key=lambda r: instant(r.published)):
        if not instant(f.published) <= instant(f.received) <= datetime.now(UTC):
            raise ValueError("invalid filing time")
        if instant(f.received) > instant(d.as_of):
            continue
        if f.accession in seen:
            if seen[f.accession] != f:
                raise ValueError("conflicting accession")
            continue
        seen[f.accession] = f
        try:
            doc = fromstring(f.xml, forbid_dtd=True)
        except ParseError as exc:
            raise ValueError("invalid ownership XML") from exc
        for item in doc.iter():
            item.tag = item.tag.split("}")[-1]
        form = doc.findtext("documentType")
        if (
            form not in ("4", "4/A")
            or (expected_form is not None and form != expected_form)
            or int(doc.findtext("issuer/issuerCik", "0")) != int(d.cik)
            or doc.findtext("issuer/issuerTradingSymbol") != d.instrument.removesuffix(".US")
        ):
            raise ValueError("issuer mismatch")
        owners = sorted(v.text for v in doc.findall("reportingOwner/reportingOwnerId/rptOwnerCik") if v.text)
        if not owners:
            raise ValueError("missing reporting owner")
        key = (owners, doc.findtext("periodOfReport"))
        if not key[1] or date.fromisoformat(key[1]) > instant(f.published).date():
            raise ValueError("missing filing period")
        accepted = True
        if form == "4/A":
            if f.replaces not in active or active[f.replaces] != key:
                gaps.append(f.accession)
                accepted = False
            else:
                del active[f.replaces]
        elif f.replaces:
            raise ValueError("original cannot amend")
        if accepted:
            active[f.accession] = key
        for kind in ("nonDerivative", "derivative"):
            for i, transaction in enumerate(doc.findall(f"{kind}Table/{kind}Transaction")):
                code = transaction.findtext("transactionCoding/transactionCode")
                at = transaction.findtext("transactionDate/value")
                qty = transaction.findtext("transactionAmounts/transactionShares/value")
                price = transaction.findtext("transactionAmounts/transactionPricePerShare/value")
                side = transaction.findtext("transactionAmounts/transactionAcquiredDisposedCode/value")
                if not code or not at or date.fromisoformat(at) > instant(f.published).date():
                    raise ValueError("missing code or transaction date")
                action = {"P": "buy", "S": "sell", "A": "grant", "M": "exercise", "G": "gift", "F": "withholding"}.get(
                    code, "other"
                )
                if kind == "derivative" or side != {"buy": "A", "sell": "D"}.get(action) or not qty:
                    if action in ("buy", "sell"):
                        action = "other"
                rows.append(
                    dict(
                        accession=f.accession,
                        kind=kind,
                        locator=i + 1,
                        day=at,
                        code=code,
                        action=action,
                        owners=owners,
                        quantity=float(qty) if qty else None,
                        price=float(price) if price else None,
                        source=f"{_DOC_BASE}/{int(d.cik)}/{f.accession.replace('-', '')}/",
                        published=f.published,
                    )
                )
    for r in rows:
        r["eligible"] = r["accession"] in active
    return dict(
        rows=rows,
        gaps=gaps,
        status="unknown" if gaps else "recorded",
        buys=None if gaps else sum(r["quantity"] for r in rows if r["eligible"] and r["action"] == "buy"),
        sells=None if gaps else sum(r["quantity"] for r in rows if r["eligible"] and r["action"] == "sell"),
    )


def indexed_ownership(ticker, cik, filing):
    """Read a specific issuer-indexed ownership filing using the existing parser.

    Args:
        ticker: SEC ticker.
        cik: Issuer identity from the SEC table.
        filing: Selected recent submission with an acceptance timestamp.

    Returns:
        Validated project input, transaction summary and source URL.
    """
    from backtest.loaders.sec_edgar_client import get_ownership_document

    if filing["form"] not in ("4", "4/A") or not filing.get("accepted_at"):
        raise ValueError("Choose an indexed Form 4 or 4/A with an acceptance timestamp")
    url, xml = get_ownership_document(filing["document_url"])
    now = datetime.now(UTC).isoformat()
    entry = Filing(accession=filing["accession_number"], published=filing["accepted_at"], received=now, xml=xml)
    d = Ownership(instrument=ticker + ".US", cik=str(cik), as_of=now, filings=[entry])
    return d.model_dump(exclude_none=True), _transactions(d, d.filings, filing["form"]), url


class Test(_Model):
    metric: Text
    op: Literal["ge", "le", "gt", "lt", "eq"]
    value: float


def passed(test, value):
    import operator

    return value is not None and getattr(operator, test.op)(value, test.value)


class Point(_Model):
    symbol: Text
    day: Text
    available_at: Text
    values: dict[Text, float | None]


class Screen(_Model):
    source: Text
    tests: list[Test] = Field(min_length=1, max_length=20)
    cutoffs: list[Text] = Field(min_length=1, max_length=100)
    rows: list[Point] = Field(min_length=1, max_length=1000)


def theme(store, idea, data):
    """Build an immutable effective roster for every requested cutoff."""
    from src.factors.universe_history import Roster
    from src.portfolio.review_market import identity

    if "panel" in data:
        from .panel import adapt

        materialized = adapt(store, idea, data, "theme")
        points = materialized.pop("rows")
        d = Screen.model_validate(dict(materialized, rows=points[:1]))
        d.rows = [Point.model_validate(p) for p in points]
    else:
        d = Screen.model_validate(data)
    keys = set()
    by_symbol = {}
    for p in d.rows:
        k = p.day, p.symbol, instant(p.available_at)
        if not identity(p.symbol) or k in keys or date.fromisoformat(p.day) > k[2].date():
            raise ValueError("ambiguous screen observation")
        keys.add(k)
        by_symbol.setdefault(p.symbol, []).append((k[2], p))
    rows = []
    history = []
    missing_by_day = {}
    prior = set()
    for c in sorted(d.cutoffs, key=instant):
        at = instant(c)
        if history and history[-1]["day"] >= str(at.date()):
            raise ValueError("duplicate screen session")
        members = set()
        missing_by_day[str(at.date())] = []
        for symbol, points in sorted(by_symbol.items()):
            if not any(p.day <= str(at.date()) for _, p in points):
                continue
            last = max(
                (r for visible, r in points if visible <= at),
                key=lambda p: (p.day, instant(p.available_at)),
                default=None,
            )
            values = last.values if last and ("panel" not in data or last.day == str(at.date())) else {}
            # A panel also enforces membership when the user explicitly screens on it.
            # Keep every test, but list each affected field only once.
            missing = list(dict.fromkeys(t.metric for t in d.tests if values.get(t.metric) is None))
            failed = list(dict.fromkeys(t.metric for t in d.tests if not passed(t, values.get(t.metric))))
            if missing:
                missing_by_day[str(at.date())].append(symbol)
            if not failed:
                members.add(symbol)
            rows.append(
                dict(
                    as_of=c,
                    symbol=symbol,
                    day=last and last.day,
                    values=values,
                    missing=missing,
                    failed=failed,
                    status="missing"
                    if missing
                    else "removed"
                    if failed and symbol in prior
                    else "excluded"
                    if failed
                    else "included",
                )
            )
        history.append(Roster(day=str(at.date()), known_on=str(at.date()), members=sorted(members)).model_dump())
        prior = members
    if data.get("panel") and len(rows) > 100:
        return dict(rows=rows[-100:], count=len(rows), history=history, missing_by_day=missing_by_day,
                    members=sorted(prior), version=digest(data))
    return dict(rows=rows, history=history, members=sorted(prior), version=digest(data))
