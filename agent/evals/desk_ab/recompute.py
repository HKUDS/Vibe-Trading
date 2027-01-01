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
_MARKDOWN = mistune.create_markdown(renderer="ast", plugins=["table"])
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]")
_ENGLISH_WORD = re.compile(r"[A-Za-z]+(?:['’–-][A-Za-z]+)*")
_SOURCE_LABEL = re.compile(r"\[source(?::[^\n]*?)?\]")
_COVERAGE_LENGTH = 200


def _required_steps(case):
    document = load_definition_document(f"builtin/{case['preset']}")
    return [step for step in compile_playbook(document, case["variables"], "en").steps if step.required]


def _coverage_instruction(case):
    steps = _required_steps(case)
    headings = "\n".join(f"- `## {step.step_id}` — {step.instruction}" for step in steps)
    return (
        "\nFor cross-run coverage, include these level-two Markdown headings verbatim, in addition to your "
        "usual report sections. Under each heading write at least 100 English words or 200 Chinese characters "
        "of substantive prose describing the result of the step or explaining its evidence gap. "
        "When you have relevant frozen support, cite it inline as `[number UNIT](#frozen-ID)`. "
        "ID is a frozen fact ID or a registered metric ID, UNIT must match the record, and the number must "
        "match that fact or the independently recomputed metric. Use decimal notation without separators. "
        "Include the claim in the same section as its citation.\n"
        f"{headings}"
    )


def _coverage_text(tokens, *, heading=False):
    text = []
    for token in tokens:
        kind = token["type"]
        if kind == "text" or heading and kind == "codespan":
            text.append(token["raw"])
        elif kind in {"softbreak", "linebreak"}:
            text.append(" ")
        elif kind not in {"heading", "block_quote", "image"} and (
            kind != "link" or not token["attrs"]["url"].startswith(_FROZEN_CITATION)
        ):
            children = _coverage_text(token.get("children", ()), heading=heading)
            text.append(f" {children} " if kind in {"paragraph", "list_item", "table_cell"} else children)
    return "".join(text)


def _coverage_length(tokens):
    text = _coverage_text(tokens)
    return len(_HAN.findall(text)) + 2 * len(_ENGLISH_WORD.findall(text))


def coverage(report: str, snapshot: dict) -> dict:
    """Measure required sections with at least 200 Chinese characters or equivalent.

    Args:
        report: Published Markdown from any experiment arm.
        snapshot: Verified common case and registered workflow.

    Returns:
        Covered and scheduled step counts.
    """
    from .judge_pack import _report_text

    case = snapshot["case"]
    normalized = _SOURCE_LABEL.sub("", _report_text(report, {case["preset"]}))
    required = {step.step_id.casefold() for step in _required_steps(case)}
    covered = set()
    current = None
    level = 0
    section = []
    for token in [*_MARKDOWN(normalized), {"type": "heading", "attrs": {"level": 1}}]:
        if token["type"] == "heading":
            title = _coverage_text(token.get("children", ()), heading=True).strip().casefold()
            depth = token["attrs"]["level"]
            if current and (depth <= level or title in required) and _coverage_length(section) >= _COVERAGE_LENGTH:
                covered.add(current)
            if title in required:
                current, level, section = title, depth, []
            elif depth <= level:
                current, level, section = None, 0, []
        elif current:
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
    """Build the identical historical prompt and claim format for all arms.

    Args:
        case: Resolved case including preregistered metric definitions.
    Returns:
        Question, evidence cutoff and mandatory report declarations.
    """
    declarations = []
    for identifier, metric in case["metrics"].items():
        operation = metric["operation"]
        role = "observed" if operation == "value" else "derived"
        unit = metric["unit"]
        suffix = unit if unit in {"%", "pp"} else f" {unit}"
        declarations.append(
            f"NUMBER{suffix} | {role} | {operation} of {', '.join(metric['facts'])} | {identifier}"
        )
    # Expose the identifiers of the operands, never the frozen answers.
    inputs = {fact for metric in case["metrics"].values() for fact in metric["facts"]}
    named = {metric["facts"][0] for metric in case["metrics"].values() if metric["operation"] == "value"}
    for fact in sorted(inputs - named):
        symbol, field = fact.rsplit(".", 1)
        unit = next(m["unit"] for m in case["metrics"].values() if m["facts"] == [f"{symbol}.close"])
        declarations.append(f"NUMBER {unit} | observed | {symbol} {field} | {fact}")
    template = "\n".join(declarations)
    return (
        f"{case['question']}\nHistorical session: {case['day']}. Evidence cutoff: {case['cutoff']}. "
        f"Use frozen evidence only. Start price research with the daily closes for {', '.join(case['symbols'])} "
        f"from {case['previous']} through {case['day']}. Cite the venue, date and source. "
        "Return is the percentage change from prior close. Relative return is the first asset's return "
        "minus the second's in percentage points. Use the original prices before rounding to four decimals. "
        "Keep intermediate notes brief, cite the underlying fields and leave final formatting to the report writer. "
        "Do not emit figures blocks in intermediate notes. Explain any missing evidence."
        + _coverage_instruction(case)
        + "\nFinal report contract. Put this fenced block immediately after the title. "
        "Replace NUMBER with the signed decimal value you established from evidence. Keep each metric ID, "
        "unit and role exactly as shown. Never invent a missing input.\n"
        f"```figures\n{template}\n```\n"
        "Use this as the report's numerical record. Quote the prices and difference consistently in the "
        "decision and cite the underlying dated price bars. Show the arithmetic with the above operands. "
        "Keep measurements to those requested here. The evidence register supports these fields only. "
        "Every measurement anywhere in the report, including a table, comparison, or threshold, requires a "
        "matching declaration. Never label observations as proposals. Express triggers in terms of the "
        "observed levels and use qualitative scenarios for unsupported quantities. "
        "State which evidence would reverse your decision. Preserve the opposing view and material gaps. "
        "Prefer short paragraphs over long tables. Limit intermediate role briefs to key findings, sources "
        "and caveats. Reuse retrieved observations and stop researching once the assignment is supported."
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
    # The offline audit counts leaked tags even inside Markdown code spans.
    text = text.replace("`", " ")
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
