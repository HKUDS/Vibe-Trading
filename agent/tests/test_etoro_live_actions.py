"""Live action gate tests for eToro-specific writes."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from hashlib import sha256

import pytest

from src.live import sdk_order_gate as gate
from src.live.enforcement import OrderIntent
from src.live.mandate.model import AssetClass, ConsentMeta, HardCaps, InstrumentType, Mandate, UniverseConstraint
from src.trading import service

pytestmark = pytest.mark.unit


class _FakeEtoroModule:
    def __init__(self, *, account_currency: str = "USD"):
        self.calls: list[str] = []
        self.close_kwargs: dict = {}
        self.account_currency = account_currency

    def build_config(self, profile_config, overrides):
        from types import SimpleNamespace
        return SimpleNamespace(environment=profile_config["profile"], profile=profile_config["profile"])

    def close_position(self, config, **kwargs):
        self.calls.append("close")
        self.close_kwargs = dict(kwargs)
        return {"status": "ok", "position_id": kwargs.get("position_id")}

    def cancel_close_order(self, config, order_id="", *, request_id=None, **kwargs):
        self.calls.append("cancel_close")
        return {"status": "ok", "order_id": order_id}

    def edit_position_stops(self, config, **kwargs):
        self.calls.append("edit")
        return {"status": "ok", "position_id": kwargs.get("position_id")}

    def copy_start_or_adjust(self, config, **kwargs):
        self.calls.append("copy_start")
        return {"status": "ok", "reference_id": "ref-1"}

    def copy_close(self, config, **kwargs):
        self.calls.append("copy_close")
        return {"status": "ok", "mirror_id": kwargs.get("mirror_id")}

    def cancel_order(self, config, order_id, **kwargs):
        self.calls.append("cancel")
        return {"status": "ok", "order_id": order_id}

    def get_user_profile(self, config):
        return {"realCid": 12345678, "demoCid": 12, "scopes": ["etoro-public:real:write"]}

    def get_positions(self, config):
        return {
            "status": "ok",
            "account_scope": sha256(b"etoro:live:12345678").hexdigest(),
            "positions": [
                {
                    "position_id": 99,
                    "instrument_id": 100000,
                    "symbol": "AAPL",
                    "units": 10.0,
                }
            ],
        }

    def get_account_snapshot(self, config):
        return {
            "status": "ok",
            "account": {"pnl": {"account_currency": self.account_currency}},
        }


def _mandate():
    return Mandate(
        schema_version=1,
        hard_caps=HardCaps(
            account_funding_usd=1_000_000.0,
            max_order_notional_usd=1_000_000.0,
            max_total_exposure_usd=1_000_000.0,
            max_leverage=2.0,
            allowed_instruments=(InstrumentType.EQUITY,),
            max_trades_per_day=100,
        ),
        universe=UniverseConstraint(
            asset_classes=(AssetClass.US_EQUITY,),
            min_market_cap_usd=None,
            min_avg_daily_volume_usd=None,
            allowed_symbols=("AAPL", "POS:1"),
            exclude_symbols=(),
        ),
        consent=ConsentMeta(
            created_at="2026-01-01T00:00:00+00:00",
            consent_token_sha256="deadbeef",
            broker="etoro",
            account_ref="12345678",
            expires_at="2999-01-01T00:00:00+00:00",
        ),
    )


def _patch_gate(monkeypatch, *, mandate, halted=False):
    monkeypatch.setattr(gate, "load_mandate", lambda broker: mandate)
    monkeypatch.setattr("src.live.mandate.store.load_mandate", lambda broker: mandate)
    monkeypatch.setattr(gate, "halt_flag_set", lambda broker: halted)
    monkeypatch.setattr(gate, "write_live_action", lambda *a, **k: {"audited": True})
    monkeypatch.setattr(gate, "read_daily_count", lambda broker: 0)
    monkeypatch.setattr(gate, "increment_daily_count", lambda broker: 1)
    monkeypatch.setattr(gate, "daily_order_lock", lambda broker: nullcontext())


def test_risk_reducing_close_allowed_when_halted(monkeypatch) -> None:
    module = _FakeEtoroModule()
    _patch_gate(monkeypatch, mandate=_mandate(), halted=True)
    result = gate.execute_live_action(
        broker="etoro",
        connector_module=module,
        config=None,
        remote_tool="close_position",
        risk_reducing=True,
        intent=None,
        execute_fn=lambda: module.close_position(None, position_id="123"),
        audit_request={"position_id": "123"},
    )
    assert result["status"] == "ok"
    assert module.calls == ["close"]


def test_risk_increasing_edit_requires_mandate_when_halted(monkeypatch) -> None:
    module = _FakeEtoroModule()
    _patch_gate(monkeypatch, mandate=_mandate(), halted=True)
    intent = OrderIntent(
        symbol="POS:1",
        side="sell",
        notional_usd=0.0,
        quantity=None,
        instrument_type=InstrumentType.EQUITY,
        asset_class=AssetClass.US_EQUITY,
    )
    result = gate.execute_live_action(
        broker="etoro",
        connector_module=module,
        config=None,
        remote_tool="edit_position_stops",
        risk_reducing=False,
        intent=intent,
        execute_fn=lambda: {"status": "ok"},
        audit_request={"position_id": "1"},
    )
    assert result["status"] == "blocked"


def test_risk_increasing_action_executes_and_counts_inside_daily_lock(
    monkeypatch,
) -> None:
    module = _FakeEtoroModule()
    from types import SimpleNamespace

    book = {key: [] for key in (
        "positions", "orders", "ordersForOpen", "entryOrders", "stockOrders", "mirrors",
        "exitOrders", "ordersForClose", "ordersForCloseMultiple",
    )}
    aggregate = {"cid": 12345678, "accountCurrency": "USD", "mirrors": [], "instrumentAggregates": []}
    scope = sha256(b"etoro:live:12345678").hexdigest()
    positions = {"status": "ok", "environment": "live", "positions": [], "book_clear": True, "account_scope": scope}
    module.get_positions = lambda cfg: positions
    module.get_account_snapshot = lambda cfg: {
        "status": "ok", "environment": "live", "account_scope": scope, "account": {
            "portfolio": {"clientPortfolio": book}, "pnl": {"account_currency": "USD"},
            "aggregated_portfolio": aggregate,
        },
    }
    profile = {"realCid": 12345678, "demoCid": 2, "scopes": ["etoro-public:real:write"]}
    module.get_user_profile = lambda cfg: profile
    state = {"inside": False, "executed": False, "incremented": False}
    _patch_gate(monkeypatch, mandate=_mandate())
    monkeypatch.setattr(gate, "check_mandate", lambda *args, **kwargs: None)

    @contextmanager
    def _lock(_broker):
        state["inside"] = True
        try:
            yield
        finally:
            state["inside"] = False

    def _execute():
        assert state["inside"] is True
        state["executed"] = True
        return {"status": "ok"}

    def _reserve(_broker, limit):
        assert state["inside"] is True
        assert not state["executed"]
        state["incremented"] = True
        return "slot"

    monkeypatch.setattr(gate, "daily_order_lock", _lock)
    monkeypatch.setattr(gate, "reserve_daily_slot", _reserve)
    monkeypatch.setattr(gate, "release_daily_slot", lambda broker, slot: state.update(incremented=False))
    intent = OrderIntent(
        symbol="AAPL",
        side="buy",
        notional_usd=100.0,
        quantity=None,
        instrument_type=InstrumentType.EQUITY,
        asset_class=AssetClass.US_EQUITY,
    )

    def dispatch():
        return gate.execute_live_action(
            broker="etoro", connector_module=module, config=SimpleNamespace(profile="live"),
            remote_tool="copy_start_or_adjust", risk_reducing=False, intent=intent, execute_fn=_execute,
        )

    for target, key, value in (
        (positions, "account_scope", None), (positions, "account_scope", "a"*64),
        (positions, "book_clear", False), (aggregate, "cid", 123),
        (aggregate, "mirrors", [{}]), (aggregate, "instrumentAggregates", [{}]),
    ):
        with monkeypatch.context() as patch:
            patch.setitem(target, key, value)
            assert dispatch()["status"] == "blocked"
    for key in book:
        book[key] = [{"amount": 50}]
        assert dispatch()["status"] == "blocked"
        book[key] = []
    for key, value in (("realCid", True), ("realCid", 77), ("demoCid", 12345678),
                       ("scopes", ["etoro-public:demo:write"]), ("scopes", ["etoro-public:real:read"])):
        with monkeypatch.context() as patch:
            patch.setitem(profile, key, value)
            assert dispatch()["status"] == "blocked"
    assert not state["executed"] and not state["incremented"]
    result = dispatch()
    assert result["status"] == "ok"
    assert state == {"inside": False, "executed": True, "incremented": True}


def test_copy_close_allowed_when_halted(monkeypatch) -> None:
    module = _FakeEtoroModule()
    module.get_account_snapshot = lambda cfg: {
        "status": "ok", "environment": "live", "account_scope": sha256(b"etoro:live:12345678").hexdigest(),
        "account": {"portfolio": {"clientPortfolio": {"mirrors": [{"mirrorID": 1}]}}},
    }
    _patch_gate(monkeypatch, mandate=_mandate(), halted=True)
    result = gate.execute_live_action(
        broker="etoro",
        connector_module=module,
        config=module.build_config({"profile": "live"}, {}),
        remote_tool="copy_close",
        risk_reducing=True,
        intent=None,
        execute_fn=lambda: module.copy_close(None, mirror_id=1),
        audit_request={"mirror_id": 1},
    )
    assert result["status"] == "ok"
    assert module.calls == ["copy_close"]


def test_service_close_position_paper_bypasses_gate(monkeypatch) -> None:
    module = _FakeEtoroModule()
    monkeypatch.setattr(service, "_sdk_module", lambda connector: module)
    result = service.close_position("99", "etoro-paper-trade")
    assert result["status"] == "ok"
    assert module.calls == ["close"]
    assert module.close_kwargs["instrument_id"] == 100000


def test_service_partial_close_is_validated_and_risk_reducing_when_halted(
    monkeypatch,
) -> None:
    module = _FakeEtoroModule()
    monkeypatch.setattr(service, "_sdk_module", lambda connector: module)
    _patch_gate(monkeypatch, mandate=_mandate(), halted=True)

    result = service.close_position(
        "99",
        "etoro-live-trade",
        units_to_close=4.0,
    )

    assert result["status"] == "ok"
    assert module.calls == ["close"]
    assert module.close_kwargs["instrument_id"] == 100000
    assert module.close_kwargs["units_to_close"] == 4.0


def test_service_partial_close_refuses_units_above_open_position(monkeypatch) -> None:
    module = _FakeEtoroModule()
    monkeypatch.setattr(service, "_sdk_module", lambda connector: module)

    result = service.close_position(
        "99",
        "etoro-paper-trade",
        units_to_close=11.0,
    )

    assert result["status"] == "error"
    assert "exceeds open position units" in result["error"]
    assert module.calls == []


def test_service_cancel_close_order_paper_bypasses_gate(monkeypatch) -> None:
    module = _FakeEtoroModule()
    monkeypatch.setattr(service, "_sdk_module", lambda connector: module)
    result = service.cancel_close_order("55", "etoro-paper-trade")
    assert result["status"] == "ok"
    assert module.calls == ["cancel_close"]


def test_service_cancel_close_order_live_fails_closed(monkeypatch) -> None:
    module = _FakeEtoroModule()
    monkeypatch.setattr(service, "_sdk_module", lambda connector: module)
    _patch_gate(monkeypatch, mandate=_mandate())

    result = service.cancel_close_order("55", "etoro-live-trade")

    assert result["status"] == "blocked"
    assert "reinstated risk" in result["reason"]
    assert module.calls == []


def test_service_edit_position_stops_paper_bypasses_gate(monkeypatch) -> None:
    module = _FakeEtoroModule()
    monkeypatch.setattr(service, "_sdk_module", lambda connector: module)
    result = service.edit_position_stops("7", "etoro-paper-trade", stop_loss=90.0)
    assert result["status"] == "ok"
    assert module.calls == ["edit"]


def test_service_edit_position_stops_live_fails_closed(monkeypatch) -> None:
    module = _FakeEtoroModule()
    monkeypatch.setattr(service, "_sdk_module", lambda connector: module)
    _patch_gate(monkeypatch, mandate=_mandate())

    result = service.edit_position_stops(
        "99",
        "etoro-live-trade",
        stop_loss=90.0,
    )

    assert result["status"] == "blocked"
    assert "incremental USD funding" in result["reason"]
    assert module.calls == []


def test_service_etoro_copy_start_paper_returns_unavailable(monkeypatch) -> None:
    module = _FakeEtoroModule()
    monkeypatch.setattr(service, "_sdk_module", lambda connector: module)
    result = service.etoro_copy_start(
        123,
        100.0,
        "etoro-paper-trade",
        reference_id="ref-1",
    )
    assert result["status"] == "error"
    assert result["error_code"] == "copy_unavailable_on_paper"
    assert module.calls == []


def test_service_etoro_copy_increase_non_usd_live_account_fails_closed(
    monkeypatch,
) -> None:
    module = _FakeEtoroModule(account_currency="EUR")
    monkeypatch.setattr(service, "_sdk_module", lambda connector: module)
    _patch_gate(monkeypatch, mandate=_mandate())

    result = service.etoro_copy_start(
        123,
        100.0,
        "etoro-live-trade",
        reference_id="ref-1",
    )

    assert result["status"] == "blocked"
    assert "verified USD accounts" in result["reason"]
    assert module.calls == []


def test_service_cancel_order_paper_bypasses_gate(monkeypatch) -> None:
    module = _FakeEtoroModule()
    monkeypatch.setattr(service, "_sdk_module", lambda connector: module)
    result = service.cancel_order("42", "etoro-paper-trade", symbol="BTC")
    assert result["status"] == "ok"
    assert module.calls == ["cancel"]


def test_failed_identity_read_keeps_private_diagnostics_out_of_logs(caplog):
    module = _FakeEtoroModule()

    def failed(config):
        raise RuntimeError("private account diagnostics")

    module.get_user_profile = failed
    assert gate._safe_read(module, "get_user_profile", None) is None
    assert "private account diagnostics" not in caplog.text
    assert "get_user_profile" in caplog.text


@pytest.mark.parametrize("fault", [
    None, "full", "switch", "wrong_account", "lost_write", "duplicate", "instrument", "alias",
    "no_mandate", "changed_mandate", "conflicting_size", "wrong_type", "unexpected_exception",
    "units", "empty_size", "boolean_size", "null_size", "missing_receipt", "conflicting_receipt",
    "failed_receipt", "wrong_position", "wrong_instrument", "wrong_request", "timeout",
])
def test_agent_close_http_replay_while_halted(monkeypatch, fault):
    import json
    from requests import Response, Timeout
    from src.tools.trading_connector_tool import EtoroClosePositionTool
    from src.trading.connectors.etoro import client as api

    mandate = None if fault == "no_mandate" else _mandate()
    _patch_gate(monkeypatch, mandate=mandate, halted=True)
    monkeypatch.setattr("src.live.mandate.store.load_mandate", lambda broker: mandate)
    monkeypatch.setattr(gate, "load_mandate", lambda broker: mandate)
    audit = []
    monkeypatch.setattr(gate, "write_live_action", lambda event, **kw: audit.append(event) or {"audited": True})
    calls = []
    position = {"positionID": 99, "instrumentID": 17, "units": 10, "symbol": "AAPL"}
    if fault == "instrument":
        position["instrumentID"] = 17.5
    if fault == "alias":
        position["positionId"] = 98
    if fault == "conflicting_size":
        position["amountInUnits"] = 1
    if fault == "units":
        position["units"] = True

    def transport(method, url, **kwargs):
        nonlocal mandate
        calls.append((method, url, kwargs.get("json")))
        if url.endswith("/api/v1/me"):
            cid = 87654321 if fault == "wrong_account" or (fault == "switch" and len(calls) > 1) else 12345678
            scope = "read" if fault == "lost_write" else "write"
            payload = {"realCid": cid, "demoCid": 12, "scopes": [f"etoro-public:real:{scope}"]}
        elif url.endswith("/portfolio"):
            if fault == "changed_mandate":
                mandate = None
            rows = [position, dict(position, instrumentID=88)] if fault == "duplicate" else [position]
            payload = {"clientPortfolio": {"positions": rows}}
        else:
            if fault == "unexpected_exception":
                raise RuntimeError("private failure")
            if fault == "timeout":
                raise Timeout("private failure")
            payload = {
                "missing_receipt": {}, "conflicting_receipt": {"orderId": 12, "orderForClose": {"orderID": 13}},
                "failed_receipt": {"orderID": 12, "success": False, "errorMessage": "private failure"},
                "wrong_position": {"orderForClose": {"orderID": 12, "positionID": 98}},
                "wrong_instrument": {"orderId": 12, "instrumentId": 19},
                "wrong_request": {"orderId": 12, "referenceId": "other"},
            }.get(fault, {"orderForClose": {"orderID": 12, "positionID": 99, "instrumentID": 17}})
        reply = Response()
        reply.status_code = 200
        reply._content = json.dumps(payload).encode()
        return reply

    monkeypatch.setattr(api, "load_config", lambda: api.EtoroConfig(api_key="k", user_key="u"))
    api.set_client_factory(lambda cfg: api.EtoroClient(cfg, transport=transport))
    try:
        kwargs = {"position_id": "99", "connection": "etoro-live-trade", "instrument_id": 17}
        if fault == "wrong_type":
            kwargs["instrument_id"] = 17.0
        if fault != "full":
            kwargs["units_to_close"] = {"empty_size": "", "boolean_size": True, "null_size": None,
                                        "units": 0.5}.get(fault, 2.5)
        result = json.loads(EtoroClosePositionTool().execute(**kwargs))
    finally:
        api.set_client_factory(None)
    posts = [c for c in calls if c[0] == "POST"]
    assert "private failure" not in str((result, audit))
    if fault in (None, "full", "no_mandate"):
        assert result["status"] == "ok" and result["execution_confirmed"] is False
        assert result["order_id"] == "12"
        assert len(posts) == 1 and posts[0][1].endswith("/market-close-orders/positions/99")
        assert posts[0][2] == ({"InstrumentId": 17} if fault == "full" else {"InstrumentId": 17, "UnitsToDeduct": 2.5})
        assert audit[0].outcome == "accepted"
    elif fault in {"missing_receipt", "conflicting_receipt", "failed_receipt", "wrong_position",
                   "wrong_instrument", "wrong_request", "timeout", "unexpected_exception"}:
        assert len(posts) == 1 and result["outcome"] == "unknown"
        assert result["retryable"] is False
        assert audit[0].kind == "order_submit_unconfirmed"
    else:
        assert not posts and result["status"] in {"error", "blocked"}


@pytest.mark.parametrize("operation", ["reduce", "close", "detach"])
@pytest.mark.parametrize("fault", [
    None, "unbound", "wrong_account", "switched", "lost_write", "revoked", "missing", "duplicate",
    "ambiguous", "wrong_owner", "error", "empty", "mismatch", "timeout", "bad_id", "invalid_action",
])
def test_copy_reduction_checks_live_relationship_and_receipt(monkeypatch, operation, fault):
    import json
    from requests import Response, Timeout
    from src.tools.trading_connector_tool import EtoroCopyCloseTool, EtoroCopyStartTool
    from src.trading.connectors.etoro import client as api

    mandate = None if fault == "unbound" else _mandate()
    _patch_gate(monkeypatch, mandate=mandate, halted=True)
    audit = []
    monkeypatch.setattr(gate, "write_live_action", lambda event, **kw: audit.append(event) or {"audited": True})
    posts = []
    account = 777 if fault == "wrong_account" else 12345678
    identity_reads = 0

    def transport(method, url, **kwargs):
        nonlocal identity_reads
        if url.endswith("/api/v1/me"):
            identity_reads += 1
            scope = "read" if fault == "lost_write" else "write"
            cid = 777 if fault == "switched" and identity_reads > 1 else account
            payload = {"realCid": cid, "demoCid": 12, "scopes": [f"etoro-public:real:{scope}"]}
        elif url.endswith("/portfolio"):
            if fault == "revoked":
                monkeypatch.setattr(gate, "load_mandate", lambda broker: None)
            mirror = {"mirrorID": 99, "parentCID": 123, "CID": 777 if fault == "wrong_owner" else account}
            if fault == "ambiguous":
                mirror.update(mirrorId=777, parentCid=888)
            mirrors = [] if fault == "missing" else [mirror] * (2 if fault == "duplicate" else 1)
            payload = {"clientPortfolio": {"positions": [], "mirrors": mirrors}}
        elif url.endswith("/aggregate-portfolio"):
            payload = {"cid": account, "accountCurrency": "USD", "accountTotals": {}}
        else:
            assert method == "POST"
            posts.append(kwargs["json"])
            if fault == "timeout":
                raise Timeout("private failure")
            payload = {"empty": {}, "error": {"token": "ack", "error": "private failure"},
                       "mismatch": {"token": "ack", "referenceID": "other", "mirrorID": 777}
                       }.get(fault, {"token": "ack"})
        reply = Response()
        reply.status_code = 200
        reply._content = json.dumps(payload).encode()
        return reply

    monkeypatch.setattr(api, "load_config", lambda: api.EtoroConfig(api_key="k", user_key="u"))
    api.set_client_factory(lambda cfg: api.EtoroClient(cfg, transport=transport))
    try:
        if operation == "reduce":
            reply = EtoroCopyStartTool().execute(
                connection="etoro-live-trade", parent_cid=True if fault == "bad_id" else 123,
                amount=-5, reference_id=None if fault == "invalid_action" else "ref-1")
        else:
            reply = EtoroCopyCloseTool().execute(
                connection="etoro-live-trade", mirror_id=True if fault == "bad_id" else 99,
                unregister_type="" if fault == "invalid_action" else operation.title())
        result = json.loads(reply)
    finally:
        api.set_client_factory(None)
    assert "private failure" not in str((reply, audit))
    if fault in (None, "unbound"):
        assert result["status"] == "ok" and result["execution_confirmed"] is False
        expected = ({"parentCID": 123, "amount": -5, "referenceID": "ref-1"} if operation == "reduce"
                    else {"mirrorID": 99, "unregisterType": operation.title()})
        assert posts == [expected] and audit[0].outcome == "accepted"
        assert identity_reads == 2
    elif fault in ("error", "empty", "mismatch", "timeout"):
        assert len(posts) == 1 and result["outcome"] == "unknown" and result["retryable"] is False
        assert audit[0].kind == "order_submit_unconfirmed"
    else:
        assert not posts and result["status"] in {"blocked", "error"}


@pytest.mark.parametrize("fault", [
    None, "unbound", "empty_ack", "wrong_owner", "switched", "lost_write", "revoked",
    "wrong_account", "missing", "closing", "ambiguous", "alias", "wrong_symbol", "partial",
    "error", "mismatch", "bad_request", "timeout", "invalid", "duplicate", "unknown_kind",
    "demo", "truncated", "filled", "instrument_alias", "cursor",
])
def test_live_cancel_only_matched_open_order(monkeypatch, fault):
    import json
    from requests import Response, Timeout
    from src.tools.trading_connector_tool import TradingCancelOrderTool
    from src.trading.connectors.etoro import client as api

    _patch_gate(monkeypatch, mandate=None if fault == "unbound" else _mandate(), halted=True)
    audit, deletes, reads = [], [], []
    monkeypatch.setattr(gate, "write_live_action", lambda event, **kw: audit.append(event) or {"audited": True})
    account = 777 if fault == "wrong_account" else 12345678

    def transport(method, url, **kwargs):
        if url.endswith("/api/v1/me"):
            cid = 777 if fault == "switched" and reads else account
            reads.append(cid)
            scope = "read" if fault == "lost_write" else "write"
            payload = {"realCid": cid, "demoCid": 12, "scopes": [f"etoro-public:real:{scope}"]}
        elif url.endswith("/portfolio"):
            if fault == "revoked":
                monkeypatch.setattr(gate, "load_mandate", lambda broker: None)
            row = {"orderID": 99, "instrumentID": 17, "CID": 777 if fault == "wrong_owner" else account}
            if fault == "alias":
                row["orderId"] = 98
            row.update({"demo": {"isDemo": True}, "filled": {"statusID": 0, "status": "filled"},
                        "instrument_alias": {"instrumentId": 18}}.get(fault, {}))
            kind = {"closing": "ordersForClose", "unknown_kind": "orders"}.get(fault, "ordersForOpen")
            book = {kind: [] if fault == "missing" else [row]}
            if fault == "ambiguous":
                book["ordersForClose"] = [row]
            if fault == "duplicate":
                book[kind].append(row)
            if fault == "partial":
                book["complete"] = False
            payload = {"clientPortfolio": book}
            payload.update({"truncated": {"truncated": True}, "cursor": {"nextCursor": "more"}}.get(fault, {}))
        else:
            assert method == "DELETE"
            deletes.append(url)
            if fault == "timeout":
                raise Timeout("private failure")
            payload = {"empty_ack": {}, "mismatch": {"data": {"orderId": 98}},
                       "error": {"error": "private failure"}, "bad_request": {"requestId": "other"},
                       "invalid": []}.get(fault, {"orderID": 99, "private": "private failure"})
        reply = Response()
        reply.status_code = 200
        reply._content = json.dumps(payload).encode()
        return reply

    monkeypatch.setattr(api, "load_config", lambda: api.EtoroConfig(api_key="k", user_key="u"))
    api.set_client_factory(lambda cfg: api.EtoroClient(cfg, transport=transport))
    try:
        result = json.loads(TradingCancelOrderTool().execute(
            connection="etoro-live-trade", order_id="99", symbol="18" if fault == "wrong_symbol" else "17"))
    finally:
        api.set_client_factory(None)
    assert "private failure" not in str((result, audit))
    if fault in (None, "unbound", "empty_ack"):
        assert len(deletes) == 1 and deletes[0].endswith("/orders/99") and len(reads) == 2
        assert result["cancel_state"] == "requested" and result["cancellation_confirmed"] is False
        assert audit[0].kind == "order_cancel_requested"
    elif fault in ("error", "mismatch", "bad_request", "timeout", "invalid"):
        assert len(deletes) == 1 and result["cancel_state"] == "unknown"
        assert audit[0].kind == "order_cancel_unconfirmed"
    else:
        assert not deletes and result["status"] == "blocked" and audit[0].outcome == "blocked"
