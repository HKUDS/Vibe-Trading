"""Recompute compact arithmetic handoffs without promoting analysis to observed evidence."""

from __future__ import annotations

import ast
import operator
import re
from decimal import Decimal, DecimalException, localcontext

NOTE = (
    "For decision-critical arithmetic, independently derive the formula from original inputs before "
    "reading peer conclusions. Start the note with up to three lines like CHECK net = (1+0.12)*(1-0.1)-1 "
    "(plain decimals, + - * / and parentheses only, one expression per line, no result or units). "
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
    "still need support. Keep CHECK lines internal. "
)
_LINE = re.compile(
    r"^CHECK[ \t]+(?:([\w. -]{1,32})[ \t]*=[ \t]*)?([^\r\n]{1,160})\r?$", re.MULTILINE,
)
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def _calculate(text: str) -> Decimal:
    if not re.fullmatch(r"[0-9.()+*/ -]+", text):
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
