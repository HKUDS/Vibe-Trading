"""Read-only + genuine-paper KIS connector via the official REST API.

Wraps Korea Investment & Securities' (한국투자증권) KIS Developers REST API for
account balance, positions, order history, quotes, and historical bars, plus
order placement/cancellation in the paper profile. No third-party SDK is
required — ``requests`` only, following the public API guide at
https://apiportal.koreainvestment.com and the official example repo
https://github.com/koreainvestment/open-trading-api.

Paper-vs-live is a REAL structural guard: paper (모의투자) and live (실전투자)
accounts are reached through entirely different hosts/ports, each issuing its
own OAuth token scoped to that host. A paper-declared config can therefore
never place an order against the live host — unlike Dhan/Upbit, this is not
an operator-trust convention, it is enforced by which URL the request goes to.

Caveat: TR_ID codes and field names below were sourced from the official KIS
example repository and public documentation, not verified against a live KIS
account (this connector was authored without KIS credentials). Verify against
https://apiportal.koreainvestment.com before relying on this in production.
"""

from __future__ import annotations

from src.trading.connectors._shared import save_private_config
from hashlib import sha256
import json
import math
import re
import os
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

import requests

from src.config.paths import get_runtime_root
from src.trading.order_terms import order_terms_error
from src.trading.connectors.kis.directory import search_instruments as search_instruments

#: KIS dates (order history, chart ranges) are Korea Standard Time, not the
#: machine's local clock.
_KST = ZoneInfo("Asia/Seoul")


def _kst_today() -> str:
    return datetime.now(_KST).strftime("%Y%m%d")

CONFIG_FILENAME = "kis.json"

PROFILE_ENVIRONMENTS = {
    "paper": "paper",
    "live-readonly": "live",
}

#: Real per-environment hosts (the structural paper/live discriminator).
BASE_URLS = {
    "paper": "https://openapivts.koreainvestment.com:29443",
    "live": "https://openapi.koreainvestment.com:9443",
}

#: TR_ID transaction codes, per KIS Developers docs. Price/chart codes are
#: shared across both environments; trading codes are environment-specific.
_TR_BALANCE = {"paper": "VTTC8434R", "live": "TTTC8434R"}
_TR_ORDER_BUY = {"paper": "VTTC0012U", "live": "TTTC0012U"}
_TR_ORDER_SELL = {"paper": "VTTC0011U", "live": "TTTC0011U"}
_TR_ORDER_CANCEL = {"paper": "VTTC0013U", "live": "TTTC0013U"}
_TR_DAILY_CCLD = {"paper": "VTTC0081R", "live": "TTTC0081R"}
_TR_PRICE = "FHKST01010100"
_TR_CHART = "FHKST03010100"

#: KRX market division code used by every quotations call.
_MARKET_DIV_KRX = "J"
#: Exchange id division code required by order-cash since the 2024 API rev.
_EXCHANGE_ID_KRX = "KRX"
#: Exchange ids the daily order/execution inquiry must be asked for separately.
#
# Since Nextrade (NXT) opened as a second Korean venue, brokers route most
# retail orders through SOR (smart order routing over KRX+NXT). ``daily-ccld``
# filters on EXCG_ID_DVSN_CD and the buckets are DISJOINT, not nested: a live
# account returned 6 rows for KRX and 33 for SOR with ZERO overlap. Asking only
# for KRX (the previous behaviour) silently dropped most fills, so open_orders
# and executions looked empty. Ask each venue and merge on (ord_dt, odno).
_EXCHANGE_IDS_INQUIRY = ("KRX", "SOR", "NXT")

#: Safety margin subtracted from the token's reported TTL before it is
#: treated as expired, so a request never races an in-flight expiry.
_TOKEN_REFRESH_MARGIN_SECONDS = 120

#: Fallback token TTL when KIS's token response omits ``expires_in`` (should
#: not happen per the docs, but re-issuing on every call would blow through
#: KIS's once-per-minute token rate limit if it ever does).
_DEFAULT_TOKEN_TTL_SECONDS = 3600.0

#: Returned by order methods for any non-paper config. KIS's host separation
#: means live order placement is technically reachable, but this connector
#: deliberately does not wire a mandate-gated live-trade profile yet.
_LIVE_ORDER_ERROR = (
    "KIS live order placement is not wired in this connector yet (no "
    "kis-live-trade profile exists); use a kis-paper-* profile."
)

#: Safety cap on KIS's tr_cont continuation loop so a misbehaving or
#: adversarial response cannot page forever.
_MAX_CONTINUATION_PAGES = 20


class KISConfigError(RuntimeError):
    """Raised when the connector configuration is missing or invalid."""


class KISAPIError(RuntimeError):
    """Raised when KIS returns an auth, HTTP, network, or JSON error."""


@dataclass(frozen=True)
class KISConfig:
    """KIS connector connection settings.

    Args:
        app_key: KIS Developers App Key.
        app_secret: KIS Developers App Secret.
        account_no: 8-digit account number (CANO), e.g. ``"12345678"``.
        account_product_code: 2-digit account product code (ACNT_PRDT_CD),
            e.g. ``"01"``.
        profile: ``paper`` or ``live-readonly``.
        timeout: Network timeout in seconds.
        readonly: Only the explicit paper trading profile enables writes.
    """

    app_key: str = ""
    app_secret: str = ""
    account_no: str = ""
    account_product_code: str = "01"
    profile: str = "paper"
    timeout: float = 15.0
    readonly: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None = None) -> "KISConfig":
        """Build a config from a JSON-like mapping."""
        payload = dict(data or {})
        profile = str(payload.get("profile") or "paper").strip().lower()
        if profile not in PROFILE_ENVIRONMENTS:
            raise KISConfigError("profile must be 'paper' or 'live-readonly'")
        return cls(
            app_key=str(payload.get("app_key") or "").strip(),
            app_secret=str(payload.get("app_secret") or "").strip(),
            account_no=str(payload.get("account_no") or "").strip(),
            account_product_code=str(payload.get("account_product_code") or "01").strip(),
            profile=profile,
            timeout=float(payload.get("timeout") or 15.0),
            readonly=bool(payload.get("readonly", True)),
        )

    def with_overrides(
        self,
        *,
        app_key: str | None = None,
        app_secret: str | None = None,
        account_no: str | None = None,
        account_product_code: str | None = None,
        profile: str | None = None,
    ) -> "KISConfig":
        """Return a copy with CLI/tool overrides applied."""
        payload = asdict(self)
        if app_key is not None:
            payload["app_key"] = app_key
        if app_secret is not None:
            payload["app_secret"] = app_secret
        if account_no is not None:
            payload["account_no"] = account_no
        if account_product_code is not None:
            payload["account_product_code"] = account_product_code
        if profile is not None:
            payload["profile"] = profile
        return KISConfig.from_mapping(payload)

    @property
    def environment(self) -> str:
        return PROFILE_ENVIRONMENTS.get(self.profile, "paper")

    @property
    def is_paper(self) -> bool:
        return self.environment == "paper"

    @property
    def base_url(self) -> str:
        return BASE_URLS[self.environment]


#: ``profile`` is deliberately excluded: a per-call override could otherwise
#: flip a paper-declared profile to the live host/TR_ID without the service
#: layer noticing (see the structural guard in place_order/cancel_order below).
_OVERRIDE_KEYS = ("app_key", "app_secret", "account_no", "account_product_code")


def build_config(
    profile_config: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> "KISConfig":
    """Resolve config: saved file ← profile defaults ← CLI overrides."""
    base = asdict(load_config())
    for key, value in dict(profile_config or {}).items():
        if value is not None:
            base[key] = value
    cfg = KISConfig.from_mapping(base)
    clean = {
        k: v
        for k, v in dict(overrides or {}).items()
        if k in _OVERRIDE_KEYS and v not in (None, "")
    }
    return cfg.with_overrides(**clean) if clean else cfg


def config_path() -> Path:
    return get_runtime_root() / CONFIG_FILENAME


def load_config() -> KISConfig:
    path = config_path()
    if not path.exists():
        return KISConfig()
    try:
        return KISConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise KISConfigError(f"invalid KIS config at {path}: {exc}") from exc


def save_config(config: KISConfig) -> Path:
    return save_private_config(config_path(), config)


# ---------------------------------------------------------------------------
# Five read operations + order placement (paper only)
# ---------------------------------------------------------------------------


def check_status(config: KISConfig | None = None) -> dict[str, Any]:
    """Check REST readiness and config completeness without mutating broker state."""
    cfg = config or load_config()
    report: dict[str, Any] = {
        "status": "ok",
        "config": _public_config(cfg),
        "sdk": {"package": "requests", "installed": True},
        "host": cfg.base_url,
    }

    missing = _missing_fields(cfg)
    if missing:
        report["status"] = "error"
        report["error"] = f"KIS connector not configured: missing {', '.join(missing)}."
        return report

    try:
        get_account_snapshot(cfg)  # connectivity probe; result unused
    except (KISConfigError, KISAPIError) as exc:
        report["status"] = "error"
        report["error"] = str(exc)
        return report

    report["account"] = {"profile": cfg.profile, "is_paper": cfg.is_paper}
    report["connection_state"] = "account_checked"
    return report


def get_account_snapshot(config: KISConfig | None = None) -> dict[str, Any]:
    """Fetch cash/valuation summary (account.summary, ``output2``) for the account."""
    cfg = config or load_config()
    payload = _balance(cfg)
    summaries = payload.get("output2")
    if not isinstance(summaries, list) or len(summaries) != 1 or not isinstance(summaries[0], Mapping):
        raise KISAPIError("KIS balance requires one output2 summary. Refresh the account.")
    summary = summaries[0]

    return {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "host": cfg.base_url,
        "account_scope": _account_scope(cfg),
        "account": {
            "currency": "KRW",
            "cash": _number(summary, "dnca_tot_amt"),
            "equity": _number(summary, "nass_amt"),
            "settlement_cash": _as_float(summary.get("prvs_rcdl_excc_amt")),
            "total_evaluation": _number(summary, "tot_evlu_amt"),
            "purchase_amount": _as_float(summary.get("pchs_amt_smtl_amt")),
            "unrealized_pnl": _as_float(summary.get("evlu_pfls_smtl_amt")),
        },
    }


def get_positions(config: KISConfig | None = None) -> dict[str, Any]:
    """Fetch current KRX equity holdings (``output1``)."""
    cfg = config or load_config()
    payload = _balance(cfg)
    rows = []
    for item in _records(payload, "output1"):
        quantity = _quantity(item, "hldg_qty")
        if quantity == 0:
            continue
        rows.append({
            "symbol": _required_text(item, "pdno"),
            "market": "KRX",
            "currency": "KRW",
            "name": item.get("prdt_name", ""),
            "quantity": quantity,
            "average_cost": _as_float(item.get("pchs_avg_pric")),
            "current_price": _as_float(item.get("prpr")),
            "unrealized_pnl": _as_float(item.get("evlu_pfls_amt")),
            "unrealized_pnl_rate": _as_float(item.get("evlu_pfls_rt")),
        })

    return {"status": "ok", "profile": cfg.profile, "is_paper": cfg.is_paper,
            "account_scope": _account_scope(cfg), "positions": rows}


def get_open_orders(
    config: KISConfig | None = None,
    *,
    include_executions: bool = False,
) -> dict[str, Any]:
    """Fetch today's orders, split into still-open vs already-executed.

    Asks every venue in ``_EXCHANGE_IDS_INQUIRY`` and merges, because the
    endpoint's EXCG_ID_DVSN_CD buckets do not overlap — see that constant.
    """
    cfg = config or load_config()
    today = _kst_today()

    items: list[Mapping[str, Any]] = []
    seen: dict[tuple[str, str], dict] = {}
    venue_errors: list[str] = []
    for exchange_id in _EXCHANGE_IDS_INQUIRY:
        try:
            payload = _get_paginated(
                cfg,
                "/uapi/domestic-stock/v1/trading/inquire-daily-ccld",
                tr_id=_TR_DAILY_CCLD[cfg.environment],
                params={
                    "CANO": cfg.account_no,
                    "ACNT_PRDT_CD": cfg.account_product_code,
                    "INQR_STRT_DT": today,
                    "INQR_END_DT": today,
                    "SLL_BUY_DVSN_CD": "00",
                    "PDNO": "",
                    "CCLD_DVSN": "00",
                    "ORD_GNO_BRNO": "",
                    "ODNO": "",
                    "INQR_DVSN_3": "00",
                    "INQR_DVSN_1": "",
                    "INQR_DVSN": "00",
                    "EXCG_ID_DVSN_CD": exchange_id,
                    "CTX_AREA_FK100": "",
                    "CTX_AREA_NK100": "",
                },
            )
        except KISAPIError as exc:
            # Collect every failed venue before refusing an incomplete result.
            venue_errors.append(f"{exchange_id}: {exc}")
            continue
        venue_orders = set()
        for item in _records(payload, "output1"):
            key = (_required_text(item, "ord_dt"), _required_text(item, "odno"))
            if key[0] != today:
                raise KISAPIError("KIS returned an order outside the requested KST day. Refresh the inquiry.")
            if key in venue_orders:
                raise KISAPIError("Repeated KIS order within one venue. Refresh the inquiry.")
            venue_orders.add(key)
            row = _order_to_dict(item)
            if key in seen:
                if seen[key] != row:
                    raise KISAPIError("KIS venues returned conflicting order records. Refresh the inquiry.")
                continue
            seen[key] = row
            items.append(row)

    open_orders, executions = [], []
    if venue_errors:
        raise KISAPIError("KIS order inquiry is incomplete: " + "; ".join(venue_errors))
    for row in items:
        if row["remaining_quantity"] > 0:
            open_orders.append(row)
        if include_executions and row["filled_quantity"] > 0:
            executions.append(row)

    result: dict[str, Any] = {
        "status": "ok",
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "open_orders": open_orders,
    }
    if include_executions:
        result["execution_scope"] = "kis_order_totals"
        result["executions"] = executions
    return result


def get_quote(symbol: str, *, config: KISConfig | None = None, **_: Any) -> dict[str, Any]:
    """Fetch the current price snapshot for a 6-digit KRX ticker."""
    cfg = config or load_config()
    ticker = str(symbol or "").strip().upper()

    try:
        payload = _get(
            cfg,
            "/uapi/domestic-stock/v1/quotations/inquire-price",
            tr_id=_TR_PRICE,
            params={"FID_COND_MRKT_DIV_CODE": _MARKET_DIV_KRX, "FID_INPUT_ISCD": ticker},
        )
    except KISAPIError as exc:
        return {"status": "error", "error": str(exc), "symbol": ticker}

    row = payload.get("output")
    if not isinstance(row, Mapping) or row.get("stck_shrn_iscd") != ticker:
        raise KISAPIError("Missing or mismatched KIS ticker. Check the KRX code.")
    return {
        "status": "ok",
        "symbol": ticker,
        "quote": {
            "last": _positive(row, "stck_prpr"),
            "open": _as_float(row.get("stck_oprc")),
            "high": _as_float(row.get("stck_hgpr")),
            "low": _as_float(row.get("stck_lwpr")),
            "reference_price": _as_float(row.get("stck_sdpr")),
            "change_rate": _as_float(row.get("prdy_ctrt")),
            "volume": _as_float(row.get("acml_vol")),
        },
    }


def get_historical_bars(
    symbol: str,
    *,
    config: KISConfig | None = None,
    period: str = "1d",
    limit: int = 100,
) -> dict[str, Any]:
    """Fetch daily/weekly/monthly OHLCV bars for a 6-digit KRX ticker.

    ``period`` tokens: ``1d``/``1D`` → daily, ``1w`` → weekly, ``1M`` →
    monthly. Intraday periods are not exposed by this endpoint and fail
    closed instead of silently substituting daily bars.
    """
    cfg = config or load_config()
    ticker = str(symbol or "").strip().upper()
    token = period.strip()
    period_code = {"1d": "D", "1D": "D", "1w": "W", "1M": "M"}.get(token)
    if period_code is None:
        return {
            "status": "error",
            "error": f"unsupported period: {period!r}; supported: ['1d', '1w', '1M']",
            "symbol": ticker,
        }

    end = _kst_today()
    try:
        payload = _get(
            cfg,
            "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
            tr_id=_TR_CHART,
            params={
                "FID_COND_MRKT_DIV_CODE": _MARKET_DIV_KRX,
                "FID_INPUT_ISCD": ticker,
                "FID_INPUT_DATE_1": "19900101",
                "FID_INPUT_DATE_2": end,
                "FID_PERIOD_DIV_CODE": period_code,
                "FID_ORG_ADJ_PRC": "0",
            },
        )
    except KISAPIError as exc:
        return {"status": "error", "error": str(exc), "symbol": ticker}

    capped = max(int(limit), 0)
    bars = []
    if capped:
        instrument = payload.get("output1")
        if not isinstance(instrument, Mapping) or instrument.get("stck_shrn_iscd") != ticker:
            raise KISAPIError("Missing or mismatched KIS history ticker. Check the KRX code.")
        bars = [_bar_to_dict(item) for item in reversed(_records(payload, "output2"))]
        if not bars or any(a["time"] >= b["time"] for a, b in zip(bars, bars[1:])):
            raise KISAPIError("Missing or unordered KIS history. Check the instrument and date range.")
    return {"status": "ok", "symbol": ticker, "period": period, "bars": bars[-capped:]}


def _whole(value: Any, minimum: int) -> bool:
    return (type(value) is int or type(value) is float and value.is_integer()) and minimum <= value <= 2**53 - 1


def _receipt(payload: Mapping[str, Any]) -> tuple[str, str] | None:
    """Accept either documented casing, never conflicting receipt identifiers."""
    output = payload.get("output")
    if str(payload.get("rt_cd")) != "0" or not isinstance(output, Mapping):
        return None
    fields = []
    for key in ("ODNO", "KRX_FWDG_ORD_ORGNO"):
        value = output.get(key, output.get(key.lower()))
        if (not isinstance(value, str) or not re.fullmatch(r"[0-9]+", value.strip())
                or output.get(key.lower(), value) != value):
            return None
        fields.append(value.strip())
    return fields[0], fields[1]


def place_order(
    config: KISConfig | None = None,
    *,
    symbol: str,
    side: str,
    quantity: float | None = None,
    notional: float | None = None,
    order_type: str = "market",
    limit_price: float | None = None,
    time_in_force: str = "day",
) -> dict[str, Any]:
    """Place an order against the account matching ``config``'s environment.

    Paper-vs-live is structural in two ways: the very first check refuses any
    non-paper config (this connector wires no live-trade profile yet, see
    ``_LIVE_ORDER_ERROR`), and — for the paper case that does proceed —
    :func:`_get`/:func:`_post` send the request to ``config.base_url``, the
    real KIS paper host.

    Args:
        symbol: 6-digit KRX ticker, e.g. ``"005930"``.
        side: ``buy`` or ``sell``.
        quantity: Share quantity (KIS trades whole shares only).
        order_type: ``market`` or ``limit``.
        limit_price: Required for limit orders (whole KRW won only).
    """
    cfg = config or load_config()

    # ---- HARD GUARD: no live-trade profile wired yet (must run first) ----
    if not cfg.is_paper or cfg.profile != "paper":
        return {"status": "error", "error": _LIVE_ORDER_ERROR}
    if cfg.readonly is not False:
        return {"status": "error", "error": "Select kis-paper-trade to submit a demo request."}

    ticker = str(symbol or "").strip().upper()
    if not re.fullmatch(r"[0-9]{6}", ticker):
        return {"status": "error", "error": "Use a six-digit KRX ticker."}

    side_token = str(side or "").strip().lower()
    if side_token not in ("buy", "sell"):
        return {"status": "error", "error": "side must be 'buy' or 'sell'"}

    type_token = str(order_type or "").strip().lower()
    if type_token not in ("market", "limit"):
        return {"status": "error", "error": "order_type must be 'market' or 'limit'"}

    if notional is not None:
        return {"status": "error", "error": "KIS requires a share quantity; notional-based sizing is not supported"}
    if not _whole(quantity, 1):
        return {"status": "error", "error": "quantity must be a positive whole number of shares"}
    qty = int(quantity)
    if error := order_terms_error("kis", "paper", type_token, limit_price, time_in_force):
        return {"status": "error", "error": error}
    if type_token == "limit" and not _whole(limit_price, 1):
        return {"status": "error", "error": "limit_price must be a positive whole KRW amount"}

    ord_dvsn = "00" if type_token == "limit" else "01"  # 00=지정가, 01=시장가
    unit_price = str(int(limit_price)) if type_token == "limit" else "0"
    tr_id = (_TR_ORDER_BUY if side_token == "buy" else _TR_ORDER_SELL)[cfg.environment]

    payload = _post(
        cfg,
        "/uapi/domestic-stock/v1/trading/order-cash",
        tr_id=tr_id,
        body={
            "CANO": cfg.account_no,
            "ACNT_PRDT_CD": cfg.account_product_code,
            "PDNO": ticker,
            "ORD_DVSN": ord_dvsn,
            "ORD_QTY": str(qty),
            "ORD_UNPR": unit_price,
            "EXCG_ID_DVSN_CD": _EXCHANGE_ID_KRX,
        },
    )

    receipt = _receipt(payload)
    if not receipt:
        return {"status": "error", "error": "Order unconfirmed. Check KIS paper orders before retrying."}
    return {
        "status": "ok",
        "error": None,
        "order_id": receipt[0],
        "order_branch": receipt[1],
        "symbol": ticker,
        "side": side_token,
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "order_type": type_token,
        "quantity": qty,
        "limit_price": float(limit_price) if type_token == "limit" else None,
    }


def cancel_order(
    config: KISConfig | None = None,
    order_id: str = "",
    *,
    symbol: str | None = None,
    order_branch: str = "",
    quantity: float | None = None,
) -> dict[str, Any]:
    """Cancel a resting order via the KIS order-modify/cancel endpoint.

    Args:
        order_id: The broker order number (``ODNO``) from :func:`place_order`.
        order_branch: The branch code (``KRX_FWDG_ORD_ORGNO``) returned
            alongside ``order_id`` by :func:`place_order` — KIS requires it to
            identify which order to cancel. When omitted, it is looked up from
            today's order list (:func:`get_open_orders`) by ``order_id``, so a
            caller that only has the id (e.g. a later agent turn) can still
            cancel.
        quantity: Quantity to cancel; omit or ``0`` to cancel the full
            remaining quantity (``전량``).
    """
    cfg = config or load_config()

    # ---- HARD GUARD: no live-trade profile wired yet (must run first) ----
    if not cfg.is_paper or cfg.profile != "paper":
        return {"status": "error", "error": _LIVE_ORDER_ERROR}
    if cfg.readonly is not False:
        return {"status": "error", "error": "Select kis-paper-trade to submit a demo request."}

    clean_id = str(order_id or "").strip()
    if not re.fullmatch(r"[0-9]+", clean_id):
        return {"status": "error", "error": "Use the numeric KIS order_id."}
    if quantity is not None and not _whole(quantity, 0):
        return {"status": "error", "error": "quantity must be 0 (cancel all) or a whole number of shares"}

    if not isinstance(order_branch, str):
        return {"status": "error", "error": "Use the KIS order_branch as text."}
    branch = order_branch.strip()
    if not branch:
        branch = _lookup_order_branch(cfg, clean_id, symbol)
    if not re.fullmatch(r"[0-9]+", branch):
        return {
            "status": "error",
            "error": (
                f"could not find order_branch (KRX_FWDG_ORD_ORGNO) for order_id "
                f"{clean_id!r} in today's order list; pass order_branch explicitly"
            ),
        }

    qty = int(quantity) if quantity else 0
    payload = _post(
        cfg,
        "/uapi/domestic-stock/v1/trading/order-rvsecncl",
        tr_id=_TR_ORDER_CANCEL[cfg.environment],
        body={
            "CANO": cfg.account_no,
            "ACNT_PRDT_CD": cfg.account_product_code,
            "KRX_FWDG_ORD_ORGNO": branch,
            "ORGN_ODNO": clean_id,
            "ORD_DVSN": "00",
            "RVSE_CNCL_DVSN_CD": "02",  # 02=취소
            "ORD_QTY": str(qty),
            "ORD_UNPR": "0",
            "QTY_ALL_ORD_YN": "N" if qty else "Y",
            "EXCG_ID_DVSN_CD": _EXCHANGE_ID_KRX,
        },
    )

    receipt = _receipt(payload)
    if not receipt:
        return {"status": "error", "cancel_state": "unknown",
                "error": "Cancellation unconfirmed. Check KIS paper orders before retrying."}
    return {
        "status": "ok",
        "error": None,
        "cancel_request_id": receipt[0],
        "cancel_request_branch": receipt[1],
        "order_id": clean_id,
        "symbol": symbol.strip().upper() if isinstance(symbol, str) and symbol.strip() else None,
        "profile": cfg.profile,
        "is_paper": cfg.is_paper,
        "cancel_state": "requested",
        "cancellation_confirmed": False,
    }


# ---------------------------------------------------------------------------
# SDK plumbing
# ---------------------------------------------------------------------------


def _lookup_order_branch(cfg: KISConfig, order_id: str, symbol: str | None) -> str:
    """Resolve ``KRX_FWDG_ORD_ORGNO`` for ``order_id`` from today's order list.

    ``place_order`` returns the branch code directly, but a caller that only
    kept the order id (e.g. a later agent turn) has no other way to recover
    it, and KIS requires it to identify which order ``cancel_order`` targets.
    """
    try:
        orders = get_open_orders(cfg, include_executions=False)
    except (KISAPIError, KISConfigError):
        return ""
    matches = [row for row in orders["open_orders"] if row.get("order_id") == order_id]
    if len(matches) != 1 or (symbol and matches[0].get("symbol") != symbol.strip().upper()):
        return ""
    branch = matches[0].get("order_branch")
    return branch.strip() if isinstance(branch, str) else ""


def _balance(cfg: KISConfig) -> dict[str, Any]:
    return _get_paginated(
        cfg,
        "/uapi/domestic-stock/v1/trading/inquire-balance",
        tr_id=_TR_BALANCE[cfg.environment],
        params={
            "CANO": cfg.account_no,
            "ACNT_PRDT_CD": cfg.account_product_code,
            "AFHR_FLPR_YN": "N",
            "OFL_YN": "",
            "INQR_DVSN": "02",
            "UNPR_DVSN": "01",
            "FUND_STTL_ICLD_YN": "N",
            "FNCG_AMT_AUTO_RDPT_YN": "N",
            "PRCS_DVSN": "01",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        },
    )


def _token_cache_path(cfg: KISConfig) -> Path:
    return get_runtime_root() / f"kis-token-{cfg.environment}.json"


def _access_token(cfg: KISConfig) -> str:
    """Return a cached or freshly issued OAuth token for ``cfg``'s host.

    KIS rate-limits token issuance to once per minute, so a valid cached token
    (keyed by the configured app_key, with a safety margin before its reported
    expiry) is always preferred over a fresh call.
    """
    path = _token_cache_path(cfg)
    now = time.time()
    if path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if (
                cached.get("app_key") == cfg.app_key
                and float(cached.get("expires_at", 0)) > now
            ):
                return str(cached["access_token"])
        except (OSError, ValueError, json.JSONDecodeError, KeyError):
            pass

    try:
        response = requests.post(
            f"{cfg.base_url}/oauth2/tokenP",
            json={"grant_type": "client_credentials", "appkey": cfg.app_key, "appsecret": cfg.app_secret},
            headers={"content-type": "application/json; charset=utf-8"},
            timeout=cfg.timeout,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise KISAPIError(f"KIS token request failed ({type(exc).__name__}). Check connectivity.") from None
    if not 200 <= response.status_code < 300:
        raise KISAPIError(f"KIS token issuance returned HTTP {response.status_code}. Check the configured environment.")

    body = response.json()
    token = str(body.get("access_token") or "")
    if not token:
        # Never echo the body: it is the token endpoint, and a field there may be
        # a secret rather than diagnostic text.
        raise KISAPIError("KIS token issuance returned no access_token.")
    expires_in = float(body.get("expires_in") or 0) or _DEFAULT_TOKEN_TTL_SECONDS

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({
        "app_key": cfg.app_key,
        "access_token": token,
        "expires_at": now + max(expires_in - _TOKEN_REFRESH_MARGIN_SECONDS, 0),
    })
    # Owner-only before the token is written: writing first and chmod-ing after
    # leaves a window in which other local users can read it. fchmod also
    # tightens a file an earlier version created with the default mode.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    if hasattr(os, "fchmod"):
        os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(payload)
    return token


def _headers(cfg: KISConfig, tr_id: str, tr_cont: str) -> dict[str, str]:
    return {
        "content-type": "application/json; charset=utf-8",
        "authorization": f"Bearer {_access_token(cfg)}",
        "appkey": cfg.app_key,
        "appsecret": cfg.app_secret,
        "tr_id": tr_id,
        "tr_cont": tr_cont,
        "custtype": "P",
    }


def _get(cfg: KISConfig, path: str, *, tr_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
    body, _headers_out = _request(cfg, "GET", path, tr_id=tr_id, params=params)
    return body


def _post(cfg: KISConfig, path: str, *, tr_id: str, body: Mapping[str, Any]) -> dict[str, Any]:
    try:
        payload, _headers_out = _request(cfg, "POST", path, tr_id=tr_id, body=body)
    except KISAPIError:
        # The original response may contain private broker text. Do not replay.
        raise KISAPIError("KIS request unconfirmed. Check paper orders before retrying.") from None
    return payload


def _get_paginated(
    cfg: KISConfig,
    path: str,
    *,
    tr_id: str,
    params: Mapping[str, Any],
    rows_key: str = "output1",
) -> dict[str, Any]:
    """Follow KIS's ``tr_cont`` continuation protocol, merging every page's rows.

    A response ``tr_cont`` header of ``F`` (first page, more follows) or ``M``
    (middle page, more follows) means another page exists; the client echoes
    that response's ``ctx_area_fk100``/``ctx_area_nk100`` into the next
    request and sends request header ``tr_cont: "N"`` on every call after the
    first, per the official ``inquire_balance``/``inquire_daily_ccld``
    examples. Anything else (``D``/``E``, or an absent header) is the last
    page. Capped at :data:`_MAX_CONTINUATION_PAGES` so a misbehaving response
    cannot page forever; reaching the cap while KIS still reports more pages
    raises instead of returning the rows read so far, because a short position
    list is indistinguishable from a complete one downstream.

    Raises:
        KISAPIError: If KIS still reports more pages after the cap.
    """
    rows: list[Any] = []
    last_body: dict[str, Any] = {}
    tr_cont = ""
    page_params = dict(params)
    cursors = set()
    for _ in range(_MAX_CONTINUATION_PAGES):
        body, headers = _request(cfg, "GET", path, tr_id=tr_id, params=page_params, tr_cont=tr_cont)
        last_body = body
        rows.extend(_records(body, rows_key))
        if str(headers.get("tr_cont", "")) not in ("F", "M"):
            break
        cursor = (body.get("ctx_area_fk100", ""), body.get("ctx_area_nk100", ""))
        if not all(isinstance(part, str) for part in cursor) or not any(part.strip() for part in cursor) or cursor in cursors:
            raise KISAPIError("Missing or repeated KIS continuation. Refusing a truncated inquiry.")
        cursors.add(cursor)
        page_params = dict(params)
        page_params["CTX_AREA_FK100"], page_params["CTX_AREA_NK100"] = cursor
        tr_cont = "N"
    else:
        raise KISAPIError(
            f"KIS {path} still reported more pages after {_MAX_CONTINUATION_PAGES}; "
            "refusing to return a truncated result as if it were complete"
        )
    merged = dict(last_body)
    merged[rows_key] = rows
    return merged


def _request(
    cfg: KISConfig,
    method: str,
    path: str,
    *,
    tr_id: str,
    params: Mapping[str, Any] | None = None,
    body: Mapping[str, Any] | None = None,
    tr_cont: str = "",
) -> tuple[dict[str, Any], Mapping[str, str]]:
    if method.upper() != "GET" and (method.upper() != "POST" or cfg.profile != "paper" or cfg.readonly is not False):
        raise KISConfigError("KIS writes require the paper trading profile.")
    missing = _missing_fields(cfg)
    if missing:
        raise KISConfigError(f"KIS connector not configured: missing {', '.join(missing)}.")

    for attempt in (0, 1):
        try:
            response = requests.request(
                method.upper(),
                f"{cfg.base_url}{path}",
                headers=_headers(cfg, tr_id, tr_cont),
                params=dict(params or {}),
                json=dict(body) if body is not None else None,
                timeout=cfg.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise KISAPIError(f"KIS request failed ({type(exc).__name__}). Check connectivity.") from None

        if 300 <= response.status_code < 400:
            raise KISAPIError("KIS redirect refused. Check the configured environment.")

        if response.status_code >= 400:
            message = _error_message(response)
            # KIS issues ONE token per app_key: a token minted for the other
            # environment (or by another process sharing the key) silently
            # invalidates this one long before the cached expires_at. The cache
            # still looks valid, so without this the connector fails every call
            # until the file ages out — which would silently mute monitoring.
            if attempt == 0 and _is_expired_token(message):
                _clear_token_cache(cfg)
                if method.upper() != "GET":
                    raise KISAPIError("KIS token expired. Check paper orders before retrying.")
                continue
            if response.status_code in (401, 403):
                raise KISAPIError("KIS API authentication failed: check app_key/app_secret.")
            raise KISAPIError(f"KIS API returned HTTP {response.status_code}: {message}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise KISAPIError("KIS API returned invalid JSON.") from exc
        if not isinstance(payload, dict):
            raise KISAPIError("KIS API returned a non-object response.")
        if method.upper() == "GET" and payload.get("rt_cd") is None:
            raise KISAPIError("Missing KIS rt_cd. Refresh the inquiry.")
        if payload.get("rt_cd") is not None and str(payload["rt_cd"]) != "0":
            message = _error_message(response)
            if attempt == 0 and _is_expired_token(message):
                _clear_token_cache(cfg)
                if method.upper() != "GET":
                    raise KISAPIError("KIS token expired. Check paper orders before retrying.")
                continue
            raise KISAPIError(f"KIS API rejected the request: {message}")
        return payload, response.headers
    raise KISAPIError("KIS API rejected the token twice; re-issue failed.")


def _is_expired_token(message: str) -> bool:
    """Recognize the broker's explicit token-expiry rejection."""
    low = message.lower()
    return "만료된 token" in low or "expired" in low and "token" in low


def _clear_token_cache(cfg: KISConfig) -> None:
    """Discard this environment's rejected token before one bounded retry."""
    try:
        _token_cache_path(cfg).unlink(missing_ok=True)
    except OSError:
        pass


def _error_message(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip() or response.reason or "request failed"
    if isinstance(payload, Mapping):
        for key in ("msg1", "error_description", "message"):
            value = payload.get(key)
            if value:
                return str(value)
    return str(payload)


def _missing_fields(cfg: KISConfig) -> list[str]:
    missing = []
    if not cfg.app_key:
        missing.append("app_key")
    if not cfg.app_secret:
        missing.append("app_secret")
    if not cfg.account_no:
        missing.append("account_no")
    return missing


def _public_config(cfg: KISConfig) -> dict[str, Any]:
    data = asdict(cfg)
    if data.get("app_key"):
        data["app_key"] = data["app_key"][:6] + "***"
    if data.get("app_secret"):
        data["app_secret"] = "***redacted***"
    return data


def _account_scope(cfg: KISConfig) -> str:
    # Compare the account requested on each read without exposing CANO.
    return sha256(json.dumps([cfg.environment, cfg.account_no, cfg.account_product_code]).encode()).hexdigest()


def _records(payload, key):
    rows = payload.get(key)
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise KISAPIError(f"KIS {key} inquiry is incomplete. Refresh before using it.")
    return rows


def _required_text(row, key):
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise KISAPIError(f"Missing KIS {key}. Refresh the inquiry.")
    return value.strip()


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, str) and not value.strip():
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise KISAPIError("Invalid KIS amount. Refresh the inquiry.") from None
    if isinstance(value, bool) or not math.isfinite(number):
        raise KISAPIError("Invalid KIS amount. Refresh the inquiry.")
    return number


def _number(row, key):
    value = _as_float(row.get(key))
    if value is None:
        raise KISAPIError(f"Missing KIS {key}. Refresh the inquiry.")
    return value


def _positive(row, key):
    value = _number(row, key)
    if value <= 0:
        raise KISAPIError(f"Invalid KIS {key}. Check the market session.")
    return value


def _quantity(row, key):
    value = _number(row, key)
    if value < 0 or value >= 2**53 or not value.is_integer():
        raise KISAPIError(f"Invalid KIS {key}. Check the share quantity.")
    return value


def _order_to_dict(item: Any) -> dict[str, Any]:
    side = {"01": "sell", "02": "buy"}.get(item.get("sll_buy_dvsn_cd"))
    named = {"매수": "buy", "매도": "sell"}.get(item.get("sll_buy_dvsn_cd_name"))
    if side and named and side != named:
        raise KISAPIError("KIS order side fields disagree. Refresh the inquiry.")
    filled = _quantity(item, "tot_ccld_qty")
    remaining = _quantity(item, "rmn_qty")
    quantity = _quantity(item, "ord_qty") if item.get("ord_qty") not in (None, "") else None
    # Cancelled shares may account for a gap between the two sides.
    if quantity is not None and (quantity == 0 or filled + remaining > quantity):
        raise KISAPIError("Inconsistent KIS order quantities. Check the order in KIS and refresh.")
    return {
        "order_id": _required_text(item, "odno"),
        "order_date": _required_text(item, "ord_dt"),
        "order_branch": item.get("ord_gno_brno", ""),
        "symbol": _required_text(item, "pdno"),
        "name": item.get("prdt_name", ""),
        "side": side or named,
        "order_type": item.get("ord_dvsn_name", ""),
        "quantity": quantity,
        "filled_quantity": filled,
        "remaining_quantity": remaining,
        "price": _as_float(item.get("ord_unpr")),
        "avg_fill_price": _as_float(item.get("avg_prvs")),
        "ordered_at": item.get("ord_tmd", ""),
    }


def _bar_to_dict(item: Any) -> dict[str, Any]:
    day = _required_text(item, "stck_bsop_date")
    try:
        if datetime.strptime(day, "%Y%m%d").strftime("%Y%m%d") != day:
            raise ValueError
    except ValueError:
        raise KISAPIError("Invalid KIS bar date. Check the requested history.") from None
    row = {
        "time": day,
        "open": _positive(item, "stck_oprc"),
        "high": _positive(item, "stck_hgpr"),
        "low": _positive(item, "stck_lwpr"),
        "close": _positive(item, "stck_clpr"),
        "volume": _quantity(item, "acml_vol"),
    }
    if any(not row["low"] <= row[key] <= row["high"] for key in ("open", "close")):
        raise KISAPIError("Inconsistent KIS price range. Check the requested history.")
    return row
