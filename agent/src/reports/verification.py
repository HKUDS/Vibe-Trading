"""Allowlisted verification bundle. Excludes prices, paths, source text and accounts."""

from hashlib import sha256
import json
import math
import re


def _digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def bundle(card, files, config, version, pin):
    """Build a portable, report-only verification package.

    Args:
        card: Verified run card.
        files: Validated file fingerprints.
        config: Original settings.
        version: Code and parameters digest.
        pin: Source report digest.

    Returns:
        Safe summary and content digest.
    """
    fields = ("total_return", "max_drawdown", "benchmark_return", "trade_count", "sharpe", "total_turnover")
    numbers = {
        k: card["metrics"][k]
        for k in fields
        if type(card["metrics"].get(k)) in (int, float) and math.isfinite(card["metrics"][k])
    }
    parameters = config.get("signal_parameters", {})
    safe = {
        k: v
        for k, v in parameters.items()
        if k in ("direction", "fast_window", "slow_window", "lookback", "window", "period", "fraction")
        and type(v) in (int, float)
    }
    summary = dict(
        schema="research-verification/v1",
        version=version,
        source=pin,
        parameters=safe,
        parameters_sha256=_digest(parameters),
        method="daily" if config.get("interval", "1D") == "1D" else "bar",
        strategy=files["code/signal_engine.py"],
        metrics=numbers,
        inputs=sorted(h for name, h in files.items() if name.startswith("artifacts/ohlcv_")),
        measurements={key: files["artifacts/" + key] for key in ("equity.csv", "metrics.csv")},
        capabilities=dict(verify_report=True, recompute_metrics=False, rerun=False),
        requires=["original run card", "licensed prices", "strategy and complete configuration", "recorded runtime"],
    )
    return dict(summary=summary, sha256=_digest(summary))


def verify(package):
    """Check bundle contents against its separately retainable digest.

    Args:
        package: Exported report verification bundle.

    Returns:
        Validity and the limits of this check.
    """
    summary = package["summary"]
    if not isinstance(summary, dict) or not isinstance(summary.get("metrics"), dict) or not summary["metrics"]:
        raise ValueError("invalid verification report")
    if (
        set(summary)
        != {
            "schema",
            "version",
            "source",
            "parameters",
            "parameters_sha256",
            "method",
            "strategy",
            "metrics",
            "inputs",
            "measurements",
            "capabilities",
            "requires",
        }
        or summary["capabilities"] != dict(verify_report=True, recompute_metrics=False, rerun=False)
        or summary["method"] not in ("daily", "bar")
        or not isinstance(summary["inputs"], list)
        or set(summary["measurements"]) != {"equity.csv", "metrics.csv"}
        or any(
            not isinstance(v, str) or not re.fullmatch("[0-9a-f]{64}", v)
            for v in [
                summary["version"],
                summary["source"],
                summary["parameters_sha256"],
                summary["strategy"],
                *summary["inputs"],
                *summary["measurements"].values(),
            ]
        )
        or any(type(v) not in (int, float) or not math.isfinite(v) for v in summary["metrics"].values())
    ):
        raise ValueError("invalid verification report")
    if (
        package.get("expected_sha256", package["sha256"]) != package["sha256"]
        or summary.get("schema") != "research-verification/v1"
        or _digest(summary) != package["sha256"]
    ):
        raise ValueError("verification bundle changed")
    return dict(valid=True, sha256=package["sha256"], scope="integrity_only")
