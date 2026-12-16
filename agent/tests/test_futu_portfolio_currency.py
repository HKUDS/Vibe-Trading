from __future__ import annotations

from decimal import Decimal

import pytest

from src.portfolio.config import PortfolioSettingsStore
from src.portfolio.normalization import normalize_position
from src.portfolio.service import PORTFOLIO_VALUATION_VERSION, PortfolioService
from src.portfolio.store import PortfolioStore
from src.trading.connectors.futu import sdk as futu_sdk

USD_CNY = Decimal("7")
USD_HKD = Decimal("8")
SNAPSHOT_AT = "2000-01-01T00:00:00+00:00"


def _settings_store(tmp_path) -> PortfolioSettingsStore:
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure(
        "futu-test",
        "futu-live-sdk-readonly",
        "Synthetic Futu",
    )
    settings.save(
        {
            "display_currency": "USD",
            "sources": [
                {
                    "connection_id": "futu-test",
                    "label": "Synthetic Futu",
                    "order": 0,
                }
            ],
        }
    )
    return settings


def _service(tmp_path, account: dict, position: dict) -> PortfolioService:
    return PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"),
        settings_store=_settings_store(tmp_path),
        get_account=lambda profile_id: {"acc_id": 17, "assets": [account]},
        get_positions=lambda profile_id: {"acc_id": 17, "positions": [position]},
        get_quote=lambda *args, **kwargs: {},
        fx_fetcher=lambda: (USD_CNY, USD_HKD, SNAPSHOT_AT),
    )


@pytest.mark.parametrize("average_cost", ["10", None])
def test_futu_hkd_position_and_account_total_are_converted_to_usd(tmp_path, average_cost) -> None:
    account = futu_sdk._account_to_dict(
        {
            "total_assets": "1600",
            "cash": "800",
            "market_val": "800",
            "currency": "HKD",
        }
    )
    position = futu_sdk._position_to_dict(
        {
            "code": "HK.SYNTH",
            "qty": "100",
            "cost_price": "10",
            # The explicit average basis can price unrealized P&L; diluted
            # cost and total pl_val alone cannot establish that component.
            "average_cost": average_cost,
            "market_val": "800",
            "pl_val": "-200",
            "position_market": "HK",
            "currency": "HKD",
        }
    )

    snapshot = _service(tmp_path, account, position).refresh()
    holding = snapshot["positions"][0]

    assert holding["symbol"] == "HK.SYNTH"
    assert holding["market"] == "HK"
    assert holding["currency"] == "HKD"
    assert holding["price_currency"] == "HKD"
    assert holding["market_value_usd"] == pytest.approx(100.0)
    assert holding["market_value_cny"] == pytest.approx(700.0)
    if average_cost is None:
        assert holding["unrealized_pnl_usd"] is None
        assert holding["cost_price"] is None
    else:
        assert holding["unrealized_pnl_usd"] == pytest.approx(-25.0)
        assert holding["cost_price"] == 10.0
    assert snapshot["totals"]["usd"] == pytest.approx(200.0)
    assert snapshot["totals"]["cny"] == pytest.approx(1400.0)


def test_futu_hk_prefix_infers_hkd_when_currency_is_missing() -> None:
    row = normalize_position(
        "futu",
        {
            "code": "HK.SYNTH",
            "qty": 100,
            "cost_price": 10,
            "market_val": 800,
        },
    )

    assert row["currency"] == "HKD"
    assert row["price_currency"] == "HKD"


def test_non_futu_hk_market_without_currency_keeps_usd_fallback() -> None:
    row = normalize_position(
        "examplebroker",
        {
            "symbol": "SYNTHETIC",
            "market": "HK",
            "quantity": 2,
            "market_price": 10,
        },
    )

    assert row["currency"] == "USD"
    assert row["price_currency"] == "USD"


def test_legacy_valuation_snapshots_do_not_mix_with_current_history(tmp_path) -> None:
    store = PortfolioStore(tmp_path / "portfolio.sqlite3")
    store.save_snapshot(
        {
            "snapshot_id": "legacy-v1",
            "created_at": "1999-12-31T23:00:00+00:00",
            "complete": True,
            "totals": {"usd": 1600.0, "cny": 11200.0},
            "accounts": [
                {
                    "source_id": "futu-test",
                    "broker": "futu",
                    "status": "ok",
                }
            ],
            "positions": [],
        }
    )
    account = futu_sdk._account_to_dict(
        {"total_assets": "1600", "cash": "800", "currency": "HKD"}
    )
    position = futu_sdk._position_to_dict(
        {
            "code": "HK.SYNTH",
            "qty": "100",
            "cost_price": "10",
            "market_val": "800",
            "position_market": "HK",
            "currency": "HKD",
        }
    )
    service = _service(tmp_path, account, position)

    assert service.latest() is None

    current = service.refresh()

    assert current["valuation_version"] == PORTFOLIO_VALUATION_VERSION
    assert [row["id"] for row in service.history()] == [current["snapshot_id"]]
    assert [row["id"] for row in store.history()] == [
        "legacy-v1",
        current["snapshot_id"],
    ]


@pytest.mark.parametrize("qty", [2, -2])
def test_short_position_retains_signed_exposure(tmp_path, qty):
    account = {"currency": "HKD", "cash": 1700, "total_assets": 1600}
    position = futu_sdk._position_to_dict({
        "code": "HK.00700", "position_side": "SHORT", "qty": qty, "market_val": -100,
        "average_cost": 49, "currency": "HKD", "position_market": "HK",
    })
    row = _service(tmp_path, account, position).refresh()["positions"][0]
    assert row["quantity"] == -2
    assert row["market_value_usd"] == -12.5
    assert row["unrealized_pnl_usd"] == -0.25


def test_mixed_futu_accounts_are_excluded(tmp_path):
    service = _service(tmp_path, {}, {})
    service._get_account = lambda profile: {"acc_id": 1, "assets": [{"currency": "HKD", "total_assets": 1600}]}
    service._get_positions = lambda profile: {"acc_id": 2, "positions": []}
    snapshot = service.refresh()
    assert not snapshot["complete"] and not snapshot["totals"]["usd"]
    assert snapshot["accounts"][0]["status"] == "error"


def test_different_opend_logins_do_not_join_history(tmp_path):
    from src.portfolio.changes import explain_changes

    service = _service(tmp_path, {}, {})
    current = 9007199254740993
    service._get_account = lambda profile: {"acc_id": current, "assets": [{"currency": "HKD", "total_assets": 1600}]}
    service._get_positions = lambda profile: {"acc_id": current, "positions": []}
    first = service.refresh()
    current += 1
    second = service.refresh()
    assert first["complete"] and second["complete"]
    assert str(current) not in str(second)
    assert explain_changes(first, second)["reason"] == "incompatible_snapshots"
    assert len(service.history()) == 1
    assert len(service.store.account_history(second, 10)["futu-test"]) == 1
    settings = service.settings_store
    settings.connection_store.ensure("other", "futu-live-sdk-readonly", "Duplicate")
    settings.save({"sources": [{"connection_id": key, "label": key} for key in ("futu-test", "other")]})
    duplicate = service.refresh()
    assert not duplicate["complete"] and duplicate["totals"]["usd"] == 200


def test_unknown_opend_identity_cannot_restore_previous_login(tmp_path):
    service = _service(tmp_path, {}, {})
    login = 17
    service._get_account = lambda profile: {"acc_id": login, "assets": [{"currency": "HKD", "total_assets": 1600}]}
    service._get_positions = lambda profile: {"acc_id": login, "positions": []}
    first = service.refresh()
    assert first["complete"]
    login = None
    failed = service.refresh()
    assert not failed["complete"]
    assert service.latest()["accounts"][0]["status"] == "error"
    assert service.history() == []
    assert service.snapshot_by_id(first["snapshot_id"]) is None
    login = 17
    assert service.refresh()["complete"]
    assert service.snapshot_by_id(first["snapshot_id"])
    assert len(service.history()) == 2


@pytest.mark.parametrize("total", [0, -80, 1600])
def test_futu_equity_is_signed_and_cash_is_not_counted_twice(tmp_path, total):
    account = futu_sdk._account_to_dict({
        "currency": "HKD", "total_assets": total, "cash": total - 800,
        "hk_cash": total, "us_cash": -100, "us_avl_withdrawal_cash": 0, "sg_cash": "N/A",
    })
    service = _service(tmp_path, account, {"code": "HK.SYNTH", "qty": 100, "market_val": 800, "currency": "HKD"})
    snap = service.refresh()
    assert snap["complete"] and snap["totals"]["usd"] == total / 8
    row = snap["accounts"][0]
    assert row["priced_value_usd"] == 100
    assert row["reported_cash"] == {"HKD": str(total), "USD": "-100"}
    assert service.analysis_context()["account_allocation"][0]["balance_details"][0]["cash_infos"] == [
        {"currency": "HKD", "balance": total, "withdraw_cash": None},
        {"currency": "USD", "balance": -100, "withdraw_cash": 0},
    ]
    row["portfolio_compatibility"]["contract_version"] = 1
    service.store.save_snapshot({**snap, "snapshot_id": "legacy-opend"})
    assert service.snapshot_by_id("legacy-opend") is None
    assert [r["id"] for r in service.history()] == [snap["snapshot_id"]]


@pytest.mark.parametrize("bad", [None, "N/A", "nan", "Infinity"])
def test_missing_futu_total_cannot_be_replaced_by_priced_positions(tmp_path, bad):
    service = _service(tmp_path, {"currency": "HKD", "total_assets": bad},
                       {"code": "HK.SYNTH", "qty": 100, "market_val": 800, "currency": "HKD"})
    snapshot = service.refresh()
    assert not snapshot["complete"] and snapshot["accounts"][0]["status"] == "error"
    assert service.history() == []


def test_futu_cash_fx_requires_reconciling_native_balances(tmp_path):
    from src.portfolio.changes import explain_changes

    # HKD 800 and USD -50 are unchanged. The HKD value of the USD debt moves.
    funds = {"currency": "HKD", "total_assets": 400, "cash": 400, "hk_cash": 800, "us_cash": -50}
    rate = Decimal(8)
    service = _service(tmp_path, {}, {})
    service._get_account = lambda profile: {"acc_id": 17, "assets": [futu_sdk._account_to_dict(funds)]}
    service._get_positions = lambda profile: {"acc_id": 17, "positions": []}
    service._fx_fetcher = lambda: (USD_CNY, rate, SNAPSHOT_AT)
    first = service.refresh()
    rate = Decimal(10)
    funds.update(total_assets=300, cash=300)
    second = service.refresh()
    bridge = explain_changes(first, second)
    assert bridge["change_usd"] == -20 and bridge["residual_usd"] == 0
    assert bridge["accounts"][0]["cash_effects"] == {"fx_usd": -20, "balance_usd": 0}
    for value in (None, -49):
        funds["us_cash"] = value
        assert explain_changes(first, service.refresh())["accounts"][0]["cash_effects"] is None


@pytest.mark.parametrize("field", ["observed_account_key", "read_origin", "binding_key", "environment", "profile_id"])
def test_legacy_valuation_cannot_reopen_another_login(tmp_path, field):
    service = _service(tmp_path, {"currency": "HKD", "total_assets": 1600},
                       {"code": "HK.SYNTH", "qty": 100, "market_val": 800, "currency": "HKD"})
    snapshot = service.refresh()
    assert len(service.history()) == 1
    account = snapshot["accounts"][0]
    account["portfolio_compatibility"]["contract_version"] = 1
    account[field] = "different"
    service.store.save_snapshot({**snapshot, "snapshot_id": "legacy-changed"})
    assert service.history() == []
    assert service.snapshot_by_id(snapshot["snapshot_id"]) is None
