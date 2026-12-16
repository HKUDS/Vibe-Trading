"""Historical cash baskets settled on the same ledger as forward Paper accounts."""

from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
import json

import pandas as pd

from backtest.engines.base import _OpenOrder
from backtest.models import EquitySnapshot
from src.factors.factor_analysis_core import compute_group_equity, compute_ic_series
from src.factors.strategy_run import verify_portfolio
from src.paper.binding import Binding, _store
from src.paper.calendar import MARKETS, PROBES, READY_DELAY, session
from src.paper.fees import decimal, money
from src.paper.ledger import Ledger, encode
from src.paper.prices import Instrument, normalize
from backtest.action_history import load_actions, native_bars
from src.paper.settle import _process
from src.paper.strategy import Strategy


def _factor_reports(engine, data, folder):
    if engine.correlation is not None:
        engine.correlation.to_csv(folder / "factor_correlation.csv")
    pd.DataFrame(
        {name: frame.notna().mean(axis=1) for name, frame in {**engine.raw, "composite": engine.scores}.items()}
    ).to_csv(folder / "factor_coverage.csv")
    engine.scores.to_csv(folder / "scores.csv")
    engine.weights.to_csv(folder / "factor_weights.csv")
    close = pd.DataFrame({s: df.close for s, df in data.items()})
    forward = close.pct_change(fill_method=None).shift(-1)
    for name, frame in {**engine.raw, "composite": engine.scores}.items():
        ic = compute_ic_series(frame, forward)
        if ic.empty:
            continue
        bundle = folder / name
        bundle.mkdir(exist_ok=True)
        ic.to_csv(bundle / "ic_series.csv", header=["IC"])
        std = float(ic.std()) if len(ic) > 1 else 0
        summary = dict(
            ic_mean=float(ic.mean()),
            ic_std=std,
            ir=float(ic.mean()) / std if std else 0,
            ic_count=len(ic),
            ic_positive_ratio=float((ic > 0).mean()),
        )
        (bundle / "ic_summary.json").write_text(json.dumps(summary, allow_nan=False), encoding="utf-8")
        compute_group_equity(frame, forward, 5).to_csv(bundle / "group_equity.csv")


def _report_fill(engine, ts, row):
    # Project already executed fills into the existing trade/turnover reports.
    # Never re-price, re-size or charge a second commission.
    s, quantity, price, fee = row["symbol"], row["qty"], float(row["price"]), float(row["fee"])
    before = decimal(engine.capital)
    principal = decimal(row["price"]) * quantity
    after = money(before + (-principal if row["side"] == "buy" else principal) - decimal(row["fee"]))
    if row["side"] == "buy":
        order = _OpenOrder(s, 1, price, quantity, 1, float(before - after) - fee, fee)
        if s in engine.positions:
            engine._execute_position_increase(order, ts)
        else:
            engine._execute_open_order(order, ts)
    elif engine.positions[s].size == quantity:
        engine._close_position(s, price, ts, "signal", settled_fee=fee)
    else:
        pos = engine.positions[s]
        reduction = engine._plan_reduction(pos, pos.size - quantity, price)
        engine._execute_partial_reduction(replace(reduction, exit_commission=fee), ts)
    if abs(engine.capital - float(after)) > 0.0051:
        raise ValueError(f"Fill cash mismatch for {s} at {ts}")
    engine.capital = float(after)


def prepare_python_cash(config, source):
    """Resolve the same cash policy and event terms before loading or binding Python.

    Args:
        config: Mutable backtest or Paper configuration.
        source: User strategy module.

    Raises:
        ValueError: The strategy cannot share the native daily cash ledger.
    """
    from src.factors.strategy_run import CashExecution
    from src.factors.universe_history import Action, ActionReference
    from src.paper.strategy import _validate_source

    _validate_source(source)
    if (config.get("source") != "local" or config.get("interval", "1D") != "1D"
            or config.get("engine", "daily") != "daily" or not config.get("start_date")
            or not config.get("end_date") or not config.get("initial_cash")):
        raise ValueError("Python cash execution needs local raw daily bars, dates and initial_cash")
    if config.get("leverage", 1) != 1 or any(config.get(k) for k in (
        "optimizer", "rebalance_mask", "intentional_signal_delay_bars", "fundamental_fields",
        "event_feeds", "extra_fields", "order_symbols", "selected_factors", "factors",
        "alpha_metas", "alpha_ids", "factor_ids", "alphas",
    )):
        raise ValueError("Use unlevered Python cash weights from daily OHLCV only")
    policy = CashExecution.model_validate(config["cash_execution"])
    if not config.get("evaluation_start_date") and (config.get("warmup_bars") or 0) < policy.adv_window:
        raise ValueError("Set warmup_bars to at least cash_execution.adv_window")
    codes = [c.removeprefix("local:") for c in config["codes"]]
    symbols = [normalize(c) for c in codes]
    if (len(set(codes)) != len(codes) or [s for s, _ in symbols] != codes
            or len({m for _, m in symbols}) != 1 or not set(policy.etfs) <= set(codes)):
        raise ValueError("Use one canonical Paper market and declare only ETFs in the universe")
    key = {"us": "slippage_us", "hk": "slippage_hk", "cn_a": "slippage"}[symbols[0][1]]
    if key in config:
        bps = decimal(config[key]) * 10000
        if "slippage_bps" in config["cash_execution"] and decimal(policy.slippage_bps) != bps:
            raise ValueError(f"{key} conflicts with cash_execution.slippage_bps")
        policy = CashExecution.model_validate({**policy.model_dump(), "slippage_bps": float(bps)})
    lots = config.get("hk_lot_sizes") or {}
    if symbols[0][1] == "hk" and (set(lots) != set(codes) or any(type(n) is not int or n < 1 for n in lots.values())):
        raise ValueError("Set a positive board lot for each Hong Kong symbol")
    config["cash_execution"] = policy.model_dump()
    events = [Action.model_validate(a) for a in config.get("corporate_actions", [])]
    if (any(a.delist or a.symbol not in codes for a in events)
            or len({(a.symbol, a.day) for a in events}) != len(events)):
        raise ValueError("Supply unique cash and split terms for active symbols only")
    config["corporate_actions"] = [a.model_dump(mode="json") for a in events]
    if "action_reference" in config:
        ActionReference.model_validate(config["action_reference"]).reconcile(config, fill_dates=True)


def replay_portfolio(engine, config, run_dir, signals, frames, dates, targets, analysis_map=None):
    """Run a sealed daily strategy in memory without accessing user accounts.

    Args:
        engine: Destination of standard fill, trade and position reports.
        config: Validated backtest or frozen Research Lab configuration.
        run_dir: Authorized run output directory.
        signals: Strategy that generated the unshifted scores.
        analysis_map: Total-return panels for labels only.
        frames: Complete daily price and volume histories.
        dates: Evaluation calendar after warmup.
        targets: Already shifted, normalized execution-date weights.

    Returns:
        Execution summary, with terminal positions marked at the final close.

    Raises:
        ValueError: Invalid inputs, incomplete settlement or reconciliation failure.
    """
    source = (run_dir / "code/signal_engine.py").read_text(encoding="utf-8")
    alpha = "alpha_portfolio" in config
    if alpha:
        verify_portfolio(config, source)
    else:
        prepare_python_cash(config, source)
        # Walk-forward trials pin a date instead of a count. Check the actual
        # loaded sessions before the first execution under either convention.
        if next(iter(frames.values())).index.searchsorted(dates[0]) < config["cash_execution"]["adv_window"]:
            raise ValueError("Insufficient history before evaluation for cash_execution.adv_window")
        if set(targets.columns) != set(config["codes"]) or any(
            not frame.index.equals(next(iter(frames.values())).index) for frame in frames.values()
        ):
            raise ValueError("Python cash execution requires aligned bars and weights for every symbol")
    policy = config["cash_execution"]
    codes = config.get("alpha_portfolio", config)["codes"]
    symbols = [normalize(c) for c in codes]
    if [s for s, _ in symbols] != codes or len({m for _, m in symbols}) != 1 or set(frames) != set(codes):
        raise ValueError("Expected one complete canonical cash-equity universe")
    market = symbols[0][1]
    currency = {"us": "USD", "hk": "HKD", "cn_a": "CNY"}[market]
    instruments = tuple(Instrument(s, market, currency, None, s in policy["etfs"]) for s in codes)
    data = native_bars(frames)
    for symbol, frame in frames.items():
        if frame.attrs.get("quote_currency", currency) != currency:
            raise ValueError(f"Foreign settlement currency for {symbol}")
    # The complete, aligned exchange calendar is the historical session witness.
    data.setdefault(PROBES[market], {ts.date(): None for ts in dates})
    timeline = []
    for ts in dates:
        current = session(market, ts.date())
        if current is None:
            raise ValueError(f"Non-trading day in history: {ts.date()}")
        timeline.extend(
            [
                (current.opens, MARKETS.index(market), "open", current),
                (current.closes, MARKETS.index(market), "close", current),
            ]
        )
    start = timeline[0][-1].commitment - timedelta(seconds=1)
    finish = timeline[-1][0] + READY_DELAY
    strategy = Strategy(source, encode(config))
    level = "builtin" if alpha else "historical"
    opening = Binding(strategy, "historical", instruments, level, dates[0].date(), {})
    folder = run_dir / "artifacts"
    folder.mkdir(exist_ok=True)
    if folder.is_symlink() or any(path.is_symlink() for path in folder.rglob("*")):
        raise ValueError("Use a run directory without redirected artifacts")
    if alpha:
        if set(signals.raw) != set(config["alpha_portfolio"]["ids"]):
            raise ValueError("Factor panels differ from the pinned strategy")
        _factor_reports(signals, analysis_map or frames, folder)
    with Ledger.open(":memory:") as ledger:
        aid = ledger.create(
            "historical", currency, config["initial_cash"], start, request_id="replay", opening=opening, automatic=False
        )
        account = ledger.account(aid)
        engine.capital = float(ledger.cash(aid, currency))
        with ledger.transaction() as db:
            load_actions(db, config)
            for ts, weights in targets.iterrows():
                _store(db, account, strategy.digest, ts.date(), weights.to_dict(), level, start)
            orders = {
                pd.Timestamp(row["session_date"]).date(): row for row in db.execute("SELECT * FROM strategy_targets")
            }
            result = _process(
                ledger, account, [market], timeline, data, start, finish, False, None, orders,
                historical=not alpha,
            )
            if result.status != "settled":
                raise ValueError(f"Incomplete historical settlement: {result.reason}")
        events = defaultdict(list)
        for r in db.execute("SELECT instant,code,detail FROM events WHERE kind='corporate' ORDER BY id"):
            events[r["instant"][:10]].append(dict(code=r["code"], **json.loads(r["detail"])))
        if config.get("corporate_actions"):
            (folder / "actions.jsonl").write_text(
                "".join(encode(dict(event, day=day)) + "\n" for day, rows in events.items() for event in rows),
                encoding="utf-8",
            )
        fills = defaultdict(list)
        for row in db.execute("""SELECT f.*,o.side,o.symbol FROM fills f JOIN orders o ON o.id=f.order_id
                                  ORDER BY f.fill_instant,o.side DESC,o.symbol"""):
            fills[row["session_date"]].append(row)
        decisions = [
            json.loads(r[0]) for r in db.execute("SELECT detail FROM events WHERE code='capacity' ORDER BY id")
        ]
        nav = {
            r["date"]: r for r in db.execute("SELECT n.*,h.marks FROM nav n JOIN nav_holdings h USING(account_id,date)")
        }
        totals = {"requested": 0, "filled": 0, "fees": 0.0, "slippage": 0.0, "impact": 0.0, "unfilled_notional": 0.0}
        lookup = {(r["day"], r["symbol"]): r for r in decisions}
        for row in decisions:
            totals["requested"] += row["requested"]
            row["filled"] = 0
            row["submitted"] = 0
        # Preserve the opening parent order after lot, capacity and basket
        # fitting, independently of whether it eventually traded.
        for r in db.execute("SELECT * FROM orders"):
            lookup[(r["session_date"], r["symbol"])]["submitted"] = r["qty"]
            if r["status"] != "expired":
                continue
            lookup[(r["session_date"], r["symbol"])]["reason"] = r["reason_code"]
            engine._on_plan_rejected(r["symbol"], r["reason_code"], pd.Timestamp(r["session_date"]))
        engine.actual_position_snapshots = []
        for i, ts in enumerate(dates):
            engine._bar_idx, engine._bar_ts = i, ts
            day = ts.date().isoformat()
            state = nav.get(day)
            if not state or state["provisional"]:
                raise ValueError(f"Missing confirmed NAV on {day}")
            for event in events[day]:
                symbol = event["symbol"]
                if event["code"] == "delist":
                    engine.positions.pop(symbol)
                elif event["code"] == "ex_date" and symbol in engine.positions:
                    pos = engine.positions[symbol]
                    ratio = decimal(event["ratio"])
                    size = int(decimal(pos.size) * ratio)
                    if size:
                        engine.positions[symbol] = replace(pos, size=size, entry_price=pos.entry_price / float(ratio))
                    else:
                        del engine.positions[symbol]
                if event["code"] in {"delist", "dividend_paid"}:
                    engine.capital = float(
                        decimal(engine.capital) + decimal(event["amount"])
                    )
            for row in fills[day]:
                _report_fill(engine, ts, row)
                info = lookup[(day, row["symbol"])]
                info.update(
                    filled=row["qty"],
                    price=row["price"],
                    fee=row["fee"],
                    fee_breakdown=json.loads(row["fee_breakdown"]),
                )
                totals["filled"] += row["qty"]
                totals["fees"] += float(row["fee"])
                slip = abs(float(row["price"]) - float(info["open"])) * row["qty"]
                bps = policy["slippage_bps"] + config.get("extra_slippage_bps", 0)
                info["fixed_slippage"] = bps / 10000 * float(info["open"]) * row["qty"]
                info["impact"] = max(0.0, slip - info["fixed_slippage"])
                totals["impact"] += info["impact"]
                totals["slippage"] += slip
            for event in events[day]:
                if event["code"] == "fractional_cash":
                    engine.capital = float(decimal(engine.capital) + decimal(event["amount"]))
            marks = json.loads(state["marks"])
            equity = float(state["nav_base"])
            if {k: p.size for k, p in engine.positions.items()} != {p["symbol"]: p["qty"] for p in marks}:
                raise ValueError(f"Inventory does not reconcile on {day}")
            cash = float(state["cash_base"])
            if engine.capital != cash:
                raise ValueError(f"Cash does not reconcile on {day}")
            engine.capital = cash
            unrealized = equity - cash - sum(p.entry_price * p.size for p in engine.positions.values())
            engine.equity_snapshots.append(EquitySnapshot(ts, cash, unrealized, equity, len(marks)))
            weights = {s: 0.0 for s in codes}
            weights.update({p["symbol"]: float(p["value"]) / equity for p in marks if equity})
            engine.actual_position_snapshots.append((ts, weights))
        for row in decisions:
            missed = row["requested"] - row["filled"]
            totals["unfilled_notional"] += missed * float(row["open"])
            if missed and "reason" not in row:
                row["reason"] = "cash" if row["filled"] < row["allowed"] else "volume_limit"
        (folder / "execution.jsonl").write_text("".join(encode(row) + "\n" for row in decisions), encoding="utf-8")
        pd.DataFrame([dict(nav[k]) for k in sorted(nav)]).drop(columns="account_id").to_csv(
            folder / "account.csv", index=False
        )
    totals["fees"] = round(totals["fees"], 2)
    return dict(
        **totals,
        corporate_events=sum(map(len, events.values())),
        currency=currency,
        terminal="mark_to_market",
        model="paper_daily",
        policy=policy,
        fill_ratio=totals["filled"] / totals["requested"] if totals["requested"] else None,
    )
