"""Resolve standard proxy variables for public data loaders."""

import os


def _first_proxy_env(*names: str) -> str:
    for name in names:
        value = os.getenv(name, "").strip()  # Standard system proxy variables.  # noqa: env-gate
        if value:
            return value
    return ""


def proxy_config() -> dict[str, str]:
    """Build requests proxies from conventional environment variables.

    Returns:
        Proxy URLs by protocol, omitting unconfigured protocols.
    """
    all_proxy = _first_proxy_env("ALL_PROXY", "all_proxy")
    http_proxy = _first_proxy_env("HTTP_PROXY", "http_proxy") or all_proxy
    https_proxy = _first_proxy_env("HTTPS_PROXY", "https_proxy") or all_proxy or http_proxy
    proxies: dict[str, str] = {}
    if http_proxy:
        proxies["http"] = http_proxy
    if https_proxy:
        proxies["https"] = https_proxy
    return proxies
