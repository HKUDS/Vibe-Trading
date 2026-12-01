"""Regressions for the #2223 maintainer review findings on the pt-v2.0 foundation.

Each section pins one reviewed defect at its public seam: required keys and wire
shapes (A1), planning-snapshot identity (A2), per-currency conversion residuals
(A3), the shared average-cost scale (A4), opaque rules_versions (A5) and
zero-quantity mark lookup (A6).
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from src.tools.paper_trade.portfolio.data import (
    BucketMarketData,
    DataSnapshot,
    PriceBar,
    PriorMark,
    prepare_portfolio_data,
)
from src.tools.paper_trade.portfolio.fx import FxConversionPlan, FxRateBook, plan_conversions
from src.tools.paper_trade.portfolio.hash import (
    PortfolioHashInput,
    execution_canonical_bytes,
    execution_data_fingerprint,
    plan_canonical_bytes,
)
from src.tools.paper_trade.portfolio.ledger import (
    BucketLedger,
    LedgerPosition,
    PortfolioLedger,
    PositionMovement,
    apply_conversions,
    value_ledger,
)
from src.tools.paper_trade.portfolio.models import (
    FeeModel,
    FxConversion,
    FxSnapshot,
    MarketSession,
    PortfolioBucket,
    PortfolioOrder,
    PortfolioPosition,
    PortfolioRequest,
    PortfolioState,
)
from src.tools.paper_trade.portfolio.numeric import parse_effective_fee_model
from src.tools.paper_trade.portfolio.schema import (
    CONTRACT_PATH,
    PortfolioRequestError,
    parse_portfolio_request,
)
from src.tools.paper_trade.portfolio.sessions import PortfolioSessionError, resolve_portfolio_sessions
from tests.paper_trade_portfolio_fixture import valid_portfolio_payload

MIRROR_CONTRACT_PATH = (
    Path(__file__).resolve().parents[2] / "schema" / "tool_contracts" / "paper_trade_step-v2.0.json"
)
AS_OF = datetime(2026, 1, 5, 18, tzinfo=timezone.utc)
VALUATION = datetime(2026, 1, 5, 19, tzinfo=timezone.utc)
DAY = date(2026, 1, 5)


def _assert_invalid(
    payload: dict,
    *,
    reason: str,
    path: str,
    bucket_id: str | None = None,
) -> None:
    with pytest.raises(PortfolioRequestError) as caught:
        parse_portfolio_request(payload)
    error = caught.value
    assert error.code == "INVALID_REQUEST"
    assert (error.reason, error.path, error.bucket_id) == (reason, path, bucket_id)


def _assert_both_contracts_reject(payload: dict, *, path: tuple[str | int, ...], needle: str) -> None:
    for contract_path in (CONTRACT_PATH, MIRROR_CONTRACT_PATH):
        document = json.loads(contract_path.read_text(encoding="utf-8"))
        validator = Draft202012Validator(document["schemas"]["request"], format_checker=FormatChecker())
        errors = [error for error in validator.iter_errors(payload) if tuple(error.absolute_path) == path]
        assert errors and any(needle in error.message for error in errors), (contract_path, errors)


# ── A1: required request keys and wire shapes ──


@pytest.mark.parametrize("field", ["interval", "fill_model"])
def test_deleted_execution_key_is_required_at_runtime_and_json_schema(field: str) -> None:
    # Given the valid fixture with one required execution key deleted entirely.
    payload = valid_portfolio_payload()
    del payload[field]

    # When / Then the runtime parser rejects the omission with a stable reason.
    _assert_invalid(payload, reason=f"missing_{field}", path=field)

    # And both independently reachable request contracts require the same key.
    for contract_path in (CONTRACT_PATH, MIRROR_CONTRACT_PATH):
        document = json.loads(contract_path.read_text(encoding="utf-8"))
        validator = Draft202012Validator(document["schemas"]["request"], format_checker=FormatChecker())
        errors = list(validator.iter_errors(payload))
        assert any(
            error.validator == "required"
            and field in error.validator_value
            and tuple(error.absolute_path) == ()
            for error in errors
        ), (contract_path, errors)


def test_internal_fx_currency_keys_are_rejected_at_the_wire_boundary() -> None:
    # Given an FX snapshot spelled with the internal constructor field names.
    payload = valid_portfolio_payload()
    snapshot = payload["fx_snapshots"][0]
    payload["fx_snapshots"][0] = {
        "rate_id": snapshot["rate_id"],
        "from_currency": snapshot["from"],
        "to_currency": snapshot["to"],
        "rate": snapshot["rate"],
        "as_of": snapshot["as_of"],
        "source": snapshot["source"],
    }

    # When / Then the parser rejects the internal key before model construction.
    _assert_invalid(payload, reason="invalid_field", path="fx_snapshots[0].from_currency")

    # And both contracts reject the same row: the wire names from/to are required.
    _assert_both_contracts_reject(payload, path=("fx_snapshots", 0), needle="from_currency")


def test_fee_parameter_array_form_is_rejected_at_the_wire_boundary() -> None:
    # Given the internal {name, value} parameter array on the wire fee object.
    payload = valid_portfolio_payload()
    payload["portfolio_state"]["buckets"][1]["fee_model"]["parameters"] = [
        {"name": "commission_rate", "value": "0.0003"}
    ]

    # When / Then the parser rejects the array form at the exact parameter path.
    _assert_invalid(
        payload, reason="invalid_field", path="portfolio_state.buckets[1].fee_model.parameters"
    )

    # And both contracts require the public parameter object instead.
    _assert_both_contracts_reject(
        payload, path=("portfolio_state", "buckets", 1, "fee_model", "parameters"), needle="object"
    )


@pytest.mark.parametrize(
    ("case", "path", "schema_path", "needle"),
    [
        (
            "fee_model",
            "portfolio_state.buckets[1].fee_model",
            ("portfolio_state", "buckets", 1, "fee_model"),
            "object",
        ),
        (
            "fee_currency",
            "portfolio_state.buckets[1].fee_model.currency",
            ("portfolio_state", "buckets", 1, "fee_model", "currency"),
            "string",
        ),
        ("order_limit", "orders[0].limit", ("orders", 0, "limit"), "string"),
        ("benchmark", "benchmark", ("benchmark",), "object"),
        ("benchmark_rate_id", "benchmark.start.rate_id", ("benchmark", "start", "rate_id"), "string"),
    ],
)
def test_explicit_null_is_rejected_where_the_contract_forbids_it(
    case: str, path: str, schema_path: tuple[str | int, ...], needle: str
) -> None:
    # Given an explicit null in an optional slot the wire contract types strictly.
    payload = valid_portfolio_payload()
    match case:
        case "fee_model":
            payload["portfolio_state"]["buckets"][1]["fee_model"] = None
        case "fee_currency":
            payload["portfolio_state"]["buckets"][1]["fee_model"]["currency"] = None
        case "order_limit":
            payload["orders"][0]["limit"] = None
        case "benchmark":
            payload["benchmark"] = None
        case "benchmark_rate_id":
            payload["benchmark"]["start"]["rate_id"] = None

    # When / Then the parser rejects the null at the exact field path.
    _assert_invalid(payload, reason="invalid_field", path=path)

    # And both packaged contracts reject the same null.
    _assert_both_contracts_reject(payload, path=schema_path, needle=needle)


def test_native_constructor_forms_remain_accepted_for_internal_callers() -> None:
    # Given internal callers using native field names, tuple fees and None defaults.
    snapshot = FxSnapshot(
        rate_id="cny-usd", from_currency="CNY", to_currency="USD",
        rate="0.14", as_of=AS_OF, source="internal-fx",
    )
    fee_model = FeeModel(currency="HKD", parameters=[{"name": "commission_rate", "value": "0.0003"}])
    bucket = PortfolioBucket(
        bucket_id="hk", market="hk", currency="HKD", cash="100.00", positions=(), fee_model=fee_model
    )
    order = PortfolioOrder(
        order_id="hk-1", bucket_id="hk", symbol="0700.HK", currency="HKD", side="buy", qty=100, limit=None
    )

    # When the typed request is constructed without the JSON wire boundary.
    request = PortfolioRequest(
        tool="paper_trade_step", schema_version="pt-v2.0", mode="portfolio",
        account_id="native", base_currency="USD", trade_date=DAY,
        planning_at=AS_OF, valuation_at=VALUATION,
        portfolio_state=PortfolioState(buckets=(bucket,)),
        sessions=(MarketSession(market="hk", status="open", source="internal", as_of=AS_OF),),
        fx_snapshots=(snapshot,), orders=(order,), benchmark=None,
    )

    # Then every native form survives unchanged.
    assert request.fx_snapshots[0].from_currency == "CNY"
    assert request.portfolio_state.buckets[0].fee_model.parameters[0].value == "0.0003"
    assert request.orders[0].limit is None
    assert request.benchmark is None


# ── A2: future-dated planning snapshots ──


def _us_session_request() -> PortfolioRequest:
    return PortfolioRequest(
        tool="paper_trade_step", schema_version="pt-v2.0", mode="portfolio",
        account_id="review-regressions", base_currency="USD", trade_date=DAY,
        planning_at=AS_OF, valuation_at=VALUATION,
        portfolio_state=PortfolioState(buckets=(
            PortfolioBucket(bucket_id="us", market="us", currency="USD", cash="1000.00", positions=()),
        )),
        sessions=(MarketSession(market="us", status="open", source="caller-calendar", as_of=AS_OF),),
        orders=(
            PortfolioOrder(order_id="us-1", bucket_id="us", symbol="AAPL.US", currency="USD", side="buy", qty=1),
        ),
    )


def _us_market_data(planning_date: date) -> BucketMarketData:
    bars = (PriceBar(symbol="AAPL.US", close="200.00"),)
    return BucketMarketData(
        bucket_id="us", market="us", price_date=DAY,
        planning=DataSnapshot(price_date=planning_date, source="planning", as_of=AS_OF, bars=bars),
        execution=DataSnapshot(price_date=DAY, source="execution", as_of=AS_OF, bars=bars),
        valuation=DataSnapshot(price_date=DAY, source="valuation", as_of=AS_OF, bars=bars),
    )


def test_future_dated_planning_snapshot_is_rejected_before_preparation() -> None:
    # Given a planning snapshot dated one day after the requested session.
    request = _us_session_request()
    sessions = resolve_portfolio_sessions(request, price_dates={"us": DAY})

    # When / Then preparation refuses the future-dated planning identity.
    with pytest.raises(PortfolioSessionError) as caught:
        prepare_portfolio_data(sessions, (_us_market_data(DAY + timedelta(days=1)),))
    error = caught.value
    assert error.code == "PAPER_DATA_NOT_READY"
    assert error.reason == "session_data_disagreement"
    assert error.path == "market_data.us.planning.price_date"
    assert error.bucket_id == "us"


@pytest.mark.parametrize("planning_date", [DAY - timedelta(days=1), DAY])
def test_planning_snapshot_at_or_before_the_session_keeps_current_behavior(planning_date: date) -> None:
    # Given planning data dated at or before the requested session.
    request = _us_session_request()
    sessions = resolve_portfolio_sessions(request, price_dates={"us": DAY})

    # When the descriptors are prepared.
    prepared = prepare_portfolio_data(sessions, (_us_market_data(planning_date),))

    # Then the planning snapshot passes through unchanged.
    assert prepared.buckets[0].planning.price_date == planning_date


# ── A3: FX residuals stay per currency ──


def _two_conversion_request() -> PortfolioRequest:
    return PortfolioRequest(
        tool="paper_trade_step", schema_version="pt-v2.0", mode="portfolio",
        account_id="residuals", base_currency="USD", trade_date=DAY,
        planning_at=AS_OF, valuation_at=VALUATION,
        portfolio_state=PortfolioState(buckets=(
            PortfolioBucket(bucket_id="cn", market="cn_a", currency="CNY", cash="10000.00", positions=()),
            PortfolioBucket(bucket_id="hk", market="hk", currency="HKD", cash="5000.00", positions=()),
            PortfolioBucket(bucket_id="us", market="us", currency="USD", cash="0.00", positions=()),
        )),
        sessions=(
            MarketSession(market="cn_a", status="open", source="fixture", as_of=AS_OF),
            MarketSession(market="hk", status="open", source="fixture", as_of=AS_OF),
            MarketSession(market="us", status="open", source="fixture", as_of=AS_OF),
        ),
        fx_snapshots=(
            FxSnapshot(
                rate_id="cny-hkd", from_currency="CNY", to_currency="HKD",
                rate="1.128333", as_of=AS_OF, source="fixture.fx",
            ),
            FxSnapshot(
                rate_id="hkd-usd", from_currency="HKD", to_currency="USD",
                rate="0.128399", as_of=AS_OF, source="fixture.fx",
            ),
        ),
        fx_conversions=(
            FxConversion(rate_id="cny-hkd", from_bucket_id="cn", to_bucket_id="hk", amount="5000.00"),
            FxConversion(rate_id="hkd-usd", from_bucket_id="hk", to_bucket_id="us", amount="5000.00"),
        ),
    )


def test_fx_residuals_stay_per_currency_and_cannot_cancel_across_currencies() -> None:
    # Given two conversions with equal-and-opposite residuals in different
    # target currencies: +0.005 HKD and -0.005 USD. A scalar sum hides both.
    request = _two_conversion_request()

    # When the verified plan is replayed against opening cash.
    replay = apply_conversions(
        PortfolioLedger.from_state(request.portfolio_state), plan_conversions(request)
    )

    # Then each target currency keeps its own exact residual.
    assert replay.residuals_by_currency == {"HKD": Decimal("0.005"), "USD": Decimal("-0.005")}
    assert replay.events[0].residual == Decimal("0.005")
    assert replay.events[1].residual == Decimal("-0.005")

    # And the unitless cross-currency total is gone, not merely supplemented.
    assert not hasattr(replay, "total_residual")


def test_same_currency_residuals_accumulate_and_empty_plans_carry_none() -> None:
    # Given two same-pair conversions, each leaving +0.005 HKD.
    request = _two_conversion_request().model_copy(
        update={
            "fx_conversions": (
                FxConversion(rate_id="cny-hkd", from_bucket_id="cn", to_bucket_id="hk", amount="5000.00"),
                FxConversion(rate_id="cny-hkd", from_bucket_id="cn", to_bucket_id="hk", amount="5000.00"),
            )
        }
    )
    ledger = PortfolioLedger.from_state(request.portfolio_state)

    # When both conversions are replayed.
    replay = apply_conversions(ledger, plan_conversions(request))

    # Then the HKD residuals accumulate exactly instead of overwriting.
    assert replay.residuals_by_currency == {"HKD": Decimal("0.01")}

    # And a conversion-free plan carries no residual entries.
    empty = apply_conversions(ledger, FxConversionPlan())
    assert empty.residuals_by_currency == {}


# ── A4: one shared average-cost scale ──


def _avg_cost_request(avg_cost: str) -> PortfolioRequest:
    return _us_session_request().model_copy(
        update={
            "portfolio_state": PortfolioState(buckets=(
                PortfolioBucket(
                    bucket_id="us", market="us", currency="USD", cash="1000.00",
                    positions=(
                        PortfolioPosition(symbol="AAPL.US", qty=5, avg_cost=avg_cost, currency="USD"),
                    ),
                ),
            ))
        }
    )


def _avg_cost_material(avg_cost: str) -> PortfolioHashInput:
    request = _avg_cost_request(avg_cost)
    sessions = resolve_portfolio_sessions(request, price_dates={"us": DAY})
    data = prepare_portfolio_data(sessions, (_us_market_data(DAY - timedelta(days=1)),))
    return PortfolioHashInput(
        request=request,
        effective_fee_models=tuple(
            parse_effective_fee_model(bucket) for bucket in request.portfolio_state.buckets
        ),
        sessions=sessions, data=data, planner_version="pt-planner-v1",
        rules_versions={"us": "pt-rules-v5"},
    )


def test_six_decimal_average_cost_survives_ledger_parsing_and_hashing_identically() -> None:
    # Given an opening average cost with six fractional digits.
    request = _avg_cost_request("10.123456")

    # When the opening ledger parses it and the plan layer canonicalizes it.
    ledger = PortfolioLedger.from_state(request.portfolio_state)
    plan_bytes = plan_canonical_bytes(_avg_cost_material("10.123456"))

    # Then both seams keep the exact six-decimal value, with no money rounding.
    assert ledger.bucket("us").positions[0].avg_cost == Decimal("10.123456")
    assert b'"avg_cost":"10.123456"' in plan_bytes


def test_zero_average_cost_is_rejected_identically_in_ledger_and_hash() -> None:
    # Given a zero average cost, outside the shared positive price-derived domain.
    request = _avg_cost_request("0.00")

    # When / Then the opening ledger rejects it at the exact position path.
    with pytest.raises(PortfolioRequestError) as ledger_error:
        PortfolioLedger.from_state(request.portfolio_state)
    assert ledger_error.value.reason == "decimal_out_of_range"
    assert ledger_error.value.path == "portfolio_state.buckets[0].positions[0].avg_cost"

    # And hash canonicalization rejects the same value with the same reason.
    with pytest.raises(PortfolioRequestError) as hash_error:
        plan_canonical_bytes(_avg_cost_material("0.00"))
    assert hash_error.value.reason == "decimal_out_of_range"


def test_position_movements_use_the_shared_average_cost_scale() -> None:
    # Given an empty USD bucket and movements carrying six-decimal costs.
    ledger = PortfolioLedger.from_state(PortfolioState(buckets=(
        PortfolioBucket(bucket_id="us", market="us", currency="USD", cash="1000.00", positions=()),
    )))

    # When a new position and then an existing position are updated.
    opened = ledger.apply((PositionMovement("us", "MSFT.US", 2, "10.123456"),))
    updated = opened.apply((PositionMovement("us", "MSFT.US", 1, "10.123457"),))

    # Then both movement branches keep the exact six-decimal cost.
    assert opened.bucket("us").positions[0].avg_cost == Decimal("10.123456")
    assert updated.bucket("us").positions[0].avg_cost == Decimal("10.123457")

    # And a zero cost is refused on the movement path as on the opening path.
    with pytest.raises(PortfolioRequestError) as caught:
        ledger.apply((PositionMovement("us", "MSFT.US", 2, Decimal("0.00")),))
    assert caught.value.reason == "decimal_out_of_range"


def test_direct_position_validation_uses_the_shared_scale() -> None:
    # Given native LedgerPosition rows constructed without the wire parser.
    position = LedgerPosition(
        symbol="AAPL.US", qty=5, avg_cost=Decimal("10.123456"), market="us", currency="USD"
    )

    # When the bucket ledger validates them directly.
    ledger = BucketLedger("us", "us", "USD", Decimal("1000.00"), (position,))

    # Then the six-decimal cost survives and a zero cost is refused.
    assert ledger.positions[0].avg_cost == Decimal("10.123456")
    with pytest.raises(PortfolioRequestError) as caught:
        BucketLedger("us", "us", "USD", Decimal("1000.00"), (
            LedgerPosition(symbol="AAPL.US", qty=5, avg_cost=Decimal("0.00"), market="us", currency="USD"),
        ))
    assert caught.value.reason == "decimal_out_of_range"


# ── A5: rules_versions stays opaque ──


@pytest.mark.parametrize("bucket_id", ["cash", "avg_cost", "rate", "weight"])
def test_money_named_bucket_ids_in_rules_versions_fingerprint_successfully(bucket_id: str) -> None:
    # Given a caller-defined bucket id that collides with a numeric field name.
    material = replace(_avg_cost_material("200.00"), rules_versions={bucket_id: "pt-rules-v5"})

    # When the execution layer is fingerprinted.
    fingerprint = execution_data_fingerprint(material)

    # Then the version token stays opaque and the canonical bytes keep it verbatim.
    assert len(fingerprint) == 64
    expected = f'"rules_versions":{{"{bucket_id}":"pt-rules-v5"}}'.encode()
    assert expected in execution_canonical_bytes(material)


def test_rules_versions_still_change_the_execution_fingerprint() -> None:
    # Given two version maps differing only in one opaque version token.
    material = replace(_avg_cost_material("200.00"), rules_versions={"cash": "pt-rules-v5"})
    changed = replace(material, rules_versions={"cash": "pt-rules-v6"})

    # When / Then opacity does not drop the map from the fingerprint material.
    assert execution_data_fingerprint(material) != execution_data_fingerprint(changed)


# ── A6: zero-quantity positions need no marks ──


def _closed_hk_request(positions: tuple[PortfolioPosition, ...]) -> PortfolioRequest:
    return PortfolioRequest(
        tool="paper_trade_step", schema_version="pt-v2.0", mode="portfolio",
        account_id="zero-qty", base_currency="USD", trade_date=DAY,
        planning_at=AS_OF, valuation_at=VALUATION,
        portfolio_state=PortfolioState(buckets=(
            PortfolioBucket(bucket_id="hk", market="hk", currency="HKD", cash="1000.00", positions=positions),
        )),
        sessions=(MarketSession(market="hk", status="closed", source="caller-calendar", as_of=AS_OF),),
        orders=(),
    )


def _closed_hk_data() -> BucketMarketData:
    return BucketMarketData(
        bucket_id="hk", market="hk", price_date=DAY,
        planning=DataSnapshot(price_date=DAY - timedelta(days=1), source="hk-prior", as_of=AS_OF),
        execution=DataSnapshot(price_date=DAY, source="hk-target", as_of=AS_OF),
        valuation=DataSnapshot(price_date=DAY, source="hk-value", as_of=AS_OF),
    )


def test_closed_market_preparation_ignores_zero_quantity_holdings() -> None:
    # Given a closed HK bucket whose only holding row has zero quantity.
    request = _closed_hk_request(
        (PortfolioPosition(symbol="0700.HK", qty=0, avg_cost="300.00", currency="HKD"),)
    )

    # When sessions resolve and preparation runs without any prior mark.
    sessions = resolve_portfolio_sessions(request, price_dates={"hk": DAY})
    prepared = prepare_portfolio_data(sessions, (_closed_hk_data(),))

    # Then the zero-quantity row is not a holding and needs no valuation mark.
    assert sessions.buckets[0].position_symbols == ()
    assert sessions.buckets[0].has_holdings is False
    assert prepared.closed[0].valuation.kind == "prior_marks"
    assert prepared.closed[0].valuation.marks == ()


def test_closed_market_preparation_still_requires_marks_for_positive_holdings() -> None:
    # Given a closed HK bucket with one zero-quantity and one positive row.
    request = _closed_hk_request((
        PortfolioPosition(symbol="0700.HK", qty=0, avg_cost="300.00", currency="HKD"),
        PortfolioPosition(symbol="0005.HK", qty=100, avg_cost="100.00", currency="HKD"),
    ))
    sessions = resolve_portfolio_sessions(request, price_dates={"hk": DAY})

    # Then only the positive row is a holding.
    assert sessions.buckets[0].position_symbols == ("0005.HK",)

    # And its missing mark is still reported at its own path.
    with pytest.raises(PortfolioSessionError) as caught:
        prepare_portfolio_data(sessions, (_closed_hk_data(),))
    assert caught.value.reason == "missing_prior_mark"
    assert caught.value.path == "market_data.hk.prior_marks.0005.HK"

    # And supplying that one mark prepares the bucket without the zero row.
    data = replace(_closed_hk_data(), prior_marks=(
        PriorMark(
            symbol="0005.HK", price_date=DAY - timedelta(days=1),
            close="100.00", source="prior-close", as_of=AS_OF,
        ),
    ))
    prepared = prepare_portfolio_data(sessions, (data,))
    assert [mark.symbol for mark in prepared.closed[0].valuation.marks] == ["0005.HK"]


def test_valuation_skips_zero_quantity_rows_before_mark_lookup() -> None:
    # Given a USD ledger whose only position row has zero quantity.
    ledger = PortfolioLedger.from_state(PortfolioState(buckets=(
        PortfolioBucket(
            bucket_id="us", market="us", currency="USD", cash="1000.00",
            positions=(PortfolioPosition(symbol="AAPL.US", qty=0, avg_cost="200.00", currency="USD"),),
        ),
    )))

    # When it is valued with no mark for the zero-quantity symbol.
    bridge = value_ledger(ledger, {}, FxRateBook.from_snapshots(()), base_currency="USD")

    # Then the row contributes nothing and no missing_valuation_mark is raised.
    assert bridge.rows[0].position_value == Decimal("0")
    assert bridge.rows[0].local_nav == Decimal("1000.00")
    assert bridge.total.balanced is True

    # And a mixed ledger still values its positive row from the supplied mark.
    mixed = PortfolioLedger.from_state(PortfolioState(buckets=(
        PortfolioBucket(
            bucket_id="us", market="us", currency="USD", cash="1000.00",
            positions=(
                PortfolioPosition(symbol="AAPL.US", qty=0, avg_cost="200.00", currency="USD"),
                PortfolioPosition(symbol="MSFT.US", qty=2, avg_cost="410.25", currency="USD"),
            ),
        ),
    )))
    mixed_bridge = value_ledger(mixed, {"MSFT.US": "410.00"}, FxRateBook.from_snapshots(()), base_currency="USD")
    assert mixed_bridge.rows[0].position_value == Decimal("820.00")
