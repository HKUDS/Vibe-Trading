"""Daily request coverage using Paper's exchange calendar without fetching prices."""

from datetime import date, timedelta
from src.paper.calendar import MARKETS, session


def coverage(request):
    """Classify requested daily bars, leaving unknown sessions unresolved.

    Args:
        request: Symbol, market, window, observed dates, sources and exceptions.

    Returns:
        Missing dates, freshness, calendar closures and actual fallback.
    """
    start, end = map(date.fromisoformat, (request["start"], request["end"]))
    if not 0 <= (end - start).days <= 36525:
        raise ValueError("invalid request interval")
    market = request["market"]
    if market not in MARKETS or not request["symbol"] or not request["source"]:
        raise ValueError("provide an exchange, symbol and source")
    if not isinstance(request["observed"], list):
        raise ValueError("provide observed dates")
    observed = set(request["observed"])
    for item in observed:
        if date.fromisoformat(item).isoformat() != item:
            raise ValueError("use ISO session dates")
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
                evidence = request.get("exceptions", {}).get(label, {})
                gaps.append(
                    dict(
                        day=label,
                        reason=evidence.get("reason") if evidence.get("source") else "unknown",
                        source=evidence.get("source"),
                    )
                )
        day += timedelta(days=1)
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
