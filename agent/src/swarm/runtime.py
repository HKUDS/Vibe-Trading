"""Compatibility alias for src.run_store.runtime."""

import sys

from src.run_store import runtime as _impl

sys.modules[__name__] = _impl
