"""Base class for all futures engines.

Adds contract-multiplier awareness on top of BaseEngine.
Only futures engines inherit from this; stocks/crypto/forex use BaseEngine directly.

The multiplier affects:
  - PnL: direction * size * multiplier * (exit - entry)
  - Margin: size * price * multiplier / leverage
  - Position sizing: target_notional / (price * multiplier)
"""

from __future__ import annotations

from abc import abstractmethod

from backtest.engines.base import BaseEngine


class FuturesBaseEngine(BaseEngine):
    """BaseEngine with contract-multiplier support.

    Subclasses must implement ``get_contract_multiplier(symbol)``
    in addition to the standard market-rule methods.
    """

    @abstractmethod
    def get_contract_multiplier(self, symbol: str) -> float:
        """Contract multiplier for the instrument.

        Args:
            symbol: Futures symbol (e.g. 'IF2406.CFFEX', 'ESZ4').

        Returns:
            Points-to-currency multiplier (e.g. IF=300, ES=50).
        """

    # ── Override PnL / margin / sizing to include multiplier ──

    def _calc_pnl(
        self, symbol: str, direction: int, size: float,
        entry_price: float, exit_price: float,
    ) -> float:
        cm = self.get_contract_multiplier(symbol)
        return direction * size * cm * (exit_price - entry_price)

    def _calc_margin(
        self, symbol: str, size: float, price: float, leverage: float,
    ) -> float:
        # abs(price): BaseEngine's allow_nonpositive_prices opts an engine
        # into opening on a negative-price bar with abs()-based sizing and
        # margin; this override must keep the same invariant or collateral
        # goes negative for those bars.
        cm = self.get_contract_multiplier(symbol)
        return size * abs(price) * cm / leverage

    def _calc_raw_size(
        self, symbol: str, target_notional: float, price: float,
    ) -> float:
        # abs(price): a negative entry price must not flip size negative,
        # which the caller's `size <= 0` guard would then reject outright.
        cm = self.get_contract_multiplier(symbol)
        return target_notional / (abs(price) * cm)


    def _engine_diagnostics(self) -> dict[str, object]:
        """Report every table lookup this run priced on a generic default."""
        defaults = getattr(self, "_pricing_defaults", None)
        if not defaults:
            return {}
        return {
            "pricing_assumptions": [
                {"product": product, "field": field, "value": value}
                for (product, field), value in sorted(defaults.items())
            ]
        }
