"""Daily request coverage using Paper's exchange calendar without fetching prices."""

from datetime import date, timedelta
from typing import Annotated

from pydantic import Field, ValidationError

from src.paper.calendar import MARKETS, session
from .thesis_case import _Model


Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", json_schema_extra={"format": "date"})]


class ExceptionEvidence(_Model):
    reason: str | None = None
    source: str | None = None


class DatedException(ExceptionEvidence):
    day: Day


class Request(_Model):
    market: str = Field(json_schema_extra={"enum": list(MARKETS)})
    symbol: str = Field(min_length=1)
    source: str = Field(min_length=1)
    start: Day
    end: Day
    observed: list[Day]
    fallback: str | None = None
    exceptions: dict[Day, ExceptionEvidence] | list[DatedException] = Field(
        default_factory=dict,
        description="Missing session evidence by ISO date or rows with day, reason and source. Use halt only with a notice.",
    )


def coverage(request):
    """Classify requested daily bars, leaving unknown sessions unresolved.

    Args:
        request: Symbol, market, window, observed dates, sources and exceptions.

    Returns:
        Missing dates, freshness, calendar closures and actual fallback.
    """
    try:
        request = Request.model_validate(request).model_dump(exclude_none=True)
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors())
        raise ValueError("Invalid data-coverage/v1 fields: " + fields + ". Use {market:'us',symbol:'AAPL.US',"
                         "source:'calendar-only check',start:'2025-01-09',end:'2025-01-09',observed:[]}. "
                         "Use singular symbol and start/end, not dates/symbols; query the schema for all fields.") from None
    start, end = map(date.fromisoformat, (request["start"], request["end"]))
    if not 0 <= (end - start).days <= 36525:
        raise ValueError("invalid request interval")
    market = request["market"]
    if market not in MARKETS or not request["symbol"] or not request["source"]:
        raise ValueError("provide market from " + ", ".join(MARKETS) + ", singular symbol and source")
    if not isinstance(request["observed"], list):
        raise ValueError("provide observed dates")
    observed = set(request["observed"])
    for item in observed:
        if date.fromisoformat(item).isoformat() != item:
            raise ValueError("use ISO session dates")
    evidence_by_day = request["exceptions"]
    if isinstance(evidence_by_day, list):
        mapped = {row["day"]: row for row in evidence_by_day}
        if len(mapped) != len(evidence_by_day):
            raise ValueError("Use one exception per missing session. Reconcile duplicate dates first.")
        evidence_by_day = mapped
    closed, unknown, expected, gaps = [], [], [], []
    day = start
    while day <= end:
        label = day.isoformat()
        s = session(market, day)
        if s is None:
            closed.append(label)
        elif not s.scheduled:
            unknown.append(label)
        else:
            expected.append(label)
            if label not in observed:
                evidence = evidence_by_day.get(label, {})
                source = (evidence.get("source") or "").strip()
                reason = (evidence.get("reason") or "").strip()
                gaps.append(
                    dict(
                        day=label,
                        reason=reason if source and reason else "unknown",
                        source=evidence.get("source"),
                    )
                )
        day += timedelta(days=1)
    if set(evidence_by_day).difference(row["day"] for row in gaps):
        raise ValueError("Exceptions must refer to missing sessions in this window. Exclude closures and observed dates.")
    last = max(observed.intersection(expected), default=None)
    return dict(
        symbol=request["symbol"],
        source=request["source"],
        fallback=request.get("fallback"),
        expected=expected,
        closed=closed,
        unknown=unknown,
        gaps=gaps,
        last=last,
        stale=bool(expected and last != expected[-1]),
        comparable=bool(expected and not gaps and not unknown),
    )
