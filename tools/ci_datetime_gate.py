#!/usr/bin/env python3
"""Check explicit timezones in the Python files selected by ci_grep_gates.sh."""

from __future__ import annotations

import ast
import sys
from pathlib import Path


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_name(node.value)}.{node.attr}"
    return ""


def _is_timezone(node: ast.AST) -> bool:
    if _name(node).endswith("timezone.utc"):
        return True
    return (
        isinstance(node, ast.Call)
        and _name(node.func) in {"ZoneInfo", "zoneinfo.ZoneInfo"}
        and len(node.args) == 1
        and not node.keywords
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
        and bool(node.args[0].value)
    )


def violations(source: str) -> list[tuple[int, str]]:
    """Find deprecated UTC calls and calls without a confirmed timezone.

    Args:
        source: Python source to inspect.

    Returns:
        Line numbers and reasons for rejected calls.

    Raises:
        SyntaxError: The source cannot be parsed.
    """
    findings = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        # Preserve the old grep's suffix coverage, including module aliases.
        if not _name(node.func.value).endswith("datetime"):
            continue
        if node.func.attr == "utcnow":
            findings.append((node.lineno, "deprecated datetime.utcnow()"))
        elif node.func.attr == "now":
            timezones = node.args + [kw.value for kw in node.keywords if kw.arg == "tz"]
            if (
                len(timezones) != 1
                or len(node.args) + len(node.keywords) != 1
                or not _is_timezone(timezones[0])
            ):
                findings.append((node.lineno, "datetime.now() needs an explicit UTC or ZoneInfo timezone"))
    return sorted(findings)


def main(paths: list[str]) -> int:
    """Check the caller-selected Python files.

    Args:
        paths: Source filenames; the shell gate owns the scan scope.

    Returns:
        Zero when every selected file passes, one otherwise.
    """
    failed = False
    for path in paths:
        try:
            findings = violations(Path(path).read_text(encoding="utf-8"))
        except (OSError, SyntaxError) as exc:
            print(f"{path}: cannot check datetime calls: {exc}")
            failed = True
            continue
        for line, reason in findings:
            print(f"{path}:{line}: {reason}")
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
