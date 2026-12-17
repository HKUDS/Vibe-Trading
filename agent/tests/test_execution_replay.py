"""Archived market tape validation and optional real exchange simulator."""

import pytest

from src.paper.tape import ExecutionRequest, compare_execution

T = 1733153400000000000


def _request(**settings):
    data = dict(
        symbol="X",
        kind="equity",
        tick=0.01,
        initial_cash=10000,
        fee_per_unit=0.01,
        observations=[
            dict(at=str(T), decided_at=str(T - 1), target=7, bids=[[99, 10]], asks=[[100, 2], [101, 3]]),
            dict(at=T + 1000, decided_at=T, target=0, bids=[[99, 10]], asks=[[100, 10]]),
        ],
    )
    return ExecutionRequest.model_validate({**data, **settings})


@pytest.mark.parametrize("opening,bid,ask", [
    (114, "113.43", "114.57"),
    (113.99999999999, "113.42", "114.57"),
    (114.00000000001, "113.43", "114.58"),
])
def test_directed_rounding_preserves_exact_and_near_ticks(opening, bid, ask):
    from decimal import Decimal
    from src.paper.tape import _levels

    row = dict(at=T, decided_at=T - 1, target=1, open=opening, prior_volume=200)
    for settings in (dict(slippage_bps=50), dict(impact=1)):
        req = _request(observations=[row], **settings)
        assert _levels(req, req.observations[0], 1) == ([(Decimal(bid), 200)], [(Decimal(ask), 200)])


def test_zero_prior_volume_never_reuses_the_previous_book():
    pytest.importorskip("nautilus_trader")
    rows = [
        dict(at=T+i, decided_at=T+i-1, target=n, open=100, prior_volume=v)
        for i, (n, v) in enumerate([(1, 10), (3, 0), (0, 10)])
    ]
    result = compare_execution(_request(observations=rows, impact=.001))
    assert result["identical"]
    assert [o["filled"] for o in result["batch"]["orders"]] == [1, 0, 1]
    with pytest.raises(ValueError):
        _request(observations=[dict(rows[0], prior_volume=-1)])


@pytest.mark.parametrize("cash,filled", [(100, 0), (100.01, 1)])
def test_equity_cash_check_includes_commission(cash, filled):
    pytest.importorskip("nautilus_trader")
    row = dict(at=T, decided_at=T - 1, target=1, open=100, prior_volume=10)
    result = compare_execution(_request(initial_cash=cash, observations=[row]))
    order = result["batch"]["orders"][0]
    assert result["identical"] and order["submitted"] == order["filled"] == filled
    if not filled:
        assert order["rejected"] == "insufficient_cash"
    assert float(result["batch"]["balance"]) == (0 if filled else cash)


def test_fractional_cent_fees_preserve_depth_and_broker_differences():
    pytest.importorskip("nautilus_trader")
    from decimal import Decimal
    from nautilus_trader.model.currencies import USD
    from nautilus_trader.model.objects import Currency

    req = _request(fee_per_unit=.0049, broker=dict(
        currency="USD", balance="9991.951", position=0,
        fills=[dict(symbol="X", at=str(t), quantity=q, price=p, fee=fee)
               for t, q, p, fee in [(T, 2, "100", ".0098"), (T, 3, "101", ".0147"), (T + 1000, -5, "99", ".0245")]],
        orders=[dict(symbol="X", at=str(T), requested=7, submitted=5, filled=5),
                dict(symbol="X", at=str(T + 1000), requested=-5, submitted=5, filled=5)],
    ))
    assert compare_execution(req)["identical"]
    req.broker.balance = Decimal("9991.95")
    assert compare_execution(req)["broker_check"]["status"] == "mismatch"
    assert Currency.from_str("USD").precision == USD.precision == 2
    with pytest.raises(ValueError, match="8 decimal"):
        _request(fee_per_unit=1e-9)


def test_depth_is_prior_and_tick_aligned():
    r = _request()
    assert r.model_dump()["observations"][0]["at"] == str(T)
    for change in (
        dict(decided_at=T),
        dict(bids=[[100, 1]]),
        dict(asks=[[101, 1], [100, 1]]),
        dict(asks=[[100.123, 1]]),
        dict(open=99),
        dict(target=-1),
        dict(at=0),
    ):
        row = r.observations[0].model_dump()
        with pytest.raises(ValueError):
            _request(observations=[{**row, **change}])
    with pytest.raises(ValueError, match="expiry"):
        _request(kind="future", expiration=T + 1000, underlying="ES", multiplier=50, margin=0.1)
    with pytest.raises(ValueError, match="depth|Depth"):
        _request(slippage_bps=1)


def test_native_exchange_walks_only_the_displayed_ladder():
    pytest.importorskip("nautilus_trader")
    result = compare_execution(_request())
    assert result["identical"]
    batch = result["batch"]
    assert [x["quantity"] for x in batch["fills"]] == [2, 3, -5]
    assert [x["price"] for x in batch["fills"]] == ["100.00", "101.00", "99.00"]
    assert float(batch["balance"]) == 9991.90
    assert batch["position"] == 0
    assert batch["orders"][0]["requested"] == 7


@pytest.mark.parametrize("kind", ["future", "call", "put"])
def test_contract_multiplier_and_prior_volume(kind):
    pytest.importorskip("nautilus_trader")
    settings = dict(margin=0.2) if kind == "future" else dict(strike=100)
    request = _request(
        kind=kind,
        underlying="X",
        multiplier=5,
        expiration=T + 10000,
        participation=0.2,
        observations=[
            dict(at=T, decided_at=T - 1, target=9, open=10, prior_volume=10),
            dict(at=T + 1000, decided_at=T, target=0, open=12, prior_volume=30),
        ],
        **settings,
    )
    result = compare_execution(request)
    assert result["identical"]
    assert [x["quantity"] for x in result["batch"]["fills"]] == [2, -2]
    assert float(result["batch"]["balance"]) == 10019.96


def test_open_capacity_uses_today_units_and_ignores_future_split():
    from datetime import date
    from decimal import Decimal

    from src.paper.binding import _history
    from src.paper.ledger import Ledger
    from src.paper.prices import Bar
    from src.paper.rebalance import _prior_volume

    days = [date(2026, 1, i) for i in (5, 6, 7)]
    series = {d: Bar(d, *(Decimal(100) for _ in range(5)), "test") for d in days[:2]}
    with Ledger.open(":memory:") as ledger:
        db = ledger.connection
        for day, ratio in ((days[2], 10), (date(2026, 1, 8), 2)):
            db.execute(
                "INSERT INTO corporate_events VALUES(?,?,?,?,?,?)",
                ("AAPL.US", str(day), str(ratio), "0", "test", str(day)),
            )
        assert _prior_volume(db, series, "AAPL.US", days[2], days[:2], 2) == 1000
        data = {"AAPL.US": series}
        assert _history(db, data, data, days[2])["AAPL.US"][days[0]].volume == 100
        adjusted = _history(db, data, data, date(2026, 1, 8))["AAPL.US"][days[0]]
        assert adjusted.volume == 1000 and adjusted.close == 10


def test_fee_overrides_are_validated_by_the_paper_schedule():
    from src.factors.strategy_run import AlphaStrategyRequest

    params = dict(
        alpha_ids=["alpha101_012"],
        top_n=1,
        start_date="2024-04-01",
        end_date="2024-07-31",
        codes=["AAPL.US", "NVDA.US"],
    )
    cfg, _ = AlphaStrategyRequest(**params, fees={"commission_per_share": 0.005, "commission_min": 1}).compile()
    assert cfg["commission_per_share"] == 0.005 and cfg["commission_min"] == 1
    for overrides in ({"hk_stamp_tax": 0}, {"commission_min": -1}, {"leverage": 3}):
        with pytest.raises(ValueError, match="fee override"):
            AlphaStrategyRequest(**params, fees=overrides).compile()


@pytest.mark.parametrize(
    "kind,qty,spot,mode,shares,cash,status",
    [
        ("call", 1, 110, "physical", 100, 89699, "exercise"),
        ("put", -1, 90, "physical", 100, 90299, "assignment"),
        ("call", -1, 110, "physical", -100, 110299, "assignment"),
        ("put", 1, 90, "physical", -100, 109699, "exercise"),
        ("put", 1, 90, "cash", 0, 100699, "exercise"),
        ("call", -1, 110, "cash", 0, 99299, "assignment"),
        ("call", 1, 100, "physical", 0, 99699, "expired"),
    ],
)
def test_exchange_expiry_legs(kind, qty, spot, mode, shares, cash, status):
    pytest.importorskip("nautilus_trader")
    req = _request(
        kind=kind,
        underlying="Y",
        multiplier=100,
        expiration=T + 10000,
        initial_cash=100000,
        fee_per_unit=1,
        strike=100,
        settlement=dict(at=T + 9000, spot=spot, delivery=mode),
        observations=[dict(at=T, open=3, prior_volume=100, decided_at=T - 1, target=qty)],
    )
    result = compare_execution(req)
    assert result["identical"]
    journal = result["batch"]
    assert journal["position"] == 0 and float(journal["balance"]) == cash
    settled = journal["settlement"]
    assert (settled["status"], settled["delivered"]) == (status, shares)
    assert float(settled["equity"]) == cash + shares * spot


def test_futures_roll_carries_cash_quantity_and_charges_both_contracts():
    pytest.importorskip("nautilus_trader")
    spec = dict(
        kind="future",
        underlying="ES",
        margin=0.15,
        multiplier=5,
        expiration=T + 10000,
        observations=[
            dict(at=T, open=100, prior_volume=50, target=-2, decided_at=T - 1),
            dict(at=T + 1, open=103, prior_volume=50, target=0, decided_at=T),
        ],
        rolls=[
            dict(
                symbol="Z",
                expiration=T + 20000,
                observations=[
                    dict(at=T + 1, open=110, prior_volume=50),
                    dict(at=T + 2, open=108, prior_volume=50, target=0, decided_at=T + 1),
                ],
            )
        ],
    )
    result = compare_execution(_request(**spec))
    assert result["identical"]
    assert float(result["batch"]["balance"]) == 9989.92
    assert [f["quantity"] for f in result["batch"]["fills"]] == [-2, 2, -2, 2]
    spec["observations"][1]["prior_volume"] = 1
    with pytest.raises(ValueError, match="fully filled exit"):
        compare_execution(_request(**spec))


@pytest.mark.parametrize("ahead,delay,filled", [(5, 0, 0), (5, 2000, 2), (17, 2000, 0)])
def test_queue_competes_with_cancel_arrival(ahead, delay, filled):
    pytest.importorskip("nautilus_trader")
    result = compare_execution(
        _request(
            observations=[dict(at=T, target=4, decided_at=T - 1, bids=[[100, ahead]], asks=[[101, 3]])],
            passive=dict(
                cancel_at=T + 2000,
                latency_ns=delay,
                trades=[
                    dict(at=T + offset, price=100, size=size, aggressor="seller")
                    for offset, size in [(1000, 4), (3000, 3), (5000, 4)]
                ],
            ),
        )
    )
    assert result["identical"]
    order = result["batch"]["orders"][0]
    assert order["filled"] == filled and order["cancelled"] == 4 - filled
    assert order["cancelled_at"] == str(T + 2000 + delay)


def _resting(prints, cuts=(), ahead=85):
    return _request(
        initial_cash=100000,
        observations=[dict(at=T, target=200, decided_at=T - 1, bids=[[100, ahead]], asks=[[101, 500]])],
        passive=dict(
            cancel_at=T + 5000,
            latency_ns=1000,
            ahead_cancellations=[dict(at=T + t, size=q) for t, q in cuts],
            trades=[
                dict(at=T + t, price=p, size=q, aggressor="seller")
                for t, p, q in [*prints, (7000, 100, 200)]
            ],
        ),
    )


@pytest.mark.parametrize("prints,cuts,expected", [
    ([(1000, 100, 100), (2000, 100, 100)], [], [(1000, 15), (2000, 100)]),
    ([(1000, 100, 100), (2000, 100, 100)], [(500, 85)], [(1000, 100), (2000, 100)]),
    ([(1000, 100, 40), (3000, 100, 100)], [(2000, 20)], [(3000, 75)]),
    ([(1000, 100, 40), (5500, 100, 10)], [(5100, 45)], [(5500, 10)]),
    ([(1000, 100, 87), (2000, 99, 1)], [], [(1000, 2), (2000, 1)]),
    ([(1000, 100, 85), (2000, 99, 1)], [(500, 1)], [(1000, 1), (2000, 1)]),
    ([(1000, 100, 20)], [(500, 5)], []),
])
def test_passive_prints_respect_event_time_and_size(prints, cuts, expected):
    pytest.importorskip("nautilus_trader")
    result = compare_execution(_resting(prints, cuts))
    assert result["identical"]
    fills = result["batch"]["fills"]
    assert [(int(f["at"]) - T, int(f["quantity"])) for f in fills] == expected
    order = result["batch"]["orders"][0]
    assert order["ahead"] == 85
    assert order["filled"] + order.get("cancelled", 0) == 200


@pytest.mark.parametrize("cuts", [
    [(0, 1)], [(1000, 1)], [(1200, 46)], [(1500, 2), (1200, 1)],
    [(1200, 2), (1200, 1)], [(6000, 1)], [(8000, 1)],
])
def test_passive_rejects_unordered_or_unavailable_queue_reductions(cuts):
    with pytest.raises(ValueError, match="[Cc]ancellation"):
        _resting([(1000, 100, 40)], cuts)


@pytest.mark.parametrize("sequence,filled", [(1, 0), (4, 10)])
def test_venue_sequence_orders_withdrawals_and_print_at_same_nanosecond(sequence, filled):
    pytest.importorskip("nautilus_trader")
    data = _resting([(1000, 99, 10)]).model_dump()
    data["passive"]["trades"][0]["sequence"] = sequence
    data["passive"]["ahead_cancellations"] = [
        dict(at=T + 1000, size=35, sequence=2),
        dict(at=T + 1000, size=50, sequence=3),
    ]
    result = compare_execution(ExecutionRequest.model_validate(data))
    assert result["identical"]
    assert result["batch"]["orders"][0]["filled"] == filled
    for invalid in (None, 2):
        data["passive"]["trades"][0]["sequence"] = invalid
        with pytest.raises(ValueError, match="sequence"):
            ExecutionRequest.model_validate(data)


def test_incomplete_lifecycle_evidence_is_rejected():
    with pytest.raises(ValueError, match="fixing"):
        _request(
            kind="call",
            underlying="Y",
            strike=100,
            multiplier=100,
            expiration=T + 2000,
            settlement=dict(spot=123, at=T, delivery="cash"),
        )
    with pytest.raises(ValueError, match="cancellation"):
        _request(
            observations=[_request().observations[0]],
            passive=dict(cancel_at=T + 2, latency_ns=10, trades=[dict(at=T + 3, price=99, size=4, aggressor="seller")]),
        )


@pytest.mark.parametrize("kind,target,cash", [("future", 2, 999), ("future", -2, 999), ("call", -1, 1), ("put", -1, 1)])
def test_collateral_is_checked_before_the_first_fill(kind, target, cash):
    """A sale credit cannot qualify its own opening trade."""
    pytest.importorskip("nautilus_trader")
    terms = dict(margin=0.1) if kind == "future" else dict(
        strike=100, settlement=dict(at=T + 9000, spot=110, delivery="physical")
    )
    req = _request(kind=kind, underlying="Y", expiration=T + 10000, initial_cash=cash,
                   multiplier=50, fee_per_unit=1, **terms,
                   observations=[dict(at=T, open=100, prior_volume=10, decided_at=T - 1, target=target)])
    result = compare_execution(req)
    assert result["identical"]
    journal = result["batch"]
    assert not journal["fills"] and journal["position"] == 0 and float(journal["balance"]) == cash
    assert journal["orders"][0]["rejected"] == "insufficient_collateral"


def test_recheck_margin_on_add_and_roll_but_allow_loss_reduction():
    pytest.importorskip("nautilus_trader")
    settings = dict(kind="future", margin=0.1, initial_cash=1001, multiplier=50, fee_per_unit=1,
                    underlying="Y", expiration=T + 10000)
    observations = [
        dict(at=T, open=100, prior_volume=10, decided_at=T - 1, target=1),
        dict(at=T + 1, open=95, prior_volume=10, decided_at=T, target=2),
        dict(at=T + 2, open=92, prior_volume=10, decided_at=T + 1, target=0),
    ]
    result = compare_execution(_request(**settings, observations=observations))
    assert result["identical"]
    journal = result["batch"]
    assert journal["orders"][1]["rejected"] == "insufficient_collateral"
    assert [fill["quantity"] for fill in journal["fills"]] == [1, -1]
    assert float(journal["balance"]) == 599
    rolls = [dict(symbol="Z", expiration=T + 20000, observations=[dict(at=T + 2, open=150, prior_volume=10)])]
    with pytest.raises(ValueError, match="collateral for roll entry"):
        compare_execution(_request(**settings, observations=observations[::2], rolls=rolls))


def test_depth_sweep_cannot_create_its_own_margin():
    """A worse last ask is not a realizable gain on an earlier fill."""
    pytest.importorskip("nautilus_trader")
    req = _request(kind="future", margin=0.1, initial_cash=250, multiplier=10,
                   underlying="Y", expiration=T + 10000, observations=[
                       dict(at=T, decided_at=T - 1, target=2, bids=[[99, 3]], asks=[[100, 1], [120, 1]])
                   ])
    journal = compare_execution(req)["batch"]
    assert not journal["fills"] and journal["orders"][0]["rejected"] == "insufficient_collateral"


def test_margin_call_takes_priority_and_persists_through_partial_fill():
    pytest.importorskip("nautilus_trader")
    request = _request(
        kind="future", underlying="X1", margin=0.2, multiplier=10, expiration=T+1000,
        initial_cash=420, impact=0.001,
        observations=[
            dict(at=T, decided_at=T-1, target=2, open=100, prior_volume=10),
            dict(at=T+1, open=95, prior_volume=1),
            dict(at=T+2, decided_at=T+1, target=3, open=110, prior_volume=1),
        ],
    )
    result = compare_execution(request)
    assert result["identical"]
    assert [x["quantity"] for x in result["batch"]["fills"]] == [2, -1, -1]
    assert all(x["reason"] == "margin_liquidation" for x in result["batch"]["orders"][1:])


def test_short_option_margin_uses_only_current_observations():
    pytest.importorskip("nautilus_trader")
    settings = dict(kind="call", underlying="X1", multiplier=100, strike=100, expiration=T+86400*10**9*90,
                    initial_cash=1800, settlement=dict(at=T+10, spot=115, delivery="cash"), portfolio_margin={}, observations=[
                        dict(at=T, decided_at=T-1, target=-1, open=4, prior_volume=1, spot=100, iv=0.2),
                        dict(at=T+1, open=16, prior_volume=1, spot=115, iv=0.2),
                    ])
    result = compare_execution(_request(**settings))
    assert result["identical"]
    assert [x["quantity"] for x in result["batch"]["fills"]] == [-1, 1]
    assert result["batch"]["orders"][-1]["reason"] == "margin_liquidation"
    del settings["observations"][0]["spot"]
    with pytest.raises(ValueError, match="contemporaneous"):
        _request(**settings)


def test_margin_exit_without_capacity_remains_pending():
    pytest.importorskip("nautilus_trader")
    request = _request(
        kind="future", underlying="X1", margin=0.2, multiplier=10, expiration=T+1000,
        initial_cash=420, participation=0.5,
        observations=[
            dict(at=T, decided_at=T-1, target=2, open=100, prior_volume=4),
            dict(at=T+1, open=95, prior_volume=1),
        ],
    )
    result = compare_execution(request)
    assert result["identical"]
    assert result["batch"]["liquidation_pending"]
    assert result["batch"]["position"] == 2
    assert result["batch"]["orders"][-1]["submitted"] == 0


def test_independent_execution_statement_matches_and_rejects_drift():
    pytest.importorskip("nautilus_trader")
    fills = [
        dict(symbol="X", at=str(t), quantity=q, price=p, fee=fee)
        for t, q, p, fee in [(T, 3, "101", "0.03"), (T, 2, "100.0", "0.02"), (T + 1000, -5, "99", ".05")]
    ]
    ref = dict(currency="USD", fills=fills, balance="9991.900", position=0, orders=[
        dict(symbol="X", at=str(T), requested=7, submitted=5, filled=5),
        dict(symbol="X", at=str(T + 1000), requested=-5, submitted=5, filled=5),
    ])
    req = _request(broker=ref)
    result = compare_execution(req)
    assert result["broker_check"]["status"] == "matched"
    assert result["identical"] and result["simulation_identical"]
    assert result["request_sha256"] != compare_execution(_request())["request_sha256"]
    for changes in (dict(fee=".04"), dict(price="101.01"), dict(quantity=-3), dict(at=str(T + 1)), dict(symbol="Z")):
        changed = dict(ref, fills=[dict(fills[0], **changes), *fills[1:]])
        replay = compare_execution(_request(broker=changed))
        assert replay["simulation_identical"] and not replay["identical"]
        assert replay["differences"] == ["broker.fills"]
        diagnostic = replay["broker_check"]["fill_diagnostics"]
        assert diagnostic["excluding_time"]["broker_only"] == int("at" not in changes)
        assert diagnostic["excluding_time_venue_and_price"]["simulation_only"] == int(
            "at" not in changes and "price" not in changes
        )
        assert replay["batch"] == result["batch"]
    duplicate = compare_execution(_request(broker=dict(ref, fills=fills + fills[:1])))
    assert duplicate["broker_check"]["differences"]["fills"]["broker_only"] == 1
    assert duplicate["broker_check"]["fill_diagnostics"]["excluding_time"] == dict(
        broker_only=1, simulation_only=0,
    )
    partial = compare_execution(_request(broker=dict(currency="USD", fills=[
        {k: v for k, v in row.items() if k != "fee"} for row in fills
    ])))
    assert partial["broker_check"]["status"] == "partial"
    assert partial["simulation_identical"] and not partial["identical"]
    assert "fills.fee" in partial["broker_check"]["unchecked"]
    absent = compare_execution(_request(broker=dict(currency="USD", fills=[])))
    assert absent["broker_check"]["differences"]["fills"]["simulation_only"] == 3


def test_simultaneous_price_fee_and_time_drift_keeps_exact_verdict():
    from decimal import Decimal
    from src.paper.reconciliation import reconcile

    actual = dict(symbol="X", at=str(T), quantity=-26, price="104.52", fee=".418608")
    broker = dict(actual, at=str(T + 1), price="104.45", fee=".418568")
    journal = dict(fills=[actual], orders=[], position=0, balance="1")

    def check(**change):
        request = _request(broker=dict(currency="USD", fills=[dict(broker, **change)]))
        result = reconcile(request, journal)
        assert result["status"] == "mismatch"
        return result["fill_diagnostics"]

    drift = check()
    assert drift["excluding_time_venue_and_fee"]["broker_only"] == 1
    assert drift["excluding_time_venue_and_price"]["broker_only"] == 1
    assert drift["excluding_time_venue_price_and_fee"]["broker_only"] == 0
    group, = drift["simulation_minus_broker"]["groups"]
    assert group["side"] == "sell"
    assert Decimal(group["gross_cash"]) == Decimal("1.82")
    assert Decimal(group["fee"]) == Decimal(".000040")
    assert Decimal(group["net_cash"]) == Decimal("1.819960")
    assert check(fee=None)["simulation_minus_broker"]["groups"][0]["net_cash"] is None
    for change in (dict(quantity=26), dict(symbol="Y"), dict(currency="HKD")):
        assert "simulation_minus_broker" not in check(**change)


def test_broker_scope_is_strict():
    for reference in (dict(currency="USD"), dict(currency="EUR", fills=[]), dict(currency="USD", fills=[], account="U")):
        with pytest.raises(ValueError):
            _request(broker=reference)


def test_rolled_future_retains_pending_liquidation():
    pytest.importorskip("nautilus_trader")
    req = _request(
        kind="future", underlying="ES", margin=0.1, multiplier=50, initial_cash=1500,
        expiration=T + 10000,
        observations=[dict(at=T, open=100, prior_volume=10, target=2, decided_at=T - 1),
                      dict(at=T + 1, open=100, prior_volume=10, target=0, decided_at=T)],
        rolls=[dict(symbol="Z", expiration=T + 20000, observations=[
            dict(at=T + 1, open=100, prior_volume=10), dict(at=T + 2, open=90, prior_volume=1),
        ])],
        broker=dict(currency="USD", position=1, liquidation_pending=False, orders=[
            dict(symbol="X", at=str(T), requested=2, submitted=2, filled=2),
            dict(symbol="X", at=str(T + 1), requested=-2, submitted=2, filled=2),
            dict(symbol="Z", at=str(T + 1), requested=2, submitted=2, filled=2),
            dict(symbol="Z", at=str(T + 2), requested=-2, submitted=1, filled=1, reason="margin_liquidation"),
        ]),
    )
    result = compare_execution(req)
    assert result["batch"]["liquidation_pending"] and result["simulation_identical"]
    assert result["differences"] == ["broker.liquidation_pending"]


def test_expiry_evidence_cannot_hide_delivery_difference():
    pytest.importorskip("nautilus_trader")
    req = _request(
        kind="call", underlying="Y", strike=100, multiplier=100, expiration=T + 10000, initial_cash=100000,
        settlement=dict(at=T + 9000, spot=110, delivery="physical"),
        observations=[dict(at=T, open=3, prior_volume=100, decided_at=T - 1, target=-1)],
        broker=dict(currency="USD", settlement=dict(
            symbol="X", day="2024-12-02", status="assignment", contracts=-1, delivered=100, delivery="physical",
        )),
    )
    check = compare_execution(req)["broker_check"]
    assert check["differences"] == {"settlement.delivered": {"broker": 100, "simulation": -100}}
    assert "settlement.legs" in check["unchecked"]


def test_statement_reaches_agent_and_archived_api(tmp_path, monkeypatch):
    pytest.importorskip("nautilus_trader")
    import json

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.research_lab_routes import register_research_lab_routes
    from src.tools.research_lab_tool import ResearchLabTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    req = _request(broker=dict(currency="USD", fills=[], balance="9991.91"))
    job = json.loads(ResearchLabTool().execute(action="execution", request=req.model_dump()))
    assert job["status"] == "completed", job
    app = FastAPI()
    register_research_lab_routes(app, lambda: None, lambda: None)
    with TestClient(app) as client:
        report = client.get(f"/api/research-lab/jobs/{job['id']}/report",
                            params={"report_sha256": job["report_sha256"]}).json()
    assert report["broker_check"] == job["result"]["broker_check"]
    assert report["broker_check"]["differences"]["balance"]["broker"] == "9991.91"
    assert not report["identical"] and report["simulation_identical"]


@pytest.mark.parametrize(("status", "code"), [("partial", 2), ("mismatch", 1), ("matched", 0)])
def test_cli_does_not_certify_partial_broker_evidence(status, code, monkeypatch):
    import argparse
    from src.research_lab import cli, service

    report = dict(kind="execution", identical=status == "matched", simulation_identical=True,
                  broker_check={"status": status})
    monkeypatch.setattr(service, "review_job", lambda *args: dict(result=report))
    assert cli.dispatch(argparse.Namespace(lab_command="show", job_id="case")) == code
    report.update(simulation_identical=False, identical=False)
    assert cli.dispatch(argparse.Namespace(lab_command="show", job_id="case")) == 1


def test_broker_order_links_preserve_split_fills_and_do_not_price_execution():
    pytest.importorskip("nautilus_trader")
    broker = dict(
        currency="USD", balance="9991.90", position=0,
        orders=[
            dict(order_id="a", symbol="X", at=str(T), requested=7, submitted=5, filled=5),
            dict(order_id="b", symbol="X", at=str(T + 1000), requested=-5, submitted=5, filled=5),
        ],
        fills=[
            dict(order_id="b", execution_id="3", symbol="X", at=str(T + 1000), quantity=-5, price=99, fee=".05"),
            dict(order_id="a", execution_id="2", symbol="X", at=str(T), quantity=3, price=101, fee=".03"),
            dict(order_id="a", execution_id="1", symbol="X", at=str(T), quantity=2, price=100, fee=".02"),
        ],
    )
    result = compare_execution(_request(broker=broker))
    assert result["identical"] and "orders.fill_links" in result["broker_check"]["checked"]
    assert "fills.execution_id_unique" in result["broker_check"]["checked"]
    broker["fills"][0]["price"] = "99.001"
    changed = compare_execution(_request(broker=broker))
    assert changed["differences"] == ["broker.fills"]
    assert changed["batch"] == result["batch"]


@pytest.mark.parametrize("basket", [True, False])
def test_broker_evidence_rejects_ambiguous_links_and_inconsistent_totals(basket):
    from src.paper.reconciliation import BasketReference, BrokerReference

    model = BasketReference if basket else BrokerReference
    order = dict(symbol="X", at=str(T), requested=5, submitted=5, filled=5, order_id="a")
    fill = dict(symbol="X", at=str(T), quantity=2, price=100, fee=".02", order_id="a", execution_id="1")
    other = dict(fill, quantity=3, execution_id="2")
    for changes in (
        dict(execution_id="1"), dict(execution_id=None), dict(order_id=None), dict(order_id="b"),
        dict(quantity=-3), dict(quantity=2), dict(symbol="Y"), dict(at=str(T - 1)), dict(price=0),
    ):
        with pytest.raises(ValueError):
            model(currency="USD", orders=[order], fills=[fill, dict(other, **changes)])
    with pytest.raises(ValueError, match="Duplicate broker order_id"):
        model(currency="USD", orders=[order, order])
    cancelled = dict(order, submitted=5, filled=2, cancelled_at=str(T + 10), cancelled=3)
    model(currency="USD", orders=[cancelled], fills=[dict(fill, at=str(T + 9))])
    with pytest.raises(ValueError, match="conflicts"):
        model(currency="USD", orders=[cancelled], fills=[dict(fill, at=str(T + 11))])


def _period(**values):
    return dict(effective="2024-01-01", commission_per_share=".05", commission_min=".35",
                tiers=[dict(after=5, per_share=".02")], sec_fee_rate=".00002",
                sec_rounding="ceil_cent") | values


@pytest.mark.parametrize("cash,filled", [(503.35, 0), (505.34, 0), (505.35, 5)])
def test_dated_minimum_reserved_and_charged_once_across_levels(cash, filled):
    pytest.importorskip("nautilus_trader")
    result = compare_execution(_request(fee_per_unit=0, initial_cash=cash, fee_periods=[_period()]))
    assert result["identical"]
    batch = result["batch"]
    assert batch["orders"][0]["filled"] == filled
    if not filled:
        assert not batch["fills"] and float(batch["balance"]) == cash
        return
    assert [f["fee"] for f in batch["fills"]] == ["0.35", "0", "0.36"]
    sell = batch["orders"][1]
    assert sell["month_to_date_before"] == 5
    assert sell["commission_per_share"] == "0.02"
    assert sell["fee_components"]["sec_fee"] == "0.01"
    assert float(batch["balance"]) == 496.64


def test_dated_rates_reset_volume_at_new_york_month_boundary():
    pytest.importorskip("nautilus_trader")
    from datetime import datetime
    rows = []
    for iso, target in [("2025-01-01T01:00:00+00:00", 2), ("2025-01-02T15:00:00+00:00", 0)]:
        ns = int(datetime.fromisoformat(iso).timestamp()) * 10**9
        rows.append(dict(at=ns, decided_at=ns-1, target=target, open=100, prior_volume=100))
    periods = [_period(), _period(effective="2025-01-01", commission_per_share=".20")]
    result = compare_execution(_request(observations=rows, fee_per_unit=0, fee_periods=periods,
                                        month_to_date_shares=5))
    assert result["identical"]
    first, second = result["batch"]["orders"]
    assert first["commission_per_share"] == "0.02"
    assert second["month_to_date_before"] == 0
    assert float(second["fee"]) == 0.41


@pytest.mark.parametrize("bad", [
    dict(fee_periods=[_period()]),
    dict(month_to_date_shares=1),
    dict(fee_per_unit=0, fee_periods=[_period(), _period()]),
    dict(fee_per_unit=0, fee_periods=[_period(effective="2025-01-01")]),
    dict(kind="future", fee_per_unit=0, fee_periods=[_period()]),
])
def test_no_ambiguous_or_uncovered_fee_schedules(bad):
    with pytest.raises(ValueError):
        _request(**bad)


def test_unused_depth_does_not_inflate_reserved_limit():
    pytest.importorskip("nautilus_trader")
    row = dict(at=T, decided_at=T-1, target=2, bids=[[99, 10]], asks=[[100, 2], [115, 20]])
    result = compare_execution(_request(initial_cash=200.02, observations=[row]))
    assert result["identical"]
    assert result["batch"]["position"] == 2
    assert float(result["batch"]["balance"]) == 0


@pytest.mark.parametrize("venue_rate,amount", [(".003", "0.36625725"), ("-.0016", "0.34325725")])
def test_observed_route_pass_through_and_clearing_fees(venue_rate, amount):
    pytest.importorskip("nautilus_trader")
    from decimal import Decimal
    row = dict(at=T, decided_at=T - 1, target=5, bids=[[99, 10]], asks=[[100, 5]])
    period = _period(commission_per_share=".0035", clearing_per_share=".0002",
                     pass_through_rate=".000735", fee_decimals=8, venue_per_share={"X": venue_rate})
    settings = dict(fee_per_unit=0, observations=[row], fee_periods=[period])
    result = compare_execution(_request(**settings, route=dict(venue="X", latency_ns=0)))
    assert result["identical"]
    batch = result["batch"]
    assert Decimal(batch["fills"][0]["fee"]) == Decimal(amount)
    assert Decimal(batch["balance"]) == 9500 - Decimal(amount)
    with pytest.raises(ValueError, match="routed venue"):
        compare_execution(_request(**settings))


@pytest.mark.parametrize("price,expected", [("104.45", ".418568"), ("104.52", ".418608")])
def test_regulatory_fee_changes_with_execution_price(price, expected):
    # IBKR public example github.com/erdewit/ib_insync/issues/309.
    from decimal import Decimal
    from src.paper.execution_fees import OrderFees, _TapeTerms

    terms = _TapeTerms(effective="2020-02-18", commission_per_share=".0035", commission_min=".35",
                       clearing_per_share=".0002", pass_through_rate=".000735", fee_decimals=6,
                       sec_fee_rate=".0000221", taf_per_share=".000119", taf_cap="5.95")
    at = 1603734125000000000
    charges = OrderFees([terms], 0, at)
    estimated = charges.prepare(at, "sell", 26, Decimal(price) * 26, "IBKRATS")
    fee = charges.fill(10, Decimal(price)) + charges.fill(16, Decimal(price))
    assert estimated == fee == Decimal(expected)


@pytest.mark.parametrize("field", ["components", "fee_components"])
def test_fee_breakdown_is_compared_even_with_equal_totals(field):
    from types import SimpleNamespace
    from src.paper.reconciliation import BrokerReference, reconcile

    fill = dict(symbol="X", at=str(T), quantity=1, price="10", fee=".03")
    order = dict(symbol="X", at=str(T), requested=1, submitted=1, filled=1)
    row = fill if field == "components" else order
    row[field] = {"commission": ".01", "exchange": ".02"}
    broker = BrokerReference(currency="USD", orders=[order], fills=[fill], position=1, balance=10)
    req = SimpleNamespace(broker=broker, kind="equity", settlement=None)
    journal = dict(fills=[fill], orders=[order], position=1, balance="10")
    row[field] = {"exchange": ".020", "commission": ".010"}
    assert reconcile(req, journal)["status"] == "matched"
    row[field] = {"exchange": ".01", "commission": ".02"}
    check = reconcile(req, journal)
    key = "fills" if field == "components" else "orders"
    assert check["status"] == "mismatch"
    assert check["differences"][key]["broker"][field]["commission"] == "0.01"
    if key == "fills":
        assert check["fill_diagnostics"]["excluding_time_venue_and_fee"]["broker_only"] == 0


def test_broker_reference_rejects_contradictory_status_and_partial_fee_details():
    from src.paper.reconciliation import BrokerReference

    order = dict(symbol="X", at=str(T), requested=1, submitted=1, filled=1)
    with pytest.raises(ValueError, match="Inconsistent broker"):
        BrokerReference(currency="USD", orders=[dict(order, rejected="rejected")])
    fill = dict(symbol="X", at=str(T), quantity=1, price="10", fee=".03")
    with pytest.raises(ValueError, match="every executed row"):
        BrokerReference(currency="USD", fills=[fill, dict(fill, components={"exchange": ".03"})])


def test_equal_fill_multisets_cannot_mask_swapped_parents():
    pytest.importorskip("nautilus_trader")
    rows = [
        dict(at=T + i, decided_at=T - 1, target=i + 1, bids=[[98, 1]], asks=[[100 + i, 1]],
             route=dict(venue=venue, latency_ns=1))
        for i, venue in enumerate(("XNAS", "XNYS"))
    ]
    orders = [dict(order_id=str(i), symbol="X", at=str(T + i), requested=1, submitted=1, filled=1,
                   sent_at=str(T - 1), arrived_at=str(T), venue=r["route"]["venue"])
              for i, r in enumerate(rows)]
    fills = [dict(order_id=str(i), execution_id=str(i), symbol="X", at=str(T + i),
                  quantity=1, price=100 + i, fee=".01", venue=r["route"]["venue"])
             for i, r in enumerate(rows)]
    broker = dict(currency="USD", orders=orders, fills=fills, position=2, balance="9798.98")
    # Both orders arrived before either execution. Their snapshots differ.
    result = compare_execution(_request(observations=rows, broker=broker))
    assert result["identical"]
    fills[0]["order_id"], fills[1]["order_id"] = "1", "0"
    swapped = compare_execution(_request(observations=rows, broker=broker))
    assert swapped["batch"] == result["batch"]
    assert swapped["differences"] == ["broker.orders.fill_links"]
    assert swapped["broker_check"]["differences"]["orders.fill_links"] == dict(broker_only=2, simulation_only=2)


def test_reject_mixed_currency_partial_executions_on_one_order():
    from src.paper.reconciliation import BasketReference

    order = dict(order_id="a", symbol="X", at=str(T), requested=2, submitted=2, filled=2)
    fill = dict(order_id="a", symbol="X", at=str(T), quantity=1, price=100)
    with pytest.raises(ValueError, match="currency changed"):
        BasketReference(currency="USD", orders=[order], fills=[dict(fill, currency=c) for c in ("USD", "HKD")])


def test_reconcile_two_levels_with_minimum_and_venue_rebate():
    pytest.importorskip("nautilus_trader")
    settings = dict(
        fee_per_unit=0, route=dict(venue="XNAS", latency_ns=1),
        observations=[dict(at=T, decided_at=T-1, target=5, bids=[[99, 10]], asks=[[100, 2], [101, 3]])],
        fee_periods=[_period(clearing_per_share=".0002", venue_per_share={"XNAS": "-.0016"}, fee_decimals=6)],
    )
    order = dict(order_id="A", symbol="X", at=str(T), requested=5, submitted=5, filled=5,
                 sent_at=str(T-1), arrived_at=str(T), venue="XNAS",
                 fee_components=dict(commission=".35", sec_fee=0, taf=0, clearing=".001", venue="-.008"))
    common = dict(order_id="A", symbol="X", at=str(T), venue="XNAS")
    fills = [
        dict(common, quantity=2, price=100, fee=".3472", execution_id="1",
             components=dict(commission=".35", sec_fee=0, taf=0, clearing=".0004", venue="-.0032")),
        dict(common, quantity=3, price=101, fee="-.0042", execution_id="2",
             components=dict(commission="0", sec_fee=0, taf=0, clearing=".0006", venue="-.0048")),
    ]
    broker = dict(currency="USD", fills=fills, orders=[order], position=5, balance="9496.657")
    assert compare_execution(_request(**settings, broker=broker))["identical"]
    # Keep both total fees and the aggregate breakdown intact.
    fills[0]["components"].update(clearing=".0005", venue="-.0033")
    fills[1]["components"].update(clearing=".0005", venue="-.0047")
    result = compare_execution(_request(**settings, broker=broker))
    assert result["differences"] == ["broker.fills"]
    assert result["broker_check"]["differences"]["fills"]["broker_only"] == 2


@pytest.mark.parametrize("basis", ["receipt", "status"])
def test_late_report_does_not_set_execution_time(basis):
    from src.paper.reconciliation import reconcile

    order = dict(symbol="X", at=str(T), requested=4, submitted=4, filled=2, cancelled_at=str(T+2), cancelled=2)
    fill = dict(symbol="X", at=str(T+1), quantity=2, price="100", fee=".01")
    reference = dict(currency="USD", orders=[dict(order, order_id="1")], position=2, balance="12",
                     fills=[dict(fill, order_id="1", at=str(T+4), time_basis=basis)])
    request = _request(broker=reference, observations=[
        dict(at=T, decided_at=T-1, target=4, bids=[[100, 1]], asks=[[101, 100]])
    ], passive=dict(cancel_at=T+2, latency_ns=0, trades=[
        dict(at=T+1, price=100, size=3, aggressor="seller"),
        dict(at=T+3, price=100, size=2, aggressor="seller"),
    ]))
    # A confirmed fill can be reported after a cancellation acknowledgement.
    journal = dict(fills=[fill], orders=[order], position=2, balance="12")
    check = reconcile(request, journal)
    assert check["status"] == "partial"
    assert check["unchecked"] == ["fills.execution_time"]
    assert check["fill_time_basis"] == basis
    check = reconcile(request, dict(journal, fills=[dict(fill, at=str(T+5))]))
    assert check["status"] == "mismatch"
    assert check["differences"]["fills.after_report"] == {"count": 1}
    for offset, reason in [(-1, "before_arrival"), (3, "after_cancel")]:
        check = reconcile(request, dict(journal, fills=[dict(fill, at=str(T+offset))]))
        assert check["status"] == "mismatch"
        assert check["differences"] == {"fills." + reason: {"count": 1}}
    for offset in (0, 2):
        assert reconcile(request, dict(journal, fills=[dict(fill, at=str(T+offset))]))["status"] == "partial"
    check = reconcile(request, dict(journal, fills=[dict(fill, at=str(T-1), price="101")]))
    assert check["status"] == "mismatch"
    assert check["fill_diagnostics"]["timing"]["simulation_before_submission"]
    with pytest.raises(ValueError, match="conflicts"):
        _request(broker=dict(reference, fills=[dict(reference["fills"][0], time_basis="execution")]))


def test_equal_timestamp_prints_use_exchange_order_across_stream_chunks():
    pytest.importorskip("nautilus_trader")
    data = _resting([(1000, 100, 100), (2000, 100, 100)]).model_dump()
    first, second, _ = data["passive"]["trades"]
    first.update(sequence=1)
    second.update(at=first["at"], sequence=2)
    result = compare_execution(ExecutionRequest.model_validate(data))
    assert result["identical"]
    assert [int(row["quantity"]) for row in result["batch"]["fills"]] == [15, 100]
    for invalid in (None, 1, 0):
        second["sequence"] = invalid
        with pytest.raises(ValueError, match="sequence"):
            ExecutionRequest.model_validate(data)


@pytest.mark.parametrize("with_cut", [False, True])
@pytest.mark.parametrize("sequence,expected", [(0, []), (3, [15]), (5, [15, 100])])
def test_cancel_arrival_splits_same_nanosecond_prints(sequence, expected, with_cut):
    pytest.importorskip("nautilus_trader")
    data = _resting([(1000, 100, 100), (2000, 100, 100)], ahead=90 if with_cut else 85).model_dump()
    passive = data["passive"]
    arrival = int(passive["cancel_at"]) + passive["latency_ns"]
    passive["cancel_sequence"] = sequence
    for trade, seq in zip(passive["trades"], (2, 4)):
        trade.update(at=arrival, sequence=seq)
    if with_cut:
        passive["ahead_cancellations"] = [dict(at=arrival if sequence else arrival - 1, size=5, sequence=1)]
    result = compare_execution(ExecutionRequest.model_validate(data))
    assert result["identical"]
    assert [int(f["quantity"]) for f in result["batch"]["fills"]] == expected
    assert result["batch"]["orders"][0]["cancelled_at"] == str(arrival)
    for bad in (None, 2, 4):
        passive["cancel_sequence"] = bad
        with pytest.raises(ValueError, match="cancellation"):
            ExecutionRequest.model_validate(data)


def test_split_receipts_compare_signed_cash_without_relaxing_exact_matching():
    from decimal import Decimal
    from src.paper.reconciliation import reconcile

    order = dict(symbol="X", order_id="A", at=str(T), requested=-5, submitted=5, filled=5)
    sale = dict(symbol="X", at=str(T-1), quantity=-5, price="10", fee="0.1")
    fills = [dict(sale, at=str(T+i), quantity=-i, price="9.9", order_id="A", time_basis="status") for i in (2, 3)]
    request = _request(broker=dict(currency="USD", orders=[order], fills=fills))
    journal = dict(orders=[], position=0, balance="1", fills=[sale])
    check = reconcile(request, journal)
    assert check["status"] == "mismatch"
    detail = check["fill_diagnostics"]
    assert detail["different_fill_sizes"] and detail["fills_before_submission"] == 1
    group, = detail["simulation_minus_broker"]["groups"]
    assert Decimal(group["gross_cash"]) == Decimal("0.50")
    assert Decimal(group["net_cash"]) == Decimal("0.60")
    for wrong in ([dict(sale, quantity=-6), dict(sale, quantity=1)], [dict(sale, quantity=-4)]):
        bad = reconcile(request, dict(journal, fills=wrong))
        assert "simulation_minus_broker" not in bad["fill_diagnostics"]
