"""Local short-cost and trading-pause experiments. Never modify a binding."""

from datetime import date
import json
from pydantic import Field
from .thesis_case import _Model, Text, _ref


class BorrowDay(_Model):
    day: Text
    price: float = Field(gt=0)
    target: int = Field(ge=0)
    available: int | None = Field(None, ge=0)
    rate: float | None = Field(None, ge=0)
    recalled: bool = False
    adv: float = Field(gt=0)


class Borrow(_Model):
    symbol: Text
    source: Text
    currency: Text
    capital: float = Field(gt=0)
    participation: float = Field(gt=0, le=1)
    periods: int = Field(gt=0)
    days: list[BorrowDay] = Field(min_length=1, max_length=504)


def borrow(store, idea, data):
    """Apply locate and recall constraints before existing turnover and carry rules."""
    from src.portfolio.review_market import identity
    from src.factors.cost_replay import CostScenario, rebalance_cost, located_target
    import pandas as pd

    d = Borrow.model_validate(data)
    if (
        idea.kind not in ("strategy", "factor")
        or not identity(d.symbol, d.currency)
        or idea.instruments
        and d.symbol not in idea.instruments
    ):
        raise ValueError("choose a supported listing")
    rows = []
    shares = 0
    previous = None
    for b in d.days:
        day = date.fromisoformat(b.day)
        if previous and day <= previous:
            raise ValueError("unordered_borrow")
        previous = day
        row = dict(day=b.day, target=b.target, available=b.available, rate=b.rate, recalled=b.recalled)
        rows.append(row)
        if shares is None or (not b.recalled and b.available is None and b.target):
            row.update(reason="unknown_locate", shares=None, fee=None)
            shares = None
            continue
        limit = located_target(b.target, b) if b.target else 0
        terms = CostScenario(
            capital=d.capital, borrow_rate=b.rate or 0, max_participation=d.participation, periods_per_year=d.periods
        )

        def weight(q):
            return pd.Series({d.symbol: -q * b.price / d.capital})

        cost, capacity = rebalance_cost(
            weight(limit),
            weight(shares),
            d.capital,
            d.periods,
            adv_value=pd.Series({d.symbol: b.adv}),
            max_participation=d.participation,
            impact_model="linear",
            slippage_bps=terms.slippage_bps,
            impact_coefficient=terms.impact_coefficient,
            borrow_annual_rate=pd.Series({d.symbol: terms.borrow_rate}),
        )
        current = -float(capacity.achieved_weights.iloc[0]) * d.capital / b.price
        reason = (
            "recall_pending"
            if b.recalled and current > 1e-8
            else "capacity"
            if abs(current - limit) > 1e-8
            else "recall"
            if b.recalled
            else "locate_limit"
            if limit < b.target
            else None
        )
        row.update(
            shares=current,
            quantity=current - shares,
            impact=cost.impact_cost * d.capital,
            reason=reason,
            fee=cost.borrow_cost * d.capital if not current or b.rate is not None else None,
        )
        if current and b.rate is None:
            row.update(gaps=["unknown_rate"])
        shares = current
    return dict(
        status="simulation",
        rows=rows,
        fees=sum(r["fee"] for r in rows) if all(r["fee"] is not None for r in rows) else None,
    )


class Decision(_Model):
    day: Text
    nav: float = Field(gt=0, description="Cash-flow-neutral NAV used for consecutive losses and drawdown, in one consistent unit.")
    valid: bool
    current: float = Field(ge=0)
    target: float = Field(ge=0)


class Pause(_Model):
    losses: int = Field(gt=0)
    drawdown: float = Field(gt=0, le=1)
    cooldown: int = Field(ge=1)
    days: list[Decision] = Field(default_factory=list, max_length=500, description="Dated decisions with day, nav, valid, current and target. Use this field name rather than decisions.")
    basket: Text | None = Field(default=None, description="Existing basket-replay/v1 revision in this strategy. Derive the selected sleeve's decisions from its read-only ledger.")
    rule: Text | None = Field(default=None, description="Exact panel-rule/v1 revision included in that basket. Use basket and rule together instead of days/simulation/pair/resume.")
    resume: Text | None = None
    simulation: dict | None = None
    pair: Text | None = None
    model: Text | None = None
    decay: bool = False



def _basket_records(store, idea, ref, definition, *, document=None):
    """Verify the frozen basket prefix and its read-only ledger checkpoints.

    Args:
        store: Owning project store.
        idea: Authenticated strategy in the selected project.
        ref: Basket revision in the owning strategy.
        definition: Current strategy definition hash.
        document: Internal replay result, otherwise resolve the saved revision.

    Returns:
        Source document, validated configuration, checkpoints and panel frames.
    """
    from collections import defaultdict
    from contextlib import closing
    from datetime import UTC, datetime
    import re
    import sqlite3

    from src.paper.calendar import session
    from src.paper.fees import decimal
    from src.paper.ledger import Ledger, timestamp
    from .basket import Request
    from .panel import resolve
    from .trained import digest

    original = document if document is not None else json.loads(_ref(store, idea, ref, "basket-replay/v1").content)
    config = Request.model_validate_json(json.dumps(original["input"]))
    result = original["result"]
    rules = [r.revision for r in config.rules]
    if result["definition"] != definition or result["panel"] != config.panel:
        raise ValueError("choose the same frozen basket strategy version")
    scopes = ("historical_replay", "paper_replay") if document is None else ("counterfactual_replay",)
    if result["scope"] not in scopes or any(
        json.loads(_ref(store, idea, ref, "panel-rule/v1").content)["result"]["definition"] != definition for ref in rules
    ):
        raise ValueError("select a matching local simulation version")
    count = result["count"]
    if type(count) is not int or not 1 <= count <= 500 or not re.fullmatch(r"[0-9a-f]{64}", result["key"]):
        raise ValueError("select a verified basket prefix of 1..500 sessions")
    through = date.fromisoformat(result["through"])
    end = session("us", through)
    if through != config.through or not end or end.closes > datetime.now(UTC):
        raise ValueError("match a completed basket cutoff and stored version")
    folder = store.project_dir(idea.project_id) / "simulation"
    path = folder / (result["key"] + ".db")
    if (folder.is_symlink() or path.is_symlink() or not path.is_file()
            or path.stat().st_nlink != 1 or not path.resolve().is_relative_to(store.project_dir(idea.project_id).resolve())):
        raise ValueError("restore the selected project's original basket ledger")
    _, panel = resolve(store, idea, config.panel)
    frames = defaultdict(dict)
    for row in panel:
        if row["day"] <= str(through):
            frames[row["day"]][row["symbol"]] = row
    recorded = {}
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            ledger = Ledger(db, readonly=True)
            account = ledger.account(result["account"])
            if account["base_currency"] != "USD" or account["mode"] != "manual":
                raise ValueError("choose the original isolated USD basket account")
            initial = json.loads(account["initial_state"])
            if decimal(initial["cash"]["USD"]) != decimal(config.cash) or initial["positions"]:
                raise ValueError("basket opening state changed")
            for instant, payload in db.execute(
                "SELECT instant,detail FROM events WHERE account_id=? AND kind='basket' AND instant<=? ORDER BY id",
                (result["account"], timestamp(end.closes)),
            ):
                checkpoint = json.loads(payload)
                row = checkpoint["out"]
                day = date.fromisoformat(row["day"])
                if day > through:
                    continue
                clock = session("us", day)
                if not clock or clock.closes > datetime.now(UTC) or datetime.fromisoformat(instant) != clock.closes:
                    raise ValueError("match completed basket decision dates and exchange close times")
                items = frames.get(str(day), {})
                if not items or row["inputs"] != digest(items) or checkpoint["inputs"] != row["inputs"]:
                    raise ValueError("basket decision inputs changed; reopen the original frozen panel")
                if str(day) in recorded and recorded[str(day)] != checkpoint:
                    raise ValueError("conflicting basket decision")
                recorded[str(day)] = checkpoint
    except (sqlite3.Error, KeyError, json.JSONDecodeError, TypeError) as exc:
        raise ValueError("restore the selected basket's verified ledger and checkpoint metadata") from exc
    if len(recorded) != count:
        raise ValueError("restore the complete basket decision prefix")
    for row in result["rows"]:
        if recorded.get(row["day"], {}).get("out") != row:
            raise ValueError("basket snapshot differs from its original ledger")
    return original, config, recorded, frames


def _basket_decisions(store, idea, request, definition):
    """Derive cash-flow-neutral risk decisions from one explicitly selected sleeve."""
    from src.paper.fees import decimal, money
    from .basket import distribute

    if not request.rule or request.days or request.simulation is not None or request.pair or request.resume:
        raise ValueError("choose basket and rule alone; the complete stored prefix is restored automatically")
    original, config, recorded, frames = _basket_records(store, idea, request.basket, definition)
    result = original["result"]
    rules = [r.revision for r in config.rules]
    if request.rule not in rules:
        raise ValueError("choose a rule in this basket and the same strategy version")
    index = rules.index(request.rule)
    opening = distribute(money(decimal(config.cash)), [r.share for r in config.rules])[index]
    if opening <= 0:
        raise ValueError("selected sleeve has no funded opening state")
    adjusted = previous_nav = previous_capital = opening
    days = []
    for day, checkpoint in sorted(recorded.items()):
        row = checkpoint["out"]
        sleeve = row["sleeves"][index]
        if sleeve["revision"] != request.rule or sleeve["holdings"] != checkpoint["positions"][index]:
            raise ValueError("basket source rule or holdings changed")
        nav, capital = decimal(sleeve["nav"]), decimal(checkpoint["capital"][index])
        allocated_flow = capital - previous_capital
        denominator = previous_nav + allocated_flow
        if denominator <= 0 or nav <= 0:
            raise ValueError("a positive funded sleeve NAV is required for risk returns")
        adjusted *= nav / denominator
        holdings = sleeve["holdings"]
        value = sum((decimal(q) * decimal(checkpoint["marks"][symbol]) for symbol, q in holdings.items()), decimal(0))
        accrued = sum((decimal(v) for _, j, v in checkpoint["accruals"] if j == index), decimal(0))
        if money(value + decimal(sleeve["cash"]) + accrued) != money(nav):
            raise ValueError("basket sleeve NAV does not reconcile")
        valid = not sleeve["gaps"] and not (set(holdings) - set(frames[day]))
        days.append(Decision(day=day, nav=float(adjusted), valid=valid,
                             current=float(value / nav), target=sum(sleeve["target"].values())))
        previous_nav, previous_capital = nav, capital
    return days, dict(schema="basket-replay/v1", revision=request.basket, rule=request.rule,
                      version=result["version"], account=result["account"], through=result["through"],
                      scope=result["scope"], currency="USD", unit="fraction_of_sleeve_nav",
                      nav_basis="cash_flow_neutral", sessions=len(days))


def pause(store, idea, data):
    """Replay stop reasons independently. Exit risk remains possible throughout."""
    from .decay_scan import _check_locked
    from .store import idea_definition_sha256

    if idea.kind != "strategy":
        raise ValueError("strategy required")
    d = Pause.model_validate(data)
    definition = idea_definition_sha256(idea)
    days = d.days
    basis = None
    if d.basket:
        days, basis = _basket_decisions(store, idea, d, definition)
    elif d.rule:
        raise ValueError("supply basket with the selected rule revision")
    if d.simulation is not None:
        from src.portfolio.review_paper import Simulation, simulate
        from src.paper.calendar import local_day
        from src.paper.prices import normalize

        case = Simulation.model_validate(d.simulation)
        if days or d.pair or d.resume or idea.instruments and case.symbol not in idea.instruments:
            raise ValueError("choose one Paper simulation on this strategy")
        _, market = normalize(case.symbol)
        replay = simulate(case)["twap"]
        capital = case.cash
        for bar, event in zip(case.bars, replay["rows"]):
            current = event["protected"]
            direction = -1 if event.get("side") == "sell" else 1
            shares = current + direction * event["filled"]
            capital -= direction * event["filled"] * bar.close + event["fee"]
            # A close is available only for the decision that follows it.
            days.append(
                Decision(
                    day=str(local_day(market, bar.at)),
                    nav=capital + shares * bar.close,
                    current=float(shares),
                    target=0.0 if event.get("trigger") else float(case.quantity),
                    valid=event.get("reason") not in ("suspended", "ambiguous_bar", "cancel_unknown", "canceled"),
                )
            )
    if d.pair:
        if days or d.resume:
            raise ValueError("mixed_decisions")
        group = json.loads(_ref(store, idea, d.pair, "model-pair/v1").content)["result"]
        for r in group["rows"]:
            if r["revision"] == d.model and r["eligible"]:
                days = [
                    Decision(
                        day=b["day"],
                        nav=b["nav"],
                        current=float(b["shares"] - b["quantity"]),
                        target=float(b["shares"]),
                        valid=b["state"] == "decision",
                    )
                    for b in r["rows"]
                ]
    if not days:
        raise ValueError("provide days=[{day,nav,valid,current,target}], or select a verified basket+rule, simulation or pair")
    rows = []
    timers = {}
    count = 0
    peak = last = 0
    prior = None
    rules = {k: getattr(d, k) for k in ("losses", "drawdown", "cooldown", "decay")}
    if d.resume:
        old = json.loads(_ref(store, idea, d.resume, "cooldown/v1").content)["result"]
        if rules != old["rules"] or definition != old["definition"]:
            raise ValueError("rules_changed")
        timers, count, peak, last, prior = old["state"]
    decay = _check_locked(store, idea.idea_id) if d.decay else {}
    for b in days:
        if prior and date.fromisoformat(b.day) <= date.fromisoformat(prior):
            raise ValueError("duplicate_decision")
        prior = date.fromisoformat(b.day).isoformat()
        if b.valid:
            count = count + 1 if b.nav < last else 0
            peak = max(peak, b.nav)
            last = b.nav
            if count >= d.losses:
                timers["losses"] = d.cooldown
            if 1 - last / peak >= d.drawdown - 1e-10:
                timers["drawdown"] = d.cooldown
        else:
            timers["data"] = d.cooldown
        if decay and decay["signal"] not in ("healthy", "stable"):
            timers["decay"] = d.cooldown
        rows.append(
            dict(
                day=b.day,
                nav=b.nav,
                reasons=dict(timers),
                current=b.current,
                target=b.target,
                allowed=min(b.current, b.target) if timers else b.target,
                status="paused" if timers else "open",
            )
        )
        timers = {k: n - 1 for k, n in timers.items() if n > 1}
    return dict(
        status=rows[-1]["status"],
        rules=rules,
        rows=rows,
        definition=definition,
        decay=decay,
        state=[timers, count, peak, last, prior],
        **({"basis": basis} if basis is not None else {}),
    )
