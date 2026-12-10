"""Freeze locally supplied point-in-time evidence and replay exact tool requests."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import yaml


TASKS_PATH = Path(__file__).with_name("tasks.yaml")
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, value):
    """Publish a whole JSON file with an atomic replace on the same filesystem."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as file:
        staged = Path(file.name)
        try:
            file.write(_json(value) + "\n")
            file.flush()
            os.fsync(file.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def _time(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Evidence and cutoff times require an explicit UTC offset")
    return result


def _decimal(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Invalid decimal") from exc
    if not result.is_finite():
        raise ValueError("Non-finite decimal")
    return result


def run_path(run_id: str) -> Path:
    """Resolve a safe experiment directory under the current HOME.

    Args:
        run_id: Single experiment directory name.
    Returns:
        Path under the user's Desk A/B runtime directory.
    Raises:
        ValueError: If the run ID is not a safe directory name.
    """
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError("Invalid experiment run ID")
    return Path.home() / ".vibe-trading" / "desk_ab" / run_id


def load_plan(path: Path = TASKS_PATH) -> tuple[list[dict], dict[int, int]]:
    """Expand preregistered tasks into a deterministic wave schedule.

    Args:
        path: Experiment YAML.
    Returns:
        Ordered case records and per-wave token limits.
    """
    plan = yaml.safe_load(path.read_text(encoding="utf-8"))
    cases = []
    for day in plan["dates"]:
        for family, task in plan["tasks"].items():
            cases.append({**task, **day, "family": family, "id": f"{family}__{day['day']}"})
    return sorted(cases, key=lambda case: case["wave"]), plan["budget"]["wave_limits"]


def _tool_key(name, arguments):
    if not isinstance(name, str) or not name or not isinstance(arguments, dict):
        raise ValueError("A frozen tool call needs a name and an argument object")
    return _json([name, arguments])


def _validate(case, evidence):
    cutoff = _time(case["cutoff"])
    required = {fact for metric in case["metrics"].values() for fact in metric["facts"]}
    facts = evidence["facts"]
    if missing := required - facts.keys():
        raise ValueError(f"Missing frozen facts for {case['id']}: {sorted(missing)}")
    for key, fact in facts.items():
        observation = date.fromisoformat(fact["date"])
        if not fact["source"].strip() or not fact["locator"].strip() or not fact["unit"].strip():
            raise ValueError(f"Missing provenance or unit for {key}")
        observed, available = _time(fact["observed_at"]), _time(fact["available_at"])
        if not observed <= available <= cutoff:
            raise ValueError(f"Evidence is outside the cutoff: {key}")
        if key in required:
            symbol, field = key.rsplit(".", 1)
            expected_day = case["previous"] if field == "prior_close" else case["day"]
            expected_unit = "USDT" if symbol.endswith("-USDT") else "USD"
            start = datetime.combine(observation, time.min, tzinfo=timezone.utc)
            if (fact["date"] != expected_day or fact["unit"] != expected_unit or _decimal(fact["value"]) <= 0
                    or not start <= observed <= start + timedelta(days=1)):
                raise ValueError(f"Invalid daily close: {key}")
    calls = set()
    for item in evidence["tools"]:
        key = _tool_key(item["name"], item["arguments"])
        refs = item["fact_ids"]
        if (key in calls or not refs or not set(refs) <= facts.keys() or "result" not in item
                or _time(item["available_at"]) > cutoff
                or any(_time(facts[ref]["available_at"]) > _time(item["available_at"]) for ref in refs)):
            raise ValueError("Duplicate or unbound frozen tool receipt")
        calls.add(key)
    if not calls or not required <= {ref for item in evidence["tools"] for ref in item["fact_ids"]}:
        raise ValueError("Frozen tool receipts must cover the required facts")


def freeze(root: Path, case: dict, fetcher) -> dict:
    """Read a frozen case or publish its evidence from a single read-only fetch.

    Args:
        root: Experiment directory.
        case: Fully resolved task and cutoff.
        fetcher: Callable returning facts and tool receipts for the case.
    Returns:
        The verified persisted evidence envelope.
    Raises:
        ValueError: If data is incomplete, out of time, or inconsistent.
    """
    path = root / "evidence" / f"{case['id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            return read_snapshot(root, case)
        body = {"case": case, "evidence": fetcher(case)}
        _validate(case, body["evidence"])
        envelope = {**body, "sha256": _digest(body)}
        _write(path, envelope)
        return envelope


def read_snapshot(root: Path, case: dict) -> dict:
    """Read a frozen case and verify its integrity and task binding.

    Args:
        root: Experiment directory.
        case: Expected task and cutoff.
    Returns:
        Frozen evidence envelope.
    Raises:
        ValueError: If the snapshot hash, case, or evidence is invalid.
    """
    saved = _read(root / "evidence" / f"{case['id']}.json")
    body = {"case": saved["case"], "evidence": saved["evidence"]}
    if saved["case"] != case or saved["sha256"] != _digest(body):
        raise ValueError(f"Invalid snapshot binding: {case['id']}")
    _validate(case, saved["evidence"])
    return saved


def tool_result(snapshot: dict, name: str, arguments: dict):
    """Replay a tool result by exact name and canonical arguments.

    Args:
        snapshot: Evidence envelope shared by the arms.
        name: Requested tool.
        arguments: Full tool arguments after any agreed normalization.
    Returns:
        A detached copy of the frozen tool result.
    Raises:
        KeyError: If the request was not frozen. The caller must fail closed.
    """
    key = _tool_key(name, arguments)
    for item in snapshot["evidence"]["tools"]:
        if _tool_key(item["name"], item["arguments"]) == key:
            return json.loads(_json(item["result"]))
    raise KeyError(f"No frozen receipt for tool {name}")


def main() -> None:
    """Freeze cases from a local JSON export keyed by case ID."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("--source", required=True, type=Path, help="Local facts and tools export keyed by case ID")
    args = parser.parse_args()
    cases, _ = load_plan()
    root = run_path(args.run_id)
    source = _read(args.source)
    for case in cases:
        envelope = freeze(root, case, lambda requested: source[requested["id"]])
        print(case["id"], envelope["sha256"])


if __name__ == "__main__":
    main()
