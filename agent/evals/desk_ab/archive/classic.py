"""Read-only Classic report recovery for archived experiment ledgers."""

from src.run_store.models import RunStatus

from ..accounting import _COUNTS
from ..live import _TERMINAL, _charge
from ..run_arms import ArmResult, UnsettledUsage
from ..snapshot import _time


def _classic_incomplete(run):
    return run.token_source not in {None, "provider"} or any(
        (task.error or "").startswith("Worker exceeded layer deadline of ") for task in run.tasks
    )


def recover_classic(experiment, receipt, reservation, meter):
    """Recover a persisted Classic report and reconcile known usage.

    Args:
        experiment: Bound experiment with the historical run store and pricing.
        receipt: Persisted run and accounting evidence.
        reservation: Previously reserved usage slot.
        meter: Experiment usage ledger.

    Returns:
        Historical arm result without launching a worker.

    Raises:
        UnsettledUsage: Terminal evidence or final usage is incomplete.
    """
    run_id = receipt["run_id"]
    run = experiment.store.load_run(run_id)
    if not run or run.status not in _TERMINAL or not run.completed_at:
        raise UnsettledUsage(f"Classic run {run_id} has no persisted terminal state")
    outcome = _classic_outcome(experiment.store, run)
    if "tokens" in receipt:
        return outcome
    observation = receipt.get("observed", {})
    usage = observation.get("llm_usage", {})
    known = (run.total_input_tokens, run.total_output_tokens, run.cache_read_tokens, run.cache_creation_tokens)
    if ((run.provider, run.model) != tuple(experiment.identity[:2]) or _classic_incomplete(run)
            or observation.get("usage_unknown") is not False or observation.get("currency") != experiment.identity[2]
            or tuple(usage.get(field) for field in _COUNTS) != known
            or usage.get("request_counts", {}).get("unknown") != 0):
        raise UnsettledUsage(f"Classic run {run_id} has incomplete final usage", result=outcome)
    meter.settle(reservation, usage, paid=str(_charge(usage, experiment.rates)), currency=experiment.identity[2])
    return outcome


def _classic_outcome(store, result):
    status = "partial" if result.report_is_partial else "complete"
    if result.status in {RunStatus.failed, RunStatus.cancelled} or not result.final_report:
        status = "failed"
    events = list(store.read_events(result.id))
    attempts = [event for event in events if event.type == "worker_started"]
    started = next((event.timestamp for event in events if event.type == "run_started"), None)
    seconds = max(0, (_time(result.completed_at) - _time(started)).total_seconds()) if started else None
    return ArmResult(result.final_report or "", status, subagents=len({event.task_id for event in attempts}),
                     worker_attempts=len(attempts), run_seconds=seconds)
