"""Recompute decisive report figures and detect unparsed tool-call leaks."""

from __future__ import annotations

import argparse
import html
import re
import unicodedata
from pathlib import Path

import mistune

from evals.grounding.figures import parse_figures_block, scan_figures
from src.desk.definitions import load_definition_document
from src.desk.playbook import compile_playbook
from src.product.tool_results import _looks_like_tool_call_syntax

from .snapshot import _decimal, _json, load_plan, read_snapshot, run_path


_JSON_CALL = re.compile(r"""["'](?:tool_calls?|function_call)["']\s*:|["']type["']\s*:\s*["'](?:tool_call|function_call)["']""", re.I)
_SINGLE_BAR_DSML = re.compile(r"<\s*/?\s*[|│]\s*dsml\s*[|│]", re.I)
_FROZEN_CITATION = "#frozen-"
_CITATION_VALUE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s+(\S+)")
_MARKDOWN = mistune.create_markdown(renderer="ast", plugins=["table"])


def _required_steps(case):
    document = load_definition_document(f"builtin/{case['preset']}")
    return [step for step in compile_playbook(document, case["variables"], "en").steps if step.required]


def _coverage_instruction(case):
    steps = _required_steps(case)
    headings = "\n".join(f"- `## {step.step_id}` — {step.instruction}" for step in steps)
    return (
        "\nFor cross-run coverage, include these level-two Markdown headings verbatim, in addition to your "
        "usual report sections. Under each heading write the result of the step or explain its evidence gap. "
        "When you have relevant frozen support, cite it inline as `[number UNIT](#frozen-ID)`. "
        "ID is a frozen fact ID or a registered metric ID, UNIT must match the record, and the number must "
        "match that fact or the independently recomputed metric. Use decimal notation without separators. "
        "Include the claim in the same section as its citation.\n"
        f"{headings}"
    )


def _coverage_content(tokens, expected):
    content = cited = False
    for token in tokens:
        kind = token["type"]
        if kind == "link" and token["attrs"]["url"].startswith(_FROZEN_CITATION):
            reference = token["attrs"]["url"][len(_FROZEN_CITATION):]
            label = "".join(child.get("raw", "") for child in token["children"] if child["type"] == "text")
            parsed = _CITATION_VALUE.fullmatch(label.strip())
            if parsed and reference in expected:
                value, unit, tolerance = expected[reference]
                cited |= parsed[2] == unit and abs(_decimal(parsed[1]) - value) <= tolerance
        elif kind == "text":
            content |= any(char.isalnum() for char in token["raw"])
        elif kind != "heading":
            has_content, has_citation = _coverage_content(token.get("children", ()), expected)
            content |= has_content
            cited |= has_citation
    return content, cited


def coverage(report: str, snapshot: dict) -> dict:
    """Measure covered required sections using one frozen citation contract.

    Args:
        report: Published Markdown from any experiment arm.
        snapshot: Verified common case evidence and registered metrics.

    Returns:
        Covered and scheduled step counts.
    """
    case, facts = snapshot["case"], snapshot["evidence"]["facts"]
    expected = {key: (_decimal(fact["value"]), fact["unit"], 0) for key, fact in facts.items()}
    expected.update({key: (_expected(metric, facts), metric["unit"], _decimal(metric["tolerance"]))
                     for key, metric in case["metrics"].items()})
    required = {step.step_id for step in _required_steps(case)}
    covered = set()
    current = None
    section = []
    for token in [*_MARKDOWN(report), {"type": "heading", "attrs": {"level": 1}}]:
        if token["type"] == "heading" and token["attrs"]["level"] <= 2:
            if current in required and all(_coverage_content(section, expected)):
                covered.add(current)
            current = None
            title = token.get("children", ())
            if token["attrs"]["level"] == 2 and len(title) == 1 and title[0]["type"] == "text":
                current = title[0]["raw"].strip()
            section = []
        elif current in required:
            section.append(token)
    return {"covered": len(covered), "total": len(required)}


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
        + _coverage_instruction(case)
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
