"""Recompute decisive report figures and detect unparsed tool-call leaks."""

from __future__ import annotations

import argparse
import html
import re
import unicodedata
from pathlib import Path

from evals.grounding.figures import parse_figures_block, scan_figures
from src.product.tool_results import _looks_like_tool_call_syntax

from .snapshot import _decimal, _json, load_plan, read_snapshot, run_path


_JSON_CALL = re.compile(r"""["'](?:tool_calls?|function_call)["']\s*:|["']type["']\s*:\s*["'](?:tool_call|function_call)["']""", re.I)
_SINGLE_BAR_DSML = re.compile(r"<\s*/?\s*[|│]\s*dsml\s*[|│]", re.I)


def _expected(metric, facts):
    operation = metric["operation"]
    values = [_decimal(facts[key]["value"]) for key in metric["facts"]]
    if operation == "value":
        return values[0]
    if operation == "return":
        return (values[0] / values[1] - 1) * 100
    if operation == "relative_return":
        return (values[0] / values[1] - values[2] / values[3]) * 100
    raise ValueError(f"Unsupported metric operation {operation!r}")


def report_instruction(case: dict) -> str:
    """Build the identical historical prompt and claim format for both arms.

    Args:
        case: Resolved case including preregistered metric definitions.
    Returns:
        Question, evidence cutoff and mandatory report declarations.
    """
    metrics = "; ".join(
        f"{key} ({metric['unit']}; {metric['operation']} of {', '.join(metric['facts'])})"
        for key, metric in case["metrics"].items()
    )
    return (
        f"{case['question']}\nHistorical session: {case['day']}. Evidence cutoff: {case['cutoff']}. "
        "Use only frozen evidence and explain limitations. In the final report, include these figures in a fenced figures "
        "block, one line per metric: value with unit | observed or derived | explanation | metric_id. "
        f"Include each metric exactly once: {metrics}. Declare any other measured figures too. "
        "For other figures use the frozen fact ID, or mark an original proposed threshold as proposed. "
        "Intermediate notes should cite the evidence without emitting a figures block."
    )


def _cell_unit(block, declaration):
    line = block.raw.splitlines()[declaration.index - 1].strip().replace("｜", "|")
    cell = line.lstrip("|").split("|", 1)[0].strip()
    if cell.endswith("%"):
        return "%"
    if cell.lower().endswith("pp"):
        return "pp"
    if cell.endswith("$") or cell.startswith("$"):
        return "USD"
    return cell.split()[-1].upper()


def audit(report: str, snapshot: dict) -> dict:
    """Check the report against the frozen facts and preregistered arithmetic.

    Args:
        report: Raw report Markdown, before blinding or formatting.
        snapshot: Verified case evidence.
    Returns:
        Major errors, tool-call leaks and successfully recomputed metric IDs.
    """
    block = parse_figures_block(report)
    metrics = snapshot["case"]["metrics"]
    facts = snapshot["evidence"]["facts"]
    errors = [{"code": "malformed_figure", "line": line} for line, _ in block.malformed]
    by_metric = {}
    for declaration in block.declarations:
        by_metric.setdefault(declaration.ref, []).append(declaration)
    checked = []
    for identifier, metric in metrics.items():
        declared = by_metric.get(identifier, [])
        if len(declared) != 1:
            errors.append({"code": "missing_or_duplicate_metric", "metric": identifier})
            continue
        claim = declared[0]
        expected_role = "observed" if metric["operation"] == "value" else "derived"
        if claim.role != expected_role or _cell_unit(block, claim) != metric["unit"]:
            errors.append({"code": "metric_role_or_unit", "metric": identifier})
            continue
        try:
            actual = _decimal(claim.value_text.rstrip("%")) * _decimal(claim.scale)
        except ValueError:
            errors.append({"code": "invalid_metric_value", "metric": identifier})
            continue
        expected = _expected(metric, facts)
        if abs(actual - expected) > _decimal(metric["tolerance"]):
            errors.append({
                "code": "metric_mismatch", "metric": identifier,
                "claimed": str(actual), "expected": str(expected),
            })
        else:
            checked.append(identifier)
    for declaration in block.declarations:
        if declaration.ref in metrics or declaration.role == "proposed":
            continue
        fact = facts.get(declaration.ref)
        try:
            matches = (
                fact is not None and declaration.role in {"observed", "cited"}
                and _cell_unit(block, declaration) == fact["unit"]
                and _decimal(declaration.value_text.rstrip("%")) * _decimal(declaration.scale) == _decimal(fact["value"])
            )
        except ValueError:
            matches = False
        if not matches:
            errors.append({"code": "unverified_figure", "reference": declaration.ref, "line": declaration.index})
    for figure in scan_figures(report, block):
        if figure.shape != "measured":
            continue
        declared = block.match(
            figure.value, figure.percent, figure.digits, figure.point_marked, scale=figure.scale,
        )
        if declared is None or figure.currency_code and _cell_unit(block, declared) != figure.currency_code:
            errors.append({"code": "undeclared_prose_figure", "line": figure.line, "text": figure.text})
    text = unicodedata.normalize("NFKC", html.unescape(report))
    text = "".join(character for character in text if unicodedata.category(character) != "Cf")
    found_call = _looks_like_tool_call_syntax(text) or _SINGLE_BAR_DSML.search(text) or _JSON_CALL.search(text)
    leaks = ["unparsed_tool_call"] if found_call else []
    return {"major_errors": errors, "tool_leaks": leaks, "checked_metrics": checked}


def main() -> None:
    """Audit one raw Markdown report against a previously frozen case."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("case_id")
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    cases, _ = load_plan()
    case = next((item for item in cases if item["id"] == args.case_id), None)
    if case is None:
        parser.error("Unknown case")
    result = audit(args.report.read_text(encoding="utf-8"), read_snapshot(run_path(args.run_id), case))
    print(_json(result))
    raise SystemExit(1 if result["major_errors"] or result["tool_leaks"] else 0)


if __name__ == "__main__":
    main()
