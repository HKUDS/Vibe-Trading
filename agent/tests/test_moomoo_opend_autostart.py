"""The OpenD autostart path: probe first, launch once, never pass a credential.

``MOOMOO_AUTOSTART`` starts a program on the user's machine, so what is worth
pinning is not "``Popen`` runs" but the four properties that keep it safe:

* an endpoint that already answers is never started a second time;
* one process is never started twice, and a second call never makes a second
  gateway;
* the child's argv carries no credential — OpenD's own login stays OpenD's;
* a gateway that does not come up is an *unavailability* naming why and how to
  fix it, never a failed request (which would read as "moomoo answered with
  nothing").

The probe, the executable lookup and the child are injected, so nothing here
touches the network or starts anything.
"""

from __future__ import annotations

import subprocess
import types

import pytest

from src.data_providers import get_provider, opend
from src.data_providers.providers.moomoo import MoomooProvider

_EXE = "C:/OpenD/FutuOpenD.exe"


class _FakeProcess:
    """Stand-in for ``subprocess.Popen``; only ``pid`` is read."""

    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid


class _StubImportlib:
    """Stand-in for ``importlib`` inside the moomoo adapter (no SDK needed)."""

    @staticmethod
    def import_module(name: str) -> types.SimpleNamespace:
        return types.SimpleNamespace(OpenQuoteContext=lambda **kwargs: None)


@pytest.fixture(autouse=True)
def _fresh_launch_record():
    """Every test starts from an empty once-per-process launch record."""
    opend.reset_state()
    yield
    opend.reset_state()


def _probe(monkeypatch, answer: bool) -> None:
    """Make the TCP probe always return *answer*."""
    monkeypatch.setattr(opend, "tcp_open", lambda *args, **kwargs: answer)


def _probe_after_spawn(monkeypatch, spawned: list[str]) -> None:
    """The gateway answers exactly once the launcher has started it."""
    monkeypatch.setattr(opend, "tcp_open", lambda *args, **kwargs: bool(spawned))


def _launcher(monkeypatch, spawned: list[str], pid: int = 4242) -> None:
    """Patch the executable lookup and record every spawn."""
    monkeypatch.setattr(opend, "resolve_executable", lambda *args, **kwargs: _EXE)
    monkeypatch.setattr(
        opend, "_spawn", lambda exe, platform_key: spawned.append(exe) or _FakeProcess(pid)
    )


@pytest.fixture
def moomoo_provider() -> MoomooProvider:
    """The registered adapter, so the wiring tests exercise the real instance."""
    provider = get_provider("moomoo")
    assert isinstance(provider, MoomooProvider)
    return provider


class TestGatewayDecision:
    def test_a_listening_gateway_is_never_launched(self, monkeypatch):
        _probe(monkeypatch, True)
        spawned: list[str] = []
        _launcher(monkeypatch, spawned)

        assert opend.ensure_gateway("127.0.0.1", 11111, autostart=True) == (True, "")
        assert spawned == []

    def test_autostart_off_explains_the_gateway_and_names_the_switch(self, monkeypatch):
        _probe(monkeypatch, False)
        spawned: list[str] = []
        _launcher(monkeypatch, spawned)

        ready, reason = opend.ensure_gateway("127.0.0.1", 11111, autostart=False)

        assert ready is False
        assert "127.0.0.1:11111" in reason
        assert "MOOMOO_AUTOSTART" in reason
        assert spawned == []

    def test_autostart_without_an_executable_names_the_path_variable(self, monkeypatch):
        _probe(monkeypatch, False)
        monkeypatch.setattr(opend, "resolve_executable", lambda *args, **kwargs: "")

        ready, reason = opend.ensure_gateway("127.0.0.1", 11111, autostart=True)

        assert ready is False
        assert "MOOMOO_OPEND_PATH" in reason

    def test_autostart_launches_and_reports_ready_when_the_port_opens(self, monkeypatch):
        spawned: list[str] = []
        _launcher(monkeypatch, spawned)
        _probe_after_spawn(monkeypatch, spawned)

        assert opend.ensure_gateway("127.0.0.1", 11111, autostart=True) == (True, "")
        assert spawned == [_EXE]

    def test_the_launch_is_attempted_once_per_process(self, monkeypatch):
        _probe(monkeypatch, False)
        spawned: list[str] = []
        _launcher(monkeypatch, spawned)

        first = opend.ensure_gateway("127.0.0.1", 11111, autostart=True, wait_s=0)
        second = opend.ensure_gateway("127.0.0.1", 11111, autostart=True, wait_s=0)

        assert first == second
        assert first[0] is False
        assert len(spawned) == 1, "a failed launch must not be retried on every request"

    def test_a_gateway_that_never_listens_reports_the_pid_and_the_budget(self, monkeypatch):
        _probe(monkeypatch, False)
        spawned: list[str] = []
        _launcher(monkeypatch, spawned, pid=7777)

        ready, reason = opend.ensure_gateway("127.0.0.1", 11111, autostart=True, wait_s=0)

        assert ready is False
        assert "7777" in reason
        assert "within 0s" in reason
        assert _EXE in reason

    def test_a_spawn_failure_is_reported_rather_than_raised(self, monkeypatch):
        _probe(monkeypatch, False)
        monkeypatch.setattr(opend, "resolve_executable", lambda *args, **kwargs: _EXE)

        def explode(exe: str, platform_key: str):
            raise OSError(13, "permission denied")

        monkeypatch.setattr(opend, "_spawn", explode)

        ready, reason = opend.ensure_gateway("127.0.0.1", 11111, autostart=True, wait_s=0)

        assert ready is False
        assert "permission denied" in reason and _EXE in reason


class TestChildBoundary:
    def test_the_child_is_launched_with_no_arguments_at_all(self, monkeypatch):
        captured: dict[str, object] = {}

        def fake_popen(argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            return _FakeProcess()

        monkeypatch.setattr(opend.subprocess, "Popen", fake_popen)
        _probe(monkeypatch, False)
        monkeypatch.setattr(opend, "resolve_executable", lambda *args, **kwargs: _EXE)

        opend.ensure_gateway("127.0.0.1", 11111, autostart=True, wait_s=0)

        # Not the account, not a password, not a port: OpenD resolves its own
        # login and its own listeners, so no credential can travel in argv.
        assert captured["argv"] == [_EXE]

    def test_the_child_is_detached_from_this_process(self):
        windows = opend._spawn_kwargs("nt", "C:/OpenD")
        assert windows["creationflags"] & 0x00000008  # DETACHED_PROCESS
        assert windows["creationflags"] & 0x00000200  # CREATE_NEW_PROCESS_GROUP
        assert "start_new_session" not in windows

        posix = opend._spawn_kwargs("posix", None)
        assert posix["start_new_session"] is True
        assert "creationflags" not in posix

        for kwargs in (windows, posix):
            assert kwargs["stdout"] is subprocess.DEVNULL
            assert kwargs["stderr"] is subprocess.DEVNULL
            assert kwargs["stdin"] is subprocess.DEVNULL


class TestExecutableLookup:
    def test_the_configured_path_is_used(self, tmp_path):
        exe = tmp_path / "FutuOpenD"
        exe.write_text("#!/bin/sh\n")

        assert opend.resolve_executable(str(exe)) == str(exe)

    def test_a_directory_is_not_mistaken_for_the_binary(self, tmp_path, monkeypatch):
        monkeypatch.setattr(opend.shutil, "which", lambda name: None)
        monkeypatch.setattr(opend.Path, "home", classmethod(lambda cls: tmp_path))

        assert opend.resolve_executable(str(tmp_path), platform_key="posix") != str(tmp_path)

    def test_nothing_found_is_reported_as_empty(self, monkeypatch, tmp_path):
        monkeypatch.setattr(opend.shutil, "which", lambda name: None)
        monkeypatch.setattr(opend.Path, "home", classmethod(lambda cls: tmp_path))

        assert opend.resolve_executable("", platform_key="posix") == ""


class TestAdapterWiring:
    def test_the_adapter_asks_the_launcher_before_declaring_the_gateway_down(
        self, moomoo_provider, monkeypatch
    ):
        monkeypatch.setattr("src.data_providers.providers.moomoo.importlib", _StubImportlib)
        monkeypatch.setattr(opend, "tcp_open", lambda *args, **kwargs: False)
        seen: list[tuple] = []
        monkeypatch.setattr(
            opend,
            "ensure_gateway",
            lambda host, port, **kwargs: seen.append((host, port, kwargs)) or (False, "no gateway"),
        )

        assert moomoo_provider.unavailable_reason() == "no gateway"
        assert seen and seen[0][1] == 11111
        assert "autostart" in seen[0][2] and isinstance(seen[0][2]["autostart"], bool)

    def test_the_adapter_reports_available_once_the_launcher_succeeds(
        self, moomoo_provider, monkeypatch
    ):
        monkeypatch.setattr("src.data_providers.providers.moomoo.importlib", _StubImportlib)
        monkeypatch.setattr(opend, "tcp_open", lambda *args, **kwargs: False)
        monkeypatch.setattr(opend, "ensure_gateway", lambda host, port, **kwargs: (True, ""))

        assert moomoo_provider.unavailable_reason() == ""

    def test_the_missing_sdk_message_names_the_extra(self, moomoo_provider, monkeypatch):
        class _NoSdk:
            @staticmethod
            def import_module(name: str):
                raise ImportError(name)

        monkeypatch.setattr("src.data_providers.providers.moomoo.importlib", _NoSdk)

        reason = moomoo_provider.unavailable_reason()

        assert "futu-api" in reason
        assert "vibe-trading-ai[futu]" in reason
