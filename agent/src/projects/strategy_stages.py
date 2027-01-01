"""Reconcile original stage records. Never pool stage or overlapping returns."""

import csv
from dataclasses import asdict
from datetime import date
from hashlib import sha256
import math

from src.config.paths import get_runs_dir
from src.research_lab.execution import constructor_defaults
from src.research_lab.provenance import check_artifacts, evidence_json, study_inputs
from .evidence_models import EvidenceRow
from .lifecycle import _document, local_run, paper_evidence, research_records
from .store import canonical_json, idea_definition_sha256


def _card(root, expected):
    card, digest = _document(root, "run_card.json")
    if digest != expected or not check_artifacts(root, card):
        raise ValueError("report_changed")
    files = {r["path"]: r["sha256"] for r in card["artifacts"]}
    if not {"config.json", "code/signal_engine.py", "artifacts/equity.csv", "artifacts/metrics.csv"} <= files.keys():
        raise ValueError("missing_artifacts")
    config = evidence_json((root / "config.json").read_bytes())
    version = sha256(
        canonical_json(
            [
                files["code/signal_engine.py"],
                config.get("signal_parameters", {}),
                config.get("codes"),
                config.get("interval", "1D"),
                config.get("signal_timing"),
            ]
        ).encode()
    ).hexdigest()
    return card, files, config, version


def _metrics(root, card, files):
    with (root / "artifacts/equity.csv").open() as f:
        days = [r["timestamp"][:10] for r in csv.DictReader(f)]
    metrics = card["metrics"]
    if not days or days != sorted(days):
        raise ValueError("invalid_calendar")
    fees = None
    if "artifacts/fills.jsonl" in files:
        with (root / "artifacts/fills.jsonl").open() as f:
            fees = sum(float(evidence_json(line)["fee"]) for line in f if line.strip())
    data = dict(
        start=days[0],
        end=days[-1],
        total_return=metrics["total_return"],
        drawdown=metrics["max_drawdown"],
        fees=fees,
        benchmark=metrics.get("benchmark_return"),
        benchmark_name=metrics.get("benchmark_label"),
        trades=int(metrics["trade_count"]),
    )
    for key in ("start", "end"):
        date.fromisoformat(data[key])
    for key in ("total_return", "drawdown", "fees", "benchmark"):
        if data[key] is not None and not math.isfinite(data[key]):
            raise ValueError("invalid_metrics")
    return data


def _failed_attempts(records):
    parents = {r["run_id"]: r["report_sha256"] for r in records if r["kind"] == "run" and r["available"]}
    if not parents:
        return
    for path in get_runs_dir().glob("study-*"):
        try:
            state, _ = _document(local_run(path.name), "study.json")
            if state.get("action") != "walk_forward" or state.get("status") not in ("failed", "interrupted"):
                continue
            request = state["request"]
            run = request["run_dir"]
            if run not in parents or state["input_hashes"]["source_card_sha256"] != parents[run]:
                continue
            if study_inputs(state, local_run(run)) != state["input_hashes"] or path.name != "study-" + state["id"]:
                continue
            progress = state.get("progress") or {}
            for candidate in request["candidates"]:
                yield dict(
                    study=state["id"],
                    run=run,
                    status=state["status"],
                    name=candidate["name"],
                    parameters=candidate["parameters"],
                    phase=progress.get("phase"),
                    fold=progress.get("fold"),
                    active_at_failure=candidate["name"] == progress.get("label"),
                )
        except (KeyError, TypeError, OSError, ValueError, AttributeError):
            continue


def _holdout(record, source, files, config, attempts, row):
    root = local_run("study-" + record["study_id"])
    report, digest = _document(root, "report.json")
    if digest != record["report_sha256"]:
        raise ValueError("report_changed")
    if report.get("kind") == "cost_sensitivity":
        row["capacity"] = [
            {k: v for k, v in r.items() if k in ("initial_cash", "fee_multiplier", "extra_slippage_bps", "capacity")}
            for r in report["rows"]
        ]
    if report.get("kind") != "walk_forward":
        raise ValueError("not_holdout")
    audit = report.get("history_audit")
    if audit:
        row["history_audit"] = audit
    trial = report.get("holdout")
    for fold in [*report["folds"], *([trial] if trial else [])]:
        for candidate in fold["training"]:
            attempts.append(
                dict(
                    study=record["study_id"],
                    start=fold["training_start"],
                    end=fold["training_end"],
                    name=candidate["name"],
                    parameters=candidate["parameters"],
                    score=candidate["score"],
                    chosen=fold["name"] == candidate["name"],
                    test_start=fold["test_start"],
                    test_end=fold["test_end"],
                )
            )
    if audit and any(m["first_change"] or m.get("first_availability_change") for m in audit["cutoff"].values()):
        raise ValueError("history_changed")
    if not trial or report["mode"] != "locked":
        raise ValueError("missing_holdout")
    if report["strategy_sha256"] != files["code/signal_engine.py"]:
        raise ValueError("different_code")
    parameters = {
        **constructor_defaults((source / "code/signal_engine.py").read_text()),
        **config.get("signal_parameters", {}),
    }
    if canonical_json(parameters) != canonical_json(trial["parameters"]):
        raise ValueError("different_parameters")
    selection, _ = _document(root, "selection-holdout.json")
    if (
        any(trial[k] != v for k, v in selection.items())
        or not report["selection_policy"].startswith("training_score_only;")
        or any(f["test_end"] >= trial["test_start"] for f in report["folds"])
        or trial["training_end"] >= trial["test_start"]
        or max(trial["training"], key=lambda r: r["score"])["parameters"] != parameters
    ):
        raise ValueError("test_used")
    name = "holdout-" + str(int(trial["fold"])) + "-test"
    folder = root / "trials" / name
    if (root / "trials").is_symlink() or folder.is_symlink():
        raise ValueError("redirect")
    card, manifest, _, _ = _card(folder, report["trial_evidence"][name]["card_sha256"])
    data = _metrics(folder, card, manifest)
    if (
        data["start"] != trial["test_start"][:10]
        or data["end"] != trial["test_end"][:10]
        or not math.isclose(data["total_return"], trial["total_return"], abs_tol=1e-8)
    ):
        raise ValueError("test_mismatch")
    return dict(**data, selection=trial["selection_sha256"], scope="sealed_plan_only")


def _shadow(record):
    path = {}
    progress = {}
    receipt = paper_evidence(record["account_id"], forward=path, progress=progress)
    if any(receipt[k] != record.get(k) for k in ("binding_id", "version", "report_sha256", "attachment_sha256")):
        raise ValueError("binding_changed")
    reason = path.get("reason") or progress.get("performance_gap")
    if progress.get("basket_version_gap"):
        reason = "version_changed"
    if "paper_return" not in progress or len(path["days"]) != progress["confirmed_sessions"]:
        reason = reason or "missing_closes"
    result = dict(
        trace=path["days"],
        account=record["account_id"],
        binding=receipt["binding_id"],
        paper_version=receipt["version"],
        attached=path.get("attached"),
        currency=path.get("currency"),
        reason=reason,
    )
    if not reason:
        result.update(
            start=progress["performance_start"],
            end=progress["confirmed_through"],
            total_return=float(progress["paper_return"]),
            drawdown=float(progress["paper_drawdown"]),
            fees=path["fees"],
            benchmark=path["benchmark"],
            benchmark_name=path["benchmark_name"],
            trades=sum(bool(o["filled"]) for d in path["days"][1:] for o in d["orders"]),
        )
    return result


def _evidence(idea, row):
    b = row["benchmark"]
    return asdict(
        EvidenceRow(
            strategy_id=idea.idea_id,
            regime="structural",
            definition_sha256=row["definition"],
            evidence_stage=row["stage"],
            provenance=row["source"],
            trades_in_regime=row["trades"],
            return_in_regime=row["total_return"],
            max_drawdown_in_regime=row["drawdown"],
            benchmark_in_regime=b,
            excess_in_regime=row["total_return"] - b if b is not None else None,
            date_ranges=(row["start"][:7] + " to " + row["end"][:7],),
        )
    )


def stages(store, idea):
    """Read and deduplicate pinned stage evidence for one idea.

    Args:
        store: Project store.
        idea: Strategy definition.

    Returns:
        Verified rows, refusals, missing evidence and candidate ledger.
    """
    edges = store.edges(idea.project_id, src=idea.idea_id, include_stale=False)
    records = research_records(edges)
    definition = idea_definition_sha256(idea)
    rows, attempts, seen = [], [], set()
    for record in records:
        kind = record["kind"]
        stage = {"run": "backtest", "study": "holdout", "paper": "shadow"}[kind]
        source = record.get("binding_id") or record.get("study_id") or record.get("run_id")
        row = dict(
            stage=stage,
            source=source,
            definition=record.get("launch_sha256"),
            report=record.get("report_sha256"),
            run=record.get("run_id"),
            reason=None,
            overlaps=[],
        )
        rows.append(row)
        try:
            if not record["available"]:
                raise ValueError("missing_or_changed")
            if record.get("launch_sha256") != definition:
                raise ValueError("unversioned" if not record.get("launch_sha256") else "old_version")
            parent = next(
                r for r in records if r["kind"] == "run" and r["available"] and r["run_id"] == record["run_id"]
            )
            root = local_run(parent["run_id"])
            card, files, config, version = _card(root, parent["report_sha256"])
            row.update(version=version, parent=parent["report_sha256"])
            if kind == "run":
                from src.reports.verification import bundle
                from .data_coverage import coverage
                from src.paper.prices import normalize

                row.update(_metrics(root, card, files))
                from backtest.engines._market_hooks import code_currency, matched_market

                codes = config.get("codes") or []
                if codes and all(matched_market(code) for code in codes):
                    currencies = {code_currency(code) for code in codes}
                    if len(currencies) == 1:
                        row["currency"] = currencies.pop()
                row["bundle"] = bundle(card, files, config, version, parent["report_sha256"])
                row["coverage"] = []
                if config.get("interval", "1D") == "1D":
                    for name in files:
                        if not name.startswith("artifacts/ohlcv_") or not name.endswith(".csv"):
                            continue
                        symbol = name[len("artifacts/ohlcv_") : -4]
                        try:
                            market = normalize(symbol)[1]
                        except ValueError:
                            row["coverage"].append(dict(symbol=symbol, comparable=False))
                            continue
                        with (root / name).open() as f:
                            observed = [r[0][:10] for r in list(csv.reader(f))[1:]]
                        row["coverage"].append(
                            coverage(
                                dict(
                                    symbol=symbol,
                                    market=market,
                                    start=config["start_date"][:10],
                                    end=config["end_date"][:10],
                                    observed=observed,
                                    source=canonical_json(card.get("data_sources") or ["unreported"]),
                                    fallback=(canonical_json(card["data_provenance"])
                                              if card.get("data_provenance") is not None else None),
                                )
                            )
                        )
                identity = (version, files["artifacts/equity.csv"])
            elif kind == "study":
                row.update(_holdout(record, root, files, config, attempts, row))
                identity = (version, row["start"], row["end"])
            else:
                row.update(_shadow(record))
                identity = (version, source)
            if identity in seen:
                row["reason"] = "duplicate"
            seen.add(identity)
        except (
            ValueError,
            KeyError,
            OSError,
            TypeError,
            StopIteration,
            IndexError,
            ArithmeticError,
            AttributeError,
        ) as exc:
            row["reason"] = str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else "invalid_evidence"
    for row in rows:
        if row["reason"]:
            continue
        for other in rows:
            if (
                other is not row
                and other.get("end")
                and other.get("version") == row["version"]
                and other["start"] <= row["end"]
                and row["start"] <= other["end"]
            ):
                row["overlaps"].append(other["source"])
                if row["stage"] == "shadow" and other["stage"] != "shadow":
                    row["reason"] = "historical_overlap"
        if row["stage"] == "holdout" and any(
            a["study"] != row["source"]
            and (
                (a["start"][:10] <= row["end"] and a["end"][:10] >= row["start"])
                or (a["test_start"][:10] <= row["end"] and a["test_end"][:10] >= row["start"])
            )
            for a in attempts
        ):
            row["reason"] = "test_used"
        if row["stage"] == "holdout":
            source_row = next((r for r in rows if r["stage"] == "backtest" and r["run"] == row["run"]), None)
            if (
                not source_row
                or not source_row.get("coverage")
                or any(not c["comparable"] for c in source_row["coverage"])
            ):
                row["reason"] = row["reason"] or "missing_data"
        if not row["reason"]:
            row["evidence"] = _evidence(idea, row)
    attempts.extend(_failed_attempts(records))
    return dict(
        definition=definition,
        stages=rows,
        attempts=attempts,
        missing=sorted({"backtest", "holdout", "shadow"} - {r["stage"] for r in rows if not r["reason"]}),
    )


def _linked(store, idea, bid):
    record = next(
        (
            r
            for r in research_records(store.edges(idea.project_id, src=idea.idea_id, include_stale=False))
            if r.get("binding_id") == bid and r["available"]
        ),
        None,
    )
    if not record or record.get("launch_sha256") != idea_definition_sha256(idea):
        raise ValueError("missing linked strategy version")
    return record


def lock_pair(store, idea, data):
    """Pre-register a Paper comparison between two existing, unchanged bindings.

    Args:
        store: Project store.
        idea: Original strategy.
        data: Candidate id, both bindings, future window and decision threshold.

    Returns:
        Immutable source pins and comparison terms.
    """
    from datetime import datetime, timezone

    candidate = store.get_idea(data["candidate"])
    if (
        idea.kind != "strategy"
        or not candidate
        or candidate.universe != idea.universe
        or candidate.project_id != idea.project_id
        or candidate.kind != "strategy"
        or candidate == idea
    ):
        raise ValueError("choose another strategy in this project")
    if not datetime.now(timezone.utc).date() < date.fromisoformat(data["start"]) < date.fromisoformat(data["end"]):
        raise ValueError("choose a future window")
    if (
        type(data["min_sessions"]) is not int
        or data["min_sessions"] < 2
        or type(data["margin"]) not in (float, int)
        or not math.isfinite(data["margin"])
        or data["margin"] < 0
    ):
        raise ValueError("invalid review conditions")
    pins = []
    instruments = []
    for owner, key in ((idea, "original"), (candidate, "replacement")):
        r = _linked(store, owner, data[key])
        instruments.append(sorted(_document(local_run(r["run_id"]), "config.json")[0]["codes"]))
        pins.append(
            dict(
                idea=owner.idea_id,
                binding=r["binding_id"],
                version=r["version"],
                definition=r["launch_sha256"],
                attachment=r["attachment_sha256"],
            )
        )
    if instruments[0] != instruments[1]:
        raise ValueError("different instruments")
    if pins[0]["version"] == pins[1]["version"]:
        raise ValueError("same strategy version")
    return dict(pins=pins)


def paired(store, document):
    """Compare only completed matching forward windows with equal terms.

    Args:
        store: Project store.
        document: Frozen comparison plan.

    Returns:
        Evidence gap, retain or review recommendation. Never changes a binding.
    """
    from datetime import datetime, timezone

    data = document["input"]
    if datetime.now(timezone.utc).date() <= date.fromisoformat(data["end"]):
        return dict(status="pending")
    windows = []
    try:
        for pin in document["result"]["pins"]:
            idea = store.get_idea(pin["idea"])
            record = _linked(store, idea, pin["binding"])
            if (
                record["version"] != pin["version"]
                or record["attachment_sha256"] != pin["attachment"]
                or record["launch_sha256"] != pin["definition"]
            ):
                return dict(status="version_changed")
            row = _shadow(record)
            if row["reason"]:
                return dict(status=row["reason"])
            tape = [r for r in row["trace"] if data["start"] <= r["day"] <= data["end"]]
            if any(r["external_flow"] for r in tape):
                return dict(status="external_flow")
            if any(not math.isfinite(float(r["nav"])) or float(r["nav"]) <= 0 for r in tape):
                return dict(status="missing_closes")
            if tape and tape[0].get("market"):
                from .data_coverage import coverage

                gaps = coverage(
                    dict(
                        market=tape[0]["market"],
                        symbol="pair",
                        source="paper",
                        start=data["start"],
                        end=data["end"],
                        observed=[r["day"] for r in tape],
                    )
                )
                if not gaps["comparable"]:
                    return dict(status="missing_closes", coverage=gaps)
            elif row["end"] < data["end"] or row["start"] > data["start"]:
                return dict(status="insufficient")
            if len(tape) < data["min_sessions"]:
                return dict(status="insufficient")
            windows.append(
                (
                    [(r["day"], r["fee_schedule"], row["currency"]) for r in tape],
                    float(tape[-1]["nav"]) / float(tape[0]["nav"]) - 1,
                )
            )
    except (ValueError, KeyError, AttributeError, ArithmeticError, TypeError):
        return dict(status="missing_or_changed")
    if windows[0][0] != windows[1][0]:
        return dict(status="incompatible")
    a, b = [r for _, r in windows]
    return dict(status="review" if b - a > data["margin"] else "retain", original=a, candidate=b, delta=b - a)
