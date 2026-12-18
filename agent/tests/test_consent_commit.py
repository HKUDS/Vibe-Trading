"""Consent backend: propose -> select -> commit state machine + invariants.

Covers (live-trading SPEC, Consent §1/§3, Mandate §2):

* PROPOSE -> SELECT -> COMMIT happy path, then the mandate loads back.
* commit-is-the-only-write: an AST + registry scan proves no agent tool / tool
  registry path reaches ``commit_mandate`` (the 命门 invariant).
* Adjust round-trip (narrowing) and reauth-seeded proposal round-trip.
* Commit rejected without ``consent_ack=true`` and once a proposal is consumed.
"""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import ast
import json
from datetime import datetime
from pathlib import Path

import pytest

import src.live.paths as paths
import src.live.mandate.commit as mandate_commit
from src.live.mandate.commit import (
    CommitError,
    DEFAULT_MANDATE_LIFETIME_DAYS,
    _profile_fits_ceilings,
    commit_mandate,
    save_proposal,
)
from src.live.mandate.store import load_mandate
from src.tools.propose_mandate_tool import ProposeMandateProfilesTool

pytestmark = pytest.mark.unit

AGENT_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture
def live_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the live root at a tmp dir so tests never touch the real store."""
    monkeypatch.setattr(paths, "get_runtime_root", lambda: tmp_path)
    return tmp_path


_CEILINGS = {
    "account_funding_usd": 5000.0,
    "max_order_usd": 1500.0,
    "max_total_exposure_usd": 5000.0,
    "daily_trade_cap": 10,
    "leverage": "none",
    "instruments": ["equity"],
    "universe": ["AAPL", "MSFT", "NVDA", "GOOGL"],
}


def _propose(broker: str = "robinhood", reauth_for=None) -> dict:
    """Run the propose tool and return the parsed proposal payload."""
    tool = ProposeMandateProfilesTool()
    raw = tool.execute(
        broker=broker,
        intent="aggressive tech, ~$5000",
        ceilings=dict(_CEILINGS),
        session_id="sess_1",
        reauth_for=reauth_for,
    )
    payload = json.loads(raw)
    assert payload.get("type") == "mandate.proposal", payload
    return payload


# ---------------------------------------------------------------------------
# PROPOSE
# ---------------------------------------------------------------------------


def test_propose_is_readonly_and_clamps_to_ceilings(live_runtime: Path) -> None:
    """The tool is read-only and every profile clamps to the ceiling."""
    assert ProposeMandateProfilesTool.is_readonly is True
    proposal = _propose()

    assert 2 <= len(proposal["profiles"]) <= 4
    for profile in proposal["profiles"]:
        assert profile["max_order_usd"] <= _CEILINGS["max_order_usd"]
        assert profile["daily_trade_cap"] <= _CEILINGS["daily_trade_cap"]
        # Cash-only ceiling => no profile may request leverage.
        assert profile["leverage"] == "none"
    assert "funding_note" in proposal and "halt_note" in proposal
    assert proposal["account"]["type"] == "cash"


def test_propose_persists_for_commit(live_runtime: Path) -> None:
    """A proposal is persisted under the broker's proposals dir (not a mandate)."""
    proposal = _propose()
    proposals_dir = paths.broker_dir("robinhood") / "proposals"
    saved = proposals_dir / f"{proposal['proposal_id']}.json"
    assert saved.is_file()
    # Persisting a proposal must NOT have written a mandate.
    assert load_mandate("robinhood") is None


# ---------------------------------------------------------------------------
# COMMIT happy path
# ---------------------------------------------------------------------------


def test_propose_select_commit_activates_mandate(live_runtime: Path) -> None:
    """End-to-end: propose -> pick ordinal 2 -> commit -> mandate loads back."""
    proposal = _propose()
    result = commit_mandate(
        proposal_id=proposal["proposal_id"],
        ordinal=2,
        adjustments=None,
        consent_ack=True,
        broker="robinhood",
        account_ref="rh_acct_opaque",
        session_id="sess_1",
    )
    assert result["mandate_id"].startswith("mandate_")
    assert result["consent_record_id"].startswith("cr_")
    assert result["broker"] == "robinhood"

    mandate = load_mandate("robinhood")
    assert mandate is not None
    picked = next(p for p in proposal["profiles"] if p["ordinal"] == 2)
    assert mandate.hard_caps.max_order_notional_usd == picked["max_order_usd"]
    assert mandate.hard_caps.max_trades_per_day == picked["daily_trade_cap"]
    assert mandate.consent.account_ref == "rh_acct_opaque"
    # 30-day default lifetime.
    created = datetime.fromisoformat(mandate.consent.created_at.replace("Z", "+00:00"))
    expires = datetime.fromisoformat(mandate.consent.expires_at.replace("Z", "+00:00"))
    assert (expires - created).days == DEFAULT_MANDATE_LIFETIME_DAYS

    # A consent record was written before the mandate could be used.
    consent_dir = paths.broker_dir("robinhood") / "consent"
    records = list(consent_dir.glob("*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text(encoding="utf-8"))
    assert record["proposal_id"] == proposal["proposal_id"]
    assert record["selected_ordinal"] == 2
    assert record["consent_ack"] is True


def test_commit_consumes_proposal_no_replay(live_runtime: Path) -> None:
    """A committed proposal is invalidated and cannot be committed again."""
    proposal = _propose()
    commit_mandate(
        proposal_id=proposal["proposal_id"],
        ordinal=1,
        adjustments=None,
        consent_ack=True,
        broker="robinhood",
    )
    with pytest.raises(CommitError, match="not live"):
        commit_mandate(
            proposal_id=proposal["proposal_id"],
            ordinal=1,
            adjustments=None,
            consent_ack=True,
            broker="robinhood",
        )


def test_failed_consent_write_does_not_publish_mandate(
    live_runtime: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed approval record must not leave usable live authority."""
    proposal = _propose()
    real_write = mandate_commit._atomic_write_json

    def fail_consent(path: Path, payload: dict) -> None:
        if path.parent.name == "consent":
            raise OSError("synthetic consent write failure")
        real_write(path, payload)

    monkeypatch.setattr(mandate_commit, "_atomic_write_json", fail_consent)

    with pytest.raises(OSError, match="synthetic consent write failure"):
        commit_mandate(
            proposal_id=proposal["proposal_id"],
            ordinal=1,
            adjustments=None,
            consent_ack=True,
            broker="robinhood",
        )

    assert load_mandate("robinhood") is None
    assert not (paths.broker_dir("robinhood") / "mandate.json").exists()


def test_failed_mandate_write_leaves_only_harmless_consent(
    live_runtime: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Publishing authority last makes its failure fail closed."""
    proposal = _propose()
    real_write = mandate_commit._atomic_write_json

    def fail_mandate(path: Path, payload: dict) -> None:
        if path.name == "mandate.json":
            raise OSError("synthetic mandate write failure")
        real_write(path, payload)

    monkeypatch.setattr(mandate_commit, "_atomic_write_json", fail_mandate)

    with pytest.raises(OSError, match="synthetic mandate write failure"):
        commit_mandate(
            proposal_id=proposal["proposal_id"],
            ordinal=1,
            adjustments=None,
            consent_ack=True,
            broker="robinhood",
        )

    assert load_mandate("robinhood") is None
    assert len(list((paths.broker_dir("robinhood") / "consent").glob("*.json"))) == 1


# ---------------------------------------------------------------------------
# consent_ack gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ack", [False, None, 0, "", "true"])
def test_commit_rejected_without_consent_ack(live_runtime: Path, ack) -> None:
    """Only a strict boolean True authorizes a commit (no truthy coercion)."""
    proposal = _propose()
    with pytest.raises(CommitError, match="consent_ack"):
        commit_mandate(
            proposal_id=proposal["proposal_id"],
            ordinal=1,
            adjustments=None,
            consent_ack=ack,  # type: ignore[arg-type]
            broker="robinhood",
        )
    # Failed commit wrote no mandate (fail-closed) and left the proposal live.
    assert load_mandate("robinhood") is None
    assert (paths.broker_dir("robinhood") / "proposals" / f"{proposal['proposal_id']}.json").is_file()


# ---------------------------------------------------------------------------
# ADJUST + REAUTH
# ---------------------------------------------------------------------------


def test_adjust_narrowing_round_trip(live_runtime: Path) -> None:
    """Adjust narrows a limit; the narrowed value is what gets committed."""
    proposal = _propose()
    picked = next(p for p in proposal["profiles"] if p["ordinal"] == 3)
    narrower_daily = max(1, picked["daily_trade_cap"] - 1)
    commit_mandate(
        proposal_id=proposal["proposal_id"],
        ordinal=3,
        adjustments={"daily_trade_cap": narrower_daily},
        consent_ack=True,
        broker="robinhood",
    )
    mandate = load_mandate("robinhood")
    assert mandate is not None
    assert mandate.hard_caps.max_trades_per_day == narrower_daily


def test_adjust_widening_rejected(live_runtime: Path) -> None:
    """An adjustment that widens a rendered limit is rejected (must re-propose)."""
    proposal = _propose()
    picked = next(p for p in proposal["profiles"] if p["ordinal"] == 1)
    with pytest.raises(CommitError, match="widen"):
        commit_mandate(
            proposal_id=proposal["proposal_id"],
            ordinal=1,
            adjustments={"daily_trade_cap": picked["daily_trade_cap"] + 99},
            consent_ack=True,
            broker="robinhood",
        )


def test_reauth_seeded_proposal_round_trip(live_runtime: Path) -> None:
    """A breach-seeded proposal carries reauth_for and still clamps to ceiling."""
    proposal = _propose(
        reauth_for={"breach_id": "be_1", "limit": "max_order_notional_usd", "attempted_value": 1200.0}
    )
    assert proposal["reauth_for"]["breach_id"] == "be_1"
    for profile in proposal["profiles"]:
        assert profile["max_order_usd"] <= _CEILINGS["max_order_usd"]

    # The widened proposal commits exactly like any other proposal.
    result = commit_mandate(
        proposal_id=proposal["proposal_id"],
        ordinal=3,
        adjustments=None,
        consent_ack=True,
        broker="robinhood",
    )
    assert result["mandate_id"]
    assert load_mandate("robinhood") is not None


# ---------------------------------------------------------------------------
# H9: commit-time ceiling re-check is alias-robust (no silent NO-OP)
# ---------------------------------------------------------------------------


def _save_handcrafted_proposal(
    broker: str,
    profile: dict,
    ceilings: dict,
) -> str:
    """Persist a proposal with an arbitrary single profile + ceiling snapshot.

    Lets a test exercise commit-time validation against a profile the clamping
    proposer would never emit (e.g. one that breaches an alias-keyed ceiling).
    """
    proposal_id = "mp_" + "9" * 32
    save_proposal(
        {
            "type": "mandate.proposal",
            "proposal_id": proposal_id,
            "account": {"broker": broker, "type": "cash", "funded_by": "user"},
            "ceilings_ref": "caps_h9",
            "ceilings": ceilings,
            "profiles": [profile],
        }
    )
    return proposal_id


def _save_h19_proposal(live_runtime: Path) -> str:
    """Persist the H19 fixture: numeric leverage and a two-item whitelist."""
    profile = {
        "ordinal": 1,
        "label": "h19",
        "max_order_usd": 100.0,
        "max_total_exposure_usd": 100.0,
        "daily_trade_cap": 2,
        "leverage": 2,
        "instruments": ["equity", "option"],
    }
    ceilings = {
        "account_funding_usd": 100.0,
        "max_order_notional_usd": 100.0,
        "max_total_exposure_usd": 100.0,
        "max_trades_per_day": 2,
        "leverage": 2,
        "allowed_instruments": ["equity", "option"],
    }
    return _save_handcrafted_proposal("robinhood", profile, ceilings)


def test_adjust_string_numeric_widening_rejected(live_runtime: Path) -> None:
    """H19: a string "10" cannot widen numeric leverage 2 by type confusion."""
    proposal_id = _save_h19_proposal(live_runtime)
    with pytest.raises(CommitError, match="invalid type"):
        commit_mandate(
            proposal_id=proposal_id,
            ordinal=1,
            adjustments={"leverage": "10"},
            consent_ack=True,
            broker="robinhood",
        )
    assert load_mandate("robinhood") is None


def test_adjust_string_numeric_narrowing_rejected(live_runtime: Path) -> None:
    """H19 policy: even string numeric narrowing is rejected as an invalid type."""
    proposal_id = _save_h19_proposal(live_runtime)
    with pytest.raises(CommitError, match="numeric narrowing requires an int or float"):
        commit_mandate(
            proposal_id=proposal_id,
            ordinal=1,
            adjustments={"leverage": "1"},
            consent_ack=True,
            broker="robinhood",
        )
    assert load_mandate("robinhood") is None


def test_adjust_bool_numeric_limit_rejected(live_runtime: Path) -> None:
    """H19: bool is an int subclass, but is never a valid numeric limit value."""
    proposal_id = _save_h19_proposal(live_runtime)
    with pytest.raises(CommitError, match="invalid type"):
        commit_mandate(
            proposal_id=proposal_id,
            ordinal=1,
            adjustments={"leverage": True},
            consent_ack=True,
            broker="robinhood",
        )
    assert load_mandate("robinhood") is None


def test_adjust_instruments_widening_rejected(live_runtime: Path) -> None:
    """H19: adding an instrument to the rendered whitelist must re-propose."""
    proposal_id = _save_h19_proposal(live_runtime)
    with pytest.raises(CommitError, match="widen"):
        commit_mandate(
            proposal_id=proposal_id,
            ordinal=1,
            adjustments={"instruments": ["equity", "option", "cfd"]},
            consent_ack=True,
            broker="robinhood",
        )
    assert load_mandate("robinhood") is None


def test_adjust_instruments_narrowing_subset_commits(live_runtime: Path) -> None:
    """H19: a true subset of the rendered whitelist commits as narrowing."""
    proposal_id = _save_h19_proposal(live_runtime)
    result = commit_mandate(
        proposal_id=proposal_id,
        ordinal=1,
        adjustments={"instruments": ["equity"]},
        consent_ack=True,
        broker="robinhood",
    )
    mandate = load_mandate("robinhood")
    assert result["mandate_id"]
    assert mandate is not None
    assert mandate.hard_caps.allowed_instruments == ("equity",)


def test_profile_fits_ceilings_rejects_non_numeric_profile_value() -> None:
    """H19 defense-in-depth: numeric ceilings reject string profile values."""
    assert not _profile_fits_ceilings({"leverage": "10"}, {"leverage": 2})


def test_profile_fits_ceilings_rejects_bool_profile_value() -> None:
    """H19 defense-in-depth: bool cannot masquerade as a numeric profile value."""
    assert not _profile_fits_ceilings({"leverage": True}, {"leverage": 2})


def test_profile_fits_ceilings_rejects_instrument_widening() -> None:
    """H19 defense-in-depth: the ceiling whitelist must contain every instrument."""
    profile = {"instruments": ["equity", "option"]}
    ceilings = {"allowed_instruments": ["equity"]}
    assert not _profile_fits_ceilings(profile, ceilings)


def test_commit_rejects_profile_over_alias_keyed_order_ceiling(live_runtime: Path) -> None:
    """H9: an order notional over an ALIAS-keyed ceiling is rejected at commit.

    The profile stores the limit as ``max_order_usd`` while the ceiling snapshot
    keys it ``max_order_notional_usd`` (the schema spelling). Before the fix the
    re-check only compared identically-named keys, so it never saw this field and
    the over-ceiling profile committed silently. After normalization both sides
    map to the canonical name and the breach is caught.
    """
    profile = {
        "ordinal": 1,
        "label": "rogue",
        "max_order_usd": 999_999.0,  # human/profile spelling
        "max_total_exposure_usd": 5000.0,
        "daily_trade_cap": 2,
        "leverage": "none",
        "instruments": ["equity"],
    }
    ceilings = {
        "account_funding_usd": 5000.0,
        "max_order_notional_usd": 100.0,  # schema/alias spelling, far below profile
        "max_total_exposure_usd": 5000.0,
        "max_trades_per_day": 10,
        "leverage": "none",
        "allowed_instruments": ["equity"],
    }
    proposal_id = _save_handcrafted_proposal("robinhood", profile, ceilings)

    with pytest.raises(CommitError, match="exceeds the account ceilings"):
        commit_mandate(
            proposal_id=proposal_id,
            ordinal=1,
            adjustments=None,
            consent_ack=True,
            broker="robinhood",
        )
    # Fail-closed: no mandate written.
    assert load_mandate("robinhood") is None


def test_commit_rejects_profile_over_alias_keyed_daily_cap(live_runtime: Path) -> None:
    """H9 (daily cap): profile ``daily_trade_cap`` over ceiling ``max_trades_per_day``."""
    profile = {
        "ordinal": 1,
        "label": "rogue",
        "max_order_usd": 50.0,
        "max_total_exposure_usd": 5000.0,
        "daily_trade_cap": 500,  # human spelling, way over
        "leverage": "none",
        "instruments": ["equity"],
    }
    ceilings = {
        "account_funding_usd": 5000.0,
        "max_order_notional_usd": 5000.0,
        "max_total_exposure_usd": 5000.0,
        "max_trades_per_day": 3,  # schema spelling
        "leverage": "none",
        "allowed_instruments": ["equity"],
    }
    proposal_id = _save_handcrafted_proposal("robinhood", profile, ceilings)

    with pytest.raises(CommitError, match="exceeds the account ceilings"):
        commit_mandate(
            proposal_id=proposal_id,
            ordinal=1,
            adjustments=None,
            consent_ack=True,
            broker="robinhood",
        )
    assert load_mandate("robinhood") is None


def test_commit_accepts_within_alias_keyed_ceiling(live_runtime: Path) -> None:
    """A profile that fits an alias-keyed ceiling still commits (no over-rejection)."""
    profile = {
        "ordinal": 1,
        "label": "fits",
        "max_order_usd": 90.0,
        "max_total_exposure_usd": 5000.0,
        "daily_trade_cap": 2,
        "leverage": "none",
        "instruments": ["equity"],
    }
    ceilings = {
        "account_funding_usd": 5000.0,
        "max_order_notional_usd": 100.0,
        "max_total_exposure_usd": 5000.0,
        "max_trades_per_day": 10,
        "leverage": "none",
        "allowed_instruments": ["equity"],
    }
    proposal_id = _save_handcrafted_proposal("robinhood", profile, ceilings)
    result = commit_mandate(
        proposal_id=proposal_id,
        ordinal=1,
        adjustments=None,
        consent_ack=True,
        broker="robinhood",
    )
    assert result["mandate_id"]
    assert load_mandate("robinhood") is not None


# ---------------------------------------------------------------------------
# M3: per-mandate flatten_on_halt flag is proposed + persisted on commit
# ---------------------------------------------------------------------------


def test_propose_defaults_flatten_on_halt_false(live_runtime: Path) -> None:
    """Every proposed profile carries flatten_on_halt=False by default (cancel-only)."""
    proposal = _propose()
    for profile in proposal["profiles"]:
        assert profile["flatten_on_halt"] is False


def test_propose_opt_in_flatten_on_halt_stamps_profiles(live_runtime: Path) -> None:
    """An explicit opt-in stamps flatten_on_halt=True onto every profile."""
    tool = ProposeMandateProfilesTool()
    payload = json.loads(
        tool.execute(
            broker="robinhood",
            ceilings=dict(_CEILINGS),
            flatten_on_halt=True,
        )
    )
    for profile in payload["profiles"]:
        assert profile["flatten_on_halt"] is True


@pytest.mark.parametrize("flag", ["false", "False", "0", "no", ""])
def test_propose_string_false_flatten_on_halt_stays_cancel_only(
    live_runtime: Path, flag: str
) -> None:
    """A JSON-string "false" must not opt every profile into flattening."""
    tool = ProposeMandateProfilesTool()
    payload = json.loads(
        tool.execute(broker="robinhood", ceilings=dict(_CEILINGS), flatten_on_halt=flag)
    )
    if flag == "":
        assert payload["status"] == "error"
        assert "flatten_on_halt" in payload["error"]
        assert "profiles" not in payload
        return
    for profile in payload["profiles"]:
        assert profile["flatten_on_halt"] is False


def test_propose_string_true_flatten_on_halt_opts_in(live_runtime: Path) -> None:
    tool = ProposeMandateProfilesTool()
    payload = json.loads(
        tool.execute(broker="robinhood", ceilings=dict(_CEILINGS), flatten_on_halt="true")
    )
    for profile in payload["profiles"]:
        assert profile["flatten_on_halt"] is True


def test_commit_persists_flatten_on_halt_from_profile(live_runtime: Path) -> None:
    """An opted-in proposal commits a mandate.json carrying flatten_on_halt=True."""
    tool = ProposeMandateProfilesTool()
    payload = json.loads(
        tool.execute(broker="robinhood", ceilings=dict(_CEILINGS), flatten_on_halt=True)
    )
    commit_mandate(
        proposal_id=payload["proposal_id"],
        ordinal=2,
        adjustments=None,
        consent_ack=True,
        broker="robinhood",
    )
    doc = json.loads((paths.broker_dir("robinhood") / "mandate.json").read_text(encoding="utf-8"))
    assert doc["flatten_on_halt"] is True
    # And the consent record records the same decision for audit.
    record_path = next((paths.broker_dir("robinhood") / "consent").glob("*.json"))
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["flatten_on_halt"] is True


def test_commit_defaults_flatten_on_halt_false_for_cancel_only(live_runtime: Path) -> None:
    """A plain proposal (no opt-in) commits flatten_on_halt=False (cancel-only)."""
    proposal = _propose()
    commit_mandate(
        proposal_id=proposal["proposal_id"],
        ordinal=1,
        adjustments=None,
        consent_ack=True,
        broker="robinhood",
    )
    doc = json.loads((paths.broker_dir("robinhood") / "mandate.json").read_text(encoding="utf-8"))
    assert doc["flatten_on_halt"] is False


def test_commit_explicit_flatten_param_overrides_profile(live_runtime: Path) -> None:
    """An explicit flatten_on_halt param overrides the selected profile's flag."""
    proposal = _propose()  # profiles default flatten_on_halt=False
    commit_mandate(
        proposal_id=proposal["proposal_id"],
        ordinal=1,
        adjustments=None,
        consent_ack=True,
        broker="robinhood",
        flatten_on_halt=True,
    )
    doc = json.loads((paths.broker_dir("robinhood") / "mandate.json").read_text(encoding="utf-8"))
    assert doc["flatten_on_halt"] is True


# ---------------------------------------------------------------------------
# 命门 INVARIANT: commit is unreachable from the agent loop / tool registry
# ---------------------------------------------------------------------------


def test_propose_tool_is_a_basetool_but_commit_is_not() -> None:
    """The proposer is a registerable tool; the committer is a plain function."""
    from src.agent.tools import BaseTool
    import src.live.mandate.commit as commit_mod

    assert issubclass(ProposeMandateProfilesTool, BaseTool)
    # No BaseTool subclass lives in the commit module — it can never be
    # auto-discovered by the registry.
    for value in vars(commit_mod).values():
        if isinstance(value, type) and issubclass(value, BaseTool):
            pytest.fail(f"{value!r} in commit.py is a BaseTool — commit must not be a tool")


def test_no_registered_tool_references_commit_mandate() -> None:
    """Build the real registry; assert no tool module imports commit_mandate.

    The mandate writer must be structurally unreachable from anything the agent
    loop can call. We AST-scan every tool source file (plus the loop/worker) for
    an import of or call to ``commit_mandate`` / ``save_proposal``-as-mandate.
    Importing ``save_proposal`` is allowed (a proposal grants no authority); a
    reference to ``commit_mandate`` from a tool/loop module is a hard failure.
    """
    suspect_files = list((AGENT_DIR / "src" / "tools").glob("*.py"))
    suspect_files += [
        AGENT_DIR / "src" / "agent" / "runtime.py",
        *(AGENT_DIR / "src" / "kernel").glob("*.py"),
        *(AGENT_DIR / "src" / "product").rglob("*.py"),
        *(AGENT_DIR / "src" / "session").glob("*.py"),
        *(AGENT_DIR / "src" / "swarm").glob("*.py"),
    ]
    offenders: list[str] = []
    for path in suspect_files:
        if not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("mandate.commit"):
                names = {alias.name for alias in node.names}
                if "commit_mandate" in names or "CommitError" in names:
                    offenders.append(f"{path.name} imports commit_mandate")
            if isinstance(node, ast.Name) and node.id == "commit_mandate":
                offenders.append(f"{path.name} references commit_mandate")
            if isinstance(node, ast.Attribute) and node.attr == "commit_mandate":
                offenders.append(f"{path.name} references .commit_mandate")
    assert not offenders, f"commit_mandate is reachable from the agent surface: {offenders}"


def test_registry_has_propose_tool_but_no_mandate_writer(registry_goal_db) -> None:
    """The assembled registry exposes propose_mandate_profiles, no commit tool."""
    from src.tools import build_registry

    registry = build_registry(policy=ToolPolicy.from_config(get_env_config()))
    names = set(registry.tool_names)
    assert "propose_mandate_profiles" in names
    for forbidden in ("commit_mandate", "set_mandate", "write_mandate", "authorize_live"):
        assert forbidden not in names, f"{forbidden} must not be a registered tool"


# ---------------------------------------------------------------------------
# The other column: adjustments and profiles that must STILL be accepted.
#
# Every H19 test above asserts a refusal. A gate tested only for what it blocks
# reads identically whether it blocks the right things or everything, which is
# how the cash-only regression survived nine green checks twice. These pin the
# open side of the same gate, and "none" is the case that matters: it is this
# module's own default and the floor of the leverage axis, not an invalid type.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rendered, adjusted",
    [
        (2.0, "none"),  # cash only: the safest narrowing a user can make
        (2.0, 1.0),  # the same thing spelled as a number
        (2.0, 2.0),  # unchanged
        ("none", "none"),  # already cash only, unchanged
    ],
)
def test_leverage_narrowing_still_commits(rendered, adjusted) -> None:
    proposal = {
        "proposal_id": "p-open",
        "profiles": [{"ordinal": 1, "label": "conservative", "leverage": rendered}],
    }

    resolved = mandate_commit._resolve_profile(proposal, 1, {"leverage": adjusted})

    assert resolved["leverage"] == adjusted


def test_leverage_widening_from_cash_only_is_still_refused() -> None:
    """The floor sorts below every number in BOTH directions."""
    proposal = {
        "proposal_id": "p-widen",
        "profiles": [{"ordinal": 1, "label": "cash", "leverage": "none"}],
    }

    with pytest.raises(mandate_commit.CommitError, match="widens"):
        mandate_commit._resolve_profile(proposal, 1, {"leverage": 2.0})


@pytest.mark.parametrize("bad", ["10", "1", True, False, [2.0]])
def test_leverage_adjustment_of_an_invalid_type_is_still_refused(bad) -> None:
    """Normalizing the sentinel must not re-open the H19 type hole."""
    proposal = {
        "proposal_id": "p-type",
        "profiles": [{"ordinal": 1, "label": "conservative", "leverage": 2.0}],
    }

    with pytest.raises(mandate_commit.CommitError):
        mandate_commit._resolve_profile(proposal, 1, {"leverage": bad})


@pytest.mark.parametrize(
    "profile_leverage, ceiling_leverage, fits",
    [
        ("none", 2.0, True),  # cash-only profile under a leveraged ceiling
        (1.0, 2.0, True),
        (2.0, 2.0, True),
        (4.0, 2.0, False),
        ("none", "none", True),  # cash-only under a cash-only ceiling
        (2.0, "none", False),  # leverage under a cash-only ceiling
        ("10", 2.0, False),  # a stringified number is still not a number
        (True, 2.0, False),  # bool is still not a number
    ],
)
def test_leverage_ceiling_table(profile_leverage, ceiling_leverage, fits) -> None:
    assert (
        mandate_commit._profile_fits_ceilings(
            {"leverage": profile_leverage}, {"leverage": ceiling_leverage}
        )
        is fits
    )


def test_exact_symbol_narrowing_reaches_the_mcp_gate(live_runtime):
    from tests.test_mandate_enforcement import _guard, _MockAdapter

    proposal = _propose()
    commit_mandate(proposal_id=proposal["proposal_id"], ordinal=1, broker="robinhood",
                   consent_ack=True, adjustments={"universe": ["MSFT"]}, account_ref="acct_ref")
    mandate = load_mandate("robinhood")
    assert mandate.universe.allowed_symbols == ("MSFT",)
    adapter = _MockAdapter(positions=[], balance=5000.0)
    guard = _guard(adapter)

    def submit(symbol):
        return json.loads(guard.execute(symbol=symbol, side="buy", instrument_type="equity", notional_usd=10))

    denied = submit("AAPL")
    assert denied["breach"]["limit"] == "allowed_symbols"
    assert not adapter.order_calls
    assert submit("MSFT")["status"] == "ok"
    assert len(adapter.order_calls) == 1

    path = paths.broker_dir("robinhood") / "mandate.json"
    old = json.loads(path.read_text())
    del old["universe"]["allowed_symbols"]
    path.write_text(json.dumps(old))
    assert submit("MSFT")["status"] == "blocked"
    assert len(adapter.order_calls) == 1


@pytest.mark.parametrize("universe", [[], "*", ["*"], ["AAPL", None], ["AAPL MSFT"], [""]])
def test_bad_symbol_scope_does_not_grant_defaults(live_runtime, universe):
    result = json.loads(ProposeMandateProfilesTool().execute(
        broker="robinhood", ceilings=dict(_CEILINGS, universe=universe),
    ))
    assert result["status"] == "error"
    assert load_mandate("robinhood") is None


def test_symbol_ceiling_rechecked_at_commit(live_runtime):
    proposal = _propose()
    with pytest.raises(CommitError, match="exceeds the account ceilings"):
        commit_mandate(
            proposal_id=proposal["proposal_id"], ordinal=1, broker="robinhood",
            consent_ack=True, adjustments={"universe": ["MSFT"]}, account_ref="acct_ref",
            ceilings_ref={"universe": ["AAPL"]},
        )
    assert load_mandate("robinhood") is None
