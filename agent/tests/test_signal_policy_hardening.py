"""Signal: group wildcard must not open the sender gate, policies are strict,
attachment ids cannot escape the attachments dir."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from src.channels.signal import SignalChannel, SignalConfig


def test_group_wildcard_does_not_authorize_senders() -> None:
    config = SignalConfig(enabled=True, phone_number="+10000000000")
    config.dm.allow_from = ["+19990000000"]
    config.group.allow_from = ["*"]
    channel = SignalChannel(config, bus=None)
    assert channel.is_allowed("+19990000000")
    assert not channel.is_allowed("+15550001111")


def test_group_message_still_admitted_for_allowed_group() -> None:
    config = SignalConfig(enabled=True, phone_number="+10000000000")
    config.group.enabled = True
    config.group.allow_from = ["g1"]
    config.group.require_mention = False
    channel = SignalChannel(config, bus=None)
    allowed, _ = channel._check_inbound_policy(
        sender_id="+15550001111", sender_number="+15550001111", group_id="g1",
        is_group_message=True, message_text="hi", mentions=[], sender_name=None, timestamp=1,
    )
    assert allowed


@pytest.mark.parametrize("scope", ["dm", "group"])
def test_unknown_policy_rejected(scope: str) -> None:
    with pytest.raises(ValidationError):
        SignalConfig(**{scope: {"policy": "allow_list"}})


def test_attachment_id_cannot_escape_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path), raising=False)
    att = tmp_path / "att"
    att.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"SECRET")
    channel = SignalChannel(
        SignalConfig(enabled=True, phone_number="+1", attachments_dir=str(att)), bus=None
    )
    for aid in ("../secret.txt", str(secret)):
        content, media = channel._assemble_inbound_content(
            sender_name="A", sender_number="+1555", message_text="x",
            attachments=[{"id": aid, "filename": "f.txt", "contentType": "text/plain"}],
            mentions=[], is_group_message=False, chat_id="+1555",
        )
        assert media == []
