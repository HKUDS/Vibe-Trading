"""Regression tests for SEC-35 (#2610) email poller preflight checks.

Verifies that ``EmailChannel._fetch_messages_once()`` inspects ``RFC822.SIZE``
and minimal headers (``From`` + ``Authentication-Results``) and enforces:
1. Maximum message size limit,
2. ``allow_from`` / self-address sender check, and
3. SPF/DKIM ``Authentication-Results`` checks
BEFORE ever issuing a full ``BODY.PEEK[]`` fetch, plus defense-in-depth checks
after ``BODY.PEEK[]`` if the IMAP server misreports metadata.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.channels import email as email_mod
from src.channels.bus.queue import MessageBus
from src.channels.email import EmailChannel
from src.channels.pairing import store as pairing_store


@pytest.fixture(autouse=True)
def _isolated_pairing_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pairing_store, "_store_path", lambda: tmp_path / "pairing.json")
    pairing_store._invalidate_cache()


class _FakeIMAPClient:
    """Recording fake IMAP4 client for two-phase fetch tests."""

    def __init__(self, messages: dict[bytes, dict[str, Any]]) -> None:
        self._messages = messages
        self.fetch_calls: list[tuple[bytes, str]] = []
        self.store_calls: list[tuple[bytes, str, str]] = []
        self.logged_out = False

    def search(self, charset: Any, *criteria: str) -> tuple[str, list[bytes]]:
        del charset, criteria
        return ("OK", [b" ".join(self._messages.keys())])

    def fetch(self, imap_id: bytes, query: str) -> tuple[str, list[Any]]:
        self.fetch_calls.append((imap_id, query))
        spec = self._messages[imap_id]
        if "HEADER.FIELDS" in query:
            if "preflight_response" in spec:
                return ("OK", spec["preflight_response"])
            uid = spec["uid"]
            size = spec["size"]
            headers = spec["headers"]
            meta = (
                f"{imap_id.decode()} (UID {uid} RFC822.SIZE {size} "
                f"BODY[HEADER.FIELDS (FROM AUTHENTICATION-RESULTS)] {{{len(headers)}}}"
            ).encode("ascii")
            return ("OK", [(meta, headers), b")"])

        if "BODY.PEEK[]" in query:
            body_uid = spec.get("body_uid", spec["uid"])
            raw = spec["raw"]
            meta = f"{imap_id.decode()} (UID {body_uid} BODY[] {{{len(raw)}}}".encode("ascii")
            return ("OK", [(meta, raw), b")"])

        raise AssertionError(f"Unexpected IMAP FETCH query: {query}")

    def store(self, imap_id: bytes, command: str, flags: str) -> tuple[str, list[bytes]]:
        self.store_calls.append((imap_id, command, flags))
        return ("OK", [b""])

    def logout(self) -> tuple[str, list[bytes]]:
        self.logged_out = True
        return ("BYE", [b""])


def _make_channel(**overrides: Any) -> EmailChannel:
    config: dict[str, Any] = {
        "enabled": True,
        "consent_granted": True,
        "imap_host": "imap.example.com",
        "imap_username": "bot@example.com",
        "imap_password": "secret",
        "smtp_host": "smtp.example.com",
        "smtp_username": "bot@example.com",
        "smtp_password": "secret",
        "from_address": "bot@example.com",
        "allow_from": ["owner@trusted.com"],
        "verify_spf": True,
        "verify_dkim": True,
        "trusted_authserv_id": "mx.ourprovider.com",
        "mark_seen": True,
    }
    config.update(overrides)
    return EmailChannel(config, MessageBus())


def _run_fetch(
    channel: EmailChannel,
    fake_client: _FakeIMAPClient,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[dict[str, Any]], set[str]]:
    monkeypatch.setattr(
        channel,
        "_open_imap_client",
        lambda mailbox, missing_mailbox_ok=False: fake_client,
    )
    return channel._fetch_new_messages()


def _valid_headers(sender: str = "owner@trusted.com") -> bytes:
    domain = sender.split("@", 1)[1]
    return (
        f"From: {sender}\r\n"
        f"Authentication-Results: mx.ourprovider.com; spf=pass smtp.mailfrom={sender}; "
        f"dkim=pass header.d={domain}\r\n"
        f"\r\n"
    ).encode("utf-8")


def _valid_raw(sender: str = "owner@trusted.com", body: str = "hello world") -> bytes:
    domain = sender.split("@", 1)[1]
    return (
        f"From: {sender}\r\n"
        f"To: bot@example.com\r\n"
        f"Subject: Trade update\r\n"
        f"Date: Mon, 21 Dec 2026 10:00:00 +0000\r\n"
        f"Message-ID: <msg-1@{domain}>\r\n"
        f"Authentication-Results: mx.ourprovider.com; spf=pass smtp.mailfrom={sender}; "
        f"dkim=pass header.d={domain}\r\n"
        f"Content-Type: text/plain; charset=utf-8\r\n"
        f"\r\n"
        f"{body}\r\n"
    ).encode("utf-8")


def test_oversized_email_rejected_before_body_peek(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(email_mod, "EMAIL_MAX_MESSAGE_BYTES", 1024)
    channel = _make_channel()
    fake = _FakeIMAPClient(
        {
            b"1": {
                "uid": "101",
                "size": 1025,
                "headers": _valid_headers(),
                "raw": b"x" * 2000,
            }
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert messages == []
    assert skipped == {"101"}
    assert len(fake.fetch_calls) == 1
    assert "RFC822.SIZE" in fake.fetch_calls[0][1]
    assert "BODY.PEEK[]" not in fake.fetch_calls[0][1]
    assert fake.store_calls == []


def test_disallowed_sender_rejected_before_body_peek(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = _make_channel()
    fake = _FakeIMAPClient(
        {
            b"1": {
                "uid": "102",
                "size": 512,
                "headers": _valid_headers("stranger@evil.com"),
                "raw": _valid_raw("stranger@evil.com"),
            }
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert messages == []
    assert skipped == {"102"}
    assert len(fake.fetch_calls) == 1
    assert "BODY.PEEK[]" not in fake.fetch_calls[0][1]
    assert fake.store_calls == [(b"1", "+FLAGS", "\\Seen")]


def test_self_sender_rejected_before_body_peek(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = _make_channel()
    fake = _FakeIMAPClient(
        {
            b"1": {
                "uid": "103",
                "size": 256,
                "headers": _valid_headers("bot@example.com"),
                "raw": _valid_raw("bot@example.com"),
            }
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert messages == []
    assert skipped == {"103"}
    assert len(fake.fetch_calls) == 1
    assert "BODY.PEEK[]" not in fake.fetch_calls[0][1]
    assert fake.store_calls == [(b"1", "+FLAGS", "\\Seen")]


def test_spoofed_spf_or_dkim_rejected_before_body_peek(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = _make_channel()
    bad_spf_headers = (
        b"From: owner@trusted.com\r\n"
        b"Authentication-Results: mx.ourprovider.com; spf=fail smtp.mailfrom=owner@trusted.com; "
        b"dkim=pass header.d=trusted.com\r\n\r\n"
    )
    bad_dkim_headers = (
        b"From: owner@trusted.com\r\n"
        b"Authentication-Results: mx.ourprovider.com; spf=pass smtp.mailfrom=owner@trusted.com; "
        b"dkim=fail header.d=trusted.com\r\n\r\n"
    )
    fake = _FakeIMAPClient(
        {
            b"1": {"uid": "104", "size": 500, "headers": bad_spf_headers, "raw": _valid_raw()},
            b"2": {"uid": "105", "size": 500, "headers": bad_dkim_headers, "raw": _valid_raw()},
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert messages == []
    assert skipped == {"104", "105"}
    assert all("BODY.PEEK[]" not in q for _, q in fake.fetch_calls)
    assert fake.store_calls == []


def test_oversized_preflight_headers_rejected_before_body_peek(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(email_mod, "EMAIL_MAX_HEADER_BYTES", 64)
    channel = _make_channel()
    fake = _FakeIMAPClient(
        {
            b"1": {
                "uid": "106",
                "size": 512,
                "headers": _valid_headers(),  # > 64 bytes
                "raw": _valid_raw(),
            }
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert messages == []
    assert skipped == {"106"}
    assert len(fake.fetch_calls) == 1
    assert "BODY.PEEK[]" not in fake.fetch_calls[0][1]


def test_trailing_imap_metadata_order_is_parsed_correctly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RFC 3501 allows UID and RFC822.SIZE to appear after the header literal."""
    monkeypatch.setattr(email_mod, "EMAIL_MAX_MESSAGE_BYTES", 1024)
    channel = _make_channel()
    headers = _valid_headers()
    fake = _FakeIMAPClient(
        {
            b"1": {
                "uid": "107",
                "size": 9999,
                "headers": headers,
                "raw": _valid_raw(),
                "preflight_response": [
                    (
                        f"1 (BODY[HEADER.FIELDS (FROM AUTHENTICATION-RESULTS)] {{{len(headers)}}}".encode("ascii"),
                        headers,
                    ),
                    b" RFC822.SIZE 9999 UID 107)",
                ],
            }
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert messages == []
    assert skipped == {"107"}
    assert len(fake.fetch_calls) == 1
    assert "BODY.PEEK[]" not in fake.fetch_calls[0][1]


def test_misreported_rfc822_size_is_caught_after_body_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defense in depth: if server lies about RFC822.SIZE, reject huge BODY.PEEK[] before MIME parse."""
    monkeypatch.setattr(email_mod, "EMAIL_MAX_MESSAGE_BYTES", 500)
    channel = _make_channel()
    fake = _FakeIMAPClient(
        {
            b"1": {
                "uid": "108",
                "size": 200,  # Under-reported by server
                "headers": _valid_headers(),
                "raw": _valid_raw(body="A" * 1000),  # Actual raw > 500 bytes
            }
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert messages == []
    assert skipped == {"108"}
    assert len(fake.fetch_calls) == 2
    assert fake.store_calls == []


def test_uid_mismatch_between_preflight_and_body_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = _make_channel()
    fake = _FakeIMAPClient(
        {
            b"1": {
                "uid": "109",
                "body_uid": "999",
                "size": 300,
                "headers": _valid_headers(),
                "raw": _valid_raw(),
            }
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert messages == []
    assert skipped == set()
    assert fake.store_calls == []


def test_authorized_and_authenticated_email_fetches_body_and_delivers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = _make_channel()
    raw = _valid_raw(body="Buy 10 shares of AAPL")
    fake = _FakeIMAPClient(
        {
            b"1": {
                "uid": "110",
                "size": len(raw),
                "headers": _valid_headers(),
                "raw": raw,
            }
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert skipped == set()
    assert len(messages) == 1
    assert messages[0]["sender"] == "owner@trusted.com"
    assert messages[0]["subject"] == "Trade update"
    assert "Buy 10 shares of AAPL" in messages[0]["content"]
    assert messages[0]["metadata"]["uid"] == "110"
    assert len(fake.fetch_calls) == 2
    assert "RFC822.SIZE" in fake.fetch_calls[0][1]
    assert "BODY.PEEK[]" in fake.fetch_calls[1][1]
    assert fake.store_calls == [(b"1", "+FLAGS", "\\Seen")]


def test_disallowed_sender_with_failed_spf_preserves_original_unseen_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preserves main's check order: SPF/DKIM fails before allow_from so \\Seen is not set."""
    channel = _make_channel()
    bad_spf_stranger_headers = (
        b"From: stranger@evil.com\r\n"
        b"Authentication-Results: mx.ourprovider.com; spf=fail smtp.mailfrom=stranger@evil.com; "
        b"dkim=pass header.d=evil.com\r\n\r\n"
    )
    fake = _FakeIMAPClient(
        {
            b"1": {
                "uid": "111",
                "size": 512,
                "headers": bad_spf_stranger_headers,
                "raw": _valid_raw("stranger@evil.com"),
            }
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert messages == []
    assert skipped == {"111"}
    assert len(fake.fetch_calls) == 1
    assert "BODY.PEEK[]" not in fake.fetch_calls[0][1]
    assert fake.store_calls == []


def test_full_message_from_or_auth_mismatch_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defense in depth: reject if full BODY.PEEK[] disagrees with preflight headers."""
    channel = _make_channel()
    tampered_auth_raw = (
        b"From: owner@trusted.com\r\n"
        b"To: bot@example.com\r\n"
        b"Subject: Tampered\r\n"
        b"Authentication-Results: mx.ourprovider.com; spf=fail smtp.mailfrom=owner@trusted.com; "
        b"dkim=pass header.d=trusted.com\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"body\r\n"
    )
    fake = _FakeIMAPClient(
        {
            b"1": {
                "uid": "112",
                "size": 300,
                "headers": _valid_headers("owner@trusted.com"),
                "raw": _valid_raw("spoofed@evil.com"),
            },
            b"2": {
                "uid": "113",
                "size": 300,
                "headers": _valid_headers("owner@trusted.com"),
                "raw": tampered_auth_raw,
            },
        }
    )

    messages, skipped = _run_fetch(channel, fake, monkeypatch)

    assert messages == []
    assert skipped == {"113"}
    assert fake.store_calls == []
