"""edit_file contract: old_text must match exactly once unless replace_all is set."""

from __future__ import annotations

from src.tools.path_utils import FileRoots
from src.config.accessor import get_env_config


import json
from pathlib import Path

import pytest

from src.tools.edit_file_tool import EditFileTool


@pytest.fixture()
def run_dir(tmp_path: Path, monkeypatch) -> Path:
    """A run directory registered as an allowed run root."""
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    return tmp_path


def _edit(run_dir: Path, **kwargs) -> dict:
    """Run edit_file against ``notes.md`` in ``run_dir`` and parse the envelope."""
    return json.loads(EditFileTool(roots=FileRoots.from_config(get_env_config().api)).execute(path="notes.md", run_dir=str(run_dir), **kwargs))


def _write(run_dir: Path, text: str) -> Path:
    target = run_dir / "notes.md"
    target.write_text(text, encoding="utf-8")
    return target


def test_unique_match_is_replaced(run_dir: Path) -> None:
    target = _write(run_dir, "alpha beta gamma")

    body = _edit(run_dir, old_text="beta", new_text="BETA")

    assert body["status"] == "ok"
    assert body["replacements"] == 1
    assert target.read_text(encoding="utf-8") == "alpha BETA gamma"


def test_zero_matches_is_the_existing_error(run_dir: Path) -> None:
    target = _write(run_dir, "alpha beta")

    body = _edit(run_dir, old_text="delta", new_text="x")

    assert body["status"] == "error"
    assert "old_text not found in notes.md" in body["error"]
    assert target.read_text(encoding="utf-8") == "alpha beta"


def test_multiple_matches_without_replace_all_is_refused_and_file_unchanged(run_dir: Path) -> None:
    target = _write(run_dir, "x = 1\ny = 1\nz = 1\n")

    body = _edit(run_dir, old_text="= 1", new_text="= 2")

    assert body["status"] == "error"
    assert "3" in body["error"]
    assert "replace_all" in body["error"]
    assert "context" in body["error"]
    assert target.read_text(encoding="utf-8") == "x = 1\ny = 1\nz = 1\n"


@pytest.mark.parametrize(
    ("text", "old_text"),
    [("aaa", "aa"), ("    \n    \n    \n", "    \n    \n")],
    ids=["letters", "repeated-indented-blank-lines"],
)
def test_overlapping_matches_are_ambiguous_and_refused(run_dir: Path, text: str, old_text: str) -> None:
    # Two start offsets, one non-overlapping occurrence: str.count says 1.
    target = _write(run_dir, text)

    body = _edit(run_dir, old_text=old_text, new_text="X")

    assert body["status"] == "error"
    assert "2 places" in body["error"]
    assert target.read_text(encoding="utf-8") == text


def test_replace_all_on_overlapping_matches_replaces_left_to_right(run_dir: Path) -> None:
    target = _write(run_dir, "aaaa")

    body = _edit(run_dir, old_text="aa", new_text="b", replace_all=True)

    assert body["status"] == "ok"
    assert body["replacements"] == 2
    assert target.read_text(encoding="utf-8") == "bb"


def test_line_endings_outside_the_edit_are_kept_byte_for_byte(run_dir: Path) -> None:
    target = run_dir / "notes.md"
    target.write_bytes(b"line1\r\nline2\r\nline3\n")

    body = _edit(run_dir, old_text="line1\r\nline2", new_text="LINE1\r\nline2")

    assert body["status"] == "ok"
    assert target.read_bytes() == b"LINE1\r\nline2\r\nline3\n"


def test_multiple_matches_with_replace_all_replaces_every_one_and_reports_count(run_dir: Path) -> None:
    target = _write(run_dir, "x = 1\ny = 1\nz = 1\n")

    body = _edit(run_dir, old_text="= 1", new_text="= 2", replace_all=True)

    assert body["status"] == "ok"
    assert body["replacements"] == 3
    assert "3" in body["message"]
    assert target.read_text(encoding="utf-8") == "x = 2\ny = 2\nz = 2\n"


def test_replace_all_with_a_single_match_still_works(run_dir: Path) -> None:
    target = _write(run_dir, "only once")

    body = _edit(run_dir, old_text="once", new_text="twice", replace_all=True)

    assert body["status"] == "ok"
    assert body["replacements"] == 1
    assert target.read_text(encoding="utf-8") == "only twice"


def test_replace_all_with_zero_matches_is_still_an_error(run_dir: Path) -> None:
    target = _write(run_dir, "alpha")

    body = _edit(run_dir, old_text="beta", new_text="x", replace_all=True)

    assert body["status"] == "error"
    assert target.read_text(encoding="utf-8") == "alpha"


def test_identical_old_and_new_text_is_an_error_not_a_noop(run_dir: Path) -> None:
    target = _write(run_dir, "alpha beta")

    body = _edit(run_dir, old_text="beta", new_text="beta")

    assert body["status"] == "error"
    assert "identical" in body["error"]
    assert target.read_text(encoding="utf-8") == "alpha beta"


def test_empty_old_text_is_an_error(run_dir: Path) -> None:
    target = _write(run_dir, "alpha")

    body = _edit(run_dir, old_text="", new_text="prefix-")

    assert body["status"] == "error"
    assert "empty" in body["error"]
    assert target.read_text(encoding="utf-8") == "alpha"


@pytest.mark.parametrize("value", ["false", "true", 1, None])
def test_non_boolean_replace_all_is_refused(run_dir: Path, value) -> None:
    """A string "false" is truthy in Python; it must not silently mean replace-all."""
    target = _write(run_dir, "a a")

    body = _edit(run_dir, old_text="a", new_text="b", replace_all=value)

    assert body["status"] == "error"
    assert "replace_all" in body["error"]
    assert target.read_text(encoding="utf-8") == "a a"


def test_schema_declares_replace_all_as_optional_boolean() -> None:
    schema = EditFileTool.parameters

    assert schema["properties"]["replace_all"]["type"] == "boolean"
    assert "replace_all" not in schema["required"]
    assert "first occurrence" not in EditFileTool.description


def test_path_outside_roots_is_still_refused(run_dir: Path, tmp_path_factory) -> None:
    outside = tmp_path_factory.mktemp("outside") / "secret.md"
    outside.write_text("keep keep", encoding="utf-8")

    raw = EditFileTool(roots=FileRoots.from_config(get_env_config().api)).execute(
        path=str(outside), old_text="keep", new_text="gone", replace_all=True, run_dir=str(run_dir)
    )
    body = json.loads(raw)

    assert body["status"] == "error"
    assert outside.read_text(encoding="utf-8") == "keep keep"


def test_missing_file_is_still_reported(run_dir: Path) -> None:
    body = _edit(run_dir, old_text="a", new_text="b")

    assert body["status"] == "error"
    assert "File not found" in body["error"]


def test_copy_preserves_source_and_line_endings_and_emits_verifiable_receipt(run_dir):
    import hashlib

    source = run_dir / "notes.md"
    original = b"# Original\r\nsource-pin: wrong\r\nUnknown unit\n"
    source.write_bytes(original)
    result = _edit(run_dir, old_text="source-pin: wrong", new_text="source-pin: verified", output_path="checked.md")
    expected = original.replace(b"source-pin: wrong", b"source-pin: verified")
    assert result["status"] == "ok" and result["copied"] is True
    assert source.read_bytes() == original
    assert (run_dir / "checked.md").read_bytes() == expected
    assert result["output_sha256"] == hashlib.sha256(expected).hexdigest()
    assert result["bytes_written"] == len(expected) and result["requested_path"] == "checked.md"
    result2 = json.loads(EditFileTool(roots=FileRoots.from_config(get_env_config().api)).execute(
        path="checked.md", run_dir=str(run_dir), old_text="Unknown unit", new_text="Unit remains unknown"))
    assert result2["copied"] is False and result2["output_sha256"] != result["output_sha256"]
    assert source.read_bytes() == original


@pytest.mark.parametrize("old,new,target", [("missing", "x", "new.md"), ("a", "b", "new.md"),
                                          ("a a", "b", "new.pdf"), ("a a", "b", "notes.md")])
def test_copy_validation_leaves_no_target_or_source_change(run_dir, old, new, target):
    source = _write(run_dir, "a a")
    result = _edit(run_dir, old_text=old, new_text=new, output_path=target)
    assert result["status"] == "error"
    assert source.read_text() == "a a"
    if target != "notes.md":
        assert not (run_dir / target).exists()


def test_copy_rejects_existing_target_and_source_hardlinks(run_dir):
    source = _write(run_dir, "keep")
    target = run_dir / "checked.md"
    target.write_text("other writer")
    assert _edit(run_dir, old_text="keep", new_text="changed", output_path="checked.md")["status"] == "error"
    assert target.read_text() == "other writer"
    (run_dir / "hardlink.md").hardlink_to(source)
    assert _edit(run_dir, old_text="keep", new_text="changed", output_path="fresh.md")["status"] == "error"
    assert not (run_dir / "fresh.md").exists() and source.read_text() == "keep"


def test_copy_rejects_linked_paths_and_outside_roots(run_dir, tmp_path_factory):
    source = _write(run_dir, "keep")
    (run_dir / "alias").symlink_to(run_dir, target_is_directory=True)
    (run_dir / "linked.md").symlink_to(source)
    tool = EditFileTool(roots=FileRoots.from_config(get_env_config().api))
    for path, dest in [("alias/notes.md", "new.md"), ("notes.md", "alias/new.md"), ("linked.md", "new.md")]:
        result = json.loads(tool.execute(path=path, output_path=dest, old_text="keep", new_text="changed",
                                         run_dir=str(run_dir)))
        assert result["status"] == "error"
    outside = tmp_path_factory.mktemp("copy-outside") / "new.md"
    assert _edit(run_dir, old_text="keep", new_text="changed", output_path=str(outside))["status"] == "error"
    assert not outside.exists() and source.read_text() == "keep"


@pytest.mark.parametrize("original,replacement", [("password=private-value keep", "changed"),
                                                 ("keep", "api_key=private-value"), ("keep", "x\x00y")])
def test_copy_never_duplicates_or_creates_credentials_or_binary_text(run_dir, original, replacement):
    source = _write(run_dir, original)
    result = _edit(run_dir, old_text="keep", new_text=replacement, output_path="checked.md")
    assert result["status"] == "error" and not (run_dir / "checked.md").exists()
    assert source.read_text() == original


def test_copy_exclusive_create_preserves_a_concurrent_target(run_dir, monkeypatch):
    from src.tools import edit_file_tool

    source = _write(run_dir, "keep")
    original_parent = edit_file_tool._parent_fd
    target = run_dir / "checked.md"

    def concurrent_writer(path, *, create=False):
        if create:
            target.write_text("another owner")
        return original_parent(path, create=create)

    monkeypatch.setattr(edit_file_tool, "_parent_fd", concurrent_writer)
    assert _edit(run_dir, old_text="keep", new_text="changed", output_path="checked.md")["status"] == "error"
    assert target.read_text() == "another owner" and source.read_text() == "keep"


def test_copy_refuses_credential_named_paths_even_with_benign_text(run_dir):
    tool = EditFileTool(roots=FileRoots.from_config(get_env_config().api))
    (run_dir / ".env").write_text("keep")
    _write(run_dir, "keep")
    for src, dest in [(".env", "env-copy"), ("notes.md", "api_key.md")]:
        result = json.loads(tool.execute(path=src, old_text="keep", new_text="changed", output_path=dest,
                                         run_dir=str(run_dir)))
        assert result["status"] == "error" and not (run_dir / dest).exists()


def test_copy_rejects_fifo_without_blocking(run_dir, monkeypatch):
    import os

    source = run_dir / "notes.md"
    os.mkfifo(source)
    original_open = os.open

    def checked_open(path, flags, *args, **kwargs):
        if path == "notes.md":
            assert flags & os.O_NONBLOCK, "FIFO source must not be opened in blocking mode"
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", checked_open)
    monkeypatch.setattr(os, "supports_dir_fd", {*os.supports_dir_fd, checked_open})
    result = _edit(run_dir, old_text="keep", new_text="changed", output_path="checked.md")
    assert result["status"] == "error" and "regular" in result["error"]
    assert not (run_dir / "checked.md").exists()


def test_copy_reports_missing_platform_guards_without_disabling_ordinary_edits(run_dir, monkeypatch):
    import os

    source = _write(run_dir, "keep")
    monkeypatch.delattr(os, "O_NOFOLLOW")
    result = _edit(run_dir, old_text="keep", new_text="changed", output_path="checked.md")
    assert result["status"] == "error" and "platform" in result["error"]
    assert not (run_dir / "checked.md").exists() and source.read_text() == "keep"
    assert _edit(run_dir, old_text="keep", new_text="changed")["status"] == "ok"


def test_copy_normalizes_only_the_verified_host_run_root(run_dir):
    root = run_dir / "real"
    root.mkdir()
    (root / "notes.md").write_text("keep")
    alias = run_dir / "host-root"
    alias.symlink_to(root, target_is_directory=True)
    tool = EditFileTool(roots=FileRoots.from_config(get_env_config().api))
    result = json.loads(tool.execute(path="notes.md", run_dir=str(alias), old_text="keep", new_text="changed",
                                     output_path="checked.md"))
    assert result["status"] == "ok" and (root / "checked.md").read_text() == "changed"
    denied = json.loads(tool.execute(path=str(alias / "notes.md"), run_dir=str(root), old_text="keep", new_text="changed",
                                     output_path="other.md"))
    assert denied["status"] == "error" and not (root / "other.md").exists()


def test_wrong_edit_keys_return_actionable_error_without_writing(run_dir):
    path = _write(run_dir, "untouched")
    result = json.loads(EditFileTool(roots=FileRoots.from_config(get_env_config().api)).execute(
        run_dir=str(run_dir), file_path="notes.md", old_string="untouched", new_string="changed"))
    assert result["status"] == "error" and "path, old_text and new_text" in result["error"]
    assert path.read_text() == "untouched"
