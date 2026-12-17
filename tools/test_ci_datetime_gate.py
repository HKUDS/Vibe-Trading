"""Timezone gate regressions for real calls, nested expressions and source text."""

from pathlib import Path

import pytest

from ci_datetime_gate import main, violations


@pytest.mark.parametrize("call", [
    "datetime.now(timezone.utc)",
    "datetime.now(tz=timezone.utc)",
    'datetime.now(ZoneInfo("Asia/Kolkata")).date()',
    'datetime.now(tz=ZoneInfo("Asia/Kolkata"))',
    'datetime.now(\n    tz=ZoneInfo("Asia/Kolkata"),\n)',
    "datetime.now(\n    timezone.utc,\n)",
    'datetime.datetime.now(zoneinfo.ZoneInfo("Asia/Kolkata"))',
    "datetime.datetime.now(datetime.timezone.utc)",
    "import datetime as dt\ndt.datetime.now(dt.timezone.utc)",
    "from datetime import datetime as local_datetime, timezone as local_timezone\nlocal_datetime.now(local_timezone.utc)",
])
def test_explicit_timezones_pass(call):
    assert violations(call) == []


@pytest.mark.parametrize("call", [
    "datetime.utcnow()",
    "datetime.utcnow().replace(tzinfo=timezone.utc)",
    "datetime.now()",
    "datetime.now(None)",
    "datetime.now(tz=None)",
    "datetime.now(\n    tz=None,\n)",
    "datetime.now()  # timezone.utc",
    "datetime.now(tz=None)  # datetime.now(timezone.utc)",
    "datetime.now(tz=maybe_none)",
    "datetime.now(tz=timezone.utc if False else None)",
    "datetime.now(None, tz=timezone.utc)",
    'datetime.now(ZoneInfo(""))',
    "datetime.datetime.now()",
    "datetime.datetime.utcnow()",
    "dt.datetime.now()",
    "dt.datetime.utcnow()",
    "local_datetime.now()",
    "local_datetime.utcnow()",
])
def test_deprecated_or_unconfirmed_timezones_fail(call):
    findings = violations(call)
    assert len(findings) == 1
    assert findings[0][0] == 1


def test_comments_and_strings_do_not_report_calls():
    source = '# datetime.utcnow()\n"datetime.now()"\nvalue = """datetime.now(None)"""\n'
    assert violations(source) == []


def test_reports_only_selected_files_and_fails_on_unreadable_source(tmp_path: Path, capsys):
    safe = tmp_path / "selected.py"
    safe.write_text("datetime.now(timezone.utc)")
    unsafe = tmp_path / "unselected.py"
    unsafe.write_text("datetime.now()")
    assert main([str(safe)]) == 0
    assert main([str(unsafe)]) == 1
    assert f"{unsafe}:1:" in capsys.readouterr().out
    assert main([str(tmp_path / "missing.py")]) == 1


def test_syntax_error_fails_check(tmp_path: Path):
    source = tmp_path / "invalid.py"
    source.write_text("datetime.now(")
    assert main([str(source)]) == 1
