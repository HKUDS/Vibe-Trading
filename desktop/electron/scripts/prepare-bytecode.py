"""Precompile the embedded service with caches that survive installer timestamp changes."""

import importlib.util
import os
from pathlib import Path
import py_compile
import sys
import tempfile


def _stage_fastapi(root: Path) -> None:
    """Specialize only the disposable Mac wheel before checked compilation."""
    if root.parent != Path.cwd() or not root.parent.name.startswith("runtime."):
        raise RuntimeError("Expected the temporary runtime build directory")
    package = root / "lib/python3.12/site-packages/fastapi"
    models = package / "openapi/models.py"
    compat = package / "_compat/shared.py"
    source = models.read_text(encoding="utf-8")
    checks = compat.read_text(encoding="utf-8")
    config = 'model_config = {"extra": "allow"}'
    checks_at = ("def is_pydantic_v1_model_instance(obj: Any) -> bool:",
                 "def is_pydantic_v1_model_class(cls: Any) -> bool:")
    if (source.count(config) != 1 or any(checks.count(fn) != 1 for fn in checks_at)
            or checks.count("from pydantic import v1") != 2):
        raise RuntimeError("Review FastAPI OpenAPI and v1 compatibility hooks after upgrading")
    # Defer schema compilation only for documentation models. Keep upstream
    # explicit forward-reference rebuilds and all application validators.
    models.write_text(source.replace(config, 'model_config = {"extra": "allow", "defer_build": True}'),
                      encoding="utf-8")
    # No v1 class or instance can exist before the v1 package loads. Check
    # on every call, so plugins importing v1 later still get the normal guard.
    guard = '    import sys\n    if "pydantic.v1" not in sys.modules:\n        return False\n'
    for fn in checks_at:
        checks = checks.replace(fn + "\n", fn + "\n" + guard)
    compat.write_text(checks, encoding="utf-8")


def main(root: Path) -> None:
    """Smoke import the API and build checked caches inside the staged runtime.

    Args:
        root: Directory containing the embedded interpreter.

    Raises:
        RuntimeError: If the interpreter or API comes from outside the runtime.
        py_compile.PyCompileError: If a startup module cannot be compiled.
    """
    if root != Path(sys.base_prefix).resolve() or root.name != "backend":
        raise RuntimeError("Run with the staged backend interpreter")
    with tempfile.TemporaryDirectory() as home:
        os.environ.update(HOME=home, USERPROFILE=home, VIBE_TRADING_HOME=home, VIBE_TRADING_DESKTOP="1")
        if sys.platform == "darwin":
            _stage_fastapi(root)
            from src.api.desktop_boot import prepare_server

            prepare_server()
        import api_server
        import uvicorn  # noqa: F401

        if sys.platform == "darwin":
            from fastapi.openapi.models import OpenAPI

            if OpenAPI.__pydantic_complete__ or "pydantic.v1" in sys.modules:
                raise RuntimeError("Unexpected eager document or legacy model construction")

        # Exercise the deferred routes during packaging too, so a missing
        # analysis dependency fails the build and its bytecode is included.
        api_server._register_settings_routes(api_server.app)
        api_server._register_history_routes(api_server.app)
        api_server._register_goal_routes(api_server.app)
        api_server._register_analysis_routes(api_server.app)
        api_server._register_market_routes(api_server.app)
        api_server._register_workspace_routes(api_server.app)
        if sys.platform == "darwin":
            # Exercise deferred documentation before shipping the runtime.
            api_server.app.openapi()
        import src.api.desktop_history  # noqa: F401

        # Precompile the first chat too, without importing the model SDK at UI startup.
        # Discovery imports tool definitions only. Do not instantiate providers or tools.
        from src.agent.runtime import AgentRuntime  # noqa: F401
        from src.tools import _discover_subclasses

        _discover_subclasses()

        if not Path(api_server.__file__).resolve().is_relative_to(root):
            raise RuntimeError("Expected the bundled API")
        sources = {Path(m.__file__).resolve() for m in list(sys.modules.values())
                   if str(getattr(m, "__file__", "")).endswith(".py")}
        for cache in root.rglob(f"*.{sys.implementation.cache_tag}.pyc"):
            if cache.parent.name == "__pycache__":
                sources.add(Path(importlib.util.source_from_cache(str(cache))).resolve())
        count = 0
        for source in sorted(sources):
            if source.is_relative_to(root) and source.is_file():
                py_compile.compile(str(source), dfile=source.relative_to(root).as_posix(),
                                   doraise=True, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
                count += 1
        print(f"Built {count} checked bytecode caches")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
