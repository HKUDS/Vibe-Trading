"""Native daily accounts stay pinned across consolidation, funding and minute sizing."""

from datetime import UTC, datetime
from hashlib import sha256
import json

import pandas as pd
import pytest

from src.paper.tape import ExecutionRequest
from src.research_lab import consolidation, funding
from src.config.accessor import get_env_config
from src.research_lab.models import Funding, Reporting, SharedPaperRequest
from src.research_lab.target_tape import project_targets


def _pin(path):
    return sha256((path / "run_card.json").read_bytes()).hexdigest()


def test_native_accounts_consolidate_fund_restart_and_size_minutes(tmp_path, monkeypatch):
    import dotenv
    from backtest import runner
    from backtest.loaders import local_loader
    from src.tools.path_utils import FileRoots

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path / "runs"))
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **kw: False)
    sources = []
    paths = []
    for name, symbol, price in (("us", "AAPL.US", 10), ("hk", "00700.HK", 100)):
        source = tmp_path / (name + ".csv")
        pd.DataFrame(
            {
                "date": pd.date_range("2026-12-01", periods=3),
                "open": [price + n for n in range(3)],
                "high": [price + n for n in range(3)],
                "low": [price + n for n in range(3)],
                "close": [price + n for n in range(3)],
                "volume": 1_000_000,
            }
        ).to_csv(source, index=False)
        sources.append(dict(symbol=symbol, type="csv", path=str(source)))
        path = tmp_path / "runs" / name
        (path / "code").mkdir(parents=True)
        (path / "code" / "signal_engine.py").write_text(
            "class SignalEngine:\n    def generate(self, data_map):\n"
            '        return {s: (f["close"] > 0).astype(float) * 0.5 for s, f in data_map.items()}\n'
        )
        config = dict(
            codes=[symbol],
            source="local",
            initial_cash=10000,
            start_date="2026-12-01",
            end_date="2026-12-03",
            warmup_bars=1,
            position_adjustment="hold",
            cash_execution=dict(
                rebalance="daily",
                adv_window=1,
                slippage_bps=0.0,
                max_participation=0.05,
                impact_coefficient=0.0,
                etfs=[],
            ),
        )
        if name == "hk":
            config["hk_lot_sizes"] = {symbol: 100}
        (path / "config.json").write_text(json.dumps(config))
        paths.append(path)
    bridge = tmp_path / "bridge.json"
    bridge.write_text(json.dumps(dict(sources=sources)))
    monkeypatch.setattr(local_loader, "_CONFIG_PATH", bridge)
    for path in paths:
        runner.main(path)
        assert (path / "run_card.json").is_file()
    us, hk = paths
    pins = [_pin(p) for p in paths]
    rates = {"2026-11-30": {"HKD": 7.8}, "2026-12-01": {"HKD": 7.8}}
    reporting = Reporting(base="USD", rates=rates, accounts=[dict(run_id="hk", report_sha256=pins[1])])
    others = consolidation.read_accounts(us, reporting, roots=FileRoots.from_config(get_env_config().api))
    aggregate = consolidation.consolidate(us, pins[0], others, reporting)
    assert aggregate["closing"] - aggregate["opening"] == pytest.approx(
        aggregate["local_pnl"] + aggregate["fx_pnl"], abs=0.01
    )
    assert aggregate["fx_pnl"] == 0

    terms = dict(
        allocations=[0.5, 0.5],
        fx_spread_bps=10.0,
        settlement_sessions={"us": {"2026-01-01": 1}, "hk": {"2026-01-01": 2}},
    )
    shared = reporting.model_copy(update={"shared_cash": Funding.model_validate(terms)})
    destination = tmp_path / "funded-study"
    destination.mkdir()
    combined = funding.shared_replay(destination, list(zip(paths, pins)), shared)
    journal = pd.read_csv(destination / "consolidated.csv")
    assert combined["fills"] > 0 and combined["conversions"] > 0
    assert (journal["cash"] >= 0).all()
    payload = dict(
        paper_id="native",
        run_dir=str(us),
        source_card_sha256=pins[0],
        through="2026-12-03",
        reporting=shared.model_dump(),
    )
    request = SharedPaperRequest.model_validate(payload)
    first = funding.advance_paper(request, us, destination)
    again = funding.advance_paper(request, us, destination)
    assert first["sha256"] == again["sha256"] == combined["sha256"]
    assert first["positions"] == again["positions"]

    stamp = int(datetime(2026, 12, 2, 14, 30, tzinfo=UTC).timestamp()) * 10**9
    tape = ExecutionRequest(
        run_dir=str(us),
        source_card_sha256=pins[0],
        symbol="AAPL",
        kind="equity",
        initial_cash=10000,
        tick=0.01,
        fee_per_unit=0,
        observations=[
            dict(at=stamp, open=20.0, prior_volume=1_000_000),
            dict(at=stamp + 60 * 10**9, open=20.0, prior_volume=1_000_000),
            dict(at=stamp + 86400 * 10**9, open=12.0, prior_volume=1_000_000),
            dict(at=stamp + 86460 * 10**9, open=12.0, prior_volume=1_000_000),
        ],
    )
    projected = project_targets(tape, us, pins[0])
    assert projected.observations[0].target is None
    assert projected.observations[1].target == 250  # Half of 10,000 at the observed open of 20.
    assert projected.observations[1].decided_at == stamp
    assert projected.observations[2].target is None
    assert projected.observations[3].target is None  # Hold mode submits no next-day adjustment.
    assert projected._parents[stamp + 60 * 10**9]["sizing_source"] == "observed_open"
    account = us / "artifacts" / "account.csv"
    account.write_text(account.read_text() + "\n")
    with pytest.raises(ValueError, match="differ|changed|mismatch"):
        project_targets(tape, us, pins[0])


def _recorded_account(path, symbol, currency, values):
    (path / "artifacts").mkdir(parents=True)
    config = json.dumps({"codes": [symbol]}).encode()
    account = (
        pd.DataFrame({"date": list(values), "provisional": 0, "nav_base": list(values.values())})
        .to_csv(index=False)
        .encode()
    )
    (path / "config.json").write_bytes(config)
    (path / "artifacts" / "account.csv").write_bytes(account)
    card = dict(
        cash_execution={"model": "paper_daily", "currency": currency},
        artifacts=[
            dict(path="config.json", sha256=sha256(config).hexdigest()),
            dict(path="artifacts/account.csv", sha256=sha256(account).hexdigest()),
        ],
    )
    (path / "run_card.json").write_text(json.dumps(card))
    return _pin(path)


def test_independent_nav_separates_native_and_fx_profit(tmp_path):
    us, hk = tmp_path / "us", tmp_path / "hk"
    us_pin = _recorded_account(us, "AAPL.US", "USD", {"2026-01-06": 100, "2026-01-07": 110})
    hk_pin = _recorded_account(hk, "00700.HK", "HKD", {"2026-01-06": 800, "2026-01-07": 880})
    reporting = Reporting(base="USD", rates={"2026-01-02": {"HKD": 8}, "2026-01-05": {"HKD": 4}})
    result = consolidation.consolidate(us, us_pin, [consolidation._account(hk, hk_pin)], reporting)
    assert result["opening"] == 200
    assert result["closing"] == 330
    assert result["local_pnl"] == 30
    assert result["fx_pnl"] == 100
    assert result["total_return"] == pytest.approx(0.65)
    assert pd.read_csv(us / "consolidated.csv").quote_date.tolist() == ["2026-01-02", "2026-01-05"]
    (hk / "artifacts/account.csv").write_text("date,provisional,nav_base\n2026-01-06,0,900\n")
    with pytest.raises(ValueError, match="differ"):
        consolidation._account(hk, hk_pin)


def test_independent_nav_refuses_a_missing_trading_session(tmp_path):
    us, hk = tmp_path / "us", tmp_path / "hk"
    us_pin = _recorded_account(us, "AAPL.US", "USD", {"2026-01-06": 100, "2026-01-07": 110, "2026-01-08": 115})
    hk_pin = _recorded_account(hk, "00700.HK", "HKD", {"2026-01-06": 800, "2026-01-08": 880})
    reporting = Reporting(base="USD", rates={"2026-01-02": {"HKD": 8}})
    with pytest.raises(ValueError, match="Missing account mark"):
        consolidation.consolidate(us, us_pin, [consolidation._account(hk, hk_pin)], reporting)
