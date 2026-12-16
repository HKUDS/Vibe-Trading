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
from src.research_lab.provenance import evidence_json
from src.paper.ledger import encode, timestamp
from src.paper.prices import Prices, last_completed_day, lookup, normalize

from .settlement import journal_cash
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
        with closing(sqlite3.connect((directory / "sources.db").as_uri() + "?mode=ro", uri=True)) as db:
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
        CREATE TABLE IF NOT EXISTS study_checksums(
            version TEXT PRIMARY KEY, journal TEXT NOT NULL, history TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS source_history ON studies(source_id,stored);
        """)
        yield db


def _journal_digest(row):
    columns = ("version", "source_id", "stored", "through", "market", "report",
               "records", "daily", "inputs", "run_id", "parent")
    return sha256(encode([row[key] for key in columns]).encode()).hexdigest()


def verify_journal(db, row):
    """Check an imported journal and any attached price history.

    Args:
        db: Private source database.
        row: Full study row, optionally including the compressed payload.

    Raises:
        ValueError: The journal is ambiguous or disagrees with its import checksum.
    """
    # Old databases and pre-upgrade versions have no import-time checksum.
    # Never manufacture one from whatever happens to be on disk at read time.
    check = None
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='study_checksums'").fetchone():
        check = db.execute("SELECT journal,history FROM study_checksums WHERE version=?", (row["version"],)).fetchone()
    if check is None:
        # Old imports lack the guarantee of the canonical encoder. Validate
        # before resolving a correction parent, exposing marks or replaying.
        try:
            for key, expected in (("inputs", dict), ("daily", dict), ("records", list), ("report", dict)):
                value = evidence_json(row[key])
                if not isinstance(value, expected):
                    raise ValueError
                if key == "report" and value.keys() & {"version", "source_id", "through", "market", "run_id", "opening"}:
                    raise ValueError
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError("journal_evidence_unavailable") from exc
        return
    if check[0] != _journal_digest(row):
        raise ValueError("journal_evidence_unavailable")
    if "payload" in row.keys():
        payload = row["payload"]
        if not isinstance(payload, bytes) or sha256(payload).hexdigest() != check[1]:
            raise ValueError("journal_evidence_unavailable")


def study_with_history(db, version):
    """Read a journal and its price snapshot together for replay or attribution.

    Args:
        db: Private source store.
        version: Immutable import version.

    Returns:
        Full source row with compressed history.

    Raises:
        ValueError: The version is missing or a stored checksum disagrees.
    """
    row = db.execute(
        "SELECT s.*, h.payload FROM studies s LEFT JOIN histories h USING(version) WHERE s.version=?",
        (version,),
    ).fetchone()
    if row is None:
        raise ValueError("journal_version_unavailable")
    verify_journal(db, row)
    return row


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
        ValueError: The stored journal differs from its import checksum.
    """
    # Versions append under BEGIN IMMEDIATE and must extend the current head.
    # The caller's observation time can move backwards after a clock correction.
    row = db.execute(
        """SELECT * FROM studies WHERE source_id=? AND (? IS NULL OR version=?)
                      ORDER BY rowid DESC LIMIT 1""",
        (source_id, version, version),
    ).fetchone()
    if not row:
        raise KeyError("personal_source_not_found")
    verify_journal(db, row)
    return row


def source_origin(db, row):
    """Follow a selected version back through journal corrections.

    Args:
        db: Private journal database in a read transaction.
        row: Selected study with its source identity and import inputs.

    Returns:
        Original journal source ID.

    Raises:
        ValueError: Missing or circular correction lineage.
    """
    visited = set()
    while row is not None:
        source = row["source_id"]
        if not source or source in visited:
            break
        visited.add(source)
        parent = json.loads(row["inputs"]).get("reconciled_from")
        if parent is None:
            return source
        row = db.execute("SELECT * FROM studies WHERE version=?", (parent,)).fetchone()
        if row is not None:
            verify_journal(db, row)
    raise ValueError("invalid_source_lineage")


def summary(row):
    """Expose strategy diagnostics without the trade journal.

    Args:
        row: Stored study.

    Returns:
        Non-transactional source metadata and validation diagnostics.
    """
    report = json.loads(row["report"])
    return {**{k: row[k] for k in ("version", "source_id", "through", "market", "run_id")}, **report}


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
    from src.paper.prices import _CURRENCIES, instrument_from_row
    from backtest.engines._market_hooks import hk_counter_currency

    instruments = {}
    for symbol, market in markets.items():
        if market == "hk" and hk_counter_currency(symbol) != _CURRENCIES[market]:
            raise ValueError("journal_unsupported_quote_currency")
        row = prices.ledger.connection.execute("SELECT * FROM symbols WHERE symbol=?", (symbol,)).fetchone()
        instruments[symbol] = instrument_from_row(row) if row else lookup(symbol, market, deadline)
        if instruments[symbol].currency != _CURRENCIES[market] or instruments[symbol].market != market:
            raise ValueError("journal_unsupported_quote_currency")
    begin = first - timedelta(days=450)
    expected = {d.date() for d in pd.date_range(begin, through) if session(market, d.date())}
    warmup = sorted(d for d in expected if d < first)[-260:]
    needed = set(warmup) | {d for d in expected if d >= first}
    required = {
        s: {d for d in needed if not inst.listing_date or d >= inst.listing_date}
        for s, inst in instruments.items()
    }
    bars = prices.read(markets, begin, through, now, deadline=deadline, required=required)
    benchmark = RULES["benchmark"][market]
    if not {d for d in expected if first <= d} <= set(bars.get(benchmark, {})):
        raise ValueError("benchmark_history_incomplete")
    frames = {}
    for code, series in bars.items():
        if not series or through not in series:
            raise ValueError(f"missing_target_inputs: {code}")
        rows = [
            {
                "date": pd.Timestamp(day),
                **{k: float(getattr(bar, k)) for k in ("open", "high", "low", "close", "volume")},
            }
            for day, bar in sorted(series.items())
        ]
        frames[code] = pd.DataFrame(rows).set_index("date")
    return frames, instruments


def _publish(study, report, run_id):
    if run_id is None:
        return None
    cfg = strategy_for(
        report["model"],
        study.frames[study.benchmark].index[0].date().isoformat(),
        study.dates[-1].date().isoformat(),
        list(study.ledger.values())[-1]["nav"],
    )
    path = get_runs_dir() / run_id
    if path.is_symlink() or (path / "code").is_symlink():
        raise ValueError("invalid_publish_directory")
    (path / "code").mkdir(parents=True, exist_ok=True)
    for file, value in (
        (path / "config.json", cfg.config_json),
        (path / "code/signal_engine.py", cfg.source),
    ):
        if file.is_file():
            if file.is_symlink() or file.read_text(encoding="utf-8") != value:
                raise ValueError("personal_version_modified")
        else:
            with file.open("x", encoding="utf-8") as out:
                out.write(value)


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
        if study.records[: len(old)] != old or any(
            r["when"][:10] <= previous["through"] for r in study.records[len(old) :]
        ):
            raise ValueError("prior_records_changed_reconcile_required")
        prev_inputs = json.loads(previous["inputs"])
        prior_flows = {k: v for k, v in inputs.get("flows", {}).items() if k <= previous["through"]}
        old_inputs = {**inputs, "flows": prior_flows}
        # The importer omits empty maps until the first event arrives.
        for key in ("actions", "transfers"):
            history = {d: v for d, v in inputs.get(key, {}).items() if d <= previous["through"]}
            if history or key in prev_inputs:
                old_inputs[key] = history
            else:
                old_inputs.pop(key, None)
        if old_inputs != prev_inputs:
            raise ValueError("prior_cashflows_changed_reconcile_required")
        if any(
            encode(study.ledger.get(day)) != encode(mark)
            for day, mark in json.loads(previous["daily"]).items()
        ):
            raise ValueError("prior_marks_changed_reconcile_required")
    report = learn(study, instruments=instruments, hk_lot_sizes=inputs.get("hk_lot_sizes"))
    snapshot = {
        "benchmark": study.benchmark,
        "metadata": {s: asdict(v) for s, v in instruments.items()},
        "prices": {
            s: {
                "columns": list(df.columns),
                "dates": df.index.strftime("%Y-%m-%d").tolist(),
                "rows": df.values.tolist(),
            }
            for s, df in study.frames.items()
        },
    }
    raw_history = encode(snapshot).encode()
    payload = zlib.compress(raw_history)
    digest = sha256(encode([RULES, study.records, inputs, through, report, snapshot["metadata"]]).encode())
    for symbol, df in sorted(study.frames.items()):
        digest.update(symbol.encode())
        digest.update(pd.util.hash_pandas_object(df, index=True).values.tobytes())
    source_id = previous["source_id"] if previous else digest.hexdigest()[:24]
    version = sha256((source_id + digest.hexdigest()).encode()).hexdigest()
    run_id = "personal-" + version if report["accepted"] else None
    with store() as db, db:
        db.execute("BEGIN IMMEDIATE")
        if previous and get_study(db, source_id)["version"] not in {previous["version"], version}:
            raise ValueError("retry_later")
        content = dict(source_id=source_id, through=through, market=study.market, report=encode(report),
                       records=encode(study.records), daily=encode(study.ledger), inputs=encode(inputs), run_id=run_id)
        inserted = db.execute(
            """INSERT OR IGNORE INTO studies VALUES(
               :version,:source_id,:stored,:through,:market,:report,:records,:daily,:inputs,:run_id,:parent)""",
            dict(content, version=version, stored=timestamp(now), parent=previous["version"] if previous else None),
        )
        if inserted.rowcount:
            db.execute("INSERT OR IGNORE INTO histories VALUES(?,?)", (version, payload))
        row = study_with_history(db, version)
        if inserted.rowcount:
            if row["payload"] != payload:
                raise ValueError("journal_evidence_unavailable")
            db.execute("INSERT INTO study_checksums VALUES(?,?,?)",
                       (version, _journal_digest(row), sha256(payload).hexdigest()))
        else:
            # The version does not hash reconstructed daily balances. Never
            # accept a damaged legacy import merely because its key matches.
            if any(row[k] != value for k, value in content.items()):
                raise ValueError("journal_evidence_unavailable")
            if row["payload"] != payload and _history_bytes(row["payload"]) != raw_history:
                raise ValueError("journal_evidence_unavailable")
        _publish(study, report, run_id)
        return summary(row)


def ingest(
    prices,
    path: Path,
    cash,
    through,
    now,
    *,
    source_id=None,
    flows=None,
    initial=None,
    transfers=None,
    reconcile_from=None,
    hk_lot_sizes=None,
    deadline=None,
):
    """Reconcile a complete replacement export against existing source history.

    Args:
        prices: Paper market reader.
        path: Authorized journal file.
        transfers: Signed pre-open shares keyed by date and symbol.
        reconcile_from: Latest digest to fork for an explicit historical correction.
        cash: Opening cash immediately before first record.
        through: Last covered session.
        now: Server time.
        source_id: Previous source to extend.
        flows: All external cash flows by session.
        hk_lot_sizes: Explicit per-symbol board lots.
        initial: Inventory before the first record.
        deadline: Optional request budget.

    Returns:
        Reproducible study summary.
    """
    inputs = {
        "cash": str(journal_cash(cash)),
        "flows": {d: str(journal_cash(v)) for d, v in (flows or {}).items()},
        "initial": initial or {},
    }
    records = journal(path)
    codes = {r["symbol"] for r in records} | set(initial or {})
    for day, moves in (transfers or {}).items():
        if not moves or any(normalize(c)[0] != c or not n for c, n in moves.items()):
            raise ValueError("canonical_nonzero_transfers_required")
        codes.update(moves)
    previous = None
    if source_id:
        if not (get_runtime_root() / "shadow" / "sources.db").is_file():
            raise KeyError("personal_source_not_found")
        with store(readonly=True) as db:
            previous = get_study(db, source_id)
    if reconcile_from and (not previous or previous["version"] != reconcile_from):
        raise ValueError("refresh_real_snapshot")
    benchmark = RULES["benchmark"][normalize(records[0]["symbol"])[1]]
    frames, instruments = fetch_frames(
        prices, codes | {benchmark}, date.fromisoformat(records[0]["when"][:10]), through, now, deadline
    )
    if transfers:
        inputs["transfers"] = transfers
    actions = terms_for(prices, frames, through)
    if actions:
        inputs["actions"] = actions
    study = reconstruct(records, frames, **inputs)
    if study.market == "hk":
        inputs["hk_lot_sizes"] = board_lots(codes, hk_lot_sizes)
    if reconcile_from:
        inputs["reconciled_from"] = reconcile_from
        previous = None
    elif previous and (parent := json.loads(previous["inputs"]).get("reconciled_from")):
        inputs["reconciled_from"] = parent
    return save(study, inputs, now, instruments=instruments, previous=previous)


def _history_bytes(payload):
    """Require one complete stream, independent of compression level."""
    try:
        stream = zlib.decompressobj()
        raw = stream.decompress(payload)
        if not stream.eof or stream.unused_data:
            raise ValueError
        return raw
    except (ValueError, TypeError, zlib.error) as exc:
        raise ValueError("journal_evidence_unavailable") from exc


def decode_history(payload):
    """Read one unambiguous compressed journal price snapshot.

    Args:
        payload: Compressed history from the selected journal version.

    Returns:
        Saved price frames and optional instrument metadata.

    Raises:
        ValueError: Missing, malformed or conflicting price data.
    """
    try:
        saved = evidence_json(_history_bytes(payload))
        for frame in saved["prices"].values():
            dates = frame["dates"]
            if not isinstance(dates, list) or len(set(dates)) != len(dates):
                raise ValueError
            # Legacy benchmark calendars may contain dates alone.
            if "columns" not in frame and "rows" not in frame:
                continue
            columns, rows = frame["columns"], frame["rows"]
            if (not isinstance(columns, list) or len(set(columns)) != len(columns)
                    or not isinstance(rows, list) or len(rows) != len(dates)
                    or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)):
                raise ValueError
        return saved
    except (AttributeError, KeyError, ValueError, TypeError, RecursionError, zlib.error) as exc:
        raise ValueError("journal_evidence_unavailable") from exc


def restore_history(row):
    """Restore exactly the data used for one historical evaluation.

    Args:
        row: Immutable source snapshot.

    Returns:
        Daily price panels and instrument identities.
    """
    from src.paper.prices import instrument_from_row

    with store(readonly=True) as db:
        payload = study_with_history(db, row["version"])["payload"]
    if not payload:
        raise ValueError("missing_history_reimport")
    saved = decode_history(payload)
    frames = {
        s: pd.DataFrame(v["rows"], columns=v["columns"], index=pd.to_datetime(v["dates"]))
        for s, v in saved["prices"].items()
    }
    return frames, {s: instrument_from_row(v) for s, v in saved["metadata"].items()}


def board_lots(codes, provided):
    """Require explicit board lots for each tradable HK stock.

    Args:
        codes: Canonical symbols.
        provided: Supplied share units.

    Returns:
        Units keyed by normalized code.

    Raises:
        ValueError: Missing, duplicate or invalid units.
    """
    lots = {normalize(k)[0]: v for k, v in (provided or {}).items()}
    if (
        set(lots) != set(codes)
        or len(lots) != len(provided or {})
        or any(type(v) is not int or v <= 0 for v in lots.values())
    ):
        raise ValueError("hk_lot_sizes_required")
    return lots


def terms_for(prices, frames, through):
    """Capture relevant corporate terms with the immutable study.

    Args:
        prices: Market reader.
        frames: Instrument frames in scope.
        through: Last requested day.

    Returns:
        Event terms keyed by date and then symbol.
    """
    result = {}
    for symbol, frame in frames.items():
        for row in prices.ledger.connection.execute(
            """SELECT * FROM corporate_events
                     WHERE symbol=? AND ex_date BETWEEN ? AND ?""",
            (symbol, str(frame.index[0].date()), str(through)),
        ):
            result.setdefault(row["ex_date"], {})[symbol] = {
                "ratio": row["ratio"],
                "cash": row["cash_per_share"],
            }
    return result
