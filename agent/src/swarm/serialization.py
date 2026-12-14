"""Compatibility alias for src.run_store.serialization."""

import sys

from src.run_store import serialization as _impl

sys.modules[__name__] = _impl
