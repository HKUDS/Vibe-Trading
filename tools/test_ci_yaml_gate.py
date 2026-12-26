"""Tests for tools/ci_yaml_gate.py."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ci_yaml_gate import find_unsafe_yaml, main


@pytest.mark.parametrize(
    "source",
    [
        "import yaml\nyaml.load(s)\n",
        "import yaml\nyaml.load_all(s)\n",
        "import yaml\nyaml.unsafe_load(s)\n",
        "import yaml\nyaml.full_load(s)\n",
        "import yaml as y\ny.load(s)\n",
        "from yaml import load as parse\nparse(s)\n",
        "from yaml import unsafe_load\nunsafe_load(s)\n",
        "from yaml import *\n",
        "import yaml\nyaml.load(s, Loader=yaml.Loader)  # safe_load\n",
        "import yaml\nloader = yaml.load\n",
    ],
)
def test_unsafe_forms_are_flagged(source: str) -> None:
    assert find_unsafe_yaml(source)


@pytest.mark.parametrize(
    "source",
    [
        "import yaml\nyaml.safe_load(s)\n",
        "import yaml\nyaml.load(s, Loader=yaml.SafeLoader)\n",
        "import yaml\nyaml.load(s, yaml.CSafeLoader)\n",
        "# yaml.load(s)\nx = 'yaml.load('\n",
        "import json\njson.load(f)\n",
    ],
)
def test_safe_forms_pass(source: str) -> None:
    assert find_unsafe_yaml(source) == []


@pytest.mark.parametrize(
    "source", ["def broken(:\n", "import yaml\nyaml.unsafe_load(s)\n"]
)
def test_main_fails_on_syntax_error_and_findings(tmp_path: Path, source: str) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "bad.py").write_text(source, encoding="utf-8")
    assert main(tmp_path) == 1


def test_main_fails_without_git(tmp_path: Path) -> None:
    assert main(tmp_path / "missing") == 2
