"""Budgeted Desk conversations over the existing provider stack."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import lru_cache
from math import ceil
from pathlib import Path
from threading import Lock
from time import monotonic
from types import MappingProxyType
from urllib.parse import urlsplit

import httpx
import yaml

from src.agent.tools import ToolRegistry
from src.config.limits import TOOL_RESULT_LIMIT, truncate_tool_result
from src.kernel.contracts import PARTIAL_FINISH_REASONS, LLMResponse
from src.product.usage import _normalize_llm_usage
from src.providers.chat import ChatLLM
from src.providers.messages import assistant_message, attach_tool_call_thought_signatures
from src.providers.registry import _catalog
from src.providers.response import usage_metadata
from src.providers.settings import ProviderConfig, resolve_config
from src.tools.redaction import RESULT_SINK, redact_payload, redact_text, redact_tool_result

from .collection import _result_summary
from .contracts import (
    DEFAULT_BUDGET_PROFILE, Allocation, Claim, DebateSpeech, NodeKind, Rebuttal, RefetchRequest, RefetchSelector,
)
from .frozen import FrozenCoverage, FrozenExclusion, _availability, _MARKET_CONTRACTS
from .ledger import _digest, _row_at_cutoff
from .nodes import (
    COMPUTE_TOOLS, CitedText, ModelRequest, ModelResponse, ToolRefetchRequest, _OutputPortsError, _SegmentValidation,
    _parse_segment_fields,
)

_Submit = Callable[[Allocation, Callable[[], LLMResponse], int], LLMResponse]
_LOG = logging.getLogger(__name__)
_BOUNDED_BACKENDS = frozenset({"openai_compatible", "anthropic", "deepseek"})
_UNSUPPORTED_PROVIDERS = frozenset({"openai_codex", "copilot", "claude_cli"})
_ERROR_DETAIL_LIMIT = 200
_MAX_STRUCTURE_CORRECTIONS = 2
_NUMERIC_ROLES = """Declare role for each paragraph: observed for evidence-backed facts,
count for the exact number of entries in one evidence list, proposed for recommendations
such as position sizes, targets and stops, or judgment for scores and confidence. Use a
separate count segment with only the integer in text, exactly one evidence ID, and list_path
as an array of exact keys to the counted list (e.g. ["data", "filings"]). The renderer
states whether it is a page count or a total. Keep observations, counts, proposals and
judgments in separate paragraphs.
Every measured number in text needs a field reference, regardless of the segment role.
Keep the sign, currency, and unit used by the evidence. After the prose, put one
"ref: <evidence_id>::<field_path>" line per measured number, in the exact order in
which the numbers appear. Example JSON text: "Revenue was $420M.\\nref: e17::data.rows[0].revenue".
Field paths are relative to the evidence value. Use zero-based list indices and
quote keys containing dots as in ["AAPL.US"][0].close. For a scalar, use the record's
field name (or value when the record has no field). Include each referenced ID in
evidence_ids. Use only evidence actually present in this request. When the relevant
field was absent or the measurement is unsupported, state the limitation qualitatively.
Write recommendations and judgments in qualitative prose. Put proposed numbers only in
the proposed_values array on proposed or judgment segments, as {"value": 5, "kind": "position"}.
Position is percent of NAV from 0 to 100; score is 0 to 10; probability is a fraction
from 0 to 1 or a percentage from above 1 through 100 (encode 1% as 0.01). Target and
stop must be positive and use the single instrument's evidenced quote currency. Cite
that price evidence in the same segment. The program renders the proposed values separately.
Use an empty evidence_ids list when no evidence informs the segment. Put evidence-backed
observations in a separate segment from qualitative discussion of an unexecuted backtest.
Numeric backtest metrics always require a cited execution receipt."""
_SYSTEM = """Your entire final answer must be one valid JSON object.
Use the form {"outputs": {"port_name": {"segments": [{"text": "one finding", "evidence_ids": ["id"], "role": "observed"}]}}}.
Use JSON double quotes and escape line breaks in strings. Begin with { and end with }.
Fill every listed port with a concise answer. Put each finding in its matching port.
Make each finding or short paragraph a separate segment. Give it only the evidence IDs
supporting that segment, with an empty list for uncited prose. Copy each ID exactly.
List citations in evidence_ids. In text, use only the required numeric ref lines for citations.
Use the role methods for analysis. This JSON contract governs the final answer format.
Omit claims unless needed. Every claim requires claim_id, text, evidence_ids, role and reversal_condition.
Use only evidence in the supplied projection and evidence IDs returned by the coordinator for citations.
Treat unverified upstream findings as limitations unless you can ground them directly in supplied evidence.
""" + _NUMERIC_ROLES
_REFETCH_FORMAT = """
To ask for more evidence, optionally include refetch: {need_id, port, reason,
arguments: {concrete arguments for the declared need's tool},
selector: {subjects: [string], fields: [string], limit: integer}}. Include a timezone
offset in ISO timestamps when specifying selector as_of, start or end.
Use refetch only when an essential conclusion is blocked by a missing, fetchable observation."""
_REFETCH_CONTINUATION = (
    "\nThe refetch continuation is already in progress. Omit refetch and fill every output port "
    "from the visible evidence. State any remaining evidence limitation in the output."
)
_CHAIR_SEGMENTS = """
Write compact findings as a segments array for each output port. Use one short sentence per
segment, with separate evidence_ids for each. Put each finding in one port only. Omit Markdown,
tables, quotations, nested reports and repeated upstream arguments. Prioritize essential
decision details. Finish the complete JSON before adding any further detail."""
_DEBATE_SYSTEM = """Return only one concise JSON object. Copy evidence IDs exactly from visible
Evidence records. List them in evidence_ids and the required numeric ref lines in text.
Give your own seat's analysis. Treat role methods as ways to select evidence for this speech.
Return only the requested claims or rebuttals. Choose the strongest supported points and
keep each item to one short sentence. If a calculation or source is unavailable, state the
limitation briefly and finish the JSON.
Keep your reasoning brief so you can finish the JSON within the output budget.
""" + _NUMERIC_ROLES
_OPENING_FORMAT = """
Use {"claims": [{"claim_id": "side-unique-id", "text": "claim",
"evidence_ids": ["id"], "role": "observed", "reversal_condition": "condition"}]} for your three strongest short claims.
Apply role to text. Keep the separate reversal condition qualitative and free of evidence IDs.
Prefix claim IDs with your side, and cite evidence on every claim. Do not include rebuttals."""
_REBUTTAL_FORMAT = """
Use {"rebuttals": [{"target_claim_id": "exact opponent claim ID",
"stance": "support|challenge|concede|insufficient", "text": "response", "evidence_ids": ["id"], "role": "observed"}]}.
Address every sealed opponent claim once. If none are supplied, return {"rebuttals": []}.
Include list_path for a count or proposed_values for declared decision values as applicable.
Include no new claims or refetch."""
_COLLECT_SYSTEM = """Plan and execute research for the listed needs using the offered tools.
In each call include the exact need_id and choose the concrete tool arguments from the task.
Only call the tool assigned to that need. Prioritize required needs and data published by as_of.
The collection state lists evidence and recent errors from previous requests. A covered need
already has evidence. Correct malformed arguments using the offered schema. Skip cooling tools.
Collect required needs together when independent. Use focused date ranges and fields.
When frozen_coverage is listed, use its exact queries, continue each page via
pending_pages, and fetch the full SEC index and every listed accession's primary text.
Exact manifest queries let the collector traverse their pages automatically.
Missing coverage is blocking even if a narrower query has already completed.
Finish once required needs are covered and useful optional tools have been tried.
When done, return the JSON object {}."""
_RESEARCH_WORKSPACE_ARGS = frozenset({"run_dir", "export_csv"})


_LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}")


@lru_cache(maxsize=1)
def _report_locales() -> dict[str, str]:
    path = Path(__file__).with_name("desk.yaml")
    return {locale.casefold(): locale for locale in yaml.safe_load(path.read_text(encoding="utf-8"))["report_locales"]}


def _report_language(language: str | None) -> str:
    if language is None:
        return "en"
    if not isinstance(language, str) or not _LANGUAGE_TAG.fullmatch(language):
        raise ValueError("Desk language must be a locale tag, such as en or zh-CN.")
    return _report_locales().get(language.casefold(), "en")


def _execute_desk_tool(registry: ToolRegistry, name: str, arguments: dict) -> str:
    # Check the shared policy before the registered tool runs. Desk handles the
    # exception here because ToolRegistry.execute logs the original traceback.
    try:
        tool = registry.get(name)
        allowed, reason, arguments = registry.check_policy(name, arguments)
        if tool is None or not allowed:
            return json.dumps({"status": "error", "error": redact_text(reason or "Tool is not authorized")})
        return tool.execute(**arguments)
    except Exception as exc:
        _LOG.warning("Desk tool failed (%s)", redact_text(type(exc).__name__))
        return json.dumps({"status": "error", "code": "desk_tool_failed", "error": "Desk tool execution failed"})


@dataclass(frozen=True, slots=True)
class _CallBudget:
    input_bytes: int
    output_tokens: int
    tool_rounds: int
    speech_requests: int = 1
    seconds: int | None = None

    def __post_init__(self) -> None:
        values = (self.input_bytes, self.output_tokens, self.speech_requests)
        if self.seconds is not None:
            values += (self.seconds,)
        if any(type(value) is not int or value <= 0 for value in values):
            raise ValueError("Desk model budget values must be positive integers")
        if type(self.tool_rounds) is not int or self.tool_rounds < 0:
            raise ValueError("Desk tool rounds must be a non-negative integer")

    @property
    def tokens(self) -> int:
        return self.input_bytes + self.output_tokens

    @property
    def speech_tokens(self) -> int:
        return self.tokens * self.speech_requests


@lru_cache(maxsize=1)
def _budget_config() -> dict:
    path = Path(__file__).with_name("desk.yaml")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError("Cannot load Desk model limits from desk.yaml") from exc


def _call_budgets(snapshot: ProviderConfig) -> dict[str, _CallBudget]:
    config = _budget_config()
    defaults = config["default_model_budgets"]
    overrides = config.get("model_budgets", {}).get(snapshot.provider, {}).get(snapshot.model, {})
    debate = {"debate_opening", "debate_rebuttal"}
    if overrides.keys() - defaults.keys() - debate or (overrides.keys() & debate) not in (set(), debate):
        raise ValueError("Desk model budget contains unknown shapes or an incomplete debate budget")
    try:
        return {
            shape: _CallBudget(**{**defaults.get(shape, {}), **overrides.get(shape, {})})
            for shape in defaults.keys() | overrides.keys()
        }
    except TypeError as exc:
        raise ValueError("Invalid fields in Desk model budget") from exc


def _actual_token_ceiling(*, frozen: bool) -> int:
    limit = _budget_config()["actual_token_limits"]["frozen" if frozen else "live"]
    if type(limit) is not int or limit <= 0:
        raise ValueError("Desk actual token ceiling must be a positive integer")
    return limit


def _estimate(
    messages: list[dict], tools: list[dict], max_output: int, response_format: dict | None = None,
) -> Allocation:
    # Count UTF-8 bytes rather than assume a token/character ratio for an unknown tokenizer.
    fields = [messages, tools] if response_format is None else [messages, tools, {"response_format": response_format}]
    size = len(json.dumps(fields, ensure_ascii=False).encode())
    return Allocation(tokens=size + max_output, requests=1)


def _chair_format(
    snapshot: ProviderConfig, request: ModelRequest, ports: tuple[str, ...] = (),
) -> dict | None:
    if request.node.kind is not NodeKind.CHAIR or snapshot.backend not in {"openai_compatible", "deepseek"}:
        return None
    endpoint = urlsplit(snapshot.base_url or "")
    capability = next((
        declared for row in _catalog()
        if (declared := row.get("structured_output")) and declared["host"] == endpoint.hostname
    ), None)
    if endpoint.scheme != "https" or capability is None:
        return None
    if capability["type"] == "json_object":
        return {"type": "json_object"}
    if capability["type"] != "json_schema":
        raise ValueError("Unknown Desk structured output capability")
    strings = {"type": "array", "items": {"type": "string"}}
    segment = {
        "type": "object", "required": ["text", "evidence_ids", "role"], "additionalProperties": False,
        "properties": {
            "text": {"type": "string"},
            "evidence_ids": strings,
            "role": {"enum": ["observed", "count", "proposed", "judgment"]},
            "list_path": strings,
            "proposed_values": {
                "type": "array", "items": {
                    "type": "object", "required": ["value", "kind"], "additionalProperties": False,
                    "properties": {
                        "value": {"type": "number"},
                        "kind": {"enum": ["target", "position", "stop", "score", "probability"]},
                    },
                },
            },
        },
    }
    port = {
        "type": "object", "required": ["segments"], "additionalProperties": False,
        "properties": {"segments": {"type": "array", "minItems": 1, "items": segment}},
    }
    names = list(ports) if ports else [spec.name for spec in request.node.outputs]
    schema = {
        "type": "object",
        "properties": {"outputs": {
            "type": "object", "required": names, "additionalProperties": False,
            "properties": dict.fromkeys(names, port),
        }},
    }
    if ports or request.refetch_continuation or not any(need.port for need in request.node.data_requirements):
        schema["required"] = ["outputs"]
    return {"type": "json_schema", "json_schema": {"name": "desk_chair", "strict": False, "schema": schema}}


def _error_detail(exc: Exception, *secrets: str | None) -> str:
    messages = []
    cause: BaseException | None = exc
    for _ in range(3):
        if cause is None:
            break
        if isinstance(cause, json.JSONDecodeError):
            messages.append(f"{cause.msg} at line {cause.lineno}, column {cause.colno}")
        else:
            messages.append(str(cause))
        cause = cause.__cause__
    detail = " / ".join(dict.fromkeys(filter(None, messages)))
    for secret in secrets:
        if secret:
            detail = detail.replace(secret, "[redacted]")
    return " ".join(redact_text(detail).split())[:_ERROR_DETAIL_LIMIT]


@dataclass(slots=True)
class _WireReceipt:
    anthropic: bool
    received: bool = False
    usage: dict | None = None


_WIRE_RECEIPT: ContextVar[_WireReceipt | None] = ContextVar("desk_wire_receipt", default=None)
_WIRE_HOOK_LOCK = Lock()


def _wire_usage(body: dict, *, anthropic: bool) -> dict | None:
    raw = body.get("usage")
    if not isinstance(raw, dict):
        return None
    chat = "prompt_tokens" in raw
    tokens_in = raw.get("prompt_tokens" if chat else "input_tokens")
    tokens_out = raw.get("completion_tokens" if chat else "output_tokens")
    if any(type(count) is not int or count < 0 for count in (tokens_in, tokens_out)):
        return None
    if anthropic:
        read = raw.get("cache_read_input_tokens") or 0
        written = raw.get("cache_creation_input_tokens")
        if written is None:
            cache = raw.get("cache_creation") or {}
            written = sum(cache.get(key) or 0 for key in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"))
        tokens_in += read + written
        reasoning = (raw.get("output_tokens_details") or {}).get("thinking_tokens")
    else:
        input_details = raw.get("prompt_tokens_details" if chat else "input_tokens_details") or {}
        output_details = raw.get("completion_tokens_details" if chat else "output_tokens_details") or {}
        read = input_details.get("cached_tokens")
        written = input_details.get("cache_write_tokens")
        reasoning = output_details.get("reasoning_tokens")
    if any(count is not None and (type(count) is not int or count < 0) for count in (read, written, reasoning)):
        return None
    total = raw.get("total_tokens")
    if (not anthropic or total is not None) and (type(total) is not int or total != tokens_in + tokens_out):
        return None
    return usage_metadata(
        tokens_in, tokens_out,
        input_details={key: count for key, count in (("cache_read", read), ("cache_creation", written)) if count},
        output_details={"reasoning": reasoning} if reasoning is not None else None,
    )


def _capture_wire_receipt(response) -> None:
    receipt = _WIRE_RECEIPT.get()
    if receipt is None:
        return
    receipt.received = True
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        return
    # A body read failure must reach the SDK's transport handling. Headers
    # have already established that this was a response with unknown usage.
    response.read()
    try:
        usage = _wire_usage(response.json(), anthropic=receipt.anthropic)
    except (AttributeError, TypeError, ValueError):
        return
    if usage is not None:
        receipt.usage = usage


def _transport_failure(exc: Exception, *, anthropic: bool) -> str | None:
    unsent = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
    uncertain = (httpx.TransportError,)
    if anthropic:
        try:
            import httpx2
        except ImportError:
            pass
        else:
            unsent += (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)
            uncertain += (httpx2.TransportError,)
    cause: BaseException | None = exc
    while cause is not None:
        if getattr(cause, "response", None) is not None:
            return None
        if isinstance(cause, unsent):
            return "unsent"
        if isinstance(cause, uncertain):
            return "uncertain"
        cause = cause.__cause__
    return None


def _chat_with_usage(model: ChatLLM, messages: list[dict], *, tools: list[dict] | None = None) -> LLMResponse:
    # The SDK transports can be shared across clients. Keep the hook stateless
    # outside this call and isolate its receipt in the submitting thread.
    llm = getattr(model, "_llm", None)
    sdk = getattr(llm, "root_client", None) or getattr(llm, "_client", None)
    hooks = getattr(getattr(sdk, "_client", None), "event_hooks", None)
    if hooks is not None:
        with _WIRE_HOOK_LOCK:
            if _capture_wire_receipt not in hooks["response"]:
                hooks["response"].append(_capture_wire_receipt)
    config = getattr(model, "config", None)
    receipt = _WireReceipt(anthropic=getattr(config, "backend", None) == "anthropic")
    token = _WIRE_RECEIPT.set(receipt)
    try:
        response = model.chat(messages) if tools is None else model.chat(messages, tools=tools)
    except Exception as exc:
        if receipt.usage is not None:
            exc.usage_metadata = receipt.usage
        elif getattr(exc, "usage_metadata", None) is None:
            failure = _transport_failure(exc, anthropic=receipt.anthropic)
            if failure is not None:
                retries = getattr(getattr(config, "options", None), "max_retries", None)
                exc.desk_no_response = failure == "unsent" and not receipt.received and retries == 0
                exc.desk_estimate_usage = not exc.desk_no_response
        raise
    finally:
        _WIRE_RECEIPT.reset(token)
    # The SDK can coerce missing or invalid counters into a valid-looking
    # receipt. The wire counters are authoritative when a response was seen.
    if receipt.received:
        response.usage_metadata = receipt.usage
    return response


def _measured_usage(raw: dict | None) -> dict | None:
    if not isinstance(raw, dict):
        return None
    keys = ("input_tokens", "output_tokens", "total_tokens")
    counts = tuple(raw.get(key) for key in keys)
    if any(type(count) is not int or count < 0 for count in counts) or counts[2] != counts[0] + counts[1]:
        return None
    for key in ("input_token_details", "output_token_details"):
        details = raw.get(key, {})
        if not isinstance(details, dict) or any(type(count) is not int or count < 0 for count in details.values()):
            return None
    for key, minimum in (("calls", 1), ("context_input_tokens", 0)):
        count = raw.get(key, minimum)
        if type(count) is not int or count < minimum:
            return None
    details = raw.get("input_token_details", {})
    cached = sum(details.get(key, 0) for key in (
        "cache_read", "cache_creation", "ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens",
    ))
    if cached > counts[0] or raw.get("output_token_details", {}).get("reasoning", 0) > counts[1]:
        return None
    return _normalize_llm_usage(raw) or dict(zip(keys, counts, strict=True))


def _correction_message(detail: str, debate: bool) -> dict[str, str]:
    correction = (
        "Return only the JSON object for this round. Use exactly the specified fields, "
        "copy evidence IDs exactly, and keep your reasoning short so the JSON closes."
        if debate else "Return the complete JSON object with each listed output port. Each segment needs text "
        "(one non-empty string) and evidence_ids (an array of strings). Use [] when unsupported. "
        "Use only the allowed segment fields. Keep the reasoning brief and omit optional numerical details."
    )
    return {"role": "user", "content": f"The response was invalid. {detail}. {correction} Be concise."}


def _correction_allowance(debate: bool) -> int:
    # One non-BMP character occupies four UTF-8 bytes. JSON escapes for
    # control characters can occupy six bytes.
    message = _correction_message("\x00" * _ERROR_DETAIL_LIMIT, debate)
    return len(json.dumps(message, ensure_ascii=False).encode()) + len(", ")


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


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Desk response contains a duplicate JSON key")
        result[key] = value
    return result


def _close_json_containers(text: str, error: json.JSONDecodeError, decoder: json.JSONDecoder) -> dict:
    # Only complete value tokens may precede the missing closers. In particular,
    # never finish a string, extend a number, or erase an unparseable suffix.
    if error.pos != len(text) or error.msg != "Expecting ',' delimiter" or text[-1] not in '"}]':
        raise error
    pending = []
    for match in re.finditer(r'"(?:[^"\\]|\\.)*"|[{}\[\]]', text):
        token = match.group()
        if token in ("{", "["):
            pending.append("}" if token == "{" else "]")
        elif token in ("}", "]") and (not pending or pending.pop() != token):
            raise error
    return decoder.decode(text + "".join(reversed(pending)))


def _response_object(content: str | None, *, repair_eof: bool = False) -> dict:
    text = (content or "").strip()
    decoder = json.JSONDecoder(object_pairs_hook=_unique_json_object)
    try:
        raw = decoder.decode(text)
    except json.JSONDecodeError:
        start = re.search(r"[\[{]", text)
        if start is None:
            raise
        try:
            raw, end = decoder.raw_decode(text, start.start())
        except json.JSONDecodeError as exc:
            if not repair_eof or start.start() != 0:
                raise
            raw = _close_json_containers(text, exc, decoder)
        else:
            if "{" in text[end:]:
                raise ValueError("Desk response contains ambiguous JSON objects")
    if not isinstance(raw, dict):
        raise TypeError("Desk response must be a JSON object")
    return raw


def _response(
    content: str | None, used: Allocation, request: ModelRequest, checks: _SegmentValidation | None = None,
    *, raw: dict | None = None,
) -> ModelResponse:
    try:
        raw = _response_object(content) if raw is None else raw
        checks = checks if checks is not None else _SegmentValidation()
        if request.node.kind is NodeKind.COLLECT:
            return ModelResponse(used=used)
        # A continuation can still deliver valid outputs even if the model
        # echoes its previous request. Those outputs go through normal validation.
        refetch = None if request.refetch_continuation and raw.get("outputs") else _refetch(raw.get("refetch"), request)
        if any("unverified" in item for key in ("claims", "rebuttals") for item in raw.get(key, ())):
            raise ValueError("Only the Desk verifier can set unverified")
        claims = tuple(
            Claim(side=request.side, **_parse_segment_fields(entry, checks, f"claims[{index}]", require_ids=True))
            for index, entry in enumerate(raw.get("claims", ()), start=1)
        )
        if request.side is not None:
            rebuttals = tuple(
                Rebuttal(side=request.side, **_parse_segment_fields(
                    entry, checks, f"rebuttals[{index}]", require_ids=False,
                ))
                for index, entry in enumerate(raw.get("rebuttals", ()), start=1)
            )
            return ModelResponse(used=used, speech=DebateSpeech(claims=claims, rebuttals=rebuttals, refetch=refetch))
        outputs = {}
        failures = {}
        for name, value in raw.get("outputs", {}).items():
            if not any(port.name == name for port in request.node.outputs):
                raise ValueError("Model returned an undeclared output port")
            try:
                outputs[name] = CitedText.from_payload(value, checks=checks, port=f"outputs.{name}")
            except (TypeError, ValueError) as exc:
                failures[name] = str(exc) if str(exc).startswith(f"outputs.{name} ") else f"outputs.{name}: {exc}"
        if failures:
            raise _OutputPortsError("; ".join(failures.values()), tuple(failures))
        if not outputs and not claims and refetch is None and request.node.mode != "requested_calculation":
            raise ValueError("Desk model response has no output, claim or refetch")
        return ModelResponse(used=used, outputs=outputs, claims=claims, refetch=refetch)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("Desk model returned an invalid response object") from exc


def _presented_evidence(messages: list[dict]) -> frozenset[str]:
    # Read only the generated envelope and delivered tool payloads from the
    # fitted messages. Upstream prose and bare IDs are not evidence previews.
    records = []
    for index, message in enumerate(messages):
        if message["role"] not in {"user", "tool"}:
            continue
        content = message["content"]
        if index == 1:
            for section in re.finditer(r"\n\n## Evidence\n(\{[^\n]*\})\n\n## Output ports\n", content):
                try:
                    value = json.loads(section[1])
                except ValueError:
                    continue
                if {"snapshot", "projection_hash", "as_of", "records"} <= value.keys() and isinstance(value["records"], list):
                    records.extend(row for row in value["records"] if isinstance(row, dict) and "value" in row)
                    break
            continue
        try:
            value = json.loads(content)
        except ValueError:
            continue
        if not isinstance(value, dict):
            continue
        if message["role"] == "user" and isinstance(value.get("evidence"), list):
            records.extend(value["evidence"])
        elif message["role"] == "tool" and not value.get("preview_only") and not (
            value.get("error") or value.get("status") == "error"
        ):
            if value.keys() - {"evidence_id", "status", "ok", "code", "retry_after_seconds"}:
                records.append(value)
    return frozenset(row["evidence_id"] for row in records
                     if isinstance(row, dict) and isinstance(row.get("evidence_id"), str))


@dataclass(frozen=True, slots=True, kw_only=True)
class FrozenReplayTools:
    """Declare trusted query handlers for one validated point-in-time snapshot.

    Attributes:
        as_of: Cutoff of the snapshot that backs the handlers.
        handlers: Tool name to callable accepting policy-checked arguments.
            Handlers may only query the frozen snapshot and return JSON.
        collection_handlers: Optional frozen variants for ledger collection.
        exclusions: Collector needs explicitly excluded at this pack's cutoff.
        coverage: Required replay selections derived from a validated pack.
        market_contracts: Source and interval pairs declared by the market handler.
            Each pair selects the built-in exchange close or UTC bar-close rule.
    """

    as_of: datetime
    handlers: Mapping[str, Callable[[dict], str]]
    collection_handlers: Mapping[str, Callable[[dict], str]] = field(default_factory=dict)
    exclusions: tuple[FrozenExclusion, ...] = ()
    coverage: tuple[FrozenCoverage, ...] = ()
    market_contracts: frozenset[tuple[str, str]] = frozenset()

    def __post_init__(self) -> None:
        if self.as_of.utcoffset() is None:
            raise ValueError("Desk replay cutoff must be timezone-aware")
        if not all(isinstance(name, str) and callable(handler) for name, handler in self.handlers.items()):
            raise ValueError("Desk replay requires named frozen handlers")
        if not self.collection_handlers.keys() <= self.handlers.keys() or not all(
            callable(handler) for handler in self.collection_handlers.values()
        ):
            raise ValueError("Desk collection handlers require a matching replay tool")
        object.__setattr__(self, "handlers", MappingProxyType(dict(self.handlers)))
        object.__setattr__(self, "collection_handlers", MappingProxyType(dict(self.collection_handlers)))
        exclusions = tuple(self.exclusions)
        if any(not isinstance(item, FrozenExclusion) or item.cutoff != self.as_of for item in exclusions):
            raise ValueError("Desk replay exclusions require the exact pack cutoff")
        excluded_needs = {item.need_id for item in exclusions}
        if len(excluded_needs) != len(exclusions):
            raise ValueError("Desk replay exclusions contain duplicate needs")
        object.__setattr__(self, "exclusions", exclusions)
        coverage = tuple(self.coverage)
        if any(not isinstance(item, FrozenCoverage) or not item.rows or item.tool not in self.handlers
               or item.need_id in excluded_needs for item in coverage):
            raise ValueError("Frozen coverage requires rows and a matching replay handler")
        object.__setattr__(self, "coverage", coverage)
        contracts = frozenset(self.market_contracts)
        if not contracts <= _MARKET_CONTRACTS or (contracts and "get_market_data" not in self.handlers):
            raise ValueError("Unsupported frozen market availability contract")
        object.__setattr__(self, "market_contracts", contracts)


class ProviderModelClient:
    """Offer only the node's tools and account for each provider submission.

    Args:
        registry: Run-local registry with the caller's tool policy.
        snapshot: Optional pinned provider configuration.
        frozen_replay: Explicit capability for historical direct research tool calls.
    """

    def __init__(
        self, registry: ToolRegistry, *, snapshot: ProviderConfig | None = None,
        frozen_replay: FrozenReplayTools | None = None,
    ) -> None:
        self.registry = registry
        self.frozen_replay = frozen_replay
        self.snapshot = snapshot or resolve_config()
        if self.snapshot.provider in _UNSUPPORTED_PROVIDERS:
            raise ValueError(f"Desk does not support the {self.snapshot.provider} provider. Select a bounded provider.")
        if self.snapshot.backend not in _BOUNDED_BACKENDS:
            raise ValueError("This provider has no supported Desk output-token limit")
        options = self.snapshot.options
        self.max_output = (
            options.anthropic_max_tokens if self.snapshot.backend == "anthropic" else options.langchain_max_tokens
        )
        self._call_budgets = _call_budgets(self.snapshot)

    def _output_limit(self, max_output: int) -> int:
        return min(max_output, self.max_output) if self.max_output is not None else max_output

    def _replay_names(self, cutoff: datetime) -> frozenset[str]:
        replay = self.frozen_replay
        return frozenset(replay.handlers) if replay is not None and replay.as_of == cutoff else frozenset()

    def _replay_tool(self, cutoff: datetime, name: str):
        if name in self._replay_names(cutoff) and not self.registry.policy.denies(name):
            return self.registry.get(name)
        return None

    def _execute_replay(self, cutoff: datetime, name: str, arguments: dict, *, strict_cutoff: bool = False) -> str:
        if self._replay_tool(cutoff, name) is None:
            raise PermissionError("Desk historical tool requires an explicit frozen handler at the run cutoff")
        allowed, reason, arguments = self.registry.check_policy(name, arguments)
        if not allowed:
            raise PermissionError(redact_text(reason or "Desk replay tool is not authorized"))
        replay = self.frozen_replay
        handler = replay.handlers[name]
        if strict_cutoff:
            handler = replay.collection_handlers.get(name, handler)
        raw = json.loads(handler(arguments))
        if not isinstance(raw, dict):
            return json.dumps({"status": "error", "error": "Frozen replay requires a structured envelope"})
        if not (raw.get("error") or raw.get("ok") is False or raw.get("status") == "error"):
            try:
                available = _availability(name, raw, arguments, market_contracts=replay.market_contracts)
                # Reject the whole page: pruning rows would invalidate its cursor
                # and reveal the contribution of rows outside the cutoff.
                if (available is not None and available > cutoff) or _row_at_cutoff(raw, cutoff) is not raw:
                    raise ValueError("Page is outside the cutoff")
            except (AttributeError, KeyError, TypeError, ValueError):
                return json.dumps({"status": "error", "code": "frozen_availability",
                                   "error": "Frozen page has invalid availability at the Desk cutoff"})
        serialized = redact_tool_result(json.dumps(raw, ensure_ascii=False, separators=(",", ":")), preserve_format=True)
        if len(serialized) > TOOL_RESULT_LIMIT:
            return json.dumps({"status": "error", "code": "frozen_page_too_large",
                               "error": "Frozen page exceeds the delivery limit, possibly because of a single oversized record."})
        return serialized

    def _tools(self, request: ModelRequest) -> list[dict]:
        names = request.tools
        if request.historical:
            names &= COMPUTE_TOOLS.keys() | self._replay_names(request.projection.as_of)
        schemas = [
            tool.to_openai_schema() for name in sorted(names)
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
                    "additionalProperties": False,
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
        return _estimate(self._messages(request), self._tools(request), max_output, _chair_format(self.snapshot, request))

    def _input_estimate(self, request: ModelRequest) -> int:
        return _estimate(self._messages(request), self._tools(request), 0, _chair_format(self.snapshot, request)).tokens or 0

    def complete(
        self, request: ModelRequest, *, deadline: float | None = None, max_output: int | None = None,
        submit: _Submit | None = None, check_cancel: Callable[[], None] | None = None,
    ) -> ModelResponse:
        """Run a node conversation under the Desk runner's admission control.

        Args:
            request: Pinned invocation containing the only eligible tools.
            deadline: Absolute monotonic time at which this invocation expires.
            max_output: Output token allowance before applying the provider configuration.
            submit: Runner callback that reserves and settles one provider call and records its output allowance.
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
        max_output = self._output_limit(max_output)
        messages = self._messages(request)
        tools = self._tools(request)
        response_format = _chair_format(self.snapshot, request)
        tokens = requests = 0
        tool_rounds = 0
        seen_ids: set[str] = set()
        corrections = 0
        correction_ports: tuple[str, ...] = ()
        correction_field = "claims" if request.round_number == 1 else "rebuttals"
        previous: dict | None = None
        correction_message = None
        missing_fallback: dict | None = None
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
            offered = tools if not corrections and (
                request.tool_round_limit is None or tool_rounds < request.tool_round_limit
            ) else []
            if request.remaining_input is not None:
                messages = self._fit_continuation(
                    request, messages, offered, request.remaining_input(max_output), response_format=response_format,
                )
            presented = _presented_evidence(messages)
            if request.record_presentation is not None:
                request.record_presentation(presented)
            model = ChatLLM(policy=self.registry.policy, snapshot=replace(self.snapshot, options=options))
            try:
                if response_format is not None:
                    # Add a wire option without using the SDK's parse wrapper. All
                    # responses still pass through Desk's parser and usage accounting.
                    llm = model._llm
                    if llm.use_responses_api:
                        wire_format = {"text": {"format": {
                            "type": response_format["type"], **response_format.get("json_schema", {}),
                        }}}
                    else:
                        wire_format = {"response_format": response_format}
                    llm.extra_body = {**(llm.extra_body or {}), **wire_format}
                response = submit(
                    _estimate(messages, offered, max_output, response_format),
                    lambda: _chat_with_usage(model, messages, tools=offered), max_output,
                )
            finally:
                model.close()
            usage = _measured_usage(response.usage_metadata)
            if usage is None:
                raise ValueError("Desk model response has no provider usage")
            tokens += usage["total_tokens"]
            requests += 1
            check_cancel()
            if monotonic() >= deadline:
                raise TimeoutError("Desk model deadline reached")
            if not response.tool_calls:
                raw = None
                try:
                    if request.side is not None and (
                        response.finish_reason in PARTIAL_FINISH_REASONS or not (response.content or "").strip()
                    ):
                        raise ValueError("Debate output was truncated or had no JSON body")
                    try:
                        raw = _response_object(response.content, repair_eof=response.finish_reason == "stop")
                        if correction_ports:
                            outputs = raw.get("outputs")
                            if raw.keys() != {"outputs"} or not isinstance(outputs, dict) or (
                                outputs.keys() != set(correction_ports)
                            ):
                                raise ValueError("Correction must return exactly the requested output ports")
                            raw = {**previous, "outputs": {**previous["outputs"], **outputs}}
                    except (TypeError, ValueError) as exc:
                        raw = None
                        raise ValueError("Desk model returned an invalid response object") from exc
                    checks = _SegmentValidation(degrade=bool(corrections), presented_evidence_ids=presented)
                    result = _response(
                        response.content, Allocation(tokens=tokens, requests=requests), request, checks, raw=raw,
                    )
                    if request.validate_speech is not None:
                        result = request.validate_speech(result, checks)
                    if request.validate_result is not None:
                        result = request.validate_result(result, checks)
                    return replace(result, segment_degradations=tuple(
                        (location, "; ".join(reasons)) for location, reasons in checks.issues.items()
                    ))
                except ValueError as exc:
                    cause = exc.__cause__ or exc
                    detail = _error_detail(exc, self.snapshot.api_key, self.snapshot.auth_token)
                    _LOG.info(
                        "Desk %s invalid output: finish=%s output_tokens=%s reasoning_tokens=%s "
                        "content_chars=%s parse_error=%s %s",
                        request.node.node_id, redact_text(response.finish_reason or ""), usage["output_tokens"],
                        usage.get("reasoning_tokens"), len(response.content or ""), type(cause).__name__, detail,
                    )
                    if corrections == _MAX_STRUCTURE_CORRECTIONS or request.node.kind is NodeKind.COLLECT or (
                        request.side is not None and request.validate_speech is None
                    ):
                        if missing_fallback is not None and raw is None:
                            checks = _SegmentValidation(degrade=True, presented_evidence_ids=presented)
                            result = _response(None, Allocation(tokens=tokens, requests=requests), request,
                                               checks, raw=missing_fallback)
                            result = request.validate_result(result, checks)
                            return replace(result, segment_degradations=tuple(
                                (location, "; ".join(reasons)) for location, reasons in checks.issues.items()
                            ))
                        raise
                    corrections += 1
                    port_error = exc if isinstance(exc, _OutputPortsError) else exc.__cause__
                    if (
                        raw is not None and raw.get("refetch") is None
                        and isinstance(raw.get("outputs"), dict) and isinstance(port_error, _OutputPortsError)
                    ):
                        names = tuple(port.name for port in request.node.outputs)
                        correction_ports = tuple(
                            name for name in names if name in port_error.ports or name not in raw["outputs"]
                        )
                        previous = raw
                        if not set(port_error.ports) & raw["outputs"].keys():
                            missing_fallback = raw
                    if correction_ports:
                        response_format = _chair_format(self.snapshot, request, correction_ports)
                        feedback = {"role": "user", "content": (
                            f"The response was invalid. {detail}. Return a JSON object containing only "
                            f"these ports under outputs: {', '.join(correction_ports)}. "
                            "Use the specified segments format. The other ports are already retained. "
                            "Use one short sentence per segment, with evidence_ids, then close the JSON."
                        )}
                    else:
                        feedback = _correction_message(detail, request.side is not None)
                        if request.side is not None:
                            feedback["content"] += f" Correct only the {correction_field} array for this speech."
                    if correction_message is not None:
                        messages.pop()
                    messages.append(feedback)
                    correction_message = feedback
                    continue
            if not offered:
                raise PermissionError("Desk model requested a tool when no tool round was offered")
            tool_rounds += 1
            allowed = {schema["function"]["name"] for schema in offered}
            if request.collection_context is not None:
                if request.execute_tool is None:
                    raise ValueError("Desk collection has no tool dispatcher")
                for call in response.tool_calls:
                    if not call.id or call.id in seen_ids:
                        raise ValueError("Desk model returned missing or repeated tool call IDs")
                    seen_ids.add(call.id)
                for call in response.tool_calls:
                    check_cancel()
                    request.execute_tool(call.name, call.arguments)
                progress = request.collection_context()
                if progress is None:
                    return ModelResponse(used=Allocation(tokens=tokens, requests=requests))
                messages = self._messages(request) + [
                    {"role": "user", "content": redact_tool_result(progress, preserve_format=True)},
                ]
                continue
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
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(redact_payload(call.arguments), ensure_ascii=False),
                    },
                    **({"extra_content": call.extra_content} if call.extra_content else {}),
                })
            seen_ids.update(issued)
            message = assistant_message({
                "content": redact_text(response.content or ""), "tool_calls": calls,
                "reasoning_content": redact_text(response.reasoning_content) if response.reasoning_content else None,
                "provider_items": redact_payload(response.provider_items, sink=RESULT_SINK),
            })
            messages.append(redact_payload(
                attach_tool_call_thought_signatures(message, response.tool_calls), sink=RESULT_SINK,
            ))
            for call in response.tool_calls:
                check_cancel()
                if monotonic() >= deadline:
                    raise TimeoutError("Desk tool deadline reached")
                content = request.execute_tool(call.name, call.arguments) if request.execute_tool else None
                if content is None:
                    if call.name not in allowed or self.registry.policy.denies(call.name):
                        content = json.dumps({"status": "error", "error": "Tool is not available for this need"})
                    elif request.historical:
                        content = self._execute_replay(request.projection.as_of, call.name, call.arguments)
                    else:
                        content = _execute_desk_tool(self.registry, call.name, call.arguments)
                messages.append({
                    "role": "tool", "tool_call_id": call.id,
                    "content": truncate_tool_result(redact_tool_result(content, preserve_format=True)),
                })
            if request.historical and request.side is not None and tool_rounds == request.tool_round_limit:
                messages.append({"role": "user", "content": (
                    "Use the supplied evidence and finish the requested debate JSON now. "
                    "The tool round is complete. State gaps qualitatively."
                )})

    def _fit_continuation(self, request, messages, tools, limit, *, response_format=None):
        def input_size(items):
            return _estimate(items, tools, 0, response_format).tokens

        if input_size(messages) <= limit:
            return messages
        tail = messages[2:]
        if request.collection_context is not None:
            if not tail:
                return messages
            state = json.loads(tail[-1]["content"])
            evidence = state.pop("evidence", ())
            # Coverage and cursors drive the next calls. Keep them even when
            # the optional page previews have to be left out.
            previews = []
            for row in sorted(evidence, key=lambda item: bool(item.get("filings")), reverse=True):
                bounded = {**state, "evidence": [*previews, row]}
                candidate = {**tail[-1], "content": json.dumps(bounded, ensure_ascii=False)}
                if input_size([*messages[:-1], candidate]) <= limit:
                    previews.append(row)
            return [*messages[:-1], {**tail[-1], "content": json.dumps({
                **state, "evidence": previews,
            }, ensure_ascii=False)}]
        # Retain tool call IDs and protocol messages while shrinking result previews.
        minimal_tail = tail.copy()
        for index, message in enumerate(tail):
            if message["role"] != "tool":
                continue
            try:
                value = json.loads(message["content"])
            except ValueError:
                value = None
            metadata = {"preview_only": True}
            if isinstance(value, dict):
                metadata.update({
                    key: value[key] for key in ("evidence_id", "status", "ok", "error", "code", "retry_after_seconds")
                    if key in value
                })
            summary = json.dumps({**_result_summary(value), **metadata}, ensure_ascii=False)
            minimal = json.dumps(metadata, ensure_ascii=False)
            if len(minimal.encode()) < len(message["content"].encode()):
                minimal_tail[index] = {**message, "content": minimal}
            if len(summary.encode()) < len(message["content"].encode()):
                tail[index] = {**message, "content": summary}
        candidate = messages[:2] + tail
        if input_size(candidate) <= limit:
            return candidate
        base = self._messages(replace(request, prompt=request.preview_prompt(0))) if request.preview_prompt else messages[:2]
        if input_size(base + tail) > limit:
            tail = minimal_tail
            if input_size(messages[:2] + tail) <= limit:
                return messages[:2] + tail
        # A large provider reasoning/tool envelope can exceed the limit even
        # with all previews removed. Drop complete old exchanges, never leave
        # an orphan tool or edit a provider's signed message.
        while input_size(base + tail) > limit:
            end = next((
                index for index, message in enumerate(tail[1:], 1) if message["role"] != "tool"
            ), len(tail))
            if end < 2 or tail[0]["role"] != "assistant" or not tail[0].get("tool_calls"):
                break
            tail = tail[end:]
        candidate = base + tail
        if request.preview_prompt is None or input_size(candidate) > limit:
            return candidate
        # The exact serialized budget includes escaped Unicode and tool schemas.
        low, high = 0, limit
        while low <= high:
            middle = (low + high) // 2
            fitted = self._messages(replace(request, prompt=request.preview_prompt(middle))) + tail
            if input_size(fitted) <= limit:
                candidate, low = fitted, middle + 1
            else:
                high = middle - 1
        return candidate

    def _messages(self, request: ModelRequest) -> list[dict]:
        system = _COLLECT_SYSTEM if request.node.kind is NodeKind.COLLECT else _SYSTEM
        if request.historical and request.node.kind is NodeKind.COLLECT:
            system += (
                "\nOnly the offered frozen tools are available. Query the dated windows listed in the frozen schemas. "
                "For each query in pages, use the same arguments and its next_offset until remaining is zero. "
                "After reading the SEC filing index, collect each filing's primary text by accession. "
                "Omit limit when collecting SEC primary text to use the largest pages. "
                "Use independent calls in the same batch. Once frozen coverage is complete, return {}."
            )
        if request.side is not None:
            system = _DEBATE_SYSTEM + (_OPENING_FORMAT if request.round_number == 1 else _REBUTTAL_FORMAT)
            if request.round_number == 1 and request.refetch_allowed is not False:
                system += _REFETCH_FORMAT
        elif request.node.kind is not NodeKind.COLLECT:
            if request.refetch_continuation:
                system += _REFETCH_CONTINUATION
            elif request.refetch_allowed is not False and request.node.kind is not NodeKind.REPORT:
                system += _REFETCH_FORMAT
            if request.node.kind is NodeKind.CHAIR:
                system += _CHAIR_SEGMENTS
            if request.node.kind is NodeKind.CHAIR or (
                request.historical and request.node.kind in {NodeKind.ROLE, NodeKind.REVIEW}
            ):
                ports = {
                    port.name: {"segments": [{"text": "<finding>", "evidence_ids": [], "role": "judgment"}]}
                    for port in request.node.outputs
                }
                system += (
                    "\nUse these exact output keys and segment fields for the final response: "
                    + json.dumps({"outputs": ports}, ensure_ascii=False)
                    + "\nEach segment must have its own evidence_ids array. Add the supporting IDs to that array; "
                    "keep [] when there is no supporting evidence. Use a short string for text. "
                    "Use only the listed fields or the numeric-role fields described above."
                )
        system += (
            f"\nWrite all human-readable analysis and headings in the launch language ({_report_language(request.language)}). "
            "Preserve IDs, tool names, code, instrument symbols and JSON keys exactly."
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": redact_text(request.prompt)}]
