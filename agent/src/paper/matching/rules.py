"""Three-market rule matrix for paper simulation (pt-v1.1 Step 3 / T3).

REQUIREMENTS §4 frozen semantics (values are the registered defaults; any
micro-adjustment is a delivery-note item, VD-9):

* **Fees (Decimal, ROUND_HALF_UP, quantized 2dp — never the builtin rounding
  function, never float arithmetic on money)** — cn_a: commission 0.025% min
  ¥5 + stamp tax sell-only 0.05% + transfer fee 0.001%; hk: commission 0.03%
  min HK$3 + stamp duty 0.1% per order per side quantized to WHOLE HKD
  ROUND_HALF_UP (HALF_UP vs HKEX ceil is the registered VD-9 delivery-note
  choice) + regulatory levy 0.003%; us: $0.0049/share min $0.99, SEC fee
  simplified to 0.  Effective values come from
  :func:`state_hash.effective_fee_model` (RM always injects fee_model, AM-4-3).
* **Lots** — cn_a 100 shares (reuses ``ChinaAEngine.round_size`` by import,
  VD-2); hk per-symbol board lot via ``GlobalEquityEngine._hk_board_lot``
  (lot table + fallback 100 + ``lot_assumptions`` diagnostic, DD-4); us whole
  shares (§4 lot = 1 share).  A violating qty is REJECTED ``lot_size`` — the
  paper engine never silently rounds a user-stated qty.
* **Settlement** — cn_a T+1 on SELLS only (available = total − bought_today);
  hk/us T+0 (same-day buy→sell passes).
* **AM-7 limit orders** — buy fills only when close ≤ limit, sell only when
  close ≥ limit; fill price = close; violation → ``limit_not_marketable``.
  cn_a price-limit bands (limit_up/limit_down) are checked BEFORE the limit
  order check (AM-14 order).

:data:`REJECTION_ORDER` is the AM-14 frozen decision sequence (first match
wins); the engine walks it, this module supplies the per-slot rule checks.

VD-2: engine primitives are reused BY IMPORT (``ChinaAEngine.round_size``,
``GlobalEquityEngine._hk_board_lot``); ``agent/backtest/`` is never modified.
``china_a_can_execute`` is deliberately NOT consumed: it tests bands against
the bar OPEN plus slippage (backtest fill semantics), while the paper contract
fills at the CLOSE with zero slippage (§4) — the band derivation primitive
(daily_limit via limits_cn_a) is the reused half.  Determinism: no clock,
no randomness, no I/O; every input is injected.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Mapping

# VD-2: reuse engine primitives by import; agent/backtest/ is never modified.
from backtest.engines.china_a import ChinaAEngine
from backtest.engines.global_equity import GlobalEquityEngine

from ..fees import _fee_components, decimal as money, money as quantize_money
from . import state_hash
from .execution import position_rejection, price_rejection

__all__ = [
    "CN_A_LOT_SHARES",
    "REJECTION_ORDER",
    "RULES_VERSION",
    "US_LOT_SHARES",
    "MarketRules",
    "money",
    "quantize_money",
]

#: D3 engine-fingerprint component.  Bump this string whenever fee / lot /
#: price-limit / settlement / order-status / matching semantics change, so a stored fingerprint can never
#: claim a rule set the engine no longer implements.  It is a constant only: no
#: fee, lot or matching behaviour in this module depends on it.
RULES_VERSION = "pt-rules-v7"

#: AM-14 frozen rejection decision order — first match wins (REQUIREMENTS §2
#: hard semantics 3a).  ``limit_up``/``limit_down`` share one frozen slot and
#: sit adjacent: a buy can only hit the upper band, a sell only the lower one,
#: so adjacency preserves the frozen semantics exactly.
REJECTION_ORDER: tuple[str, ...] = (
    "unknown_symbol",
    "non_trading_day",
    "suspended",
    "corporate_action_unresolved",
    "lot_size",
    "limit_up",
    "limit_down",
    "limit_not_marketable",
    "t_plus_1",  # cn_a sells only
    "insufficient_position",
    "insufficient_cash",
)

#: §4 lot rules: cn_a 100 shares/lot; us 1 share (whole-share orders).
CN_A_LOT_SHARES = 100
US_LOT_SHARES = 1

_ZERO = Decimal("0")


class MarketRules:
    """Per-market fee / lot / band / gate rules for one matching run.

    Constructed per run (cheap, side-effect free); ``hk_lot_sizes`` injects
    the board-lot table consumed by the reused ``_hk_board_lot`` mechanism
    (live per-symbol lots are a T9b concern; the fallback chain — table, then
    100, then ``lot_assumptions`` diagnostic — is mandatory either way).
    """

    def __init__(
        self,
        market: str,
        fee_model: Mapping[str, float] | None = None,
        hk_lot_sizes: Mapping[str, int] | None = None,
    ) -> None:
        if market not in state_hash.FEE_MODEL_MARKETS:
            raise ValueError(f"unknown market for paper rules: {market!r}")
        self.market = market
        #: Effective fee values (R7-3 echo source; T5 finalizes the wire field).
        self.effective_fee_model: dict[str, float] = state_hash.effective_fee_model(
            market, dict(fee_model or {})
        )
        # The snapshot protocol predates the dated fee schedules. Only the
        # public field names and the two rounding/side conventions differ.
        names = {"stamp_tax_sell": "stamp_tax"}
        if market == "hk":
            names = {"commission_rate": "hk_commission", "stamp_tax_rate": "hk_stamp_tax",
                     "regulatory_levy_rate": "hk_levy"}
        self._fm = {names.get(k, k): v for k, v in self.effective_fee_model.items()}
        #: §4 settlement row: T+1 applies to cn_a sells only.
        self.t_plus_1 = market == "cn_a"
        #: §4 price-limit row: bands exist for cn_a only (hk/us: none).
        self.has_price_limits = market == "cn_a"
        self._cn_a = ChinaAEngine({}) if market == "cn_a" else None
        self._hk = (
            GlobalEquityEngine({"hk_lot_sizes": dict(hk_lot_sizes or {})}, market="hk")
            if market == "hk"
            else None
        )

    # ── Lots (§4 手数 row) ──

    def lot_size(self, symbol: str) -> int:
        """Board lot for one symbol: cn_a 100 / hk per-symbol / us 1."""
        if self.market == "hk":
            return int(self._hk._hk_board_lot(symbol))
        return CN_A_LOT_SHARES if self.market == "cn_a" else US_LOT_SHARES

    @property
    def lot_assumptions(self) -> dict[str, int]:
        """HK symbols sized on the fallback lot (DD-4 diagnostic surface)."""
        return dict(self._hk.lot_assumptions) if self._hk is not None else {}

    def lot_violation(self, symbol: str, qty: float) -> bool:
        """Whether ``qty`` violates the market lot rule (→ ``lot_size``).

        Non-positive qty is always a violation (the frozen vocabulary has no
        dedicated code; ``lot_size`` is the closest frozen slot).  cn_a reuses
        ``ChinaAEngine.round_size`` (VD-2): a qty that does not survive the
        100-share floor is not a valid lot.
        """
        q = money(qty)
        if q <= _ZERO:
            return True
        if self.market == "cn_a":
            return money(self._cn_a.round_size(float(q), 0.0)) != q
        if self.market == "hk":
            return q % Decimal(self.lot_size(symbol)) != _ZERO
        return q != q.to_integral_value()  # us: whole shares

    # ── Fees (§4 费用默认 row; Decimal end-to-end, VD-9) ──

    def fee(self, side: str, qty: float, price: float) -> Decimal:
        """Total fee for one fill, quantized to 2dp ROUND_HALF_UP."""
        return _fee_components(self._fm, self.market, side, money(qty), money(price),
                               whole_stamp=True, sec_on_buy=True).total

    def band_rejection(
        self, side: str, close: float | Decimal, up_limit: float | None, down_limit: float | None,
        tick: Decimal,
    ) -> str | None:
        """``limit_up``/``limit_down`` at the close-fill price, else None.

        cn_a only (§4: hk/us have no bands; us circuit breakers are NOT
        simulated).  Both sides of the comparison quantize to the symbol's tick
        (heuristic bands already quantize there) so the
        verdict is exact Decimal equality-or-beyond, deterministic across
        platforms.  A ``None`` band never fabricates a rejection — mirroring
        the reused ``_blocked_by_limit`` primitive's unknown-band semantics.
        """
        if not self.has_price_limits:
            return None
        close_q = money(close).quantize(tick, rounding=ROUND_HALF_UP)
        return price_rejection(
            side, close_q,
            upper=money(up_limit).quantize(tick, rounding=ROUND_HALF_UP) if up_limit is not None else None,
            lower=money(down_limit).quantize(tick, rounding=ROUND_HALF_UP) if down_limit is not None else None,
        )

    def sell_position_rejection(
        self, side: str, qty: float, total: Decimal, bought_today: Decimal
    ) -> str | None:
        """AM-14 slots ``t_plus_1`` → ``insufficient_position``.

        Discrimination note (frozen): available = total − bought_today;
        qty > total → ``insufficient_position``; total ≥ qty > available →
        ``t_plus_1`` (cn_a sells only).  The two conditions are disjoint, so
        the frozen slot order is preserved literally: the ``t_plus_1`` test
        requires ``total >= qty`` and can never steal an
        ``insufficient_position`` case.
        """
        available = total - bought_today if self.t_plus_1 else total
        return position_rejection(side, money(qty), total, available)
