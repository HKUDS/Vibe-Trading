"""Build a reproducible Alpha Zoo run using the existing sandboxed backtest tool."""

from datetime import date
from hashlib import sha256
import json
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.factors.universe_history import Action, ActionReference, Roster, validate_history
from src.tools.path_utils import FileRoots, safe_run_dir


class CashExecution(BaseModel):
    """Shared daily cash execution settings for Alpha and Python."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    rebalance: Literal["daily", "weekly", "monthly"] = "monthly"
    slippage_bps: float = Field(default=5, ge=0, lt=10000)
    max_participation: float = Field(default=0.05, gt=0, le=1)
    adv_window: int = Field(default=20, ge=1, le=252)
    impact_coefficient: float = Field(default=0, ge=0, le=1)
    etfs: list[str] = Field(default_factory=list)


class AlphaStrategyRequest(CashExecution):
    """Explicit research universe and strategy settings. No user-provided code."""

    alpha_ids: list[str] = Field(min_length=1, max_length=32)
    codes: list[str] = Field(min_length=2, max_length=500)
    start_date: str
    end_date: str
    initial_cash: float = Field(default=100000, gt=0)
    top_n: int = Field(ge=1)
    method: Literal["equal", "explicit", "ic", "icir"] = "equal"
    weights: dict[str, float] | None = None
    window: int = Field(default=20, ge=2)
    source: Literal["auto", "local", "paper_raw", "yfinance", "tushare", "akshare", "tencent"] = "auto"
    idea_id: str | None = None
    hk_lot_sizes: dict[str, int] | None = None
    fees: dict[str, float] = Field(default_factory=dict)
    action_reference: ActionReference | None = None
    actions: list[Action] = Field(default_factory=list, max_length=50000)
    membership: list[Roster] = Field(default_factory=list, max_length=10000)

    @model_validator(mode="after")
    def _consistent(self):
        if date.fromisoformat(self.end_date) <= date.fromisoformat(self.start_date):
            raise ValueError("end_date must follow start_date")
        if len(set(self.alpha_ids)) != len(self.alpha_ids) or self.top_n > len(self.codes):
            raise ValueError("Select distinct factors and a top_n within the universe")
        if self.method == "explicit":
            if set(self.weights or {}) != set(self.alpha_ids) or not all(self.weights.values()):
                raise ValueError("Supply one non-zero weight per selected factor")
        elif self.weights is not None:
            raise ValueError("Only explicit weighting accepts weights")
        return self

    def compile(self):
        """Resolve symbol aliases and freeze the actual factor implementations.

        Returns:
            Engine configuration and a deterministic SignalEngine module.

        Raises:
            ValueError: Unsupported market, factors, input set or project idea.
        """
        from backtest.runner import BacktestConfigSchema
        from src.factors.portfolio import factor_versions
        from src.paper.prices import normalize

        symbols = [normalize(c.removeprefix("local:")) for c in self.codes]
        codes = [s for s, _ in symbols]
        market = symbols[0][1]
        if len(set(codes)) != len(codes) or len({m for _, m in symbols}) != 1:
            raise ValueError("Select distinct symbols in one Paper market (US, HK or mainland China)")
        lots = self.hk_lot_sizes or {}
        if lots and (market != "hk" or not set(lots) <= set(codes) or min(lots.values()) < 1):
            raise ValueError("Use positive board lots keyed by canonical Hong Kong symbols")
        if market == "hk" and set(lots) != set(codes):
            raise ValueError("Specify hk_lot_sizes for every Hong Kong symbol")
        if not set(self.etfs) <= set(codes):
            raise ValueError("ETF identifiers must belong to the canonical universe")
        if any(c.startswith("local:") for c in self.codes) and self.source != "local":
            raise ValueError("Select source=local for local instruments")
        validate_history(self, codes)
        if self.source == "paper_raw" and market not in {"hk", "us"}:
            raise ValueError("Use unadjusted local bars and dated terms for mainland equities")
        recipe = dict(
            ids=self.alpha_ids,
            codes=codes,
            start=self.start_date,
            method=self.method,
            weights=self.weights,
            versions=factor_versions(self.alpha_ids),
        )
        if self.membership:
            recipe["membership"] = [row.model_dump() for row in self.membership]
        retired = {a.symbol: a.day for a in self.actions if a.delist}
        if retired:
            recipe["retired"] = retired
        policy = self.model_dump(include=set(CashExecution.model_fields))
        config = dict(
            codes=["local:" + c for c in codes] if self.source == "local" else codes,
            source="local" if self.source == "paper_raw" else self.source,
            start_date=self.start_date,
            end_date=self.end_date,
            initial_cash=self.initial_cash,
            interval="1D",
            engine="daily",
            signal_parameters={"top_n": self.top_n, "window": self.window},
            position_adjustment="rebalance",
            alpha_portfolio=recipe,
            cash_execution=policy,
            hk_lot_sizes=lots,
            warmup_bars=self.adv_window,
        )
        if self.fees:
            from src.paper.fees import snapshot

            snapshot("engine", market, self.fees)
            config.update(self.fees)
        if self.actions:
            config["corporate_actions"] = [a.model_dump(mode="json") for a in self.actions]
        if self.action_reference is not None:
            if self.source not in {"local", "paper_raw"}:
                raise ValueError("Use native local or paper_raw bars with independent corporate actions")
            config["action_reference"] = self.action_reference.model_dump(mode="json")
            recipe["reference_sha256"] = _reference_hash(config["action_reference"])
            if self.source == "local":
                self.action_reference.reconcile(config, fill_dates=True)
        if self.idea_id:
            from src.projects.shared import get_store

            idea = get_store().get_idea(self.idea_id)
            if not idea or idea.kind not in ("strategy", "factor"):
                raise ValueError("Select an existing factor or strategy idea")
            config["idea_id"] = self.idea_id
        BacktestConfigSchema.model_validate(config)
        return config, strategy_source(recipe)


def _reference_hash(reference):
    return sha256(json.dumps(reference, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def strategy_source(recipe: dict) -> str:
    """Emit the same narrow adapter for history and forward execution.

    Args:
        recipe: Literal, JSON-safe factor definition.

    Returns:
        Import-safe Python source with only scalar tuning parameters.
    """
    literal = repr(json.loads(json.dumps(recipe, sort_keys=True, allow_nan=False)))
    return f"""from src.factors.portfolio import compute_portfolio

class SignalEngine:
    def __init__(self, top_n=1, window=20):
        self.top_n = top_n
        self.window = window

    def generate(self, data_map, *, allow_empty=False):
        targets, self.scores, self.weights, self.raw, self.correlation = compute_portfolio(
            data_map, {literal}, self.top_n, self.window, allow_empty=allow_empty
        )
        return targets
"""


def _freeze_native(config, run):
    import csv
    from datetime import UTC, datetime

    from src.paper.corporate import yahoo_history
    from src.paper.prices import last_completed_day, normalize

    now = datetime.now(UTC)
    start, end = (date.fromisoformat(config[k]) for k in ("start_date", "end_date"))
    snapshot = run / "snapshot"
    snapshot.mkdir()
    frames, actions = {}, []
    for index, code in enumerate(config["codes"]):
        _, market = normalize(code)
        if end > last_completed_day(market, now):
            raise ValueError("Choose an end date through the last completed Paper session")
        try:
            pay_dates = {}
            bars, terms = yahoo_history(code, market, start, end, now, pay_dates)
        except Exception as exc:
            raise ValueError(
                f"Native history unavailable for {code}. Retry or use local raw bars and actions."
            ) from exc
        if not bars:
            raise ValueError(f"No native bars for {code}. Check dates and symbol.")
        path = snapshot / f"frame-{index}.csv"
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["trade_date", "open", "high", "low", "close", "volume"])
            for day, b in sorted(bars.items()):
                writer.writerow([day, b.open, b.high, b.low, b.close, b.volume])
        frames[code] = dict(
            path=path.name,
            rows=len(bars),
            sha256=sha256(path.read_bytes()).hexdigest(),
            attrs={"quote_currency": "USD" if market == "us" else "HKD"},
        )
        actions.extend(
            Action(symbol=code, day=str(day), ratio=ratio, cash=cash, pay_date=pay_dates.get(day)).model_dump(mode="json")
            for day, (ratio, cash) in sorted(terms.items())
        )
    manifest = snapshot / "manifest.json"
    manifest.write_text(
        json.dumps(dict(schema_version=1, interval="1D", sources=["yahoo_native"], frames=frames)), encoding="utf-8"
    )
    config.update(frozen_data_manifest=str(manifest), native_source="yahoo_native", corporate_actions=actions)


def run_strategy(request: AlphaStrategyRequest, *, roots: FileRoots) -> dict:
    """Create a fresh run, invoke the existing runner and return its report pin.

    Args:
        request: Validated strategy specification.
        roots: Host-provided path policy.

    Returns:
        Backtest outcome including its run identifier and project status.

    Raises:
        ValueError: Input or destination is not permitted.
    """
    from src.tools.backtest_tool import run_backtest

    config, source = request.compile()
    parent = roots.confined_writes or (roots.runtime_root / "runs")
    run = safe_run_dir(str(parent / f"alpha-{uuid4().hex}"), roots=roots)
    run.mkdir(parents=True, exist_ok=False)
    if request.source == "paper_raw":
        _freeze_native(config, run)
        if request.action_reference:
            request.action_reference.reconcile(config, fill_dates=True)
    (run / "code").mkdir()
    (run / "code/signal_engine.py").write_text(source, encoding="utf-8")
    (run / "config.json").write_text(json.dumps(config, indent=2, allow_nan=False), encoding="utf-8")
    result = json.loads(run_backtest(str(run), roots=roots))
    response = {"run_id": run.name, "run_dir": str(run), "status": result["status"]}
    if result.get("bench_record"):
        response["bench_record"] = result["bench_record"]
    if result["status"] != "ok":
        response["error"] = result.get("error") or result.get("stderr") or result.get("stdout") or "Backtest failed"
        return response
    card = (run / "run_card.json").read_bytes()
    response["report_sha256"] = sha256(card).hexdigest()
    report = json.loads(card)
    response["metrics"] = report["metrics"]
    response["execution"] = report["alpha_portfolio"]["execution"]
    return response


def verify_portfolio(config: dict, source: str) -> None:
    """Validate the complete adapter and policy before simulation.

    Args:
        config: Run configuration, including trial-specific parameters.
        source: Exact strategy text.

    Raises:
        ValueError: Source, dependencies, settings or symbols differ.
    """
    from src.factors.portfolio import factor_versions

    recipe = config.get("alpha_portfolio")
    policy = config.get("cash_execution")
    if not isinstance(recipe, dict) or not isinstance(policy, dict) or source != strategy_source(recipe):
        raise ValueError("Incomplete or changed Alpha Zoo strategy")
    if set(config.get("signal_parameters", {})) != {"top_n", "window"}:
        raise ValueError("Alpha strategies only accept top_n and window as tunable parameters")
    if recipe["versions"] != factor_versions(recipe["ids"]):
        raise ValueError("Changed factor implementation. Regenerate and validate this strategy.")
    if config.get("interval") != "1D" or config.get("engine") != "daily":
        raise ValueError("Alpha portfolios require a daily cash engine")
    if config.get("position_adjustment") != "rebalance" or config.get("leverage", 1) != 1:
        raise ValueError("Alpha portfolios require unlevered cash rebalancing")
    if any(config.get(k) for k in ("rebalance_mask", "optimizer", "intentional_signal_delay_bars")):
        raise ValueError("Use the frozen portfolio policy for scheduling and sizing")
    codes = [c.removeprefix("local:") for c in config["codes"]]
    if codes != recipe["codes"] or config["start_date"] != recipe["start"]:
        raise ValueError("Alpha universe or history start changed")
    request = AlphaStrategyRequest.model_validate(
        dict(
            membership=recipe.get("membership", []),
            actions=config.get("corporate_actions", []),
            source=config.get("source", "auto"),
            alpha_ids=recipe["ids"],
            method=recipe["method"],
            weights=recipe["weights"],
            codes=codes,
            start_date=recipe["start"],
            end_date=config["end_date"][:10],
            initial_cash=config["initial_cash"],
            hk_lot_sizes=config.get("hk_lot_sizes"),
            **config["signal_parameters"],
            **policy,
        )
    )
    validate_history(request, codes)
    if "action_reference" in config or "reference_sha256" in recipe:
        if _reference_hash(config.get("action_reference")) != recipe.get("reference_sha256"):
            raise ValueError("Changed independent action reference. Regenerate and validate the strategy.")
        ActionReference.model_validate(config["action_reference"]).reconcile(config)
    if recipe.get("retired", {}) != {a.symbol: a.day for a in request.actions if a.delist}:
        raise ValueError("Delisting terms do not match the strategy")
