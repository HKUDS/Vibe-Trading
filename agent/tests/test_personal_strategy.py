"""Deterministic imitation and temporal leakage tests."""

import numpy as np
import pandas as pd
import pytest

from src.paper.calendar import session
from src.personal.learner import evaluate, fit
from src.personal.study import reconstruct
from src.personal.validation import learn


def world(random=False, seed=27):
    rng = np.random.default_rng(seed)
    dates = pd.DatetimeIndex(
        [d for d in pd.bdate_range("2021-01-04", "2025-12-31") if session("us", d.date())]
    )
    frames = {}
    records = []
    for symbol in [
        "AAPL.US",
        "AMD.US",
        "NVDA.US",
        "MSFT.US",
        "INTC.US",
        "TSLA.US",
        "META.US",
        "AMZN.US",
        "SPY.US",
    ]:
        returns = rng.normal(0, 0.012, len(dates))
        close = 40 * (1 + returns).cumprod()
        prices = np.roll(close, 1)
        frames[symbol] = pd.DataFrame(
            dict(
                open=prices,
                close=close,
                high=np.maximum(prices, close),
                low=np.minimum(prices, close),
                volume=rng.integers(1000, 3000, len(dates)),
            ),
            index=dates,
        )
        if symbol == "SPY.US":
            continue
        entry = None
        for i in range(265, len(dates)):
            if entry is not None:
                if i - entry < 4:
                    continue
                side, entry = "sell", None
            elif i == 265 or (rng.random() < 0.05 if random else returns[i - 1] < -0.02):
                side, entry = "buy", i
            else:
                continue
            records.append(
                dict(symbol=symbol, when=dates[i].isoformat(), side=side, qty=100, price=prices[i], fee=1)
            )
    return sorted(records, key=lambda r: r["when"]), frames


@pytest.fixture(scope="module")
def study():
    return reconstruct(*world(), 100000)


def test_two_splits_and_filled_frequency(study):
    result = learn(study)
    assert result["accepted"], result["quarters"]
    assert result["model"]["hold"] == 4
    assert all(q["actual"] >= 15 and q["p"] < 0.01 for q in result["quarters"])


def test_no_signal_no_model():
    result = learn(reconstruct(*world(True), 100000))
    assert not result["accepted"] and result["model"] is None


def test_held_out_prices_cannot_change_parameters(study):
    model, start = fit(study, len(study.dates))
    records, frames = world()
    frames["AAPL.US"].loc[study.dates[start] :, "close"] *= 2
    other = reconstruct(records, frames, 100000)
    assert fit(other, len(other.dates))[0] == model


def test_saturated_pool_cannot_pass():
    actual = [(i, c) for i in range(8) for c in ("A", "B")]
    buckets = [(i, ["A", "B"], ["A", "B"]) for i in range(8)]
    result = evaluate(actual, buckets)
    assert result["p"] == 1 and result["matched"] == 16 and not result["passed"]


def test_canonical_backtest_binds_and_does_not_change_original(study, tmp_path, monkeypatch):
    from src.personal.experiment import experiment
    from src.paper.strategy import load_run
    from src.paper.personal import SOURCE

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    model, valid = fit(study, len(study.dates))
    first = study.dates[valid].date().isoformat()
    report = experiment(
        model, study.frames, first, study.dates[-1].date().isoformat(), 100000, robustness=True
    )
    assert "total_return" in report["metrics"]
    assert len(report["variants"]) == 2
    assert load_run(report["run_id"]).source == SOURCE
    assert load_run(report["run_id"], report_sha256=report["report_sha256"]).differences["backtest_slippage"] == 0
    assert load_run(report["run_id"]).config["signal_parameters"]["model"] == model

    # Recompute the outer pin to exercise first import, before a project has
    # a trusted digest. A fresh pin alone cannot validate a changed summary.
    import json
    from hashlib import sha256
    from src.api.runs_routes import _personal_summary
    from src.tools.project_tool import ProjectWriteTool

    root = tmp_path / "runs" / report["run_id"]
    path = root / "run_card.json"
    original = path.read_bytes()
    assert ProjectWriteTool._run_attrs(root, {}, [])["report_sha256"] == report["report_sha256"]
    validation = root / "artifacts/personal_validation.json"
    saved = validation.read_bytes()
    for variant in report["variants"]:
        variant_dir = root / "artifacts" / f"hold-{variant['hold']}"
        assert json.loads((variant_dir / "config.json").read_bytes())["signal_parameters"]["model"]["hold"] == variant["hold"]
        assert (variant_dir / "artifacts/fills.jsonl").is_file()
    for relative in ("config.json", "artifacts/equity.csv", "artifacts/corporate_actions.json"):
        artifact = variant_dir / relative
        before = artifact.read_bytes()
        if relative == "config.json":
            changed = json.loads(before)
            changed["initial_cash"] += 1
            updated = json.dumps(changed).encode()
        elif relative.endswith("equity.csv"):
            rows = before.decode().splitlines()
            rows[1] = rows[1].rsplit(",", 1)[0] + ",12345"
            updated = ("\n".join(rows) + "\n").encode()
        else:
            updated = b'{"2025-12-01":{}}'
        artifact.write_bytes(updated)
        card = json.loads(original)
        entry = next(a for a in card["artifacts"] if a["path"] == artifact.relative_to(root).as_posix())
        entry.update(sha256=sha256(updated).hexdigest(), size_bytes=len(updated))
        path.write_text(json.dumps(card))
        assert not _personal_summary(root)
        with pytest.raises(ValueError, match="artifacts"):
            load_run(report["run_id"])
        artifact.write_bytes(before)
    path.unlink()
    with pytest.raises(ValueError, match="artifacts"):
        load_run(report["run_id"])
    for replacement in ({"schema_version": "personal-v1", "artifacts": []},
                        {"artifacts": [r for r in json.loads(original)["artifacts"]
                                       if r["path"] != "artifacts/personal_validation.json"]}):
        data = json.dumps(replacement).encode()
        path.write_bytes(data)
        with pytest.raises(ValueError, match="artifacts"):
            load_run(report["run_id"])
        with pytest.raises(ValueError, match="artifacts"):
            load_run(report["run_id"], report_sha256=sha256(data).hexdigest())
        with pytest.raises(ValueError, match="artifacts"):
            ProjectWriteTool._run_attrs(root, {}, [])
    for case in ("omission", "dates", "parent", "metric", "joint_return", "joint_fees", "joint_trades", "benchmark", "variant_return", "variant_hold", "variant_omitted"):
        card = json.loads(original)
        result = json.loads(saved)
        if case == "omission":
            card["artifacts"] = [a for a in card["artifacts"] if a["path"] != "artifacts/fills.jsonl"]
        elif case == "dates":
            card["backtest"]["start"] = "2000-01-01"
        elif case == "parent":
            card["reproducibility"]["parent"] = "other"
        elif case == "metric":
            card["metrics"]["max_drawdown"] = -0.987654321
        else:
            if case == "variant_return":
                result["variants"][0]["metrics"]["total_return"] += 1
            elif case == "variant_hold":
                result["variants"][0]["hold"] = model["hold"]
            elif case == "variant_omitted":
                result["variants"] = []
            elif case == "benchmark":
                result["periods"][-1]["market_return"] += 1
            else:
                field = {"joint_return": "total_return", "joint_fees": "fees", "joint_trades": "total_trades"}[case]
                result["metrics"][field] += 1
                card["metrics"][field] = result["metrics"][field]
            data = json.dumps(result).encode()
            validation.write_bytes(data)
            entry = next(a for a in card["artifacts"] if a["path"] == "artifacts/personal_validation.json")
            entry.update(sha256=sha256(data).hexdigest(), size_bytes=len(data))
        raw = json.dumps(card).encode()
        path.write_bytes(raw)
        assert not _personal_summary(root), case
        with pytest.raises(ValueError, match="artifacts"):
            ProjectWriteTool._run_attrs(root, {}, [])
        with pytest.raises(ValueError, match="artifacts"):
            load_run(report["run_id"], report_sha256=sha256(raw).hexdigest())
        validation.write_bytes(saved)
    path.write_bytes(original)
    assert _personal_summary(root)["report_sha256"] == report["report_sha256"]


def test_explicit_transfer_to_hk_uses_local_sessions_and_preserves_model(study, tmp_path, monkeypatch):
    from src.personal.experiment import experiment
    from src.paper.strategy import load_run

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    model, valid = fit(study, len(study.dates))
    first = study.dates[valid].date().isoformat()
    end = study.dates[-1].date().isoformat()
    idx = pd.DatetimeIndex([d for d in pd.bdate_range("2022-01-01", end) if session("hk", d.date())])
    frames = {}
    for c, s in zip(["00700.HK", "00005.HK", "02800.HK"], ["AAPL.US", "MSFT.US", "SPY.US"]):
        frames[c] = study.frames[s].iloc[-len(idx) :].copy().set_axis(idx)
    with pytest.raises(ValueError, match="hk_lot_sizes_required"):
        experiment(model, frames, first, end, 1000000, target=["00700.HK", "00005.HK"])
    report = experiment(
        model,
        frames,
        first,
        end,
        1000000,
        target=["00700.HK", "00005.HK"],
        hk_lot_sizes={"00700.HK": 100, "00005.HK": 400},
    )
    assert report["derived"] and report["market"] == "hk"
    assert report["sessions"] == len(idx[idx >= first])
    assert model["benchmark"] == "SPY.US"
    assert load_run(report["run_id"], report_sha256=report["report_sha256"]).config["benchmark"] == "02800.HK"
    assert (tmp_path / "runs" / report["run_id"] / "artifacts/fills.jsonl").read_text().strip()
    with pytest.raises(ValueError, match="single_market"):
        experiment(model, frames, first, end, 1000000, target=["00700.HK", "MSFT.US"])


def test_shared_close_uses_journal_precision_and_each_books_own_units():
    import json
    from decimal import Decimal
    from src.personal.comparison import _inventory_close
    from src.paper.fees import money

    price = Decimal("123.456789012345678")
    journal = {"MSFT.US": {"qty": 29, "value": 3580.246881358025}}
    lot = dict(symbol="MSFT.US", market="us", currency="USD", qty=1, close=str(price), value=str(price))
    _inventory_close({"MSFT.US": 2}, "us", {}, {}, [], json.dumps([lot, lot]), money(price * 2), journal=journal)
    other = dict(lot, close=str(price + 1), value=str(price + 1))
    with pytest.raises(ValueError, match="ledger_evidence_break"):
        _inventory_close({"MSFT.US": 2}, "us", {}, {}, [], json.dumps([lot, other]), money(price * 2 + 1))


def test_forward_shadow_is_independent_and_cashflows_are_applied_once(study, tmp_path, monkeypatch, capsys):
    from datetime import datetime, UTC
    from src.personal.store import save, store, get_study
    from src.personal.comparison import track, compare
    from src.paper.ledger import Ledger
    from src.paper.prices import Instrument, Prices, Bar
    from src.paper.fees import decimal
    from src.paper.settle import settle

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    start = datetime(2025, 12, 31, 23, tzinfo=UTC)
    now = datetime(2026, 1, 2, 23, tzinfo=UTC)
    instruments = {c: Instrument(c, "us", "USD", None, c == "SPY.US") for c in study.frames}
    inputs = {"cash": "100000.00", "initial": {}, "flows": {}}
    # Simulate a journal imported on a machine whose clock was ahead.
    summary = save(study, inputs, datetime(2026, 1, 9, tzinfo=UTC), instruments=instruments)
    assert summary["accepted"]
    (tmp_path / "paper").mkdir(exist_ok=True)
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        aid = track(
            ledger,
            summary["source_id"],
            summary["version"],
            "Forward",
            "one",
            start,
            metadata=lambda c, *_: instruments[c],
        )
        assert ledger.connection.execute(
            "SELECT enabled FROM tracking_defaults WHERE account_id=?", (aid,)
        ).fetchone()[0] == 0
        with pytest.raises(ValueError, match="request_id_conflict"):
            track(ledger, summary["source_id"], summary["version"], "Forward", "one", start, automatic=True)
        assert not compare(ledger, aid)["curve"]
        updated = {s: f.copy() for s, f in study.frames.items()}
        for f in updated.values():
            f.loc[pd.Timestamp("2026-01-02")] = f.iloc[-1]
        held = list(study.ledger["2025-12-31"]["positions"])
        bought = next(c for c in study.universe if c not in held)
        records = study.records + [
            dict(symbol="MSFT.US", when="2026-01-02T11:00:00", side="dividend", qty=0, price=0, amount=3, fee=0.25),
            dict(symbol=bought, when="2026-01-02T12:00:00", side="buy", qty=1, price=10, fee=1)
        ]
        moves = {"2026-01-02": {"MSFT.US": 5}}
        refreshed = reconstruct(records, updated, 100000, flows={"2026-01-02": 100}, transfers=moves)
        assert refreshed.ledger["2026-01-02"]["flow"] == pytest.approx(
            100 + 5 * updated["MSFT.US"].close.iloc[-2]
        )
        with store() as db:
            previous = get_study(db, summary["source_id"])

        class FixturePrices(Prices):
            def read(self, symbols, start, end, as_of, **kwargs):
                return {
                    c: {
                        d.date(): Bar(d.date(), *map(decimal, values), "fixture")
                        for d, *values in updated[c].itertuples(name=None)
                        if start <= d.date() <= end
                    }
                    for c in symbols
                }

        prices = FixturePrices(ledger)
        # Record the next decision before the trading session, not during replay.
        settle(ledger, prices, aid, datetime(2026, 1, 2, 12, tzinfo=UTC))
        from src.personal.comparison import change
        from src.paper.binding import Binding
        from src.paper.strategy import load_run
        from src.paper.ledger import encode
        import json

        # A second shadow settles ahead of the source update, with the same initial
        # state as a plain strategy account. Late cash must not be applied to either.
        late = track(
            ledger,
            summary["source_id"],
            summary["version"],
            "Lag",
            "late",
            start,
            metadata=lambda c, *_: instruments[c],
        )
        binding = Binding(
            load_run(summary["run_id"]),
            summary["run_id"],
            tuple(instruments.values()),
            "builtin",
            now.date(),
            {},
        )
        ordinary = ledger.create(
            "Control", "USD", ledger.cash(late, "USD"), start, request_id="control", opening=binding
        )
        with ledger.transaction() as db:
            for symbol, p in study.ledger["2025-12-31"]["positions"].items():
                db.execute(
                    """INSERT INTO positions(account_id,symbol,market,currency,qty,avg_cost,available_qty)
                              VALUES(?,?,'us','USD',?,?,?)""",
                    (ordinary, symbol, p["qty"], p["avg_cost"], p["qty"]),
                )
            pos = study.ledger["2025-12-31"]["positions"]["MSFT.US"]
            high = float(study.frames["MSFT.US"].loc[pos["opened"] :, "close"].max())
            state = encode({"tokens": 0, "active": {"MSFT.US": {"age": 2, "high": high}}})
            db.execute(
                "INSERT INTO personal_state VALUES(?,?,?)",
                (ordinary, ledger.account(ordinary)["binding_id"], state),
            )
        for control in (ordinary, late):
            assert settle(ledger, prices, control, now).status == "settled"
        assert compare(ledger, late)["curve"] == []
        candidate = save(
            refreshed,
            {**inputs, "flows": {"2026-01-02": "100.00"}, "transfers": moves},
            now,
            instruments=instruments,
            previous=previous,
        )
        assert candidate["accepted"]
        from src.personal.service import strategies
        assert strategies(preview=True)[0]["version"] == candidate["version"]
        with store(readonly=True) as sources_db:
            assert get_study(sources_db, summary["source_id"])["version"] == candidate["version"]
            assert get_study(sources_db, summary["source_id"], summary["version"])["through"] == "2025-12-31"
        # Pre-checksum journals must also reconcile before posting to Shadow.
        from src.personal.comparison import sync

        with store() as legacy, legacy:
            original = get_study(legacy, summary["source_id"])["daily"]
            original_check = legacy.execute("SELECT * FROM study_checksums WHERE version=?", (candidate["version"],)).fetchone()
            legacy.execute("DELETE FROM study_checksums WHERE version=?", (candidate["version"],))
        for damage in ("cash", "mark"):
            daily = json.loads(original)
            point = daily["2026-01-02"]
            if damage == "cash":
                point["cash_flow"] = "99.99"
            else:
                point["transfers"]["MSFT.US"]["mark"] = "10"
                point["flow"] = 150
            with store() as legacy, legacy:
                legacy.execute("UPDATE studies SET daily=? WHERE version=?", (json.dumps(daily), candidate["version"]))
            with pytest.raises(ValueError, match="journal_(flow|transfer_mark)_mismatch"):
                sync(ledger, aid, now)
            assert not ledger.connection.execute("SELECT 1 FROM shadow_flows WHERE account_id=?", (aid,)).fetchone()
            assert not ledger.connection.execute("SELECT 1 FROM shadow_assets WHERE account_id=?", (aid,)).fetchone()
        with store() as legacy, legacy:
            legacy.execute("UPDATE studies SET daily=? WHERE version=?", (original, candidate["version"]))
            legacy.execute("INSERT INTO study_checksums VALUES(?,?,?)", tuple(original_check))
        settle(ledger, prices, late, now)
        assert compare(ledger, late)["reason"] == "cashflow_break"
        assert compare(ledger, late)["curve"] == []
        assert json.loads(ledger.account(late)["initial_state"])["positions"]
        from src.paper.service import _detail
        from src.portfolio.accounts import account_overview

        # A queued transfer can be damaged between sync and the open.
        sync(ledger, aid, now)
        for sql in (
            "UPDATE shadow_assets SET cash='99.99' WHERE account_id=?",
            "DELETE FROM shadow_assets WHERE account_id=?",
            "UPDATE shadow_flows SET amount='100' WHERE account_id=?",
            "DELETE FROM shadow_flows WHERE account_id=?",
            "UPDATE shadow_flows SET applied=1 WHERE account_id=?",
        ):
            with ledger.transaction() as queue:
                queue.execute("SAVEPOINT corrupt_queue")
                queue.execute(sql, (aid,))
                with pytest.raises(ValueError, match="journal_flow_mismatch|ledger_evidence_break"):
                    settle(ledger, prices, aid, now)
                queue.execute("ROLLBACK TO corrupt_queue")
                queue.execute("RELEASE corrupt_queue")
        # A transfer posts before the basket can be staged. No close has been
        # captured yet, and a retry must neither hide nor repeat this posting.
        with monkeypatch.context() as paused:
            paused.setattr("src.paper.settle.enqueue", lambda *_: "missing_mark")
            assert settle(ledger, prices, aid, now).reason == "missing_mark"
        with ledger.transaction() as queue:
            queue.execute("SAVEPOINT duplicate")
            queue.execute("UPDATE shadow_flows SET applied=0 WHERE account_id=?", (aid,))
            with pytest.raises(ValueError, match="journal_flow_mismatch"):
                settle(ledger, prices, aid, now)
            queue.execute("ROLLBACK TO duplicate")
            queue.execute("RELEASE duplicate")
        assert _detail(ledger, aid)["report"]["gap"] == {"date": "2026-01-02", "reason": "pending"}
        pending = next(r for r in account_overview(None)["accounts"] if r["paper_id"] == aid)
        assert pending["status"] == "pending"
        assert pending["as_of"] == "2026-01-02"
        assert pending["history"] == [
            {"at": "2025-12-31", "nav": study.ledger["2025-12-31"]["nav"]},
            {"at": "2026-01-02", "nav": None, "flow": refreshed.ledger["2026-01-02"]["flow"]},
        ]
        assert pending["nav"] is pending["cash"] is pending["risk"] is None
        result = settle(ledger, prices, aid, now)
        assert result.status == "settled"
        assert (
            ledger.connection.execute("SELECT count(*) FROM events WHERE code='external_flow'").fetchone()[0]
            == 1
        )
        report = compare(ledger, aid)
        assert report["through"] == "2026-01-02"
        with ledger.transaction() as db:
            db.execute("SAVEPOINT late_target")
            db.execute("UPDATE strategy_targets SET computed_at_utc=? WHERE account_id=? AND session_date=?",
                       (now.isoformat(), aid, "2026-01-02"))
            assert compare(ledger, aid)["first_late_decision"] == "2026-01-02"
            db.execute("ROLLBACK TO late_target")
            db.execute("RELEASE late_target")
        assert report["deviations"]["real_only"] >= 1
        from src.tools.portfolio_tool import PortfolioSummaryTool

        overview = {r["paper_id"]: r for r in account_overview(None)["accounts"]}
        assert "comparison" not in overview[ordinary]
        assert overview[late]["comparison"]["reason"] == "cashflow_break"
        assert overview[late]["comparison"]["difference_pp"] is None
        points = overview[aid]["history"]
        assert points[0] == {"at": "2025-12-31", "nav": study.ledger["2025-12-31"]["nav"]}
        assert points[1]["flow"] == pytest.approx(refreshed.ledger["2026-01-02"]["flow"])
        match = overview[aid]["comparison"]
        assert match["through"] == report["through"]
        assert match["opening_basis"] == report["opening_basis"] == "journal"
        assert match["activity_source"] == "journal"
        assert report["segments"][0]["opening_journal_version"] == summary["version"]
        assert "opening_journal_version" not in match
        with store() as sources:
            sources.execute("SAVEPOINT missing_opening")
            sources.execute("DELETE FROM studies WHERE version=?", (summary["version"],))
            assert compare(ledger, aid, sources=sources)["opening_basis"] == "unknown"
            sources.execute("ROLLBACK TO missing_opening")
            sources.execute("RELEASE missing_opening")
        assert match["real"] == report["curve"][-1]["real"]
        assert match["paper"] == report["curve"][-1]["paper"]
        assert match["attribution"] == report["attribution"]
        assert match["deviations"] == report["deviations"]
        assert match["executions"] == report["executions"]
        assert match["executions"]["real_only"] == 1
        reply = PortfolioSummaryTool().execute(account_overview=True)
        assert aid not in reply and summary["source_id"] not in reply and "records" not in reply
        assert any(r.get("comparison") == match for r in json.loads(reply)["accounts"])
        assert report["curve"][0]["real"] == pytest.approx(
            refreshed.ledger["2026-01-02"]["nav"]
            / (study.ledger["2025-12-31"]["nav"] + refreshed.ledger["2026-01-02"]["flow"])
            - 1
        )
        settle(ledger, prices, aid, now)
        assert compare(ledger, aid) == report
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE code='asset_transfer' AND account_id=?", (aid,)
            ).fetchone()[0]
            == 1
        )
        assert report["attribution"]["matched_sides"] == 0
        assert report["attribution"]["price_effect"] is None
        first = report["attribution"]
        assert first["fees_saved"] == 1.25
        assert first["unmatched_cash"] == 10
        assert first["closing_positions"] == pytest.approx(-updated[bought].close.loc[pd.Timestamp("2026-01-02")], abs=0.01)
        assert first["dividend_effect"] == -3 and first["fractional_cash"] == 0
        assert abs(first["unexplained"]) < 0.02
        assert first["gap"] == pytest.approx(
            first["fees_saved"] + first["unmatched_cash"] + first["closing_positions"]
            + first["dividend_effect"] + first["unexplained"]
        )
        from src.projects.lifecycle import _close_fingerprint

        binding_id = ledger.account(aid)["binding_id"]
        archived_close = _close_fingerprint(db, aid, binding_id, "USD", {})
        archived_close.update(confirmed_sessions=1, compared_revision=1)
        # A matching flow total cannot prove the composition or the actual posting.
        for mutation in (
            "UPDATE shadow_flows SET amount='bogus' WHERE account_id=?",
            "DELETE FROM shadow_assets WHERE account_id=?",
            "UPDATE shadow_assets SET cash='99.00' WHERE account_id=?",
            "UPDATE shadow_assets SET moves='{}' WHERE account_id=?",
            "UPDATE events SET detail='{}' WHERE code='asset_transfer' AND account_id=?",
            "DELETE FROM events WHERE code='external_flow' AND account_id=?",
            "UPDATE events SET detail='bad' WHERE code='external_flow' AND account_id=?",
            "INSERT INTO events(account_id,instant,kind,code,detail) SELECT account_id,instant,kind,code,detail "
            "FROM events WHERE code='asset_transfer' AND account_id=?",
        ):
            db.execute("SAVEPOINT transfer_damage")
            assert db.execute(mutation, (aid,)).rowcount
            marks = {}
            revised = _close_fingerprint(db, aid, binding_id, "USD", archived_close)
            assert revised["changed_sections"] == "transfers", mutation
            broken = compare(ledger, aid, marks=marks)
            assert broken["reason"] == "ledger_evidence_break", mutation
            assert broken["evidence_break"] == {"date": "2026-01-02", "check": "transfer"}
            assert not broken["curve"] and broken["difference_pp"] is None
            assert list(marks) == ["2025-12-31"]
            db.execute("ROLLBACK TO transfer_damage")
            db.execute("RELEASE transfer_damage")

        change(ledger, aid, now, candidate["version"])
        switched = compare(ledger, aid)
        assert switched["segments"][-1]["effective"] == "2026-01-05"
        assert switched["opening_basis"] == "journal"
        assert track(ledger, summary["source_id"], summary["version"], "Forward", "one", start) == aid
        with pytest.raises(ValueError, match="request_id_conflict"):
            track(ledger, summary["source_id"], candidate["version"], "Forward", "one", start)
        assert switched["curve"] == report["curve"] and switched["version"] == candidate["version"]
        for f in updated.values():
            f.loc[pd.Timestamp("2026-01-05")] = f.iloc[-1]
        for control in (ordinary, late):
            settle(ledger, prices, control, datetime(2026, 1, 5, 23, tzinfo=UTC))

        def fills(account):
            return list(
                map(
                    tuple,
                    db.execute(
                        """SELECT symbol,side,f.qty,price,fee FROM fills f JOIN orders o ON f.order_id=o.id
                                                WHERE f.account_id=? ORDER BY f.session_date,symbol""",
                        (account,),
                    ),
                )
            )

        assert fills(ordinary) == fills(late) and fills(late)
        assert ledger.cash(ordinary, "USD") == ledger.cash(late, "USD")

        # A later journal import overlaps a real strategy fill for one unit.
        finish = datetime(2026, 1, 5, 23, tzinfo=UTC)
        assert settle(ledger, prices, aid, finish).status == "settled"
        # The old version prepared a target for January 5 but the new one executed it.
        old = _close_fingerprint(ledger.connection, aid, binding_id, "USD", archived_close)
        assert old["new_confirmed_sessions"] == 0
        assert old["recorded_baskets"] == 1 and old["recorded_fills"] == 0
        symbol, side, _, price, _ = fills(aid)[0]
        trade_price = decimal(price) + (1 if side == "buy" else -1)
        records.append(dict(symbol=symbol, when="2026-01-05T12:00:00", side=side,
                            qty=1, price=str(trade_price), fee=2))
        latest = reconstruct(records, updated, 100000, flows={"2026-01-02": 100}, transfers=moves)
        with store() as db:
            previous = get_study(db, summary["source_id"])
        save(latest, {**inputs, "flows": {"2026-01-02": "100.00"}, "transfers": moves},
             finish, instruments=instruments, previous=previous)
        detailed = compare(ledger, aid)
        attribution = detailed["attribution"]
        assert detailed["first_late_decision"] == "2026-01-05"
        assert [p["date"] for p in detailed["curve"]] == ["2026-01-02", "2026-01-05"]
        opening, closing = [p["session_gap"] for p in detailed["curve"]]
        assert opening == match["latest_gap"]
        assert opening["executions"]["real_only"] == 1
        for field in ("executions", "deviations"):
            assert detailed[field] == {k: opening[field][k] + closing[field][k] for k in detailed[field]}
        assert opening["opening_gap"] == 0 and opening["price_effect"] is None
        assert opening["fees_saved"] == 1.25 and opening["dividend_effect"] == -3
        assert closing["opening_gap"] == opening["gap"] == first["gap"]
        assert closing["gap"] == attribution["gap"]
        assert closing["matched_sides"] == 1 and closing["price_effect"] == pytest.approx(1)
        assert opening["execution_coverage"]["real"]["ratio"] == 0
        assert opening["execution_coverage"]["paper"]["ratio"] is None
        covered = closing["execution_coverage"]
        assert covered["real"]["ratio"] == 1
        assert covered["paper"]["matched"] == pytest.approx(float(price))
        assert covered[f"{side}_effect"] == pytest.approx(1)
        assert attribution["execution_coverage"]["real"]["ratio"] == pytest.approx(float(trade_price / (trade_price + 10)))
        for session_gap in (opening, closing):
            assert session_gap["change"] == pytest.approx(session_gap["gap"] - session_gap["opening_gap"])
            assert session_gap["change"] == pytest.approx(sum(session_gap[k] or 0 for k in (
                "fees_saved", "price_effect", "unmatched_cash", "position_change",
                "dividend_effect", "fractional_cash", "unexplained",
            )))
        assert opening["position_change"] + closing["position_change"] == pytest.approx(attribution["closing_positions"])
        from src.tools.paper_account_tool import PaperAccountTool

        tool = PaperAccountTool()
        def page(offset):
            return json.loads(tool.execute(action="compare", account_id=aid, limit=1, offset=offset))
        recent = page(0)
        previous_page = page(recent["next_offset"])
        assert previous_page["next_offset"] is None and previous_page["later_points_omitted"] == 1
        assert previous_page["curve"] + recent["curve"] == detailed["curve"]
        assert previous_page["attribution"] == recent["attribution"] == attribution
        from cli.commands.paper_trade import dispatch
        from cli.commands.parser import build_parser
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from src.api.portfolio_routes import register_portfolio_routes, require_auth

        capsys.readouterr()
        assert dispatch(build_parser().parse_args(["paper", "compare", aid])) == 0
        assert json.loads(capsys.readouterr().out)["attribution"] == attribution
        app = FastAPI()
        register_portfolio_routes(app)
        app.dependency_overrides[require_auth] = lambda: None
        accounts = TestClient(app).get("/api/portfolio/accounts").json()["accounts"]
        observed = next(r["comparison"] for r in accounts if r.get("paper_id") == aid)
        assert observed["attribution"] == attribution
        assert observed["latest_gap"]["execution_coverage"] == covered
        assert "error" in page(-1)
        assert attribution["matched_sides"] == 1
        assert attribution["price_effect"] == pytest.approx(1)
        assert attribution["gap"] == pytest.approx(
            attribution["fees_saved"] + attribution["price_effect"] + attribution["unmatched_cash"]
            + attribution["closing_positions"] + attribution["dividend_effect"]
            + attribution["fractional_cash"] + attribution["unexplained"]
        )

        from src.paper.daily import _advance

        db = ledger.connection
        cursor = ledger.account(aid)["cursor_utc"]
        with ledger.transaction():
            db.execute("UPDATE accounts SET cursor_utc='2026-01-05T20:59:59Z' WHERE id=?", (aid,))
        blocked = compare(ledger, aid)
        assert blocked["through"] == "2026-01-02"
        assert blocked["evidence_break"] == {"date": "2026-01-05", "check": "close"}
        with ledger.transaction():
            db.execute("UPDATE accounts SET cursor_utc=? WHERE id=?", (cursor, aid))
        # A balanced account can still use a different close from the journal.
        original = db.execute(
            "SELECT market_value_base,nav_base FROM nav WHERE account_id=? AND date='2026-01-02'", (aid,)
        ).fetchone()
        lots = json.loads(db.execute(
            "SELECT marks FROM nav_holdings WHERE account_id=? AND date='2026-01-02'", (aid,)
        ).fetchone()[0])
        saved_lots = encode(lots)
        lot = next(item for item in lots if item["symbol"] == "MSFT.US")
        lot["close"] = decimal(lot["close"]) + 1
        lot["value"] = lot["close"] * lot["qty"]
        with ledger.transaction():
            db.execute("UPDATE nav_holdings SET marks=? WHERE account_id=? AND date='2026-01-02'", (encode(lots), aid))
            db.execute("UPDATE nav SET market_value_base=market_value_base+?, nav_base=nav_base+? "
                       "WHERE account_id=? AND date='2026-01-02'", (lot["qty"], lot["qty"], aid))
        marks = {}
        conflict = compare(ledger, aid, marks=marks)
        assert conflict.get("evidence_break") == {"date": "2026-01-02", "check": "close"}
        assert list(marks) == ["2025-12-31"]
        assert conflict["difference_pp"] is None
        assert page(0)["evidence_break"] == conflict["evidence_break"]
        assert dispatch(build_parser().parse_args(["paper", "compare", aid])) == 0
        assert json.loads(capsys.readouterr().out)["evidence_break"] == conflict["evidence_break"]
        rows = TestClient(app).get("/api/portfolio/accounts").json()["accounts"]
        observed = next(r["comparison"] for r in rows if r.get("paper_id") == aid)
        assert observed["evidence_break"] == conflict["evidence_break"]
        with ledger.transaction():
            db.execute("UPDATE nav_holdings SET marks=? WHERE account_id=? AND date='2026-01-02'", (saved_lots, aid))
            db.execute("UPDATE nav SET market_value_base=?, nav_base=? WHERE account_id=? AND date='2026-01-02'",
                       (*original, aid))
        assert compare(ledger, aid)["curve"] == detailed["curve"]

        # Offset a quantity error with the opposite change in price, preserving the market value.
        db.execute("SAVEPOINT damaged_mark")
        lots = json.loads(db.execute(
            "SELECT marks FROM nav_holdings WHERE account_id=? AND date='2026-01-02'", (aid,)
        ).fetchone()[0])
        lots[0]["qty"] = 1
        lots[0]["close"] = lots[0]["value"]
        db.execute("UPDATE nav_holdings SET marks=? WHERE account_id=? AND date='2026-01-02'", (encode(lots), aid))
        assert compare(ledger, aid)["evidence_break"] == {"date": "2026-01-02", "check": "close"}
        db.execute("ROLLBACK TO damaged_mark")
        db.execute("RELEASE damaged_mark")

        db.execute("SAVEPOINT pending")
        db.execute("INSERT INTO nav_pending VALUES(?,'2026-01-05','2026-01-06','100','[]')", (aid,))
        waiting = compare(ledger, aid)
        assert waiting["reason"] == "waiting_for_common_marks"
        assert waiting["curve"] == report["curve"]
        assert waiting["attribution"] == first
        db.execute("ROLLBACK TO pending")
        db.execute("RELEASE pending")

        # The first day has no fills, but still needs the original decision.
        db.execute("SAVEPOINT first_basket")
        assert db.execute(
            "DELETE FROM requests WHERE account_id=? AND kind='basket' AND request_id LIKE '%:2026-01-02'",
            (aid,),
        ).rowcount == 1
        missing = compare(ledger, aid)
        assert missing["evidence_break"] == {"date": "2026-01-02", "check": "decision"}
        assert missing["through"] is None and "attribution" not in missing
        db.execute("ROLLBACK TO first_basket")
        db.execute("RELEASE first_basket")

        # Corrupt one ledger fact at a time after a genuine version switch and fill.
        for mutation in (
            "UPDATE nav SET isolation_level=NULL WHERE date='2026-01-05' AND account_id=?",
            "UPDATE nav SET cash_base='1' WHERE date='2026-01-05' AND account_id=?",
            "UPDATE nav SET market_value_base='1',nav_base=cash_base+1 WHERE date='2026-01-05' AND account_id=?",
            "UPDATE nav SET nav_base='1' WHERE date='2026-01-05' AND account_id=?",
            "INSERT INTO events(account_id,instant,kind,code,detail) "
            "VALUES(?,'2026-01-05T14:30:00+00:00','corporate','ex_date','bad')",
            "UPDATE fills SET fee='-1' WHERE account_id=?",
            "UPDATE fills SET fee='NaN' WHERE account_id=?",
            "UPDATE fills SET fee_breakdown='{}' WHERE account_id=?",
            "UPDATE fills SET fee_breakdown=json_object('commission_only',fee) WHERE account_id=?",
            "UPDATE fills SET fee_breakdown=json_set(fee_breakdown,'$.extra','0') WHERE account_id=?",
            "UPDATE fills SET rules_version='other' WHERE account_id=?",
            "UPDATE fills SET data_source='' WHERE account_id=?",
            "INSERT INTO fills SELECT 'copy-' || id,order_id,account_id,session_date,fill_instant,"
            "price,qty,fee,fee_breakdown,data_source,rules_version,hindsight FROM fills WHERE account_id=?",
            "UPDATE fills SET price='0' WHERE account_id=?",
            "UPDATE fills SET price=price+1 WHERE account_id=?",
            "UPDATE fills SET hindsight=1 WHERE account_id=?",
            "UPDATE fills SET fill_instant='2026-01-05T23:00:00+00:00' WHERE account_id=?",
            "UPDATE orders SET next_fill_instant='2026-01-05T14:31:00+00:00' WHERE account_id=? AND status='filled'",
            "UPDATE orders SET phase='close' WHERE account_id=? AND status='filled'",
            "UPDATE orders SET status='cancelled' WHERE account_id=? AND status='filled'",
            "UPDATE orders SET request_hash='[]' WHERE account_id=? AND status='filled'",
            "UPDATE orders SET submitted_at='2026-01-05T14:30:00+00:00' WHERE account_id=? AND status='filled'",
            "UPDATE orders SET client_order_id='other:' || symbol WHERE account_id=? AND status='filled'",
            "UPDATE requests SET request_hash='other' WHERE account_id=? AND kind='basket' AND request_id LIKE '%:2026-01-05'",
            "INSERT INTO requests SELECT account_id,kind,'orphan:2026-01-05',request_hash,result_ref "
            "FROM requests WHERE account_id=? AND kind='basket' AND request_id LIKE '%:2026-01-05'",
            "DELETE FROM strategy_targets WHERE account_id=? AND session_date='2026-01-05'",
            "UPDATE strategy_targets SET version_sha256='other' WHERE account_id=? AND session_date='2026-01-05'",
            "UPDATE strategy_targets SET targets='{}' WHERE account_id=? AND session_date='2026-01-05'",
            "UPDATE strategy_targets SET targets=json_remove(targets,'$.observation.pool') "
            "WHERE account_id=? AND session_date='2026-01-05'",
            "UPDATE fills SET qty=qty+1 WHERE account_id=?",
            "UPDATE fills SET session_date='2026-01-06' WHERE account_id=?",
            "UPDATE orders SET account_id=(SELECT id FROM accounts WHERE label='Control') "
            "WHERE account_id=? AND status='filled'",
            "DELETE FROM fills WHERE account_id=?",
        ):
            db.execute("SAVEPOINT damage")
            assert db.execute(mutation, (aid,)).rowcount
            marks, history = {}, {}
            partial = compare(ledger, aid, marks=marks, gap_history=history)
            assert partial["reason"] == "ledger_evidence_break", mutation
            assert _advance(ledger, ledger.account(aid), finish, prices) == partial["reason"]
            assert partial["evidence_break"]["date"] == "2026-01-05"
            if "strategy_targets" in mutation or "requests" in mutation:
                assert partial["evidence_break"]["check"] == "decision"
            if any(term in mutation for term in ("fee", "fill_instant", "UPDATE orders", "rules_version", "data_source")):
                assert partial["evidence_break"]["check"] == "execution"
            if "cash_base" in mutation:
                assert partial["evidence_break"]["check"] == "close"
            assert partial["curve"] == report["curve"]
            assert partial["attribution"] == first
            assert max(marks) == max(history) == "2026-01-02"
            db.execute("ROLLBACK TO damage")
            db.execute("RELEASE damage")
        # An orphan receipt conflicts only inside its own account. Read the
        # committed ledger again through each public comparison surface.
        with ledger.transaction():
            assert db.execute(
                "INSERT INTO requests SELECT (SELECT id FROM accounts WHERE label='Control'),"
                "kind,'orphan:2026-01-05',request_hash,result_ref FROM requests "
                "WHERE account_id=? AND kind='basket' AND request_id LIKE '%:2026-01-05'",
                (aid,),
            ).rowcount == 1
        assert page(0)["through"] == "2026-01-05"
        with ledger.transaction():
            db.execute("UPDATE requests SET account_id=? WHERE request_id='orphan:2026-01-05'", (aid,))
        capsys.readouterr()
        assert dispatch(build_parser().parse_args(["paper", "compare", aid])) == 0
        cli = json.loads(capsys.readouterr().out)
        accounts = TestClient(app).get("/api/portfolio/accounts").json()["accounts"]
        api = next(r["comparison"] for r in accounts if r.get("paper_id") == aid)
        for view in (page(0), cli, api):
            assert view["evidence_break"] == {"date": "2026-01-05", "check": "decision"}
            assert view["through"] == "2026-01-02" and view["attribution"] == first
        with ledger.transaction():
            db.execute("DELETE FROM requests WHERE request_id='orphan:2026-01-05'")
        assert page(0)["through"] == "2026-01-05"
        # A forged fee label preserves cash and NAV. Fresh readers must still stop at the prior close.
        with ledger.transaction():
            db.execute("UPDATE fills SET fee_breakdown=json_object('other',fee) WHERE account_id=?", (aid,))
        capsys.readouterr()
        assert dispatch(build_parser().parse_args(["paper", "compare", aid])) == 0
        cli = json.loads(capsys.readouterr().out)
        accounts = TestClient(app).get("/api/portfolio/accounts").json()["accounts"]
        api = next(r["comparison"] for r in accounts if r.get("paper_id") == aid)
        for view in (page(0), cli, api):
            assert view["evidence_break"] == {"date": "2026-01-05", "check": "execution"}
            assert view["through"] == "2026-01-02" and view["attribution"] == first
        db.execute("UPDATE accounts SET base_currency='HKD' WHERE id=?", (aid,))
        marks = {}
        invalid = compare(ledger, aid, marks=marks)
        assert invalid["reason"] == "ledger_evidence_break"
        assert not marks and invalid["through"] is None and "attribution" not in invalid


def test_trading_file_to_history_and_forward_only_api(tmp_path, monkeypatch, capsys):
    import asyncio
    import json
    from datetime import UTC, datetime
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from fastmcp import Client

    import mcp_server
    from cli.commands.paper_trade import dispatch
    from cli.commands.parser import build_parser
    from src.api import paper_trade_routes as routes
    from src.api import portfolio_routes
    from src.paper.ledger import Ledger
    from src.personal import service
    from src.tools.paper_account_tool import PaperAccountTool, PaperTradeTool

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2025, 12, 31, 23, tzinfo=UTC)

    monkeypatch.setattr(service, "datetime", Clock)
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    (tmp_path / "uploads").mkdir()
    (tmp_path / "paper").mkdir()
    records, frames = world()
    pd.DataFrame(records).rename(columns={"when": "datetime"}).to_csv(
        tmp_path / "uploads/test.csv", index=False
    )
    path = tmp_path / "paper/paper.db"
    with Ledger.open(path) as ledger, ledger.transaction() as db:
        for s, df in frames.items():
            db.execute("INSERT INTO symbols VALUES(?,?,?,?,?)", (s, "us", "USD", None, int(s == "SPY.US")))
            db.executemany(
                "INSERT INTO bars VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    (s, str(d.date()), *map(str, values), "fixture", Clock.now().isoformat())
                    for d, values in zip(df.index, df[["open", "high", "low", "close", "volume"]].values)
                ],
            )
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    portfolio_routes.register_portfolio_routes(app)
    app.dependency_overrides[portfolio_routes.require_auth] = lambda: None
    app.dependency_overrides[routes.require_auth] = lambda: None
    app.dependency_overrides[routes.require_settings_write_auth] = lambda: None
    client = TestClient(app)
    endpoint = "/api/personal-strategies"
    assert client.get(endpoint).json() == []
    assert not (tmp_path / "shadow").exists()
    req = {"action": "import", "journal_path": "uploads/test.csv", "through": "2025-12-31", "cash": 100000}
    writer = PaperTradeTool()
    invalid = json.loads(writer.execute(**req, source_id="invented"))
    assert invalid["error"] == "personal_source_not_found"
    assert not (tmp_path / "shadow").exists()
    result = client.post(endpoint, json=req).json()
    assert result.get("accepted"), result
    assert client.post(endpoint, json=req).json() == result
    ref = {k: result[k] for k in ("version", "source_id")}
    from src.portfolio.attribution import journal_attribution

    actual = journal_attribution(ref["version"])
    assert actual["fees"] == len(records)
    assert actual["closing"] == pytest.approx(100000 + actual["net"], abs=0.01)
    assert actual["twr"] == pytest.approx(actual["net"] / 100000, abs=1e-7)
    assert actual["end"] == req["through"]
    listed, = json.loads(PaperAccountTool().execute(action="strategies"))
    rules = listed.pop("entry_rules")
    assert rules[0].startswith("r1 <= -") and listed == result
    combined = json.loads(writer.execute(**req, include_review=True))
    assert combined["entry_rules"] == rules
    review = client.post(endpoint, json=dict(ref, action="review")).json()
    assert len(review["windows"]) == 2 and combined["review"] == review
    report = client.post(endpoint, json=dict(ref, action="backtest", robustness=True)).json()
    assert report["sessions"] > 100 and report["metrics"]["total_trades"] > 0
    from src.config.paths import get_runs_dir
    from src.projects.lifecycle import verify_report

    root = get_runs_dir() / report["run_id"]
    assert report["run_id"] != result["run_id"]
    from src.api.runs_routes import _personal_summary

    verify_report(root, report["report_sha256"])
    assert _personal_summary(root) == dict(
        codes=sorted(frames),
        total_return=report["metrics"]["total_return"], report_sha256=report["report_sha256"],
        start_date=report["start"], end_date=report["end"],
    )
    card = json.loads((root / "run_card.json").read_text())
    assert card["reproducibility"]["version"] == report["version"] == result["version"]
    assert card["metrics"]["total_return"] == report["metrics"]["total_return"]
    assert "source_id" not in card["reproducibility"]
    for item in card["artifacts"]:
        file = root / item["path"]
        original = file.read_bytes()
        file.write_bytes(original + b" ")
        assert not _personal_summary(root)
        with pytest.raises(ValueError, match="artifacts"):
            verify_report(root, report["report_sha256"])
        file.write_bytes(original)
    assert len(report["variants"]) == 2
    assert client.get("/api/paper-accounts").json() == []
    assert (
        client.post(
            endpoint, json=dict(ref, action="track", version="other", label="demo", request_id="1")
        ).status_code
        == 404
    )
    assert "opening" not in result
    assert client.get(endpoint).json()[0]["opening"]["holdings"] == {"MSFT.US": 100}
    tracking = dict(ref, action="track", label="demo", request_id="1")
    assert client.post(endpoint, json={**tracking, "anchor_version": "stale"}).status_code == 422
    from src.portfolio.compatibility import PORTFOLIO_VALUATION_VERSION
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.store import PortfolioStore

    settings = PortfolioSettingsStore()
    conn = settings.connection_store.ensure("primary", "longbridge-live-sdk-readonly", "Primary")
    settings.save({"sources": [{"connection_id": "primary"}]})
    portfolio_store = PortfolioStore()
    from decimal import Decimal

    cash = client.get(endpoint).json()[0]["opening"]["cash"]
    # The journal keeps native precision. Portfolio persists USD legs at 8 dp.
    cash_usd = Decimal(cash).quantize(Decimal("0.00000001"))
    account = {
        "source_id": "primary", "status": "ok", "broker": "longbridge", "environment": "live",
        "source_kind": "connection", "profile_id": conn.profile_id, "binding_key": conn.binding_key,
        "cash_usd": float(cash_usd), "total_usd": 100000, "priced_value_usd": float(100000 - cash_usd),
        "observed_account_key": "login", "position_count": 1, "include_cash": True, "reported_cash": {"USD": str(cash)},
        "unpriced_position_count": 0, "unpriced_or_other_usd": 0,
        "balance_details": [{"currency": "USD", "cash_infos": [{"currency": "USD", "available_cash": cash,
                                             "frozen_cash": 0, "settling_cash": 0}]}],
    }

    def capture(sid, origin, *, stale=False, connection=conn, login="login"):
        from src.portfolio.store import _login_key
        key = connection.id
        portfolio_store.save_snapshot({
            "snapshot_id": sid, "created_at": Clock.now().isoformat(), "complete": True,
            "valuation_version": PORTFOLIO_VALUATION_VERSION, "totals": {"usd": account["total_usd"], "cny": account["total_usd"] * 7},
            "fx": {"stale": stale, "rates": {"USD": 1}},
            "accounts": [dict(account, read_origin=origin, source_id=key, binding_key=connection.binding_key,
                              observed_account_key=_login_key(connection.binding_key, login))],
            "positions": [{"source_id": key, "profile_id": conn.profile_id, "broker": "longbridge", "asset_type": "stock", "priced": True,
                           "market_price": str((100000 - cash_usd) / 100), "market_value_usd": account["priced_value_usd"],
                           "currency": "USD", "symbol": "MSFT", "quantity": 100}],
        }, observed_logins={key: login})

    empty = client.post(endpoint, json=dict(tracking, snapshot_id="", portfolio_source=""))
    assert empty.status_code == 422 and "snapshot_and_portfolio_source_required" in empty.text
    capture("mock", "injected")
    checked = dict(tracking, snapshot_id="mock", portfolio_source="primary", request_id="linked", label="Checked")
    rejected = client.post(endpoint, json=checked)
    assert rejected.status_code == 422 and "live_portfolio_connection_required" in rejected.text
    assert client.get("/api/paper-accounts").json() == []
    account["total_usd"] -= 5
    capture("overvalued", "connector")
    assert client.get("/api/portfolio").json()["snapshot"]["accounts"][0]["can_reconcile_shadow"] is False
    rejected = client.post(endpoint, json=dict(checked, snapshot_id="overvalued"))
    assert rejected.status_code == 422 and "unresolved_portfolio_assets" in rejected.text
    assert client.get("/api/paper-accounts").json() == []
    account["total_usd"] += 5
    capture("cached", "connector", stale=True)
    assert client.get("/api/portfolio").json()["snapshot"]["accounts"][0]["can_reconcile_shadow"] is False
    rejected = client.post(endpoint, json=dict(checked, snapshot_id="cached"))
    assert rejected.status_code == 422 and "portfolio_cash_not_verifiable" in rejected.text
    assert client.get("/api/paper-accounts").json() == []
    capture("verified", "connector")
    capture("later", "connector")
    latest = client.get("/api/portfolio").json()["snapshot"]["accounts"][0]
    assert latest["can_reconcile_shadow"] is True
    checked["snapshot_id"] = "verified"
    linked = client.post(endpoint, json=checked).json()
    assert linked.get("account_id"), linked
    assert client.post(endpoint, json=checked).json() == linked
    receipt = json.loads(writer.execute(**checked))
    assert receipt["paper"]["id"] == linked["account_id"]
    segment = receipt["paper"]["comparison"]["segments"][0]
    assert len(segment["portfolio_digest"]) == 64 and "primary" not in str(segment)
    assert segment["opening_journal_version"] == ref["version"]
    assert segment["portfolio_captured_at"] == Clock.now().isoformat()
    assert receipt["paper"]["comparison"]["opening_basis"] == "portfolio_snapshot"
    assert receipt["paper"]["comparison"]["activity_source"] == "journal"
    from src.portfolio.accounts import account_overview
    preview = account_overview(None)["accounts"][0]["comparison"]
    assert preview["opening_basis"] == "portfolio_snapshot" and "portfolio_digest" not in str(preview)
    with Ledger.open(path) as ledger, ledger.transaction() as db:
        db.execute("SAVEPOINT damage")
        db.execute("UPDATE events SET detail=? WHERE code='tracking_started'",
                   (json.dumps(dict(segment, portfolio_digest="0" * 64)),))
        from src.personal.comparison import compare
        assert compare(ledger, linked["account_id"])["opening_basis"] == "unknown"
        db.execute("ROLLBACK TO damage")
        # A pre-upgrade request contained only a digest. Do not assume a
        # journal-only opening or infer a check from a surviving event.
        request = json.loads(db.execute("SELECT request_hash FROM requests WHERE kind='create'").fetchone()[0])
        request[6][3] = segment["portfolio_digest"]
        db.execute("UPDATE requests SET request_hash=? WHERE kind='create'", (json.dumps(request),))
        assert compare(ledger, linked["account_id"])["opening_basis"] == "unknown"
        db.execute("ROLLBACK TO damage")
        db.execute("RELEASE damage")
    assert client.post(endpoint, json=dict(checked, anchor_version="stale")).status_code == 409
    capsys.readouterr()
    command = ["paper", "track", "--source-id", ref["source_id"], "--version", ref["version"],
               "--label", "Checked", "--request-id", "linked", "--snapshot-id", "verified",
               "--portfolio-source", "primary"]
    assert dispatch(build_parser().parse_args(command)) == 0
    assert json.loads(capsys.readouterr().out) == linked
    for changed in [dict(checked, snapshot_id="later"), dict(tracking, label="Checked", request_id="linked")]:
        conflict = client.post(endpoint, json=changed)
        assert conflict.status_code == 409 and "request_id_conflict" in conflict.text
    assert len(client.get("/api/paper-accounts").json()) == 1
    aid = client.post(endpoint, json=tracking).json()["account_id"]
    assert client.post(endpoint, json=tracking).json()["account_id"] == aid
    receipt = json.loads(writer.execute(**tracking))
    assert receipt["paper"]["id"] == aid
    assert receipt["paper"]["comparison"] == client.get("/api/paper-accounts/" + aid).json()["comparison"]
    assert receipt["paper"]["comparison"]["curve"] == []
    duplicated = client.post(
        endpoint, json=dict(action="combine", account_ids=[aid, aid], base_currency="USD")
    )
    assert duplicated.status_code == 422 and "distinct_shadow_sources" in duplicated.text
    # A second export at a different timestamp has a distinct journal identity,
    # but both openings reconcile to the same connected account.
    another = pd.DataFrame(records).rename(columns={"when": "datetime"})
    another["datetime"] = pd.to_datetime(another["datetime"]) + pd.Timedelta(hours=1)
    another.to_csv(tmp_path / "uploads/other.csv", index=False)
    other = client.post(endpoint, json=dict(req, journal_path="uploads/other.csv")).json()
    assert other.get("accepted") and other["source_id"] != ref["source_id"]
    second = dict(checked, source_id=other["source_id"], version=other["version"], snapshot_id="later",
                  request_id="other", label="Other")
    another_id = client.post(endpoint, json=second).json()["account_id"]
    pair = dict(action="combine", account_ids=[linked["account_id"], another_id], base_currency="USD")
    duplicate = client.post(endpoint, json=pair)
    assert duplicate.status_code == 422 and "distinct_shadow_sources" in duplicate.text
    assert "account_pin" not in str(receipt)
    alias = settings.connection_store.ensure("alias", conn.profile_id, "Alias")
    settings.save({"sources": [{"connection_id": key} for key in ("primary", "alias")]})
    capture("alias", "connector", connection=alias)
    via_alias = dict(second, request_id="alias", label="Alias", snapshot_id="alias", portfolio_source="alias")
    alias_id = client.post(endpoint, json=via_alias).json()["account_id"]
    pair["account_ids"][1] = alias_id
    duplicate = client.post(endpoint, json=pair)
    assert duplicate.status_code == 422 and "distinct_shadow_sources" in duplicate.text
    assert "broker_pin" not in str(client.get("/api/paper-accounts/" + alias_id).json())
    capture("different", "connector", login="different-login")
    distinct = client.post(endpoint, json=dict(second, request_id="third", label="Third", snapshot_id="different"))
    assert distinct.is_success, distinct.text
    pair["account_ids"][1] = distinct.json()["account_id"]
    result = client.post(endpoint, json=pair)
    assert result.is_success and "account_pin" not in result.text
    with Ledger.open(path) as ledger, ledger.transaction() as db:
        query = "SELECT request_hash FROM requests WHERE kind='create' AND account_id=?"
        params = (pair["account_ids"][1],)
        original = db.execute(query, params).fetchone()[0]
        private = json.loads(original)[6][3]["account_pin"]
        assert private not in result.text and private not in str(client.get("/api/paper-accounts/" + params[0]).json())
        update = "UPDATE requests SET request_hash=? WHERE kind='create' AND account_id=?"
        db.execute(update, (original.replace(private, "0" * 64), *params))
    try:
        damaged = client.post(endpoint, json=pair)
        assert damaged.status_code == 422 and "invalid_source_lineage" in damaged.text
        assert client.get("/api/paper-accounts/" + params[0]).json()["comparison"]["opening_basis"] == "unknown"
    finally:
        with Ledger.open(path) as ledger, ledger.transaction() as db:
            db.execute(update, (original, *params))
    changed = dict(req, source_id=ref["source_id"], cash=101000)
    assert client.post(endpoint, json=changed).status_code == 422
    changed["reconcile_from"] = ref["version"]
    fork = client.post(endpoint, json=changed).json()
    assert fork["source_id"] != ref["source_id"]
    assert client.get("/api/paper-accounts/" + aid).json()["comparison"]["source_id"] == ref["source_id"]
    capsys.readouterr()
    assert dispatch(build_parser().parse_args(["paper", "compare", aid])) == 0
    assert json.loads(capsys.readouterr().out)["through"] is None

    async def run():
        async with Client(mcp_server.mcp) as connection:
            response = await connection.call_tool("paper_account", {"action": "compare", "account_id": aid})
            assert json.loads(response.content[0].text)["version"] == ref["version"]
            await connection.call_tool("paper_trade", {"action": "stop", "params": {"account_id": aid}})

    asyncio.run(run())
    assert client.get("/api/paper-accounts/" + aid).json()["comparison"]["stopped"]
    assert (
        client.post("/api/paper-accounts", json={"action": "settle", "account_id": aid}).json()["status"]
        == "stopped"
    )


def test_source_reconciliation_and_missing_fee_rejection(tmp_path):
    from src.personal.study import journal
    from src.personal.comparison import _check_portfolio
    from datetime import datetime, UTC, date

    path = tmp_path / "invalid.csv"
    path.write_text("datetime,symbol,side,qty,price,fee\n2025-12-31,AAPL,buy,1,123,unknown\n")
    with pytest.raises(ValueError, match="explicit_fees"):
        journal(path)
    anchor = date(2025, 12, 31)
    now = datetime(2025, 12, 31, 23, tzinfo=UTC)
    info = {"currency": "USD", "available_cash": 10, "frozen_cash": 0, "settling_cash": 0}
    account = {
        "source_id": "test", "status": "ok", "balance_details": [{"currency": "USD", "cash_infos": [info]}],
        "environment": "live", "source_kind": "connection", "read_origin": "connector",
        "profile_id": "longbridge-live-sdk-readonly", "binding_key": "current", "observed_account_key": "user", "include_cash": True,
        "cash_usd": 10, "total_usd": 55, "priced_value_usd": 45,
        "position_count": 1, "reported_cash": {"USD": "10.00"}, "unpriced_position_count": 0, "unpriced_or_other_usd": 0,
    }
    p = {
        "source_id": "test",
        "profile_id": account["profile_id"],
        "asset_type": "stock",
        "priced": True,
        "currency": "USD",
        "symbol": "AAPL",
        "quantity": 1,
    }
    p.update(market_price=45, market_value_usd=45)
    snapshot = {"created_at": now.isoformat(), "accounts": [account], "positions": [p],
                "fx": {"stale": False, "rates": {"USD": 1}}}
    marks = {"cash": "10", "positions": {"AAPL.US": {"qty": 1}}}
    _check_portfolio(snapshot, "test", "us", anchor, marks, now)
    for fx in (None, {}, {"stale": True, "rates": {"USD": 1}}, {"stale": False, "rates": {"USD": 2}}):
        with pytest.raises(ValueError, match="cash_not_verifiable"):
            _check_portfolio(dict(snapshot, fx=fx), "test", "us", anchor, marks, now)
    for account_changes, position_changes, reason in [
        ({"cash_usd": 11, "total_usd": 56}, {}, "cash_not_verifiable"),
        ({"priced_value_usd": 46, "total_usd": 56}, {}, "unresolved_portfolio_assets"),
        ({}, {"market_price": 44}, "unresolved_portfolio_assets"),
        ({}, {"market_value_usd": 46}, "unresolved_portfolio_assets"),
    ]:
        with pytest.raises(ValueError, match=reason):
            _check_portfolio(dict(snapshot, accounts=[{**account, **account_changes}],
                                  positions=[{**p, **position_changes}]), "test", "us", anchor, marks, now)
    for field, value, reason in [
        ("environment", "paper", "live_portfolio_connection_required"),
        ("read_origin", "injected", "live_portfolio_connection_required"),
        ("read_origin", None, "live_portfolio_connection_required"),
        ("source_kind", "extraetf", "live_portfolio_connection_required"),
        ("binding_key", None, "live_portfolio_connection_required"),
        ("observed_account_key", None, "live_portfolio_connection_required"),
        ("include_cash", False, "unresolved_portfolio_assets"),
        ("total_usd", 54, "unresolved_portfolio_assets"),
        ("total_usd", 56, "unresolved_portfolio_assets"),
        ("cash_usd", None, "unresolved_portfolio_assets"),
        ("priced_value_usd", "NaN", "unresolved_portfolio_assets"),
        ("reported_cash", {"USD": "10.01"}, "cash_not_verifiable"),
        ("reported_cash", {"USD": "10", "HKD": "-100"}, "cash_not_verifiable"),
    ]:
        with pytest.raises(ValueError, match=reason):
            _check_portfolio(dict(snapshot, accounts=[{**account, field: value}]), "test", "us", anchor, marks, now)
    for change in [{"market": "HK"}, {"profile_id": "other"}, {"broker": "other"},
                   {"symbol": "AAPL.US", "market": "SEHK"}]:
        with pytest.raises(ValueError, match="instrument_mismatch"):
            _check_portfolio(dict(snapshot, positions=[{**p, **change}]), "test", "us", anchor, marks, now)
    p.update(quantity=2, market_price=22.5)
    with pytest.raises(ValueError, match="position_mismatch"):
        _check_portfolio(snapshot, "test", "us", anchor, marks, now)
    p.update(quantity=1, market_price=45)
    info["settling_cash"] = 1
    with pytest.raises(ValueError, match="unsettled"):
        _check_portfolio(snapshot, "test", "us", anchor, marks, now)


def test_correct_split_changes_native_units_without_adding_a_new_entry():
    records, frames = world()
    first = records[0]
    symbol = first["symbol"]
    ex = frames[symbol].index[266]
    assert first["side"] == "buy"
    frames[symbol].loc[ex:, ["open", "high", "low", "close"]] /= 2
    for record in records:
        if record["symbol"] == symbol and pd.Timestamp(record["when"]) >= ex:
            record["qty"] *= 2
            record["price"] /= 2
    study = reconstruct(records, frames, 100000, actions={str(ex.date()): {symbol: {"ratio": 2, "cash": 0}}})
    mark = study.ledger[str(ex.date())]
    assert mark["positions"][symbol]["qty"] == 200
    assert symbol not in mark["entries"]
    assert study.signals[symbol].at[ex, "close"] == 2 * frames[symbol].at[ex, "close"]


def test_warmup_preserves_native_execution_and_quarter_boundaries():
    from src.personal.study import adjusted
    from src.personal.experiment import _periods

    dates = pd.to_datetime(["2025-03-27", "2025-03-28", "2025-03-31", "2025-04-01"])
    bars = pd.DataFrame(
        {key: [202.0, 100.0, 110.0, 121.0] for key in ("open", "high", "low", "close")}, index=dates
    )
    bars["volume"] = 100
    terms = {"2025-03-28": {"A": {"cash": 2, "ratio": 2}}}
    data = adjusted({"A": bars}, terms, anchor_end=True)["A"]
    assert list(data.close) == pytest.approx([100, 100, 110, 121])
    assert list(data.volume) == [200, 100, 100, 100]
    data.loc[dates[2], "open"] = 100
    equity = pd.DataFrame({"equity": [102.0, 103.0]}, index=dates[2:])
    assert [p["market_return"] for p in _periods(equity, data, 100)] == pytest.approx([0.1, 0.1])
    with pytest.raises(ValueError, match="missing_benchmark"):
        _periods(equity, data.iloc[:-1], 100)


def test_each_fill_matches_at_most_one_entry():
    result = evaluate([(1, "A"), (3, "A")], [(2, ["A", "B"], ["A"])])
    assert result["matched"] == 1 and result["precision"] == 1
    assert result["recall"] == 0.5 and result["f1"] == pytest.approx(2 / 3)
    assert evaluate([(3, "A"), (1, "A")], [(6, ["A"], ["A"]), (2, ["A"], ["A"])])["matched"] == 2
    assert evaluate([(1, "A")], [(5, ["A"], ["A"])])["matched"] == 0


def test_native_split_execution_preserves_value(study, tmp_path, monkeypatch):
    from src.personal.experiment import experiment

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    model, begin = fit(study, len(study.dates))
    start = str(study.dates[begin].date())
    end = str(study.dates[-1].date())
    frames = {s: f.copy() for s, f in study.frames.items()}
    ex = str(study.dates[-100].date())
    for frame in frames.values():
        for col in ["open", "high", "low", "close"]:
            frame.loc[ex:, col] /= 2
        frame.loc[ex:, "volume"] *= 2
    actions = {ex: {c: {"ratio": "2", "cash": "0"} for c in frames}}
    report = experiment(model, frames, start, end, 100000, actions=actions, robustness=True)
    assert report["execution"] == "native_ledger" and report["metrics"]["total_trades"] > 0
    assert report["metrics"]["max_drawdown"] > -0.1
    assert len(report["variants"]) == 2
    assert min(p["market_return"] for p in report["periods"]) > -0.4


def test_combined_shadow_twr_uses_shared_fx_observation_and_blocks_gaps():
    from decimal import Decimal as D
    from src.personal.combined import _aggregate
    from src.paper.ledger import Ledger

    days = ["2025-12-30", "2026-01-02"]
    usd = {days[0]: (D(100), D(100), D(0)), days[1]: (D(110), D(120), D(10))}
    hkd = {days[0]: (D(800), D(800), D(0)), days[1]: (D(800), D(800), D(0))}
    with Ledger.open(":memory:") as ledger:
        db = ledger.connection

        def run():
            return _aggregate(db, [("USD", usd), ("HKD", hkd)], "USD", days, {"USD", "HKD"})

        assert run()["reason"] == "missing_fx" and "attribution" not in run()
        db.executemany(
            "INSERT INTO fx_rates VALUES('HKD',?,?)",
            [("2025-12-26", "8"), ("2025-12-31", "8"), ("2026-01-01", "7")],
        )
        r = run()
        assert r["curve"][-1]["fx_date"] == "2025-12-31"
        assert r["curve"][-1]["real"] == 0 and r["difference_pp"] == pytest.approx(1000 / 210)
        assert r["attribution"]["paper"] == {
            "opening": 200, "transfers": 10, "local_pnl": 10, "fx_effect": 0, "closing": 220,
        }
        hkd["2025-12-31"] = (D(800), D(800), D(1))
        assert run()["reason"] == "unmatched_flow" and "attribution" not in run()


def test_combined_attribution_translates_flows_at_prior_rates_and_stops_at_gap():
    from decimal import Decimal as D
    from src.personal.combined import _aggregate
    from src.paper.ledger import Ledger

    days = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-02-01"]
    hkd = dict(zip(days, [
        (D(800), D(800), D(0)), (D(960), D(880), D(80)),
        (D(900), D(850), D(-60)), (D(999), D(999), D(0)),
    ]))
    usd = {day: (D(50), D(50), D(0)) for day in days}
    with Ledger.open(":memory:") as ledger:
        db = ledger.connection
        db.executemany("INSERT INTO fx_rates VALUES('HKD',?,?)",
                       [("2026-01-03", "8"), ("2026-01-04", "10"), ("2026-01-05", "10")])
        legs = [("HKD", hkd), ("USD", usd), ("USD", usd)]
        report = _aggregate(db, legs, "USD", days, {"USD", "HKD"})
        assert report["reason"] == "missing_fx" and report["through"] == days[2]
        result = report["attribution"]
        assert result["opening_fx_date"] == "2026-01-03"
        assert result["real"] == dict(opening=200, transfers=4, local_pnl=10, fx_effect=-24, closing=190)
        assert result["paper"] == dict(opening=200, transfers=4, local_pnl=3, fx_effect=-22, closing=185)
        assert result["by_currency"]["HKD"]["real"]["closing"] == 90
        assert result["by_currency"]["USD"]["real"]["opening"] == 100
        inverse = _aggregate(db, legs, "HKD", days, {"USD", "HKD"})["attribution"]
        assert inverse["real"] == dict(opening=1600, transfers=20, local_pnl=80, fx_effect=200, closing=1900)
        for bad in ("0", "-1", "NaN", "unknown"):
            db.execute("UPDATE fx_rates SET rate=? WHERE day='2026-01-04'", (bad,))
            invalid = _aggregate(db, legs, "USD", days, {"USD", "HKD"})
            assert invalid["reason"] == "missing_fx" and "attribution" not in invalid


def test_asset_transfers_have_no_entry_labels_or_negative_inventory(study):
    day = str(study.dates[-1].date())
    symbol = "MSFT.US"
    with pytest.raises(ValueError, match="unverified_asset_transfer"):
        reconstruct(study.records, study.frames, 100000, transfers={day: {symbol: -101}})
    moved = reconstruct(study.records, study.frames, 100000, transfers={day: {symbol: -99}})
    assert moved.ledger[day]["positions"][symbol]["qty"] == 1
    assert moved.ledger[day]["entries"] == study.ledger[day]["entries"]
    assert moved.ledger[day]["flow"] == pytest.approx(-99 * study.frames[symbol].close.iloc[-2])


@pytest.mark.parametrize("with_credits,conflict,withdraw", [
    (False, False, False), (True, False, False), (False, True, False),
    pytest.param(True, False, True, id="late_two_markets"),
])
def test_two_market_sources_settle_and_compare_in_one_currency(
    tmp_path, monkeypatch, capsys, with_credits, conflict, withdraw,
):
    from datetime import datetime, UTC
    from src.paper.prices import Instrument, Prices, Bar
    from src.paper.fees import decimal
    from src.paper.ledger import Ledger
    from src.paper.settle import settle
    from src.personal.comparison import track
    from src.personal.store import save, store, get_study
    from src.personal.service import execute, PersonalAction

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    start = datetime(2025, 12, 31, 23, tzinfo=UTC)
    finish = datetime(2026, 1, 2, 23, tzinfo=UTC)
    records, original = world()
    ids = []
    (tmp_path / "paper").mkdir()
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        second = ("us", "USD") if conflict else ("hk", "HKD")
        for market, ccy in [("us", "USD"), second]:
            symbols = (
                list(original)
                if market == "us"
                else [
                    "00700.HK",
                    "00005.HK",
                    "00941.HK",
                    "00001.HK",
                    "00388.HK",
                    "00002.HK",
                    "00003.HK",
                    "00006.HK",
                    "02800.HK",
                ]
            )
            codes = dict(zip(original, symbols, strict=True))
            index = next(iter(original.values())).index
            dates = pd.DatetimeIndex(
                [d for d in pd.bdate_range("2020-01-01", "2025-12-31") if session(market, d.date())]
            )[-len(index) :]
            mapping = dict(zip(index, dates, strict=True))
            frames = {codes[c]: df.copy().set_axis(dates) for c, df in original.items()}
            journal = [
                dict(r, symbol=codes[r["symbol"]], when=mapping[pd.Timestamp(r["when"])].isoformat())
                for r in records
            ]
            instruments = {s: Instrument(s, market, ccy, None, s == symbols[-1]) for s in symbols}
            cash = 100000 + len(ids) if conflict else 100000
            inputs = {"cash": f"{cash}.00", "initial": {}, "flows": {}}
            if market == "hk":
                inputs["hk_lot_sizes"] = {c: 10 for c in symbols[:-1]}
            if withdraw:
                for record in journal:
                    record["price"] = round(float(record["price"]), 2)
                positions = reconstruct(journal, frames, cash).ledger["2025-12-31"]["positions"]
                for symbol, pos in positions.items():
                    journal.append(dict(symbol=symbol, when="2025-12-31T15:30:00", side="sell",
                                        qty=pos["qty"], price=50, fee=1))
            r = save(reconstruct(journal, frames, cash), inputs, start, instruments=instruments)
            assert r["accepted"], r["quarters"]
            aid = track(
                ledger,
                r["source_id"],
                r["version"],
                market + str(len(ids)),
                market + str(len(ids)),
                start,
                metadata=lambda c, *_: instruments[c],
            )
            ids.append(aid)
            with store(readonly=True) as db:
                previous = get_study(db, r["source_id"])
            for frame in frames.values():
                frame.loc[pd.Timestamp("2026-01-02")] = frame.iloc[-1]
            if conflict:
                journal.append(dict(symbol="SPY.US", when="2026-01-02T12:00:00",
                                    side="buy", qty=1, price=40, fee=1))
            if conflict and len(ids) == 2:
                frames["SPY.US"].loc[pd.Timestamp("2026-01-02"), ["close", "high"]] += 1
            if with_credits:
                journal.append(dict(symbol=codes["MSFT.US"], when="2026-01-02T12:00:00",
                                    side="dividend", amount=8 if market == "hk" else 3,
                                    price=0, fee=2 if market == "hk" else 1, qty=0))
            if withdraw:
                inputs["flows"] = {"2026-01-02": str(-ledger.cash(aid, ccy))}
            save(
                reconstruct(journal, frames, cash, flows=inputs["flows"]),
                inputs,
                finish,
                instruments=instruments,
                previous=previous,
            )

            class History(Prices):
                def read(self, symbols, start, end, as_of, **kwargs):
                    return {
                        c: {
                            d.date(): Bar(d.date(), *map(decimal, values), "fixture")
                            for d, *values in frames[c].itertuples(name=None)
                            if start <= d.date() <= end
                        }
                        for c in symbols
                    }

            assert settle(ledger, History(ledger), aid, finish).status == "settled"
        ledger.connection.executemany(
            "INSERT INTO fx_rates VALUES('HKD',?,?)", [("2025-12-26", "8"), ("2025-12-29", "8"), ("2025-12-31", "8")]
        )
        ledger.connection.commit()
    monkeypatch.setattr("src.paper.fx.yahoo_client.get_chart",
                        lambda *args, **kwargs: pytest.fail("FX after the common close was requested"))
    report = execute(PersonalAction(action="combine", account_ids=ids, base_currency="USD"))
    import json
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api import paper_trade_routes as routes
    from src.tools.paper_account_tool import PaperTradeTool
    from cli.commands.paper_trade import dispatch
    from cli.commands.parser import build_parser

    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_settings_write_auth] = lambda: None
    request = dict(action="combine", account_ids=ids, base_currency="USD")
    assert TestClient(app).post("/api/personal-strategies", json=request).json() == report
    assert json.loads(PaperTradeTool().execute(**request)) == report
    capsys.readouterr()
    assert dispatch(build_parser().parse_args(["paper", "combine", "--account-ids", *ids, "--base-currency", "USD"])) == 0
    assert json.loads(capsys.readouterr().out) == report
    if withdraw:
        assert report["reason"] is None and report["through"] == "2026-01-02"
        assert report["real_nav"] == 2.75 and report["paper_nav"] == 0
        assert report["difference_pp"] is None
        assert not report["real_periods"][0]["funded"] and not report["paper_periods"][0]["funded"]
        gap = report["attribution"]["equity_gap"]
        assert (gap["gap"], gap["dividend_effect"], gap["fees_saved"], gap["unexplained"]) == (-2.75, -4, 1.25, 0)
        assert report["accounts"][1]["native"]["equity_gap"]["gap"] == -6
        return
    if conflict:
        assert all(row["through"] == "2026-01-02" for row in report["accounts"]), report["accounts"]
        assert report["reason"] == "journal_conflicting_mark"
        assert report["conflict"] == dict(market="us", symbol="SPY.US", date="2026-01-02")
        assert report["anchor"] == "2025-12-31" and not report["curve"]
        assert "attribution" not in report
        reverse = execute(PersonalAction(action="combine", account_ids=ids[::-1], base_currency="USD"))
        assert reverse["conflict"] == report["conflict"]
        return
    assert report["through"] == "2026-01-02" and report["curve"][0]["fx_date"] == "2025-12-31"
    bridge = report["attribution"]
    us, hk = report["accounts"]
    assert [us["account_id"], hk["account_id"]] == ids
    assert all(a["through"] == report["through"] and not a["reason"] for a in report["accounts"])
    assert "native" not in us and us["currency"] == "USD"
    assert us["reporting"] == bridge["by_currency"]["USD"]
    assert hk["reporting"] == bridge["by_currency"]["HKD"]
    assert hk["native"]["real"]["closing"] == pytest.approx(hk["reporting"]["real"]["closing"] * 8)
    if with_credits:
        assert hk["native"]["equity_gap"]["dividend_effect"] == -8
    gap = bridge["equity_gap"]
    assert gap["gap"] == pytest.approx(report["paper_nav"] - report["real_nav"], abs=1e-8)
    if with_credits:
        assert gap["dividend_effect"] == -4
        assert gap["fees_saved"] == pytest.approx(1.25)
        assert bridge["by_currency"]["HKD"]["equity_gap"]["dividend_effect"] == -1
        assert bridge["by_currency"]["USD"]["equity_gap"]["dividend_effect"] == -3
        assert report["curve"][0]["real"] == pytest.approx(2.75 / bridge["real"]["opening"])
    else:
        assert report["curve"][0]["real"] == pytest.approx(0, abs=1e-6)
    assert report["attribution"]["real"]["closing"] == pytest.approx(report["real_nav"])

    from src.portfolio.accounts import account_overview
    from src.tools.paper_account_tool import PaperAccountTool

    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        with ledger.transaction() as db:
            original = db.execute("SELECT cash_base FROM nav WHERE account_id=?", (ids[1],)).fetchone()[0]
            db.execute("UPDATE nav SET cash_base='1.00' WHERE account_id=?", (ids[1],))
    issue = {"date": "2026-01-02", "check": "close"}
    damaged = TestClient(app).post("/api/personal-strategies", json=request).json()
    assert "attribution" not in damaged
    assert "evidence_break" not in damaged["accounts"][0]
    assert damaged["accounts"][1]["evidence_break"] == issue
    assert json.loads(PaperAccountTool().execute(action="compare", account_id=ids[1]))["evidence_break"] == issue
    overview = {r["paper_id"]: r for r in account_overview(None)["accounts"]}
    assert overview[ids[1]]["comparison"]["evidence_break"] == issue
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        with ledger.transaction() as db:
            db.execute("UPDATE nav SET cash_base=? WHERE account_id=?", (original, ids[1]))

    # A newly discovered transfer mismatch on one account must remain
    # visible even when there is no longer a single shared interval.
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        ledger.connection.execute("UPDATE shadow_links SET boundary=? WHERE account_id=?", (finish.date().isoformat(), ids[1]))
        ledger.connection.commit()
    blocked = TestClient(app).post("/api/personal-strategies", json=request).json()
    assert blocked["reason"] == "waiting_for_common_marks" and "attribution" not in blocked
    assert blocked["accounts"][0]["through"] == "2026-01-02"
    assert blocked["accounts"][0]["reason"] is None
    assert blocked["accounts"][1]["reason"] == "cashflow_break"
    assert blocked["accounts"][1]["through"] is None
    assert all("reporting" not in row and "native" not in row for row in blocked["accounts"])
    assert json.loads(PaperTradeTool().execute(**request)) == blocked

    # Stopped comparisons must ignore any later version of that journal.
    from src.personal.comparison import change, compare
    from src.personal.service import strategies

    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        change(ledger, ids[0], finish, None)
        pinned = compare(ledger, ids[0])
        assert pinned["stopped"] and pinned["journal_version"] != pinned["version"]
    stopped = TestClient(app).post("/api/personal-strategies", json=request).json()
    assert stopped["accounts"][0]["stopped"]
    with store() as db, db:
        db.execute("""INSERT INTO studies
            SELECT 'later',source_id,stored,through,market,report,records,daily,inputs,run_id,version
            FROM studies WHERE version=?""", (pinned["journal_version"],))
        db.execute("INSERT INTO study_checksums VALUES('later','broken','broken')")
    assert TestClient(app).post("/api/personal-strategies", json=request).json() == stopped
    for preview in (True, False):
        broken, *others = strategies(preview=preview)
        assert broken["error"] == "journal_evidence_unavailable"
        assert not broken["model"] and not broken["accepted"] and "opening" not in broken
        assert all("opening" not in item for item in others if item["source_id"] == pinned["source_id"])
        assert sum("opening" in item for item in others) == int(preview)
    assert json.loads(PaperAccountTool().execute(action="strategies"))[0] == broken


def test_execution_counts_match_gross_units_by_day_symbol_and_side():
    from src.personal.comparison import _execution_comparison, _trade_cash

    def trade(symbol, side, qty, day="2026-01-02"):
        return dict(symbol=symbol, side=side, qty=qty, price="10", when=day + "T10:10:00", session_date=day)

    real = [
        trade("A.US", "buy", 3), trade("A.US", "buy", 7), trade("B.US", "sell", 2),
        trade("C.US", "buy", 2), trade("C.US", "sell", 1), trade("D.US", "sell", 3),
        trade("E.US", "dividend", 0), trade("F.US", "buy", 1),
    ]
    paper = [
        trade("A.US", "buy", 10), trade("B.US", "buy", 2), trade("C.US", "buy", 1),
        trade("D.US", "sell", 4), trade("F.US", "buy", 1, "2026-01-05"),
    ]
    buys, totals, matched, effect = _execution_comparison(real, paper)
    assert matched == 3 and effect == 0
    real[0]["price"] = "12"  # A buy VWAP 10.60 vs 10 over 10 units
    real[2]["price"] = "99"  # B opposite side
    paper[2]["price"] = "11"  # C one overlapping buy, unmatched sale
    paper[3]["price"] = "12"  # D sells higher on three overlapping units
    from src.personal.comparison import _COVERAGE_TERMS, _coverage_summary
    from decimal import Decimal

    totals_by_book = dict.fromkeys(_COVERAGE_TERMS, Decimal(0))
    effect = _execution_comparison(real, paper, coverage=totals_by_book)[3]
    coverage = _coverage_summary(totals_by_book)["execution_coverage"]
    assert coverage["buy_effect"] == 5 and coverage["sell_effect"] == 6
    assert coverage["real"] == dict(gross=374, matched=146, ratio=146 / 374)
    assert coverage["paper"] == dict(gross=189, matched=147, ratio=147 / 189)
    assert effect == 6 - 1 + 6
    # B buys two instead of selling two. C's unmatched buy and sale cancel.
    # D sells one extra. The two unmatched F fills cancel across dates.
    assert _trade_cash(paper) - _trade_cash(real) - effect == -20 - 198 + 12
    assert buys == {"real_only": 1, "paper_only": 2, "same_day": 2}
    assert totals == {
        "real_only": 1, "paper_only": 1, "different_sides": 2, "different_units": 1, "same_units": 1,
    }


def test_combined_gap_uses_common_boundaries_and_intervening_trades():
    from decimal import Decimal as D
    from src.paper.ledger import Ledger
    from src.personal.combined import _aggregate
    from src.personal.comparison import _gap_history

    anchor, start, local, end, later = ("2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07", "2026-02-01")
    dates = [start, local, end, later]
    # Shadow already has a 16 HKD lead when the second source joins. Only
    # the Jan 6 trade belongs to the first common interval.
    journal = [
        dict(when=start, symbol="A", side="buy", qty=1, price=15, fee=3),
        dict(when=local, symbol="A", side="buy", qty=1, price=24, fee=1),
        dict(when=local, symbol="A", side="dividend", amount=5, fee=0),
        dict(when=later, symbol="A", side="sell", qty=1, price=400, fee=99),
    ]
    fills = [dict(session_date=start, symbol="A", side="buy", qty=1, price=2, fee=0)]
    credits = {local: {"dividend_effect": D(2), "fractional_cash": D(1)}}
    history = _gap_history(
        anchor, [{"date": d} for d in dates], {d: {"value": 0 if d == start else 27} for d in dates},
        {d: {"market_value_base": 0} for d in dates}, journal, fills, credits,
    )
    common = [start, end, later]
    usd = {d: (D(100), D(100), D(0)) for d in common}
    hkd = {start: (D(800), D(816), D(0)), end: (D(807), D(819), D(0)), later: (D(1), D(2), D(0))}
    flat = {d: dict.fromkeys(history[start], 0) for d in common}
    with Ledger.open(":memory:") as ledger:
        db = ledger.connection
        db.executemany("INSERT INTO fx_rates VALUES('HKD',?,?)", [("2026-01-03", "8"), ("2026-01-05", "10")])
        accounts = [{}, {}]
        report = _aggregate(db, [("HKD", hkd), ("USD", usd)], "USD", common, {"USD", "HKD"},
                            histories=[history, flat], accounts=accounts)
        native = accounts[0]["native"]["equity_gap"]
        assert native["gap"] == 12 and native["opening_gap"] == 16 and native["fx_effect"] == 0
        assert native["dividend_effect"] == -3 and native["unexplained"] == 0
        assert accounts[0]["reporting"]["equity_gap"]["gap"] == 1.2
    assert report["through"] == end and report["reason"] == "missing_fx"
    summary = report["attribution"]
    gap = summary["equity_gap"]
    assert gap == summary["by_currency"]["HKD"]["equity_gap"]
    assert native["execution_coverage"]["real"]["gross"] == 24
    assert gap == dict(execution_coverage=dict(real=dict(gross=3, matched=0, ratio=0),
                                                paper=dict(gross=0, matched=0, ratio=None),
                                                buy_effect=None, sell_effect=None),
                       opening_gap=2, fees_saved=0.125, price_effect=None, matched_sides=0,
                       unmatched_cash=3, position_change=-3.375, dividend_effect=-0.375,
                       fractional_cash=0.125, fx_effect=-0.3, unexplained=0, gap=1.2)
    assert report["paper_nav"] - report["real_nav"] == pytest.approx(gap["gap"])


@pytest.mark.parametrize("headers,values,expected", [
    ("Date,Symbol,Side,Quantity,Price,Fee", "2026-12-07,AAPL,buy,10,50,3", "3.0"),
    ("datetime,symbol,side,qty,price,commission,platform fee", "2026-12-07,AAPL,buy,10,50,1,2", "3.0"),
    ("Date,Symbol,Side,Quantity,Price,Commission,Platform Fee", "2026-12-07,AAPL,buy,10,50,0.1,0.2", "0.3"),
    ("datetime,symbol,side,qty,price,手续费,印花税,过户费", "2026-12-07,600000.SH,buy,100,10,3,0,1", "4.0"),
])
def test_imported_fees_follow_actual_headers(tmp_path, headers, values, expected):
    from src.personal.study import journal

    path = tmp_path / "activity.csv"
    path.write_text(headers + "\n" + values + "\n", encoding="utf-8")
    assert journal(path)[0]["fee"] == expected


@pytest.mark.parametrize("columns,values,error", [
    ("fee,commission", "3,2", "ambiguous_fees"),
    ("fee,fee", "3,3", "ambiguous_fees"),
    ("commission,platform fee", "3,-1", "invalid_trade_fee"),
    ("commission,platform fee", "3,", "explicit_fees_required"),
    ("fee", "0", "dividend_amount_required"),
    ("fee,net amount", "1,3", "dividend_gross_amount_required"),
])
def test_ambiguous_costs_and_missing_dividend_cash_block_import(tmp_path, columns, values, error):
    from src.personal.study import journal

    path = tmp_path / "activity.csv"
    path.write_text(f"datetime,symbol,side,qty,price,{columns}\n2026-12-07,AAPL,dividend,2,50,{values}\n")
    with pytest.raises(ValueError, match=error):
        journal(path)


def test_dividend_is_credited_from_cash_field_not_quantity_times_price(tmp_path):
    from src.personal.study import journal

    path = tmp_path / "activity.csv"
    path.write_text("datetime,symbol,side,qty,price,fee,net amount\n2026-12-07,AAPL,dividend,2,50,0,7\n")
    assert journal(path)[0]["amount"] == "7.0"

def test_same_currency_opposite_gains_and_transfers_stay_visible():
    from decimal import Decimal as D
    from src.personal.combined import _aggregate
    from src.paper.ledger import Ledger

    days = ["2026-01-05", "2026-01-06"]
    left = {days[0]: (D(100), D(100), D(0)), days[1]: (D(120), D(130), D(10))}
    right = {days[0]: (D(100), D(100), D(0)), days[1]: (D(80), D(70), D(-10))}
    accounts = [{}, {}]
    with Ledger.open(":memory:") as ledger:
        result = _aggregate(ledger.connection, [("USD", left), ("USD", right)], "USD", days,
                            {"USD"}, accounts=accounts)
    assert result["attribution"]["real"]["local_pnl"] == result["attribution"]["paper"]["local_pnl"] == 0
    assert [a["reporting"]["real"]["local_pnl"] for a in accounts] == [10, -10]
    assert [a["reporting"]["paper"]["local_pnl"] for a in accounts] == [20, -20]
    assert [a["reporting"]["real"]["transfers"] for a in accounts] == [10, -10]


def test_comparison_tool_paginates_whole_closes_without_losing_period_totals(monkeypatch):
    import json
    from src.tools import paper_account_tool as tools

    curve = [{"date": f"2026-01-{day:02d}", "session_gap": {"change": day}} for day in range(1, 23)]
    report = {"curve": curve, "segments": [{"version": "v" * 64}] * 20, "attribution": {"gap": 253}}
    monkeypatch.setattr(tools, "read", lambda *args: {"comparison": report})
    monkeypatch.setattr(tools, "TOOL_RESULT_LIMIT", 420)
    offset, collected = 0, []
    while offset is not None:
        raw = tools.PaperAccountTool().execute(action="compare", account_id="test", offset=offset)
        assert len(raw) <= 420
        page = json.loads(raw)
        assert page["attribution"] == report["attribution"] and page["segments_omitted"] == 20
        assert page["curve"] and page["later_points_omitted"] == offset
        collected = page["curve"] + collected
        assert len(collected) <= len(curve)
        offset = page["next_offset"]
    assert collected == curve


def test_import_checksums_cover_records_marks_and_history(study, tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from src.paper.prices import Instrument
    from src.personal.store import get_study, restore_history, save, store
    from src.portfolio.attribution import journal_attribution

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    instruments = {c: Instrument(c, "us", "USD", None, c == "SPY.US") for c in study.frames}
    inputs = {"cash": "100000.00", "initial": {}, "flows": {}}
    now = datetime(2026, 1, 9, tzinfo=UTC)
    result = save(study, inputs, now, instruments=instruments)
    version = result["version"]
    assert save(study, inputs, now, instruments=instruments)["version"] == version
    with store() as db:
        original = get_study(db, result["source_id"])
        assert set(restore_history(original)[0]) == set(study.frames)
        for column, value in (("records", "[]"), ("daily", "{}"), ("report", "{}")):
            with db:
                db.execute(f"UPDATE studies SET {column}=? WHERE version=?", (value, version))
            with pytest.raises(ValueError, match="journal_evidence_unavailable"):
                get_study(db, result["source_id"])
            with pytest.raises(ValueError, match="journal_evidence_unavailable"):
                journal_attribution(version)
            with db:
                db.execute(f"UPDATE studies SET {column}=? WHERE version=?", (original[column], version))
        with db:
            db.execute("UPDATE histories SET payload=? WHERE version=?", (b"broken", version))
        with pytest.raises(ValueError, match="journal_evidence_unavailable"):
            restore_history(original)
        with pytest.raises(ValueError, match="journal_evidence_unavailable"):
            journal_attribution(version)


@pytest.mark.parametrize("journal_ratio,paper_ratio", [(1, 1), (2, 2), (2, 1), (1, 2)])
def test_shadow_dividend_attribution_recognizes_receivable_once(
    study, tmp_path, monkeypatch, capsys, journal_ratio, paper_ratio,
):
    from datetime import datetime, UTC
    import json
    from src.paper.fees import decimal
    from src.paper.ledger import Ledger
    from src.paper.prices import Instrument, Prices, Bar
    from src.paper.settle import settle
    from src.personal.comparison import compare, track
    from src.personal.store import save, store, get_study

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    start = datetime(2025, 12, 31, 23, tzinfo=UTC)
    end = datetime(2026, 1, 5, 23, tzinfo=UTC)
    instruments = {c: Instrument(c, "us", "USD", None, c == "SPY.US") for c in study.frames}
    inputs = {"cash": "100000.00", "initial": {}, "flows": {}}
    summary = save(study, inputs, start, instruments=instruments)
    updated = {s: f.copy() for s, f in study.frames.items()}
    ex, payment = "2026-01-02", "2026-01-05"
    for frame in updated.values():
        for day in (ex, payment):
            frame.loc[pd.Timestamp(day)] = frame.iloc[-1]

    class FixturePrices(Prices):
        def read(self, symbols, start, end, as_of, **kwargs):
            return {c: {d.date(): Bar(d.date(), *map(decimal, values), "fixture")
                        for d, *values in updated[c].itertuples(name=None) if start <= d.date() <= end}
                    for c in symbols}

    (tmp_path / "paper").mkdir(exist_ok=True)
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        aid = track(ledger, summary["source_id"], summary["version"], "Dividends", "div", start,
                    metadata=lambda c, *_: instruments[c])
        amount = study.ledger["2025-12-31"]["positions"]["MSFT.US"]["qty"]
        records = study.records + [dict(symbol="MSFT.US", when=payment + "T11:00:00", side="dividend",
                                       qty=0, price=0, amount=amount, fee=0)]
        with store() as sources:
            previous = get_study(sources, summary["source_id"])
        actions = {ex: {"MSFT.US": {"ratio": str(journal_ratio), "cash": "1"}}}
        extended = reconstruct(records, updated, 100000, actions=actions)
        save(extended, dict(inputs, actions=actions), end, instruments=instruments, previous=previous)
        with store() as sources:
            current = get_study(sources, summary["source_id"])
        changed = {ex: {"MSFT.US": {"ratio": "3", "cash": "1"}}}
        with pytest.raises(ValueError, match="prior_cashflows_changed_reconcile_required"):
            save(extended, dict(inputs, actions=changed), end, instruments=instruments, previous=current)
        with ledger.transaction() as db:
            db.execute("INSERT INTO corporate_events VALUES('MSFT.US',?,?,'1','fixture','')",
                       (ex, str(paper_ratio)))
            db.execute("INSERT INTO dividend_dates VALUES('MSFT.US',?,?)", (ex, payment))
        assert settle(ledger, FixturePrices(ledger), aid, end).status == "settled"
        fx = {r["date"]: json.loads(r["fx"]) for r in db.execute("SELECT date,fx FROM nav WHERE account_id=?", (aid,))}
        assert decimal(fx[ex]["dividend_receivable_base"]) == amount > 0
        assert not fx[payment].get("dividend_receivable_base")
        verified = {}
        report = compare(ledger, aid, split_marks=verified)
        if journal_ratio != paper_ratio:
            assert report["evidence_break"] == {"date": ex, "check": "close"}
            assert not report["curve"] and report["difference_pp"] is None
            assert verified == {}
            return
        assert verified[ex]["MSFT.US"] == journal_ratio
        assert report["through"] == payment
        first, last = [point["session_gap"] for point in report["curve"]]
        assert first["dividends"] == dict(earned=amount, paid=0, outstanding=amount, journal=0)
        assert last["dividends"] == dict(earned=0, paid=amount, outstanding=0, journal=amount)
        assert report["attribution"]["dividends"] == dict(earned=amount, paid=amount, outstanding=0, journal=amount)
        assert first["dividend_effect"] == amount
        assert last["dividend_effect"] == -amount
        assert report["attribution"]["dividend_effect"] == 0
        assert abs(first["unexplained"]) < .01 and abs(last["unexplained"]) < .01
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from cli.commands.paper_trade import dispatch
        from cli.commands.parser import build_parser
        from src.api import paper_trade_routes as routes
        from src.tools.paper_account_tool import PaperAccountTool
        from src.portfolio.accounts import account_overview

        app = FastAPI()
        routes.register_paper_trade_routes(app)
        app.dependency_overrides[routes.require_auth] = lambda: None
        assert TestClient(app).get("/api/paper-accounts/" + aid).json()["comparison"]["curve"] == report["curve"]
        agent = json.loads(PaperAccountTool().execute(action="compare", account_id=aid))
        assert agent["curve"] == report["curve"]
        capsys.readouterr()
        assert dispatch(build_parser().parse_args(["paper", "compare", aid])) == 0
        assert json.loads(capsys.readouterr().out)["curve"] == report["curve"]
        assert account_overview(None)["accounts"][0]["comparison"]["latest_gap"] == last

        # Even if the amount still reconciles to the cent, a payment for a
        # different security must not release this entitlement.
        with ledger.transaction() as db:
            db.execute("UPDATE events SET detail=replace(detail, 'MSFT.US', 'OTHER.US') "
                       "WHERE account_id=? AND code='dividend_paid'", (aid,))
        broken = compare(ledger, aid)
        assert broken["through"] == ex and broken["attribution"]["dividend_effect"] == amount
        assert broken["evidence_break"] == {"date": payment, "check": "close"}
        with ledger.transaction() as db:
            db.execute("UPDATE events SET detail=json_set(detail, '$.receivable', 99) "
                       "WHERE account_id=? AND code='ex_date'", (aid,))
        assert compare(ledger, aid)["evidence_break"] == {"date": ex, "check": "close"}


@pytest.mark.parametrize("day,etf,stamp,total", [
    ("2023-11-16", False, "13", "15.27"),
    ("2023-11-17", False, "10", "12.27"),
    ("2023-11-17", True, "0", "2.27"),
])
def test_shadow_execution_checks_unrounded_fee_components(day, etf, stamp, total):
    from decimal import Decimal
    from src.paper.ledger import encode
    from src.personal.comparison import _execution_cash

    components = {"commission": "1.50", "levy": "0.565", "settlement": "0.2", "stamp_tax": stamp}
    fill = dict(market="hk", session_date=day, side="sell", qty=100, price="100",
                fee_params=encode({"schedule": "engine", "overrides": {}}), is_etf=etf,
                fee=total, fee_breakdown=encode(components))
    assert _execution_cash(Decimal("0"), [fill]) == Decimal("10000") - Decimal(total)
    for wrong in ({"commission": "1.51", "levy": "0.555"}, {"levy": "0.566"}):
        with pytest.raises(ValueError, match="ledger_evidence_break"):
            _execution_cash(Decimal("0"), [dict(fill, fee_breakdown=encode({**components, **wrong}))])


@pytest.mark.parametrize("late_dividend", [False, True])
def test_review_full_withdrawal_and_refunding_matches_portfolio(tmp_path, monkeypatch, capsys, late_dividend):
    import json
    from cli.commands.paper_trade import dispatch
    from cli.commands.parser import build_parser
    from src.tools.paper_account_tool import PaperTradeTool
    from datetime import UTC, datetime
    from decimal import Decimal
    from src.personal.service import PersonalAction, execute
    from src.personal.store import save
    from src.paper.prices import Instrument
    from src.portfolio.attribution import journal_attribution

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    records, frames = world()
    for record in records:
        record["price"] = round(float(record["price"]), 2)
    baseline = reconstruct(records, frames, 100000)
    first = learn(baseline)["quarters"][0]["test_start"]
    dates = list(baseline.ledger)
    index = dates.index(first)
    previous = baseline.ledger[dates[index - 1]]
    assert not previous["positions"] and not baseline.ledger[first]["positions"]
    amount = Decimal(previous["cash"])
    flows = {first: str(-amount), dates[index + 1]: str(amount)}
    if late_dividend:
        from src.personal.study import journal

        path = tmp_path / "credit.csv"
        path.write_text(f"datetime,symbol,side,qty,price,fee,amount\n{first},AAPL,dividend,100,0,1,9\n")
        records.extend(journal(path))
        records.sort(key=lambda row: row["when"])
    study = reconstruct(records, frames, 100000, flows=flows)
    inputs = {"cash": "100000.00", "initial": {}, "flows": flows}
    instruments = {c: Instrument(c, "us", "USD", None, c == "SPY.US") for c in frames}
    saved = save(study, inputs, datetime(2025, 12, 31, 23, tzinfo=UTC), instruments=instruments)
    assert saved["accepted"]
    params = dict(action="review", source_id=saved["source_id"], version=saved["version"])
    review = execute(PersonalAction(**params))
    gap, normal = review["windows"]
    assert review["version"] == saved["version"]
    assert gap["real_return"] is gap["paper_return"] is None
    native = journal_attribution(saved["version"], first, gap["test_end"])
    if late_dividend:
        assert native["curve"][0]["twr"] is None
        assert native["curve"][0]["nav"] == native["curve"][0]["net"] == 8
        assert native["curve"][0]["cash_flow"] == -float(amount)
    assert gap["real_periods"] == native["return_periods"]
    assert gap["paper_periods"][0] == dict(start=first, end=first, funded=False, sessions=1)
    assert gap["paper_periods"][1]["start"] == dates[index + 1]
    assert normal["real_return"] == journal_attribution(
        saved["version"], normal["test_start"], normal["test_end"]
    )["twr"]
    assert "paper_periods" not in normal and "real_periods" not in normal
    assert json.loads(PaperTradeTool().execute(**params)) == review
    capsys.readouterr()
    args = ["paper", "review", "--source-id", saved["source_id"], "--version", saved["version"]]
    assert dispatch(build_parser().parse_args(args)) == 0
    assert json.loads(capsys.readouterr().out) == review


@pytest.mark.parametrize("price, delayed, late_credit", [
    (None, False, False), (0.2, False, False), (0.206, True, False),
    (0.204, True, False), (0.20412345678901234, True, False),
    pytest.param(None, False, True, id="late_cash"),
    pytest.param(None, False, "roundtrip", id="unfunded_roundtrip"),
    pytest.param(0.206, True, True, id="late_shares"),
])
def test_shadow_refund_after_verified_withdrawal(tmp_path, monkeypatch, capsys, price, delayed, late_credit):
    from datetime import datetime, UTC
    from src.personal.store import save, store, get_study
    from src.personal.comparison import track, compare
    from src.paper.ledger import Ledger
    from src.paper.prices import Instrument, Prices, Bar
    from src.paper.fees import decimal
    from src.paper.settle import settle
    from src.portfolio.accounts import account_overview

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    records, frames = world()
    for r in records:
        r["price"] = round(float(r["price"]), 2)
    study = reconstruct(records, frames, 100000)
    for symbol, pos in study.ledger["2025-12-31"]["positions"].items():
        records.append(dict(symbol=symbol, when="2025-12-31T15:30:00", side="sell",
                            qty=pos["qty"], price=50, fee=1))
    study = reconstruct(records, frames, 100000)
    start = datetime(2025, 12, 31, 23, tzinfo=UTC)
    withdrawal, restart = ("2026-01-05", "2026-01-06") if delayed else ("2026-01-02", "2026-01-05")
    now = datetime(2026, 1, 6 if delayed else 5, 23, tzinfo=UTC)
    instruments = {c: Instrument(c, "us", "USD", None, c == "SPY.US") for c in frames}
    inputs = {"cash": "100000.00", "initial": {}, "flows": {}}
    transfers = {}
    if price is not None:
        # The serialized total is 0.30000000000000004, the transfer is exactly 0.30.
        symbol = "AAPL.US"
        frames[symbol].loc[pd.Timestamp("2025-12-31"), ["open", "high", "low", "close"]] = price
        cost = decimal(study.ledger["2025-12-31"]["cash"]) - decimal("0.10")
        records.append(dict(symbol=symbol, when="2025-12-31T15:59:00", side="buy", qty=1, price=str(cost), fee=0))
        study = reconstruct(records, frames, 100000)
        transfers = {withdrawal: {symbol: -1}}
    saved = save(study, inputs, start, instruments=instruments)
    (tmp_path / "paper").mkdir(exist_ok=True)

    class FixturePrices(Prices):
        def read(self, symbols, start, end, as_of, **kwargs):
            return {
                c: {d.date(): Bar(d.date(), *map(decimal, values), "fixture")
                    for d, *values in frames[c].itertuples(name=None) if start <= d.date() <= end}
                for c in symbols
            }

    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        aid = track(ledger, saved["source_id"], saved["version"], "Forward", "one", start,
                    metadata=lambda c, *_: instruments[c])
        with store() as db:
            previous = get_study(db, saved["source_id"])
        flows = {withdrawal: str(-ledger.cash(aid, "USD")), restart: "10000.00"}
        for f in frames.values():
            for day in sorted({"2026-01-02", *flows}):
                f.loc[pd.Timestamp(day)] = f.iloc[-1]
        if late_credit == "roundtrip":
            records.extend(dict(when=withdrawal + time, symbol="AAPL.US", side=side, qty=1, price=10, fee=0)
                           for time, side in [("T10:00:00", "buy"), ("T11:00:00", "sell")])
        elif late_credit:
            from src.personal.study import journal

            path = tmp_path / "credit.csv"
            path.write_text(f"datetime,symbol,side,qty,price,fee,amount\n{withdrawal},AAPL,dividend,100,0,1,9\n")
            records.extend(journal(path))
        refreshed = reconstruct(records, frames, 100000, flows=flows, transfers=transfers)
        updated = save(refreshed, {**inputs, "flows": flows, "transfers": transfers}, now,
                       instruments=instruments, previous=previous)
        result = settle(ledger, FixturePrices(ledger), aid, now)
        assert result.status == "settled", result
        marks = {}
        report = compare(ledger, aid, marks=marks)
        if late_credit == "roundtrip":
            assert not updated["accepted"] and updated["run_id"] is None and updated["model"] is None
            assert all(q["reason"] == f"journal_nonpositive_capital: {withdrawal}" for q in updated["quarters"])
            assert report["reason"] == "nonpositive_base" and not report["curve"]
            return
        if delayed:
            from src.paper.service import _detail

            expected = decimal("0.10") + decimal(price)
            assert marks["2026-01-02"][:2] == (expected,) * 2
            assert report["curve"][0]["session_gap"]["gap"] == 0
            assert report["curve"][0]["session_gap"]["position_change"] == 0
            detail = _detail(ledger, aid)
            assert decimal(detail["nav"][0]["nav_base"]) == expected
            assert detail["report"]["periods"][0]["funded"] is False
            assert detail["report"]["periods"][1]["twr"] == 0
            stored = ledger.connection.execute(
                "SELECT nav_base FROM nav WHERE account_id=? AND date='2026-01-02'", (aid,)
            ).fetchone()[0]
            assert stored == ("0.31" if price > 0.205 else "0.30")
        elif price is not None:
            assert marks["2025-12-31"][:2] == (decimal("0.30"),) * 2
        assert report["reason"] is None
        assert report["through"] == restart
        assert report["difference_pp"] is None
        assert report["real_periods"] == report["paper_periods"]
        from src.portfolio.attribution import journal_attribution

        native = journal_attribution(updated["version"], "2026-01-02")
        assert report["real_periods"] == native["return_periods"]
        assert not report["real_periods"][-2]["funded"]
        assert report["real_periods"][-1]["twr"] == 0
        assert report["attribution"]["gap"] == (-8 if late_credit else 0)
        if late_credit:
            assert report["attribution"]["unexplained"] == 0
            assert report["attribution"]["dividend_effect"] == -9
            assert report["attribution"]["fees_saved"] == 1
            assert report["curve"][-2]["session_gap"]["gap"] == -8
            assert report["curve"][-1]["session_gap"]["change"] == 0
            assert marks[restart][:2] == (decimal(10008), decimal(10000))
            from src.personal.combined import combine

            combined = combine(ledger, [aid], "USD", now, None)
            assert combined["through"] == restart and combined["reason"] is None
            assert combined["real_periods"] == report["real_periods"]
            assert combined["attribution"]["equity_gap"]["gap"] == -8
            assert combined["attribution"]["equity_gap"]["unexplained"] == 0

            if not delayed:
                import json
                from fastapi import FastAPI
                from fastapi.testclient import TestClient
                from cli.commands.paper_trade import dispatch
                from cli.commands.parser import build_parser
                from src.api import paper_trade_routes as routes
                from src.tools.paper_account_tool import PaperAccountTool

                app = FastAPI()
                routes.register_paper_trade_routes(app)
                app.dependency_overrides[routes.require_auth] = lambda: None
                with TestClient(app) as client:
                    api = client.get("/api/paper-accounts/" + aid).json()["comparison"]
                agent = json.loads(PaperAccountTool().execute(action="compare", account_id=aid))
                capsys.readouterr()
                assert dispatch(build_parser().parse_args(["paper", "compare", aid])) == 0
                cli = json.loads(capsys.readouterr().out)
                for view in (api, agent, cli):
                    assert view["real_periods"] == report["real_periods"]
                    assert view["attribution"]["gap"] == -8
                    assert view["curve"][0]["session_gap"]["dividend_effect"] == -9
        overview = next(r for r in account_overview(None)["accounts"] if r["paper_id"] == aid)
        assert overview["comparison"]["real_periods"] == report["real_periods"]
        if delayed:
            point = next(r for r in overview["history"] if r["at"] == "2026-01-02")
            assert point["nav"] == float(expected)


def test_combined_shadow_refund_preserves_continuous_side_and_stops_invalid_close():
    from decimal import Decimal as D
    from src.personal.combined import _aggregate
    from src.paper.ledger import Ledger

    days = ["2026-01-02", "2026-01-05", "2026-01-06"]
    a = dict(zip(days, [(D(60), D(70), D(0)), (D(0), D(10), D(-60)), (D(44), D(50), D(40))]))
    b = dict(zip(days, [(D(40), D(40), D(0)), (D(0), D(0), D(-40)), (D(0), D(0), D(0))]))
    with Ledger.open(":memory:") as ledger:
        def run():
            return _aggregate(ledger.connection, [("USD", a), ("USD", b)], "USD", days, {"USD"})

        report = run()
        assert report["difference_pp"] is None and report["reason"] is None
        assert report["real_periods"][1]["twr"] == 0.1
        assert report["paper_periods"] == [dict(start=days[1], end=days[2], sessions=2,
                                                funded=True, twr=0, max_drawdown=0)]
        assert report["attribution"]["real"]["local_pnl"] == 4
        for close, flow in [(1, -60), (0, -61)]:
            a[days[1]] = (D(close), D(10), D(flow))
            invalid = run()
            assert invalid["reason"] == "nonpositive_base" and not invalid["curve"]


def test_shadow_refund_paper_summary_never_links_across_empty_sessions():
    from src.paper.service import _performance

    rows = [dict(date=str(i), nav_base=str(nav), hindsight=False) for i, nav in enumerate([100, 105, 0, 110])]
    result = _performance(rows, {"2": "-105", "3": "100"})
    assert result["total_return"] is result["max_drawdown"] is None
    assert [p.get("twr") for p in result["periods"]] == [0.05, None, 0.1]
    assert _performance(rows, {"2": "-106"})["gap"]["reason"] == "nonpositive_base"
    assert _performance(rows, {"2": "-105"})["gap"] == {"date": "3", "reason": "nonpositive_base"}


@pytest.mark.parametrize("reverse", [True, False])
def test_shadow_converts_only_remaining_capital_after_withdrawals(reverse):
    from decimal import Decimal as D
    from src.personal.combined import _aggregate
    from src.paper.ledger import Ledger

    days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    # Withdrawing nearly all funds leaves just one cent invested in HKD.
    # Translating the opening balance and withdrawals separately at 7.8
    # cannot exactly cancel a recurring fraction.
    hkd = dict(zip(days, [
        (D("100"), D("100"), D(0)),
        (D(".01"), D(".01"), D("-99.99")),
        (D(0), D(0), D("-.01")),
    ]))
    usd = dict(zip(days, [
        (D(20), D(20), D(0)),
        (D(0), D(0), D(-20)),
        (D(0), D(0), D(0)),
    ]))
    legs = [("HKD", hkd), ("USD", usd)]
    with Ledger.open(":memory:") as ledger:
        ledger.connection.execute("INSERT INTO fx_rates VALUES('HKD','2026-01-03','7.8')")
        result = _aggregate(ledger.connection, legs[::-1] if reverse else legs, "USD", days, {"USD", "HKD"})
        assert result["reason"] is None
        assert result["real_periods"] == result["paper_periods"]
        assert result["real_periods"][0]["twr"] == 0
        assert result["real_periods"][1]["funded"] is False
        assert result["attribution"]["real"]["local_pnl"] == 0
        assert result["attribution"]["real"]["fx_effect"] == 0


def test_split_fill_reconciles_before_fx_conversion():
    from decimal import Decimal as D
    from src.paper.ledger import Ledger
    from src.personal.combined import _aggregate
    from src.personal.comparison import _execution_comparison, _gap_history

    start, end = "2026-01-05", "2026-01-06"
    journal = [dict(when=end, symbol="A", side="buy", qty=q, price=p, fee=0)
               for q, p in [(1, 10), (2, 11)]]
    fills = [dict(session_date=end, symbol="A", side="buy", qty=3, price=10, fee=0)]
    assert _execution_comparison(journal, fills)[3] == 2
    history = _gap_history(start, [{"date": end}], {end: {"value": 102}},
                           {end: {"market_value_base": 102}}, journal, fills, {})
    assert history[end]["unmatched_cash"] == 0
    with Ledger.open(":memory:") as ledger:
        db = ledger.connection
        db.executemany("INSERT INTO fx_rates VALUES('HKD',?,?)", [("2026-01-03", "7"), (start, "7")])
        for residual in (D(0), D("0.00000001")):
            marks = {start: (D(100), D(100), D(0)), end: (D(170), D(172) + residual, D(0))}
            report = _aggregate(db, [("HKD", marks)], "USD", [start, end], {"USD", "HKD"},
                                histories=[history])
            gap = report["attribution"]["equity_gap"]
            assert gap["unexplained"] == float(residual / 7)


@pytest.mark.parametrize("case", ["valid", "intervening", "missing", "wrong_account", "paper", "mismatch"])
def test_shadow_combined_late_dividend_is_scoped_to_journal_and_closing_fx(case):
    from decimal import Decimal as D
    from src.personal.combined import _aggregate
    from src.paper.ledger import Ledger

    first, day, end = days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    us = {first: (D(100), D(100), D(0)), day: (D(0), D(0), D(-100)), end: (D(0), D(0), D(0))}
    hk = {first: (D(800), D(800), D(0)), day: (D(8), D(0), D(-800)), end: (D(8), D(0), D(0))}
    credits = [{}, {day: D(8)}]
    if case == "intervening":
        start = "2026-01-02"
        us[start] = hk[start] = (D(0), D(0), D(0))
        hk[first] = (D(8), D(0), D(0))
        us[day] = (D(0), D(0), D(0))
        hk[day] = (D(8), D(0), D(0))
        credits = [{}, {first: D(8)}]
        days[0] = start
        del us[first]
    elif case == "wrong_account":
        credits = [{day: D(1)}, {}]
    elif case == "missing":
        credits = [{}, {}]
    elif case == "paper":
        hk[day] = (D(8), D(8), D(-800))
    elif case == "mismatch":
        credits[1][day] = D("8.001")
    with Ledger.open(":memory:") as ledger:
        db = ledger.connection
        db.executemany("INSERT INTO fx_rates VALUES('HKD',?,?)",
                       [("2025-12-31", "10"), ("2026-01-04", "8"), ("2026-01-05", "10")])
        report = _aggregate(db, [("USD", us), ("HKD", hk)], "USD", days, {"USD", "HKD"}, journal_credits=credits)
    if case in ("valid", "intervening"):
        assert report["reason"] is None and report["through"] == end
        assert report["real_nav"] == 0.8 and report["paper_nav"] == 0
        assert report["real_periods"][-1]["twr"] == -0.2
        assert report["paper_periods"] == [dict(start=day, end=end, funded=False, sessions=2)]
        assert report["attribution"]["real"]["local_pnl"] == 0.8
        assert report["attribution"]["paper"]["local_pnl"] == 0
    else:
        assert report["reason"] == "nonpositive_base" and not report["curve"]


def test_empty_training_sessions_do_not_imply_a_decision_to_skip_buys(study):
    from decimal import Decimal

    dates = study.dates
    for i in range(100, 300):
        before, day, after = (d.date().isoformat() for d in dates[i-1:i+2])
        if not study.ledger[before]["positions"] and not study.ledger[day]["positions"] and not study.ledger[day]["entries"]:
            break
    else:
        pytest.fail("expected an idle session with cash only")
    amount = Decimal(study.ledger[before]["cash"])
    gap = reconstruct(study.records, study.frames, 100000, flows={day: -amount, after: amount})
    model, _ = fit(gap, len(dates))
    baseline = study.y[study.y.index.get_level_values(0) <= model["train_end"]]
    assert baseline.loc[day].sum() == 0
    assert model["version"] == 3
    assert model["rate"] == baseline.drop(pd.Timestamp(day), level=0).mean()
    legacy, _ = fit(gap, len(dates), version=2)
    assert legacy["version"] == 2 and legacy["rate"] == baseline.mean()
    with pytest.raises(ValueError, match="unsupported_learning_version"):
        fit(gap, len(dates), version=999)
    assert gap.unfunded == {pd.Timestamp(day)}
    assert gap.ledger[day]["nav"] == 0
    assert gap.ledger[after] == {**study.ledger[after], "flow": float(amount)}

    # Prior-close securities can fund a session even with no cash.
    transferred = reconstruct(study.records, study.frames, 100000, flows={day: -amount, after: amount},
                              transfers={day: {"AAPL.US": 1}, after: {"AAPL.US": -1}})
    assert pd.Timestamp(day) not in transferred.unfunded
    assert not transferred.ledger[day]["entries"]


@pytest.mark.parametrize("legacy", [None, "digest", "metadata"])
def test_shadow_legacy_opening_scope_is_not_invented(legacy):
    import json
    import sqlite3
    from contextlib import closing
    from src.personal.combined import _opening_keys

    digest = "d" * 64
    identity = ["source", "strategy", "binding"]
    event = {"version": "strategy"}
    if legacy:
        identity.append(digest if legacy == "digest" else {"portfolio_digest": digest})
        event["portfolio_digest"] = digest
    info = {"source_id": "source", "segments": [event]}
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE requests(account_id TEXT,kind TEXT,request_hash TEXT)")
        db.execute("INSERT INTO requests VALUES('one','create',?)", (json.dumps([None] * 6 + [identity]),))
        expected = {("portfolio_digest", digest)} if legacy else set()
        assert _opening_keys(db, "one", info) == expected
        db.execute("INSERT INTO requests SELECT * FROM requests")
        with pytest.raises(ValueError, match="invalid_source_lineage"):
            _opening_keys(db, "one", info)


@pytest.mark.parametrize("damage", ["daily", "history", "missing", "source"])
def test_reimport_compares_existing_legacy_journal_before_reusing_version(tmp_path, monkeypatch, damage):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    import zlib
    from src.personal.store import save, store

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr("src.personal.store.learn", lambda *a, **kw: {"accepted": True, "model": {}, "quarters": []})
    monkeypatch.setattr("src.personal.store.strategy_for",
                        lambda *_: SimpleNamespace(config_json="{}", source="def signal(): return 0"))
    dates = pd.DatetimeIndex(["2025-07-03", "2025-07-07"])
    study = SimpleNamespace(market="us", dates=dates, records=[], benchmark="SPY.US",
                            ledger={day.date().isoformat(): {"nav": 100, "cash": "100"} for day in dates},
                            frames={"SPY.US": pd.DataFrame({"close": [90, 91]}, index=dates)})
    inputs = dict(cash="100", flows={}, initial={})
    now = datetime(2026, 1, 9, tzinfo=UTC)
    saved = save(study, inputs, now, instruments={})
    with store() as db, db:
        db.execute("DELETE FROM study_checksums")
        original = db.execute("SELECT payload FROM histories").fetchone()[0]
        db.execute("UPDATE histories SET payload=?", (zlib.compress(zlib.decompress(original), level=0),))
    assert save(study, inputs, now + timedelta(days=1), instruments={}) == saved
    with store() as db, db:
        if damage == "history":
            db.execute("UPDATE histories SET payload=?", (zlib.compress(b'{"prices":{}}'),))
        elif damage == "missing":
            db.execute("DELETE FROM histories")
        elif damage == "daily":
            db.execute("UPDATE studies SET daily='{}'")
        else:
            db.execute("UPDATE studies SET source_id='another'")
    artifact = tmp_path / "runs" / saved["run_id"] / "code" / "signal_engine.py"
    assert artifact.is_file()
    artifact.rename(artifact.with_suffix(".bak"))
    with pytest.raises(ValueError, match="journal_evidence_unavailable"):
        save(study, inputs, now, instruments={})
    assert not artifact.exists()
    with store(readonly=True) as db:
        assert not db.execute("SELECT 1 FROM study_checksums").fetchone()
        if damage == "missing":
            assert not db.execute("SELECT 1 FROM histories").fetchone()


def test_one_rule_shadow_replay(study, tmp_path, monkeypatch):
    """Replay an independent forward ledger against an updated accepted journal."""
    import json
    from datetime import datetime, UTC
    from src.personal.store import save, store, get_study
    from src.personal.comparison import track, compare
    from src.paper.ledger import Ledger
    from src.paper.prices import Instrument, Prices, Bar
    from src.paper.fees import decimal
    from src.paper.settle import settle
    from src.portfolio.review import review
    from src.tools.portfolio_tool import PortfolioSummaryTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    start = datetime(2025, 12, 31, 23, tzinfo=UTC)
    finish = datetime(2026, 1, 8, 23, tzinfo=UTC)
    instruments = {c: Instrument(c, "us", "USD", None, c == "SPY.US") for c in study.frames}
    inputs = {"cash": "100000.00", "initial": {}, "flows": {}}
    summary = save(study, inputs, start, instruments=instruments)
    (tmp_path / "paper").mkdir(exist_ok=True)
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        aid = track(ledger, summary["source_id"], summary["version"], "Forward", "one", start,
                    metadata=lambda c, *_: instruments[c])
        pending = dict(account_id=aid, parameter="hold", value=1, through="2025-12-31",
                       version=summary["version"], journal_version=summary["version"])
        wait = review(None, dict(shadow=pending))["shadow"]
        assert wait["reason"] == "awaiting_first_shared_close" and wait["rows"] == []
        with pytest.raises(ValueError, match="refresh_shadow"):
            review(None, dict(shadow=dict(pending, version="unrelated")))
        updated = {s: f.copy() for s, f in study.frames.items()}
        for f in updated.values():
            for day in pd.bdate_range("2026-01-02", "2026-01-08"):
                f.loc[day] = f.iloc[-1]

        class PricesFromFile(Prices):
            def read(self, symbols, start, end, as_of, **kwargs):
                return {c: {d.date(): Bar(d.date(), *map(decimal, values), "fixture")
                        for d, *values in updated[c].itertuples(name=None)
                        if start <= d.date() <= end} for c in symbols}

        records = study.records + [dict(symbol="AAPL.US", when="2026-01-02T12:00:00", side="buy",
                                        qty=1, price=10, fee=1)]
        refreshed = reconstruct(records, updated, 100000)
        with store() as db:
            previous = get_study(db, summary["source_id"])
        save(refreshed, inputs, finish, instruments=instruments, previous=previous)
        assert settle(ledger, PricesFromFile(ledger), aid, finish).status == "settled"
        report = compare(ledger, aid)
        assert report["first_divergence"]["date"] == "2026-01-02"
        assert report["first_divergence"]["stage"] == "selection"
        assert report["through"] == "2026-01-08"
        req = dict(account_id=aid, parameter="hold", value=1, through=report["through"],
                   version=report["version"], journal_version=report["journal_version"])
        case = dict(shadow=req)
        result = review(None, case)["shadow"]
        assert result["status"] == "replayed", result
        assert len(result["rows"]) == 10
        assert result["first_changed"]
        assert all(set(["targets", "positions", "cash", "orders"]) <= row.keys() for row in result["rows"])
        assert compare(ledger, aid) == report
        assert json.loads(PortfolioSummaryTool().execute(review=case))["shadow"]["first_changed"] == result["first_changed"]
        with pytest.raises(ValueError, match="refresh_shadow"):
            review(None, dict(shadow=dict(req, version="other")))
        with pytest.raises(ValueError):
            review(None, dict(shadow=dict(req, stop=.2)))


@pytest.mark.parametrize("side,observed,filled,blocked,price,dividend,residual,stage", [
    ("buy", 2, 1, False, 0, 0, 0, "sizing"),
    ("sell", 2, 1, False, 0, 0, 0, "exit"),
    ("buy", 2, 2, False, 1, 0, 0, "execution"),
    ("buy", 2, 2, False, 0, 1, 0, "funding"),
    ("buy", 2, 0, True, 0, 0, 0, "unknown"),
    ("buy", 2, 2, False, 0, 0, 1, "unknown"),
])
def test_shadow_divergence_evidence(side, observed, filled, blocked, price, dividend, residual, stage):
    from src.personal.divergence import first

    day = "2025-03-04"
    keys = dict(symbol="AAPL.US", side=side)
    orders = {day: [dict(**keys, status="blocked", reason_code="funds")]} if blocked else {}
    gap = dict(price_effect=price, dividend_effect=dividend, fractional_cash=0, unexplained=residual, fees_saved=0)
    report = dict(opening_basis="verified", journal_version="s", curve=[dict(date=day, session_gap=gap)])
    part = first(report, orders, {day: [dict(**keys, qty=observed)]}, {day: [dict(**keys, qty=filled)]},
                 {day: [dict(request_id="p", version_sha256="h")]})
    assert part["stage"] == stage and part["intent"] == "unknown"
    assert part["constraints"] == (["funds"] if blocked else [])
