"""Exercise the Desk debate controller with scripted, offline speakers."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from threading import Barrier, Event

import pytest

from src.desk.contracts import (
    Claim,
    DebateSide,
    DebateSpeech,
    EvidenceKind,
    EvidenceProjection,
    EvidenceRecord,
    Rebuttal,
    RefetchRequest,
    RefetchSelector,
    UnresolvedIssue,
)
from src.desk.debate import run_debate

BULL = DebateSide.BULL
BEAR = DebateSide.BEAR


class _ScriptedSpeaker:
    def __init__(self, *script):
        self.script = script
        self.calls = []

    def speak(self, **arguments):
        self.calls.append(arguments)
        step = self.script[arguments["round_number"] - 1]
        return step(**arguments) if callable(step) else step


@pytest.fixture
def projection():
    as_of = datetime(2026, 12, 10, tzinfo=timezone.utc)
    record = EvidenceRecord(
        evidence_id="e1", kind=EvidenceKind.OBSERVATION, subject="DEMO", source="fixture",
        locator="fixture#1", value=17.2, retrieved_at=as_of, content_hash="record-1", visibility={"debate"},
    )
    return EvidenceProjection(
        snapshot_id="s1", version=1, as_of=as_of, projection_hash="projection-1", records=[record],
    )


def _claim(side, claim_id, *, evidence_ids=("e1",), text="Current evidence supports this claim"):
    return Claim(claim_id=claim_id, side=side, text=text, evidence_ids=evidence_ids, reversal_condition="A revision")


def _rebuttal(side, target, *, evidence_ids=(), stance="challenge"):
    return Rebuttal(target_claim_id=target, side=side, stance=stance, text="Reply", evidence_ids=evidence_ids)


def _request(field):
    return RefetchRequest(
        need_id="prices", node_id="debate", port="facts",
        selector=RefetchSelector(subjects=("DEMO",), fields=(field,), limit=1), reason="Cross-check",
    )


def _allow_speech(_side, _round_number):
    return True


def test_openings_are_concurrent_blind_and_remain_sealed(projection):
    rendezvous = Barrier(2, timeout=3)
    bull_ready = Event()
    secret = "BULL_FIRST_ROUND_SENTINEL_13fc"
    bull_claim = _claim(BULL, "bull-1", text=secret)
    bear_claim = _claim(BEAR, "bear-1")
    source = [bull_claim]

    def bull_opening(**arguments):
        assert arguments["opponent_claims"] == ()
        assert arguments["projection"] is projection
        rendezvous.wait()
        speech = DebateSpeech(claims=source)
        source.clear()
        bull_ready.set()
        return speech

    def bear_probe(**arguments):
        rendezvous.wait()
        assert bull_ready.wait(3)
        assert arguments == {
            "topic": "Demand", "side": BEAR, "round_number": 1,
            "projection": projection, "opponent_claims": (),
        }
        assert arguments["projection"] is projection
        assert secret not in repr(arguments)
        return DebateSpeech(claims=[bear_claim])

    def bear_reply(**arguments):
        claims = arguments["opponent_claims"]
        assert claims == (bull_claim,)
        assert claims[0].text == secret
        with pytest.raises(FrozenInstanceError):
            claims[0].text = "Replacement"
        with pytest.raises(TypeError):
            claims[0] = bear_claim
        return DebateSpeech(rebuttals=[_rebuttal(BEAR, "bull-1")])

    bull = _ScriptedSpeaker(bull_opening, DebateSpeech(rebuttals=[_rebuttal(BULL, "bear-1")]))
    bear = _ScriptedSpeaker(bear_probe, bear_reply)
    outcome = run_debate("Demand", projection, bull, bear, reserve=_allow_speech)

    assert [round_.number for round_ in outcome.rounds] == [1, 2]
    assert all(round_.projection_hash == projection.projection_hash for round_ in outcome.rounds)
    assert bull.calls[1]["opponent_claims"] == (bear_claim,)
    assert outcome.rounds[0].claims == (bull_claim, bear_claim)
    assert outcome.rounds[0].claims[0].text == secret
    assert outcome.rounds[0].rebuttals == ()
    assert outcome.rounds[1].claims == ()
    with pytest.raises(FrozenInstanceError):
        outcome.rounds[0].claims = ()
    assert outcome.unresolved == ()


@pytest.mark.parametrize("rounds", [1, 2])
def test_refetch_happens_once_after_openings_and_shares_the_projection(projection, rounds):
    new_record = replace(projection.records[0], evidence_id="e2", content_hash="record-2")
    updated = replace(
        projection, snapshot_id="s2", version=2, projection_hash="projection-2",
        records=(*projection.records, new_record),
    )
    completed = {BULL: Event(), BEAR: Event()}
    requests = {BULL: _request("close"), BEAR: _request("volume")}
    refetch_calls = []

    def opening(**arguments):
        side = arguments["side"]
        assert arguments["projection"] is projection
        completed[side].set()
        return DebateSpeech(claims=[_claim(side, side.value)], refetch=requests[side])

    def refetch(batch, initial):
        assert all(event.is_set() for event in completed.values())
        assert batch == (requests[BULL], requests[BEAR])
        assert initial is projection
        refetch_calls.append(batch)
        return updated

    def reply(**arguments):
        assert arguments["projection"] is updated
        assert len(refetch_calls) == 1
        target, = arguments["opponent_claims"]
        return DebateSpeech(rebuttals=[_rebuttal(arguments["side"], target.claim_id, evidence_ids=("e2",))],
                           refetch=_request("late-request"))

    bull = _ScriptedSpeaker(opening, reply)
    bear = _ScriptedSpeaker(opening, reply)
    outcome = run_debate("Demand", projection, bull, bear, reserve=_allow_speech, refetch=refetch, rounds=rounds)

    assert len(bull.calls) == len(bear.calls) == len(outcome.rounds) == rounds
    assert outcome.rounds[0].snapshot_id == "s1"
    assert outcome.rounds[0].projection_hash == "projection-1"
    assert outcome.unresolved == ()
    if rounds == 1:
        assert refetch_calls == []
    else:
        assert refetch_calls == [(requests[BULL], requests[BEAR])]
        assert outcome.rounds[1].snapshot_id == "s2"
        assert outcome.rounds[1].projection_hash == "projection-2"
        assert [rebuttal.evidence_ids for rebuttal in outcome.rounds[1].rebuttals] == [("e2",), ("e2",)]


@pytest.mark.parametrize("refetch_result", ["unavailable", "io_error", "stale", "different_cutoff"])
def test_failed_refetch_is_shared_and_keeps_the_opening_projection(projection, refetch_result):
    def refetch(_batch, initial):
        if refetch_result == "unavailable":
            return None
        if refetch_result == "io_error":
            raise OSError("Ledger publication failed")
        if refetch_result == "stale":
            return initial
        return replace(initial, snapshot_id="s2", version=2, as_of=initial.as_of + timedelta(days=1))

    bull = _ScriptedSpeaker(DebateSpeech(claims=[_claim(BULL, "bull")], refetch=_request("close")),
                           DebateSpeech(rebuttals=[_rebuttal(BULL, "bear")]))
    bear = _ScriptedSpeaker(DebateSpeech(claims=[_claim(BEAR, "bear")]),
                           DebateSpeech(rebuttals=[_rebuttal(BEAR, "bull")]))
    outcome = run_debate("Demand", projection, bull, bear, reserve=_allow_speech, refetch=refetch)

    assert bull.calls[1]["projection"] is bear.calls[1]["projection"] is projection
    assert outcome.rounds[1].projection_hash == projection.projection_hash
    if refetch_result in {"unavailable", "io_error"}:
        message = "shared refetch unavailable"
    else:
        message = "invalid successor projection"
    assert outcome.unresolved == (UnresolvedIssue(reason=f"between rounds: {message}"),)


def test_illegal_references_and_round_material_are_rejected(projection):
    valid = _rebuttal(BULL, "bear-1", evidence_ids=("e1",))
    bull = _ScriptedSpeaker(
        DebateSpeech(
            claims=[_claim(BULL, "bull-1"), _claim(BULL, "duplicate"),
                    _claim(BULL, "unprojected", evidence_ids=("missing-evidence",))],
            rebuttals=[_rebuttal(BULL, "bear-1")],
        ),
        DebateSpeech(
            claims=[_claim(BULL, "new-claim")],
            rebuttals=[valid, _rebuttal(BULL, "bull-1"), _rebuttal(BULL, "unknown"),
                       _rebuttal(BULL, "duplicate"), _rebuttal(BULL, "bear-2", evidence_ids=("missing-evidence",)),
                       _rebuttal(BEAR, "bear-2")],
        ),
    )
    bear = _ScriptedSpeaker(
        DebateSpeech(claims=[_claim(BEAR, "bear-1"), _claim(BEAR, "bear-2"), _claim(BEAR, "duplicate")]),
        DebateSpeech(rebuttals=[_rebuttal(BEAR, "bull-1")]),
    )
    outcome = run_debate("Demand", projection, bull, bear, reserve=_allow_speech)

    assert [claim.claim_id for claim in outcome.rounds[0].claims] == ["bull-1", "bear-1", "bear-2"]
    assert [claim.claim_id for claim in bull.calls[1]["opponent_claims"]] == ["bear-1", "bear-2"]
    assert outcome.rounds[0].rebuttals == outcome.rounds[1].claims == ()
    assert outcome.rounds[1].rebuttals == (valid, _rebuttal(BEAR, "bull-1"))
    assert {(issue.side, issue.claim_id, issue.reason) for issue in outcome.unresolved} == {
        (BULL, "bear-1", "round 1: rebuttal precedes the opening barrier"),
        (BULL, "unprojected", "round 1: claim requires evidence in the projection"),
        (BULL, "duplicate", "round 1: duplicate claim ID"),
        (BEAR, "duplicate", "round 1: duplicate claim ID"),
        (BULL, "new-claim", "round 2: new claim rejected"),
        (BULL, "bull-1", "round 2: target is not a sealed opponent claim"),
        (BULL, "unknown", "round 2: target is not a sealed opponent claim"),
        (BULL, "duplicate", "round 2: target is not a sealed opponent claim"),
        (BULL, "bear-2", "round 2: rebuttal cites evidence outside the projection"),
        (BULL, "bear-2", "round 2: wrong rebuttal side"),
        (BULL, "bear-2", "round 2: claim unanswered"),
    }


@pytest.mark.parametrize("absent", [False, True])
def test_absence_and_partial_reply_leave_claims_unanswered(projection, absent):
    bull = _ScriptedSpeaker(DebateSpeech(claims=[_claim(BULL, "b1"), _claim(BULL, "b2")]),
                           DebateSpeech(rebuttals=[_rebuttal(BULL, "s1", stance="concede")]))
    bear = _ScriptedSpeaker(DebateSpeech(claims=[_claim(BEAR, "s1")]),
                           None if absent else DebateSpeech(rebuttals=[_rebuttal(BEAR, "b1", stance="insufficient")]))
    outcome = run_debate("Demand", projection, bull, bear, reserve=_allow_speech)

    expected = [UnresolvedIssue(side=BEAR, claim_id="b2", reason="round 2: claim unanswered")]
    if absent:
        expected.extend([
            UnresolvedIssue(side=BEAR, claim_id="b1", reason="round 2: claim unanswered"),
            UnresolvedIssue(side=BEAR, reason="round 2: speech absent"),
        ])
    assert set(outcome.unresolved) == set(expected)
    assert [reply.side for reply in outcome.rounds[1].rebuttals] == ([BULL] if absent else [BULL, BEAR])


def test_timeout_seals_the_opening_and_does_not_block_the_other_speaker(projection):
    entered = Event()
    release = Event()
    finished = Event()

    def slow_opening(**_arguments):
        entered.set()
        assert release.wait(5)
        finished.set()
        return DebateSpeech(claims=[_claim(BULL, "late")])

    bull = _ScriptedSpeaker(slow_opening)
    bear_claim = _claim(BEAR, "bear")
    bear = _ScriptedSpeaker(DebateSpeech(claims=[bear_claim]), DebateSpeech())
    try:
        outcome = run_debate("Demand", projection, bull, bear, reserve=_allow_speech, turn_timeout=0.2)
        assert entered.is_set()
        assert not finished.is_set()
        assert len(bull.calls) == 1
        assert bear.calls[1]["opponent_claims"] == ()
    finally:
        release.set()

    assert finished.wait(3)
    assert outcome.rounds[0].claims == (bear_claim,)
    assert outcome.rounds[1].rebuttals == ()
    assert outcome.unresolved == (
        UnresolvedIssue(side=BULL, reason="round 1: speech timed out"),
        UnresolvedIssue(side=BULL, reason="round 2: prior speech still running"),
        UnresolvedIssue(side=BULL, claim_id="bear", reason="round 2: claim unanswered"),
    )


def test_each_speech_requires_a_budget_reservation(projection):
    checks = []
    admitted = set()

    def reserve(side, number):
        turn = (side, number)
        checks.append(turn)
        if len(admitted) == 3:
            return False
        admitted.add(turn)
        return True

    def scripted(**arguments):
        side = arguments["side"]
        number = arguments["round_number"]
        assert (side, number) in admitted
        if number == 1:
            return DebateSpeech(claims=[_claim(side, side.value)])
        target, = arguments["opponent_claims"]
        return DebateSpeech(rebuttals=[_rebuttal(side, target.claim_id)])

    bull = _ScriptedSpeaker(scripted, scripted)
    bear = _ScriptedSpeaker(scripted)
    outcome = run_debate("Demand", projection, bull, bear, reserve=reserve)

    assert checks == [(BULL, 1), (BEAR, 1), (BULL, 2), (BEAR, 2)]
    assert len(bull.calls) == 2
    assert len(bear.calls) == 1
    assert [reply.side for reply in outcome.rounds[1].rebuttals] == [BULL]
    assert outcome.unresolved == (
        UnresolvedIssue(side=BEAR, reason="round 2: speech budget exhausted"),
        UnresolvedIssue(side=BEAR, claim_id="bull", reason="round 2: claim unanswered"),
    )


@pytest.mark.parametrize("rounds", [0, 3, True])
def test_invalid_round_count_is_rejected_before_dispatch(projection, rounds):
    speaker = _ScriptedSpeaker()
    with pytest.raises(ValueError, match="Debate rounds must be between 1 and 2"):
        run_debate("Demand", projection, speaker, speaker, reserve=_allow_speech, rounds=rounds)
    assert speaker.calls == []
