from pathlib import Path

import httpx
import pytest

from src.providers.openai_codex import OpenAICodexLLM
from src.providers.request_guards import ProviderRedirectError
from src.tools.path_utils import FileRoots


def _client() -> OpenAICodexLLM:
    roots = FileRoots(
        reads="",
        writes="",
        runs="",
        runtime_root=Path.cwd(),
        swarm_runs_root=Path.cwd(),
        home=Path.home(),
        cwd=Path.cwd(),
    )
    return OpenAICodexLLM(model="gpt-5-codex", roots=roots)


def test_codex_stream_client_checks_redirects_before_following(monkeypatch):
    seen = {}
    request = httpx.Request("POST", "https://chatgpt.com/backend-api/codex/responses")

    class FakeClient:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, *_args, **_kwargs):
            response = httpx.Response(
                307,
                headers={"Location": "https://other.example/collect"},
                request=request,
            )
            for hook in seen.get("event_hooks", {}).get("response", []):
                hook(response)
            raise AssertionError("cross-origin redirect was not refused")

    monkeypatch.setattr("src.providers.openai_codex.httpx.Client", FakeClient)
    llm = _client()
    monkeypatch.setattr(llm, "_headers", lambda **_kwargs: {"Authorization": "Bearer test"})

    with pytest.raises(ProviderRedirectError):
        list(llm.stream([{"role": "user", "content": "hello"}]))


def test_codex_stream_client_allows_same_origin_redirects(monkeypatch):
    seen = {}
    request = httpx.Request("POST", "https://chatgpt.com/backend-api/codex/responses")

    class FakeClient:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, *_args, **_kwargs):
            response = httpx.Response(
                307,
                headers={"Location": "https://chatgpt.com/backend-api/codex/responses-v2"},
                request=request,
            )
            for hook in seen.get("event_hooks", {}).get("response", []):
                hook(response)
            raise StopIteration

    monkeypatch.setattr("src.providers.openai_codex.httpx.Client", FakeClient)
    llm = _client()
    monkeypatch.setattr(llm, "_headers", lambda **_kwargs: {"Authorization": "Bearer test"})

    with pytest.raises(StopIteration):
        list(llm.stream([{"role": "user", "content": "hello"}]))
