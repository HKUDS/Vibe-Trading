# NEAS Live Market Signal

Chrome MV3 floating read-only panel. It computes EMA(9), EMA(21), and Wilder RSI(7) from CLOSED OHLC candles streamed by Binance Spot public WebSocket.

## Critical source boundary
- Only allowlisted USDT crypto symbols are supported.
- Binance exchange data is NOT a valid substitute for Pocket Option OTC, forex, synthetic, or broker-specific candles.
- Unsupported instruments, stale/missing feeds, forming candles and errors always show WAIT.
- No private broker WebSocket inspection, authenticated endpoint scraping, broker clicks, expiry changes or order execution.

## Install
Open chrome://extensions, enable Developer mode, select Load unpacked and choose this directory.

## Signal checklist
BUY: EMA9 > EMA21; both rising vs prior closed candle; RSI7 > 50 and <= 70; last closed candle bullish.
SELL: EMA9 < EMA21; both falling vs prior closed candle; RSI7 >= 30 and < 50; last closed candle bearish.
Otherwise WAIT. Educational indicator checklist only; not investment advice or a performance guarantee.
