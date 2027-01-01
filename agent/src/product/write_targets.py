"""Record the model that produced each file."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Mapping

from src.tools._arguments import normalize_tool_run_dir
from src.tools.path_utils import FileRoots

logger = logging.getLogger(__name__)


def record_written_target(
    arguments: Mapping[str, Any],
    *,
    roots: FileRoots,
    written_files: set[str],
    run_dir: str | None,
    llm_runtime: Any,
    active_model_id: str | None,
    active_model_source: str,
) -> None:
    """Remember a file written by write_file or edit_file and record strategy provenance.

    Args:
        arguments: Tool arguments containing path or file_path and optionally a run_dir.
        roots: Authorized file roots used to validate a separate adaptation run.
        written_files: Set to update with the case-folded target path.
        run_dir: Active directory used as the default for tool calls and for model provenance.
        llm_runtime: Runtime snapshot supplying the provider for strategy provenance.
        active_model_id: Model identifier to record for this write, if available.
        active_model_source: Label for the source of the recorded model identifier.
    """
    raw = arguments.get("path") or arguments.get("file_path")
    if not raw:
        return
    p = Path(str(raw))
    if not p.is_absolute():
        call_dir = normalize_tool_run_dir(dict(arguments), run_dir).get("run_dir")
        if call_dir:
            p = Path(str(call_dir)).expanduser() / p
    try:
        resolved = p.resolve()
        written_files.add(str(resolved).casefold())
    except (OSError, ValueError):
        resolved = p
        written_files.add(str(p).casefold())

    if not run_dir:
        return
    run_root = Path(run_dir).resolve()
    try:
        relative = resolved.relative_to(run_root).as_posix()
    except ValueError:
        relative = ""
    if relative not in {"config.json", "code/signal_engine.py"}:
        # Use the prepared adaptation run’s own config to verify its identity.
        candidate = resolved.parent.parent if resolved.name == "signal_engine.py" and resolved.parent.name == "code" else resolved.parent
        if resolved.name not in {"config.json", "signal_engine.py"}:
            return
        try:
            from src.tools.path_utils import safe_run_dir

            candidate = safe_run_dir(str(candidate), roots=roots)
            config = json.loads((candidate / "config.json").read_text(encoding="utf-8"))
            token = config["strategy_adaptation"]["token"]
            if not isinstance(token, str) or candidate.name != f"adaptation-{token}":
                return
            relative = resolved.relative_to(candidate).as_posix()
            if relative not in {"config.json", "code/signal_engine.py"}:
                return
            run_root = candidate
        except (OSError, ValueError, KeyError, TypeError):
            return

    metadata_path = run_root / "strategy_provenance.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        files = {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(
            "Could not read strategy model provenance; update skipped: %s",
            exc,
        )
        return
    else:
        if not isinstance(metadata, dict):
            logger.warning("Invalid strategy model provenance; update skipped.")
            return
        files = metadata.get("files", {})
        if not isinstance(files, dict):
            logger.warning("Invalid strategy model provenance files; update skipped.")
            return
    files[relative] = {
        "provider": llm_runtime.provider or None,
        "model_id": active_model_id or None,
        "model_source": active_model_source,
    }
    try:
        metadata_path.write_text(
            json.dumps({"files": files}, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("Could not write strategy model provenance: %s", exc)


class WriteTargetState:
    """Own the per-run set of files written by the model.

    Args:
        memory: Workspace state supplying the current run directory.
        runtime: Model settings used for write provenance.
        model_source: Initial source label for the configured model.
        registry: Tool registry supplying authorized file roots.
    """

    def __init__(self, memory, runtime, model_source, *, registry) -> None:
        self.registry = registry
        self.memory = memory
        self.runtime = runtime
        self.active_model_id = runtime.configured_model
        self.active_model_source = model_source
        self.written_files: set[str] = set()

    def reset(self) -> None:
        """Clear the target ledger for a new run."""
        self.written_files = set()

    def record(self, arguments: Mapping[str, Any]) -> None:
        """Record a write and its model provenance.

        Args:
            arguments: Successful write or edit arguments containing a path or file_path.
        """
        record_written_target(
            arguments,
            written_files=self.written_files,
            run_dir=self.memory.run_dir,
            llm_runtime=self.runtime,
            active_model_id=self.active_model_id,
            active_model_source=self.active_model_source,
            roots=self.registry.policy.file_roots,
        )
