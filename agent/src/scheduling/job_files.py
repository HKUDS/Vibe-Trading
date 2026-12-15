"""Durability and envelope validation for scheduled job stores."""

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


def extract_jobs(envelope: object) -> list[dict]:
    """Validate the envelope shape and return its raw job dicts.

    Args:
        envelope: The parsed top-level JSON value.

    Returns:
        The list of raw job dicts.

    Raises:
        ValueError: If the envelope shape is unrecognized.
    """
    if not isinstance(envelope, dict):
        raise ValueError("store root is not a JSON object")
    jobs = envelope.get("jobs")
    if not isinstance(jobs, list):
        raise ValueError("store 'jobs' is missing or not a list")
    if not all(isinstance(item, dict) for item in jobs):
        raise ValueError("store 'jobs' contains a non-object entry")
    return jobs


def fsync_dir(directory: Path) -> None:
    """Fsync a directory fd so a contained ``os.replace`` is durable.

    On platforms where opening a directory for fsync is unsupported (some
    Windows builds), this is a best-effort no-op: ``os.replace`` is already
    atomic there, only the rename's durability window differs.

    Args:
        directory: The directory whose entry was just renamed.
    """
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        logger.debug("parent-dir fsync unsupported on %s", directory, exc_info=True)
    finally:
        os.close(dir_fd)
