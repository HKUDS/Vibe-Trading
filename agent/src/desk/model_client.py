"""Budgeted Desk conversations over the existing provider stack."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from math import ceil
from time import monotonic
from types import MappingProxyType

from src.agent.tools import ToolRegistry
from src.config.limits import truncate_tool_result
from src.kernel.contracts import LLMResponse
from src.product.usage import _normalize_llm_usage
from src.providers.chat import ChatLLM
from src.providers.messages import assistant_message, attach_tool_call_thought_signatures
from src.providers.settings import ProviderConfig, resolve_config

from .contracts import (
    DEFAULT_BUDGET_PROFILE, Allocation, Claim, DebateSpeech, NodeKind, Rebuttal, RefetchRequest, RefetchSelector,
)
from .ledger import _digest
from .nodes import COMPUTE_TOOLS, CitedText, ModelRequest, ModelResponse, ToolRefetchRequest

_Submit = Callable[[Allocation, Callable[[], LLMResponse]], LLMResponse]
_BOUNDED_BACKENDS = frozenset({"openai_compatible", "anthropic", "deepseek"})
_UNSUPPORTED_PROVIDERS = frozenset({"openai_codex", "copilot", "claude_cli"})
_SYSTEM = """Return one JSON object without Markdown fences when you finish.
Use outputs: {port_name: {text: string, evidence_ids: [string]}} for the requested output ports.
Optional claims: [{claim_id, text, evidence_ids, reversal_condition}].
For debate use claims for your own seat, and optionally rebuttals:
[{target_claim_id, stance: support|challenge|concede|insufficient, text, evidence_ids}].
To ask for more evidence, optionally include refetch: {need_id, port, reason,
arguments: {concrete arguments for the declared need's tool},
selector: {subjects: [string], fields: [string], limit: integer}}. Include a timezone
offset in ISO timestamps when specifying selector as_of, start or end.
Use only evidence in the supplied projection and evidence IDs returned by the coordinator for citations."""
_COLLECT_SYSTEM = """Plan and execute research for the listed needs using the offered tools.
In each call include the exact need_id and choose the concrete tool arguments from the task.
Only call the tool assigned to that need. Prioritize required needs and data published by as_of.
When done, return the JSON object {}."""
_RESEARCH_WORKSPACE_ARGS = frozenset({"run_dir", "export_csv"})


def _estimate(messages: list[dict], tools: list[dict], max_output: int) -> Allocation:
    # Count UTF-8 bytes rather than assume a token/character ratio for an unknown tokenizer.
    size = len(json.dumps([messages, tools], ensure_ascii=False).encode())
    return Allocation(tokens=size + max_output, requests=1)


def _refetch(raw: dict | None, request: ModelRequest) -> RefetchRequest | None:
    if raw is None:
        return None
    need_id, port, reason = (raw[key] for key in ("need_id", "port", "reason"))
    if not all(isinstance(value, str) and value.strip() for value in (need_id, port, reason)):
        raise ValueError("Refetch requires a need, port and reason")
    selector = dict(raw["selector"])
    for key in ("as_of", "start", "end"):
        if selector.get(key) is not None:
            selector[key] = datetime.fromisoformat(selector[key])
    fields = dict(
        node_id=request.node.node_id, need_id=need_id, port=port, reason=reason,
        selector=RefetchSelector(**selector),
    )
    if "arguments" not in raw:
        return RefetchRequest(**fields)
    arguments = raw["arguments"]
    if not isinstance(arguments, dict):
        raise ValueError("Refetch tool arguments must be an object")
    _digest(arguments)
    return ToolRefetchRequest(**fields, arguments=MappingProxyType(arguments))


def _response(content: str | None, used: Allocation, request: ModelRequest) -> ModelResponse:
    try:
        raw = json.loads(content or "")
        if request.node.kind is NodeKind.COLLECT and isinstance(raw, dict):
            return ModelResponse(used=used)
        refetch = _refetch(raw.get("refetch"), request)
        claims = tuple(Claim(side=request.side, **entry) for entry in raw.get("claims", ()))
        if request.side is not None:
            rebuttals = tuple(Rebuttal(side=request.side, **entry) for entry in raw.get("rebuttals", ()))
            return ModelResponse(used=used, speech=DebateSpeech(claims=claims, rebuttals=rebuttals, refetch=refetch))
        outputs = {}
        for name, value in raw.get("outputs", {}).items():
            evidence_ids = value["evidence_ids"]
            if not isinstance(evidence_ids, list) or not all(isinstance(item, str) for item in evidence_ids):
                raise ValueError("Desk citations must be a list of evidence IDs")
            outputs[name] = CitedText(text=value["text"], evidence_ids=tuple(evidence_ids))
        if not outputs and not claims and refetch is None and request.node.mode != "requested_calculation":
            raise ValueError("Desk model response has no output, claim or refetch")
        return ModelResponse(used=used, outputs=outputs, claims=claims, refetch=refetch)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("Desk model returned an invalid response object") from exc


class ProviderModelClient:
    """Offer only the node's tools and account for each provider submission.

    Args:
        registry: Run-local registry with the caller's tool policy.
        snapshot: Optional pinned provider configuration.
    """

    def __init__(self, registry: ToolRegistry, *, snapshot: ProviderConfig | None = None) -> None:
        self.registry = registry
        self.snapshot = snapshot or resolve_config()
        if self.snapshot.provider in _UNSUPPORTED_PROVIDERS:
            raise ValueError(f"Desk does not support the {self.snapshot.provider} provider. Select a bounded provider.")
        if self.snapshot.backend not in _BOUNDED_BACKENDS:
            raise ValueError("This provider has no supported Desk output-token limit")
        options = self.snapshot.options
        self.max_output = (
            options.anthropic_max_tokens if self.snapshot.backend == "anthropic" else options.langchain_max_tokens
        )

    def _tools(self, request: ModelRequest) -> list[dict]:
        schemas = [
            tool.to_openai_schema() for name in sorted(request.tools)
            if (tool := self.registry.get(name)) is not None and not self.registry.policy.denies(name)
        ]
        for schema in schemas:
            function = schema["function"]
            name = function["name"]
            params = function["parameters"]
            if request.node.kind is NodeKind.COLLECT:
                properties = {key: value for key, value in params["properties"].items()
                              if key not in _RESEARCH_WORKSPACE_ARGS}
                function["parameters"] = {
                    **params, "properties": {**properties, "need_id": {"type": "string"}},
                    "required": [*params.get("required", ()), "need_id"],
                }
            elif name in COMPUTE_TOOLS:
                properties = {key: value for key, value in params["properties"].items() if key != "run_dir"}
                if name != "write_file":
                    properties["evidence_ids"] = {
                        "type": "array", "items": {"type": "string"},
                        "description": "Visible evidence IDs used as calculation inputs.",
                    }
                function["parameters"] = {
                    **params, "properties": properties,
                    "required": [key for key in params.get("required", ()) if key != "run_dir"],
                }
                if name == "write_file":
                    function["description"] = "Write UTF-8 config.json or code/signal_engine.py in your compute directory."
                elif name == "backtest":
                    function["description"] += (
                        " The coordinator supplies the directory and freezes your cited market observations."
                    )
        return schemas

    def estimate(self, request: ModelRequest) -> Allocation:
        """Estimate the first provider submission.

        Args:
            request: Exact Desk prompts and offered tools.

        Returns:
            An input estimate and output allowance for one submission.
        """
        # The managed runner supplies the tighter node or seat budget on actual submission.
        max_output = self.max_output or DEFAULT_BUDGET_PROFILE.role.tokens
        return _estimate(self._messages(request), self._tools(request), max_output)

    def complete(
        self, request: ModelRequest, *, deadline: float | None = None, max_output: int | None = None,
        submit: _Submit | None = None, check_cancel: Callable[[], None] | None = None,
    ) -> ModelResponse:
        """Run a node conversation under the Desk runner's admission control.

        Args:
            request: Pinned invocation containing the only eligible tools.
            deadline: Absolute monotonic time at which this invocation expires.
            max_output: Output token allowance before applying the provider configuration.
            submit: Runner callback that reserves, submits, and settles one provider call.
            check_cancel: Runner callback that raises when a stop is requested.

        Returns:
            Structured response with measured usage across completed provider calls.

        Raises:
            ValueError: If called without runner admission or with an invalid model response.
            PermissionError: If the response requests a tool outside the node's domain.
            TimeoutError: If the deadline has expired.
        """
        if deadline is None or max_output is None or submit is None or check_cancel is None:
            raise ValueError("ProviderModelClient requires Desk admission control")
        max_output = min(max_output, self.max_output) if self.max_output is not None else max_output
        messages = self._messages(request)
        tools = self._tools(request)
        allowed = {schema["function"]["name"] for schema in tools}
        tokens = requests = 0
        seen_ids: set[str] = set()
        while True:
            check_cancel()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("Desk model deadline reached")
            options = self.snapshot.options.model_copy(update={
                "timeout_seconds": min(ceil(remaining), self.snapshot.options.timeout_seconds),
                "max_retries": 0,
                "langchain_max_tokens": max_output,
                "anthropic_max_tokens": max_output,
            })
            model = ChatLLM(policy=self.registry.policy, snapshot=replace(self.snapshot, options=options))
            try:
                response = submit(_estimate(messages, tools, max_output), lambda: model.chat(messages, tools=tools))
            finally:
                model.close()
            usage = _normalize_llm_usage(response.usage_metadata)
            if usage is None:
                raise ValueError("Desk model response has no provider usage")
            tokens += usage["total_tokens"]
            requests += 1
            check_cancel()
            if monotonic() >= deadline:
                raise TimeoutError("Desk model deadline reached")
            if not response.tool_calls:
                return _response(response.content, Allocation(tokens=tokens, requests=requests), request)
            issued = set()
            calls = []
            for call in response.tool_calls:
                if request.node.kind is not NodeKind.COLLECT and (
                    call.name not in allowed or self.registry.policy.denies(call.name)
                ):
                    raise PermissionError("Desk model requested a tool outside this node's domain")
                if not call.id or call.id in seen_ids or call.id in issued:
                    raise ValueError("Desk model returned missing or repeated tool call IDs")
                issued.add(call.id)
                calls.append({
                    "id": call.id, "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(call.arguments, ensure_ascii=False)},
                    **({"extra_content": call.extra_content} if call.extra_content else {}),
                })
            seen_ids.update(issued)
            message = assistant_message({
                "content": response.content or "", "tool_calls": calls,
                "reasoning_content": response.reasoning_content, "provider_items": response.provider_items,
            })
            messages.append(attach_tool_call_thought_signatures(message, response.tool_calls))
            for call in response.tool_calls:
                check_cancel()
                if monotonic() >= deadline:
                    raise TimeoutError("Desk tool deadline reached")
                content = request.execute_tool(call.name, call.arguments) if request.execute_tool else None
                if content is None:
                    if call.name not in allowed or self.registry.policy.denies(call.name):
                        content = json.dumps({"status": "error", "error": "Tool is not available for this need"})
                    else:
                        content = self.registry.execute(call.name, call.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": truncate_tool_result(content)})

    def _messages(self, request: ModelRequest) -> list[dict]:
        system = _COLLECT_SYSTEM if request.node.kind is NodeKind.COLLECT else _SYSTEM
        return [{"role": "system", "content": system}, {"role": "user", "content": request.prompt}]
