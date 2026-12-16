"""Isolated Longbridge reader for the portfolio dashboard.

The official macOS SDK owns a native runtime which can terminate the Python
process while its contexts are being destroyed.  Emit the read-only payload
and exit without running native destructors so a connector issue cannot take
down the portfolio API server.
"""

from __future__ import annotations

from hashlib import sha256
import json
import os
import sys

MARKER = "VIBE_PORTFOLIO_JSON="


def main() -> None:
    """Print the read-only Longbridge payload and exit without native teardown.

    The payload is emitted on stdout behind :data:`MARKER` as JSON. On failure
    only the exception type and optional grant digest are reported, without
    credentials or account identifiers.
    """
    try:
        from src.trading.connectors.longbridge.sdk import get_account_and_positions, get_quotes
        from src.trading.connections import ConnectionStore
        from src.trading.profiles import profile_by_id
        from src.trading.verification import ConnectionChanged
        from src.trading.service import _sdk_config, _sdk_module

        profile = profile_by_id("longbridge-live-sdk-readonly")
        module = _sdk_module(profile.connector)
        connection_id = str(sys.argv[1] if len(sys.argv) > 1 else "").strip()
        expected = sys.stdin.read(65)
        registry = ConnectionStore()

        def check_selection():
            connection = registry.get(connection_id)
            if connection.profile_id != profile.id or connection.binding_key != expected:
                raise ConnectionChanged()

        check_selection()
        config = _sdk_config(profile, module, {"connection_id": connection_id})
        check_selection()
        # Preserve the grant boundary on failed book reads without returning
        # the token, partial balances or exception text to the parent.
        token = str(getattr(config, "access_token", "") or "").strip()
        grant = sha256(token.encode()).hexdigest() if token else None
        try:
            payload = get_account_and_positions(config)
        except Exception as exc:
            check_selection()
            if not grant:
                raise ConnectionChanged() from exc
            print(MARKER + json.dumps({"error": type(exc).__name__, "grant_digest": grant}), flush=True)
            os._exit(1)
        check_selection()
        symbols = [
            str(item.get("symbol") or "")
            for item in payload.get("positions", {}).get("positions", [])
            if item.get("symbol") and item.get("asset_type") != "fund"
        ]
        try:
            payload["quotes"] = get_quotes(list(dict.fromkeys(symbols)), config=config)
        except Exception as exc:  # account totals remain usable if quote permission/network fails
            payload["quotes"] = {
                "status": "error",
                "error": type(exc).__name__,
                "quotes": [],
            }
        check_selection()
        # A shared token proves the same grant, even for different local
        # connection IDs. Never put the token itself on the worker pipe.
        if not grant:
            raise ConnectionChanged()
        payload["grant_digest"] = grant
        print(MARKER + json.dumps(payload, ensure_ascii=False), flush=True)
        os._exit(0)
    except Exception as exc:  # noqa: BLE001 - worker returns a redaction-safe code
        print(
            MARKER
            + json.dumps(
                {"error": type(exc).__name__},
                ensure_ascii=False,
            ),
            flush=True,
        )
        os._exit(1)


if __name__ == "__main__":
    main()
