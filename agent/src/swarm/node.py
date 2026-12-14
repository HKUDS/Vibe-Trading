"""Compatibility alias for src.run_store.node."""

import sys

from src.run_store import node as _impl

sys.modules[__name__] = _impl
