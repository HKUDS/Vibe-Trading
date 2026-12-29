"""Reduce macOS bundle file count in the disposable build directory."""

from pathlib import Path
import importlib.metadata
import importlib.util
import sys
import zipfile


def compact(root: Path) -> None:
    """Stage pure SDKs for zipimport, keeping source beside checked bytecode.

    Args:
        root: Temporary backend created by build-runtime.sh.

    Raises:
        RuntimeError: The runtime is not staged or an SDK now needs native files.
    """
    if (sys.platform != "darwin" or root != Path(sys.base_prefix).resolve()
            or root.name != "backend" or root.parent != Path.cwd()
            or not root.parent.name.startswith("runtime.")):
        raise RuntimeError("Expected a temporary macOS runtime build")
    site = root / "lib/python3.12/site-packages"
    # The isolated, pinned runtime can answer this once at build time. A
    # future dependency providing a plugin keeps normal Pydantic discovery.
    if not importlib.metadata.entry_points(group="pydantic"):
        (root / "no-pydantic-plugins").touch()
    omitted = root.parent / "unbundled"
    omitted.mkdir()
    # Leave package metadata, licenses, native extensions and runtime datasets
    # on disk. Only omit the upstream scientific packages' own test suites.
    for package in ("numpy", "pandas", "scipy", "sklearn", "matplotlib"):
        for tests in sorted((site / package).rglob("tests")):
            if tests.is_dir():
                target = omitted / tests.relative_to(site)
                target.parent.mkdir(parents=True, exist_ok=True)
                tests.rename(target)

    archive = site / "desktop_sdks.zip"
    # Explicit allowlist only. Keep packages with native modules, on-disk
    # assets or filesystem discovery in site-packages. tzdata is consumed
    # through importlib.resources, including when the system has no zone DB.
    with zipfile.ZipFile(archive, "x") as out:
        for package in (
            "openai", "ccxt", "authlib", "openpyxl", "dns", "mcp", "prompt_toolkit",
            "exchange_calendars", "pypdf", "xlsxwriter", "tzdata", "key_value", "langsmith",
        ):
            source = site / package
            if not (source / "__init__.py").is_file():
                raise RuntimeError(f"Expected a regular Python package: {package}")
            for file in sorted(source.rglob("*")):
                if file.is_symlink() or file.suffix in {".so", ".dylib", ".pyd"}:
                    raise RuntimeError(f"Recheck zipimport compatibility for {file}")
                if not file.is_file():
                    continue
                name = file.relative_to(site)
                if file.suffix == ".pyc":
                    # zipimport looks for sibling .pyc, not __pycache__.
                    name = Path(importlib.util.source_from_cache(str(name))).with_suffix(".pyc")
                out.write(file, name)
            source.rename(omitted / package)
    (site / "desktop_sdks.pth").write_text(archive.name + "\n", encoding="ascii")


if __name__ == "__main__":
    compact(Path(sys.argv[1]).resolve())
