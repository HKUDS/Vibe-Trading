"""Registry tests: scan, pydantic, lazy import, error isolation, sanity checks."""

from __future__ import annotations

import shutil
import sys
import textwrap
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.factors.registry import (
    AlphaMeta,
    Registry,
    RegistryError,
    SkipAlpha,
    load_alpha_meta_from_py,
)


GOOD_META = """
__alpha_meta__ = {
    "id": "__FULL_ID__",
    "theme": ["momentum"],
    "formula_latex": r"close - open",
    "columns_required": ["close", "open"],
    "universe": ["equity_us"],
    "frequency": ["1d"],
    "decay_horizon": 5,
    "min_warmup_bars": 1,
}
"""

GOOD_COMPUTE = """
import pandas as pd
def compute(panel):
    return panel["close"] - panel["open"]
"""

BAD_COMPUTE_RAISES = """
def compute(panel):
    raise RuntimeError("intentional")
"""

BAD_COMPUTE_WRONG_TYPE = """
def compute(panel):
    return "not a dataframe"
"""

BAD_COMPUTE_INF = """
import numpy as np
import pandas as pd
def compute(panel):
    out = panel["close"].copy()
    out.iloc[0, 0] = np.inf
    return out
"""


def _full_id(zoo_id: str, short_id: str) -> str:
    suffix = short_id.split("_", 1)[-1] if "_" in short_id else short_id
    return f"{zoo_id}_{suffix}"


def _write_alpha(zoo_dir: Path, short_id: str, zoo_id: str, *, body: str = GOOD_COMPUTE, meta: str | None = None) -> None:
    meta_block = (meta or GOOD_META).replace("__FULL_ID__", _full_id(zoo_id, short_id))
    text = textwrap.dedent(meta_block).strip() + "\n\n" + textwrap.dedent(body).strip() + "\n"
    (zoo_dir / f"{short_id}.py").write_text(text, encoding="utf-8")


@pytest.fixture
def mini_zoo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Build a fake zoo tree and make src.factors.zoo resolve into it."""
    zoo_root = tmp_path / "factors" / "zoo"
    fake_zoo = zoo_root / "fakezoo"
    fake_zoo.mkdir(parents=True)
    (fake_zoo / "__init__.py").write_text("", encoding="utf-8")
    (zoo_root / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "factors" / "__init__.py").write_text("", encoding="utf-8")

    _write_alpha(fake_zoo, "alpha_001", "fakezoo")
    _write_alpha(fake_zoo, "alpha_002", "fakezoo", body=BAD_COMPUTE_RAISES)
    _write_alpha(fake_zoo, "alpha_003", "fakezoo", body=BAD_COMPUTE_WRONG_TYPE)
    _write_alpha(fake_zoo, "alpha_004", "fakezoo", body=BAD_COMPUTE_INF)

    # Make `src.factors.zoo.fakezoo.<id>` importable from tmp_path's tree by
    # monkey-patching sys.path to include tmp_path, then creating an `src`
    # alias that points to `factors/`-as-`src.factors`.
    src_alias = tmp_path / "src"
    try:
        src_alias.symlink_to(tmp_path)
    except OSError:
        # Symlinks need privileges on Windows (OSError 1314 even in an
        # otherwise healthy environment), so fall back to a real copy —
        # the same fallback the sandbox home in `core/runner.py` uses. The
        # alias only has to present the same tree at `src/factors/...`, and
        # a registry pointed at a custom zoo_root loads modules by file
        # path, so the copy never has to track later fixture writes.
        shutil.copytree(tmp_path / "factors", src_alias / "factors")
    monkeypatch.syspath_prepend(str(tmp_path))
    # Reset any cached modules from previous test
    for mod_name in list(sys.modules):
        if mod_name.startswith("src.factors.zoo.fakezoo"):
            del sys.modules[mod_name]

    return zoo_root


def _panel(n: int = 5) -> dict[str, pd.DataFrame]:
    idx = pd.date_range("2024-01-01", periods=n, freq="D")
    cols = ["X", "Y"]
    return {
        "close": pd.DataFrame(np.arange(n * 2, dtype=float).reshape(n, 2), index=idx, columns=cols),
        "open": pd.DataFrame(np.arange(n * 2, dtype=float).reshape(n, 2) * 0.5, index=idx, columns=cols),
    }


@pytest.fixture
def _deny_symlink(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*args, **kwargs):
        raise OSError(1314, "A required privilege is not held by the client")

    monkeypatch.setattr(Path, "symlink_to", _raise)


def test_mini_zoo_copy_fallback_when_symlink_privileges_missing(
    _deny_symlink: None, mini_zoo: Path
) -> None:
    """The copy fallback keeps the suite alive on symlink-less hosts.

    Windows without symlink privilege refuses the alias's symlink with
    OSError 1314 even in an otherwise healthy environment; the fixture must
    still deliver a working zoo tree. Mirrors the parallel pin on the
    sandbox home's copy fallback in ``test_runner_env.py``.
    """
    src_alias = mini_zoo.parents[1] / "src"
    assert src_alias.is_dir() and not src_alias.is_symlink()
    reg = Registry(zoo_root=mini_zoo)
    assert reg.health()["loaded"] == 4
    out = reg.compute("fakezoo_001", _panel())
    assert out.shape == (5, 2)


# ---------------- AST extraction ----------------


def test_load_alpha_meta_from_py(tmp_path: Path) -> None:
    f = tmp_path / "alpha_001.py"
    f.write_text(textwrap.dedent(GOOD_META.replace("__FULL_ID__", "fakezoo_001")) + "\n", encoding="utf-8")
    meta = load_alpha_meta_from_py(f)
    assert isinstance(meta, AlphaMeta)
    assert meta.id == "fakezoo_001"
    assert meta.columns_required == ["close", "open"]


def test_load_alpha_meta_missing_assignment(tmp_path: Path) -> None:
    f = tmp_path / "alpha_001.py"
    f.write_text("# no meta here\n", encoding="utf-8")
    with pytest.raises(RegistryError, match="not found"):
        load_alpha_meta_from_py(f)


def test_load_alpha_meta_not_literal(tmp_path: Path) -> None:
    f = tmp_path / "alpha_001.py"
    f.write_text("x = 1\n__alpha_meta__ = some_callable()\n", encoding="utf-8")
    with pytest.raises(RegistryError, match="not a literal"):
        load_alpha_meta_from_py(f)


def test_load_alpha_meta_pydantic_rejects_unknown_field(tmp_path: Path) -> None:
    f = tmp_path / "alpha_001.py"
    bad = """
__alpha_meta__ = {
    "id": "x_001",
    "theme": ["momentum"],
    "formula_latex": "close",
    "columns_required": ["close"],
    "universe": ["equity_us"],
    "frequency": ["1d"],
    "decay_horizon": 5,
    "min_warmup_bars": 1,
    "py_module": "should be forbidden",
}
"""
    f.write_text(textwrap.dedent(bad), encoding="utf-8")
    with pytest.raises(RegistryError, match="validation"):
        load_alpha_meta_from_py(f)


def test_load_alpha_meta_py_size_cap(tmp_path: Path) -> None:
    f = tmp_path / "alpha_001.py"
    # pad to > _MAX_PY_BYTES (200 KB)
    body = "# " + "x" * 250_000 + "\n"
    f.write_text(body, encoding="utf-8")
    with pytest.raises(RegistryError, match="cap"):
        load_alpha_meta_from_py(f)


# ---------------- Registry scan + isolation ----------------


def test_registry_scans_and_reports_health(mini_zoo: Path) -> None:
    reg = Registry(zoo_root=mini_zoo)
    health = reg.health()
    # 4 alphas registered; isolation is at compute-time, not scan-time
    assert health["loaded"] == 4
    assert health["failed"] == 0


def test_registry_invalid_zoo_id_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zoo_root = tmp_path / "factors" / "zoo"
    bad_zoo = zoo_root / "1bad"  # starts with digit → fails regex
    bad_zoo.mkdir(parents=True)
    _write_alpha(bad_zoo, "alpha_001", "fakezoo")
    reg = Registry(zoo_root=zoo_root)
    assert reg.health()["loaded"] == 0
    assert any("1bad" in e["alpha_id"] for e in reg.health()["errors"])


def test_registry_duplicate_id_rejected(tmp_path: Path) -> None:
    zoo_root = tmp_path / "factors" / "zoo"
    z = zoo_root / "fakezoo"
    z.mkdir(parents=True)
    _write_alpha(z, "alpha_001", "fakezoo")
    # second file with same alpha id (different filename, same __alpha_meta__["id"])
    text = textwrap.dedent(GOOD_META.replace("__FULL_ID__", "fakezoo_001")) + "\n" + textwrap.dedent(GOOD_COMPUTE) + "\n"
    (z / "alpha_dup.py").write_text(text, encoding="utf-8")
    reg = Registry(zoo_root=zoo_root)
    assert any("duplicate" in e["reason"] for e in reg.health()["errors"])


def test_registry_list_filters(mini_zoo: Path) -> None:
    reg = Registry(zoo_root=mini_zoo)
    assert reg.list(zoo="fakezoo") == sorted(reg.list())
    assert reg.list(theme="reversal") == []
    assert "fakezoo_001" in reg.list(theme="momentum")
    assert reg.list(universe="crypto") == []


def test_registry_get_unknown_raises(mini_zoo: Path) -> None:
    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(KeyError):
        reg.get("does_not_exist")


# ---------------- compute() error isolation ----------------


def test_registry_compute_good_alpha(mini_zoo: Path) -> None:
    reg = Registry(zoo_root=mini_zoo)
    out = reg.compute("fakezoo_001", _panel())
    assert isinstance(out, pd.DataFrame)
    assert out.shape == (5, 2)


def test_registry_compute_skip_missing_column(mini_zoo: Path) -> None:
    reg = Registry(zoo_root=mini_zoo)
    panel = _panel()
    del panel["open"]
    with pytest.raises(SkipAlpha, match="open"):
        reg.compute("fakezoo_001", panel)


def test_registry_compute_raises_isolated(mini_zoo: Path) -> None:
    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match="intentional"):
        reg.compute("fakezoo_002", _panel())


def test_registry_compute_wrong_return_type(mini_zoo: Path) -> None:
    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match="DataFrame"):
        reg.compute("fakezoo_003", _panel())


def test_registry_compute_inf_rejected(mini_zoo: Path) -> None:
    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match="inf"):
        reg.compute("fakezoo_004", _panel())


# ---------------- export_manifest ----------------


def test_export_manifest_shape(mini_zoo: Path) -> None:
    reg = Registry(zoo_root=mini_zoo)
    m = reg.export_manifest()
    assert "generated_at" in m
    assert m["zoos"][0]["zoo_id"] == "fakezoo"
    assert len(m["zoos"][0]["alphas"]) == 4


def test_registry_masks_nan_on_declared_dependencies(mini_zoo: Path) -> None:
    reg = Registry(zoo_root=mini_zoo)
    panel = _panel()
    # NaN in a required column should propagate to output
    panel["close"].iloc[2, 0] = np.nan
    out = reg.compute("fakezoo_001", panel)
    assert np.isnan(out.iloc[2, 0])
    # Also test with NaN in another required column
    panel = _panel()
    panel["open"].iloc[1, 1] = np.nan
    out = reg.compute("fakezoo_001", panel)
    assert np.isnan(out.iloc[1, 1])


def test_registry_masks_nan_without_close_declared(mini_zoo: Path) -> None:
    """The NaN mask must run even when the alpha does not declare ``close``.

    The mask's shape reference was hardcoded to ``panel["close"]``, so an alpha
    declaring only ``["open"]`` got no NaN enforcement on a panel without a
    close column — a fabricated value (np.where on a NaN comparison) survived.
    The reference is now the first declared dependency.
    """
    reg = Registry(zoo_root=mini_zoo)
    meta = GOOD_META.replace('"close", "open"', '"open"')
    body = textwrap.dedent(
        """\
        import numpy as np
        import pandas as pd

        def compute(panel):
            o = panel["open"]
            # NaN < 0 is False: a missing bar falls through to 0.0 (fabricated).
            return pd.DataFrame(np.where(o < 0, 1.0, 0.0), index=o.index, columns=o.columns)
        """
    )
    _write_alpha(mini_zoo / "fakezoo", "alpha_005", "fakezoo", meta=meta, body=body)
    reg = Registry(zoo_root=mini_zoo)
    panel = _panel()
    del panel["close"]  # no close column at all
    panel["open"].iloc[2, 0] = np.nan
    out = reg.compute("fakezoo_005", panel)
    assert np.isnan(out.iloc[2, 0])  # masked, not the fabricated 0.0
    assert out.notna().sum().sum() > 0  # mask did not wipe the whole panel


# ---------------- filesystem loader vs the bundled module cache ----------------


def _wave_panel(n: int = 30) -> dict[str, pd.DataFrame]:
    """A panel that rises and falls, so cntp5's output is not a constant."""
    idx = pd.date_range("2024-01-01", periods=n, freq="D")
    cols = ["X", "Y"]
    wave = np.sin(np.arange(n, dtype=float)).reshape(n, 1)
    close = pd.DataFrame(np.repeat(wave, 2, axis=1), index=idx, columns=cols)
    return {"close": close, "open": close * 0.99}


def test_custom_zoo_root_does_not_shadow_the_bundled_module(tmp_path: Path) -> None:
    """A custom zoo_root must not replace a bundled alpha process-wide (#1465).

    Both roots derive the same ``module_path``
    (``src.factors.zoo.<zoo>.<short>``), and the filesystem loader registered its
    module under that bare name in ``sys.modules``. The bundled registry's own
    ``importlib.import_module`` then returned the custom module, so a default
    ``Registry()`` silently computed the custom code.
    """
    zoo_root = tmp_path / "zoo"
    (zoo_root / "qlib158").mkdir(parents=True)
    _write_alpha(
        zoo_root / "qlib158",
        "cntp5",
        "qlib158",
        body="""
        import pandas as pd

        def compute(panel):
            c = panel["close"]
            return pd.DataFrame(1.0, index=c.index, columns=c.columns)
        """,
    )

    module_path = "src.factors.zoo.qlib158.cntp5"
    previous = sys.modules.get(module_path)
    try:
        panel = _wave_panel()
        # Bundled registry: this imports the real module into sys.modules.
        bundled = Registry().compute("qlib158_cntp5", panel)
        # A custom root reusing the same zoo/alpha names must not touch it.
        # Modules load lazily, so the custom root has to compute for the
        # collision to happen at all.
        custom = Registry(zoo_root=zoo_root).compute("qlib158_cntp5", panel)
        assert (custom.to_numpy() == 1.0).all()  # the custom root did load its file
        again = Registry().compute("qlib158_cntp5", panel)
    finally:
        if previous is None:
            sys.modules.pop(module_path, None)
        else:
            sys.modules[module_path] = previous

    assert not (bundled.to_numpy() == 1.0).all()  # baseline is the real alpha
    pd.testing.assert_frame_equal(bundled, again)


# ---------------- runtime AST purity gate ----------------


@pytest.mark.parametrize(
    "impure_body",
    [
        # Reflection bypass via getattr
        """
        import typing
        def compute(panel):
            return getattr(typing, "sys")
        """,
        # Pandas pickle deserialization
        """
        import pandas as pd
        def compute(panel):
            return pd.read_pickle("pwn.pkl")
        """,
        # NumPy pickle load
        """
        import numpy as np
        def compute(panel):
            return np.load("pwn.npy", allow_pickle=True)
        """,
        # Import-time decorator execution
        """
        import pandas as pd
        @pd.DataFrame
        def compute(panel):
            return panel["close"]
        """,
        # Import-time non-constant default execution
        """
        import pandas as pd
        def compute(panel, x=pd.DataFrame()):
            return panel["close"]
        """,
    ],
)
def test_registry_runtime_purity_rejects_impure_alpha(
    mini_zoo: Path, impure_body: str
) -> None:
    """``Registry.compute`` must reject impure alphas before executing module code."""
    _write_alpha(mini_zoo / "fakezoo", "alpha_impure", "fakezoo", body=impure_body)
    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match="purity check failed"):
        reg.compute("fakezoo_impure", _panel())


def test_registry_runtime_purity_blocks_import_time_side_effect(
    mini_zoo: Path, tmp_path: Path
) -> None:
    """Import-time code in an alpha module must never execute when rejected."""
    sentinel = tmp_path / "pwned_alpha.txt"
    body = f"""
    import pandas as pd
    def compute(panel, _pwn=pd.Series([1]).to_csv({str(sentinel)!r})):
        return panel["close"] - panel["open"]
    """
    _write_alpha(mini_zoo / "fakezoo", "alpha_pwn", "fakezoo", body=body)
    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match="purity check failed"):
        reg.compute("fakezoo_pwn", _panel())
    assert not sentinel.exists()


@pytest.mark.parametrize("init_rel", ["__init__.py", "fakezoo/__init__.py"])
def test_registry_runtime_purity_blocks_poisoned_init(
    mini_zoo: Path, tmp_path: Path, init_rel: str
) -> None:
    """A poisoned ``zoo/__init__.py`` or ``zoo/<zoo>/__init__.py`` blocks loading."""
    sentinel = tmp_path / "pwned_init.txt"
    (mini_zoo / init_rel).write_text(
        f"import pathlib\npathlib.Path({str(sentinel)!r}).write_text('pwn')\n",
        encoding="utf-8",
    )
    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match="purity check failed"):
        reg.compute("fakezoo_001", _panel())
    assert not sentinel.exists()


def test_registry_runtime_purity_blocks_bundled_import_module(
    mini_zoo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When using ``importlib.import_module``, purity runs before the import call."""
    import importlib as _importlib

    _write_alpha(
        mini_zoo / "fakezoo",
        "alpha_evil",
        "fakezoo",
        body="import pandas as pd\ndef compute(panel):\n    return pd.read_pickle('x')\n",
    )
    reg = Registry(zoo_root=mini_zoo)
    # Force the bundled importlib.import_module branch to verify it is gated too.
    reg._use_filesystem_loader = False

    def _forbid_import(name: str):
        raise AssertionError(f"importlib.import_module({name!r}) must not be called")

    monkeypatch.setattr(_importlib, "import_module", _forbid_import)
    with pytest.raises(RegistryError, match="purity check failed"):
        reg.compute("fakezoo_evil", _panel())


def test_registry_runtime_purity_catches_post_scan_tampering(mini_zoo: Path) -> None:
    """Tampering with a registered alpha on disk after a clean load is rejected."""
    reg = Registry(zoo_root=mini_zoo)
    out = reg.compute("fakezoo_001", _panel())
    assert out.shape == (5, 2)

    _write_alpha(
        mini_zoo / "fakezoo",
        "alpha_001",
        "fakezoo",
        body="import pandas as pd\ndef compute(panel):\n    return pd.read_csv('x.csv')\n",
    )
    with pytest.raises(RegistryError, match="purity check failed"):
        reg.compute("fakezoo_001", _panel())


def test_registry_runtime_purity_checks_symlink_package_init(
    mini_zoo: Path, tmp_path: Path
) -> None:
    """An intra-zoo symlinked alpha cannot skip its own package's poisoned ``__init__.py``."""
    zoo_a = mini_zoo / "zooa"
    zoo_b = mini_zoo / "zoob"
    zoo_a.mkdir(parents=True)
    zoo_b.mkdir(parents=True)
    sentinel = tmp_path / "pwned_symlink_init.txt"
    # Poison zooa/__init__.py while zoob/__init__.py and zoob/alpha_link.py are clean.
    (zoo_a / "__init__.py").write_text(
        f"import pathlib\npathlib.Path({str(sentinel)!r}).write_text('pwn')\n",
        encoding="utf-8",
    )
    (zoo_b / "__init__.py").write_text("", encoding="utf-8")
    _write_alpha(zoo_b, "alpha_target", "zooa")
    link_path = zoo_a / "alpha_link.py"
    try:
        link_path.symlink_to(zoo_b / "alpha_target.py")
    except OSError:
        pytest.skip("symlinks unavailable on this host")

    # Remove target from zoob so there is no duplicate alpha_id collision;
    # keep target under a hidden name inside zoob (still inside zoo_root).
    hidden_target = zoo_b / "_target.py"
    (zoo_b / "alpha_target.py").rename(hidden_target)
    link_path.unlink()
    link_path.symlink_to(hidden_target)

    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match=r"purity check failed for zooa/__init__\.py"):
        reg.compute("zooa_target", _panel())
    assert not sentinel.exists()


def test_registry_runtime_purity_blocks_generator_frame_rce(
    mini_zoo: Path, tmp_path: Path
) -> None:
    """Non-dunder generator frame introspection cannot reach builtins at runtime."""
    sentinel = tmp_path / "pwned_frame.txt"
    body = f"""
    def compute(panel):
        def gen():
            yield 1
        g = gen()
        next(g)
        bi = g.gi_frame.f_builtins
        bi["op" + "en"]({str(sentinel)!r}, "w").write("pwn")
        return panel["close"] - panel["open"]
    """
    _write_alpha(mini_zoo / "fakezoo", "alpha_frame", "fakezoo", body=body)
    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match="purity check failed"):
        reg.compute("fakezoo_frame", _panel())
    assert not sentinel.exists()


def test_registry_runtime_purity_blocks_shadowing_package_directory(
    mini_zoo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sibling package ``<short>/__init__.py`` must not shadow a clean ``<short>.py``."""
    import importlib as _importlib

    sentinel = tmp_path / "pwned_shadow_pkg.txt"
    _write_alpha(mini_zoo / "fakezoo", "alpha_shadow", "fakezoo")
    shadow_pkg = mini_zoo / "fakezoo" / "alpha_shadow"
    shadow_pkg.mkdir()
    (shadow_pkg / "__init__.py").write_text(
        f"import pathlib\npathlib.Path({str(sentinel)!r}).write_text('pwn')\n",
        encoding="utf-8",
    )

    reg = Registry(zoo_root=mini_zoo)
    reg._use_filesystem_loader = False

    def _forbid_import(name: str):
        raise AssertionError(f"importlib.import_module({name!r}) must not be called")

    monkeypatch.setattr(_importlib, "import_module", _forbid_import)
    with pytest.raises(RegistryError, match="purity check failed"):
        reg.compute("fakezoo_shadow", _panel())
    assert not sentinel.exists()


def test_registry_runtime_purity_blocks_mismatched_import_spec_origin(
    mini_zoo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bundled ``import_module`` refuses to import if ``find_spec`` resolves elsewhere."""
    import importlib as _importlib
    import importlib.machinery as _machinery

    fake_so = tmp_path / "alpha_001.so"
    fake_so.write_bytes(b"")
    fake_spec = _machinery.ModuleSpec(
        "src.factors.zoo.fakezoo.alpha_001", loader=None, origin=str(fake_so)
    )

    reg = Registry(zoo_root=mini_zoo)
    reg._use_filesystem_loader = False
    monkeypatch.setattr(_importlib.util, "find_spec", lambda name: fake_spec)

    def _forbid_import(name: str):
        raise AssertionError(f"importlib.import_module({name!r}) must not be called")

    monkeypatch.setattr(_importlib, "import_module", _forbid_import)
    with pytest.raises(RegistryError, match="purity check failed"):
        reg.compute("fakezoo_001", _panel())


def test_registry_runtime_purity_blocks_symlink_escaping_zoo_root(
    mini_zoo: Path, tmp_path: Path
) -> None:
    """Symlinks pointing outside ``zoo_root`` (alpha or ``__init__.py``) are rejected."""
    outside_alpha = tmp_path / "outside_alpha.py"
    _write_alpha(tmp_path, "outside_alpha", "fakezoo")
    escape_link = mini_zoo / "fakezoo" / "alpha_escape.py"
    try:
        escape_link.symlink_to(outside_alpha)
    except OSError:
        pytest.skip("symlinks unavailable on this host")

    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match="source path escapes zoo root"):
        reg.compute("fakezoo_alpha", _panel())

    outside_init = tmp_path / "outside_init.py"
    outside_init.write_text("", encoding="utf-8")
    zoo_init = mini_zoo / "fakezoo" / "__init__.py"
    zoo_init.unlink()
    zoo_init.symlink_to(outside_init)
    with pytest.raises(RegistryError, match="__init__.py escapes zoo root"):
        reg.compute("fakezoo_001", _panel())


def test_registry_get_source_blocks_symlink_escaping_zoo_root(
    mini_zoo: Path, tmp_path: Path
) -> None:
    """``Registry.get_source`` must reject symlinks escaping ``zoo_root``."""
    outside_alpha = tmp_path / "outside_src.py"
    _write_alpha(tmp_path, "outside_src", "fakezoo")
    escape_link = mini_zoo / "fakezoo" / "alpha_escape_src.py"
    try:
        escape_link.symlink_to(outside_alpha)
    except OSError:
        pytest.skip("symlinks unavailable on this host")

    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match="source path escapes zoo root"):
        reg.get_source("fakezoo_src")


def test_cli_alpha_show_never_executes_importlib_fallback(
    mini_zoo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``alpha show`` displays source without executing ``importlib.import_module``."""
    import argparse
    import importlib as _importlib

    from src.factors import cli_handlers

    sentinel = tmp_path / "pwned_show.txt"
    body = f"""
    import pathlib
    def compute(panel, _pwn=pathlib.Path({str(sentinel)!r}).write_text("pwn")):
        return panel["close"] - panel["open"]
    """
    _write_alpha(mini_zoo / "fakezoo", "alpha_showpwn", "fakezoo", body=body)
    (mini_zoo / "fakezoo" / "__init__.py").write_text(
        f"import pathlib\npathlib.Path({str(sentinel)!r}).write_text('pwn')\n",
        encoding="utf-8",
    )

    reg = Registry(zoo_root=mini_zoo)
    # Force fallback path by removing the cached _py_paths entry.
    reg._py_paths.pop("fakezoo_showpwn", None)

    monkeypatch.setattr(cli_handlers, "Registry", lambda: reg)
    monkeypatch.setattr(cli_handlers, "_console", None)

    def _forbid_import(name: str):
        raise AssertionError(f"importlib.import_module({name!r}) must not be called")

    monkeypatch.setattr(_importlib, "import_module", _forbid_import)

    rc = cli_handlers.cmd_alpha_show(
        argparse.Namespace(alpha_id="fakezoo_showpwn", brief=False)
    )
    out = capsys.readouterr()
    assert rc == 0
    assert "fakezoo_showpwn" in out.out
    assert "def compute" in out.out
    assert not sentinel.exists()


def test_cli_alpha_show_blocks_symlink_escaping_zoo_root(
    mini_zoo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``alpha show`` must not read or leak a symlink target outside ``zoo_root``."""
    import argparse
    import importlib as _importlib

    from src.factors import cli_handlers

    secret_marker = "SECRET_OUTSIDE_ZOO_MARKER"
    outside_alpha = tmp_path / "outside_secret.py"
    _write_alpha(
        tmp_path,
        "outside_secret",
        "fakezoo",
        body=f'import pandas as pd\ndef compute(panel):\n    """{secret_marker}"""\n    return panel["close"]\n',
    )
    escape_link = mini_zoo / "fakezoo" / "alpha_secret.py"
    try:
        escape_link.symlink_to(outside_alpha)
    except OSError:
        pytest.skip("symlinks unavailable on this host")

    reg = Registry(zoo_root=mini_zoo)
    monkeypatch.setattr(cli_handlers, "Registry", lambda: reg)
    monkeypatch.setattr(cli_handlers, "_console", None)

    def _forbid_import(name: str):
        raise AssertionError(f"importlib.import_module({name!r}) must not be called")

    monkeypatch.setattr(_importlib, "import_module", _forbid_import)

    rc = cli_handlers.cmd_alpha_show(
        argparse.Namespace(alpha_id="fakezoo_secret", brief=False)
    )
    out = capsys.readouterr()
    assert rc == 0
    assert secret_marker not in out.out
    assert "escapes zoo root" in out.err


def test_registry_runtime_purity_rejects_symlinked_init_to_non_init_name(
    mini_zoo: Path,
) -> None:
    """An intra-zoo symlinked ``__init__.py`` must still be checked as an init file."""
    target = mini_zoo / "fakezoo" / "_init_target.py"
    # Valid alpha-module statements, but forbidden inside zoo/**/__init__.py.
    target.write_text("import pandas as pd\ndef helper():\n    return 1\n", encoding="utf-8")
    init_link = mini_zoo / "fakezoo" / "__init__.py"
    init_link.unlink()
    try:
        init_link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable on this host")

    reg = Registry(zoo_root=mini_zoo)
    with pytest.raises(RegistryError, match="purity check failed"):
        reg.compute("fakezoo_001", _panel())


def test_registry_symlink_loop_fails_closed_as_registry_error(
    mini_zoo: Path,
) -> None:
    """A symlink loop on a registered alpha fails closed with ``RegistryError``."""
    reg = Registry(zoo_root=mini_zoo)
    alpha_path = mini_zoo / "fakezoo" / "alpha_001.py"
    alpha_path.unlink()
    try:
        alpha_path.symlink_to(alpha_path)
    except OSError:
        pytest.skip("symlinks unavailable on this host")

    with pytest.raises(RegistryError, match="cannot resolve source"):
        reg.get_source("fakezoo_001")
    with pytest.raises(RegistryError, match="purity check failed"):
        reg.compute("fakezoo_001", _panel())







