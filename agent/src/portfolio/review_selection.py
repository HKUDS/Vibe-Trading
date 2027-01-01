"""Resolve only the selected equity marks of a sealed local run."""

import csv
from datetime import date
from .review_market import Text, Evidence


class SelectionRange(Evidence):
    run: Text
    report: Text
    start: date
    end: date


def marks(pin):
    from src.projects.strategy_stages import _card, local_run

    root = local_run(pin.run)
    _, _, _, version = _card(root, pin.report)
    rows = []
    with (root / "artifacts/equity.csv").open() as stream:
        for row in csv.DictReader(stream):
            day = date.fromisoformat(row["timestamp"][:10])
            if pin.start <= day <= pin.end:
                rows.append(dict(at=row["timestamp"], equity=float(row["equity"])))
                if len(rows) > 120:
                    raise ValueError("select at most 120 marks")
    if not rows or rows[0]["at"][:10] != str(pin.start) or rows[-1]["at"][:10] != str(pin.end):
        raise ValueError("reselect the source window")
    _card(root, pin.report)
    return dict(**pin.model_dump(mode="json"), version=version, rows=rows)


class RunPin(Evidence):
    run: Text
    report: Text


def preflight(pin):
    """Read run evidence without fetching prices or creating accounts."""
    from src.paper.strategy import load_run
    from src.projects.strategy_stages import local_run, _card

    _, _, config, version = _card(local_run(pin.run), pin.report)
    try:
        strategy = load_run(pin.run, report_sha256=pin.report)
    except ValueError as exc:
        return dict(status="replay_only", reason=str(exc), version=version,
                    report=pin.report, preview_only=True)
    panel = config.get("research_panel")
    return dict(
        status="panel_required" if panel else "compatible",
        version=version,
        symbols=list(strategy.symbols.values()),
        panel=panel and panel["revision"],
        fields=panel and panel["fields"],
        idea=config.get("idea_id"),
        last=config["end_date"],
        strategy_version=strategy.digest,
        report=pin.report,
        differences=strategy.differences,
        preview_only=True,
    )
