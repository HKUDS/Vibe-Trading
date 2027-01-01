"""First-launch onboarding wizard."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Final, Sequence

from rich.console import Console
from rich.text import Text

from cli.theme import Theme, get_console
from src.config.dotenv import _atomic_write_secret, render_env as _render_env
from src.providers.registry import onboarding_choices
from src.providers.settings import SettingsStore

# Sentinels for back-navigation / cancel returned by selectors.
BACK = object()
CANCEL = object()


# Provider catalogue — projected from the shared provider registry


@dataclass(frozen=True)
class Provider:
    """One selectable LLM provider option shown in step 1."""

    key: str
    label: str
    description: str
    default_model: str
    key_env: str | None
    base_env: str
    base_url: str
    key_prefix: str | None
    suggested_models: tuple[str, ...]


PROVIDERS: Final[tuple[Provider, ...]] = tuple(Provider(**item) for item in onboarding_choices())

TIMEOUT_CHOICES: Final[tuple[tuple[str, str], ...]] = (
    ("2400", "2400s (40 minutes — research mode, recommended)"),
    ("600", "600s (10 minutes — large backtests / swarm runs)"),
    ("120", "120s (2 minutes — quick lookup mode)"),
)


# Filesystem helpers (atomic partial save → final rename)


def _env_dir() -> Path: return Path.home() / ".vibe-trading"
def _env_path() -> Path: return _env_dir() / ".env"
def _partial_path() -> Path: return _env_dir() / ".env.partial"


def _save_partial(values: dict[str, str]) -> None:
    """Save recovery state atomically; a failed save leaves the prior file intact."""
    try:
        _env_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
        _atomic_write_secret(_partial_path(), _render_env(values), allow_in_place=False)
    except OSError:
        pass


def _finalize(values: dict[str, str], *, merge: bool = False) -> Path:
    """Persist through the same private settings store used by API and setup."""
    store = SettingsStore(path=_env_path())
    if merge and values.get("LANGCHAIN_MODEL_NAME"):
        from src.config.accessor import get_env_value
        from src.providers.adapters.reasoning import _validate_moonshot_reasoning_effort
        from src.providers.registry import get_provider_capabilities
        from src.providers.selection import check_provider_choice

        # A previous provider's effort may be invalid for the new model. Do
        # not copy a process-only preference into the file on a valid switch.
        field = "LANGCHAIN_REASONING_EFFORT"
        saved = store.read().get(field, "")
        provider, model = values["LANGCHAIN_PROVIDER"], values["LANGCHAIN_MODEL_NAME"]
        for effort in (saved, get_env_value(field)):
            if not effort:
                continue
            try:
                option, _, level = check_provider_choice(provider, model, effort, settings=values)
                _validate_moonshot_reasoning_effort(
                    get_provider_capabilities(provider, model), model, level, values.get(option.base_url_env, "")
                )
            except ValueError:
                values = {**values, field: ""}
                break
    store.persist(values, apply=merge, replace=not merge)
    try:
        _partial_path().unlink()
    except OSError:
        pass
    return _env_path()


# Selector with back-step (custom prompt_toolkit Application)


def _select_with_back(prompt: str, choices: Sequence[tuple[str, str]], *,
                       default_index: int = 0,
                       console: Console | None = None) -> str | object:
    """Vertically-scrollable selector."""
    cons = console or get_console()
    cons.print()
    cons.print(Text(f"? {prompt}", style=Theme.label))

    try:
        from prompt_toolkit import Application
        from prompt_toolkit.formatted_text import FormattedText
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import Layout
        from prompt_toolkit.layout.containers import HSplit, Window
        from prompt_toolkit.layout.controls import FormattedTextControl
        from prompt_toolkit.styles import Style as PTStyle
    except ImportError:
        return _select_numeric(choices, default_index, cons)

    state = {"index": max(0, min(default_index, len(choices) - 1)), "result": None}

    def _format() -> FormattedText:
        out: list[tuple[str, str]] = []
        for i, (_, label) in enumerate(choices):
            if i == state["index"]:
                out.append(("class:cursor", "  > "))
                out.append(("class:selected", f"{label}\n"))
            else:
                out.append(("", "    "))
                out.append(("class:option", f"{label}\n"))
        out.append(("class:hint",
                    "\n  ↑/↓ navigate · Enter select · Esc/← back · Ctrl+C cancel"))
        return FormattedText(out)

    kb = KeyBindings()

    @kb.add("up")
    @kb.add("c-p")
    def _(event):  # type: ignore[no-redef]
        state["index"] = (state["index"] - 1) % len(choices)
        event.app.invalidate()

    @kb.add("down")
    @kb.add("c-n")
    def _(event):  # type: ignore[no-redef]
        state["index"] = (state["index"] + 1) % len(choices)
        event.app.invalidate()

    @kb.add("enter")
    def _(event):  # type: ignore[no-redef]
        state["result"] = choices[state["index"]][0]
        event.app.exit()

    @kb.add("escape", eager=True)
    @kb.add("left")
    def _(event):  # type: ignore[no-redef]
        state["result"] = BACK
        event.app.exit()

    @kb.add("c-c")
    @kb.add("c-d")
    def _(event):  # type: ignore[no-redef]
        state["result"] = CANCEL
        event.app.exit()

    style = PTStyle.from_dict({
        "cursor": f"{Theme.brand_hex} bold",
        "selected": f"{Theme.brand_hex} bold",
        "option": "",
        "hint": "#808080",
    })
    layout = Layout(HSplit([Window(FormattedTextControl(_format), wrap_lines=False)]))
    app: Application = Application(layout=layout, key_bindings=kb, style=style, full_screen=False)
    try:
        app.run()
    except (EOFError, KeyboardInterrupt):
        return CANCEL
    return state["result"] if state["result"] is not None else CANCEL


def _select_numeric(choices: Sequence[tuple[str, str]], default_index: int,
                     console: Console) -> str | object:
    """Stdin-only fallback selector."""
    for i, (_, label) in enumerate(choices, start=1):
        marker = ">" if (i - 1) == default_index else " "
        console.print(f"  {marker} [{i}] {label}", style=Theme.muted)
    console.print(Text("  (type number, b=back, q=cancel)", style=Theme.muted))
    try:
        raw = input("> ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return CANCEL
    if raw in {"b", "back"}:
        return BACK
    if raw in {"q", "quit", "cancel"}:
        return CANCEL
    if not raw:
        return choices[default_index][0]
    try:
        idx = int(raw)
        if 1 <= idx <= len(choices):
            return choices[idx - 1][0]
    except ValueError:
        pass
    console.print(Text("  invalid selection, try again", style=Theme.danger))
    return _select_numeric(choices, default_index, console)


# Masked / plain prompts


def _prompt_secret(prompt: str, *, console: Console) -> str | object:
    """Read a masked secret. Returns string, BACK, or CANCEL."""
    console.print()
    console.print(Text(f"? {prompt}", style=Theme.label))
    console.print(Text(
        "  (input hidden · Enter to submit · Esc to go back · Ctrl+C to cancel)",
        style=Theme.muted,
    ))
    try:
        from prompt_toolkit import prompt as pt_prompt
        from prompt_toolkit.key_binding import KeyBindings

        kb = KeyBindings()
        sentinel: dict[str, object] = {"action": None}

        @kb.add("escape", eager=True)
        def _(event):  # type: ignore[no-redef]
            sentinel["action"] = BACK
            event.app.exit(result="")

        try:
            value = pt_prompt("> ", is_password=True, key_bindings=kb)
        except (EOFError, KeyboardInterrupt):
            return CANCEL
        if sentinel["action"] is BACK:
            return BACK
        return value.strip()
    except ImportError:
        import getpass
        try:
            return getpass.getpass("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return CANCEL


def _prompt_text(prompt: str, *, default: str = "",
                  console: Console) -> str | object:
    """Read a plain string. Returns string, BACK, or CANCEL."""
    console.print()
    console.print(Text(f"? {prompt}", style=Theme.label))
    if default:
        console.print(Text(f"  (Enter for default: {default} · Esc to go back)",
                            style=Theme.muted))
    else:
        console.print(Text("  (Enter to skip · Esc to go back)", style=Theme.muted))

    try:
        from prompt_toolkit import prompt as pt_prompt
        from prompt_toolkit.key_binding import KeyBindings

        kb = KeyBindings()
        sentinel: dict[str, object] = {"action": None}

        @kb.add("escape", eager=True)
        def _(event):  # type: ignore[no-redef]
            sentinel["action"] = BACK
            event.app.exit(result="")

        try:
            value = pt_prompt("> ", key_bindings=kb)
        except (EOFError, KeyboardInterrupt):
            return CANCEL
        if sentinel["action"] is BACK:
            return BACK
        v = value.strip()
        return v if v else default
    except ImportError:
        try:
            raw = input("> ").strip()
            return raw if raw else default
        except (EOFError, KeyboardInterrupt):
            return CANCEL


# Wizard


def _validate_key(provider: Provider, key: str) -> str | None:
    """Return error message or None if key looks plausible."""
    from cli.commands.setup_memory import _validate_api_key

    if not _validate_api_key(key, None):
        return "Enter the raw API key without spaces or example text."
    if provider.key_prefix and not key.startswith(provider.key_prefix):
        return f"Expected key to start with '{provider.key_prefix}'."
    if len(key) < 12:
        return "That key looks too short."
    return None


def _intro_header(console: Console) -> None:
    console.print()
    console.print(Text("  Vibe-Trading setup", style=Theme.primary))
    console.print(Text(
        "  Choose the model for your first chat.\n"
        "  Let's set up in under a minute.",
        style=Theme.muted,
    ))


def run_onboarding(*, console: Console | None = None) -> Path | None:
    """Configure a provider, model, credentials, and timeout through a five-step wizard.

    Args:
        console: Console override. Defaults to the shared CLI console.

    Returns:
        Path to the finalized environment file, or None if the wizard is cancelled before
        finalization.
    """
    cons = console or get_console()
    _intro_header(cons)

    values: dict[str, str] = {"LANGCHAIN_TEMPERATURE": "0.0", "MAX_RETRIES": "2"}
    providers = {p.key: p for p in PROVIDERS}

    def step_provider() -> object:
        choices = [(p.key, f"{p.label:<14}  {p.description}") for p in PROVIDERS]
        result = _select_with_back("Pick a model provider", choices,
                                    default_index=0, console=cons)
        if result is BACK or result is CANCEL:
            return result
        provider = providers[str(result)]
        values["LANGCHAIN_PROVIDER"] = provider.key
        values[provider.base_env] = provider.base_url
        return "ok"

    def step_model() -> object:
        provider = providers[values["LANGCHAIN_PROVIDER"]]
        choices: list[tuple[str, str]] = [
            (m, f"{m}{' (default)' if m == provider.default_model else ''}")
            for m in provider.suggested_models
        ]
        choices.append(("__custom__", "other (type custom model id)"))
        default_idx = next(
            (i for i, (v, _) in enumerate(choices) if v == provider.default_model),
            0,
        )
        choice = _select_with_back("Pick a model", choices,
                                    default_index=default_idx, console=cons)
        if choice is BACK or choice is CANCEL:
            return choice
        if choice == "__custom__":
            custom = _prompt_text("Type the model id",
                                   default=provider.default_model, console=cons)
            if custom is BACK or custom is CANCEL:
                return custom
            model = str(custom) or provider.default_model
        else:
            model = str(choice)
        values["LANGCHAIN_MODEL_NAME"] = model
        return "ok"

    def step_key() -> object:
        provider = providers[values["LANGCHAIN_PROVIDER"]]
        if provider.key_env is None:
            cons.print()
            if provider.key == "openai-codex":
                cons.print(Text(
                    "  OpenAI Codex uses ChatGPT OAuth — no API key needed here.",
                    style=Theme.success,
                ))
                cons.print(Text(
                    "  After setup, run: vibe-trading provider login openai-codex",
                    style=Theme.muted,
                ))
            else:
                cons.print(Text("  Ollama runs locally — no API key needed.",
                                 style=Theme.success))
            return "ok"
        while True:
            key = _prompt_secret(
                f"Paste your {provider.label} API key "
                "(saved to ~/.vibe-trading/.env, never logged)",
                console=cons,
            )
            if key is BACK or key is CANCEL:
                return key
            err = _validate_key(provider, str(key))
            if err is None:
                values[provider.key_env] = str(key)
                return "ok"
            cons.print(Text(f"  {err}  Try again, or press Esc to go back.",
                             style=Theme.danger))

    def step_timeout() -> object:
        choice = _select_with_back("Default request timeout",
                                    list(TIMEOUT_CHOICES),
                                    default_index=0, console=cons)
        if choice is BACK or choice is CANCEL:
            return choice
        values["TIMEOUT_SECONDS"] = str(choice)
        return "ok"

    def step_tushare() -> object:
        choices = [
            ("__skip__", "No, skip (most users)"),
            ("__paste__", "Yes — paste my Tushare token"),
        ]
        decision = _select_with_back(
            "Enable Tushare for China A-share data? (optional)",
            choices, default_index=0, console=cons,
        )
        if decision is BACK or decision is CANCEL:
            return decision
        if decision == "__paste__":
            token = _prompt_secret("Tushare token", console=cons)
            if token is BACK or token is CANCEL:
                return token
            if str(token).strip():
                values["TUSHARE_TOKEN"] = str(token).strip()
        return "ok"

    steps: list[Callable[[], object]] = [
        step_provider, step_model, step_key, step_timeout, step_tushare,
    ]

    # Each completed step owns its answers. Going back discards that step
    # (including any credentials) before the next prompt is shown.
    history: list[dict[str, str]] = []
    started = False
    while len(history) < len(steps):
        before = values.copy()
        result = steps[len(history)]()
        if result is CANCEL or (result is BACK and not history):
            if started:
                _partial_path().unlink(missing_ok=True)
            cons.print()
            cons.print(Text("  Setup cancelled. No config written.", style=Theme.warning))
            return None
        if result is BACK:
            values = history.pop()
            if steps[len(history)] is step_key and providers[values["LANGCHAIN_PROVIDER"]].key_env is None:
                values = history.pop()
        else:
            history.append(before)
        started = True
        _save_partial(values)

    final_path = _finalize(values, merge=True)

    cons.print()
    cons.print(Text(f"  ✓ Wrote {final_path}", style=Theme.success))
    cons.print()

    tour = _select_with_back(
        "Want a quick tour? (or jump straight in)",
        [("__skip__", "Skip — drop me in chat"),
         ("__tour__", "Show me a 30-second sample run")],
        default_index=0, console=cons,
    )
    if tour == "__tour__":
        cons.print()
        cons.print(Text(
            "  Tip: try `analyze AAPL last 30 days` as your first prompt.\n"
            "  Type /help any time to see all commands.",
            style=Theme.muted,
        ))

    return final_path


__all__ = ["run_onboarding", "PROVIDERS", "Provider", "BACK", "CANCEL"]
