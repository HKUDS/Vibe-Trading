"""Tests for the Toss Securities (토스증권) direct-SDK trading connector.

Mirrors ``test_sdk_connectors.py``: exercises profile registration, the
fully-read-only guard (Toss documents no verifiable sandbox, following the
Trading 212 precedent), config resolution, read/write classification, secret
redaction, and service dispatch degrading cleanly when nothing is configured
— no live credentials or network access required.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.live.classification import ToolClass
from src.trading import profiles, service
from src.trading.connectors.toss import sdk as toss
from src.trading.connectors.toss.classification import TOSS_TOOL_CLASS

pytestmark = pytest.mark.unit


# --------------------------------------------------------------------------- #
# Profile registration
# --------------------------------------------------------------------------- #


def test_toss_sdk_profile_registered() -> None:
    ids = {p.id for p in profiles.list_profiles()}
    assert "toss-live-sdk-readonly" in ids


def test_toss_exposes_no_paper_or_live_trade_profile() -> None:
    """Toss documents no verifiable sandbox — every profile is read-only,
    mirroring the Trading 212 precedent (never even a paper-trade profile)."""
    toss_profiles = [p for p in profiles.list_profiles() if p.connector == "toss"]
    assert toss_profiles
    for profile in toss_profiles:
        assert profile.readonly is True
        assert not any(".place" in cap for cap in profile.capabilities)


# --------------------------------------------------------------------------- #
# Order refusal (fully read-only, like Trading 212)
# --------------------------------------------------------------------------- #


def test_toss_place_order_always_refused() -> None:
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1", profile="live-readonly")
    result = toss.place_order(cfg, symbol="005930", side="buy", quantity=1)
    assert result["status"] == "error"
    assert "read-only" in result["error"]
    assert result["paper_guard"] == "read_only_no_runtime_discriminator"


def test_toss_cancel_order_always_refused() -> None:
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    result = toss.cancel_order(cfg, "ORD1")
    assert result["status"] == "error"
    assert "read-only" in result["error"]


def test_toss_place_order_refused_even_when_declared_paper() -> None:
    """No verified sandbox exists, so even a 'paper'-declared profile refuses —
    unlike Dhan/Upbit, there is no honest local simulation to fall back to."""
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1", profile="paper")
    result = toss.place_order(cfg, symbol="005930", side="buy", quantity=1)
    assert result["status"] == "error"
    assert "disabled" in result["error"]


def test_toss_invalid_profile_rejected() -> None:
    with pytest.raises(toss.TossConfigError):
        toss.TossConfig.from_mapping({"profile": "go-live"})


# --------------------------------------------------------------------------- #
# Read paths (spec-shaped payloads: every Toss response is {"result": ...})
# --------------------------------------------------------------------------- #


#: A single holdings item shaped exactly like GET /api/v1/holdings per the
#: openapi.json v1.2.15 spec (confirmed by review on #1409). Every quantity,
#: price, money amount and rate is a string in the real API -- kept as such
#: here on purpose, since a numeric fixture would hide a field-name or
#: nesting bug that the real (string) response would still trigger.
_HOLDINGS_PAYLOAD = {
    "result": {
        "totalPurchaseAmount": {"krw": "700000", "usd": None},
        "marketValue": {
            "amount": {"krw": "715000", "usd": None},
            "amountAfterCost": {"krw": "714000", "usd": None},
        },
        "profitLoss": {
            "amount": {"krw": "15000", "usd": None},
            "amountAfterCost": {"krw": "14000", "usd": None},
            "rate": "2.14",
            "rateAfterCost": "2.0",
        },
        "dailyProfitLoss": {"amount": {"krw": "1500", "usd": None}, "rate": "0.21"},
        "items": [
            {
                "symbol": "005930",
                "name": "Samsung Electronics",
                "marketCountry": "KR",
                "currency": "KRW",
                "quantity": "10",
                "lastPrice": "71500",
                "averagePurchasePrice": "70000",
                "marketValue": {"purchaseAmount": "700000", "amount": "715000", "amountAfterCost": "714000"},
                "profitLoss": {"amount": "15000", "amountAfterCost": "14000", "rate": "2.14", "rateAfterCost": "2.0"},
                "dailyProfitLoss": {"amount": "1500", "rate": "0.21"},
                "cost": {"commission": "150", "tax": None},
            },
            {
                "symbol": "AAPL",
                "name": "Apple",
                "marketCountry": "US",
                "currency": "USD",
                "quantity": "3",
                "lastPrice": "227.5",
                "averagePurchasePrice": "220.0",
                "marketValue": {"purchaseAmount": "660.0", "amount": "682.5", "amountAfterCost": "681.0"},
                "profitLoss": {"amount": "22.5", "amountAfterCost": "21.0", "rate": "3.4", "rateAfterCost": "3.2"},
                "dailyProfitLoss": {"amount": "5.0", "rate": "0.7"},
                "cost": {"commission": "1.5", "tax": "0.03"},
            },
        ],
    }
}


def test_toss_positions_reads_holdings_and_unwraps_nested_items(monkeypatch) -> None:
    def fake_get(cfg, path, *, authed, account_scoped, params=None):
        assert path == "/api/v1/holdings"
        assert authed is True
        assert account_scoped is True
        return _HOLDINGS_PAYLOAD

    monkeypatch.setattr(toss, "_get", fake_get)
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    result = toss.get_positions(cfg)

    assert result["status"] == "ok"
    assert result["positions"] == [
        {
            "symbol": "005930",
            "name": "Samsung Electronics",
            "quantity": "10",
            "average_price": "70000",
            "current_price": "71500",
            "market_value": "715000",
            "pnl": "15000",
            "currency": "KRW",
            "market": "KR",
        },
        {
            "symbol": "AAPL",
            "name": "Apple",
            "quantity": "3",
            "average_price": "220.0",
            "current_price": "227.5",
            "market_value": "682.5",
            "pnl": "22.5",
            "currency": "USD",  # a hard-coded "KRW" here would still pass a same-currency-only fixture
            "market": "US",
        },
    ]


def test_toss_account_snapshot_reads_holdings_totals_without_flattening_currency(monkeypatch) -> None:
    monkeypatch.setattr(toss, "_get", lambda *a, **k: _HOLDINGS_PAYLOAD)
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    result = toss.get_account_snapshot(cfg)

    assert result["status"] == "ok"
    assert result["account"]["total_purchase_amount"] == {"krw": "700000", "usd": None}
    assert result["account"]["market_value"]["amount"] == {"krw": "715000", "usd": None}
    assert result["account"]["profit_loss"]["rate"] == "2.14"
    assert result["account"]["daily_profit_loss"] == {"amount": {"krw": "1500", "usd": None}, "rate": "0.21"}


def _closed_page(orders: list[dict], *, has_next: bool, next_cursor: str | None = None) -> dict:
    return {"result": {"orders": orders, "hasNext": has_next, "nextCursor": next_cursor}}


_OPEN_ORDER_ROW = {
    "orderId": "1",
    "symbol": "005930",
    "side": "BUY",
    "orderType": "LIMIT",
    "timeInForce": "GTC",
    "status": "PARTIAL_FILLED",
    "price": "70000",
    "quantity": "5",
    "currency": "KRW",
    "orderedAt": "2026-03-29T09:30:00+09:00",
    "execution": {"filledQuantity": "2", "averageFilledPrice": "70000"},
}


def test_toss_open_orders_calls_status_open_and_closed_separately(monkeypatch) -> None:
    """status is a required query param on /api/v1/orders, not something to
    derive by inspecting each row -- two calls, matching the spec."""
    calls = []

    def fake_get(cfg, path, *, authed, account_scoped, params=None):
        calls.append(params)
        assert path == "/api/v1/orders"
        if params.get("status") == "OPEN":
            return _closed_page([_OPEN_ORDER_ROW], has_next=False)
        return _closed_page([], has_next=False)

    monkeypatch.setattr(toss, "_get", fake_get)
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    result = toss.get_open_orders(cfg, include_executions=True)

    assert calls == [{"status": "OPEN"}, {"status": "CLOSED", "limit": 100}]
    assert result["open_orders"] == [
        {
            "order_id": "1",
            "symbol": "005930",
            "side": "BUY",
            "order_type": "LIMIT",
            "status": "PARTIAL_FILLED",
            "quantity": "5",
            "filled_quantity": "2",
            "price": "70000",
            "currency": "KRW",
            "time_in_force": "GTC",
            "created_at": "2026-03-29T09:30:00+09:00",
        }
    ]
    assert result["closed_orders"] == []
    assert result["execution_scope"] == "toss_order_totals"
    assert result["executions"][0]["filled_quantity"] == "2"
    assert result["executions"][0]["average_filled_price"] == "70000"


def test_toss_closed_orders_follow_cursor_across_pages(monkeypatch) -> None:
    pages = {
        None: _closed_page([_OPEN_ORDER_ROW], has_next=True, next_cursor="page-2"),
        "page-2": _closed_page([dict(_OPEN_ORDER_ROW, orderId="2")], has_next=False),
    }

    def fake_get(cfg, path, *, authed, account_scoped, params=None):
        if params.get("status") == "OPEN":
            return _closed_page([], has_next=False)
        return pages[params.get("cursor")]

    monkeypatch.setattr(toss, "_get", fake_get)
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    result = toss.get_open_orders(cfg, include_executions=True)

    assert [row["order_id"] for row in result["executions"]] == ["1", "2"]


def test_toss_closed_orders_pagination_cap_errors_instead_of_truncating(monkeypatch) -> None:
    """A history longer than the page cap must be a clear error, not a
    shorter list that looks complete."""

    def fake_get(cfg, path, *, authed, account_scoped, params=None):
        if params.get("status") == "OPEN":
            return _closed_page([], has_next=False)
        token = str(int(params.get("cursor", 0)) + 1)
        return _closed_page([dict(_OPEN_ORDER_ROW, orderId=token)], has_next=True, next_cursor=token)

    monkeypatch.setattr(toss, "_get", fake_get)
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    result = toss.get_open_orders(cfg, include_executions=True)

    assert result["status"] == "error"
    assert "executions" not in result


def test_toss_closed_orders_has_next_without_cursor_is_an_error(monkeypatch) -> None:
    """``hasNext`` with no ``nextCursor`` is a broken page, not the last one:
    stopping there would hand back the same silently truncated history the
    page cap refuses."""

    def fake_get(cfg, path, *, authed, account_scoped, params=None):
        if params.get("status") == "OPEN":
            return _closed_page([], has_next=False)
        return _closed_page([{"orderId": "1"}], has_next=True, next_cursor=None)

    monkeypatch.setattr(toss, "_get", fake_get)
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    result = toss.get_open_orders(cfg, include_executions=True)

    assert result["status"] == "error"
    assert "nextCursor" in result["error"]
    assert "executions" not in result


def test_toss_get_quote_unwraps_result_list(monkeypatch) -> None:
    def fake_get(cfg, path, *, authed, account_scoped, params=None):
        assert path == "/api/v1/prices"
        assert params == {"symbols": "005930"}
        return {"result": [{"symbol": "005930", "lastPrice": "71500", "currency": "KRW", "timestamp": "2026-03-25T09:30:00+09:00"}]}

    monkeypatch.setattr(toss, "_get", fake_get)
    result = toss.get_quote("005930", config=toss.TossConfig(client_id="c", client_secret="s", account_seq="1"))

    assert result["status"] == "ok"
    assert result["quote"]["last"] == "71500"


def test_toss_get_quote_errors_on_an_unpriced_result_instead_of_returning_ok_with_nulls(monkeypatch) -> None:
    monkeypatch.setattr(toss, "_get", lambda *a, **k: {"result": [{"symbol": "005930"}]})
    result = toss.get_quote("005930", config=toss.TossConfig(client_id="c", client_secret="s", account_seq="1"))
    assert result["status"] == "error"


def test_toss_get_historical_bars_uses_count_not_limit_and_unwraps_nested_result(monkeypatch) -> None:
    def fake_get(cfg, path, *, authed, account_scoped, params=None):
        assert path == "/api/v1/candles"
        assert params["count"] == 5
        assert "limit" not in params
        return {
            "result": {
                "candles": [
                    {"timestamp": "2026-03-25T00:00:00+09:00", "openPrice": "1", "highPrice": "2",
                     "lowPrice": "1", "closePrice": "1.5", "volume": "100", "currency": "KRW"},
                ],
                "nextBefore": None,
            }
        }

    monkeypatch.setattr(toss, "_get", fake_get)
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    result = toss.get_historical_bars("005930", config=cfg, limit=5)

    assert result["status"] == "ok"
    assert result["currency"] == "KRW"
    assert result["bars"] == [{"time": "2026-03-25T00:00:00+09:00", "open": "1", "high": "2",
                               "low": "1", "close": "1.5", "volume": "100"}]


def test_toss_get_historical_bars_errors_on_a_bar_with_no_close_price(monkeypatch) -> None:
    """A missing close is a data problem -- silently dropping it would leave a
    gap in the series with no signal that anything was wrong."""
    monkeypatch.setattr(
        toss,
        "_get",
        lambda *a, **k: {"result": {"candles": [{"timestamp": "t1"}], "nextBefore": None}},
    )
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    result = toss.get_historical_bars("005930", config=cfg)
    assert result["status"] == "error"


# --------------------------------------------------------------------------- #
# Auth header shape / error surfacing (requests-level, no mocked _get)
# --------------------------------------------------------------------------- #


class _FakeResponse:
    def __init__(self, status_code: int, json_body: Any, content: bytes = b"{}"):
        self.status_code = status_code
        self._json = json_body
        self.content = content
        self.text = "" if not content else str(content)
        self.reason = "OK" if status_code < 400 else "Unauthorized"

    def json(self):
        return self._json


def test_toss_request_sends_bearer_and_account_headers(monkeypatch) -> None:
    seen = {}

    def fake_get(url, *, headers, params, timeout, allow_redirects):
        assert not allow_redirects
        seen.update({"url": url, "headers": headers})
        return _FakeResponse(200, {"result": []})

    monkeypatch.setattr(toss.requests, "get", fake_get)
    monkeypatch.setattr(toss, "_access_token", lambda cfg: "tok")

    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="acct-1")
    toss._get(cfg, "/api/v1/holdings", authed=True, account_scoped=True)

    assert seen["url"] == "https://openapi.tossinvest.com/api/v1/holdings"
    assert seen["headers"]["Authorization"] == "Bearer tok"
    assert seen["headers"]["X-Tossinvest-Account"] == "acct-1"


def test_toss_check_connection_surfaces_a_clean_error_on_a_bad_key(monkeypatch) -> None:
    monkeypatch.setattr(toss.requests, "get", lambda *a, **k: _FakeResponse(401, {"message": "invalid token"}))
    monkeypatch.setattr(toss, "_access_token", lambda cfg: "bad-tok")

    result = toss.check_status(toss.TossConfig(client_id="c", client_secret="s", account_seq="1"))
    assert result["status"] == "error"
    assert "authentication failed" in result["error"]


# --------------------------------------------------------------------------- #
# Redaction / service dispatch / classification
# --------------------------------------------------------------------------- #


def test_toss_redacts_client_secret() -> None:
    cfg = toss.TossConfig(client_id="client-1234", client_secret="super-secret", account_seq="1")
    pub = toss._public_config(cfg)
    assert "super-secret" not in str(pub)
    assert pub["client_id"].endswith("***")
    assert pub["client_secret"] == "***redacted***"


def test_toss_service_unconfigured(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(toss, "get_runtime_root", lambda: tmp_path)
    result = service.check_connection("toss-live-sdk-readonly")
    assert result["status"] == "error"
    assert result["connector"] == "toss"
    assert result["transport"] == "broker_sdk"


def test_toss_order_ops_classified_write() -> None:
    for name in ("place_order", "cancel_order"):
        assert TOSS_TOOL_CLASS[name] is ToolClass.WRITE
    for name in ("get_positions", "get_account_snapshot"):
        assert TOSS_TOOL_CLASS[name] is ToolClass.READ


@pytest.mark.parametrize("items", [None, {}, [None], [{}], [{"symbol": "AAPL", "quantity": "NaN"}]])
def test_toss_invalid_holdings_cannot_pass_verification(monkeypatch, items):
    payload = {"result": {**_HOLDINGS_PAYLOAD["result"], "items": items}}
    monkeypatch.setattr(toss, "_get", lambda *a, **k: payload)
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    assert toss.check_status(cfg)["status"] == "error"
    with pytest.raises(toss.TossAPIError):
        toss.get_positions(cfg)


def test_toss_explicit_empty_holdings_require_a_usable_value_for_account_check(monkeypatch):
    amounts = {"krw": None, "usd": None}
    payload = {"result": {"items": [], "marketValue": {"amount": amounts}}}
    monkeypatch.setattr(toss, "_get", lambda *a, **k: payload)
    cfg = toss.TossConfig(client_id="c", client_secret="s", account_seq="1")
    assert toss.get_positions(cfg)["positions"] == []
    assert toss.check_status(cfg)["status"] == "error"
    amounts["krw"] = "0"
    assert toss.check_status(cfg)["connection_state"] == "account_checked"


@pytest.mark.parametrize("patch", [
    {"symbol": "MSFT"}, {"lastPrice": "NaN"}, {"lastPrice": "0"}, {"lastPrice": True},
    {"currency": None}, {"currency": "EUR"}, {"timestamp": "not-a-date"},
])
def test_toss_quote_must_identify_one_priced_instrument(monkeypatch, patch):
    row = {"symbol": "AAPL", "lastPrice": "185.70", "currency": "USD", **patch}
    monkeypatch.setattr(toss, "_get", lambda *a, **k: {"result": [row]})
    assert toss.get_quote("AAPL", config=toss.TossConfig())["status"] == "error"


def test_toss_quote_refuses_batch_and_unexpected_rows(monkeypatch):
    row = {"symbol": "AAPL", "lastPrice": "185.70", "currency": "USD", "timestamp": None}
    responses = []
    def read(*a, **k):
        responses.append(row)
        return {"result": responses}
    monkeypatch.setattr(toss, "_get", read)
    assert toss.get_quote("AAPL,MSFT", config=toss.TossConfig())["status"] == "error"
    assert not responses
    assert toss.get_quote("AAPL", config=toss.TossConfig())["quote"]["timestamp"] is None
    assert toss.get_quote("AAPL", config=toss.TossConfig())["status"] == "error"


@pytest.mark.parametrize("page", [
    {}, {"orders": []}, {"orders": [], "hasNext": False}, _closed_page(None, has_next=False),
    _closed_page([None], has_next=False), _closed_page([_OPEN_ORDER_ROW] * 2, has_next=False),
    _closed_page([], has_next=True, next_cursor="unexpected"),
    _closed_page([dict(_OPEN_ORDER_ROW, execution={"filledQuantity": "-1"})], has_next=False),
])
def test_toss_malformed_open_book_cannot_claim_success(monkeypatch, page):
    monkeypatch.setattr(toss, "_get", lambda *a, **k: page)
    result = toss.get_open_orders(toss.TossConfig())
    assert result["status"] == "error" and "open_orders" not in result


def test_toss_zero_fill_is_history_not_execution(monkeypatch):
    rejected = dict(_OPEN_ORDER_ROW, orderId="r", status="REJECTED", execution={"filledQuantity": "0"})
    def read(*a, params, **kw):
        return _closed_page([] if params["status"] == "OPEN" else [rejected, _OPEN_ORDER_ROW], has_next=False)
    monkeypatch.setattr(toss, "_get", read)
    result = toss.get_open_orders(toss.TossConfig(), include_executions=True)
    assert [r["order_id"] for r in result["executions"]] == ["1"]
    assert result["executions"][0]["average_filled_price"] == "70000"
    assert [r["status"] for r in result["closed_orders"]] == ["REJECTED", "PARTIAL_FILLED"]


@pytest.mark.parametrize("patch", [
    {"timestamp": "2026-03-25T00:00:00+09:00"}, {"timestamp": "2026-03-23T00:00:00"},
    {"currency": "USD"}, {"highPrice": "1"}, {"volume": "-1"}, {"closePrice": "NaN"},
])
def test_toss_candles_require_consistent_dated_prices(monkeypatch, patch):
    row = dict(timestamp="2026-03-25T00:00:00+09:00", openPrice="1", highPrice="3",
               lowPrice="1", closePrice="2", volume="5", currency="KRW")
    previous = dict(row, timestamp="2026-03-24T00:00:00+09:00")
    page = {"result": {"candles": [row, previous]}}
    monkeypatch.setattr(toss, "_get", lambda *a, **kw: page)
    cfg = toss.TossConfig()
    assert toss.get_historical_bars("005930", config=cfg)["status"] == "ok"
    previous.update(patch)
    assert toss.get_historical_bars("005930", config=cfg)["status"] == "error"


@pytest.mark.parametrize("fault", ["overlap", "repeat", "missing"])
def test_toss_does_not_publish_partial_or_duplicate_history(monkeypatch, fault):
    def read(*a, params, **kwargs):
        if params["status"] == "OPEN":
            return _closed_page([_OPEN_ORDER_ROW], has_next=False)
        if "cursor" not in params:
            return _closed_page([dict(_OPEN_ORDER_ROW, orderId="2")], has_next=True, next_cursor="next")
        if fault == "missing":
            return {"result": {}}
        if fault == "repeat":
            return _closed_page([], has_next=True, next_cursor="next")
        return _closed_page([_OPEN_ORDER_ROW], has_next=False)

    monkeypatch.setattr(toss, "_get", read)
    data = toss.get_open_orders(toss.TossConfig(), include_executions=True)
    assert data["status"] == "error"
    assert not set(data).intersection({"open_orders", "closed_orders", "executions"})


def test_toss_holdings_only_reconciles_krw_and_usd(tmp_path, monkeypatch):
    from copy import deepcopy
    from dataclasses import replace
    from decimal import Decimal
    import json
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.fx import FxQuote
    from src.portfolio.service import PortfolioService

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    payload = deepcopy(_HOLDINGS_PAYLOAD)
    totals = payload["result"]["marketValue"]["amount"]
    totals["usd"] = "682.5"
    monkeypatch.setattr(toss, "_get", lambda *a, **kw: payload)
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("kr", "toss-live-sdk-readonly", "KR")
    source = {"connection_id": "kr", "label": "KR"}
    settings.save({"sources": [source]})
    cfg = toss.TossConfig(client_id="isolated", client_secret="test", account_seq="example-account")
    selected = cfg
    rates = {k: Decimal(v) for k, v in {"KRW": 1300, "USD": 1, "CNY": 7, "HKD": 8}.items()}
    service = PortfolioService(
        settings_store=settings, get_account=lambda _: toss.get_account_snapshot(cfg),
        get_positions=lambda _: toss.get_positions(selected),
        fx_fetcher=lambda: FxQuote(rates, "2026-12-10T00:00:00+00:00"),
    )
    assert not service.refresh()["complete"]
    settings.save({"sources": [dict(source, include_cash=False)]})
    saved = service.refresh()
    assert saved["complete"], saved["accounts"]
    assert saved["totals"]["usd"] == 1232.5
    assert saved["valuation"]["cash_usd"] is saved["accounts"][0]["cash_usd"] is None
    assert saved["accounts"][0]["observed_account_key"]
    assert cfg.account_seq not in json.dumps(saved)
    row = service.accounts()["accounts"][0]
    assert saved["accounts"][0]["valuation_basis"] == row["valuation_basis"] == "holdings_only"
    assert row["cash"] is row["nav"] is row["exposure"] is row["risk"] is None
    assert row["invested"] == 1232.5
    with monkeypatch.context() as patch:
        patch.setitem(rates, "KRW", Decimal(1430))
        later = service.refresh()
        report = service.changes(later["snapshot_id"], saved["snapshot_id"])
        assert report["status"] == "ok", report
        assert report["cash_scope"] == "excluded"
        assert report["cash_usd"] is report["accounts"][0]["cash_usd"] is None
        assert report["fx_usd"] == report["change_usd"] == -50
        assert report["residual_usd"] == 0
    assert {r["market"] for r in saved["positions"]} == {"US", "KRX"}
    for selected in (replace(cfg, account_seq="another"), replace(cfg, profile="paper")):
        assert not service.refresh()["complete"]
    selected = cfg
    us = payload["result"]["items"][1]
    for target, field, bad in ((totals, "usd", None), (totals, "krw", "1"), (us, "lastPrice", "0"),
                               (us, "currency", "KRW"), (us, "quantity", "3.000000001")):
        with monkeypatch.context() as patch:
            patch.setitem(target, field, bad)
            result = service.refresh()
            assert not result["complete"] and not result["positions"]
    cfg = selected = replace(cfg, account_seq="new-account")
    assert service.refresh()["complete"]
    assert service.snapshot_by_id(saved["snapshot_id"]) is None
    del rates["KRW"]
    assert not service.refresh()["complete"]


def test_toss_token_and_reads_stay_on_official_origin(monkeypatch, tmp_path):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    config = toss.TossConfig(client_id="test", client_secret="test", account_seq="1")
    from dataclasses import replace

    def post(url, **kwargs):
        assert url == toss.DEFAULT_BASE_URL + "/oauth2/token" and not kwargs["allow_redirects"]
        return _FakeResponse(302, {"access_token": "ignored"})

    monkeypatch.setattr(toss.requests, "post", post)
    with pytest.raises(toss.TossAPIError):
        toss._access_token(config)
    with pytest.raises(toss.TossConfigError):
        toss.get_positions(replace(config, base_url="https://other.invalid"))


def test_toss_order_totals_via_agent_and_cli(tmp_path, monkeypatch, capsys):
    import json
    from cli.commands.connectors import cmd_connector_orders
    from src.tools.trading_connector_tool import TradingOrdersTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    def read(*a, params, **kwargs):
        row = _OPEN_ORDER_ROW if params["status"] == "OPEN" else dict(
            _OPEN_ORDER_ROW, orderId="closed", status="CANCELED", execution={"filledQuantity": "0"})
        return _closed_page([row], has_next=False)

    monkeypatch.setattr(toss, "_get", read)
    profile = "toss-live-sdk-readonly"
    data = json.loads(TradingOrdersTool().execute(connection=profile, include_executions=True))
    assert data["status"] == "ok" and data["execution_unit"] == "cumulative_per_order"
    assert [r["order_id"] for r in data["executions"]] == ["1"]
    assert cmd_connector_orders(profile, include_executions=True) == 0
    text = capsys.readouterr().out
    assert "cumulative fills" in text and "closed orders" in text
    assert "CANCELED" in text and "70000" in text
