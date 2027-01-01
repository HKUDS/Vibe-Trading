"""Point-in-time peer cells, disclosure sequences and cited claim checks."""

from collections import defaultdict
from datetime import date, timedelta
from difflib import SequenceMatcher
import json
import math
import re

from .thesis_review import _rows, disclosure_bound, instant
from .research_schemas import SECTION
from .financial_facts import _url, _text, SCHEMA_VERSION


def standalone(store, idea, schema, data):
    """Validate a section or compare only named immutable filings in this project.

    Args:
        store: Project storage.
        idea: Owning hypothesis.
        schema: Section or comparison schema.
        data: Filing source or selected revisions and cutoff.

    Returns:
        A validated source record or a derived point-in-time comparison.
    """
    if idea.kind != "hypothesis":
        raise ValueError("select a hypothesis")
    if schema == SECTION:
        if idea.instruments and data["subject"] not in idea.instruments:
            raise ValueError("section subject must be the qualified instrument in this hypothesis: "
                             + ", ".join(idea.instruments) + "; put the document title in section, not subject")
        for key in ("subject", "section", "method", "excerpt"):
            _text(data[key], key)
        _url(data["url"], "url")
        try:
            available, received = instant(data["available_at"]), instant(data["retrieved_at"])
        except (TypeError, ValueError) as exc:
            raise ValueError("filing-section available_at/retrieved_at require verified ISO instants with timezone offsets. "
                             "A printed source date is not an instant; never invent midnight. When publication time is "
                             "unknown, retain the original in financial-facts with available_at=null and let the "
                             "disclosure comparison report its timestamp gap.") from exc
        if type(data["complete"]) is not bool or available > received:
            raise ValueError("invalid section chronology or completeness")
        return dict(input=data)
    terms = data.get("terms", [])
    if (not isinstance(terms, list) or len(terms) > 20
            or any(not isinstance(term, str) or not term.strip() or len(term) > 100 for term in terms)):
        raise ValueError("choose up to 20 nonempty words or phrases from the source language")
    refs = data["revisions"]
    if not isinstance(refs, list) or not 1 <= len(refs) <= 50 or len(set(refs)) != len(refs):
        raise ValueError("select distinct filing revisions")
    revisions = [store.get_revision(k) for k in refs]
    if any(not r or r.project_id != idea.project_id or r.schema not in (SECTION, SCHEMA_VERSION) for r in revisions):
        available = [f"{r.revision_id} ({r.schema})" for r in store.list_notes(idea.project_id)
                     if r.schema in (SECTION, SCHEMA_VERSION)][:10]
        raise ValueError("revisions must be actual saved financial-facts/v1 or filing-section/v1 revision IDs "
                         "in this project, not source labels or accession aliases. Read the saved note first. "
                         "Available: " + (", ".join(available) if available else "none; save the original facts first"))
    return dict(
        input=data,
        comparison=compare(
            revisions, instant(data["as_of"]), data.get("claims", []), reconstruction=data.get("reconstruction") is True,
            terms=tuple(term.strip().casefold() for term in terms),
        ),
    )


def _xbrl_cell(fact):
    """Return the pinned structured cell, never a synthetic quotation."""
    source = fact["source"]
    ref = source["id"]
    cik = str(source.get("cik", ""))
    if (source.get("method") != "SEC Companyfacts XBRL" or source.get("form") not in ("10-Q", "10-K", "10-Q/A", "10-K/A")
            or not cik.isdigit() or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", ref)
            or not source["url"].startswith(f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{ref.replace('-', '')}/")
            or not fact["definition"].startswith("us-gaap:") or fact["unit"] not in ("USD", "shares")):
        return None
    window = (f"as of {fact['as_of_date']}" if fact["period_kind"] == "instant" else
              f"{fact['period_start']}..{fact['period_end']}")
    section = f"{fact['definition']} / {fact['unit']} / {window}"
    if fact.get("source_section") == section:
        return dict(locator=section, value=fact["value"], unit=fact["unit"], accession=ref)


def _supports(quote, fact):
    metric = re.escape(fact["metric"]).replace("_", r"[ _-]+")
    if not quote or quote not in fact["source"].get("excerpt", ""):
        return False
    # Require a local association. A number elsewhere on the page is insufficient.
    for part in re.split(r"[;。；\n]|[.]\s", quote):
        if not re.search(metric, part, re.I) or re.search(r"\b(?:not|never|excludes?)\b|并非|不含", part, re.I):
            continue
        currencies = set(re.findall(r"\b(?:USD|EUR|GBP|CNY|HKD|JPY)\b", part.upper()))
        if currencies and currencies != {fact["currency"]}:
            continue
        tokens = re.findall(r"(?<![\w.,+-])[+-]?\d+(?:,\d{3})*(?:\.\d+)?%?(?!\w|[.,]\d)", part)
        if len(tokens) != 1:
            continue
        token = tokens[0].replace(",", "")
        if token.endswith("%"):
            return fact["dimension"] == "ratio" and math.isclose(float(token[:-1]) / 100, fact["normalized"])
        return float(token) == fact["value"]
    return False


def _paragraphs(source):
    return [s.strip() for s in source["excerpt"].splitlines() if s.strip()]


def _normal(s):
    return re.sub(r"^(?:item\s+)?(?:\d+[a-z]?|[ivx]+)[.)、:\s]+", "", s.casefold()).strip()


def _sections(before, after, terms=()):
    a, b = _paragraphs(before), _paragraphs(after)
    pairs, left = [], set(range(len(b)))
    norms = list(map(_normal, b))

    def similarity(x, y):
        if x == y:
            return 1
        if exact or not x or not y or min(len(x), len(y)) / max(len(x), len(y)) < 0.38:
            return 0
        # Avoid character-level quadratic scans on whole 10-K paragraphs.
        if max(len(x), len(y)) > 100:
            return SequenceMatcher(None, x.split(), y.split(), autojunk=False).ratio()
        return SequenceMatcher(None, x, y).ratio()

    for exact in (True, False):
        for i, line in enumerate(a):
            if any(p[0] == i for p in pairs):
                continue
            normalized = _normal(line)
            score, j = max(((similarity(normalized, norms[k]), k) for k in left), default=(0, None))
            if score >= (1 if exact else 0.56):
                left.remove(j)
                pairs.append((i, j, exact))
    changes = []

    def add(kind, i=None, j=None):
        if terms and not any(term in line.casefold() for term in terms
                             for line in (a[i] if i is not None else "", b[j] if j is not None else "")):
            return
        changes.append(
            dict(
                kind=kind,
                old=None if i is None else dict(line=i + 1, text=a[i]),
                new=None if j is None else dict(line=j + 1, text=b[j]),
            )
        )

    for i, j, exact in pairs:
        if not exact:
            add("modified", i, j)
        elif any((k - i) * (m - j) < 0 for k, m, _ in pairs):
            add("moved", i, j)
        elif terms:
            add("unchanged", i, j)
    for i in set(range(len(a))) - {p[0] for p in pairs}:
        add("removed" if after.get("complete") is True else "incomplete", i)
    for j in sorted(left):
        add("added" if before.get("complete") is True else "incomplete", j=j)
    return dict(
        before={k: v for k, v in before.items() if k != "excerpt"},
        after={k: v for k, v in after.items() if k != "excerpt"},
        changes=changes,
    )


def _sequence(identity, entries):
    """Compare a reported value with the last unambiguous earlier normalized interval."""
    symbol = identity[0]
    ordered = sorted(entries, key=lambda f: disclosure_bound(f["source"], symbol))
    ranges = [f for f in ordered if "normalized_range" in f]
    for row in ordered:
        if "normalized" not in row or row.get("stage", "final") not in ("flash", "final"):
            continue
        start = disclosure_bound(row["source"], symbol)
        if row.get("precision") == "date":
            start -= timedelta(days=1)
        prior = [r for r in ranges if disclosure_bound(r["source"], symbol) < start]
        if not prior:
            continue
        last = prior[-1]
        if len(prior) > 1:
            boundary = disclosure_bound(last["source"], symbol)
            if last.get("precision") == "date":
                boundary -= timedelta(days=1)
            if disclosure_bound(prior[-2]["source"], symbol) >= boundary:
                row["range_issue"] = "ambiguous"
                continue
        low, high = last["normalized_range"]
        value = row["normalized"]
        row["comparison_range"] = dict(revision=last["revision"], inside=low <= value <= high,
                                       minus_low=value-low, minus_high=value-high)
    return dict(identity=identity, history=ordered)


def compare(revisions, as_of, claims=(), *, reconstruction=False, terms=()):
    """Compare exact revisions, without ranking mismatched cells.

    Args:
        revisions: Author-selected project financial facts.
        as_of: Information cutoff.
        reconstruction: Allow retrospectively collected filings by publication date only.
        claims: Structured numeric assertions with cited passages.
        terms: Optional source-language phrases to filter after aligning complete sections.

    Returns:
        Peer matrix, announcement history, paired sections and claim checks.
    """
    cells, sections, sources, events = defaultdict(dict), defaultdict(list), {}, defaultdict(list)
    subjects, facts, gaps = [], {}, []
    for rev in revisions:
        doc = json.loads(rev.content)
        section_only = rev.schema == SECTION
        if section_only:
            item = doc["input"]
            doc = dict(subject=item["subject"], sources=[dict(item, id="section")])
        symbol = doc["subject"]
        subjects.append(symbol)
        for source in doc["sources"]:
            try:
                disclosed, fetched = disclosure_bound(source, symbol), instant(source["retrieved_at"])
                bad_clock = disclosed > fetched if source.get("available_at") is not None else (
                    date.fromisoformat(source["available_date"]) > fetched.astimezone(disclosed.tzinfo).date()
                )
                if bad_clock or disclosed > as_of or (not reconstruction and fetched > as_of):
                    continue
            except (KeyError, ValueError):
                continue
            key = (rev.revision_id, source["id"])
            sources[key] = source
            if source.get("section") and isinstance(source.get("excerpt"), str):
                sections[symbol, source["section"]].append(dict(source, revision=rev.revision_id))
        if section_only:
            continue
        for key, fact in _rows([rev], symbol, as_of, include_preliminary=True, reconstruction=reconstruction).items():
            if fact["issue"]:
                gaps.append(dict(issuer=symbol, revision=rev.revision_id, metric=key[0], issue=fact["issue"]))
                continue
            stage = fact.get("stage", "final")
            if stage not in ("forecast", "amendment", "flash", "final"):
                raise ValueError("invalid disclosure stage")
            bounds = fact.get("range")
            if bounds is not None and (
                not isinstance(bounds, list)
                or len(bounds) != 2
                or any(type(n) not in (float, int) or not math.isfinite(n) for n in bounds)
                or bounds[0] > bounds[1]
            ):
                raise ValueError("invalid forecast range")
            events[symbol, *key, fact["definition"], fact["currency"], fact["dimension"]].append(fact)
            if stage != "final":
                continue
            identity = (rev.revision_id, key[0], key[3], key[4])
            facts[identity] = None if identity in facts else (symbol, fact)
            group = (*key, fact["definition"], fact["currency"], fact["dimension"])
            old = cells[group].get(symbol)
            if not old or disclosure_bound(old["source"], symbol) < disclosure_bound(fact["source"], symbol):
                cells[group][symbol] = fact
    matrix = []
    for key, row in cells.items():
        matrix.append(
            dict(
                identity=key,
                cells={k: row.get(k) for k in dict.fromkeys(subjects)},
                ranking=sorted(row, key=lambda k: -row[k]["normalized"]) if len(row) > 1 else [],
            )
        )
    differences = []
    for (symbol, section), entries in sections.items():
        entries.sort(key=lambda e: instant(e["available_at"]))
        for left, right in zip(entries, entries[1:]):
            differences.append(dict(issuer=symbol, section=section, **_sections(left, right, terms)))
    checks = []
    for c in claims:
        if (
            not isinstance(c, dict)
            or type(c.get("value")) not in (float, int)
            or not isinstance(c.get("quote"), str)
            or c.get("op") not in ("lt", "gt", "eq")
        ):
            raise ValueError("cite a claim with quote, op and normalized value")
        if not all(isinstance(c.get(k), str) and c[k].strip()
                   for k in ("revision", "metric", "end", "issuer", "scope", "definition")):
            raise ValueError("for peer comparison omit claims. To check a claim supply revision, issuer, metric, "
                             "end, scope and definition exactly as recorded, with currency and normalized value")
        hit = facts.get((c["revision"], c["metric"], c["end"], c["scope"]))
        status = "insufficient"
        cell = None
        if hit:
            issuer, f = hit
            if c.get("citation") == "xbrl" and c["quote"] == "":
                cell = _xbrl_cell(f)
            if issuer != c["issuer"]:
                status = "wrong_issuer"
            elif (c["definition"] != f["definition"] or c.get("currency") != f["currency"]
                  or not (cell or _supports(c["quote"], f))):
                status = "unsupported"
            else:
                import operator

                status = "supported" if getattr(operator, c["op"])(f["normalized"], c["value"]) else "contradicted"
        checks.append(
            dict(
                claim=c,
                status=status,
                evidence=hit and hit[1],
                counterevidence=hit[1] if status == "contradicted" else None,
                gap=status if status not in ("supported", "contradicted") else None,
                **({"xbrl": cell} if cell else {}),
            )
        )
    ranges = {key[:5] for key, line in events.items() if any("normalized_range" in f for f in line)}
    for identity, line in events.items():
        if identity[:5] in ranges and not any("normalized_range" in f for f in line):
            for reported in line:
                if reported.get("stage", "final") in ("final", "flash"):
                    gaps.append(dict(issuer=identity[0], revision=reported["revision"],
                                     metric=identity[1], issue="different_reporting_basis"))
    return dict(
        reconstruction=reconstruction,
        matrix=matrix,
        sections=differences,
        checks=checks,
        gaps=gaps,
        announcements=[_sequence(k, v) for k, v in events.items()],
    )
