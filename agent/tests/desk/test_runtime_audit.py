"""Retain the classic executor's cancellation race regression."""

from datetime import datetime, timezone

from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy
from src.swarm.models import RunStatus


def test_classic_completion_event_reads_store_cancellation(isolated, monkeypatch):
    """Publish the status Store committed when an external process cancels first."""
    import os
    import subprocess
    import sys
    from threading import Event

    from src.swarm.models import SwarmRun
    from src.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(store=isolated, policy=ToolPolicy.from_config(get_env_config()))
    run = SwarmRun(id="classic-terminal-race", preset_name="test", created_at=datetime.now(timezone.utc).isoformat())
    isolated.create_run(run)
    persist = isolated.update_run

    def cancel_then_commit(candidate):
        if candidate.status is RunStatus.completed:
            result = subprocess.run([
                sys.executable, "-c",
                "from pathlib import Path; import sys; from src.swarm.store import SwarmStore; "
                "print(SwarmStore(Path(sys.argv[1])).request_cancel(sys.argv[2]))",
                str(isolated.base_dir), run.id,
            ], check=True, text=True, capture_output=True, timeout=10, env={**os.environ, "PYTHONPATH": "agent"})
            assert result.stdout.strip() == "True"
        return persist(candidate)

    monkeypatch.setattr(isolated, "update_run", cancel_then_commit)
    runtime._execute_run(run, Event())
    stored = isolated.load_run(run.id)
    assert stored.status is run.status is RunStatus.cancelled
    event = isolated.read_events(run.id)[-1]
    assert event.type == "run_completed"
    assert event.data == {"status": stored.status.value, "report_is_partial": True, "final_report": stored.final_report}
