"""Streaming hashes of exact artifact bytes."""

import hashlib
from pathlib import Path


def file_sha256(path: Path) -> str:
    """Hash a file without loading the entire artifact into memory.

    Args:
        path: Path to a readable file.

    Returns:
        Lowercase SHA-256 hex digest.

    Raises:
        OSError: If the file cannot be opened or read.
    """
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
