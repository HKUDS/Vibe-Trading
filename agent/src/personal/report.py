"""Shared contents and independent ledger checks for a personal backtest."""

import csv
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import json
from math import isclose, isfinite
from pathlib import Path

from src.research_lab.provenance import evidence_json
SCHEMA = "personal-v1"
VALIDATION = "artifacts/personal_validation.json"
LEDGER_FILES = (
    "artifacts/equity.csv", "artifacts/fills.jsonl", "artifacts/skipped.json", "artifacts/corporate_actions.json",
)
FILES = ("config.json", "code/signal_engine.py", VALIDATION, *LEDGER_FILES)
VARIANT_FILES = ("config.json", *LEDGER_FILES)


def has_personal_report(root: Path) -> bool:
    """Distinguish simulation outputs from a code-only personal import.

    Args:
        root: Local strategy directory.

    Returns:
        Whether any report file remains, including dangling links.
    """
    if not root.name.startswith("personal-"):
        return False
    return any(path.exists() or path.is_symlink()
               for path in (root / name for name in ("run_card.json", VALIDATION, *LEDGER_FILES)))


def card_fields(report: dict) -> dict:
    """Extract the public run card fields from a native simulation.

    Args:
        report: Personal validation result, excluding private account data.

    Returns:
        Backtest identity, provenance and numeric measurements.
    """
    return {
        "schema_version": SCHEMA,
        "backtest": {key: report[key] for key in (
            "execution", "market", "benchmark", "start", "end", "sessions", "derived",
        )},
        "reproducibility": {key: report[key] for key in ("version", "parent", "configuration") if key in report},
        "metrics": {k: v for k, v in report["metrics"].items() if isinstance(v, (int, float))},
    }


def _number(raw):
    value = float(raw)
    if isinstance(raw, bool) or not isfinite(value):
        raise ValueError("Invalid personal backtest amount")
    return value


def _match(raw, expected):
    # CSV round trips and Python versions can differ in the last float digits.
    if not isclose(_number(raw), expected, rel_tol=1e-12, abs_tol=1e-12):
        raise ValueError("Personal backtest measurement differs from ledger")


def _skips(root, metrics, sessions, codes):
    rows = evidence_json((root / "artifacts/skipped.json").read_bytes())
    if not isinstance(rows, list):
        raise ValueError("Invalid personal minimum order evidence")
    if not rows and not {"below_minimum", "minimum_by_symbol"}.intersection(metrics):
        return
    if type(metrics.get("below_minimum")) is not int or metrics["below_minimum"] != len(rows):
        raise ValueError("Personal skipped order count differs from ledger")
    seen = set()
    minima = {}
    for row in rows:
        day, symbol = row["day"], row["symbol"]
        try:
            budget, minimum = (Decimal(str(row[key])) for key in ("budget", "minimum"))
        except InvalidOperation as exc:
            raise ValueError("Invalid personal order amount") from exc
        if (day not in sessions or symbol not in codes or (day, symbol) in seen
                or not budget.is_finite() or not minimum.is_finite() or not 0 <= budget < minimum):
            raise ValueError("Invalid personal skipped order")
        seen.add((day, symbol))
        minima[symbol] = min(minima.get(symbol, minimum), minimum)
    reported = metrics.get("minimum_by_symbol")
    if not isinstance(reported, dict) or reported.keys() != minima.keys():
        raise ValueError("Personal minimum order symbols differ from ledger")
    for symbol, minimum in minima.items():
        _match(reported[symbol], _number(minimum))


def _periods(periods, quarters, opening, benchmark):
    if not isinstance(periods, list) or len(periods) != len(quarters):
        raise ValueError("Incomplete personal quarterly results")
    for row, (quarter, (count, close, reference)) in zip(periods, quarters.items(), strict=True):
        if row["quarter"] != quarter or type(row["bars"]) is not int or row["bars"] != count:
            raise ValueError("Invalid personal quarterly coverage")
        if opening:
            _match(row["return"], close / opening - 1)
        elif row["return"] is not None:
            raise ValueError("Undefined quarterly return")
        if benchmark is not None:
            _match(row["market_return"], reference / benchmark - 1)
        else:
            _number(row["market_return"])
        opening, benchmark = close, reference


def _session(market, start, end):
    from src.paper.calendar import next_session

    current = next_session(market, start)
    if current.day <= end and not current.scheduled:
        raise ValueError("Unconfirmed personal trading session")
    return current.day


def verify_ledger(root: Path, card: dict, hashes: dict) -> None:
    """Reconcile a personal card against its verified configuration and outputs.

    Args:
        root: Local report directory.
        card: Parsed personal backtest card.
        hashes: Already verified, non-redirected file digests by relative path.

    Raises:
        ValueError: Incomplete or inconsistent evidence.
    """
    if not hashes.keys() >= set(FILES):
        raise ValueError("Incomplete personal report")
    report = evidence_json((root / VALIDATION).read_bytes())
    expected = card_fields(report)
    actual = {key: card[key] for key in expected}
    if json.dumps(actual, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True, allow_nan=False):
        raise ValueError("Personal report summary changed")
    config = evidence_json((root / "config.json").read_bytes())
    amount = _number(config["initial_cash"])
    codes = config["codes"]
    if (not isinstance(codes, list) or not codes or not all(isinstance(c, str) and c for c in codes)
            or config["benchmark"] not in codes):
        raise ValueError("Invalid personal backtest universe")
    if (amount <= 0 or report["configuration"] != hashes["config.json"]
            or report["execution"] != "native_ledger" or report["benchmark"] != config["benchmark"]
            or report["start"] != config["evaluation_start_date"] or report["end"] != config["end_date"]):
        raise ValueError("Personal report configuration changed")

    from src.paper.prices import normalize

    market = report["market"]
    if (report["run_id"] != root.name or len(set(codes)) != len(codes)
            or any(normalize(code) != (code, market) for code in codes)):
        raise ValueError("Personal report identity differs from configuration")
    if "periods" in report and not isinstance(report["periods"], list):
        raise ValueError("Invalid personal quarters")
    prices = _measurements(root, report, config, report["metrics"], report.get("periods"))
    variants = report.get("variants", [])
    if not isinstance(variants, list):
        raise ValueError("Invalid personal holding periods")
    # Legacy three-column equity exports never stored the variant ledgers.
    if not prices:
        if any(name.startswith("artifacts/hold-") for name in hashes):
            raise ValueError("Missing personal benchmark prices")
        return
    if not variants:
        if ("periods" in report and "variants" in report) or any(name.startswith("artifacts/hold-") for name in hashes):
            raise ValueError("Missing personal holding periods")
        return
    base = config["signal_parameters"]["model"]["hold"]
    expected = sorted({max(1, base - 1), base + 1} - {base})
    if (not report.get("periods") or type(base) is not int or base < 1
            or [row["hold"] for row in variants] != expected):
        raise ValueError("Incomplete personal holding periods")
    required = {f"artifacts/hold-{hold}/{name}" for hold in expected for name in VARIANT_FILES}
    if required != {name for name in hashes if name.startswith("artifacts/hold-")}:
        raise ValueError("Missing or unexpected personal variant evidence")
    for row, hold in zip(variants, expected, strict=True):
        prefix = f"artifacts/hold-{hold}/"
        if type(row["hold"]) is not int:
            raise ValueError("Missing personal variant evidence")
        folder = root / prefix
        candidate = deepcopy(config)
        candidate["signal_parameters"]["model"]["hold"] = hold
        saved = evidence_json((folder / "config.json").read_bytes())
        if (json.dumps(candidate, sort_keys=True) != json.dumps(saved, sort_keys=True)
                or hashes[prefix + "artifacts/corporate_actions.json"] != hashes["artifacts/corporate_actions.json"]):
            raise ValueError("Personal holding period inputs changed")
        _measurements(folder, report, candidate, row["metrics"], None, reference_prices=prices)


def _measurements(root, report, config, metrics, periods, *, reference_prices=None):
    amount = _number(config["initial_cash"])
    market, codes = report["market"], config["codes"]
    peak = close = amount
    worst = 0.0
    sessions = set()
    end = date.fromisoformat(report["end"])
    expected_day = _session(market, date.fromisoformat(report["start"]), end)
    quarters = {}
    benchmark = None
    prices = {}
    with (root / "artifacts/equity.csv").open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = ["timestamp", "equity", "drawdown"]
        with_prices = reader.fieldnames == fields + ["benchmark_open", "benchmark_close"]
        if not with_prices and (reference_prices is not None or reader.fieldnames != fields):
            raise ValueError("Invalid personal equity columns")
        for row in reader:
            day = row["timestamp"]
            if None in row or day != expected_day.isoformat() or expected_day > end:
                raise ValueError("Invalid personal equity session")
            reference = None
            if with_prices:
                price, reference = _number(row["benchmark_open"]), _number(row["benchmark_close"])
                prices[day] = (row["benchmark_open"], row["benchmark_close"])
                if reference_prices is not None and reference_prices[day] != prices[day]:
                    raise ValueError("Personal holding period benchmark changed")
                if min(price, reference) <= 0:
                    raise ValueError("Invalid personal benchmark price")
                if benchmark is None:
                    benchmark = price
            sessions.add(day)
            close = _number(row["equity"])
            quarter = f"{expected_day.year}Q{(expected_day.month - 1) // 3 + 1}"
            count = quarters[quarter][0] if quarter in quarters else 0
            quarters[quarter] = count + 1, close, reference
            expected_day = _session(market, expected_day + timedelta(days=1), end)
            peak = max(peak, close)
            drawdown = close / peak - 1
            _match(row["drawdown"], drawdown)
            worst = min(worst, drawdown)
    if (expected_day <= end or len(sessions) < 2 or type(report["sessions"]) is not int
            or len(sessions) != report["sessions"]):
        raise ValueError("Incomplete personal equity history")
    _match(metrics["total_return"], close / amount - 1)
    _match(metrics["max_drawdown"], worst)

    if periods is not None:
        _periods(periods, quarters, amount, benchmark)
    _skips(root, metrics, sessions, codes)
    count = 0
    fees = turnover = 0.0
    with (root / "artifacts/fills.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            fill = evidence_json(line)
            qty, price, fee = fill["qty"], _number(fill["price"]), _number(fill["fee"])
            if (fill["session_date"] not in sessions or fill["symbol"] not in codes
                    or fill["side"] not in ("buy", "sell") or type(qty) is not int or qty <= 0
                    or price <= 0 or fee < 0):
                raise ValueError("Invalid personal execution")
            count += 1
            fees += fee
            turnover += qty * price
    if type(metrics["total_trades"]) is not int or count != metrics["total_trades"]:
        raise ValueError("Personal trade count differs from ledger")
    _match(metrics["fees"], fees)
    _match(metrics["gross_turnover"], turnover / amount)
    return prices
