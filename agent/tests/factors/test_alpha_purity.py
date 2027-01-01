"""AST-based purity gate over ``agent/src/factors/zoo/**/*.py``.

Enforces the Alpha-Zoo pure-function contract (see
``CONTRIBUTING.md`` "Alpha PR Reviewer Checklist"):

* Allowed imports (whitelist): ``pandas``, ``numpy``, ``scipy[.*]``,
  ``src.factors.base``, ``__future__``, ``typing``, ``math``, ``dataclasses``.
* Forbidden names (anywhere in the module — load or attribute access):
  ``os``, ``sys``, ``subprocess``, ``socket``, ``urllib``, ``requests``,
  ``httpx``, ``aiohttp``, ``pathlib``, ``Path``, ``open``, ``eval``, ``exec``,
  ``compile``, ``__import__``, ``pickle``, the dynamic reflection helpers
  ``getattr`` / ``setattr`` / ``delattr`` / ``dir``, reflection dunder
  attributes, and pandas/numpy I/O or deserialization helpers
  (``read_*`` / ``to_*`` / ``load`` / ``save`` ...).
* Module-level statements: only ``import`` / ``from ... import`` / function
  definitions (no decorators, only constant default arguments) /
  ``ALPHA_ID = "..."`` or ``__alpha_meta__ = {...}`` / module docstring.
* ``zoo/**/__init__.py`` files are included because importing a zoo package
  executes them.

The rule set lives in ``src.factors.purity`` so the registry enforces the same
pure check at runtime before importing an alpha module. Each ``.py`` file
becomes its own parametrized case so violations are isolated and reported
one-by-one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.factors.purity import (
    FORBIDDEN_IO_ATTRS,
    FORBIDDEN_NAMES,
    discover_alpha_files,
    format_violations,
    validate_alpha_file,
    validate_alpha_source,
)

ZOO_ROOT = Path(__file__).resolve().parents[2] / "src" / "factors" / "zoo"


def _violations(source: str) -> list[str]:
    return validate_alpha_source(source, filename="synthetic_alpha.py")


# ---------------------------------------------------------------- zoo modules


_ALPHA_FILES = discover_alpha_files()


@pytest.mark.skipif(not _ALPHA_FILES, reason="no zoo modules registered yet")
@pytest.mark.parametrize(
    "alpha_path", _ALPHA_FILES, ids=lambda p: p.relative_to(ZOO_ROOT).as_posix()
)
def test_alpha_module_is_pure(alpha_path: Path) -> None:
    """Each zoo alpha (and zoo package ``__init__.py``) must satisfy the AST purity contract."""
    violations = validate_alpha_file(alpha_path)
    assert not violations, format_violations(alpha_path, violations)


# ---------------------------------------------------------------- regression: reflection


@pytest.mark.parametrize(
    "snippet",
    [
        "import dataclasses\n\ndef compute(panel):\n    return getattr(dataclasses, 'sys')\n",
        "import dataclasses\n\ndef compute(panel):\n    g = getattr\n    return g(dataclasses, 'sys')\n",
        "def compute(panel):\n    setattr(panel, 'x', 1)\n    return panel\n",
        "def compute(panel):\n    delattr(panel, 'x')\n    return panel\n",
        "def compute(panel):\n    return dir(panel)\n",
    ],
)
def test_reflection_helpers_are_forbidden(snippet: str) -> None:
    violations = _violations(snippet)
    assert violations
    assert any("forbidden name reference" in v for v in violations)


def test_reflection_helpers_are_registered() -> None:
    for name in ("getattr", "setattr", "delattr", "dir"):
        assert name in FORBIDDEN_NAMES


def test_reflection_dunder_attributes_are_forbidden() -> None:
    source = (
        "import dataclasses\n\ndef compute(panel):\n    return dataclasses.__dict__\n"
    )
    assert any("forbidden attribute access" in v for v in _violations(source))


# ---------------------------------------------------------------- regression: __init__.py


def test_discover_includes_init_modules_and_checks_them(tmp_path: Path) -> None:
    zoo_root = tmp_path / "zoo"
    pkg = zoo_root / "fakezoo"
    pkg.mkdir(parents=True)
    init = pkg / "__init__.py"
    init.write_text("import os\n", encoding="utf-8")

    files = discover_alpha_files(zoo_root)
    assert init in files
    violations = validate_alpha_file(init)
    assert any("disallowed import 'os'" in v for v in violations)

    init.write_text('"""Package docstring only."""\n', encoding="utf-8")
    assert validate_alpha_file(init) == []


def test_real_zoo_package_inits_are_covered() -> None:
    assert any(path.name == "__init__.py" for path in _ALPHA_FILES)


# ---------------------------------------------------------------- regression: import-time evaluation


def test_function_decorators_are_rejected() -> None:
    source = (
        "from typing import no_type_check\n\n"
        "@no_type_check\n"
        "def compute(panel):\n"
        "    return panel['close']\n"
    )
    assert any("decorator" in v for v in _violations(source))


def test_non_constant_default_arguments_are_rejected() -> None:
    source = "def compute(panel, window=len([1])):\n    return panel['close']\n"
    assert any("default argument" in v for v in _violations(source))

    keyword_only = (
        "def compute(panel, *, window=len([1])):\n    return panel['close']\n"
    )
    assert any("default argument" in v for v in _violations(keyword_only))


def test_constant_default_arguments_are_allowed() -> None:
    source = "def compute(panel, window=5):\n    return panel['close']\n"
    assert _violations(source) == []


# ---------------------------------------------------------------- regression: pandas/numpy I/O


@pytest.mark.parametrize(
    "snippet",
    [
        "import pandas as pd\n\ndef compute(panel):\n    return pd.read_pickle('x')\n",
        "import pandas as pd\n\ndef compute(panel):\n    return pd.read_csv('x')\n",
        "import pandas as pd\n\ndef compute(panel):\n    return panel['close'].to_csv()\n",
        "import pandas as pd\n\ndef compute(panel):\n    return pd.DataFrame.to_pickle(panel)\n",
        "import numpy as np\n\ndef compute(panel):\n    return np.load('x', allow_pickle=True)\n",
        "import numpy as np\n\ndef compute(panel):\n    np.save('x', panel)\n    return panel\n",
        "import numpy as np\n\ndef compute(panel):\n    return np.loadtxt('x')\n",
    ],
)
def test_io_and_deserialization_attributes_are_rejected(snippet: str) -> None:
    violations = _violations(snippet)
    assert violations
    assert any("forbidden I/O or deserialization attribute" in v for v in violations)


def test_io_attribute_names_are_registered() -> None:
    for name in ("read_pickle", "to_pickle", "read_csv", "to_csv", "load", "save"):
        assert name in FORBIDDEN_IO_ATTRS


def test_allowed_numpy_conversion_remains_clean() -> None:
    source = (
        "import numpy as np\n"
        "import pandas as pd\n\n"
        "def compute(panel):\n"
        "    close = panel['close']\n"
        "    return pd.DataFrame(np.asarray(close.to_numpy(), dtype=float), index=close.index, columns=close.columns)\n"
    )
    assert _violations(source) == []
