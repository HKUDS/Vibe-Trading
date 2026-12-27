"""Cited guidance and point-in-time consensus linked to original thesis tests."""

from datetime import date, datetime, UTC
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from hashlib import sha256
import json
import re
from typing import Literal

from pydantic import Field, model_validator

from .thesis_case import _Model, Text, _ref, CASE, REVIEW, FACTS
from .thesis_review import instant, _rows, _money_scale
from .research_schemas import EVENT

_READER_PROOFS = ContextVar("research_reader_proofs", default=None)


@contextmanager
def reader_context(data, run_dir, roots):
    """Bind only full reader originals retained by the current authorized run.

    Args:
        data: Guidance or transcript input, copied before host clock normalization.
        run_dir: Active host run, never a search across account caches.
        roots: Host-authorized file roots.

    Yields:
        Input retaining the reader reference and server-observed receipt time.
    """
    from src.tools.path_utils import safe_run_dir
    from src.providers.session_context import current_llm_session_id

    copied = deepcopy(data)
    passages = copied.get("passages", []) if isinstance(copied, dict) else []
    proofs = {}
    root = safe_run_dir(str(run_dir), roots=roots) if run_dir else None
    if root and any(isinstance(p, dict) and p.get("reader_snapshot") for p in passages):
        active = current_llm_session_id()
        if active:
            try:
                req = json.loads((root / "req.json").read_text())
                context = req.get("context", req)
                owner = context.get("session_id")
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                raise ValueError("reader original requires the active run's host session receipt") from exc
            if owner != active:
                raise ValueError("reader original belongs to another session; read the source in this run")
    for p in passages:
        if not isinstance(p, dict) or not p.get("reader_snapshot"):
            continue
        ref = p["reader_snapshot"]
        if not isinstance(ref, str) or not re.fullmatch(r"[0-9a-f]{64}", ref):
            raise ValueError("reader_snapshot must be read_url source_result.sha256 from the current run")
        if ref not in proofs:
            payload = None
            if root:
                path = root / "tool-results" / ref / "result.json"
                if path.exists():
                    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
                        raise ValueError("reader original path changed; read the source again in this run")
                    with path.open("rb") as stream:
                        raw = stream.read(4_000_001)
                    if len(raw) > 4_000_000 or sha256(raw).hexdigest() != ref:
                        raise ValueError("reader original changed or exceeds the existing result budget")
                    payload = json.loads(raw)
                    if (not isinstance(payload, dict) or payload.get("status") != "ok"
                            or payload.get("source_tool") != "read_url" or not isinstance(payload.get("content"), str)
                            or not isinstance(payload.get("url"), str)
                            or sha256((payload["url"] + "\0" + payload["content"]).encode()).hexdigest() != payload.get("snapshot")):
                        raise ValueError("select a complete read_url source_result, not a page or another tool receipt")
                    instant(payload.get("retrieved_at"))
            proofs[ref] = payload
        payload = proofs[ref]
        if payload:
            if payload["url"] != p.get("source"):
                raise ValueError("reader original URL differs from the cited source")
            p["retrieved"] = payload["retrieved_at"]
    token = _READER_PROOFS.set(proofs)
    try:
        yield copied
    finally:
        _READER_PROOFS.reset(token)


def _reader_check(p):
    if not p.reader_snapshot:
        return "provided_excerpt"
    source = (_READER_PROOFS.get() or {}).get(p.reader_snapshot)
    if not source:
        return "source_original_unavailable"
    text = " ".join(source["content"].split())
    if not p.quote or " ".join(p.quote.split()) not in text:
        return "source_quote_mismatch"
    if not p.excerpt or " ".join(p.excerpt.split()) not in text:
        return "source_excerpt_mismatch"
    return "verified"


def _reader_version(p):
    source = (_READER_PROOFS.get() or {}).get(p.reader_snapshot)
    return source["snapshot"] if source else None


class Passage(_Model):
    event: Text
    occurred: Text | None = Field(default=None, description="Verified event instant with timezone. Use null when only the event date is known.")
    occurred_date: Text | None = Field(default=None, description="Source event date YYYY-MM-DD when its exact time is unknown.")
    published: Text | None = Field(default=None, description="Verified original transcript publication instant with timezone, or null. Never substitute the call start or a midnight guess.")
    published_date: Text | None = Field(default=None, description="Source publication date YYYY-MM-DD if known without an exact instant.")
    retrieved: Text
    revision: Text
    speaker: Text
    role: Literal["management", "analyst", "other"]
    locator: Text
    source: Text
    excerpt: str = Field(description=(
        "Verbatim contiguous text in the retained original, not a description of where it occurs. "
        "Use the same management sentence as quote when surrounding paragraphs are discontinuous."
    ))
    quote: str = Field(description="Exact management sentence contained in both excerpt and the original; never a paraphrase.")
    low: float | None = None
    high: float | None = None
    section_ref: Text | None = None
    reader_snapshot: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", description=(
        "read_url source_result.sha256 from this authorized run. It binds the full original URL, "
        "exact quote and host receipt. Do not use the page snapshot hash or another session's result."
    ))

    @model_validator(mode="before")
    @classmethod
    def preserve_date_precision(cls, value):
        if not isinstance(value, dict):
            return value
        value = dict(value)
        for key in ("occurred", "published"):
            raw = value.get(key)
            if raw == "unknown":
                value[key] = None
            if isinstance(raw, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                day = date.fromisoformat(raw).isoformat()
                if value.get(key + "_date") not in (None, day):
                    raise ValueError("conflicting passage date precision")
                value[key], value[key + "_date"] = None, day
        return value


def _passage_clock(p):
    """Validate known clocks without fabricating an instant for a source date."""
    received = instant(p.retrieved)
    occurred = instant(p.occurred) if p.occurred else None
    published = instant(p.published) if p.published else None
    if received > datetime.now(UTC) or any(t and t > received for t in (occurred, published)):
        raise ValueError("check passage occurrence, publication and receipt times")
    if occurred and published and occurred > published:
        raise ValueError("check passage occurrence, publication and receipt times")
    for key in ("occurred", "published"):
        raw = getattr(p, key + "_date")
        if raw:
            day = date.fromisoformat(raw)
            exact = occurred if key == "occurred" else published
            if day > received.date() or exact and day != exact.date():
                raise ValueError("check passage source date precision")
    if p.occurred_date and p.published_date and p.occurred_date > p.published_date:
        raise ValueError("publication date precedes the recorded event date")
    return ["unknown_" + key + "_time" for key, t in (("occurrence", occurred), ("publication", published)) if t is None]


class Outlook(_Model):
    instrument: Text
    metric: Text
    period_start: Text
    period_end: Text
    unit: Text
    currency: str
    scope: Text
    definition: Text
    as_of: Text
    facts: list[Text] = Field(default_factory=list, description=(
        "Exact financial-facts/v1 revision IDs from this project for realized figures. "
        "Use [] for an estimate or guidance snapshot with no saved actuals. Fiscal-period labels are not references."
    ))
    review_ref: Text | None = Field(default=None, description="Existing thesis-review/v1 revision in this project, if linked.")
    forecast: Text | None = Field(default=None, description="Existing event-forecast/v1 revision, if linked.")


class Guidance(Outlook):
    passages: list[Passage] = Field(max_length=100)


class Estimates(Outlook):
    source: Text
    license: Text
    zone: Text
    rows: list[dict] = Field(min_length=1, max_length=250)
    cutoffs: list[Text] = Field(default_factory=list, max_length=100)


def _actual(store, idea, doc):
    if idea.kind != "hypothesis" or idea.instruments and doc.instrument not in idea.instruments:
        raise ValueError("instrument outside hypothesis")
    try:
        start, end = date.fromisoformat(doc.period_start), date.fromisoformat(doc.period_end)
    except (TypeError, ValueError) as exc:
        raise ValueError("period_start and period_end require fiscal dates only, YYYY-MM-DD, not timestamps.") from exc
    if start > end:
        raise ValueError("invalid fiscal period")
    try:
        at = instant(doc.as_of)
    except (TypeError, ValueError) as exc:
        raise ValueError("as_of requires an ISO timestamp with timezone offset. For a newly collected profile "
                         "use its host collected_at or a later known cutoff, not a date-only midnight guess.") from exc
    result = dict(actual=None, actual_revision=None)
    try:
        facts = [_ref(store, idea, key, FACTS) for key in doc.facts]
    except ValueError as exc:
        raise ValueError("facts must be saved financial-facts/v1 revision IDs from this project. "
                         "For a snapshot without saved actuals use facts=[]; keep fiscal dates in period_start/end.") from exc
    row = _rows(facts, doc.instrument, at).get((doc.metric, "duration", doc.period_start, doc.period_end, doc.scope))
    if doc.facts:
        if not row or row["issue"]:
            result["actual_issue"] = row["issue"] if row else "period_or_scope"
        elif (row["currency"] or "", row["definition"]) != (doc.currency, doc.definition):
            result["actual_issue"] = "currency_or_definition"
        else:
            amount = row["value"]
            if row["unit"] != doc.unit:
                # Only rescale verified monetary amounts, never FX, percentages or per-share figures.
                scale = _money_scale(doc.unit, doc.currency)
                if not scale or row["dimension"] != "money" or doc.metric in {"eps", "diluted_eps"}:
                    result["actual_issue"] = "incompatible_unit"
                else:
                    amount = row["normalized"] / scale
                    result.update(actual_raw=row["value"], actual_unit=row["unit"], comparison_unit=doc.unit)
            if "actual_issue" not in result:
                result.update(actual=amount, actual_revision=row["revision"], locator=row["source_id"])
    if doc.review_ref:
        try:
            review = json.loads(_ref(store, idea, doc.review_ref, REVIEW).content)
        except ValueError as exc:
            raise ValueError("review_ref must name an existing thesis-review/v1 revision in this project; "
                             "omit it or use null when no prior review is linked.") from exc
        case = json.loads(_ref(store, idea, review["input"]["case_ref"], CASE).content)
        if case["input"]["instrument"] != doc.instrument or instant(review["input"]["as_of"]) > at:
            raise ValueError("review mismatch")
        result.update(review=doc.review_ref, outcome=review["alignment"]["test"]["outcome"])
    if doc.forecast:
        try:
            forecast = json.loads(_ref(store, idea, doc.forecast, EVENT).content)["input"]
        except ValueError as exc:
            raise ValueError("forecast must name an existing event-forecast/v1 revision in this project; "
                             "omit it or use null for a consensus source description.") from exc
        result.update(forecast=doc.forecast, probability=forecast["probability"], event=forecast["event"])
    return result


def guidance(store, idea, data):
    """Match annotated ranges to management sentences, keeping questions separate."""
    from .research_schemas import SECTION
    from .disclosure import _paragraphs

    doc = Guidance.model_validate(data)
    if doc.as_of == "now":
        doc.as_of = datetime.now(UTC).isoformat()
    data.update(doc.model_dump())
    result = _actual(store, idea, doc)
    rows = []
    seen = set()
    prior = None
    gaps = []
    visible = []
    for i, p in enumerate(doc.passages):
        key = (p.event, p.revision, p.locator)
        issues = _passage_clock(p)
        if key in seen:
            raise ValueError("ambiguous passage or time")
        seen.add(key)
        if instant(p.retrieved) <= instant(doc.as_of):
            visible.append((i, p, issues))
    if not visible:
        if any(p.reader_snapshot for p in doc.passages):
            earliest = min(instant(p.retrieved) for p in doc.passages)
            raise ValueError(
                f"No passage visible at as_of. Earliest receipt: {earliest.isoformat()}. "
                "For a current check use as_of='now' or the full receipt timestamp including fractions. "
                "For a historical check obtain a passage received by the requested cutoff."
            )
        gaps.append(dict(reason="no_visible_passage"))
    # Once any visible source lacks a publication instant, this is one observed
    # receipt timeline. Never interleave publication dates with receipt dates.
    public_clock = bool(visible) and all(p.published is not None for _, p, _ in visible)
    for i, p, issues in sorted(visible, key=lambda row: instant(row[1].published if public_clock else row[1].retrieved)):
        if p.section_ref:
            section = json.loads(_ref(store, idea, p.section_ref, SECTION).content)["input"]
            if (
                section["subject"] != doc.instrument
                or section["url"] != p.source
                or not p.published or instant(section["available_at"]) != instant(p.published)
                or instant(section["retrieved_at"]) > instant(p.retrieved)
                or p.excerpt not in section["excerpt"]
            ):
                raise ValueError("section mismatch")
        reason = None
        reader_check = _reader_check(p)
        if p.role != "management":
            reason = "question"
        elif reader_check not in ("provided_excerpt", "verified"):
            reason = reader_check
        elif not p.quote.strip() or p.quote not in p.excerpt or not _paragraphs(dict(excerpt=p.excerpt)):
            reason = "missing_quote"
        elif p.low is None or p.high is None:
            reason = "missing_range"
        elif p.low > p.high or any(
            n not in [float(x) for x in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?", p.quote)] for n in (p.low, p.high)
        ):
            reason = "unverified_range"
        bounds = None if reason else [p.low, p.high]
        change = [a - b for a, b in zip(bounds, prior)] if bounds and prior else None
        rows.append(
            dict(
                index=i,
                event=p.event,
                revision=p.revision,
                speaker=p.speaker,
                role=p.role,
                locator=p.locator,
                published=p.published,
                published_date=p.published_date,
                occurred=p.occurred,
                occurred_date=p.occurred_date,
                received=p.retrieved,
                time_issue=issues,
                reader_check=reader_check,
                reader_snapshot=p.reader_snapshot,
                reader_version=_reader_version(p),
                quote=p.quote if p.quote in p.excerpt else None,
                bounds=bounds,
                change=change,
                reason=reason,
            )
        )
        if bounds:
            prior = bounds
        gaps.extend(dict(index=i, reason=issue) for issue in issues)
        if reader_check not in ("provided_excerpt", "verified"):
            gaps.append(dict(index=i, reason=reader_check))
    actual = result["actual"]
    return dict(
        **result,
        rows=rows,
        latest=prior,
        inside=prior[0] <= actual <= prior[1] if prior and actual is not None else None,
        gaps=gaps,
        clock="published" if public_clock else "received",
        historical_ready=not gaps,
    )


def consensus(store, idea, data):
    """Replay both publication history and what had actually been collected."""
    from src.data_gateway.vintages import replay
    from src.tools.research_reports_tool import _parse_consensus_eps
    from src.tools.stock_profile_tool import _earnings_trend

    doc = Estimates.model_validate(data)
    result = _actual(store, idea, doc)
    history = []
    details = {}
    for item in doc.rows:
        fields = {"instrument", "period_start", "period_end", "source", "currency", "unit", "definition",
                  "metric", "scope", "vintage", "value", "published", "retrieved", "ths", "trend", "contributors"}
        if set(item) - fields or not item.get("vintage"):
            raise ValueError("consensus rows require vintage, value (or trend/ths), published, retrieved. "
                             "Use null for unknown release. observed and received are not input fields.")
        if item.get("published") == "unknown":
            item["published"] = None
        if item.get("retrieved"):
            try:
                instant(item["retrieved"])
            except (TypeError, ValueError) as exc:
                raise ValueError("rows[].retrieved requires an ISO timestamp with timezone offset. "
                                 "Use get_stock_profile.collected_at for that actual snapshot; do not invent a time.") from exc
        if any(
            k in item and item[k] != getattr(doc, k)
            for k in (
                "instrument",
                "period_start",
                "period_end",
                "source",
                "currency",
                "unit",
                "definition",
                "metric",
                "scope",
            )
        ):
            raise ValueError("mixed consensus basis")
        key = item["vintage"]
        if not isinstance(key, str) or not key or key in details:
            raise ValueError("duplicate vintage")
        value = item.get("value")
        extra = {}
        if "ths" in item or "trend" in item:
            if value is not None or doc.metric != "eps" or ("ths" in item and "trend" in item):
                raise ValueError("ambiguous EPS")
            if "ths" in item:
                options = [r for r in _parse_consensus_eps(item["ths"]) if str(r["fiscal_year"]) == doc.period_end[:4]]
                value = options[0]["consensus_eps"] if len(options) == 1 else None
            else:
                options = [r for r in _earnings_trend(item["trend"]) if r["end_date"] == doc.period_end]
                if len(options) == 1:
                    extra = options[0]
                    value = extra["eps_avg"]
        details[key] = extra
        history.append(
            dict(
                period=doc.period_end,
                vintage=key,
                published=item.get("published"),
                retrieved=item.get("retrieved"),
                value=value,
            )
        )
    windows = []
    for cutoff in [*doc.cutoffs, doc.as_of]:
        if instant(cutoff) > instant(doc.as_of):
            raise ValueError("cutoff exceeds as_of")
        args = dict(
            series=doc.instrument,
            source=doc.source,
            license=doc.license,
            zone=doc.zone,
            unit=doc.unit,
            definition=doc.definition,
            as_of=cutoff,
        )
        reconstructed = replay(dict(**args, rows=history))
        collected = [r for r in history if r["retrieved"] and instant(r["retrieved"]) <= instant(cutoff)]
        strict = replay(dict(**args, rows=collected))["selected"] if collected else []

        def pick(rows):
            return dict(**rows[0], **details[rows[0]["vintage"]]) if rows else None

        windows.append(
            dict(
                as_of=cutoff,
                observed=pick(strict),
                reconstruction=pick(reconstructed["selected"]),
                gaps=reconstructed["gaps"],
            )
        )
    return dict(**result, rows=windows, selected=windows[-1]["observed"], contributors=dispersion(doc.rows, doc.as_of))


class Contributor(_Model):
    alias: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,40}$")
    value: float


def dispersion(rows, chosen):
    """Compare contributor sets only inside the same dated, visible series."""
    import statistics

    history = []
    prior = None
    for row in sorted(
        (
            v
            for v in rows
            if v.get("published")
            and len(v["published"]) > 10
            and v.get("retrieved")
            and instant(v["retrieved"]) <= instant(chosen)
            and instant(v["published"]) <= instant(chosen)
        ),
        key=lambda x: instant(x["published"]),
    ):
        items = [Contributor.model_validate(v) for v in row.get("contributors", [])]
        current = {v.alias: v.value for v in items}
        if len(current) != len(items):
            raise ValueError("one anonymous value per vintage")
        result = dict(vintage=row["vintage"], status="aggregate_only")
        if current:
            average = statistics.mean(current.values())
            if row.get("value") is None or abs(average - row["value"]) > 1e-6:
                raise ValueError("contributor mean differs")
            result.update(
                status="detail", count=len(current), mean=average, dispersion=statistics.pstdev(current.values())
            )
            if prior:
                common = current.keys() & prior.keys()
                result.update(
                    entered=sorted(current.keys() - prior.keys()),
                    exited=sorted(prior.keys() - current.keys()),
                    up=sorted(k for k in common if current[k] > prior[k]),
                    down=sorted(k for k in common if current[k] < prior[k]),
                )
                if common:
                    revision = statistics.mean(current[k] - prior[k] for k in common)
                    result.update(
                        revision_delta=revision, composition_delta=average - statistics.mean(prior.values()) - revision
                    )
        prior = current
        history.append(result)
    return history


class Segment(Passage):
    source_file: Text | None = Field(default=None, description="Optional local original path explicitly supplied for this task. Preserve it for reopening; it is a declared reference, not a grant or verified web receipt. A later read must still pass the host's authorized file-root checks.")
    revision: Text = Field(description="Stable local segment annotation revision, not an invented official publisher edition. Keep an unchanged segment's revision on repeated delivery; a local metadata correction needs a new annotation revision.")
    status: Literal["partial", "final", "correction"] = Field(description="Segment annotation lifecycle. A correction can amend a local annotation and does not by itself prove the official source changed; source content identity remains separate in reader_version.")
    replaces: str = Field(default="", description="For a correction, the prior local segment revision at the same locator. Keep the source quote and original publication precision independently grounded.")


class Transcript(_Model):
    instrument: Text
    event: Text
    as_of: Text
    previous: str = ""
    passages: list[Segment] = Field(min_length=1, max_length=100)


def transcript(store, idea, data):
    from .updates import _subject
    from .trained import digest

    d = Transcript.model_validate(data)
    data.update(d.model_dump())
    _subject(idea, d.instrument)
    old = []
    if d.previous:
        prior = json.loads(_ref(store, idea, d.previous, "call-stream/v1").content)
        if any(prior["input"][k] != data[k] for k in ("instrument", "event")) or instant(d.as_of) < instant(
            prior["input"]["as_of"]
        ):
            raise ValueError("check call identity or time")
        old = prior["result"]["history"]
    history = list(old)
    latest = {v["locator"]: v for v in old}
    seen = {(v["locator"], v["revision"]): v for v in old}
    for p in sorted(d.passages, key=lambda p: instant(p.retrieved)):
        issues = _passage_clock(p)
        reader_check = _reader_check(p)
        if (
            p.event != d.event
            or not p.quote.strip()
            or p.quote not in p.excerpt
            or not instant(p.retrieved) <= instant(d.as_of)
            <= datetime.now(UTC)
        ):
            raise ValueError("check segment time or original sentence")
        key = p.locator, p.revision
        if key in seen:
            prior_input = {k: seen[key][k] for k in Segment.model_fields if k in seen[key]}
            original = Segment.model_validate(prior_input)
            # Delivery clocks and current-run proof receipts are not publisher
            # revisions. Keep the original arrival and alert for an unchanged
            # segment, while still rejecting backdating or altered content.
            if instant(p.retrieved) < instant(original.retrieved):
                raise ValueError("duplicate transcript receipt precedes its first recorded arrival")
            fields = {"retrieved", "reader_snapshot"}
            changed_proof = p.reader_snapshot and p.reader_snapshot != original.reader_snapshot
            if (
                original.model_dump(exclude=fields) != p.model_dump(exclude=fields)
                or changed_proof and reader_check != "verified"
            ):
                raise ValueError("conflicting transcript revision")
            continue
        prev = latest.get(p.locator)
        if (
            prev
            and (
                prev["revision"] != p.replaces
                or instant(p.retrieved) < instant(prev["retrieved"])
                or prev["status"] != "partial"
                and p.status != "correction"
            )
            or not prev
            and (p.status == "correction" or p.replaces)
        ):
            raise ValueError("link the replaced segment")
        notify = p.role == "management" and p.status != "partial" and reader_check in ("provided_excerpt", "verified")
        row = dict(
            **p.model_dump(),
            digest=digest(p.model_dump()),
            alert=digest([d.instrument, d.event, p.locator, p.revision]) if notify else None,
            prior_alert=prev and prev["alert"],
            time_issue=issues,
            reader_check=reader_check,
            reader_version=_reader_version(p),
        )
        latest[p.locator] = seen[key] = row
        history.append(row)
    return dict(
        history=history,
        rows=list(latest.values()),
        added=len(history) - len(old),
        status="offline",
        alerts=[r["alert"] for r in history[len(old) :] if r["alert"]],
    )
