"""Startup preflight checks for data sources and LLM provider.

Prints a status table at startup. The LLM provider is the only service it
contacts; a failure there is critical (blocks startup). Data sources are only
checked for being installed or configured, never contacted: a source is tried
when a request needs it, and its chain falls back from there. A startup probe
of OKX was flagged by Chinese security software, because www.okx.com resolves
through awscn.okpool.top from mainland China (#2178).
"""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy

from dataclasses import dataclass
from importlib.util import find_spec
from typing import TYPE_CHECKING, List, Optional

if TYPE_CHECKING:
    from rich.console import Console

from src.config.accessor import get_env_config, get_env_value, reset_env_config
from src.providers.registry import get_provider_capabilities


@dataclass(frozen=True)
class CheckResult:
    """Result of a single preflight check."""

    name: str
    status: str  # "ready", "error", "not_configured", "skipped"
    message: str
    impact: str  # what breaks if this fails
    critical: bool = False


def _check_llm_provider() -> CheckResult:
    """Verify LLM provider connectivity."""
    from src.providers.settings import _ensure_dotenv, _sync_provider_env
    from src.providers.diagnostics import provider_diagnostics

    _ensure_dotenv()
    # The EnvConfig singleton may have been cached before _ensure_dotenv()
    # loaded the .env file (e.g. by theme.py's import-time _is_dark_terminal
    # call). Reset it so get_env_config() rebuilds from the now-populated
    # os.environ.
    reset_env_config()
    _cfg = get_env_config()
    provider = _cfg.llm.langchain_provider.strip()
    model = _cfg.llm.langchain_model_name.strip()

    if not provider:
        return CheckResult(
            name="LLM Provider",
            status="not_configured",
            message="LANGCHAIN_PROVIDER not set in .env",
            impact="agent cannot function",
            critical=True,
        )
    if not model:
        return CheckResult(
            name=f"LLM ({provider})",
            status="not_configured",
            message="LANGCHAIN_MODEL_NAME not set in .env",
            impact="agent cannot function",
            critical=True,
        )

    _sync_provider_env()
    from src.providers.settings import resolve_config
    try:
        diagnostics = provider_diagnostics(policy=ToolPolicy.from_config(get_env_config()))
        base_url = resolve_config().base_url
    except (RuntimeError, ValueError, KeyError) as exc:
        # A configuration the runtime refuses (a removed provider, a custom provider with no
        # active profile) is a failed check, not a crash: the server must still start so the
        # provider can be changed in Settings.
        return CheckResult(
            name=f"LLM ({provider})",
            status="error",
            message=str(exc),
            impact="agent cannot function",
            critical=True,
        )
    proxy_label = ",".join(sorted(diagnostics.get("proxy", {}).keys())) or "none"
    diag_hint = (
        f"base={diagnostics['base_url']} "
        f"timeout={diagnostics['timeout_seconds']}s "
        f"retries={diagnostics['max_retries']} "
        f"proxy={proxy_label}"
    )

    backend = get_provider_capabilities(provider).backend
    if backend == "openai_codex":
        try:
            from src.providers.openai_codex import get_openai_codex_login_status

            token = get_openai_codex_login_status()
        except Exception as exc:
            return CheckResult(
                name=f"LLM ({provider})",
                status="error",
                message=f"OAuth status unavailable: {exc}",
                impact="run `vibe-trading provider login openai-codex`",
                critical=True,
            )
        if not token:
            return CheckResult(
                name=f"LLM ({provider})",
                status="not_configured",
                message="ChatGPT OAuth login not found",
                impact="run `vibe-trading provider login openai-codex`",
                critical=True,
            )
        account = getattr(token, "account_id", None) or "authenticated account"
        return CheckResult(
            name=f"LLM ({provider})",
            status="ready",
            message=f"{model} via ChatGPT OAuth ({account}) | {diag_hint}",
            impact="",
        )

    if backend == "copilot":
        from src.providers.copilot_auth import get_copilot_auth_status

        authenticated, status_message = get_copilot_auth_status()
        if not authenticated:
            return CheckResult(
                name=f"LLM ({provider})",
                status="not_configured",
                message=f"Copilot SDK: {status_message}",
                impact="run `gh auth login`, `copilot`, or set COPILOT_GITHUB_TOKEN",
                critical=True,
            )
        return CheckResult(
            name=f"LLM ({provider})",
            status="ready",
            message=f"{model} via Copilot SDK ({status_message}) | {diag_hint}",
            impact="",
        )

    if backend == "claude_cli":
        from src.providers.claude_cli import get_claude_cli_auth_status

        logged_in, auth_method = get_claude_cli_auth_status()
        if not logged_in:
            return CheckResult(
                name=f"LLM ({provider})",
                status="not_configured",
                message=f"Claude Code CLI: {auth_method}",
                impact="install Claude Code and run `claude auth login`, or set CLAUDE_CLI_PATH",
                critical=True,
            )
        return CheckResult(
            name=f"LLM ({provider})",
            status="ready",
            message=f"{model} via local claude -p ({auth_method}) | {diag_hint}",
            impact="",
        )

    if backend == "agy_cli":
        from src.providers.agy_cli import get_agy_cli_auth_status

        logged_in, auth_method = get_agy_cli_auth_status()
        if not logged_in:
            return CheckResult(
                name=f"LLM ({provider})",
                status="not_configured",
                message=f"Antigravity CLI: {auth_method}",
                impact="install Antigravity CLI and run `agy login`, or set AGY_CLI_PATH",
                critical=True,
            )
        return CheckResult(
            name=f"LLM ({provider})",
            status="ready",
            message=f"{model} via local agy ({auth_method}) | {diag_hint}",
            impact="",
        )

    if not base_url:
        return CheckResult(
            name=f"LLM ({provider})",
            status="not_configured",
            message=f"base URL not set for {provider} | {diag_hint}",
            impact="agent cannot function",
            critical=True,
        )

    # The desktop must open offline. A base URL ping neither authenticates
    # the provider nor gates local work. Preserve local config errors above.
    if get_env_value("VIBE_TRADING_DESKTOP") == "1" or get_env_value("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS") == "1":
        return CheckResult(
            name=f"LLM ({provider})", status="skipped",
            message="Desktop startup is offline; connectivity checked on use", impact="",
        )

    # Ping the base URL
    try:
        import requests

        # Strip /v1 suffix for health check, just test TCP+SSL
        ping_url = base_url.rstrip("/")
        if ping_url.endswith("/v1"):
            ping_url = ping_url[:-3]
        requests.get(ping_url, timeout=10, allow_redirects=False)
        return CheckResult(
            name=f"LLM ({provider})",
            status="ready",
            message=f"{model} via {diagnostics['base_url']} | {diag_hint}",
            impact="",
        )
    except Exception as exc:
        return CheckResult(
            name=f"LLM ({provider})",
            status="error",
            message=f"{type(exc).__name__}: {exc} | {diag_hint}",
            impact="agent cannot function",
            critical=True,
        )


def _check_tushare() -> CheckResult:
    """Check Tushare token configuration."""
    token = get_env_config().data.tushare_token.strip()
    if not token or token == "your-tushare-token":
        return CheckResult(
            name="Tushare",
            status="not_configured",
            message="TUSHARE_TOKEN not set (optional)",
            impact="A-share data unavailable",
        )

    try:
        if get_env_value("VIBE_TRADING_DESKTOP") == "1" or get_env_value("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS") == "1":
            # Importing the SDK also loads pandas, long before the first query.
            if find_spec("tushare") is None:
                raise ImportError("tushare")
        else:
            import tushare  # noqa: F401
    except ImportError:
        return CheckResult(
            name="Tushare",
            status="skipped",
            message="package not installed",
            impact="A-share data unavailable",
        )

    return CheckResult(name="Tushare", status="ready", message="token configured", impact="")


def _check_akshare() -> CheckResult:
    """Check akshare availability."""
    if find_spec("akshare") is None:
        return CheckResult(
            name="akshare",
            status="skipped",
            message="package not installed",
            impact="A-share/forex fallback unavailable",
        )
    return CheckResult(name="akshare", status="ready", message="installed", impact="")


def _check_content_filter_threshold() -> CheckResult:
    """Report the configured content filter warning threshold."""
    threshold = get_env_config().agent_tuning.content_filter_warning_threshold
    return CheckResult(
        name="Content Filter Threshold",
        status="ready",
        message=f"{threshold:.0%} (set via CONTENT_FILTER_WARNING_THRESHOLD)",
        impact="",
    )


def _check_ccxt() -> CheckResult:
    """Check ccxt availability."""
    # As for AKShare, report installation only. Import exchanges on first use.
    if find_spec("ccxt") is None:
        return CheckResult(
            name="ccxt",
            status="skipped",
            message="package not installed",
            impact="crypto fallback unavailable",
        )
    return CheckResult(name="ccxt", status="ready", message="installed", impact="")


# -- Status icons and colors --------------------------------------------------

_STATUS_DISPLAY = {
    "ready": ("[green]OK[/green]", "green"),
    "error": ("[red]FAIL[/red]", "red"),
    "not_configured": ("[yellow]N/A[/yellow]", "yellow"),
    "skipped": ("[dim]SKIP[/dim]", "dim"),
}


def run_preflight(console: Optional[Console] = None, *, plain: bool = False) -> List[CheckResult]:
    """Run all preflight checks and print results.

    Args:
        console: Rich console for output. Creates one if not provided.
        plain: Write line-oriented diagnostics for a headless desktop worker.

    Returns:
        List of check results.
    """
    checks = [
        _check_llm_provider,
        _check_tushare,
        _check_akshare,
        _check_ccxt,
        _check_content_filter_threshold,
    ]

    results: List[CheckResult] = []
    for check_fn in checks:
        results.append(check_fn())

    if plain:
        for result in results:
            impact = f" ({result.impact})" if result.impact and result.status in ("error", "not_configured") else ""
            print(f"Preflight [{result.status}] {result.name}: {result.message}{impact}")
        if any(r.critical and r.status != "ready" for r in results):
            print("Critical check failed - configure a working LLM provider. See agent/.env.example")
        return results

    from rich.console import Console
    from rich.table import Table

    if console is None:
        console = Console()

    # Build display table
    table = Table(show_header=False, show_edge=False, padding=(0, 1), expand=False)
    table.add_column(width=4)   # icon
    table.add_column(width=18)  # name
    table.add_column()          # message

    for r in results:
        icon, color = _STATUS_DISPLAY[r.status]
        detail = r.message
        if r.status in ("error", "not_configured") and r.impact:
            detail = f"{r.message} ({r.impact})"
        table.add_row(icon, f"[{color}]{r.name}[/{color}]", f"[{color}]{detail}[/{color}]")

    console.print()
    console.print("[bold]Preflight Check[/bold]")
    console.print(table)

    has_critical = any(r.critical and r.status != "ready" for r in results)
    if has_critical:
        console.print("\n[bold red]Critical check failed - agent cannot start without a working LLM provider.[/bold red]")
        console.print("[dim]  See: agent/.env.example for configuration reference[/dim]")
    else:
        ready_count = sum(1 for r in results if r.status == "ready")
        console.print(f"\n[dim]{ready_count}/{len(results)} services ready[/dim]")

    console.print()
    return results
