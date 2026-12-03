"""Research Lab text I/O states UTF-8 instead of inheriting the host locale.

``Path.read_text()``/``write_text()`` default to the locale codec. On a
Chinese Windows host that is GBK, while the Research Lab writes its job
records, manifests and trial configs as UTF-8 (and the backtest runner reads
``config.json`` as UTF-8). The mismatch crashes job polling or silently hides
runs from the catalog as soon as a name or parameter contains non-ASCII text.
"""

from __future__ import annotations

import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "research_lab"


def _text_io_calls(source: str) -> list[tuple[str, ast.Call]]:
    calls = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"read_text", "write_text"}:
                calls.append((node.func.attr, node))
    return calls


def test_research_lab_text_io_declares_utf8() -> None:
    modules = sorted(SOURCE.glob("*.py"))
    assert modules

    offenders = []
    for path in modules:
        for method, call in _text_io_calls(path.read_text(encoding="utf-8")):
            encoding = next(
                (kw.value for kw in call.keywords if kw.arg == "encoding"), None
            )
            if not (isinstance(encoding, ast.Constant) and encoding.value == "utf-8"):
                offenders.append(f"{path.name}:{call.lineno} {method}")

    assert not offenders, (
        "Research Lab text I/O must pass encoding='utf-8': " + ", ".join(offenders)
    )
