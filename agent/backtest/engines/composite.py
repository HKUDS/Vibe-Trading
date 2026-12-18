"""Composite cross-market backtest engine.

Manages a shared capital pool across multiple market engines.
Sub-engines are used as stateless "rule books" for market-specific
calculations (commission, slippage, lot rounding, etc.).
All state (capital, positions, trades) lives in CompositeEngine.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pandas as pd

from backtest.engines.base import BaseEngine
from backtest.engines._market_hooks import (
    _detect_market,
    _interval_span_hours,
    _is_china_futures,
    hk_counter_currency,
    _liquidation_mark,
    _normalize_symbol,
    code_currency,
    calc_crypto_funding_fee,
    check_crypto_liquidation,
    calc_forex_swap,
)


_EQUITY_REGIONS = {
    "us_equity": "us", "hk_equity": "hk", "ca_equity": "ca", "uk_equity": "uk", "index": "us",
}


def _rule_key(symbol: str) -> str:
    market = _detect_market(symbol)
    if market == "futures":
        return "china_futures" if _is_china_futures(symbol) else "global_futures"
    return market


def _build_rule_engines(config: dict, codes: List[str]) -> Dict[str, BaseEngine]:
    """Instantiate one sub-engine per market type detected in codes."""
    markets = {_rule_key(c) for c in codes}
    engines: Dict[str, BaseEngine] = {}

    if "jp_equity" in markets:
        raise ValueError("Japanese backtest execution rules are not implemented; market data is available")
    if "europe_equity" in markets:
        raise ValueError(
            "European backtest execution rules are not implemented; market data is available"
        )

    foreign_counters = sorted(
        f"{c} ({hk_counter_currency(c)})"
        for c in codes
        if _detect_market(c) == "hk_equity" and hk_counter_currency(c) not in (None, "HKD")
    )
    if foreign_counters:
        raise ValueError(
            "Hong Kong backtests book in HKD, but these codes are HKEX counters traded "
            f"in another currency: {', '.join(foreign_counters)}. Use the HKD-traded "
            "counter of the same security instead."
        )

    for market in markets:
        if market == "a_share":
            from backtest.engines.china_a import ChinaAEngine
            engines[market] = ChinaAEngine(config)
        elif market in _EQUITY_REGIONS:
            from backtest.engines.global_equity import GlobalEquityEngine
            engines[market] = GlobalEquityEngine({**config, "codes": codes}, market=_EQUITY_REGIONS[market])
        elif market == "india_equity":
            from backtest.engines.india_equity import IndiaEquityEngine
            engines[market] = IndiaEquityEngine(config)
        elif market == "kr_equity":
            from backtest.engines.korea_equity import KoreaEquityEngine
            engines[market] = KoreaEquityEngine(config)
        elif market == "vietnam_equity":
            from backtest.engines.vietnam_equity import VietnamEquityEngine
            engines[market] = VietnamEquityEngine(config)
        elif market == "ar_equity":
            from backtest.engines.argentina_equity import ArgentinaEquityEngine
            engines[market] = ArgentinaEquityEngine(config)
        elif market == "br_equity":
            from backtest.engines.brazil_equity import BrazilEquityEngine
            engines[market] = BrazilEquityEngine(config)
        elif market == "crypto":
            from backtest.engines.crypto import CryptoEngine
            engines[market] = CryptoEngine(config)
        elif market == "forex":
            from backtest.engines.forex import ForexEngine
            engines[market] = ForexEngine(config)
        elif market == "taiwan_equity":
            from backtest.engines.taiwan_equity import TaiwanEquityEngine
            engines[market] = TaiwanEquityEngine(config)
        elif market == "china_futures":
            from backtest.engines.china_futures import ChinaFuturesEngine
            engines[market] = ChinaFuturesEngine(config)
        elif market == "global_futures":
            from backtest.engines.global_futures import GlobalFuturesEngine
            engines[market] = GlobalFuturesEngine(config)
        else:
            raise ValueError(f"No execution rules for market {market!r}")

    return engines


def _reject_mixed_currency(codes: List[str]) -> None:
    """Refuse a code set whose members do not settle in one currency.

    The shared capital pool holds a single scalar of cash and sums position
    values into a single equity curve. With codes from two currency zones that
    curve adds CNY to USD to KRW as if the units matched, and every metric
    derived from it — return, Sharpe, drawdown — is meaningless. There is no FX
    translation layer yet, so this fails closed rather than reporting a number
    that looks fine.

    Args:
        codes: Instrument codes for the backtest.

    Raises:
        ValueError: If the codes span more than one settlement currency.
    """
    by_currency: Dict[str, List[str]] = {}
    for code in codes:
        by_currency.setdefault(code_currency(code), []).append(code)
    if len(by_currency) <= 1:
        return
    breakdown = "; ".join(
        f"{currency}: {', '.join(sorted(members))}"
        for currency, members in sorted(by_currency.items())
    )
    raise ValueError(
        "composite backtest requires one settlement currency across all codes, "
        f"but got {len(by_currency)} — {breakdown}. The shared capital pool has "
        "no FX translation, so a mixed-currency equity curve would sum "
        "different units. Split the run by currency, or convert the inputs "
        "to one currency before loading."
    )


class CompositeEngine(BaseEngine):
    """Cross-market engine with shared capital pool.

    Sub-engines are stateless rule providers. All positions, capital,
    and trades live here (inherited from BaseEngine).

    Args:
        config: Backtest configuration dict.
        codes: List of instrument codes spanning multiple markets.
    """

    def __init__(self, config: dict, codes: List[str]):
        super().__init__(config)

        # Build symbol -> market mapping
        self._symbol_market: Dict[str, str] = {c: _rule_key(c) for c in codes}

        # BYMA buying power, sell eligibility and terminal liquidation read the
        # whole pool's fill ledger against one ARS settlement calendar; another
        # market's fills in that ledger would be settled by BYMA's rules.
        markets = set(self._symbol_market.values())
        if "ar_equity" in markets and len(markets) > 1:
            raise ValueError(
                "Argentina .BA codes cannot share a composite pool with other "
                f"markets ({', '.join(sorted(markets - {'ar_equity'}))}): BYMA "
                "settlement cash and certificate rules apply to the whole ledger"
            )

        # Build sub-engines (one per market type)
        self._rule_engines = _build_rule_engines(config, codes)

        # Crypto dedup state (owned by CompositeEngine, not sub-engine)
        self._funding_applied: set = set()
        self._funding_daily_done: set = set()
        self._crypto_funding_pnl = 0.0

        # Forex dedup state
        self._last_swap_dates: dict = {}
        self._forex_stop_outs: List[Dict[str, Any]] = []

        self._run_interval = str(config.get("interval", "1D"))
        self._ar_rules = self._rule_engines.get("ar_equity")

    def run_backtest(self, config: dict, *args, **kwargs):
        """Run the pipeline, refusing a code set that spans currencies.

        The check lives here rather than in ``__init__`` because the damage is
        in the shared equity curve, not in constructing the rule-book engines.

        Args:
            config: Backtest configuration dict.
            *args: Forwarded to :meth:`BaseEngine.run_backtest`.
            **kwargs: Forwarded to :meth:`BaseEngine.run_backtest`.

        Returns:
            The metrics dictionary from :meth:`BaseEngine.run_backtest`.

        Raises:
            ValueError: If the codes span more than one settlement currency.
        """
        _reject_mixed_currency(config.get("codes") or list(self._symbol_market))
        # The run config, not the construction config, is authoritative for the
        # bar span — same convention as CryptoEngine.run_backtest.
        self._run_interval = str(config.get("interval", "1D"))
        return super().run_backtest(config, *args, **kwargs)

    def _engine_diagnostics(self) -> Dict[str, Any]:
        """Carry sub-engine assumptions into the shared run's metrics.

        Returns:
            Per-market diagnostics, plus combined list-valued assumptions
            using the same keys as a single-market run.
        """
        by_market = {
            market: details for market, engine in self._rule_engines.items()
            if market != "ar_equity" and (details := engine._engine_diagnostics())
        }
        if self._ar_rules is not None:
            from backtest.engines.argentina_equity import argentina_diagnostics

            # The rule book holds no fills; the pool's ledger is evaluated.
            if details := argentina_diagnostics(self, self._ar_rules):
                by_market["ar_equity"] = details
        if self._forex_stop_outs:
            by_market.setdefault("forex", {})["stop_outs"] = list(self._forex_stop_outs)
        if not by_market:
            return {}
        result: Dict[str, Any] = {"market_diagnostics": by_market}
        if "crypto" in by_market:
            by_market["crypto"]["crypto_funding_pnl"] = self._crypto_funding_pnl
            result["crypto_funding_pnl"] = self._crypto_funding_pnl
        for details in by_market.values():
            for key, value in details.items():
                if isinstance(value, list):
                    result.setdefault(key, []).extend(value)
        return result

    def _rule_for(self, symbol: str) -> BaseEngine:
        """Get the sub-engine that provides rules for this symbol."""
        if not self._rule_engines:
            raise ValueError("No sub-engines available for composite backtest")
        if not symbol and len(self._rule_engines) == 1:
            # Standalone sizing and fee queries may have no active instrument.
            (only_rule,) = self._rule_engines.values()
            return only_rule
        market = self._symbol_market.get(symbol)
        if market not in self._rule_engines:
            raise ValueError(f"No execution rules for symbol {symbol!r}")
        return self._rule_engines[market]

    # ── BYMA state/rules hooks (pool ledger evaluated by the rule book) ──

    def _write_artifacts(self, run_dir, *args, **kwargs) -> None:
        super()._write_artifacts(run_dir, *args, **kwargs)
        if self._ar_rules is not None:
            from backtest.engines.argentina_equity import write_byma_artifacts

            write_byma_artifacts(run_dir, self, self._ar_rules)

    def prepare_market_data(self, data_map):
        if self._ar_rules is None:
            return super().prepare_market_data(data_map)
        return self._ar_rules.prepare_market_data(data_map)

    def available_cash(self, timestamp: pd.Timestamp) -> float:
        if self._ar_rules is None:
            return super().available_cash(timestamp)
        from backtest.engines.argentina_equity import argentina_available_cash

        return argentina_available_cash(self, self._ar_rules, timestamp)

    def can_liquidate_at_end(self, symbol: str, timestamp: pd.Timestamp) -> bool:
        if self._symbol_market.get(symbol) != "ar_equity" or self._ar_rules is None:
            return super().can_liquidate_at_end(symbol, timestamp)
        from backtest.engines.argentina_equity import argentina_sell_allowed

        return argentina_sell_allowed(self, self._ar_rules, symbol, timestamp)

    # ── Stateless method dispatch ──

    def can_execute(self, symbol: str, direction: int, bar: pd.Series) -> bool:
        """Apply market rules using the composite's positions and price panel."""
        sub = self._rule_for(symbol)
        market = self._symbol_market[symbol]
        if market == "vietnam_equity":
            from backtest.engines.vietnam_equity import hose_can_execute as check
        elif market == "a_share":
            from backtest.engines.china_a import china_a_can_execute as check
        elif market == "india_equity":
            from backtest.engines.india_equity import india_can_execute as check
        elif market == "taiwan_equity":
            from backtest.engines.taiwan_equity import tw_can_execute as check
        elif market == "ar_equity":
            from backtest.engines.argentina_equity import argentina_can_execute as check
        else:
            return sub.can_execute(symbol, direction, bar)
        return check(self, sub, symbol, direction, bar)

    def round_size(self, raw_size: float, price: float) -> float:
        """Delegate to active symbol's sub-engine."""
        sub = self._rule_for(self._active_symbol)
        # ForexEngine/ChinaFuturesEngine/GlobalFuturesEngine read their OWN
        # _active_symbol (lot grids, per-symbol fee schedules) — a shared
        # sub-engine instance keeps whatever symbol last synced it, so it
        # must be refreshed on every dispatch, not just in apply_slippage.
        sub._active_symbol = self._active_symbol
        sub._bar_ts = self._bar_ts
        return sub.round_size(raw_size, price)

    def calc_commission(
        self, size: float, price: float, direction: int, is_open: bool,
    ) -> float:
        """Delegate to active symbol's sub-engine."""
        sub = self._rule_for(self._active_symbol)
        sub._active_symbol = self._active_symbol
        sub._bar_ts = self._bar_ts
        return sub.calc_commission(size, price, direction, is_open)

    def _execution_commission(self, size, price, direction, is_open):
        sub = self._rule_for(self._active_symbol)
        sub._active_symbol = self._active_symbol
        sub._bar_ts = self._bar_ts
        return sub._execution_commission(size, price, direction, is_open)

    def apply_slippage(self, price: float, direction: int) -> float:
        """Delegate to active symbol's sub-engine."""
        sub = self._rule_for(self._active_symbol)
        sub._active_symbol = self._active_symbol
        sub._bar_ts = self._bar_ts
        return sub.apply_slippage(price, direction)

    # ── PnL / margin dispatch (route by symbol, not _active_symbol) ──

    def _calc_pnl(
        self, symbol: str, direction: int, size: float,
        entry_price: float, exit_price: float,
    ) -> float:
        return self._rule_for(symbol)._calc_pnl(
            symbol, direction, size, entry_price, exit_price,
        )

    def _calc_margin(
        self, symbol: str, size: float, price: float, leverage: float,
    ) -> float:
        return self._rule_for(symbol)._calc_margin(symbol, size, price, leverage)

    def _calc_raw_size(
        self, symbol: str, target_notional: float, price: float,
    ) -> float:
        return self._rule_for(symbol)._calc_raw_size(symbol, target_notional, price)

    def _leverage_for_symbol(self, symbol: str) -> float:
        if symbol not in self._symbol_market:
            return super()._leverage_for_symbol(symbol)
        return self._rule_for(symbol)._leverage_for_symbol(symbol)

    # ── Stateful hooks (implemented directly, NO delegation) ──

    def after_rebalance_bar(
        self,
        timestamp: pd.Timestamp,
        data_map: Dict[str, pd.DataFrame],
        codes: List[str],
    ) -> bool:
        """Run per-bar hooks, then stop out the forex sleeve at its margin level.

        The forex sleeve's collateral is the pool's free cash plus its forex
        positions; a breach closes the forex positions only (#2516).

        Args:
            timestamp: Bar timestamp.
            data_map: Symbol to OHLC frame.
            codes: Symbols in the run.

        Returns:
            True to stop the run, which this hook never requests.
        """
        stop = super().after_rebalance_bar(timestamp, data_map, codes)
        forex_rules = self._rule_engines.get("forex")
        if forex_rules is not None:
            from backtest.engines.forex import stop_out_forex_book

            held = [s for s in self.positions if self._symbol_market.get(s) == "forex"]
            event = stop_out_forex_book(
                self, held, forex_rules, timestamp, data_map, forex_rules.stop_out_level
            )
            if event is not None:
                self._forex_stop_outs.append(event)
        return stop

    def on_bar(self, symbol: str, bar: pd.Series, timestamp: pd.Timestamp) -> None:
        """Per-bar hooks dispatched by market type."""
        market = self._symbol_market.get(symbol)

        if market == "crypto":
            crypto_sub = self._rule_engines["crypto"]
            fee = calc_crypto_funding_fee(
                symbol, bar, timestamp, self.positions,
                crypto_sub.funding_rate,
                self._funding_applied, self._funding_daily_done,
                _interval_span_hours(self._run_interval),
            ) if crypto_sub.funding_enabled(symbol) else 0.0
            self.capital -= fee
            self._crypto_funding_pnl -= fee

            if check_crypto_liquidation(symbol, bar, self.positions):
                pos = self.positions.get(symbol)
                if pos is not None:
                    # Fill at the same adverse mark the hook used for the check so
                    # a wick trigger never exits at a better price than the venue.
                    liq_price = crypto_sub.apply_slippage(_liquidation_mark(bar, pos), -pos.direction)
                    self._close_position(symbol, liq_price, timestamp, "liquidation")

        elif market == "forex":
            from backtest.engines.forex import _lot_units

            forex_sub = self._rule_engines["forex"]
            if forex_sub.swap_enabled:
                swap = calc_forex_swap(
                    symbol, timestamp, self.positions,
                    _lot_units(_normalize_symbol(symbol), forex_sub.lot_size),
                    self._last_swap_dates,
                )
                self.capital += swap
