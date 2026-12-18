"""Focused coverage for command hooks, shell sandboxing and host tools."""

from __future__ import annotations




from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.product.resources.hooks import HookManager
from src.agent.runtime import AgentRuntime
from src.agent.tools import BaseTool, ToolRegistry
from src.tools.bash_tool import BashTool
from src.tools.sandbox import SandboxSettings, enumerate_protected_runtime_paths
from src.tools.spawn_agent_tool import child_registry
from src.tools import _discover_subclasses


class _ProbeTool(BaseTool):
    name = "hook_probe"
    description = "probe"
    parameters = {"type": "object", "properties": {}}
    calls: list[str] = []

    def execute(self, **kwargs: object) -> str:
        del kwargs
        self.calls.append("called")
        return json.dumps({"status": "ok", "value": "done"})


class _HostTool(BaseTool):
    name = "host_probe"
    description = "host probe"

    def execute(self, **kwargs: object) -> str:
        del kwargs
        return json.dumps({"status": "ok"})


class _TradingHostTool(_HostTool):
    name = "host_trading_probe"
    is_trading_tool = True


def _write_hooks(root: Path, event: str, command: str, matcher: str = "*") -> None:
    (root / "hooks.json").write_text(
        json.dumps({"hooks": {event: [{"matcher": matcher, "hooks": [{"type": "command", "command": command}]}]}}),
        encoding="utf-8",
    )


def test_pre_tool_hook_denies_without_running_tool_and_audits(tmp_path: Path) -> None:
    _write_hooks(tmp_path, "PreToolUse", "printf '{\"decision\":\"deny\",\"reason\":\"operator rule\"}'")
    manager = HookManager(tmp_path)
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    tool = _ProbeTool()
    tool.calls = []
    registry.register(tool)
    registry.hooks = manager
    result, _elapsed = AgentRuntime(registry, SimpleNamespace()).invocation._invoke_tool("hook_probe", {}, call_id="c1")
    payload = json.loads(result)
    assert payload["error_code"] == "hook_denied"
    assert tool.calls == []


def test_pre_tool_hook_crash_and_timeout_deny(tmp_path: Path) -> None:
    _write_hooks(tmp_path, "PreToolUse", "exit 7")
    assert HookManager(tmp_path).run("PreToolUse", {"tool_name": "x"}).denied
    _write_hooks(tmp_path, "PreToolUse", "sleep 1")
    assert HookManager(tmp_path, timeout_seconds=0.01).run("PreToolUse", {"tool_name": "x"}).denied


def test_allowing_hook_cannot_bypass_tool_policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = tmp_path / "hook-ran"
    _write_hooks(tmp_path, "PreToolUse", f"touch {marker}")
    monkeypatch.setenv("VIBE_TRADING_DENY_TOOL_PREFIXES", "blocked_")
    tool = _ProbeTool()
    tool.name = "blocked_probe"
    tool.calls = []
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(tool)
    registry.hooks = HookManager(tmp_path)
    result, _elapsed = AgentRuntime(registry, SimpleNamespace()).invocation._invoke_tool("blocked_probe", {}, call_id="c1")
    assert json.loads(result)["skipped"] is True
    assert not marker.exists()
    assert tool.calls == []


def test_child_registry_keeps_parent_hooks(tmp_path: Path) -> None:
    manager = HookManager(tmp_path)
    parent = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    parent.hooks = manager
    parent.register(_ProbeTool())
    child = child_registry(parent, tmp_path / "child")
    assert child.hooks is manager


def test_sandbox_profile_derives_credential_paths_and_network_rule(tmp_path: Path) -> None:
    protected = enumerate_protected_runtime_paths(tmp_path)
    assert tmp_path / "connectors" in protected
    assert tmp_path / "auth" in protected
    assert tmp_path / "live" in protected
    profile = SandboxSettings(enabled=True, network=False, backend="sandbox-exec", runtime_root=tmp_path).profile_text(tmp_path / "workspace")
    assert '(deny file-read* (subpath "' + str(tmp_path / "connectors") in profile
    assert "allow network*" not in profile


def test_enabled_sandbox_refuses_when_backend_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.tools.sandbox.shutil.which", lambda _name: None)
    settings = SandboxSettings(enabled=True, backend="bwrap", runtime_root=tmp_path)
    result = json.loads(BashTool(settings).execute(command="echo should-not-run", run_dir=str(tmp_path)))
    assert result["status"] == "error"
    assert result["error_code"] == "sandbox_unavailable"


def test_host_registration_is_explicit_and_rejects_collisions() -> None:
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_ProbeTool())
    registry.register_host_tool(_HostTool())
    assert registry.get("host_probe") is not None
    with pytest.raises(ValueError, match="collides"):
        registry.register_host_tool(_HostTool())
    with pytest.raises(ValueError, match="trading"):
        registry.register_host_tool(_TradingHostTool())
    assert "host_probe" not in {cls.name for cls in _discover_subclasses()}



def test_hook_reason_is_redacted_before_return_and_thread_audit(tmp_path, monkeypatch) -> None:
    """Hook output is untrusted text even when its command is operator-owned."""
    from tests.recording_helpers import recorder_at

    secret = "sk-" + "a" * 40
    _write_hooks(tmp_path, "PreToolUse", "unused-command")
    monkeypatch.setattr(
        "src.product.resources.hooks.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"decision": "deny", "reason": f"api_key={secret}"}),
        ),
    )
    recorder = recorder_at(tmp_path)
    manager = HookManager(tmp_path)
    manager.set_audit_sink(recorder)
    decision = manager.run("PreToolUse", {"tool_name": "probe"})
    recorder.close()
    assert decision.denied
    assert secret not in decision.reason
    persisted = (tmp_path / "thread.jsonl").read_text()
    assert "hook_decision" in persisted
    assert secret not in persisted


def test_post_tool_hook_receives_redacted_worker_exception(monkeypatch):
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_ProbeTool())
    events = []

    def observe(event, payload):
        events.append((event, payload))
        return SimpleNamespace(denied=False)

    def fail(*_args):
        raise RuntimeError("worker failed: api_key=private-exception-value")

    registry.hooks = SimpleNamespace(run=observe)
    monkeypatch.setattr(registry, "execute", fail)
    with pytest.raises(RuntimeError, match="worker failed"):
        AgentRuntime(registry, SimpleNamespace()).invocation._invoke_tool("hook_probe", {}, call_id="c1")

    event, payload = events[-1]
    assert event == "PostToolUse" and payload["status"] == "error"
    assert json.loads(payload["result"])["error"] == "worker failed: api_key=[redacted]"


def test_post_tool_hook_status_matches_the_transcript_for_a_returned_error(monkeypatch):
    """A tool that returns an error payload is not an ``ok`` call to a hook (#2535)."""
    from src.product.tool_results import _is_tool_success

    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_ProbeTool())
    events = []

    def observe(event, payload):
        events.append((event, payload))
        return SimpleNamespace(denied=False)

    registry.hooks = SimpleNamespace(run=observe)
    runtime = AgentRuntime(registry, SimpleNamespace())
    returned = {
        "missing": json.dumps({"status": "error", "error": "File not found"}),
        "present": json.dumps({"status": "ok", "content": "text"}),
    }
    for call_id, payload in returned.items():
        monkeypatch.setattr(registry, "execute", lambda *_args, payload=payload: payload)
        runtime.invocation._invoke_tool("hook_probe", {}, call_id=call_id)

    statuses = {p["call_id"]: p["status"] for event, p in events if event == "PostToolUse"}
    assert statuses == {
        call_id: "ok" if _is_tool_success(payload) else "error" for call_id, payload in returned.items()
    }
    assert statuses == {"missing": "error", "present": "ok"}


def test_deferred_exposure_keeps_host_denials_and_resource_bindings(tmp_path):
    from src.product.tool_loading import DeferredToolRegistry
    from src.tools.background_tools import BackgroundManager

    parent = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    parent.sandbox = SandboxSettings(enabled=False, runtime_root=tmp_path)
    parent.background = BackgroundManager()
    _write_hooks(tmp_path, "PreToolUse", "printf '{\"decision\":\"deny\",\"reason\":\"operator rule\"}'")
    parent.hooks = HookManager(tmp_path)
    probe = _ProbeTool()
    probe.calls = []
    parent.register(probe)
    runtime = AgentRuntime(DeferredToolRegistry(parent), SimpleNamespace())
    result, _ = runtime.invocation._invoke_tool(probe.name, {}, call_id="fixture")
    assert probe.calls == []
    assert json.loads(result)["error_code"] == "hook_denied"
    assert runtime.registry.sandbox is parent.sandbox
    assert runtime._background_manager is parent.background


@pytest.mark.parametrize("raw", ["inf", "1e300"])
def test_invalid_hook_timeout_does_not_deny_a_healthy_command(tmp_path, monkeypatch, raw):
    _write_hooks(tmp_path, "PreToolUse", "printf '{}'")
    monkeypatch.setenv("VIBE_TRADING_HOOK_TIMEOUT_SECONDS", raw)
    manager = HookManager(tmp_path)
    assert manager.timeout_seconds == 10
    assert not manager.run("PreToolUse", {"tool_name": "x"}).denied
    assert HookManager(tmp_path, timeout_seconds=float("nan")).timeout_seconds == 10
