"""Compatibility alias for src.run_store.store."""

import sys

from src.run_store import store as _impl

sys.modules[__name__] = _impl
