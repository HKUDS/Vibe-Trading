"""Persisted research jobs and the single dispatch path for every surface."""

from __future__ import annotations

from src.tools.path_utils import FileRoots

from src.config.accessor import get_env_config

import json
from hashlib import sha256
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config.paths import get_runs_dir
from src.research_lab.execution import constructor_defaults, source_run
from src.utils.file_hash import file_sha256
from src.research_lab.models import REQUEST_MODELS, SharedPaperRequest
from src.research_lab.provenance import evidence_json, check_source_card, check_study_files, checked_inputs, matches_report, request_hash, study_inputs
from src.utils.process import pid_is_running

logger = logging.getLogger(__name__)


def _encoded(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(_encoded(payload))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def job_root(job_id: str) -> Path:
    """Resolve a generated job ID without accepting a filesystem path."""
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise ValueError("invalid research job identifier")
    root = get_runs_dir() / f"study-{job_id}"
    if root.is_symlink():
        raise ValueError("redirected research job")
    return root


def catalog() -> dict:
    """List reusable run inputs, constructor parameters and replay tasks.

    Returns:
        Valid run summaries and supported replay cases, omitting malformed run metadata.
    """
    from backtest.engines._market_hooks import strip_local_prefix

    from evals.harness.suite import list_cases
    from evals.harness.artifacts import _safe_known_path, thread_directory

    rows = []
    runs = get_runs_dir()
    if runs.exists():
        for root in sorted(runs.iterdir(), reverse=True):
            if root.is_symlink() or not root.is_dir() or root.name.startswith("study-"):
                continue
            try:
                root = source_run(str(root), roots=FileRoots.from_config(get_env_config().api))
                config_path = _safe_known_path(root, "config.json")
                signal = _safe_known_path(root, "code/signal_engine.py")
                request = _safe_known_path(root, "req.json")
                card = _safe_known_path(root, "run_card.json")
                config = evidence_json(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
                if not isinstance(config, dict):
                    continue
                if not config and not request.is_file():
                    continue
                codes = config.get("codes", [])
                parameters = config.get("signal_parameters", {})
                if not isinstance(codes, list) or not all(isinstance(code, str) for code in codes):
                    continue
                if not isinstance(parameters, dict):
                    continue
                row = {
                    "id": root.name,
                    **({"daily_cash": True} if config.get("cash_execution") else {}),
                    "source_card_sha256": file_sha256(card) if card.is_file() else None,
                    "codes": codes,
                    "start_date": config.get("start_date"),
                    "end_date": config.get("end_date"),
                    "has_prices": bool(codes)
                    and card.is_file()
                    and all(_safe_known_path(root, f"artifacts/ohlcv_{strip_local_prefix(code)}.csv").is_file()
                            for code in codes),
                    "has_trace": _safe_known_path(thread_directory(root), "thread.jsonl").is_file(),
                    "parameters": {
                        **(constructor_defaults(signal.read_text(encoding="utf-8")) if signal.is_file() else {}),
                        **parameters,
                    },
                }
                json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8")
                rows.append(row)
            except (OSError, TypeError, ValueError, SyntaxError):
                continue
            if len(rows) >= 200:
                break
    return {"runs": rows, "cases": list_cases()}


def _request(action, payload):
    if action == "execution" and payload.get("kind") == "minute_portfolio":
        from src.paper.minute_portfolio import MinutePortfolio

        return MinutePortfolio.model_validate(payload)
    if action == "execution" and payload.get("kind") == "minute_basket":
        from src.paper.minute_basket import MinuteBasket

        return MinuteBasket.model_validate(payload)
    if action == "execution" and "paper_id" in payload:
        return SharedPaperRequest.model_validate(payload)
    return REQUEST_MODELS[action].model_validate(payload)


def create_job(action: str, payload: dict[str, Any]) -> dict:
    """Validate a request and save its immutable submission before execution."""
    if action not in REQUEST_MODELS:
        raise ValueError("unknown research action")
    request = _request(action, payload)
    source = None
    if getattr(request, "run_dir", None) is not None:
        source = source_run(request.run_dir, roots=FileRoots.from_config(get_env_config().api))
        if not source.is_dir():
            raise ValueError("source run does not exist")
    identifier = uuid.uuid4().hex
    root = job_root(identifier)
    now = datetime.now(timezone.utc).isoformat()
    state = {
        "id": identifier,
        "action": action,
        "status": "pending",
        "created_at": now,
        "request": request.model_dump(),
        "progress": None,
        "owner_pid": os.getpid(),
    }
    state["input_hashes"] = study_inputs(state, source)
    _write(root / "study.json", state)
    return state


def _checked_report(state: dict, path: Path) -> tuple[dict, str, bytes]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing or redirected research report. Rerun the study.")
    data = path.read_bytes()
    digest = sha256(data).hexdigest()
    if "report_sha256" in state and digest != state["report_sha256"]:
        raise ValueError("Research report changed. Rerun the study.")
    report = evidence_json(data)
    submission = request_hash(state, report=report)
    if "input_hashes" in state and (
        not isinstance(state["input_hashes"], dict) or state["input_hashes"].get("request_sha256") != submission
    ):
        raise ValueError("Study parameters changed. Rerun the study.")
    if not matches_report(state, report, digest):
        raise ValueError("Saved study and report disagree. Rerun the study.")
    return report, digest, data


def archived_study(root: Path) -> tuple[dict, bytes] | None:
    """Read a completed Lab archive without recovery, project writes or replay.

    Args:
        root: Direct study directory under the host's run root.

    Returns:
        Public metadata and original report bytes, or None for unfinished jobs.

    Raises:
        ValueError: The study or report is redirected, inconsistent or malformed.
        OSError: The archive is unavailable.
    """
    match = re.fullmatch(r"study-([a-f0-9]{32})", root.name)
    path = root / "study.json"
    if not match or root.parent.is_symlink() or root.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError("Invalid study directory")
    state = evidence_json(path.read_bytes())
    if not isinstance(state, dict) or state.get("id") != match[1]:
        raise ValueError("Invalid study ID")
    if state.get("status") in ("pending", "running", "failed", "interrupted"):
        return None
    if state.get("status") != "completed" or state.get("action") not in REQUEST_MODELS:
        raise ValueError("Invalid research job")
    _, digest, data = _checked_report(state, root / "report.json")
    return dict(study_action=state["action"], report_sha256=digest,
                report_hash_origin="saved" if "report_sha256" in state else "read_time",
                created_at=state["created_at"]), data


def _read_completed(state: dict, path: Path) -> dict:
    # A legacy report can be compared to a separate project pin. Its current
    # digest is an observation, never persisted as an execution-time digest.
    if state["status"] != "completed":
        return state
    # Inline-only jobs predate request digests in the report. Losing the
    # archive and its job digest must not turn a current job into a legacy one.
    result = state.get("result")
    if ("report_sha256" in state or path.exists() or path.is_symlink()
            or not isinstance(result, dict) or "request_sha256" in result):
        report, digest, _ = _checked_report(state, path)
        if "report_sha256" not in state:
            return dict(state, result=report, report_sha256=digest, report_hash_origin="read_time")
        return dict(state, result=report)
    return state


def _read_job_state(path: Path, identifier: str) -> dict:
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError("research job not found")
    state = evidence_json(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or state.get("id") != identifier:
        raise ValueError("Mismatched research job identifier")
    status = state.get("status")
    if status in ("pending", "running"):
        owner = state.get("owner_pid")
        if type(owner) is not int or not 0 < owner <= 2**31 - 1:
            raise ValueError("Invalid research worker ID. Restore the original job record.")
    elif status not in ("completed", "failed", "interrupted"):
        raise ValueError("Unknown research job status. Restore the original job record.")
    return state


def get_job(identifier: str) -> dict:
    """Read progress and the completed report without starting any work.

    Args:
        identifier: Generated research job ID.

    Returns:
        Latest job state, recovering a saved report or marking a dead owner interrupted.

    Raises:
        ValueError: If the identifier is invalid or its study record is missing or malformed.
        OSError: If a job record cannot be read or its recovered state cannot be saved.
    """
    path = job_root(identifier) / "study.json"
    state = _read_job_state(path, identifier)
    if state["status"] == "completed":
        return _read_completed(state, path.with_name("report.json"))
    interrupted = path.with_name("execution.interrupted")
    if state["status"] in {"pending", "running"} and (
        interrupted.exists() or not pid_is_running(state["owner_pid"])
    ):
        latest = _read_job_state(path, identifier)
        if latest["status"] not in {"pending", "running"} or latest["owner_pid"] != state["owner_pid"]:
            return _read_completed(latest, path.with_name("report.json"))
        state = latest
        report_path = path.with_name("report.json")
        # Only the worker's pre-commit digest binds a file to this interrupted job.
        if state["status"] == "running" and state.get("report_sha256") and report_path.is_file():
            state.update(
                status="completed",
                result=_checked_report(state, report_path)[0],
                finished_at=datetime.fromtimestamp(report_path.stat().st_mtime, timezone.utc).isoformat(),
            )
        else:
            state.update(
                status="failed",
                error="Research worker was interrupted; start a new job to rerun the saved request.",
                finished_at=datetime.now(timezone.utc).isoformat(),
            )
        _write(path, state)
        interrupted.unlink(missing_ok=True)
        if state["status"] == "completed":
            _link_to_projects(state, path.parent)
            return _read_completed(state, report_path)
    return state


def review_job(identifier: str, expected: str | None = None) -> dict:
    """Read a Lab job and recheck its local evidence without changing the archive.

    Args:
        identifier: Research job ID.
        expected: Optional previously observed report digest for strict reads.

    Returns:
        Job state with a fresh file check for a completed report.

    Raises:
        ValueError: The job, pinned report or its sealed artifacts are unavailable.
    """
    state = get_job(identifier)
    if expected is not None and (
        not expected or state["status"] != "completed" or state.get("report_sha256") != expected
    ):
        raise ValueError("Project report mismatch. Reopen the project and check the study link.")
    if state["status"] != "completed":
        return state
    try:
        if not state.get("report_sha256") or not isinstance(state.get("result"), dict):
            raise ValueError("Missing archived report. Rerun the study.")
        count = check_study_files(job_root(identifier), state["result"])
        check = {"status": "verified" if count else "report_only", "checked_files": count}
    except ValueError:
        if expected is not None:
            raise
        check = {"status": "unavailable", "checked_files": 0}
    # A frozen study may be intact after its parent run has been replaced.
    # Keep these checks separate and never reuse a status saved on disk.
    state.pop("source_check", None)
    pins = state.get("input_hashes", {})
    report = state.get("result") or {}
    request = state.get("request") or {}
    if report.get("version") == "minute_portfolio_v1" and request.get("previous") is not None:
        try:
            _, count = checked_inputs(state, None)
            state["source_check"] = {"status": "verified", "checked_files": count}
        except (KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
            if expected is not None:
                raise ValueError("Minute continuation unavailable. Restore the original studies or restart the replay.") from exc
            state["source_check"] = {"status": "unavailable", "checked_files": 0}
    elif state.get("action") == "factor_audit" and ("audit_sha256" in report or (
        "audit_sha256" in pins and state.get("report_hash_origin") != "read_time"
    )):
        try:
            current = study_inputs(state, None)
            state["source_check"] = {"status": "verified", "checked_files": current["audit_files"]}
        except (KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
            if expected is not None:
                raise ValueError("Factor audit inputs changed or unavailable. Rerun the audit.") from exc
            state["source_check"] = {"status": "unavailable", "checked_files": 0}
    elif any(isinstance(item, dict) and item.get(key) is not None
           for item in (pins, report, request) for key in ("source_card_sha256", "replay_sha256")):
        try:
            source = source_run(request["run_dir"], roots=FileRoots.from_config(get_env_config().api))
            current, comparison_files = checked_inputs(state, source)
            count = current.get("replay_files", 0) + comparison_files
            if "source_card_sha256" in current:
                count += check_source_card(source, current["source_card_sha256"])
            elif "replay_sha256" not in current:
                raise ValueError("Missing source evidence.")
            state["source_check"] = {"status": "verified", "checked_files": count}
            # A verified child backtest can differ from the parent card in the Lab picker.
            if "source_card_sha256" in current and source.parent.parent == get_runs_dir().resolve():
                from src.reports.backtest import directory, version

                try:
                    child = directory(source.parent.parent, source.parent.name, source.name)
                    digest, card, _ = version(child, variant=source.name)
                except (ValueError, OSError):
                    pass  # Not a navigable report. Don't weaken verification or redirect to its parent.
                else:
                    if child == source and card == current["source_card_sha256"]:
                        state["source_check"]["variant"] = {
                            "run": source.parent.name, "name": source.name, "sha256": card, "version": digest,
                        }
        except (KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
            if expected is not None:
                if state.get("action") == "replay":
                    raise ValueError("Replay inputs changed or unavailable. Restore the source or rerun the study.") from exc
                raise ValueError("Source backtest unavailable or changed. Restore it or rerun the study.") from exc
            state["source_check"] = {"status": "unavailable", "checked_files": 0}
    state.pop("history_observations", None)
    if check["status"] == "verified" and report.get("history_audit"):
        from .diagnostics import history_observations

        try:
            state["history_observations"] = history_observations(job_root(identifier), report)
        except (KeyError, OSError, TypeError, ValueError):
            # The original report remains available with its existing checks.
            pass
    return dict(state, evidence_check=check)


def execute_job(identifier: str) -> dict:
    """Execute one persisted request; failures remain visible after completion."""
    root = job_root(identifier)
    state = get_job(identifier)
    if state["status"] != "pending":
        return state
    lock = root / "execution.lock"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return get_job(identifier)
    try:
        os.close(descriptor)
        # Another worker may have finished between our first read and claim.
        state = get_job(identifier)
        if state["status"] == "pending":
            state = _execute_claimed(root, state)
    except OSError:
        # The API process can outlive a failed worker. Reuse the existing
        # directory entry so recovery does not require writing a new file.
        os.replace(lock, root / "execution.interrupted")
        raise
    except ValueError:
        lock.unlink(missing_ok=True)
        raise
    lock.unlink(missing_ok=True)
    return state


def _execute_claimed(root: Path, state: dict) -> dict:
    """Execute only while holding this study's exclusive claim."""
    state["owner_pid"] = os.getpid()
    state["status"] = "running"

    def progress(value):
        state["progress"] = value
        _write(root / "study.json", state)

    try:
        _write(root / "study.json", state)
        # New work always has submission pins. Never adopt a replacement
        # request at dispatch, particularly before advancing a Paper ledger.
        if "input_hashes" not in state:
            raise ValueError("Study inputs changed or missing. Submit the intended study again.")
        action = state["action"]
        request = _request(action, state["request"])
        source = None
        if getattr(request, "run_dir", None) is not None:
            source = source_run(request.run_dir, roots=FileRoots.from_config(get_env_config().api))
        state["input_hashes"] = study_inputs(state, source)
        source_digest = state["input_hashes"].get("source_card_sha256")
        if source_digest and action in {"cost_sensitivity", "walk_forward"}:
            # Bind the actual snapshot read even when the caller omitted the optional digest.
            request = request.model_copy(update={"source_card_sha256": source_digest})
        if action == "cost_sensitivity":
            from src.research_lab.studies import cost_sensitivity

            result = cost_sensitivity(request, root, progress)
        elif action == "walk_forward":
            from src.research_lab.studies import walk_forward

            result = walk_forward(request, root, progress)
        elif isinstance(request, SharedPaperRequest):
            from src.research_lab.funding import advance_paper

            result = advance_paper(request, source, root)
        elif action == "execution" and request.kind == "minute_portfolio":
            from src.paper.minute_portfolio import compare_portfolio

            parent = None
            if request.previous:
                prev = review_job(request.previous.job_id, request.previous.report_sha256)
                parent = (job_root(prev["id"]), prev["result"])
            result = compare_portfolio(request, root, parent)
        elif action == "execution" and request.kind == "minute_basket":
            from src.paper.minute_basket import compare_basket

            result = compare_basket(request)
        elif action == "execution":
            from src.paper.tape import compare_execution

            if source is not None:
                from src.research_lab.target_tape import project_targets

                request = project_targets(request, source, source_digest)
            result = compare_execution(request)
            if source is not None:
                result.update(source_card_sha256=source_digest, sizing="portfolio_open_submitted")
        elif action == "factor_audit":
            from src.factors.audit import audit_factors

            result = audit_factors(request.alpha_ids)
            result["audit_sha256"] = state["input_hashes"]["audit_sha256"]
        else:
            from evals.harness.suite import replay_run

            result = replay_run(
                source_run(request.run_dir, roots=FileRoots.from_config(get_env_config().api)),
                request.case_ids,
                source_run(request.trace_dir, roots=FileRoots.from_config(get_env_config().api)) if request.trace_dir else None,
            )
            result["replay_sha256"] = state["input_hashes"]["replay_sha256"]
        # Bind the request inside the report bytes pinned by Projects and Reports.
        result["request_sha256"] = state["input_hashes"]["request_sha256"]
        study_inputs({**state, "result": result}, source)
        if source_digest and action in {"cost_sensitivity", "walk_forward"}:
            result["source_card_sha256"] = source_digest
        check_study_files(root, result)
        # Persist the expected bytes before the commit so recovery cannot
        # silently promote a replaced file to a completed report.
        state["report_sha256"] = sha256(_encoded(result)).hexdigest()
        _write(root / "study.json", state)
        _write(root / "report.json", result)
        state.update(status="completed", result=result)
    except OSError:
        state.update(status="failed", error="Research files unavailable. Check storage and permissions, then rerun the study.")
    except Exception as exc:
        from src.tools.redaction import redact_text

        state.update(status="failed", error=redact_text(str(exc)))
    state["finished_at"] = datetime.now(timezone.utc).isoformat()
    try:
        _write(root / "study.json", state)
    except OSError:
        # Retry only the final metadata commit, never the study or Paper action.
        if state["status"] == "completed":
            try:
                _checked_report(state, root / "report.json")
            except (OSError, ValueError):
                state.pop("result", None)
                state.update(status="failed", error="Research report missing or changed. Check storage and rerun the study.")
        _write(root / "study.json", state)
    if state["status"] == "completed":
        _link_to_projects(state, root)
    return state


def _link_to_projects(state: dict, root: Path) -> None:
    """Link a finished study to the research-project entries its source run is linked to.

    Args:
        state: The study record, with its validated request.
        root: The study directory.
    """
    run_dir = (state.get("request") or {}).get("run_dir")
    if not isinstance(run_dir, str) or not run_dir:
        return
    try:
        from src.projects.run_links import link_study

        link_study(source_run(run_dir, roots=FileRoots.from_config(get_env_config().api)), root, state["id"], state=state)
    except Exception:  # noqa: BLE001 - a project link must never fail a finished study
        logger.warning("Could not link study %s to research projects", state.get("id"), exc_info=True)


def run(action: str, payload: dict) -> dict:
    """Run synchronously for CLI and agent callers using the same job contract."""
    return execute_job(create_job(action, payload)["id"])


def consolidated_csv(identifier: str, expected: str, scenario: int) -> bytes:
    """Export a saved account series after checking its report and sources.

    Args:
        identifier: Lab job ID.
        expected: Original report SHA-256.
        scenario: One-based scenario number, one for shared Paper.

    Returns:
        Original verified CSV bytes.

    Raises:
        ValueError: A required pin, source or output is unavailable.
    """
    from src.research_lab.provenance import consolidated_bytes

    if not expected:
        raise ValueError("Provide the saved report_sha256 from the completed job.")
    state = review_job(identifier, expected)
    if any(state.get(key, {}).get("status") != "verified" for key in ("source_check", "evidence_check")):
        raise ValueError("Missing account evidence. Rerun the study with pinned accounts.")
    return consolidated_bytes(job_root(identifier), state["result"], scenario)
