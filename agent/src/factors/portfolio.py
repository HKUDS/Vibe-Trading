"""Pinned, cross-sectional Alpha Zoo strategy shared by history and Paper."""

from hashlib import sha256
from pathlib import Path

import numpy as np
import pandas as pd

from src.factors.registry import get_default_registry
from src.quantlib.combination import combine_factors

FIELDS = ("open", "high", "low", "close", "volume")


def factor_versions(ids):
    """Pin selected implementations and their shared operators.

    Args:
        ids: Ordered registry identifiers.

    Returns:
        Content digests for all required computation modules.

    Raises:
        ValueError: A selected factor cannot be computed from daily OHLCV.
    """
    registry = get_default_registry()
    root = Path(__file__).parent
    versions = {}
    for name in ("base.py", "_backend.py", "registry.py", "portfolio.py", "../quantlib/combination.py"):
        versions[name] = sha256((root / name).read_bytes()).hexdigest()
    for name in (
        "../factors/universe_history.py",
        "corporate.py",
        "calendar.py",
        "fx.py",
        "ledger.py",
        "binding.py",
        "_signal.py",
        "strategy.py",
        "settle.py",
        "../../backtest/action_history.py",
        "../../backtest/engines/base.py",
        "../../backtest/paper_replay.py",
        "fees.yaml",
        "price_limits.py",
        "price_limits.yaml",
        "calendars_extra.yaml",
        "fees.py",
        "rebalance.py",
        "booking.py",
        "fill.py",
        "matching/execution.py",
        "matching/volume_policy.py",
        "../quantlib/impact.py",
    ):
        versions["execution/" + name] = sha256((root.parent / "paper" / name).read_bytes()).hexdigest()
    for aid in ids:
        try:
            meta = registry.get(aid).meta
        except KeyError as exc:
            raise ValueError(f"Unknown factor {aid}") from exc
        missing = set(meta["columns_required"] + meta.get("extras_required", [])) - set(FIELDS)
        if meta.get("requires_sector"):
            missing.add("sector")
        if missing or "1D" not in meta["frequency"]:
            raise ValueError(f"{aid} requires inputs beyond daily OHLCV: {sorted(missing)}")
        versions[aid] = sha256(registry.get_source(aid).encode()).hexdigest()
    return versions


def top_weights(score, top_n):
    """Allocate equal slots in stable input order and leave unfilled slots in cash."""
    return score.rank(axis=1,ascending=False,method="first").le(top_n).astype(float)/top_n


def compute_portfolio(data_map, recipe, top_n, window, *, allow_empty=False, diagnostics=True):
    """Turn complete observations into next-session long-only targets.

    Args:
        data_map: OHLCV history through the decision close.
        recipe: Pinned factors, universe and combination policy.
        top_n: Number of securities to hold.
        diagnostics: Compute optional cross-factor research summaries.
        allow_empty: Permit an early warmup segment with no selections.
        window: Trailing realized one-session IC observations for dynamic weights.

    Returns:
        Per-symbol targets, scores, realized weights, raw factor panels and mean rank correlations.

    Raises:
        ValueError: Data, implementation or parameters do not match the recipe.
    """
    ids = recipe["ids"]
    if factor_versions(ids) != recipe["versions"]:
        raise ValueError("Alpha implementation changed. Generate and validate a new strategy version.")
    if sorted(data_map) != sorted(recipe["codes"]):
        raise ValueError("Incomplete Alpha Zoo universe. Restore missing instruments before running.")
    if type(top_n) is not int or not 0 < top_n <= len(data_map):
        raise ValueError("top_n must be within the pinned universe")
    if type(window) is not int or window < 2:
        raise ValueError("IC window must be at least two observations")
    frames = {c: data_map[c].loc[recipe["start"] :] for c in sorted(data_map)}
    calendar = next(iter(frames.values())).index
    retired = recipe.get("retired", {})
    snapshots = recipe.get("membership", [])
    if snapshots or retired:
        calendar = pd.DatetimeIndex(sorted(set().union(*(f.index for f in frames.values()))))
    if not len(calendar) or (
        not snapshots and not retired and any(not f.index.equals(calendar) for f in frames.values())
    ):
        raise ValueError("Aligned daily histories required. Check missing bars and listing dates.")
    if not calendar.is_unique or not calendar.is_monotonic_increasing:
        raise ValueError("Expected unique daily bars in ascending order")
    panel = {key: pd.DataFrame({c: df[key] for c, df in frames.items()}) for key in FIELDS}

    eligible = pd.DataFrame(True, index=calendar, columns=list(frames))
    for row in snapshots:
        eligible.loc[row["day"] :] = eligible.columns.isin(row["members"])
    for symbol, day in retired.items():
        eligible.loc[day:, symbol] = False
    if (
        any((~np.isfinite(values) & eligible).any().any() for values in panel.values())
        or (panel["volume"] < 0).any().any()
    ):
        raise ValueError("Missing or invalid daily OHLCV data")
    if snapshots or retired:
        panel = {key: values.where(eligible) for key, values in panel.items()}
    registry = get_default_registry()
    raw = {}
    for aid in ids:
        factor = registry.compute(aid, panel)
        # Eligibility is conservative for the strategy. Never change the registry's
        # missing-bar or smoother semantics for independent factor research.
        warmup = int(registry.get(aid).meta.get("min_warmup_bars", 0))
        factor = factor.where(np.isfinite(factor))
        factor.iloc[: max(0, warmup - 1)] = np.nan
        if snapshots or retired:
            factor = factor.where(eligible.rolling(max(1, warmup)).min().eq(1))
        raw[aid] = factor
    method = recipe["method"]
    # A one-session close label for t-1 is known at t. combine_factors uses
    # strictly earlier IC rows, including when the latest close is appended.
    forward = panel["close"].pct_change(fill_method=None).shift(-1) if method in ("ic", "icir") else None
    result = combine_factors(
        raw,
        forward,
        method=method,
        weights=recipe["weights"],
        window=window,
        min_periods=window,
        min_assets=min(5, len(frames)),
        diagnostics=diagnostics,
    )
    score = result.composite.where(result.weights.notna().all(axis=1), axis=0)
    for values in raw.values():
        score = score.where(values.notna())
    # No reweighting around missing inputs, deterministic ties by canonical symbol.
    selected = top_weights(score,top_n)
    if not allow_empty and not selected.any().any():
        raise ValueError("No eligible scores. Supply more history or check cross-sectional variation.")
    return {code: selected[code] for code in frames}, score, result.weights, raw, result.diagnostics.get("correlation")
