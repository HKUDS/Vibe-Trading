#!/usr/bin/env python3
"""CI gate: reject unsafe PyYAML loading, resolved through the AST.

Flags ``yaml.load`` / ``yaml.load_all`` without an explicit safe ``Loader``,
and any use of ``unsafe_load``, ``full_load`` and their ``_all`` variants,
including import aliases. Files that cannot be parsed fail the gate.

Usage::

    python tools/ci_yaml_gate.py
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ALWAYS_UNSAFE = frozenset(
    {"unsafe_load", "unsafe_load_all", "full_load", "full_load_all"}
)
NEEDS_SAFE_LOADER = frozenset({"load", "load_all"})
SAFE_LOADERS = frozenset({"SafeLoader", "CSafeLoader", "BaseLoader", "CBaseLoader"})


def find_unsafe_yaml(source: str) -> list[tuple[int, str]]:
    """Return unsafe YAML loading sites in *source*.

    Args:
        source: Python source code.

    Returns:
        Sorted ``(line number, function name)`` pairs.

    Raises:
        SyntaxError: If *source* cannot be parsed.
    """
    tree = ast.parse(source)
    modules: set[str] = set()
    functions: dict[str, str] = {}
    hits: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "yaml" or (
                    alias.name.startswith("yaml.") and not alias.asname
                ):
                    modules.add(alias.asname or "yaml")
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module == "yaml"
        ):
            for alias in node.names:
                if alias.name == "*":
                    hits.append((node.lineno, "from yaml import *"))
                elif alias.name in ALWAYS_UNSAFE | NEEDS_SAFE_LOADER:
                    functions[alias.asname or alias.name] = alias.name

    def resolve(node: ast.expr) -> str | None:
        if isinstance(node, ast.Name):
            return functions.get(node.id)
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in modules
        ):
            if node.attr in ALWAYS_UNSAFE | NEEDS_SAFE_LOADER:
                return node.attr
        return None

    def is_safe_call(call: ast.Call) -> bool:
        loader = call.args[1] if len(call.args) > 1 else None
        for keyword in call.keywords:
            if keyword.arg == "Loader":
                loader = keyword.value
        name = getattr(loader, "attr", getattr(loader, "id", None))
        return name in SAFE_LOADERS

    safe_funcs = {
        id(node.func)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and resolve(node.func) in NEEDS_SAFE_LOADER
        and is_safe_call(node)
    }

    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(
            node.ctx, ast.Load
        ):
            name = resolve(node)
            if name and id(node) not in safe_funcs:
                hits.append((node.lineno, f"yaml.{name}"))
    return sorted(hits)


def main(repo_root: Path | None = None) -> int:
    """Scan tracked and untracked-but-not-ignored Python files.

    Args:
        repo_root: Repository to check; defaults to this script's repository.

    Returns:
        Zero when clean, one for findings, or two if Git fails.
    """
    root = (
        repo_root if repo_root is not None else Path(__file__).resolve().parent.parent
    )
    try:
        result = subprocess.run(
            [
                "git",
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
                "--",
                "*.py",
            ],
            cwd=root,
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        print("FAIL: cannot list Python files; YAML check did not run.")
        return 2

    failures: list[str] = []
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8", errors="surrogateescape")
        path = root / rel
        if not path.exists():  # deleted in the working tree
            continue
        try:
            hits = find_unsafe_yaml(path.read_text(encoding="utf-8-sig"))
        except (OSError, SyntaxError, ValueError) as exc:
            failures.append(
                f"  {ascii(rel)}: cannot analyse file ({type(exc).__name__})"
            )
            continue
        failures.extend(f"  {ascii(rel)}:{line}: {name}" for line, name in hits)

    if failures:
        print("FAIL: unsafe YAML loading (use yaml.safe_load):")
        print("\n".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
