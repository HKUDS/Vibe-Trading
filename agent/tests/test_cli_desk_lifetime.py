"""A CLI-created Desk can continue scheduling after the agent's reply finishes."""

import subprocess
import sys
import textwrap
from threading import Event, Thread
from time import monotonic

import pytest

from cli.commands.execution import _with_cli_desk_lifetime


@pytest.mark.parametrize("guarded", [True, False])
def test_cli_drain_precedes_python_executor_shutdown(tmp_path, guarded):
    output = tmp_path / "finished"
    source = textwrap.dedent(f"""
        from cli.commands.execution import _with_cli_desk_lifetime
        from threading import Thread
        from concurrent.futures import ThreadPoolExecutor
        from time import sleep
        from pathlib import Path
        def work():
            sleep(.08)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(lambda: Path({str(output)!r}).write_text('complete')).result()
        def command():
            Thread(target=work,name='desk-lead-'+('a'*32),daemon=False).start()
        call=_with_cli_desk_lifetime(command) if {guarded!r} else command
        call()
    """)
    result = subprocess.run([sys.executable, "-c", source], capture_output=True, text=True, timeout=15)
    if guarded:
        assert output.read_text() == "complete"
        assert "interpreter shutdown" not in result.stderr
    else:
        assert not output.exists()
        assert "cannot schedule new futures after interpreter shutdown" in result.stderr


def test_cli_drain_leaves_a_preexisting_lead_alone():
    release = Event()
    prior = Thread(target=lambda: release.wait(5), name="desk-lead-" + ("b" * 32), daemon=False)
    prior.start()
    try:

        @_with_cli_desk_lifetime
        def command():
            return 7

        start = monotonic()
        assert command() == 7
        assert monotonic() - start < 1
        assert prior.is_alive()
    finally:
        release.set()
        prior.join()


def test_cancel_targets_only_a_lead_created_by_this_command(monkeypatch):
    release_old, release_new = Event(), Event()
    old = Thread(target=lambda: release_old.wait(5), name="desk-lead-" + ("c" * 32), daemon=False)
    old.start()
    cancelled = []

    def cancel(run_id):
        cancelled.append(run_id)
        release_new.set()
        return True

    monkeypatch.setattr("src.desk.lead.cancel_desk_run", cancel)

    @_with_cli_desk_lifetime
    def command():
        Thread(target=lambda: release_new.wait(5), name="desk-lead-" + ("d" * 32), daemon=False).start()
        raise KeyboardInterrupt()

    try:
        with pytest.raises(KeyboardInterrupt):
            command()
        assert cancelled == ["d" * 32]
        assert old.is_alive()
    finally:
        release_old.set()
        release_new.set()
        old.join()
