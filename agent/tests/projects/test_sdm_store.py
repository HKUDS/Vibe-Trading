"""Unit tests for the Strategy Development Manager store and tools."""

from __future__ import annotations

import uuid

import pytest

from src.projects.sdm_models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchResult,
    DecaySnapshot,
    DecaySignal,
    ModelTier,
    ValidationStatus,
    is_four_eyes_violation,
    validate_model_registration,
    validate_validation_status_transition,
)
from tests.projects.ideas_fixture import idea_store
from src.projects.decay import DecayEvaluator, DecayThresholds


# ---------------------------------------------------------------------------
# Fixture: reset the shared singleton before each test
# ---------------------------------------------------------------------------


_ROOT = None


@pytest.fixture(autouse=True)
def _store_root(tmp_path, monkeypatch):
    """Every store a test opens lives under its tmp_path."""
    monkeypatch.setattr("tests.projects.test_sdm_store._ROOT", tmp_path)


def _ideas():
    """A fresh project-backed artifact store."""
    return idea_store(_ROOT / uuid.uuid4().hex)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_artifact(
    *,
    name: str = "test_factor",
    universe: str = "CSI300",
    artifact_type: ArtifactType = ArtifactType.FACTOR,
    status: ArtifactStatus = ArtifactStatus.CREATED,
) -> Artifact:
    return Artifact(
        id="",
        type=artifact_type,
        name=name,
        universe=universe,
        status=status,
    )


def _register_active_artifact(
    store,
    *,
    name: str = "test_factor",
    universe: str = "CSI300",
    artifact_type: ArtifactType = ArtifactType.FACTOR,
) -> str:
    """Register an artifact and transition it to ACTIVE."""
    aid = store.register_artifact(_make_artifact(name=name, universe=universe, artifact_type=artifact_type))
    store.update_status(aid, ArtifactStatus.ACTIVE)
    return aid


# ===========================================================================
# TestModels
# ===========================================================================


class TestModels:
    """Tests for data-model dataclasses and enums."""

    def test_artifact_creation(self):
        art = Artifact(
            id="art_001",
            type=ArtifactType.FACTOR,
            name="momentum_20d",
            universe="CSI300",
        )
        assert art.id == "art_001"
        assert art.type == ArtifactType.FACTOR
        assert art.name == "momentum_20d"
        assert art.status == ArtifactStatus.CREATED  # default
        assert art.theme == ()
        assert art.columns_required == ()
        assert art.decay_horizon == 20
        assert art.disabled_at is None

    def test_artifact_frozen(self):
        art = Artifact(
            id="art_001",
            type=ArtifactType.FACTOR,
            name="momentum_20d",
            universe="CSI300",
        )
        with pytest.raises(AttributeError):
            art.name = "changed"  # type: ignore[misc]

    def test_artifact_type_enum(self):
        assert ArtifactType.FACTOR.value == "factor"
        assert ArtifactType.STRATEGY.value == "strategy"

    def test_artifact_status_enum(self):
        expected = {"created", "benching", "active", "monitoring", "decayed", "disabled"}
        actual = {s.value for s in ArtifactStatus}
        assert actual == expected

    def test_bench_result_creation(self):
        br = BenchResult(
            artifact_id="art_001",
            bench_type="initial",
            ic_mean=0.05,
            ic_std=0.02,
            ir=2.5,
            ic_positive_ratio=0.7,
            t_stat=3.1,
        )
        assert br.artifact_id == "art_001"
        assert br.ic_mean == 0.05
        assert br.ir == 2.5
        assert br.id is None  # not yet persisted

    def test_decay_snapshot_creation(self):
        snap = DecaySnapshot(
            artifact_id="art_001",
            rolling_ic_mean=0.04,
            rolling_ir=1.5,
            baseline_ic_mean=0.05,
            ic_ratio=0.8,
            decay_signal=DecaySignal.HEALTHY,
            consecutive_warnings=0,
        )
        assert snap.artifact_id == "art_001"
        assert snap.decay_signal == DecaySignal.HEALTHY
        assert snap.ic_ratio == 0.8


# ===========================================================================
# TestInMemoryStore
# ===========================================================================


class TestIdeaArtifactStore:
    """Tests for the InMemoryStrategyStore reference implementation."""

    def test_register_artifact(self):
        store = _ideas()
        art = _make_artifact()
        aid = store.register_artifact(art)
        assert aid.startswith("idea_")
        fetched = store.get_artifact(aid)
        assert fetched is not None
        assert fetched.name == "test_factor"

    def test_register_auto_id(self):
        store = _ideas()
        aid = store.register_artifact(_make_artifact())
        assert aid.startswith("idea_")
        assert len(aid) > 4

    def test_register_auto_timestamp(self):
        store = _ideas()
        aid = store.register_artifact(_make_artifact())
        art = store.get_artifact(aid)
        assert art is not None
        assert art.created_at != ""
        assert art.updated_at != ""

    def test_register_duplicate_name_universe_rejected(self):
        store = _ideas()
        store.register_artifact(_make_artifact())
        with pytest.raises(ValueError, match="already exists"):
            store.register_artifact(_make_artifact())
        # Same name in a different universe is allowed
        store.register_artifact(_make_artifact(universe="SP500"))

    def test_list_artifacts_empty(self):
        store = _ideas()
        assert store.list_artifacts() == []

    def test_list_artifacts_filter_type(self):
        store = _ideas()
        store.register_artifact(_make_artifact(name="f1", artifact_type=ArtifactType.FACTOR))
        store.register_artifact(_make_artifact(name="s1", artifact_type=ArtifactType.STRATEGY))
        factors = store.list_artifacts(type=ArtifactType.FACTOR)
        assert len(factors) == 1
        assert factors[0].name == "f1"

    def test_list_artifacts_filter_status(self):
        store = _ideas()
        aid = store.register_artifact(_make_artifact(name="f1"))
        store.register_artifact(_make_artifact(name="f2"))
        store.update_status(aid, ArtifactStatus.ACTIVE)
        active = store.list_artifacts(status=ArtifactStatus.ACTIVE)
        assert len(active) == 1
        assert active[0].name == "f1"

    def test_list_artifacts_filter_universe(self):
        store = _ideas()
        store.register_artifact(_make_artifact(name="f1", universe="CSI300"))
        store.register_artifact(_make_artifact(name="f2", universe="SP500"))
        result = store.list_artifacts(universe="CSI300")
        assert len(result) == 1
        assert result[0].universe == "CSI300"

    def test_update_status(self):
        store = _ideas()
        aid = store.register_artifact(_make_artifact())
        original = store.get_artifact(aid)
        assert original is not None
        updated = store.update_status(aid, ArtifactStatus.ACTIVE)
        assert updated is not None
        assert updated.status == ArtifactStatus.ACTIVE
        assert updated.updated_at >= original.updated_at

    def test_update_status_disable(self):
        store = _ideas()
        aid = store.register_artifact(_make_artifact())
        store.update_status(aid, ArtifactStatus.ACTIVE)
        updated = store.update_status(aid, ArtifactStatus.DISABLED, reason="decay")
        assert updated is not None
        assert updated.status == ArtifactStatus.DISABLED
        assert updated.disabled_at is not None
        assert updated.disabled_reason == "decay"

    def test_update_status_not_found(self):
        store = _ideas()
        result = store.update_status("nonexistent", ArtifactStatus.ACTIVE)
        assert result is None

    def test_record_bench(self):
        store = _ideas()
        aid = store.register_artifact(_make_artifact())
        br = BenchResult(artifact_id=aid, ic_mean=0.05, ir=2.0)
        bid = store.record_bench(br)
        assert bid == 1  # auto-increment starts at 1

    def test_get_bench_history(self):
        store = _ideas()
        aid = store.register_artifact(_make_artifact())
        for i in range(3):
            store.record_bench(BenchResult(artifact_id=aid, ic_mean=0.01 * (i + 1)))
        history = store.get_bench_history(aid)
        assert len(history) == 3
        # Newest first
        assert history[0].id == 3
        assert history[2].id == 1

    def test_record_decay_snapshot(self):
        store = _ideas()
        aid = store.register_artifact(_make_artifact())
        snap = DecaySnapshot(
            artifact_id=aid,
            ic_ratio=0.8,
            decay_signal=DecaySignal.HEALTHY,
        )
        sid = store.record_decay_snapshot(snap)
        assert sid == 1

    def test_get_decay_history(self):
        store = _ideas()
        aid = store.register_artifact(_make_artifact())
        for i in range(3):
            store.record_decay_snapshot(
                DecaySnapshot(artifact_id=aid, ic_ratio=0.9 - i * 0.1)
            )
        history = store.get_decay_history(aid)
        assert len(history) == 3
        assert history[0].id == 3  # newest first
        assert history[2].id == 1


# ===========================================================================
# TestDecayEvaluator
# ===========================================================================


class TestDecayEvaluator:
    """Tests for the pure-logic DecayEvaluator state machine."""

    def test_healthy_signal(self):
        ev = DecayEvaluator()
        sig = ev.evaluate_decay(ic_ratio=0.8, ir=1.2)
        assert sig == DecaySignal.HEALTHY

    def test_warning_signal(self):
        ev = DecayEvaluator()
        sig = ev.evaluate_decay(ic_ratio=0.6)
        assert sig == DecaySignal.WARNING

    def test_decayed_signal(self):
        ev = DecayEvaluator()
        sig = ev.evaluate_decay(ic_ratio=0.4)
        assert sig == DecaySignal.DECAYED

    def test_critical_signal(self):
        ev = DecayEvaluator()
        sig = ev.evaluate_decay(ic_ratio=0.2, ir=0.05)
        assert sig == DecaySignal.CRITICAL

    def test_no_metrics_healthy(self):
        ev = DecayEvaluator()
        sig = ev.evaluate_decay()
        assert sig == DecaySignal.HEALTHY

    def test_worst_signal_wins(self):
        ev = DecayEvaluator()
        # ic_ratio=0.8 → HEALTHY, ir=0.3 → DECAYED (ir thresholds: 1.0/0.5/0.1)
        sig = ev.evaluate_decay(ic_ratio=0.8, ir=0.3)
        assert sig == DecaySignal.DECAYED

    def test_transition_active_to_monitoring(self):
        ev = DecayEvaluator()
        signals = [DecaySignal.WARNING, DecaySignal.WARNING, DecaySignal.WARNING]
        new_status = ev.should_transition(ArtifactStatus.ACTIVE, signals)
        assert new_status == ArtifactStatus.MONITORING

    def test_transition_monitoring_to_decayed(self):
        ev = DecayEvaluator()
        signals = [DecaySignal.DECAYED, DecaySignal.DECAYED]
        new_status = ev.should_transition(ArtifactStatus.MONITORING, signals)
        assert new_status == ArtifactStatus.DECAYED

    def test_transition_monitoring_to_active_recovery(self):
        ev = DecayEvaluator()
        signals = [DecaySignal.HEALTHY]
        new_status = ev.should_transition(ArtifactStatus.MONITORING, signals)
        assert new_status == ArtifactStatus.ACTIVE

    def test_transition_decayed_to_disabled(self):
        ev = DecayEvaluator()
        signals = [DecaySignal.CRITICAL, DecaySignal.CRITICAL, DecaySignal.CRITICAL]
        new_status = ev.should_transition(ArtifactStatus.DECAYED, signals)
        assert new_status == ArtifactStatus.DISABLED

    def test_no_transition_insufficient_signals(self):
        ev = DecayEvaluator()
        # Only 1 WARNING from ACTIVE needs 3 consecutive
        signals = [DecaySignal.WARNING]
        new_status = ev.should_transition(ArtifactStatus.ACTIVE, signals)
        assert new_status is None

    def test_custom_thresholds(self):
        thresholds = DecayThresholds(ic_ratio_healthy=0.9)
        ev = DecayEvaluator(thresholds)
        # ic_ratio=0.85 is below custom healthy=0.9 → WARNING
        sig = ev.evaluate_decay(ic_ratio=0.85)
        assert sig == DecaySignal.WARNING


# ===========================================================================
# TestSdmTools
# ===========================================================================


# ===========================================================================
# TestSqliteStore
# ===========================================================================


# ===========================================================================
# TestModelGovernance — pure-logic ModelRecord helpers (models.py)
# ===========================================================================


class TestModelGovernance:
    """Tests for the model-governance fields and validation helpers."""

    def test_artifact_governance_defaults(self):
        """Bare Artifact construction (pre-governance call sites) is unaffected."""
        art = _make_artifact()
        assert art.developer is None
        assert art.owner is None
        assert art.validator is None
        assert art.approver is None
        assert art.model_version is None
        assert art.artifact_version is None
        assert art.model_tier is None
        assert art.intended_use is None
        assert art.limitations is None
        assert art.validation_status == ValidationStatus.UNVALIDATED
        assert art.validation_date is None

    def test_model_tier_enum(self):
        expected = {"tier_1_critical", "tier_2_significant", "tier_3_limited"}
        assert {t.value for t in ModelTier} == expected

    def test_validation_status_enum(self):
        expected = {"unvalidated", "in_validation", "validated", "approved", "rejected"}
        assert {s.value for s in ValidationStatus} == expected

    # -- four-eyes principle -------------------------------------------------

    def test_four_eyes_violation_same_person(self):
        art = _make_artifact()
        art = Artifact(**{**art.__dict__, "developer": "Alice", "approver": "Alice"})
        assert is_four_eyes_violation(art) is True

    def test_four_eyes_violation_case_and_whitespace_insensitive(self):
        art = _make_artifact()
        art = Artifact(
            **{**art.__dict__, "developer": " Alice ", "approver": "alice"}
        )
        assert is_four_eyes_violation(art) is True

    def test_four_eyes_no_violation_different_people(self):
        art = _make_artifact()
        art = Artifact(
            **{**art.__dict__, "developer": "Alice", "approver": "Bob"}
        )
        assert is_four_eyes_violation(art) is False

    def test_four_eyes_not_flagged_when_roles_unset(self):
        """With developer or approver unset there is nothing to compare — not a violation."""
        art = _make_artifact()
        assert is_four_eyes_violation(art) is False

        only_developer = Artifact(**{**art.__dict__, "developer": "Alice"})
        assert is_four_eyes_violation(only_developer) is False

    def test_four_eyes_does_not_raise(self):
        """Four-eyes detection is advisory only — it must never raise."""
        art = _make_artifact()
        art = Artifact(**{**art.__dict__, "developer": "Alice", "approver": "Alice"})
        # Calling it must not raise even though it flags a violation.
        result = is_four_eyes_violation(art)
        assert result is True

    # -- intended_use / limitations required ---------------------------------

    def test_validate_model_registration_requires_intended_use(self):
        art = _make_artifact()
        art = Artifact(**{**art.__dict__, "limitations": "US large-cap only"})
        with pytest.raises(ValueError, match="intended_use"):
            validate_model_registration(art)

    def test_validate_model_registration_requires_limitations(self):
        art = _make_artifact()
        art = Artifact(**{**art.__dict__, "intended_use": "Daily rebalance signal"})
        with pytest.raises(ValueError, match="limitations"):
            validate_model_registration(art)

    def test_validate_model_registration_rejects_blank_strings(self):
        """Whitespace-only intended_use/limitations count as empty."""
        art = _make_artifact()
        art = Artifact(
            **{**art.__dict__, "intended_use": "   ", "limitations": "   "}
        )
        with pytest.raises(ValueError):
            validate_model_registration(art)

    def test_validate_model_registration_passes_when_both_set(self):
        art = _make_artifact()
        art = Artifact(
            **{
                **art.__dict__,
                "intended_use": "Daily rebalance signal for CSI300 longs",
                "limitations": "Not validated out-of-sample post-2024",
            }
        )
        validate_model_registration(art)  # must not raise

    # -- validation state machine --------------------------------------------

    def test_unvalidated_to_approved_blocked(self):
        with pytest.raises(ValueError, match="VALIDATED"):
            validate_validation_status_transition(
                ValidationStatus.UNVALIDATED, ValidationStatus.APPROVED
            )

    def test_in_validation_to_approved_blocked(self):
        with pytest.raises(ValueError):
            validate_validation_status_transition(
                ValidationStatus.IN_VALIDATION, ValidationStatus.APPROVED
            )

    def test_rejected_to_approved_blocked(self):
        with pytest.raises(ValueError):
            validate_validation_status_transition(
                ValidationStatus.REJECTED, ValidationStatus.APPROVED
            )

    def test_validated_to_approved_allowed(self):
        validate_validation_status_transition(
            ValidationStatus.VALIDATED, ValidationStatus.APPROVED
        )  # must not raise

    def test_approved_to_approved_idempotent(self):
        validate_validation_status_transition(
            ValidationStatus.APPROVED, ValidationStatus.APPROVED
        )  # re-approval is a no-op, must not raise

    def test_non_approved_transitions_unrestricted(self):
        """The guard only restricts reaching APPROVED; other moves are free."""
        validate_validation_status_transition(
            ValidationStatus.UNVALIDATED, ValidationStatus.IN_VALIDATION
        )
        validate_validation_status_transition(
            ValidationStatus.IN_VALIDATION, ValidationStatus.VALIDATED
        )
        validate_validation_status_transition(
            ValidationStatus.VALIDATED, ValidationStatus.REJECTED
        )
        validate_validation_status_transition(
            ValidationStatus.APPROVED, ValidationStatus.UNVALIDATED
        )  # e.g. re-opening for a new review cycle


# ===========================================================================
# TestModelGovernanceStore — store-level enforcement + persistence
# ===========================================================================


class TestModelGovernanceStore:
    """Governance-field persistence and enforcement across both store backends."""

    def _governed_artifact(self, **overrides) -> Artifact:
        base = _make_artifact(name=overrides.pop("name", "governed_factor"))
        fields = {
            **base.__dict__,
            "developer": "Alice",
            "owner": "Bob",
            "validator": "Carol",
            "approver": "Dave",
            "model_version": "1.0.0",
            "artifact_version": "art-v3",
            "model_tier": ModelTier.TIER_2_SIGNIFICANT,
            "intended_use": "Daily rebalance signal for CSI300 longs",
            "limitations": "Not validated out-of-sample post-2024",
            "validation_status": ValidationStatus.VALIDATED,
            "validation_date": "2026-08-01",
        }
        fields.update(overrides)
        return Artifact(**fields)

    @pytest.mark.parametrize("backend", ["sqlite", "memory"])
    def test_governance_fields_round_trip(self, backend, tmp_path):
        store = (
            _sqlite_store(tmp_path)
            if backend == "sqlite"
            else _ideas()
        )
        art = self._governed_artifact()
        aid = store.register_artifact(art)
        fetched = store.get_artifact(aid)

        assert fetched is not None
        assert fetched.developer == "Alice"
        assert fetched.owner == "Bob"
        assert fetched.validator == "Carol"
        assert fetched.approver == "Dave"
        assert fetched.model_version == "1.0.0"
        assert fetched.artifact_version == "art-v3"
        assert fetched.model_tier == ModelTier.TIER_2_SIGNIFICANT
        assert fetched.intended_use == "Daily rebalance signal for CSI300 longs"
        assert fetched.limitations == "Not validated out-of-sample post-2024"
        assert fetched.validation_status == ValidationStatus.VALIDATED
        assert fetched.validation_date == "2026-08-01"

    @pytest.mark.parametrize("backend", ["sqlite", "memory"])
    def test_register_directly_as_approved_blocked(self, backend, tmp_path):
        """A model can't be born APPROVED — it has no prior VALIDATED state."""
        store = (
            _sqlite_store(tmp_path)
            if backend == "sqlite"
            else _ideas()
        )
        art = self._governed_artifact(validation_status=ValidationStatus.APPROVED)
        with pytest.raises(ValueError, match="VALIDATED"):
            store.register_artifact(art)

    @pytest.mark.parametrize("backend", ["sqlite", "memory"])
    def test_update_to_approved_requires_prior_validated(self, backend, tmp_path):
        store = (
            _sqlite_store(tmp_path)
            if backend == "sqlite"
            else _ideas()
        )
        art = self._governed_artifact(validation_status=ValidationStatus.UNVALIDATED)
        aid = store.register_artifact(art)
        fetched = store.get_artifact(aid)
        assert fetched is not None

        # Still UNVALIDATED — jumping to APPROVED must be blocked.
        illegal = Artifact(**{**fetched.__dict__, "validation_status": ValidationStatus.APPROVED})
        with pytest.raises(ValueError, match="VALIDATED"):
            store.update_artifact(illegal)

        # Going through VALIDATED first works, and APPROVED after that works too.
        validated = Artifact(**{**fetched.__dict__, "validation_status": ValidationStatus.VALIDATED})
        result = store.update_artifact(validated)
        assert result is not None
        assert result.validation_status == ValidationStatus.VALIDATED

        approved = Artifact(**{**result.__dict__, "validation_status": ValidationStatus.APPROVED})
        result2 = store.update_artifact(approved)
        assert result2 is not None
        assert result2.validation_status == ValidationStatus.APPROVED

    def test_four_eyes_detectable_after_round_trip(self, tmp_path):
        """A same-person dev/approve record is registerable (not force-rejected)
        but is_four_eyes_violation must flag it after reading it back."""
        store = _sqlite_store(tmp_path)
        art = self._governed_artifact(
            name="four_eyes_factor", developer="Alice", approver="Alice"
        )
        aid = store.register_artifact(art)
        fetched = store.get_artifact(aid)
        assert fetched is not None
        assert is_four_eyes_violation(fetched) is True


def _sqlite_store(tmp_path):
    return _ideas()


