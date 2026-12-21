"""The alpha library builder must not write outside its output directory."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "wiki" / "scripts"))

import build_alpha_library as builder  # noqa: E402


@pytest.mark.parametrize(
    "zoo_id", ["../escape", "/tmp/escape", "..", "a/b", "Upper", "", None, 5, "ok\n"]
)
def test_bad_zoo_id_is_rejected_before_any_change(
    tmp_path: Path, zoo_id: object
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"zoos": [{"zoo_id": zoo_id, "alphas": []}]}), encoding="utf-8"
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "keep.txt").write_text("keep", encoding="utf-8")

    rc = builder.main(
        ["--manifest", str(manifest), "--output-dir", str(out_dir), "--clean"]
    )

    assert rc == 1
    assert (out_dir / "keep.txt").exists()
    assert not (tmp_path / "escape").exists()


def test_symlinked_zoo_directory_is_rejected(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (tmp_path / "elsewhere").mkdir()
    try:
        (out_dir / "zoo").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    with pytest.raises(ValueError):
        builder._zoo_dir(out_dir, "zoo")
