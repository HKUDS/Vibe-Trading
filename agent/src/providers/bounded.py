"""Seam for providers that Desk admits per request without an HTTP transport hook."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Protocol, runtime_checkable


@runtime_checkable
class AdmissionScoped(Protocol):
    """A provider that approves each request through ``admit(request_bytes, output_tokens)`` before sending it.

    Inside one ``admitted`` scope the provider sends at most one request and raises on a second
    attempt. Leaving the scope without having admitted a request raises, so an output can never
    be returned unbudgeted.
    """

    def admitted(self, admit: Callable[[int, int], None]) -> AbstractContextManager[None]:
        """Route this scope's single request through ``admit``."""
