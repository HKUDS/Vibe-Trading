"""Shared AST purity gate for Alpha Zoo modules.

Enforces the pure-function contract described in ``CONTRIBUTING.md``
("Alpha PR Reviewer Checklist"):

* Allowed imports (whitelist): ``pandas``, ``numpy``, ``scipy[.*]``,
  ``src.factors.base``, ``__future__``, ``typing``, ``math``, ``dataclasses``.
* Forbidden names (anywhere in the module — load or attribute access):
  ``os``, ``sys``, ``subprocess``, ``socket``, ``urllib``, ``requests``,
  ``httpx``, ``aiohttp``, ``pathlib``, ``Path``, ``open``, ``eval``, ``exec``,
  ``compile``, ``__import__``, ``pickle``, dynamic reflection helpers
  (``getattr`` / ``setattr`` / ``delattr`` / ``dir``), reflection dunder
  attributes, and pandas/numpy I/O or deserialization helpers.
* Module-level statements: only ``import`` / ``from ... import`` / function
  definitions (no decorators, only constant default arguments) /
  ``ALPHA_ID = "..."`` or ``__alpha_meta__ = {...}`` / module docstring.
* ``zoo/**/__init__.py`` files are included because importing a zoo package
  executes them.

Stdlib-only so both ``agent/tests/factors/test_alpha_purity.py`` and the
runtime loader in ``agent/src/factors/registry.py`` can enforce one rule set.
"""

from __future__ import annotations

import ast
from pathlib import Path

ALLOWED_IMPORT_ROOTS: frozenset[str] = frozenset(
    {
        "pandas",
        "numpy",
        "scipy",
        "__future__",
        "typing",
        "math",
        "dataclasses",
    }
)
# ``src.factors.base`` is the only operator import accepted from this repo.
ALLOWED_REPO_IMPORT = "src.factors.base"

FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        # I/O & system surface
        "os",
        "sys",
        "subprocess",
        "socket",
        "urllib",
        "requests",
        "httpx",
        "aiohttp",
        "pathlib",
        "Path",
        "open",
        "pickle",
        # Code evaluation / import escape hatches
        "eval",
        "exec",
        "compile",
        "__import__",
        "breakpoint",
        "input",
        "help",
        "memoryview",
        # Dynamic reflection helpers (all getattr forms are forbidden,
        # including non-dunder lookups and aliases such as ``g = getattr``).
        "getattr",
        "setattr",
        "delattr",
        "dir",
        "globals",
        "locals",
        "vars",
        # Dunder ladders themselves (matched as attribute access too).
        "__class__",
        "__base__",
        "__bases__",
        "__subclasses__",
        "__mro__",
        "__globals__",
        "__builtins__",
        "__dict__",
        "__getattribute__",
        "__code__",
        "__closure__",
        "__func__",
        "__self__",
        "__loader__",
        "__spec__",
        "__reduce__",
        "__reduce_ex__",
    }
)

# pandas / numpy I/O and deserialization helpers. Attributes are checked by
# name because zoo modules may only use pandas/numpy for pure in-memory math.
FORBIDDEN_IO_ATTRS: frozenset[str] = frozenset(
    {
        # pandas readers
        "read_csv",
        "read_fwf",
        "read_table",
        "read_clipboard",
        "read_excel",
        "read_json",
        "read_html",
        "read_xml",
        "read_hdf",
        "read_feather",
        "read_parquet",
        "read_orc",
        "read_sas",
        "read_spss",
        "read_stata",
        "read_pickle",
        "read_sql",
        "read_sql_query",
        "read_sql_table",
        "read_gbq",
        # pandas writers
        "to_csv",
        "to_json",
        "to_html",
        "to_xml",
        "to_hdf",
        "to_feather",
        "to_parquet",
        "to_orc",
        "to_sas",
        "to_spss",
        "to_stata",
        "to_pickle",
        "to_sql",
        "to_clipboard",
        "to_gbq",
        # numpy I/O and deserialization helpers
        "load",
        "loads",
        "save",
        "savez",
        "savez_compressed",
        "loadtxt",
        "savetxt",
        "genfromtxt",
        "fromfile",
        "tofile",
        "memmap",
        "fromregex",
        # pickle-style helpers
        "dump",
        "dumps",
    }
)


def zoo_root_default() -> Path:
    """Return the bundled ``agent/src/factors/zoo`` directory."""
    return Path(__file__).resolve().parent / "zoo"


def is_allowed_import(module: str) -> bool:
    """Decide whether an import statement target is on the whitelist."""
    if not module:
        return False
    if module == ALLOWED_REPO_IMPORT:
        return True
    return module.split(".", 1)[0] in ALLOWED_IMPORT_ROOTS


def discover_alpha_files(zoo_root: Path | None = None) -> list[Path]:
    """Return every ``zoo/**/*.py`` candidate.

    ``__init__.py`` files are included because importing a zoo package executes
    them; other ``_``-prefixed helpers stay excluded. ``__pycache__`` trees are
    always skipped.
    """
    root = (zoo_root or zoo_root_default()).resolve()
    if not root.is_dir():
        return []
    out: list[Path] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        if path.name != "__init__.py" and path.name.startswith("_"):
            continue
        out.append(path)
    return out


def format_violations(path: Path, violations: list[str]) -> str:
    """Format violations relative to the ``agent`` directory when possible."""
    root = zoo_root_default()
    try:
        rel = path.resolve().relative_to(root.parents[2])
    except ValueError:
        rel = path
    body = "\n  - ".join(violations)
    return f"{rel}:\n  - {body}"


class PurityVisitor(ast.NodeVisitor):
    """Collect every purity violation in a zoo alpha module."""

    def __init__(self) -> None:
        self.violations: list[str] = []

    # ---- imports ---------------------------------------------------

    def visit_Import(self, node: ast.Import) -> None:  # noqa: N802
        for alias in node.names:
            if not is_allowed_import(alias.name):
                self.violations.append(
                    f"L{node.lineno}: disallowed import {alias.name!r}"
                )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:  # noqa: N802
        if node.level and node.level > 0:
            self.violations.append(
                f"L{node.lineno}: relative imports are forbidden in zoo modules"
            )
            return
        module = node.module or ""
        if not is_allowed_import(module):
            self.violations.append(f"L{node.lineno}: disallowed import-from {module!r}")

    # ---- name references ------------------------------------------

    def visit_Name(self, node: ast.Name) -> None:  # noqa: N802
        if node.id in FORBIDDEN_NAMES:
            self.violations.append(
                f"L{node.lineno}: forbidden name reference {node.id!r}"
            )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:  # noqa: N802
        # Catch ``os.path``, ``pathlib.Path``, ``__class__.__bases__`` etc.
        if node.attr in FORBIDDEN_NAMES:
            self.violations.append(
                f"L{node.lineno}: forbidden attribute access .{node.attr!r}"
            )
        elif node.attr in FORBIDDEN_IO_ATTRS:
            self.violations.append(
                f"L{node.lineno}: forbidden I/O or deserialization attribute .{node.attr!r}"
            )
        self.generic_visit(node)


def _function_signature_violations(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[str]:
    """Reject decorators and non-constant defaults evaluated at import time."""
    violations: list[str] = []
    for decorator in node.decorator_list:
        violations.append(
            f"L{decorator.lineno}: function decorators are forbidden "
            f"(evaluated at import time)"
        )
    defaults = list(node.args.defaults) + [
        default for default in node.args.kw_defaults if default is not None
    ]
    for default in defaults:
        if not isinstance(default, ast.Constant):
            violations.append(
                f"L{getattr(default, 'lineno', node.lineno)}: default argument must be a "
                f"constant literal (evaluated at import time), got {type(default).__name__}"
            )
    return violations


def check_module_body(tree: ast.Module) -> list[str]:
    """Module top-level statements must match a tight whitelist.

    Defense-in-depth: even though :func:`registry.load_alpha_meta_from_py`
    uses ``ast.literal_eval`` (which already rejects non-literal RHS), we
    enforce the RHS shape here too so violations surface in CI before
    they reach the registry:

      * ``ALPHA_ID = <Constant str>`` only.
      * ``__alpha_meta__ = <Dict literal>`` only.
      * Function definitions without decorators and with constant defaults.
    """
    allowed_assign_targets = {"ALPHA_ID", "__alpha_meta__"}
    violations: list[str] = []

    for stmt in tree.body:
        # Module docstring (first ``ast.Expr`` of a string constant).
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            continue
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            violations.extend(_function_signature_violations(stmt))
            continue
        if isinstance(stmt, ast.Assign):
            if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                target_id = stmt.targets[0].id
                if target_id == "ALPHA_ID":
                    if not (
                        isinstance(stmt.value, ast.Constant)
                        and isinstance(stmt.value.value, str)
                    ):
                        violations.append(
                            f"L{stmt.lineno}: ALPHA_ID RHS must be a string "
                            f"literal (got {type(stmt.value).__name__})"
                        )
                    continue
                if target_id == "__alpha_meta__":
                    if not isinstance(stmt.value, ast.Dict):
                        violations.append(
                            f"L{stmt.lineno}: __alpha_meta__ RHS must be a "
                            f"dict literal (got {type(stmt.value).__name__})"
                        )
                    continue
            violations.append(
                f"L{stmt.lineno}: only `ALPHA_ID = ...` / `__alpha_meta__ = ...` "
                f"assignments allowed at module level"
            )
            continue
        violations.append(
            f"L{stmt.lineno}: disallowed top-level statement {type(stmt).__name__}"
        )
    return violations


def validate_alpha_source(source: str, filename: str = "<alpha>") -> list[str]:
    """Return every purity violation in ``source`` (empty list means pure)."""
    tree = ast.parse(source, filename=filename)
    violations = check_module_body(tree)
    visitor = PurityVisitor()
    visitor.visit(tree)
    violations.extend(visitor.violations)
    return violations


def validate_alpha_file(path: Path) -> list[str]:
    """Return every purity violation in the module file at ``path``."""
    return validate_alpha_source(path.read_text(encoding="utf-8"), filename=str(path))
