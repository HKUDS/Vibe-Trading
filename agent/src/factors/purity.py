"""AST-based purity gate for Alpha Zoo modules (CI and runtime enforcement).

Enforces the Alpha-Zoo pure-function contract across ``agent/src/factors/zoo/**/*.py``
both in CI (``agent/tests/factors/test_alpha_purity.py``) and at runtime before
``Registry._load_module`` imports or executes any zoo module.

Contract summary:
    * Allowed imports (allowlist): ``pandas``, ``numpy``, ``scipy`` (excluding
      I/O, datasets, testing, misc, and private submodules), ``src.factors.base``,
      ``__future__`` (``annotations`` only), ``typing`` (bare module only), and
      ``math``. Relative imports, wildcard imports, and disallowed submodules
      (e.g., ``pandas.io``, ``numpy.ctypeslib``, ``scipy.io``) are rejected.
    * Forbidden names & attributes: system/network/filesystem modules, dynamic
      code execution and reflection (``eval``, ``exec``, ``compile``,
      ``__import__``, ``getattr``, ``setattr``, ``delattr``, ``dir``,
      ``hasattr``, ``globals``, ``locals``, ``vars``), all dunder names except
      ``__alpha_meta__``, all private/dunder attribute accesses (``._*``), and
      pandas/numpy/scipy I/O and deserialization helpers (``read_pickle``,
      ``to_pickle``, ``load``, ``save``, ``read_csv``, ``to_csv``, etc.).
    * Module-level statements: only module docstring, allowed imports,
      ``def`` / ``async def`` (with no decorators, constant-only defaults, and
      passive type annotations), ``ALPHA_ID = "<str>"``, and
      ``__alpha_meta__ = <literal dict>``.
    * Package ``__init__.py`` files under ``zoo/``: must be empty or contain
      only a single module docstring (no executable statements or imports).
"""

from __future__ import annotations

import ast
from pathlib import Path


# ---------------------------------------------------------------- constants


ZOO_ROOT = Path(__file__).resolve().parent / "zoo"

MAX_PY_BYTES = 200_000

#: Bare root modules allowed to be imported in zoo alpha files.
#: ``dataclasses`` is intentionally excluded because top-level classes and
#: decorators are forbidden and ``dataclasses`` re-exports ``sys``, ``inspect``,
#: ``types``, ``FunctionType``, and ``make_dataclass``.
ALLOWED_IMPORT_ROOTS: frozenset[str] = frozenset(
    {"pandas", "numpy", "scipy", "__future__", "typing", "math",}
)

#: Roots that only permit bare imports (no submodules like ``typing.io``).
_BARE_ONLY_IMPORT_ROOTS: frozenset[str] = frozenset(
    {"__future__", "typing", "math",}
)

#: Submodule prefixes forbidden even under allowlisted scientific roots.
_DISALLOWED_IMPORT_PREFIXES: tuple[str, ...] = (
    "pandas.core",
    "pandas.core.computation",
    "pandas.io",
    "pandas.testing",
    "pandas.compat",
    "pandas.util",
    "pandas.plotting",
    "numpy.ctypeslib",
    "numpy.testing",
    "numpy.f2py",
    "numpy.distutils",
    "numpy.compat",
    "numpy.lib.format",
    "numpy.lib.npyio",
    "numpy.lib.utils",
    "scipy.io",
    "scipy.datasets",
    "scipy.testing",
    "scipy.misc",
)

#: Exact in-repo operator module accepted in zoo alphas.
ALLOWED_REPO_IMPORT = "src.factors.base"

FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        # I/O, OS, process, network & stdlib escape hatches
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
        "shutil",
        "tempfile",
        "glob",
        "io",
        "importlib",
        "builtins",
        "ctypes",
        "ctypeslib",
        "inspect",
        "types",
        "operator",
        "attrgetter",
        "methodcaller",
        "pickle",
        "marshal",
        "shelve",
        "sqlite3",
        "webbrowser",
        "http",
        "ftplib",
        "smtplib",
        "ssl",
        "xmlrpc",
        "signal",
        "threading",
        "_thread",
        "multiprocessing",
        "concurrent",
        "asyncio",
        "gc",
        "runpy",
        "pkgutil",
        "zipimport",
        "code",
        "codeop",
        "bdb",
        "pdb",
        "linecache",
        "copyreg",
        # Code evaluation, dynamic reflection & introspection
        "eval",
        "exec",
        "compile",
        "__import__",
        "breakpoint",
        "input",
        "help",
        "memoryview",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "dir",
        "hasattr",
        "get_type_hints",
        "make_dataclass",
        "FunctionType",
        "query",
        "format",
        "format_map",
        "DataSource",
        "npyio",
        "testing",
        "compat",
        "f2py",
        "distutils",
        "plotting",
        "computation",
        "util",
        "PythonEngine",
        "Expr",
        "config_init",
        "safe_eval",
        "source",
        "lookfor",
        "add_docstring",
        "add_newdoc",
        "add_newdoc_ufunc",
        "LowLevelCallable",
        "show_versions",
        "show_config",
        "show_runtime",
        # Frame, generator, coroutine, async-generator, traceback & code introspection
        "gi_frame",
        "gi_code",
        "gi_yieldfrom",
        "cr_frame",
        "cr_code",
        "cr_await",
        "cr_origin",
        "ag_frame",
        "ag_code",
        "ag_await",
        "tb_frame",
        "tb_next",
        "f_builtins",
        "f_globals",
        "f_locals",
        "f_back",
        "f_code",
        "f_trace",
        "co_code",
        "co_consts",
        "co_names",
        "co_varnames",
        "co_freevars",
        "co_cellvars",
        "func_globals",
        "func_code",
        "func_builtins",
        "func_closure",
        "im_func",
        "im_self",
        "im_class",
        # Dunder ladders (also rejected generically by prefix checks)
        "__class__",
        "__base__",
        "__bases__",
        "__subclasses__",
        "__mro__",
        "__globals__",
        "__builtins__",
        "__dict__",
        "__code__",
        "__closure__",
        "__loader__",
        "__spec__",
        "__getattribute__",
        "__reduce__",
        "__reduce_ex__",
        "__init_subclass__",
        # Pandas I/O & deserialization helpers
        "read_pickle",
        "read_csv",
        "read_table",
        "read_fwf",
        "read_parquet",
        "read_json",
        "read_hdf",
        "read_feather",
        "read_orc",
        "read_sql",
        "read_sql_query",
        "read_sql_table",
        "read_excel",
        "read_html",
        "read_xml",
        "read_stata",
        "read_sas",
        "read_spss",
        "read_gbq",
        "read_clipboard",
        "read_iceberg",
        "to_pickle",
        "to_csv",
        "to_parquet",
        "to_json",
        "to_hdf",
        "to_feather",
        "to_orc",
        "to_sql",
        "to_excel",
        "to_html",
        "to_xml",
        "to_stata",
        "to_gbq",
        "to_clipboard",
        "to_iceberg",
        "to_markdown",
        "to_latex",
        "to_string",
        "HDFStore",
        "ExcelFile",
        "ExcelWriter",
        # NumPy I/O, binary serialization & ctypes
        "load",
        "save",
        "savez",
        "savez_compressed",
        "fromfile",
        "fromregex",
        "tofile",
        "loadtxt",
        "savetxt",
        "genfromtxt",
        "recfromtxt",
        "recfromcsv",
        "memmap",
        "open_memmap",
        "read_array",
        "write_array",
        "dump",
        "dumps",
        "loads",
        "load_library",
        # SciPy I/O & remote dataset loaders
        "loadmat",
        "savemat",
        "whosmat",
        "mmread",
        "mmwrite",
        "mminfo",
        "hb_read",
        "hb_write",
        "load_npz",
        "save_npz",
        "arff",
        "wavfile",
        "netcdf_file",
        "FortranFile",
        "readsav",
        "datasets",
    }
)


# ---------------------------------------------------------------- helpers


def _is_disallowed_prefix(module: str) -> bool:
    """Return ``True`` if ``module`` matches any disallowed import prefix."""
    return any(
        module == prefix or module.startswith(prefix + ".")
        for prefix in _DISALLOWED_IMPORT_PREFIXES
    )


def _has_forbidden_segment(parts: list[str]) -> bool:
    """Return ``True`` if any submodule segment is private or forbidden."""
    return any(part.startswith("_") or part in FORBIDDEN_NAMES for part in parts)


def _is_forbidden_alias_name(asname: str | None) -> bool:
    """Return ``True`` if an import alias targets a forbidden or dunder name."""
    return bool(asname and (asname in FORBIDDEN_NAMES or asname.startswith("__")))


def _is_docstring_stmt(stmt: ast.stmt) -> bool:
    """Return ``True`` if ``stmt`` is a bare string literal expression."""
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


def discover_zoo_files(zoo_root: Path = ZOO_ROOT) -> list[Path]:
    """Return every ``.py`` file under ``zoo_root``, including ``__init__.py``.

    Skips only ``__pycache__`` directories so neither package initializers nor
    private helper files can evade AST purity scanning.

    Args:
        zoo_root: Directory containing alpha zoo packages.

    Returns:
        Sorted list of discovered Python source paths.
    """
    if not zoo_root.is_dir():
        return []
    return [
        path
        for path in sorted(zoo_root.rglob("*.py"))
        if "__pycache__" not in path.parts
    ]


def is_allowed_import(module: str) -> bool:
    """Decide whether an import target is allowed in a zoo alpha module.

    Args:
        module: Dotted module path from an ``import`` or ``from ... import``.

    Returns:
        ``True`` if the module is on the allowlist and not a blocked submodule.
    """
    if not module:
        return False
    if module == ALLOWED_REPO_IMPORT:
        return True
    parts = module.split(".")
    head = parts[0]
    if head not in ALLOWED_IMPORT_ROOTS:
        return False
    if len(parts) > 1 and head in _BARE_ONLY_IMPORT_ROOTS:
        return False
    # Reject private submodules such as ``numpy._builtins`` or ``pandas._libs``,
    # forbidden submodule segments, and disallowed scientific prefixes.
    return not _has_forbidden_segment(parts[1:]) and not _is_disallowed_prefix(module)


def _is_signed_number_constant(node: ast.expr) -> bool:
    """Return ``True`` for ``+num`` / ``-num`` numeric literals (excluding bool)."""
    return (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float, complex))
        and not isinstance(node.operand.value, bool)
    )


def _is_safe_default(node: ast.expr) -> bool:
    """Return ``True`` only for side-effect-free constant default arguments."""
    if isinstance(node, ast.Constant) or _is_signed_number_constant(node):
        return True
    if isinstance(node, ast.Tuple):
        return all(_is_safe_default(elt) for elt in node.elts)
    return False


def _annotation_children(node: ast.expr) -> tuple[ast.expr, ...] | None:
    """Return child expressions of a passive composite annotation, or ``None``."""
    if isinstance(node, ast.Attribute):
        return (node.value,)
    if isinstance(node, ast.Subscript):
        return (node.value, node.slice)
    if isinstance(node, (ast.Tuple, ast.List)):
        return tuple(node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return (node.left, node.right)
    return None


def _is_safe_annotation(node: ast.expr) -> bool:
    """Return ``True`` only for passive type annotation expressions."""
    if isinstance(node, (ast.Name, ast.Constant)):
        return True
    children = _annotation_children(node)
    return children is not None and all(_is_safe_annotation(c) for c in children)


# ---------------------------------------------------------------- visitor


class PurityVisitor(ast.NodeVisitor):
    """Collect every AST purity violation inside an alpha module."""

    def __init__(self) -> None:
        self.violations: list[str] = []

    # ---- imports ---------------------------------------------------

    def visit_Import(self, node: ast.Import) -> None:  # noqa: N802
        for alias in node.names:
            if alias.name == "__future__" or not is_allowed_import(alias.name):
                self.violations.append(
                    f"L{node.lineno}: disallowed import {alias.name!r}"
                )
            if _is_forbidden_alias_name(alias.asname):
                self.violations.append(
                    f"L{node.lineno}: forbidden import alias {alias.asname!r}"
                )

    def _check_import_from_alias(
        self, lineno: int, module: str, alias: ast.alias
    ) -> None:
        if alias.name == "*":
            self.violations.append(
                f"L{lineno}: wildcard import from {module!r} is forbidden"
            )
            return
        if module == "__future__" and alias.name != "annotations":
            self.violations.append(
                f"L{lineno}: only 'annotations' may be imported from __future__"
            )
            return
        if _is_disallowed_prefix(f"{module}.{alias.name}"):
            self.violations.append(
                f"L{lineno}: disallowed import-from symbol {alias.name!r} from {module!r}"
            )
            return
        if alias.name in FORBIDDEN_NAMES or alias.name.startswith("_"):
            self.violations.append(
                f"L{lineno}: forbidden imported symbol {alias.name!r} from {module!r}"
            )
        if _is_forbidden_alias_name(alias.asname):
            self.violations.append(
                f"L{lineno}: forbidden import alias {alias.asname!r}"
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
            return
        for alias in node.names:
            self._check_import_from_alias(node.lineno, module, alias)

    # ---- definitions (import-time evaluation vectors) --------------

    def _check_function_defaults(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        for default in node.args.defaults:
            if not _is_safe_default(default):
                self.violations.append(
                    f"L{default.lineno}: non-constant default argument "
                    f"({type(default).__name__}) on function {node.name!r}"
                )
        for default in node.args.kw_defaults:
            if default is not None and not _is_safe_default(default):
                self.violations.append(
                    f"L{default.lineno}: non-constant keyword-only default argument "
                    f"({type(default).__name__}) on function {node.name!r}"
                )

    def _check_function_annotations(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        all_args = [
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
            *(a for a in (node.args.vararg, node.args.kwarg) if a is not None),
        ]
        for arg in all_args:
            if arg.annotation is not None and not _is_safe_annotation(arg.annotation):
                self.violations.append(
                    f"L{arg.annotation.lineno}: executable annotation "
                    f"({type(arg.annotation).__name__}) on parameter {arg.arg!r}"
                )
        if node.returns is not None and not _is_safe_annotation(node.returns):
            self.violations.append(
                f"L{node.returns.lineno}: executable return annotation "
                f"({type(node.returns).__name__}) on function {node.name!r}"
            )

    def _check_function_header(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        if node.decorator_list:
            self.violations.append(
                f"L{node.lineno}: decorators are forbidden on function {node.name!r}"
            )
        self._check_function_defaults(node)
        self._check_function_annotations(node)
        self._check_type_params(node)

    def _check_type_params(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    ) -> None:
        for tp in getattr(node, "type_params", ()):
            bound = getattr(tp, "bound", None)
            if bound is not None and not _is_safe_annotation(bound):
                self.violations.append(
                    f"L{bound.lineno}: executable type parameter bound "
                    f"({type(bound).__name__}) on {node.name!r}"
                )
            default_val = getattr(tp, "default_value", None)
            if default_val is not None and not _is_safe_annotation(default_val):
                self.violations.append(
                    f"L{default_val.lineno}: executable type parameter default "
                    f"({type(default_val).__name__}) on {node.name!r}"
                )

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self._check_function_header(node)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:  # noqa: N802
        self._check_function_header(node)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        if node.decorator_list:
            self.violations.append(
                f"L{node.lineno}: decorators are forbidden on class {node.name!r}"
            )
        if node.keywords:
            self.violations.append(
                f"L{node.lineno}: class keywords (e.g. metaclass) are forbidden on class {node.name!r}"
            )
        self._check_type_params(node)
        self.generic_visit(node)

    # ---- name & attribute references -------------------------------

    def visit_Name(self, node: ast.Name) -> None:  # noqa: N802
        if node.id in FORBIDDEN_NAMES:
            self.violations.append(
                f"L{node.lineno}: forbidden name reference {node.id!r}"
            )
        elif node.id.startswith("__") and node.id != "__alpha_meta__":
            self.violations.append(
                f"L{node.lineno}: forbidden dunder name reference {node.id!r}"
            )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:  # noqa: N802
        if node.attr in FORBIDDEN_NAMES:
            self.violations.append(
                f"L{node.lineno}: forbidden attribute access .{node.attr!r}"
            )
        elif node.attr.startswith("_"):
            self.violations.append(
                f"L{node.lineno}: forbidden private/dunder attribute access .{node.attr!r}"
            )
        self.generic_visit(node)

    def visit_MatchClass(self, node: ast.MatchClass) -> None:  # noqa: N802
        # Structural pattern matching ``case Cls(attr=x):`` performs implicit
        # ``getattr(subject, attr)`` without emitting an ``ast.Attribute`` node.
        if node.kwd_attrs:
            self.violations.append(
                f"L{node.lineno}: MatchClass keyword attribute extraction "
                f"{node.kwd_attrs!r} is forbidden"
            )
        self.generic_visit(node)


# ---------------------------------------------------------------- module-level checks


def _check_alpha_meta_value(lineno: int, value: ast.expr) -> list[str]:
    """Validate that ``__alpha_meta__`` RHS is a literal dict."""
    if not isinstance(value, ast.Dict):
        return [
            f"L{lineno}: __alpha_meta__ RHS must be a "
            f"dict literal (got {type(value).__name__})"
        ]
    try:
        ast.literal_eval(value)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError) as exc:
        return [f"L{lineno}: __alpha_meta__ must contain only literal values ({exc})"]
    return []


def _check_top_level_assign(stmt: ast.Assign) -> list[str]:
    """Validate top-level ``ALPHA_ID = <str>`` and ``__alpha_meta__ = <dict>``."""
    if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        target_id = stmt.targets[0].id
        if target_id == "ALPHA_ID":
            if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                return []
            return [
                f"L{stmt.lineno}: ALPHA_ID RHS must be a string "
                f"literal (got {type(stmt.value).__name__})"
            ]
        if target_id == "__alpha_meta__":
            return _check_alpha_meta_value(stmt.lineno, stmt.value)
    return [
        f"L{stmt.lineno}: only `ALPHA_ID = ...` / `__alpha_meta__ = ...` "
        f"assignments allowed at module level"
    ]


def check_module_body(tree: ast.Module) -> list[str]:
    """Validate top-level statements of an alpha module.

    Only module docstrings, imports, function definitions, ``ALPHA_ID = <str>``,
    and ``__alpha_meta__ = <literal dict>`` are permitted at module scope.

    Args:
        tree: Parsed AST of the alpha module.

    Returns:
        List of human-readable violation descriptions (empty if valid).
    """
    violations: list[str] = []
    allowed_stmts = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef)
    for stmt in tree.body:
        if _is_docstring_stmt(stmt) or isinstance(stmt, allowed_stmts):
            continue
        if isinstance(stmt, ast.Assign):
            violations.extend(_check_top_level_assign(stmt))
            continue
        violations.append(
            f"L{stmt.lineno}: disallowed top-level statement {type(stmt).__name__}"
        )
    return violations


def check_init_source(source: str, filename: str = "<__init__.py>") -> list[str]:
    """Validate that a zoo package ``__init__.py`` is empty or docstring-only.

    Because ``importlib.import_module`` executes every ancestor ``__init__.py``
    before the alpha module itself, package initializers under ``zoo/`` must
    never execute code or import modules.

    Args:
        source: Python source text of the ``__init__.py`` file.
        filename: Display filename for syntax diagnostics.

    Returns:
        List of violation strings (empty if valid).
    """
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return [f"L{exc.lineno or 1}: syntax error in __init__.py: {exc.msg}"]

    violations: list[str] = []
    for idx, stmt in enumerate(tree.body):
        if idx == 0 and _is_docstring_stmt(stmt):
            continue
        violations.append(
            f"L{stmt.lineno}: zoo __init__.py must be empty or docstring-only "
            f"(disallowed {type(stmt).__name__})"
        )
    return violations


def check_alpha_source(source: str, filename: str = "<alpha.py>") -> list[str]:
    """Run the complete AST purity check over a zoo alpha module's source.

    Args:
        source: Python source text of the alpha module.
        filename: Display filename for syntax diagnostics.

    Returns:
        List of violation strings (empty if pure).
    """
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return [f"L{exc.lineno or 1}: syntax error: {exc.msg}"]

    violations = check_module_body(tree)
    visitor = PurityVisitor()
    visitor.visit(tree)
    violations.extend(visitor.violations)
    return violations


def check_zoo_file(
    path: Path, *, max_bytes: int = MAX_PY_BYTES, is_init: bool | None = None
) -> list[str]:
    """Read and purity-check a single Python file under a zoo directory.

    Dispatches ``__init__.py`` files to :func:`check_init_source` and all other
    ``.py`` files to :func:`check_alpha_source`, unless ``is_init`` is explicitly
    specified (e.g., when ``path`` has already been symlink-resolved).

    Args:
        path: Path to the Python file.
        max_bytes: Maximum allowed file size in bytes.
        is_init: Explicit override for init-file dispatch. When ``None``,
            dispatches based on ``path.name == "__init__.py"``.

    Returns:
        List of violation strings (empty if pure).
    """
    try:
        size = path.stat().st_size
    except OSError as exc:
        return [f"cannot stat {path.name}: {exc}"]
    if size > max_bytes:
        return [f"{path.name}: {size}B exceeds {max_bytes}B cap"]
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [f"cannot read {path.name}: {exc}"]
    treat_as_init = (path.name == "__init__.py") if is_init is None else is_init
    if treat_as_init:
        return check_init_source(source, filename=str(path))
    return check_alpha_source(source, filename=str(path))


# ---------------------------------------------------------------- runtime boundary


def _ancestor_init_paths(zoo_root: Path, leaf_dir: Path) -> list[Path]:
    """Return ``__init__.py`` paths from ``zoo_root`` child down to ``leaf_dir``."""
    ancestors: list[Path] = []
    cur = leaf_dir
    while cur != zoo_root and zoo_root in cur.parents:
        ancestors.append(cur)
        cur = cur.parent
    return [directory / "__init__.py" for directory in reversed(ancestors)]


def _collect_init_candidates(
    zoo_root: Path, py_file: Path, resolved_py: Path, zoo_id: str
) -> list[Path]:
    """Collect deduplicated existing ``__init__.py`` files along logical and resolved paths."""
    raw_candidates = [
        zoo_root / "__init__.py",
        *_ancestor_init_paths(zoo_root, py_file.parent),
        zoo_root / zoo_id / "__init__.py",
        *_ancestor_init_paths(zoo_root, resolved_py.parent),
    ]
    out: list[Path] = []
    seen: set[Path] = set()
    for path in raw_candidates:
        if path.exists() and path not in seen:
            seen.add(path)
            out.append(path)
    return out


def _resolve_confined(path: Path, resolved_root: Path, label: str) -> Path:
    """Resolve ``path`` and verify it stays inside ``resolved_root``."""
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(
            f"purity check failed: cannot resolve {label}: {exc}"
        ) from exc
    if not resolved.is_relative_to(resolved_root):
        raise ValueError(f"purity check failed: {label} escapes zoo root")
    return resolved


def verify_alpha_files(
    zoo_root: Path,
    py_file: Path,
    zoo_id: str,
    *,
    max_bytes: int = MAX_PY_BYTES,
) -> Path:
    """Enforce path confinement, package-shadow, and AST purity checks before import.

    Checks ``zoo_root`` confinement, rejects sibling package directories that
    could shadow ``py_file`` during ``importlib.import_module``, and validates
    both ancestor ``__init__.py`` files and ``py_file`` via :func:`check_zoo_file`.

    Args:
        zoo_root: Resolved root directory of the alpha zoo.
        py_file: Recorded ``.py`` path for the alpha module.
        zoo_id: Logical zoo package name.
        max_bytes: Maximum allowed source size in bytes.

    Returns:
        Resolved path to the verified alpha source file.

    Raises:
        ValueError: With a human-readable ``purity check failed...`` diagnostic
            if any confinement, shadow, or AST purity check fails.
    """
    resolved_root = zoo_root.resolve()
    resolved_py = _resolve_confined(py_file, resolved_root, "source path")
    if py_file.with_suffix("").is_dir():
        raise ValueError(
            f"purity check failed: package directory shadows {py_file.name}"
        )

    for init_path in _collect_init_candidates(resolved_root, py_file, resolved_py, zoo_id):
        resolved_init = _resolve_confined(init_path, resolved_root, "__init__.py")
        violations = check_zoo_file(resolved_init, max_bytes=max_bytes, is_init=True)
        if violations:
            rel = resolved_init.relative_to(resolved_root).as_posix()
            raise ValueError(
                f"purity check failed for {rel}: {'; '.join(violations)}"
            )

    violations = check_zoo_file(resolved_py, max_bytes=max_bytes, is_init=False)
    if violations:
        rel = resolved_py.relative_to(resolved_root).as_posix()
        raise ValueError(f"purity check failed for {rel}: {'; '.join(violations)}")
    return resolved_py
