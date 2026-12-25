"""Web reader tool: fetch a URL as Markdown text via the Jina Reader API."""

from __future__ import annotations

import ipaddress
import json
import logging
from urllib.parse import urlsplit

import requests

from src.tools.tool_errors import status_error
from src.kernel.progress import emit_progress
from src.data_gateway.reads import managed_reader, public_data_read
from src.agent.tools import BaseTool
from src.tools._arguments import boolean_argument
from src.security.scanner import with_security_warnings

logger = logging.getLogger(__name__)

_JINA_PREFIX = "https://r.jina.ai/"
_TIMEOUT = 30
_MAX_LENGTH = 8000
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MB streamed body cap
_RESPONSE_CHUNK_SIZE = 65536
_CACHED_MARKER = "Warning: This is a cached snapshot"


def _read_bounded_response_text(resp: object, max_bytes: int | None = None) -> str:
    """Read at most ``max_bytes`` from a requests-like response object."""
    limit = _MAX_RESPONSE_BYTES if max_bytes is None else max_bytes
    iter_content = getattr(resp, "iter_content", None)
    if callable(iter_content):
        chunks: list[bytes] = []
        total = 0
        for chunk in iter_content(chunk_size=_RESPONSE_CHUNK_SIZE):
            if not chunk:
                continue
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8", errors="replace")
            remaining = limit - total
            if remaining <= 0:
                break
            if len(chunk) > remaining:
                chunks.append(chunk[:remaining])
                total += remaining
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks).decode("utf-8", errors="replace")
    raw_text = getattr(resp, "text", "")
    if isinstance(raw_text, str) and len(raw_text) > limit:
        return raw_text[:limit]
    return raw_text


def _url_allowed(url: str) -> tuple[bool, str]:
    """Return whether a URL is safe to forward to the remote reader service."""
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return False, "target URL is not allowed"

    if parsed.scheme.lower() not in {"http", "https"}:
        return False, "target URL is not allowed"
    if not parsed.hostname:
        return False, "target URL is not allowed"
    if parsed.username or parsed.password:
        return False, "target URL is not allowed"

    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return False, "target URL is not allowed"

    ip_host = host.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(ip_host)
    except ValueError:
        return True, ""

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return False, "target URL is not allowed"
    return True, ""


@managed_reader
def read_url(url: str, no_cache: bool = False) -> str:
    """Fetch web page content via the Jina Reader API.

    The full URL (including query string) is sent to the third-party Jina
    Reader service (r.jina.ai); never pass credentials/tokens or private
    addresses. Results may be a cached snapshot.

    Args:
        url: Target URL.
        no_cache: When true, ask the reader for a fresh (uncached) fetch.

    Returns:
        JSON result with title, content, url; ``cached: true`` is added
        when the reader served a stale snapshot.
    """
    target_url = url.strip()
    allowed, error = _url_allowed(target_url)
    if not allowed:
        return status_error(error)

    try:
        headers = {"Accept": "text/markdown"}
        if no_cache:
            headers["x-no-cache"] = "true"
        emit_progress(
            "fetching",
            message=f"GET {target_url[:60]}{'…' if len(target_url) > 60 else ''}",
        )
        resp = requests.get(
            f"{_JINA_PREFIX}{target_url}",
            headers=headers,
            timeout=_TIMEOUT,
            stream=True,
        )
        try:
            emit_progress("parsing", message="extracting markdown")
            raw_text = _read_bounded_response_text(resp)
            if resp.status_code != 200:
                logger.warning("read_url upstream HTTP %s: %s", resp.status_code, raw_text[:500])
                return status_error(f"remote reader returned HTTP {resp.status_code}: {raw_text[:500]}")

            text = raw_text
            title = ""
            for line in text.split("\n"):
                if line.startswith("Title:"):
                    title = line[6:].strip()
                    break

            if len(text) > _MAX_LENGTH:
                text = text[:_MAX_LENGTH] + f"\n\n... (truncated, total {len(raw_text)} chars)"

            result = {
                "status": "ok",
                "title": title,
                "url": target_url,
                "content": text,
                "length": len(raw_text),
            }
            if _CACHED_MARKER in raw_text:
                result["cached"] = True
            result = with_security_warnings(result, fields=("content",))
            return json.dumps(result, ensure_ascii=False)
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()

    except requests.Timeout:
        return status_error(f"Request timed out ({_TIMEOUT}s)")
    except Exception as exc:
        logger.warning("read_url request failed: %s", exc)
        return status_error(f"remote reader request failed: {exc}")


class WebReaderTool(BaseTool):
    """Web reader tool."""

    name = "read_url"
    background_safe = True
    description = "Fetch web page content: provide a URL and receive the page as Markdown text. Useful for reading docs, articles, API references, etc."
    catalog_summary = (
        "Fetch a web page by URL and return it as Markdown text; find URLs first with web_search."
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "URL of the web page to read"},
            "no_cache": {
                "type": "boolean",
                "description": (
                    "Request a fresh (uncached) fetch. Use only when the prior "
                    "read explicitly reported cached=true or the task genuinely "
                    "requires newer data. Never set no_cache merely because a "
                    "previous result was compacted or replayed."
                ),
                "default": False,
            },
        },
        "required": ["url"],
    }
    repeatable = True
    # Normal repeated reads remain allowed while the prior payload is visible.
    # If compaction removes an exact successful read, AgentRuntime may restore the
    # run-scoped result instead of hitting Jina/the origin again. ``no_cache``
    # remains the explicit freshness escape hatch and bypasses that replay.
    replay_after_compaction = True

    @public_data_read(cacheable=False)
    def execute(self, **kwargs) -> str:
        """Fetch web page."""
        try:
            no_cache = boolean_argument(kwargs.get("no_cache", False), field="no_cache")
        except ValueError as exc:
            return status_error(str(exc))
        return read_url(kwargs["url"], no_cache=no_cache)
