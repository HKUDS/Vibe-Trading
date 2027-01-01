"""Quarterly walk-forward learning and conditional randomization tests."""

from collections import Counter, defaultdict
from hashlib import sha256

import numpy as np

from src.paper.ledger import encode
from src.quantlib.personal import score

from .study import RULES, Study


def _holding(spans, end):
    observed, censored = Counter(), Counter()
    for _, start, finish in spans:
        if start >= end:
            continue
        if finish is not None and finish < end:
            observed[max(1, finish - start)] += 1
        else:
            censored[max(1, end - 1 - start)] += 1
    remaining = observed.total() + censored.total()
    survival = 1.0
    for length in sorted(observed.keys() | censored.keys()):
        survival *= 1 - observed[length] / remaining
        if survival <= 0.5:
            return min(length, RULES["max_hold"]), False
        remaining -= observed[length] + censored[length]
    return RULES["max_hold"], True


def _rules(x, y):
    if y.sum() < RULES["min_positives"] or y.mean() == 1:
        return []
    # Keep the training stack out of API and Desktop startup.
    from sklearn.tree import DecisionTreeClassifier

    classifier = DecisionTreeClassifier(max_depth=RULES["max_depth"], class_weight="balanced", random_state=0)
    classifier.fit(x, y)
    tree = classifier.tree_
    paths = classifier.decision_path(x).tocsc()
    result = []

    def visit(index, conditions):
        left, right = tree.children_left[index], tree.children_right[index]

        def count(node):
            indices = paths.indices[paths.indptr[node] : paths.indptr[node + 1]]
            return int(y.iloc[indices].sum()), len(indices)

        if left != right:
            feature = x.columns[tree.feature[index]]
            for child in (left, right):
                visit(child, conditions + [[feature, bool(child == left), float(tree.threshold[index])]])
        else:
            positives, total = count(index)
            rate = positives / total
            if positives >= RULES["min_positives"] and rate >= RULES["min_lift"] * y.mean():
                result.append(
                    {
                        "id": int(index),
                        "rate": rate,
                        "positives": positives,
                        "total": total,
                        "conditions": conditions,
                        "lift": float(rate / y.mean()),
                    }
                )

    visit(0, [])
    return sorted(result, key=lambda leaf: (-leaf["rate"], leaf["id"]))


def fit(study: Study, end: int, *, version=RULES["version"]) -> tuple[dict, int]:
    """Fit only on the training section of a quarterly prefix.

    Args:
        study: Reconstructed real observations with prehistory.
        end: Exclusive validation boundary in sessions.
        version: Saved learning rule version for a historical review.

    Returns:
        Portable rules and the index of the first validation session.

    Raises:
        ValueError: Insufficient evidence for a candidate.
    """
    dates = study.dates
    valid = int(end * RULES["train_fraction"])
    train = valid - RULES["embargo"]
    if train <= 0 or end > len(dates):
        raise ValueError("insufficient_sessions")
    x = study.x[study.x.index.get_level_values(0) < dates[train]]
    if version not in (2, 3):
        raise ValueError("unsupported_learning_version")
    excluded = study.unfunded if version >= 3 else frozenset()
    if excluded:
        x = x[~x.index.get_level_values(0).isin(excluded)]
    y = study.y.loc[x.index]
    leaves = _rules(x, y)
    if not leaves:
        raise ValueError("no_supported_rules")
    hold, censored = _holding(study.spans, train)
    hits = score(x, leaves).dropna()
    stops, exposure, peaks = [], [], []
    next_available = {}
    count = 0
    funded = ~dates[:train].isin(excluded)
    close = {c: frame.close.reindex(dates[:train]).to_numpy() for c, frame in study.signals.items()}
    for day, c in hits.index:
        i = dates.get_loc(day)
        if i >= next_available.get(c, 0):
            next_available[c] = i + hold + 1
            count += int(funded[i : i + hold].sum())
        prices = close[c][i : i + hold]
        prices = prices[~np.isnan(prices)]
        if len(prices):
            stops.append(float((1 - prices / np.maximum.accumulate(prices)).max()))
    active = {}
    caps = []
    for day in dates[:train]:
        if day in excluded:
            continue
        row = study.ledger[day.date().isoformat()]
        caps.append(len(row["entries"]))
        if row["nav"] <= 0:
            continue
        exposure.append(row["value"] / row["nav"])
        for c in list(active):
            if c not in row["positions"]:
                peaks.append(active.pop(c))
        for c, pos in row["positions"].items():
            active[c] = max(active.get(c, 0), pos["value"] / row["nav"])
    peaks.extend(active.values())
    if not peaks or not stops or not exposure:
        raise ValueError("insufficient_exposure")
    weight = min(np.mean(exposure) / max(count / int(funded.sum()), 0.1), np.quantile(peaks, RULES["weight_quantile"]), 1)
    cutoff = dates[train - 1].date().isoformat()
    return {
        "version": version,
        "leaves": leaves,
        "hold": int(hold),
        "censored": censored,
        "stop": float(np.quantile(stops, RULES["stop_quantile"])),
        "weight": float(weight),
        "rate": float(y.mean()),
        "cap": max(caps),
        "benchmark": study.benchmark,
        "train_end": cutoff,
        "signal_start": dates[valid - 1].date().isoformat(),
        "universe": {c: d for c, d in study.universe.items() if d <= cutoff},
    }, valid


def evaluate(actual, buckets) -> dict:
    """Compare actual opens with fills and 2,000 same-day random baskets.

    Args:
        actual: Session ordinal and symbol for each new real position.
        buckets: Each execution day's ordinal, eligible symbols and actual simulated buys.

    Returns:
        Recall counts, frequency, empirical p-value and release decision.
    """
    seed = int(sha256(encode([RULES["version"], actual, buckets]).encode()).hexdigest()[:16], 16)
    rng = np.random.default_rng(seed)
    iterations = RULES["permutations"]
    # Earliest compatible open first gives maximum cardinality for fixed-width
    # windows. Each fill and each observed open can be consumed once per trial.
    by_day = defaultdict(list)
    for j, (i, symbol) in enumerate(sorted(actual)):
        for day in range(i - RULES["window"], i + RULES["window"] + 1):
            by_day[day].append((j, symbol))
    hits = np.zeros((len(actual), iterations + 1), dtype=bool)
    total = 0
    for day, pool, fills in sorted(buckets, key=lambda item: item[0]):
        if not fills:
            continue
        if len(pool) != len(set(pool)) or not set(fills) <= set(pool) or len(set(fills)) != len(fills):
            raise ValueError("invalid_candidate_pool")
        total += len(fills)
        symbols = sorted(pool)
        simulated = rng.permuted(np.tile(np.arange(len(symbols)), (iterations, 1)), axis=1)[:, : len(fills)]
        available = np.zeros((len(symbols), iterations + 1), dtype=bool)
        available[simulated, np.arange(1, iterations + 1)[:, None]] = True
        indices = {s: k for k, s in enumerate(symbols)}
        for code in fills:
            available[indices[code], 0] = True
        for j, symbol in by_day[day]:
            if symbol in indices:
                free = available[indices[symbol]]
                used = free & ~hits[j]
                hits[j] |= used
                free[used] = False
    counts = hits.sum(axis=0)
    p = float((counts >= counts[0]).mean())
    rate = total / len(actual) if actual else None
    return {
        "matched": int(counts[0]),
        "precision": float(counts[0] / total) if total else None,
        "recall": float(counts[0] / len(actual)) if actual else None,
        "f1": float(2 * counts[0] / (total + len(actual))) if total or actual else None,
        "window_sessions": RULES["window"],
        "actual": len(actual),
        "simulated": total,
        "p": p,
        "frequency": rate,
        "passed": len(actual) >= RULES["min_opens"]
        and p < RULES["max_p"]
        and RULES["min_frequency"] <= rate <= RULES["max_frequency"],
    }
