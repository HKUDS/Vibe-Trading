"""Zerodha Kite Connect trading connector.

Read-only and paper/live account access via the ``kiteconnect`` SDK. A
``broker_sdk`` transport for the Indian equity and F&O markets (NSE/BSE).

Kite Connect exposes historical OHLCV
via ``kite.historical_data`` (capped at 2000 days/request, bars dated at
midnight IST) and quote/positions/orders for live use. For our backtest data
bridge the read path (``get_historical_bars``) is what the ``india_broker``
loader consumes.

Reads require an API key and a pre-issued access token. The connector is opt-in
(``requires_auth``): it is inert in CI / unconfigured runs.
"""

from __future__ import annotations

__all__ = ["sdk"]
