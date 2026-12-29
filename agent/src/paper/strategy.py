"""Immutable strategy inputs shared by ordinary and comparison accounts."""

import ast
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import math
from pathlib import Path
import re
import sys
from subprocess import TimeoutExpired
from time import monotonic
from tempfile import TemporaryDirectory

import pandas as pd

from src.research_lab.provenance import evidence_json
from src.config.paths import get_runs_dir, get_swarm_runs_dir

from .ledger import encode
from .prices import normalize
from .sandbox import run_strategy


@dataclass(frozen=True)
class Strategy:
    """A canonical source/config pair, independent of the original run directory."""

    source: str
    config_json: str

    @property
    def digest(self) -> str:
        """Identify both the program and the parameters used to run it."""
        return sha256(encode([self.source, self.config_json]).encode()).hexdigest()

    @property
    def config(self) -> dict:
        """Return an independent copy of the frozen configuration."""
        return evidence_json(self.config_json)

    @property
    def interface(self) -> str:
        """Return the execution mode encoded by this frozen strategy.

        Returns:
            The dispatch mode used for Paper decisions.
        """
        from .personal import SOURCE

        if "order_symbols" in self.config:
            return "orders"
        return "personal" if self.source == SOURCE else "generate"

    @property
    def symbols(self) -> dict[str, str]:
        """Map signal engine identifiers to execution symbols."""
        from backtest.engines._market_hooks import strip_local_prefix

        cfg = self.config
        codes = [strip_local_prefix(code) for code in cfg.get("alpha_portfolio", cfg)["codes"]]
        if "cash_execution" in cfg or "alpha_portfolio" in cfg:
            return {code: code for code in codes}
        return {
            name: normalize(code)[0]
            for name, code in zip(cfg.get("order_symbols", codes), codes, strict=True)
        }

    @property
    def differences(self) -> dict:
        """Explain execution differences before the account is created."""
        from .personal import SOURCE

        cfg = self.config
        market = normalize(next(iter(self.symbols.values())))[1]
        if "cash_execution" in cfg:
            policy = cfg["cash_execution"]
            slip = policy["slippage_bps"] / 10000
            return {"source": cfg["source"], "paper_source": "raw", "paper_slippage": slip,
                    "backtest_slippage": slip, "whole_shares": market == "us", "market": market,
                    "long_only": True, "execution": policy}
        return {
            "source": cfg.get("source", "tushare"),
            "paper_source": "raw",
            "paper_slippage": 0,
            # Personal validation uses the native Paper ledger, including its
            # raw opening fills. The vectorized engine is a separate reference.
            "backtest_slippage": 0 if self.source == SOURCE else cfg.get(
                "slippage" if market == "cn_a" else f"slippage_{market}", 0.0005 if market == "us" else 0.001
            ),
            "whole_shares": market == "us",
            "long_only": True,
            "market": market,
        }


@dataclass(frozen=True)
class BoundStrategy:
    """Frozen Paper decision inputs and their original attachment."""

    strategy: Strategy
    stored_at: str
    receipt: dict


def execution_terms(db, account, strategy: Strategy) -> tuple[str, str]:
    """Fingerprint the active strategy's execution inputs and compute its target fees.

    Args:
        db: Paper ledger connection in the caller's transaction.
        account: Current account row after applying strategy overrides.
        strategy: Frozen strategy identifying the relevant instruments.

    Returns:
        Execution digest and the canonical fee parameters for each daily target.

    Raises:
        ValueError: Execution settings or instrument metadata are missing or inconsistent.
    """
    from .fees import schedule_defaults, snapshot
    from .fill import HK_DEFAULT_LOT, RULES_VERSION

    try:
        symbols = sorted(set(strategy.symbols.values()))
        market = normalize(symbols[0])[1]
        instruments = [tuple(row) for row in db.execute(
            """SELECT symbol,market,currency,listing_date,is_etf FROM symbols
               WHERE symbol IN (SELECT value FROM json_each(?)) ORDER BY symbol""", (encode(symbols),)
        )]
        if (len(instruments) != len(symbols)
                or any(row[1] != market or row[2] != account["base_currency"] or row[4] not in (0, 1)
                       for row in instruments)):
            raise ValueError
        schedule = account["fee_schedule"]
        overrides = evidence_json(account["fee_overrides"]).get(market, {})
        fees = snapshot(schedule, market, overrides)
        lots = evidence_json(account["hk_lot_sizes"]) if market == "hk" else {}
        fields = [
            account["id"], account["binding_id"], account["base_currency"], account["rules_version"], RULES_VERSION,
            account["isolation_level"], evidence_json(account["initial_state"]).get("interval", "1D"),
            instruments, [lots.get(s, HK_DEFAULT_LOT) for s in symbols] if market == "hk" else [],
            fees, schedule_defaults(schedule, market),
        ]
        return sha256(encode(fields).encode()).hexdigest(), encode(fees)
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError, IndexError, RecursionError) as exc:
        raise ValueError("strategy_digest_mismatch") from exc


def check_execution_terms(db, account, binding: BoundStrategy):
    """Check the active receipt and daily fee snapshots against the attachment.

    Args:
        db: Connection reading the ledger or committing settlement.
        account: Current strategy account.
        binding: Strategy prepared for this settlement or review.

    Raises:
        ValueError: Execution terms differ from the original binding.
    """
    pin = db.execute("SELECT value FROM meta WHERE key=?", ("execution:" + account["binding_id"],)).fetchone()
    if pin is None and "execution_sha256" not in binding.receipt:
        return  # A legacy attachment has no execution baseline.
    execution, fees = execution_terms(db, account, binding.strategy)
    if (not pin or pin[0] != execution or binding.receipt.get("execution_sha256") != execution
            or db.execute(
                """SELECT 1 FROM strategy_targets WHERE account_id=? AND binding_id=?
                   AND fee_params!=? LIMIT 1""", (account["id"], account["binding_id"], fees),
            ).fetchone()):
        raise ValueError("strategy_digest_mismatch")


def read_binding(db, account) -> BoundStrategy:
    """Verify the active strategy before settlement or research review.

    Args:
        db: Paper ledger connection.
        account: Snapshot of the strategy account.

    Returns:
        The single version consistent with the account and its attachment.

    Raises:
        ValueError: Stored records are missing or inconsistent.
    """
    versions = db.execute(
        """SELECT source,sha256,effective_from_utc,stored_at_utc FROM strategy_versions
           WHERE account_id=? AND binding_id=?""",
        (account["id"], account["binding_id"]),
    ).fetchmany(2)
    attached = db.execute(
        """SELECT instant,detail,code FROM events WHERE account_id=? AND kind='strategy'
           AND code IN ('attach','detach') ORDER BY id DESC LIMIT 1""",
        (account["id"],),
    ).fetchone()
    if len(versions) != 1 or not attached or attached[2] != "attach":
        raise ValueError("strategy_digest_mismatch")
    source, digest, effective, stored = versions[0]
    strategy = Strategy(source, account["strategy_config"])
    try:
        receipt = evidence_json(attached[1])
    except (ValueError, TypeError) as exc:
        raise ValueError("strategy_digest_mismatch") from exc
    if (
        strategy.digest != digest
        or strategy.interface != account["strategy_interface"]
        or attached[0] != effective
        or effective != stored
        or not isinstance(receipt, dict)
        or receipt.get("binding_id") != account["binding_id"]
        or receipt.get("version") != digest
    ):
        raise ValueError("strategy_digest_mismatch")
    # Legacy receipts lack both pins. A null report is valid for a frozen
    # simulation. Only project review needs the actual backtest on disk.
    if "run_ref_sha256" in receipt or "report_sha256" in receipt:
        path = account["strategy_path"]
        report = receipt.get("report_sha256")
        if (
            not isinstance(path, str)
            or receipt.get("run_ref_sha256") != sha256(path.encode()).hexdigest()
            or "report_sha256" not in receipt
            or (report is not None and (not isinstance(report, str) or not re.fullmatch("[a-f0-9]{64}", report)))
        ):
            raise ValueError("strategy_digest_mismatch")
    binding = BoundStrategy(strategy, stored, receipt)
    check_execution_terms(db, account, binding)
    from backtest.strategy_replay import verify_runtime

    verify_runtime(strategy.config, strategy.source)
    if "alpha_portfolio" in strategy.config:
        from src.factors.strategy_run import verify_portfolio

        verify_portfolio(strategy.config, source)
    # Earlier decisions can still feed a deferred NAV close.
    if db.execute(
        """SELECT 1 FROM strategy_targets
           WHERE account_id=? AND binding_id=? AND version_sha256!=? LIMIT 1""",
        (account["id"], account["binding_id"], digest),
    ).fetchone():
        raise ValueError("strategy_digest_mismatch")
    return binding


def _validate_source(source, method="generate"):
    from backtest.signal_timing import validate_signal_timing
    from .matching.strategy_exec import _SourceView, _validate_source as validate_strategy

    path = Path("signal_engine.py")
    validate_strategy(path, source)
    validate_signal_timing(_SourceView(path, source))
    tree = ast.parse(source)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SignalEngine"]
    if len(classes) != 1 or not any(
        isinstance(n, ast.FunctionDef) and n.name == method for n in classes[0].body
    ):
        raise ValueError(f"Expected SignalEngine.{method}")
    allowed = (
        "src.quantlib",
        "src.factors.base",
        "src.factors.portfolio",
        "src.factors.registry",
        "src.factors.zoo",
        "src.factors.factor_analysis_core",
    )
    numeric = {
        "numpy",
        "pandas",
        "scipy",
        "math",
        "statistics",
        "decimal",
        "datetime",
        "collections",
        "functools",
        "typing",
        "itertools",
        "dataclasses",
        "operator",
        "warnings",
        "re",
        "copy",
        "__future__",
        "numbers",
        "enum",
        "bisect",
    }
    forbidden = {
        "sys",
        "importlib",
        "builtins",
        "modules",
        "environ",
        "getenv",
        "__import__",
        "__dict__",
        "os",
        "subprocess",
        "socket",
    }
    from backtest.strategy_replay import SKLEARN_IMPORTS

    imported = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for name in node.names:
            if isinstance(node, ast.ImportFrom):
                if node.level or name.name in forbidden or name.name == "*":
                    raise ValueError("unsupported_strategy_import")
                module = node.module or ""
            else:
                module = name.name
            model_import = isinstance(node, ast.ImportFrom) and f"{module}.{name.name}" in SKLEARN_IMPORTS
            if not model_import and module.split(".")[0] not in numeric and not any(
                module == m or module.startswith(m + ".") for m in allowed
            ):
                raise ValueError(f"unsupported_strategy_import: {module}")
            imported.add(name.asname or name.name.split(".")[0])
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in forbidden:
            root = node.value
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name) and root.id in imported:
                raise ValueError("unsupported_strategy_attribute")


def load_run(run_dir: str | Path, *, report_sha256: str | None = None) -> Strategy:
    """Freeze a daily, single-market backtest without importing user code.

    Args:
        run_dir: Existing backtest under the configured run or swarm run root.
        report_sha256: Require an exact local report and its manifest-listed strategy inputs.

    Returns:
        An immutable strategy with canonical JSON configuration.

    Raises:
        ValueError: The files escape the run or require unsupported semantics.
    """
    return _load_run_with_report(run_dir, report_sha256=report_sha256)[0]


def _load_run_with_report(run_dir, *, report_sha256=None):
    """Return frozen inputs and the digest of the exact card used to load them."""
    from backtest.engines._market_hooks import strip_local_prefix

    from backtest.runner import BacktestConfigSchema

    hashes = None
    auto_pin = report_sha256 is None
    if not auto_pin:
        from src.projects.lifecycle import local_run, verify_report

        candidate = local_run(str(run_dir))
        card = verify_report(candidate, report_sha256)
        hashes = {entry["path"]: entry["sha256"] for entry in card.get("artifacts", [])}
        if candidate.suffix == ".py":
            raise ValueError("A pinned strategy requires a report directory")
    else:
        candidate = Path(run_dir).expanduser()
    if candidate.suffix == ".py":
        from src.paper.matching.strategy_exec import _resolve_strategy_source, _declared_universe
        from .migration import _symbol

        _, source = _resolve_strategy_source(str(candidate))
        _validate_source(source, "generate_signals")
        universe = _declared_universe(source)
        if not universe:
            raise ValueError("declare_strategy_UNIVERSE")
        codes = [
            _symbol(c, "cn_a" if len(c) == 6 else "hk") if c.isdigit() else normalize(c)[0] for c in universe
        ]
        if len(set(codes)) != len(codes) or len({normalize(c)[1] for c in codes}) != 1:
            raise ValueError("single_market_distinct_symbols_required")
        return Strategy(
            source, encode({"codes": codes, "order_symbols": universe, "interval": "1D", "engine": "daily"})
        ), None
    root = (candidate if candidate.is_absolute() else get_runs_dir() / candidate).resolve()
    if not any(base.resolve() in root.parents for base in (get_runs_dir(), get_swarm_runs_dir())):
        raise ValueError("outside_run_roots")

    if report_sha256 is None and ((root / "run_card.json").exists() or (root / "run_card.json").is_symlink()):
        from src.projects.lifecycle import _document

        card, report_sha256 = _document(root, "run_card.json")
        # A card without a manifest can supply legacy runtime metadata.
        # Project linking still requires both strategy files in the manifest.
        if "artifacts" in card and card["artifacts"] != []:
            try:
                hashes = {entry["path"]: entry["sha256"] for entry in card["artifacts"]}
                if len(hashes) != len(card["artifacts"]):
                    raise ValueError("Duplicate strategy artifact")
            except (TypeError, KeyError) as exc:
                raise ValueError("Invalid strategy artifact manifest") from exc

    from src.personal.report import has_personal_report

    if hashes is None and has_personal_report(root):
        raise ValueError("Personal report artifacts missing. Restore the original or rerun the backtest.")

    def read(name):
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"invalid_strategy_file: {name}")
        if hashes is None:
            return path.read_text(encoding="utf-8")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != hashes.get(name):
            raise ValueError(f"Missing or changed {name}. Run the backtest again before binding.")
        return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")

    config = evidence_json(read("config.json"))
    if "order_symbols" in config:
        raise ValueError("order_strategy_requires_file")
    schema = BacktestConfigSchema.model_validate(config)
    if schema.engine != "daily" or schema.interval != "1D":
        raise ValueError("daily_strategy_required")
    for key in (
        "rebalance_mask",
        "intentional_signal_delay_bars",
        "fundamental_fields",
        "event_feeds",
        "optimizer",
        "extra_slippage_bps",
        "extra_fields",
        "selected_factors",
        "factors",
        "alpha_metas",
        "alpha_ids",
        "factor_ids",
        "alphas",
    ):
        if config.get(key):
            raise ValueError(f"unsupported_strategy_option: {key}")
    if schema.execution_cost_multiplier != 1 or not 0 < float(config.get("leverage", 1)) <= 1:
        raise ValueError("unsupported_strategy_cost_or_leverage")
    codes = [normalize(strip_local_prefix(c)) for c in schema.codes]
    if len(set(codes)) != len(codes) or len({market for _, market in codes}) != 1:
        raise ValueError("single_market_distinct_symbols_required")
    source = read("code/signal_engine.py")
    if auto_pin and hashes is not None:
        from src.research_lab.provenance import check_artifacts

        check_artifacts(root, card)
    _validate_source(source)
    if "research_panel" in config:
        from src.projects.panel import contract

        contract(config)
    if "alpha_portfolio" in config:
        from src.factors.strategy_run import verify_portfolio
        verify_portfolio(config, source)
    elif "cash_execution" in config:
        from backtest.paper_replay import prepare_python_cash

        prepare_python_cash(config, source)
    if "alpha_portfolio" not in config and report_sha256 is not None:
        from backtest.strategy_replay import verify_runtime

        provenance = card.get("reproducibility", {})
        if "strategy_runtime" in provenance:
            config["_strategy_runtime"] = provenance["strategy_runtime"]
            verify_runtime(config, source)
    return Strategy(source, encode(config)), report_sha256


def evaluate_strategy(
    strategy: Strategy, bars: dict, day: date, timeout: float, *, state=None, deadline: float | None = None
) -> tuple[dict | list, str]:
    """Compute a target from previous sessions, keeping strategy code in a child.

    Args:
        strategy: Frozen run.
        bars: Execution symbol to dated daily bars.
        day: Market-local execution date, excluded from the input.
        state: Optional pre-open legacy strategy account snapshot.
        timeout: Subprocess timeout in seconds.
        deadline: Optional monotonic deadline across both decisions and their setup.

    Returns:
        Normalized long-only weights or account orders, and isolation status.

    Raises:
        ValueError: Missing history, malformed protocol or invalid weights.
    """
    from backtest.engines.base import normalize_weights

    from backtest.strategy_replay import verify_runtime

    config = strategy.config
    verify_runtime(config, strategy.source)
    if config.get("start_date"):
        from datetime import timedelta
        from .calendar import require_sessions

        market = normalize(next(iter(strategy.symbols.values())))[1]
        observed = set().union(*(bars[s].keys() for s in strategy.symbols.values()))
        require_sessions(market, date.fromisoformat(config["start_date"][:10]), day - timedelta(days=1), observed)
    inputs = {}
    for name, symbol in strategy.symbols.items():
        rows = [
            [when.isoformat(), *[float(getattr(bar, k)) for k in ("open", "high", "low", "close", "volume")]]
            for when, bar in sorted(bars[symbol].items())
            if when < day
        ]
        if not rows and not strategy.config.get("alpha_portfolio", {}).get("membership"):
            raise ValueError(f"missing_strategy_history: {symbol}")
        inputs[name] = rows
    payload = {"parameters": config.get("signal_parameters", {}), "bars": inputs, "day": day.isoformat()}
    portfolio = config.get("alpha_portfolio", {})
    if portfolio.get("membership") or portfolio.get("retired"):
        payload["align_universe"] = True
    if "order_symbols" in config:
        payload["state"] = state or {"cash": 0, "positions": []}
    custom = not portfolio and strategy.interface != "personal"
    if "_strategy_runtime" in config:
        payload["strategy_runtime"] = config["_strategy_runtime"]
    if config.get("research_panel"):
        from src.projects.panel import append_inputs

        payload["fields"] = append_inputs(config, inputs)
    payload["custom"] = custom
    payload["symbols"] = list(inputs)
    frozen = encode(payload)
    script = Path(__file__).with_name("_signal.py")

    def _decision():
        # The child can write its snapshot. Never reuse it for the repeatability check.
        with TemporaryDirectory(prefix="paper-signal-") as directory:
            path = Path(directory)
            (path / "signal_engine.py").write_text(strategy.source, encoding="utf-8")
            (path / "inputs.json").write_text(frozen, encoding="utf-8")
            try:
                raw, isolation = run_strategy(path, sys.executable, script, timeout, deadline=deadline)
            except TimeoutExpired:
                raise ValueError("Paper strategy timed out. Check strategy runtime and retry.") from None
            decision = evidence_json(raw)
            if deadline is not None and monotonic() >= deadline:
                raise ValueError("Paper strategy timed out. Check strategy runtime and retry.")
            return decision, isolation

    values, level = _decision()
    if custom:
        repeated, other_level = _decision()
        if level != other_level or encode(values) != encode(repeated):
            raise ValueError("non_reproducible_strategy: isolated decisions differ")
    if "order_symbols" in strategy.config:
        from .matching.strategy_api import parse_orders

        if not isinstance(values, list):
            raise ValueError("expected_strategy_orders")
        orders = []
        for order in parse_orders(values, str(day)):
            if order["limit"] is not None and (not math.isfinite(order["limit"]) or order["limit"] <= 0):
                raise ValueError("invalid_strategy_limit")
            if (
                order["symbol"] not in inputs
                or not 0 < order["qty"] <= 2**63 - 1
                or int(order["qty"]) != order["qty"]
            ):
                raise ValueError("invalid_strategy_order")
            order["qty"] = int(order["qty"])
            order["symbol"] = strategy.symbols[order["symbol"]]
            orders.append(order)
        return orders, level
    if (
        not isinstance(values, dict)
        or set(values) != set(inputs)
        or any(type(v) not in (float, int) or not math.isfinite(v) for v in values.values())
    ):
        raise ValueError("invalid_strategy_weights")
    frame = pd.DataFrame([values], columns=sorted(values)).clip(-1, 1)
    weights = normalize_weights(frame).clip(lower=0).iloc[0]
    return {symbol: float(weights[name]) for name, symbol in strategy.symbols.items()}, level
