"""Keep diagnostic output from the BaoStock SDK off stdout."""

from contextlib import contextmanager
import logging
import sys
from types import ModuleType

logger = logging.getLogger(__name__)


@contextmanager
def sdk_output():
    """Route SDK print calls to logging while holding the SDK session lock.

    Yields:
        Control with the module-level print hooks installed.
    """
    # BaoStock eagerly imports its public API and transport modules. A
    # process-wide stdout redirect would also intercept the MCP transport.
    missing = object()
    modules = [
        module for name, module in tuple(sys.modules.items())
        if (name == "baostock" or name.startswith("baostock."))
        and isinstance(module, ModuleType)
    ]
    saved = [(module, vars(module).get("print", missing)) for module in modules]

    def notice(*args, **kwargs):
        logger.debug("BaoStock: %s", " ".join(map(str, args))[:200])

    try:
        for module in modules:
            module.print = notice
        yield
    finally:
        for module, original in saved:
            if original is missing:
                del module.print
            else:
                module.print = original
