"""Expose exact tool schemas on demand while keeping the full catalog visible."""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from threading import RLock
from typing import Any

from src.config.limits import TOOL_RESULT_LIMIT
from src.agent.tools import BaseTool, ToolRegistry


@lru_cache(maxsize=1)
def loading_policy() -> dict[str, Any]:
    """Read the shipped tool-loading policy.

    Returns:
        The decoded settings from the JSON file beside this module.
    """
    return json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))


def _continuation_call(params: dict[str, Any], payload: dict[str, Any]) -> str:
    """Name the exact ``load_skill`` call that reads the rest of a shortened page.

    Args:
        params: Arguments of the ``load_skill`` call being answered.
        payload: Envelope carrying the adjusted ``next_offset``.

    Returns:
        A one-sentence instruction naming the continuation call with the
        same skill name, the same section when one was requested, and the
        offset at which the remaining text starts.
    """
    parts = [f"load_skill(name={(params or {}).get('name', '')!r})"]
    section = (params or {}).get("section")
    if section is not None:
        parts.append(f"section={section!r}")
    target_offset = payload.get("next_offset")
    if target_offset is not None:
        parts.append(f"offset={target_offset}")
    return (
        "The skill's tool list above took part of this result's delivery "
        f"budget, so the page ends early. Read the rest with {', '.join(parts)}."
    )


def _fit_skill_envelope(payload: dict[str, Any], params: dict[str, Any]) -> str:
    """Serialize a ``load_skill`` result within the delivery cap.

    A skill page sized to fit :data:`TOOL_RESULT_LIMIT` on its own can tip over
    it once the deferred ``loaded_tools`` metadata is appended. The oversized
    envelope would then be routed through the generic oversized-result file
    mechanism instead of arriving as a normal skill page, and the embedded
    continuation offset is easily mistaken for a file offset. The page is
    shortened instead: the characters cut from its end become the head of the
    next ``load_skill`` page, so the document still reconstructs exactly
    across continuation calls.

    Args:
        payload: Decoded successful ``load_skill`` result, already carrying
            the deferred-tool metadata.
        params: Arguments of the ``load_skill`` call, used to name the
            continuation call in the envelope.

    Returns:
        The serialized envelope, at most :data:`TOOL_RESULT_LIMIT` characters
        when the payload carries a paged ``content``; otherwise the tool's own
        result without the deferred metadata.
    """
    encoded = json.dumps(payload, ensure_ascii=False)
    if len(encoded) <= TOOL_RESULT_LIMIT:
        return encoded

    content = payload.get("content")
    offset = payload.get("offset")
    if not isinstance(content, str) or not isinstance(offset, int) or not content:
        # Nothing paged to shrink: deliver the tool's own result without the
        # exposure metadata rather than an envelope the delivery cap rejects.
        # The schemas stay exposed for the next request via ``expose``.
        payload.pop("loaded_tools", None)
        payload.pop("unavailable_tools", None)
        return json.dumps(payload, ensure_ascii=False)

    while len(encoded) > TOOL_RESULT_LIMIT:
        overflow = len(encoded) - TOOL_RESULT_LIMIT
        # A cut character shrinks the encoded envelope by one character, or by
        # two when it was JSON-escaped; overshoot the overflow and re-measure
        # so the loop converges in a couple of rounds.
        cut = min(len(content) - 1, overflow + 64)
        if cut <= 0:
            # The page cannot shrink further; the metadata is what overflows.
            payload.pop("loaded_tools", None)
            payload.pop("unavailable_tools", None)
            return json.dumps(payload, ensure_ascii=False)
        content = content[: len(content) - cut]
        payload["content"] = content
        payload["next_offset"] = offset + len(content)
        payload["complete"] = False
        payload["message"] = _continuation_call(params, payload)
        encoded = json.dumps(payload, ensure_ascii=False)
    return encoded


class DeferredToolRegistry(ToolRegistry):
    """Expose schemas per conversation while retaining the source tools' execution permissions.

    Args:
        source: Registry from which to copy tools, policy, and discovery diagnostics.
    """

    def __init__(self, source: ToolRegistry) -> None:
        super().__init__(policy=source.policy)
        self.hooks = getattr(source, "hooks", None)
        self.sandbox = getattr(source, "sandbox", None)
        self.background = getattr(source, "background", None)
        self._tools = dict(source._tools)
        self._import_failures = dict(source.import_failures)
        self._registration_failures = dict(source.registration_failures)
        self._lock = RLock()
        self.register(LoadToolsTool(self))
        self.reset_exposure()

    def reset_exposure(self) -> None:
        """Start a new conversation with only the initial schemas exposed."""
        with self._lock:
            self._loaded = dict.fromkeys([
                *(name for name in loading_policy()["initial_tools"] if name in self._tools),
                "load_tools",
            ])

    def exposed_names(self) -> list[str]:
        """Capture the exposed tool names for use in a later turn.

        Returns:
            A list of exposed names in request order.
        """
        with self._lock:
            return list(self._loaded)

    def restore_exposure(self, names: list[str]) -> None:
        """Expose the schemas an earlier turn of the same conversation loaded.

        Order is kept. Unavailable names are skipped and load_tools stays exposed.

        Args:
            names: Names returned by exposed_names for the earlier turn.
        """
        with self._lock:
            restored = dict.fromkeys(name for name in names if name in self._tools)
            restored.setdefault("load_tools")
            self._loaded = restored

    def request_definitions(self) -> list[dict[str, Any]]:
        """Collect schemas for the tools exposed on this question.

        Returns:
            Unmodified tool schemas in exposure order.
        """
        with self._lock:
            return [self._tools[name].to_openai_schema() for name in self._loaded]

    def catalog(self, budget_tokens: int | None = None) -> str:
        """List available tools for discovery at the most detail the budget allows.

        Tiers, in order: every tool with its summary; built-in summaries with
        external MCP tools by name; built-in summaries with one line per
        external server; built-in names with one line per external server.
        Every built-in name is always listed. A server line names that
        server's tools after their shared prefix, up to ``server_names_chars``
        characters, so the model can still tell what the server covers.

        Args:
            budget_tokens: Estimated-token ceiling, or ``None`` for no ceiling.

        Returns:
            One line per listed tool, or per external server once collapsed.
        """
        from src.session.context_budget import estimate_text_tokens

        builtin, external = self._partition()
        servers: dict[str, list[str]] = {}
        for tool in external:
            servers.setdefault(_server_name(tool), []).append(tool.name)
        collapsed = [_server_line(server, names) for server, names in servers.items()]
        tiers = (
            [_summary_line(t) for t in builtin] + [_summary_line(t) for t in external],
            [_summary_line(t) for t in builtin] + [f"- {t.name}" for t in external],
            [_summary_line(t) for t in builtin] + collapsed,
            [f"- {t.name}" for t in builtin] + collapsed,
        )
        text = ""
        for lines in tiers:
            text = "\n".join(lines)
            if budget_tokens is None or estimate_text_tokens(text) <= budget_tokens:
                return text
        return text

    def search(self, query: str, limit: int | None = None) -> list[dict[str, str]]:
        """Rank tools by keyword overlap with a query, without exposing them.

        Args:
            query: Free-text words describing the capability sought.
            limit: Maximum matches; defaults to ``search_limit`` in the policy.

        Returns:
            Matches as ``{"name", "summary"}``, best first.
        """
        terms = set(_words(query))
        scored = []
        for tool in self._partition()[0] + self._partition()[1]:
            name_words = set(_words(tool.name.replace("_", " ")))
            summary = _summary(tool)
            score = (
                3 * len(terms & name_words)
                + 2 * len(terms & set(_words(summary)))
                + len(terms & set(_words(tool.description or "")))
            )
            if score:
                scored.append((-score, tool.name, summary))
        scored.sort()
        cap = limit or loading_policy()["search_limit"]
        return [{"name": name, "summary": summary} for _, name, summary in scored[:cap]]

    def execute(self, name: str, params: dict[str, Any]) -> str:
        """Run a tool; a successful first ``load_skill`` read also exposes the skill's tools.

        Args:
            name: Tool name to run.
            params: Arguments for the tool.

        Returns:
            The tool's JSON result; for ``load_skill`` it may carry
            ``loaded_tools`` and ``unavailable_tools``.
        """
        result = super().execute(name, params)
        if name != "load_skill" or (params or {}).get("offset") is not None:
            return result
        try:
            payload = json.loads(result)
        except (TypeError, ValueError):
            return result
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            return result
        declared = self._skill_tools(str((params or {}).get("name", "")))
        if not declared:
            return result
        available = [tool for tool in declared if tool in self._tools]
        unavailable = [tool for tool in declared if tool not in self._tools]
        if available:
            self.expose(available)
            payload["loaded_tools"] = available
        if unavailable:
            payload["unavailable_tools"] = unavailable
        return _fit_skill_envelope(payload, params)

    def _skill_tools(self, skill_name: str) -> list[str]:
        """Read the ``tools`` a skill declares in its frontmatter."""
        tool = self._tools.get("load_skill")
        loader = getattr(tool, "_loader", None)
        for skill in getattr(loader, "skills", []):
            if skill.name == skill_name:
                declared = skill.metadata.get("tools") or []
                return [str(item) for item in declared] if isinstance(declared, list) else []
        return []

    def _partition(self) -> tuple[list[BaseTool], list[BaseTool]]:
        """Split discoverable tools into built-in and external MCP tools."""
        builtin, external = [], []
        for name, tool in self._tools.items():
            if name == "load_tools":
                continue
            (external if _server_name(tool) else builtin).append(tool)
        return builtin, external

    def expose(self, names: list[str]) -> dict[str, Any]:
        """Load known names atomically without adding tools absent from the registry.

        Args:
            names: Nonempty list of exact tool names selected from the catalog.

        Returns:
            An acknowledgement of the loaded schemas, or an error with no exposure change.
        """
        if not isinstance(names, list) or not names or any(not isinstance(n, str) for n in names):
            return {"status": "error", "error": "names must be a non-empty list of exact tool names"}
        unknown = [name for name in names if name not in self._tools]
        if unknown:
            return {"status": "error", "unknown_tools": unknown, "available_tools": self.tool_names}
        with self._lock:
            # Append new schemas so previously exposed definitions retain their
            # prefix/order for providers that cache common prompt prefixes.
            self._loaded.update(dict.fromkeys(names))
        result: dict[str, Any] = {
            "status": "ok",
            "loaded": list(dict.fromkeys(names)),
            "message": "Full schemas are available in the next request. Request them through the host's tool-call protocol in your next reply; loading has not executed them.",
        }
        return result


class LoadToolsTool(BaseTool):
    """Select exact schemas from the current run's complete tool catalog.

    Args:
        registry: Deferred registry whose next request will expose loaded schemas.
    """

    name = "load_tools"
    description = (
        "Load full argument schemas for tools named in the system catalog. "
        "Select all tools needed for the next steps in one call, then request them "
        "through the host's tool-call protocol in the next turn. This only exposes "
        "schemas; it executes no tool. Pass query instead of names to search tool "
        "names and summaries, including external MCP tools the catalog only counts."
    )
    catalog_summary = "Load tool schemas by exact name, or search tools by keyword with query; loading never runs a tool."
    parameters = {
        "type": "object",
        "properties": {
            "names": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "query": {"type": "string", "description": "Keywords to search tool names and summaries; returns matches without loading them."},
        },
    }
    repeatable = True

    @classmethod
    def check_available(cls) -> bool:
        """Reserve the tool for explicit installation by the deferred registry.

        Returns:
            False to exclude this tool from global subclass discovery.
        """
        return False

    def __init__(self, registry: DeferredToolRegistry) -> None:
        self.registry = registry

    def execute(self, names: list[str] | None = None, query: str | None = None, **kwargs: Any) -> str:
        """Expose schemas, or search the catalog, without invoking a tool.

        Args:
            names: Exact names to expose.
            query: Keywords to search when no names are given.
            **kwargs: Additional arguments accepted by the tool interface and ignored here.

        Returns:
            JSON acknowledgement, search matches, or an error.
        """
        if names:
            return json.dumps(self.registry.expose(names), ensure_ascii=False)
        if isinstance(query, str) and query.strip():
            matches = self.registry.search(query)
            message = "Load the ones you need with load_tools(names=[...])."
            if not matches:
                message = (
                    "No tool name or summary matched. Tool names and summaries are English: "
                    "retry with English keywords, or read the catalog in the system prompt."
                )
            return json.dumps(
                {"status": "ok", "matches": matches, "message": message},
                ensure_ascii=False,
            )
        return json.dumps({"status": "error", "error": "pass names (exact tool names) or query (keywords)"})


def _server_name(tool: BaseTool) -> str:
    """Return the MCP server name of an external tool, or ``""`` for a built-in one."""
    spec = getattr(tool, "_spec", None)
    return str(getattr(spec, "server_name", "") or "")


def _server_line(server: str, names: list[str]) -> str:
    """Render one collapsed catalog line naming an external server's tools within a length cap."""
    prefix = os.path.commonprefix(names) if len(names) > 1 else ""
    prefix = prefix[: prefix.rfind("_") + 1]
    limit = loading_policy()["server_names_chars"]
    shown: list[str] = []
    for name in names:
        short = name[len(prefix):]
        if sum(len(s) + 2 for s in shown) + len(short) > limit:
            break
        shown.append(short)
    more = f", and {len(names) - len(shown)} more" if len(shown) < len(names) else ""
    named = f"names start with {prefix}: " if prefix else ""
    return (
        f"- MCP server {server}, {len(names)} tools ({named}{', '.join(shown)}{more}); "
        "load them by full name, or find them with load_tools(query=...)"
    )


def _summary(tool: BaseTool) -> str:
    """Return a tool's catalog sentence, falling back to its description's first sentence."""
    summary = " ".join(str(getattr(tool, "catalog_summary", "") or "").split())
    if summary:
        return summary
    text = " ".join((tool.description or "").split())
    match = re.search(r"(?<=[a-z0-9)][.!?])\s", text)
    sentence = text[: match.start()] if match else text
    limit = loading_policy()["fallback_summary_chars"]
    if len(sentence) > limit:
        sentence = sentence[:limit].rsplit(" ", 1)[0] + "…"
    return sentence


def _summary_line(tool: BaseTool) -> str:
    """Render one catalog line."""
    return f"- {tool.name}: {_summary(tool)}"


def _words(text: str) -> list[str]:
    """Lower-case word tokens of at least two characters."""
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 1]


def prepare_registry(registry: ToolRegistry) -> ToolRegistry:
    """Select deferred exposure for large registries when enabled in config.

    Args:
        registry: Registry supplying available tools and their execution policy.

    Returns:
        A fresh deferred registry when the input is already deferred or qualifies
        for lazy loading, otherwise the input registry.
    """
    from src.config.accessor import get_env_config

    if isinstance(registry, DeferredToolRegistry):
        return DeferredToolRegistry(registry)
    if (
        isinstance(registry, ToolRegistry)
        and get_env_config().agent_tuning.vibe_trading_tool_loading == "lazy"
        and len(registry) >= loading_policy()["minimum_tools"]
    ):
        return DeferredToolRegistry(registry)
    return registry


def request_definitions(registry: ToolRegistry) -> list[dict[str, Any]]:
    """Collect the tool schemas visible on the current request.

    Args:
        registry: Registry supplying exposed or ordinary tool definitions.

    Returns:
        Exposed schemas for a deferred registry, all definitions for a regular
        registry, or an empty list when definitions are unavailable.
    """
    if isinstance(registry, DeferredToolRegistry):
        return registry.request_definitions()
    definitions = getattr(registry, "get_definitions", None)
    return definitions() if callable(definitions) else []
