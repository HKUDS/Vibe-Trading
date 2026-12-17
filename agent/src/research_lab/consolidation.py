"""Value independent daily cash accounts at one UTC cutoff with Paper's FX policy."""

import csv
from datetime import UTC, date, datetime, time
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json

from src.paper.calendar import session
from src.paper.fees import decimal, money
from src.paper.fx import _rates
from src.paper.ledger import Ledger
from src.paper.prices import normalize
from src.research_lab.execution import source_run
from src.utils.file_hash import file_sha256
from src.research_lab.provenance import _file, evidence_json


def _account(path, pin):
    from backtest.engines._market_hooks import strip_local_prefix

    card_bytes = _file(path, "run_card.json").read_bytes()
    if sha256(card_bytes).hexdigest() != pin:
        raise ValueError("Account report changed. Select the original run.")
    card = evidence_json(card_bytes)
    portfolio = card.get("alpha_portfolio")
    execution = portfolio.get("execution") if portfolio else card.get("cash_execution")
    if not isinstance(execution, dict) or execution.get("model") != "paper_daily":
        raise ValueError("Consolidation requires historical daily cash accounts")
    if portfolio:
        codes = portfolio["codes"]
    else:
        raw = _file(path, "config.json").read_bytes()
        if not any(r["path"] == "config.json" and r["sha256"] == sha256(raw).hexdigest() for r in card["artifacts"]):
            raise ValueError("Cash account configuration differs from the pinned report")
        codes = evidence_json(raw)["codes"]
    markets = {normalize(strip_local_prefix(code))[1] for code in codes}
    if len(markets) != 1:
        raise ValueError("Expected one market per cash account")
    market = markets.pop()
    currency = execution["currency"]
    if currency != {"hk": "HKD", "us": "USD", "cn_a": "CNY"}[market]:
        raise ValueError("Account market and currency disagree")
    relative = "artifacts/account.csv"
    content = _file(path, relative).read_bytes()
    if not any(r["path"] == relative and r["sha256"] == sha256(content).hexdigest() for r in card["artifacts"]):
        raise ValueError("Account marks differ from the pinned report")
    marks = {}
    for row in csv.DictReader(StringIO(content.decode())):
        day = date.fromisoformat(row["date"])
        if day in marks or row["provisional"] != "0":
            raise ValueError("Duplicate or provisional account mark")
        marks[day] = decimal(row["nav_base"])
    if not marks:
        raise ValueError("Empty historical account")
    return market, currency, marks, pin


def read_accounts(source, reporting, *, roots):
    """Read fixed comparison accounts and refuse duplicate allocations.

    Args:
        source: Primary backtest directory.
        reporting: Validated independent account pins and historical rates.
        roots: Authorized run roots.

    Returns:
        Verified daily NAVs in their original currencies.

    Raises:
        ValueError: A run is repeated, redirected, changed or incomplete.
    """
    accounts = account_sources(source, reporting, roots=roots)
    if reporting.shared_cash:
        return accounts
    return [_account(path, pin) for path, pin in accounts]


def account_sources(source, reporting, *, roots):
    """Resolve additional account reports in allocation order without following aliases.

    Args:
        source: Primary run directory.
        reporting: Validated comparison accounts.
        roots: Run directories permitted for this caller.

    Returns:
        Pairs of authorized directories and their requested report digests.

    Raises:
        ValueError: An account is repeated or redirected.
    """
    from src.config.paths import get_runs_dir

    seen = {source.resolve()}
    result = []
    for ref in reporting.accounts:
        if (get_runs_dir() / ref.run_id).is_symlink():
            raise ValueError("Redirected comparison account. Select the original run.")
        path = source_run(ref.run_id, roots=roots)
        if path in seen:
            raise ValueError("Cannot count the same account twice")
        seen.add(path)
        result.append((path, ref.report_sha256))
    return result


def consolidate(trial, pin, others, reporting):
    """Report close-to-close P&L over the accounts' common history.

    Args:
        trial: Trial folder for the scenario under study.
        pin: Digest of the scenario card.
        others: Fixed, separately funded historical accounts.
        reporting: Base currency and dated USD crosses.

    Returns:
        Valuation interval, return, local/FX attribution and dated evidence digest.

    Raises:
        ValueError: An expected trading day or closed common FX quote is missing.
    """
    if reporting.shared_cash:
        from src.research_lab.funding import shared_replay

        return shared_replay(trial, [(trial, pin), *others], reporting)
    accounts = [_account(trial, pin), *others]
    base = reporting.base
    currencies = {base, *(c for _, c, _, _ in accounts)}
    start = max(min(marks) for _, _, marks, _ in accounts)
    end = min(max(marks) for _, _, marks, _ in accounts)
    if start >= end:
        raise ValueError("Independent accounts need at least two overlapping close dates")
    previous = None
    pnl = fx = Decimal(0)
    path = trial / "consolidated.csv"
    with Ledger.open(":memory:") as ledger, path.open("w", newline="", encoding="utf-8") as stream:
        db = ledger.connection
        for day, rates in reporting.rates.items():
            for currency, value in rates.items():
                if date.fromisoformat(day).isoformat() != day or value <= 0:
                    raise ValueError("Supply positive currency units per USD with ISO dates")
                db.execute("INSERT INTO fx_rates VALUES (?,?,?)", (currency, day, str(value)))
        writer = csv.writer(stream)
        writer.writerow(["as_of_utc", "quote_date", "base", "nav", "local_pnl", "fx_pnl", "accounts"])
        marks = [max(d for d in values if d <= start) for _, _, values, _ in accounts]
        for ordinal in range(start.toordinal(), end.toordinal() + 1):
            day = date.fromordinal(ordinal)
            instant = datetime.combine(day, time(23, 59, 59), UTC)
            for i, (market, _, values, _) in enumerate(accounts):
                trading = session(market, day)
                if day in values:
                    if not trading or trading.closes > instant:
                        raise ValueError(f"Unusable closing time on {day} in {market}")
                    marks[i] = day
                elif trading:
                    raise ValueError(f"Missing account mark for {market} on {day}")
            if day not in marks:
                continue
            quote_day, rates = _rates(db, currencies, instant) if len(currencies) > 1 else (None, {base: Decimal(1)})
            if not rates:
                raise ValueError(f"Missing or stale common FX rates for {day}. Supply earlier closed USD quotes.")
            current = [(values[marks[i]], rates[base] / rates[ccy]) for i, (_, ccy, values, _) in enumerate(accounts)]
            nav = sum(value * rate for value, rate in current)
            if previous is None:
                initial = nav
                if initial <= 0:
                    raise ValueError("Initial consolidated NAV must be positive")
                previous = current
            # Attribute changes in local NAV at today's FX, and revalue opening capital separately.
            pnl += sum((v - old) * rate for (v, rate), (old, _) in zip(current, previous, strict=True))
            fx += sum(old * (rate - old_rate) for (_, rate), (old, old_rate) in zip(current, previous, strict=True))
            if abs(nav - initial - pnl - fx) > Decimal("0.000001"):
                raise ValueError("Unexplained difference in consolidated P&L")
            legs = [
                dict(mark=str(marks[i]), currency=accounts[i][1], nav=str(v), conversion=str(rate))
                for i, (v, rate) in enumerate(current)
            ]
            writer.writerow([instant.isoformat(), quote_day, base, money(nav), money(pnl), money(fx), json.dumps(legs)])
            previous = current
    return dict(
        base=base,
        start=str(start),
        end=str(end),
        opening=float(money(initial)),
        closing=float(money(nav)),
        total_return=float(nav / initial - 1),
        local_pnl=float(money(pnl)),
        fx_pnl=float(money(fx)),
        account_pins=[a[3] for a in accounts],
        sha256=file_sha256(path),
    )
