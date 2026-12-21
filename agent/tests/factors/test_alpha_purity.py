"""AST-based purity gate over ``agent/src/factors/zoo/**/*.py``.

Uses the shared production purity checker in :mod:`src.factors.purity` so CI
and runtime loading in :mod:`src.factors.registry` enforce the exact same
contract over every zoo module and package ``__init__.py``.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from src.factors.purity import (
    ALLOWED_IMPORT_ROOTS as _ALLOWED_IMPORT_ROOTS,
    ALLOWED_REPO_IMPORT as _ALLOWED_REPO_IMPORT,
    FORBIDDEN_NAMES as _FORBIDDEN_NAMES,
    PurityVisitor as _PurityVisitor,
    ZOO_ROOT,
    check_alpha_source,
    check_init_source,
    check_module_body as _check_module_body,
    check_zoo_file,
    discover_zoo_files as _discover_alpha_files,
    is_allowed_import as _is_allowed_import,
)

__all__ = [
    "ZOO_ROOT",
    "_ALLOWED_IMPORT_ROOTS",
    "_ALLOWED_REPO_IMPORT",
    "_FORBIDDEN_NAMES",
    "_PurityVisitor",
    "_check_module_body",
    "_discover_alpha_files",
    "_format_violations",
    "_is_allowed_import",
]


def _format_violations(path: Path, violations: list[str]) -> str:
    rel = path.relative_to(ZOO_ROOT.parent.parent.parent)
    body = "\n  - ".join(violations)
    return f"{rel}:\n  - {body}"


# ---------------------------------------------------------------- zoo-wide gate


_ALPHA_FILES = _discover_alpha_files()


@pytest.mark.skipif(not _ALPHA_FILES, reason="no zoo modules registered yet")
@pytest.mark.parametrize(
    "alpha_path", _ALPHA_FILES, ids=lambda p: p.relative_to(ZOO_ROOT).as_posix()
)
def test_alpha_module_is_pure(alpha_path: Path) -> None:
    """Every zoo ``.py`` file (including ``__init__.py``) must satisfy the AST purity gate."""
    violations = check_zoo_file(alpha_path)
    assert not violations, _format_violations(alpha_path, violations)


def test_discover_includes_zoo_init_files() -> None:
    """Discovery must cover ``zoo/__init__.py`` and every ``zoo/<zoo>/__init__.py``."""
    rels = {p.relative_to(ZOO_ROOT).as_posix() for p in _discover_alpha_files()}
    assert "__init__.py" in rels
    assert "alpha101/__init__.py" in rels
    assert "fundamental/__init__.py" in rels


# ---------------------------------------------------------------- positive regression tests


def test_valid_pure_alpha_with_constant_defaults_and_annotations_passes() -> None:
    """Legitimate pure alpha with constant defaults and passive annotations passes."""
    src = textwrap.dedent(
        """\
        \"\"\"Sample pure alpha.\"\"\"

        from __future__ import annotations

        import math
        from typing import Any

        import numpy as np
        import pandas as pd
        from scipy import stats

        from src.factors.base import rank, ts_mean

        ALPHA_ID = "sample_001"
        __alpha_meta__ = {
            "id": "sample_001",
            "theme": ["momentum"],
            "formula_latex": "close",
            "columns_required": ["close"],
            "universe": ["equity_us"],
            "frequency": ["1d"],
            "decay_horizon": 5,
            "min_warmup_bars": 5,
        }


        def _helper(
            df: pd.DataFrame,
            window: int = 5,
            offset: int = -1,
            scale: float = 1.0,
            flag: bool = False,
            tag: str | None = None,
            pair: tuple[int, int] = (1, 2),
        ) -> pd.DataFrame:
            arr = df.to_numpy(dtype=float)
            _ = (offset, scale, flag, tag, pair, math.sqrt(2.0), stats.zscore)
            return pd.DataFrame(np.nan_to_num(arr), index=df.index, columns=df.columns)


        def compute(panel: dict[str, pd.DataFrame], *, periods: int = 5) -> pd.DataFrame:
            c = _helper(panel["close"], periods)
            return rank(ts_mean(c, periods))
        """
    )
    assert check_alpha_source(src) == []


def test_valid_init_files_pass() -> None:
    """Empty and docstring-only ``__init__.py`` files satisfy the init gate."""
    assert check_init_source("") == []
    assert check_init_source("# comment only\n") == []
    assert check_init_source('"""Fundamental alpha zoo."""\n') == []


# ---------------------------------------------------------------- gap 1: reflection & dataclasses


@pytest.mark.parametrize(
    "snippet",
    [
        "import dataclasses\ndef compute(panel): return panel['close']\n",
        "from dataclasses import field\ndef compute(panel): return panel['close']\n",
        "import typing\ndef compute(panel):\n    return getattr(typing, 'sys')\n",
        "import typing\ndef compute(panel):\n    g = getattr\n    return g(typing, 'sys')\n",
        "import typing\ndef compute(panel):\n    args = (typing, 'sys')\n    return getattr(*args)\n",
        "def compute(panel):\n    setattr(panel, 'x', 1)\n",
        "def compute(panel):\n    delattr(panel, 'x')\n",
        "def compute(panel):\n    return dir(panel)\n",
        "def compute(panel):\n    return hasattr(panel, 'x')\n",
        "from typing import sys as s\ndef compute(panel): return s\n",
        "from typing import operator as op\ndef compute(panel): return op\n",
        "from typing import *\ndef compute(panel): return panel['close']\n",
        "from typing import get_type_hints\ndef compute(panel): return get_type_hints\n",
        "import typing.io\ndef compute(panel): return panel['close']\n",
        "import numpy as np\ndef compute(panel): return np._builtins\n",
        "def compute(panel): return ().__class__\n",
        "def compute(panel): return __builtins__\n",
        "import pandas.io.pickle\ndef compute(panel): return panel['close']\n",
        "import pandas.core.computation.eval as pdeval\ndef compute(panel): return pdeval.eval('1+1')\n",
        "from pandas.core.computation.expr import Expr\ndef compute(panel): return Expr('1+1')\n",
        "from pandas.core.computation.engines import PythonEngine\ndef compute(panel): return PythonEngine\n",
        "import pandas as pd\ndef compute(panel): return pd.util\n",
        "import pandas as pd\ndef compute(panel): return pd.core.computation\n",
        "import numpy.ctypeslib\ndef compute(panel): return panel['close']\n",
        "from numpy.lib.format import open_memmap\ndef compute(panel): return open_memmap('x.npy', mode='w+')\n",
        "from numpy.lib.format import read_array\ndef compute(panel): return read_array(None, allow_pickle=True)\n",
        "from numpy.lib.format import write_array\ndef compute(panel): return write_array(None, panel['close'])\n",
        "import scipy.io\ndef compute(panel): return panel['close']\n",
        "import scipy.datasets\ndef compute(panel): return panel['close']\n",
        "from scipy.sparse import load_npz\ndef compute(panel): return load_npz('x.npz')\n",
        "from scipy.sparse import save_npz\ndef compute(panel): return save_npz('x.npz', None)\n",
        "from pandas import read_pickle as rp\ndef compute(panel): return rp('x')\n",
        "from numpy import load as np_load\ndef compute(panel): return np_load('x')\n",
        "import __future__\ndef compute(panel): return panel['close']\n",
        "from __future__ import division\ndef compute(panel): return panel['close']\n",
        "from . import helper\ndef compute(panel): return panel['close']\n",
        "import pandas as __builtins__\ndef compute(panel): return panel['close']\n",
        "from pandas import DataFrame as __builtins__\ndef compute(panel): return panel['close']\n",
        "import typing\ndef compute(panel):\n    match typing:\n        case object(sys=s):\n            return s\n",
        "import typing\ndef compute(panel):\n    return '{0.sys}'.format(typing)\n",
        "import typing\ndef compute(panel):\n    return '{x.sys}'.format_map({'x': typing})\n",
        # Frame / generator / coroutine / traceback introspection escapes (no dunders)
        "def compute(panel):\n    def gen():\n        yield 1\n    g = gen()\n    next(g)\n    return g.gi_frame.f_builtins\n",
        "def compute(panel):\n    async def coro():\n        return 1\n    c = coro()\n    return c.cr_frame.f_globals\n",
        "def compute(panel):\n    async def agen():\n        yield 1\n    ag = agen()\n    return ag.ag_frame.f_locals\n",
        "def compute(panel):\n    return panel.tb_frame.f_back\n",
        "def compute(panel):\n    def gen():\n        yield 1\n    return gen().gi_code\n",
        "def compute(panel):\n    return compute.func_globals\n",
        # `from <root> import <disallowed_submodule>` prefix bypasses
        "from pandas import core\ndef compute(panel): return core\n",
        "from numpy.lib import utils\ndef compute(panel): return utils\n",
        "from scipy import misc\ndef compute(panel): return misc\n",
        # Low-level C capsule / environment probe helpers
        "from scipy import LowLevelCallable\ndef compute(panel): return LowLevelCallable\n",
        "import pandas as pd\ndef compute(panel): return pd.show_versions()\n",
        "import numpy as np\ndef compute(panel): return np.show_config()\n",
        "import numpy as np\ndef compute(panel): return np.show_runtime()\n",
    ],
)
def test_reflection_and_import_bypasses_rejected(snippet: str) -> None:
    """Dynamic reflection, aliasing, *args, dataclasses, and submodule escapes fail."""
    violations = check_alpha_source(snippet)
    assert violations, f"Expected purity violation for:\n{snippet}"


# ---------------------------------------------------------------- gap 2: __init__.py


@pytest.mark.parametrize(
    "init_source",
    [
        "import os\n",
        "import pandas as pd\n",
        '"""Docstring."""\nimport pandas as pd\n',
        "x = 1\n",
        "def compute(panel):\n    return panel['close']\n",
        '"""First."""\n"""Second."""\n',
    ],
)
def test_non_empty_init_file_rejected(init_source: str) -> None:
    """Any ``__init__.py`` containing statements beyond a single docstring fails."""
    violations = check_init_source(init_source)
    assert violations, f"Expected __init__.py violation for:\n{init_source}"


# ---------------------------------------------------------------- gap 3: import-time evaluation


@pytest.mark.parametrize(
    "snippet",
    [
        # FunctionDef decorator
        "import pandas as pd\n@pd.DataFrame\ndef compute(panel):\n    return panel['close']\n",
        # AsyncFunctionDef decorator
        "import pandas as pd\n@pd.DataFrame\nasync def compute(panel):\n    return panel['close']\n",
        # Nested FunctionDef decorator
        "import pandas as pd\ndef compute(panel):\n    @pd.DataFrame\n    def inner():\n        return 1\n    return panel['close']\n",
        # Nested ClassDef decorator
        "import pandas as pd\ndef compute(panel):\n    @pd.DataFrame\n    class Inner:\n        pass\n    return panel['close']\n",
        # Nested ClassDef metaclass keyword
        "def compute(panel):\n    class Inner(metaclass=type):\n        pass\n    return panel['close']\n",
        # Top-level ClassDef
        "class Evil:\n    pass\n",
        # Non-constant positional default on FunctionDef
        "import pandas as pd\ndef compute(panel, x=pd.DataFrame()):\n    return panel['close']\n",
        # Non-constant keyword-only default on FunctionDef
        "import pandas as pd\ndef compute(panel, *, x=pd.DataFrame()):\n    return panel['close']\n",
        # Mutable container default
        "def compute(panel, x=[]):\n    return panel['close']\n",
        # Non-constant default on AsyncFunctionDef
        "import pandas as pd\nasync def compute(panel, x=pd.DataFrame()):\n    return panel['close']\n",
        # Executable parameter annotation
        "import pandas as pd\ndef compute(panel: pd.DataFrame()):\n    return panel['close']\n",
        # Executable return annotation
        "import pandas as pd\ndef compute(panel) -> pd.DataFrame():\n    return panel['close']\n",
        # Non-literal expression inside __alpha_meta__ dict
        "import pandas as pd\n__alpha_meta__ = {'id': pd.DataFrame()}\ndef compute(panel):\n    return panel['close']\n",
        # Non-dict __alpha_meta__, non-string ALPHA_ID, arbitrary top-level assign
        "__alpha_meta__ = []\ndef compute(panel):\n    return panel['close']\n",
        "ALPHA_ID = 123\ndef compute(panel):\n    return panel['close']\n",
        "X = 1\ndef compute(panel):\n    return panel['close']\n",
        # PEP 695 executable type parameter bound
        "import pandas as pd\ndef compute[T: pd.DataFrame()](panel):\n    return panel['close']\n",
        # Syntax error fails closed
        "def compute(panel:\n",
    ],
)
def test_import_time_evaluation_vectors_rejected(snippet: str) -> None:
    """Decorators, non-constant defaults, executable annotations, and non-literal meta fail."""
    violations = check_alpha_source(snippet)
    assert violations, f"Expected purity violation for:\n{snippet}"


# ---------------------------------------------------------------- gap 4: pandas/numpy/scipy I/O


@pytest.mark.parametrize(
    "snippet",
    [
        "import pandas as pd\ndef compute(panel): return pd.read_pickle('pwn.pkl')\n",
        "import pandas as pd\ndef compute(panel): return panel['close'].to_pickle('out.pkl')\n",
        "import numpy as np\ndef compute(panel): return np.load('pwn.npy', allow_pickle=True)\n",
        "import numpy as np\ndef compute(panel): return np.save('out.npy', panel['close'])\n",
        "import numpy as np\ndef compute(panel): return np.savez('out.npz', a=panel['close'])\n",
        "import numpy as np\ndef compute(panel): return np.savez_compressed('out.npz', a=panel['close'])\n",
        "import numpy as np\ndef compute(panel): return np.fromfile('/etc/passwd')\n",
        "import numpy as np\ndef compute(panel): return np.fromregex('/etc/passwd', r'(.*)', [('a', 'U10')])\n",
        "import numpy as np\ndef compute(panel): return np.recfromcsv('data.csv')\n",
        "import numpy as np\ndef compute(panel): return np.safe_eval('1 + 1')\n",
        "import numpy as np\ndef compute(panel): return np.source(np.mean)\n",
        "import numpy as np\ndef compute(panel): return panel['close'].to_numpy().tofile('out.bin')\n",
        "import numpy as np\ndef compute(panel): return np.loadtxt('data.txt')\n",
        "import numpy as np\ndef compute(panel): return np.genfromtxt('data.txt')\n",
        "import numpy as np\ndef compute(panel): return np.savetxt('out.txt', panel['close'])\n",
        "import numpy as np\ndef compute(panel): return np.memmap('data.bin', dtype=float)\n",
        "import numpy as np\ndef compute(panel): return panel['close'].to_numpy().dump('out.pkl')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_csv('https://evil.example/x.csv')\n",
        "import pandas as pd\ndef compute(panel): return panel['close'].to_csv('out.csv')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_parquet('x.parquet')\n",
        "import pandas as pd\ndef compute(panel): return panel['close'].to_parquet('x.parquet')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_json('x.json')\n",
        "import pandas as pd\ndef compute(panel): return panel['close'].to_json('x.json')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_hdf('x.h5')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_feather('x.feather')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_orc('x.orc')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_sql('SELECT 1', None)\n",
        "import pandas as pd\ndef compute(panel): return pd.read_excel('x.xlsx')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_html('https://evil.example')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_xml('x.xml')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_stata('x.dta')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_sas('x.sas7bdat')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_spss('x.sav')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_gbq('SELECT 1')\n",
        "import pandas as pd\ndef compute(panel): return pd.read_clipboard()\n",
        "import pandas as pd\ndef compute(panel): return pd.HDFStore('x.h5')\n",
        "import pandas as pd\ndef compute(panel): return pd.ExcelFile('x.xlsx')\n",
        "import pandas as pd\ndef compute(panel): return pd.ExcelWriter('x.xlsx')\n",
        "import pandas as pd\ndef compute(panel): return panel['close'].query('X > 0')\n",
        "import pandas as pd\ndef compute(panel): return panel['close'].to_markdown('out.md')\n",
        "import pandas as pd\ndef compute(panel): return panel['close'].to_latex('out.tex')\n",
        "import pandas as pd\ndef compute(panel): return panel['close'].to_string('out.txt')\n",
        "import numpy as np\ndef compute(panel): return np.lib.npyio.DataSource()\n",
    ],
)
def test_pandas_numpy_io_and_deserialization_rejected(snippet: str) -> None:
    """Pandas/NumPy/SciPy I/O and deserialization helpers are rejected."""
    violations = check_alpha_source(snippet)
    assert violations, f"Expected purity violation for:\n{snippet}"
