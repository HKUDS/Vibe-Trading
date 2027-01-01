"""Run summaries and immutable reads, shared by the legacy runs API and report catalog."""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import csv
import hashlib
import math
import re
from pathlib import Path

from backtest.run_card import is_sector_cache
from src.research_lab.provenance import evidence_json
from src.session.input_rules import SAFE_ID_RE
from src.ui_services import load_csv_records, load_json_file, load_run_context

_VARIANT = re.compile(r"[\w-](?:[\w. -]{0,126}[\w-])?")

FILES = {
    "metrics": "artifacts/metrics.csv",
    "trades": "artifacts/trades.csv",
    "equity": "artifacts/equity.csv",
    "positions": "artifacts/positions.csv",
    "targets": "artifacts/target_positions.csv",
}
_METADATA = (
    "req.json",
    "config.json",
    "design_spec.json",
    "rag_metadata.json",
    "llm_usage.json",
    "planner_output.json",
    "user_prompt.txt",
    "state.json",
    "review_report.json",
    "run_card.json",
    "code/signal_engine.py",
)


def run_status(state) -> str:
    """Read execution status independently of artifact availability.

    Args:
        state: Decoded state file, if present.

    Returns:
        Explicit status or unknown for unconfirmed executions.
    """
    return str(state.get("status") or "unknown").lower() if isinstance(state, dict) else "unknown"


def _finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _read_metadata(file):
    try:
        return evidence_json(file.read_bytes())
    except FileNotFoundError:
        if file.exists():
            raise
        return None
    except ValueError:
        return None


def directory(root: Path, key: str, variant: str = "") -> Path:
    """Resolve exactly one run or one direct backtest child.

    Args:
        root: Trusted runs directory.
        key: Run ID.
        variant: Optional child ID.

    Returns:
        Validated directory with no redirected report inputs.

    Raises:
        ValueError: Missing, redirected or unsupported result.
    """
    if not SAFE_ID_RE.fullmatch(key) or (variant and not _VARIANT.fullmatch(variant)):
        raise ValueError("Report unavailable")
    path = root
    for part in (key, variant) if variant else (key,):
        path = path / part
        if path.is_symlink() or not path.is_dir():
            raise ValueError("Report unavailable")
    if variant and (key.startswith("personal-") or not (path / "run_card.json").is_file()):
        raise ValueError("Unknown variant")
    if any((path / name).is_symlink() for name in (*_METADATA, "artifacts", "code")):
        raise ValueError("Redirected report")
    return path


def personal_card(root: Path) -> tuple[dict, str]:
    """Verify the private strategy ledger and valuation fields.

    Args:
        root: Personal strategy result directory.

    Returns:
        Card and digest, both empty on verification failure.
    """
    from hashlib import sha256
    from src.research_lab.provenance import check_artifacts

    path = root / "run_card.json"
    if root.is_symlink() or path.is_symlink():
        return {}, ""
    try:
        raw = path.read_bytes()
        card = evidence_json(raw)
        if card["schema_version"] != "personal-v1" or not check_artifacts(root, card):
            return {}, ""
        total = card["metrics"]["total_return"]
        start, end = card["backtest"]["start"], card["backtest"]["end"]
        if type(total) not in (float, int) or not math.isfinite(total):
            return {}, ""
        if not isinstance(start, str) or not isinstance(end, str):
            return {}, ""
        return card, sha256(raw).hexdigest()
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return {}, ""


def personal_summary(root: Path) -> dict:
    """Read the verified personal card and its declared configuration.

    Args:
        root: Personal strategy result directory.

    Returns:
        Verified summary or an empty mapping.
    """
    card, digest = personal_card(root)
    if not card:
        return {}
    return dict(
        codes=evidence_json((root / "config.json").read_bytes())["codes"],
        total_return=card["metrics"]["total_return"],
        report_sha256=digest,
        start_date=card["backtest"]["start"],
        end_date=card["backtest"]["end"],
    )


def _artifact_files(path: Path) -> list[Path]:
    """Apply identical file eligibility rules to page counts and pinned reads."""
    artifacts = path / "artifacts"
    files = []
    for entry in artifacts.rglob("*"):
        if entry.is_symlink():
            raise ValueError("Redirected artifact")
        if entry.is_file():
            files.append(entry)
    return files


_COUNT_CACHE_SIZE = 512


@lru_cache(maxsize=4096)
def _manifest_metadata(file: Path, fingerprint: tuple) -> tuple[bytes, dict]:
    # Parsed metadata only. Evidence paths and bytes are still checked by the
    # count verifier; selected rows, details and exports use full verification.
    raw = file.read_bytes()
    card = evidence_json(raw)
    if not isinstance(card, dict):
        raise ValueError("Invalid run card")
    return hashlib.sha256(raw).digest(), card


@lru_cache(maxsize=_COUNT_CACHE_SIZE)
def _verified_for_count(path: Path, fingerprint: tuple) -> int:
    # Retain only a successful eligibility verdict. Never use this for a row
    # returned to the user, a detail view or a download.
    return verify_manifest(path)


def verify_manifest(path: Path, *, count_index: int | None = None) -> int:
    """Check declared evidence for reads without a version token.

    Args:
        path: Validated run directory.
        count_index: Position in an off-page scan, omitted for a full verification.

    Returns:
        Count of verified entries, zero for an unmanifested report.

    Raises:
        ValueError: The card or its declared evidence cannot be verified.
        OSError: The card cannot be read.
    """
    from src.research_lab.provenance import _file, check_artifacts

    if count_index is not None:
        _artifact_files(path)
    file = path / "run_card.json"
    if file.is_symlink():
        raise ValueError("Redirected run card")
    if not file.is_file():
        return 0
    if count_index is not None:
        info = file.stat()
        digest, card = _manifest_metadata(file, (
            info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
        ))
    else:
        raw = file.read_bytes()
        card = evidence_json(raw)
        if not isinstance(card, dict):
            raise ValueError("Invalid run card")
    entries = card.get("artifacts")
    # Do not let a long sequential scan evict the entire cache on every page.
    cacheable = count_index is not None and count_index < _COUNT_CACHE_SIZE
    if cacheable and isinstance(entries, list) and entries and not path.name.startswith("personal-"):
        # Use the verifier's own path validation, including component symlinks.
        stats = []
        for item in entries:
            if not isinstance(item, dict):
                raise ValueError("Invalid manifest entry")
            stat = _file(path, item.get("path")).stat()
            stats.append((stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
        return _verified_for_count(path, (digest, tuple(stats)))
    return check_artifacts(path, card)


def published_files(card: dict | None) -> set[str] | None:
    """Select paths relative to the artifacts directory published by an engine card.

    Args:
        card: Decoded card. Historical runs can predate manifests.

    Returns:
        Allowed names, or None for a legacy run. This selects inputs only.
        Verification of the declared bytes remains in version().
    """
    if not isinstance(card, dict) or "artifacts" not in card:
        return None
    if not isinstance(card["artifacts"], list):
        raise ValueError("Invalid report manifest")
    return {
        name.removeprefix("artifacts/")
        for item in card["artifacts"]
        if isinstance(item, dict)
        and isinstance(name := item.get("path"), str)
        and name.startswith("artifacts/")
        and "\\" not in name
    }


def observation_period(path: Path) -> dict:
    """Read first and last timestamps without loading a full curve into the catalog.

    Args:
        path: Run with a published equity artifact.

    Returns:
        Observation dates, omitted for incomplete or nonstandard CSV rows.
    """
    file = path / FILES["equity"]
    if file.parent.is_symlink() or file.is_symlink() or not file.is_file():
        return {}
    try:
        with file.open("rb") as stream:
            header = next(csv.reader([stream.readline(8192).decode("utf-8-sig")]))
            first = stream.readline(8192)
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 8192))
            tail = stream.read().rstrip().splitlines()
        if not first or not tail or (size > 8192 and len(tail) == 1):
            return {}
        column = next(i for i, key in enumerate(header) if key in ("timestamp", "date", "time"))
        dates = [next(csv.reader([line.decode()]))[column] for line in (first, tail[-1])]
        return {"observed_period": [datetime.fromisoformat(d).date().isoformat() for d in dates]}
    except (ValueError, OSError, IndexError, StopIteration, csv.Error):
        return {}


def display_period(path: Path) -> dict:
    """Read the evaluation boundary separately from the input history.

    Args:
        path: Validated run directory.

    Returns:
        Recorded evaluation date, or no extra fields for older reports.
    """
    config = path / "config.json"
    if config.is_symlink() or not config.is_file():
        return {}
    try:
        settings = _read_metadata(config)
        value = settings.get("evaluation_start_date") if isinstance(settings, dict) else None
        if isinstance(value, str):
            return {"evaluation_start_date": datetime.fromisoformat(value).date().isoformat()}
    except (OSError, ValueError):
        pass
    return {}


def summary(path: Path, personal: dict | None = None, *, catalog_time: bool = False, strict: bool = False) -> dict:
    """Read summary fields with missing values distinct from observed zeros.

    Args:
        path: Run directory.
        personal: Verified personal metrics or an empty mapping on verification failure.
        catalog_time: Prefer the exact publication instant over the legacy directory time.
        strict: Propagate transient input read errors for incremental indexing.

    Returns:
        Compatibility fields for the runs API.
    """
    def read_json(file):
        if not strict:
            return load_json_file(file)
        return _read_metadata(file)

    raw_card = read_json(path / "run_card.json") or {}
    context = load_run_context(path, card=raw_card, read_json=read_json) if strict else load_run_context(path, card=raw_card)
    state = run_status(read_json(path / "state.json"))
    timestamp = path.name.removeprefix("run_")[:15]
    try:
        created = datetime.strptime(timestamp, "%Y%m%d_%H%M%S")
    except ValueError:
        created = datetime.fromtimestamp(path.stat().st_mtime)
    if catalog_time and raw_card.get("generated_at"):
        try:
            created = datetime.fromisoformat(str(raw_card["generated_at"])).astimezone()
        except (ValueError, OverflowError, OSError):
            pass
    prompt = context.get("prompt")
    if not prompt:
        planner = read_json(path / "planner_output.json") or {}
        prompt = planner.get("user_goal") or planner.get("goal")
    if not prompt and (path / "user_prompt.txt").is_file():
        prompt = (path / "user_prompt.txt").read_text(encoding="utf-8").strip()
    if personal is None:
        metric_path = path / FILES["metrics"]
        published = published_files(raw_card)
        allowed = published is None or metric_path.name in published
        rows = []
        if allowed and not metric_path.is_symlink():
            if strict and metric_path.is_file():
                with metric_path.open(encoding="utf-8", newline="") as stream:
                    rows = [next(csv.DictReader(stream), {})]
            else:
                rows = load_csv_records(metric_path, limit=1)
        metrics = rows[0] if rows else {}
    else:
        metrics = personal
        if personal:
            state = "success"
        elif state == "success":
            state = "unknown"
    return dict(
        run_id=path.name,
        status=state,
        created_at=created.astimezone().isoformat() if catalog_time else created.strftime("%Y-%m-%d %H:%M:%S"),
        prompt=str(prompt or "Manual Analysis"),
        total_return=_finite(metrics.get("total_return")),
        sharpe=_finite(metrics.get("sharpe")),
        codes=personal.get("codes", []) if personal is not None else context.get("codes") or [],
        report_sha256=(personal or {}).get("report_sha256"),
        start_date=(personal or {}).get("start_date") or context.get("start_date"),
        end_date=(personal or {}).get("end_date") or context.get("end_date"),
    )


def version(path: Path, *, variant: str = "") -> tuple[str, str | None, list[str]]:
    """Identify the exact local result, including legacy runs without a manifest.

    Args:
        path: Validated run directory.
        variant: Direct child name. Only top-level runs reserve the personal prefix.

    Returns:
        Read version, verified card hash if present and raw file identifiers.

    Raises:
        ValueError: Changed manifest or unsafe file.
    """
    from src.research_lab.provenance import check_artifacts

    card_path = path / "run_card.json"
    pin = None
    declared = None
    if card_path.is_file():
        raw = card_path.read_bytes()
        card = evidence_json(raw)
        if not isinstance(card, dict):
            raise ValueError("Invalid run card")
        verified = check_artifacts(path, card)
        if "artifacts" in card:
            declared = {item["path"]: item["sha256"] for item in card["artifacts"]}
        if verified:
            pin = hashlib.sha256(raw).hexdigest()
    if not variant and path.name.startswith("personal-") and (not pin or card.get("schema_version") != "personal-v1"):
        raise ValueError("Unverified personal report")
    files = [key for key, name in FILES.items() if (path / name).is_file()]
    if declared is not None:
        files = [key for key in files if FILES[key] in declared]
    # Hash unmanifested report bytes too. A legacy version detects subsequent
    # changes but cannot attest to the origin of the initial result.
    digest = hashlib.sha256()
    candidates = [path / name for name in _METADATA]
    candidates.extend(sorted(_artifact_files(path)))
    for entry in candidates:
        if entry.is_symlink():
            raise ValueError("Redirected artifact")
        if not entry.is_file():
            continue
        relative = entry.relative_to(path).as_posix()
        # The optional sector lookup is a mutable UI cache, never a report input.
        if is_sector_cache(relative):
            continue
        digest.update(relative.encode() + b"\0")
        if declared and relative in declared:
            # check_artifacts has already streamed and verified these bytes.
            digest.update(bytes.fromhex(declared[relative]))
            continue
        with entry.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest(), pin, files
