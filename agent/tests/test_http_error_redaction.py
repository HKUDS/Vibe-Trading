"""Regression tests: query-string credentials must not leak in HTTP errors.

Key-gated market-data loaders (Alpha Vantage, Finnhub, FMP, Tiingo) pass their
API key or token in the request query string through
:mod:`backtest.loaders._http`. When an upstream returns a non-2xx response,
``requests.Response.raise_for_status`` embeds the full prepared URL — secret
included — in ``requests.HTTPError``, which callers log and surface in errors.
"""

from __future__ import annotations

import json
import traceback
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from backtest.loaders import _http
from backtest.loaders.alphavantage_loader import DataLoader as AlphaVantageLoader
from backtest.loaders.finnhub_loader import DataLoader as FinnhubLoader
from backtest.loaders.fmp_loader import DataLoader as FmpLoader
from backtest.loaders.tiingo_loader import DataLoader as TiingoLoader
from src.tools.fred_macro_tool import FredMacroTool


def _make_error_response(
    url: str, status_code: int = 429, reason: str = "Too Many Requests"
) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response.reason = reason
    response.url = url
    response._content = b'{"error": "rate limit"}'
    return response


class TestThrottledHttpErrorRedaction:
    """throttled_get_json / throttled_post_json / throttled_browser_get_json redact URL secrets."""

    @pytest.mark.parametrize(
        "param_name,secret",
        [
            ("apikey", "AV_LIVE_SECRET_12345"),
            ("token", "FINNHUB_SECRET_TOKEN_999"),
            ("api_key", "abc+def/ghi=123"),
            ("api_key", "abc%2Bdef%2Fghi%3D123"),
            ("access_token", "DINGTALK_TOKEN_XYZ"),
            ("subscription-key", "AZURE_SUB_KEY_777"),
            ("API_KEY", "UPPERCASE_KEY_456"),
        ],
    )
    def test_throttled_get_json_redacts_credential_query_params(
        self, monkeypatch, param_name: str, secret: str
    ) -> None:
        url = f"https://api.example.com/v1/data?symbol=AAPL&{param_name}={secret}&limit=10"
        resp = _make_error_response(url, status_code=401, reason="Unauthorized")

        monkeypatch.setattr(_http, "throttled_get", lambda *a, **kw: resp)

        with pytest.raises(requests.HTTPError) as exc_info:
            _http.throttled_get_json(
                "https://api.example.com/v1/data",
                host_key="test-redact-get",
                min_interval=0,
                params={"symbol": "AAPL", param_name: secret, "limit": 10},
            )

        err = exc_info.value
        assert err.response is resp
        assert err.response.status_code == 401
        msg = str(err)
        assert secret not in msg
        assert "symbol=AAPL" in msg
        assert "limit=10" in msg
        assert f"{param_name}=[redacted]" in msg

        # Chained traceback must not retain the unredacted secret either.
        formatted = "".join(
            traceback.format_exception(type(err), err, err.__traceback__)
        )
        assert secret not in formatted
        assert err.__cause__ is None
        assert err.__context__ is None

    def test_throttled_post_json_redacts_query_credentials_and_userinfo(
        self, monkeypatch
    ) -> None:
        secret = "POST_SECRET_TOKEN_888"
        url = (
            f"https://svc_user:super_secret_pass@rpc.example.com/v1?token={secret}&x=1"
        )
        resp = _make_error_response(
            url, status_code=500, reason="Internal Server Error"
        )
        session = MagicMock()
        session.post.return_value = resp

        monkeypatch.setattr(_http, "_session_for", lambda bucket: session)

        with pytest.raises(requests.HTTPError) as exc_info:
            _http.throttled_post_json(
                "https://rpc.example.com/v1",
                host_key="test-redact-post",
                min_interval=0,
                json_body={"jsonrpc": "2.0"},
                params={"token": secret, "x": 1},
            )

        msg = str(exc_info.value)
        assert secret not in msg
        assert "svc_user" not in msg
        assert "super_secret_pass" not in msg
        assert "https://[redacted]@rpc.example.com/v1?token=[redacted]&x=1" in msg

    def test_throttled_browser_get_json_redacts_query_credentials(
        self, monkeypatch
    ) -> None:
        secret = "BROWSER_SECRET_KEY_555"
        url = f"https://api.example.com/v1/quote?symbol=MSFT&apikey={secret}"
        resp = _make_error_response(url, status_code=403, reason="Forbidden")

        class _FakeBrowserSession:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, *args, **kwargs):
                return resp

        fake_curl_requests = MagicMock()
        fake_curl_requests.Session.return_value = _FakeBrowserSession()
        fake_curl_cffi = MagicMock()
        fake_curl_cffi.requests = fake_curl_requests

        with patch.dict("sys.modules", {"curl_cffi": fake_curl_cffi}):
            with pytest.raises(requests.HTTPError) as exc_info:
                _http.throttled_browser_get_json(
                    "https://api.example.com/v1/quote",
                    host_key="test-redact-browser",
                    min_interval=0,
                    params={"symbol": "MSFT", "apikey": secret},
                )

        msg = str(exc_info.value)
        assert secret not in msg
        assert "symbol=MSFT" in msg
        assert "apikey=[redacted]" in msg

    def test_error_without_credentials_propagates_unchanged(self, monkeypatch) -> None:
        url = "https://api.example.com/v1/quote?symbol=AAPL"
        resp = _make_error_response(url, status_code=503, reason="Service Unavailable")
        monkeypatch.setattr(_http, "throttled_get", lambda *a, **kw: resp)

        with pytest.raises(requests.HTTPError) as exc_info:
            _http.throttled_get_json(
                "https://api.example.com/v1/quote",
                host_key="test-redact-plain",
                min_interval=0,
            )

        assert str(exc_info.value) == (
            "503 Server Error: Service Unavailable for url: "
            "https://api.example.com/v1/quote?symbol=AAPL"
        )


class TestKeyGatedLoadersDoNotLogSecrets:
    """End-to-end check across key-gated loaders that log HTTPError via _fetch_cached_batch."""

    @pytest.mark.parametrize(
        "env_var,loader_cls,secret",
        [
            ("ALPHAVANTAGE_API_KEY", AlphaVantageLoader, "AV_SECRET_KEY_111"),
            ("FINNHUB_API_KEY", FinnhubLoader, "FH_SECRET_KEY_222"),
            ("FMP_API_KEY", FmpLoader, "FMP_SECRET_KEY_333"),
            ("TIINGO_API_KEY", TiingoLoader, "TIINGO_SECRET_KEY_444"),
        ],
    )
    def test_loader_http_error_does_not_leak_api_key_to_logs(
        self, monkeypatch, caplog, env_var: str, loader_cls: type, secret: str
    ) -> None:
        monkeypatch.setenv(env_var, secret)
        monkeypatch.setenv("VIBE_TRADING_DATA_CACHE", "0")

        def fake_get(
            url: str, *, params: dict[str, Any] | None = None, **kwargs: Any
        ) -> requests.Response:
            req = requests.Request("GET", url, params=params).prepare()
            resp = requests.Response()
            resp.status_code = 429
            resp.reason = "Too Many Requests"
            resp.url = req.url or url
            resp.request = req
            resp._content = b"{}"
            return resp

        monkeypatch.setattr(_http, "throttled_get", fake_get)

        caplog.set_level("WARNING")
        out = loader_cls().fetch(["AAPL.US"], "2024-01-01", "2024-01-10")
        assert out == {}
        assert secret not in caplog.text
        assert "[redacted]" in caplog.text


class TestFredMacroToolEncodedKeyRedaction:
    """FRED error envelope must redact URL-encoded keys even if raised upstream of _http."""

    def test_url_encoded_api_key_is_redacted_in_error_envelope(
        self, monkeypatch
    ) -> None:
        raw_key = "fred+key/with=special&chars"
        encoded_key = "fred%2Bkey%2Fwith%3Dspecial%26chars"
        monkeypatch.setenv("FRED_API_KEY", raw_key)

        def boom(url: str, **kwargs: Any) -> Any:
            raise requests.HTTPError(
                f"500 Server Error for url: {url}?series_id=CPIAUCSL&api_key={encoded_key}&file_type=json"
            )

        monkeypatch.setattr("src.tools.fred_macro_tool.throttled_get_json", boom)
        out = json.loads(FredMacroTool().execute(series_id="CPIAUCSL"))
        assert out["ok"] is False
        assert raw_key not in out["error"]
        assert encoded_key not in out["error"]
        assert "api_key=[redacted]" in out["error"]
        assert "series_id=CPIAUCSL" in out["error"]


class TestRedactUrlCredentialsEdgeCases:
    """Unit tests for redact_url_credentials formatting and idempotency."""

    def test_preserves_fragments_empty_values_and_non_secret_emails(self) -> None:
        text = (
            "failed for https://api.example.com/v1?email=a@b.com&token=SECRET&empty=&apikey=K2#sec "
            "and 'https://other.example.com/x?symbol=MSFT'"
        )
        out = _http.redact_url_credentials(text)
        assert out == (
            "failed for https://api.example.com/v1?email=a@b.com&token=[redacted]&empty=&apikey=[redacted]#sec "
            "and 'https://other.example.com/x?symbol=MSFT'"
        )
        assert _http.redact_url_credentials(out) == out

    def test_redacts_multiple_urls_independently_on_one_line(self) -> None:
        text = "https://a.example/x?p=1,https://b.example/y?apikey=SECRET&symbol=AAPL"
        out = _http.redact_url_credentials(text)
        assert (
            out
            == "https://a.example/x?p=1,https://b.example/y?apikey=[redacted]&symbol=AAPL"
        )
        assert _http.redact_url_credentials(out) == out

    def test_leaves_plain_text_without_urls_unchanged(self) -> None:
        text = "connection reset by peer"
        assert _http.redact_url_credentials(text) == text
