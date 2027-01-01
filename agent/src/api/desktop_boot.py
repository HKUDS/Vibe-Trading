"""Cold imports for the bundled macOS loopback server."""

import sys
from importlib import import_module


def _import_without(module: str, optional: str) -> None:
    # Let the package select its supported fallback. Only the startup thread
    # imports these packages, before starting the API or any model workers.
    if optional in sys.modules:
        import_module(module)
        return
    sys.modules[optional] = None
    try:
        import_module(module)
    finally:
        del sys.modules[optional]


def prepare_server() -> None:
    """Load the desktop HTTP stack without unused native integrations.

    Raises:
        ImportError: A required server dependency is missing.
    """
    # Routes use Pydantic or JSONResponse, never FastAPI's deprecated
    # ORJSONResponse. Other packages (including model SDKs) still use orjson.
    _import_without("fastapi.responses", "orjson")
    # safe_load and safe_dump use the Python implementations on both paths.
    _import_without("yaml", "yaml.cyaml")
    # Uvicorn imports its hot-reload supervisor even with reload=False.
    _import_without("uvicorn", "uvicorn.supervisors.watchfilesreload")
