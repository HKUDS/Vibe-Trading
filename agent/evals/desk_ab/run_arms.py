"""Schedule the Desk A/B experiment and account for its wave and run budgets."""

from __future__ import annotations

import argparse
import fcntl
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import RLock
from typing import Protocol

import yaml

from .recompute import report_instruction
from .snapshot import (
    PACK_ACQUISITION, TASKS_PATH, _decimal, _digest, _json, _read, _write, load_plan, read_snapshot, run_path,
)


GLOBAL_TOKEN_LIMIT = 100_000_000
ARMS = ("S", "D1", "D2", "A")
ARM_CHOICES = (*ARMS, "A=")
JUDGABLE_STATUSES = {"complete", "budget_limited"}
_FINISHED_JOBS = {"complete", "skipped-budget"}
_RESUME_REPAIR_SOURCES = {
    f"evals/desk_ab/{name}.py"
    for name in ("legacy", "live", "recompute", "run_arms", "single", "test_ab_run_resume")
}


@dataclass(frozen=True, slots=True)
class ArmResult:
    """One completed measurement from a real or scripted arm.

    Args:
        report: Markdown delivered by the runner.
        outcome: Complete, partial or failed research status.
        unverified_count: Count emitted by the runner's own verification.
        subagents: Unique worker identities that actually started.
        worker_attempts: Number of worker executions, including retries.
        cold_start_seconds: Time before runner execution, when measured.
        run_seconds: Time spent inside the runner, when measured.
        proposed_count: Figures shown as proposals, not checked against evidence.
        derived_count: Figures verified as arithmetic over shown operands.
    """

    report: str
    outcome: str = "complete"
    unverified_count: int | None = None
    subagents: int | None = None
    worker_attempts: int | None = None
    cold_start_seconds: float | None = None
    run_seconds: float | None = None
    proposed_count: int | None = None
    derived_count: int | None = None

    def __post_init__(self) -> None:
        if self.outcome not in {"complete", "partial", "failed"}:
            raise ValueError("Invalid research outcome")
        if self.outcome != "failed" and not self.report.strip():
            raise ValueError("Missing report")


class BudgetStop(RuntimeError):
    """An admission would exceed a token cap, or usage breached its reservation."""


class BudgetCapacity(BudgetStop):
    """A batch reservation would not fit before dispatch."""


def _accounted_tokens(receipt):
    return receipt.get("tokens", receipt.get("observed", {}).get("llm_usage", {}).get("total_tokens", 0))


def _batch_accounting(state):
    limit = state.get("budget_tokens")
    if limit is None:
        return None
    receipts = state["usage"]
    accounted = sum(_accounted_tokens(row) for row in receipts)
    actual = sum(_accounted_tokens(row) - _receipt_usage(row).get("estimated_tokens", 0) for row in receipts)
    unknown = any("tokens" not in row or row["llm_usage"].get("estimated_tokens") for row in receipts)
    return {
        "limit_tokens": limit,
        "accounted_tokens": accounted,
        "charged_or_reserved_tokens": sum(
            row["tokens"] if "tokens" in row else max(row["reserved"], _conservative_tokens(row))
            for row in receipts
        ),
        "known_actual_tokens": actual,
        "actual_overrun_tokens": None if unknown else max(0, actual - limit),
        "open_reservations": sum("tokens" not in row for row in receipts),
        "usage_unknown": unknown,
    }


def _receipt_usage(receipt):
    return receipt.get("llm_usage", receipt.get("observed", {}).get("llm_usage", {}))


def _conservative_tokens(receipt):
    usage = _receipt_usage(receipt)
    return usage.get("charged_tokens", usage.get("total_tokens", 0))


class UnsettledUsage(RuntimeError):
    """The attached run may have provider charges beyond the known lower bound."""

    def __init__(self, message: str, *, result: ArmResult | None = None):
        super().__init__(message)
        self.result = result


class ArmRunner(Protocol):
    """Interface for a script runner that reads frozen data and records usage."""

    def __call__(self, arm: str, snapshot: dict, prompt: str, meter: UsageMeter) -> ArmResult | str:
        """Return the report after settling each simulated provider attempt.

        Args:
            arm: Which implementation to run.
            snapshot: The same frozen evidence envelope for both arms.
            prompt: Identical question and reporting instructions for both arms.
            meter: Reserve before any model attempt and settle each response.
        Returns:
            The Markdown report, including its figures declarations.
        """
        ...


class UsageMeter:
    """Persist token reservations and their usage before admitting more work."""

    def __init__(self, path, state, job, wave, *, lock=None):
        self._path = path
        self._state = state
        self._job = job
        self._wave = wave
        self._lock = lock if lock is not None else RLock()
        self._pending = None

    @property
    def ceiling(self) -> int | None:
        """Return the admitted cell ceiling, or None when using ordinary reservations."""
        if self._pending is None:
            return None
        return self._state["usage"][self._pending]["reserved"]

    @property
    def batch_budgeted(self) -> bool:
        """Return whether this run uses the opt-in soft batch cap."""
        return "budget_tokens" in self._state

    def _admit_cell(self, maximum):
        self._pending = self._reserve(maximum, pending=True)

    def reserve(self, maximum: int, *, run_id: str | None = None) -> int:
        """Reserve the maximum token charge for a scheduled job.

        Args:
            maximum: Conservative input plus maximum output, including reasoning.
            run_id: Optional preallocated run ID to persist in the same reservation.
        Returns:
            Reservation ID scoped to the arm and case.
        Raises:
            BudgetStop: If the experiment or wave lacks capacity.
            ValueError: If the reservation is invalid or its run ID is already bound.
        """
        if type(maximum) is not int or maximum <= 0:
            raise ValueError("A positive integer token reservation is required")
        with self._lock:
            if self._pending is not None:
                index = self._pending
                row = self._state["usage"][index]
                if maximum != row["reserved"]:
                    raise ValueError("Runner reservation differs from its admitted ceiling")
                self._check_run_id(run_id)
                claimed = {key: value for key, value in row.items() if key != "dispatch_pending"}
                if run_id is not None:
                    claimed["run_id"] = run_id
                self._state["usage"][index] = claimed
                try:
                    _write(self._path, self._state)
                except BaseException:
                    self._state["usage"][index] = row
                    raise
                self._pending = None
                return index
            return self._reserve(maximum, run_id=run_id)

    def _check_run_id(self, run_id):
        if run_id is not None and (not run_id or any(row.get("run_id") == run_id for row in self._state["usage"])):
            raise ValueError("Run ID is empty or already reserved")

    def _reserve(self, maximum, *, run_id=None, pending=False):
        if self._state["status"] in {"budget_stopped", "budget_breached"}:
            raise BudgetStop(self._state["status"])

        def occupied(row):
            return row["tokens"] if "tokens" in row else max(row["reserved"], _conservative_tokens(row))

        total = sum(occupied(row) for row in self._state["usage"])
        wave_total = sum(occupied(row) for row in self._state["usage"] if row["wave"] == self._wave)
        limits = self._state["wave_limits"]
        batch = self._state.get("budget_tokens")
        if batch is not None:
            if total + maximum > min(batch, GLOBAL_TOKEN_LIMIT):
                raise BudgetCapacity("batch")
            if wave_total + maximum > limits[str(self._wave)]:
                raise BudgetCapacity("wave")
        if total + maximum > GLOBAL_TOKEN_LIMIT or wave_total + maximum > limits[str(self._wave)]:
            self._state["status"] = "budget_stopped"
            self._state["budget_stop"] = {
                "job": self._job,
                "scope": "global" if total + maximum > GLOBAL_TOKEN_LIMIT else "wave",
                "requested": maximum, "global_used_or_reserved": total,
                "wave_used_or_reserved": wave_total,
            }
            _write(self._path, self._state)
            raise BudgetStop(self._state["budget_stop"]["scope"])
        usage = self._state["usage"]
        row = {"job": self._job, "wave": self._wave, "reserved": maximum}
        if pending:
            row["dispatch_pending"] = True
        if run_id is not None:
            self._check_run_id(run_id)
            row["run_id"] = run_id
        usage.append(row)
        try:
            _write(self._path, self._state)
        except BaseException:
            usage.pop()
            raise
        return len(usage) - 1

    def settle(self, reservation: int, llm_usage: dict, *, paid: str, currency: str) -> None:
        """Settle a reservation with reported usage and any estimated charge.

        Args:
            reservation: ID returned by reserve.
            llm_usage: Provider, model and token counters for this attempt.
            paid: Attributed charge as a decimal, including zero if known.
            currency: Currency matching the experiment ledger.
        Raises:
            ValueError: If usage, identity, or charge is missing or invalid.
            BudgetStop: If actual usage exceeded the reservation, after recording it.
        """
        with self._lock:
            if type(reservation) is not int or not 0 <= reservation < len(self._state["usage"]):
                raise ValueError("Unknown reservation")
            row = self._state["usage"][reservation]
            if row["job"] != self._job or "tokens" in row:
                raise ValueError("Reservation belongs to another arm or was already settled")
            provider, model, expected_currency = self._state["identity"]
            if (llm_usage.get("provider"), llm_usage.get("model"), currency) != (
                provider, model, expected_currency
            ):
                raise ValueError("Usage identity differs from the pinned experiment")
            counts = [llm_usage.get(key) for key in ("input_tokens", "output_tokens", "total_tokens")]
            estimated = llm_usage.get("estimated_tokens", 0)
            if (any(type(count) is not int or count < 0 for count in (*counts, estimated))
                    or counts[2] != sum(counts[:2]) + estimated
                    or (estimated and llm_usage.get("token_source") != "estimated")):
                raise ValueError("Missing or inconsistent provider usage")
            charge = _decimal(paid)
            if charge < 0:
                raise ValueError("Paid amount must be nonnegative")
            _json(llm_usage)
            row.update(tokens=counts[2], llm_usage=llm_usage, paid=str(charge), currency=currency)
            breached = counts[2] > row["reserved"] and not self.batch_budgeted
            if breached:
                self._state["status"] = "budget_breached"
                self._state["budget_stop"] = {"job": self._job, "scope": "reservation", "attempt": reservation}
            _write(self._path, self._state)
            if breached:
                raise BudgetStop("Actual tokens exceeded reservation")

    def bind_run(self, reservation: int, run_id: str, *, cold_start_seconds: float | None = None) -> None:
        """Link an open reservation to its persisted Desk run.

        Args:
            reservation: ID returned by reserve.
            run_id: Durable Desk run ID.
            cold_start_seconds: Observed duration before runner execution.
        """
        with self._lock:
            row = self._state["usage"][reservation]
            if (row["job"] != self._job or row.get("run_id", run_id) != run_id
                    or any(other is not row and other.get("run_id") == run_id for other in self._state["usage"])):
                raise ValueError("Reservation belongs to another job or run")
            updated = {**row, "run_id": run_id}
            if cold_start_seconds is not None:
                updated.setdefault("cold_start_seconds", cold_start_seconds)
            if updated != row:
                self._state["usage"][reservation] = updated
                _write(self._path, self._state)

    def observe(self, reservation: int, llm_usage: dict, *, paid: str | None, currency: str,
                run_id: str | None = None, usage_unknown: bool = False) -> None:
        """Persist progress while retaining the whole reservation until final accounting.

        Args:
            reservation: ID returned by reserve.
            llm_usage: Cumulative provider-reported usage observed for this job.
            paid: Charge attributable to the usage observed so far, if priced.
            currency: Experiment ledger currency.
            run_id: Required run binding for reconciled cumulative journal usage.
            usage_unknown: Whether known usage is only a lower bound.
        """
        with self._lock:
            row = self._state["usage"][reservation]
            if row["job"] != self._job or run_id is not None and row.get("run_id") != run_id:
                raise ValueError("Observation belongs to another job or run")
            if "tokens" in row:
                raise ValueError("Reservation already settled")
            observation = {
                "llm_usage": llm_usage, "paid": paid, "currency": currency, "usage_unknown": usage_unknown,
            }
            if row.get("observed") == observation:
                return
            row["observed"] = observation
            if _conservative_tokens(row) > row["reserved"] and not self.batch_budgeted:
                self._state["status"] = "budget_breached"
                self._state["budget_stop"] = {"job": self._job, "scope": "reservation", "attempt": reservation}
            _write(self._path, self._state)


def run_wave(root, cases, wave_limits, runner: ArmRunner, *, provider, model, currency="USD", wave=None, arms=ARMS):
    """Run or resume a zero-token rehearsal through injected scripted arms.

    Args:
        root: Experiment directory containing prepared evidence.
        cases: All preregistered cases in schedule order.
        wave_limits: Token caps keyed by numeric wave.
        runner: Offline runner receiving the snapshot and usage meter.
        provider: Pinned provider name used in scripted usage records.
        model: Pinned model name used in scripted usage records.
        currency: Pinned billing currency.
        wave: Wave to release, or None to run the entire schedule.
        arms: Selected arm IDs in dispatch order.
    Returns:
        Persisted experiment state, including reports and per-attempt receipts.
    Raises:
        ValueError: If the resume binding, cap, or case schedule is invalid.
        BlockingIOError: If another process owns the run.
    """
    limits = {str(number): limit for number, limit in wave_limits.items()}
    expected_waves = {case["wave"] for case in cases}
    if (set(wave_limits) != expected_waves or wave is not None and wave not in expected_waves
            or any(type(limit) is not int or not 0 < limit <= GLOBAL_TOKEN_LIMIT for limit in limits.values())
            or not cases or len({case["id"] for case in cases}) != len(cases)
            or not all(isinstance(value, str) and value.strip() for value in (provider, model, currency))):
        raise ValueError("Invalid wave schedule, token caps, or model identity")
    root.mkdir(parents=True, exist_ok=True)
    with (root / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _run(root, cases, limits, runner, [provider, model, currency], wave, arms=arms)


def _source_transition(previous, current, sources):
    old, new = sources
    prior_runner, runner = previous["runner"], current["runner"]
    changed = sorted(path for path in old.keys() | new.keys() if old.get(path) != new.get(path))
    if (not changed or set(changed) - _RESUME_REPAIR_SOURCES
            or prior_runner["source_sha256"] != _digest(old) or runner["source_sha256"] != _digest(new)
            or {**previous, "runner": {**prior_runner, "source_sha256": runner["source_sha256"]}} != current):
        raise ValueError("Resume source manifest must prove only approved evaluation repairs")
    return {"from": prior_runner["source_sha256"], "to": runner["source_sha256"], "files": changed}


def _run(root, cases, limits, runner, identity, wave, *, arms=ARMS, live_binding=None, recover=None, disclose=None,
         budget_tokens=None, classic_cutoffs=None, concurrency=1, resume_sources=None):
    arms = tuple(arms)
    if not arms or len(set(arms)) != len(arms) or set(arms) - set(ARM_CHOICES):
        raise ValueError("Select distinct arms from S, D1, D2, A and A=")
    if budget_tokens is not None and (
        type(budget_tokens) is not int or not 0 < budget_tokens <= GLOBAL_TOKEN_LIMIT or disclose is None
    ):
        raise ValueError("A batch budget requires positive tokens up to the global limit and a ceiling disclosure")
    if type(concurrency) is not int or not 1 <= concurrency <= 3 or (concurrency > 1 and budget_tokens is None):
        raise ValueError("Use 1 to 3 simultaneous cells, with a batch budget for concurrent dispatch")
    path = root / "state.json"
    mode = "confirmed" if live_binding is not None else "dry-run"
    state = _read(path) if path.exists() else {
        "mode": mode, "identity": identity, "plan": _digest(cases),
        "status": "pending", "jobs": {}, "usage": [], "arms": list(arms),
    }
    if live_binding is not None and not path.exists():
        state["live_binding"] = live_binding
    if budget_tokens is not None and not path.exists():
        state["budget_tokens"] = budget_tokens
    if state.get("budget_tokens") != budget_tokens:
        raise ValueError("Resume requires the same batch token budget")
    if (state["mode"], state["identity"], state["plan"], state.get("arms")) != (
        mode, identity, _digest(cases), list(arms),
    ):
        raise ValueError("Resume requires the same experiment mode, model, provider snapshot and preregistration")
    previous = state.get("live_binding")
    if previous != live_binding:
        if resume_sources is None or previous is None or live_binding is None:
            raise ValueError("Resume requires the same experiment mode, model, provider snapshot and preregistration")
        transition = _source_transition(previous, live_binding, resume_sources)
        state.setdefault("source_transitions", []).append(transition)
        state["live_binding"] = live_binding
    if disclose is not None:
        disclosure = disclose(cases, arms)
        if budget_tokens is not None:
            _apply_batch_ceilings(disclosure, cases, arms, classic_cutoffs or {})
        if state.get("disclosure", disclosure) != disclosure:
            raise ValueError("Resume requires the same tool and budget disclosure")
        state["disclosure"] = disclosure
        _write(path, state)
        _write(root / "disclosure.json", disclosure)
    # These rows were never claimed by a runner, so no model call used them.
    state["usage"] = [row for row in state["usage"] if not row.get("dispatch_pending")]
    if recover is not None:
        case_by_id = {case["id"]: case for case in cases}
        for job in state["jobs"].values():
            if job["snapshot"] != read_snapshot(root, case_by_id[job["case"]])["sha256"]:
                raise ValueError("Resume snapshot changed")
        for index, receipt in enumerate(state["usage"]):
            job_id = receipt["job"]
            job = state["jobs"].get(job_id)
            if not job or job["status"] in _FINISHED_JOBS or not receipt.get("run_id"):
                continue
            try:
                result = recover(receipt, index, UsageMeter(path, state, job_id, job["wave"]))
            except UnsettledUsage as exc:
                if exc.result is not None:
                    job.update(asdict(exc.result))
                if state["status"] != "budget_breached":
                    state["status"] = "unsettled"
                job["status"] = state["status"]
                _write(path, state)
                return state
            except BudgetStop:
                job["status"] = state["status"]
                _write(path, state)
                return state
            job.update(status="complete", **asdict(result))
            _write(path, state)
    if state["status"] == "budget_breached":
        return state
    if any("tokens" not in row for row in state["usage"]):
        state["status"] = "unsettled"
        _write(path, state)
        return state
    state["wave_limits"] = limits
    state["status"] = "running"
    state.pop("budget_stop", None)
    _write(path, state)
    pending = []
    for index, case in enumerate(cases):
        if wave is not None and case["wave"] > wave:
            break
        ordered_arms = arms if index % 2 == 0 else arms[::-1]
        prompt = report_instruction(case)
        try:
            snapshot = read_snapshot(root, case)
            for arm in ordered_arms:
                job_id = f"{case['id']}/{arm}"
                job = state["jobs"].get(job_id)
                if job and job["snapshot"] != snapshot["sha256"]:
                    raise ValueError(f"Resume snapshot changed for {job_id}")
                if job and job["status"] in _FINISHED_JOBS:
                    continue
                if wave is not None and case["wave"] < wave:
                    state["status"] = "awaiting_prior_wave"
                    _write(path, state)
                    return state
                pending.append((case, arm, job_id, snapshot, prompt))
        except (OSError, ValueError, KeyError, TypeError):
            state["status"] = "invalid_snapshot"
            _write(path, state)
            raise

    _dispatch_cells(path, state, pending, runner, concurrency)
    if state["status"] != "running":
        return state
    finished = all(
        state["jobs"].get(f"{case['id']}/{arm}", {}).get("status") in _FINISHED_JOBS
        for case in cases for arm in arms
    )
    skipped = any(job["status"] == "skipped-budget" for job in state["jobs"].values())
    state["status"] = ("budget_limited" if skipped else "complete") if finished else "wave_complete"
    _write(path, state)
    return state



def _execute_cell(path, state, job_id, snapshot, prompt, runner, meter, lock):
    job = state["jobs"][job_id]
    started = time.monotonic()
    try:
        report = runner(job["arm"], snapshot, prompt, meter)
        result = report if isinstance(report, ArmResult) else ArmResult(report)
        with lock:
            receipts = [row for row in state["usage"] if row["job"] == job_id]
            if not receipts or any("tokens" not in row for row in receipts):
                raise ValueError("Missing settled attempt usage")
            job.update(status="complete", **asdict(result))
    except BudgetStop:
        with lock:
            job["status"] = state["status"]
    except UnsettledUsage as exc:
        with lock:
            if exc.result is not None:
                job.update(asdict(exc.result))
            if state["status"] == "running":
                state["status"] = "unsettled"
            job["status"] = "unsettled"
    except Exception:
        with lock:
            if state["status"] == "budget_breached":
                job["status"] = "budget_breached"
                return
            state["status"] = "failed"
            job["status"] = "failed"
        raise
    finally:
        with lock:
            job["elapsed_seconds"] += time.monotonic() - started
            _write(path, state)


def _dispatch_cells(path, state, pending, runner, concurrency):
    lock = RLock()
    active = {}
    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="desk-ab") as workers:
        while pending or active:
            with lock:
                busy_cases = set(active.values())
                index = 0
                while (state["status"] == "running" and len(active) < concurrency and index < len(pending)):
                    case, arm, job_id, snapshot, prompt = pending[index]
                    case_id = case["id"]
                    if case_id in busy_cases:
                        index += 1
                        continue
                    job = state["jobs"].setdefault(job_id, {
                        "case": case_id, "arm": arm, "wave": case["wave"], "snapshot": snapshot["sha256"],
                        "attempts": 0, "elapsed_seconds": 0,
                    })
                    meter = UsageMeter(path, state, job_id, case["wave"], lock=lock)
                    if meter.batch_budgeted:
                        ceiling = state["disclosure"][case_id]["arms"][arm]["reservation_tokens"]
                        try:
                            meter._admit_cell(ceiling)
                        except BudgetCapacity as exc:
                            # An in-flight cell can return capacity. Recheck after it
                            # settles before recording a terminal budget skip.
                            if active:
                                break
                            job.update(status="skipped-budget", budget_scope=str(exc), reservation_tokens=ceiling)
                            _write(path, state)
                            pending.pop(index)
                            continue
                    pending.pop(index)
                    job["attempts"] += 1
                    job["status"] = "running"
                    _write(path, state)
                    future = workers.submit(_execute_cell, path, state, job_id, snapshot, prompt, runner, meter, lock)
                    active[future] = case_id
                    busy_cases.add(case_id)
            if not active:
                break
            completed, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in completed:
                del active[future]
                future.result()


def _live_plan(cases, limits, arms):
    reservations = yaml.safe_load(TASKS_PATH.read_text(encoding="utf-8"))["budget"]["run_reservations"]
    if set(reservations) != {*ARMS, "judge"} or any(type(n) is not int or n <= 0 for n in reservations.values()):
        raise ValueError("Invalid run reservations")
    reservations["A="] = reservations["D2"]
    reservations = {key: reservations[key] for key in (*arms, "judge")}
    waves = []
    for number, cap in limits.items():
        case_count = sum(case["wave"] == number for case in cases)
        runs = dict.fromkeys(arms, case_count)
        runs["judge"] = 2 if number == max(limits) else 0
        planned = sum(runs[key] * reservations[key] for key in runs)
        waves.append({"wave": number, "runs": runs, "reserved_tokens": planned, "token_limit": cap})
    total = sum(wave["reserved_tokens"] for wave in waves)
    if total > GLOBAL_TOKEN_LIMIT:
        raise ValueError("Scheduled reservations exceed the experiment token limit")
    return reservations, waves, total


def _classic_cutoffs(cases, arms, history_path):
    if "S" not in arms:
        return {}
    presets = {case["preset"] for case in cases}
    history = _read(history_path) if history_path is not None else {}
    if not isinstance(history, dict):
        raise ValueError("Classic history must map preset IDs to historical token totals")
    if any(type(history.get(preset)) is not int or history[preset] <= 0 for preset in presets):
        raise ValueError("Batch budgeting for S requires --classic-history with positive measured token totals "
                         f"for: {', '.join(sorted(presets))}")
    # Usage is integral: crossing floor(1.5 × history) also crosses the exact threshold.
    return {preset: (3 * history[preset]) // 2 for preset in sorted(presets)}


def _apply_batch_ceilings(disclosure, cases, arms, classic_cutoffs):
    for case in cases:
        for arm in arms:
            row = disclosure[case["id"]]["arms"][arm]
            if arm == "S":
                ceiling = classic_cutoffs.get(case["preset"])
                row["cancel_after_tokens"] = ceiling
            else:
                ceiling = min(row["actual_token_ceiling"], row["reservation_tokens"])
                row["actual_token_ceiling"] = ceiling
            if type(ceiling) is not int or ceiling <= 0:
                raise ValueError(f"Missing valid ceiling for {case['id']}/{arm}")
            row["reservation_tokens"] = ceiling


def _confirmed(root, cases, limits, wave, reservations, *, arms=ARMS, d1_worktree=None,
               budget_tokens=None, classic_cutoffs=None, concurrency=1, resume_source_baseline=None):
    # Never start an arm until coverage for both dates and every case is verified.
    for case in cases:
        snapshot = read_snapshot(root, case)
        if snapshot["evidence"].get("acquisition") != PACK_ACQUISITION:
            raise ValueError(f"{case['id']} requires public-market coverage from the expanded snapshot --online")

    from .live import LiveExperiment, _runner_sources

    if "D1" in arms:
        from .legacy import verify_d1_worktree

        d1_worktree = verify_d1_worktree(d1_worktree)
    live = LiveExperiment(root, reservations, d1_worktree=d1_worktree, cases=cases)
    caps = {str(number): limit for number, limit in limits.items()}
    with (root / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        resume_sources = None
        if resume_source_baseline is not None:
            if not (root / "state.json").is_file():
                raise ValueError("A resume source baseline requires an existing experiment ledger")
            resume_sources = (_read(resume_source_baseline), _runner_sources())
        state = _run(root, cases, caps, live.run_arm, live.identity, wave, arms=arms,
                     live_binding=live.binding, recover=live.recover_arm, disclose=live.disclose,
                     budget_tokens=budget_tokens, classic_cutoffs=classic_cutoffs, concurrency=concurrency,
                     resume_sources=resume_sources)
        if wave == max(limits) and state["status"] in JUDGABLE_STATUSES:
            live.judge(cases, state, wave)
        return state


def main() -> None:
    """Print the full plan or release one confirmed wave over frozen evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Print planned cases (default)")
    mode.add_argument("--confirmed", action="store_true", help="Request a real run")
    parser.add_argument("--wave", type=int)
    parser.add_argument("--wave-limit", type=int, help="Replace the named wave's cap in this planning view")
    parser.add_argument("--budget-tokens", type=int,
                        help="Batch soft cap across waves and judges; only in-flight requests may overrun it")
    parser.add_argument("--concurrency", type=int, choices=range(1, 4),
                        help="Maximum concurrent cells, each on a different case")
    parser.add_argument("--resume-source-baseline", type=Path,
                        help="Previous source manifest for a verified evaluation-repair resume")
    parser.add_argument("--classic-history", type=Path,
                        help="JSON mapping Classic preset IDs to measured token totals for batch budgeting")
    parser.add_argument("--arms", nargs="+", help="Selected arms (S D1 D2 A A=), also comma-separated")
    parser.add_argument("--d1-worktree", type=Path, help="Detached D1 worktree at 46d1e0808")
    args = parser.parse_args()
    arms = tuple(arm.upper() for group in args.arms for arm in group.split(",")) if args.arms else (
        ARMS if args.confirmed else ARM_CHOICES
    )
    if not arms or len(set(arms)) != len(arms) or set(arms) - set(ARM_CHOICES):
        parser.error("--arms requires distinct IDs from S D1 D2 A A=")
    cases, limits = load_plan()
    if args.wave is not None and args.wave not in limits:
        parser.error("Unknown wave")
    if args.wave_limit is not None:
        if args.wave is None or not 0 < args.wave_limit <= GLOBAL_TOKEN_LIMIT:
            parser.error("--wave-limit requires a wave and a valid per-wave cap")
        limits[args.wave] = args.wave_limit
    if args.budget_tokens is not None and not 0 < args.budget_tokens <= GLOBAL_TOKEN_LIMIT:
        parser.error("--budget-tokens must be positive and at most the global limit")
    try:
        batch_options = {}
        if args.budget_tokens is not None:
            batch_options = {"budget_tokens": args.budget_tokens,
                             "classic_cutoffs": _classic_cutoffs(cases, arms, args.classic_history)}
        reservations, waves, total = _live_plan(cases, limits, arms)
        if args.confirmed:
            if args.wave is None:
                parser.error("--confirmed requires an explicit --wave")
            if args.concurrency is not None:
                batch_options["concurrency"] = args.concurrency
            if args.resume_source_baseline is not None:
                batch_options["resume_source_baseline"] = args.resume_source_baseline
            state = _confirmed(
                run_path(args.run_id), cases, limits, args.wave, reservations, arms=arms, d1_worktree=args.d1_worktree,
                **batch_options,
            )
            print(_json({"mode": state["mode"], "status": state["status"], "wave": args.wave,
                         "batch_budget": _batch_accounting(state), "judge_jobs": state.get("judge_jobs", {})}))
            if (state["status"] not in {"complete", "wave_complete"}
                    or any(job["status"] == "skipped-budget" for job in state.get("judge_jobs", {}).values())):
                raise SystemExit(2)
            return
        from .live import plan_disclosure

        selected = [case for case in cases if args.wave in (None, case["wave"])]
        disclosure = plan_disclosure(run_path(args.run_id), selected, arms, reservations, args.d1_worktree)
        if batch_options:
            _apply_batch_ceilings(disclosure, selected, arms, batch_options["classic_cutoffs"])
            # Include both waves in the nominal total even when viewing one wave.
            full_plan = disclosure if len(selected) == len(cases) else plan_disclosure(
                run_path(args.run_id), cases, arms, reservations, args.d1_worktree,
            )
            if full_plan is not disclosure:
                _apply_batch_ceilings(full_plan, cases, arms, batch_options["classic_cutoffs"])
            for wave in waves:
                wave["reserved_tokens"] = wave["runs"]["judge"] * reservations["judge"] + sum(
                    row["reservation_tokens"]
                    for case in cases if case["wave"] == wave["wave"]
                    for row in full_plan[case["id"]]["arms"].values()
                )
            total = sum(wave["reserved_tokens"] for wave in waves)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.exit(2, f"STOP: {exc}\n")
    print(_json({
        "mode": "dry-run", "arms": list(arms), "root": str(run_path(args.run_id)), "global_token_limit": GLOBAL_TOKEN_LIMIT,
        "wave_limits": limits, "cases": [case["id"] for case in selected],
        "reservation_per_run": {arm: cap for arm, cap in reservations.items() if not batch_options or arm == "judge"},
        "waves": waves, "total_planned_tokens": total, "budget_tokens": args.budget_tokens,
        "disclosure": disclosure,
    }))


if __name__ == "__main__":
    # Live runners import ArmResult and accounting exceptions from the package module.
    from .run_arms import main as run_main

    run_main()
