"""Opt-in dated HK engine rules for the native cross-market adapter."""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING
import logging

from backtest.engines.global_equity import GlobalEquityEngine, _hk_lot_key

logger = logging.getLogger(__name__)


class DatedHKEngine(GlobalEquityEngine):
    """Preserve existing HK charges, replacing duty with the dated rounded rate.

    Args:
        config: Existing GlobalEquityEngine configuration including caller-owned
            dated hk_lot_sizes. Missing lots use the guide's warned one-share
            fallback. No third-party lot dataset is bundled or redistributed.

    Other fees retain upstream's model; this is not a broker all-in cost quote.
    Calendar checks are supplied separately to NativeSleeve.
    """

    def __init__(self, config: dict):
        super().__init__(config, market="hk")
        if any(lot <= 0 for lot in self.hk_lot_sizes.values()):
            raise ValueError("HK board lots must be positive whole shares")

    def _hk_board_lot(self, symbol: str) -> int:
        key = _hk_lot_key(symbol)
        if key in self.hk_lot_sizes:
            return self.hk_lot_sizes[key]
        if key not in self.lot_assumptions:
            self.lot_assumptions[key] = 1
            logger.warning("Missing dated HK lot for %s; assuming one share", key)
        return 1

    def calc_commission(
        self, size: float, price: float, direction: int, is_open: bool
    ) -> float:
        """Return native commission plus bilateral duty selected by execution date."""
        if self._bar_ts is None:
            raise ValueError("Dated HK duty requires the execution timestamp")
        day = self._bar_ts.date().isoformat()
        rate = Decimal("0.0013" if "2021-08-01" <= day < "2023-11-17" else "0.001")
        notional = Decimal(str(size)) * Decimal(str(price))
        existing = super().calc_commission(size, price, direction, is_open)
        return (
            existing
            - float(notional) * self.hk_stamp_tax
            + float((notional * rate).to_integral_value(rounding=ROUND_CEILING))
        )
