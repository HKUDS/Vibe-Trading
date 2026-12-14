"""Compatibility alias for src.run_store.delivery."""

import sys

from src.run_store import delivery as _impl

sys.modules[__name__] = _impl
