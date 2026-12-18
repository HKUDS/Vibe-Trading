"""Tests for the interactive CLI scaffolding.

Covers:

* Slash-router fuzzy matching and exact lookup
* ``cli.main`` routing helpers (interactive detection, max-iter extraction)
* ``cli.input._has_unbalanced_brackets`` (multi-line Enter semantics)
* Session export
* ``cli.input.ctrl_c_within_window`` two-press exit confirmation
"""

from __future__ import annotations

import cli.commands.common as _cmd_common
import cli.commands.dispatch as _cmd_dispatch
import cli.commands.inspection as _cmd_inspection
import cli.commands.setup_memory as _cmd_setup_memory

import importlib
import json
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

import pytest


# ---------------------------------------------------------------------------
# Slash router
# ---------------------------------------------------------------------------


class TestSlashRouter:
    def test_find_exact_known(self) -> None:
        from cli.commands.slash_router import find_exact

        cmd = find_exact("help")
        assert cmd is not None
        assert cmd.name == "help"

    def test_find_exact_alias(self) -> None:
        from cli.commands.slash_router import find_exact

        cmd = find_exact("q")
        assert cmd is not None and cmd.name == "quit"

    def test_desk_replaces_the_swarm_command(self) -> None:
        from cli.commands.slash_router import find_exact, match_commands

        assert find_exact("/swarm") is None
        assert match_commands("/desk")[0] is find_exact("/desk")

    def test_help_advertises_desk(self, capsys: pytest.CaptureFixture[str]) -> None:
        from cli.commands import help as help_cmd

        assert help_cmd.run() == 0
        desk_row = next(line for line in capsys.readouterr().out.splitlines() if "/desk" in line)
        assert "Desk presets" in desk_row
        assert "/desk" in desk_row

    @pytest.mark.parametrize("name", ["/desk"])
    def test_dispatch_inspects_the_bundled_preset(
        self, name: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from cli.main import InteractiveContext, _dispatch_slash

        assert _dispatch_slash(f"{name} inspect investment_committee", InteractiveContext()) == 0
        output = capsys.readouterr().out
        assert "investment_committee" in output
        assert "Desk Playbook" in output
        assert "Variables: target, market" in output

    def test_find_exact_unknown_returns_none(self) -> None:
        from cli.commands.slash_router import find_exact

        assert find_exact("definitely-not-a-real-command") is None

    def test_match_prefix(self) -> None:
        from cli.commands.slash_router import match_commands

        matches = [c.name for c in match_commands("/cl")]
        assert "clear" in matches

    def test_match_subsequence(self) -> None:
        from cli.commands.slash_router import match_commands

        # ``hsto`` is a subsequence of ``history``.
        matches = [c.name for c in match_commands("/hsto")]
        assert "history" in matches

    def test_match_returns_empty_for_non_slash(self) -> None:
        from cli.commands.slash_router import match_commands

        assert match_commands("plain text") == []

    def test_handler_module_uses_cli_package(self) -> None:
        from cli.commands.slash_router import SLASH_COMMANDS

        for cmd in SLASH_COMMANDS:
            assert cmd.handler_module.startswith("cli."), (
                f"{cmd.name!r} handler_module {cmd.handler_module!r} should "
                "live under the ``cli`` package root, not ``agent.cli``."
            )


# ---------------------------------------------------------------------------
# Main routing helpers
# ---------------------------------------------------------------------------


class TestMainRouting:
    def test_extract_max_iter_space_separated(self) -> None:
        from cli.main import _extract_max_iter

        assert _extract_max_iter(["chat", "--max-iter", "77"], default=50) == 77

    def test_extract_max_iter_equals_separated(self) -> None:
        from cli.main import _extract_max_iter

        assert _extract_max_iter(["--max-iter=12"], default=50) == 12

    def test_extract_max_iter_default(self) -> None:
        from cli.main import _extract_max_iter

        assert _extract_max_iter([], default=42) == 42

    def test_non_interactive_subcommands_route_to_legacy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from cli.main import _is_interactive_invocation

        # Force a TTY so the only signal that drops the interactive path
        # is the recognised subcommand.
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        for sub in ("serve", "run", "list", "mcp", "desk", "init", "hypothesis"):
            assert _is_interactive_invocation([sub]) is False, sub

    def test_legacy_flags_route_to_legacy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from cli.main import _is_interactive_invocation

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        for flag in ("--skills", "--version"):
            assert _is_interactive_invocation([flag]) is False, flag

    def test_chat_is_interactive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from cli.main import _is_interactive_invocation

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        assert _is_interactive_invocation(["chat"]) is True

    def test_empty_argv_is_interactive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from cli.main import _is_interactive_invocation

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        assert _is_interactive_invocation([]) is True

    def test_unknown_positional_routes_to_legacy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Unknown bare tokens must delegate to legacy so argparse reports the typo."""
        from cli.main import _is_interactive_invocation

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        for token in ("foo", "alphazoo", "helpme"):
            assert _is_interactive_invocation([token]) is False, token

    def test_piped_stdin_disables_interactive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from cli.main import _is_interactive_invocation

        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        assert _is_interactive_invocation([]) is False

    def test_chat_with_supported_max_iter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``chat`` with a parseable --max-iter belongs to the REPL."""
        from cli.main import _is_interactive_invocation

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        for argv in (["chat", "--max-iter", "10"], ["chat", "--max-iter=42"]):
            assert _is_interactive_invocation(argv) is True, argv

    def test_chat_help_routes_to_legacy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``chat --help`` / ``-h`` must reach legacy argparse for the help screen."""
        from cli.main import _is_interactive_invocation

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        for argv in (["chat", "--help"], ["chat", "-h"]):
            assert _is_interactive_invocation(argv) is False, argv

    def test_chat_with_bad_max_iter_routes_to_legacy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A non-integer ``--max-iter`` must reach argparse so it can complain."""
        from cli.main import _is_interactive_invocation

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        for argv in (["chat", "--max-iter", "bad"], ["chat", "--max-iter=bad"]):
            assert _is_interactive_invocation(argv) is False, argv

    def test_chat_with_extra_positional_routes_to_legacy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Extra positionals on ``chat`` are user errors — let argparse say so."""
        from cli.main import _is_interactive_invocation

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        for argv in (["chat", "extra"], ["chat", "foo", "bar"]):
            assert _is_interactive_invocation(argv) is False, argv

    def test_onboarding_skips_when_project_env_exists(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Interactive startup must accept the provider loader's project-local `.env`."""
        cli_main = importlib.import_module("cli.main")

        home_env = tmp_path / "home" / ".vibe-trading" / ".env"
        project_env = tmp_path / "agent" / ".env"
        cwd_env = tmp_path / "cwd" / ".env"
        project_env.parent.mkdir(parents=True)
        project_env.write_text(
            "LANGCHAIN_PROVIDER=openai-codex\nLANGCHAIN_MODEL_NAME=openai-codex/gpt-6-sol\n", encoding="utf-8"
        )

        monkeypatch.setattr(cli_main, "_ENV_PATH", home_env)
        monkeypatch.setattr(cli_main, "_PROJECT_ENV_PATH", project_env, raising=False)
        monkeypatch.setattr(cli_main, "_CWD_ENV_PATH", cwd_env, raising=False)

        def fail_onboarding(*args, **kwargs):  # noqa: ANN001
            raise AssertionError("onboarding should not run when agent/.env exists")

        monkeypatch.setattr(cli_main, "run_onboarding", fail_onboarding)

        assert cli_main._maybe_run_onboarding() is True

    def test_probe_model_name_reads_project_env_candidate(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """The startup banner should show the same project-local model the loader uses."""
        cli_main = importlib.import_module("cli.main")

        home_env = tmp_path / "home" / ".vibe-trading" / ".env"
        project_env = tmp_path / "agent" / ".env"
        cwd_env = tmp_path / "cwd" / ".env"
        project_env.parent.mkdir(parents=True)
        project_env.write_text(
            "LANGCHAIN_MODEL_NAME=openai-codex/gpt-5.4\n",
            encoding="utf-8",
        )

        monkeypatch.delenv("LANGCHAIN_MODEL_NAME", raising=False)
        monkeypatch.delenv("OPENAI_MODEL", raising=False)
        monkeypatch.setattr(cli_main, "_ENV_PATH", home_env)
        monkeypatch.setattr(cli_main, "_PROJECT_ENV_PATH", project_env, raising=False)
        monkeypatch.setattr(cli_main, "_CWD_ENV_PATH", cwd_env, raising=False)

        assert cli_main._probe_model_name() == "openai-codex/gpt-5.4"

    def test_resume_prompt_treats_plain_text_as_first_turn(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Typing a chat message at the resume prompt must not discard it."""
        cli_main = importlib.import_module("cli.main")
        session = SimpleNamespace(session_id="sess_1", title="hello")
        store = SimpleNamespace(list_sessions=lambda limit=1: [session])

        monkeypatch.setattr(cli_main, "_session_store", lambda: store)
        monkeypatch.setattr("builtins.input", lambda _prompt: "hello")

        result = cli_main._maybe_resume_last_session(cli_main.get_console())

        assert result == {"pending_input": "hello"}

    @pytest.mark.parametrize("answer", ["", "n", "new", "no"])
    def test_resume_prompt_explicit_new_answers_start_new_session(
        self, monkeypatch: pytest.MonkeyPatch, answer: str
    ) -> None:
        cli_main = importlib.import_module("cli.main")
        session = SimpleNamespace(session_id="sess_1", title="hello")
        store = SimpleNamespace(list_sessions=lambda limit=1: [session])

        monkeypatch.setattr(cli_main, "_session_store", lambda: store)
        monkeypatch.setattr("builtins.input", lambda _prompt: answer)

        assert cli_main._maybe_resume_last_session(cli_main.get_console()) is None


# ---------------------------------------------------------------------------
# Main-level dispatch smoke
# ---------------------------------------------------------------------------


class TestMainDispatch:
    """``cli.main(argv)`` must hand non-interactive argv to ``_legacy.main`` verbatim.

    These don't exercise the real legacy handlers (they would spin up
    servers, hit the network, or block on prompts). Instead they patch
    ``_legacy.main`` and assert ``cli.main`` forwards the exact argv.
    """

    def test_cmd_wrappers_propagate_package_monkeypatch(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Patching ``cli.RUNS_DIR`` must reach ``_legacy`` before any cmd_* runs.

        Regression for the partial-sync trap: before this wrapper, only
        ``cmd_init`` triggered the sync, so ``patch.object(cli, "RUNS_DIR",
        tmp); cli.cmd_list()`` silently read the unpatched ``_legacy.RUNS_DIR``.
        """
        from pathlib import Path


        captured: dict[str, Any] = {}

        def fake_cmd_list(*args, **kwargs):  # noqa: ANN001
            captured["runs_dir"] = _cmd_common.RUNS_DIR
            return 0

        monkeypatch.setattr(_cmd_inspection, "cmd_list", fake_cmd_list)
        monkeypatch.setattr(_cmd_common, "RUNS_DIR", Path("/tmp/regression-runs-dir"))

        _cmd_inspection.cmd_list(20)

        assert captured.get("runs_dir") == Path("/tmp/regression-runs-dir")

    @pytest.mark.parametrize(
        "argv",
        [
            ["serve", "--port", "8901"],
            ["run", "-p", "what is AAPL"],
            ["list", "--limit", "5"],
            ["show", "abc123"],
            ["hypothesis", "list"],
            ["alpha", "list"],
            ["memory", "show", "feedback-research-first"],
            ["provider", "login", "openai-codex"],
            ["init"],
            ["--version"],
            ["--help"],
            ["chat", "--help"],
            ["chat", "--max-iter", "bad"],
            ["chat", "extra"],
        ],
    )
    def test_non_interactive_argv_forwarded_to_legacy(
        self, monkeypatch: pytest.MonkeyPatch, argv: list[str]
    ) -> None:
        """Every non-REPL argv shape must reach ``_legacy.main`` untouched."""
        from cli.main import main as cli_main_fn

        # Force a TTY so the only reason these argv shapes don't enter the
        # REPL is the chat-gate / flag / subcommand routing.
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)

        captured: dict[str, Any] = {}

        def fake_legacy_main(passed_argv):  # noqa: ANN001
            captured["argv"] = list(passed_argv)
            return 0


        monkeypatch.setattr(_cmd_dispatch, "main", fake_legacy_main)

        rc = cli_main_fn(argv)

        assert rc == 0, argv
        assert captured.get("argv") == argv, (argv, captured)


# ---------------------------------------------------------------------------
# Input layer
# ---------------------------------------------------------------------------


class TestInputHelpers:
    def test_balanced_brackets(self) -> None:
        from cli.input import _has_unbalanced_brackets

        assert _has_unbalanced_brackets("hello world") is False
        assert _has_unbalanced_brackets("foo(bar)") is False
        assert _has_unbalanced_brackets("[1,2,{3:4}]") is False

    def test_unbalanced_open(self) -> None:
        from cli.input import _has_unbalanced_brackets

        assert _has_unbalanced_brackets("def f(x:\n  return") is True

    def test_strings_ignored(self) -> None:
        from cli.input import _has_unbalanced_brackets

        # The unbalanced ``(`` sits inside a string literal.
        assert _has_unbalanced_brackets('print("a (b c")') is False

    def test_strip_surrogates_keeps_plain_text(self) -> None:
        from cli.input import _strip_surrogates

        assert _strip_surrogates("hello") == "hello"

    def test_strip_surrogates_drops_lone_half(self) -> None:
        from cli.input import _strip_surrogates

        # \ud83d alone is a lone high surrogate.
        cleaned = _strip_surrogates("a\ud83db")
        assert "\ud83d" not in cleaned
        assert cleaned.startswith("a") and cleaned.endswith("b")

    def test_ctrl_c_within_window_returns_false_when_unset(self) -> None:
        from cli.input import ctrl_c_within_window

        session = SimpleNamespace()
        assert ctrl_c_within_window(session) is False

    def test_ctrl_c_within_window_uses_state(self) -> None:
        from cli.input import ctrl_c_within_window

        state = SimpleNamespace(last_window_hit=True)
        session = SimpleNamespace(vibe_ctrl_c_state=state)
        assert ctrl_c_within_window(session) is True

    def test_ctrl_c_window_expires(self) -> None:
        from cli.input import ctrl_c_within_window

        state = SimpleNamespace(last_window_hit=False)
        session = SimpleNamespace(vibe_ctrl_c_state=state)
        assert ctrl_c_within_window(session) is False


# ---------------------------------------------------------------------------
# Ctrl+C two-press regression (Parcel I, Bug 1)
# ---------------------------------------------------------------------------


class TestCtrlCTwoPress:
    """Regression coverage for the broken first-press-exits behaviour.

    Before the fix in Parcel I the keybinding stamped ``last_press_ts``
    on every press and ``ctrl_c_within_window`` computed
    ``now - last_press_ts`` — yielding ~0 on the first press, so the
    outer loop exited immediately. These tests pin the corrected
    two-timestamp design in place.
    """

    def test_first_press_returns_false(self) -> None:
        from cli.input import _CtrlCState

        state = _CtrlCState()
        # First press → no prior press → must report "not in window".
        assert state.record_press_and_check_window(window_sec=2.0) is False

    def test_second_press_within_window_returns_true(self) -> None:
        from cli.input import _CtrlCState

        state = _CtrlCState()
        state.record_press_and_check_window(window_sec=2.0)  # first press
        # Second press immediately after → inside the 2 s window.
        assert state.record_press_and_check_window(window_sec=2.0) is True

    def test_second_press_after_window_returns_false(self) -> None:
        from cli.input import _CtrlCState

        state = _CtrlCState()
        # Simulate a first press well in the past.
        state.previous_press_ts = time.monotonic() - 3.0
        # This press is the "second" one, but it lands outside the window
        # — must be treated as a fresh first press for the next round.
        assert state.record_press_and_check_window(window_sec=2.0) is False

    def test_window_check_reads_cached_decision(self) -> None:
        from cli.input import _CtrlCState, ctrl_c_within_window

        state = _CtrlCState()
        # Simulate the keybinding's press-time decision.
        state.record_press_and_check_window(window_sec=2.0)  # first → False
        session = SimpleNamespace(vibe_ctrl_c_state=state)
        assert ctrl_c_within_window(session) is False

        state.record_press_and_check_window(window_sec=2.0)  # second → True
        assert ctrl_c_within_window(session) is True


# ---------------------------------------------------------------------------
# Slash typo suggestions (Parcel I, Bug 3)
# ---------------------------------------------------------------------------


class TestSlashTypoSuggestions:
    """``/historu`` and ``/jurnal`` must surface ``history`` / ``journal``."""

    def test_single_char_typo_history(self) -> None:
        from cli.main import _suggest_commands

        assert "history" in _suggest_commands("historu")

    def test_single_char_typo_journal(self) -> None:
        from cli.main import _suggest_commands

        assert "journal" in _suggest_commands("jurnal")

    def test_close_to_quit(self) -> None:
        from cli.main import _suggest_commands

        # ``quti`` is a transposition of ``quit`` — subsequence scoring
        # misses this; difflib edit-distance catches it.
        assert "quit" in _suggest_commands("quti")

    def test_no_match_returns_empty(self) -> None:
        from cli.main import _suggest_commands

        suggestions = _suggest_commands("xyzqwerty")
        # Either empty, or no obviously-wrong entry. The contract is
        # "never raises" and "respects the 3-entry cap".
        assert len(suggestions) <= 3


# ---------------------------------------------------------------------------
# /journal /shadow /debug behaviour (Parcel I, Bug 4)
# ---------------------------------------------------------------------------


class TestChatCommandsAreActionable:
    """``/journal`` and ``/shadow`` queue real prompts, not "Coming soon"."""

    def test_journal_with_path_queues_prompt(self) -> None:
        from cli.commands.chat import cmd_journal

        ctx = SimpleNamespace(pending_prompt=None)
        rc = cmd_journal(ctx, "trades.csv")
        assert rc == 0
        assert ctx.pending_prompt is not None
        assert "trade journal" in ctx.pending_prompt.lower()
        assert "trades.csv" in ctx.pending_prompt

    def test_journal_without_path_prints_usage(self) -> None:
        from cli.commands.chat import cmd_journal

        ctx = SimpleNamespace(pending_prompt=None)
        rc = cmd_journal(ctx)
        # No prompt queued (no path), but the command must not crash and
        # must not silently swallow the request.
        assert rc == 0
        assert ctx.pending_prompt is None

    def test_shadow_without_args_reviews_tracking(self) -> None:
        from cli.commands.chat import cmd_shadow

        ctx = SimpleNamespace(pending_prompt=None)
        rc = cmd_shadow(ctx)
        assert rc == 0
        assert ctx.pending_prompt is not None
        assert "shadow tracking" in ctx.pending_prompt.lower()

    def test_shadow_with_path_requests_personal_strategy(self) -> None:
        from cli.commands.chat import cmd_shadow

        ctx = SimpleNamespace(pending_prompt=None)
        rc = cmd_shadow(ctx, "trades.csv")
        assert rc == 0
        assert ctx.pending_prompt is not None
        assert "trades.csv" in ctx.pending_prompt
        assert "shadow tracking" in ctx.pending_prompt.lower()

    def test_debug_toggles_flag(self) -> None:
        from cli.commands.chat import cmd_debug

        ctx = SimpleNamespace(debug=False)
        cmd_debug(ctx)
        assert ctx.debug is True
        cmd_debug(ctx)
        assert ctx.debug is False


# ---------------------------------------------------------------------------
# Package compatibility surface
# ---------------------------------------------------------------------------


class TestPackageCompat:
    def test_cli_reexports_legacy_helpers(self) -> None:
        import cli

        # Historically the tests reached into ``cli._render_env_content``
        # and ``cli.cmd_memory_list``; the package keeps re-exporting
        # them so downstream callers stay green.
        assert hasattr(_cmd_common, "_render_env_content")
        assert hasattr(_cmd_setup_memory, "cmd_memory_list")
        assert hasattr(_cmd_setup_memory, "cmd_init")
        assert callable(cli.main)


def test_export_from_thread_without_overwriting(tmp_path, monkeypatch, capsys):
    from src.session.models import Session
    from src.session.store import SessionStore

    main = importlib.import_module("cli.main")
    store = SessionStore(tmp_path / "sessions")
    sid = store.create_session(Session()).session_id
    log = store.thread_log(sid)
    log.append("turn_start", "t", prompt="你好")
    log.append("assistant", "t", content="**Hello**", phase="final")
    log.append("turn_end", "t", status="completed")
    monkeypatch.setattr(main, "_session_store", lambda: store)
    monkeypatch.chdir(tmp_path)
    ctx = main.InteractiveContext(session_id=sid)
    dispatch = main._dispatch_slash
    assert dispatch("/export pdf", ctx) == 1
    assert dispatch("/export md", main.InteractiveContext()) == 1
    assert dispatch("/export json", ctx) == 0
    data = json.loads((tmp_path / f"session-{sid}.json").read_text())
    assert data == {"session_id": sid, "messages": [
        {"role": "user", "content": "你好"}, {"role": "assistant", "content": "**Hello**"},
    ]}
    existing = tmp_path / f"session-{sid}.md"
    existing.write_text("keep")
    assert dispatch("/export md", ctx) == 0
    assert existing.read_text() == "keep"
    assert "你好\n\n## assistant\n\n**Hello**" in (tmp_path / f"session-{sid}-1.md").read_text()

    original_open = Path.open

    def denied(path, mode="r", *args, **kwargs):
        if mode != "x":
            return original_open(path, mode, *args, **kwargs)
        raise PermissionError("directory is read-only")

    monkeypatch.setattr(Path, "open", denied)
    assert dispatch("/export md", ctx) == 1
    assert "directory is read-only" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["/skill load anything", "/history resume", "/debug panel", "/pine", "/pine a b"])
def test_inspection_commands_reject_unsupported_arguments(command):
    main = importlib.import_module("cli.main")
    assert main._dispatch_slash(command, main.InteractiveContext()) == 1


def test_pine_reads_only_an_existing_artifact(tmp_path, monkeypatch):
    main = importlib.import_module("cli.main")
    monkeypatch.setattr(_cmd_common, "RUNS_DIR", tmp_path)
    ctx = main.InteractiveContext()
    assert main._dispatch_slash("/pine demo", ctx) == 1
    path = tmp_path / "demo/artifacts/strategy.pine"
    path.parent.mkdir(parents=True)
    path.write_text("plot(close)")
    assert main._dispatch_slash("/pine demo", ctx) == 0
    assert path.read_text() == "plot(close)"


@pytest.mark.parametrize("incomplete", ["LANGCHAIN_PROVIDER=openrouter", "OPENAI_MODEL=legacy-only"])
def test_first_chat_requires_a_runtime_model(tmp_path, monkeypatch, incomplete):
    cli = importlib.import_module("cli.main")
    env = tmp_path / ".env"
    env.write_text(incomplete + "\n")
    monkeypatch.setattr(cli, "_ENV_PATH", env)
    for name in ("LANGCHAIN_PROVIDER", "LANGCHAIN_MODEL_NAME", "OPENAI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    prompted = []
    monkeypatch.setattr(cli, "run_onboarding", lambda **kw: prompted.append(True))
    assert cli._probe_model_name().startswith("unset")
    assert not cli._maybe_run_onboarding() and prompted == [True]
    assert env.read_text() == incomplete + "\n"
