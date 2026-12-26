"""Replay Desk report verification from saved evidence and presentation fields."""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from dataclasses import asdict, replace
from decimal import Decimal, DecimalException
from itertools import islice
from pathlib import Path

from src.desk.close_evidence import close_register, comparison_window
from src.desk.figures import _RATE_SCALES, _REPORT_NUMBER, _evidence_figure, _figure, _matches_display
from src.desk.frozen import _at
from src.desk.lead import _ledger
from src.desk.markdown import (
    _CITATION, _FIELD, _blocks, _citation_ids, _close_pairs, _delivered, _eligible, _expand_fields, _paragraph, _paths,
    _price_ranges, _record_value, _report_layout, verify_markdown,
)
from src.tools.redaction import redact_text


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _raw_answer(run: Path, audit: dict) -> str:
    if isinstance(audit.get("calculated_report"), str):
        return audit["calculated_report"]
    if isinstance(audit.get("raw_report"), str):
        return audit["raw_report"]
    thread = run / "nodes/lead/thread.jsonl"
    for line in reversed(thread.read_text(encoding="utf-8").splitlines()):
        entry = json.loads(line)
        if entry["type"] == "assistant" and isinstance(entry.get("content"), str) and not entry.get("tool_calls"):
            if content := entry["content"].strip():
                return redact_text(content)
    raise ValueError("No final assistant answer in the archived thread")


def _inputs(run: Path):
    if not (run / "lead-report.md").is_file():
        raise ValueError("No published report")
    audit_path = run / "lead-verification.json"
    if not audit_path.is_file():
        raise ValueError("No archived request presentation")
    audit = _read(audit_path)
    meta = _read(run / "lead.json")
    cutoff = _at(meta["as_of"]) if meta.get("as_of") else None
    if not (run / "desk/ledger.json").is_file():
        raise ValueError("No archived evidence ledger")
    ledger = _ledger(run, cutoff)
    records = {row.evidence_id: row for row in ledger.project(
        ledger.get_snapshot().snapshot_id, node_id="lead",
    ).records}
    presented = {key: set(map(tuple, paths)) for key, paths in audit["presented"].items()}
    decisions = audit.get("decision_sections", meta.get("decision_sections"))
    return _raw_answer(run, audit), records, presented, decisions, audit.get("market_intervals", {})


_VERIFIED = {"verified", "derived-verified"}


def _mutation(display, new_number, *, exact=False):
    match = _REPORT_NUMBER.fullmatch(display)
    if not match:
        return None
    original = _figure(match)
    if new_number.is_signed() != original.number.is_signed():
        return None
    literal = Decimal(match["number"].replace(",", ""))
    if not literal or not original.number:
        return None
    amount = abs(new_number * literal / original.number)
    # Retain the displayed precision for the perturbation. Real values from
    # unrelated sources are transcribed as they exist in those sources.
    resolution = literal.as_tuple().exponent
    if exact:
        resolution = min(amount.normalize().as_tuple().exponent, resolution)
    amount = amount.quantize(Decimal(1).scaleb(resolution))
    prefix, suffix = match.span("number")
    number_format = ",f" if "," in match["number"] else "f"
    replacement = display[:prefix] + format(amount, number_format) + display[suffix:]
    changed = _figure(_REPORT_NUMBER.fullmatch(replacement))
    if changed.number == original.number:
        return None
    return replacement, changed


def _other_values(records, presented):
    values = {}
    for key, row in records.items():
        if not _eligible(row) or key not in presented:
            continue
        root = _record_value(row)
        values[key] = [
            figure for path, _ in _paths(root) if path and _delivered(key, path, presented)
            and (figure := _evidence_figure(root, row.unit or row.currency, path)) is not None
        ]
    return values


def _foreign_value(display, rng, pool, cited):
    match = _REPORT_NUMBER.fullmatch(display)
    if not match:
        return None
    original = _figure(match)
    unrelated = sorted(pool.keys() - cited)
    rng.shuffle(unrelated)
    for key in unrelated:
        fields = pool[key].copy()
        rng.shuffle(fields)
        for item in fields:
            if original.unit in _RATE_SCALES and item.unit in _RATE_SCALES:
                number = item.number.scaleb(_RATE_SCALES[item.unit] - _RATE_SCALES[original.unit])
            elif original.unit not in _RATE_SCALES and item.unit not in _RATE_SCALES and (
                original.unit is None or _matches_display(
                    replace(original, number=item.number),
                    item.number, item.unit,
                )
            ):
                number = item.number
            else:
                continue
            changed = _mutation(display, number, exact=True)
            if changed:
                return changed[0], key
    return None


def _calibrate(blocks, checked, records, presented, decisions, intervals, sample_size, seed, window=None):
    rng = random.Random(seed)
    sites = [
        (index, figure) for index, block in enumerate(checked.paragraphs) for figure in block.figures
        if figure.role in _VERIFIED
    ]
    rng.shuffle(sites)
    pool = _other_values(records, presented)
    evidence = {key: row for key, row in records.items() if presented.get(key)}
    price_ranges = _price_ranges(evidence)
    pairs = _close_pairs(evidence, presented, intervals, window=window)
    results = {"drift": [], "foreign": []}

    # Cache only earlier tables. A mutated row must build its own proof.
    daily, before = {}, []
    for block, backtest, decision, _ in _report_layout(blocks, decisions):
        before.append(daily.copy())
        if intervals and "|" in block:
            _paragraph(
                block, evidence, backtest=backtest, presented=presented, price_ranges=price_ranges, decision=decision,
                pairs=pairs, register=close_register(blocks, pairs), market_intervals=intervals, daily=daily,
            )

    def audit(kind, index, figure, replacement, foreign=None):
        source = blocks[index]
        start = figure.start
        assert source[start:start + len(figure.display)] == figure.display
        mutated = list(blocks)
        mutated[index] = source[:start] + replacement + source[start + len(figure.display):]
        # Keep the whole report's heading and backtest context while checking
        # only the block whose number changed.
        block, backtest, decision, _ = next(islice(_report_layout(mutated, decisions), index, None))
        checked_block = _paragraph(
            block, evidence, backtest=backtest, presented=presented, price_ranges=price_ranges, decision=decision,
            pairs=pairs, register=close_register(mutated, pairs), market_intervals=intervals,
            previous=checked.paragraphs[index - 1] if index else None, daily=before[index].copy(),
        )
        verdict = next((
            check.role for check in checked_block.figures
            if check.start == start and check.display == replacement
        ), "unparsed")
        results[kind].append({
            "block": index + 1, "start": start, "original": figure.display,
            "replacement": replacement, "verdict": verdict, "other_evidence": foreign,
        })

    for index, figure in sites:
        if len(results["drift"]) < sample_size:
            match = _REPORT_NUMBER.fullmatch(figure.display)
            if match and (original := _figure(match)).number:
                for _ in range(16):
                    delta = Decimal(rng.randrange(200, 1001)) / 10_000 * rng.choice([-1, 1])
                    changed = _mutation(figure.display, original.number * (1 + delta))
                    if changed and Decimal("0.02") <= abs(changed[1].number / original.number - 1) <= Decimal("0.10"):
                        audit("drift", index, figure, changed[0])
                        break
        if len(results["foreign"]) < sample_size:
            cited = {key for ref in _CITATION.finditer(blocks[index]) for key in _citation_ids(ref)}
            cited.update(ref[1] for ref in _FIELD.finditer(_expand_fields(blocks[index])))
            if figure.reference:
                cited.add(figure.reference.split(":", 1)[0])
            cited.update(ref.split(":", 1)[0] for ref in figure.operands)
            try:
                foreign = _foreign_value(figure.display, rng, pool, cited)
            except DecimalException:
                foreign = None
            if foreign:
                audit("foreign", index, figure, *foreign)
        if all(len(items) >= sample_size for items in results.values()):
            break
    return {
        "requested_per_group": sample_size, "verified_sites": len(sites),
        **{key: {"tried": len(items), "accepted": sum(row["verdict"] in _VERIFIED for row in items),
                 "verdicts": dict(Counter(row["verdict"] for row in items)), "items": items}
           for key, items in results.items()},
    }


def replay(run: Path, *, sample_size: int = 0, seed: int = 7, decision_sections=()) -> dict:
    """Verify one archived run and expose every figure and citation verdict.

    Args:
        run: Swarm run directory containing the Desk artifacts.
        sample_size: Maximum perturbations per group in this report.
        seed: Reproducible sampling seed.
        decision_sections: Explicit override for archives missing the decision headings.

    Returns:
        Replay counts and source blocks, or a reason the run cannot be evaluated.
    """
    result = {"run": str(run)}
    try:
        raw, records, presented, saved_decisions, intervals = _inputs(run)
        decisions = saved_decisions if saved_decisions is not None else decision_sections
        window = comparison_window(_read(run / "lead-verification.json").get("close_window", ""))
        checked = verify_markdown(raw, records, presented=presented, decision_sections=decisions,
                                  market_intervals=intervals, window=window)
    except (OSError, ValueError, LookupError, TypeError) as exc:
        return {**result, "status": "not_evaluable", "reason": str(exc)}
    blocks = tuple(_blocks(raw))
    mutations = _calibrate(
        blocks, checked, records, presented, decisions, intervals, sample_size, seed, window,
    ) if sample_size else None
    return {
        **result, "status": "replayed", "decision_sections": list(decisions),
        "decision_sections_archived": saved_decisions is not None, "calibration": mutations,
        "unverified": checked.unverified_count, "proposed": checked.proposed_count, "derived": checked.derived_count,
        "blocks": [
            {"source": source, **asdict(block)}
            for source, block in zip(blocks, checked.paragraphs, strict=True)
        ],
    }


def main() -> int:
    """Print one JSON record per archived run.

    Returns:
        Zero if any run directory was found, otherwise two.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+", help="Run directories or parents containing archived runs")
    parser.add_argument("--samples", type=int, default=0, help="Perturbations per group per report (use 50 for calibration)")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--decision-section", action="append", default=[], help="Heading override for old archives")
    args = parser.parse_args()
    if args.samples < 0:
        parser.error("--samples must be nonnegative")
    runs = dict.fromkeys(
        run for path in args.paths
        for run in ([path] if (path / "lead.json").is_file() else sorted(x.parent for x in path.rglob("lead.json")))
    )
    for run in runs:
        print(json.dumps(replay(
            run, sample_size=args.samples, seed=args.seed, decision_sections=args.decision_section,
        ), ensure_ascii=False), flush=True)
    return 0 if runs else 2


if __name__ == "__main__":
    raise SystemExit(main())
