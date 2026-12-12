"""Bind confirmed experiments to the real classic, Desk and judge entry points."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from dataclasses import asdict, replace
from decimal import Decimal
from pathlib import Path
from threading import Event, Lock
from uuid import uuid4

import yaml

from src.agent.tools import BaseTool
from src.config.accessor import get_env_config
from src.desk.contracts import DEFAULT_BUDGET_PROFILE
from src.desk.definitions import _compile_document, load_definition_document, load_role_card
from src.desk.evidence_capture import FrozenReplay
from src.desk.lead import _LEAD_CONFIG, _METADATA, _USAGE, _build_desk_registry, _configured_tokens
from src.desk.lead import RunBudget, cancel_desk_run, read_desk_run, start_desk_run
from src.desk.lead_compute import DeclarativeBacktestSchema
from src.desk.nodes import COMPUTE_TOOL_NAME
from src.desk.lead_receipts import _chat_with_usage, _measured_usage
from src.desk.playbook import compile_playbook
from src.desk.runner import _overlay
from src.product.tool_policy import ToolPolicy
from src.providers.chat import ChatLLM
from src.providers.settings import resolve_config
from src.swarm.models import RunStatus
from src.swarm.node import FrozenTools, _EXPLICIT_FROZEN_REPLAYS, _frozen_registry
from src.swarm.presets import PRESETS_DIR, build_run_from_preset, resolve_preset_path
from src.swarm.runtime import SwarmRuntime, _LAYER_DEADLINE_ERROR
from src.swarm.store import SwarmStore, swarm_runs_root
from src.tools import build_swarm_registry
from src.tools.market_data_tool import MarketDataTool
from src.tools.sec_filings_tool import SecFilingsTool
from src.tools.stock_news_tool import StockNewsTool
from src.tools.symbol_search_tool import SymbolSearchTool

from .accounting import _COUNTS, _desk_usage, _request_counts
from .binding import provider_binding
from .judge_pack import JUDGES, _judge_values, _report_binding, build_packets, score_reports
from .run_arms import ArmResult, BudgetCapacity, BudgetStop, UnsettledUsage, UsageMeter
from .snapshot import (
    PACK_ACQUISITION, _decimal, _digest, _json, _pack_settings, _read, _time, _write, read_snapshot, tool_result,
)


PRICES_PATH = Path(__file__).with_name("prices.yaml")
_TERMINAL = {RunStatus.completed, RunStatus.failed, RunStatus.cancelled}


def _prices(path, provider, model):
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    try:
        raw = config["providers"][provider][model]
    except KeyError:
        raise ValueError(f"Missing verified tariff in {path.name} for {provider}/{model}") from None
    rates = {key: str(_decimal(value)) for key, value in raw.items()}
    if (not {"input", "cache_read", "output"} <= rates.keys()
            or not rates.keys() <= {"input", "cache_read", "cache_write", "output"}
            or any(_decimal(value) < 0 for value in rates.values())
            or not isinstance(config["currency"], str) or not config["currency"].strip()):
        raise ValueError("Invalid tariff for the pinned model")
    return config["currency"], rates


def _charge(usage, rates):
    read = usage["cache_read_tokens"]
    written = usage["cache_creation_tokens"]
    if written and "cache_write" not in rates:
        raise ValueError("Missing cache creation tariff for measured usage")
    uncached = usage["input_tokens"] - read - written
    return (
        uncached * _decimal(rates["input"]) + read * _decimal(rates["cache_read"])
        + written * _decimal(rates.get("cache_write", 0))
        + usage["output_tokens"] * _decimal(rates["output"])
        + usage.get("estimated_tokens", 0) * max(map(_decimal, rates.values()))
    ) / Decimal(1_000_000)


def _observe_desk_usage(meter, reservation, usage, rates, currency, *, run_id, final, identity_ok=True, settled=False):
    paid = None
    if identity_ok:
        try:
            paid = str(_charge(usage, rates))
        except ValueError:
            pass
    pending = any(row["status"] == "pending" for row in usage.get("request_ledger", {}).values())
    complete = final and paid is not None and not usage["request_counts"]["unknown"] and not pending
    if not settled:
        meter.observe(reservation, usage, paid=paid, currency=currency, run_id=run_id, usage_unknown=not complete)
        if complete:
            meter.settle(reservation, usage, paid=paid, currency=currency)
    return complete, paid


class _RunAccount:
    """Observe actual usage during a job already admitted by its run reservation."""

    def __init__(self, meter, maximum, identity, rates):
        self.meter = meter
        self.maximum = maximum
        self.reservation = meter.reserve(maximum)
        self.provider, self.model, self.currency = identity
        self.rates = rates
        self.totals = dict.fromkeys(_COUNTS, 0)
        self.requests = 0
        self.receipt_events = 0
        self.no_response_calls = 0
        self.estimated_tokens = 0
        self.estimated_calls = 0
        self.unknown_calls = 0
        self.error = None
        self.cancel = None
        self.lock = Lock()

    def _usage(self):
        usage = {
            **self.totals, "total_tokens": self.totals["input_tokens"] + self.totals["output_tokens"],
            "provider": self.provider, "model": self.model, "calls": self.requests,
            "request_counts": _request_counts(self.receipt_events, self.unknown_calls + self.estimated_calls),
        }
        if self.no_response_calls:
            usage["no_response_calls"] = self.no_response_calls
            if not self.requests:
                usage["token_source"] = "no_response"
        if self.estimated_calls:
            usage.update(estimated_tokens=self.estimated_tokens, estimated_calls=self.estimated_calls,
                         token_source="estimated", calls=self.requests + self.estimated_calls)
            usage["total_tokens"] += self.estimated_tokens
        return usage

    def bind_cancel(self, cancel):
        with self.lock:
            self.cancel = cancel
            stop = self.error or self._usage()["total_tokens"] > self.maximum
        if stop:
            cancel()

    def record(self, raw, *, no_response: bool = False, estimated_tokens: int | None = None):
        """Observe a provider receipt or a transport failure with no HTTP response.

        Args:
            raw: Provider usage metadata, if available.
            no_response: Whether the request was known to be unsent.
            estimated_tokens: Reserved tokens charged after an ambiguous transport failure.
        """
        with self.lock:
            try:
                if no_response:
                    self.no_response_calls += 1
                elif estimated_tokens is not None and raw is None:
                    if type(estimated_tokens) is not int or estimated_tokens <= 0:
                        raise ValueError("Estimated usage must be a positive reservation")
                    self.estimated_calls += 1
                    self.estimated_tokens += estimated_tokens
                else:
                    self._add_provider_usage(raw)
            except (AttributeError, TypeError, ValueError) as exc:
                self.unknown_calls += 1
                self.error = str(exc)
            usage = self._usage()
            paid = None
            try:
                paid = str(_charge(usage, self.rates))
            except ValueError as exc:
                self.error = str(exc)
            if self.cancel is not None and (self.error or usage["total_tokens"] > self.maximum):
                self.cancel()
            self.meter.observe(self.reservation, usage, paid=paid, currency=self.currency,
                               usage_unknown=bool(self.error or self.estimated_calls))

    def _add_provider_usage(self, raw):
        if raw is None:
            raise ValueError("Provider submission returned no usage receipt")
        usage = _measured_usage(raw)
        if usage is None:
            raise ValueError("Missing or inconsistent provider-reported usage")
        for key in _COUNTS:
            self.totals[key] += usage.get(key, 0)
        self.requests += raw.get("calls", 1)
        self.receipt_events += 1

    def finish(self, *, expected=None, incomplete=False, allow_empty=False):
        with self.lock:
            usage = self._usage()
            if (self.error or incomplete or not (self.requests or self.no_response_calls or self.estimated_calls or allow_empty)
                    or (expected is not None and expected != usage["total_tokens"])):
                raise ValueError(self.error or "Run usage is incomplete or differs from persisted accounting")
            self.meter.settle(
                self.reservation, usage, paid=str(_charge(usage, self.rates)), currency=self.currency,
            )


class _ReplayTool(BaseTool):
    def __init__(self, original, snapshot):
        self.name = original.name
        self.parameters = original.parameters
        self.deterministic = True
        self.repeatable = True
        self.snapshot = snapshot
        cases = [row["arguments"] for row in snapshot["evidence"]["tools"] if row["name"] == self.name]
        self.description = "Replay only these frozen argument objects: " + _json(cases)
        if snapshot["evidence"].get("acquisition") == PACK_ACQUISITION:
            if self.name == "get_market_data":
                prices = snapshot["evidence"]["prices"]
                windows = {
                    symbol: {interval: [entry["start_date"], entry["end_date"]] for interval, entry in entries.items()}
                    for symbol, entries in prices.items()
                }
                properties = {key: value for key, value in original.parameters["properties"].items()
                              if key not in {"run_dir", "export_csv", "max_rows"}}
                properties["max_rows"] = {
                    "type": "integer", "description": "Page row cap. Use zero for the largest available page.",
                }
                properties["offset"] = {
                    "type": "integer", "description": "Repeat the query with only offset changed to _paging.next_offset.",
                }
                self.parameters = {**original.parameters, "properties": properties}
                self.description = (
                    "Slice frozen OHLCV. A query returns each symbol's latest pair of bars before older "
                    "history. Use 1D for daily closes and max_rows=0 for the largest pages. When _paging.complete is "
                    "false, repeat the query with _paging.next_offset to read the remaining rows. "
                    "Windows by symbol and interval: " + _json(windows)
                )
            elif self.name == "get_sec_filings":
                self.description = (
                    "Replay the frozen SEC index and primary filing text. List by ticker and form, "
                    "then select accession_number and optionally item. For long filings without item, "
                    "retained_items lists the sections returned. Continue with paging.next_offset."
                )
                self.parameters = {**original.parameters, "properties": {
                    key: value for key, value in original.parameters["properties"].items()
                    if key in {"ticker", "form", "limit", "offset", "accession_number", "item"}
                }}
            elif self.name == "get_stock_news":
                self.description = tool_result(snapshot, self.name, {})["error"]

    def execute(self, **kwargs):
        """Run a Classic replay call through the shared snapshot handler.

        Args:
            **kwargs: Tool arguments, optionally with the Classic workspace.

        Returns:
            JSON containing frozen results or a replay error.
        """
        kwargs.pop("run_dir", None)
        return self.replay(kwargs)

    def replay(self, arguments: dict, *, collection: bool = False) -> str:
        """Query only the bound evidence pack.

        Args:
            arguments: Policy-checked arguments for this tool.
            collection: Use full bounded SEC pages for Desk ledger collection.

        Returns:
            JSON containing frozen results or a replay error.
        """
        try:
            result = tool_result(self.snapshot, self.name, arguments, collection=collection)
            if self.name == "search_symbol":
                receipt = next(
                    item for item in self.snapshot["evidence"]["tools"]
                    if item["name"] == self.name and _json(item["arguments"]) == _json(arguments)
                )
                result = {**result, "available_at": receipt["available_at"]}
            if self.name == "get_sec_filings" and "filing" in result.get("data", {}):
                filing = result["data"]["filing"]
                symbol = str(arguments["ticker"]).strip().upper().removesuffix(".US") + ".US"
                rows = self.snapshot["evidence"]["filings"][symbol][filing["form"]]["rows"]
                matching = next(row for row in rows if row["accession_number"] == filing["accession_number"])
                if accepted := matching.get("accepted_at"):
                    filing["accepted_at"] = accepted
            return _json(result)
        except KeyError as exc:
            return _json({"status": "error", "error": str(exc)})


def _market_tool(policy):
    return MarketDataTool(roots=policy.file_roots)


def _research_tools(policy):
    return (_market_tool(policy), SymbolSearchTool(), SecFilingsTool(), StockNewsTool())


def _replay_names(snapshot):
    named = {item["name"] for item in snapshot["evidence"]["tools"]}
    if any(entry["rows"] for forms in snapshot["evidence"].get("filings", {}).values() for entry in forms.values()):
        named.add("get_sec_filings")
    if snapshot["evidence"].get("acquisition") == PACK_ACQUISITION:
        named.add("get_stock_news")
    return named


def _replay_tools(snapshot, policy):
    originals = _research_tools(policy)
    named = _replay_names(snapshot)
    if named - {tool.name for tool in originals}:
        raise ValueError("Snapshot contains an unsupported research tool")
    return {tool.name: _ReplayTool(tool, snapshot) for tool in originals if tool.name in named}


def _frozen_replay(snapshot, replay):
    evidence = snapshot["evidence"]
    contracts = frozenset(
        (entry["provenance"]["source"], interval)
        for intervals in evidence.get("prices", {}).values() for interval, entry in intervals.items()
    )
    return FrozenReplay(
        as_of=_time(snapshot["case"]["cutoff"]), handlers={name: tool.replay for name, tool in replay.items()},
        market_contracts=contracts, tools=replay,
    )


def _classic_replay_grants(case, preset, replay):
    grants = case["classic_replay_tools"]
    if not isinstance(grants, dict) or grants.keys() - {task.id for task in preset.tasks}:
        raise ValueError("Classic replay grants must name tasks in the preregistered preset")
    for task_id, names in grants.items():
        if not isinstance(names, list) or any(
            not isinstance(name, str) or name not in _EXPLICIT_FROZEN_REPLAYS or name not in replay
            for name in names
        ) or len(set(names)) != len(names):
            raise ValueError(f"Invalid or unavailable Classic replay grant for {task_id}")
    return {task_id: tuple(names) for task_id, names in grants.items()}


def _grounding(snapshot):
    grounding = {}
    for key, fact in snapshot["evidence"]["facts"].items():
        symbol, _, field = key.rpartition(".")
        if field in {"close", "prior_close"}:
            grounding.setdefault(symbol, []).append({
                "trade_date": fact["date"], "close": float(_decimal(fact["value"])), "volume": None,
            })
    return {symbol: sorted(rows, key=lambda row: row["trade_date"]) for symbol, rows in grounding.items()}


def _runner_sources():
    agent = Path(__file__).resolve().parents[2]
    directories = (
        "evals/desk_ab", "evals/grounding", "src/agent", "src/config", "src/desk", "src/kernel",
        "src/product", "src/providers", "src/session", "src/swarm", "src/tools",
    )
    sources = sorted(
        p for path in directories
        for p in (agent / path).rglob("*") if p.is_file() and p.suffix in {".py", ".yaml", ".yml"}
    )
    return {str(p.relative_to(agent)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources}


def _runner_binding(cases, d1_worktree):
    agent = Path(__file__).resolve().parents[2]
    definitions = {}
    for case in cases:
        document = load_definition_document(f"builtin/{case['preset']}")
        playbook = compile_playbook(document, case["variables"], "en")
        roles = {step.role_id: load_role_card(step.role_id).revision for step in playbook.steps}
        definitions[case["preset"]] = {"template": playbook.revision, "roles": roles}
    head = subprocess.check_output(["git", "-C", str(agent), "rev-parse", "HEAD"], text=True).strip()
    archive = subprocess.check_output(
        ["git", "-C", str(d1_worktree), "rev-parse", "HEAD"], text=True,
    ).strip() if d1_worktree else None
    return {"head": head, "source_sha256": _digest(_runner_sources()), "d1_head": archive, "definitions": definitions}


def _case_playbook(case):
    document = load_definition_document(f"builtin/{case['preset']}")
    definition, _ = _compile_document(document)
    allocation = _overlay(DEFAULT_BUDGET_PROFILE.run, definition.budget_override)
    return compile_playbook(document, case["variables"], "en", user_request=case["question"]), allocation


def _desk_tool_surface(playbook, replay, policy):
    """Use the lead registry and the compiled role bindings for both pair arms."""
    roles = {step.step_id: step.role_binding for step in playbook.steps}
    lead_names = {"read_file", "search_symbol", "get_market_data"}
    for binding in roles.values():
        lead_names.update(binding.tools)
    lead_names &= replay.keys() | {"read_file"}
    compute = {COMPUTE_TOOL_NAME} if any(binding.requires_compute for binding in roles.values()) else set()
    registry = _build_desk_registry(lead_names | compute, policy=policy)
    local = set(registry.tool_names)
    lead_names &= local
    shared_read = set() if policy.denies("read_evidence") else {"read_evidence"}
    lead_orchestration = set() if policy.denies("delegate") else {"delegate"}
    limits = yaml.safe_load(_LEAD_CONFIG.read_text(encoding="utf-8")).get("declarative_backtest", {})
    backtest = set()
    if limits.get("enabled") is True and not policy.denies(DeclarativeBacktestSchema.name):
        backtest.add(DeclarativeBacktestSchema.name)
    tools = {"lead": sorted(lead_names | shared_read | lead_orchestration | backtest)}
    paired = lead_names | shared_read | backtest
    paired_skills = set()
    for step_id, binding in roles.items():
        data = (set(binding.tools) | {"read_file", "search_symbol"}) & lead_names
        if binding.requires_compute:
            data |= (compute & local) | backtest
        paired.update(data)
        skill = {"load_skill"} if binding.skills and not policy.denies("load_skill") else set()
        if skill:
            paired_skills.update(binding.skills)
        tools[step_id] = sorted(data | shared_read | skill)
    return registry, tools, paired, paired_skills


def _desk_limits(definition_id, use_lead_reserve):
    config = yaml.safe_load(_LEAD_CONFIG.read_text(encoding="utf-8"))
    limits = config["actual_token_limits"]["frozen"]
    report = config["report_reserve_tokens"]
    if use_lead_reserve:
        report = _configured_tokens("VIBE_TRADING_DESK_REPORT_RESERVE_TOKENS", report)
    return config, limits.get(definition_id, limits["default"]), report


def _desk_disclosure(playbook, allocation, replay, reservations, policy):
    _, tools, paired, paired_skills = _desk_tool_surface(playbook, replay, policy)
    rows = {}
    for arm in ("A", "D2", "A="):
        if arm not in reservations:
            continue
        config, limit, report = _desk_limits(playbook.definition_id, arm != "A")
        ceiling = min(n for n in (limit, allocation.tokens, reservations[arm]) if n is not None)
        reserve = min(report, ceiling)
        if arm == "D2":
            scope = tools
        elif arm == "A=":
            scope = {"solo": sorted(paired | ({"load_skill"} if paired_skills else set()))}
        else:
            solo = {name for name in replay if not policy.denies(name)}
            if not policy.denies("read_evidence"):
                solo.add("read_evidence")
            scope = {"solo": sorted(solo)}
        rows[arm] = {
            "tools": scope, "reservation_tokens": reservations[arm], "actual_token_ceiling": ceiling,
            "report_reserve_tokens": reserve, "run_allocation": asdict(allocation),
            "lead_research_tokens": min(int(ceiling * config["lead_research_fraction"]), ceiling - reserve)
            if arm == "D2" else ceiling - reserve,
            "step_share_factor": config["step_share_factor"] if arm == "D2" else None,
        }
        if arm == "A=":
            rows[arm]["pairing"] = "单席使用 D2 冻结研究工具、read_evidence 与允许的角色技能并集"
            rows[arm]["skills"] = {"solo": sorted(paired_skills)}
    return rows


def _classic_disclosure(case, replay, reservation, policy, *, provider=None):
    if resolve_preset_path(case["preset"]) != PRESETS_DIR / f"{case['preset']}.yaml":
        raise ValueError("A user preset shadows the preregistered built-in classic preset")
    preset = build_run_from_preset(case["preset"], case["variables"], validate_variables=True)
    if provider is not None and any(agent.model_name and agent.model_name != provider.model for agent in preset.agents):
        raise ValueError("Classic preset overrides the pinned experiment model")
    bindings = FrozenTools(replay, {}, "", replay_grants=_classic_replay_grants(case, preset, replay))
    agents = {agent.id: agent for agent in preset.agents}
    tools = {}
    for task in preset.tasks:
        agent = agents[task.agent_id]
        names = [name for name in task.effective_tools(agent) if name != "bash"]
        registry = build_swarm_registry(names, policy=policy)
        tools[task.id] = sorted(_frozen_registry(registry, bindings, task.id).tool_names)
    return {
        "tools": tools, "reservation_tokens": reservation,
        "actual_token_ceiling": None, "report_reserve_tokens": None,
        "worker_limits": {agent.id: {"timeout_seconds": agent.timeout_seconds,
                                     "max_retries": agent.max_retries} for agent in preset.agents},
    }


def plan_disclosure(root, cases, arms, reservations, d1_worktree=None):
    """Print tool and budget scopes from saved inputs or preregistered pack requirements.

    Args:
        root: Experiment directory, which need not exist.
        cases: Selected preregistered cases.
        arms: Selected arm IDs.
        reservations: Maximum token reservations for the selected arms.
        d1_worktree: Optional detached D1 worktree to use for archive disclosure.

    Returns:
        Per-case disclosure with the frozen hash when a validated snapshot exists.
    """
    from .pack import _pack_requirements

    policy = ToolPolicy.from_config(get_env_config())
    settings = _pack_settings()
    planned = []
    rows = {}
    for case in cases:
        try:
            snapshot = read_snapshot(root, case)
        except FileNotFoundError:
            snapshot = None
        if snapshot is not None and snapshot["evidence"].get("acquisition") != PACK_ACQUISITION:
            snapshot = None
        if snapshot is None:
            requirements, _ = _pack_requirements(case, settings)
            names = {"search_symbol", "get_market_data", "get_stock_news"}
            if any(spec.get("primary_filings") for spec in requirements.values()):
                names.add("get_sec_filings")
            replay = {tool.name: tool for tool in _research_tools(policy) if tool.name in names}
        else:
            replay = _replay_tools(snapshot, policy)
        playbook, allocation = _case_playbook(case)
        table = _desk_disclosure(playbook, allocation, replay, reservations, policy)
        if "S" in arms:
            table["S"] = _classic_disclosure(case, replay, reservations["S"], policy)
        rows[case["id"]] = {"snapshot": snapshot["sha256"] if snapshot else None,
                            "basis": "frozen snapshot" if snapshot else "preregistered pack", "arms": table}
        planned.append({"case": case, "replay_names": sorted(replay)})
    if "D1" in arms:
        from .legacy import plan_d1

        for case_id, row in plan_d1(d1_worktree, planned, reservations["D1"]).items():
            rows[case_id]["arms"]["D1"] = row
    return rows


class LiveExperiment:
    """Run each arm on a frozen snapshot with shared provider pricing and cancellation.

    Args:
        root: Confirmed experiment directory, already containing all snapshots.
        reservations: Maximum admitted tokens for each arm and each judge.
        d1_worktree: Optional verified archive worktree for the D1 arm.
        cases: Preregistered cases whose template and role revisions are pinned.
    """

    def __init__(self, root, reservations, *, d1_worktree=None, cases=()):
        self.root = root
        self.reservations = reservations
        self.d1_worktree = d1_worktree
        self.config = resolve_config()
        provider, model = self.config.provider, self.config.model
        settings = get_env_config()
        currency, self.rates = _prices(PRICES_PATH, provider, model)
        self.identity = [provider, model, currency]
        self.binding = {
            "reservations": reservations, "rates": self.rates, "provider_snapshot": provider_binding(self.config),
            "runner": _runner_binding(cases, d1_worktree) if cases else None,
        }
        self.policy = ToolPolicy.from_config(settings)
        self.store = SwarmStore(root / "runs")
        self.classic = SwarmRuntime(self.store, policy=self.policy)
        self.wait_seconds = yaml.safe_load(
            Path(__file__).with_name("tasks.yaml").read_text(encoding="utf-8"),
        )["budget"]["resume_wait_seconds"]
        if type(self.wait_seconds) is not int or self.wait_seconds <= 0:
            raise ValueError("Invalid D2 resume wait timeout")

    def disclose(self, cases, arms):
        """Describe the available tool and budget surfaces for each case.

        Args:
            cases: All preregistered cases.
            arms: Selected experiment arms.

        Returns:
            Per-case disclosure with one row for each selected arm.
        """
        rows = {}
        snapshots = [read_snapshot(self.root, case) for case in cases]
        for case, snapshot in zip(cases, snapshots, strict=True):
            replay = _replay_tools(snapshot, self.policy)
            playbook, allocation = _case_playbook(case)
            selected = {arm: self.reservations[arm] for arm in arms}
            table = _desk_disclosure(playbook, allocation, replay, selected, self.policy)
            if "S" in arms:
                table["S"] = _classic_disclosure(case, replay, selected["S"], self.policy, provider=self.config)
            rows[case["id"]] = {"snapshot": snapshot["sha256"], "arms": table}
        if "D1" in arms:
            from .legacy import disclose_d1

            tables = disclose_d1(self, snapshots)
            for case_id, table in tables.items():
                rows[case_id]["arms"]["D1"] = table
        return rows

    def run_arm(
        self, arm, snapshot, prompt, meter, *,
        desk_token_cap: int | None = None, actual_token_limit: int | None = None,
    ):
        """Launch one real arm from the same historical question and evidence.

        Args:
            arm: Registered runner ID (S, D1, D2, A, or A=).
            snapshot: Verified frozen evidence package.
            prompt: Common first user input, including the registered question.
            meter: Persistent usage ledger scoped to the arm and case.
            desk_token_cap: Optional tighter definition cap for an isolated Desk run.
            actual_token_limit: Optional tighter ceiling on real Desk provider usage.
        Returns:
            Measured verdict, Markdown report and runner counters.
        """
        if arm == "D1":
            from .legacy import run_d1

            return run_d1(self, snapshot, prompt, meter)
        started = time.monotonic()
        launched_at = time.time()
        case = snapshot["case"]
        replay = _replay_tools(snapshot, self.policy)
        if arm == "S":
            return self._run_classic(case, snapshot, replay, prompt, meter, launched_at)
        if arm not in {"D2", "A", "A="}:
            raise ValueError(f"Unknown experiment arm: {arm}")

        playbook, allocation = _case_playbook(case)
        playbook = replace(playbook, goal=f"{prompt}\n\nDesk objective:\n{playbook.goal}",
                           final_report_instruction=prompt)
        profile = DEFAULT_BUDGET_PROFILE
        maximum = meter.ceiling or self.reservations[arm]
        if desk_token_cap is not None:
            if type(desk_token_cap) is not int or not 0 < desk_token_cap <= (allocation.tokens or maximum):
                raise ValueError("Desk smoke cap must be positive and at most the definition budget")
            allocation = replace(allocation, tokens=desk_token_cap)
        if actual_token_limit is not None and (type(actual_token_limit) is not int or actual_token_limit <= 0):
            raise ValueError("Desk actual token limit must be a positive integer")
        ceiling = min(maximum, actual_token_limit or maximum)
        budget = RunBudget(replace(profile, run=allocation), ceiling)
        frozen = _frozen_replay(snapshot, replay)
        if arm in {"A", "A="}:
            from .single import run_single

            return run_single(self.root, playbook, budget, frozen, self.config, self.policy, meter,
                              started=started, paired=arm == "A=", maximum=maximum,
                              identity=self.identity, rates=self.rates)

        run_id = uuid4().hex
        reservation = meter.reserve(maximum, run_id=run_id)
        started_id = start_desk_run(playbook, as_of=case["cutoff"], budget=budget, frozen=frozen,
                                    provider=self.config, run_id=run_id)
        if started_id != run_id:
            raise UnsettledUsage("Desk launch returned a different run ID than the reserved ID")
        try:
            store = SwarmStore(swarm_runs_root())
            created = store.load_run(run_id)
            cold_start = max(0, _time(created.created_at).timestamp() - launched_at) if created else None
            meter.bind_run(reservation, run_id, cold_start_seconds=cold_start)
            return self._reconcile_d2(
                run_id, reservation, meter, store, cold_start=cold_start,
                wait_seconds=allocation.seconds, maximum=maximum,
            )
        except BaseException:
            cancel_desk_run(run_id)
            raise

    def recover_arm(self, receipt: dict, reservation: int, meter: UsageMeter) -> ArmResult:
        """Recover the bound job from its original report and usage artifacts.

        Args:
            receipt: Persisted cell reservation and run ID.
            reservation: Reservation index in the experiment ledger.
            meter: Ledger scoped to the original cell.

        Returns:
            Original result with reconciled provider accounting.

        Raises:
            UnsettledUsage: If the persisted artifacts cannot settle the cell.
        """
        arm = receipt["job"].rsplit("/", 1)[-1]
        if arm == "D2":
            return self.recover_d2(receipt, reservation, meter)
        if arm == "D1":
            from .legacy import _recover_d1

            return _recover_d1(self, receipt, reservation, meter)
        if arm == "S":
            return self._recover_classic(receipt, reservation, meter)
        if arm in {"A", "A="}:
            from .single import _recover_single

            return _recover_single(self, receipt, reservation, meter)
        raise ValueError(f"Unknown arm for recovery: {arm}")

    def recover_d2(self, receipt: dict, reservation: int, meter: UsageMeter) -> ArmResult:
        """Resume accounting and report recovery for an already bound D2 run.

        Args:
            receipt: Current reservation with its persisted run ID.
            reservation: Index of the reservation in the experiment state.
            meter: Ledger for the original arm and case.

        Returns:
            The original run's report and measurements.

        Raises:
            UnsettledUsage: If the journal cannot prove final usage in time.
        """
        return self._reconcile_d2(
            receipt["run_id"], reservation, meter, SwarmStore(swarm_runs_root()), resumed=True,
            settled="tokens" in receipt, prior=receipt.get("observed"),
            cold_start=receipt.get("cold_start_seconds"), maximum=receipt["reserved"],
        )

    def _reconcile_d2(
        self, run_id, reservation, meter, store, *, maximum, resumed=False, settled=False,
        prior=None, cold_start=None, wait_seconds=None,
    ):
        deadline = time.monotonic() + self.wait_seconds + (wait_seconds or 0)
        provider, model, currency = self.identity
        journal = store.run_dir(run_id) / _USAGE
        previous = (prior or {}).get("llm_usage", {})
        previous_paid = (prior or {}).get("paid")
        while True:
            run = store.recover_desk_run(run_id) if resumed else store.load_run(run_id)
            try:
                raw = _read(journal)
            except (OSError, ValueError):
                raw = {}
            terminal = run and run.status in _TERMINAL and bool(run.completed_at)
            never_started = (terminal and not (run.provider or run.model)
                             and not raw.get("request_ledger") and raw.get("requests") == 0)
            if never_started:
                raw = {**dict.fromkeys((*_COUNTS, "total_tokens"), 0), "request_ledger": {}, **raw}
            try:
                usage = _desk_usage(raw, self.identity, previous)
            except (AttributeError, KeyError, TypeError, ValueError):
                usage = None
            if usage is not None and run:
                identity_ok = (run.provider, run.model) == (provider, model)
                complete, paid = _observe_desk_usage(
                    meter, reservation, usage, self.rates, currency, run_id=run_id, final=terminal,
                    identity_ok=identity_ok or never_started, settled=settled,
                )
                previous = usage
                previous_paid = paid
                if terminal:
                    duration = (_time(run.completed_at) - _time(run.created_at)).total_seconds()
                    if never_started and not (store.run_dir(run_id) / _METADATA).is_file():
                        result = ArmResult("", "failed", subagents=0, worker_attempts=0,
                                           cold_start_seconds=cold_start, run_seconds=max(0, duration))
                    else:
                        view = read_desk_run(run_id)
                        workers = {attempt["step_id"] for attempt in view.subtasks}
                        result = ArmResult(view.report_markdown or "", view.status, view.unverified_count,
                                           len(workers), len(view.subtasks), cold_start, max(0, duration),
                                           view.proposed_count, view.derived_count)
                    if complete:
                        return result
                    raise UnsettledUsage(f"Desk run {run_id} has incomplete final provider usage", result=result)
                if usage["charged_tokens"] > maximum:
                    if not meter.batch_budgeted:
                        raise BudgetStop("Known Desk usage exceeded reservation")
                    cancel_desk_run(run_id)
            if terminal or run is None or time.monotonic() >= deadline:
                if usage is None and not settled:
                    prior_usage = previous or {
                        **dict.fromkeys(_COUNTS, 0), "total_tokens": 0, "calls": 0,
                        "provider": provider, "model": model,
                    }
                    meter.observe(reservation, prior_usage, paid=previous_paid, currency=currency,
                                  run_id=run_id, usage_unknown=True)
                raise UnsettledUsage(f"Desk run {run_id} did not establish final provider usage")
            time.sleep(0.2)

    def _run_classic(self, case, snapshot, replay, prompt, meter, launched_at):
        if resolve_preset_path(case["preset"]) != PRESETS_DIR / f"{case['preset']}.yaml":
            raise ValueError("A user preset shadows the preregistered built-in classic preset")
        preset = build_run_from_preset(case["preset"], case["variables"], validate_variables=True)
        if any(agent.model_name and agent.model_name != self.config.model for agent in preset.agents):
            raise ValueError("Classic preset overrides the pinned experiment model")
        grants = _classic_replay_grants(case, preset, replay)
        account = _RunAccount(meter, meter.ceiling or self.reservations["S"], self.identity, self.rates)
        ready = Event()

        def wait_for_account(event):
            if event.type == "run_started":
                ready.wait()

        run = self.classic.start_run(
            case["preset"], case["variables"], record_usage=account.record, provider=self.config,
            frozen_tools=FrozenTools(replay, _grounding(snapshot), prompt, replay_grants=grants),
            **({"live_callback": wait_for_account} if meter.batch_budgeted else {}),
        )
        try:
            meter.bind_run(account.reservation, run.id)
            account.bind_cancel(lambda: self.classic.cancel_run(run.id))
        except BaseException:
            self.classic.cancel_run(run.id)
            raise
        finally:
            ready.set()
        try:
            result = self._wait(run.id)
        except BaseException:
            self.classic.cancel_run(run.id)
            raise
        try:
            account.finish(expected=result.total_input_tokens + result.total_output_tokens,
                           incomplete=self._classic_incomplete(result), allow_empty=result.token_source is None)
        except ValueError as exc:
            raise UnsettledUsage("Classic run has incomplete final provider usage") from exc
        return self._classic_outcome(result, launched_at=launched_at)

    def _classic_incomplete(self, run):
        return run.token_source not in {None, "provider"} or any(
            (task.error or "").startswith(_LAYER_DEADLINE_ERROR) for task in run.tasks
        )

    def _recover_classic(self, receipt, reservation, meter):
        run_id = receipt["run_id"]
        run = self.store.load_run(run_id)
        if not run or run.status not in _TERMINAL or not run.completed_at:
            raise UnsettledUsage(f"Classic run {run_id} has no persisted terminal state")
        outcome = self._classic_outcome(run)
        if "tokens" in receipt:
            return outcome
        observation = receipt.get("observed", {})
        usage = observation.get("llm_usage", {})
        known = (run.total_input_tokens, run.total_output_tokens, run.cache_read_tokens, run.cache_creation_tokens)
        if ((run.provider, run.model) != tuple(self.identity[:2]) or self._classic_incomplete(run)
                or observation.get("usage_unknown") is not False or observation.get("currency") != self.identity[2]
                or tuple(usage.get(field) for field in _COUNTS) != known
                or usage.get("request_counts", {}).get("unknown") != 0):
            raise UnsettledUsage(f"Classic run {run_id} has incomplete final usage", result=outcome)
        meter.settle(reservation, usage, paid=str(_charge(usage, self.rates)), currency=self.identity[2])
        return outcome

    def _classic_outcome(self, result, *, launched_at=None):
        status = "partial" if result.report_is_partial else "complete"
        if result.status in {RunStatus.failed, RunStatus.cancelled} or not result.final_report:
            status = "failed"
        events = list(self.store.read_events(result.id))
        attempts = [event for event in events if event.type == "worker_started"]
        started = next((event.timestamp for event in events if event.type == "run_started"), None)
        cold_start = max(0, _time(started).timestamp() - launched_at) if started and launched_at is not None else None
        seconds = max(0, (_time(result.completed_at) - _time(started)).total_seconds()) if started else None
        return ArmResult(result.final_report or "", status, subagents=len({event.task_id for event in attempts}),
                         worker_attempts=len(attempts), cold_start_seconds=cold_start, run_seconds=seconds)

    def _wait(self, run_id, *, store=None):
        store = self.store if store is None else store
        while True:
            run = store.load_run(run_id)
            if run is None:
                raise ValueError(f"Missing runner state for {run_id}")
            if run.status in _TERMINAL and run.completed_at:
                return run
            time.sleep(0.2)

    def judge(self, cases, state, wave):
        """Submit both blind packets, recording each as a budgeted model job.

        Args:
            cases: Preregistered case list.
            state: Mutable experiment state under the confirmed-run lock.
            wave: Final release wave to charge for both judge jobs.
        """
        path = self.root / "state.json"
        blind = self.root / "judge_private" / "packets.json"
        if blind.exists():
            material = _read(blind)
            if material["key"]["state"] != _report_binding(state):
                raise ValueError("Saved judge packets do not match the completed reports")
        else:
            packets, key = build_packets(self.root, cases, state)
            material = {"packets": packets, "key": key}
            _write(blind, material)
        scores = state.setdefault("judge_scores", {})
        for judge in JUDGES:
            if judge in scores or state.get("judge_jobs", {}).get(judge, {}).get("status") == "skipped-budget":
                continue
            try:
                meter = UsageMeter(path, state, judge, wave)
                if not material["key"]["mappings"][judge]:
                    scores[judge] = {}
                    _write(path, state)
                    continue
                account = _RunAccount(meter, self.reservations["judge"], self.identity, self.rates)
                model = ChatLLM(policy=self.policy, snapshot=self.config)
                try:
                    response = _chat_with_usage(model, [{"role": "user", "content": _json(material["packets"][judge])}])
                except Exception as exc:
                    account.record(
                        getattr(exc, "usage_metadata", None), no_response=getattr(exc, "desk_no_response", False),
                        estimated_tokens=account.maximum if getattr(exc, "desk_estimate_usage", False) else None,
                    )
                    if account.error is None:
                        account.finish()
                    raise
                else:
                    account.record(response.usage_metadata)
                finally:
                    model.close()
                account.finish()
                result = json.loads(response.content)
                _judge_values(material["key"]["mappings"][judge], result)
                scores[judge] = result
                _write(path, state)
            except BudgetCapacity as exc:
                state.setdefault("judge_jobs", {})[judge] = {
                    "status": "skipped-budget", "budget_scope": str(exc),
                    "reservation_tokens": self.reservations["judge"],
                }
                _write(path, state)
            except BudgetStop:
                return
        if set(scores) != set(JUDGES):
            return
        key = material["key"]
        score_reports(key, scores, state)
        _write(self.root / "judge_private" / "key.json", key)
        _write(self.root / "judge_scores.json", scores)
