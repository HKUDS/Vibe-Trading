"""The CLI settings view reads provider credentials from the catalog, not a second copy."""

import pytest
from rich.console import Console

import cli.commands.common as common
from cli.commands.providers import _display_base_url, _provider_env, _show_settings
from src.config import dotenv
from src.providers.registry import _catalog, get_provider_capabilities


@pytest.mark.parametrize(
    "label",
    sorted(
        name
        for row in _catalog()
        for name in (row["name"], *row.get("aliases", ()), *row.get("runtime_variants", {}))
    ),
)
def test_every_catalog_name_shows_the_env_names_the_runtime_reads(label: str) -> None:
    key_env, base_env, _ = _provider_env(label)
    caps = get_provider_capabilities(label)
    assert (key_env, base_env) == (caps.api_key_env, caps.base_url_env)


def test_providers_that_were_missing_from_the_old_table_are_known() -> None:
    assert _provider_env("anthropic") == ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", True)
    assert _provider_env("Nvidia_NIM")[0] == "NVIDIA_API_KEY"
    assert _provider_env("copilot")[2] is False
    assert _provider_env("claude-cli")[2] is False


def test_unknown_provider_is_reported_as_unknown() -> None:
    assert _provider_env("unknown-xyz") == (None, None, True)
    assert _provider_env("custom") == (None, None, True)


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("https://api.example.com:8443/v1", "https://api.example.com:8443/v1"),
        ("localhost:11434", "localhost:11434"),
        ("https://user:s3cret@api.example.com/v1", "https://api.example.com/v1"),
        ("https://user:a@s3cret@api.example.com/v1", "https://api.example.com/v1"),
        ("https://user:s3cret@api.example.com:bad/v1", "https://api.example.com:bad/v1"),
        ("https://api.example.com/v1?api_key=s3cret", "https://api.example.com/v1"),
        ("https://api.example.com/v1#s3cret", "https://api.example.com/v1"),
        ("https://user:s3/cret@api.example.com/v1", "<base-url>"),
        ("https://user:s3#cret@api.example.com/v1", "<base-url>"),
    ],
)
def test_displayed_base_url_has_no_credentials(raw: str, shown: str) -> None:
    assert _display_base_url(raw) == shown


def _settings_output(monkeypatch: pytest.MonkeyPatch, *, provider: str, base_url: str | None) -> str:
    """Render the settings view for one provider and return the printed text."""
    monkeypatch.setattr(dotenv, "load_cli_env", lambda: None)
    for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANGCHAIN_PROVIDER", provider)
    if base_url is not None:
        monkeypatch.setenv("OPENAI_BASE_URL", base_url)
    common.reset_env_config()
    console = Console(width=200, record=True)
    monkeypatch.setattr(common, "console", console)
    _show_settings()
    return console.export_text()


@pytest.mark.parametrize("password", ["s3cret", "s3cret" * 20])
def test_settings_view_hides_base_url_credentials(monkeypatch: pytest.MonkeyPatch, password: str) -> None:
    """The long password would be clipped before its "@" if redaction ran after clipping."""
    output = _settings_output(
        monkeypatch, provider="openai", base_url=f"https://user:{password}@api.example.com/v1"
    )
    assert "s3cret" not in output
    assert "api.example.com/v1" in output


def test_settings_view_still_reports_an_unset_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    output = _settings_output(monkeypatch, provider="unknown-xyz", base_url=None)
    assert any("Base URL" in line and "(not set)" in line for line in output.splitlines())
