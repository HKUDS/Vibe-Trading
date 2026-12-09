"""Run references that survive a moved runtime root.

A run is stored as ``(root kind, relative path)`` instead of an absolute
path, because there are several run roots and an absolute path breaks when
Docker or ``VIBE_TRADING_HOME`` moves the runtime root. A run is never copied
and never records its project; the reverse lookup comes from the index.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from src.config.accessor import get_env_config
from src.tools.path_utils import FileRoots, _agent_root, _configured_roots

ABSOLUTE = "abs"


@dataclass(frozen=True)
class RunRef:
    """A run directory named relative to one of the known run roots.

    Attributes:
        root: Root kind (``runs``, ``swarm``, ``shadow`` ...) or ``abs``.
        path: Path relative to that root, POSIX-style; absolute for ``abs``.
        unrooted: True when the path sat under no known or configured root.
    """

    root: str
    path: str
    unrooted: bool = False

    def to_dict(self) -> dict[str, object]:
        """Return the JSON form stored in edges and benches.

        Returns:
            Mapping with ``root``, ``path`` and, if set, ``unrooted``.
        """
        payload: dict[str, object] = {"root": self.root, "path": self.path}
        if self.unrooted:
            payload["unrooted"] = True
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "RunRef":
        """Build a reference from its JSON form.

        Args:
            data: Mapping with ``root`` and ``path``.

        Returns:
            The reference.
        """
        return cls(str(data["root"]), str(data["path"]), bool(data.get("unrooted", False)))


def _roots(file_roots: FileRoots | None = None) -> list[tuple[str, Path]]:
    roots = file_roots or FileRoots.from_config(get_env_config().api)
    home_vt = roots.home / ".vibe-trading"
    agent = _agent_root()
    named = [
        ("runs", roots.runtime_root / "runs"),
        ("swarm", roots.swarm_runs_root),
        ("shadow", roots.runtime_root / "shadow_runs"),
        ("home_runs", home_vt / "runs"),
        ("home_shadow", home_vt / "shadow_runs"),
        ("agent_runs", agent / "runs"),
        ("agent_swarm", agent / ".swarm" / "runs"),
        ("cwd_runs", roots.cwd / "runs"),
    ]
    return [(kind, path.expanduser().resolve()) for kind, path in named]


def to_ref(run_dir: str | Path, *, file_roots: FileRoots | None = None) -> RunRef:
    """Name a run directory relative to the deepest known root holding it.

    Args:
        run_dir: Absolute or ``~`` path of the run.
        file_roots: Root configuration; read from the environment when None.

    Returns:
        A rooted reference, an ``abs`` one for a configured run root, or an
        ``abs`` one flagged ``unrooted`` when no root holds it.
    """
    path = Path(run_dir).expanduser().resolve()
    best: tuple[str, Path] | None = None
    for kind, root in _roots(file_roots):
        if path == root or root in path.parents:
            if best is None or len(root.parts) > len(best[1].parts):
                best = (kind, root)
    if best is not None:
        return RunRef(best[0], path.relative_to(best[1]).as_posix() or ".")
    roots = file_roots or FileRoots.from_config(get_env_config().api)
    configured = any(path == root or root in path.parents for root in _configured_roots(roots.runs))
    return RunRef(ABSOLUTE, str(path), unrooted=not configured)


def resolve(ref: RunRef, *, file_roots: FileRoots | None = None) -> Path:
    """Turn a reference back into an absolute path under today's roots.

    Args:
        ref: Stored reference.
        file_roots: Root configuration; read from the environment when None.

    Returns:
        The absolute path; it may not exist any more.

    Raises:
        ValueError: If the root kind is unknown or the relative path escapes it.
    """
    if ref.root == ABSOLUTE:
        return Path(ref.path)
    roots = dict(_roots(file_roots))
    if ref.root not in roots:
        raise ValueError(f"unknown run root kind: {ref.root!r}")
    base = roots[ref.root]
    path = (base / ref.path).resolve()
    if path != base and base not in path.parents:
        raise ValueError(f"run reference escapes its root: {ref.path!r}")
    return path
