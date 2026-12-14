"""Execute Desk calculations inside the owning role's run directory."""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from backtest.declarative import BacktestRequest, TOOL_NAME as DECLARATIVE_BACKTEST
from backtest.declarative_process import run_isolated
from backtest.frozen import frozen_benchmark_entry
from backtest.metric_keys import METRIC_KEY_CONDITIONS
from src.agent.tools import ToolRegistry
from src.tools.backtest_tool import BacktestTool
from src.tools.quantlib_tool import QuantlibCallTool
from src.tools.write_file_tool import WriteFileTool

from src.tools.redaction import RESULT_SINK, redact_payload, redact_text, redact_tool_result

from .contracts import EvidenceKind, EvidenceRecord
from .figures import _RATE_SCALES, _displayed_figures, _matches_display, _observed_figure, _window
from .ledger import _atomic_write_json, _digest

_CONFIG = Path("config.json")
_STRATEGY = Path("code/signal_engine.py")
_BACKTEST_OUTPUTS = (Path("run_card.json"), Path("artifacts/metrics.csv"))
_OHLCV = ("trade_date", "open", "high", "low", "close", "volume")
_BACKTEST_CLAIM = re.compile(
    r"back[ -]?test|simulated returns?|historical simulation|\bCAGR\b|\bsharpe\b|\bcalmar\b|"
    r"max(?:imum)?[ _-]+drawdown|回[测測]|年化收益|最大回撤|夏普|卡玛", re.I,
)
_BACKTEST_EXPLICIT = re.compile(r"back[ -]?test|simulated returns?|historical simulation|回[测測]", re.I)
_DRAWDOWN_ALIAS = re.compile(r"\bdrawdowns?\b|回撤", re.I)
_METRIC_FIELDS = (
    (re.compile(r"\bCAGR\b|annual(?:ized|ised)?[ _-]+returns?|年化收益", re.I), "annual_return"),
    (re.compile(r"total[ _-]+returns?|总收益|累计收益", re.I), "total_return"),
    (re.compile(r"max(?:imum)?[ _-]+drawdown|最大回撤", re.I), "max_drawdown"),
    (re.compile(r"\bsharpe\b|夏普", re.I), "sharpe"),
    (re.compile(r"\bcalmar\b|卡玛", re.I), "calmar"),
    (re.compile(r"trade[ _-]+count|交易笔数", re.I), "trade_count"),
    (re.compile(r"win[ _-]+rate|胜率", re.I), "win_rate"),
    (re.compile(r"\bsortino\b", re.I), "sortino"),
)
_RATE_METRICS = frozenset({"annual_return", "total_return", "max_drawdown", "win_rate"})


@dataclass(frozen=True, slots=True)
class ComputeReceipt:
    """Record the executed tool, inputs, outputs, UTC timestamps and exit status.

    Attributes:
        tool: Registered tool name.
        arguments_hash: SHA-256 of the normalized execution arguments.
        inputs: Archived input paths and their SHA-256 digests.
        outputs: Archived output paths and their SHA-256 digests.
        started_at: UTC time the tool was dispatched.
        finished_at: UTC time the tool returned.
        status: Tool's outcome.
        exit_code: Subprocess exit status when applicable.
    """

    tool: str
    arguments_hash: str
    inputs: dict[str, str]
    outputs: dict[str, str]
    started_at: datetime
    finished_at: datetime
    status: str
    exit_code: int | None


@dataclass(frozen=True, slots=True)
class _Computation:
    directory: Path
    metrics: object
    parent_ids: frozenset[str]


def _error(reason: str) -> str:
    return json.dumps({"status": "error", "error": redact_text(reason)})


def _local(root: Path, relative: str | Path) -> Path:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or path.parts[:1] == ("~",):
        raise ValueError("Compute paths must stay relative to the node directory")
    for component in path.parts:
        root = root / component
        if root.is_symlink():
            raise ValueError("Compute paths cannot use symbolic links")
    return root


def _check_tree(root: Path) -> None:
    if any(path.is_symlink() for path in root.rglob("*")):
        raise ValueError("The compute directory cannot contain symbolic links")


def _archive(directory: Path, files: Mapping[str, bytes]) -> dict[str, str]:
    hashes = {}
    for name, content in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        content = redact_tool_result(content.decode("utf-8"), preserve_format=True).encode("utf-8")
        path.write_bytes(content)
        hashes[name] = sha256(content).hexdigest()
    return hashes


def _receipt(
    root: Path, tool: str, arguments: dict, started_at: datetime, finished_at: datetime,
    result: dict, inputs: Mapping[str, bytes], outputs: Mapping[str, bytes],
) -> Path:
    directory = _local(root, f"receipts/{uuid4().hex}")
    directory.mkdir(parents=True, exist_ok=False)
    receipt = ComputeReceipt(
        tool=tool, arguments_hash=_digest(redact_payload(arguments)),
        inputs=_archive(directory, {f"inputs/{name}": raw for name, raw in inputs.items()}),
        outputs=_archive(directory, outputs),
        started_at=started_at, finished_at=finished_at,
        status=result.get("status", "ok" if result.get("ok") is True else "error"),
        exit_code=result.get("exit_code"),
    )
    extra = {key: result[key] for key in ("entry_point", "isolation", "metric_keys") if key in result}
    _atomic_write_json(directory / "receipt.json", {**asdict(receipt), **extra})
    return directory


def _frozen_input_files(root: Path, manifest_path: Path) -> dict[str, bytes]:
    data = manifest_path.read_bytes()
    manifest = json.loads(data)
    benchmark = frozen_benchmark_entry(manifest)
    entries = list(manifest["frames"].values())
    if benchmark is not None:
        entries.append(benchmark)
    inputs = {str(manifest_path.relative_to(root)): data}
    for entry in entries:
        path = _local(manifest_path.parent, entry["path"])
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("Frozen input does not match its SHA-256 digest")
        inputs[str(path.relative_to(root))] = raw
    for raw in inputs.values():
        text = raw.decode("utf-8")
        if redact_tool_result(text, preserve_format=True) != text:
            raise ValueError("Desk compute inputs cannot contain credentials")
    return inputs


def _bar_stamp(row: Mapping, as_of: datetime, *, paged: bool) -> datetime:
    stamp = datetime.fromisoformat(row["trade_date"])
    if stamp.replace(tzinfo=stamp.tzinfo or timezone.utc) > as_of:
        raise ValueError("Frozen market observation contains bars beyond the evidence cutoff")
    if paged or "available_at" in row:
        available = datetime.fromisoformat(row["available_at"])
        if available.utcoffset() is None or available > as_of:
            raise ValueError("Frozen market bar availability is outside the evidence cutoff")
    return stamp


def _merge_market_pages(pages: Sequence[tuple[str, Mapping]], as_of: datetime) -> dict[str, list]:
    first = pages[0][1]
    symbols = tuple(first["_query"]["symbols"])
    coverage, provenance = first["_coverage"], first["_provenance"]
    total = first["_paging"]["total"]
    if (
        not symbols or len(set(symbols)) != len(symbols) or set(symbols) != coverage.keys()
        or set(symbols) != provenance.keys() or type(total) is not int or total <= 0
    ):
        raise ValueError("Invalid frozen market query coverage")
    positions = {}
    for _, page in pages:
        if (
            tuple(page["_query"]["symbols"]) != symbols or page["_query"]["interval"] != first["_query"]["interval"]
            or page["_coverage"] != coverage
            or page["_provenance"] != provenance or {key for key in page if not key.startswith("_")} != set(symbols)
            or any(not isinstance(page[code], (tuple, list)) for code in symbols)
        ):
            raise ValueError("Inconsistent frozen market query metadata")
        rows = [(code, row) for code in symbols for row in page[code]]
        meta = page["_paging"]
        offset, returned, page_total = (meta[key] for key in ("offset", "returned", "total"))
        if (
            any(type(value) is not int for value in (offset, returned, page_total))
            or page_total != total or returned != len(rows) or offset < 0 or not 0 < returned <= total - offset
        ):
            raise ValueError("Invalid frozen market page range")
        end = offset + returned
        if meta["next_offset"] != (end if end < total else None) or meta["complete"] is not (end == total):
            raise ValueError("Invalid frozen market page continuation")
        for index, item in enumerate(rows, start=offset):
            if positions.setdefault(index, item) != item:
                raise ValueError("Conflicting overlap in frozen market pages")
    if len(positions) != total:
        raise ValueError("Incomplete frozen market page coverage")

    dated = {code: {} for code in symbols}
    for code, row in positions.values():
        stamp = _bar_stamp(row, as_of, paged=True)
        window = coverage[code]
        if not date.fromisoformat(window["start_date"]) <= stamp.date() <= date.fromisoformat(window["end_date"]):
            raise ValueError("Frozen market bar outside its query window")
        if stamp in dated[code]:
            raise ValueError("Duplicate or conflicting frozen market bars at the same timestamp")
        dated[code][stamp] = row
    return {code: list(rows.values()) for code, rows in dated.items()}


def _freeze_observations(
    root: Path, config: dict, records: Sequence[EvidenceRecord], as_of: datetime,
    market_inputs: Mapping[str, tuple[str, Mapping]], parent_ids: frozenset[str] = frozenset(),
) -> tuple[Path, frozenset[str]]:
    interval = config.get("interval", "1D")
    start = datetime.fromisoformat(config["start_date"]).date()
    end = datetime.fromisoformat(config["end_date"]).date()
    symbols = [code.removeprefix("local:") for code in config["codes"]]
    if start > end:
        raise ValueError("Invalid frozen market date window")
    groups, legacy = {}, []
    for record in records:
        if record.kind is not EvidenceKind.OBSERVATION or record.source != "get_market_data":
            continue
        evidence_id = record.evidence_id
        observed_interval, payload = market_inputs.get(evidence_id, (None, record.value))
        if not isinstance(payload, Mapping):
            continue
        selected = not parent_ids or evidence_id in parent_ids
        if "_paging" not in payload:
            if selected and (observed_interval or "1D") == interval:
                legacy.append((evidence_id, payload))
            continue
        query = payload.get("_query")
        identity = query.get("sha256") if isinstance(query, Mapping) else None
        if (
            not isinstance(identity, str) or not re.fullmatch(r"[a-f0-9]{64}", identity)
            or not isinstance(query.get("interval"), str)
        ):
            if selected and any(symbol in payload for symbol in symbols):
                raise ValueError("Frozen market pages lack a bound query")
            continue
        if observed_interval is not None and observed_interval != query["interval"]:
            raise ValueError("Frozen market query interval differs from the observed interval")
        groups.setdefault(identity, []).append((evidence_id, payload))

    panels, used = {}, set()
    for pages in groups.values():
        if (
            parent_ids and all(key not in parent_ids for key, _ in pages)
            or all(page["_query"]["interval"] != interval for _, page in pages)
        ):
            continue
        covering = set()
        for _, page in pages:
            for symbol in symbols:
                window = page["_coverage"].get(symbol)
                if window and date.fromisoformat(window["start_date"]) <= start <= end <= date.fromisoformat(window["end_date"]):
                    covering.add(symbol)
        if not covering:
            continue
        merged = _merge_market_pages(pages, as_of)
        for symbol in covering:
            if symbol in panels:
                raise ValueError(f"Multiple frozen market queries cover {symbol}; cite the intended query")
            panels[symbol] = (merged[symbol], pages[0][1]["_provenance"][symbol])
        used.update(key for key, _ in pages)

    frames = {}
    directory = _local(root, f"frozen/{uuid4().hex}")
    directory.mkdir(parents=True)
    for symbol in symbols:
        if symbol in panels:
            bars, provenance = panels[symbol]
        else:
            bars, provenance = (), {}
            for key, payload in legacy:
                panel = payload.get(symbol)
                if isinstance(panel, Mapping) and panel.get("truncated") is False:
                    panel = panel.get("data")
                if isinstance(panel, (list, tuple)) and panel:
                    bars, provenance = panel, payload.get("_provenance", {}).get(symbol, {})
                    used.add(key)
                    break
        if not bars:
            raise ValueError(f"No complete frozen market observation for {symbol}")
        stamped = [(_bar_stamp(row, as_of, paged=False), row) for row in bars]
        modes = {stamp.utcoffset() is not None for stamp, _ in stamped}
        if len(modes) != 1:
            raise ValueError("Frozen market observations mix timezone-aware and naive bars")
        aware, = modes
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(_OHLCV)
        for _, row in sorted(stamped, key=lambda item: item[0]):
            writer.writerow(row.get(field) for field in _OHLCV)
        raw = buffer.getvalue().encode("utf-8")
        filename = f"frame-{len(frames)}.csv"
        (directory / filename).write_bytes(raw)
        frames[symbol] = {"path": filename, "sha256": sha256(raw).hexdigest()}
        if aware and (timezone_name := provenance.get("timezone")):
            frames[symbol]["timezone"] = timezone_name
    manifest = directory / "manifest.json"
    _atomic_write_json(manifest, {"schema_version": 1, "interval": interval, "frames": frames})
    return manifest, frozenset(used)


def _contains_file_reference(value: object) -> bool:
    if isinstance(value, dict):
        return "__data_ref__" in value or any(_contains_file_reference(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_file_reference(item) for item in value)
    return False


def _run_backtest(
    root: Path, registry: ToolRegistry, arguments: dict, records: Sequence[EvidenceRecord],
    parent_ids: frozenset[str], as_of: datetime,
    market_inputs: Mapping[str, tuple[str, Mapping]], *, isolation_limits: Mapping | None = None,
) -> tuple[str, _Computation | None]:
    config_path = _local(root, _CONFIG)
    strategy_path = _local(root, _STRATEGY)
    authored_bytes = config_path.read_bytes()
    authored_config = authored_bytes.decode("utf-8")
    config = json.loads(authored_config)
    strategy = strategy_path.read_bytes()
    strategy_text = strategy.decode("utf-8")
    if (
        redact_tool_result(authored_config, preserve_format=True) != authored_config
        or redact_text(strategy_text) != strategy_text
    ):
        raise ValueError("Desk compute inputs cannot contain credentials")
    if {"idea_id", "artifact_id"} & config.keys():
        raise ValueError("Desk backtests cannot write to the project library")
    # The engine's frozen branch consumes the local manifest and disables live
    # enrichment. Freeze only the authorized market observations selected here.
    manifest_path = config.get("frozen_data_manifest")
    if isolation_limits is not None and manifest_path is not None:
        raise ValueError("Desk backtests use visible market evidence. Omit frozen_data_manifest.")
    if manifest_path is None:
        manifest, used = _freeze_observations(root, config, records, as_of, market_inputs, parent_ids)
        parent_ids |= used
    else:
        path = Path(manifest_path)
        manifest = _local(root, path.relative_to(root) if path.is_absolute() else path)
    inputs = _frozen_input_files(root, manifest)
    end = datetime.fromisoformat(config["end_date"])
    if (end if end.utcoffset() is not None else end.replace(tzinfo=timezone.utc)) > as_of:
        raise ValueError("Backtest dates exceed the evidence cutoff")

    # Use a temporary effective config because the shared loader resolves its
    # manifest against subprocess CWD. Preserve the authored config for retries.
    config["frozen_data_manifest"] = str(manifest)
    for name in _BACKTEST_OUTPUTS:
        _local(root, name).unlink(missing_ok=True)
    _atomic_write_json(config_path, config)
    inputs[str(_CONFIG)] = config_path.read_bytes()
    inputs[str(_STRATEGY)] = strategy
    roots = replace(registry.policy.file_roots, runs=str(root), confined_writes=root)
    started = datetime.now(timezone.utc)
    try:
        if isolation_limits is None:
            result = json.loads(redact_tool_result(BacktestTool(roots=roots).execute(**arguments)))
        else:
            from .isolated_backtest import run_authored_backtest

            raw = run_authored_backtest(
                root, inputs, _BACKTEST_OUTPUTS, timeout_seconds=isolation_limits["timeout_seconds"],
            )
            result = json.loads(redact_tool_result(json.dumps(raw)))
    finally:
        finished = datetime.now(timezone.utc)
        _local(root, _CONFIG)
        config_path.write_bytes(authored_bytes)
    _check_tree(root)
    outputs = {}
    metrics = None
    if result["status"] == "ok":
        outputs = {str(name): _local(root, name).read_bytes() for name in _BACKTEST_OUTPUTS}
        metrics = redact_payload(json.loads(outputs["run_card.json"])["metrics"], sink=RESULT_SINK)
        outputs["metrics.json"] = json.dumps(metrics, allow_nan=False, indent=2).encode("utf-8")
        outputs["compute.py"] = strategy
    directory = _receipt(root, "backtest", arguments, started, finished, result, inputs, outputs)
    if metrics is None:
        return json.dumps(result), None
    return json.dumps({"status": "ok", "metrics": metrics}), _Computation(directory, metrics, parent_ids)


def _run_quantlib(
    root: Path, registry: ToolRegistry, arguments: dict, parent_ids: frozenset[str],
) -> tuple[str, _Computation | None]:
    if _contains_file_reference(arguments):
        raise ValueError("Use inline values from visible evidence for Desk calculations")
    if redact_payload(arguments) != arguments:
        raise ValueError("Desk compute inputs cannot contain credentials")
    tool = QuantlibCallTool(roots=replace(registry.policy.file_roots, confined_writes=root))
    started = datetime.now(timezone.utc)
    result = json.loads(redact_tool_result(tool.execute(**arguments)))
    finished = datetime.now(timezone.utc)
    if arguments.get("action") != "call":
        return json.dumps(result), None
    if result.get("truncated"):
        result = {"ok": False, "error": "Calculation exceeded the tool's result limit"}
    metrics = result.get("result") if result.get("ok") is True else None
    inputs = {"arguments.json": json.dumps(arguments, allow_nan=False, indent=2).encode("utf-8")}
    outputs = {}
    if metrics is not None:
        script = (
            '"""Replay the recorded Desk calculation."""\n'
            "import json\n"
            "from src.config.accessor import get_env_config\n"
            "from src.tools.path_utils import FileRoots\n"
            "from src.tools.quantlib_tool import QuantlibCallTool\n\n"
            f"arguments = json.loads({json.dumps(arguments, allow_nan=False)!r})\n"
            "tool = QuantlibCallTool(roots=FileRoots.from_config(get_env_config().api))\n"
            'print(json.dumps(json.loads(tool.execute(**arguments))["result"], indent=2))\n'
        )
        outputs = {"metrics.json": json.dumps(metrics, allow_nan=False, indent=2).encode("utf-8"),
                   "compute.py": script.encode("utf-8")}
    directory = _receipt(root, "quantlib_call", arguments, started, finished, result, inputs, outputs)
    return json.dumps(result), None if metrics is None else _Computation(directory, metrics, parent_ids)


def _run_declarative(
    root: Path, arguments: dict, records: Sequence[EvidenceRecord], parent_ids: frozenset[str],
    as_of: datetime, market_inputs: Mapping[str, tuple[str, Mapping]], limits: Mapping,
) -> tuple[str, _Computation | None]:
    request = BacktestRequest.parse(arguments)
    if not parent_ids:
        raise ValueError("Declarative backtests require visible market evidence IDs")
    if date.fromisoformat(request.end_date) > as_of.date():
        raise ValueError("Backtest dates exceed the evidence cutoff")
    config = request.model_dump(exclude_none=True)
    manifest, used = _freeze_observations(root, config, records, as_of, market_inputs, parent_ids)
    _atomic_write_json(manifest.with_name("request.json"), config)
    inputs = _frozen_input_files(root, manifest)
    inputs["request.json"] = manifest.with_name("request.json").read_bytes()
    run_dir = _local(root, f"backtests/{uuid4().hex}")
    run_dir.mkdir(parents=True)
    started = datetime.now(timezone.utc)
    result = run_isolated(
        manifest.parent, run_dir,
        timeout_seconds=limits["timeout_seconds"], memory_limit_mb=limits["memory_limit_mb"],
    )
    result["entry_point"] = DECLARATIVE_BACKTEST
    finished = datetime.now(timezone.utc)
    metrics = None
    outputs = {}
    if result["status"] == "ok":
        outputs = {str(name): _local(run_dir, name).read_bytes() for name in _BACKTEST_OUTPUTS}
        metrics = redact_payload(json.loads(outputs["run_card.json"])["metrics"], sink=RESULT_SINK)
        keys = json.loads(_local(run_dir, "metric_keys.json").read_bytes())
        if (
            not isinstance(keys, list) or not all(isinstance(key, str) for key in keys)
            or not METRIC_KEY_CONDITIONS.keys() >= set(keys) >= metrics.keys()
        ):
            raise ValueError("Backtest worker returned undeclared or inconsistent metric keys")
        result["metric_keys"] = keys
        result["metrics"] = metrics
        outputs["metrics.json"] = json.dumps(metrics, allow_nan=False, indent=2).encode("utf-8")
    directory = _receipt(root, "backtest", config, started, finished, result, inputs, outputs)
    return json.dumps(result), None if metrics is None else _Computation(directory, metrics, used)


def _execute(
    run_dir: Path, node_id: str, registry: ToolRegistry, name: str, arguments: dict,
    records: Sequence[EvidenceRecord], as_of: datetime,
    *, market_inputs: Mapping[str, tuple[str, Mapping]] | None = None,
    backtest_limits: Mapping | None = None,
) -> tuple[str, _Computation | None]:
    try:
        root = _local(run_dir.resolve(), f"nodes/{node_id}/compute")
        root.mkdir(parents=True, exist_ok=True)
        _check_tree(root)
        allowed, reason, arguments = registry.check_policy(name, dict(arguments))
        if not allowed:
            return _error(reason), None
        run_arg = arguments.pop("run_dir", None)
        if run_arg not in (None, ".", str(root)):
            raise ValueError("run_dir must be the node's compute directory")
        if name == "write_file":
            path, content = arguments["path"], arguments["content"]
            _local(root, path)
            if Path(path) not in (_CONFIG, _STRATEGY) or not isinstance(content, str):
                raise ValueError("Only config.json and code/signal_engine.py can be written")
            if redact_tool_result(content, preserve_format=True) != content:
                raise ValueError("Desk compute inputs cannot contain credentials")
            roots = replace(registry.policy.file_roots, runs=str(root), confined_writes=root)
            raw = WriteFileTool(roots=roots).execute(path=path, content=content, run_dir=str(root))
            return raw, None
        parents = arguments.pop("evidence_ids", [])
        visible = {record.evidence_id for record in records if record.kind is not EvidenceKind.FAILURE}
        if (
            not isinstance(parents, list) or not all(isinstance(key, str) for key in parents)
            or not visible.issuperset(parents)
        ):
            raise ValueError("Computation inputs must cite visible evidence")
        if name == "backtest":
            return _run_backtest(
                root, registry, {"run_dir": str(root)}, records, frozenset(parents), as_of, market_inputs or {},
                isolation_limits=backtest_limits,
            )
        if name == DECLARATIVE_BACKTEST:
            if backtest_limits is None:
                raise ValueError("Declarative backtest limits must be configured")
            return _run_declarative(
                root, arguments, records, frozenset(parents), as_of, market_inputs or {}, backtest_limits,
            )
        return _run_quantlib(root, registry, arguments, frozenset(parents))
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        return _error(f"Desk compute rejected the request: {exc}"), None


def _unmatched_backtest_figures(
    text: str, evidence_ids: tuple[str, ...], records: Sequence[EvidenceRecord],
) -> list[tuple[int, int]]:
    metrics = [
        record.value for record in records if record.evidence_id in evidence_ids
        and record.kind is EvidenceKind.COMPUTATION and record.execution_receipt is not None
        and record.source == "backtest" and isinstance(record.value, Mapping)
    ]
    unmatched = []
    for start, end, field, figure in _backtest_figures(text):
        observations = (_observed_figure(record.get(field), None) for record in metrics)
        valid_unit = figure.unit not in _RATE_SCALES or field in _RATE_METRICS
        if not valid_unit or field is None or not any(
            observed is not None and _matches_display(figure, *observed) for observed in observations
        ):
            unmatched.append((start, end))
    return unmatched


_METRIC_LABELS = (*_METRIC_FIELDS, *(
    (re.compile(r"(?<!\w)" + r"[\s_-]+".join(map(re.escape, key.split("_"))) + r"(?!\w)", re.I), key)
    for key in sorted(METRIC_KEY_CONDITIONS)
))


def _metric_row_key(cell: str) -> str | None:
    key = re.sub(r"[-\s]+", "_", cell.strip().strip("*_`").casefold())
    return key if key in METRIC_KEY_CONDITIONS else None


def _backtest_figures(text: str, *, report: bool = False, receipt_keys: frozenset[str] = frozenset()):
    """Locate backtest figures using the engine contract for all runs.

    The older Markdown call signature still supplies receipt_keys.
    """
    backtest_section = False
    table_fields = ()
    offset = 0
    for line in text.split("\n"):
        line_start = offset
        offset += len(line) + 1
        if line.lstrip().startswith("#"):
            backtest_section = bool(_BACKTEST_EXPLICIT.search(line) if report else
                                    _BACKTEST_CLAIM.search(line) or _DRAWDOWN_ALIAS.search(line))
            table_fields = ()
            continue
        is_table = "|" in line
        explicit = bool(_BACKTEST_EXPLICIT.search(line))
        cells = line.lstrip().removeprefix("|").removesuffix("|").split("|") if is_table else [line]
        row_field = _metric_row_key(cells[0]) if is_table else None
        if is_table and not tuple(_displayed_figures(line)):
            header = tuple(
                _metric_row_key(cell) or next((field for label, field in _METRIC_LABELS if label.search(cell)), None)
                for cell in cells
            )
            if any(header) or any(char.isalpha() for char in line):
                table_fields = header if any(header) else ()
            continue
        if report and not (backtest_section or explicit or is_table and (table_fields or row_field)):
            if not is_table and line.strip():
                table_fields = ()
            continue
        if not (row_field or backtest_section or _BACKTEST_CLAIM.search(line) or _DRAWDOWN_ALIAS.search(line)
                or any(label.search(line) for label, _ in _METRIC_LABELS) or is_table and table_fields):
            continue
        if not is_table and line.strip():
            table_fields = ()
        if is_table:
            line_start += len(line) - len(line.lstrip()) + int(line.lstrip().startswith("|"))
        previous_field = None
        for column, cell in enumerate(cells):
            # A phrase can match both a display alias and its canonical key.
            labels = sorted({
                (match.start(), field) for label, field in _METRIC_LABELS for match in label.finditer(cell)
            })
            if not any(field == "max_drawdown" for _, field in labels):
                labels.extend((match.start(), "max_drawdown") for match in _DRAWDOWN_ALIAS.finditer(cell))
                labels.sort()
            for figure in _displayed_figures(cell):
                local_labels = labels
                local_explicit = explicit
                if report and not is_table:
                    before, after = _window(cell, figure)
                    local_labels = [
                        (location, field) for location, field in labels
                        if figure.start - len(before) <= location <= figure.end + len(after)
                    ]
                    local_explicit = bool(_BACKTEST_EXPLICIT.search(before) or _BACKTEST_EXPLICIT.search(after))
                preceding = [field for location, field in local_labels if location < figure.start]
                field = (row_field if column else None) or (preceding[-1] if preceding else (
                    local_labels[0][1] if len(local_labels) == 1 else
                    table_fields[column] if is_table and column < len(table_fields) else previous_field
                ))
                if not report or local_explicit or field is not None and (backtest_section or is_table):
                    yield line_start + figure.start, line_start + figure.end, field, figure
            line_start += len(cell) + 1
            if is_table:
                previous_field = labels[0][1] if len(labels) == 1 else None
