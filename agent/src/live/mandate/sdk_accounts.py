"""Live SDK account identities shared by human consent and order checks."""

from __future__ import annotations

from typing import Any

SDK_ACCOUNT_BROKERS = frozenset({"alpaca", "tiger", "futu", "mt5", "okx", "binance", "etoro"})


class AlpacaAccountUnavailable(ValueError):
    """The account reply cannot establish authorization for US equity orders."""

    code = "alpaca_account_unavailable"
    message = (
        "Check for an active USD account in Alpaca. Account blocking, trading restrictions "
        "and user suspension must all be explicitly false."
    )


def etoro_live_ref(profile: object) -> str | None:
    """Validate the authenticated production identity from GET /api/v1/me.

    Args:
        profile: Raw identity response, never the account chosen by the agent.

    Returns:
        The real CID when distinct from demo and explicitly write-enabled.
    """
    if not isinstance(profile, dict):
        return None
    from src.trading.connectors.etoro import sdk

    # Use the same identity, error envelope and scope checks as live reads.
    # The write gate additionally requires both canonical IDs and write access.
    try:
        sdk._checked_identity(profile, sdk.EtoroConfig(profile="live"))
    except sdk.EtoroAPIError:
        return None
    if not consistent_live_read("etoro", {**profile, "status": profile.get("status", "ok")}):
        return None
    cid, demo, scopes = profile.get("realCid"), profile.get("demoCid"), profile.get("scopes")
    if (type(cid) is int and cid > 0 and type(demo) is int and demo > 0 and demo != cid
            and type(profile.get("demoCID", demo)) is int and profile.get("demoCID", demo) == demo
            and isinstance(scopes, list)
            and ("etoro-public:real:write" in scopes or "etoro-public:trade.real:write" in scopes)):
        return str(cid)
    return None


def consistent_live_read(broker: str, snapshot: object, *, account_ref: str | None = None, write=False) -> bool:
    """Reject contradictory SDK evidence before applying broker-specific checks.

    Args:
        broker: SDK connector expected to have supplied the normalized read.
        snapshot: Account, holdings or outstanding orders response.
        account_ref: Selected live identity when validating a bound book.
        write: Require trading scope for write receipts.

    Returns:
        Whether the response reports success without contrary scope or coverage markers.
        This does not establish identity by itself.
    """
    if not isinstance(snapshot, dict) or snapshot.get("status") != "ok":
        return False
    from src.trading.verification import consistent_live_scope

    return consistent_live_scope(broker, snapshot, account_ref=account_ref, write=write)


def live_account_ref(broker: str, snapshot: object) -> str | None:
    """Extract an eligible live identity without guessing from profile names.

    Args:
        broker: SDK broker key.
        snapshot: Account response from the connector.

    Returns:
        The exact broker account reference, or None on missing or unsafe data.
    """
    if not isinstance(snapshot, dict) or not consistent_live_read(broker, snapshot):
        return None
    if broker == "binance":
        scope = snapshot.get("account_scope")
        if (snapshot.get("is_testnet") is False and snapshot.get("can_trade") is True
                and isinstance(scope, str) and len(scope) == 64 and snapshot.get("balance_digest")):
            return scope
        return None
    if broker == "okx" and snapshot.get("spot_mode") is not True:
        return None
    if broker in {"mt5", "okx"}:
        scope = snapshot.get("account_scope")
        if snapshot.get("is_demo") is False and isinstance(scope, str) and len(scope) == 64:
            return scope
        return None
    if broker == "futu":
        number = snapshot.get("acc_id")
        if snapshot.get("trd_env") == "REAL" and type(number) is int and 0 < number < 2**64:
            return str(number)
        return None
    if snapshot.get("is_paper") is not False:
        return None
    account = snapshot.get("account")
    if broker == "alpaca":
        if (not isinstance(account, dict) or account.get("status") != "ACTIVE"
                or account.get("currency") != "USD"
                or account.get("trading_blocked") is not False
                or account.get("account_blocked") is not False
                or account.get("trade_suspended_by_user") is not False):
            return None
        account = account.get("account_number")
    elif broker != "tiger":
        return None
    if not isinstance(account, str) or not account or account.strip() != account or not account.isprintable():
        return None
    return account if snapshot.get("account_number", account) == account else None


def sdk_account_choices(broker: str) -> list[dict[str, Any]]:
    """Read the local trading setup through its live read-only sibling.

    Args:
        broker: Supported SDK broker key.

    Returns:
        Masked choices for explicit selection. SDK binding eligibility conveys
        no broker assertion of agentic trading permission.

    Raises:
        ValueError: No eligible account could be verified.
    """
    from src.trading import service

    if broker not in SDK_ACCOUNT_BROKERS:
        raise ValueError("Unsupported SDK account selection.")
    try:
        if broker == "etoro":
            from src.trading.connectors.etoro import sdk

            config = sdk.build_config({"profile": "live-readonly"})
            ref = etoro_live_ref(sdk.get_user_profile(config))
            rows = [(ref, False)] if ref else []
        elif broker == "futu":
            from src.trading.connectors.futu import sdk

            config = sdk.build_config({"profile": "live-readonly"})
            rows = [
                (row["account_ref"], row["deactivated"]) for row in sdk.account_choices(config)
                if not config.acc_id or row["account_ref"] == str(config.acc_id)
            ]
        else:
            snapshot = service.get_account(f"{broker}-live-sdk-readonly")
            ref = live_account_ref(broker, snapshot)
            if (broker == "alpaca" and not ref and isinstance(snapshot, dict)
                    and (snapshot.get("status") == "ok" or snapshot.get("error_code") == "account_scope_mismatch")):
                raise AlpacaAccountUnavailable(AlpacaAccountUnavailable.message)
            if broker in {"okx", "binance"} and ref:
                return [{
                    "account_ref": ref, "label": f"{broker.upper()} · …{snapshot['uid_hint']}",
                    "deactivated": False, "is_default": False,
                    "agentic_allowed": False, "sdk_binding_available": True,
                }]
            if broker == "mt5" and ref:
                account = snapshot["account"]
                return [{
                    "account_ref": ref,
                    "label": f"MT5 · {account['server']} · …{str(account['login'])[-4:]}",
                    "deactivated": False, "is_default": False,
                    "agentic_allowed": False, "sdk_binding_available": True,
                }]
            rows = [(ref, False)] if ref else []
        if not rows:
            raise ValueError("No eligible account")
    except AlpacaAccountUnavailable:
        raise
    except Exception:
        raise ValueError(f"Check the configured {broker} live account and retry the read.") from None
    return [
        {"account_ref": ref, "label": f"{broker} · …{ref[-4:]}",
         "deactivated": disabled, "is_default": False, "agentic_allowed": False,
         "sdk_binding_available": not disabled}
        for ref, disabled in rows
    ]
