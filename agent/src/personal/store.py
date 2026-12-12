"""Private, append-only versions of personal strategy inputs and real marks."""

from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import zlib
from dataclasses import asdict

import pandas as pd

from src.config.paths import get_runs_dir, get_runtime_root
from src.paper.calendar import session
from src.paper.fees import decimal, money
from src.paper.ledger import encode, timestamp
from src.paper.prices import Prices, last_completed_day, lookup, normalize

from .study import RULES, journal, reconstruct
from .validation import learn, strategy_for


@contextmanager
def store(*, readonly=False):
    """Open the local study database.

    Args:
        readonly: Open an existing database without running DDL.

    Yields:
        SQLite connection for one request.
    """
    directory = get_runtime_root() / "shadow"
    if readonly:
        with closing(sqlite3.connect((directory/"sources.db").as_uri()+"?mode=ro",uri=True)) as db:
            db.row_factory = sqlite3.Row
            yield db
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "sources.db", timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
        CREATE TABLE IF NOT EXISTS studies(
            version TEXT PRIMARY KEY, source_id TEXT NOT NULL, stored TEXT NOT NULL,
            through TEXT NOT NULL, market TEXT NOT NULL, report TEXT NOT NULL,
            records TEXT NOT NULL, daily TEXT NOT NULL, inputs TEXT NOT NULL,
            run_id TEXT, parent TEXT);
        CREATE TABLE IF NOT EXISTS histories(version TEXT PRIMARY KEY, payload BLOB NOT NULL);
        CREATE INDEX IF NOT EXISTS source_history ON studies(source_id,stored);
        """)
        yield db


def get_study(db, source_id, version=None):
    """Read the latest source snapshot or a specific immutable version.

    Args:
        db: Source store.
        source_id: Opaque source ID.
        version: Optional snapshot digest.

    Returns:
        Source snapshot.

    Raises:
        KeyError: Unknown source or version.
    """
    row = db.execute("""SELECT * FROM studies WHERE source_id=? AND (? IS NULL OR version=?)
                      ORDER BY stored DESC, rowid DESC LIMIT 1""", (source_id, version, version)).fetchone()
    if not row:
        raise KeyError("personal_source_not_found")
    return row


def summary(row):
    """Expose strategy diagnostics without the trade journal.

    Args:
        row: Stored study.

    Returns:
        Non-transactional source metadata and validation diagnostics.
    """
    report = json.loads(row["report"])
    return {**{k: row[k] for k in ("version","source_id","through","market","run_id")}, **report}


def fetch_frames(prices: Prices, codes, first: date, through: date, now: datetime, deadline=None):
    """Load daily raw bars, retaining prehistory for every model feature.

    Args:
        prices: Paper reader.
        codes: Canonical codes including benchmark.
        first: Beginning of journal or evaluation.
        through: Last requested date.
        now: Current server time.
        deadline: Monotonic budget.

    Returns:
        Frames and execution metadata from the same market.

    Raises:
        ValueError: Coverage or identity mismatch.
    """
    markets = {s: normalize(s)[1] for s in codes}
    if len(set(markets.values())) != 1:
        raise ValueError("single_market_source_required")
    market = next(iter(markets.values()))
    if through > last_completed_day(market, now) or not session(market, through):
        raise ValueError("completed_session_required")
    from src.paper.prices import instrument_from_row

    instruments = {}
    for symbol, market in markets.items():
        row = prices.ledger.connection.execute("SELECT * FROM symbols WHERE symbol=?", (symbol,)).fetchone()
        instruments[symbol] = instrument_from_row(row) if row else lookup(symbol,market,deadline)
    begin = first - timedelta(days=450)
    bars = prices.read(markets, begin, through, now, deadline=deadline)
    frames = {}
    for code, series in bars.items():
        if not series or through not in series:
            raise ValueError(f"missing_target_inputs: {code}")
        rows = [{"date": pd.Timestamp(day), **{k: float(getattr(bar,k))
                 for k in ("open","high","low","close","volume")}} for day,bar in sorted(series.items())]
        frames[code] = pd.DataFrame(rows).set_index("date")
    return frames, instruments


def _publish(study, report, version):
    if not report["accepted"]:
        return None
    cfg = strategy_for(report["model"], study.frames[study.benchmark].index[0].date().isoformat(),
                       study.dates[-1].date().isoformat(), list(study.ledger.values())[-1]["nav"])
    run_id = "personal-" + version
    path = get_runs_dir() / run_id
    (path / "code").mkdir(parents=True, exist_ok=True)
    for file, value in ((path/"config.json",cfg.config_json),(path/"code/signal_engine.py",cfg.source)):
        if file.is_file():
            if file.read_text(encoding="utf-8") != value:
                raise ValueError("personal_version_modified")
        else:
            with file.open("x",encoding="utf-8") as out:
                out.write(value)
    return run_id


def save(study, inputs, now, *, instruments, previous=None):
    """Store one fully reconciled source snapshot and its learning outcome.

    Args:
        study: Reconstructed daily observations.
        inputs: Opening cash, flows and optional positions.
        now: Observation time.
        instruments: Verified execution metadata.
        previous: Original source row when refreshing.

    Returns:
        Version digest, test counts and optional executable reference.
    """
    through = study.dates[-1].date().isoformat()
    if previous is not None:
        if previous["market"] != study.market or through < previous["through"]:
            raise ValueError("source_coverage_regressed")
        old = json.loads(previous["records"])
        if study.records[:len(old)] != old or any(r["when"][:10] <= previous["through"] for r in study.records[len(old):]):
            raise ValueError("prior_records_changed_reconcile_required")
        prev_inputs = json.loads(previous["inputs"])
        prior_flows = {k:v for k,v in inputs.get("flows",{}).items() if k <= previous["through"]}
        if {**inputs,"flows":prior_flows} != prev_inputs:
            raise ValueError("prior_cashflows_changed_reconcile_required")
        if any(encode(study.ledger.get(day)) != encode(mark) for day, mark in json.loads(previous["daily"]).items()):
            raise ValueError("prior_marks_changed_reconcile_required")
    report = learn(study, instruments=instruments)
    snapshot = {"metadata": {s:asdict(v) for s,v in instruments.items()},
                "prices": {s:{"columns":list(df.columns),"dates":df.index.strftime("%Y-%m-%d").tolist(),
                               "rows":df.values.tolist()} for s,df in study.frames.items()}}
    payload = zlib.compress(encode(snapshot).encode())
    digest = sha256(encode([RULES, study.records, inputs,through,report]).encode())
    for symbol, df in sorted(study.frames.items()):
        digest.update(symbol.encode())
        digest.update(pd.util.hash_pandas_object(df,index=True).values.tobytes())
    source_id = previous["source_id"] if previous else digest.hexdigest()[:24]
    version = sha256((source_id + digest.hexdigest()).encode()).hexdigest()
    run_id = _publish(study,report,version)
    with store() as db, db:
        db.execute("BEGIN IMMEDIATE")
        if previous and get_study(db,source_id)["version"] not in {previous["version"],version}:
            raise ValueError("retry_later")
        db.execute("INSERT OR IGNORE INTO studies VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (version,source_id,timestamp(now),through,study.market,encode(report),encode(study.records),
                    encode(study.ledger),encode(inputs),run_id,previous["version"] if previous else None))
        db.execute("INSERT OR IGNORE INTO histories VALUES(?,?)",(version,payload))
        return summary(get_study(db,source_id,version))


def ingest(prices, path: Path, cash, through, now, *, source_id=None, flows=None, initial=None, deadline=None):
    """Reconcile a complete replacement export against existing source history.

    Args:
        prices: Paper market reader.
        path: Authorized journal file.
        cash: Opening cash immediately before first record.
        through: Last covered session.
        now: Server time.
        source_id: Previous source to extend.
        flows: All external cash flows by session.
        initial: Inventory before the first record.
        deadline: Optional request budget.

    Returns:
        Reproducible study summary.
    """
    records = journal(path)
    codes = {r["symbol"] for r in records} | set(initial or {})
    benchmark = RULES["benchmark"][normalize(records[0]["symbol"])[1]]
    frames, instruments = fetch_frames(prices, codes | {benchmark}, date.fromisoformat(records[0]["when"][:10]),
                                        through, now, deadline)
    inputs = {"cash":str(money(decimal(cash))),"flows":{d:str(money(decimal(v))) for d,v in (flows or {}).items()},
              "initial":initial or {}}
    study = reconstruct(records,frames,**inputs)
    previous = None
    if source_id:
        with store() as db:
            previous = get_study(db,source_id)
    return save(study,inputs,now,instruments=instruments,previous=previous)


def restore_history(row):
    """Restore exactly the data used for one historical evaluation.

    Args:
        row: Immutable source snapshot.

    Returns:
        Daily price panels and instrument identities.
    """
    from src.paper.prices import instrument_from_row

    with store() as db:
        payload = db.execute("SELECT payload FROM histories WHERE version=?", (row["version"],)).fetchone()
    if not payload:
        raise ValueError("missing_history_reimport")
    saved = json.loads(zlib.decompress(payload[0]))
    frames = {s:pd.DataFrame(v["rows"],columns=v["columns"],index=pd.to_datetime(v["dates"]))
              for s,v in saved["prices"].items()}
    return frames, {s:instrument_from_row(v) for s,v in saved["metadata"].items()}
