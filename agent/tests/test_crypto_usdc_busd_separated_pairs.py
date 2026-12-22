"""Separator-spelled USDC/BUSD crypto pairs must classify as crypto.

``BTCUSDC`` was already crypto, but ``BTC-USDC`` / ``ETH/USDC`` matched no
pattern and fell through to the ``a_share`` default (T+1, no shorting, CNY,
tushare) even though ``correlation.infer_market`` already called them crypto.
"""

from __future__ import annotations

import pytest

from backtest.correlation import infer_market
from backtest.engines._market_hooks import _detect_market, code_currency
from src.market_data import detect_source


@pytest.mark.parametrize(
    "code",
    ["BTC-USDC", "ETH/USDC", "SOL-USDC", "BTC-BUSD", "ETH/BUSD", "btc-usdc", "BTCUSDC"],
)
def test_separated_usdc_busd_pairs_are_crypto(code: str) -> None:
    assert _detect_market(code.upper()) == "crypto"
    assert code_currency(code.upper()) == "USD"
    assert infer_market(code) == "crypto"


@pytest.mark.parametrize("code", ["BTC-USDC", "ETH/USDC", "BTC-BUSD"])
def test_separated_usdc_busd_pairs_use_the_crypto_source_chain(code: str) -> None:
    assert detect_source(code) == "okx"


@pytest.mark.parametrize("quote", ["USDC", "BUSD"])
def test_correlation_rejects_two_spellings_before_fetch(
    quote: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backtest import correlation

    monkeypatch.setattr(
        correlation, "_fetch_price_series", lambda *_: pytest.fail("unexpected fetch")
    )
    with pytest.raises(ValueError, match="distinct assets"):
        correlation.compute_correlation_analysis([f"BTC/{quote}", f"BTC-{quote}"])


def test_correlation_keeps_slash_label_for_okx_cache_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pandas as pd
    from backtest.correlation import compute_correlation_analysis
    from backtest.loaders import okx, registry

    bars = pd.DataFrame(
        {"close": [100.0, 110.0, 99.0]}, index=pd.date_range("2026-01-01", periods=3)
    )
    monkeypatch.setattr(registry, "get_source_order_override", lambda _: ["okx"])
    monkeypatch.setattr(okx.DataLoader, "is_available", lambda self: True)
    monkeypatch.setattr(okx, "_okx_session", lambda: None)
    monkeypatch.setattr(okx, "cached_loader_fetch", lambda **kwargs: bars.copy())

    report = compute_correlation_analysis(["BTC/USDC", "BTC-USDT"])

    assert report["coverage"]["missing"] == []
    assert report["coverage"]["diagnostics"]["BTC/USDC"]["symbol"] == "BTC-USDC"
    assert report["correlation"]["labels"] == ["BTC-USDT", "BTC/USDC"]


@pytest.mark.parametrize(
    ("code", "market"),
    [
        ("USDCAD", "forex"),
        ("USDCHF", "forex"),
        ("EUR/USD", "forex"),
        ("600000", "a_share"),
        ("000001.SZ", "a_share"),
        ("AAPL", "us_equity"),
    ],
)
def test_non_crypto_symbols_keep_their_market(code: str, market: str) -> None:
    assert infer_market(code) == market


@pytest.mark.parametrize("code", ["000001-USDC", "000001/BUSD"])
def test_digit_only_base_is_not_crypto(code: str) -> None:
    assert _detect_market(code) != "crypto"


@pytest.mark.parametrize("quote", [None, "USDC", "USD"])
def test_usdc_cache_hit_preserves_key_and_quote(monkeypatch, quote):
    import pandas as pd
    from backtest.loaders import okx
    from src.market_data import fetch_market_data

    day = "2025-06-09"
    bar = pd.DataFrame({"close": [100.]}, index=pd.to_datetime([day]))
    if quote:
        bar.attrs["quote_currency"] = quote
    monkeypatch.setattr(okx, "_okx_session", lambda: None)

    def cached(**kwargs):
        assert kwargs["symbol"] == "BTC-USDC"
        return bar

    monkeypatch.setattr(okx, "cached_loader_fetch", cached)
    result = fetch_market_data(
        codes=["BTC/USDC"], start_date=day, end_date=day,
        source="okx", loader_resolver=lambda _: okx.DataLoader,
        max_fallback_attempts=1, include_provenance=True,
    )
    if quote == "USD":
        assert "BTC/USDC" in result["_unresolved"]
        assert "BTC/USDC" not in result
        return
    assert not result.get("_unresolved")
    assert result["BTC/USDC"][0]["close"] == 100
    assert "BTC-USDC" not in result


def test_usdc_history_does_not_plan_a_usd_proxy():
    from src.data_gateway.history_router import candidates

    assert not candidates("BTC-USDC", "1D", "yfinance")
    assert "yfinance" not in candidates("BTC/USDC", "1D")
    assert "okx" in candidates("BTC-USDC", "1D")
