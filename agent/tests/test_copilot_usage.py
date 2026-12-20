"""Coverage for Desk's Copilot SDK output ceiling, measured usage and native admission.

The Copilot SDK adapter neither accepted an output ceiling, reported usage nor
exposed a pre-send HTTP request hook, so Desk rejected the ``copilot`` provider
with ``desk_model_provider_unsupported``. These tests cover the usage helpers,
the SDK session wiring, the native pre-send admission path and the Desk and
provider acceptance checks that let a Copilot run start.
"""

from __future__ import annotations

import asyncio
import sys
from threading import Event
from types import ModuleType, SimpleNamespace

import pytest

from src.config.accessor import get_env_config
from src.desk import entry
from src.desk.contracts import Allocation
from src.desk.lead_budget import DeskModel, RunAccounting, RunBudget
from src.desk.lead_receipts import _chat_with_usage
from src.desk.model_client import _InputCalibration
from src.kernel.contracts import LLMResponse
from src.product.tool_policy import ToolPolicy
from src.providers.copilot_auth import (
    CopilotSDKLLM,
    _attach_usage,
    _CopilotResult,
    _run_copilot,
    _usage_metadata,
)
from src.providers.llm import build_llm
from src.providers.settings import ModelOptions, ProviderConfig
from src.run_store.node import NodeStop

_USAGE = {"input_tokens": 1200, "output_tokens": 345, "total_tokens": 1545}


def test_usage_reports_cache_read_and_write():
    result = _CopilotResult(
        input_tokens=1200, output_tokens=80, cache_read_tokens=300, cache_write_tokens=50, usage_seen=True,
    )

    assert _usage_metadata(result) == {
        "input_tokens": 1200,
        "output_tokens": 80,
        "total_tokens": 1280,
        "input_token_details": {"cache_read": 300, "cache_creation": 50},
    }


def test_usage_absent_without_usage_event():
    assert _usage_metadata(_CopilotResult()) is None


def test_failure_carries_spent_usage():
    error = RuntimeError("GitHub Copilot SDK error: boom")
    _attach_usage(error, _CopilotResult(input_tokens=900, output_tokens=12, usage_seen=True))

    assert getattr(error, "usage_metadata") == {"input_tokens": 900, "output_tokens": 12, "total_tokens": 912}


def test_failure_keeps_existing_usage():
    error = TimeoutError()
    setattr(error, "usage_metadata", {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2})
    _attach_usage(error, _CopilotResult(input_tokens=900, output_tokens=12, usage_seen=True))

    assert getattr(error, "usage_metadata")["total_tokens"] == 2


def _install_fake_sdk(monkeypatch):
    """Install an in-memory ``copilot`` package that records session options.

    Assign ``state.script`` the event data the fake session should emit when
    the prompt is sent.

    Args:
        monkeypatch: Test monkeypatch used to restore ``sys.modules`` entries.

    Returns:
        A ``(state, events)`` pair exposing ``client_options``, ``session_options``
        and the fake event data classes.
    """
    events = ModuleType("copilot.session_events")
    for name in (
        "AssistantMessageData",
        "AssistantMessageDeltaData",
        "AssistantReasoningDeltaData",
        "AssistantUsageData",
        "ExternalToolRequestedData",
        "SessionErrorData",
        "SessionIdleData",
    ):
        setattr(events, name, type(name, (SimpleNamespace,), {}))

    session = ModuleType("copilot.session")

    class ModelLimitsOverride:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class ModelCapabilitiesOverride:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    session.ModelLimitsOverride = ModelLimitsOverride
    session.ModelCapabilitiesOverride = ModelCapabilitiesOverride

    sdk_tools = ModuleType("copilot.tools")
    sdk_tools.Tool = SimpleNamespace

    state = SimpleNamespace(client_options=None, session_options=None, script=[])

    class Session:
        def __init__(self, on_event):
            self.on_event = on_event

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, _prompt):
            for data in state.script:
                self.on_event(SimpleNamespace(data=data))

        async def abort(self):
            return None

    class Client:
        def __init__(self, **options):
            state.client_options = options

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def create_session(self, **options):
            state.session_options = options
            return Session(options["on_event"])

    sdk = ModuleType("copilot")
    sdk.CopilotClient = Client
    sdk.ToolSet = SimpleNamespace
    sdk.session_events = events
    for name, module in (
        ("copilot", sdk),
        ("copilot.session_events", events),
        ("copilot.session", session),
        ("copilot.tools", sdk_tools),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    return state, events


def _messages():
    return [{"role": "user", "content": "Compare the two filings."}]


def test_session_receives_the_quoted_output_ceiling(monkeypatch):
    state, events = _install_fake_sdk(monkeypatch)
    state.script = [
        events.AssistantMessageData(content="ok", model="claude-sonnet-5", tool_requests=[]),
        events.SessionIdleData(),
    ]

    result = asyncio.run(_run_copilot(
        model="claude-sonnet-5", messages=_messages(), tools=[], timeout=5,
        token="gho_test", max_output_tokens=800,
    ))

    assert result.content == "ok"
    capabilities = state.session_options["model_capabilities"]
    assert capabilities.kwargs["limits"].kwargs["max_output_tokens"] == 800
    assert state.client_options == {"github_token": "gho_test"}


def test_session_without_a_ceiling_omits_model_capabilities(monkeypatch):
    state, events = _install_fake_sdk(monkeypatch)
    state.script = [
        events.AssistantMessageData(content="ok", model="claude-sonnet-5", tool_requests=[]),
        events.SessionIdleData(),
    ]

    result = asyncio.run(_run_copilot(
        model="claude-sonnet-5", messages=_messages(), tools=[], timeout=5,
        token="gho_test", max_output_tokens=None,
    ))

    assert result.content == "ok"
    assert "model_capabilities" not in state.session_options


def test_usage_events_reach_the_adapter_response(monkeypatch):
    state, events = _install_fake_sdk(monkeypatch)
    state.script = [
        events.AssistantUsageData(
            input_tokens=1200, output_tokens=345, cache_read_tokens=300, cache_write_tokens=50,
            finish_reason="length",
        ),
        events.AssistantMessageData(content="ok", model="claude-sonnet-5", tool_requests=[]),
        events.SessionIdleData(),
    ]

    message = CopilotSDKLLM(
        model="claude-sonnet-5", timeout=5, token="gho_test", max_tokens=800,
    ).invoke(_messages())

    assert message.usage_metadata == {
        "input_tokens": 1200,
        "output_tokens": 345,
        "total_tokens": 1545,
        "input_token_details": {"cache_read": 300, "cache_creation": 50},
    }
    assert message.response_metadata["finish_reason"] == "length"
    assert message.response_metadata["model_name"] == "claude-sonnet-5"
    assert state.session_options["model_capabilities"].kwargs["limits"].kwargs["max_output_tokens"] == 800


def test_sdk_error_carries_the_usage_spent_so_far(monkeypatch):
    state, events = _install_fake_sdk(monkeypatch)
    state.script = [
        events.AssistantUsageData(
            input_tokens=900, output_tokens=12, cache_read_tokens=0, cache_write_tokens=0,
            finish_reason=None,
        ),
        events.SessionErrorData(message="boom"),
    ]

    with pytest.raises(RuntimeError, match="GitHub Copilot SDK error: boom") as excinfo:
        CopilotSDKLLM(model="claude-sonnet-5", timeout=5, token="gho_test").invoke(_messages())

    assert excinfo.value.usage_metadata == {"input_tokens": 900, "output_tokens": 12, "total_tokens": 912}


class _NativeWire:
    """In-memory ChatLLM stand-in whose adapter declares a native output limit."""

    def __init__(self, calls, *, max_tokens=512):
        self.calls = calls
        self.config = SimpleNamespace(backend="copilot", options=SimpleNamespace(max_retries=0))
        self._llm = SimpleNamespace(native_output_limit=True, max_tokens=max_tokens)

    def chat(self, messages, *, tools=None, timeout=None):
        self.calls.append("chat")
        return LLMResponse(content="ok", usage_metadata=dict(_USAGE))

    def close(self):
        return None


def test_native_admission_runs_before_the_request():
    calls = []

    def admit(size, output):
        calls.append(("admit", size, output))

    response = _chat_with_usage(
        _NativeWire(calls), _messages(), tools=None, timeout=None, admit=admit,
    )

    assert response.content == "ok"
    assert response.usage_metadata == _USAGE
    assert calls[0][0] == "admit" and calls[0][2] == 512 and calls[0][1] > 0
    assert calls[1] == "chat"


def test_refused_admission_stops_before_the_request():
    calls = []

    def admit(_size, _output):
        calls.append("admit")
        raise ValueError("Desk request exceeds the available budget")

    with pytest.raises(ValueError, match="budget"):
        _chat_with_usage(_NativeWire(calls), _messages(), tools=None, timeout=None, admit=admit)

    assert calls == ["admit"]


def test_adapter_without_a_ceiling_still_requires_a_transport_hook():
    calls = []

    with pytest.raises(RuntimeError, match="pre-send request hook"):
        _chat_with_usage(
            _NativeWire(calls, max_tokens=None), _messages(), tools=None, timeout=None,
            admit=lambda _size, _output: None,
        )

    assert calls == []


def test_desk_model_accepts_the_copilot_provider():
    snapshot = ProviderConfig("copilot", "claude-sonnet-5", "copilot", "", ModelOptions())

    DeskModel(
        ToolPolicy.from_config(get_env_config()), snapshot,
        RunAccounting(RunBudget(), ceiling=100_000), "lead", Allocation(), 500,
        NodeStop(Event(), 30), lambda _: None, evidence_label=lambda _: None,
        input_calibration=_InputCalibration(0), provider=lambda **_kwargs: None,
    )


def test_validate_model_configuration_accepts_copilot(monkeypatch):
    monkeypatch.setattr(entry, "current_settings", lambda: {
        "LANGCHAIN_PROVIDER": "copilot",
        "LANGCHAIN_MODEL_NAME": "claude-sonnet-5",
    })

    snapshot = entry._validate_model_configuration()

    assert snapshot.backend == "copilot"
    assert snapshot.model == "claude-sonnet-5"


def test_build_llm_passes_the_configured_ceiling_to_the_copilot_adapter():
    snapshot = ProviderConfig(
        "copilot", "claude-sonnet-5", "copilot", "", ModelOptions(langchain_max_tokens=777),
    )

    llm = build_llm(policy=ToolPolicy.from_config(get_env_config()), snapshot=snapshot)

    assert isinstance(llm, CopilotSDKLLM)
    assert llm.max_tokens == 777
    assert llm.native_output_limit is True
