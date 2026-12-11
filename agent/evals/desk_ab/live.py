"""Bind confirmed experiments to the real classic, Desk and judge entry points."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from decimal import Decimal
from functools import partial
from pathlib import Path
from threading import Lock

import yaml

from src.agent.tools import BaseTool, ToolRegistry
from src.config.accessor import get_env_config
from src.desk.contracts import DEFAULT_BUDGET_PROFILE, Allocation
from src.desk.definitions import load_definition
from src.desk.frozen import FrozenCoverage, FrozenExclusion, _coverage_row_key
from src.desk.model_client import (
    FrozenReplayTools, ProviderModelClient, _actual_token_ceiling, _chat_with_usage, _measured_usage,
)
from src.desk.runner import run_desk
from src.product.tool_policy import ToolPolicy
from src.providers.chat import ChatLLM
from src.providers.settings import resolve_config
from src.swarm.models import RunStatus
from src.swarm.node import FrozenTools, _EXPLICIT_FROZEN_REPLAYS
from src.swarm.presets import PRESETS_DIR, build_run_from_preset, resolve_preset_path
from src.swarm.runtime import SwarmRuntime, _LAYER_DEADLINE_ERROR, cancel_indexed_run
from src.swarm.store import SwarmStore
from src.tools.market_data_tool import MarketDataTool
from src.tools.sec_filings_tool import SecFilingsTool
from src.tools.stock_news_tool import StockNewsTool
from src.tools.symbol_search_tool import SymbolSearchTool

from .judge_pack import JUDGES, _judge_values, _report_binding, build_packets, score_reports
from .run_arms import BudgetStop, UsageMeter
from .snapshot import PACK_ACQUISITION, _decimal, _json, _pack_settings, _read, _time, _write, tool_result


PRICES_PATH = Path(__file__).with_name("prices.yaml")
_COUNTS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")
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
        self.no_response_calls = 0
        self.estimated_tokens = 0
        self.estimated_calls = 0
        self.error = None
        self.cancel = None
        self.lock = Lock()

    def _usage(self):
        usage = {
            **self.totals, "total_tokens": self.totals["input_tokens"] + self.totals["output_tokens"],
            "provider": self.provider, "model": self.model, "calls": self.requests,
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
                usage = self._usage()
                paid = None
                try:
                    paid = str(_charge(usage, self.rates))
                finally:
                    self.meter.observe(self.reservation, usage, paid=paid, currency=self.currency)
            except (AttributeError, TypeError, ValueError) as exc:
                self.error = str(exc)
            stop = self.error or self._usage()["total_tokens"] > self.maximum
            cancel = self.cancel
        if stop and cancel is not None:
            cancel()

    def _add_provider_usage(self, raw):
        if raw is None:
            raise ValueError("Provider submission returned no usage receipt")
        usage = _measured_usage(raw)
        if usage is None:
            raise ValueError("Missing or inconsistent provider-reported usage")
        for key in _COUNTS:
            self.totals[key] += usage.get(key, 0)
        self.requests += raw.get("calls", 1)

    def finish(self, *, expected=None, incomplete=False):
        with self.lock:
            usage = self._usage()
            if (self.error or incomplete or not (self.requests or self.no_response_calls or self.estimated_calls)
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
                    "type": "integer", "description": "Page row cap. Zero uses the full tool message budget.",
                }
                properties["offset"] = {
                    "type": "integer", "description": "Pass _paging.next_offset to continue the same frozen query.",
                }
                self.parameters = {**original.parameters, "properties": properties}
                self.description = (
                    "Slice frozen OHLCV. Use max_rows=0 for the largest replay pages. Windows by symbol and interval: " + _json(windows)
                    + ". Read _paging.next_offset to continue. Results are returned inline."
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


def _replay_tools(snapshot, policy):
    originals = _research_tools(policy)
    named = {item["name"] for item in snapshot["evidence"]["tools"]}
    if any(entry["rows"] for forms in snapshot["evidence"].get("filings", {}).values() for entry in forms.values()):
        named.add("get_sec_filings")
    if snapshot["evidence"].get("acquisition") == PACK_ACQUISITION:
        named.add("get_stock_news")
    if named - {tool.name for tool in originals}:
        raise ValueError("Snapshot contains an unsupported research tool")
    return {tool.name: _ReplayTool(tool, snapshot) for tool in originals if tool.name in named}


def _desk_registries(replay, policy):
    # The runner admits needs by built-in class. The model registry supplies
    # the frozen schemas, including the pack's pagination parameters.
    capabilities, registry = ToolRegistry(policy=policy), ToolRegistry(policy=policy)
    for original in _research_tools(policy):
        if original.name in replay:
            capabilities.register(original)
            registry.register(replay[original.name])
    return capabilities, registry


def _desk_coverage(definition, case, evidence):
    if evidence.get("acquisition") != PACK_ACQUISITION:
        return ()
    declared = {(need.need_id, need.tool_name) for node in definition.nodes for need in node.data_requirements}
    coverage = []
    benchmark = _pack_settings()["benchmarks"]["us_equity"]

    def add(need_id, tool, symbol, selection, kind, rows, **details):
        if (need_id, tool) not in declared:
            raise ValueError(f"Frozen pack selection {symbol} {selection} has no Desk need {need_id}")
        coverage.append(FrozenCoverage(
            need_id=need_id, tool=tool, symbol=symbol, selection=selection, kind=kind,
            rows=tuple(_coverage_row_key(row, kind=kind) for row in rows), **details,
        ))

    for symbol, intervals in evidence["prices"].items():
        if case["market_source"] == "okx":
            need_id = "crypto.price_history"
        elif symbol == benchmark or symbol not in case["symbols"]:
            need_id = "market.benchmark_history"
        else:
            need_id = "security.price_history"
        for interval, entry in intervals.items():
            add(need_id, "get_market_data", symbol, interval, "bars", entry["rows"],
                start_date=entry["start_date"], end_date=entry["end_date"])
    for symbol, forms in evidence["filings"].items():
        for form, entry in forms.items():
            route = ("issuer.sec_filings", "get_sec_filings", symbol)
            add(*route, form, "filings", entry["rows"])
            for accession, doc in entry["documents"].items():
                rows, sections = [], []
                for item, passages in sorted(doc["sections"].items()):
                    sections.append((item, len(rows)))
                    rows.extend(passages)
                add(*route, accession, "document", rows, sections=tuple(sections))
    return tuple(coverage)


def _desk_exclusions(case, evidence):
    if evidence.get("acquisition") != PACK_ACQUISITION:
        return ()
    config = yaml.safe_load(Path(__file__).with_name("exclusions.yaml").read_text(encoding="utf-8"))
    cutoff = _time(case["cutoff"])
    return tuple(
        FrozenExclusion(need_id=row["need"], cutoff=cutoff, reason=row["reason"])
        for row in config["exclusions"] if row["preset"] == case["preset"]
        and any(_time(value) == cutoff for value in row["cutoffs"])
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


class _DeskClient(ProviderModelClient):
    def __init__(self, registry, config, prompt, account, *, frozen_replay: FrozenReplayTools):
        super().__init__(registry, snapshot=config, frozen_replay=frozen_replay)
        self.prompt = prompt
        self.account = account

    def _messages(self, request):
        # Count the same shared first input in admission estimates and on the wire.
        return super()._messages(replace(request, prompt=f"{self.prompt}\n\n{request.prompt}"))

    def complete(self, request, *, deadline=None, max_output=None, submit=None, check_cancel=None):
        """Observe each completed provider response after Desk settles it.

        Args:
            request: Desk model invocation with graph inputs.
            deadline: Desk invocation deadline.
            max_output: Desk output allowance.
            submit: Desk's existing submission and budget settlement callback.
            check_cancel: Desk's existing cancellation check.
        Returns:
            The real Desk provider adapter's structured response.
        """
        def measured_submit(allocation, call, output_tokens):
            receipt = []

            def measured_call():
                try:
                    response = call()
                except Exception as exc:
                    receipt.append((getattr(exc, "usage_metadata", None), getattr(exc, "desk_no_response", False),
                                    allocation.tokens if getattr(exc, "desk_estimate_usage", False) else None))
                    raise
                receipt.append((response.usage_metadata, False, None))
                return response

            try:
                return submit(allocation, measured_call, output_tokens)
            finally:
                # Let Desk settle and persist its reservation before signalling cancellation.
                if receipt:
                    raw, no_response, estimated = receipt[0]
                    self.account.record(raw, no_response=no_response, estimated_tokens=estimated)

        return super().complete(
            request, deadline=deadline, max_output=max_output, submit=measured_submit, check_cancel=check_cancel,
        )


class LiveExperiment:
    """Run each arm on a frozen snapshot with shared provider pricing and cancellation.

    Args:
        root: Confirmed experiment directory, already containing all snapshots.
        reservations: Maximum admitted tokens for each arm and each judge.
    """

    def __init__(self, root, reservations):
        self.root = root
        self.reservations = reservations
        self.config = resolve_config()
        provider, model = self.config.provider, self.config.model
        settings = get_env_config()
        if (settings.llm.langchain_provider.strip().lower(), settings.llm.langchain_model_name.strip()) != (
            provider, model,
        ):
            raise ValueError("The classic and Desk clients must resolve to the same configured provider and model")
        currency, self.rates = _prices(PRICES_PATH, provider, model)
        self.identity = [provider, model, currency]
        self.binding = {"reservations": reservations, "rates": self.rates}
        self.policy = ToolPolicy.from_config(settings)
        self.store = SwarmStore(root / "runs")
        self.classic = SwarmRuntime(self.store, policy=self.policy)
        # Fail before any arm if this provider cannot honour the Desk output cap.
        ProviderModelClient(ToolRegistry(policy=self.policy), snapshot=self.config)

    def run_arm(
        self, arm, snapshot, prompt, meter, *,
        desk_token_cap: int | None = None, actual_token_limit: int | None = None,
    ):
        """Launch one real arm from the same historical question and evidence.

        Args:
            arm: Runner name in the registered pair.
            snapshot: Verified frozen evidence package.
            prompt: Common first user input, including the registered question.
            meter: Persistent usage ledger scoped to this paired job.
            desk_token_cap: Optional tighter definition cap for an isolated Desk run.
            actual_token_limit: Optional tighter ceiling on real Desk provider usage.
        Returns:
            Markdown delivered through the selected runner's normal path.
        """
        case = snapshot["case"]
        replay = _replay_tools(snapshot, self.policy)
        if arm == "swarm":
            if resolve_preset_path(case["preset"]) != PRESETS_DIR / f"{case['preset']}.yaml":
                raise ValueError("A user preset shadows the preregistered built-in classic preset")
            preset = build_run_from_preset(case["preset"], case["variables"], validate_variables=True)
            if any(agent.model_name and agent.model_name != self.config.model for agent in preset.agents):
                raise ValueError("Classic preset overrides the pinned experiment model")
            grants = _classic_replay_grants(case, preset, replay)
            account = _RunAccount(meter, self.reservations[arm], self.identity, self.rates)
            run = self.classic.start_run(
                case["preset"], case["variables"], record_usage=account.record,
                frozen_tools=FrozenTools(replay, _grounding(snapshot), prompt, replay_grants=grants),
            )
            def cancel():
                self.classic.cancel_run(run.id)
        else:
            cutoff = _time(case["cutoff"])
            definition = replace(load_definition(f"builtin/{case['preset']}"), as_of=cutoff)
            override = definition.budget_override
            desk_cap = override.tokens if override and override.tokens is not None else DEFAULT_BUDGET_PROFILE.run.tokens
            if desk_token_cap is not None:
                if type(desk_token_cap) is not int or desk_cap is None or not 0 < desk_token_cap <= desk_cap:
                    raise ValueError("Desk smoke cap must be positive and at most the definition budget")
                override = replace(override or Allocation(), tokens=desk_token_cap)
                definition = replace(definition, budget_override=override)
                desk_cap = desk_token_cap
            if actual_token_limit is not None and (type(actual_token_limit) is not int or actual_token_limit <= 0):
                raise ValueError("Desk actual token limit must be a positive integer")
            ceiling = _actual_token_ceiling(frozen=True)
            actual_token_limit = ceiling if actual_token_limit is None else min(ceiling, actual_token_limit)
            bound = min(desk_cap, actual_token_limit) if desk_cap is not None else actual_token_limit
            if bound is None or bound > self.reservations[arm]:
                raise ValueError("Desk token ceiling is greater than its experiment reservation")
            capabilities, registry = _desk_registries(replay, self.policy)
            evidence = snapshot["evidence"]
            frozen_replay = FrozenReplayTools(
                as_of=cutoff, handlers={name: tool.replay for name, tool in replay.items()},
                collection_handlers={
                    name: partial(tool.replay, collection=True)
                    for name, tool in replay.items() if name == "get_sec_filings"
                },
                exclusions=_desk_exclusions(case, evidence),
                coverage=_desk_coverage(definition, case, evidence),
                market_contracts=frozenset(
                    (entry["provenance"]["source"], interval)
                    for intervals in evidence.get("prices", {}).values() for interval, entry in intervals.items()
                ),
            )
            account = _RunAccount(meter, self.reservations[arm], self.identity, self.rates)
            run = run_desk(
                definition, variables=case["variables"], store=self.store, registry=capabilities,
                model_client=_DeskClient(registry, self.config, prompt, account, frozen_replay=frozen_replay),
                preset_name=case["preset"], language="en", preview=False, background=True,
                actual_token_limit=actual_token_limit,
            )
            def cancel():
                cancel_indexed_run(run.id)
        account.bind_cancel(cancel)
        try:
            result = self._wait(run.id)
        except BaseException:
            cancel()
            raise
        if arm == "desk":
            budget = _read(self.store.run_dir(run.id) / "desk" / "budget.summary.json")
            expected = sum(
                entry["used"]["tokens"] or 0 for entry in budget["settlements"]
                if entry["token_source"] in {"provider", "estimated"}
            )
            incomplete = bool(budget["total"]["pending"]["requests"])
        else:
            expected = result.total_input_tokens + result.total_output_tokens
            incomplete = result.token_source != "provider" or any(
                (task.error or "").startswith(_LAYER_DEADLINE_ERROR) for task in result.tasks
            )
        account.finish(expected=expected, incomplete=incomplete)
        if result.status == RunStatus.cancelled or not result.final_report:
            raise ValueError(f"{arm} run {run.id} ended without a report ({result.status.value})")
        return result.final_report

    def _wait(self, run_id):
        while True:
            run = self.store.load_run(run_id)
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
            if judge in scores:
                continue
            try:
                meter = UsageMeter(path, state, judge, wave)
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
            except BudgetStop:
                return
        key = material["key"]
        score_reports(key, scores, state)
        _write(self.root / "judge_private" / "key.json", key)
        _write(self.root / "judge_scores.json", scores)
