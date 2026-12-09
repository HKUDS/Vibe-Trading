"""Research Lab reads and writes its job files as UTF-8 on any host locale.

On a Chinese Windows host the locale codec is GBK, so a job whose request
held non-ASCII text was written UTF-8 and then failed to read back (#2495).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "research_lab"


def _text_io_calls():
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"read_text", "write_text"}
            ):
                yield f"{path.name}:{node.lineno}", node


@pytest.mark.parametrize("site,node", list(_text_io_calls()), ids=lambda v: v if isinstance(v, str) else "")
def test_every_text_read_and_write_names_utf8(site, node):
    encodings = [kw.value for kw in node.keywords if kw.arg == "encoding"]
    assert encodings and isinstance(encodings[0], ast.Constant) and encodings[0].value == "utf-8", site
