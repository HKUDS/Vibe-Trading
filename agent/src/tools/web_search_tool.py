"""Web search tool: multi-engine search with an optional keyless Parallel path.

`ddgs` is a metasearch aggregator: it can
query DuckDuckGo, Google, Bing, Brave, Mojeek, Yahoo and more behind one API,
none of which need an API key.  DuckDuckGo alone rate-limits aggressively from
cloud / shared IPs (issue #231: ``web_search`` showed ❌ while the run still
succeeded via ``read_url``), so we pass an explicit ordered backend list and let
ddgs fall through a throttled engine to the next one, with a short retry/backoff
on top for transient failures.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from backtest.loaders.acquisition import source_deadline
from src.data_gateway.reads import public_data_read
from src.agent.tools import BaseTool
from src.config.accessor import get_env_config
from src.security.scanner import with_security_warnings

logger = logging.getLogger(__name__)

# Free, no-key engines aggregated by ddgs, tried in order. A single engine
# returning nothing or being rate-limited no longer fails the whole search.
# Override (or pin to one engine) via VIBE_TRADING_SEARCH_BACKENDS.
_DEFAULT_BACKENDS = "duckduckgo, brave, startpage, mojeek, yahoo"
_MAX_ATTEMPTS = 3
_BACKOFF_BASE_SECONDS = 0.8
_DEFAULT_DDGS_TIMEOUT = 5.0
_DEFAULT_HTTP_TIMEOUT = 10.0
_FALLBACK_RESERVE_SECONDS = 2.0
_MIN_FALLBACK_BUDGET_SECONDS = 0.25
_NON_RETRYABLE_ERROR_MARKERS = (
    "timeout",
    "timed out",
    "unreachable",
    "connection",
    "max retries",
    "tls",
    "ssl",
    "handshake",
    "error sending request",
    "requesterror",
    "eof",
    "dns",
    "name or service not known",
    "nodename nor servname",
    "network",
)


def _remaining_budget() -> float | None:
    """Return remaining seconds under the active data-gateway source deadline, if any."""
    until = source_deadline.get()
    if until is None:
        return None
    return max(0.0, until - time.monotonic())


def _socket_timeout(default: float = _DEFAULT_HTTP_TIMEOUT) -> float:
    """Cap an outbound HTTP socket timeout to the remaining source deadline."""
    remaining = _remaining_budget()
    if remaining is None:
        return default
    if remaining <= 0:
        raise TimeoutError("Acquisition deadline reached")
    return min(default, remaining)


def _ddgs_timeout(*, fallback_enabled: bool) -> float:
    """Choose a per-batch ddgs timeout that leaves room for CN fallbacks inside the gateway deadline."""
    remaining = _remaining_budget()
    if remaining is None:
        return _DEFAULT_DDGS_TIMEOUT
    if remaining <= 0:
        raise TimeoutError("Acquisition deadline reached")
    reserve = min(_FALLBACK_RESERVE_SECONDS, remaining * 0.35) if fallback_enabled else 0.0
    ddgs_budget = max(0.5, remaining - reserve)
    return round(min(_DEFAULT_DDGS_TIMEOUT, max(0.5, ddgs_budget / 2.0)), 2)


def _open_ddgs(ddgs_cls: Any, *, timeout: float) -> Any:
    """Instantiate DDGS with an explicit timeout, falling back for legacy/stub clients."""
    try:
        return ddgs_cls(timeout=timeout)
    except TypeError:
        return ddgs_cls()


def _is_non_retryable_network_error(exc: BaseException) -> bool:
    """Return True when an error reflects transport/egress failure unlikely to recover on immediate retry."""
    err_msg = str(exc).lower()
    return any(marker in err_msg for marker in _NON_RETRYABLE_ERROR_MARKERS)


def _aliyun_iqs_search(query: str, max_results: int = 5) -> list[dict] | None:
    """Search via Alibaba Cloud IQS (cloud-iqs.aliyuncs.com) — official API,
    structured (title/link/snippet/hostname), CN-direct (~1s), supports a finance
    category and rerank. Requires ``ALIYUN_IQS_API_KEY``; returns None when unset.
    Pure stdlib.
    """
    key = get_env_config().data.aliyun_iqs_api_key.strip()
    if not key:
        return None
    import json as _json
    import urllib.request

    body = _json.dumps({
        "query": query,
        "engineType": "Generic",
        "contents": {"mainText": False, "summary": False, "rerankScore": True},
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://cloud-iqs.aliyuncs.com/search/unified",
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    resp = urllib.request.urlopen(req, timeout=_socket_timeout(_DEFAULT_HTTP_TIMEOUT))
    data = _json.loads(resp.read().decode("utf-8"))
    out: list[dict] = []
    for item in data.get("pageItems", [])[:max_results]:
        out.append({
            "title": item.get("title", ""),
            "href": item.get("link", ""),
            "body": item.get("snippet", ""),
        })
    return out


def _bing_cn_search(query: str, max_results: int = 5) -> list[dict]:
    """Scrape cn.bing.com organic results — no API key, works where ddgs engines are blocked.

    Used as a fallback when every ddgs backend times out (common behind restricted
    egress, e.g. CN hosts without VPN where duckduckgo/google/brave are unreachable
    but cn.bing.com is). Returns ddgs-shaped dicts (title/href/body) so the caller
    can treat the two paths uniformly. Pure stdlib — no new dependency.
    """
    import re as _re
    import urllib.parse
    import urllib.request

    url = "https://cn.bing.com/search?" + urllib.parse.urlencode({"q": query})
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    )
    resp = urllib.request.urlopen(req, timeout=_socket_timeout(_DEFAULT_HTTP_TIMEOUT))
    final_url = (getattr(resp, "geturl", lambda: "")() or "")
    parsed_final = urllib.parse.urlsplit(final_url)
    if parsed_final.path and not parsed_final.path.rstrip("/").endswith("/search"):
        raise RuntimeError(f"redirected away from search ({final_url})")
    html = resp.read().decode("utf-8", "ignore")
    blocks = _re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', html, _re.S)
    out: list[dict] = []
    for b in blocks[:max_results]:
        h2 = _re.search(r"<h2[^>]*>(.*?)</h2>", b, _re.S)
        if not h2:
            continue
        a = _re.search(r'<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>', h2.group(1), _re.S)
        if not a:
            continue
        title = _re.sub(r"<[^>]+>", "", a.group(2)).strip()
        href = a.group(1)
        snip_m = _re.search(r"<p[^>]*>(.*?)</p>", b, _re.S)
        snippet = _re.sub(r"<[^>]+>", "", snip_m.group(1)).strip() if snip_m else ""
        if title and href.startswith("http"):
            out.append({"title": title, "href": href, "body": snippet[:180]})
    return out


def _sogou_search(query: str, max_results: int = 5) -> list[dict]:
    """Scrape sogou.com results — better CN financial query quality than cn.bing.

    Sogou's organic titles hit financial queries precisely (e.g. '茅台 2024 营收
    1708.99 亿') where cn.bing drifts to regional/tourism results for natural-language
    queries without a ticker. URLs are sogou jump links (/link?url=...) absolute-ized
    so a downstream read_url can follow them. Snippet is left empty because the title
    already carries the key figure. Pure stdlib.
    """
    import re as _re
    import urllib.parse
    import urllib.request

    url = "https://www.sogou.com/web?" + urllib.parse.urlencode({"query": query})
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    )
    resp = urllib.request.urlopen(req, timeout=_socket_timeout(_DEFAULT_HTTP_TIMEOUT))
    final_url = (getattr(resp, "geturl", lambda: "")() or "").lower()
    html = resp.read().decode("utf-8", "ignore")
    if (
        "/captcha" in final_url
        or "antip=" in final_url
        or "tcaptcha=" in final_url
        or "anticaptcha" in html.lower()
    ):
        raise RuntimeError("blocked by anti-bot captcha")
    blocks = _re.split(r'<div class="vrwrap"', html)[1:]
    out: list[dict] = []
    for b in blocks[:max_results]:
        tm = _re.search(r'<a[^>]*target="_blank"[^>]*>(.*?)</a>', b, _re.S)
        hm = _re.search(r'<a[^>]*href="([^"]*)"', b)
        title = _re.sub(r"<[^>]+>", "", tm.group(1)).strip() if tm else ""
        href = hm.group(1) if hm else ""
        if href.startswith("/"):
            href = "https://www.sogou.com" + href
        if title and href:
            out.append({"title": title, "href": href, "body": ""})
    return out


class WebSearchTool(BaseTool):
    """Search configured providers and free engines, returning top results."""

    name = "web_search"
    background_safe = True

    @classmethod
    def check_available(cls) -> bool:
        """Available only if ddgs is installed."""
        try:
            import ddgs  # noqa: F401
            return True
        except ImportError:
            return False
    description = (
        "Search the web using configured providers and free search engines. "
        "Returns top results with title, URL, and snippet. Use "
        "this to find information, news, or URLs before reading them with read_url."
    )
    catalog_summary = (
        "Search the web for information, news or URLs; returns titles, URLs and snippets, then "
        "read a page with read_url."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Search query",
            },
            "max_results": {
                "type": "integer",
                "description": "Maximum number of results to return (default 5, max 10)",
                "default": 5,
            },
        },
        "required": ["query"],
    }
    repeatable = True

    @public_data_read(cacheable=False)
    def execute(self, **kwargs: Any) -> str:
        """Run a web search across free engines with retry and backend fallback.

        Args:
            **kwargs: Must include query; optionally max_results.

        Returns:
            JSON envelope with status, query, the backend list used, and results
            (or an actionable error message on persistent failure). An absent
            ``max_results`` falls back to 5; an explicitly malformed one is an
            error, not a silent default.
        """
        raw_query = kwargs.get("query")
        if not isinstance(raw_query, str) or not raw_query.strip():
            return json.dumps(
                {"status": "error", "tool": "web_search", "error": "query is mandatory (non-empty string)"},
                ensure_ascii=False,
            )
        query = raw_query.strip()
        raw_max = kwargs.get("max_results")
        if raw_max is None or raw_max == "":
            max_results = 5
        else:
            try:
                max_results = min(max(1, int(raw_max)), 10)
            except (TypeError, ValueError, OverflowError):
                return json.dumps(
                    {
                        "status": "error",
                        "tool": "web_search",
                        "error": f"max_results must be an integer, got {raw_max!r}",
                    },
                    ensure_ascii=False,
                )
        backends = (get_env_config().agent_tuning.vibe_trading_search_backends or _DEFAULT_BACKENDS).strip() or "auto"

        # Fast path: Alibaba Cloud IQS if configured (official API, CN-direct,
        # ~1s, structured + snippet, best quality). Skip ddgs entirely when IQS
        # is available — ddgs engines are unreachable from typical CN egress.
        if get_env_config().data.aliyun_iqs_api_key.strip():
            try:
                raw = _aliyun_iqs_search(query, max_results=max_results)
                if raw:
                    payload = {
                        "status": "ok",
                        "query": query,
                        "backends": "aliyun_iqs",
                        "results": [
                            {"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")}
                            for r in raw
                        ],
                    }
                    payload = with_security_warnings(
                        payload, fields=("results.*.title", "results.*.snippet")
                    )
                    return json.dumps(payload, ensure_ascii=False)
                logger.warning("aliyun_iqs returned no results, trying other search providers")
            except Exception as exc:  # noqa: BLE001
                logger.warning("aliyun_iqs failed: %s, trying other search providers", exc)

        try:
            from ddgs import DDGS

        except ImportError:
            return json.dumps({"status": "error", "error": "Install ddgs to enable web search."})

        fallback_enabled = bool(get_env_config().agent_tuning.vibe_trading_search_bing_fallback)
        search_options = {"backend": backends}
        last_error: Exception | None = None
        attempt = 0
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                ddgs_wait = _ddgs_timeout(fallback_enabled=fallback_enabled)
                with _open_ddgs(DDGS, timeout=ddgs_wait) as client:
                    try:
                        hits = client.text(query, max_results=max_results, **search_options)
                    except TypeError as exc:
                        if not search_options or "unexpected keyword argument 'backend'" not in str(exc):
                            raise
                        # Older DDGS clients only support their default engine.
                        search_options = {}
                        backends = "duckduckgo"
                        hits = client.text(query, max_results=max_results)
                    raw = list(hits)
            except Exception as exc:  # noqa: BLE001 — surface a clean error to the agent
                # An empty aggregator answer says nothing about the fallback
                # sources. Treat its exception and an empty list identically.
                if "no results" in str(exc).lower():
                    last_error = None
                    break
                last_error = exc
                logger.warning("web_search attempt %d/%d failed: %s", attempt, _MAX_ATTEMPTS, exc)
                # Network/egress/TLS errors (timeout, TLS handshake EOF, unreachable)
                # won't recover on retry — stop retrying ddgs and fall through to
                # the CN fallbacks instead of exhausting the gateway deadline.
                if _is_non_retryable_network_error(exc):
                    break
                if attempt < _MAX_ATTEMPTS:
                    sleep_seconds = _BACKOFF_BASE_SECONDS * attempt
                    remaining = _remaining_budget()
                    min_needed = sleep_seconds + (_FALLBACK_RESERVE_SECONDS if fallback_enabled else 0.5)
                    if remaining is not None and remaining <= min_needed:
                        break
                    time.sleep(sleep_seconds)
                continue

            if not raw:
                last_error = None
                break
            results = [
                {
                    "title": r.get("title", ""),
                    "url": r.get("href", ""),
                    "snippet": r.get("body", ""),
                }
                for r in raw
            ]
            payload = {
                "status": "ok",
                "query": query,
                "backends": backends,
                "results": results,
            }
            payload = with_security_warnings(
                payload,
                fields=("results.*.title", "results.*.snippet"),
            )
            return json.dumps(payload, ensure_ascii=False)

        # Fallback chain when ddgs is empty or blocked (common behind
        # restricted egress, e.g. CN hosts without VPN): sogou first (best CN
        # query quality), then cn.bing (real URLs, broader). Toggle via
        # VIBE_TRADING_SEARCH_BING_FALLBACK (default on).
        fb_err = "disabled"
        fb_errors: list[str] = []
        fb_empty: list[str] = []
        if fallback_enabled:
            for fb_name, fb_fn in (("sogou", _sogou_search), ("bing_cn", _bing_cn_search)):
                remaining = _remaining_budget()
                if remaining is not None and remaining <= _MIN_FALLBACK_BUDGET_SECONDS:
                    fb_errors.append(f"{fb_name}: skipped (deadline exhausted)")
                    break
                try:
                    raw = fb_fn(query, max_results=max_results)
                    if raw:
                        payload = {
                            "status": "ok",
                            "query": query,
                            "backends": f"{fb_name}_fallback",
                            "results": [
                                {"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")}
                                for r in raw
                            ],
                        }
                        payload = with_security_warnings(
                            payload, fields=("results.*.title", "results.*.snippet")
                        )
                        return json.dumps(payload, ensure_ascii=False)
                    fb_empty.append(f"{fb_name} returned no results")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("%s fallback failed: %s", fb_name, exc)
                    fb_errors.append(f"{fb_name}: {exc}")
                    continue
        if last_error is None and not fb_errors:
            return json.dumps(
                {
                    "status": "ok",
                    "query": query,
                    "backends": backends,
                    "results": [],
                    "note": "No results found after trying the enabled search sources.",
                },
                ensure_ascii=False,
            )
        fallback_summary = "; ".join([*fb_errors, *fb_empty]) or fb_err
        payload = {
            "status": "error",
            "error": (
                f"Web search failed after {attempt} ddgs attempts "
                f"(backends: {backends}): {last_error or 'no results'}. "
                f"CN fallbacks (sogou, bing_cn): {fallback_summary}. "
                "Retry shortly, set VIBE_TRADING_SEARCH_BACKENDS to a different engine list, "
                "set VIBE_TRADING_SEARCH_BING_FALLBACK=0 to disable CN fallback, or read a "
                "known URL directly with read_url."
            ),
        }
        return json.dumps(payload, ensure_ascii=False)
