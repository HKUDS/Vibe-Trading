"""Machine-readable onboarding contracts for built-in trading connectors.

The contracts deliberately contain no credential values.  They describe the
local dependency, authentication shape, and safe verification operation so the
CLI, MCP tools, and Web UI can all drive the same setup flow.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.trading.local_plugins import CredentialField, plugin_by_profile_id
from src.trading.types import TradingProfile


@dataclass(frozen=True)
class ConnectorOnboarding:
    """Public setup metadata for one connector implementation."""

    auth_type: str
    credential_fields: tuple[CredentialField, ...] = ()
    dependency: str | None = None
    install_command: str | None = None
    test_operation: str = "account.read"
    setup_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe contract that never contains credential values."""
        return {
            "schema_version": 1,
            "auth_type": self.auth_type,
            "credential_fields": [field.to_dict() for field in self.credential_fields],
            "dependency": self.dependency,
            "install_command": self.install_command,
            "test_operation": self.test_operation,
            "setup_hint": self.setup_hint,
            "secret_storage": "os_keyring" if self.credential_fields else None,
        }


def _field(
    name: str,
    label: str,
    *,
    secret: bool = True,
    required: bool = True,
) -> CredentialField:
    return CredentialField(name=name, label=label, secret=secret, required=required)


_BUILTIN: dict[str, ConnectorOnboarding] = {
    "mstock": ConnectorOnboarding(
        auth_type="access_token",
        credential_fields=(_field("api_key", "API Key"), _field("access_token", "Session Access Token")),
        dependency="httpx",
        install_command="pip install keyring",
        test_operation="positions.read",
        setup_hint=(
            "Generate a Type B session token through mStock, then save it with the API key. "
            "Tokens expire at midnight. Reads keep holdings and net positions separate; "
            "portfolio aggregation and all orders are unavailable."
        ),
    ),
    "openalgo": ConnectorOnboarding(
        auth_type="api_key",
        credential_fields=(
            _field("host_url", "OpenAlgo Host URL", secret=False),
            _field("api_key", "OpenAlgo API Key"),
        ),
        dependency="httpx",
        install_command="pip install keyring",
        test_operation="positions.read",
        setup_hint=(
            "Use the API key from your OpenAlgo server's API Key page and its base URL "
            "(http only on loopback, otherwise https). Reads report whether OpenAlgo answered "
            "from analyzer (sandbox) or live mode; portfolio aggregation and all orders are unavailable."
        ),
    ),
    "alpaca": ConnectorOnboarding(
        auth_type="api_key",
        credential_fields=(
            _field("api_key", "API Key ID"),
            _field("secret_key", "Secret Key"),
        ),
        dependency="alpaca-py",
        install_command="pip install alpaca-py keyring",
        setup_hint="Use a paper key for paper profiles and a live key for live profiles.",
    ),
    "binance": ConnectorOnboarding(
        auth_type="api_key",
        credential_fields=(
            _field("api_key", "API Key"),
            _field("api_secret", "API Secret"),
        ),
        dependency="ccxt",
        install_command="pip install ccxt keyring",
        setup_hint="Create a read-only Spot API key; do not enable withdrawals.",
    ),
    "dhan": ConnectorOnboarding(
        auth_type="access_token",
        credential_fields=(
            _field("client_id", "Client ID", secret=False),
            _field("access_token", "Access Token"),
        ),
        dependency="dhanhq",
        install_command="pip install dhanhq==2.3.0 keyring",
    ),
    "etoro": ConnectorOnboarding(
        auth_type="api_key",
        credential_fields=(
            _field("api_key", "API Key"),
            _field("user_key", "User Key"),
        ),
        dependency="requests",
        install_command="pip install keyring",
    ),
    "futu": ConnectorOnboarding(
        auth_type="local_gateway",
        dependency="futu-api",
        install_command="pip install futu-api",
        setup_hint="Start and sign in to Futu OpenD on this computer before testing.",
    ),
    "kis": ConnectorOnboarding(
        auth_type="api_key",
        credential_fields=(
            _field("app_key", "App Key"),
            _field("app_secret", "App Secret"),
            _field("account_no", "Account Number (CANO)", secret=False),
            _field("account_product_code", "Account Product Code", secret=False, required=False),
        ),
        dependency="requests",
        install_command="pip install keyring",
        setup_hint=(
            "Apply for an app key/secret at apiportal.koreainvestment.com; test "
            "against a 모의투자 (paper) account before ever using live-readonly."
        ),
    ),
    "longbridge": ConnectorOnboarding(
        auth_type="api_key",
        credential_fields=(
            _field("app_key", "App Key"),
            _field("app_secret", "App Secret"),
            _field("access_token", "Access Token"),
        ),
        dependency="longbridge",
        install_command="pip install longbridge keyring",
        setup_hint="The three LongPort values are stored and resolved as one atomic set.",
    ),
    "mt5": ConnectorOnboarding(
        auth_type="local_terminal",
        credential_fields=(
            _field("login", "Account Login", secret=False),
            _field("password", "Account Password"),
            _field("server", "Broker Server", secret=False),
            _field("terminal_path", "Terminal Path", secret=False, required=False),
            _field("symbol_suffix", "Symbol Suffix", secret=False, required=False),
        ),
        dependency="MetaTrader5",
        install_command='pip install "vibe-trading-ai[mt5]" keyring',
        setup_hint="MetaTrader5 is Windows-only and requires a local terminal session.",
    ),
    "okx": ConnectorOnboarding(
        auth_type="api_key",
        credential_fields=(
            _field("api_key", "API Key"),
            _field("api_secret", "API Secret"),
            _field("passphrase", "Passphrase"),
        ),
        dependency="python-okx",
        install_command="pip install python-okx keyring",
        setup_hint="Create a read-only key; do not grant Trade or Withdraw permissions.",
    ),
    "shoonya": ConnectorOnboarding(
        auth_type="totp",
        credential_fields=(
            _field("user_id", "User ID", secret=False),
            _field("password", "Password"),
            _field("vendor_code", "Vendor Code", secret=False),
            _field("api_secret", "API Secret"),
            _field("totp_secret", "TOTP Secret"),
        ),
        dependency="NorenRestApiPy",
        install_command="pip install NorenRestApiPy==0.0.22 pyotp websocket-client keyring",
    ),
    "tiger": ConnectorOnboarding(
        auth_type="private_key_file",
        credential_fields=(
            _field("tiger_id", "Tiger ID", secret=False),
            _field("private_key_path", "Private Key Path", secret=False),
            _field("account", "Account", secret=False),
        ),
        dependency="tigeropen",
        install_command="pip install tigeropen keyring",
        setup_hint="Only the private-key path is stored; the PEM file remains local.",
    ),
    "zerodha": ConnectorOnboarding(
        auth_type="connector_managed",
        dependency="kiteconnect",
        install_command='pip install "vibe-trading-ai[zerodha]"',
    ),
    "trading212": ConnectorOnboarding(
        auth_type="api_key",
        credential_fields=(
            _field("api_key", "API Key"),
            _field("api_secret", "API Secret", required=False),
        ),
        dependency="requests",
        install_command="pip install keyring",
    ),
    "upbit": ConnectorOnboarding(
        auth_type="api_key",
        credential_fields=(
            _field("access_key", "Access Key"),
            _field("secret_key", "Secret Key"),
        ),
        dependency="PyJWT",
        install_command='pip install "vibe-trading-ai[upbit]" keyring',
        setup_hint="Create a read-only key; do not grant withdrawal permission.",
    ),
    "toss": ConnectorOnboarding(
        auth_type="api_key",
        credential_fields=(
            _field("client_id", "Client ID"),
            _field("client_secret", "Client Secret"),
            _field("account_seq", "Account Sequence", secret=False),
        ),
        dependency="requests",
        install_command="pip install keyring",
        setup_hint=(
            "Apply via the Toss Securities app (더보기 > Open API), then fetch account_seq from GET /api/v1/accounts."
        ),
    ),
}


def onboarding_for_profile(profile: TradingProfile) -> ConnectorOnboarding:
    """Resolve the setup contract for a built-in or local plugin profile."""
    if profile.transport == "local_plugin":
        plugin = plugin_by_profile_id(profile.id)
        return ConnectorOnboarding(
            auth_type=plugin.auth_type,
            credential_fields=plugin.credential_fields,
            setup_hint="Operator-installed read-only connector.",
        )
    if profile.transport == "remote_mcp":
        return ConnectorOnboarding(
            auth_type="oauth",
            test_operation="account.read" if "account.read" in profile.capabilities else "quotes.read",
            setup_hint="Authorize through the connector OAuth flow.",
        )
    if profile.transport == "local_tws":
        return ConnectorOnboarding(
            auth_type="local_session",
            dependency="ib_async",
            install_command='pip install "vibe-trading-ai[ibkr]"',
            setup_hint="Start TWS or IB Gateway and enable its local API socket.",
        )
    if profile.connector == "zerodha" and profile.readonly:
        return ConnectorOnboarding(
            auth_type="api_key",
            credential_fields=(
                _field("api_key", "Kite API Key"),
                _field("access_token", "Kite Access Token"),
            ),
            dependency="kiteconnect",
            install_command='pip install "vibe-trading-ai[zerodha]" keyring',
        )
    return _BUILTIN.get(
        profile.connector,
        ConnectorOnboarding(auth_type="connector_managed"),
    )


def onboarding_dict(profile: TradingProfile) -> dict[str, Any]:
    """Return the public onboarding contract for ``profile``."""
    return onboarding_for_profile(profile).to_dict()
