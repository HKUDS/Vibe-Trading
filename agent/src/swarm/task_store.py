"""Compatibility alias for src.run_store.task_store."""

import sys

from src.run_store import task_store as _impl

sys.modules[__name__] = _impl
