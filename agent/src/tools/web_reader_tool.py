"""Web reader tool: fetch a URL as Markdown text via the Jina Reader API."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
import time
from datetime import datetime, UTC
from urllib.parse import urlsplit

import requests

from src.tools.tool_errors import status_error
from src.kernel.progress import emit_progress
from src.data_gateway.reads import managed_reader, public_data_read, public_http_get
from src.agent.tools import BaseTool, FileBoundTool
from src.tools.path_utils import FileRoots
from src.tools._arguments import boolean_argument
from src.security.scanner import with_security_warnings

logger = logging.getLogger(__name__)

_JINA_PREFIX = "https://r.jina.ai/"
_MAX_LENGTH = 8000
_CACHED_MARKER = "Warning: This is a cached snapshot"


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
def read_url(url: str, no_cache: bool = False, offset: int = 0, snapshot: str | None = None,
             *, run_dir: str | None = None, roots: FileRoots | None = None) -> str:
    """Fetch web page content via the Jina Reader API.

    The full URL (including query string) is sent to the third-party Jina
    Reader service (r.jina.ai); never pass credentials/tokens or private
    addresses. Results may be a cached snapshot.

    Args:
        url: Target URL.
        offset: Zero-based character index.
        snapshot: Required fingerprint from the previous page for nonzero offsets.
        no_cache: When true, ask the reader for a fresh (uncached) fetch.

    Returns:
        JSON result with title, content and source URL. captured_at identifies
        the frozen local capture; retrieved_at is the current read receipt.
        Neither field asserts the publisher's release time. ``cached: true``
        is added when the reader served a stale upstream snapshot.
    """
    if type(offset) is not int or offset < 0 or (offset and not snapshot):
        return status_error("Use a nonnegative offset and the previous snapshot to continue")
    target_url = url.strip()
    allowed, error = _url_allowed(target_url)
    if not allowed:
        return status_error(error)

    if snapshot is not None and (not isinstance(snapshot, str) or not re.fullmatch(r"[0-9a-f]{64}", snapshot)):
        return status_error("Use the exact snapshot fingerprint returned by this reader")
    if snapshot and no_cache:
        return status_error("For a fresh read use offset 0 without snapshot; retain the old snapshot for its original pages")
    try:
        from src.data_gateway import get_gateway
        from src.data_gateway.reads import current_gateway

        gateway = current_gateway.get() or get_gateway()
        cache = gateway.cache
        def cache_key(digest):
            return hashlib.sha256(("reader-snapshot/v1:" + digest).encode()).hexdigest()
        def checked(entry, digest):
            payload = entry.get("payload") if isinstance(entry, dict) else None
            if not isinstance(payload, dict) or payload.get("url") != target_url or not isinstance(payload.get("text"), str):
                return None
            body_hash = hashlib.sha256((target_url + "\0" + payload["text"]).encode()).hexdigest()
            return payload if body_hash == digest else None

        if snapshot:
            capture = checked(cache.get(cache_key(snapshot)), snapshot)
            if capture is None:
                return status_error("Reader snapshot is unavailable or changed. Restart at offset 0 without snapshot "
                                    "and preserve the new version separately.")
            fingerprint = snapshot
            text = capture["text"]
            title = capture["title"]
        else:
            headers = {"Accept": "text/markdown"}
            if no_cache:
                headers["x-no-cache"] = "true"
            emit_progress("fetching", message=f"GET {target_url[:60]}{'…' if len(target_url) > 60 else ''}")
            from backtest.loaders.acquisition import source_deadline

            resp = public_http_get(f"{_JINA_PREFIX}{target_url}", headers=headers)
            until = source_deadline.get()
            if until is not None and time.monotonic() >= until:
                return status_error("Reader deadline exceeded")
            emit_progress("parsing", message="extracting markdown")
            if resp.status_code != 200:
                logger.warning("read_url upstream HTTP %s: %s", resp.status_code, resp.text[:500])
                return status_error(f"remote reader returned HTTP {resp.status_code}: {resp.text[:500]}")
            text = resp.text
            # Reader may return HTTP 200 for a failed target. Only trust its header.
            header, marker, _ = text.partition("Markdown Content:")
            failure = re.search(r"(?m)^Warning: Target URL returned error ([45]\d{2})\b", header)
            if marker and failure:
                code = int(failure[1])
                return status_error(f"Target returned HTTP {code}", url=target_url, http_status=code)
            title = next((line[6:].strip() for line in text.split("\n") if line.startswith("Title:")), "")
            fingerprint = hashlib.sha256((target_url + "\0" + text).encode()).hexdigest()
            prior = checked(cache.get(cache_key(fingerprint)), fingerprint)
            capture = dict(url=target_url, text=text, title=title,
                           captured_at=prior["captured_at"] if prior else datetime.now(UTC).isoformat(),
                           cached=_CACHED_MARKER in text)
            cache.put(cache_key(fingerprint), capture)

        if offset > len(text):
            return status_error("Offset exceeds the document length")
        end = min(offset + _MAX_LENGTH, len(text))
        result = dict(status="ok", title=title, url=target_url, content=text[offset:end], snapshot=fingerprint,
                      offset=offset, next_offset=end if end < len(text) else None, length=len(text),
                      captured_at=capture["captured_at"], retrieved_at=datetime.now(UTC).isoformat())
        if run_dir:
            from src.product.result_artifacts import persist_calculation_result
            from src.config.accessor import get_env_config

            original = {k: result[k] for k in ("status", "title", "url", "snapshot", "captured_at", "retrieved_at", "length")}
            original.update(source_tool="read_url", content=text)
            encoded = json.dumps(original, ensure_ascii=False)
            if len(encoded.encode()) > 4_000_000:
                result["source_original_issue"] = "Source exceeds the existing verified result budget; use an authorized local document."
            else:
                retained = json.loads(persist_calculation_result(
                    encoded, run_dir, roots=roots or FileRoots.from_config(get_env_config().api)))
                if isinstance(retained.get("_result_file"), dict):
                    result["source_result"] = retained["_result_file"]
                else:
                    result["source_original_issue"] = retained.get("_artifact_error", "original_not_retained")
        if capture["cached"]:
            result["cached"] = True
        if end < len(text) and cache.get(cache_key(fingerprint)) is None:
            result["snapshot_gap"] = "Source exceeds the existing snapshot cache budget; use an authorized local document."
        return json.dumps(with_security_warnings(result, fields=("content",)), ensure_ascii=False)

    except requests.Timeout:
        return status_error("Reader request timed out")
    except Exception as exc:
        logger.warning("read_url request failed: %s", exc)
        return status_error(f"remote reader request failed: {exc}")


class WebReaderTool(FileBoundTool, BaseTool):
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
            "offset": {"type": "integer", "description": "Continue the captured original text at next_offset; no new fetch."},
            "snapshot": {"type": "string", "description": "Reuse the exact fingerprint with offset to read the same immutable capture."},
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

    def __init__(self, *, roots: FileRoots | None = None):
        self.roots = roots

    @public_data_read(cacheable=False)
    def execute(self, **kwargs) -> str:
        """Fetch web page."""
        url = kwargs.get("url")
        if not isinstance(url, str) or not url.strip():
            return status_error("url is required on every page. Reuse the original URL with next_offset and snapshot from the previous result.")
        try:
            no_cache = boolean_argument(kwargs.get("no_cache", False), field="no_cache")
        except ValueError as exc:
            return status_error(str(exc))
        page = {k: kwargs[k] for k in ("offset", "snapshot") if k in kwargs}
        return read_url(url, no_cache=no_cache, run_dir=kwargs.get("run_dir"), roots=self.roots, **page)
