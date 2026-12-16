"""Broker inspection must not request credentials, trade or conflate environments."""

import json

import pytest

from src.trading.evidence import capability_evidence
from src.trading.profiles import BUILTIN_PROFILES


def _empty_read(stamp="2026-09-01T00:00:00+00:00"):
    return dict(last_success_at=stamp, position_count=0, priced_position_count=0,
                unpriced_position_count=0, priced_value_usd=0)


def test_every_profile_and_operation_is_separate(tmp_path, monkeypatch):
    from src.tools.trading_connector_tool import TradingConnectionsTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    rows = capability_evidence()
    assert len(rows) == len(BUILTIN_PROFILES)
    for profile, row in zip(BUILTIN_PROFILES, rows, strict=True):
        assert (row["profile_id"], row["environment"], row["transport"]) == (
            profile.id, profile.environment, profile.transport
        )
        assert [op["name"] for op in row["operations"] if op["declared"]] == list(profile.capabilities)
        assert not row["portfolio_reads"]
        for op in row["operations"]:
            assert not op["broker_verified"]
            assert op["handler"], (profile.id, op)
    profile = "robinhood-live-mcp"
    result = json.loads(TradingConnectionsTool().execute(evidence_for=profile))
    assert result["evidence"] == next(row for row in rows if row["profile_id"] == profile)
    assert not (tmp_path / "portfolio" / "portfolio.sqlite3").exists()


def test_scoped_observations_do_not_transfer_to_live_or_rebound_accounts(tmp_path, monkeypatch):
    from dataclasses import replace
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.store import PortfolioStore
    from src.portfolio.service import PortfolioService, PORTFOLIO_VALUATION_VERSION

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    registry = settings.connection_store
    profile = "ibkr-paper-local"
    connection = registry.create("demo", profile, "demo")
    settings.save({"sources": [{"connection_id": "demo", "label": "Demo"}]})
    store = PortfolioStore()
    sample = {
        "snapshot_id": "demo", "created_at": "2026-09-01T00:00:00+00:00", "complete": True,
        "valuation_version": PORTFOLIO_VALUATION_VERSION, "totals": {"usd": 0, "cny": 0}, "positions": [],
        "accounts": [{"source_id": "demo", "profile_id": profile, "binding_key": connection.binding_key,
                      "status": "ok", "broker": "ibkr", "environment": "paper", **_empty_read()}],
    }
    store.save_snapshot(sample)
    assert not capability_evidence(profile)[0]["portfolio_reads"]
    sample["accounts"][0]["read_origin"] = "injected"
    store.save_snapshot(dict(sample, snapshot_id="fixture"))
    assert not capability_evidence(profile)[0]["portfolio_reads"]
    sample["accounts"][0]["read_origin"] = "connector"
    sample["accounts"][0]["observed_account_key"] = "observed"
    store.save_snapshot(dict(sample, snapshot_id="observed"))
    assert capability_evidence(profile)[0]["portfolio_reads"][0]["result"] == "read"
    assert not capability_evidence("ibkr-live-local-readonly")[0]["portfolio_reads"]
    service = PortfolioService(store, settings_store=settings)
    assert service.snapshot_by_id("observed")
    registry.save(replace(connection, endpoint={"host": "127.0.0.1", "port": 4100}))
    assert not capability_evidence(profile)[0]["portfolio_reads"]
    assert service.snapshot_by_id("observed") is None
    assert service.latest() is None
    assert not service.history()


def test_account_selection_invalidates_read_evidence(tmp_path, monkeypatch):
    from src.trading.connections import ConnectionStore

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    registry = ConnectionStore()
    registry.create("robin", "robinhood-live-mcp-readonly", "robin")
    before = registry.select_account("robin", "A0001")
    after = registry.select_account("robin", "B0002")
    assert before.binding_key != after.binding_key
    assert after.binding_key == registry.get("robin").binding_key


def test_mixed_real_and_simulated_sources_fail_before_io(tmp_path, monkeypatch):
    import pytest
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PortfolioService

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.create("real", "ibkr-live-local-readonly", "Live")
    settings.connection_store.create("demo", "ibkr-paper-local", "Paper")
    mixed = {"sources": [{"connection_id": name} for name in ("demo", "real")]}
    with pytest.raises(ValueError, match="separately"):
        settings.save(mixed)
    # A pre-existing mixed file must still be rejected before FX or broker I/O.
    settings.path.write_text(json.dumps(mixed))
    service = PortfolioService(settings_store=settings, fx_fetcher=lambda: pytest.fail("no FX requests"))
    with pytest.raises(RuntimeError, match="separately"):
        service.refresh()


def test_paper_routes_and_disabled_etoro_operations_are_explicit(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    rows = {row["profile_id"]: row for row in capability_evidence()}
    assert {r["connector"] for r in rows.values() if r["local_orders"]} == {
        "longbridge", "upbit", "shoonya", "zerodha", "dhan"
    }
    assert all(r["environment"] == "paper" and not r["readonly"] for r in rows.values() if r["local_orders"])
    order_reads = {op["name"]: op["handler"] for op in rows["longbridge-paper-trade"]["operations"]}
    assert order_reads["orders.read"] == "simulated_orders"
    for op in ("positions.edit", "orders.cancel_close"):
        assert op not in {entry["name"] for entry in rows["etoro-live-trade"]["operations"]}
        assert op in {entry["name"] for entry in rows["etoro-paper-trade"]["operations"]}


def test_rebinding_and_returning_during_refresh_cannot_publish_mixed_read(tmp_path, monkeypatch):
    from dataclasses import replace
    from decimal import Decimal
    import pytest
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PortfolioService

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    registry = settings.connection_store
    original = registry.create("paper", "ibkr-paper-local", "Paper")
    settings.save({"sources": [{"connection_id": "paper"}]})
    calls = []

    def account(profile):
        calls.append(profile)
        other = registry.save(replace(original, endpoint={"host": "localhost", "port": 4002}))
        registry.save(replace(other, endpoint=None))
        return {"summary": [{"tag": "NetLiquidation", "value": "1000", "currency": "USD"}]}

    service = PortfolioService(
        settings_store=settings, get_account=account, get_positions=lambda _: pytest.fail("mixed read"),
        fx_fetcher=lambda: (Decimal("7"), Decimal("7.8"), "2026-09-01T00:00:00+00:00"),
    )
    monkeypatch.setattr(service, "_publish_weight_changes", lambda *_: pytest.fail("mixed notification"))
    with pytest.raises(RuntimeError, match="Refresh again"):
        service.refresh()
    assert calls == [original.profile_id]
    assert registry.get("paper").binding_key != original.binding_key
    assert service.store.latest() is None
    assert not capability_evidence(original.profile_id)[0]["portfolio_reads"]


def test_credential_replacement_hides_reads_and_never_falls_back(tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    import pytest
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PORTFOLIO_VALUATION_VERSION, PortfolioService
    from src.trading import connections, service
    from src.trading.profiles import profile_by_id

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    registry = settings.connection_store
    monkeypatch.setattr(connections, "ConnectionStore", lambda: registry)
    profile = profile_by_id("alpaca-live-sdk-readonly")
    original = registry.create("main", profile.id, "Main")
    settings.save({"sources": [{"connection_id": "main"}]})
    portfolio = PortfolioService(settings_store=settings)
    from src.portfolio.compatibility import profile_compatibility
    row = dict(source_id="main", profile_id=profile.id, binding_key=original.binding_key,
               portfolio_compatibility=profile_compatibility(profile),
               status="ok", broker="alpaca", environment="live", read_origin="connector", **_empty_read())
    sample = dict(snapshot_id="before", created_at="2026-09-01T00:00:00+00:00", complete=True,
                  valuation_version=PORTFOLIO_VALUATION_VERSION, totals={"usd": 0, "cny": 0},
                  positions=[], accounts=[row])
    portfolio.store.save_snapshot(dict(sample, snapshot_id="unidentified"))
    assert not capability_evidence(profile.id)[0]["portfolio_reads"]
    assert not portfolio.latest()
    row["observed_account_key"] = "observed"
    portfolio.store.save_snapshot(sample)
    assert capability_evidence(profile.id)[0]["portfolio_reads"]
    assert portfolio.latest()
    registry.save_credentials(original, {"api_key": " "})
    assert original.binding_key == registry.get("main").binding_key

    module = SimpleNamespace(build_config=lambda *_: "legacy")
    monkeypatch.setattr(registry.credentials, "load", lambda *_: {})
    assert service._sdk_config(profile, module, {"connection_id": "main"}) == "legacy"

    def fail(*_):
        raise RuntimeError("vault unavailable")

    monkeypatch.setattr(registry.credentials, "save", fail)
    with pytest.raises(RuntimeError, match="vault unavailable"):
        registry.save_credentials(original, {"api_key": "example"})
    pending = registry.get("main")
    assert pending.credentials_pending
    with pytest.raises(ValueError, match="incomplete"):
        service._sdk_config(profile, module, {"connection_id": "main"})
    assert not capability_evidence(profile.id)[0]["portfolio_reads"]
    assert not portfolio.latest()
    assert not portfolio.snapshot_by_id("before")

    monkeypatch.setattr(registry.credentials, "save", lambda *_: None)
    registry.save_credentials(pending, {"api_key": "example", "secret_key": "example"})
    saved = registry.get("main")
    assert saved.vault_bound and saved.binding_key not in {original.binding_key, pending.binding_key}
    with pytest.raises(ValueError, match="Reload"):
        registry.save(replace(original, label="stale"))
    assert registry.save(replace(saved, label="new")).binding_key == saved.binding_key
    assert not portfolio.history()
    assert not capability_evidence(profile.id)[0]["portfolio_reads"]
    for load in (lambda *_: {}, fail):
        monkeypatch.setattr(registry.credentials, "load", load)
        with pytest.raises(ValueError, match="Unlock"):
            service._sdk_config(profile, module, {"connection_id": "main"})


def test_public_observations_are_dated_readonly_and_do_not_verify_accounts(tmp_path, monkeypatch):
    from datetime import datetime
    from src.tools.trading_connector_tool import TradingConnectionsTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    rows = capability_evidence()
    observed = set()
    for profile in rows:
        for op in profile["operations"]:
            if receipt := op["public_read"]:
                assert profile["readonly"] and op["declared"] and op["handler"]
                assert not op["broker_verified"] and not profile["portfolio_reads"]
                assert datetime.fromisoformat(receipt["at"]).tzinfo
                fields = {"at", "client", "symbol", "source_match", "client_match"}
                if op["name"] != "instruments.search":
                    fields.add("market_at")
                    market = datetime.fromisoformat(receipt["market_at"])
                    assert 0 <= (datetime.fromisoformat(receipt["at"]) - market).total_seconds() < 86400
                    if op["name"] == "history.read":
                        fields.add("bar_opens")
                        assert receipt["bar_opens"][-1] == receipt["market_at"]
                        assert market.hour == (16 if profile["connector"] == "okx" else 0)
                assert set(receipt) == fields
                assert isinstance(receipt["source_match"], bool)
                observed.add((profile["profile_id"], op["name"]))
    assert observed == {
        (venue + suffix, operation)
        for venue in ("alpaca", "binance", "okx", "upbit")
        for suffix in ("-paper-sdk", "-live-sdk-readonly")
        for operation in ("quotes.read", "history.read")
    } | {(venue + suffix, "instruments.search") for venue in ("binance", "dhan", "kis", "okx", "shoonya", "upbit", "zerodha")
         for suffix in ("-paper-sdk", "-live-sdk-readonly")} | {("mstock-live-rest-readonly", "instruments.search")}
    result = json.loads(TradingConnectionsTool().execute(evidence_for="okx-live-sdk-readonly"))
    assert result["evidence"] == next(row for row in rows if row["profile_id"] == "okx-live-sdk-readonly")


def test_changed_or_missing_public_client_and_adapter_are_explicit(monkeypatch, tmp_path):
    from importlib.metadata import PackageNotFoundError
    from src.trading import evidence

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(evidence, "public_source_hash", lambda connector: "different")
    monkeypatch.setattr(evidence, "version", lambda package: "0.0.0")

    def quote():
        [profile] = capability_evidence("okx-paper-sdk")
        return next(op["public_read"] for op in profile["operations"] if op["name"] == "quotes.read")

    assert quote()["source_match"] is False and quote()["client_match"] is False

    def missing(package):
        raise PackageNotFoundError(package)

    monkeypatch.setattr(evidence, "version", missing)
    assert quote()["client_match"] is None


def test_onboarding_checks_are_declared_reads_and_do_not_imply_access(tmp_path, monkeypatch):
    from importlib.metadata import PackageNotFoundError
    from src.trading import evidence

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    calls = []

    def installed(package):
        calls.append(package)
        if package == "kiteconnect":
            raise PackageNotFoundError(package)
        if package == "ccxt":
            raise OSError("metadata unreadable")
        return "2.0.1"

    monkeypatch.setattr(evidence, "version", installed)
    rows = {r["profile_id"]: r for r in capability_evidence()}
    assert len(calls) == len(set(calls))
    for row in rows.values():
        check = row["test_operation"]
        assert check in {"positions.read", "account.read", "quotes.read"}
        assert any(op["name"] == check and op["declared"] and op["handler"] for op in row["operations"])
        assert all(not op["broker_verified"] for op in row["operations"])
        assert bool(row["local_dependency"]) == (row["transport"] != "remote_mcp")
    assert rows["scalable-live-mcp-readonly"]["test_operation"] == "quotes.read"
    assert rows["zerodha-live-sdk-readonly"]["local_dependency"] == {
        "package": "kiteconnect", "status": "missing", "version": None,
    }
    assert rows["binance-paper-sdk"]["local_dependency"]["status"] == "unknown"
    assert rows["okx-live-sdk-readonly"]["local_dependency"] == {
        "package": "python-okx", "status": "present", "version": "2.0.1",
    }
    monkeypatch.setattr(evidence, "version", lambda _: "2.1")
    assert capability_evidence("zerodha-live-sdk-readonly")[0]["local_dependency"]["version"] == "2.1"


def test_recent_spot_pair_requirement_does_not_claim_authenticated_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    scoped = [(row, op) for row in capability_evidence() for op in row["operations"] if op.get("execution_scope") == "recent_spot_pair"]
    assert {row["profile_id"] for row, _ in scoped} == {
        "binance-paper-sdk", "binance-live-sdk-readonly", "binance-paper-trade", "binance-live-trade",
    }
    for row, op in scoped:
        assert op["name"] == "orders.read" and op["execution_scope"] == "recent_spot_pair"
        assert not op["broker_verified"] and not op["public_read"]


def test_upbit_execution_scope_is_never_private_verification(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    scoped = [(row, op) for row in capability_evidence() for op in row["operations"]
              if op.get("execution_scope") == "upbit_order_totals"]
    assert {row["profile_id"] for row, _ in scoped} == {
        "upbit-paper-sdk", "upbit-live-sdk-readonly", "upbit-paper-trade",
    }
    for _, op in scoped:
        assert op["name"] == "orders.read"
        assert not op["broker_verified"] and not op["public_read"]


def test_mt5_pending_scope_is_limited_to_order_reads(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    scoped = [(row, op) for row in capability_evidence() for op in row["operations"]
              if op.get("execution_scope") == "mt5_pending_lots"]
    assert {row["profile_id"] for row, _ in scoped} == {
        "mt5-paper-sdk", "mt5-paper-trade", "mt5-live-sdk-readonly", "mt5-live-trade",
    }
    assert all(op["name"] == "orders.read" and not op["broker_verified"] for _, op in scoped)


def test_us_stock_reserve_scope_is_specific_to_equity_orders(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    scoped = [(row, op) for row in capability_evidence() for op in row["operations"]
              if op.get("execution_scope") == "us_stock_limit_buys"]
    assert {row["profile_id"] for row, _ in scoped} == {
        p.id for p in BUILTIN_PROFILES if p.connector in ("tiger", "futu", "alpaca") and "orders.read" in p.capabilities
    }
    assert all(op["sell_scope"] == "covered_stock_limits" for _, op in scoped)
    assert all(op["name"] == "orders.read" and not op["broker_verified"] for _, op in scoped)


def test_cancel_receipts_are_only_adapter_checks():
    scopes = {
        row["profile_id"]: (op["name"], op["cancel_scope"], op["cancel_receipt"], op["broker_verified"])
        for row in capability_evidence() for op in row["operations"] if "cancel_scope" in op
    }
    assert scopes.pop("kis-paper-trade") == ("orders.cancel", "request_only", "ODNO + KRX_FWDG_ORD_ORGNO", False)
    for env in ("paper", "live"):
        assert scopes.pop(f"mt5-{env}-trade") == (
            "orders.cancel", "pending_only", "TRADE_RETCODE_DONE + request.action + request.order", False,
        )
    assert scopes == {
        f"{broker}-{env}-trade": ("orders.cancel", "request_only", receipt, False)
        for broker, receipt in (("tiger", "id"), ("futu", "order_id + trd_env"), ("okx", "ordId + sCode"),
                                ("alpaca", "DELETE"), ("etoro", "DELETE"))
        for env in ("paper", "live")
    }


def test_only_latest_compatible_unambiguous_account_reads_count(tmp_path, monkeypatch):
    from src.portfolio.compatibility import profile_compatibility
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PORTFOLIO_VALUATION_VERSION, PortfolioService
    from src.trading.profiles import profile_by_id

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    profile = profile_by_id("alpaca-live-sdk-readonly")
    connection = settings.connection_store.create("main", profile.id, "Main")
    settings.save({"sources": [{"connection_id": "main"}]})
    portfolio = PortfolioService(settings_store=settings)
    account = dict(source_id="main", profile_id=profile.id, binding_key=connection.binding_key,
                   portfolio_compatibility=profile_compatibility(profile), observed_account_key="observed",
                   status="ok", broker="alpaca", environment="live", read_origin="connector", **_empty_read())

    def observe(identifier, accounts, version=PORTFOLIO_VALUATION_VERSION):
        portfolio.store.save_snapshot(dict(
            snapshot_id=identifier, created_at="2026-09-01T00:00:00+00:00",
            complete=all(row["status"] == "ok" for row in accounts), valuation_version=version,
            totals={"usd": 0, "cny": 0}, positions=[], accounts=accounts,
        ))
        return [entry["result"] for entry in capability_evidence(profile.id)[0]["portfolio_reads"]]

    assert observe("duplicate_first", [account, account]) == []
    assert portfolio.store.latest_successful_source("main") is None
    assert observe("old_first", [account], PORTFOLIO_VALUATION_VERSION - 1) == []
    assert portfolio.store.latest_successful_source("main") is None
    assert observe("current", [account]) == ["read"]
    original = settings.path.read_bytes()
    for key in ("include_cash", "enabled"):
        settings.path.write_text(json.dumps({"sources": [{"connection_id": "main", key: "false"}]}))
        result, = capability_evidence(profile.id)
        assert not result["portfolio_readable"] and not result["portfolio_reads"]
    settings.path.write_bytes(original)
    for index, raw in enumerate((1, "false", None)):
        identifier = f"invalid_cash_{index}"
        assert observe(identifier, [dict(account, include_cash=raw)]) == []
        assert portfolio.snapshot_by_id(identifier) is None
        assert portfolio.latest() is None
    assert observe("restored", [account]) == ["read"]
    assert observe("legacy", [account], PORTFOLIO_VALUATION_VERSION - 1) == []
    assert portfolio.latest() is None
    assert observe("legacy_adapter", [dict(account, portfolio_compatibility={"contract_version": 0})]) == []
    assert portfolio.latest() is None
    failed = dict(account, status="error", observed_account_key=None, portfolio_compatibility=None)
    assert observe("ambiguous", [account, failed]) == []
    assert portfolio.latest() is None
    assert portfolio.snapshot_by_id("current") is None
    assert portfolio.history() == []
    assert observe("ambiguous_success", [account, account]) == []
    assert portfolio.snapshot_by_id("ambiguous_success") is None
    assert observe("failed_with_identity", [dict(account, status="error")]) == ["refresh_failed"]
    assert portfolio.snapshot_by_id("current") is None
    assert observe("failed", [failed]) == ["refresh_failed"]
    assert observe("recovered", [account]) == ["read"]
    source = settings.load().sources[0]
    assert portfolio._failed_account(source, profile.id, profile, {})["last_success_at"]
    assert observe("fixture", [dict(account, read_origin="injected")]) == []
    assert portfolio._failed_account(source, profile.id, profile, {})["last_success_at"] is None
    assert observe("back", [account]) == ["read"]
    assert portfolio.latest()["snapshot_id"] == "back"
    assert [point["id"] for point in portfolio.history()] == ["back"]


def test_toss_execution_totals_are_not_private_verification():
    profile, = capability_evidence("toss-live-sdk-readonly")
    assert profile["readonly"]
    orders, = [op for op in profile["operations"] if op.get("execution_scope")]
    assert orders["name"] == "orders.read" and orders["execution_scope"] == "toss_order_totals"
    assert not orders["broker_verified"] and not orders["public_read"]


def test_read_observations_isolate_missing_or_ambiguous_connections(tmp_path, monkeypatch):
    from src.portfolio.config import PortfolioSettingsStore, CONFIG_FILENAME
    from src.portfolio.store import PortfolioStore
    from src.portfolio.service import PORTFOLIO_VALUATION_VERSION

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    registry = settings.connection_store
    profile = "ibkr-paper-local"
    connections = [registry.create(name, profile, name) for name in ("old", "current")]
    settings.save({"sources": [{"connection_id": c.id} for c in connections]})
    PortfolioStore().save_snapshot({
        "snapshot_id": "two", "created_at": "2026-09-01T00:00:00+00:00", "complete": True,
        "valuation_version": PORTFOLIO_VALUATION_VERSION, "totals": {"usd": 0, "cny": 0}, "positions": [],
        "accounts": [
            dict(source_id=c.id, profile_id=profile, binding_key=c.binding_key, status="ok",
                 broker="ibkr", environment="paper", read_origin="connector", observed_account_key=c.id, **_empty_read())
            for c in connections
        ],
    })

    def observed():
        result = capability_evidence(profile)[0]
        assert result["portfolio_readable"]
        assert not any(op["broker_verified"] for op in result["operations"])
        return [row["connection_id"] for row in result["portfolio_reads"]]

    assert observed() == ["old", "current"]
    with PortfolioStore()._connect() as db:
        db.execute("""UPDATE portfolio_snapshots SET payload=json_set(payload,'$.accounts[0].position_count',3)""")
        db.commit()
        assert observed() == ["current"]
        db.execute("""UPDATE portfolio_snapshots SET payload=json_set(payload,'$.accounts[0].position_count',0)""")
    registry._write(connections[1:])
    assert observed() == ["current"]
    registry._write([connections[0], *connections])
    assert observed() == ["current"]
    registry._write(connections)
    path = tmp_path / CONFIG_FILENAME
    config = json.loads(path.read_text())
    config["sources"].append(dict(config["sources"][0], enabled=False))
    path.write_text(json.dumps(config))
    assert observed() == ["current"]
    registry.path.write_text("not json")
    result = capability_evidence(profile)[0]
    assert not result["portfolio_readable"] and not result["portfolio_reads"]


def test_market_receipts_reject_stale_future_and_wrong_session_clocks(monkeypatch):
    from pathlib import Path
    from src.trading import evidence

    path = Path(evidence.__file__).with_name("public_reads.json")
    rows = json.loads(path.read_text())
    target = next(row for row in rows if row["profile_id"] == "okx-paper-sdk" and row["operation"] == "history.read")
    target["at"] = "2026-12-10T15:59:59Z"
    key = ("okx-paper-sdk", "okx", "paper", "broker_sdk", "history.read")
    original = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda p, **kw: json.dumps(rows) if p == path else original(p, **kw))
    monkeypatch.setattr(evidence, "public_source_hash", lambda _: "different")

    def reads():
        return evidence._public_reads(lambda _: {"version": None})

    target["bar_opens"] = [f"2026-12-{day:02}T16:00:00+00:00" for day in (7, 8, 9)]
    target["market_at"] = "2026-12-10T00:00:00+08:00"
    assert reads()[key]["market_at"] == "2026-12-09T16:00:00+00:00"
    for stamp in (None, 0, "?", "2026-12-09T16:00:00", "2026-12-10T00:00:00Z",
                  "2026-12-10T16:00:00Z", "2026-12-08T16:00:00Z"):
        target["market_at"] = stamp
        assert key not in reads()
    target["at"] = "2026-12-10T16:00:00Z"
    target["market_at"] = "2026-12-09T16:00:00Z"
    assert key not in reads()
    target["market_at"] = target["at"]
    assert key not in reads()
    opens = [f"2026-12-{day:02}T16:00:00+00:00" for day in (8, 9, 10)]
    for invalid in (None, opens[1:], opens[::-1], [opens[0], opens[0], opens[-1]]):
        target["bar_opens"] = invalid
        assert key not in reads()
    target["bar_opens"] = opens
    target["failure"] = "history_count=1/3"
    assert key not in reads()
    del target["failure"]
    assert reads()[key]["bar_opens"] == opens
    quote = next(row for row in rows if row["profile_id"] == "upbit-live-sdk-readonly" and row["operation"] == "quotes.read")
    quote["market_at"] = "2099-01-01T00:00:00Z"
    assert len(reads()) == len(rows) - 1


@pytest.mark.parametrize("broker", ["dhan", "shoonya", "zerodha", "longbridge"])
def test_local_pending_orders_are_isolated_and_cancel_once(broker, tmp_path, monkeypatch):
    from src.trading import service

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    pid = broker + "-paper-trade"
    rows = {row["profile_id"]: row for row in capability_evidence()}
    assert rows[pid]["local_pending_orders"]
    assert not rows["upbit-paper-trade"]["local_pending_orders"]
    assert "orders.cancel" not in {op["name"] for op in rows["upbit-paper-trade"]["operations"]}
    assert next(op for op in rows[pid]["operations"] if op["name"] == "orders.read")["handler"] == "simulated_orders"
    module = service._sdk_module(broker)
    monkeypatch.setattr(module, "get_open_orders", lambda *a, **k: pytest.fail("broker read"))
    local = service.get_open_orders(pid)
    assert local["open_orders"] == [] and not local.get("paper_reads_unverified")
    assert not (tmp_path / "paper").exists()
    def place():
        return service.place_order("RELIANCE", pid, side="buy", quantity=10, order_type="limit", limit_price=25)

    first, second = place(), place()
    assert first["order_status"] == second["order_status"] == "simulated_pending"
    # Direct callers may construct config objects without going through the
    # validated mapping. An unknown token must not inherit a Paper book.
    from dataclasses import replace
    unknown = replace(module.build_config({"profile": "paper"}, {}), profile="unknown")
    assert module.simulated_orders(unknown)["status"] == "error"
    assert module.cancel_order(unknown, first["order_id"])["status"] == "error"
    assert module.place_order(unknown, symbol="RELIANCE", side="buy", quantity=10)["status"] == "error"
    oid = first["order_id"]
    assert second["order_id"] != oid
    assert service.cancel_order("PAPER-invented", pid)["status"] == "error"
    assert service.cancel_order(oid, pid, symbol="OTHER")["status"] == "error"
    other = "shoonya-paper-trade" if broker == "dhan" else "dhan-paper-trade"
    assert service.cancel_order(oid, other)["status"] == "error"
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "other"))
    assert service.cancel_order(oid, pid)["status"] == "error"
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    book = service.get_open_orders(pid, include_executions=True)
    assert not book["executions"]
    from cli.commands.connectors import cmd_connector_orders, common
    with common.console.capture() as capture:
        assert cmd_connector_orders(pid, include_executions=True) == 0
    output = " ".join(capture.get().split())
    assert oid in output and "No fills or expiry" in output
    assert [o["order_id"] for o in book["open_orders"]] == [oid, second["order_id"]]
    assert service.cancel_order(oid, pid, symbol="reliance")["order_status"] == "simulated_cancelled"
    assert service.cancel_order(oid, pid)["status"] == "error"
    assert [o["order_id"] for o in service.get_open_orders(pid)["open_orders"]] == [second["order_id"]]


@pytest.mark.parametrize("broker", ["dhan", "shoonya", "zerodha"])
@pytest.mark.parametrize("invalid", [
    {"notional": 15000}, {"order_type": "limit", "limit_price": float("nan")},
    {"order_type": "stop"}, {"limit_price": 1}, {"time_in_force": "ioc"},
])
def test_invalid_local_instructions_leave_no_pending_receipt(broker, invalid, tmp_path, monkeypatch):
    from src.trading import service

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    module = service._sdk_module(broker)
    config = module.build_config({"profile": "paper"}, {})
    result = module.place_order(config, symbol="RELIANCE", side="buy", quantity=10, **invalid)
    assert result["status"] == "error" and not (tmp_path / "paper").exists()


def test_local_ibkr_fills_do_not_imply_remote_or_private_verification(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    pairs = [(row, op) for row in capability_evidence() for op in row["operations"]
             if op.get("execution_scope") == "ibkr_session_fills"]
    assert {row["profile_id"] for row, _ in pairs} == {"ibkr-live-local-readonly", "ibkr-paper-local"}
    for row, op in pairs:
        assert row["transport"] == "local_tws" and row["readonly"]
        assert op["name"] == "orders.read" and op["declared"] and op["handler"]
        assert not op["broker_verified"] and not op["public_read"]


def test_fallback_read_evidence_does_not_outlive_the_file(tmp_path, monkeypatch):
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PortfolioService
    from src.trading.connectors.ibkr import local

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    profile = "ibkr-paper-local"
    original = settings.connection_store.create("demo", profile, "demo")
    settings.save({"sources": [{"connection_id": "demo"}]})
    local.save_config(local.IBKRLocalConfig(account="DU123"))
    monkeypatch.setattr(local, "get_account_snapshot", lambda cfg: {
        "account": cfg.account, "summary": [{"tag": "NetLiquidation", "value": "250", "currency": "USD"}],
    })
    monkeypatch.setattr(local, "get_positions", lambda cfg: {"account": cfg.account, "positions": []})
    from io import BytesIO
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.portfolio_routes import register_portfolio_routes
    from src.tools.portfolio_tool import PortfolioSummaryTool

    monkeypatch.setattr("src.portfolio.service._now", lambda: "2025-01-02T17:00:00Z")

    def rates(request, **kwargs):
        assert request.full_url.startswith("https://api.frankfurter.dev/")
        return BytesIO(b'{"base":"USD","amount":1,"date":"2025-01-02","rates":{"EUR":0.9,"CNY":7,"HKD":8}}')

    monkeypatch.setattr("urllib.request.urlopen", rates)
    app = FastAPI()
    register_portfolio_routes(app)
    client = TestClient(app)
    portfolio = PortfolioService(settings_store=settings)
    observed = portfolio.refresh()
    pinned = {"snapshot_id": observed["snapshot_id"]}
    assert json.loads(PortfolioSummaryTool().execute(**pinned))["status"] == "ok"
    assert client.get("/api/portfolio/history").json()["history"][0]["id"] == pinned["snapshot_id"]
    assert observed["complete"]
    assert capability_evidence(profile)[0]["portfolio_reads"]
    assert str(local.config_path()) not in json.dumps(observed)
    assert "fallback_settings_digest" not in original.to_dict()
    local.save_config(local.IBKRLocalConfig(account="DU456"))
    assert client.get("/api/portfolio").json()["status"] == "empty"
    assert client.get("/api/portfolio/history").json()["history"] == []
    assert json.loads(PortfolioSummaryTool().execute(**pinned))["error_code"] == "snapshot_not_found"
    assert not capability_evidence(profile)[0]["portfolio_reads"]
    assert not portfolio.latest()
    assert portfolio.refresh()["complete"]
    assert capability_evidence(profile)[0]["portfolio_reads"]
    assert portfolio.snapshot_by_id(observed["snapshot_id"]) is None


def test_vault_connection_does_not_inherit_legacy_file_revision(tmp_path, monkeypatch):
    from src.trading.connections import ConnectionStore
    from src.trading.connectors.alpaca import sdk

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    registry = ConnectionStore()
    connection = registry.create("main", "alpaca-live-sdk-readonly", "Main")
    monkeypatch.setattr(registry.credentials, "save", lambda *_: None)
    registry.save_credentials(connection, {"api_key": "example", "secret_key": "example"})
    pinned = registry.get("main").binding_key
    sdk.config_path().write_text("{}")
    assert registry.get("main").binding_key == pinned


def test_alpaca_tap_switch_retires_portfolio_evidence_and_stops_split_reads(tmp_path, monkeypatch):
    from io import BytesIO
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PortfolioService
    from src.trading import tap_forward
    from src.trading.credentials import CredentialStore

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("TAP_PROXY_URL", "https://fixture.invalid")
    monkeypatch.setenv("TAP_AGENT_KEY", "fixture-proxy-secret")
    monkeypatch.setenv("TAP_ALPACA_CREDENTIAL", "fixture-one")
    monkeypatch.setattr(CredentialStore, "load", lambda *_: {})
    profile = "alpaca-live-sdk-readonly"
    settings = PortfolioSettingsStore()
    settings.connection_store.create("test", profile, "Test")
    settings.save({"sources": [{"connection_id": "test"}]})
    calls = []
    switch = False
    alternate = False

    def replay(method, url, headers, data, timeout):
        assert method == "POST" and url == "https://fixture.invalid/forward"
        assert headers["X-TAP-Method"] == "GET"
        target = headers["X-TAP-Target"]
        calls.append(target)
        if target.endswith("/account"):
            if switch:
                monkeypatch.setenv("TAP_ALPACA_CREDENTIAL", "fixture-three")
            mismatch = alternate and len(calls) > 1 and calls[-2].endswith("/positions")
            return 200, json.dumps(dict(account_number="test-2" if mismatch else "test-1", currency="USD", status="ACTIVE", cash="100", equity="100"))
        assert target.endswith("/positions")
        return 200, "[]"

    monkeypatch.setattr("src.portfolio.service._now", lambda: "2025-01-02T17:00:00Z")

    def rates(request, **kwargs):
        assert request.full_url.startswith("https://api.frankfurter.dev/")
        return BytesIO(b'{"base":"USD","amount":1,"date":"2025-01-02","rates":{"EUR":0.9,"CNY":7,"HKD":8}}')

    monkeypatch.setattr(tap_forward, "_http", replay)
    monkeypatch.setattr("urllib.request.urlopen", rates)
    portfolio = PortfolioService(settings_store=settings)
    first = portfolio.refresh()
    assert first["complete"] and first["totals"]["usd"] == 100
    assert capability_evidence(profile)[0]["portfolio_reads"][0]["result"] == "read"
    assert "fixture-" not in json.dumps(first)
    assert [url.rsplit("/", 1)[1] for url in calls] == ["account", "positions", "account"]
    # The capability view must agree with the saved live account identity.
    assert first["accounts"][0]["shadow_scope_proof"]
    with portfolio.store._connect() as db:
        original = db.execute("SELECT payload FROM portfolio_snapshots").fetchone()[0]
        for field in ("observed_account_key", "shadow_scope_proof"):
            db.execute("UPDATE portfolio_snapshots SET payload=json_set(?, ?, ?)",
                       (original, f"$.accounts[0].{field}", "a" * 64))
            db.commit()
            assert not capability_evidence(profile)[0]["portfolio_reads"], field
        db.execute("UPDATE portfolio_snapshots SET payload=json_remove(?, '$.accounts[0].shadow_scope_proof')",
                   (original,))
        db.commit()
        assert not capability_evidence(profile)[0]["portfolio_reads"]
        db.execute("UPDATE portfolio_snapshots SET payload=?", (original,))
        db.commit()
        assert capability_evidence(profile)[0]["portfolio_reads"]
        db.execute("DELETE FROM portfolio_shadow_scopes")
        db.commit()
        assert not capability_evidence(profile)[0]["portfolio_reads"]
    alternate = True
    failed = portfolio.refresh()
    assert not failed["complete"] and not failed["positions"]
    assert failed["accounts"][0]["error_code"] == "AccountIdentityConflict"
    assert failed["accounts"][0]["last_success_at"] is None
    assert "test-2" not in json.dumps(failed)
    assert capability_evidence(profile)[0]["portfolio_reads"][0]["result"] == "refresh_failed"
    alternate = False
    recovered = portfolio.refresh()
    assert recovered["complete"]
    assert portfolio.snapshot_by_id(first["snapshot_id"]) is None
    assert [r["id"] for r in portfolio.history()] == [recovered["snapshot_id"]]
    assert [r["snapshot_id"] for r in portfolio.store.report_candidates()] == [recovered["snapshot_id"]]
    assert len(portfolio.store.account_history(recovered, 20)["test"]) == 1
    calls.clear()
    monkeypatch.setenv("TAP_ALPACA_CREDENTIAL", "fixture-two")
    assert not capability_evidence(profile)[0]["portfolio_reads"]
    assert not portfolio.latest() and not portfolio.history()
    assert portfolio.snapshot_by_id(first["snapshot_id"]) is None
    switch = True
    with pytest.raises((ValueError, RuntimeError), match="changed"):
        portfolio.refresh()
    assert len(calls) == 1 and calls[-1].endswith("/account")
    assert not capability_evidence(profile)[0]["portfolio_reads"]


@pytest.mark.parametrize("broker,fields", [
    ("longbridge", ("app_key", "app_secret", "access_token")),
    ("etoro", ("api_key", "user_key")),
])
def test_environment_credential_change_retires_snapshot_and_evidence(tmp_path, monkeypatch, broker, fields):
    from dataclasses import replace
    from src.config.accessor import reset_env_config
    from src.portfolio.compatibility import profile_compatibility
    from src.trading.profiles import profile_by_id
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PortfolioService, PORTFOLIO_VALUATION_VERSION
    from src.trading.service import _sdk_module
    from src.trading.verification import settings_file_scope

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    profile = f"{broker}-live-sdk-readonly"
    settings = PortfolioSettingsStore()
    registry = settings.connection_store
    keys = [f"{broker}_{field}".upper() for field in fields]
    for key in keys:
        monkeypatch.setenv(key, "fixture-original")
    reset_env_config()
    try:
        connection = registry.create("demo", profile, "Demo")
        settings.save({"sources": [{"connection_id": "demo"}]})
        service = PortfolioService(settings_store=settings)
        vault = replace(connection, binding_revision="vault-example")
        pinned = vault.binding_key
        sample = {
            "snapshot_id": "observed", "created_at": "2026-12-15T00:00:00+00:00", "complete": True,
            "valuation_version": PORTFOLIO_VALUATION_VERSION, "totals": {"usd": 0, "cny": 0}, "positions": [],
            "accounts": [{"source_id": "demo", "profile_id": profile, "binding_key": connection.binding_key,
                          "portfolio_compatibility": profile_compatibility(profile_by_id(profile)),
                          "status": "ok", "broker": broker, "environment": "live",
                          "observed_account_key": "observed", "read_origin": "connector",
                          **_empty_read("2026-12-15T00:00:00+00:00")}],
        }
        service.store.save_snapshot(sample)
        reset_env_config()
        assert service.snapshot_by_id("observed")
        assert capability_evidence(profile)[0]["portfolio_reads"]
        assert "fixture-original" not in repr((settings_file_scope(profile), sample, connection.to_dict()))
        for key, field in zip(keys, fields, strict=True):
            monkeypatch.setenv(key, "fixture-replacement")
            reset_env_config()
            assert getattr(_sdk_module(broker).build_config(), field) == "fixture-replacement"
            assert not service.snapshot_by_id("observed")
            assert not service.history()
            assert not capability_evidence(profile)[0]["portfolio_reads"]
            assert replace(vault).binding_key == pinned
            monkeypatch.setenv(key, "fixture-original")
        for key in keys:
            monkeypatch.delenv(key)
        reset_env_config()
        assert not service.snapshot_by_id("observed")
    finally:
        reset_env_config()


def test_longbridge_broker_day_excludes_local_receipts(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    rows = [row for row in capability_evidence() if row["connector"] == "longbridge"]
    scopes = {}
    for row in rows:
        order, = [op for op in row["operations"] if op["name"] == "orders.read"]
        assert not order["broker_verified"]
        scopes[row["profile_id"]] = order.get("execution_scope")
    assert scopes == {"longbridge-paper-trade": None, "longbridge-paper-sdk": "longbridge_today",
                      "longbridge-live-sdk-readonly": "longbridge_today"}


@pytest.mark.parametrize("broker", ["dhan", "shoonya", "zerodha"])
def test_india_day_scope_excludes_local_receipts(tmp_path, monkeypatch, broker):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    scopes = {}
    for row in capability_evidence():
        if row["connector"] != broker:
            continue
        order, = [op for op in row["operations"] if op["name"] == "orders.read"]
        assert not order["broker_verified"]
        scopes[row["profile_id"]] = order.get("execution_scope")
    assert scopes == {f"{broker}-paper-trade": None, f"{broker}-paper-sdk": f"{broker}_today",
                      f"{broker}-live-sdk-readonly": f"{broker}_today"}


def test_okx_fill_window_is_scoped_to_order_reads(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    scoped = [(row, op) for row in capability_evidence() for op in row["operations"]
              if op.get("execution_scope") == "okx_recent_fills"]
    assert {row["profile_id"] for row, _ in scoped} == {
        "okx-paper-sdk", "okx-live-sdk-readonly", "okx-paper-trade", "okx-live-trade",
    }
    for _, op in scoped:
        assert op["name"] == "orders.read" and op["declared"]
        assert not op["broker_verified"] and op["public_read"] is None


def test_kis_daily_scope_does_not_verify_private_orders():
    profiles = [r for r in capability_evidence() if r["connector"] == "kis"]
    assert len(profiles) == 3
    for profile in profiles:
        order, = [op for op in profile["operations"] if op.get("execution_scope")]
        assert order["name"] == "orders.read" and order["execution_scope"] == "kis_order_totals"
        assert order["broker_verified"] is False


def test_tap_route_change_during_fx_stops_before_any_account_read(tmp_path, monkeypatch):
    from decimal import Decimal
    from src.portfolio.service import PortfolioService
    from src.trading import tap_forward

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("TAP_PROXY_URL", "https://fixture.invalid")
    monkeypatch.setenv("TAP_AGENT_KEY", "fixture-proxy-secret")
    monkeypatch.setenv("TAP_ALPACA_CREDENTIAL", "original")
    monkeypatch.setattr(tap_forward, "_http", lambda *a, **kw: pytest.fail("must reject before network"))

    def switch():
        monkeypatch.setenv("TAP_ALPACA_CREDENTIAL", "replacement")
        return Decimal("7"), Decimal("8"), "2026-12-01T00:00:00+00:00"

    portfolio = PortfolioService(fx_fetcher=switch)
    settings = portfolio.settings_store
    settings.connection_store.ensure("test", "alpaca-live-sdk-readonly", "Test")
    settings.save({"sources": [{"connection_id": "test"}]})
    with pytest.raises(RuntimeError, match="changed"):
        portfolio.refresh()
    assert portfolio.store.latest() is None


def test_secondary_listing_receipts_are_exact_and_never_transfer(monkeypatch, tmp_path):
    from pathlib import Path
    from src.trading import evidence
    from src.tools.trading_connector_tool import TradingConnectionsTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    expected = {broker + suffix: "247540.KQ" if broker == "kis" else "500325.BO"
                for broker in ("kis", "dhan", "shoonya", "zerodha")
                for suffix in ("-paper-sdk", "-live-sdk-readonly")}
    expected["mstock-live-rest-readonly"] = "500325.BO"
    seen = {}
    for profile in capability_evidence():
        for op in profile["operations"]:
            if additional := op.get("additional_public_reads"):
                receipt, = additional
                assert profile["readonly"] and op["declared"] and op["name"] == "instruments.search"
                assert not op["broker_verified"] and op["public_read"]["symbol"] != receipt["symbol"]
                seen[profile["profile_id"]] = receipt["symbol"]
                assert json.loads(TradingConnectionsTool().execute(evidence_for=profile["profile_id"]))["evidence"] == profile
    assert seen == expected
    path = Path(evidence.__file__).with_name("public_reads.json")
    rows = json.loads(path.read_text())
    read = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda p, **kw: json.dumps(rows) if p == path else read(p, **kw))
    target = next(row for row in rows if row["profile_id"] == "kis-paper-sdk" and row["symbol"] == "247540.KQ")
    saved = target.copy()
    for change in ({"symbol": "247540.KS"}, {"operation": "account.read"}, {"environment": "live"}, {}):
        target.update(saved | change)
        if not change:
            rows.append(saved)
        profile, = capability_evidence("kis-paper-sdk")
        assert not any(op.get("additional_public_reads") for op in profile["operations"])
        assert [op["public_read"]["symbol"] for op in profile["operations"] if op["public_read"]] == ["005930.KS"]


def test_public_probe_rejects_bad_volume_and_cross_market_tokens():
    from pathlib import Path
    import runpy
    from src.trading.profiles import profile_by_id

    valid = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_valid"]

    def envelope(profile):
        return dict(profile_id=profile.id, environment=profile.environment, transport=profile.transport,
                    connector=profile.connector, status="ok")

    profile = profile_by_id("okx-paper-sdk")
    bars = [dict(time=str(1699977600000 + i * 86400000), open=1, high=1, low=1, close=1, volume=0) for i in range(3)]
    data = dict(envelope(profile), period="1d", symbol="BTC-USDT", bars=bars, requested_limit=3, returned_count=3)
    assert valid(data, profile, "BTC-USDT", "history.read")
    bars[1]["close"] = "1.00000000000000001"
    assert not valid(data, profile, "BTC-USDT", "history.read")
    bars[1]["close"] = "1.00000000000000000"
    assert valid(data, profile, "BTC-USDT", "history.read")
    for volume in (None, -1, "-1e-400", True, "NaN", "Infinity"):
        bars[1]["volume"] = volume
        assert not valid(data, profile, "BTC-USDT", "history.read")
    profile = profile_by_id("zerodha-paper-sdk")
    row = dict(symbol="500325.BO", exchange="BSE", market="india_equity", series="EQ",
               instrument_token="128083204", exchange_token="500325", native_symbol="RELIANCE")
    data = dict(envelope(profile), query=row["symbol"], instruments=[row])
    assert valid(data, profile, row["symbol"], "instruments.search")
    row["exchange_token"] = "2885"
    assert not valid(data, profile, row["symbol"], "instruments.search")


def test_public_probe_requires_the_actual_market_request_before_issuing_evidence():
    from pathlib import Path
    import runpy
    import httpx
    from src.trading.profiles import profile_by_id

    probe = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_PublicTransport"]
    paper = profile_by_id("binance-paper-sdk")
    base = "https://testnet.binance.vision/api/v3/"
    quote = base + "ticker/24hr?symbol=BTCUSDT"
    calls = []

    def deliver(request):
        calls.append(request.url)
        return httpx.Response(200, json={})

    for url, headers in (
        (quote.replace("testnet.binance.vision", "api.binance.com"), {}),
        (quote.replace("BTCUSDT", "ETHUSDT"), {}),
        (quote + "&signature=fixture", {}),
        (quote, {"X-MBX-APIKEY": "fixture"}),
        (quote, {"Authorization": "fixture"}),
        (base + "account", {}),
        (base + "exchangeInfo", {}),
        (base + "exchangeInfo?symbol=ETHUSDT", {}),
    ):
        with pytest.raises(ValueError, match="Unexpected public"):
            probe(paper, "BTC-USDT", "quotes.read").send(deliver, httpx.Request("GET", url, headers=headers))
    assert not calls
    observer = probe(paper, "BTC-USDT", "quotes.read")
    with pytest.raises(ValueError, match="No matching public"), observer.observe():
        observer.send(deliver, httpx.Request("GET", base + "exchangeInfo?symbol=BTCUSDT"))
    with observer.observe():
        observer.send(deliver, httpx.Request("GET", quote))
    okx = "https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT"
    for profile, flag in (("okx-paper-sdk", "1"), ("okx-live-sdk-readonly", "0")):
        observer = probe(profile_by_id(profile), "BTC-USDT", "quotes.read")
        with observer.observe():
            observer.send(deliver, httpx.Request("GET", okx, headers={"x-simulated-trading": flag}))
        with pytest.raises(ValueError, match="Unexpected public"):
            observer.send(deliver, httpx.Request("GET", okx, headers={"x-simulated-trading": str(1 - int(flag))}))


def test_openalgo_daily_book_does_not_verify_live_access():
    profile, = capability_evidence("openalgo-live-rest-readonly")
    orders, = [op for op in profile["operations"] if op.get("execution_scope")]
    assert profile["readonly"] and orders["name"] == "orders.read"
    assert orders["execution_scope"] == "openalgo_today"
    assert not orders["broker_verified"] and not orders["public_read"]


@pytest.mark.parametrize("header", ["appkey", "appsecret", "X-PrivateKey", "client-id", "access-token",
                                    "Proxy-Authorization", "X-Session", None])
def test_public_probe_blocks_nonpublic_metadata_before_network(header):
    from pathlib import Path
    import runpy
    import httpx
    import requests
    from src.trading.profiles import profile_by_id

    probe = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_PublicTransport"]
    url = "https://api.upbit.com/v1/ticker?markets=KRW-BTC"
    headers = {header: "fixture"} if header else {}
    body = None if header else b"fixture"
    for request in (httpx.Request("GET", url, headers=headers, content=body),
                    requests.Request("GET", url, headers=headers, data=body).prepare()):
        observer = probe(profile_by_id("upbit-paper-sdk"), "KRW-BTC", "quotes.read")
        with pytest.raises(ValueError, match="Unexpected public request"):
            observer.send(lambda _: pytest.fail("disallowed request reached transport"), request)


def test_public_probe_cannot_reuse_a_previous_success_or_accept_unexpected_directory_parameters():
    from pathlib import Path
    import runpy
    import httpx
    from src.trading.profiles import profile_by_id

    probe = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_PublicTransport"]
    observer = probe(profile_by_id("dhan-paper-sdk"), "RELIANCE.NS", "instruments.search")
    request = httpx.Request("GET", "https://api.dhan.co/v2/instrument/NSE_EQ")
    with observer.observe():
        observer.send(lambda _: httpx.Response(200), request)
    with pytest.raises(ValueError, match="No matching public"), observer.observe():
        pass
    mirror = observer.mirror
    with pytest.raises(ValueError, match="Unexpected directory"):
        observer.send(lambda _: httpx.Response(302, headers={"Location": mirror + "?unexpected=fixture"}), request)
    signed = mirror + "?" + "&".join("X-Amz-" + field + "=fixture" for field in (
        "Algorithm", "Credential", "Date", "Expires", "Security-Token", "Signature", "SignedHeaders",
    ))
    with observer.observe():
        observer.send(lambda _: httpx.Response(302, headers={"Location": signed}), request)
        observer.send(lambda _: httpx.Response(200), httpx.Request("GET", signed))
    with pytest.raises(ValueError, match="Unexpected public"), observer.observe():
        observer.send(lambda _: pytest.fail("previous redirect reused"), httpx.Request("GET", signed))


def test_connector_directory_survives_agent_delivery_without_workspace(tmp_path, monkeypatch):
    from src.product.result_artifacts import deliver_tool_result
    from src.tools import trading_connector_tool as module

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    tool = module.TradingConnectionsTool()

    def page(**kwargs):
        return json.loads(deliver_tool_result(tool.execute(**kwargs), None, None, tool_name=tool.name))

    first = current = page()
    ids = [p.id for p in BUILTIN_PROFILES]
    assert first["profile_ids"] == ids and first["total_profiles"] == len(ids)
    found = []
    while True:
        found.extend(p["id"] for p in current["profiles"])
        cursor = current.get("next_page_cursor")
        if not cursor:
            break
        current = page(page_cursor=cursor)
        assert current["offset"] == len(found)
    assert found == ids
    exact = page(profile_id=ids[-1])
    assert [p["id"] for p in exact["profiles"]] == ids[-1:]
    assert "onboarding" in exact["profiles"][0]
    assert page(profile_id="unknown")["status"] == "error"
    cursor = first["next_page_cursor"]
    assert page(profile_id=ids[0], page_cursor=cursor)["status"] == "error"
    assert page(evidence_for=ids[0], page_cursor=cursor)["status"] == "error"
    assert page(evidence_for=ids[0], profile_id=ids[0])["status"] == "error"
    monkeypatch.setattr(module, "load_selected_profile_id", lambda: ids[-1])
    assert page(page_cursor=cursor)["status"] == "error"


def test_many_account_observations_stay_scoped_across_pages(monkeypatch):
    from src.product.result_artifacts import deliver_tool_result
    from src.tools.trading_connector_tool import TradingConnectionsTool
    from src.trading import evidence

    rows = [{"connection_id": f"demo-{i}", "at": "2026-12-15T00:00:00+00:00", "result": "read"} for i in range(220)]
    monkeypatch.setattr(evidence, "_portfolio_observations", lambda: {"alpaca-paper-sdk": rows})
    tool = TradingConnectionsTool()

    def page(profile="alpaca-paper-sdk", **kwargs):
        result = tool.execute(evidence_for=profile, **kwargs)
        return json.loads(deliver_tool_result(result, None, None, tool_name=tool.name))

    current = page()
    cursor = current["next_page_cursor"]
    found = []
    while True:
        found.extend(current["evidence"]["portfolio_reads"])
        if "next_page_cursor" not in current:
            break
        current = page(page_cursor=current["next_page_cursor"])
    assert found == rows
    assert page("alpaca-live-sdk-readonly", page_cursor=cursor)["status"] == "error"
    rows[-1]["result"] = "refresh_failed"
    assert page(page_cursor=cursor)["status"] == "error"


def test_public_history_probe_distinguishes_months_and_minutes():
    from datetime import datetime, timezone
    from pathlib import Path
    import runpy
    from src.trading.profiles import profile_by_id

    probe = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))
    profile = profile_by_id("okx-paper-sdk")
    symbol = "BTC-USDT"
    args = (profile, symbol, "history.read")
    route = probe["_route"]
    assert route(*args, "1M")[2]["bar"] == "1M"
    assert route(*args, "1m")[2]["bar"] == "1m"
    upbit = profile_by_id("upbit-paper-sdk")
    assert route(upbit, "KRW-BTC", "history.read", "1M")[1] == "/v1/candles/months"
    assert route(upbit, "KRW-BTC", "history.read", "60m")[1] == "/v1/candles/minutes/60"
    with pytest.raises(ValueError, match="Unsupported public period"):
        route(upbit, "KRW-BTC", "history.read", "1h")
    dates = ["2023-12-31", "2024-01-31", "2024-02-29"]
    bars = [dict(time=str(int(datetime.fromisoformat(day + "T16:00:00+00:00").timestamp()) * 1000),
                 open=1, high=1, low=1, close=1, volume=0) for day in dates]
    data = dict(status="ok", environment="paper", connector="okx", transport="broker_sdk",
                profile_id=profile.id, period="1M", bars=bars, symbol=symbol, requested_limit=3, returned_count=3)
    assert probe["_valid"](data, *args, "1M")
    assert not probe["_valid"](data, *args, "1m")
    observed = datetime(2024, 3, 31, 15, 59, tzinfo=timezone.utc)
    clock = probe["_market_clock"]
    assert clock(data, profile, "history.read", observed, "1M")["market_at"] == "2024-02-29T16:00:00+00:00"
    with pytest.raises(ValueError, match="exchange session"):
        clock(data, profile, "history.read", observed.replace(hour=16), "1M")
    bars[1]["time"] = str(int(bars[1]["time"]) + 1)
    assert not probe["_valid"](data, *args, "1M")


def test_history_intervals_stay_on_readonly_profile_across_surfaces(tmp_path, monkeypatch, capsys):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from cli.commands.connectors import _dispatch_connector
    from cli.commands.parser import build_parser
    from src.api.connection_routes import register_connection_routes, require_auth
    from src.tools.trading_connector_tool import TradingConnectionsTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    app = FastAPI()
    register_connection_routes(app)
    app.dependency_overrides[require_auth] = lambda: None
    with TestClient(app) as client:
        api = client.get("/api/connections/evidence").json()
    capsys.readouterr()
    assert _dispatch_connector(build_parser().parse_args(["connector", "list", "--evidence"])) == 0
    assert json.loads(capsys.readouterr().out) == api
    profiles = set()
    for profile in api["profiles"]:
        for operation in profile["operations"]:
            if "history_periods" not in operation:
                continue
            assert profile["readonly"] and operation["name"] == "history.read" and not operation["broker_verified"]
            profiles.add(profile["profile_id"])
            periods = {entry["period"]: entry["read"] for entry in operation["history_periods"]}
            assert "1d" not in periods and "1M" in periods and periods["1m"]["market_at"]
            for receipt in [operation["public_read"], *periods.values()]:
                if receipt:
                    assert len(receipt["bar_opens"]) == 3
                    assert receipt["bar_opens"][-1] == receipt["market_at"]
            agent = json.loads(TradingConnectionsTool().execute(evidence_for=profile["profile_id"]))
            assert agent["evidence"] == profile
    assert profiles == {broker + suffix for broker in ("alpaca", "binance", "okx", "upbit")
                        for suffix in ("-paper-sdk", "-live-sdk-readonly")}


def test_public_history_refuses_unreconciled_counts_and_noncanonical_times():
    from pathlib import Path
    import runpy
    from src.trading.profiles import profile_by_id

    valid = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_valid"]
    profile = profile_by_id("binance-paper-sdk")
    bars = [dict(time=str(t), open=1, high=1, low=1, close=1, volume=0)
            for t in (1790812800000, 1793491200000, 1796083200000)]
    data = dict(status="ok", environment="paper", connector="binance", transport="broker_sdk",
                profile_id=profile.id, period="1M", bars=bars, symbol="BTC/USDT", requested_limit=3, returned_count=3)
    args = profile, "BTC-USDT", "history.read", "1M"
    assert valid(data, *args)
    for field in ("requested_limit", "returned_count"):
        for value in (1, 3.0, "3", None):
            assert not valid({**data, field: value}, *args)
        assert not valid({k: v for k, v in data.items() if k != field}, *args)
    bars[0]["time"] = "+" + bars[0]["time"]
    assert not valid(data, *args)


@pytest.mark.parametrize("connector,quote", [
    ("alpaca", dict(bid="1.00000000000000001", ask="1", ask_size=2, bid_size=1)),
    ("binance", dict(last=1, bid="1.00000000000000001", ask="1")),
    ("okx", dict(last=1, bid=1, ask=2, volume_24h="-1e-400")),
    ("upbit", dict(last="1.00000000000000001", low=1, high=1)),
])
def test_public_probe_rejects_inconsistent_prices_even_if_the_wire_matches(connector, quote):
    from pathlib import Path
    import runpy
    from src.trading.evidence import PUBLIC_PROBES
    from src.trading.profiles import profile_by_id

    valid = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_valid"]
    profile = profile_by_id(f"{connector}-paper-sdk")
    symbol = PUBLIC_PROBES[connector][0]
    data = dict(status="ok", environment="paper", connector=connector, transport="broker_sdk",
                profile_id=profile.id, symbol=symbol, market="crypto", source="alpaca_crypto_us", quote=quote)
    assert not valid(data, profile, symbol, "quotes.read")


def test_targeted_public_retry_never_substitutes_a_different_profile_or_interval(monkeypatch, capsys, tmp_path):
    from pathlib import Path
    import runpy
    import requests
    from src.trading import service

    check = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_check"]
    calls = []

    wire = [[1796083200000, "1", "2", "1", "2", "10", "sensitive-data"]]
    bars = [dict(time="1796083200000", open=1, high=2, low=1, close=2, volume=10)]

    def history(symbol, profile, *, period, limit):
        calls.append((symbol, profile, period, limit))
        requests.get("https://testnet.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1M&limit=3")
        return dict(status="ok", profile_id=profile, environment="paper", transport="broker_sdk",
                    connector="binance", period=period, symbol=symbol, requested_limit=limit,
                    returned_count=len(bars), bars=bars)

    def response(self, request, **kwargs):
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps(wire).encode()
        return reply

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(service, "get_history", history)
    monkeypatch.setattr(service, "_sdk_config", lambda *args: object())
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", response)
    monkeypatch.setitem(check.__globals__, "version", lambda _: "1.0")
    for periods, profile, interval in (
        (True, "binance-paper-trade", "1M"), (True, "binance-paper-sdk", "1y"),
        (True, None, "1M"), (False, "binance-paper-sdk", "1M"),
    ):
        with pytest.raises(ValueError):
            check(periods, profile_id=profile, interval=interval)
    assert not calls
    assert check(True, profile_id="binance-paper-sdk", interval="1M") == 1
    assert calls == [("BTC-USDT", "binance-paper-sdk", "1M", 3)]
    output = capsys.readouterr()
    assert json.loads(output.out) == []
    assert "history_count=1/3" in output.err and "sensitive-data" not in output.err
    calls.clear()
    assert check(True, profile_id="binance-paper-sdk", interval="1M", report=True) == 1
    assert calls == [("BTC-USDT", "binance-paper-sdk", "1M", 3)]
    output = capsys.readouterr()
    assert "sensitive-data" not in output.out + output.err
    report = json.loads(output.out)
    assert report["expected"] == 1 and not report["reads"] and not report["unavailable"]
    assert [(row["period"], row["failure"]) for row in report["failures"]] == [("1M", "history_count=1/3")]

    assert report["failures"][0]["endpoint_count"] == 1
    assert report["failures"][0]["adapter_count"] == 1

    # A malformed response, an extra row or a changed value must never
    # look like a verified short window from the endpoint.
    for raw in ([], [*wire, *wire], [[True, *wire[0][1:]]], [[*wire[0][:5], "20"]], {"error": "sensitive-data"}):
        original, wire = wire, raw
        assert check(True, profile_id="binance-paper-sdk", interval="1M", report=True) == 1
        wire = original
        output = capsys.readouterr()
        assert "sensitive-data" not in output.out + output.err
        expected = "history_count_mismatch" if isinstance(raw, list) and len(raw) != 1 else "payload"
        assert json.loads(output.out)["failures"][0]["failure"] == expected


def test_alpaca_period_evidence_excludes_forming_and_stale_bars():
    from datetime import datetime, timezone
    from src.trading.evidence import public_market_clock

    observed = datetime(2024, 3, 1, 0, 0, 24, tzinfo=timezone.utc)
    for interval, previous, stale in (
        ("1m", "2024-02-29T23:59:00+00:00", "2024-02-29T23:58:00+00:00"),
        ("1M", "2024-02-01T00:00:00+00:00", "2024-01-01T00:00:00+00:00"),
    ):
        for stamp in (stale, "2024-03-01T00:00:00+00:00"):
            with pytest.raises(ValueError, match="exchange session"):
                public_market_clock("alpaca", "history.read", observed, stamp, period=interval)
        assert public_market_clock("alpaca", "history.read", observed, previous, period=interval) == {
            "market_at": previous,
        }


def test_failed_public_lookup_only_discloses_status_code(monkeypatch, capsys, tmp_path):
    from pathlib import Path
    import runpy
    import httpx
    from src.trading import service

    check = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_check"]

    def failed(self, request):
        return httpx.Response(502, text="sensitive-data", headers={"Location": "https://example.org/sensitive-data"})

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(service, "_sdk_config", lambda *args: object())
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", failed)
    monkeypatch.setattr("src.trading.evidence.public_listing",
                        lambda *args: httpx.get("https://api.miraeassetmaps.in/openapi/typeb/instruments/OpenAPIScripMaster"))
    assert check(profile_id="mstock-live-rest-readonly") == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == []
    assert output.err.count("http_status=502") == 2 and "sensitive-data" not in output.err
    assert check(profile_id="mstock-live-rest-readonly", failures_only=True) == 1
    failed = capsys.readouterr()
    assert "sensitive-data" not in failed.out + failed.err
    assert [item["failure"] for item in json.loads(failed.out)] == ["http_status=502"] * 2


def test_failed_probes_are_scoped_sanitized_and_retired_by_success(monkeypatch):
    from pathlib import Path
    from src.trading import evidence

    path = Path(evidence.__file__).with_name("public_failures.json")
    original = Path.read_text
    row = dict(profile_id="binance-paper-sdk", connector="binance", transport="broker_sdk", environment="paper",
               operation="history.read", symbol="BTC-USDT", period="1M", client="ccxt 4.1.2", source_sha256="0"*64,
               at="2026-01-05T00:00:00Z", failure="history_count=1/3", response="private data")
    rows = [row, dict(row, at="2026-01-01T00:00:00Z", failure="http_status=502")]
    monkeypatch.setattr(Path, "read_text", lambda p, **kw: json.dumps(rows) if p == path else original(p, **kw))
    key = ("binance-paper-sdk", "binance", "paper", "broker_sdk", "history.read", "1M")

    def failures(at):
        return evidence._public_failures({key: {"at": at}}, lambda _: {"version": "4.1.2"})

    details = failures("2026-01-02T01:00:00+01:00")
    assert list(details) == [key]
    assert details[key]["reason"] == "history_count=1/3"
    assert "private data" not in json.dumps(details[key])
    assert "endpoint_count" not in details[key]
    for reason, raw, adapted, valid in (
        ("history_count=1/3", 1, 1, True), ("history_count=1/3", 1, 0, False),
        ("history_count=1/3", True, 1, False), ("history_count=1/3", 2, 2, False),
        ("history_count_mismatch", 3, 2, True), ("history_count_mismatch", 1, 1, False),
        ("history_count_mismatch", 3, -1, False), ("request", 3, 2, False),
    ):
        rows[:] = [dict(row, failure=reason, endpoint_count=raw, adapter_count=adapted)]
        failure = failures("2026-01-02T00:00:00Z")[key]
        assert failure["reason"] == reason
        if valid:
            assert (failure["endpoint_count"], failure["adapter_count"]) == (raw, adapted)
        else:
            assert "endpoint_count" not in failure and "adapter_count" not in failure
    assert not failures("2026-01-05T00:00:00Z")
    assert not failures("2026-01-05T01:01:00+01:00")
    for change in ({"environment": "live"}, {"profile_id": "binance-paper-trade"}, {"operation": "account.read"},
                   {"period": "1Y"}, {"symbol": "ETH-USDT"}, {"failure": "http_status=200"},
                   {"failure": "history_count=3/3"}, {"failure": "secret"}, {"at": "2999-01-01T00:00:00Z"}):
        rows[:] = [dict(row, **change)]
        assert not failures("2026-01-02T00:00:00Z")


def test_failed_reads_are_separate_from_market_receipts(monkeypatch):
    from pathlib import Path
    from src.trading import evidence

    # Tomorrow's successful probe should not require keeping today's incident.
    path = Path(evidence.__file__).with_name("public_failures.json")
    original = Path.read_text
    history = json.loads(path.with_name("public_reads.json").read_text())
    fixtures = [dict(r, at="2026-01-02T00:00:00Z", failure="http_status=502")
                for r in history if r["connector"] == "mstock"]
    fixtures.append(dict(profile_id="binance-paper-sdk", connector="binance", environment="paper",
                         operation="history.read", symbol="BTC-USDT", transport="broker_sdk", period="1M",
                         failure="history_count=1/3", at="2026-01-02T00:00:00Z",
                         client="ccxt 4.1.2", source_sha256="0"*64))
    def load(p, **kw):
        if p == path:
            return json.dumps(fixtures)
        if p == path.with_name("public_reads.json"):
            return json.dumps([dict(r, at="2026-01-01T00:00:00Z") if r["connector"] == "mstock" else r
                               for r in history if r["profile_id"] != "binance-paper-sdk" or r.get("period") != "1M"])
        return original(p, **kw)

    monkeypatch.setattr(Path, "read_text", load)
    rows = {row["profile_id"]: row for row in capability_evidence()}
    directory = next(op for op in rows["mstock-live-rest-readonly"]["operations"] if op["name"] == "instruments.search")
    assert directory["public_read"] and directory["additional_public_reads"] and not directory["broker_verified"]
    assert {item["symbol"] for item in directory["public_failures"]} == {"RELIANCE.NS", "500325.BO"}
    assert all(item["reason"] == "http_status=502" for item in directory["public_failures"])
    for env, profile in (("paper", "binance-paper-sdk"), ("live", "binance-live-sdk-readonly")):
        history = next(op for op in rows[profile]["operations"] if op["name"] == "history.read")
        assert history["public_read"] and "public_failures" not in history
        month = next(r for r in history["history_periods"] if r["period"] == "1M")
        if env == "paper":
            assert month["read"] is None and month["failure"]["reason"] == "history_count=1/3"
        else:
            assert month["read"] and "failure" not in month


def test_public_report_accounts_for_each_scope_once_without_clients(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    import runpy
    from src.trading import service
    from src.trading.evidence import _PERIODS

    check = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_check"]

    def missing(package):
        raise LookupError("sensitive-data")

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(service, "_sdk_config", lambda *args: object())
    monkeypatch.setitem(check.__globals__, "version", missing)
    assert check(report=True) == 1
    output = capsys.readouterr()
    assert "sensitive-data" not in output.err + output.out
    report = json.loads(output.out)
    assert not report["reads"] and not report["failures"]
    scopes = [(r["profile_id"], r["operation"], r["symbol"], r.get("period", "1d"))
              for r in report["unavailable"]]
    assert len(scopes) == len(set(scopes)) == report["expected"]
    assert {period for profile, op, _, period in scopes
            if profile == "binance-paper-sdk" and op == "history.read"} == set(_PERIODS["binance"])
    assert {symbol for profile, _, symbol, _ in scopes
            if profile == "mstock-live-rest-readonly"} == {"RELIANCE.NS", "500325.BO"}
    with pytest.raises(ValueError):
        check(report=True, failures_only=True)


def test_public_probe_never_publishes_across_source_changes(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    import runpy
    from src.trading import evidence, service

    check = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_check"]
    revision = ["a" * 64]

    def changed(*args):
        revision[0] = "b" * 64
        raise RuntimeError("private details")

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(evidence, "public_source_hash", lambda _: revision[0])
    monkeypatch.setattr(service, "_sdk_config", lambda *args: object())
    monkeypatch.setattr(service, "get_quote", changed)
    monkeypatch.setitem(check.__globals__, "version", lambda _: "1.0")
    with pytest.raises(ValueError, match="source changed"):
        check(report=True, quotes_only=True, profile_id="alpaca-paper-sdk")
    output = capsys.readouterr()
    assert not output.out and "private details" not in output.err


@pytest.mark.parametrize("operation", ["quotes.read", "history.read", "instruments.search"])
@pytest.mark.parametrize("conflict", [
    {"environment": "live"}, {"connector": "okx"}, {"transport": "remote_mcp"},
    {"profile_id": "binance-live-sdk-readonly"}, {"profile": "live"},
    {"config": {"is_testnet": False}}, {"success": False}, {"error": "private-value"},
    {"partial": True}, {"complete": False}, {"row": {"is_testnet": False}},
    {"has_more": True}, {"row": {"nextPageToken": "private-value"}},
])
def test_public_sdk_read_checks_scope_before_dispatch_labels(monkeypatch, tmp_path, operation, conflict):
    from src.trading import service
    from src.trading.connectors.binance import sdk

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(service, "_sdk_config", lambda *a: None)
    profile = "binance-paper-sdk"
    pair = "BTC-USDT"
    name, field, call = {
        "quotes.read": ("get_quote", "quote", lambda: service.get_quote(pair, profile)),
        "history.read": ("get_historical_bars", "bars", lambda: service.get_history(pair, profile)),
        "instruments.search": ("search_instruments", "instruments",
                               lambda: service.search_instruments(pair, profile, public_only=True)),
    }[operation]
    row = {"symbol": pair}
    payload = {"status": "ok", field: row if field == "quote" else [row]}
    monkeypatch.setattr(sdk, name, lambda *args, **kwargs: payload)
    assert call()["status"] == "ok"
    if "row" in conflict:
        row.update(conflict["row"])
    else:
        payload.update(conflict)
    result = call()
    assert result["status"] == "error" and result["profile_id"] == profile
    assert not result.get(field) and "private-value" not in str(result)


@pytest.mark.parametrize("connector", ["okx", "upbit", "binance", "alpaca"])
def test_public_history_is_bound_to_the_same_http_rows(connector):
    from pathlib import Path
    import runpy

    probe = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))
    matches = probe["_history_matches"]
    symbol = {"upbit": "KRW-BTC", "alpaca": "BTC/USD"}.get(connector, "BTC-USDT")
    rows, bars = [], []
    for i in range(3):
        millis = 1704067200000 + i * 60000
        utc = f"2024-01-01T00:0{i}:00"
        bars.append(dict(time=utc if connector == "upbit" else str(millis),
                         open=1, high=3, low=1, close=2, volume=i))
        if connector == "upbit":
            rows.append(dict(market=symbol, candle_date_time_utc=utc, opening_price=1, high_price=3,
                             low_price=1, trade_price=2, candle_acc_trade_volume=i))
        elif connector == "alpaca":
            rows.append(dict(t=utc + "Z", o=1, h=3, l=1, c=2, v=i))
        else:
            rows.append([millis if connector == "binance" else str(millis), "1", "3", "1", "2", str(i)])
        if connector == "okx":
            rows[-1].extend([str(i), str(i), "1"])
            bars[-1].update(volume_ccy=str(i), confirm="1")
    body = {"okx": {"code": "0", "data": rows}, "alpaca": {"bars": {symbol: rows}}}.get(connector, rows)
    assert probe["_endpoint_rows"](connector, body, symbol) == rows
    assert matches(connector, rows[::-1], bars, symbol)
    # These numbers collapse to the same IEEE-754 value as 1.
    for key in ("open", "volume"):
        rounded = dict(bars[1], **{key: "1.00000000000000001"})
        assert not matches(connector, rows, [bars[0], rounded, bars[2]], symbol)
    assert not matches(connector, rows, [bars[0], bars[0], bars[2]], symbol)
    assert not matches(connector, [rows[0], rows[0], rows[2]], bars, symbol)
    for field in bars[1]:
        altered = dict(bars[1], **{field: "0" if field == "time" else 1.5})
        assert not matches(connector, rows, [bars[0], altered, bars[2]], symbol)
    if connector == "upbit":
        with pytest.raises(ValueError):
            matches(connector, rows, bars, "KRW-ETH")
    if connector == "alpaca":
        with pytest.raises(ValueError):
            probe["_endpoint_rows"](connector, body, "ETH/USD")


@pytest.mark.parametrize("connector,symbol,body,quote", [
    ("binance", "BTC-USDT",
     dict(symbol="BTCUSDT", closeTime=1704067200000, lastPrice="9", bidPrice="8", askPrice="10",
          highPrice="11", lowPrice="7", volume="21"),
     dict(last=9, bid=8, ask=10, high=11, low=7, volume=21, time="1704067200000")),
    ("okx", "BTC-USDT",
     dict(code="0", data=[dict(instId="BTC-USDT", last="9", bidPx="8", askPx="10", askSz="2", bidSz="3",
                               open24h="7", high24h="11", low24h="6", vol24h="41", ts="1704067200000")]),
     dict(last="9", bid="8", ask="10", ask_size="2", bid_size="3", open_24h="7", high_24h="11",
          low_24h="6", volume_24h="41", time="1704067200000")),
    ("upbit", "KRW-BTC",
     [dict(market="KRW-BTC", trade_timestamp=1704067200000, timestamp=1704067201000, trade_price=9,
           opening_price=8, high_price=11, low_price=7, prev_closing_price=10, signed_change_rate=-0.1,
           acc_trade_volume_24h=33)],
     dict(last=9, open=8, high=11, low=7, prev_close=10, change_rate=-0.1, volume_24h=33, time="1704067200000")),
    ("alpaca", "BTC/USD", {"quotes": {"BTC/USD": {"bp": 8, "ap": 10, "bs": 2, "as": 3,
                                                "t": "2024-01-01T00:00:00.123456789Z"}}},
     dict(bid=8, ask=10, bid_size=2, ask_size=3, time="2024-01-01T00:00:00.123456789Z")),
])
def test_public_quote_matches_every_returned_field(connector, symbol, body, quote):
    from pathlib import Path
    import runpy

    matches = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_quote_matches"]
    assert matches(connector, body, quote, symbol)
    assert not matches(connector, body, quote, "OTHER")
    assert not matches(connector, body, {**quote, "extra": 123}, symbol)
    if connector == "binance":
        assert not matches(connector, {**body, "lastPrice": "9.0000000000000001"}, quote, symbol)
    for field in quote:
        assert not matches(connector, body, {**quote, field: 42}, symbol)
        assert not matches(connector, body, {**quote, field: True}, symbol)


def test_quote_probe_never_certifies_a_changed_quote(monkeypatch, tmp_path, capsys):
    from datetime import datetime, timezone
    from pathlib import Path
    import runpy
    import requests
    from src.trading import service

    check = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_check"]
    stamp = int(datetime.now(timezone.utc).timestamp() * 1000) - 3000
    raw = dict(market="KRW-BTC", trade_timestamp=stamp, trade_price=10, opening_price=10, high_price=11,
               low_price=9, prev_closing_price=10, signed_change_rate=0, acc_trade_volume_24h=20,
               internal="sensitive-data")
    quote = dict(last=10, time=str(stamp), open=10, high=11, low=9, prev_close=10, change_rate=0, volume_24h=20)

    def response(self, request, **kwargs):
        reply = requests.Response()
        reply.status_code = 200
        reply._content = json.dumps([raw]).encode()
        if high_precision:
            reply._content = reply._content.replace(b'"trade_price": 10,', b'"trade_price": 10.00000000000000001,')
        return reply

    def read(symbol, profile):
        requests.get("https://api.upbit.com/v1/ticker?markets=KRW-BTC")
        return dict(status="ok", profile_id=profile, environment="paper", connector="upbit", symbol=symbol,
                    transport="broker_sdk", quote=quote)

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(service, "_sdk_config", lambda *args: object())
    monkeypatch.setattr(service, "get_quote", read)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", response)
    high_precision = False
    args = dict(profile_id="upbit-paper-sdk", quotes_only=True, report=True)
    assert check(**args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["expected"] == len(report["reads"]) == 1
    high_precision = True
    assert check(**args) == 1
    mismatch = json.loads(capsys.readouterr().out)
    assert not mismatch["reads"] and mismatch["failures"][0]["failure"] == "payload"
    high_precision = False
    quote["last"] = 11
    assert check(**args) == 1
    output = capsys.readouterr()
    assert "sensitive-data" not in output.out + output.err
    report = json.loads(output.out)
    assert not report["reads"] and report["failures"][0]["failure"] == "payload"
    with pytest.raises(ValueError):
        check(**args, periods=True)
    with pytest.raises(ValueError):
        check(**{**args, "profile_id": "upbit-paper-trade"})


def _directory_probe():
    from pathlib import Path
    import runpy

    return runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))


def _archive_listing(filename, data):
    from io import BytesIO
    from zipfile import ZipFile

    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr(filename, data)
    return stream.getvalue()


@pytest.mark.parametrize("connector", ["shoonya", "zerodha", "dhan", "mstock"])
def test_public_indian_listing_requires_exact_exchange_identifier_and_series(connector):
    matches = _directory_probe()["_listing_matches"]
    symbol = "RELIANCE.NS"
    item = dict(symbol=symbol, exchange="NSE", native_symbol="RELIANCE", instrument_token="2885", series="EQ")
    if connector == "shoonya":
        item["native_symbol"] = "RELIANCE-EQ"
        header = b"Exchange,Token,LotSize,Symbol,TradingSymbol,Instrument,TickSize,\n"
        row = b"NSE,2885,1,RELIANCE,RELIANCE-EQ,EQ,0.05,\n"
    elif connector == "zerodha":
        item.update(instrument_token="738561", exchange_token="2885")
        header = b"instrument_token,exchange_token,tradingsymbol,expiry,instrument_type,segment,exchange\n"
        row = b"738561,2885,RELIANCE,,EQ,NSE,NSE\n"
    elif connector == "dhan":
        item = dict(symbol=symbol, exchange="NSE", security_id="2885")
        header = b"EXCH_ID,SEGMENT,SECURITY_ID,INSTRUMENT,UNDERLYING_SYMBOL\n"
        row = b"NSE,E,2885,EQUITY,RELIANCE\n"
    else:
        row = json.dumps(dict(exch_seg="NSE", token="2885", symbol="RELIANCE", name="RELIANCE-EQ",
                              instrumenttype="EQ", expiry="", strike="")).encode()

    def directory(*rows):
        if connector == "mstock":
            return b"[" + b",".join(rows) + b"]"
        raw = header + b"".join(rows)
        return _archive_listing("NSE_symbols.txt", raw) if connector == "shoonya" else raw

    assert matches(connector, directory(row), item, symbol)
    assert not matches(connector, directory(row), dict(item, exchange="BSE"), symbol)
    with pytest.raises(ValueError):
        matches(connector, directory(row, row), item, symbol)
    assert not matches(connector, directory(row.replace(b"2885", b"9999")), item, symbol)
    if connector != "dhan":
        assert not matches(connector, directory(row), dict(item, series="B"), symbol)
    if connector == "mstock":
        with pytest.raises(ValueError):
            matches(connector, directory(row.replace(b'{', b'{"token":"99",')), item, symbol)


def test_public_kis_listing_requires_one_fixed_width_record_with_the_original_name_and_isin():
    matches = _directory_probe()["_listing_matches"]
    item = dict(symbol="005930.KS", native_symbol="005930", exchange="KOSPI", isin="KR7005930003", name="삼성전자")
    row = (b"005930   KR7005930003" + item["name"].encode("cp949").ljust(40) + b"ST").ljust(288) + b"\n"

    def check(raw, **changes):
        return matches("kis", _archive_listing("kospi_code.mst", raw), dict(item, **changes), "005930.KS")

    assert check(row)
    assert not check(row, name="other")
    assert not check(row, isin="KR7005930004")
    assert not check(row[:-2] + b"\n")
    with pytest.raises(ValueError):
        check(row + row.replace(b"005930   ", b"123456   "))


def test_public_crypto_listing_checks_exchange_status_and_risk_flags():
    matches = _directory_probe()["_listing_matches"]
    pair = "BTC-USDT"
    item = dict(symbol=pair, exchange="BINANCE", exchange_symbol="BTCUSDT", active=True, base="BTC", quote="USDT")
    row = dict(symbol="BTCUSDT", baseAsset="BTC", quoteAsset="USDT", isSpotTradingAllowed=True, status="TRADING")
    assert matches("binance", {"symbols": [row]}, item, pair)
    for change in ({"status": "BREAK"}, {"quoteAsset": "USD"}, {"isSpotTradingAllowed": 1}):
        assert not matches("binance", {"symbols": [dict(row, **change)]}, item, pair)
    item.update(exchange="OKX", exchange_symbol=pair)
    listing = dict(instId=pair, instType="SPOT", baseCcy="BTC", quoteCcy="USDT", state="live")
    assert matches("okx", {"code": "0", "data": [listing]}, item, pair)
    for change in ({"state": "suspend"}, {"instType": "SWAP"}, {"baseCcy": "ETH"}):
        assert not matches("okx", {"code": "0", "data": [dict(listing, **change)]}, item, pair)
    pair = "KRW-BTC"
    upbit = dict(symbol=pair, exchange="UPBIT", warning=False, caution=True)
    rows = [dict(market=pair, market_event=dict(warning=False, caution={"a": True, "b": False}))]
    assert matches("upbit", rows, upbit, pair)
    assert not matches("upbit", rows, dict(upbit, caution=False), pair)
    with pytest.raises(ValueError):
        matches("upbit", rows * 2, upbit, pair)


def test_listing_probe_rejects_correct_looking_result_when_wire_identity_differs(monkeypatch, capsys, tmp_path):
    import requests
    from src.trading import evidence, service

    check = _directory_probe()["_check"]
    header = b"EXCH_ID,SEGMENT,SECURITY_ID,INSTRUMENT,UNDERLYING_SYMBOL\n"
    wire = {"NSE": b"NSE,E,2885,EQUITY,RELIANCE\n", "BSE": b"BSE,E,500325,EQUITY,RELIANCE\n"}

    def response(self, request, **kwargs):
        reply = requests.Response()
        reply.status_code = 200
        reply._content = header + wire[request.url.split("/")[-1][:3]]
        # Exercise the same streaming path as a real Requests adapter.
        from io import BytesIO
        reply.raw = BytesIO(reply._content)
        reply._content = False
        return reply

    def lookup(profile_id, symbol):
        venue, security = ("NSE", "2885") if symbol.endswith(".NS") else ("BSE", "500325")
        requests.get(f"https://api.dhan.co/v2/instrument/{venue}_EQ")
        row = dict(symbol=symbol, exchange=venue, security_id=security, exchange_segment=venue + "_EQ",
                   market="india_equity", type="stock")
        return dict(status="ok", profile_id=profile_id, environment="paper", connector="dhan",
                    transport="broker_sdk", query=symbol, instruments=[row])

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(service, "_sdk_config", lambda *args: object())
    monkeypatch.setattr(evidence, "public_listing", lookup)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", response)
    args = dict(profile_id="dhan-paper-sdk", listings_only=True, report=True)
    assert check(**args) == 0
    assert len(json.loads(capsys.readouterr().out)["reads"]) == 2
    wire["BSE"] = b"BSE,E,500325,EQUITY,SENSITIVE\n"
    assert check(**args) == 1
    result = capsys.readouterr()
    assert "SENSITIVE" not in result.out + result.err
    report = json.loads(result.out)
    assert [row["symbol"] for row in report["reads"]] == ["RELIANCE.NS"]
    assert [(row["symbol"], row["failure"]) for row in report["failures"]] == [("500325.BO", "payload")]
    for extra in ({"quotes_only": True}, {"periods": True}, {"interval": "1M"}):
        with pytest.raises(ValueError):
            check(**args, **extra)


def test_public_okx_history_checks_confirmation_and_currency_volume():
    from pathlib import Path
    import runpy

    matches = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/check_public_broker_reads.py"))["_history_matches"]
    row = ["1704067200000", "1", "3", "1", "2", "1", "2", "2", "0"]
    bar = dict(time=row[0], open=1, high=3, low=1, close=2, volume=1, volume_ccy="2", confirm="0")
    assert matches("okx", [row], [bar], "BTC-USDT")
    for change in (dict(confirm="1"), dict(confirm=False), dict(volume_ccy="2.0000000000000001")):
        assert not matches("okx", [row], [{**bar, **change}], "BTC-USDT")
    for length in (6, 7, 8):
        assert not matches("okx", [row[:length]], [bar], "BTC-USDT")
