"""Bounded repeat runs on the existing sandbox and sealed price snapshot."""

import json
import math
import pandas as pd
import numpy as np

from .execution import trial
from .provenance import check_source_card


def compare_targets(full, other):
    """Compare aligned positions at full precision and flag actionable flips.

    Args:
        full: Complete target tape.
        other: Truncated run of the same strategy.

    Returns:
        First distinct target and first change in position direction.
    """
    if not full.columns.equals(other.columns) or other.empty or not other.index.isin(full.index).all():
        raise ValueError("inconsistent target calendar")
    baseline = full.loc[other.index]
    if not np.isfinite(baseline).all().all() or not np.isfinite(other).all().all():
        raise ValueError("missing target")
    delta = (baseline - other).abs()

    def first(mask):
        spots = np.argwhere(mask.values)
        if not len(spots):
            return None
        i, j = spots[0]
        return dict(
            day=str(other.index[i]),
            symbol=str(other.columns[j]),
            full=float(baseline.iloc[i, j]),
            changed=float(other.iloc[i, j]),
        )

    return dict(
        start=str(other.index[0]),
        end=str(other.index[-1]),
        samples=len(other),
        max_delta=float(delta.max().max()),
        first_change=first(delta > 1e-10),
        first_flip=first((delta > 1e-10) & (np.sign(baseline) != np.sign(other))),
    )


def audit(root, config, manifest, calendar, input_hash, pins, progress):
    """Change just one boundary per run, leaving the reserved holdout untouched.

    Args:
        root: Study folder.
        config: Frozen source settings.
        manifest: Snapshot manifest path.
        calendar: Pre-holdout calendar.
        input_hash: Snapshot digest.
        pins: Trial evidence sink.
        progress: Study progress callback.

    Returns:
        Causality and initialization comparisons.
    """
    frames = []
    for i, (start, end) in enumerate(((0, -1), (0, len(calendar) // 2), (len(calendar) // 4, -1))):
        name = f"history-{i}"
        settings = dict(config, end_date=calendar[end].isoformat(), history_signal_audit=True)
        settings.pop("warmup_bars", None)
        first = start
        if start:
            settings["start_date"] = calendar[start].isoformat()
            # A shorter history still has to satisfy the execution engine's
            # prior-volume contract before it can place a simulated order.
            first += (config.get("cash_execution") or {}).get("adv_window", 0)
        if first >= len(calendar) - 1:
            raise ValueError("insufficient pre-holdout sessions for shortened warmup")
        settings["evaluation_start_date"] = calendar[first].isoformat()
        progress(dict(phase="history", completed=i, total=3))
        result = trial(root, name, settings, manifest, expected_manifest=input_hash)
        pins[name] = result["evidence"]
        path = root / "trials" / name
        check_source_card(path, pins[name]["card_sha256"])
        paths = {r["path"] for r in json.loads((path / "run_card.json").read_bytes())["artifacts"]}
        frames.append(
            {
                k: pd.read_csv(path / "artifacts" / k, index_col=0)
                for k in ("target_positions.csv", "scores.csv", "raw_signals.csv")
                if "artifacts/" + k in paths
            }
        )
    if not all("target_positions.csv" in f for f in frames):
        raise ValueError("history audit requires manifested target positions")
    comparisons = {}
    for key, frame in zip(("cutoff", "later_start"), frames[1:]):
        comparisons[key] = {}
        for name, base in frames[0].items():
            values = frame[name]
            if name != "target_positions.csv":
                if not values.index.isin(base.index).all() or not base.columns.equals(values.columns):
                    raise ValueError("inconsistent signal calendar")
                original = base.loc[values.index]
                valid = original.notna().all(axis=1) & values.notna().all(axis=1)
                if not valid.any():
                    raise ValueError("no comparable indicator observations")
                availability = original.isna().ne(values.isna()).any(axis=1)
                values = values.loc[valid]
            result = compare_targets(base, values)
            if name != "target_positions.csv":
                result["first_availability_change"] = str(availability.idxmax()) if availability.any() else None
            if key == "later_start" and len(values) > 1:
                result["after_first_bar"] = compare_targets(base, values.iloc[1:])
                # Report persistence independently of any assumed convergence horizon.
                if len(values) > 5:
                    result["after_five_bars"] = compare_targets(base, values.iloc[5:])
            comparisons[key][name] = result
    return comparisons


def capacity(folder, pin):
    """Read the first daily limit from verified execution records.

    Args:
        folder: Trial directory.
        pin: Final report digest.

    Returns:
        Observed limit or an explicit absence of observations.
    """
    check_source_card(folder, pin)
    files = {r["path"] for r in json.loads((folder / "run_card.json").read_bytes())["artifacts"]}
    if "artifacts/execution.jsonl" not in files:
        return dict(status="unknown")
    observed = 0
    with (folder / "artifacts/execution.jsonl").open() as f:
        for line in f:
            row = json.loads(line)
            if row["requested"] <= 0:
                continue
            observed += 1
            if row.get("adv") in (None, "") or not math.isfinite(float(row["adv"])) or float(row["adv"]) <= 0:
                return dict(status="unknown", first=row)
            if row["filled"] < row["requested"]:
                return dict(status="limited", first=row)
    return dict(status="clear" if observed else "unknown")
