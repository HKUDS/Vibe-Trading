"""Freeze an explicitly selected, verified Binance history job before sandboxing."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np
import pandas as pd

from backtest.loaders.ccxt_loader import _FUNDING_HOURS
from src.data_gateway.history_store import get_history_store
from src.market_data import USDT_PERPETUAL
from src.utils.file_hash import file_sha256


_COLUMNS = [
    "open",
    "high",
    "low",
    "close",
    "volume",
    "execution_open",
    "mark_open",
    "mark_high",
    "mark_low",
    "mark_close",
    "funding_rate",
    "funding_settlement_time",
]


def _validate_perpetual(frame):
    required = _COLUMNS[:-1]
    if not set(required + ["funding_settlement_time"]).issubset(frame):
        raise ValueError("history lacks perpetual execution, mark or funding fields")
    if not np.isfinite(frame[required].to_numpy(dtype=float)).all():
        raise ValueError("nonfinite perpetual data")
    if (
        not (frame["execution_open"] == frame["open"]).all()
        or not (
            (frame.mark_low > 0)
            & (frame.mark_low <= frame[["mark_open", "mark_close"]].min(axis=1))
            & (frame.mark_high >= frame[["mark_open", "mark_close"]].max(axis=1))
        ).all()
    ):
        raise ValueError("inconsistent execution or mark prices")
    settlement = pd.to_datetime(frame.funding_settlement_time, utc=True, format="mixed")
    required_slots = frame.index.hour.isin(_FUNDING_HOURS)
    if (settlement.isna() & (required_slots | frame.funding_rate.ne(0))).any() or (
        settlement.notna() & settlement.ne(frame.index)
    ).any():
        raise ValueError("missing or misaligned funding settlement")
    frame["funding_settlement_time"] = settlement


def freeze_history(config: dict, run_dir: Path) -> Path:
    """Materialize selected verified candles as a run-local frozen input.

    Args:
        config: Authored backtest configuration.
        run_dir: Validated run directory.

    Returns:
        Path to the sealed manifest.

    Raises:
        ValueError: The selection is incompatible, incomplete or damaged.
    """
    job = config["history_job_id"]
    if not isinstance(job, str) or not job:
        raise ValueError("select a valid history_job_id")
    store = get_history_store()
    state = store.status(job)
    spec = state["spec"]
    if config.get("frozen_data_manifest") or config.get("benchmark") or config.get("fundamental_fields"):
        raise ValueError("history_job_id requires a standalone input without external benchmark or fundamentals")
    if state["state"] != "complete" or not state["rows"]:
        raise ValueError("history must have verified complete coverage")
    if any(config.get(k) != spec[k] for k in ("codes", "start_date", "end_date", "interval")):
        raise ValueError("match history codes, dates and interval exactly")
    if config.get("source") != "binance" or spec["interval"] not in ("1H", "4H"):
        raise ValueError("select source=binance and verified 1H or 4H history")
    if any(not USDT_PERPETUAL.fullmatch(code) for code in spec["codes"]):
        raise ValueError("select Binance BASE-USDT-PERP contracts")
    for chunk in state["chunks"]:
        meta = chunk["meta"] or {}
        if not (
            meta.get("source") == "binance"
            and meta.get("coverage_verified") is True
            and meta.get("timezone") == "UTC"
            and meta.get("timestamp_basis") == "bar_open"
            and meta.get("adjustment") in (None, "na", "raw")
            and meta.get("quote_currency") in (None, "USDT")
        ):
            raise ValueError("incompatible history provider, clock, coverage or quote currency")

    # Do not accumulate a full download in the host. Only the backtest process
    # needs full frames. Publish the directory only after checking every page.
    target = run_dir / ("history-" + uuid4().hex)
    with TemporaryDirectory(dir=run_dir) as staging:
        # Use the same creation permissions as other run artifacts. The
        # temporary parent is owner-only and cannot itself be handed to the
        # subprocess when the runner drops privileges.
        folder = Path(staging) / "snapshot"
        folder.mkdir()
        frames = _write_frames(store, job, spec, folder)
        manifest = dict(
            schema_version=1,
            interval=spec["interval"],
            frames=frames,
            sources=["binance"],
            history_job_id=job,
            spec=spec,
        )
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        folder.rename(target)
    return target / "manifest.json"


def _write_frames(store, job, spec, folder):
    step = pd.Timedelta(spec["interval"].lower())
    start = pd.Timestamp(spec["start_date"], tz="UTC")
    stop = pd.Timestamp(spec["end_date"], tz="UTC") + pd.Timedelta(days=1)
    cursor = dict.fromkeys(spec["codes"], start)
    paths = {code: folder / f"{i}.csv" for i, code in enumerate(cursor)}
    offset = 0
    while offset is not None:
        page = store.read(job, offset)
        if not page["coverage_verified"] or not page["rows"]:
            raise ValueError("incomplete history page")
        for code, frame in pd.DataFrame(page["rows"]).groupby("symbol", dropna=False):
            if code not in cursor:
                raise ValueError("unexpected history symbol")
            expected = pd.date_range(cursor[code], periods=len(frame), freq=step, name="trade_date")
            if not pd.DatetimeIndex(frame.pop("time")).equals(expected):
                raise ValueError(f"history grid mismatch for {code}")
            frame.index = expected
            _validate_perpetual(frame)
            frame.to_csv(paths[code], columns=_COLUMNS, mode="a", header=cursor[code] == start)
            cursor[code] = expected[-1] + step
        offset = page["next_offset"]
    if any(end != stop for end in cursor.values()):
        raise ValueError("history does not cover the requested grid")
    return {
        code: dict(
            path=path.name,
            sha256=file_sha256(path),
            timezone="UTC",
            attrs=dict(
                source="binance", history_job_id=job, quote_currency="USDT", timestamp_basis="bar_open", timezone="UTC"
            ),
        )
        for code, path in paths.items()
    }
