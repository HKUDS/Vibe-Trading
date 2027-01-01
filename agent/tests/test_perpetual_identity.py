"""The same explicit perpetual identity must reach search, history and backtest."""

import json

from backtest.loaders.ccxt_loader import _parse_ccxt_symbol
from src.data_gateway.history_router import plan
from src.product.identity.ledger import IdentityLedger
from src.product.identity.normalize import _infer_currency, _infer_instrument_type
from src.tools import symbol_search_tool as search


def test_perpetual_lock_and_catalog(tmp_path, monkeypatch):
    symbol = "BTC-USDT-PERP"
    ledger = IdentityLedger(run_dir=tmp_path, user_message="Binance btc-usdt-perp 1H")
    assert ledger.authorized_symbols == {symbol}
    assert _infer_currency(symbol) == "USDT"
    assert _infer_instrument_type(symbol) == "crypto"
    for requested in (symbol, "BTC-USDT"):
        decision = ledger.authorize_tool_call(
            "history_data", {"action": "plan", "codes": [requested]},
            batch_authorized_symbols=ledger.authorized_symbols, call_id="test",
        )
        assert decision.allowed == (requested == symbol)
    assert plan([symbol], "2026-01-01", "2026-01-02", "1H", "binance")["parts"][0][0] == symbol
    key, kind = _parse_ccxt_symbol(symbol)
    assert (key, kind) == ("BTC/USDT:USDT", "swap")
    markets = {"BTC/USDT": {"spot": True, "active": True}}

    def catalog(venue):
        assert venue == "binanceusdm"
        return markets

    monkeypatch.setattr(search, "_load_public_markets", catalog)
    tool = search.SymbolSearchTool()
    assert json.loads(tool.execute(query=symbol))["data"]["count"] == 0
    markets[key] = dict(swap=True, linear=True, settle="USDT", active=True)
    result = json.loads(tool.execute(query=symbol.lower()))["data"]
    assert [item["symbol"] for item in result["candidates"]] == [symbol]
    markets[key]["active"] = False
    assert json.loads(tool.execute(query=symbol))["data"]["count"] == 0
