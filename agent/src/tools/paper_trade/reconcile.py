"""Independent ledger reconciliation for a ``paper_trade_step`` result.

The input is the initial account state and the returned success document. This
module replays fills with Decimal arithmetic and checks fees, cash, positions,
T+1 availability and NAV identities. It deliberately does not call the matching
engine's fill mutator: reconciliation must be able to catch that code's mistakes.

Market prices are absent from the result. A flat ledger must have zero
position value; open holdings still require prices for valuation. Received-state hashes,
engine fingerprints and duplicate fills without stable order ids are explicitly
outside this ledger-only proof.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from .rules import MarketRules, money, quantize_money
from .schema import SCHEMA_VERSION_V1_5, parse_account_state

_Q4 = Decimal("0.0001")
_ZERO = Decimal("0")


@dataclass(slots=True)
class _Position:
    qty: Decimal
    avg_cost: Decimal


@dataclass(frozen=True, slots=True)
class _Fill:
    date: str
    symbol: str
    side: str
    qty: Decimal
    price: Decimal
    fee: Decimal
    order_id: str | None


@dataclass(frozen=True, slots=True)
class _Nav:
    date: str
    nav: Decimal
    cash: Decimal
    position_value: Decimal


@dataclass(frozen=True, slots=True)
class _Balance:
    cash: Decimal
    flat: bool

    @classmethod
    def from_ledger(cls, cash: Decimal, positions: dict[str, _Position]) -> _Balance:
        return cls(cash, all(position.qty == 0 for position in positions.values()))


def _number(value: Any, path: str, *, minimum: Decimal | None = None) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{path} must be a JSON number")
    try:
        number = money(value)
    except ArithmeticError as exc:
        raise ValueError(f"{path} must be finite") from exc
    if not number.is_finite():
        raise ValueError(f"{path} must be finite")
    if minimum is not None and number < minimum:
        raise ValueError(f"{path} must be at least {minimum}")
    return number


def _text(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{path} must be a non-empty string")
    return value


def _fills(raw: Any, *, per_order: bool) -> list[_Fill]:
    if not isinstance(raw, list):
        raise ValueError("result.fills must be an array")
    rows = []
    for index, item in enumerate(raw):
        path = f"result.fills[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{path} must be an object")
        side = _text(item.get("side"), f"{path}.side")
        if side not in ("buy", "sell"):
            raise ValueError(f"{path}.side must be buy or sell")
        rows.append(
            _Fill(
                date=_text(item.get("trade_date"), f"{path}.trade_date"),
                symbol=_text(item.get("symbol"), f"{path}.symbol"),
                side=side,
                qty=_number(
                    item.get("qty"), f"{path}.qty", minimum=Decimal("0.00000001")
                ),
                price=_number(
                    item.get("price"), f"{path}.price", minimum=Decimal("0.00000001")
                ),
                fee=_number(item.get("fee"), f"{path}.fee", minimum=_ZERO),
                order_id=(
                    _text(item.get("order_id"), f"{path}.order_id")
                    if per_order
                    else None
                ),
            )
        )
    return rows


def _nav_rows(raw: Any) -> list[_Nav]:
    if not isinstance(raw, list):
        raise ValueError("result.nav_series must be an array")
    rows = []
    for index, item in enumerate(raw):
        path = f"result.nav_series[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{path} must be an object")
        rows.append(
            _Nav(
                date=_text(item.get("date"), f"{path}.date"),
                nav=_number(item.get("nav"), f"{path}.nav"),
                cash=_number(item.get("cash"), f"{path}.cash"),
                position_value=_number(
                    item.get("position_value"), f"{path}.position_value"
                ),
            )
        )
    return rows


def _merge_position(
    positions: dict[str, _Position], symbol: str, qty: Decimal, avg_cost: Decimal
) -> None:
    existing = positions.get(symbol)
    if existing is None:
        positions[symbol] = _Position(
            qty, avg_cost.quantize(_Q4, rounding=ROUND_HALF_UP)
        )
        return
    new_qty = existing.qty + qty
    basis = (
        (existing.qty * existing.avg_cost + qty * avg_cost) / new_qty
        if new_qty
        else avg_cost
    )
    positions[symbol] = _Position(new_qty, basis.quantize(_Q4, rounding=ROUND_HALF_UP))


def _issue(
    issues: list[dict[str, Any]], code: str, path: str, expected: Any, actual: Any
) -> None:
    issues.append({"code": code, "path": path, "expected": expected, "actual": actual})


def _balance_at(
    balances: dict[str, _Balance], fill_days: list[str], date: str, initial: _Balance
) -> _Balance:
    """Carry forward the last complete fill-day balance, including its holdings status."""
    stop = bisect_right(fill_days, date)
    return balances[fill_days[stop - 1]] if stop else initial


def _check_commission_orders(
    states: Any, fills: list[_Fill], issues: list[dict[str, Any]]
) -> None:
    """Check that the execution groups used for fees match the order ledger."""
    if not isinstance(states, list):
        raise ValueError(
            "result.order_states must be an array for per_order commission"
        )
    declared: dict[str, tuple[int, str, Decimal]] = {}
    executed: dict[str, Decimal] = {}
    symbols: dict[str, str] = {}
    for index, state in enumerate(states):
        path = f"result.order_states[{index}]"
        if not isinstance(state, dict):
            raise ValueError(f"{path} must be an object")
        order_id = _text(state.get("order_id"), f"{path}.order_id")
        if order_id in declared:
            raise ValueError(f"duplicate order_id in {path}")
        side = _text(state.get("side"), f"{path}.side")
        filled = _number(state.get("filled"), f"{path}.filled", minimum=_ZERO)
        declared[order_id] = (index, side, filled)
    for index, fill in enumerate(fills):
        if (
            fill.order_id is None
            or fill.order_id not in declared
            or declared[fill.order_id][1] != fill.side
        ):
            raise ValueError(
                f"fills[{index}].order_id does not match an order with the same side"
            )
        if symbols.setdefault(fill.order_id, fill.symbol) != fill.symbol:
            raise ValueError(f"fills[{index}].order_id covers more than one symbol")
        executed[fill.order_id] = executed.get(fill.order_id, _ZERO) + fill.qty
    for order_id, (index, _, filled) in declared.items():
        quantity = executed.get(order_id, _ZERO)
        if quantity != filled:
            _issue(
                issues,
                "order_fill_qty_mismatch",
                f"order_states[{index}].filled",
                float(quantity),
                float(filled),
            )


def reconcile_document(account_state: Any, result: Any) -> dict[str, Any]:
    """Return a JSON-ready reconciliation report or raise for malformed input."""
    if (
        not isinstance(result, dict)
        or result.get("tool") != "paper_trade_step"
        or result.get("status") not in (None, "ok")
    ):
        raise ValueError("result must be a successful paper_trade_step document")
    market = _text(result.get("market"), "result.market")
    per_order = result.get("schema_version") == SCHEMA_VERSION_V1_5
    if per_order and (
        market != "cn_a" or result.get("commission_basis") != "per_order"
    ):
        raise ValueError(
            "pt-v1.5 requires market='cn_a' and commission_basis='per_order'"
        )
    if not per_order and "commission_basis" in result:
        raise ValueError("the commission_basis result field requires pt-v1.5")
    fee_model = result.get("effective_fee_model")
    if not isinstance(fee_model, dict):
        raise ValueError("result.effective_fee_model must be an object")
    for key, value in fee_model.items():
        _text(key, "result.effective_fee_model key")
        _number(
            value,
            f"result.effective_fee_model.{key}",
            minimum=_ZERO if per_order else None,
        )
    rules = MarketRules(market, fee_model)
    if per_order and (missing := rules.effective_fee_model.keys() - fee_model.keys()):
        raise ValueError(f"result.effective_fee_model is missing {sorted(missing)}")
    initial = parse_account_state(account_state)
    actual_end = parse_account_state(result.get("end_state"), "result.end_state")
    fills = _fills(result.get("fills"), per_order=per_order)
    nav_rows = _nav_rows(result.get("nav_series"))

    initial_cash = quantize_money(money(initial.cash))
    cash = initial_cash
    positions: dict[str, _Position] = {}
    for position in initial.positions:
        _merge_position(
            positions, position.symbol, money(position.qty), money(position.avg_cost)
        )
    bought_today: dict[str, Decimal] = {}
    initial_balance = _Balance.from_ledger(initial_cash, positions)
    balances_by_date: dict[str, _Balance] = {}
    issues: list[dict[str, Any]] = []
    order_notionals: dict[str, Decimal] = {}
    if per_order:
        _check_commission_orders(result.get("order_states"), fills, issues)
    current_date: str | None = None

    for index, fill in enumerate(fills):
        path = f"fills[{index}]"
        if current_date != fill.date:
            if current_date is not None:
                balances_by_date[current_date] = _Balance.from_ledger(cash, positions)
                if fill.date < current_date:
                    _issue(
                        issues,
                        "fill_order",
                        path,
                        f"dates after {current_date}",
                        fill.date,
                    )
            current_date = fill.date
            bought_today = {}
        previous = None
        if fill.order_id is not None:
            previous = order_notionals.get(fill.order_id, _ZERO)
            order_notionals[fill.order_id] = previous + fill.qty * fill.price
        expected_fee = rules.fee(
            fill.side, fill.qty, fill.price, prior_order_notional=previous
        )
        if fill.fee != expected_fee:
            _issue(
                issues,
                "fee_mismatch",
                f"{path}.fee",
                float(expected_fee),
                float(fill.fee),
            )
        notional = quantize_money(fill.qty * fill.price)
        total = positions[fill.symbol].qty if fill.symbol in positions else _ZERO
        bought = bought_today.get(fill.symbol, _ZERO)
        violation = rules.sell_position_rejection(fill.side, fill.qty, total, bought)
        if violation == "t_plus_1":
            _issue(
                issues,
                "t_plus_1_violation",
                f"{path}.qty",
                float(total - bought),
                float(fill.qty),
            )
        elif violation == "insufficient_position":
            _issue(
                issues,
                "insufficient_position",
                f"{path}.qty",
                float(total),
                float(fill.qty),
            )

        if fill.side == "buy":
            cash = quantize_money(cash - notional - fill.fee)
            existing = positions.get(fill.symbol)
            if existing is None or existing.qty == 0:
                basis = fill.price
            else:
                basis = (existing.qty * existing.avg_cost + fill.qty * fill.price) / (
                    existing.qty + fill.qty
                )
            positions[fill.symbol] = _Position(
                (
                    fill.qty
                    if existing is None or existing.qty == 0
                    else existing.qty + fill.qty
                ),
                basis.quantize(_Q4, rounding=ROUND_HALF_UP),
            )
            bought_today[fill.symbol] = bought + fill.qty
        else:
            cash = quantize_money(cash + notional - fill.fee)
            existing = positions.get(fill.symbol, _Position(_ZERO, _ZERO))
            positions[fill.symbol] = _Position(
                existing.qty - fill.qty, existing.avg_cost
            )
        if cash < 0:
            _issue(issues, "negative_cash", path, ">= 0", float(cash))
    if current_date is not None:
        balances_by_date[current_date] = _Balance.from_ledger(cash, positions)

    _issue_end_state(issues, actual_end, cash, positions)
    _issue_nav(issues, nav_rows, balances_by_date, initial_balance)
    expected_positions = [
        {
            "symbol": symbol,
            "qty": float(position.qty),
            "avg_cost": float(position.avg_cost),
        }
        for symbol, position in sorted(positions.items())
        if position.qty != 0
    ]
    return {
        "status": "ok",
        "tool": "paper_trade_reconcile",
        "reconciled": not issues,
        "summary": {
            "fills_checked": len(fills),
            "nav_rows_checked": len(nav_rows),
            "issue_count": len(issues),
        },
        "expected_end_state": {"cash": float(cash), "positions": expected_positions},
        "issues": issues,
        "not_verified": [
            "Market prices behind nav_series[].position_value are absent and were not recomputed.",
            "received_state_hash and engine_fingerprint are outside ledger reconciliation.",
            (
                "Individual executions have no unique fill IDs."
                if per_order
                else "Duplicate fills cannot be detected without stable order ids in the result."
            ),
        ],
    }


def _issue_end_state(
    issues: list[dict[str, Any]],
    actual_end: Any,
    cash: Decimal,
    positions: dict[str, _Position],
) -> None:
    if money(actual_end.cash) != cash:
        _issue(
            issues, "end_cash_mismatch", "end_state.cash", float(cash), actual_end.cash
        )
    actual_positions: dict[str, Any] = {}
    for position in actual_end.positions:
        if position.symbol in actual_positions:
            _issue(
                issues,
                "duplicate_end_position",
                f"end_state.positions[{position.symbol}]",
                "one row",
                "duplicate",
            )
        else:
            actual_positions[position.symbol] = position
        if position.qty == 0:
            _issue(
                issues,
                "zero_end_position",
                f"end_state.positions[{position.symbol}].qty",
                "nonzero or omitted",
                0,
            )
    for symbol, expected in sorted(positions.items()):
        actual = actual_positions.get(symbol)
        path = f"end_state.positions[{symbol}]"
        if expected.qty == 0:
            if actual is not None and actual.qty != 0:
                _issue(
                    issues,
                    "position_qty_mismatch",
                    f"{path}.qty",
                    0.0,
                    actual.qty,
                )
            continue
        if actual is None:
            _issue(issues, "missing_end_position", path, float(expected.qty), None)
            continue
        if money(actual.qty) != expected.qty:
            _issue(
                issues,
                "position_qty_mismatch",
                f"{path}.qty",
                float(expected.qty),
                actual.qty,
            )
        if money(actual.avg_cost) != expected.avg_cost:
            _issue(
                issues,
                "position_avg_cost_mismatch",
                f"{path}.avg_cost",
                float(expected.avg_cost),
                actual.avg_cost,
            )
    for symbol, actual in sorted(actual_positions.items()):
        if symbol not in positions and actual.qty != 0:
            _issue(
                issues,
                "unexpected_end_position",
                f"end_state.positions[{symbol}]",
                None,
                actual.qty,
            )


def _issue_nav(
    issues: list[dict[str, Any]],
    rows: list[_Nav],
    balances_by_date: dict[str, _Balance],
    initial: _Balance,
) -> None:
    fill_days = sorted(balances_by_date)
    seen: set[str] = set()
    previous_date: str | None = None
    for index, row in enumerate(rows):
        path = f"nav_series[{index}]"
        if row.date in seen:
            _issue(issues, "duplicate_nav_date", f"{path}.date", "unique", row.date)
        if previous_date is not None and row.date < previous_date:
            _issue(issues, "nav_order", f"{path}.date", f">= {previous_date}", row.date)
        seen.add(row.date)
        previous_date = row.date
        balance = _balance_at(balances_by_date, fill_days, row.date, initial)
        if row.cash != balance.cash:
            _issue(
                issues,
                "nav_cash_mismatch",
                f"{path}.cash",
                float(balance.cash),
                float(row.cash),
            )
        expected_nav = quantize_money(row.cash + row.position_value)
        if row.nav != expected_nav:
            _issue(
                issues,
                "nav_identity_mismatch",
                f"{path}.nav",
                float(expected_nav),
                float(row.nav),
            )
        if row.position_value < 0:
            _issue(
                issues,
                "negative_position_value",
                f"{path}.position_value",
                ">= 0",
                float(row.position_value),
            )
        elif balance.flat and row.position_value != 0:
            _issue(
                issues,
                "flat_position_value_mismatch",
                f"{path}.position_value",
                0,
                float(row.position_value),
            )
