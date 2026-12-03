"""Bench one zoo on several universes at once and write one JSON for all of them.

``vibe-trading alpha bench --universe sp500,nifty100,hsi --zoo X --period Y``
lands here. Each universe is benched in its own process
(``concurrent.futures.ProcessPoolExecutor``, ``max_workers = min(number of
universes, os.cpu_count())``). A universe that fails is recorded with
``status: "error"`` and its message; the others still run.

Universes are looked up through the same tables a single-universe bench uses
(``_UNIVERSE_CHOICES`` in the CLI, ``_UNIVERSE_TAG`` and
``_load_universe_panel`` in ``src.tools.alpha_bench_tool``), so a universe
added there is available here with no change to this module.

Output::

    {"run_id", "created_at", "zoo", "period", "horizon", "method",
     "universes": [
        {"universe", "market", "currency", "start", "end", "n_assets",
         "status", "error",
         "factors": [{"name", "ic_mean", "ic_ir", "ls_sharpe_local",
                      "ls_sharpe_usd", "turnover", "n_periods"}],
         "skipped": [{"name", "reason"}]}]}

Per factor, over the periods that have a cross-sectional IC:

* ``ic_mean`` and ``ic_ir``: mean rank IC and mean / std of the IC series,
  computed and rounded exactly as ``bench_runner.run_bench`` computes
  ``ic_mean`` and ``ir``, so the numbers match a single-universe bench.
* ``ls_sharpe_local``: Sharpe of an equal-weight long-short portfolio, long
  the top and short the bottom :data:`LS_QUANTILE` of names by factor rank,
  gross of costs, in the universe's own currency. Per period, not annualised
  (``src.quantlib.multipletesting.sharpe_ratio``), so it pairs with
  ``n_periods`` in ``deflated_sharpe_ratio``.
* ``ls_sharpe_usd``: ``null`` until FX conversion to USD is available.
* ``turnover``: mean one-way turnover of that portfolio per rebalance, the
  fraction of each leg replaced (0 = unchanged, 1 = fully replaced).
* ``n_periods``: number of periods behind all of the above.

Workers use the ``spawn`` start method: each one fetches market data over the
network, which is not safe in a forked child of a multi-threaded parent.
"""

from __future__ import annotations

import math
import multiprocessing
import os
import secrets
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

#: Share of names in each leg of the long-short portfolio (quintiles).
LS_QUANTILE = 0.2

#: How each number in the output is computed; written into every run.
METHOD = {
    "ic": "Spearman rank IC per period against the forward return",
    "ic_ir": "mean(IC) / std(IC), per period",
    "long_short": f"equal-weight top {LS_QUANTILE:.0%} minus bottom {LS_QUANTILE:.0%} by factor rank, gross of costs",
    "sharpe": "per period, not annualised",
    "turnover": "mean one-way turnover per rebalance (fraction of each leg replaced)",
}

_START_METHOD = "spawn"

PanelLoader = Callable[[str, str], dict]


def _round(value: Any, digits: int) -> float | None:
    """Round a finite number; ``None`` for NaN, infinities and missing values."""
    if value is None:
        return None
    value = float(value)
    return round(value, digits) if math.isfinite(value) else None


def _market(universe: str) -> str | None:
    """Market code from ``_UNIVERSE_TAG`` (``equity_us`` -> ``us``); None if untagged."""
    from src.tools.alpha_bench_tool import _UNIVERSE_TAG

    tag = _UNIVERSE_TAG.get(universe)
    return tag.removeprefix("equity_") if isinstance(tag, str) else None


def _currency(panel: dict[str, Any]) -> str | None:
    """The panel's quote currency, or None when it cannot be told.

    A loader that states ``_meta["currency"]`` wins. Otherwise the currency is
    read off the instrument codes (``AAPL.US`` -> USD) and reported only when
    every instrument agrees.
    """
    meta = panel.get("_meta")
    if isinstance(meta, dict) and isinstance(meta.get("currency"), str):
        return meta["currency"]
    # Imported outside the try: if this helper moves again, fail loudly
    # instead of silently reporting every currency as None.
    from src.product.identity.normalize import _infer_currency

    try:
        found = {_infer_currency(str(code)) for code in panel["close"].columns}
    except Exception:  # noqa: BLE001 — a label, never worth failing the universe
        return None
    return found.pop() if len(found) == 1 and None not in found else None


def factor_metrics(
    factor_df: Any, return_df: Any, *, quantile: float = LS_QUANTILE
) -> dict[str, Any]:
    """IC, IC IR, long-short Sharpe and turnover for one factor on one universe.

    Args:
        factor_df: Factor values; index = date, columns = instruments.
        return_df: Forward returns aligned to the factor date
            (``_compute_forward_returns``).
        quantile: Share of names held in each leg.

    Returns:
        The factor's output fields after ``name``, in output order. The
        long-short portfolio is formed on the same periods as the IC series,
        so ``n_periods`` counts both.

    Raises:
        RuntimeError: Fewer than two periods have an IC.
    """
    import numpy as np

    from src.factors.factor_analysis_core import compute_ic_series
    from src.quantlib.multipletesting import sharpe_ratio

    ic = compute_ic_series(factor_df, return_df)
    if len(ic) < 2:
        raise RuntimeError("insufficient IC observations (need at least 2)")
    ic_mean = float(ic.mean())
    ic_std = float(ic.std())
    ic_ir = ic_mean / ic_std if ic_std > 0 else 0.0

    codes = factor_df.columns.intersection(return_df.columns)
    returns = return_df.loc[ic.index, codes]
    valid = factor_df.loc[ic.index, codes].notna() & returns.notna()
    # Ties broken by column order, as in compute_group_equity.
    ranks = factor_df.loc[ic.index, codes].where(valid).rank(axis=1, method="first")
    n_valid = valid.sum(axis=1)
    per_leg = np.maximum(1, np.floor(n_valid * quantile)).astype(int)
    long_leg = ranks.gt(n_valid - per_leg, axis=0)
    short_leg = ranks.le(per_leg, axis=0)
    weights = (long_leg.astype(float) - short_leg.astype(float)).div(per_leg, axis=0)

    ls_returns = (weights * returns.where(valid, 0.0)).sum(axis=1)
    try:
        ls_sharpe = sharpe_ratio(ls_returns.to_numpy())
    except ValueError:
        ls_sharpe = float("nan")
    # Each leg holds weights summing to 1 in absolute value, so sum|dw| is 4
    # when both legs are replaced outright; a quarter of it is one-way turnover.
    turnover = float(weights.diff().abs().sum(axis=1).iloc[1:].mean()) / 4.0

    return {
        "ic_mean": _round(ic_mean, 6),
        "ic_ir": _round(ic_ir, 4),
        "ls_sharpe_local": _round(ls_sharpe, 6),
        "ls_sharpe_usd": None,
        "turnover": _round(turnover, 4),
        "n_periods": int(len(ic)),
    }


def _entry(universe: str, period: str) -> dict[str, Any]:
    """A universe's output entry before anything has been loaded."""
    try:
        from src.tools.alpha_bench_tool import _parse_period

        start, end = _parse_period(period)
    except Exception:  # noqa: BLE001 — a bad period surfaces as the load error
        start = end = None
    try:
        market = _market(universe)
    except Exception:  # noqa: BLE001
        market = None
    return {
        "universe": universe,
        "market": market,
        "currency": None,
        "start": start,
        "end": end,
        "n_assets": None,
        "status": "error",
        "error": None,
        "factors": [],
        "skipped": [],
    }


def bench_universe(
    universe: str,
    *,
    zoo: str | None,
    period: str,
    horizon: int = 1,
    load_panel: PanelLoader | None = None,
    registry: Any = None,
) -> dict[str, Any]:
    """Bench every selected factor on one universe; never raises.

    Args:
        universe: Universe key understood by ``_load_universe_panel``.
        zoo: Zoo id, or ``None`` for every registered alpha.
        period: ``YYYY-YYYY`` or ``YYYY-MM-DD/YYYY-MM-DD``.
        horizon: Forward-return horizon in bars, as in ``alpha bench``.
        load_panel: Panel loader ``(universe, period) -> panel``; defaults to
            ``_load_universe_panel``.
        registry: Alpha registry; defaults to ``get_default_registry()``.

    Returns:
        This universe's entry in the output (see the module docstring), with
        ``status`` ``"ok"``, or ``"error"`` and the message in ``error``.
    """
    entry = _entry(universe, period)
    try:
        from src.factors.registry import RegistryError, SkipAlpha, get_default_registry
        from src.tools import alpha_bench_tool as tool

        reg = registry if registry is not None else get_default_registry()
        alpha_ids = reg.list(zoo=zoo) if zoo else reg.list()
        if not alpha_ids:
            entry["error"] = f"no alphas registered under zoo={zoo!r}"
            return entry
        alpha_ids, excluded = tool._split_alphas_by_universe_support(
            reg, alpha_ids, universe
        )
        entry["skipped"] = [
            {
                "name": aid,
                "reason": f"needs SEC US filings (fund:* inputs), which {universe} does not have",
            }
            for aid in excluded
        ]
        if not alpha_ids:
            entry["error"] = (
                f"all {len(excluded)} selected alphas need SEC US filings (fund:* inputs)"
            )
            return entry

        try:
            tool._validate_bench_data_requirements(reg, alpha_ids, universe)
            panel = (load_panel or tool._load_universe_panel)(universe, period)
        except (ValueError, NotImplementedError, RuntimeError) as exc:
            entry["error"] = f"universe load failed: {exc}"
            return entry

        close = panel["close"]
        if len(close.index):
            entry["start"] = close.index.min().strftime("%Y-%m-%d")
            entry["end"] = close.index.max().strftime("%Y-%m-%d")
        entry["n_assets"] = int(close.notna().any(axis=0).sum())
        entry["currency"] = _currency(panel)

        try:
            panel = tool._prepare_bench_panel(reg, alpha_ids, panel, universe, period)
            return_df = tool._compute_forward_returns(panel, horizon=horizon)
        except Exception as exc:  # noqa: BLE001 — recorded, as in run_bench
            entry["error"] = f"forward returns failed: {exc}"
            return entry

        for aid in alpha_ids:
            try:
                metrics = factor_metrics(reg.compute(aid, panel), return_df)
            # The per-factor failures bench_runner.run_bench skips on.
            except (
                SkipAlpha,
                RegistryError,
                RuntimeError,
                KeyError,
                ValueError,
            ) as exc:
                entry["skipped"].append({"name": aid, "reason": str(exc)})
            except Exception as exc:  # noqa: BLE001 — isolate one factor
                entry["skipped"].append({"name": aid, "reason": f"unexpected: {exc}"})
            else:
                entry["factors"].append({"name": aid, **metrics})
        if not entry["factors"]:
            entry["error"] = (
                f"no factor produced an IC on {universe} ({len(entry['skipped'])} skipped)"
            )
            return entry
        entry["status"] = "ok"
        return entry
    except Exception as exc:  # noqa: BLE001 — one universe never stops the run
        entry["error"] = f"unexpected: {exc}"
        return entry


def _bench_universe_job(job: dict[str, Any]) -> dict[str, Any]:
    """Worker entry point (module level, so it pickles under ``spawn``)."""
    return bench_universe(**job)


def _lost_worker_entry(
    universe: str, period: str, exc: BaseException
) -> dict[str, Any]:
    entry = _entry(universe, period)
    entry["error"] = f"worker process died: {exc}"
    return entry


def _report(universe: str, entry: dict[str, Any], elapsed: float) -> None:
    if entry["status"] == "ok":
        msg = f"[{universe}] ok: {len(entry['factors'])} factors, {len(entry['skipped'])} skipped"
    else:
        msg = f"[{universe}] error: {entry['error']}"
    print(f"{msg} ({elapsed:.1f}s)", file=sys.stderr)


def run_universes(
    universes: list[str],
    *,
    zoo: str | None,
    period: str,
    horizon: int = 1,
    load_panel: PanelLoader | None = None,
    registry: Any = None,
) -> dict[str, Any]:
    """Bench every universe in its own process and return the run's JSON object.

    Args:
        universes: Universe keys, in the order to report them.
        zoo: Zoo id, or ``None`` for every registered alpha.
        period: Same period for every universe.
        horizon: Forward-return horizon in bars.
        load_panel: Optional panel loader passed to every worker; must be
            picklable (a module-level function).
        registry: Optional registry passed to every worker; must be picklable.

    Returns:
        The output object described in the module docstring.

    Raises:
        ValueError: ``universes`` is empty.
    """
    if not universes:
        raise ValueError("run_universes needs at least one universe")
    created = datetime.now(timezone.utc)
    started = time.monotonic()
    context = multiprocessing.get_context(_START_METHOD)
    shared = dict(
        zoo=zoo,
        period=period,
        horizon=horizon,
        load_panel=load_panel,
        registry=registry,
    )
    jobs = {u: {"universe": u, **shared} for u in universes}
    results: dict[str, dict[str, Any]] = {}
    lost: list[str] = []

    with ProcessPoolExecutor(
        max_workers=min(len(universes), os.cpu_count() or 1), mp_context=context
    ) as pool:
        futures = {pool.submit(_bench_universe_job, job): u for u, job in jobs.items()}
        for future in as_completed(futures):
            universe = futures[future]
            try:
                results[universe] = future.result()
            except BrokenProcessPool:
                lost.append(universe)
                continue
            except Exception as exc:  # noqa: BLE001 — e.g. an unpicklable result
                results[universe] = _lost_worker_entry(universe, period, exc)
            _report(universe, results[universe], time.monotonic() - started)

    # A worker that dies outright (crash, out of memory) breaks the whole pool
    # and takes every unfinished universe with it. Rerun those one at a time,
    # each in a pool of its own, so only the universe that crashed is lost.
    for universe in [u for u in universes if u in lost]:
        with ProcessPoolExecutor(max_workers=1, mp_context=context) as solo:
            try:
                results[universe] = solo.submit(
                    _bench_universe_job, jobs[universe]
                ).result()
            except Exception as exc:  # noqa: BLE001
                results[universe] = _lost_worker_entry(universe, period, exc)
        _report(universe, results[universe], time.monotonic() - started)

    return {
        "run_id": f"{created.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}",
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "zoo": zoo,
        "period": period,
        "horizon": horizon,
        "method": dict(METHOD),
        "universes": [results[u] for u in universes],
    }


def _write_atomic(path: Path, text: str) -> None:
    """Write ``text`` beside ``path`` and rename it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def run_parallel_bench(args: Any, universes: list[str]) -> int:
    """CLI path for a comma-separated ``--universe``.

    Prints the JSON to stdout and, with ``--out``, also writes it to that file.

    Returns:
        0 when every universe benched cleanly, 1 when any failed (the JSON is
        printed and written either way).
    """
    import json

    horizon = getattr(args, "horizon", 1)
    print(
        f"Bench: zoo {args.zoo or 'all'} x {', '.join(universes)} x {args.period} "
        f"({min(len(universes), os.cpu_count() or 1)} processes)",
        file=sys.stderr,
    )
    result = run_universes(
        universes,
        zoo=args.zoo,
        period=args.period,
        horizon=1 if horizon is None else int(horizon),
    )
    text = json.dumps(result, indent=2) + "\n"
    out = getattr(args, "out", None)
    if out:
        _write_atomic(Path(out).expanduser(), text)
    sys.stdout.write(text)

    failed = [
        entry["universe"] for entry in result["universes"] if entry["status"] != "ok"
    ]
    summary = f"Bench complete. {len(universes) - len(failed)} of {len(universes)} universes ok."
    if failed:
        summary += f" Failed: {', '.join(failed)}."
    if out:
        summary += f" Wrote {out}"
    print(summary, file=sys.stderr)
    return 1 if failed else 0
