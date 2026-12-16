"""eToro copy-trading workflows."""

from __future__ import annotations

import math
import re
import time
import uuid
from typing import Any

from src.trading.order_terms import write_profile_error
from src.trading.connectors.etoro.client import (
    COPY_TRADING_PAPER_UNSUPPORTED,
    EtoroAPIError,
    EtoroConfig,
    copy_root,
    make_client,
)

# ``COPY_TRADING_PAPER_UNSUPPORTED`` is defined beside ``copy_root``, which is
# what structurally enforces it; service.py still imports it from here.
_REFERENCE_ID_RE = re.compile(r"^[A-Za-z0-9._~-]{1,35}$")


def _base(cfg: EtoroConfig) -> dict[str, Any]:
    return {
        "profile": cfg.profile,
        "environment": cfg.environment,
        "paper_guard": "path_separated_key_bound",
    }


def _error(cfg: EtoroConfig, message: str, **extra: Any) -> dict[str, Any]:
    return {"status": "error", "error": message, **_base(cfg), **extra}


def _reject_copy_on_paper(cfg: EtoroConfig) -> dict[str, Any] | None:
    if cfg.is_paper:
        return _error(
            cfg,
            COPY_TRADING_PAPER_UNSUPPORTED,
            error_code="copy_unavailable_on_paper",
        )
    return None


def copy_precheck(
    config: EtoroConfig | None = None,
    *,
    parent_cid: int,
    amount: float,
    request_id: str | None = None,
) -> dict[str, Any]:
    from src.trading.connectors.etoro.client import load_config

    cfg = config or load_config()
    blocked = _reject_copy_on_paper(cfg)
    if blocked is not None:
        return blocked
    if type(parent_cid) is not int or not 0 < parent_cid < 2**63 or isinstance(amount, bool):
        return _error(cfg, "Provide a positive integer parent_cid and a numeric amount.")
    try:
        clean_amount = float(amount)
    except (TypeError, ValueError, OverflowError):
        return _error(cfg, "amount must be a finite positive number in account currency")
    if not math.isfinite(clean_amount) or clean_amount <= 0:
        return _error(cfg, "amount must be a finite positive number in account currency")

    body = {"parentCID": int(parent_cid), "amount": clean_amount}
    req_id = (request_id or str(uuid.uuid4())).strip()
    path = f"{copy_root(cfg)}/eligibility"
    try:
        payload = make_client(cfg).request("POST", path, json_body=body, request_id=req_id)
    except EtoroAPIError as exc:
        return _error(cfg, str(exc), request_id=req_id)

    return {"status": "ok", **_base(cfg), "request_id": req_id, "result": payload}


def copy_start_or_adjust(
    config: EtoroConfig | None = None,
    *,
    parent_cid: int,
    amount: float,
    reference_id: str,
    request_id: str | None = None,
) -> dict[str, Any]:
    from src.trading.connectors.etoro.client import load_config

    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal
    blocked = _reject_copy_on_paper(cfg)
    if blocked is not None:
        return blocked
    if type(parent_cid) is not int or not 0 < parent_cid < 2**63 or isinstance(amount, bool):
        return _error(cfg, "Provide a positive integer parent_cid and a numeric amount.")
    try:
        clean_amount = float(amount)
    except (TypeError, ValueError, OverflowError):
        return _error(cfg, "amount must be a finite non-zero number in account currency")
    if not math.isfinite(clean_amount) or clean_amount == 0:
        return _error(cfg, "amount must be a finite non-zero number in account currency")
    ref = reference_id if isinstance(reference_id, str) else ""
    if not _REFERENCE_ID_RE.fullmatch(ref) or ref in (".", ".."):
        return _error(
            cfg,
            "reference_id must be 1-35 URL-safe characters (letters, digits, '.', '_', '~', '-')",
        )

    body = {
        "parentCID": int(parent_cid),
        "amount": clean_amount,
        "referenceID": ref,
    }
    req_id = (request_id or str(uuid.uuid4())).strip()
    path = copy_root(cfg)
    try:
        payload = make_client(cfg).request("POST", path, json_body=body, request_id=req_id)
    except EtoroAPIError:
        payload = None
    return _copy_receipt(cfg, payload, req_id, parent_cid=parent_cid, amount=clean_amount, reference_id=ref)


def copy_poll(
    config: EtoroConfig | None = None,
    *,
    reference_id: str,
    request_id: str | None = None,
) -> dict[str, Any]:
    from src.trading.connectors.etoro.client import load_config

    cfg = config or load_config()
    blocked = _reject_copy_on_paper(cfg)
    if blocked is not None:
        return blocked
    ref = reference_id if isinstance(reference_id, str) else ""
    if not _REFERENCE_ID_RE.fullmatch(ref) or ref in (".", ".."):
        return _error(cfg, "Provide the original valid reference_id.")

    req_id = (request_id or str(uuid.uuid4())).strip()
    path = f"{copy_root(cfg)}/{ref}"
    try:
        payload = make_client(cfg).request("GET", path, request_id=req_id, allow_retry=True)
    except EtoroAPIError:
        payload = None
    state = _copy_state(payload, ref)
    metadata = dict(reference_id=ref, request_id=req_id, copy_state=state,
                    completed=state in ("completed", "failed", "succeeded"))
    if state in ("unknown", "failed"):
        return _error(cfg, "Check the copy operation in eToro before retrying.", **metadata)
    return {"status": "ok", **_base(cfg), **metadata, "result": payload}


def copy_close(
    config: EtoroConfig | None = None,
    *,
    mirror_id: int,
    unregister_type: str = "Close",
    request_id: str | None = None,
) -> dict[str, Any]:
    from src.trading.connectors.etoro.client import load_config

    cfg = config or load_config()
    if refusal := write_profile_error(cfg.profile):
        return refusal
    blocked = _reject_copy_on_paper(cfg)
    if blocked is not None:
        return blocked
    if type(mirror_id) is not int or not 0 < mirror_id < 2**63:
        return _error(cfg, "Provide a positive integer mirror_id.")
    action = unregister_type
    if action not in ("Close", "Detach"):
        return _error(cfg, "unregister_type must be 'Close' or 'Detach'")

    req_id = (request_id or str(uuid.uuid4())).strip()
    path = f"{copy_root(cfg)}/close"
    body = {"mirrorID": int(mirror_id), "unregisterType": action}
    try:
        payload = make_client(cfg).request("POST", path, json_body=body, request_id=req_id)
    except EtoroAPIError:
        payload = None
    return _copy_receipt(cfg, payload, req_id, mirror_id=mirror_id, unregister_type=action)


def copy_poll_until_complete(
    config: EtoroConfig | None = None,
    *,
    reference_id: str,
    timeout_s: float = 30.0,
    interval_s: float = 1.0,
) -> dict[str, Any]:
    from src.trading.connectors.etoro.client import load_config

    cfg = config or load_config()
    blocked = _reject_copy_on_paper(cfg)
    if blocked is not None:
        return blocked
    deadline = time.monotonic() + max(1.0, float(timeout_s))
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = copy_poll(cfg, reference_id=reference_id)
        if last.get("status") != "ok":
            return last
        if last["completed"]:
            return last
        time.sleep(max(0.2, float(interval_s)))
    last["completed"] = False
    last["status"] = "error"
    last["error"] = "copy operation polling timed out"
    return last


def _copy_receipt(cfg, payload, request_id, **expected):
    """Require an unambiguous acknowledgement before reporting submission."""
    unknown = _error(
        cfg, "Copy request unconfirmed. Check the account and copy relationship before retrying.",
        request_id=request_id, outcome="unknown", retryable=False, execution_confirmed=False,
        error_code="order_outcome_unknown", **expected,
    )
    if not isinstance(payload, dict):
        return unknown
    tokens = set()
    fields = {
        "reference_id": ("referenceID", "referenceId"), "parent_cid": ("parentCID", "parentCid"),
        "mirror_id": ("mirrorID", "mirrorId"), "unregister_type": ("unregisterType",), "amount": ("amount",),
    }
    for row in (payload, payload.get("data", {})):
        if (not isinstance(row, dict) or row.get("success", True) is not True or row.get("isSuccess", True) is not True
                or str(row.get("status", "")).lower() in ("failed", "rejected", "error", "cancelled", "canceled")
                or any(row.get(k) for k in ("error", "errors", "errorCode", "errorMessage"))
                or any(row.get(k, request_id) != request_id for k in ("requestID", "requestId"))):
            return unknown
        for field, value in expected.items():
            for key in fields[field]:
                if key in row and (isinstance(row[key], bool) or row[key] != value
                                   or (type(value) is int and type(row[key]) is not int)):
                    return unknown
        for key in ("token", "Token"):
            if key in row:
                token = row[key]
                if not isinstance(token, str) or not token or token.strip() != token or not token.isprintable():
                    return unknown
                tokens.add(token)
    if len(tokens) != 1:
        return unknown
    return {"status": "ok", **_base(cfg), "request_id": request_id, "token": tokens.pop(),
            "execution_confirmed": False, **expected}


def _copy_state(payload, reference):
    """Distinguish a finished operation from a confirmed successful one."""
    if not isinstance(payload, dict):
        return "unknown"
    completion = set()
    success = set()
    failed = False
    for row in (payload, payload.get("data", {})):
        if not isinstance(row, dict) or any(row.get(k, reference) != reference for k in ("referenceID", "referenceId")):
            return "unknown"
        for key, flags in (("isCompleted", completion), ("completed", completion), ("isSuccess", success)):
            if key in row:
                if type(row[key]) is not bool:
                    return "unknown"
                flags.add(row[key])
        status = str(row.get("status", "")).lower()
        if (status in ("failed", "rejected", "error", "cancelled", "canceled")
                or row.get("success", True) is False
                or any(row.get(k) for k in ("error", "errors", "errorCode", "errorMessage"))):
            failed = True
        elif status in ("completed", "done"):
            completion.add(True)
        elif status == "success":
            success.add(True)
        elif status in ("pending", "processing", "queued"):
            completion.add(False)
    if failed:
        return "failed"
    if len(completion) > 1 or len(success) > 1:
        return "unknown"
    if False in completion:
        return "pending"
    if success:
        return "succeeded" if True in success else "failed"
    return "completed" if completion else "unknown"
