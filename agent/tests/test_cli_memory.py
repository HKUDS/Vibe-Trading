"""Tests for the `vibe-trading memory` CLI subcommands."""

from __future__ import annotations

import cli.commands.common as _cmd_common
import cli.commands.parser as _cmd_parser
import cli.commands.setup_memory as _cmd_setup_memory

import sys
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from src.memory.store import MemoryStore


def _seed(tmp_path: Path) -> MemoryStore:
    store = MemoryStore(tmp_path)
    store.save("style", "Prefer concise replies.", "preference", description="reply style")
    store.save("no-leverage", "Never use leverage.", "rule", description="risk rule")
    store.save("runbook", "See runbook.md", "fact", description="ops runbook pointer")
    return store


def test_list_shows_notes_and_filters_by_kind(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _seed(tmp_path)
    assert _cmd_setup_memory.cmd_memory_list(memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "style" in out and "no-leverage" in out and "runbook" in out
    assert _cmd_setup_memory.cmd_memory_list("rule", memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "no-leverage" in out and "style" not in out
    assert _cmd_setup_memory.cmd_memory_list("view", memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    assert "No notes found kind=view" in capsys.readouterr().out


def test_list_escapes_rich_markup(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    MemoryStore(tmp_path).save("[bold]x[/bold]", "body", "context", description="[red]desc[/red]")
    assert _cmd_setup_memory.cmd_memory_list(memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "[bold]x[/bold]" in out and "[red]desc[/red]" in out


def test_show_note_thesis_and_profile(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _seed(tmp_path)
    assert _cmd_setup_memory.cmd_memory_show("rule_no-leverage", memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    assert "Never use leverage." in capsys.readouterr().out
    store.profile_path.write_text("- Cap 5% per name\n", encoding="utf-8")
    assert _cmd_setup_memory.cmd_memory_show("profile", memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    assert "Cap 5% per name" in capsys.readouterr().out
    (store.theses_dir / "AAPL.md").write_text("---\nsymbol: AAPL\nopened_at: 2026-01-02\n---\n\nthesis body\n", encoding="utf-8")
    assert _cmd_setup_memory.cmd_memory_show("aapl", memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    assert "thesis body" in capsys.readouterr().out
    assert _cmd_setup_memory.cmd_memory_show("missing", memory_dir=tmp_path) == _cmd_common.EXIT_USAGE_ERROR


def test_search_finds_notes_and_journal(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from src.memory import journal

    store = _seed(tmp_path)
    journal.append(store, "Checked the runbook drill", status="success")
    assert _cmd_setup_memory.cmd_memory_search("runbook", memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "runbook" in out and "Checked the runbook drill" in out
    assert _cmd_setup_memory.cmd_memory_search("zzzz", memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    assert "No matches" in capsys.readouterr().out


def test_forget_deletes_a_user_note_after_confirmation(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path)
    store.save("mine", "user text", "rule", source="user")
    with patch.object(_cmd_common.Confirm, "ask", return_value=False):
        assert _cmd_setup_memory.cmd_memory_forget("mine", memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    assert store.find("mine") is not None
    with patch.object(_cmd_common.Confirm, "ask", side_effect=EOFError):
        assert _cmd_setup_memory.cmd_memory_forget("mine", memory_dir=tmp_path) == _cmd_common.EXIT_USAGE_ERROR
    assert _cmd_setup_memory.cmd_memory_forget("mine", yes=True, memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    assert store.find("mine") is None
    assert _cmd_setup_memory.cmd_memory_forget("mine", yes=True, memory_dir=tmp_path) == _cmd_common.EXIT_USAGE_ERROR


def _editor(tmp_path: Path, append: str) -> str:
    script = tmp_path / "editor.py"
    script.write_text(f"import sys\nopen(sys.argv[1], 'a', encoding='utf-8').write({append!r})\n", encoding="utf-8")
    return f"{sys.executable} {script}"


def test_edit_makes_an_agent_note_the_users(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "memory"
    store = MemoryStore(root)
    store.save("view", "Bullish.", "view")
    monkeypatch.setenv("VISUAL", _editor(tmp_path, "\nMy own words.\n"))
    assert _cmd_setup_memory.cmd_memory_edit("view", memory_dir=root) == _cmd_common.EXIT_SUCCESS
    note = store.find("view")
    assert note.user_owned and "My own words." in note.body


def test_edit_without_change_keeps_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "memory"
    store = MemoryStore(root)
    store.save("view", "Bullish.", "view")
    monkeypatch.setenv("VISUAL", _editor(tmp_path, ""))
    assert _cmd_setup_memory.cmd_memory_edit("view", memory_dir=root) == _cmd_common.EXIT_SUCCESS
    assert not store.find("view").user_owned


def test_edit_profile_creates_user_md(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "memory"
    monkeypatch.setenv("VISUAL", _editor(tmp_path, "- Never short.\n"))
    assert _cmd_setup_memory.cmd_memory_edit("profile", memory_dir=root) == _cmd_common.EXIT_SUCCESS
    assert "Never short." in MemoryStore(root).profile()


def test_edit_failing_editor_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "memory"
    MemoryStore(root).save("view", "Bullish.", "view")
    monkeypatch.setenv("VISUAL", f"{sys.executable} -c 'raise SystemExit(3)'")
    assert _cmd_setup_memory.cmd_memory_edit("view", memory_dir=root) == _cmd_common.EXIT_RUN_FAILED
    assert not MemoryStore(root).find("view").user_owned
    assert _cmd_setup_memory.cmd_memory_edit("missing", memory_dir=root) == _cmd_common.EXIT_USAGE_ERROR


def test_theses_lists_due_reviews(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryStore(tmp_path)
    assert _cmd_setup_memory.cmd_memory_theses(memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    assert "No theses yet" in capsys.readouterr().out
    (store.theses_dir / "AAPL.md").write_text(
        "---\nsymbol: AAPL\nopened_at: 2026-01-02\nentry_price: 100\nentry_as_of: 2026-01-02\n"
        "status: open\nsource: agent\n---\n\n## Reason\n\nr\n\n## Invalidation\n\ni\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(_cmd_setup_memory, "utc_today", lambda: date(2026, 4, 10))
    assert _cmd_setup_memory.cmd_memory_theses(memory_dir=tmp_path) == _cmd_common.EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "AAPL" in out and "1M, 3M" in out


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["memory", "list", "--kind", "rule"], {"memory_command": "list", "memory_kind": "rule"}),
        (["memory", "show", "style"], {"memory_command": "show", "name": "style"}),
        (["memory", "search", "btc", "--limit", "3"], {"memory_command": "search", "query": "btc", "memory_limit": 3}),
        (["memory", "forget", "style", "-y"], {"memory_command": "forget", "name": "style", "yes": True}),
        (["memory", "edit", "profile"], {"memory_command": "edit", "name": "profile"}),
        (["memory", "theses"], {"memory_command": "theses"}),
        (["memory"], {"memory_command": None}),
    ],
)
def test_parser_wiring(argv: list[str], expected: dict) -> None:
    args = _cmd_parser.build_parser().parse_args(argv)
    assert args.command == "memory"
    for key, value in expected.items():
        assert getattr(args, key) == value


def test_parser_rejects_unknown_kind() -> None:
    with pytest.raises(SystemExit):
        _cmd_parser.build_parser().parse_args(["memory", "list", "--kind", "user"])
