"""Notification history pages through the CLI and the authenticated API route."""

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from cli.commands import channels
from cli.commands.parser import build_parser
from src.api.notification_routes import register
from src.notifications.contracts import record
from src.scheduling.inbox import _db


@pytest.mark.parametrize("local", [False, True])
def test_history_pages_keep_all_events_with_the_same_timestamp(tmp_path, monkeypatch, capsys, local):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    with _db(True) as db:
        ids = {record(db, "inbox", str(i), "1", "completed", at=10) for i in range(60)}
    app = FastAPI()
    register(app, lambda: None)
    client = TestClient(app)

    def request(method, path):
        assert not local and method == "GET"
        response = client.get(path)
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(channels, "_channels_api_call", request)
    parser = build_parser()

    def page(*flags):
        args = parser.parse_args(["channels", "notifications", *(["--local"] if local else []), *flags])
        assert channels._dispatch_channels(args) == 0
        return json.loads(capsys.readouterr().out)

    first = page()
    last = page("--offset", "30")
    assert first["has_more"] and not last["has_more"]
    assert len(first["items"]) == len(last["items"]) == 30
    assert [row["id"] for row in first["items"] + last["items"]] == sorted(ids)
    assert page("--offset", "60")["items"] == []
    assert page()["items"] == first["items"]


@pytest.mark.parametrize("flags", [["--offset", "-1"], ["--offset", "30", "--retry", "send1"]])
def test_invalid_notification_offset_never_sends_a_request(monkeypatch, flags):
    monkeypatch.setattr(channels, "_channels_api_call", lambda *_a, **_kw: pytest.fail("unexpected request"))
    args = build_parser().parse_args(["channels", "notifications", *flags])
    assert channels._dispatch_channels(args) == channels.common.EXIT_USAGE_ERROR
