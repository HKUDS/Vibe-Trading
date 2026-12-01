"""Tests for the central benchmark universe registry (Step 1)."""

from __future__ import annotations

import pytest

from src.api import alpha_routes
from src.factors import cli_handlers
from src.factors.universes import (
    ALL_BENCH_UNIVERSE_KEYS,
    ALL_UNIVERSE_ALIASES,
    BENCH_UNIVERSES,
    PANEL_BENCH_UNIVERSE_KEYS,
    PANEL_UNIVERSE_TAGS,
    BenchUniverse,
    get_bench_universe,
)
from src.tools import alpha_bench_tool


def test_registry_entries_and_derived_collections() -> None:
    assert PANEL_BENCH_UNIVERSE_KEYS == ("csi300", "sp500", "nifty100")
    assert ALL_BENCH_UNIVERSE_KEYS == ("csi300", "sp500", "nifty100", "btc-usdt")
    assert PANEL_UNIVERSE_TAGS == {
        "csi300": "equity_cn",
        "sp500": "equity_us",
        "nifty100": "equity_in",
    }
    assert ALL_UNIVERSE_ALIASES == {
        "csi300": "equity_cn",
        "sp500": "equity_us",
        "nifty100": "equity_in",
        "btc-usdt": "crypto",
    }
    assert set(BENCH_UNIVERSES) == set(ALL_BENCH_UNIVERSE_KEYS)
    assert all(isinstance(u, BenchUniverse) for u in BENCH_UNIVERSES.values())
    assert BENCH_UNIVERSES["btc-usdt"].supports_panel_bench is False


def test_get_bench_universe_known_and_unknown() -> None:
    nifty = get_bench_universe("nifty100")
    assert nifty.metadata_tag == "equity_in"
    assert nifty.label == "NIFTY 100 (NSE)"
    assert nifty.description is not None
    assert "Source availability is checked at run time." in nifty.description

    with pytest.raises(KeyError, match="unknown bench universe"):
        get_bench_universe("unknown_universe")


def test_tool_api_and_cli_derive_from_registry() -> None:
    assert alpha_bench_tool._UNIVERSE_TAG == PANEL_UNIVERSE_TAGS
    assert alpha_routes._BENCH_UNIVERSES == set(ALL_BENCH_UNIVERSE_KEYS)
    assert cli_handlers._UNIVERSE_CHOICES == list(PANEL_BENCH_UNIVERSE_KEYS)
    assert cli_handlers._LIST_UNIVERSE_ALIASES == ALL_UNIVERSE_ALIASES


def test_readiness_map_and_universe_readiness(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from src.factors.universes import readiness_map

    monkeypatch.setitem(
        BENCH_UNIVERSES,
        "csi300",
        replace(
            BENCH_UNIVERSES["csi300"],
            readiness_fn=lambda: {"ready": False, "reason": "tushare_token_missing"},
        ),
    )
    payload = readiness_map()
    assert payload == {
        "csi300": {"ready": False, "reason": "tushare_token_missing"},
        "sp500": {"ready": True, "reason": "public_data"},
        "nifty100": {
            "ready": True,
            "reason": "public_data",
            "description": get_bench_universe("nifty100").description,
        },
        "btc-usdt": {"ready": False, "reason": "single_asset"},
    }


def test_load_panel_and_cache_key_dispatch() -> None:
    sentinel = {"close": "ok"}
    sp500 = get_bench_universe("sp500")
    assert sp500.cache_key("2024-01-01", "2024-01-31") == "sp500_2024-01-01_2024-01-31"
    loaded = sp500.load_panel(
        "2024-01-01", "2024-01-31", loader=lambda s, e: {"dates": (s, e), **sentinel}
    )
    assert loaded == {"dates": ("2024-01-01", "2024-01-31"), **sentinel}

    with pytest.raises(ValueError, match="does not have a panel loader"):
        get_bench_universe("btc-usdt").load_panel("2024-01-01", "2024-01-31")


def test_universe_split_validate_and_enrich_capabilities() -> None:
    class _Factor:
        def __init__(self, meta: dict) -> None:
            self.meta = meta

    class _Reg:
        def __init__(self) -> None:
            self._items = {
                "price_only": _Factor({"columns_required": ["close"]}),
                "sec_fund": _Factor({"columns_required": ["close", "fund:net_income"]}),
            }

        def get(self, aid: str) -> _Factor:
            return self._items[aid]

    reg = _Reg()
    sp500 = get_bench_universe("sp500")
    csi300 = get_bench_universe("csi300")

    assert sp500.split_supported_alphas(reg, ["price_only", "sec_fund"]) == (
        ["price_only", "sec_fund"],
        [],
    )
    assert csi300.split_supported_alphas(reg, ["price_only", "sec_fund"]) == (
        ["price_only"],
        ["sec_fund"],
    )
    assert sp500.validate_data_requirements(reg, ["price_only", "sec_fund"]) == [
        "fund:net_income"
    ]
    with pytest.raises(ValueError, match="SEC US filings"):
        csi300.validate_data_requirements(reg, ["price_only", "sec_fund"])

    panel = {"close": "unchanged"}
    assert csi300.enrich(reg, ["price_only"], panel, "2024-01-01/2024-01-31") is panel
    assert sp500.supports_column_prefix("fund:") is True
    assert csi300.supports_column_prefix("val:") is True
    assert csi300.supports_sector is True
    enriched = sp500.enrich(
        reg,
        ["sec_fund"],
        panel,
        "2024-01-01/2024-01-31",
        enricher=lambda u, r, ids, p, per: {**p, "enriched_for": u.key},
    )
    assert enriched == {**panel, "enriched_for": "sp500"}
    from src.factors.universes import fundamental_universe_keys, fundamental_universe_labels

    assert fundamental_universe_keys() == "sp500"
    assert fundamental_universe_labels() == "S&P 500"
    assert sp500.loader_fn is not None and sp500.enrich_fn is not None
    assert csi300.loader_fn is not None and csi300.enrich_fn is not None
    assert get_bench_universe("nifty100").loader_fn is not None

    # A new bridge-backed universe can bring its own loader_fn and enrich_fn
    # as a single BenchUniverse entry without touching alpha_bench_tool.
    hk = BenchUniverse(
        key="hsi",
        metadata_tag="equity_hk",
        label="HSI",
        loader_fn=lambda s, e: {"close": f"hk:{s}..{e}"},
        supported_column_prefixes=("fund:",),
        enrich_fn=lambda u, r, ids, p, per: {**p, "fund:net_income": "hk_bridge"},
    )
    assert hk.load_panel("2024-01-01", "2024-01-31") == {"close": "hk:2024-01-01..2024-01-31"}
    assert hk.split_supported_alphas(reg, ["price_only", "sec_fund"]) == (
        ["price_only", "sec_fund"],
        [],
    )
    assert hk.enrich(reg, ["sec_fund"], panel, "2024-01-01/2024-01-31") == {
        **panel,
        "fund:net_income": "hk_bridge",
    }
