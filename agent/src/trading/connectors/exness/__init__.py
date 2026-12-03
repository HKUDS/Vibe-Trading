"""Exness Trader API connector — hosted REST, ``broker_sdk`` transport.

Talks to the Exness Trader API (https://www.exness-api.com/) with an API key
plus a per-request Ed25519 signature. No local terminal is involved, so unlike
the MT5 connector this runs on any OS. Credentials live in
``~/.vibe-trading/exness.json`` or ``EXNESS_*`` environment variables.

Read-only by design: the API exposes no paper environment and no demo/real
discriminator (``AccountSettings`` carries currency, leverage, trade/account
status and execution mode only). Without a structural broker-side
discriminator, order writes stay disabled — ``place_order`` and
``cancel_order`` refuse every call before any network request, and the signed
client only issues GETs.
"""
