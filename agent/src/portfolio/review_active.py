"""Dated benchmark-relative sector and ex ante tracking-error limits."""

from datetime import date, datetime
from typing import Literal
from pydantic import Field, AwareDatetime
import numpy as np
from .review_market import Evidence, Text, Fraction, Money


class Return(Evidence):
    day: date
    returns: dict[Text, Money]


class SectorExposure(Evidence):
    """Dated sector shares of one instrument's NAV; cash has no stock industry."""

    kind: Literal["equity", "equity_etf", "cash", "derivative", "other"]
    as_of: date
    available_at: AwareDatetime
    source: Text
    weights: dict[Text, Fraction] = Field(description="Industry fractions of this instrument's NAV, with cash and unknown outside stock industries. Do not normalize an equity-only breakdown to NAV.")
    cash: Fraction = 0
    unknown: Fraction = 0


class Risk(Evidence):
    benchmark: Text
    as_of: date
    source: Text
    weights: dict[Text, Fraction] = Field(description="Benchmark allocation in traded canonical instruments. For SPY ETF itself use US:SPY=1; its dated sector_weights provide industry exposure. The covariance then needs actual portfolio and benchmark instruments, not all underlying index stocks.")
    sectors: dict[Text, Text] = Field(default_factory=dict)
    sector_weights: dict[Text, SectorExposure] = Field(default_factory=dict,
        description="For an ETF use dated fractional industry exposure instead of assigning it one industry. Fractions use instrument NAV; declared cash stays outside stock sectors, unknown coverage blocks sector optimization.")
    sector_cap: Fraction
    tracking_cap: Fraction
    window: list[Return] = Field(max_length=756)
    returns_source: str = ""
    returns_available_at: AwareDatetime | None = None
    returns_as_of: AwareDatetime | None = None


def setup(risk, start, day, *, cutoff=None, kinds=None):
    names = sorted((set(start) | set(risk.weights)) - {"CASH"})
    if (
        not names
        or abs(sum(risk.weights.values()) - 1) > 1e-8
        or risk.as_of.isoformat() > day
        or any(k not in risk.sectors and k not in risk.sector_weights for k in names)
    ):
        raise ValueError("benchmark coverage")
    dates = [v.day for v in risk.window]
    if (
        len(dates) < 3
        or dates != sorted(set(dates))
        or str(dates[-1]) > day
        or any(set(names) - v.returns.keys() for v in risk.window)
    ):
        raise ValueError("covariance coverage")
    if risk.returns_available_at is not None or risk.returns_as_of is not None:
        if cutoff is None:
            raise ValueError("provide a valuation timestamp for the saved return receipt")
        at = datetime.fromisoformat(cutoff) if isinstance(cutoff, str) else cutoff
        known = [v for v in (risk.returns_available_at, risk.returns_as_of) if v is not None]
        if at.tzinfo is None or any(v > at for v in known):
            raise ValueError("return receipt is newer than the valuation; refresh its marks after "
                             + max(known).isoformat())
    returns = np.array([[v.returns[n] for n in names] for v in risk.window], float)
    cov = np.atleast_2d(np.cov(returns.T)) * 252
    baseline = np.array([risk.weights.get(n, 0.0) for n in names])
    exposures = {}
    sources = {}
    if set(risk.sector_weights) - set(names):
        raise ValueError("sector evidence must name active equity instruments; cash is excluded")
    for name in names:
        if name not in risk.sector_weights:
            if kinds and kinds.get(name) == "etf":
                raise ValueError("an ETF needs dated fractional sector_weights, not one stock industry")
            exposures[name] = {risk.sectors[name]: 1.0}
            continue
        record = risk.sector_weights[name]
        if cutoff is None:
            raise ValueError("provide a valuation timestamp for dated sector evidence")
        at = datetime.fromisoformat(cutoff) if isinstance(cutoff, str) else cutoff
        if (at.tzinfo is None or record.as_of.isoformat() > day or record.available_at > at
                or record.available_at.date() < record.as_of):
            raise ValueError("sector evidence was unavailable at this valuation cutoff")
        if (record.kind not in ("equity", "equity_etf")
                or kinds and name in kinds and kinds[name] not in ("stock", "equity", "etf")):
            raise ValueError("cash and derivative exposure cannot be assigned to stock sectors")
        if kinds and ((kinds.get(name) == "etf" and record.kind != "equity_etf")
                      or (kinds.get(name) in ("stock", "equity") and record.kind != "equity")):
            raise ValueError("sector evidence kind disagrees with the selected equity or ETF")
        if (record.unknown > 0
                or abs(sum(record.weights.values()) + record.cash + record.unknown - 1) > 1e-8):
            raise ValueError("sector coverage incomplete; keep cash or unknown residual explicit, never normalize")
        exposures[name] = dict(record.weights)
        sources[name] = dict(as_of=str(record.as_of), available_at=record.available_at.isoformat(),
                             source=record.source, kind=record.kind, cash=record.cash, unknown=record.unknown)
    sectors = sorted(set().union(*(set(r) for r in exposures.values())))
    matrix = np.array([[exposures[n].get(k, 0.0) for n in names] for k in sectors]).reshape(len(sectors), len(names))

    def active(w):
        return np.array([w.get(n, 0.0) for n in names]) - baseline

    def assess(w):
        a = active(w)
        by_sector = matrix @ a
        te = float(np.sqrt(max(0.0, a @ cov @ a)))
        return dict(
            projected_te=te,
            active_sector=dict(zip(sectors, by_sector.tolist())),
            **({"returns_source": risk.returns_source,
                "returns_available_at": risk.returns_available_at.isoformat() if risk.returns_available_at else None,
                "returns_as_of": risk.returns_as_of.isoformat() if risk.returns_as_of else None,
                "return_observations": len(dates)} if risk.returns_source else {}),
            **({"sector_evidence": sources, "cash_sector_exposure": 0.0} if sources else {}),
            eligible=bool(te <= risk.tracking_cap + 1e-9 and np.max(abs(by_sector), initial=0) <= risk.sector_cap + 1e-9),
        )

    return names, baseline, matrix, cov, assess


def from_market(inputs, targets, run_dir, roots):
    """Build a common daily return panel from the current verified market artifact.

    Args:
        inputs: Active-risk request with market_result instead of window.
        targets: The selected book's declared canonical allocation identifiers.
        run_dir: Authorized current run or session workspace.
        roots: Existing file permission roots.

    Returns:
        Canonical risk inputs, with exact receipt and availability evidence. These
        are price-return covariance inputs, not realized tracking-error statistics.
    """
    from datetime import UTC, time, timedelta
    import json
    import math
    from src.projects.market_input import market_payload
    from src.tools.path_utils import safe_run_dir
    from src.paper.calendar import session, next_session
    from src.paper.prices import normalize
    from .review_market import identity

    if roots is None or {"window", "returns_source", "returns_available_at", "returns_as_of"} & inputs.keys():
        raise ValueError("use current market_result instead of window and its return provenance")
    data = dict(inputs)
    ref = data.pop("market_result")
    payload = market_payload(ref, run_dir, roots)
    declared = set(targets or {})
    # A linked budget may supply targets only after the immutable book is
    # validated. Retain the full authorized receipt in that case; setup still
    # requires every actual held and benchmark name before it can assess risk.
    if not declared:
        declared = {identity(symbol) for symbol in payload if not symbol.startswith("_")}
        if None in declared:
            raise ValueError("fetch a complete daily result with qualified equity listings")
    wanted = (declared | set(data.get("weights", {}))) - {"CASH"}
    if not wanted:
        raise ValueError("select the quoted equity instruments and benchmark")
    series, provenance, clocks = {}, {}, {}
    for symbol, rows in payload.items():
        key = identity(symbol)
        if key not in wanted:
            continue
        code, market = normalize(symbol)
        meta = payload["_provenance"].get(symbol, {})
        if (code != symbol or market != "us" or meta.get("quote_currency") != "USD"
                or meta.get("timestamp_basis") != "session_date" or not meta.get("source")
                or not meta.get("adjustment")):
            raise ValueError("fetch full same-basis US daily USD prices with max_rows=0")
        if isinstance(rows, dict) and rows.get("truncated") is False:
            rows = rows.get("data")
        if not isinstance(rows, list) or len(rows) < 4:
            raise ValueError("at least four complete daily closes per risk instrument are required")
        prices = {}
        for row in rows:
            stamp = datetime.fromisoformat(row["trade_date"])
            trading = session("us", stamp.date())
            close = row.get("close")
            if (stamp.time() != time.min or not trading or not trading.scheduled or stamp.date() in prices
                    or type(close) not in (int, float) or not math.isfinite(close) or close <= 0):
                raise ValueError("expected one positive close per exchange session")
            prices[stamp.date()] = close
            clocks[stamp.date()] = trading.closes
        if key in series:
            raise ValueError("duplicate listing in risk return source")
        series[key] = prices
        provenance[key] = {k: meta[k] for k in ("source", "adjustment", "quote_currency", "timestamp_basis")}
    if set(series) != wanted or len({v["adjustment"] for v in provenance.values()}) != 1:
        raise ValueError("fetch every portfolio and benchmark instrument with a common price basis")
    dates = sorted(next(iter(series.values())))
    if any(set(prices) != set(dates) for prices in series.values()):
        raise ValueError("common risk window has missing sessions; do not drop a missing instrument or date")
    for a, b in zip(dates, dates[1:]):
        if next_session("us", a + timedelta(days=1)).day != b:
            raise ValueError("risk return source skips an exchange session")
    request = payload.get("_request_window", {})
    start = date.fromisoformat(request["analysis_start"]) if request.get("analysis_start") else dates[0]
    end = date.fromisoformat(request["analysis_end"]) if request.get("analysis_end") else dates[-1]
    through = date.fromisoformat(data["as_of"])
    window = [dict(day=str(day), returns={key: prices[day] / prices[prior] - 1 for key, prices in series.items()})
              for prior, day in zip(dates, dates[1:]) if start <= day <= end]
    if not 3 <= len(window) <= 756 or date.fromisoformat(window[-1]["day"]) > through:
        raise ValueError("choose 3..756 completed daily returns no later than the risk cutoff")
    path = safe_run_dir(str(run_dir), roots=roots) / "tool-results" / ref / "result.json"
    data.update(window=window, returns_source=json.dumps(dict(market_result=ref, series=provenance), sort_keys=True),
                returns_available_at=datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(),
                returns_as_of=clocks[date.fromisoformat(window[-1]["day"] )].isoformat())
    return data
