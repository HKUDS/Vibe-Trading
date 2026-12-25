"""Regression tests for API, upload, parser, and event-feed defense-in-depth hardening (#2627)."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api_server
from backtest.loaders.rsshub_events import (
    FeedSpec,
    RSSHubEventProvider,
    validate_route_template,
)
from backtest.runner import BacktestConfigSchema
from src.api import security
from src.config.accessor import get_env_config, reset_env_config
from src.tools import doc_reader_tool, institutional_holdings_tool as iht, web_reader_tool
from src.tools.path_utils import FileRoots


# ---------------------------------------------------------------------------
# 1. /upload allowlist & trailing dot/space stripping
# ---------------------------------------------------------------------------


def test_upload_allowlist_accepts_safe_types_and_strips_trailing_dots_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_server, "UPLOADS_DIR", tmp_path)
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.delenv("VIBE_TRADING_API_KEY", raising=False)
    reset_env_config()
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))

    ok = client.post(
        "/upload",
        files={"file": ("report.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert ok.status_code == 200
    assert ok.json()["file_path"].endswith(".csv")

    # Trailing dots/spaces on a disallowed extension must still be rejected.
    for bad_name in ("evil.svg.", "evil.html ", "script.js. .", "   ..."):
        resp = client.post(
            "/upload",
            files={"file": (bad_name, b"<svg/>", "application/octet-stream")},
        )
        assert resp.status_code == 400, bad_name


# ---------------------------------------------------------------------------
# 2. RSSHubEventProvider route validation, .replace(), host pinning, no redirects
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_route",
    [
        "stock/news/{code}",
        "@evil.example/rss",
        "//evil.example/rss",
        "/\\evil.example/rss",
        "/https://evil.example/rss",
        "/feed with space",
        "/feed\r\nInjected: yes",
    ],
)
def test_rsshub_rejects_unsafe_route_templates(bad_route: str) -> None:
    with pytest.raises(ValueError):
        validate_route_template(bad_route)
    with pytest.raises(ValueError):
        FeedSpec("bad", bad_route, "sentiment")
    with pytest.raises(ValueError):
        BacktestConfigSchema(
            codes=["600519.SH"],
            start_date="2024-01-01",
            end_date="2024-02-01",
            event_feeds=[
                {"name": "bad", "route_template": bad_route, "event_type": "sentiment"}
            ],
        )


def test_rsshub_uses_literal_code_replacement_not_str_format() -> None:
    """Stray braces or format-spec attributes in route_template must not trigger str.format()."""
    seen_urls: list[str] = []

    class _Client:
        def get(self, url: str, timeout: float | None = None) -> SimpleNamespace:
            seen_urls.append(url)
            return SimpleNamespace(
                text='<?xml version="1.0"?><rss version="2.0"><channel></channel></rss>',
                raise_for_status=lambda: None,
            )

    spec = FeedSpec("news", "/stock/{other}/{code}/{code.__class__}", "sentiment")
    provider = RSSHubEventProvider("https://rsshub.local", feeds=[spec], client=_Client())
    frame = provider.query_events(["600519.SH"], as_of="2024-01-31")
    assert frame.empty
    assert seen_urls == [
        "https://rsshub.local/stock/{other}/600519.SH/{code.__class__}"
    ]


def test_rsshub_default_client_disables_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("NO_PROXY", "no_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(var, raising=False)
    client = RSSHubEventProvider._default_client()
    try:
        assert client.follow_redirects is False
    finally:
        client.close()


# ---------------------------------------------------------------------------
# 3. Bounded memory reads in doc_reader_tool, web_reader_tool, institutional_holdings_tool
# ---------------------------------------------------------------------------


def test_doc_reader_caps_oversized_text_and_archive_and_excel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_FILE_ROOTS", str(tmp_path))
    roots = FileRoots.from_config(get_env_config().api)

    # Plain-text cap
    big_txt = tmp_path / "big.txt"
    big_txt.write_text("a" * 2048, encoding="utf-8")
    monkeypatch.setattr(doc_reader_tool, "_MAX_TEXT_READ_BYTES", 1024)
    res_txt = json.loads(doc_reader_tool.read_document(str(big_txt), roots=roots))
    assert res_txt["status"] == "error"
    assert "exceeds maximum supported size" in res_txt["error"]

    # On-disk cap
    monkeypatch.setattr(doc_reader_tool, "_MAX_DOCUMENT_BYTES", 512)
    res_doc = json.loads(doc_reader_tool.read_document(str(big_txt), roots=roots))
    assert res_doc["status"] == "error"
    assert "exceeds maximum supported size" in res_doc["error"]

    # OOXML ZIP uncompressed cap
    monkeypatch.setattr(doc_reader_tool, "_MAX_DOCUMENT_BYTES", 50 * 1024 * 1024)
    monkeypatch.setattr(doc_reader_tool, "_MAX_ARCHIVE_UNCOMPRESSED_BYTES", 100)
    fake_xlsx = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(fake_xlsx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sheet1.xml", "x" * 10_000)
    res_zip = json.loads(doc_reader_tool.read_document(str(fake_xlsx), roots=roots))
    assert res_zip["status"] == "error"
    assert "uncompressed size exceeds limit" in res_zip["error"]

    # Excel row cap
    monkeypatch.setattr(doc_reader_tool, "_MAX_ARCHIVE_UNCOMPRESSED_BYTES", 100 * 1024 * 1024)
    monkeypatch.setattr(doc_reader_tool, "_MAX_EXCEL_ROWS", 5)
    book = tmp_path / "rows.xlsx"
    with pd.ExcelWriter(book) as writer:
        pd.DataFrame({"n": list(range(20))}).to_excel(writer, sheet_name="S1", index=False)
    res_xl = json.loads(doc_reader_tool.read_document(str(book), roots=roots))
    assert res_xl["status"] == "ok"
    assert res_xl["sheets"] == [{"name": "S1", "rows": 5, "cols": 1}]


def test_web_reader_streams_and_caps_response_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(web_reader_tool, "_MAX_RESPONSE_BYTES", 64)
    closed = {"flag": False}

    class _StreamingResp:
        status_code = 200

        def iter_content(self, chunk_size: int = 65536):
            for _ in range(10):
                yield b"A" * 32

        def close(self) -> None:
            closed["flag"] = True

    monkeypatch.setattr(
        web_reader_tool.requests,
        "get",
        lambda *args, **kwargs: _StreamingResp(),
    )
    out = json.loads(web_reader_tool.read_url("https://example.com/huge"))
    assert out["status"] == "ok"
    assert out["length"] == 64
    assert closed["flag"] is True


def test_institutional_holdings_ftd_zip_caps_uncompressed_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(iht, "_MAX_FTD_UNCOMPRESSED_BYTES", 256)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "cnsfails.txt",
            "SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY|DESCRIPTION|PRICE\n"
            + ("20260701|037833100|AAPL|10|APPLE INC|200\n" * 50),
        )
    with patch.object(
        iht, "_sec_get", return_value=SimpleNamespace(content=buf.getvalue())
    ):
        with pytest.raises(ValueError, match="uncompressed size"):
            iht._load_ftd_map("https://example.invalid/cnsfails.zip", {})


# ---------------------------------------------------------------------------
# 4. Redacted error responses in session_actions & live_routes
# ---------------------------------------------------------------------------


def test_live_runner_start_redacts_secrets_and_paths_in_error_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.delenv("VIBE_TRADING_API_KEY", raising=False)
    reset_env_config()
    secret_path = str(Path.home() / "private_broker.json")

    def _boom(_broker: str):
        raise RuntimeError(
            f"failed reading {secret_path} with Authorization: Bearer super-secret-token-12345"
        )

    monkeypatch.setattr(api_server, "_build_live_runner", _boom)
    monkeypatch.setattr(
        api_server,
        "_active_mandate_state",
        lambda _broker: SimpleNamespace(
            expired=False,
            limits=SimpleNamespace(allowed_symbols=["AAPL"]),
        ),
    )
    monkeypatch.setattr("src.live.halt.halt_flag_set", lambda **_kwargs: False)
    monkeypatch.setattr(
        "src.trading.service.broker_supports_live_runner",
        lambda broker: True,
    )
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    resp = client.post("/live/runner/start", json={"broker": "robinhood"})
    assert resp.status_code == 500
    detail = resp.json()["detail"]
    assert "super-secret-token-12345" not in detail
    assert str(Path.home()) not in detail


def test_generate_title_redacts_secrets_in_502_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.delenv("VIBE_TRADING_API_KEY", raising=False)
    reset_env_config()

    class _FakeStore:
        def get_session(self, sid: str):
            return SimpleNamespace(id=sid, title="hello", updated_at="")

    class _FakeSvc:
        store = _FakeStore()
        policy = None

        def get_session(self, sid: str):
            return self.store.get_session(sid)

        def get_messages(self, _sid: str, limit: int = 6):
            return [SimpleNamespace(role="user", content="hello")]

    monkeypatch.setattr(api_server, "_get_session_service", lambda: _FakeSvc())

    class _BrokenLLM:
        def __init__(self, **_kwargs):
            pass

        def chat(self, *_args, **_kwargs):
            raise RuntimeError(
                f"upstream error at {Path.home()}/cfg api_key=sk-secret-value-9999"
            )

        def close(self) -> None:
            pass

    monkeypatch.setattr("src.providers.chat.ChatLLM", _BrokenLLM)
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    resp = client.post("/sessions/abcdef012345/title/auto")
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert "sk-secret-value-9999" not in detail
    assert str(Path.home()) not in detail


# ---------------------------------------------------------------------------
# 5. Bounded _sse_tickets and api_server lifespan access-log redaction filter
# ---------------------------------------------------------------------------


def test_sse_tickets_store_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "_MAX_SSE_TICKETS", 4)
    with security._sse_tickets_lock:
        security._sse_tickets.clear()

    minted = [security._mint_sse_ticket() for _ in range(7)]
    with security._sse_tickets_lock:
        assert len(security._sse_tickets) == 4
        # Oldest 3 tickets were evicted; newest 4 remain valid.
        assert list(security._sse_tickets.keys()) == minted[-4:]


def test_api_server_lifespan_installs_access_log_redaction_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    access = logging.getLogger("uvicorn.access")
    existing = [
        f for f in access.filters if isinstance(f, security._AccessLogRedactionFilter)
    ]
    for f in existing:
        access.removeFilter(f)

    async def _noop_preflight() -> None:
        return None

    async def _noop_stop() -> None:
        return None

    monkeypatch.setattr(api_server, "_run_startup_preflight", _noop_preflight)
    monkeypatch.setattr(api_server, "_stop_scheduled_research_on_shutdown", _noop_stop)
    monkeypatch.setattr("src.scheduling.automation.stop", _noop_stop)
    monkeypatch.setattr("src.notifications.service.stop", _noop_stop)

    async def _enter_lifespan() -> None:
        async with api_server._lifespan(api_server.app):
            installed = [
                f
                for f in access.filters
                if isinstance(f, security._AccessLogRedactionFilter)
            ]
            assert len(installed) == 1

    try:
        asyncio.run(_enter_lifespan())
    finally:
        for f in list(access.filters):
            if isinstance(f, security._AccessLogRedactionFilter):
                access.removeFilter(f)
        for f in existing:
            access.addFilter(f)
