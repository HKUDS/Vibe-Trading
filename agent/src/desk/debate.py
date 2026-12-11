"""Run a two-seat Desk debate against a shared evidence projection."""

from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from math import isfinite

from .budget import _BudgetExhausted
from .nodes import _ModelAdapterError
from .contracts import (
    DEFAULT_BUDGET_PROFILE,
    DEFAULT_DEBATE_ROUNDS,
    Claim,
    DebateOutcome,
    DebateRound,
    DebateSide,
    DebateSpeaker,
    DebateSpeech,
    EvidenceProjection,
    Rebuttal,
    RefetchRequest,
    UnresolvedIssue,
)


def run_debate(
    topic: str,
    projection: EvidenceProjection,
    bull: DebateSpeaker,
    bear: DebateSpeaker,
    *,
    reserve: Callable[[DebateSide, int], bool],
    refetch: Callable[[tuple[RefetchRequest, ...], EvidenceProjection], EvidenceProjection | None] | None = None,
    rounds: int = DEFAULT_DEBATE_ROUNDS,
    turn_timeout: float | None = DEFAULT_BUDGET_PROFILE.debate_turn.seconds,
) -> DebateOutcome:
    """Seal independent openings, then optionally collect targeted rebuttals.

    Args:
        topic: Fixed question for both seats.
        projection: Authorized evidence pinned for the opening.
        bull: Speaker for the bull seat.
        bear: Speaker for the bear seat.
        reserve: Admit one speech by seat and round number before dispatch.
            The caller owns reservation accounting.
        refetch: Collect the opening requests in one batch and return an
            authorized successor projection, or None if one is unavailable.
        rounds: Number of rounds, one or two.
        turn_timeout: Seconds to wait for a round's concurrent speeches. None
            leaves the wait uncapped. Late results are ignored and an in-flight
            synchronous speaker is unavailable for its next turn.

    Returns:
        Sealed rounds and unresolved contributions or claims.

    Raises:
        ValueError: If the round count or timeout is invalid.
    """
    if type(rounds) is not int or not 1 <= rounds <= DEFAULT_DEBATE_ROUNDS:
        raise ValueError(f"Debate rounds must be between 1 and {DEFAULT_DEBATE_ROUNDS}")
    if turn_timeout is not None and (not isfinite(turn_timeout) or turn_timeout < 0):
        raise ValueError("Debate turn timeout must be finite and non-negative")

    speakers = {DebateSide.BULL: bull, DebateSide.BEAR: bear}
    unresolved: list[UnresolvedIssue] = []
    in_flight: dict[DebateSide, Future[DebateSpeech]] = {}
    executor = ThreadPoolExecutor(max_workers=len(speakers))

    def speak_round(
        number: int,
        evidence: EvidenceProjection,
        opponents: dict[DebateSide, tuple[Claim, ...]],
    ) -> dict[DebateSide, DebateSpeech]:
        admitted = []
        for side in speakers:
            previous = in_flight.get(side)
            if previous is not None and not previous.done():
                unresolved.append(UnresolvedIssue(side=side, reason=f"round {number}: prior speech still running"))
            elif reserve(side, number):
                admitted.append(side)
            else:
                unresolved.append(UnresolvedIssue(side=side, reason=f"round {number}: speech budget exhausted"))

        submitted = {
            side: executor.submit(
                speakers[side].speak,
                topic=topic,
                side=side,
                round_number=number,
                projection=evidence,
                opponent_claims=opponents[side],
            )
            for side in admitted
        }
        in_flight.update(submitted)
        _, pending = wait(submitted.values(), timeout=turn_timeout)

        speeches = {}
        for side, future in submitted.items():
            try:
                if future in pending:
                    future.cancel()
                    raise TimeoutError
                speech = future.result()
            except TimeoutError:
                reason = "speech timed out"
            except _BudgetExhausted:
                reason = "speech budget exhausted"
            except _ModelAdapterError as error:
                reason = f"speech failed: {error}"
            except Exception as error:
                reason = f"speech failed ({type(error).__name__})"
            else:
                if isinstance(speech, DebateSpeech):
                    speeches[side] = speech
                    continue
                reason = "speech absent" if speech is None else "invalid speech"
            unresolved.append(UnresolvedIssue(side=side, reason=f"round {number}: {reason}"))
        return speeches

    try:
        openings = speak_round(1, projection, {side: () for side in speakers})
        claims = _seal_openings(openings, projection, unresolved)
        sealed = [DebateRound(
            number=1,
            snapshot_id=projection.snapshot_id,
            projection_hash=projection.projection_hash,
            claims=claims,
        )]

        if rounds == 2:
            shared = _refetch_projection(openings, projection, refetch, unresolved)
            opponents = {side: tuple(claim for claim in claims if claim.side != side) for side in speakers}
            responses = speak_round(2, shared, opponents)
            rebuttals = _seal_rebuttals(responses, shared, opponents, unresolved)
            sealed.append(DebateRound(
                number=2,
                snapshot_id=shared.snapshot_id,
                projection_hash=shared.projection_hash,
                rebuttals=rebuttals,
            ))

        return DebateOutcome(rounds=sealed, unresolved=unresolved)
    finally:
        # Running synchronous calls can finish later, after the outcome is sealed.
        executor.shutdown(wait=False, cancel_futures=True)


def _seal_openings(
    speeches: dict[DebateSide, DebateSpeech],
    projection: EvidenceProjection,
    unresolved: list[UnresolvedIssue],
) -> tuple[Claim, ...]:
    evidence_ids = {record.evidence_id for record in projection.records}
    candidates = []
    for side, speech in speeches.items():
        if not speech.claims:
            unresolved.append(UnresolvedIssue(side=side, reason="round 1: opening claim missing"))
        for rebuttal in speech.rebuttals:
            unresolved.append(UnresolvedIssue(
                side=side, claim_id=rebuttal.target_claim_id, reason="round 1: rebuttal precedes the opening barrier",
            ))
        for claim in speech.claims:
            if not isinstance(claim.claim_id, str) or not claim.claim_id.strip():
                unresolved.append(UnresolvedIssue(side=side, reason="round 1: invalid claim ID"))
            elif claim.side is not side:
                unresolved.append(UnresolvedIssue(side=side, claim_id=claim.claim_id, reason="round 1: wrong claim side"))
            elif (not claim.evidence_ids and not claim.unverified) or not evidence_ids.issuperset(claim.evidence_ids):
                unresolved.append(UnresolvedIssue(
                    side=side, claim_id=claim.claim_id, reason="round 1: claim requires evidence in the projection",
                ))
            else:
                candidates.append((side, claim))

    counts = Counter(claim.claim_id for _, claim in candidates)
    claims = []
    for side, claim in candidates:
        if counts[claim.claim_id] == 1:
            claims.append(claim)
        else:
            unresolved.append(UnresolvedIssue(side=side, claim_id=claim.claim_id, reason="round 1: duplicate claim ID"))
    return tuple(claims)


def _refetch_projection(
    openings: dict[DebateSide, DebateSpeech],
    projection: EvidenceProjection,
    refetch: Callable[[tuple[RefetchRequest, ...], EvidenceProjection], EvidenceProjection | None] | None,
    unresolved: list[UnresolvedIssue],
) -> EvidenceProjection:
    requests = []
    for side, speech in openings.items():
        if isinstance(speech.refetch, RefetchRequest):
            requests.append(speech.refetch)
        elif speech.refetch is not None:
            unresolved.append(UnresolvedIssue(side=side, reason="round 1: invalid refetch request"))
    if not requests:
        return projection

    try:
        updated = refetch(tuple(requests), projection) if refetch is not None else None
    except (LookupError, OSError, ValueError):
        updated = None
    if updated is None:
        unresolved.append(UnresolvedIssue(reason="between rounds: shared refetch unavailable"))
    elif (
        not isinstance(updated, EvidenceProjection)
        or updated.as_of != projection.as_of
        or updated.version <= projection.version
        or updated.snapshot_id == projection.snapshot_id
    ):
        unresolved.append(UnresolvedIssue(reason="between rounds: invalid successor projection"))
    else:
        return updated
    return projection


def _seal_rebuttals(
    speeches: dict[DebateSide, DebateSpeech],
    projection: EvidenceProjection,
    opponents: dict[DebateSide, tuple[Claim, ...]],
    unresolved: list[UnresolvedIssue],
) -> tuple[Rebuttal, ...]:
    evidence_ids = {record.evidence_id for record in projection.records}
    accepted = []
    for side, claims in opponents.items():
        targets = {claim.claim_id for claim in claims}
        answered: set[str] = set()
        speech = speeches.get(side, DebateSpeech())
        for claim in speech.claims:
            unresolved.append(UnresolvedIssue(side=side, claim_id=claim.claim_id, reason="round 2: new claim rejected"))
        for rebuttal in speech.rebuttals:
            target = rebuttal.target_claim_id
            if not isinstance(target, str):
                unresolved.append(UnresolvedIssue(side=side, reason="round 2: invalid target claim ID"))
                continue
            if rebuttal.side is not side:
                reason = "wrong rebuttal side"
            elif target not in targets:
                reason = "target is not a sealed opponent claim"
            elif not evidence_ids.issuperset(rebuttal.evidence_ids):
                reason = "rebuttal cites evidence outside the projection"
            else:
                accepted.append(rebuttal)
                answered.add(target)
                continue
            unresolved.append(UnresolvedIssue(side=side, claim_id=target, reason=f"round 2: {reason}"))
        for claim in claims:
            if claim.claim_id not in answered:
                unresolved.append(UnresolvedIssue(side=side, claim_id=claim.claim_id, reason="round 2: claim unanswered"))
    return tuple(accepted)
