"""Local evidence only. No connector calls, retries or runtime state updates."""

from datetime import UTC, datetime


def _quota(account, now):
    from src.live.daily_count import DailyCountError, _read_counter
    from src.live.halt import halt_flag_set
    from src.live.mandate.model import MANDATE_SCHEMA_VERSION, consent_current
    from src.live.mandate.store import load_mandate
    from .store import _login_key

    broker = account["broker"]
    if (
        account.get("environment") != "live"
        or broker not in {"alpaca", "tiger", "futu", "mt5", "okx", "binance", "etoro"}
        or not account.get("binding_key")
        or not account.get("observed_account_key")
    ):
        return dict(reason="scope_unverified")
    mandate = load_mandate(broker)
    if not mandate or mandate.schema_version != MANDATE_SCHEMA_VERSION:
        return dict(reason="no_mandate")
    if (
        mandate.consent.broker != broker
        or _login_key(account["binding_key"], mandate.consent.account_ref) != account["observed_account_key"]
    ):
        return dict(reason="account_mismatch")
    if not consent_current(mandate.consent, now):
        return dict(reason="expired")
    cap = mandate.hard_caps.max_trades_per_day
    today = now.date().isoformat()
    try:
        day, used, _ = _read_counter(broker, today)
    except DailyCountError:
        day = None
    if day != today:
        return dict(limit=cap, reason="usage_unknown")
    return dict(
        limit=cap,
        used=used,
        remaining=max(0, cap - used),
        utc_day=today,
        reason="halted" if halt_flag_set(broker) else "max_trades_per_day" if used >= cap else None,
    )


def capabilities(snapshot):
    """Read the selected capture and only account-matched broker UTC counters."""
    from src.trading.profiles import list_profiles

    rows = []
    profiles = list_profiles()
    now = datetime.now(UTC)
    for i, account in enumerate(snapshot["accounts"], 1):
        profile = next(
            (
                p
                for p in profiles
                if p.id == account.get("profile_id")
                and p.connector == account["broker"]
                and p.environment == account.get("environment")
            ),
            None,
        )
        ok = bool(profile and account["status"] == "ok" and account.get("last_success_at"))
        scope = dict(reason="unverified")
        if ok and snapshot["snapshot_id"] != "sample":
            scope = _quota(account, now)
        if profile and profile.readonly:
            scope["readonly"] = True
        rows.append(
            dict(
                account=f"account_{i}",
                profile=profile.id if profile else None,
                broker=account["broker"],
                read_origin=account.get("read_origin"),
                status=account.get("status"),
                environment=account.get("environment"),
                declared=sorted(profile.capabilities) if profile else [],
                checked=account.get("last_success_at") if ok else None,
                observed=["account", "positions"] if ok else [],
                write_verified=False,
                **scope,
            )
        )
    return rows
