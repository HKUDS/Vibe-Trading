"""The bench-universe registry is the one table: lookups, extension, and step agreement."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from src.api.alpha_routes import BenchRequest
from src.factors.universes import (
    BENCH_UNIVERSES,
    FUNDAMENTAL_PREFIX,
    BenchUniverse,
    ColumnSource,
    enrich_panel,
    fundamental_exclusion_error,
    fundamental_keys,
    fundamental_source_note,
    get_panel_universe,
    metadata_aliases,
    panel_universe_keys,
    readiness_map,
    single_asset_keys,
    split_supported_alphas,
    validate_data_requirements,
)
from src.factors.universes import csi300
from src.tools import alpha_bench_tool


class _Registry:
    """Alpha registry stub keyed by id; ``get(id).meta`` is all the steps read."""

    def __init__(self, metas: dict[str, dict]) -> None:
        self._metas = metas

    def get(self, alpha_id: str) -> SimpleNamespace:
        return SimpleNamespace(meta=self._metas[alpha_id])


_ALPHAS = _Registry({
    "price_alpha": {"columns_required": ["close"]},
    "fund_alpha": {"columns_required": ["close", "fund:roe"]},
    "val_alpha": {"columns_required": ["close", "val:pe_ttm"]},
})
_ALL = ["price_alpha", "fund_alpha", "val_alpha"]


def _panel() -> dict[str, pd.DataFrame]:
    index = pd.bdate_range("2024-01-01", periods=3)
    close = pd.DataFrame({"AAA": [1.0, 2.0, 3.0], "BBB": [3.0, 2.0, 1.0]}, index=index)
    return {"close": close}


def test_readiness_is_read_where_the_module_reads_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # Patched on csi300 itself, so a real TUSHARE_TOKEN in the environment
    # cannot turn this row ready.
    monkeypatch.setenv("TUSHARE_TOKEN", "fake-token-for-test")
    monkeypatch.setattr(
        csi300, "get_env_config",
        lambda: SimpleNamespace(data=SimpleNamespace(tushare_token=" ")),
    )

    rows = readiness_map()

    assert list(rows) == list(BENCH_UNIVERSES)
    assert rows["csi300"] == {"ready": False, "reason": "tushare_token_missing"}
    assert rows["sp500"] == {"ready": True, "reason": "public_data"}
    assert rows["btc-usdt"] == {"ready": False, "reason": "single_asset"}
    assert rows["nifty100"]["ready"] is True


def test_lookups_partition_the_table() -> None:
    assert panel_universe_keys() == ["csi300", "sp500", "nifty100"]
    assert single_asset_keys() == ["btc-usdt"]
    assert metadata_aliases() == {
        "csi300": "equity_cn", "sp500": "equity_us",
        "nifty100": "equity_in", "btc-usdt": "crypto",
    }
    assert fundamental_keys() == ["sp500"]
    assert fundamental_source_note() == "SEC US filings (sp500)"


def test_get_panel_universe_rejects_single_asset_and_unknown_keys() -> None:
    assert get_panel_universe("sp500") is BENCH_UNIVERSES["sp500"]
    with pytest.raises(ValueError, match=r"^btc-usdt is single-asset; .*csi300, sp500, nifty100\.$"):
        get_panel_universe("btc-usdt")
    with pytest.raises(ValueError, match=r"universe 'hsi' not recognized; expected one of \['csi300', 'nifty100', 'sp500'\]"):
        get_panel_universe("hsi")


def test_default_cache_key_is_key_and_window() -> None:
    assert BENCH_UNIVERSES["sp500"].cache_key("2024-01-01", "2024-12-31") == "sp500_2024-01-01_2024-12-31"


@dataclasses.dataclass(frozen=True)
class _RosterUniverse(BenchUniverse):
    """A universe whose roster version belongs in the cache identity."""

    roster: str = "r1"

    def cache_key(self, start: str, end: str) -> str:
        return f"{self.key}_{self.roster}_{start}_{end}"


def test_a_new_universe_with_its_own_fundamentals_needs_no_surface_edits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    attached: list[list[str]] = []

    def attach_hk_fundamentals(enriched, panel, columns, start, end):
        attached.append(list(columns))
        out = dict(enriched)
        for column in columns:
            out[column] = panel["close"] * 0 + 1.0
        return out

    loads: list[tuple[str, str]] = []

    def load(start: str, end: str) -> dict:
        loads.append((start, end))
        return _panel()

    hk = _RosterUniverse(
        key="hk_panel",
        label="HK panel",
        metadata_tag="equity_hk",
        readiness=lambda: {"ready": True, "reason": "public_data"},
        load=load,
        column_sources=(ColumnSource(prefix=FUNDAMENTAL_PREFIX, provider="HKEX filings", attach=attach_hk_fundamentals),),
    )
    monkeypatch.setitem(BENCH_UNIVERSES, "hk_panel", hk)
    monkeypatch.setattr(alpha_bench_tool, "get_runtime_root", lambda: tmp_path)

    assert "hk_panel" in panel_universe_keys()
    assert readiness_map()["hk_panel"] == {"ready": True, "reason": "public_data"}
    assert metadata_aliases()["hk_panel"] == "equity_hk"
    assert fundamental_keys() == ["sp500", "hk_panel"]
    assert fundamental_source_note() == "SEC US filings / HKEX filings (sp500, hk_panel)"
    assert BenchRequest(zoo="alpha101", universe="hk_panel", period="2024-2024").universe == "hk_panel"

    # Its fundamentals are served, so nothing is excluded and enrich uses its source.
    assert split_supported_alphas(_ALPHAS, _ALL, "hk_panel") == (_ALL, [])
    assert validate_data_requirements(_ALPHAS, _ALL, "hk_panel") == ["fund:roe"]
    panel = alpha_bench_tool._load_universe_panel("hk_panel", "2024-2024")
    enriched = enrich_panel(_ALPHAS, _ALL, panel, "hk_panel", "2024-01-01", "2024-12-31")
    assert attached == [["fund:roe"]]
    assert "fund:roe" in enriched and "val:pe_ttm" not in enriched

    # The universe's own cache key names the file; the second load is a hit.
    assert loads == [("2024-01-01", "2024-12-31")]
    assert (tmp_path / "cache" / "hk_panel_r1_2024-01-01_2024-12-31.pkl").is_file()
    alpha_bench_tool._load_universe_panel("hk_panel", "2024-2024")
    assert loads == [("2024-01-01", "2024-12-31")]


@pytest.mark.parametrize("key", [*BENCH_UNIVERSES, "not-a-universe"])
def test_split_validate_and_enrich_agree_for_every_key(key: str) -> None:
    kept, excluded = split_supported_alphas(_ALPHAS, _ALL, key)
    serves_fund = key in fundamental_keys()

    assert excluded == ([] if serves_fund else ["fund_alpha"])
    assert sorted(kept + excluded) == sorted(_ALL)
    # What split keeps, validate accepts; what it excludes, validate refuses.
    assert validate_data_requirements(_ALPHAS, kept, key) == (["fund:roe"] if serves_fund else [])
    if excluded:
        with pytest.raises(ValueError, match="Choose the S&P 500 universe"):
            validate_data_requirements(_ALPHAS, excluded, key)
        with pytest.raises(ValueError, match="Choose the S&P 500 universe"):
            enrich_panel(_ALPHAS, excluded, _panel(), key, "2024-01-01", "2024-12-31")
    # A price-only selection is never copied or enriched.
    panel = _panel()
    assert enrich_panel(_ALPHAS, ["price_alpha"], panel, key, "2024-01-01", "2024-12-31") is panel


def test_removing_a_source_moves_all_three_steps_together(monkeypatch: pytest.MonkeyPatch) -> None:
    # Mutation: sp500 loses its fund: source. If any step kept its own
    # universe check, one of these would still treat sp500 as serving fund:*.
    monkeypatch.setitem(
        BENCH_UNIVERSES, "sp500", dataclasses.replace(BENCH_UNIVERSES["sp500"], column_sources=()),
    )

    assert split_supported_alphas(_ALPHAS, _ALL, "sp500") == (["price_alpha", "val_alpha"], ["fund_alpha"])
    with pytest.raises(ValueError, match="Fundamental factor evaluation"):
        validate_data_requirements(_ALPHAS, ["fund_alpha"], "sp500")
    with pytest.raises(ValueError, match="Fundamental factor evaluation"):
        enrich_panel(_ALPHAS, ["fund_alpha"], _panel(), "sp500", "2024-01-01", "2024-12-31")
    assert fundamental_keys() == []
    assert "'sp500' universe cannot serve them" in fundamental_exclusion_error(1, "sp500")
