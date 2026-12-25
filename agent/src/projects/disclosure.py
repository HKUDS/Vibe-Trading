"""Point-in-time peer cells, disclosure sequences and cited claim checks."""

from collections import defaultdict
from difflib import SequenceMatcher
import json
import math
import re

from .thesis_review import _rows, instant


def _paragraphs(source):
    return [s.strip() for s in source["excerpt"].splitlines() if s.strip()]


def _normal(s):
    return re.sub(r"^(?:item\s+)?(?:\d+[a-z]?|[ivx]+)[.)、:\s]+", "", s.casefold()).strip()


def _sections(before, after):
    a, b = _paragraphs(before), _paragraphs(after)
    pairs, left = [], set(range(len(b)))
    for exact in (True, False):
        for i, line in enumerate(a):
            if any(p[0] == i for p in pairs):
                continue
            score, j = max(
                ((SequenceMatcher(None, _normal(line), _normal(b[k])).ratio(), k) for k in left), default=(0, None)
            )
            if score >= (1 if exact else 0.56):
                left.remove(j)
                pairs.append((i, j, exact))
    changes = []

    def add(kind, i=None, j=None):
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
    for i in set(range(len(a))) - {p[0] for p in pairs}:
        add("removed" if after.get("complete") is True else "incomplete", i)
    for j in sorted(left):
        add("added" if before.get("complete") is True else "incomplete", j=j)
    return dict(before=before, after=after, changes=changes)


def compare(revisions, as_of, claims=()):
    """Compare exact revisions, without ranking mismatched cells.

    Args:
        revisions: Author-selected project financial facts.
        as_of: Information cutoff.
        claims: Structured numeric assertions with cited passages.

    Returns:
        Peer matrix, announcement history, paired sections and claim checks.
    """
    cells, sections, sources, events = defaultdict(dict), defaultdict(list), {}, defaultdict(list)
    subjects, facts, gaps = [], {}, []
    for rev in revisions:
        doc = json.loads(rev.content)
        symbol = doc["subject"]
        subjects.append(symbol)
        for source in doc["sources"]:
            try:
                if not instant(source["available_at"]) <= instant(source["retrieved_at"]) <= as_of:
                    continue
            except (KeyError, ValueError):
                continue
            key = (rev.revision_id, source["id"])
            sources[key] = source
            if source.get("section") and isinstance(source.get("excerpt"), str):
                sections[symbol, source["section"]].append(dict(source, revision=rev.revision_id))
        for key, fact in _rows([rev], symbol, as_of, include_preliminary=True).items():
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
            events[symbol, *key, fact["definition"], fact["currency"]].append(fact)
            if stage != "final":
                continue
            identity = (rev.revision_id, key[0], key[3], key[4])
            facts[identity] = None if identity in facts else (symbol, fact)
            group = (*key, fact["definition"], fact["currency"], fact["dimension"])
            old = cells[group].get(symbol)
            if not old or instant(old["source"]["available_at"]) < instant(fact["source"]["available_at"]):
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
            differences.append(dict(issuer=symbol, section=section, **_sections(left, right)))
    checks = []
    for c in claims:
        if (
            not isinstance(c, dict)
            or type(c.get("value")) not in (float, int)
            or not isinstance(c.get("quote"), str)
            or c.get("op") not in ("lt", "gt", "eq")
        ):
            raise ValueError("cite a claim with quote, op and normalized value")
        hit = facts.get((c["revision"], c["metric"], c["end"], c["scope"]))
        status = "insufficient"
        if hit:
            issuer, f = hit
            if issuer != c["issuer"]:
                status = "wrong_issuer"
            elif (
                not c["quote"]
                or c["quote"] not in f["source"].get("excerpt", "")
                or (
                    c["definition"] != f["definition"]
                    or c.get("currency") != f["currency"]
                    or not any(
                        float(token) == f["value"]
                        for token in re.findall(r"(?<![\w.,+-])[+-]?\d+(?:\.\d+)?(?!\w|[.,]\d)", c["quote"])
                    )
                    or f["metric"].casefold() not in c["quote"].casefold()
                )
            ):
                status = "unsupported"
            else:
                import operator

                status = "supported" if getattr(operator, c["op"])(f["normalized"], c["value"]) else "contradicted"
        checks.append(dict(claim=c, status=status, evidence=hit and hit[1]))
    return dict(
        matrix=matrix,
        sections=differences,
        checks=checks,
        gaps=gaps,
        announcements=[
            dict(identity=k, history=sorted(v, key=lambda f: instant(f["source"]["available_at"])))
            for k, v in events.items()
        ],
    )
