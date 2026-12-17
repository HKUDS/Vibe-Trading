"""Content identity for saved Lab requests and their source run cards."""

from hashlib import sha256
import json
import math
import csv
import re
from pathlib import Path


def evidence_json(data: bytes | str, *, parse_constant=None):
    """Decode saved evidence without silently selecting the last of two fields.

    Args:
        data: Original JSON bytes or text from a report, input or receipt.
        parse_constant: Optional handler for legacy non-finite number tokens.

    Returns:
        The decoded value, including the original numeric types.

    Raises:
        ValueError: Invalid JSON or a repeated key at any nesting depth.
    """
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON field in research evidence. Restore the original or rerun.")
        return result

    return json.loads(data, object_pairs_hook=unique, parse_constant=parse_constant)


def _same_json(left, right):
    # Python's equality alone treats True, 1 and 1.0 as interchangeable.
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_json(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right, strict=True))
    return left == right and (not isinstance(left, float) or math.isfinite(left))


def matches_report(state: dict, report: dict, digest: str) -> bool:
    """Check saved result types and the original digest when present.

    Args:
        state: Saved job, possibly predating report digests.
        report: Decoded JSON from the separate report.
        digest: SHA-256 of the original report bytes.

    Returns:
        Whether the report agrees with all available job evidence.
    """
    return (isinstance(report, dict) and state.get("report_sha256", digest) == digest
            and _same_json(state.get("result", report), report))


def _replay_inputs(source, request, roots):
    """Pin the same selected turn, contracts and measurement files as the offline evaluator."""
    from evals.harness.artifacts import ArtifactBundle, JSON_LIMIT_BYTES, _safe_known_path
    from evals.harness.runner import load_case
    from evals.harness.suite import selected_cases
    from src.config.accessor import get_env_config
    from src.research_lab.execution import source_run
    from src.utils.file_hash import file_sha256
    from src.tools.path_utils import FileRoots

    trace = request.get("trace_dir")
    if trace:
        trace = source_run(trace, roots=roots or FileRoots.from_config(get_env_config().api))
    bundle = ArtifactBundle.load(source, trace_dir=trace or None)
    # The selected turn can be in an active session. Later unrelated turns
    # should not invalidate an evaluation with an explicit turn_id.
    inputs = {key: value for key, value in vars(bundle).items() if key not in {"run_dir", "trace_dir", "present"}}
    inputs["present"] = sorted(bundle.present)
    contracts = selected_cases(source, request.get("case_ids"))
    inputs["contracts"] = [file_sha256(path) for path in contracts]
    measurements = {}
    unreadable = bool(bundle.errors)
    for path in contracts:
        for entry in load_case(path).expect.get("measurements", []):
            relative = entry["artifact"]
            if relative in measurements:
                continue
            measurements[relative] = None
            try:
                file = _safe_known_path(bundle.run_dir, relative)
            except ValueError:
                unreadable = True
                continue
            if file.exists():
                if not file.is_file() or file.stat().st_size > JSON_LIMIT_BYTES:
                    unreadable = True
                else:
                    measurements[relative] = file_sha256(file)
    inputs["measurements"] = measurements
    fingerprint = sha256()
    for chunk in json.JSONEncoder(sort_keys=True, separators=(",", ":")).iterencode(inputs):
        fingerprint.update(chunk.encode())
    count = len(contracts) + len(bundle.present.difference(bundle.errors)) + sum(v is not None for v in measurements.values())
    return {"replay_sha256": fingerprint.hexdigest(), "replay_files": count,
            **({"replay_load_errors": True} if unreadable else {})}


def _audit_inputs(request, report=None):
    """Bind the selected definitions and the ordered dependencies of the synthetic panel."""
    from src.factors import audit
    from src.factors.registry import Registry, RegistryError

    root = Path(audit.__file__).parent
    try:
        registry = Registry()
        identifiers = list(dict.fromkeys(request.get("alpha_ids") or registry.list()))
        shared = {
            name: sha256(_file(root, name).read_bytes()).hexdigest()
            for name in ("audit.py", "base.py", "registry.py", "warmup_contracts.json")
        }
        definitions = {
            name: sha256(registry.get_source(name).encode()).hexdigest() for name in identifiers
        }
        # reference_panel draws extra columns in first-seen order across all
        # registered factors, even for an audit of a single definition.
        columns = {}
        for name in registry.list():
            meta = registry.get(name).meta
            for field in meta.get("columns_required", []) + meta.get("extras_required", []):
                columns.setdefault(field, None)
        if report is not None and "contract_sha256" in report:
            if (report["contract_sha256"] != shared["warmup_contracts.json"]
                    or [(row["id"], row["source_sha256"]) for row in report["rows"]] != list(definitions.items())):
                raise ValueError("Recorded audit definitions differ")
    except (KeyError, TypeError, OSError, RegistryError, ValueError, RuntimeError) as exc:
        raise ValueError("Factor audit inputs unavailable or changed. Check the factor IDs and rerun the audit.") from exc
    payload = json.dumps([shared, definitions, list(columns)], separators=(",", ":"), sort_keys=True)
    return {"audit_sha256": sha256(payload.encode()).hexdigest(), "audit_files": len(shared) + len(definitions)}


def study_inputs(state: dict, source: Path | None, *, roots=None) -> dict:
    """Fingerprint the requested experiment independently of progress updates.

    Args:
        state: Saved job containing the action and validated request.
        source: Already authorized source run, absent for standalone audits.
        roots: Allowed roots for an optional explicit replay trace.

    Returns:
        Request, optional source card and replay evidence for job and project records.

    Raises:
        ValueError: The source is redirected or the submission has changed.
    """
    return checked_inputs(state, source, roots=roots)[0]


def checked_inputs(state: dict, source: Path | None, *, roots=None) -> tuple[dict, int]:
    """Check submission pins and all secondary account evidence.

    Args:
        state: Study submission, optionally with the completed report.
        source: Authorized primary directory, if any.
        roots: Allowed run roots for replay traces and additional accounts.

    Returns:
        Original pin format and the separate count of verified comparison files.

    Raises:
        ValueError: An input, allocation order or evidence file changed.
    """
    pins = {"request_sha256": request_hash(state, report=state.get("result"))}
    if source is not None:
        card = source / "run_card.json"
        if card.is_symlink():
            raise ValueError("Redirected source run card. Choose an original run.")
        # Offline evaluations can use a trace without a backtest card.
        if card.is_file():
            pins["source_card_sha256"] = sha256(card.read_bytes()).hexdigest()
    expected = state.get("request", {}).get("source_card_sha256")
    if expected is not None and pins.get("source_card_sha256") != expected:
        raise ValueError("Source report changed. Reopen the project and select the intended backtest.")
    report = state.get("result")
    if isinstance(report, dict) and "source_card_sha256" in report and (
        not report["source_card_sha256"] or report["source_card_sha256"] != pins.get("source_card_sha256")
    ):
        raise ValueError("Source report differs from the archived study. Restore the original backtest.")
    if state.get("action") == "factor_audit":
        # Do not establish a historical baseline from files observed only today.
        completed = state.get("status") == "completed"
        if not completed or isinstance(report, dict) and "audit_sha256" in report:
            pins.update(_audit_inputs(state["request"], report))
            if completed and pins["audit_sha256"] != report["audit_sha256"]:
                raise ValueError("Factor audit inputs changed. Rerun the audit.")
    if state.get("action") == "replay":
        # Legacy reports can be read, but never manufacture a baseline from
        # the current source when no replay digest was recorded at execution.
        completed = state.get("status") == "completed"
        if not completed or isinstance(report, dict) and "replay_sha256" in report:
            if source is None:
                raise ValueError("Missing replay source. Restore the original run.")
            pins.update(_replay_inputs(source, state["request"], roots))
            if completed and (pins.get("replay_load_errors") or report["replay_sha256"] != pins["replay_sha256"]):
                raise ValueError("Replay inputs changed or unreadable. Restore the original run or start a new study.")
    if "input_hashes" in state and not _same_json(state["input_hashes"], pins):
        raise ValueError("Study inputs changed. Start a new study with the intended source and parameters.")
    count = _reporting_files(state, source, roots)
    if isinstance(report, dict) and report.get("version") == "minute_portfolio_v1":
        count += _minute_ancestors(state, report)
    return pins, count


def _minute_ancestors(state, report):
    """Verify each earlier minute submission, report and ledger without recovering or writing jobs."""
    from src.config.paths import get_runs_dir

    seen = {state["id"]}
    count = 0
    root = get_runs_dir()
    try:
        while True:
            request = state["request"]
            if (state["action"] != "execution" or request["kind"] != "minute_portfolio"
                    or report["request_sha256"] != request_hash(state, report=report)):
                raise ValueError
            previous = request.get("previous")
            if previous is None:
                return count
            identifier = previous["job_id"]
            if (not re.fullmatch("[a-f0-9]{32}", identifier) or identifier in seen or root.is_symlink()):
                raise ValueError
            seen.add(identifier)
            directory = root / ("study-" + identifier)
            if directory.is_symlink():
                raise ValueError
            state = evidence_json(_file(directory, "study.json").read_bytes())
            raw = _file(directory, "report.json").read_bytes()
            digest = sha256(raw).hexdigest()
            parent = evidence_json(raw)
            if (state["id"] != identifier or state["status"] != "completed"
                    or digest != previous["report_sha256"] or not matches_report(state, parent, digest)
                    or parent["version"] != "minute_portfolio_v1"
                    or parent["policy_sha256"] != report["policy_sha256"]
                    or not _same_json(parent["batch"], parent["incremental"])
                    or state["input_hashes"]["request_sha256"] != parent["request_sha256"]):
                raise ValueError
            _verify(directory, "minute.sqlite", parent["ledger_sha256"])
            report = parent
            count += 3
    except (OSError, KeyError, AttributeError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Minute continuation evidence changed. Restore the original studies or restart the replay.") from exc


def _reporting_files(state, source, roots):
    """Recheck every requested comparison account, including its original position in each trial."""
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots

    request = state.get("request") or {}
    report = state.get("result") or {}
    shared = report.get("kind") == "shared_paper"
    costs = report.get("kind") == "cost_sensitivity"
    raw = request.get("reporting")
    if raw is None:
        if shared or (costs and any("consolidated" in row for row in report.get("rows", []))):
            raise ValueError("Missing account reporting policy. Restore the study request.")
        return 0
    from src.research_lab.consolidation import account_sources
    from src.research_lab.models import Reporting

    if source is None:
        raise ValueError("Missing primary account report.")
    reporting = Reporting.model_validate(raw)
    accounts = account_sources(source, reporting, roots=roots or FileRoots.from_config(get_env_config().api))
    pins = [pin for _, pin in accounts]
    if shared and (not pins or report.get("account_pins") != [report.get("source_card_sha256"), *pins]):
        raise ValueError("Shared Paper account reports differ from the submitted accounts.")
    if costs:
        if not report.get("rows") or len(report["rows"]) != len(request.get("scenarios", [])):
            raise ValueError("Missing consolidated cost scenarios. Restore the study report.")
        trials = report.get("trial_evidence", {})
        for index, row in enumerate(report["rows"]):
            trial = trials.get(f"cost-{index}", {}).get("card_sha256")
            if not trial or row.get("consolidated", {}).get("account_pins") != [trial, *pins]:
                raise ValueError("Consolidated account reports differ from the cost trial.")
    return sum(check_source_card(path, pin) for path, pin in accounts)


def request_hash(state: dict, *, report: dict | None = None) -> str:
    """Identify the action and submitted parameters across job transitions.

    Args:
        state: Saved research job.
        report: Original report when checking a completed or interrupted job.

    Returns:
        SHA-256 of its canonical request.

    Raises:
        ValueError: The report records a different submission.
    """
    request = json.dumps(
        [state.get("action"), state.get("request", {})],
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    digest = sha256(request.encode()).hexdigest()
    if isinstance(report, dict) and report.get("request_sha256", digest) != digest:
        raise ValueError("Study parameters changed. Rerun the study.")
    return digest


def _file(root, relative):
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ValueError("Invalid evidence path")
    path = root
    for part in relative.split("/"):
        if part in {"", ".", ".."} or ":" in part:
            raise ValueError("Invalid evidence path")
        path = path / part
        if path.is_symlink():
            raise ValueError("Redirected evidence file")
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Missing evidence file")
    return path


def _verify(root, relative, expected, size=None):
    from hashlib import file_digest

    path = _file(root, relative)
    if size is not None and (type(size) is not int or size != path.stat().st_size):
        raise ValueError("Evidence file size changed")
    if relative in {"config.json", "snapshot/config.json"}:
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != expected or not isinstance(evidence_json(raw), dict):
            raise ValueError("Invalid strategy configuration")
        return
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("Evidence file contents changed")


def check_artifacts(root: Path, card: dict) -> int:
    """Verify the bytes listed in a backtest card without loading entire price panels.

    Args:
        root: Local directory containing the card.
        card: Parsed run card.

    Returns:
        Number of verified files. A legacy card without a manifest returns zero.

    Raises:
        ValueError: An artifact is missing, changed, duplicated or redirected.
    """
    from src.personal.report import SCHEMA, VALIDATION, verify_ledger

    seen = {}
    try:
        entries = card.get("artifacts", [])
        if not isinstance(entries, list):
            raise ValueError
        for entry in entries:
            name = entry["path"]
            if name in seen:
                raise ValueError
            _verify(root, name, entry["sha256"], entry.get("size_bytes"))
            seen[name] = entry["sha256"]
        if (card.get("schema_version") == SCHEMA or VALIDATION in seen
                or (root / VALIDATION).is_file()
                or re.fullmatch(r"personal-[a-f0-9]{32}", root.name)):
            verify_ledger(root, card, seen)
    except (KeyError, AttributeError, TypeError, ValueError, OSError, OverflowError, csv.Error) as exc:
        raise ValueError("Backtest artifacts missing or changed. Restore the original files or link a new run.") from exc
    return len(seen)


def check_source_card(source: Path, expected: str) -> int:
    """Verify the original backtest card and each of its declared files.

    Args:
        source: Authorized source directory.
        expected: Original card digest from the saved study.

    Returns:
        Number of checked files including the card itself.

    Raises:
        ValueError: The original backtest is missing, changed or malformed.
    """
    try:
        raw = _file(source, "run_card.json").read_bytes()
        if sha256(raw).hexdigest() != expected:
            raise ValueError
        return 1 + check_artifacts(source, evidence_json(raw))
    except (OSError, ValueError, RuntimeError) as exc:
        raise ValueError("Source backtest changed or unavailable. Restore the original files or rerun the study.") from exc


def _check_prices(root, manifest):
    entries = list(manifest["frames"].values())
    if not entries:
        raise ValueError
    if "benchmark_input" in manifest:
        entries.append(manifest["benchmark_input"])
    for entry in entries:
        _verify(root, "snapshot/" + entry["path"], entry["sha256"])
    return len(entries)


def trial_files(card: dict, strategy: str, config: str | None) -> dict[str, str]:
    """Match a trial card to the strategy and settings selected before execution.

    Args:
        card: Completed engine run card.
        strategy: Frozen parent strategy digest.
        config: Submitted trial configuration digest, absent for legacy reports.

    Returns:
        Artifact digests for validating the exact measurement bytes.

    Raises:
        ValueError: Required files are absent, ambiguous or inconsistent.
    """
    try:
        entries = card["artifacts"]
        hashes = {entry["path"]: entry["sha256"] for entry in entries}
        if (len(hashes) != len(entries) or hashes["code/signal_engine.py"] != strategy
                or not hashes["config.json"] or (config is not None and hashes["config.json"] != config)
                or not hashes["artifacts/equity.csv"] or not hashes["artifacts/metrics.csv"]):
            raise ValueError
        return hashes
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("The engine card does not match the trial inputs or outputs. Rerun the study.") from exc


def check_study_files(root: Path, report: dict) -> int:
    """Reconcile sealed inputs, fold selections and out-of-sample equity with the report.

    Args:
        root: Local directory of the completed experiment.
        report: Previously authenticated report contents.

    Returns:
        Verified file count, zero for reports without a saved input manifest.

    Raises:
        ValueError: Recorded inputs or outputs cannot be reproduced from disk.
    """
    if report.get("version") == "minute_portfolio_v1":
        _verify(root, "minute.sqlite", report["ledger_sha256"])
        return 1
    if report.get("kind") == "shared_paper":
        _verify(root, "consolidated.csv", report["sha256"])
        return 1
    if "input_manifest_sha256" not in report:
        return 0
    try:
        raw = _file(root, "snapshot/manifest.json").read_bytes()
        if sha256(raw).hexdigest() != report["input_manifest_sha256"]:
            raise ValueError
        manifest = evidence_json(raw)
        if manifest["strategy_sha256"] != report["strategy_sha256"]:
            raise ValueError
        _verify(root, "snapshot/config.json", manifest["config_sha256"])
        _verify(root, "snapshot/signal_engine.py", manifest["strategy_sha256"])
        count = 3 + _check_prices(root, manifest)
        for index, row in enumerate(report.get("rows", [])):
            if "consolidated" in row:
                _verify(root, f"trials/cost-{index}/consolidated.csv", row["consolidated"]["sha256"])
                count += 1
        for name, pins in report.get("trial_evidence", {}).items():
            if not isinstance(name, str) or "/" in name:
                raise ValueError
            card_path = _file(root, f"trials/{name}/run_card.json")
            card = card_path.read_bytes()
            if sha256(card).hexdigest() != pins["card_sha256"]:
                raise ValueError
            trial = card_path.parent
            parsed = evidence_json(card)
            trial_files(parsed, manifest["strategy_sha256"], pins.get("config_sha256"))
            count += 1 + check_artifacts(trial, parsed)
            visible = _file(trial, "snapshot/manifest.json").read_bytes()
            if sha256(visible).hexdigest() != pins["manifest_sha256"]:
                raise ValueError
            clipped = evidence_json(visible)
            if clipped["parent_manifest_sha256"] != report["input_manifest_sha256"]:
                raise ValueError
            count += 1 + _check_prices(trial, clipped)
        if report.get("kind") == "walk_forward":
            plan = evidence_json(_file(root, "sealed_plan.json").read_bytes())
            seal = plan.pop("sha256")
            plan_hash = sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if (seal != plan_hash or seal != report["plan_sha256"]
                    or plan["input_manifest_sha256"] != report["input_manifest_sha256"]
                    or plan["strategy_sha256"] != report["strategy_sha256"]):
                raise ValueError
            _verify(root, "oos_equity.csv", report["oos_equity_sha256"])
            count += 2
            folds = list(enumerate(report["folds"], 1))
            if report.get("holdout") is not None:
                folds.append(("holdout", report["holdout"]))
            for label, fold in folds:
                if fold["plan_sha256"] != seal:
                    raise ValueError
                _verify(root, f"selection-{label}.json", fold["selection_sha256"])
                count += 1
        return count
    except (KeyError, AttributeError, TypeError, ValueError, OSError) as exc:
        raise ValueError("Study files missing or changed. Restore the original files or rerun the study.") from exc


def consolidated_bytes(root: Path, report: dict, scenario: int) -> bytes:
    """Read a consolidated series from a verified job, rechecking the returned bytes.

    Args:
        root: Authorized job directory.
        report: Digest-verified report.
        scenario: One-based cost scenario, always one for shared Paper.

    Returns:
        Original CSV bytes, including line endings.

    Raises:
        ValueError: Missing scenario, unexpected report type or changed artifact.
    """
    if type(scenario) is not int or scenario < 1:
        raise ValueError("Select a scenario starting at 1.")
    if report.get("kind") == "shared_paper" and scenario == 1:
        relative, summary = "consolidated.csv", report
    elif report.get("kind") == "cost_sensitivity" and scenario <= len(report["rows"]):
        relative = f"trials/cost-{scenario - 1}/consolidated.csv"
        summary = report["rows"][scenario - 1].get("consolidated")
    else:
        raise ValueError("Select a saved cost scenario or scenario 1 for shared Paper.")
    if not summary:
        raise ValueError("This scenario has no consolidated accounts.")
    data = _file(root, relative).read_bytes()
    if sha256(data).hexdigest() != summary.get("sha256"):
        raise ValueError("Consolidated series changed. Restore the original CSV or rerun the study.")
    return data
