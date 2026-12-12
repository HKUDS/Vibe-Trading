"""Options portfolio backtest engine (v2).

Supports European and American options via Black-Scholes model with
IV smile approximation.  Synthesises theoretical option prices from
underlying prices; supports multi-leg strategies.

v2 enhancements over v1:
  - American option support (early exercise heuristic for calls on dividends,
    always-exercise check for deep ITM puts)
  - IV smile model: skew adjustment based on moneyness (log(K/S))
  - Portfolio-level Greeks aggregation

Signal interface: OptionsSignalEngine.generate(data_map) returns a list of trade instructions.
Artifacts: equity.csv, metrics.csv, trades.csv, greeks.csv.

Black-Scholes price and Greeks come from ``src.quantlib.options``. What stays
here is the engine's own volatility surface -- historical vol, the smile, and
the per-leg vol every pricing site must agree on.
"""

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from backtest.engines.base import evaluation_start_index
from backtest.metric_keys import validate_metric_keys
from backtest.metrics import effective_bars_per_year, period_returns
from src.quantlib.options import bs_greeks, bs_price, normalise_option_type


# --- Historical volatility ---


def historical_volatility(
    close: pd.Series,
    window: int = 30,
    default_iv: float = 0.3,
    bars_per_year: int | None = 252,
) -> pd.Series:
    """Calculate annualised historical volatility from a close price series.

    Args:
        close: Close price Series.
        window: Rolling window in days.
        default_iv: Volatility used for any bar without a full rolling window
            (the leading warm-up and NaN gaps). Backfilling the first computed
            window here would price bars before it with information from the
            window's own end (#1293).
        bars_per_year: Known annual bar count, or ``None`` for a cross-market
            run. With ``None``, estimate each bar's cadence from return
            intervals observed up to that bar, using elapsed seconds so
            intraday bars retain their frequency. Future timestamps must not
            affect historical prices; end-of-run metric annualisation is a
            separate calculation.

    Returns:
        Annualised historical volatility Series.
    """
    if bars_per_year is None:
        # An expanding mean of elapsed return intervals is causal, including
        # weekends and market closures already observed. Count intervals, not
        # prices: n prices contain n - 1 returns. Preserve fractional days.
        spacing = pd.Series(close.index, index=close.index).diff().dt.total_seconds()
        mean_spacing = spacing.expanding().mean()
        bars_per_year = pd.Timedelta(days=365.25).total_seconds() / mean_spacing.where(mean_spacing > 0)
    log_ret = np.log(close / close.shift(1))
    hv = log_ret.rolling(window=window).std() * np.sqrt(bars_per_year)
    return hv.fillna(default_iv)


# --- IV Smile model (v2) ---


def iv_smile_adjustment(S: float, K: float, base_iv: float,
                        skew: float = -0.15, curvature: float = 0.05) -> float:
    """Adjust IV for moneyness using a quadratic smile model.

    IV(K) = base_iv + skew * log(K/S) + curvature * log(K/S)^2

    Args:
        S: Spot price.
        K: Strike price.
        base_iv: At-the-money implied volatility.
        skew: Slope of the smile (negative = put skew). Default -0.15.
        curvature: Curvature of the smile (always positive). Default 0.05.

    Returns:
        Adjusted implied volatility, floored at 0.01.
    """
    if S <= 0 or K <= 0:
        return max(base_iv, 0.01)
    log_moneyness = np.log(K / S)
    adj = base_iv + skew * log_moneyness + curvature * log_moneyness ** 2
    return max(adj, 0.01)


def leg_iv(S: float, K: float, base_iv: float, skew: float, curvature: float) -> float:
    """Return the implied vol a single leg is priced at.

    Every site that prices a leg must go through this — opening, marking to
    market, Greeks, and the American continuation value. Opening a leg on the
    smile and marking it at flat at-the-money vol books a fictitious profit the
    instant the position exists: on a 30-day 10%-OTM call at ``skew=-0.15`` the
    gap is +16.7% of premium, and +93.0% at 20% OTM, which then contaminates
    Sharpe, Calmar and drawdown.

    Args:
        S: Spot price.
        K: Strike price.
        base_iv: At-the-money implied volatility.
        skew: Slope of the smile; ``0`` with ``curvature`` disables the smile.
        curvature: Curvature of the smile.

    Returns:
        The leg's implied volatility.
    """
    if skew == 0 and curvature == 0:
        return base_iv
    return iv_smile_adjustment(S, K, base_iv, skew, curvature)


# --- Option positions ---


def _time_until_expiry(
    expiry: pd.Timestamp, current_date: pd.Timestamp, calendar_tz: Any = None,
) -> pd.Timedelta:
    """Use local calendar time for unzoned expiries, instants for zoned ones.

    An unzoned bar time is local calendar time: against a zoned expiry it is
    placed in ``calendar_tz`` (or the expiry's own zone when none is given).
    """
    current_date = pd.Timestamp(current_date)
    if expiry.tz is None:
        if calendar_tz is not None and current_date.tz is not None:
            current_date = current_date.tz_convert(calendar_tz)
        current_date = current_date.tz_localize(None)
    elif current_date.tz is None:
        current_date = current_date.tz_localize(calendar_tz if calendar_tz is not None else expiry.tz)
    return expiry - current_date


class OptionPosition:
    """A single option leg position.

    Attributes:
        option_type: "call" or "put", folded to lower case on construction so
            that settlement here and pricing in ``src.quantlib.options`` cannot
            disagree about a leg typed ``"Call"``.
        strike: Strike price.
        expiry: Expiry date.
        qty: Quantity (positive = long, negative = short).
        entry_price: Theoretical option price at entry.
        entry_date: Entry date string.
        underlying_code: Underlying instrument code.
        calendar_tz: Underlying calendar zone for expiries without a zone.

    Raises:
        ValueError: If ``option_type`` is neither call nor put.
    """

    def __init__(self, option_type: str, strike: float, expiry: str,
                 qty: int, entry_price: float, entry_date: str,
                 underlying_code: str, *, calendar_tz: Any = None):
        self.option_type = normalise_option_type(option_type)
        self.strike = strike
        self.expiry = pd.Timestamp(expiry)
        self.qty = qty
        self.entry_price = entry_price
        self.entry_date = entry_date
        self.underlying_code = underlying_code
        self.calendar_tz = calendar_tz

    def time_to_expiry(self, current_date: pd.Timestamp) -> float:
        """Calculate time remaining to expiry in years.

        Args:
            current_date: Current date.

        Returns:
            Time to expiry in years.
        """
        days = _time_until_expiry(self.expiry, current_date, self.calendar_tz).days
        return max(days / 365.0, 0.0)

    def is_expired(self, current_date: pd.Timestamp) -> bool:
        """Check whether the option has expired.

        Args:
            current_date: Current date.

        Returns:
            True if expired.
        """
        return _time_until_expiry(self.expiry, current_date, self.calendar_tz) <= pd.Timedelta(0)

    def intrinsic_value(self, spot: float) -> float:
        """Calculate intrinsic value.

        Args:
            spot: Underlying spot price.

        Returns:
            Intrinsic value.
        """
        if self.option_type == "call":
            return max(spot - self.strike, 0.0)
        return max(self.strike - spot, 0.0)


# --- Backtest driver ---


def run_options_backtest(
    config: Dict[str, Any],
    loader: Any,
    engine: Any,
    run_dir: Path,
    bars_per_year: int | None = 252,
) -> Dict[str, Any]:
    """Options backtest entry point.

    Day-by-day simulation:
    1. Read underlying price for the current day
    2. Mark all open option positions to market (BS)
    3. Execute trade instructions from the signal (open/close)
    4. Automatically exercise ITM options or expire OTM options at maturity
    5. Record P&L and Greeks

    Args:
        config: Backtest config; must include codes, start_date, end_date, initial_cash,
                and options_config (risk_free_rate, iv_source).
        loader: DataLoader instance (must have a fetch method).
        engine: OptionsSignalEngine instance (generate method returns a list of trade instructions).
        run_dir: Run directory path.
        bars_per_year: Bars per year.

    Returns:
        Metrics dictionary.

    Raises:
        SystemExit: When no data is fetched.
    """
    trace_started_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    codes = config.get("codes", [])
    start_date = config.get("start_date", "")
    end_date = config.get("end_date", "")
    initial_cash = config.get("initial_cash", 1_000_000)
    commission = config.get("commission", 0.001) * config.get("execution_cost_multiplier", 1.0)
    if config.get("extra_slippage_bps", 0):
        raise ValueError("Options simulations do not model option execution slippage; use zero extra_slippage_bps")
    options_cfg = config.get("options_config", {})
    risk_free_rate = options_cfg.get("risk_free_rate", 0.05)
    contract_multiplier = options_cfg.get("contract_multiplier", 1.0)
    exercise_style = options_cfg.get("exercise_style", "european")  # v2: "european" or "american"
    iv_skew = options_cfg.get("iv_skew", 0.0)         # v2: smile skew param (0 = flat)
    iv_curvature = options_cfg.get("iv_curvature", 0.0)  # v2: smile curvature
    same_day_fill = options_cfg.get("same_day_fill", False)
    default_iv = options_cfg.get("default_iv", 0.3)
    if not math.isfinite(default_iv) or default_iv <= 0.0:
        raise ValueError("options_config.default_iv must be a finite, positive float")
    # Short legs hold margin and every open checks buying power; opt out for
    # research runs that intentionally model unconstrained leverage.
    margin_enabled = bool(options_cfg.get("margin_enabled", True))
    margin_rate = float(options_cfg.get("margin_rate", 0.20))
    margin_floor_rate = float(options_cfg.get("margin_floor_rate", 0.10))

    # Load underlying data
    data_map = loader.fetch(codes, start_date, end_date)
    if not data_map:
        print(json.dumps({"error": "No data fetched"}))
        sys.exit(1)

    # Each cross-market underlying estimates its cadence using only timestamps
    # known at each bar. Reporting metrics may inspect the whole finished run;
    # the volatility used to price historical trades may not.
    iv_map: Dict[str, pd.Series] = {}
    for code, df in data_map.items():
        iv_map[code] = historical_volatility(
            df["close"], default_iv=default_iv, bars_per_year=bars_per_year
        )

    # Generate trade signals
    signals = engine.generate(data_map)

    # Build trading date sequence
    all_dates = set()
    for df in data_map.values():
        all_dates.update(df.index)
    full_dates = sorted(all_dates)

    # Warm-up bars primed the signal engine above; from here they do not exist,
    # so nothing they contain reaches a fill, the equity curve or a metric. The
    # full range stays available for the previous-bar lookup, so a signal dated
    # the last warm-up bar fills on the first evaluated bar -- the equity
    # engines' convention (the warm-up cut is applied after the signal shift).
    warmup_end = evaluation_start_index(config, pd.DatetimeIndex(full_dates))
    dates = full_dates[warmup_end:]

    # Schedule every instruction on its own underlying's bars (#2532). The run
    # walks the union calendar, but a date only another underlying traded
    # holds no close for this one: deciding or filling there would price the
    # leg off a stale close. A fill that lands in the warm-up never happens.
    # An instruction dated a run bar its underlying did not trade is refused
    # on that bar; a date with no run bar at all never reaches the run.
    run_bar_by_date = {str(pd.Timestamp(bar).date()): pd.Timestamp(bar) for bar in full_dates}
    fills_by_bar: Dict[pd.Timestamp, List[Dict[str, Any]]] = {}
    unpriced_by_bar: Dict[pd.Timestamp, List[Dict[str, Any]]] = {}
    for sig in signals:
        underlying = sig.get("underlying", codes[0] if codes else "")
        frame = data_map.get(underlying)
        decision_date = sig.get("date", "")
        fill_bar = _fill_bar(frame, decision_date, same_day_fill)
        if fill_bar is not None:
            if dates and fill_bar >= dates[0]:
                fills_by_bar.setdefault(fill_bar, []).append(sig)
            continue
        run_bar = run_bar_by_date.get(decision_date)
        if run_bar is not None and dates and run_bar >= dates[0] and not _has_bar_on(frame, decision_date):
            unpriced_by_bar.setdefault(run_bar, []).append(sig)

    # Day-by-day simulation
    cash = float(initial_cash)
    positions: List[OptionPosition] = []
    trade_records: List[Dict[str, Any]] = []
    # Reject rows that refused an open leg; a refused close is a reject row
    # too but must not count as a rejected open.
    rejected_opens = 0
    greeks_records: List[Dict[str, Any]] = []
    equity_records: List[Dict[str, Any]] = []

    def short_margin_per_unit(option_type: str, spot: float, strike: float,
                              premium: float) -> float:
        """CBOE-style short margin per unit: premium plus the larger of
        ``margin_rate`` of spot minus the out-of-the-money amount and a
        ``margin_floor_rate`` floor (spot for calls, strike for puts)."""
        if option_type == "call":
            otm = max(0.0, strike - spot)
            return premium + max(margin_rate * spot - otm, margin_floor_rate * spot)
        otm = max(0.0, spot - strike)
        return premium + max(margin_rate * spot - otm, margin_floor_rate * strike)

    def current_short_margin(ts: pd.Timestamp) -> float:
        """Margin the open short legs would post right now, re-marked daily."""
        total = 0.0
        for pos in positions:
            if pos.qty >= 0:
                continue
            spot = spot_prices.get(pos.underlying_code, 0.0)
            iv_val = ivs.get(pos.underlying_code, 0.3)
            mark_iv = leg_iv(spot, pos.strike, iv_val, iv_skew, iv_curvature)
            mark = bs_price(spot, pos.strike, pos.time_to_expiry(ts),
                            risk_free_rate, mark_iv, pos.option_type)
            total += short_margin_per_unit(
                pos.option_type, spot, pos.strike, mark
            ) * abs(pos.qty) * contract_multiplier
        return total

    for current_date in dates:
        ts = pd.Timestamp(current_date)
        date_str = str(ts.date()) if hasattr(ts, "date") else str(ts)

        # 1. Get underlying price and IV for the current day
        spot_prices: Dict[str, float] = {}
        ivs: Dict[str, float] = {}
        for code, df in data_map.items():
            if ts in df.index:
                spot_prices[code] = float(df.at[ts, "close"])
                ivs[code] = (
                    float(iv_map[code].at[ts])
                    if ts in iv_map[code].index
                    else default_iv
                )
            else:
                # Use the last available price
                before = df.index[df.index <= ts]
                if len(before) > 0:
                    last = before[-1]
                    spot_prices[code] = float(df.at[last, "close"])
                    ivs[code] = (
                        float(iv_map[code].at[last])
                        if last in iv_map[code].index
                        else default_iv
                    )

        # 2a. American early exercise (v2): exercise if intrinsic > continuation
        if exercise_style == "american":
            for pos in list(positions):
                if pos.is_expired(ts):
                    continue  # handled below
                spot = spot_prices.get(pos.underlying_code, 0.0)
                iv_val_ex = ivs.get(pos.underlying_code, default_iv)
                T_ex = pos.time_to_expiry(ts)
                if T_ex <= 0:
                    continue
                intrinsic = pos.intrinsic_value(spot)
                # The continuation value must use the same vol the leg is
                # marked at, or early exercise triggers off a mispriced hold.
                iv_ex = leg_iv(spot, pos.strike, iv_val_ex, iv_skew, iv_curvature)
                continuation = bs_price(spot, pos.strike, T_ex, risk_free_rate, iv_ex, pos.option_type)
                if intrinsic > 0 and intrinsic > continuation * 1.02:
                    # Early exercise is optimal
                    settlement = intrinsic * pos.qty * contract_multiplier
                    cash += settlement
                    pnl = (intrinsic - pos.entry_price) * pos.qty * contract_multiplier
                    trade_records.append({
                        "timestamp": date_str,
                        "code": pos.underlying_code,
                        "option_type": pos.option_type,
                        "strike": pos.strike,
                        "expiry": str(pos.expiry.date()),
                        "side": "early_exercise",
                        "price": round(intrinsic, 4),
                        "qty": pos.qty,
                        "pnl": round(pnl, 4),
                        "entry_date": pos.entry_date,
                    })
                    positions.remove(pos)

        # 3. Refuse instructions dated this bar that their underlying did not
        # trade, then execute those whose underlying closes on this bar
        for sig in unpriced_by_bar.get(ts, []):
            underlying = sig.get("underlying", codes[0] if codes else "")
            for leg in sig.get("legs", []):
                if sig.get("action", "") == "open":
                    rejected_opens += 1
                trade_records.append({
                    "timestamp": date_str,
                    "code": underlying,
                    "option_type": normalise_option_type(leg.get("type", "call")),
                    "strike": leg.get("strike"),
                    "expiry": leg.get("expiry", ""),
                    "side": "reject",
                    "price": 0.0,
                    "qty": leg.get("qty", 1),
                    "pnl": 0.0,
                    "entry_date": date_str,
                    "reason": "underlying has no bar on the signal date",
                })
        for sig in fills_by_bar.get(ts, []):
            action = sig.get("action", "")
            legs = sig.get("legs", [])
            underlying = sig.get("underlying", codes[0] if codes else "")
            calendar_tz = data_map[underlying].index.tz if underlying in data_map else None

            spot = spot_prices.get(underlying, 0.0)
            iv_val = ivs.get(underlying, default_iv)

            for leg in legs:
                # Fold before it is priced, matched and recorded: config comes
                # from the user, and a raw "Call" would price as a call and
                # settle as a put.
                leg_type = normalise_option_type(leg.get("type", "call"))
                strike = leg.get("strike", spot)
                expiry = leg.get("expiry", "")
                qty = leg.get("qty", 1)

                expiry_ts = pd.Timestamp(expiry)
                T = max(_time_until_expiry(expiry_ts, ts, calendar_tz).days / 365.0, 0.001)

                adj_iv = leg_iv(spot, strike, iv_val, iv_skew, iv_curvature)
                opt_price = bs_price(spot, strike, T, risk_free_rate, adj_iv, leg_type)

                if action == "open" and _time_until_expiry(expiry_ts, ts, calendar_tz) < pd.Timedelta(0):
                    # The underlying's next close came after expiry: the
                    # contract no longer exists to be bought or written.
                    rejected_opens += 1
                    trade_records.append({
                        "timestamp": date_str,
                        "code": underlying,
                        "option_type": leg_type,
                        "strike": strike,
                        "expiry": expiry,
                        "side": "reject",
                        "price": 0.0,
                        "qty": qty,
                        "pnl": 0.0,
                        "entry_date": date_str,
                        "reason": "option expired before the fill bar",
                    })
                    continue

                if action == "open":
                    # Open: long pays premium, short receives premium
                    abs_cost = opt_price * abs(qty) * contract_multiplier
                    if margin_enabled:
                        # Buying power: cash already posted as short margin is
                        # not spendable. Longs need the premium; shorts need
                        # the new leg's margin net of the premium it brings in.
                        posted = current_short_margin(ts)
                        if qty > 0:
                            affordable = cash - posted >= abs_cost * (1 + commission)
                        else:
                            leg_margin = short_margin_per_unit(
                                leg_type, spot, strike, opt_price
                            ) * abs(qty) * contract_multiplier
                            affordable = (
                                cash + abs_cost * (1 - commission)
                                >= posted + leg_margin
                            )
                        if not affordable:
                            rejected_opens += 1
                            trade_records.append({
                                "timestamp": date_str,
                                "code": underlying,
                                "option_type": leg_type,
                                "strike": strike,
                                "expiry": expiry,
                                "side": "reject",
                                "price": round(opt_price, 4),
                                "qty": qty,
                                "pnl": 0.0,
                                "entry_date": date_str,
                                "reason": "insufficient buying power",
                            })
                            continue
                    if qty > 0:
                        cash -= abs_cost * (1 + commission)
                    else:
                        cash += abs_cost * (1 - commission)

                    positions.append(OptionPosition(
                        option_type=leg_type,
                        strike=strike,
                        expiry=expiry,
                        qty=qty,
                        entry_price=opt_price,
                        entry_date=date_str,
                        underlying_code=underlying,
                        calendar_tz=calendar_tz,
                    ))

                    trade_records.append({
                        "timestamp": date_str,
                        "code": underlying,
                        "option_type": leg_type,
                        "strike": strike,
                        "expiry": expiry,
                        "side": "buy" if qty > 0 else "sell",
                        "price": round(opt_price, 4),
                        "qty": qty,
                        "pnl": 0.0,
                        "entry_date": date_str,
                    })

                elif action == "close":
                    # Close: find matching position, honoring a partial-close qty.
                    matched = _find_matching_position(
                        positions, underlying, leg_type, strike, expiry)
                    if matched:
                        # An explicit leg ``qty`` closes only that many contracts
                        # (clamped to the open size); a close leg with no ``qty``
                        # closes the whole lot (legacy behavior). Cash/PnL and the
                        # remaining position all scale to the amount actually closed
                        # so a partial close no longer flattens the lot (#577).
                        requested = leg.get("qty")
                        full_mag = abs(matched.qty)
                        close_mag = full_mag if requested is None else min(abs(requested), full_mag)
                        if close_mag <= 0:
                            continue
                        sign = 1 if matched.qty > 0 else -1
                        closed_qty = sign * close_mag
                        remaining_qty = matched.qty - closed_qty

                        pnl = (opt_price - matched.entry_price) * closed_qty * contract_multiplier
                        abs_close = opt_price * close_mag * contract_multiplier
                        if matched.qty > 0:
                            # Long close: sell to recover
                            cash += abs_close * (1 - commission)
                        else:
                            # Short close: buy back
                            cash -= abs_close * (1 + commission)

                        trade_records.append({
                            "timestamp": date_str,
                            "code": underlying,
                            "option_type": leg_type,
                            "strike": strike,
                            "expiry": expiry,
                            "side": "close",
                            "price": round(opt_price, 4),
                            "qty": closed_qty,
                            "pnl": round(pnl, 4),
                            "entry_date": matched.entry_date,
                        })
                        if abs(remaining_qty) < 1e-9:
                            positions.remove(matched)
                        else:
                            # Reduce the open lot to its remainder instead of
                            # removing it (new object; positions stay immutable).
                            positions[positions.index(matched)] = OptionPosition(
                                option_type=matched.option_type,
                                strike=matched.strike,
                                expiry=matched.expiry,
                                qty=remaining_qty,
                                entry_price=matched.entry_price,
                                entry_date=matched.entry_date,
                                underlying_code=matched.underlying_code,
                                calendar_tz=matched.calendar_tz,
                            )

        # 4. Handle expiry. Runs after signal execution so a fill dated the
        # bar before expiry settles on the expiry bar itself: an option is
        # never carried past its expiry and never settled a bar late (#1293).
        expired = [p for p in positions if p.is_expired(ts)]
        for pos in expired:
            spot = spot_prices.get(pos.underlying_code, 0.0)
            intrinsic = pos.intrinsic_value(spot)

            # Expiry: recover intrinsic value (entry_price already deducted at open)
            settlement = intrinsic * pos.qty * contract_multiplier
            cash += settlement
            pnl = (intrinsic - pos.entry_price) * pos.qty * contract_multiplier

            side = "exercise" if intrinsic > 0 else "expire"
            trade_records.append({
                "timestamp": date_str,
                "code": pos.underlying_code,
                "option_type": pos.option_type,
                "strike": pos.strike,
                "expiry": str(pos.expiry.date()),
                "side": side,
                "price": round(intrinsic, 4),
                "qty": pos.qty,
                "pnl": round(pnl, 4),
                "entry_date": pos.entry_date,
            })
            positions.remove(pos)

        # 5. Compute portfolio mark-to-market value and Greeks
        portfolio_value = cash
        total_delta = 0.0
        total_gamma = 0.0
        total_theta = 0.0
        total_vega = 0.0
        total_rho = 0.0

        for pos in positions:
            spot = spot_prices.get(pos.underlying_code, 0.0)
            iv_val = ivs.get(pos.underlying_code, default_iv)
            T = pos.time_to_expiry(ts)

            mark_iv = leg_iv(spot, pos.strike, iv_val, iv_skew, iv_curvature)

            mark_price = bs_price(spot, pos.strike, T, risk_free_rate, mark_iv, pos.option_type)
            portfolio_value += mark_price * pos.qty * contract_multiplier

            greeks = bs_greeks(spot, pos.strike, T, risk_free_rate, mark_iv, pos.option_type)
            total_delta += greeks["delta"] * pos.qty * contract_multiplier
            total_gamma += greeks["gamma"] * pos.qty * contract_multiplier
            total_theta += greeks["theta"] * pos.qty * contract_multiplier
            total_vega += greeks["vega"] * pos.qty * contract_multiplier
            total_rho += greeks["rho"] * pos.qty * contract_multiplier

        equity_records.append({
            "timestamp": date_str,
            "equity": round(portfolio_value, 4),
            "cash": round(cash, 4),
            "positions_value": round(portfolio_value - cash, 4),
            "margin_hold": round(current_short_margin(ts), 4) if margin_enabled else 0.0,
        })

        greeks_records.append({
            "timestamp": date_str,
            "delta": round(total_delta, 6),
            "gamma": round(total_gamma, 6),
            "theta": round(total_theta, 6),
            "vega": round(total_vega, 6),
            "rho": round(total_rho, 6),
            "num_positions": len(positions),
        })

    # Compute metrics
    equity_df = pd.DataFrame(equity_records)
    if equity_df.empty:
        print(json.dumps({"error": "No equity data generated"}))
        sys.exit(1)

    equity_series = equity_df.set_index("timestamp")["equity"]
    metrics = _calc_options_metrics(equity_series, initial_cash, trade_records, bars_per_year)
    if margin_enabled:
        metrics["options_margin_hold"] = round(
            float(equity_df["margin_hold"].iloc[-1]), 4
        )
        metrics["options_rejected_opens"] = rejected_opens

    # Write artifacts
    out = run_dir / "artifacts"
    out.mkdir(parents=True, exist_ok=True)

    for code, df in data_map.items():
        df.to_csv(out / f"ohlcv_{code}.csv")

    equity_df.to_csv(out / "equity.csv", index=False)

    trade_cols = ["timestamp", "code", "option_type", "strike", "expiry",
                  "side", "price", "qty", "pnl", "entry_date", "reason"]
    pd.DataFrame(trade_records or [], columns=trade_cols).to_csv(
        out / "trades.csv", index=False)

    pd.DataFrame(greeks_records).to_csv(out / "greeks.csv", index=False)
    validate_metric_keys(metrics)
    pd.DataFrame([metrics]).to_csv(out / "metrics.csv", index=False)

    from backtest.frozen import serialize_calendar_timezone
    from backtest.run_card import write_run_card

    calendar_timezones = {
        f"artifacts/ohlcv_{code}.csv": serialize_calendar_timezone(frame.index.tz)
        for code, frame in data_map.items()
        if frame.index.tz is not None
    }
    write_run_card(
        run_dir,
        config,
        metrics,
        data_sources=[str(getattr(loader, "name", config.get("source", "")))],
        strategy_path=run_dir / "code" / "signal_engine.py",
        warnings=config.get("content_filter_warnings") or None,
        calendar_timezones={path: zone for path, zone in calendar_timezones.items() if zone is not None},
        unsupported_calendar_timezones=[path for path, zone in calendar_timezones.items() if zone is None],
        tool_traces=[
            {
                "tool": "backtest",
                "args": config,
                "started_at": trace_started_at,
                "ended_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "status": "ok",
                "result": metrics,
            }
        ],
    )

    print(json.dumps(metrics, indent=2, allow_nan=False))
    return metrics


# ─── Helpers ─────────────────────────────────────────────────────────────────


def _has_bar_on(frame: Optional[pd.DataFrame], decision_date: str) -> bool:
    """Return whether an underlying has a bar dated ``decision_date``.

    Args:
        frame: The underlying's bars, or ``None`` when it was not loaded.
        decision_date: A ``YYYY-MM-DD`` date in the underlying's calendar zone.

    Returns:
        True when one of its bars falls on that date.
    """
    return frame is not None and any(str(bar.date()) == decision_date for bar in frame.index)


def _fill_bar(
    frame: Optional[pd.DataFrame], decision_date: str, same_day_fill: bool,
) -> Optional[pd.Timestamp]:
    """Return the bar an instruction fills on, read off its underlying's bars.

    Signals are dated the bar they were computed on and fill end-of-day on
    the underlying's next close (#1293); ``same_day_fill`` fills on the
    decision close itself. Both closes must be the underlying's own: the
    run's union calendar contains dates only another underlying traded.

    Args:
        frame: The underlying's bars, or ``None`` when it was not loaded.
        decision_date: The instruction's ``date`` (``YYYY-MM-DD``), read in
            the underlying's own calendar zone.
        same_day_fill: Fill on the decision bar instead of the next one.

    Returns:
        The fill bar's timestamp, or ``None`` when the underlying has no close
        on the decision date or no bar after it.
    """
    if frame is None or frame.empty:
        return None
    index = frame.index.sort_values()
    decided = [i for i, bar in enumerate(index) if str(bar.date()) == decision_date]
    if not decided:
        return None
    # The last bar of the decision date carries that date's closing data.
    fill = decided[-1] if same_day_fill else decided[-1] + 1
    return pd.Timestamp(index[fill]) if fill < len(index) else None


def _find_matching_position(
    positions: List[OptionPosition],
    underlying: str,
    option_type: str,
    strike: float,
    expiry: str,
) -> Optional[OptionPosition]:
    """Find a matching open position.

    Args:
        positions: Current open positions.
        underlying: Underlying instrument code.
        option_type: Option type, already folded by ``normalise_option_type``;
            ``OptionPosition`` folds its own, so both sides compare in lower
            case.
        strike: Strike price.
        expiry: Expiry date string.

    Returns:
        Matching position, or None if not found.
    """
    expiry_ts = pd.Timestamp(expiry)
    for pos in positions:
        if (pos.underlying_code == underlying
                and pos.option_type == option_type
                and abs(pos.strike - strike) < 1e-6
                and pos.expiry == expiry_ts):
            return pos
    return None


def _calc_options_metrics(
    equity: pd.Series,
    initial_cash: float,
    trades: List[Dict[str, Any]],
    bars_per_year: int | None = 252,
) -> Dict[str, Any]:
    """Calculate options backtest metrics.

    Args:
        equity: Equity series.
        initial_cash: Initial capital.
        trades: List of trade records.
        bars_per_year: Bars per year.

    Returns:
        Metrics dictionary.
    """
    warnings: List[str] = []
    n = len(equity)
    equity_vals = pd.to_numeric(equity, errors="coerce").astype(float)
    path_is_finite = bool(n and np.isfinite(equity_vals.to_numpy()).all())

    # Cross-market convention (runner.py passes bars_per_year=None): resolve
    # it through the shared span-derived factor. Without this, every None
    # comparison below (<= 0 / > 0) raises TypeError instead of returning
    # metrics.
    if bars_per_year is None:
        span_index = equity_vals.index
        if span_index.dtype == object:
            # run_options_backtest labels equity rows with "YYYY-MM-DD" strings,
            # whose span cannot be measured until they are parsed back to dates.
            span_index = pd.to_datetime(span_index)
        bars_per_year = effective_bars_per_year(span_index)

    final_raw: float | None = None
    final_value: float | None = None
    if n:
        terminal = float(equity_vals.iloc[-1])
        if np.isfinite(terminal):
            final_raw = terminal
            final_value = round(terminal, 2)
        else:
            warnings.append(
                "Final equity is non-finite; final and return metrics are undefined."
            )
    else:
        warnings.append(
            "No equity observations were produced; equity metrics are undefined."
        )

    valid_initial_cash = np.isfinite(initial_cash) and initial_cash > 0
    total_ret: float | None = None
    if final_raw is not None and valid_initial_cash:
        total_ret = final_raw / float(initial_cash) - 1
    elif final_raw is not None:
        warnings.append(
            "Total return is undefined because initial cash is not positive and finite."
        )

    ann_ret: float | None = None
    if n < 2:
        warnings.append("Annual return requires at least two equity observations.")
    elif total_ret is None:
        warnings.append(
            "Annual return is undefined because total return is unavailable."
        )
    elif final_raw is not None and final_raw < 0:
        warnings.append("Annual return is undefined when final equity is negative.")
    elif bars_per_year <= 0:
        warnings.append(
            "Annual return is undefined because bars_per_year is not positive."
        )
    else:
        growth = final_raw / float(initial_cash)
        # Explosive paths (e.g. 1m bars) can OverflowError before isfinite.
        try:
            candidate = float(growth ** (bars_per_year / n) - 1)
        except OverflowError:
            candidate = float("inf")
        if np.isfinite(candidate):
            ann_ret = candidate
        else:
            warnings.append("Annual return is non-finite for this equity path.")

    returns: pd.Series | None = None
    if n >= 2 and path_is_finite:
        # Seeded with the pre-first-bar cash mark, same convention as
        # calc_metrics: the drawdown path below already counts that bar's
        # loss, so the risk ratios must see it too.
        candidate_returns = period_returns(equity_vals, initial_cash)
        if np.isfinite(candidate_returns.to_numpy()).all():
            returns = candidate_returns
        else:
            warnings.append(
                "Risk ratios are undefined because equity returns are non-finite."
            )
    elif n >= 2:
        warnings.append(
            "Path-dependent metrics are undefined because equity contains non-finite values."
        )

    max_dd: float | None = None
    if path_is_finite:
        peak = equity_vals.cummax()
        # The account holds initial_cash before the first recorded bar, so
        # that cash is the real high-water mark; without the seed a first-bar
        # loss (commission alone causes one) never shows up in the drawdown.
        # Same convention as backtest.metrics.calc_metrics.
        if valid_initial_cash:
            peak = peak.clip(lower=float(initial_cash))
        if bool((peak > 0).all()):
            dd = (equity_vals - peak) / peak
            max_dd = float(dd.min())
        else:
            warnings.append(
                "Maximum drawdown is undefined because peak equity is not positive."
            )

    sharpe: float | None = None
    if returns is not None and len(returns) > 1 and bars_per_year > 0:
        vol = float(returns.std())
        if np.isfinite(vol) and vol > 1e-12:
            sharpe = float(returns.mean() / vol * np.sqrt(bars_per_year))
        else:
            warnings.append(
                "Sharpe ratio is undefined because return volatility is zero."
            )
    elif bars_per_year <= 0:
        warnings.append("Sharpe ratio requires a positive bars_per_year value.")
    else:
        warnings.append("Sharpe ratio requires at least two finite returns.")

    calmar: float | None = None
    if ann_ret is not None and max_dd is not None and abs(max_dd) > 1e-12:
        calmar = ann_ret / abs(max_dd)
    else:
        warnings.append(
            "Calmar ratio requires a defined annual return and a nonzero drawdown."
        )

    sortino: float | None = None
    if returns is not None and bars_per_year > 0:
        downside = returns[returns < 0]
        # Zero-target downside RMS includes every return period in the divisor.
        downside_deviation = float(np.sqrt((downside**2).sum() / len(returns)))
        if np.isfinite(downside_deviation) and downside_deviation > 1e-12:
            sortino = float(
                returns.mean() / downside_deviation * np.sqrt(bars_per_year)
            )
        if sortino is None:
            warnings.append("Sortino ratio requires nonzero downside deviation.")
    elif bars_per_year <= 0:
        warnings.append("Sortino ratio requires a positive bars_per_year value.")
    else:
        warnings.append("Sortino ratio requires finite returns.")

    # Trade statistics
    closed_pnl: List[float] = []
    ignored_pnl_records = 0
    for t in trades:
        raw_pnl = t.get("pnl")
        if raw_pnl is None:
            ignored_pnl_records += 1
            continue
        try:
            val = float(raw_pnl)
        except (TypeError, ValueError):
            ignored_pnl_records += 1
            continue
        if not np.isfinite(val):
            ignored_pnl_records += 1
            continue
        if val != 0:
            closed_pnl.append(val)
    if ignored_pnl_records:
        warnings.append(
            f"Ignored PnL for {ignored_pnl_records} trade records "
            "(missing or non-numeric pnl); win rate and profit/loss ratio "
            "are computed from the remaining trades only."
        )
    wins = [p for p in closed_pnl if p > 0]
    losses = [p for p in closed_pnl if p < 0]
    win_rate = len(wins) / len(closed_pnl) if closed_pnl else 0.0
    avg_win = np.mean(wins) if wins else 0.0
    avg_loss = abs(np.mean(losses)) if losses else 0.0
    # Closed trades with no loss leave the ratio without a denominator: None,
    # as in backtest.metrics.win_rate_and_stats, since 0.0 would rank the run
    # below every other one. No closed trade at all keeps 0.0.
    if avg_loss > 1e-10:
        pl_ratio = avg_win / avg_loss
    else:
        pl_ratio = None if closed_pnl else 0.0

    return {
        "final_value": final_value,
        "total_return": round(total_ret, 6) if total_ret is not None else None,
        "annual_return": round(ann_ret, 6) if ann_ret is not None else None,
        "max_drawdown": round(max_dd, 6) if max_dd is not None else None,
        "sharpe": round(sharpe, 4) if sharpe is not None else None,
        "calmar": round(calmar, 4) if calmar is not None else None,
        "sortino": round(sortino, 4) if sortino is not None else None,
        # A rejected open never reached the book; it is reported separately as
        # options_rejected_opens and must not inflate the trade count.
        "trade_count": sum(1 for t in trades if t.get("side") != "reject"),
        "win_rate": round(win_rate, 4),
        "profit_loss_ratio": round(pl_ratio, 4) if pl_ratio is not None else None,
        "warnings": warnings,
    }
