"""Classify why a turn failed into a closed vocabulary every frontend can render.

A failed turn carries a free-text ``reason`` (often a provider's raw error body,
which can name the user's account) and sometimes an ``error_code``. Frontends
must never show that text as the explanation. They render the ``kind`` from
this module instead: one sentence of cause and one action, in the user's
language, owned by the frontend. The raw reason stays in logs and in the
collapsed "details" disclosure only after redaction.

The classifier reads the shape of the reason (HTTP status, provider error
``type``/``code`` tokens, a few fixed phrases our own code raises); it never
decides anything about a provider by its name.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Literal, Optional

FailureKind = Literal[
    "llm_not_configured",
    "llm_auth",
    "llm_billing",
    "llm_rate_limit",
    "llm_context_overflow",
    "llm_unavailable",
    "llm_bad_request",
    "cancelled",
    "internal",
]

FAILURE_KINDS: tuple[str, ...] = FailureKind.__args__  # type: ignore[attr-defined]

_PROVIDER_RE = re.compile(r"\bprovider=([A-Za-z0-9_.:-]+)")
_MODEL_RE = re.compile(r"\bmodel=([^\s:]+)")
_STATUS_RE = re.compile(r"(?:Error code|status(?: code)?)\s*[:=]?\s*(\d{3})\b", re.IGNORECASE)

_NOT_CONFIGURED = (
    "no custom provider is active",
    "llm provider not configured",
    "llm model not configured",
    "api key is not set",
    "api_key client option must be set",
    "missing api key",
    "no api key",
)
_BILLING = (
    "insufficient_balance",
    "insufficient balance",
    "exceeded_current_quota",
    "insufficient_quota",
    "credit balance",
    "billing",
    "payment required",
)
_CONTEXT = (
    "context_length_exceeded",
    "maximum context length",
    "context window",
    "too many tokens",
    "prompt is too long",
)
_RATE = ("rate_limit", "rate limit", "too many requests", "concurrency")
_AUTH = ("invalid_api_key", "invalid api key", "authentication", "unauthorized", "permission denied")
_UNAVAILABLE = (
    "timed out",
    "timeout",
    "connection error",
    "connecterror",
    "connection reset",
    "overloaded",
    "service unavailable",
    "bad gateway",
    "temporarily unavailable",
)


@dataclass(frozen=True)
class FailureNotice:
    """What a frontend needs to explain a failed turn.

    Attributes:
        kind: Closed-vocabulary cause; frontends map it to localized text.
        retryable: Whether retrying the same request unchanged can succeed.
        provider: Provider name parsed from the reason, when present.
        model: Model name parsed from the reason, when present.
        http_status: HTTP status parsed from the reason, when present.
    """

    kind: FailureKind
    retryable: bool
    provider: Optional[str] = None
    model: Optional[str] = None
    http_status: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-safe form carried on events and records.

        Returns:
            A dict with ``kind``, ``retryable`` and the optional fields that are set.
        """
        return {key: value for key, value in asdict(self).items() if value is not None}


_RETRYABLE: dict[str, bool] = {
    "llm_not_configured": False,
    "llm_auth": False,
    "llm_billing": False,
    "llm_rate_limit": True,
    "llm_context_overflow": False,
    "llm_unavailable": True,
    "llm_bad_request": False,
    "cancelled": True,
    "internal": True,
}


def _has(text: str, needles: tuple[str, ...]) -> bool:
    return any(needle in text for needle in needles)


def describe_failure(reason: Optional[str], error_code: Optional[str] = None) -> FailureNotice:
    """Classify a failed turn's reason into a :class:`FailureNotice`.

    Args:
        reason: The turn's failure reason (raw or redacted text); may be empty.
        error_code: The turn's machine error code, e.g. ``provider_stream_error``.

    Returns:
        The notice. Billing is checked before rate limits because providers
        report an exhausted quota with HTTP 429.
    """
    text = str(reason or "")
    low = text.lower()
    code = str(error_code or "").lower()
    provider_match = _PROVIDER_RE.search(text)
    model_match = _MODEL_RE.search(text)
    status_match = _STATUS_RE.search(text)
    status = int(status_match.group(1)) if status_match else None

    if code in {"cancelled", "tool_cancelled"} or low.strip() in {"cancelled", "interrupted"}:
        kind: FailureKind = "cancelled"
    elif _has(low, _NOT_CONFIGURED):
        kind = "llm_not_configured"
    elif status == 402 or _has(low, _BILLING):
        kind = "llm_billing"
    elif _has(low, _CONTEXT):
        kind = "llm_context_overflow"
    elif status == 429 or _has(low, _RATE):
        kind = "llm_rate_limit"
    elif status in {401, 403} or _has(low, _AUTH):
        kind = "llm_auth"
    elif (status is not None and status >= 500) or _has(low, _UNAVAILABLE):
        kind = "llm_unavailable"
    elif status == 400:
        kind = "llm_bad_request"
    else:
        kind = "internal"

    return FailureNotice(
        kind=kind,
        retryable=_RETRYABLE[kind],
        provider=provider_match.group(1) if provider_match else None,
        model=model_match.group(1) if model_match else None,
        http_status=status,
    )
