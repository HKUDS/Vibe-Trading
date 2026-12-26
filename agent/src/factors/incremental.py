"""Paired point-in-time factor comparison over local close-to-next-session panels."""

from datetime import date
import math
import re

import pandas as pd

from .universe_history import Roster
from .registry import get_default_registry, RegistryError, SkipAlpha
from src.quantlib.combination import combine_factors
from pydantic import Field


class _IndexRoster(Roster):
    # An index of 500 companies can have multiple listed share classes.
    members: list[str] = Field(max_length=600)


def _paper(spec, candidate, registry):
    if not spec:
        return None
    pages = spec["pages"]
    formula = spec["formula"]
    if not formula.strip() or formula not in pages[str(spec["page"])]:
        raise ValueError("formula absent from cited page")
    matches = [
        i for i in registry.list() if "".join(registry.get(i).meta["formula_latex"].split()) == "".join(formula.split())
    ]
    required = (
        "universe",
        "published",
        "holding",
        "cost_bps",
        "missing",
        "benchmark",
        "claimed_return",
        "start",
        "end",
        "rule",
    )

    def supported(key):
        text = pages.get(str(spec.get("citations", {}).get(key)), "")
        token = r"(?<![\w.])" + re.escape(str(spec[key])) + r"(?!\w|\.\d)"
        if key not in ("claimed_return", "cost_bps"):
            return bool(re.search(token, text))
        label = r"(?:cost(?:_bps)?|fees?|成本|费率)" if key == "cost_bps" else r"(?:claimed_return|return|收益率)"
        return any(re.search(label + r"[:=\s]*" + token, line, re.I) for line in text.splitlines())

    missing = [k for k in required if spec.get(k) in ("", None) or not supported(k)]
    return dict(
        matching_formula=matches,
        missing=missing,
        claimed=spec.get("claimed_return"),
        strict=None,
        alternative=None,
        formula_match=candidate in matches,
    )


def compare_increment(data):
    """Measure one addition at fixed universe, exposure rule, window and fees.

    Args:
        data: User panel, dated rosters, candidate and sealed comparison terms.

    Returns:
        Daily coverage, incremental metrics and optional paper reconciliation.
    """
    registry = get_default_registry()
    base = data["base"]
    candidate = data["candidate"]
    if not base or not isinstance(base, list) or len(set(base)) != len(base):
        raise ValueError("unique base factors required")
    paper = _paper(data.get("paper"), candidate, registry)
    bars = pd.DataFrame(data["bars"])
    if bars.empty or bars.duplicated(["day", "symbol"]).any():
        raise ValueError("missing or duplicate bars")
    bars["day"] = pd.to_datetime(bars["day"], format="%Y-%m-%d", errors="raise")
    panel = {
        k: bars.pivot(index="day", columns="symbol", values=k).sort_index().astype(float)
        for k in bars.columns
        if k not in ("symbol", "day")
    }
    dates = panel["close"].index
    fee = float(data["cost_bps"]) / 10000
    if not 0 <= fee < 1 or not (date.fromisoformat(data["locked_through"]) < date.fromisoformat(data["test_start"])):
        raise ValueError("require a later test period and a valid cost")
    rosters = sorted((_IndexRoster.model_validate(r) for r in data.get("membership", [])), key=lambda r: r.day)
    if len({r.day for r in rosters}) != len(rosters):
        raise ValueError("duplicate roster")
    # Limit cross-sectional computations to the roster that was known at
    # signal time. A later addition must never influence earlier ranks.

    duplicates = set(base)
    result = dict(status="measured", biased=not rosters, duplicate=None, coverage=[], paper=paper)
    keys = list(dict.fromkeys([*base, candidate]))
    for key in keys:
        if (key.startswith("local:") and key not in panel) or (
            not key.startswith("local:") and key not in registry.list()
        ):
            return dict(result, status="failed", reason="unknown_factor", factor=key)
    if data.get("universe", "").upper() in ("SP500", "S&P500"):
        from src.projects.data_coverage import coverage

        result["calendar"] = coverage(
            dict(
                market="us",
                symbol="SP500",
                source="panel",
                start=data["locked_through"],
                end=data.get("test_end", dates[-1].date().isoformat()),
                observed=[d.date().isoformat() for d in dates],
            )
        )
        if not result["calendar"]["comparable"]:
            result["status"] = "insufficient"
    portfolios = [[], [], []]
    for prior, today in zip(dates, dates[1:]):
        day = today.date().isoformat()
        if day < data["test_start"] or day > data.get("test_end", day):
            continue
        eligible = [r for r in rosters if r.day <= day]
        if eligible and eligible[-1].known_on > prior.date().isoformat():
            eligible = []
        members = (eligible[-1].members if eligible else []) if rosters else list(panel["close"].columns)

        def valid(code):
            return code in panel["close"] and all(
                math.isfinite(v) and v > 0
                for v in [panel["close"].at[prior, code], panel["open"].at[today, code], panel["close"].at[today, code]]
            )

        missing = [c for c in members if not valid(c)]
        active = tuple(c for c in members if c in panel["close"])
        scores = {}
        if active:
            subset = {key: frame.loc[:prior, list(active)] for key, frame in panel.items()}
            scores = {}
            for key in keys:
                if key.startswith("local:"):
                    scores[key] = subset[key]
                    continue
                try:
                    scores[key] = registry.compute(key, subset)
                except (SkipAlpha, RegistryError, KeyError) as exc:
                    return dict(result, status="failed", reason=str(exc), factor=key)

        unavailable = [
            c for c in members if c not in missing and any(not math.isfinite(df.at[prior, c]) for df in scores.values())
        ]
        result["coverage"].append(
            dict(
                day=day,
                members=members,
                missing=missing,
                unavailable=unavailable,
                coverage=(len(members) - len(missing)) / len(members) if members else None,
            )
        )
        if missing or unavailable or len(members) < 2:
            result["status"] = "insufficient"
            continue
        duplicates.intersection_update(k for k in base if scores[k].loc[prior].equals(scores[candidate].loc[prior]))
        change = panel["close"].loc[today, members] / panel["open"].loc[today, members] - 1
        for portfolio, components in zip(portfolios, (base, [*base, candidate], [candidate])):
            panels = {str(i): scores[k].loc[[prior], members].rank(axis=1, pct=True) for i, k in enumerate(components)}
            combined = combine_factors(panels, standardize=False, diagnostics=False).composite.iloc[0]
            chosen = combined[combined == combined.max()].index
            # Intraday portfolios open from cash, close flat, pay both legs.
            gross = float(change.loc[chosen].mean())
            portfolio.append((gross - fee * (2 + gross), 2 + gross))
    if not portfolios[0] or result["status"] != "measured":
        return dict(result, status="insufficient")

    def metrics(series):
        equity = pd.Series([1.0, *(1 + r for r, _ in series)]).cumprod()
        return dict(
            total_return=float(equity.iloc[-1] - 1),
            drawdown=float((equity / equity.cummax() - 1).min()),
            turnover=sum(t for _, t in series),
        )

    result["duplicate"] = next((k for k in base if k in duplicates), None)
    original, added, alone = map(metrics, portfolios)
    result.update(original=original, added=added, delta={k: added[k] - original[k] for k in original})
    if paper:
        spec = data["paper"]
        strict = (
            not paper["missing"]
            and paper["formula_match"]
            and rosters
            and spec["universe"] == data["universe"]
            and spec["cost_bps"] == data["cost_bps"]
            and spec["holding"] == "next_open_to_close"
            and spec["missing"] == "reject"
            and spec["benchmark"] == "cash"
            and date.fromisoformat(spec["published"]) <= date.fromisoformat(data["locked_through"])
            and spec.get("rule") == "equal_top_rank"
            and spec.get("start") == data["test_start"]
            and spec.get("end") == data.get("test_end", dates[-1].date().isoformat())
        )
        paper["strict" if strict else "alternative"] = alone
    return result
