"""Freeze historical evidence and replay time-bounded tool requests."""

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
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml


TASKS_PATH = Path(__file__).with_name("tasks.yaml")
ONLINE_ACQUISITION = "public-market-tool"
PACK_ACQUISITION = "public-market-pack"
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
    required.update(f"{symbol}.{field}" for symbol in case["symbols"] for field in ("close", "prior_close"))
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
    if evidence.get("acquisition") == PACK_ACQUISITION:
        _validate_pack(case, evidence, cutoff)


def _validate_pack(case, evidence, cutoff):
    from src.tools._sec_filing_text import _PASSAGE_CHARS

    from .pack import _coverage_row, _filing_time, _ohlcv, _pack_requirements

    coverage = evidence["coverage"]
    if coverage["missing"]:
        raise ValueError(f"{case['id']}: incomplete pack coverage")
    requirements, exclusions = _pack_requirements(case, _pack_settings())
    if coverage["excluded"] != exclusions:
        raise ValueError(f"{case['id']}: invalid pack exclusions")
    required_prices = {symbol: set(spec["prices"]) for symbol, spec in requirements.items()}
    if {symbol: set(entries) for symbol, entries in evidence["prices"].items()} != required_prices:
        raise ValueError(f"{case['id']}: missing required frozen price series")
    required_filings = {symbol: spec["primary_filings"] for symbol, spec in requirements.items() if "primary_filings" in spec}
    if {symbol: set(forms) for symbol, forms in evidence["filings"].items()} != {
        symbol: set(forms) for symbol, forms in required_filings.items()
    }:
        raise ValueError(f"{case['id']}: missing required SEC forms")
    expected = []
    for symbol, intervals in evidence["prices"].items():
        for interval, entry in intervals.items():
            rows = entry["rows"]
            stamps = [row["trade_date"] for row in rows]
            if not stamps or stamps != sorted(set(stamps)):
                raise ValueError(f"{symbol} {interval}: empty, duplicate or unsorted bars")
            for row in rows:
                if (not entry["start_date"] <= row["trade_date"][:10] <= entry["end_date"]
                        or _time(row["available_at"]) > cutoff):
                    raise ValueError(f"{symbol} {interval}: bar outside frozen coverage")
                _ohlcv(row)
            expected.append(_coverage_row("get_market_data", symbol, interval, rows, "trade_date"))
    for symbol, forms in evidence["filings"].items():
        for form, entry in forms.items():
            rows = entry["rows"]
            required = required_filings[symbol][form]
            accessions = {row["accession_number"] for row in rows}
            documents = entry["documents"]
            if len(rows) != required["count"] or len(accessions) != len(rows) or set(documents) != accessions:
                raise ValueError(f"{symbol} {form}: missing required SEC primary documents")
            for row in rows:
                stamp = _filing_time(row)
                if (stamp is None or stamp != _time(row["available_at"]) or stamp > cutoff or row["form"] != form
                        or not row["document_url"]):
                    raise ValueError(f"{symbol} {form}: filing outside frozen coverage")
                document = documents[row["accession_number"]]
                sections = document["sections"]
                if (set(sections) - {""} != set(required["items"])
                        or not re.fullmatch(r"[0-9a-f]{64}", document["html_sha256"])
                        or any(not passages or any(
                            not passage["text"].strip() or len(passage["text"]) > _PASSAGE_CHARS
                            for passage in passages
                        ) for passages in sections.values())):
                    raise ValueError(f"{row['accession_number']}: missing or invalid SEC primary text")
            expected.append(_coverage_row("get_sec_filings", symbol, form, rows, "filing_date"))
            expected.append(_coverage_row("get_sec_filings", symbol, f"{form} primary text", rows, "filing_date"))
    for item in evidence["tools"]:
        if item["name"] == "search_symbol":
            expected.append({
                "tool": "search_symbol", "symbol": item["arguments"]["query"], "selection": "identity",
                "count": 1, "first": item["available_at"], "last": item["available_at"],
            })
    if sorted(map(_json, coverage["included"])) != sorted(map(_json, expected)):
        raise ValueError(f"{case['id']}: coverage inventory differs from frozen rows")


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


def tool_result(snapshot: dict, name: str, arguments: dict, *, collection: bool = False):
    """Slice a frozen dataset or replay a recorded exact receipt.

    Args:
        snapshot: Evidence envelope shared by the arms.
        name: Requested tool.
        arguments: Full tool arguments after any agreed normalization.
        collection: Use the SEC ledger page size for Desk collection.
    Returns:
        A detached copy of the frozen tool result.
    Raises:
        KeyError: If the request is outside the pack.
    """
    evidence = snapshot["evidence"]
    if evidence.get("acquisition") == PACK_ACQUISITION:
        from .pack import _price_slice, _sec_slice

        try:
            if name == "get_market_data":
                return _price_slice(evidence["prices"], arguments)
            if name == "get_sec_filings":
                return _sec_slice(evidence["filings"], arguments, collection=collection)
            if name == "get_stock_news":
                reason = next(row["reason"] for row in evidence["coverage"]["excluded"] if row["tool"] == name)
                return {"ok": False, "status": "error", "error": reason}
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise KeyError(f"Outside frozen pack (包外): {exc}") from None
    key = _tool_key(name, arguments)
    for item in evidence["tools"]:
        if _tool_key(item["name"], item["arguments"]) == key:
            return json.loads(_json(item["result"]))
    raise KeyError(f"No frozen receipt for tool {name} (包外)")


def _public_bars(**arguments):
    from backtest.loaders.base import NoAvailableSourceError
    from backtest.loaders.okx import DataLoader as OKXLoader
    from backtest.loaders.sina_loader import DataLoader as SinaLoader
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy
    from src.tools.market_data_tool import MarketDataTool

    policy = ToolPolicy.from_config(get_env_config())
    allowed, reason, arguments = policy("get_market_data", arguments)
    if not allowed:
        raise ValueError(f"Market data policy refused snapshot acquisition: {reason}")
    source = arguments["source"]
    loader = {SinaLoader.name: SinaLoader, OKXLoader.name: OKXLoader}[source]

    def pinned_loader(requested):
        if requested != source:
            raise NoAvailableSourceError(f"Snapshot source pinned to {source}")
        return loader

    return json.loads(MarketDataTool(roots=policy.file_roots).execute(**arguments, loader_resolver=pinned_loader))


def market_evidence(case: dict, fetch=_public_bars) -> dict:
    """Collect the registered closes from the repository's public research reader.

    Args:
        case: Resolved case with the two locked dates, source and interval.
        fetch: Read-only market data callable, injectable for offline validation.
    Returns:
        Facts and replay receipts restricted to the case's two session closes.
    Raises:
        ValueError: If the requested source, rows, identity or cutoff coverage differs.
    """
    facts, tools = {}, []
    source, interval = case["market_source"], case["source_interval"]
    for symbol in case["symbols"]:
        crypto = symbol.endswith("-USDT")
        if (source, interval) != (("okx", "1H") if crypto else ("sina", "1D")):
            raise ValueError(f"{case['id']}: unsupported close convention for {source} {interval}")
        request = {
            "codes": [symbol], "start_date": case["previous"], "end_date": case["day"],
            "source": source, "interval": interval, "max_rows": 0, "export_csv": False,
        }
        if not crypto:
            request["adjustment"] = "raw"
        response = fetch(**request)
        provenance = response.get("_provenance", {}).get(symbol, {})
        rows = response.get(symbol)
        unit = "USDT" if crypto else "USD"
        if (response.get("status") == "error" or response.get("_unresolved")
                or provenance.get("source") != source or provenance.get("fallback_used")
                or provenance.get("resolved_symbol", symbol) != symbol
                or provenance.get("quote_currency", unit if crypto else None) != unit
                or not crypto and provenance.get("adjustment") != "raw"
                or not isinstance(rows, list)):
            raise ValueError(f"{case['id']}: missing {source} coverage or provenance for {symbol}")
        by_time = {}
        for row in rows:
            stamp = datetime.fromisoformat(row["trade_date"])
            if crypto:
                # OKX loader preserves UTC values after dropping timezone metadata.
                stamp = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
                value = _decimal(row["close"])
            else:
                stamp = stamp.date()
                value = _decimal(row["close"])
            if stamp in by_time or value <= 0:
                raise ValueError(f"{case['id']}: duplicate or invalid {symbol} bar at {stamp}")
            by_time[stamp] = value
        retrieved_at = datetime.now(timezone.utc).isoformat()
        refs = []
        for date_key, field in (("previous", "prior_close"), ("day", "close")):
            day = date.fromisoformat(case[date_key])
            if crypto:
                start = datetime.combine(day, time.min, tzinfo=timezone.utc)
                expected = [start + timedelta(hours=hour) for hour in range(24)]
                bar = expected[-1]
                close_time = start + timedelta(days=1)
            else:
                expected = [day]
                bar = day
                close_time = datetime.combine(day, time(16), tzinfo=ZoneInfo("America/New_York"))
            if missing := [str(stamp) for stamp in expected if stamp not in by_time]:
                raise ValueError(f"{case['id']}: missing {symbol} {interval} bars {', '.join(missing)}")
            identifier = f"{symbol}.{field}"
            refs.append(identifier)
            facts[identifier] = {
                "value": str(by_time[bar]), "date": day.isoformat(), "unit": unit, "source": source,
                "locator": f"get_market_data/{source}/{symbol}/{interval}/{bar.isoformat()}/close",
                "observed_at": close_time.isoformat(), "available_at": close_time.isoformat(),
                "retrieved_at": retrieved_at, "adjustment": provenance.get("adjustment"),
            }
        tools.append({
            "name": "search_symbol", "arguments": {"query": symbol}, "available_at": case["cutoff"],
            "fact_ids": refs, "result": {"ok": True, "data": {"query": symbol, "candidates": [
                {"symbol": symbol, "market": "crypto" if crypto else "us_equity",
                 "currency": unit, "source": [source]},
            ]}},
        })
    # Replay the two certified closes per requested listing, without exposing
    # any auxiliary bars from the acquisition request.
    symbol_groups = [(symbol,) for symbol in case["symbols"]] + [tuple(case["symbols"])]
    for symbols in dict.fromkeys(symbol_groups):
        refs = [f"{symbol}.{field}" for symbol in symbols for field in ("prior_close", "close")]
        tools.append({
            "name": "get_market_data", "available_at": case["cutoff"], "fact_ids": refs,
            "arguments": {"codes": list(symbols), "start_date": case["previous"], "end_date": case["day"]},
            "result": {symbol: [
                {"evidence_id": identifier, "trade_date": facts[identifier]["date"],
                 "close": facts[identifier]["value"], "currency": facts[identifier]["unit"],
                 "source": facts[identifier]["source"]}
                for identifier in refs if identifier.rsplit(".", 1)[0] == symbol
            ] for symbol in symbols},
        })
    return {"acquisition": ONLINE_ACQUISITION, "facts": facts, "tools": tools}


def _publish_pack(root, cases, collected):
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{root.name}.", dir=root.parent) as temporary:
        stage = Path(temporary) / root.name
        envelopes = [freeze(stage, case, lambda case: collected[case["id"]]) for case in cases]
        with (root.parent / f".{root.name}.snapshot.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not root.exists():
                stage.rename(root)
                return envelopes
            if root.is_symlink() or {item.name for item in root.iterdir()} != {"evidence"}:
                raise ValueError("Existing run contains state outside its evidence directory")
            if any(read_snapshot(root, case)["evidence"].get("acquisition") != ONLINE_ACQUISITION for case in cases):
                raise ValueError("Existing evidence is not the original thin online pack")
            backup = root.with_name(f"{root.name}.thin_backup")
            if backup.exists() or backup.is_symlink():
                raise ValueError("Thin backup already exists")
            root.rename(backup)
            try:
                stage.rename(root)
            except OSError:
                backup.rename(root)
                raise
    return envelopes


def _pack_settings():
    return yaml.safe_load(TASKS_PATH.read_text(encoding="utf-8"))["pack"]


def _online(root, cases):
    from src.tools.sec_filings_tool import SecFilingsTool, get_primary_document

    from .pack import _collect, _primary_text

    settings = _pack_settings()
    sec = SecFilingsTool()

    @cache
    def fetch_bars(arguments):
        return _public_bars(**json.loads(arguments))

    @cache
    def fetch_filings(arguments):
        return json.loads(sec.execute(**json.loads(arguments)))

    @cache
    def fetch_document(url, accession, items):
        return _primary_text(
            {"accession_number": accession, "document_url": url}, items, get_primary_document,
        )

    collected = {}
    for case in cases:
        bundle = _collect(
            case, settings, lambda **args: fetch_bars(_json(args)), lambda **args: fetch_filings(_json(args)),
            lambda row, items: fetch_document(row["document_url"], row["accession_number"], tuple(items)),
        )
        print(_json({"case": case["id"], **bundle["coverage"]}), flush=True)
        collected[case["id"]] = bundle
    if incomplete := [key for key, bundle in collected.items() if bundle["coverage"]["missing"]]:
        raise ValueError(f"incomplete evidence for {', '.join(incomplete)}")
    return _publish_pack(root, cases, collected)


def main() -> None:
    """Freeze cases from an export or the explicitly enabled public reader."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    acquisition = parser.add_mutually_exclusive_group(required=True)
    acquisition.add_argument("--source", type=Path, help="Local facts and tools export keyed by case ID")
    acquisition.add_argument("--online", action="store_true", help="Collect full PIT coverage using public research tools")
    args = parser.parse_args()
    cases, _ = load_plan()
    root = run_path(args.run_id)
    try:
        if args.online:
            envelopes = _online(root, cases)
        else:
            source = _read(args.source)

            def collect(case):
                return {key: value for key, value in source[case["id"]].items() if key != "acquisition"}

            envelopes = [freeze(root, case, collect) for case in cases]
        for envelope in envelopes:
            print(envelope["case"]["id"], envelope["sha256"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"STOP: snapshot coverage failed: {exc}\n")


if __name__ == "__main__":
    main()
