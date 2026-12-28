"""Relative performance on reconciled close-to-close periods."""

from dataclasses import asdict
from datetime import date
from pydantic import Field

from .review_basket_views import SectorTag, Spread
from .review_market import Currency, Evidence, Money, Text
from .review_basket_relative import BasketPin, BenchmarkClose


class AttributionPeriod(Evidence):
    start: date
    end: date
    weights: dict[Text, Money]
    benchmark_weights: dict[Text, Money]
    returns: dict[Text, Money]
    benchmark_returns: dict[Text, Money]


class Factors(Evidence):
    exposures: dict[Text, dict[Text, Money]]
    covariance: dict[Text, dict[Text, Money]]
    returns: dict[Text, Money]
    specific: dict[Text, Money]


class Relative(Evidence):
    benchmark: Text
    currency: Currency
    source: Text
    periods: list[AttributionPeriod] = Field(default_factory=list, max_length=252)
    basket: BasketPin | None = None
    benchmark_closes: list[BenchmarkClose] = Field(default_factory=list, max_length=1000)
    benchmark_source: Text | None = None
    factors: Factors | None = None
    sector_tags: list[SectorTag] = Field(default_factory=list, max_length=500)
    market_model: bool = Field(False, strict=True)
    spreads: list[Spread] = Field(default_factory=list, max_length=5)
    versions: list[Text] = Field(default_factory=list, max_length=20)
    fx_csv: str | None = None
    version: Text | None = None
    binding: Text | None = None
    report: Text | None = None
    uncovered: list[Text] = Field(default_factory=list)


def relative(case, research):
    """Reject unmatched wealth or dates before labeling a breakdown as account data."""
    from src.quantlib.attribution import brinson_fachler, carino_link
    from src.api.attribution_core import _attribution_round_values

    if case.basket:
        from .review_basket_relative import basket_relative

        return basket_relative(case)
    if case.sector_tags or case.spreads or case.market_model or not case.periods or case.benchmark_closes or case.benchmark_source:
        raise ValueError("Choose matched attribution periods or one saved basket with benchmark closes.")

    parts = []
    for i, p in enumerate(case.periods):
        if p.end <= p.start or (i and p.start != case.periods[i - 1].end):
            raise ValueError("align attribution periods")
        parts.append(brinson_fachler(p.weights, p.benchmark_weights, p.returns, p.benchmark_returns))
    total = carino_link(parts)
    start, end = str(case.periods[0].start), str(case.periods[-1].end)
    bridge = None
    scope = "local_panel"
    if case.versions:
        if case.version or case.binding or case.report:
            raise ValueError("choose one source")
        if len(case.versions) > 1:
            from .combined import combined_attribution

            bridge = combined_attribution(
                case.versions, case.currency, anchor=start, through=end, fx_csv=case.fx_csv, account_breakdown=True
            )
            if bridge["status"] != "ok":
                return bridge
        else:
            from .attribution import journal_attribution

            original = journal_attribution(case.versions[0], end=end)
            days = [r["date"] for r in original["curve"] if r["date"] > start]
            if not days:
                raise ValueError("journal_window")
            bridge = journal_attribution(case.versions[0], start=days[0], end=end)
            if bridge.get("opening_close") != start or bridge["end"] != end or bridge["currency"] != case.currency:
                raise ValueError("journal_window")
        scope = "journal"
        observed = bridge["twr"]
    elif case.version or case.binding or case.report:
        scope = "shadow" if case.binding else "backtest"
        choices = [
            r
            for r in (research or {}).get("rows", [])
            if r.get("stage") == scope
            and not r.get("reason")
            and r.get("version") == case.version
            and r.get("currency") == case.currency
            and r.get("start") == start
            and r.get("end") == end
            and (r.get("binding") == case.binding if case.binding else case.report and r.get("report") == case.report)
        ]
        if len(choices) != 1:
            raise ValueError("pin a matching strategy or Paper window")
        bridge = choices[0]
        observed = bridge["total_return"]
    if bridge and (observed is None or abs(total.portfolio_return - observed) > 1e-7):
        raise ValueError("return_mismatch")
    result = dict(
        **asdict(total),
        scope=scope,
        source=case.source,
        start=start,
        end=end,
        currency=case.currency,
        benchmark=case.benchmark,
        uncovered=case.uncovered,
        bridge=bridge,
        rows=[dict(start=str(p.start), end=str(p.end), **asdict(r)) for p, r in zip(case.periods, parts)],
    )
    if case.factors:
        import pandas as pd
        from src.quantlib.factormodel import factor_risk_decomposition, factor_return_attribution

        f = case.factors
        if len(parts) != 1:
            raise ValueError("factor inputs require one matched window")
        risk = factor_risk_decomposition(
            case.periods[0].weights,
            pd.DataFrame.from_dict(f.exposures, orient="index"),
            pd.DataFrame(f.covariance),
            f.specific,
        )
        pnl = factor_return_attribution(risk.portfolio_exposures, pd.Series(f.returns), total.portfolio_return)
        result.update(
            factors=pnl.to_dict(),
            risk=risk.factor_risk_contributions.to_dict(),
            volatility=risk.total_volatility,
            specific=risk.specific_variance_fraction,
        )
    import json

    return _attribution_round_values(json.loads(json.dumps(result)))
