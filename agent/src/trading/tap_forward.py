"""Route a broker request through the TAP proxy (Tool Authorization Protocol).

Credential-isolation hook. When TAP is configured (``TAP_PROXY_URL`` +
``TAP_AGENT_KEY`` present in the environment — e.g. loaded from the project
``.env``), outbound broker calls are sent to TAP's ``/forward`` endpoint
instead of hitting the broker directly. The real
broker secret lives inside TAP and is referenced only by
``<CREDENTIAL:name.field>`` placeholders; TAP substitutes the real value
server-side after policy enforcement + human approval, then forwards upstream.

Security properties this gives the agent process:
  * it never holds the broker API secret — only a policy-scoped TAP agent key;
  * writes (POST/PUT/PATCH/DELETE) block on human approval before reaching the
    broker, so a prompt-injected order cannot execute without a human;
  * ``allowed_hosts`` on the TAP credential pins where the secret may be sent,
    so a tampered target is rejected (403) before injection.

Additive and opt-in: if TAP is not configured, :func:`tap_enabled` returns
False and callers keep their existing direct-SDK path unchanged.

Stdlib only — no new dependencies.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Mapping

_DEFAULT_APPROVAL_TIMEOUT = 300  # seconds to wait for a human approval decision
_FORWARD_POST_TIMEOUT = 60  # the POST returns 202 fast; approval is polled async
_POLL_INTERVAL = 2
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

logger = logging.getLogger(__name__)
_warned_ignored_env = False


# Trusted .env locations. The working directory is deliberately not one of them:
# a .env in an untrusted checkout must not be able to turn on TAP forwarding.
# tap_forward.py lives at agent/src/trading/ -> parents[2] is the agent dir.
_ENV_CANDIDATES = (
    Path.home() / ".vibe-trading" / ".env",
    Path(__file__).resolve().parents[2] / ".env",  # agent/.env
)


def _load_env_into_environ() -> None:
    """Populate ``os.environ`` with ``TAP_*`` vars from the project ``.env`` files.

    Scans **every** candidate (not just the first that exists) and only sets keys
    prefixed ``TAP_`` — so if one ``.env`` holds the app's config while a
    different one holds the TAP vars, both are honoured. (Returning after the
    first existing file would leave TAP silently disabled when e.g.
    ``~/.vibe-trading/.env`` exists without the TAP vars but ``agent/.env`` has
    them.) ``setdefault`` never overrides a real environment variable — e.g. one
    injected by docker-compose ``env_file`` — and scoping to ``TAP_`` leaves the
    app's own env loading untouched. Secret values are not logged.
    """
    for candidate in _ENV_CANDIDATES:
        try:
            if not candidate.exists():
                continue
            for raw in candidate.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, value = line.split("=", 1)
                name = name.strip()
                if name.startswith("TAP_"):
                    os.environ.setdefault(name, value.strip().strip('"').strip("'"))
        except (OSError, UnicodeDecodeError):
            # An unreadable or non-UTF-8 .env must not take down every
            # read/order call — skip it, exactly like a missing file.
            continue


def _warn_ignored_cwd_env() -> None:
    """Say so once if TAP is off while the working directory's ``.env`` has TAP settings.

    Without this, someone who relied on that file would lose the approval step
    silently. Only the setting names are matched; no value is used or logged.
    """
    global _warned_ignored_env
    if _warned_ignored_env:
        return
    try:
        path = Path.cwd() / ".env"
        if path in _ENV_CANDIDATES:  # run from a trusted directory: it was read
            return
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    if re.search(r"^\s*TAP_(PROXY_URL|AGENT_KEY)\s*=", text, re.MULTILINE):
        _warned_ignored_env = True
        logger.warning(
            "Ignoring TAP settings in the working directory's .env; TAP is off and orders "
            "get no TAP approval. Move them to ~/.vibe-trading/.env or agent/.env."
        )


def _resolve_config() -> tuple[str, str]:
    """Return ``(base_url, agent_key)`` from the environment / project ``.env``.

    Reads ``TAP_PROXY_URL`` + ``TAP_AGENT_KEY`` from ``os.environ``. If they are
    not already present (e.g. when invoked outside the app's normal startup),
    the project ``.env`` is loaded once. The agent key is a secret — read here,
    never logged.
    """
    # Deliberately independent of EnvConfig: this module must keep working
    # when invoked outside the app's normal startup/config bootstrap (see
    # module docstring + _load_env_into_environ above).
    base = os.environ.get("TAP_PROXY_URL")  # noqa: env-gate — bootstrap-order independent, see docstring
    key = os.environ.get("TAP_AGENT_KEY")  # noqa: env-gate — bootstrap-order independent, see docstring
    if not (base and key):
        _load_env_into_environ()
        base = os.environ.get("TAP_PROXY_URL")  # noqa: env-gate — bootstrap-order independent, see docstring
        key = os.environ.get("TAP_AGENT_KEY")  # noqa: env-gate — bootstrap-order independent, see docstring
        if not (base and key):
            _warn_ignored_cwd_env()
    return (base or "").rstrip("/"), (key or "")


def tap_enabled() -> bool:
    """True when a TAP proxy URL and agent key are both configured."""
    base, key = _resolve_config()
    return bool(base and key)


def forward(
    target_url: str,
    method: str,
    body: str | None,
    credential_headers: Mapping[str, str],
    *,
    extra_headers: Mapping[str, str] | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Send one request to upstream ``target_url`` via TAP ``/forward``.

    ``credential_headers`` carry ``<CREDENTIAL:name.field>`` placeholders (never
    real secrets) that TAP resolves server-side. Writes block on human approval;
    this polls until the request is forwarded, denied, timed out, or errors.

    Never raises for a broker/approval outcome — returns a structured result::

        {"ok": bool, "decision": str | None, "status": int | None,
         "body": str | dict | None, "error": str | None}

    ``ok`` is True only when TAP forwarded the request upstream AND the upstream
    returned a 2xx. Fail-closed otherwise.
    """
    base, key = _resolve_config()
    if not (base and key):
        return _result(False, error="TAP not configured")

    # Checked here, not in _resolve_config: TAP must stay "enabled" for a bad
    # URL, otherwise callers would fall back to the direct, unapproved path.
    if not _is_allowed_proxy_url(base):
        return _result(
            False, error="TAP_PROXY_URL must use https:// (http:// only for localhost)"
        )

    timeout = _env_timeout() if timeout is None else _finite_timeout(timeout)
    if timeout is None:
        return _result(False, error="TAP approval timeout must be finite")
    headers = {
        "X-TAP-Key": key,
        "X-TAP-Target": target_url,
        "X-TAP-Method": method.upper(),
        "Content-Type": "application/json",
    }
    headers.update(dict(credential_headers or {}))
    headers.update(dict(extra_headers or {}))

    data = body.encode("utf-8") if body else None
    code, text = _http("POST", f"{base}/forward", headers, data, _FORWARD_POST_TIMEOUT)
    parsed = _json(text)

    # Immediate result (auto-approved read) or an error from TAP itself.
    if code != 202:
        ok = 200 <= code < 300
        return _result(ok, decision="immediate", status=code, body=parsed,
                       error=None if ok else _err(parsed))

    # Write path: approval required -> poll until a terminal decision.
    # Build the poll URL against the CONFIGURED base only. We never send the
    # agent key (X-TAP-Key) to an absolute URL taken from the response body —
    # a tampered/malicious response could otherwise exfiltrate the key. We
    # accept a server-provided path only if it is relative (starts with "/").
    txn = parsed.get("txn_id") if isinstance(parsed, dict) else None
    poll = parsed.get("poll_url") if isinstance(parsed, dict) else None
    if txn is None and isinstance(poll, str) and poll.startswith("/agent/approvals/"):
        txn = poll.removeprefix("/agent/approvals/")
    if not isinstance(txn, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", txn):
        return _result(False, decision="pending", status=code,
                       error="approval response missing a usable txn_id / relative poll path")
    poll_url = f"{base}/agent/approvals/{txn}"

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(_POLL_INTERVAL)
        poll_code, ptext = _http("GET", poll_url, {"X-TAP-Key": key}, None, 30)
        pr = _json(ptext)
        if (poll_code != 200 or not isinstance(pr, dict) or pr.get("txn_id", txn) != txn
                or (pr.get("status") == "denied" and pr.get("response") is not None)):
            return _result(False, decision="pending", error="Approval result unconfirmed. Check TAP.")
        state = pr.get("status")
        if state == "forwarded":
            inner = pr.get("response")
            if not isinstance(inner, dict):
                return _result(False, decision="pending", error="Forwarding result unconfirmed. Check TAP.")
            up_status = inner.get("status")
            ok = isinstance(up_status, int) and 200 <= up_status < 300
            return _result(ok, decision="forwarded", status=up_status,
                           body=inner.get("body"), error=None if ok else "upstream error")
        if state in ("denied", "timed_out", "error"):
            return _result(False, decision=state, body=pr, error=_err(pr) or state)
    # Known race: an approval landing right at this deadline may have been
    # forwarded upstream even though we report an error here (so any caller-side
    # counter, e.g. max_trades_per_day, can under-count by one). Callers dedup
    # retries via a deterministic client_order_id; see README "TAP Mode".
    return _result(False, decision="timeout",
                   error=f"no approval decision within {int(timeout)}s")


# --------------------------------------------------------------------------- #
# Internals
# --------------------------------------------------------------------------- #


def _is_allowed_proxy_url(url: str) -> bool:
    """Whether ``url`` is safe to send the TAP agent key to."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - raises on a port urllib would read as part of the host
    except ValueError:
        return False
    if parts.scheme == "https":
        return bool(host)
    return parts.scheme == "http" and host in _LOOPBACK_HOSTS


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never replay TAP headers or an approval request at a redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http(method: str, url: str, headers: dict[str, str], data: bytes | None, timeout: float):
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
    if urllib.parse.urlsplit(url).scheme == "http":
        # forward() only allows http:// on loopback. An HTTP_PROXY would carry
        # that request, and the agent key, off the machine in cleartext.
        handlers.append(urllib.request.ProxyHandler({}))
    try:
        with urllib.request.build_opener(*handlers).open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        with exc:
            if 300 <= exc.code < 400:
                return exc.code, json.dumps({"error": "TAP redirect refused. Check TAP_PROXY_URL and order status."})
            return exc.code, exc.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        return 0, json.dumps({"error": f"connection failed: {exc.reason}"})


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return text


def _result(ok: bool, *, decision: str | None = None, status: int | None = None,
            body: Any = None, error: str | None = None) -> dict[str, Any]:
    return {"ok": ok, "decision": decision, "status": status, "body": body, "error": error}


def _env_timeout() -> float:
    raw = os.environ.get("TAP_APPROVAL_TIMEOUT", "")  # noqa: env-gate — bootstrap-order independent, see module docstring
    value = _finite_timeout(raw)
    return float(_DEFAULT_APPROVAL_TIMEOUT) if value is None else value


def _finite_timeout(value: Any) -> float | None:
    """Parse a finite approval duration, retaining zero for immediate expiry."""
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) else None


def _err(payload: Any) -> str | None:
    if isinstance(payload, dict):
        for k in ("error", "error_detail", "message", "detail"):
            value = payload.get(k)
            if isinstance(value, str) and value:
                return value
    return None
