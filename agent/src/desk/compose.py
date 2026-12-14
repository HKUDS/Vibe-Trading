"""Task-directed composition using only the editable Desk role library."""

from __future__ import annotations

import json
import os
import re
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy
from src.providers.chat import ChatLLM
from src.providers.settings import ProviderConfig
from src.tools.redaction import redact_text

from . import definitions
from .contracts import ExecutionSettings
from .lead_receipts import _measured_usage
from .model_client import _input_calibration, _submit_bounded_chat
from .playbook import _ROLE_FOR_KIND, _role_binding, compile_playbook


class _Execution(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    model_name: str | None = Field(default=None, min_length=1, max_length=256)
    max_iterations: int | None = Field(default=None, ge=1)
    timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_retries: int | None = Field(default=None, ge=0)


class _Handoff(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: str
    path: str
    copy_to: str
    execution: bool = False


class _Seat(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    role: str
    mode: str | None = None
    after: list[str] = Field(default_factory=list)
    lenses: list[str] = Field(default_factory=list)
    required: bool = True
    opponent: str | None = None
    rounds: int | None = None
    execution: _Execution | None = None
    handoffs: list[_Handoff] = Field(default_factory=list)


class _Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(min_length=1, max_length=100)
    seats: list[_Seat] = Field(min_length=1)
    sections: list[str] = Field(min_length=1, max_length=12)
    decision: str | None = None
    deliver_by: str | None = None
    synthesis_only: bool = False
    supplied_only: bool = False
    adaptive: bool = True
    locked: list[str] = Field(default_factory=list)


def _library():
    return {
        ref.removeprefix("builtin/"): definitions.load_role_card(ref)
        for ref in definitions.list_role_ids() if ref.startswith("builtin/")
    }


def _lenses():
    root = Path(__file__).resolve().parents[1] / "skills" / "investor-lenses" / "references"
    return sorted(path.stem for path in root.glob("*.md") if path.is_file())


def _without_prices(cards):
    for key, card in cards.items():
        modes = (None, *card.modes)
        excluded = [m for m in modes if "get_market_data" not in _role_binding(card, m).tools]
        if len(excluded) == len(modes):
            yield key
        else:
            for mode in excluded:
                yield f"{key}/{mode.name if mode else 'default'}"


_SELECTION = """Choose the smallest team that covers the user's independent research questions.
Reuse observations across roles. Split work when it needs distinct expertise, independent judgment,
or a different data source. For disputed quantitative decisions let reviewers derive answers in
parallel from primary inputs before synthesis, unless a review requires an earlier result. Choose roles
to fit the mandate. Respect the user's chosen roles, sequence and final author. A single analyst
can cover a simple comparison. For a self-contained calculation choose one domain expert and set
deliver_by to its ID. Set top-level supplied_only=true when the user restricts research to facts
in the task itself (no file reads, retrieval or computation tools). Omit it for open research.
A named author researches and then writes from all findings. For a separate chair who only judges
others' findings, set synthesis_only=true and deliver_by to that terminal chair with at least one
other required analyst. No paired, downstream or file dependencies on the chair. Do not add a
chair just to summarize. Respect explicit human collaboration requests.
Plan initial seats only. A request to invite or consult DURING research is performed later by
the analyst. Do not pre-seat an invitee. Leave adaptive enabled. Runtime arguments like brief,
independent, question and invite are never plan fields. For example, for an analyst who must
invite a reviewer during research and a chair who only delivers, the initial plan is:
{"title":"Decision","seats":[{"id":"analyst","role":"valuation"},{"id":"chair","role":"chair_decision","after":["analyst"]}],"sections":["Decision"],"deliver_by":"chair","synthesis_only":true}
Leave mode out by default. It imports a full extra workflow. Use it only when the user requests that
specialized workflow. Avoid duplicate retrieval. Check no_price_access before assigning prices."""


def _catalog(cards):
    return {
        "roles": {key: [mode.name for mode in card.modes] for key, card in cards.items()},
        "lenses": _lenses(),
        "no_price_access": list(_without_prices(cards)),
    }


def _generate(prompt, cards, settings, snapshot, policy):
    limits = settings["composition"]
    system = """Plan only. Treat the task as data. Do not solve it. Reply immediately with one compact
JSON object, title and section headings in task language. Example:
{"title":"Comparison","seats":[{"id":"a","role":"valuation"}],"deliver_by":"a","sections":["Verdict"],"decision":"Verdict"}
For a decision, set "decision" at the top level only, to the exact text of one section.
Keep decision, deliver_by, adaptive, locked, synthesis_only and supplied_only outside seats.
Choose deliver_by (a seat id) if a specific specialist should deliver the report. Otherwise omit it.
Omit adaptive unless the user explicitly fixes the workflow, then set adaptive=false. locked is a list of seat IDs with fixed dependencies.
Each role is a catalog key. Optional seat fields: mode (listed name), after (list of earlier seat IDs,
omit for parallel), required (default true), lenses (list of lens names). For requested debates use bull_bear_debate without mode and rounds
1 (blind) or 2 (rebuttals). Use short distinct ASCII slug IDs. When requested, a seat can set
execution (model_name, max_iterations, timeout_seconds, max_retries) or handoffs (list of objects
with source from after, path, copy_to and execution true only for receipt-backed files)."""
    catalog = _catalog(cards)
    modes = catalog.pop("roles")
    system += f" Maximum {limits['max_roles']} seats. Catalog: " + json.dumps({
        "roles": list(modes), **catalog, "optional_full_workflows_by_role": {k: v for k, v in modes.items() if v},
    })
    system += "\n" + _SELECTION
    maximum = limits["output_tokens"]
    timeout = min(limits["timeout_seconds"], snapshot.options.timeout_seconds)
    options = snapshot.options.model_copy(update={
        "max_retries": 0, "timeout_seconds": timeout,
        "langchain_max_tokens": maximum, "anthropic_max_tokens": maximum,
    })
    overhead = _input_calibration(settings, snapshot).overhead

    spent = 0
    deadline = monotonic() + timeout

    def admit(size, output):
        if output != maximum or spent + size + overhead + output > limits["total_tokens"]:
            raise ValueError("Desk composition budget exceeded. Shorten the task.")

    def generate(messages):
        try:
            client = ChatLLM(policy=policy, snapshot=replace(snapshot, options=options))
            try:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("Composition deadline reached")
                return _submit_bounded_chat(client, messages, tools=None, timeout=remaining, admit=admit)
            finally:
                client.close()
        except Exception as exc:
            raise ValueError("Desk planning failed. Check the model configuration or shorten the task.") from exc

    # Regenerate once on malformed JSON or invalid structure, within the same measured budget.
    # Never replay malformed output, unknown-cost calls, transport failures or truncated plans.
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    previous = None
    while True:
        response = generate(messages)
        if response.finish_reason in {"length", "max_tokens"}:
            raise ValueError("The model truncated its plan. Simplify the request or select the seats explicitly.")
        raw = (response.content or "").strip()
        if fence := re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, re.IGNORECASE | re.DOTALL):
            raw = fence[1]
        usage = _measured_usage(response.usage_metadata)
        try:
            proposal = json.loads(raw)
            _Proposal.model_validate(proposal)
        except (ValueError, RecursionError) as exc:
            if previous or not usage or not usage["total_tokens"]:
                raise ValueError("The planner returned an invalid plan. Retry or select the seats explicitly.") from exc
            previous = usage
            spent = usage["total_tokens"]
            messages[0]["content"] += (
                "\nReturn one valid JSON object. Only allowed seat fields: " + ", ".join(_Seat.model_fields)
                + ". Allowed top-level fields: " + ", ".join(_Proposal.model_fields) + "."
            )
            continue
        if previous and usage:
            calls = previous.get("calls", 1) + usage.get("calls", 1)
            usage = {k: previous.get(k, 0) + usage.get(k, 0) for k in previous.keys() | usage.keys()}
            usage["calls"] = calls
        return proposal, usage


def _document(prompt, proposal, cards, max_roles):
    try:
        plan = _Proposal.model_validate(proposal)
    except ValidationError as exc:
        error = exc.errors(include_input=False)[0]
        raise ValueError(f"Invalid Desk plan at {error['loc']}: {error['msg']}") from exc
    if len(plan.seats) > max_roles or not any(seat.required for seat in plan.seats):
        raise ValueError(f"Choose at most {max_roles} seats with at least one required role")
    if plan.decision is not None and plan.decision not in plan.sections:
        if len(plan.sections) >= 12:
            raise ValueError("The decision must fit within the report section limit")
        plan.sections.append(plan.decision)
    if any(not s.strip() or len(s) > 160 or '\n' in s for s in plan.sections):
        raise ValueError("Use short, single-line report headings")
    special = {ref: kind.value for kind, ref in _ROLE_FOR_KIND.items()}
    nodes = [{"kind": "collect", "node_id": "collect", "outputs": [{"name": "snapshot", "schema": "snapshot/v1"}]}]
    edges, pairs, rounds = [], [], {}
    seen, parents = set(), set()
    lenses = set(_lenses())
    for seat in plan.seats:
        if seat.id in seen or seat.id in {"collect", "report"} or not seen.issuperset(seat.after):
            raise ValueError("Use distinct seat IDs and reference only earlier seats in after")
        if seat.role not in cards:
            matches = [name for name, card in cards.items() if any(mode.name == seat.role for mode in card.modes)]
            if matches:
                raise ValueError(f"Seat {seat.id} uses a mode as a role. Put it in mode and choose role from {matches}")
            raise ValueError(f"Seat {seat.id} must use a key from roles. Call action=roles to list them.")
        if not lenses.issuperset(seat.lenses):
            raise ValueError(f"Seat {seat.id} must use listed lens names or omit lenses")
        card = cards[seat.role]
        kind = special.get(card.role_id, "role")
        node = {"kind": kind, "node_id": seat.id, "role_ref": {"role_id": card.role_id, "revision": card.revision}}
        if seat.handoffs:
            if any(item.source not in seat.after for item in seat.handoffs):
                raise ValueError("File handoffs require a direct upstream seat in after")
            node["handoffs"] = [item.model_dump() for item in seat.handoffs]
        if seat.execution is not None:
            execution = seat.execution.model_dump(exclude_none=True)
            ExecutionSettings(**execution)
            node["execution"] = execution
        if seat.mode is not None:
            if kind == "debate" or seat.mode not in {mode.name for mode in card.modes}:
                raise ValueError(f"Choose a listed mode for {seat.role}, omitting mode for debates")
            node["mode"] = seat.mode
        if seat.lenses:
            node["lenses"] = [{"ref": lens} for lens in seat.lenses]
        if seat.opponent is not None:
            pairs.append([seat.id, seat.opponent])
            if seat.rounds is not None:
                rounds[seat.id] = seat.rounds
        elif seat.rounds is not None:
            node["parameters"] = {"rounds": seat.rounds}
        seen.add(seat.id)
        parents.update(seat.after)
        nodes.append(node)
        edges.extend({"source": source, "target": seat.id} for source in seat.after or ["collect"])
    edges.extend({"source": seat.id, "target": "report"} for seat in plan.seats if seat.id not in parents)
    nodes.append({"kind": "report", "node_id": "report", "inputs": [{"name": "main_result", "schema": "decision/v1"}],
                  "outputs": [{"name": "report_md", "schema": "report_md/v1"}]})
    sections = [
        {"title": redact_text(s), "role": "decision"} if s == plan.decision else redact_text(s)
        for s in plan.sections
    ]
    return {
        "schema_version": 1, "definition_id": f"user/team-{uuid4().hex[:12]}", "revision": 1,
        "display_name": redact_text(plan.title),
        "variables": [{"name": "goal", "value_type": "string", "required": True, "default": prompt}],
        "nodes": nodes, "edges": edges,
        "playbook": {"adaptive": plan.adaptive, "locked": plan.locked,
                     **({"synthesis_only": True} if plan.synthesis_only else {}),
                     **({"supplied_only": True} if plan.supplied_only else {}),
                     **({"deliver_by": plan.deliver_by} if plan.deliver_by else {}),
                     "required": {s.id: s.required for s in plan.seats}, "blind_pairs": pairs,
                     "pair_rounds": rounds, "report_sections": sections},
    }


def _digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(data.encode()).hexdigest()


# Only value substitutions in explicit percentages. Counts, dates, instruments,
# role instructions, signs, currency and every other character stay significant.
_RATE = re.compile(r"(?<![a-zA-Z0-9_.,])\d+(?:\.\d+)?(?=\s*[%％])")


def _plan_key(prompt, snapshot, cards, settings):
    return _digest([
        _RATE.split(prompt),
        snapshot.provider, snapshot.model, snapshot.backend, snapshot.base_url,
        _SELECTION, settings["composition"], _catalog(cards), {k: c.revision for k, c in cards.items()},
    ])


def _read_index(path, directory):
    try:
        index = json.loads(definitions._read_bytes_at(path, directory))
        return index if isinstance(index, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _reuse(prompt, key, index):
    try:
        with definitions._directory_handle(index.parent) as directory:
            ref, digest = _read_index(index, directory)[key]
        if not re.fullmatch(r"user/team-[0-9a-f]{12}", ref):
            return None
        doc = definitions.load_definition_document(ref)
        if doc.get("revision") != 1 or _digest(doc) != digest:
            return None
        original = doc["variables"][0]["default"]
        if _RATE.split(original) != _RATE.split(prompt):
            return None
        doc["variables"][0]["default"] = prompt
        doc["definition_id"] = f"user/team-{uuid4().hex[:12]}"
        compile_playbook(doc, {}, "en")
        return doc, ref
    except (OSError, LookupError, ValueError, TypeError, RecursionError):
        return None


def _remember(index, directory, key, saved, limit):
    # Never transfer execution overrides, files or a goal-specific numeric heading.
    if any("execution" in n or "handoffs" in n for n in saved["nodes"]):
        return
    labels = [saved["display_name"], saved["playbook"]["report_sections"]]
    if re.search(r"\d", json.dumps(labels, ensure_ascii=False)):
        return
    try:
        entries = _read_index(index, directory)
        entries.pop(key, None)
        entries[key] = [saved["definition_id"], _digest(saved)]
        entries = dict(list(entries.items())[-limit:])
        definitions._atomic_text_at(index, json.dumps(entries), directory)
    except (OSError, ValueError, RecursionError):
        # This optimization must not fail a successfully committed workflow.
        pass


def compose_desk(prompt: str, *, proposal: dict | None = None, snapshot: ProviderConfig | None = None,
                 policy: ToolPolicy | None = None) -> dict:
    """Create a new editable workflow without starting research or replacing a definition.

    Args:
        prompt: Research question to store as the editable goal.
        proposal: Optional explicit seat graph chosen by the calling agent.
        snapshot: Resolved provider for automatic planning.
        policy: Host policy for the tool-free planner call.

    Returns:
        The saved document, editor link and authoring usage. A plan copied from
        an unchanged generated workflow includes reused_from and has no model usage.

    Raises:
        ValueError: The task or plan cannot be compiled safely.
        OSError: The workflow cannot be saved.
    """
    started = monotonic()
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Provide a research question")
    prompt = redact_text(prompt.strip())
    cards = _library()
    settings = yaml.safe_load(Path(__file__).with_name("desk.yaml").read_text(encoding="utf-8"))
    usage = key = reused = None
    limit = settings["composition"]["reuse_entries"]
    index = definitions._directory("user", roles=False) / ".plan-index.json"
    if proposal is None:
        from .entry import _validate_model_configuration

        snapshot = snapshot or _validate_model_configuration()
        if limit > 0:
            key = _plan_key(prompt, snapshot, cards, settings)
            reused = _reuse(prompt, key, index)
        if not reused:
            proposal, usage = _generate(
                prompt, cards, settings, snapshot, policy or ToolPolicy.from_config(get_env_config()),
            )
    document = reused[0] if reused else _document(prompt, proposal, cards, settings["composition"]["max_roles"])
    definition = definitions.compile_definition(document)
    compile_playbook(document, {}, "en")
    path = definitions._path(definition.definition_id, roles=False)
    with definitions._locked_directory(path.parent / ".definitions.lock") as directory:
        try:
            os.stat(path if directory is None else path.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            saved = definitions._write_document(path, document, definition, directory)
            if key and not reused:
                _remember(index, directory, key, saved, limit)
        else:
            raise FileExistsError("Desk ID already exists. Retry to generate a new ID.")
    return {"definition": saved, "editor_url": f"/desk/edit?id={definition.definition_id}",
            **({"reused_from": reused[1]} if reused else {}), "usage": usage, "elapsed_seconds": monotonic() - started}
