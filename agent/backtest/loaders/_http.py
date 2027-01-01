"""Shared HTTP helpers for direct-API loaders: per-host throttling + JSON/CSV GET.

Several free providers — Eastmoney most notably — rate-limit by source IP and
will temporarily ban a client that bursts requests. Rather than scatter sleep
calls across loaders, every ban-prone call routes through :func:`throttled_get`
here, which enforces a minimum spacing between consecutive requests to the same
*host bucket* (plus a little jitter so concurrent workers don't lock-step) and
reuses one :class:`requests.Session` per process so TCP/TLS setup is amortized.

This module is intentionally provider-agnostic: it knows nothing about
Eastmoney/Sina field layouts, only how to space requests politely. A
loader picks its own ``host_key`` and ``min_interval`` and stays ignorant of
the locking mechanics.

All spacing is best-effort and process-local — it does not coordinate across
machines. For batch jobs raise the relevant ``*_MIN_INTERVAL`` env var.
"""

from __future__ import annotations

from src.data_gateway.reads import managed_reader

import json
import logging
import random
import re
import threading
import time
from typing import Any

import requests

from backtest.loaders.base import positive_env_float
from backtest.loaders.acquisition import SourceAdmissionTimeout, source_deadline

logger = logging.getLogger(__name__)

# Default User-Agent. Many free quote endpoints reject the bare urllib/requests
# UA, so we present a normal desktop browser string. Loaders may override.
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# Upper bound on the random jitter (seconds) added on top of the configured
# minimum interval, so parallel callers de-synchronize instead of all firing
# the instant the interval elapses.
_JITTER_MAX_S = 0.4

_REDACTED = "[redacted]"

# Query-string parameter names that carry API keys, OAuth tokens, or session
# credentials. Lower-cased for case-insensitive matching.
_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "api_key",
        "api-key",
        "apikey",
        "x-api-key",
        "token",
        "access_token",
        "auth",
        "auth_token",
        "client_secret",
        "crumb",
        "key",
        "passwd",
        "password",
        "pwd",
        "secret",
        "subscription-key",
    }
)

_URL_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_URL_USERINFO_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^\s/?#\"'<>]*@")


def _redact_single_url(url: str) -> str:
    """Redact URL userinfo and sensitive query-parameter values in one URL."""
    cleaned = _URL_USERINFO_RE.sub(rf"\1{_REDACTED}@", url, count=1)
    base, sep_hash, fragment = cleaned.partition("#")
    path_part, sep_q, query = base.partition("?")
    if not sep_q:
        return cleaned
    redacted_parts: list[str] = []
    for part in query.split("&"):
        if "=" in part:
            key, _, value = part.partition("=")
            if key.lower() in _SENSITIVE_QUERY_KEYS and value and value != _REDACTED:
                part = f"{key}={_REDACTED}"
        redacted_parts.append(part)
    return f"{path_part}?{'&'.join(redacted_parts)}{sep_hash}{fragment}"


def redact_url_credentials(text: str) -> str:
    """Scrub userinfo and sensitive query-parameter values from URLs in *text*.

    Linear-time and idempotent: non-sensitive query parameters, URL paths, and
    surrounding error text stay intact so failures remain diagnosable.
    """
    if "://" not in text:
        return text
    matches = list(_URL_SCHEME_RE.finditer(text))
    if not matches:
        return text
    out: list[str] = []
    pos = 0
    for idx, match in enumerate(matches):
        start = match.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        # Stop the URL span at the first whitespace or enclosing delimiter.
        while end > start and text[end - 1] in " \t\r\n\"'<>":
            end -= 1
        stop = start
        while stop < end and text[stop] not in " \t\r\n\"'<>":
            stop += 1
        out.append(text[pos:start])
        out.append(_redact_single_url(text[start:stop]))
        pos = stop
    out.append(text[pos:])
    return "".join(out)


def _raise_for_status_redacted(response: requests.Response) -> None:
    """Invoke ``response.raise_for_status()`` without leaking URL credentials.

    Raises the replacement :class:`requests.HTTPError` outside the ``except``
    block so Python does not attach the unredacted original exception as
    ``__context__``.
    """
    redacted_msg: str | None = None
    exc_response: requests.Response | None = None
    exc_request: Any = None
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        original = str(exc)
        candidate = redact_url_credentials(original)
        if candidate == original:
            raise
        redacted_msg = candidate
        exc_response = exc.response
        exc_request = exc.request
    if redacted_msg is not None:
        raise requests.HTTPError(
            redacted_msg, response=exc_response, request=exc_request
        )


class HostThrottle:
    """Process-wide minimum-spacing gate keyed by an arbitrary host bucket.

    One instance guards all callers; ``wait(bucket, min_interval)`` blocks until
    at least ``min_interval`` seconds (plus jitter) have elapsed since the last
    request tagged with the same ``bucket``. The lock is held only for the
    bookkeeping arithmetic, not across the sleep, so distinct buckets never block
    one another.
    """

    def __init__(self) -> None:
        self._last: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()
        self._last_sweep: float = 0.0

    def _sweep_stale_locked(self, cutoff: float) -> None:
        """Drop buckets whose spacing window has fully elapsed. Caller holds the lock.

        A bucket is only stale once ``fire_at + min_interval`` has passed —
        before that, the next request to that bucket must still wait for its
        spacing interval. Sweeping earlier would let the next request fire
        immediately, defeating the rate limiter.
        """
        stale = [k for k, (t, interval) in self._last.items() if t + interval < cutoff]
        for k in stale:
            del self._last[k]

    def wait(self, bucket: str, min_interval: float) -> None:
        """Block until ``bucket`` is allowed to fire again, then record the slot.

        The *reserved fire time* — jitter included — is what gets stored, so the
        next caller spaces off this caller's actual fire instant rather than an
        earlier un-jittered one. This keeps consecutive requests at least
        ``min_interval`` apart even when many callers burst concurrently (the
        exact scenario the throttle exists for); the jitter only ever pushes a
        slot later, never earlier.
        """
        if min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            # Periodic sweep: drop stale buckets so a process that queries
            # many distinct hosts (e.g. a batch job hitting N tickers) does
            # not accumulate dead entries without bound. Throttled to once
            # per minute to avoid sweeping on every call.
            if now - self._last_sweep >= 60.0:
                self._sweep_stale_locked(now)
                self._last_sweep = now
            entry = self._last.get(bucket)
            last = entry[0] if entry is not None else None
            if last is None or now >= last + min_interval:
                # Slot is free right now — fire immediately, no jitter needed.
                fire_at = now
            else:
                # Chain off the previous reservation and add jitter to desync
                # concurrent callers, baking the jitter into the stored slot.
                fire_at = last + min_interval + random.uniform(0.0, _JITTER_MAX_S)
            until = source_deadline.get()
            if until is not None and fire_at >= until - 0.05:
                raise SourceAdmissionTimeout("HTTP source pacing exceeds acquisition deadline")
            self._last[bucket] = (fire_at, min_interval)
        sleep_for = fire_at - time.monotonic()
        if sleep_for > 0:
            time.sleep(sleep_for)


# One shared gate for the whole process.
_THROTTLE = HostThrottle()

# Per-process session reuse, keyed by host bucket so different providers keep
# independent connection pools and cookie jars.
_SESSIONS: dict[str, requests.Session] = {}
_SESSIONS_LOCK = threading.Lock()


def _session_for(bucket: str) -> requests.Session:
    with _SESSIONS_LOCK:
        session = _SESSIONS.get(bucket)
        if session is None:
            session = requests.Session()
            _SESSIONS[bucket] = session
        return session


def resolve_min_interval(env_name: str, default: float) -> float:
    """Resolve a per-provider minimum request interval from the environment.

    Args:
        env_name: Env var carrying an override in seconds (e.g.
            ``VIBE_TRADING_EASTMONEY_MIN_INTERVAL``).
        default: Fallback interval when the env var is absent or invalid.

    Returns:
        The override when it parses to a positive float, else ``default``.
    """
    return positive_env_float(env_name, default)


def _acquisition_timeout(timeout: float) -> float:
    """Keep each HTTP transport inside its already assigned source budget."""
    until = source_deadline.get()
    if until is not None:
        remaining = until - time.monotonic() - 0.05
        if remaining <= 0:
            raise SourceAdmissionTimeout("HTTP acquisition expired before dispatch")
        timeout = min(timeout, remaining)
    return timeout


@managed_reader
def throttled_get(
    url: str,
    *,
    host_key: str,
    min_interval: float,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
    allow_redirects: bool = True,
    stream: bool = False,
) -> requests.Response:
    """GET ``url`` after waiting out the per-host minimum interval.

    Args:
        url: Fully-qualified request URL.
        host_key: Throttle/session bucket. All calls sharing a key are spaced
            by ``min_interval`` and reuse one session.
        min_interval: Minimum seconds between consecutive calls to ``host_key``.
        params: Optional query parameters.
        headers: Optional headers merged over the default browser UA.
        timeout: Per-request socket timeout in seconds.
        allow_redirects: Follow HTTP redirects when the caller permits them.
        stream: Leave the body for the caller to read and close.

    Returns:
        The :class:`requests.Response`; the caller decides how to parse it.

    Raises:
        requests.RequestException: Propagated unchanged for the caller's retry
            policy to classify as transient.
    """
    merged_headers = {"User-Agent": DEFAULT_USER_AGENT}
    if headers:
        merged_headers.update(headers)
    _THROTTLE.wait(host_key, min_interval)
    timeout = _acquisition_timeout(timeout)
    session = _session_for(host_key)
    return session.get(
        url,
        params=params,
        headers=merged_headers,
        timeout=timeout,
        allow_redirects=allow_redirects,
        stream=stream,
    )


# A JSONP envelope is a JS callback identifier followed by a parenthesized body,
# optionally terminated by ';'. The identifier is restricted to legal JS names
# (incl. dotted namespaces like "jQuery.cb") so a plain JSON array/object body —
# which never starts this way — is left untouched.
_JSONP_WRAPPER = re.compile(
    r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*\s*\((.*)\)\s*;?\s*$",
    re.DOTALL,
)


def decode_jsonp_body(text: str) -> Any:
    """Decode a body that may be bare JSON or a JSONP ``callback(...)`` envelope.

    Free provider surfaces sometimes answer with a JSONP envelope rather than
    JSON — Eastmoney's news search does so whenever it distrusts the caller —
    and ``response.json()`` cannot parse that. Plain JSON is decoded as-is
    first, so parentheses inside string values (article titles are full of
    them) are never mistaken for an envelope.

    Args:
        text: Raw response body.

    Returns:
        The decoded payload, or ``None`` when the body is neither JSON nor a
        JSONP-wrapped JSON value.
    """
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except ValueError:
        pass
    match = _JSONP_WRAPPER.match(stripped)
    if match is None:
        return None
    try:
        return json.loads(match.group(1))
    except ValueError:
        return None


def throttled_get_json(
    url: str,
    *,
    host_key: str,
    min_interval: float,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> Any:
    """Throttled GET that decodes the response body as JSON.

    Same contract as :func:`throttled_get`, plus ``response.raise_for_status()``
    and ``response.json()``. A non-2xx status or undecodable body raises, which
    the caller's bounded-retry wrapper treats as transient.

    A body that fails to parse as JSON is retried as a JSONP envelope (see
    :func:`decode_jsonp_body`); anything else re-raises the original error, so a
    genuinely malformed body keeps its old failure mode.
    """
    response = throttled_get(
        url,
        host_key=host_key,
        min_interval=min_interval,
        params=params,
        headers=headers,
        timeout=timeout,
    )
    _raise_for_status_redacted(response)
    try:
        return response.json()
    except ValueError:
        decoded = decode_jsonp_body(response.text)
        if decoded is None:
            raise
        return decoded


@managed_reader
def throttled_browser_get_json(
    url: str, *, host_key: str, min_interval: float,
    params: dict[str, Any] | None = None, timeout: float = 15.0,
) -> Any:
    """Retry a fingerprint-filtered public GET through the same host throttle.

    Args:
        url: Public provider endpoint.
        host_key: Shared throttle bucket, also used by the plain client.
        min_interval: Minimum spacing between requests to this provider.
        params: Query parameters.
        timeout: Bounded request timeout in seconds.

    Returns:
        Decoded JSON or JSONP payload.

    Raises:
        RuntimeError: Optional browser transport is unavailable.
        ValueError: The response is not JSON or JSONP.
    """
    try:
        from curl_cffi import requests as browser_requests
    except ImportError as exc:
        raise RuntimeError("Eastmoney filtered the client TLS fingerprint; install curl_cffi to enable the browser transport.") from exc
    _THROTTLE.wait(host_key, min_interval)
    with browser_requests.Session(impersonate="chrome") as session:
        response = session.get(url, params=params, timeout=_acquisition_timeout(timeout))
        _raise_for_status_redacted(response)
        decoded = decode_jsonp_body(response.text)
    if decoded is None:
        raise ValueError("Browser transport returned neither JSON nor JSONP")
    return decoded


@managed_reader
def throttled_post_json(
    url: str,
    *,
    host_key: str,
    min_interval: float,
    json_body: Any,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> Any:
    """Throttled POST of a JSON body that decodes the response as JSON.

    POST twin of :func:`throttled_get_json` for JSON-RPC style providers
    (e.g. MCP-over-HTTP endpoints): same throttle/session bucketing, plus
    ``raise_for_status()`` and ``.json()``. A non-2xx status or undecodable
    body raises for the caller's retry policy to classify.
    """
    merged_headers = {"User-Agent": DEFAULT_USER_AGENT}
    if headers:
        merged_headers.update(headers)
    _THROTTLE.wait(host_key, min_interval)
    session = _session_for(host_key)
    response = session.post(
        url, json=json_body, params=params, headers=merged_headers, timeout=_acquisition_timeout(timeout)
    )
    _raise_for_status_redacted(response)
    return response.json()
