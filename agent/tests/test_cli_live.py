"""Tests for the connector-first live CLI surface + REPL intercepts (P6).

Covers SPEC.md §9 Decision 1 (CLI surface table) and Consent §2/§4:

* The ``connector`` subcommand group dispatches each verb to the right handler.
* Connector live commands trip/clear the kill switch on disk.
* Live status/mandate helpers are read-only and reflect disk state.
* Connector revoke deletes the token cache + mandate.
* The REPL intercepts a bare numeric pick as a COMMIT — it calls the commit
  endpoint directly and NEVER routes the pick to the agent/model.
* The REPL intercepts a bare "停"/"stop"/"/halt" turn — it trips the kill
  switch without entering the agent loop.
"""

from __future__ import annotations
import cli.commands.live as _cmd_live


import cli.commands.common as _cmd_common
import cli.commands.execution as _cmd_execution

from types import SimpleNamespace
import json
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

import pytest

import importlib

import src.live.paths as live_paths

# ``cli/__init__.py`` re-exports the ``main`` *function* as ``cli.main``, which
# shadows the submodule for attribute access. Import the module object directly
# so ``patch.object(main, ...)`` targets the real ``cli/main.py`` namespace.
main = importlib.import_module("cli.main")
InteractiveContext = main.InteractiveContext
_commit_mandate = main._commit_mandate
_handle_proposal_reply = main._handle_proposal_reply
_is_halt_turn = main._is_halt_turn
_is_numeric_pick = main._is_numeric_pick


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def live_root(tmp_path: Path):
    """Redirect the live-channel runtime root to a tmp dir for the test.

    ``src.live.paths.live_root`` and ``broker_dir`` both resolve through
    ``get_runtime_root`` at call time, so patching it isolates halt + mandate
    state for halt.py / store.py without touching the real ~/.vibe-trading.
    """
    with patch.object(live_paths, "get_runtime_root", return_value=tmp_path):
        yield tmp_path


def _write_mandate(root: Path, broker: str = "robinhood", *, schema_version: int = 1) -> Path:
    """Write a structurally valid mandate.json under the patched root."""
    broker_dir = root / "live" / broker
    broker_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": schema_version,
        "hard_caps": {
            "account_funding_usd": 5000.0,
            "max_order_notional_usd": 750.0,
            "max_total_exposure_usd": 5000.0,
            "max_leverage": 1.0,
            "allowed_instruments": ["equity"],
            "max_trades_per_day": 5,
        },
        "universe": {
            "asset_classes": ["us_equity"],
            "min_market_cap_usd": None,
            "min_avg_daily_volume_usd": None,
            "allowed_symbols": ["AAPL"],
            "exclude_symbols": [],
        },
        "consent": {
            "created_at": "2026-05-29T00:00:00+00:00",
            "consent_token_sha256": "deadbeef",
            "broker": broker,
            "account_ref": "acct_123",
            "expires_at": "2099-01-01T00:00:00+00:00",
        },
    }
    path = broker_dir / "mandate.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Subcommand dispatch
# ---------------------------------------------------------------------------


class TestConnectorLiveDispatch:
    def test_runner_settings_json_reaches_authenticated_api(self, tmp_path):
        from cli.commands.connectors import cmd_connector_runner_settings

        source = tmp_path / "settings.json"
        source.write_text('{"daily_at":"10:00","max_daily_turns":1}')
        with patch('cli.commands.live._live_api_call', return_value={"settings": {}}) as api:
            assert cmd_connector_runner_settings("robinhood-live-mcp", str(source)) == 0
        args, kwargs = api.call_args
        assert args == ("PUT", "/live/runner/settings?broker=robinhood")
        assert kwargs["body"]["daily_at"] == "10:00"
        assert kwargs["body"]["max_daily_turns"] == 1

    @pytest.mark.parametrize("command", ["cmd_live_start"])
    def test_no_start_if_spending_preview_fails(self, command):
        pass

        with patch('cli.commands.live._live_api_call', return_value={"status": "error"}) as api:
            assert getattr(_cmd_live, command)("robinhood") == _cmd_common.EXIT_RUN_FAILED
        api.assert_called_once_with("GET", "/live/runner/settings?broker=robinhood")

    def _dispatch(self, argv: list[str]) -> int:
        from cli.commands.parser import build_parser as _build_parser
        from cli.commands.connectors import _dispatch_connector

        args = _build_parser().parse_args(argv)
        return _dispatch_connector(args)

    def test_authorize_routes_to_handler(self) -> None:
        with patch('cli.commands.connectors._dispatch_live_connector', return_value=0) as m:
            assert self._dispatch(["connector", "authorize", "robinhood-live-mcp"]) == 0
        m.assert_called_once_with("robinhood-live-mcp", "authorize")


    def test_status_routes_with_broker(self) -> None:
        with patch('cli.commands.connectors.cmd_connector_status', return_value=0) as m:
            self._dispatch(["connector", "status", "robinhood-live-mcp"])
        m.assert_called_once_with("robinhood-live-mcp")

    def test_status_routes_default_profile_none(self) -> None:
        with patch('cli.commands.connectors.cmd_connector_status', return_value=0) as m:
            self._dispatch(["connector", "status"])
        m.assert_called_once_with(None)

    def test_halt_routes(self) -> None:
        with patch('cli.commands.connectors._dispatch_live_connector', return_value=0) as m:
            self._dispatch(["connector", "halt"])
        m.assert_called_once_with(None, "halt")


    def test_resume_routes(self) -> None:
        with patch('cli.commands.connectors._dispatch_live_connector', return_value=0) as m:
            self._dispatch(["connector", "resume", "robinhood-live-mcp"])
        m.assert_called_once_with("robinhood-live-mcp", "resume")


    def test_revoke_routes(self) -> None:
        with patch('cli.commands.connectors._dispatch_live_connector', return_value=0) as m:
            self._dispatch(["connector", "revoke", "robinhood-live-mcp"])
        m.assert_called_once_with("robinhood-live-mcp", "revoke")


    def test_no_subcommand_is_usage_error(self) -> None:
        from cli.commands.common import EXIT_USAGE_ERROR

        assert self._dispatch(["connector"]) == EXIT_USAGE_ERROR

    def test_no_connector_commit_verb_exists(self) -> None:
        """SPEC: the CLI connector group must not be able to create/widen a mandate."""
        from cli.commands.parser import build_parser as _build_parser

        parser = _build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args(["connector", "commit", "robinhood-live-mcp"])


# ---------------------------------------------------------------------------
# halt / resume on disk
# ---------------------------------------------------------------------------


class TestLiveHaltResume:
    def test_halt_trips_global_sentinel(self, live_root: Path) -> None:
        from cli.commands.live import cmd_live_halt
        from src.live.halt import halt_flag_set

        assert cmd_live_halt(None) == 0
        assert (live_root / "live" / "HALT").exists()
        assert halt_flag_set("robinhood") is True

    def test_halt_broker_scoped(self, live_root: Path) -> None:
        from cli.commands.live import cmd_live_halt
        from src.live.halt import halt_flag_set

        cmd_live_halt("robinhood")
        assert (live_root / "live" / "robinhood" / "HALT").exists()
        assert not (live_root / "live" / "HALT").exists()
        assert halt_flag_set("robinhood") is True

    def test_resume_clears_halt(self, live_root: Path) -> None:
        from cli.commands.live import cmd_live_halt
        from cli.commands.live import cmd_live_resume
        from src.live.halt import halt_flag_set

        cmd_live_halt(None)
        assert cmd_live_resume(None) == 0
        assert halt_flag_set("robinhood") is False

    def test_resume_when_not_halted_is_success(self, live_root: Path) -> None:
        from cli.commands.live import cmd_live_resume

        assert cmd_live_resume(None) == 0


class TestConnectorHaltResume:
    def test_halt_without_profile_rejects_default_paper_profile(
        self, live_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from cli.commands.common import EXIT_USAGE_ERROR
        from cli.commands.connectors import _dispatch_live_connector
        from src.trading import profiles

        monkeypatch.setattr(profiles, "get_runtime_root", lambda: live_root)

        assert _dispatch_live_connector(None, "halt") == EXIT_USAGE_ERROR
        assert not (live_root / "live" / "HALT").exists()


    def test_halt_without_profile_uses_selected_connector(
        self, live_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from cli.commands.connectors import _dispatch_live_connector
        from src.live.halt import halt_flag_set
        from src.trading import profiles

        monkeypatch.setattr(profiles, "get_runtime_root", lambda: live_root)
        profiles.save_selected_profile_id("robinhood-live-mcp")

        assert _dispatch_live_connector(None, "halt") == 0
        assert (live_root / "live" / "robinhood" / "HALT").exists()
        assert not (live_root / "live" / "HALT").exists()
        assert halt_flag_set("robinhood") is True

        out = capsys.readouterr().out
        assert "vibe-trading connector resume" in out
        assert "vibe-trading live" not in out


    def test_resume_without_profile_uses_selected_connector(
        self, live_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from cli.commands.connectors import _dispatch_live_connector
        from src.live.halt import halt_flag_set
        from src.trading import profiles

        monkeypatch.setattr(profiles, "get_runtime_root", lambda: live_root)
        profiles.save_selected_profile_id("robinhood-live-mcp")

        _dispatch_live_connector(None, "halt")
        assert _dispatch_live_connector(None, "resume") == 0
        assert halt_flag_set("robinhood") is False


    def test_halt_with_explicit_non_live_profile_fails(self, live_root: Path) -> None:
        from cli.commands.common import EXIT_USAGE_ERROR
        from cli.commands.connectors import _dispatch_live_connector

        assert _dispatch_live_connector("ibkr-paper-local", "halt") == EXIT_USAGE_ERROR
        assert not (live_root / "live" / "HALT").exists()



# ---------------------------------------------------------------------------
# status / mandate (read-only)
# ---------------------------------------------------------------------------


class TestLiveStatusMandate:
    def test_status_no_mandate(self, live_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        from cli.commands.live import cmd_live_status

        assert cmd_live_status("robinhood") == 0
        out = capsys.readouterr().out
        assert "none on file" in out

    def test_status_shows_active_mandate_and_countdown(
        self, live_root: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from cli.commands.live import cmd_live_status

        _write_mandate(live_root)
        cmd_live_status("robinhood")
        out = capsys.readouterr().out
        assert "active" in out
        assert "750" in out  # max order notional
        assert "2099" in out  # expires_at countdown anchor

    def test_status_reflects_halt(self, live_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        from cli.commands.live import cmd_live_halt
        from cli.commands.live import cmd_live_status

        cmd_live_halt(None)
        cmd_live_status("robinhood")
        assert "HALTED" in capsys.readouterr().out

    def test_status_flags_unknown_schema_version(
        self, live_root: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from cli.commands.live import cmd_live_status

        _write_mandate(live_root, schema_version=999)
        cmd_live_status("robinhood")
        assert "unknown schema" in capsys.readouterr().out

# ---------------------------------------------------------------------------
# revoke
# ---------------------------------------------------------------------------


class TestLiveRevoke:
    def test_revoke_deletes_token_and_mandate(self, live_root: Path) -> None:
        from cli.commands.live import cmd_live_revoke

        broker_dir = live_root / "live" / "robinhood"
        oauth_dir = broker_dir / "oauth"
        oauth_dir.mkdir(parents=True)
        (oauth_dir / "token.json").write_text("{}", encoding="utf-8")
        mandate_path = _write_mandate(live_root)

        # No agent config on disk → _live_server_config returns None → falls back
        # to the canonical broker oauth/ subtree.
        with patch('cli.commands.live._live_server_config', return_value=None):
            assert cmd_live_revoke("robinhood") == 0

        assert not oauth_dir.exists()
        assert not mandate_path.exists()

    def test_revoke_nothing_to_remove(self, live_root: Path) -> None:
        from cli.commands.live import cmd_live_revoke

        with patch('cli.commands.live._live_server_config', return_value=None):
            assert cmd_live_revoke("robinhood") == 0


# ---------------------------------------------------------------------------
# authorize (browser OAuth bootstrap)
# ---------------------------------------------------------------------------


class TestLiveAuthorize:
    def test_authorize_no_config_is_usage_error(self) -> None:
        from cli.commands.common import EXIT_USAGE_ERROR
        from cli.commands.live import cmd_live_authorize

        with patch('cli.commands.live._live_server_config', return_value=None):
            assert cmd_live_authorize("robinhood") == EXIT_USAGE_ERROR

    def test_authorize_triggers_oauth_handshake(self) -> None:
        """The only on-switch: building wrappers forces the connection/OAuth flow."""
        from cli.commands.live import cmd_live_authorize

        from src.config.schema import MCPServerConfig

        fake_cfg = MCPServerConfig(type="sse", url="https://example.invalid", auth={"type": "oauth"})
        with patch('cli.commands.live._live_server_config', return_value=fake_cfg), patch(
            "src.tools.mcp.build_mcp_tool_wrappers", return_value=[1, 2]
        ) as build:
            assert cmd_live_authorize("robinhood") == 0
        build.assert_called_once()
        assert build.call_args.args[0] == "robinhood"

    def test_authorize_widens_tool_timeout_to_deadline(self) -> None:
        """list_tools is bounded by tool_timeout, so authorize must widen it too.

        Regression for #259: the OAuth flow is driven by the list_tools
        handshake (per-call tool_timeout, default 30 s), not init_timeout. Both
        must reach the 300 s authorize deadline.
        """
        from cli.commands.live import cmd_live_authorize
        from src.config.schema import MCPServerConfig

        cfg = MCPServerConfig.model_validate(
            {
                "type": "streamableHttp",
                "url": "https://agent.robinhood.com/mcp/trading",
                "auth": {"type": "oauth", "scopes": ["trading.read"]},
                "enabledTools": ["get_portfolio"],
            }
        )
        with patch('cli.commands.live._live_server_config', return_value=cfg), patch(
            "src.tools.mcp.build_mcp_tool_wrappers", return_value=[1]
        ) as build:
            assert cmd_live_authorize("robinhood") == 0

        passed_cfg = build.call_args.args[1]
        assert cfg.tool_timeout == 30  # original unchanged
        assert passed_cfg.init_timeout == 300
        assert passed_cfg.tool_timeout == 300
        # Single attempt: no retry that would orphan the OAuth callback.
        assert build.call_args.kwargs["max_list_tools_attempts"] == 1

    def test_authorize_preserves_larger_configured_tool_timeout(self) -> None:
        """Raise-only: an already-larger configured timeout is not lowered."""
        from cli.commands.live import cmd_live_authorize
        from src.config.schema import MCPServerConfig

        cfg = MCPServerConfig.model_validate(
            {
                "type": "streamableHttp",
                "url": "https://agent.robinhood.com/mcp/trading",
                "auth": {"type": "oauth", "scopes": ["trading.read"]},
                "enabledTools": ["get_portfolio"],
                "toolTimeout": 600,
                "initTimeout": 600,
            }
        )
        with patch('cli.commands.live._live_server_config', return_value=cfg), patch(
            "src.tools.mcp.build_mcp_tool_wrappers", return_value=[1]
        ) as build:
            assert cmd_live_authorize("robinhood") == 0

        passed_cfg = build.call_args.args[1]
        assert passed_cfg.tool_timeout == 600
        assert passed_cfg.init_timeout == 600

    def test_authorize_honors_timeout_env_override(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """VIBE_LIVE_AUTHORIZE_TIMEOUT_SECONDS overrides the 300 s default."""
        from cli.commands.live import cmd_live_authorize
        from src.config.schema import MCPServerConfig

        monkeypatch.setenv("VIBE_LIVE_AUTHORIZE_TIMEOUT_SECONDS", "900")
        cfg = MCPServerConfig.model_validate(
            {
                "type": "streamableHttp",
                "url": "https://agent.robinhood.com/mcp/trading",
                "auth": {"type": "oauth", "scopes": ["trading.read"]},
                "enabledTools": ["get_portfolio"],
            }
        )
        with patch('cli.commands.live._live_server_config', return_value=cfg), patch(
            "src.tools.mcp.build_mcp_tool_wrappers", return_value=[1]
        ) as build:
            assert cmd_live_authorize("robinhood") == 0

        passed_cfg = build.call_args.args[1]
        assert passed_cfg.tool_timeout == 900
        assert passed_cfg.init_timeout == 900

    @pytest.mark.parametrize("raw", ["", "abc", "0", "-5"])
    def test_authorize_timeout_env_invalid_falls_back_to_default(
        self, raw: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Empty / non-numeric / non-positive env values fall back to 300 s."""
        from src.config.schema import MCPServerConfig
        from src.tools.mcp import authorization_config

        monkeypatch.setenv("VIBE_LIVE_AUTHORIZE_TIMEOUT_SECONDS", raw)
        server = MCPServerConfig(type="sse", url="https://example.invalid")
        config = authorization_config(server)
        assert config.init_timeout == config.tool_timeout == 300.0


# ---------------------------------------------------------------------------
# REPL intercept helpers
# ---------------------------------------------------------------------------


class TestHaltTurnDetection:
    @pytest.mark.parametrize("text", ["停", "停。", "stop", "STOP", "kill", "halt", " 停 "])
    def test_halt_words(self, text: str) -> None:
        assert _is_halt_turn(text) is True

    @pytest.mark.parametrize(
        "text",
        ["stop the AAPL position", "should I stop trading?", "buy NVDA", "停一下再分析这只票"],
    )
    def test_non_halt_turns(self, text: str) -> None:
        assert _is_halt_turn(text) is False


class TestNumericPick:
    @pytest.mark.parametrize("text,expected", [("1", 1), ("2", 2), (" 3 ", 3), ("2.", 2)])
    def test_bare_pick(self, text: str, expected: int) -> None:
        assert _is_numeric_pick(text) == expected

    @pytest.mark.parametrize("text", ["按 2 但每日笔数提到 10", "option 2", "0", "-1", "two"])
    def test_adjust_or_invalid_not_a_pick(self, text: str) -> None:
        assert _is_numeric_pick(text) is None


# ---------------------------------------------------------------------------
# COMMIT path: pick goes to the endpoint, NEVER the model
# ---------------------------------------------------------------------------


class _AccountListing:
    """Stands in for ``httpx.get`` on ``/live/accounts``."""

    def __init__(self, payload: Dict[str, Any]) -> None:
        self.payload = payload
        self.calls: list[Dict[str, Any]] = []

    def __call__(self, url: str, params: Dict[str, Any], headers: Dict[str, str], timeout: float):
        assert url.endswith("/live/accounts")
        self.calls.append(dict(params))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: self.payload)


def _proposal() -> Dict[str, Any]:
    return {
        "proposal_id": "mp_" + "3" * 32,
        "session_id": "sess_1",
        "intent_normalized": "aggressive tech, ~$5000",
        "account": {"broker": "robinhood", "account_ref": "acct-demo", "type": "cash"},
        "profiles": [
            {"ordinal": 1, "label": "稳健", "max_order_usd": 250, "daily_trade_cap": 2},
            {"ordinal": 2, "label": "均衡", "max_order_usd": 750, "daily_trade_cap": 5},
        ],
    }


class TestProposalPickIntercept:
    def test_numeric_pick_calls_commit_not_model(self) -> None:
        ctx = InteractiveContext()
        ctx.pending_proposal = _proposal()
        commit_result = {"status": "ok", "mandate_id": "mandate_42"}

        with patch.object(main, "_commit_mandate", return_value=commit_result) as commit:
            handled = _handle_proposal_reply("2", ctx)

        assert handled is True  # caller must NOT route to the agent/model
        commit.assert_called_once()
        # The commit binds the exact rendered proposal + the picked ordinal.
        called_proposal, called_ordinal = commit.call_args.args
        assert called_proposal["proposal_id"] == "mp_" + "3" * 32
        assert called_ordinal == 2
        # Successful commit clears the pending proposal.
        assert ctx.pending_proposal is None

    def test_adjust_reply_is_not_intercepted(self) -> None:
        ctx = InteractiveContext()
        ctx.pending_proposal = _proposal()

        with patch.object(main, "_commit_mandate") as commit:
            handled = _handle_proposal_reply("按 2 但每日笔数提到 10", ctx)

        assert handled is False  # caller routes to the agent for a re-render
        commit.assert_not_called()
        # Proposal stays pending until a fresh one replaces it.
        assert ctx.pending_proposal is not None

    def test_out_of_range_pick_does_not_commit(self) -> None:
        ctx = InteractiveContext()
        ctx.pending_proposal = _proposal()

        with patch.object(main, "_commit_mandate") as commit:
            handled = _handle_proposal_reply("9", ctx)

        assert handled is True  # consumed (the model still never sees it)
        commit.assert_not_called()
        assert ctx.pending_proposal is not None  # not cleared on an invalid pick

    def test_commit_failure_keeps_proposal_open(self) -> None:
        ctx = InteractiveContext()
        ctx.pending_proposal = _proposal()

        with patch.object(main, "_commit_mandate", return_value={"status": "error", "error": "boom"}):
            handled = _handle_proposal_reply("1", ctx)

        assert handled is True
        assert ctx.pending_proposal is not None

    def test_commit_posts_to_endpoint_with_consent_ack(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """_commit_mandate POSTs to /mandate/commit — the surface, not the model."""
        captured: Dict[str, Any] = {}

        class _Resp:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> Dict[str, Any]:
                return {"status": "ok", "mandate_id": "m1"}

        def _fake_post(
            url: str,
            json: Dict[str, Any],  # noqa: A002
            headers: Dict[str, str],
            timeout: float,
        ) -> _Resp:
            captured["url"] = url
            captured["body"] = json
            captured["headers"] = headers
            return _Resp()

        monkeypatch.setenv("API_AUTH_KEY", "cli-secret")
        listing = _AccountListing({"account_selection_required": False, "accounts": []})
        with patch("httpx.post", _fake_post), patch("httpx.get", listing):
            result = _commit_mandate(_proposal(), 2)

        assert result["mandate_id"] == "m1"
        assert listing.calls == [{"broker": "robinhood"}]
        assert captured["url"].endswith("/mandate/commit")
        assert captured["body"]["selected_ordinal"] == 2
        assert captured["body"]["proposal_id"] == "mp_" + "3" * 32
        assert captured["body"]["broker"] == "robinhood"
        assert captured["body"]["account_ref"] == ""  # Never copy a proposal account into human consent.
        assert captured["body"]["consent_ack"] is True
        assert captured["headers"] == {"Authorization": "Bearer cli-secret"}

    def test_alpaca_account_refusal_explains_recovery_without_posting(self):
        import httpx

        proposal = _proposal()
        proposal["account"] = {"broker": "alpaca"}
        refusal = httpx.Response(409, request=httpx.Request("GET", "http://localhost/live/accounts"),
                                 json={"detail": {"code": "alpaca_account_unavailable", "message": "private"}})
        with patch("httpx.get", return_value=refusal), patch("httpx.post") as post:
            result = _commit_mandate(proposal, 1)
        assert "active USD" in result["error"] and "private" not in result["error"]
        post.assert_not_called()

    def test_commit_rejects_missing_broker_before_network_call(self) -> None:
        """The CLI validates the exact API request model before sending."""
        proposal = _proposal()
        proposal["account"] = {"type": "cash"}

        with patch("httpx.post") as post, patch("httpx.get") as get:
            result = _commit_mandate(proposal, 1)

        assert result["status"] == "error"
        assert "broker" in result["error"]
        post.assert_not_called()
        get.assert_not_called()

    def test_an_account_bound_broker_commits_the_account_the_user_picks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The account comes from the user's pick, never from the proposal."""
        rows = [
            {"account_ref": "5QR12345", "label": "Main ····2345", "is_default": True, "agentic_allowed": True, "deactivated": False},
        ]
        seen: Dict[str, Any] = {}
        posted: Dict[str, Any] = {}
        listing = _AccountListing({"account_selection_required": True, "accounts": rows})

        def _choose(accounts: list) -> str:
            seen["accounts"] = accounts
            return "5QR12345"

        def _fake_post(url, json, headers, timeout):  # noqa: A002, ANN001
            posted.update(json)
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"status": "ok", "mandate_id": "m2"})

        monkeypatch.delenv("API_AUTH_KEY", raising=False)
        with patch("httpx.post", _fake_post), patch("httpx.get", listing):
            result = _commit_mandate(_proposal(), 1, choose_account=_choose)

        assert result["mandate_id"] == "m2"
        assert seen["accounts"] == rows
        assert posted["account_ref"] == "5QR12345"  # not the proposal's "acct-demo"

    def test_sdk_choice_is_explicit_and_preserves_the_exact_id(self, monkeypatch):
        account = "9007199254740993"
        listing = _AccountListing({"account_selection_required": True, "accounts": [
            {"account_ref": "disabled", "deactivated": True, "sdk_binding_available": False},
            {"account_ref": account, "label": "futu · …0993", "deactivated": False,
             "agentic_allowed": False, "sdk_binding_available": True},
        ]})
        proposal = _proposal()
        proposal["account"]["broker"] = "futu"
        monkeypatch.setattr("builtins.input", lambda prompt="": "1")
        with patch("httpx.post") as post, patch("httpx.get", listing):
            _commit_mandate(proposal, 1)
        post.assert_called_once()
        assert post.call_args.kwargs["json"]["account_ref"] == account

    def test_no_chosen_account_commits_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        listing = _AccountListing({"account_selection_required": True, "accounts": []})
        with patch("httpx.post") as post, patch("httpx.get", listing):
            result = _commit_mandate(_proposal(), 1, choose_account=lambda accounts: "")

        assert result == {"status": "error", "error": "no account was chosen for this mandate"}
        post.assert_not_called()

    def test_the_default_chooser_offers_only_usable_accounts_and_preselects_nothing(self, monkeypatch) -> None:
        rows = [
            {"account_ref": "A1", "label": "Main", "is_default": True, "agentic_allowed": True, "deactivated": False},
            {"account_ref": "A2", "label": "IRA", "is_default": False, "agentic_allowed": False, "deactivated": False},
            {"account_ref": "A3", "label": "Old", "is_default": False, "agentic_allowed": True, "deactivated": True},
            {"account_ref": "A4", "label": "Joint", "is_default": False, "agentic_allowed": True, "deactivated": False},
        ]
        replies = iter(["", "2", "9"])
        monkeypatch.setattr("builtins.input", lambda prompt="": next(replies))

        assert main._choose_mandate_account(rows) == ""  # an empty reply is not the default
        assert main._choose_mandate_account(rows) == "A4"  # [1] Main, [2] Joint
        assert main._choose_mandate_account(rows) == ""  # out of range


# ---------------------------------------------------------------------------
# Kill-switch intercept: trips the flag without the agent loop
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ARMING path: a REAL propose-tool tool_result event through on_event arms
# ctx.pending_proposal (closes the false-confidence gap — prior tests set
# pending_proposal directly and never exercised the relay). SPEC Consent §1/§2.
# ---------------------------------------------------------------------------


def _write_proposal_to_disk(root: Path, proposal_id: str, broker: str = "robinhood") -> Dict[str, Any]:
    """Persist a full mandate.proposal exactly as ``propose_mandate_profiles`` does.

    The propose tool writes ``<runtime_root>/live/<broker>/proposals/<id>.json``;
    the relay reloads from there because the tool_result preview is truncated.
    """
    proposals_dir = root / "live" / broker / "proposals"
    proposals_dir.mkdir(parents=True, exist_ok=True)
    payload: Dict[str, Any] = {
        "type": "mandate.proposal",
        "proposal_id": proposal_id,
        "session_id": "sess_1",
        "intent_normalized": "aggressive tech, ~$5000",
        "account": {"broker": broker, "type": "cash"},
        "profiles": [
            {"ordinal": 1, "label": "稳健", "max_order_usd": 250, "daily_trade_cap": 2},
            {"ordinal": 2, "label": "均衡", "max_order_usd": 750, "daily_trade_cap": 5},
        ],
    }
    (proposals_dir / f"{proposal_id}.json").write_text(json.dumps(payload), encoding="utf-8")
    return payload


def _capture_on_event(captured: Dict[str, Any]):
    """Run ``_run_agent`` with all heavy deps stubbed, returning its ``on_event``.

    Replaces ``AgentRuntime`` with a stub that captures the real ``event_callback``
    closure (``on_event``) instead of running an LLM, so a test can replay
    arbitrary events THROUGH the genuine relay logic. ``build_registry`` /
    ``ChatLLM`` / ``MemoryStore`` / ``load_agent_config`` are stubbed to
    no-ops so nothing touches the network or disk beyond the proposal reload.
    """
    import types as _types


    class _StubLoop:
        def __init__(self, *_, event_callback=None, **__):
            captured["on_event"] = event_callback
            self.memory = _types.SimpleNamespace(run_dir=None)

        def run(self, **__):
            return {"content": "ok"}

    proposal_seen: Dict[str, Any] = {}

    def _sink(payload: Dict[str, Any]) -> None:
        proposal_seen.clear()
        proposal_seen.update(payload)

    captured["sink_result"] = proposal_seen

    # ``_run_agent`` does local ``from ... import`` for these, so patch the
    # SOURCE modules, not the ``cli.commands.dispatch`` namespace.
    with patch("src.agent.runtime.AgentRuntime", _StubLoop), patch(
        "src.tools.build_registry", return_value=object()
    ), patch("src.providers.chat.ChatLLM", lambda *a, **k: object()), patch(
        "src.memory.store.MemoryStore",
        lambda *a, **k: None,
    ), patch(
        "src.config.loader.load_agent_config", return_value=object()
    ):
        _cmd_execution._run_agent(
            "let AI trade tech aggressively with $5000",
            stream_output=False,
            proposal_sink=_sink,
        )
    return captured["on_event"]


class TestProposalArmingRelay:
    def test_real_tool_result_event_arms_pending_proposal(self, live_root: Path) -> None:
        """A genuine propose-tool tool_result through on_event arms the proposal.

        This is the path the prior tests skipped (they set pending_proposal
        directly). Drives the event THROUGH the real ``on_event`` relay and
        asserts the full proposal is reloaded from disk into the sink.
        """
        proposal_id = "mp_" + "4" * 32
        _write_proposal_to_disk(live_root, proposal_id)

        captured: Dict[str, Any] = {}
        on_event = _capture_on_event(captured)
        assert on_event is not None

        # The agent loop emits ONLY a generic tool_result; preview = result[:200]
        # of the JSON body, which carries the proposal_id near the front.
        preview = json.dumps(
            {"type": "mandate.proposal", "proposal_id": proposal_id, "session_id": "sess_1"}
        )[:200]
        on_event('item.completed', {"kind": 'tool.completed', 'item': {'type': 'tool_result', 'name': 'propose_mandate_profiles', 'content': preview, 'status': 'ok'}, 'live_id': "tool:" + str('')})

        armed = captured["sink_result"]
        assert armed.get("proposal_id") == proposal_id
        assert armed.get("type") == "mandate.proposal"
        # Full body reloaded from disk — profiles the preview never carried.
        assert [p["ordinal"] for p in armed["profiles"]] == [1, 2]

    def test_unrelated_tool_result_does_not_arm(self, live_root: Path) -> None:
        """A non-propose tool_result must never arm a proposal (no false-positive)."""
        captured: Dict[str, Any] = {}
        on_event = _capture_on_event(captured)
        on_event('item.completed', {"kind": 'tool.completed', 'item': {'type': 'tool_result', 'name': 'backtest', 'content': '{"sharpe": 1.2}', 'status': 'ok'}, 'live_id': "tool:" + str('')})
        assert captured["sink_result"] == {}

    def test_armed_then_bare_2_is_intercepted_not_sent_to_model(self, live_root: Path) -> None:
        """End-to-end: arm via the relay, then a bare '2' commits (model never sees it).

        Mirrors ``_interactive_loop``'s interception order: halt → proposal pick
        → slash → model. With a proposal armed, '2' is consumed by
        ``_handle_proposal_reply`` and routed to the commit endpoint, NOT the
        agent.
        """
        proposal_id = "mp_" + "5" * 32
        _write_proposal_to_disk(live_root, proposal_id)

        # 1) Arm through the real relay.
        captured: Dict[str, Any] = {}
        on_event = _capture_on_event(captured)
        preview = json.dumps({"type": "mandate.proposal", "proposal_id": proposal_id})[:200]
        on_event('item.completed', {"kind": 'tool.completed', 'item': {'type': 'tool_result', 'name': 'propose_mandate_profiles', 'content': preview, 'status': 'ok'}, 'live_id': "tool:" + str('')})

        ctx = InteractiveContext()
        ctx.pending_proposal = dict(captured["sink_result"])
        assert ctx.pending_proposal["proposal_id"] == proposal_id

        # 2) A bare "2" is intercepted BEFORE the model: replicate the loop guard.
        text = "2"
        routed_to_model = {"called": False}

        def _fake_run_turn(*_a, **_k) -> None:
            routed_to_model["called"] = True

        with patch.object(main, "_run_one_turn", _fake_run_turn), patch.object(
            main, "_commit_mandate", return_value={"status": "ok", "mandate_id": "m99"}
        ) as commit, patch.object(main, "_is_halt_turn", return_value=False):
            handled = False
            if main._is_halt_turn(text):
                pass
            elif ctx.pending_proposal is not None and not text.startswith("/"):
                handled = main._handle_proposal_reply(text, ctx)
            if not handled and not text.startswith("/"):
                main._run_one_turn(text, ctx)

        assert handled is True
        assert routed_to_model["called"] is False  # the model NEVER saw the pick
        commit.assert_called_once()
        assert commit.call_args.args[0]["proposal_id"] == proposal_id
        assert commit.call_args.args[1] == 2
        assert ctx.pending_proposal is None  # cleared on a successful commit

    def test_bare_2_with_no_pending_proposal_routes_to_model(self, live_root: Path) -> None:
        """No proposal armed → a bare '2' is normal text and goes to the model.

        Guards against the relay over-reaching: the interception only fires when
        ``ctx.pending_proposal`` is set; otherwise '2' must reach the agent.
        """
        ctx = InteractiveContext()
        assert ctx.pending_proposal is None

        text = "2"
        routed_to_model = {"called": False}

        def _fake_run_turn(arg_text: str, _ctx) -> None:
            routed_to_model["called"] = True
            assert arg_text == "2"

        with patch.object(main, "_run_one_turn", _fake_run_turn), patch.object(
            main, "_handle_proposal_reply"
        ) as handle, patch.object(main, "_is_halt_turn", return_value=False):
            handled = False
            if main._is_halt_turn(text):
                pass
            elif ctx.pending_proposal is not None and not text.startswith("/"):
                handled = main._handle_proposal_reply(text, ctx)
            if not handled and not text.startswith("/"):
                main._run_one_turn(text, ctx)

        handle.assert_not_called()  # no proposal → interception never runs
        assert routed_to_model["called"] is True  # '2' reached the model as chat


class TestHaltIntercept:
    def test_repl_halt_trips_flag(self, live_root: Path) -> None:
        from src.live.halt import halt_flag_set

        console = main.get_console()
        main._trip_halt_from_repl(console, reason="repl turn: 停")

        assert halt_flag_set("robinhood") is True
        assert (live_root / "live" / "HALT").exists()

    def test_halt_turn_bypasses_one_turn_runner(self, live_root: Path) -> None:
        """A bare halt turn trips the switch via the input path, never the agent.

        Mirrors the ``_interactive_loop`` guard: a halt turn is consumed before
        ``_run_one_turn`` (the only path into ``_run_agent``) is ever called.
        """
        from src.live.halt import halt_flag_set

        text = "停"
        ctx = InteractiveContext()
        console = main.get_console()

        with patch.object(main, "_run_one_turn") as run_turn:
            # Replicate the loop's interception order: halt check comes first.
            if _is_halt_turn(text):
                main._trip_halt_from_repl(console, reason=f"repl turn: {text}")
            else:
                run_turn(text, ctx)

        run_turn.assert_not_called()
        assert halt_flag_set("robinhood") is True


def test_render_different_funding_and_exposure(capsys):
    from rich.console import Console

    offer = _proposal()
    offer["profiles"][0].update(account_funding_usd=500.25, max_total_exposure_usd=900.75, max_order_usd=12.99)
    main._render_mandate_proposal(Console(width=200), offer)
    rendered = capsys.readouterr().out
    assert "$500.25 leverage basis" in rendered and "$900.75 total exposure" in rendered
    assert "$12.99/order" in rendered


def test_expired_status_not_active(live_root, capsys):
    from cli.commands.live import cmd_live_status

    path = _write_mandate(live_root)
    path.write_text(path.read_text().replace("2099-01-01", "2001-01-01"))
    cmd_live_status("robinhood")
    output = capsys.readouterr().out.lower()
    assert "expired" in output
    assert "active" not in output


def test_future_consent_status_is_read_only(live_root, capsys):
    from cli.commands.live import cmd_live_status

    path = _write_mandate(live_root)
    path.write_text(path.read_text().replace("2026-05-29", "2098-01-01"))
    cmd_live_status("robinhood")
    output = capsys.readouterr().out.lower()
    assert "clock" in output and "active" not in output
