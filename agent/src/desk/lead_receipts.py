"""Read provider wire usage for bounded Desk submissions."""

from __future__ import annotations

from contextvars import ContextVar
from collections.abc import Callable
from dataclasses import dataclass
import json
from threading import Lock

import httpx

from src.kernel.contracts import LLMResponse
from src.product.usage import _normalize_llm_usage
from src.providers.bounded import AdmissionScoped
from src.providers.chat import ChatLLM
from src.providers.response import usage_metadata


@dataclass(slots=True)
class _WireReceipt:
    anthropic: bool
    admit: Callable[[int, int], None] | None = None
    admitted: bool = False
    rejection: Exception | None = None
    received: bool = False
    usage: dict | None = None


_WIRE_RECEIPT: ContextVar[_WireReceipt | None] = ContextVar("desk_wire_receipt", default=None)
_WIRE_HOOK_LOCK = Lock()


def _admit_wire_request(request) -> None:
    receipt = _WIRE_RECEIPT.get()
    if receipt is None or receipt.admit is None:
        return
    try:
        if receipt.admitted or receipt.rejection is not None:
            raise RuntimeError("Desk provider attempted an additional HTTP request")
        # HTTPX runs this hook after SDK serialization and before handing the
        # same request to its transport. Reading content leaves it unchanged.
        body = request.content
        payload = json.loads(body.decode("utf-8"))
        caps = [payload[key] for key in ("max_tokens", "max_completion_tokens", "max_output_tokens")
                if key in payload]
        if len(caps) != 1 or type(caps[0]) is not int or caps[0] <= 0:
            raise ValueError("Desk HTTP request has no single positive output limit")
        receipt.admit(len(body), caps[0])
        receipt.admitted = True
    except Exception as exc:
        receipt.rejection = exc
        raise


def _wire_usage(body: dict, *, anthropic: bool) -> dict | None:
    raw = body.get("usage")
    if not isinstance(raw, dict):
        return None
    chat = "prompt_tokens" in raw
    tokens_in = raw.get("prompt_tokens" if chat else "input_tokens")
    tokens_out = raw.get("completion_tokens" if chat else "output_tokens")
    if any(type(count) is not int or count < 0 for count in (tokens_in, tokens_out)):
        return None
    if anthropic:
        read = raw.get("cache_read_input_tokens") or 0
        written = raw.get("cache_creation_input_tokens")
        if written is None:
            cache = raw.get("cache_creation") or {}
            written = sum(cache.get(key) or 0 for key in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"))
        tokens_in += read + written
        reasoning = (raw.get("output_tokens_details") or {}).get("thinking_tokens")
    else:
        input_details = raw.get("prompt_tokens_details" if chat else "input_tokens_details") or {}
        output_details = raw.get("completion_tokens_details" if chat else "output_tokens_details") or {}
        read = input_details.get("cached_tokens")
        written = input_details.get("cache_write_tokens")
        reasoning = output_details.get("reasoning_tokens")
    if any(count is not None and (type(count) is not int or count < 0) for count in (read, written, reasoning)):
        return None
    total = raw.get("total_tokens")
    if (not anthropic or total is not None) and (type(total) is not int or total != tokens_in + tokens_out):
        return None
    return usage_metadata(
        tokens_in, tokens_out,
        input_details={key: count for key, count in (("cache_read", read), ("cache_creation", written)) if count},
        output_details={"reasoning": reasoning} if reasoning is not None else None,
    )


def _capture_wire_receipt(response) -> None:
    receipt = _WIRE_RECEIPT.get()
    if receipt is None:
        return
    receipt.received = True
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        return
    # A body read failure must reach the SDK's transport handling. Headers
    # have already established that this was a response with unknown usage.
    response.read()
    try:
        usage = _wire_usage(response.json(), anthropic=receipt.anthropic)
    except (AttributeError, TypeError, ValueError):
        return
    if usage is not None:
        receipt.usage = usage


def _transport_failure(exc: Exception, *, anthropic: bool) -> str | None:
    unsent = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
    uncertain = (httpx.TransportError,)
    if anthropic:
        try:
            import httpx2
        except ImportError:
            pass
        else:
            unsent += (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)
            uncertain += (httpx2.TransportError,)
    cause: BaseException | None = exc
    while cause is not None:
        if getattr(cause, "response", None) is not None:
            return None
        if isinstance(cause, unsent):
            return "unsent"
        if isinstance(cause, uncertain):
            return "uncertain"
        cause = cause.__cause__
    return None


def _chat_with_subprocess_admission(
    model: ChatLLM, llm: AdmissionScoped, messages: list[dict], *, tools: list[dict] | None,
    timeout: float | None, admit: Callable[[int, int], None],
) -> LLMResponse:
    # A CLI provider has no HTTP transport to hook; it approves its one request before spawning.
    with llm.admitted(admit):
        return model.chat(messages, tools=tools, timeout=timeout)


def _chat_with_usage(
    model: ChatLLM, messages: list[dict], *, tools: list[dict] | None = None,
    timeout: float | None = None, admit: Callable[[int, int], None] | None = None,
) -> LLMResponse:
    # The SDK transports can be shared across clients. Keep the hook stateless
    # outside this call and isolate its receipt in the submitting thread.
    llm = getattr(model, "_llm", None)
    if admit is not None and isinstance(llm, AdmissionScoped):
        return _chat_with_subprocess_admission(model, llm, messages, tools=tools, timeout=timeout, admit=admit)
    sdk = getattr(llm, "root_client", None) or getattr(llm, "_client", None)
    hooks = getattr(getattr(sdk, "_client", None), "event_hooks", None)
    if admit is not None and (hooks is None or "request" not in hooks):
        raise RuntimeError("Desk provider transport does not expose a pre-send request hook")
    if hooks is not None:
        with _WIRE_HOOK_LOCK:
            if admit is not None and _admit_wire_request not in hooks["request"]:
                hooks["request"].append(_admit_wire_request)
            if _capture_wire_receipt not in hooks["response"]:
                hooks["response"].append(_capture_wire_receipt)
    config = getattr(model, "config", None)
    receipt = _WireReceipt(anthropic=getattr(config, "backend", None) == "anthropic", admit=admit)
    token = _WIRE_RECEIPT.set(receipt)
    try:
        response = model.chat(messages, tools=tools, timeout=timeout)
    except Exception as exc:
        if receipt.rejection is not None and receipt.rejection is not exc:
            raise receipt.rejection from None
        if receipt.usage is not None:
            exc.usage_metadata = receipt.usage
        elif getattr(exc, "usage_metadata", None) is None:
            failure = _transport_failure(exc, anthropic=receipt.anthropic)
            if failure is not None:
                retries = getattr(getattr(config, "options", None), "max_retries", None)
                exc.desk_no_response = failure == "unsent" and not receipt.received and retries == 0
                exc.desk_estimate_usage = not exc.desk_no_response
        raise
    finally:
        _WIRE_RECEIPT.reset(token)
    if admit is not None and not receipt.admitted:
        raise RuntimeError("Desk output returned without pre-send admission")
    # The SDK can coerce missing or invalid counters into a valid-looking
    # receipt. The wire counters are authoritative when a response was seen.
    if receipt.received:
        response.usage_metadata = receipt.usage
    return response


def _measured_usage(raw: dict | None) -> dict | None:
    if not isinstance(raw, dict):
        return None
    keys = ("input_tokens", "output_tokens", "total_tokens")
    counts = tuple(raw.get(key) for key in keys)
    if any(type(count) is not int or count < 0 for count in counts) or counts[2] != counts[0] + counts[1]:
        return None
    for key in ("input_token_details", "output_token_details"):
        details = raw.get(key, {})
        if not isinstance(details, dict) or any(type(count) is not int or count < 0 for count in details.values()):
            return None
    for key, minimum in (("calls", 1), ("context_input_tokens", 0)):
        count = raw.get(key, minimum)
        if type(count) is not int or count < minimum:
            return None
    details = raw.get("input_token_details", {})
    cached = sum(details.get(key, 0) for key in (
        "cache_read", "cache_creation", "ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens",
    ))
    if cached > counts[0] or raw.get("output_token_details", {}).get("reasoning", 0) > counts[1]:
        return None
    return _normalize_llm_usage(raw) or dict(zip(keys, counts, strict=True))
