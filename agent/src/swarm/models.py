"""Compatibility alias for src.run_store.models."""

import sys

from src.run_store import models as _impl

sys.modules[__name__] = _impl
