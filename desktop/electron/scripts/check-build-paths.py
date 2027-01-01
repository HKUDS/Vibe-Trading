"""Reject local build paths in a staged Unix runtime or macOS app."""

import os
from pathlib import Path
import sys


def check_paths(root: Path) -> None:
    """Check file contents and symlink targets without following symlinks.

    Args:
        root: Existing staged runtime or app directory.

    Raises:
        ValueError: The directory is missing or contains a private build path.
    """
    if not root.is_dir():
        raise ValueError("Missing staged directory")
    repo = Path(__file__).resolve().parents[3]
    prefixes = {os.fsencode(path) for path in (Path.home(), repo, repo.resolve())
                if path.is_absolute() and path != Path(path.anchor)}
    for path in root.rglob("*"):
        if path.is_symlink():
            data = os.fsencode(os.readlink(path))
        elif path.is_file():
            data = path.read_bytes()
        else:
            continue
        if any(prefix in data for prefix in prefixes):
            raise ValueError(f"Local build path in {path.relative_to(root)}")


if __name__ == "__main__":
    check_paths(Path(sys.argv[1]))
