"""Security regressions for live mandate proposal commit boundaries."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import src.live.paths as paths
from src.live.mandate.commit import CommitError, _profile_to_hard_caps, commit_mandate, save_proposal
from src.live.enforcement import OrderIntent, check_mandate
from src.live.mandate.model import InstrumentType
from src.live.mandate.store import load_mandate
from tests.module_os_helpers import patch_module_os

pytestmark = pytest.mark.unit


def _proposal(proposal_id: str) -> dict[str, object]:
    """Return a minimal valid proposal payload for commit_mandate."""
    return {
        "proposal_id": proposal_id,
        "account": {"broker": "robinhood"},
        "ceilings": {
            "max_order_notional_usd": 100.0,
            "max_total_exposure_usd": 500.0,
            "max_trades_per_day": 2,
            "leverage": "none",
        },
        "profiles": [
            {
                "ordinal": 1,
                "account_funding_usd": 500.0,
                "max_order_usd": 100.0,
                "max_total_exposure_usd": 500.0,
                "daily_trade_cap": 2,
                "leverage": "none",
                "instruments": ["equity"],
                "universe": ["AAPL"],
                "asset_classes": ["us_equity"],
                "exclude_symbols": ["GME"],
            }
        ],
    }


@pytest.fixture
def live_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point live-channel state at a temp runtime root."""
    monkeypatch.setattr(paths, "get_runtime_root", lambda: tmp_path)
    return tmp_path


def test_commit_mandate_accepts_saved_bare_proposal_id(live_runtime: Path) -> None:
    """The normal propose -> commit flow still works for opaque proposal ids."""
    proposal_id = "mp_" + "a" * 32
    save_proposal(_proposal(proposal_id))

    result = commit_mandate(
        proposal_id=proposal_id,
        ordinal=1,
        adjustments=None,
        consent_ack=True,
        broker="robinhood",
        account_ref="acct-ok",
    )

    assert result["broker"] == "robinhood"
    mandate_path = live_runtime / "live" / "robinhood" / "mandate.json"
    assert mandate_path.is_file()
    mandate = json.loads(mandate_path.read_text(encoding="utf-8"))
    assert mandate["consent"]["account_ref"] == "acct-ok"


def test_save_proposal_rejects_path_shaped_proposal_id(live_runtime: Path) -> None:
    """Only generated mp_<hex> ids may be persisted as proposal records."""
    with pytest.raises(ValueError, match="proposal_id"):
        save_proposal(_proposal("../outside"))

    assert not (live_runtime / "outside.json").exists()


def test_commit_mandate_rejects_proposal_id_traversal_to_external_json(live_runtime: Path) -> None:
    """A commit must not resolve proposal_id outside the broker proposals dir.

    Before the fix, _load_proposal() joined ``proposal_id`` directly into
    ``<live>/<broker>/proposals/{proposal_id}.json``. A path-shaped id could
    escape that directory and load an attacker-controlled JSON file, then write
    a live mandate from it.
    """
    from src.live.paths import broker_dir

    proposals_dir = broker_dir("robinhood") / "proposals"
    proposals_dir.mkdir(parents=True)

    external = live_runtime / "uploads" / "crafted_proposal.json"
    external.parent.mkdir(parents=True)
    marker = "VIBE_TRAVERSAL_PROPOSAL_SHOULD_NOT_COMMIT"
    payload = _proposal("mp_" + "b" * 32)
    payload["profiles"][0]["exclude_symbols"] = [marker]  # type: ignore[index]
    external.write_text(json.dumps(payload), encoding="utf-8")

    # commit_mandate appends ".json", so omit the suffix from the relative path.
    traversal_id = os.path.relpath(external.with_suffix(""), proposals_dir)
    assert ".." in Path(traversal_id).parts

    with pytest.raises(CommitError, match="not live"):
        commit_mandate(
            proposal_id=traversal_id,
            ordinal=1,
            adjustments=None,
            consent_ack=True,
            broker="robinhood",
            account_ref="acct-traversal",
        )

    mandate_path = broker_dir("robinhood") / "mandate.json"
    assert not mandate_path.exists()


@pytest.mark.parametrize("exposure", [0.0, 50.0])
def test_commit_mandate_persists_an_explicit_exposure_narrowing(live_runtime: Path, exposure: float) -> None:
    """A legal narrowing to zero exposure must not be widened back on persist.

    _resolve_profile allows an adjustment to narrow max_total_exposure_usd down
    to 0 (any value <= the rendered limit is a legal narrowing). Before the
    fix, _profile_to_hard_caps used the ``x or default`` idiom, which treated
    that explicit 0 the same as "field missing" and silently substituted the
    rendered max_order_usd instead, so the persisted mandate authorized more
    exposure than the user consented to.
    """
    proposal_id = "mp_" + "c" * 32
    save_proposal(_proposal(proposal_id))

    result = commit_mandate(
        proposal_id=proposal_id,
        ordinal=1,
        adjustments={"max_total_exposure_usd": exposure},
        consent_ack=True,
        broker="robinhood",
        account_ref="acct-zero",
    )

    assert result["resolved_profile"]["max_total_exposure_usd"] == exposure
    mandate_path = live_runtime / "live" / "robinhood" / "mandate.json"
    mandate = json.loads(mandate_path.read_text(encoding="utf-8"))
    assert mandate["hard_caps"]["max_total_exposure_usd"] == exposure

    # Read the persisted contract through the same loader the order gates use.
    committed = load_mandate("robinhood")
    assert committed is not None
    breach = check_mandate(
        committed,
        OrderIntent("AAPL", "buy", 25.0, None, InstrumentType.EQUITY),
        [], {"equity": 500.0},
        broker="robinhood", remote_tool="place_equity_order", daily_count=0,
    )
    if exposure == 0:
        assert breach is not None
        assert breach.limit == "max_total_exposure_usd"
        assert breach.limit_value == 0.0
    else:
        assert breach is None


@pytest.mark.parametrize(
    "profile,expected",
    [
        ({}, (0.0, 0.0, 0.0)),
        ({"max_order_usd": 100}, (100.0, 100.0, 100.0)),
        ({"max_order_usd": 100, "max_total_exposure_usd": 0}, (0.0, 100.0, 0.0)),
        ({"max_order_usd": 100, "account_funding_usd": 0}, (0.0, 100.0, 0.0)),
        ({"max_order_usd": 0, "account_funding_usd": 500}, (500.0, 0.0, 500.0)),
        ({"max_order_usd": 100, "account_funding_usd": 500, "max_total_exposure_usd": 0}, (500.0, 100.0, 0.0)),
        ({"max_order_usd": 100, "account_funding_usd": 0, "max_total_exposure_usd": 50}, (0.0, 100.0, 50.0)),
        ({"max_order_usd": None, "account_funding_usd": None, "max_total_exposure_usd": None}, (0.0, 0.0, 0.0)),
    ],
)
def test_cap_mapping_distinguishes_zero_from_an_unspecified_limit(profile, expected) -> None:
    caps = _profile_to_hard_caps(profile)
    assert (caps["account_funding_usd"], caps["max_order_notional_usd"], caps["max_total_exposure_usd"]) == expected


@pytest.mark.parametrize("field", ["account_funding_usd", "max_total_exposure_usd"])
@pytest.mark.parametrize("origin", ["broker", "proposal"])
def test_both_sets_of_caps_apply_independently(live_runtime, field, origin):
    pid = "mp_" + "f" * 32
    proposal = _proposal(pid)
    proposal["ceilings"][field] = 499 if origin == "proposal" else 500
    save_proposal(proposal)
    with pytest.raises(CommitError, match="exceeds the account ceilings"):
        commit_mandate(proposal_id=pid, ordinal=1, adjustments=None, consent_ack=True, broker="robinhood",
                       account_ref="acct-ok", ceilings_ref={field: 499 if origin == "broker" else 501})
    assert not (live_runtime / "live" / "robinhood" / "mandate.json").exists()


def test_lower_funding_basis_survives_proposal_and_commit(live_runtime):
    from src.tools.propose_mandate_tool import ProposeMandateProfilesTool

    proposal = json.loads(ProposeMandateProfilesTool().execute(
        broker="robinhood", ceilings={"account_funding_usd": 500.25, "max_total_exposure_usd": 900.75,
                                     "leverage": 2, "universe": ["AAPL"]},
    ))
    assert all(p["account_funding_usd"] == 500.25 for p in proposal["profiles"])
    commit_mandate(proposal_id=proposal["proposal_id"], ordinal=1, adjustments=None,
                   consent_ack=True, broker="robinhood", account_ref="acct-ok")
    caps = json.loads((live_runtime / "live" / "robinhood" / "mandate.json").read_text())["hard_caps"]
    assert caps["account_funding_usd"] == 500.25
    assert caps["max_total_exposure_usd"] == 900.75


@pytest.mark.parametrize("field,value", [
    ("account_funding_usd", True), ("max_total_exposure_usd", float("inf")),
    ("max_order_usd", -1), ("leverage", float("nan")), ("daily_trade_cap", False), ("daily_trade_cap", 1.5),
])
def test_invalid_limits_are_rejected_before_persisting_a_proposal(live_runtime, field, value):
    from src.tools.propose_mandate_tool import ProposeMandateProfilesTool

    result = json.loads(ProposeMandateProfilesTool().execute(
        broker="robinhood", ceilings={"account_funding_usd": 500, field: value},
    ))
    assert result["status"] == "error" and "proposal_id" not in result


def test_margin_alias_does_not_render_a_cash_only_proposal(live_runtime):
    from src.tools.propose_mandate_tool import ProposeMandateProfilesTool

    result = json.loads(ProposeMandateProfilesTool().execute(
        broker="robinhood", ceilings={"account_funding_usd": 500, "max_leverage": 2},
    ))
    assert result["account"]["type"] == "margin"
    assert all(p["leverage"] == 2 and "cash-only" not in p.get("notes", "") for p in result["profiles"])


@pytest.mark.parametrize("overrides", [
    {"ordinal": True}, {"ordinal": 1.0}, {"lifetime_days": True},
    {"lifetime_days": 1.5}, {"lifetime_days": 0}, {"lifetime_days": 366},
    {"adjustments": {"daily_trade_cap": 1.5}},
    {"adjustments": {"ordinal": 0}},
])
def test_commit_rejects_ambiguous_consent(live_runtime, overrides):
    proposal_id = "mp_" + "b" * 32
    save_proposal(_proposal(proposal_id))
    params = dict(ordinal=1, adjustments=None, consent_ack=True, broker="robinhood", account_ref="acct-ok")
    with pytest.raises(CommitError):
        commit_mandate(proposal_id=proposal_id, **{**params, **overrides})
    assert load_mandate("robinhood") is None


def test_concurrent_commit_consumes_proposal_once(live_runtime, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from src.live.mandate import commit

    pid = "mp_" + "c" * 32
    save_proposal(_proposal(pid))
    loaded = Barrier(2)
    read = commit._load_proposal

    def simultaneous_read(*args):
        proposal = read(*args)
        loaded.wait(timeout=10)
        return proposal

    monkeypatch.setattr(commit, "_load_proposal", simultaneous_read)

    def submit(account):
        try:
            return commit_mandate(proposal_id=pid, ordinal=1, adjustments=None, consent_ack=True,
                                  broker="robinhood", account_ref=account)
        except CommitError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, ["acct-a", "acct-b"]))
    assert sum(result is not None for result in results) == 1
    root = live_runtime / "live" / "robinhood"
    record, = (root / "consent").glob("*.json")
    assert json.loads(record.read_text())["account_ref"] == json.loads(
        (root / "mandate.json").read_text()
    )["consent"]["account_ref"]


def test_proposal_claim_does_not_depend_on_unlink_reporting_absence(live_runtime, monkeypatch):
    from src.live.mandate import commit

    pid = "mp_" + "a" * 32
    save_proposal(_proposal(pid))
    source = commit._proposal_path("robinhood", pid)

    class PermissivePath(type(source)):
        def unlink(self, missing_ok=False):
            return super().unlink(missing_ok=missing_ok or self == source)

    monkeypatch.setattr(commit, "_proposal_path", lambda broker, proposal_id: PermissivePath(source))
    commit._consume_proposal("robinhood", pid)
    with pytest.raises(CommitError, match="already consumed"):
        commit._consume_proposal("robinhood", pid)
    assert not source.exists()
    assert not list(source.parent.glob("*.claimed"))


def test_failed_publication_preserves_previous_mandate_and_consumes_proposal(live_runtime, monkeypatch):
    from src.live.mandate import commit

    root = live_runtime / "live" / "robinhood"
    mandate = root / "mandate.json"
    first, second = ("mp_" + letter * 32 for letter in "de")
    params = dict(ordinal=1, adjustments=None, consent_ack=True, broker="robinhood")
    save_proposal(_proposal(first))
    commit_mandate(proposal_id=first, account_ref="first", **params)
    before = mandate.read_bytes()
    save_proposal(_proposal(second))
    replace = os.replace

    def reject_publication(src, dst):
        if dst == mandate:
            assert Path(src).read_bytes() != before
            raise OSError("publication failed")
        replace(src, dst)

    patch_module_os(monkeypatch, commit, replace=reject_publication)
    assert os.replace is replace
    with pytest.raises(OSError, match="publication failed"):
        commit_mandate(proposal_id=second, account_ref="second", **params)
    with pytest.raises(CommitError, match="not live"):
        commit_mandate(proposal_id=second, account_ref="second", **params)
    assert mandate.read_bytes() == before
    assert os.replace is replace
    assert not list(root.rglob("*.tmp"))


@pytest.mark.parametrize("stage", ["proposal", "account_ref", "max_trades_per_day"])
def test_duplicate_authorization_field_never_grants_access(live_runtime, stage):
    proposal_id = "mp_" + "f" * 32
    save_proposal(_proposal(proposal_id))
    root = live_runtime / "live" / "robinhood"
    args = dict(proposal_id=proposal_id, ordinal=1, adjustments=None, consent_ack=True,
                broker="robinhood", account_ref="acct-ok")
    if stage == "proposal":
        path = root / "proposals" / f"{proposal_id}.json"
        path.write_text(path.read_text().replace('"broker":', '"broker":"other","broker":'))
        with pytest.raises(CommitError):
            commit_mandate(**args)
        assert not (root / "mandate.json").exists()
        return
    commit_mandate(**args)
    assert load_mandate("robinhood") is not None
    path = root / "mandate.json"
    field = json.dumps(stage) + ":"
    first = '"other"' if stage == "account_ref" else "0"
    path.write_text(path.read_text().replace(field, field + first + "," + field))
    assert load_mandate("robinhood") is None
