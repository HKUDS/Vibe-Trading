"""Recompute compact arithmetic handoffs without promoting analysis to observed evidence."""

from __future__ import annotations

import ast
import operator
import re
from decimal import Decimal, DecimalException, localcontext

NOTE = (
    "For decision-critical arithmetic, independently derive the formula from original inputs before "
    "reading peer conclusions. For single cases use up to three lines like CHECK net = (1+0.12)*(1-0.1)-1 "
    "(plain decimals, + - * / parentheses, min, max and sqrt, one expression per line, no result or units). "
    "The host recomputes each expression. Explain the units, time and base in prose. "
)
REVIEW = (
    "For each binding limit independently rebuild the end balance in one unit from the original inputs. "
    "Apply successive percentage changes to the updated base, cash flows and contracts to their stated "
    "bases. Compare before rounding. Resolve competing formulas by checking bases, dates and signs. "
    "For a spread S = A - B, show the signed change ΔS = ΔA - ΔB before naming its direction. "
    "For stock consideration use exchange ratio × buyer price minus target price unless defined otherwise. "
    "Do not infer absolute gaps or premiums without initial levels. "
    "Host arithmetic checks only evaluate the submitted expressions. Inputs and economic assumptions "
    "still need support. Recompute both cases from original inputs. Explain a change of decision "
    "only if the unrounded values cross the actual boundary. Resolve DISPUTE and OPEN items or "
    "identify the missing evidence. Keep CHECK, SCENARIO and issue labels internal. "
)
_LINE = re.compile(
    r"^CHECK[ \t]+(?:([\w. -]{1,32})[ \t]*=[ \t]*)?([^\r\n]{1,160})\r?$", re.MULTILINE,
)
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def _calculate(text: str) -> Decimal:
    # Parse mathematical powers with the correct precedence. The visitor accepts
    # only literal squares, cubes and square roots, never arbitrary exponents.
    text = text.replace("^", "**")
    if not re.fullmatch(r"(?:[0-9.,()+*/ -]|min|max|sqrt)+", text):
        raise ValueError("Unsupported expression")
    tree = ast.parse(text, mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 64:
        raise ValueError("Expression too long")

    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return Decimal(ast.get_source_segment(text, node))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = visit(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            # No name resolution or arbitrary Python calls. Only bounded decimal operations.
            if node.func.id == "sqrt" and len(node.args) == 1:
                return visit(node.args[0]).sqrt()
            if node.func.id in ("min", "max") and 2 <= len(node.args) <= 16:
                compare = min if node.func.id == "min" else max
                return compare(visit(arg) for arg in node.args)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            exponent = ast.get_source_segment(text, node.right)
            if exponent in ("2", "3"):
                value = visit(node.left)
                return value * value if exponent == "2" else value * value * value
            if exponent.replace(" ", "") in ("1/2", "0.5"):
                return visit(node.left).sqrt()
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](visit(node.left), visit(node.right))
        raise ValueError("Unsupported operation")

    with localcontext() as ctx:
        ctx.prec = 40
        value = +visit(tree.body)
        if not value.is_finite():
            raise ValueError("Nonfinite result")
        return value


def check_handoff(note: str) -> list[dict[str, str]]:
    """Evaluate bounded CHECK lines from the visible part of one analyst note.

    Args:
        note: Verbatim handoff excerpt within the recipient's evidence scope.

    Returns:
        Named expressions with decimal results or an explicit calculation error.
    """
    checks = []
    for match in _LINE.finditer(note):
        label, expr = match.groups()
        name = (label or "").strip() or f"expr_{len(checks) + 1}"
        expr = expr.strip()
        try:
            value = str(_calculate(expr))
        except (DecimalException, SyntaxError, ValueError, RecursionError):
            value = "invalid"
        checks.append({"name": name, "expression": expr, "result": value})
        if len(checks) == 3:
            break
    return checks


TIMING = (
    "For a growing perpetuity at t, divide the first cash flow AFTER t by the discount-growth spread. "
    "Grow the t flow once. If the task already supplies the t+1 flow, use it directly. "
)
SCENARIO = (
    "For a paired threshold test, the FIRST internal handoff line must be a machine-readable "
    "SCENARIO, replacing CHECK. Example for two net balances:\n"
    "SCENARIO balance | USD | Q2 | given | 120-40 | 120-65 | >= 75\n"
    "Replace every example field. Use numeric expressions in the requested unit, no =result, no variable "
    "names. Supported: + - * / parentheses, sqrt(x), x^2, min and max. Preserve raw operands. "
    "Use the quoted unit unless a multiplier is explicitly specified. Respect the metric definition: "
    "a requested magnitude is nonnegative. Convert ratios to requested percent or bp inside each expression. "
    "Use the actual < <= > >= and cutoff. For a ratio requested in percent, include *100. "
    "Use literal given or comma-separated evidence IDs. "
    "Rebuild both from raw inputs. Change only the stated inputs and their dependents. Align the "
    "valuation date and first projected cash flow. Do not substitute a prior period for a forward one. "
    f"{TIMING}"
    "If relevant, put each material gap, disagreement or discarded hypothesis on its own line "
    "starting OPEN, DISPUTE or REJECTED and give the reason. "
)
_SCENARIO_LINE = re.compile(r"^SCENARIO[ \t]+([^\r\n]{1,512})\r?$", re.MULTILINE)
_DECISION = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
_ISSUE = re.compile(r"^(OPEN|DISPUTE|REJECTED)[ \t]+([^\r\n]{1,200})\r?$", re.MULTILINE)


def _scale_conflict(note, unit, values):
    """Flag both results written at a different scale in the same unit. Never guess which is right."""
    from .figures import _RATE_SCALES, _displayed_figures, _unit

    scale = _RATE_SCALES.get(_unit(unit.replace("_", " ")))
    if scale not in (-2, -4) or values[0] == values[1]:
        return False
    figures = [f for f in _displayed_figures(_SCENARIO_LINE.sub("", note))
               if _RATE_SCALES.get(f.unit) == scale and f.number]
    # Require distinct, nonzero displays for both conversions.
    def matches(shift):
        candidates = [{f.number for f in figures if abs(f.number - v.scaleb(shift)) <= f.tolerance}
                      for v in values]
        return all(candidates) and len(candidates[0] | candidates[1]) >= 2

    return all(values) and not matches(0) and matches(-scale)


def research_state(note: str, sources: set[str]) -> dict:
    """Extract scoped analyst claims and recompute paired tests without verifying assumptions.

    Args:
        note: Complete visible lines of an analyst handoff.
        sources: Non-note evidence identifiers visible to the recipient.

    Returns:
        Analyst issues and paired calculations, with unresolved references clearly marked.
    """
    state = {}
    if issues := _ISSUE.findall(note)[:3]:
        state["issues"] = [{"kind": k, "reason": v} for k, v in issues]
    for line in _SCENARIO_LINE.findall(note)[:1]:
        try:
            name, unit, period, source, base, changed, test = (p.strip() for p in line.split("|"))
            match = re.fullmatch(r"(<=?|>=?)\s*(-?(?:\d+\.?\d*|\.\d+))", test)
            if not match or not all((name, unit, period, source)) or max(len(base), len(changed)) > 160:
                raise ValueError("Invalid comparison")
            op, limit = match.groups()
            # Compare before formatting. Arithmetic never certifies the analyst's choice of inputs.
            values = [_calculate(expr) for expr in (base, changed)]
            verdicts = [_DECISION[op](v, Decimal(limit)) for v in values]
            refs = {s.strip() for s in source.split(",")}
            state["scenario"] = {
                "metric": name, "unit": unit, "period": period, "source": source,
                "unresolved_refs": sorted(refs - sources - {"given"}),
                "test": test, "base": str(values[0]), "changed": str(values[1]),
                "passes": verdicts, "flips": verdicts[0] != verdicts[1],
            }
            if _scale_conflict(note, unit, values):
                state["scenario"].update(
                    warning="Possible ratio vs display unit conflict. Rebuild in the threshold unit before deciding.",
                    passes=None, flips=None,
                )
        except (DecimalException, SyntaxError, ValueError, RecursionError):
            state["scenario"] = {"error": "Invalid expression or decision test. Rebuild from primary inputs."}
    return state
