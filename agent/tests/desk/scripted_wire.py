"""In-memory Desk transport fixture using the pre-send request hooks."""

from types import SimpleNamespace

import httpx


class ScriptedWire:
    """Run request hooks on a serialized body before handing it to the reply script.

    Args:
        snapshot: Provider options supplied by Desk.
    """

    wire_context = ""

    def __init__(self, *, snapshot, **_):
        self.config = snapshot
        self.hooks = {"request": [], "response": []}
        self._llm = SimpleNamespace(root_client=SimpleNamespace(
            _client=SimpleNamespace(event_hooks=self.hooks),
        ))

    def chat(self, messages, *, tools=None, timeout=None):
        """Submit the fake serialized request and return its scripted response.

        Args:
            messages: Conversation supplied to the adapter.
            tools: Tool schemas offered by Desk.
            timeout: Request timeout supplied by Desk.

        Returns:
            Scripted model response.
        """
        wire_messages = ([{"role": "system", "content": self.wire_context}, *messages]
                         if self.wire_context else messages)
        request = httpx.Request("POST", "https://test.invalid/chat/completions", json={
            "messages": wire_messages, "tools": tools, "max_tokens": self.config.options.langchain_max_tokens,
        })
        for hook in self.hooks["request"]:
            hook(request)
        return self._reply(messages, tools=tools, timeout=timeout)

    def close(self):
        """Finish the in-memory transport."""
