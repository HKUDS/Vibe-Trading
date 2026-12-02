"""`vibe-trading sessions migrate` converts every readable session and reports the rest."""

from __future__ import annotations

import json

from cli.commands import common, sessions


def _legacy_session(root, session_id: str, messages: str) -> None:
    session_dir = root / session_id
    session_dir.mkdir(parents=True)
    (session_dir / "session.json").write_text(
        json.dumps({"session_id": session_id, "title": session_id, "status": "active",
                    "created_at": "2026-11-01T00:00:00Z", "updated_at": "2026-11-01T00:00:00Z"}),
        encoding="utf-8",
    )
    (session_dir / "messages.jsonl").write_text(messages, encoding="utf-8")


def test_one_malformed_session_does_not_stop_the_others(tmp_path, monkeypatch):
    root = tmp_path / "sessions"
    good = json.dumps({"role": "user", "content": "hello", "created_at": "2026-11-01T00:00:01Z"}) + "\n"
    _legacy_session(root, "a-broken", "{not json\n")
    _legacy_session(root, "b-good", good)
    monkeypatch.setattr(common, "SESSIONS_DIR", root)

    code = sessions.cmd_migrate_sessions()

    assert code == 1
    assert (root / "b-good" / "thread.jsonl").exists()
    assert not (root / "a-broken" / "thread.jsonl").exists()


def test_all_readable_sessions_exit_zero(tmp_path, monkeypatch):
    root = tmp_path / "sessions"
    good = json.dumps({"role": "user", "content": "hello", "created_at": "2026-11-01T00:00:01Z"}) + "\n"
    _legacy_session(root, "only", good)
    monkeypatch.setattr(common, "SESSIONS_DIR", root)

    assert sessions.cmd_migrate_sessions() == 0
    assert (root / "only" / "thread.jsonl").exists()
