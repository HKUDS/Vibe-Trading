"""Shared local connector operations without broker network access."""

import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any


def save_private_config(path: Path, config: Any) -> Path:
    """Publish a complete, owner-only broker configuration atomically.

    Args:
        path: Broker configuration file.
        config: Broker settings dataclass or selected fields.

    Returns:
        The published path.

    Raises:
        OSError: If creating, syncing or replacing the file fails.
    """
    payload = json.dumps(config if isinstance(config, dict) else asdict(config), indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path
