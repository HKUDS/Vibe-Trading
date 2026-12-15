"""Atomic, private publishing for credential-bearing broker settings."""

import json
import os
import stat
from pathlib import Path

import pytest

from src.trading.connectors import _shared


def test_publish_private_even_when_replacing_permissive_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text("{}")
    path.chmod(0o644)
    replace = os.replace

    def checked(source, target):
        if os.name == "posix":
            assert stat.S_IMODE(Path(source).stat().st_mode) == 0o600
        assert Path(source).parent == target.parent
        replace(source, target)

    monkeypatch.setattr(os, "replace", checked)
    assert _shared.save_private_config(path, {"label": "模拟"}) == path
    assert json.loads(path.read_text()) == {"label": "模拟"}

    def fail(*args):
        raise OSError("cannot publish")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        _shared.save_private_config(path, {"label": "changed"})
    assert json.loads(path.read_text()) == {"label": "模拟"}
    assert list(tmp_path.iterdir()) == [path]
