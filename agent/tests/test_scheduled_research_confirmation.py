from __future__ import annotations

import asyncio
import json
from pathlib import Path

from src.channels.bus.events import DeliveryReceipt
from src.channels.targets import DeliveryTarget
from src.scheduled_research.executor import ScheduledResearchExecutor
from src.scheduled_research.models import (
    DeliveryStatus,
    JobStatus,
    ScheduledResearchJob,
)
from src.scheduled_research.store import ScheduledResearchJobStore
from src.scheduled_research.service import build_job_from_draft, public_job
from src.tools.scheduled_research_tool import ScheduledResearchTool


def _draft() -> dict:
    return {
        "title": "Morning scan",
        "source": {"kind": "prompt", "prompt": "Summarize the market."},
        "schedule": {"expression": "60000", "timezone": "Asia/Shanghai"},
        "end_at": 2_000_000,
        "delivery": {"mode": "in_app"},
    }


def test_proposal_does_not_create_until_surface_commit_and_commit_is_idempotent(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from src.scheduled_research import proposals

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    store = ScheduledResearchJobStore(tmp_path / "jobs.json")
    monkeypatch.setattr(proposals, "default_store", lambda: store)
    monkeypatch.setattr(
        proposals,
        "scheduler_status",
        lambda: {"enabled": True, "running": True, "executable": True},
    )
    monkeypatch.setattr("src.scheduled_research.service.time.time", lambda: 1_000)
    monkeypatch.setattr("src.scheduled_research.proposals.time.time", lambda: 1_000)

    result = json.loads(
        ScheduledResearchTool().execute(action="propose_create", draft=_draft())
    )
    assert result["type"] == "scheduled_research.proposal"
    assert result["status"] == "pending"
    assert store.load() == {}

    first = proposals.commit_proposal(result["proposal_id"])
    second = proposals.commit_proposal(result["proposal_id"])
    assert first == second
    assert len(store.load()) == 1
    job = next(iter(store.load().values()))
    assert job.title == "Morning scan"
    assert job.end_at == 2_000_000


def test_elapsed_end_at_expires_without_dispatch(tmp_path: Path) -> None:
    store = ScheduledResearchJobStore(tmp_path / "jobs.json")
    store.upsert(
        ScheduledResearchJob(
            id="ended",
            title="Ended",
            prompt="never run",
            schedule="60000",
            next_run_at=1_000,
            end_at=900,
        )
    )
    dispatched: list[str] = []

    async def dispatch(job: ScheduledResearchJob) -> str:
        dispatched.append(job.id)
        return "session"

    executor = ScheduledResearchExecutor(store, dispatch, enabled=False)
    asyncio.run(executor.tick(now_ms=1_001))
    assert dispatched == []
    assert store.get("ended").status is JobStatus.EXPIRED


def test_configured_delivery_keeps_raw_provider_target_out_of_public_payload(
    monkeypatch,
) -> None:
    from src.scheduled_research import service

    target = DeliveryTarget(
        ref="research-team",
        label="Research Team",
        channel="slack",
        target="raw-provider-destination",
    )
    monkeypatch.setattr(service, "resolve_delivery_target", lambda _ref: target)
    draft = _draft()
    draft["delivery"] = {"mode": "configured", "target_ref": target.ref}

    job = build_job_from_draft(draft, now_ms=1_000)
    payload = public_job(job)

    assert job.delivery_target == "raw-provider-destination"
    assert payload["delivery"]["target_ref"] == "research-team"
    assert payload["delivery"]["target_label"] == "Research Team"
    assert "raw-provider-destination" not in json.dumps(payload)


def test_provider_receipt_is_persisted_as_sent(tmp_path: Path) -> None:
    store = ScheduledResearchJobStore(tmp_path / "jobs.json")
    store.upsert(
        ScheduledResearchJob(
            id="receipt",
            prompt="run",
            schedule="60000",
            next_run_at=1_000,
            delivery_channel="feishu",
            delivery_target="opaque-provider-target",
        )
    )

    async def dispatch(_job: ScheduledResearchJob) -> str:
        return "session-1"

    async def sender(_channel: str, _target: str | None, _text: str) -> DeliveryReceipt:
        return DeliveryReceipt(status="sent", provider_message_id="om_provider_receipt")

    executor = ScheduledResearchExecutor(
        store,
        dispatch,
        enabled=False,
        now_fn=lambda: 1_000,
        briefing_reader=lambda _session: ("completed", "briefing"),
        channel_sender=sender,
    )
    asyncio.run(executor.tick(now_ms=1_000))
    delivery = store.get("receipt").delivery
    assert delivery.status is DeliveryStatus.SENT
    assert delivery.provider_message_id == "om_provider_receipt"


def test_generic_adapter_acknowledgement_is_persisted_as_accepted(
    tmp_path: Path,
) -> None:
    store = ScheduledResearchJobStore(tmp_path / "jobs.json")
    store.upsert(
        ScheduledResearchJob(
            id="accepted",
            prompt="run",
            schedule="60000",
            next_run_at=1_000,
            delivery_channel="slack",
            delivery_target="opaque-provider-target",
        )
    )

    async def dispatch(_job: ScheduledResearchJob) -> str:
        return "session-2"

    async def sender(_channel: str, _target: str | None, _text: str) -> DeliveryReceipt:
        return DeliveryReceipt(status="accepted")

    executor = ScheduledResearchExecutor(
        store,
        dispatch,
        enabled=False,
        now_fn=lambda: 1_000,
        briefing_reader=lambda _session: ("completed", "briefing"),
        channel_sender=sender,
    )
    asyncio.run(executor.tick(now_ms=1_000))
    delivery = store.get("accepted").delivery
    assert delivery.status is DeliveryStatus.ACCEPTED
    assert delivery.provider_message_id is None


def test_im_confirmation_accepts_english_and_chinese_tokens(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """"confirm"/"确认" commit and "cancel"/"取消" discard; free text passes through.

    The IM runtime's exact-match tokens must cover both spellings: the 16
    adapters serve both audiences, and a token set that only matches the
    Chinese words locks English-speaking users out of confirming.
    """
    from src.channels.bus.events import InboundMessage
    from src.channels.bus.queue import MessageBus
    from src.channels.runtime import ChannelRuntime
    from src.scheduled_research import proposals

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    store = ScheduledResearchJobStore(tmp_path / "jobs.json")
    monkeypatch.setattr(proposals, "default_store", lambda: store)
    monkeypatch.setattr(
        proposals,
        "scheduler_status",
        lambda: {"enabled": True, "running": True, "executable": True},
    )
    monkeypatch.setattr("src.scheduled_research.service.time.time", lambda: 1_000)
    monkeypatch.setattr("src.scheduled_research.proposals.time.time", lambda: 1_000)

    runtime = ChannelRuntime(
        bus=MessageBus(),
        session_service=None,
        manager=None,
        session_map_path=tmp_path / "channel_sessions.json",
    )

    def _msg(content: str) -> InboundMessage:
        return InboundMessage(
            channel="websocket", sender_id="u", chat_id="c", content=content
        )

    async def scenario() -> None:
        # Free text is never treated as a confirmation.
        assert await runtime._handle_scheduled_confirmation(_msg("sounds good"), "s-im") is False

        proposals.propose_create(_draft(), session_id="s-im")
        assert await runtime._handle_scheduled_confirmation(_msg("Confirm"), "s-im") is True
        assert len(store.load()) == 1

        proposals.propose_create(_draft(), session_id="s-im")
        assert await runtime._handle_scheduled_confirmation(_msg("cancel"), "s-im") is True
        assert len(store.load()) == 1  # discarded, not committed

        proposals.propose_create(_draft(), session_id="s-im")
        assert await runtime._handle_scheduled_confirmation(_msg("确认"), "s-im") is True
        assert len(store.load()) == 2

        proposals.propose_create(_draft(), session_id="s-im")
        assert await runtime._handle_scheduled_confirmation(_msg("取消"), "s-im") is True
        assert len(store.load()) == 2

    asyncio.run(scenario())


def test_email_format_survives_human_proposal_commit(tmp_path, monkeypatch):
    from src.scheduled_research import proposals, service

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    store = ScheduledResearchJobStore(tmp_path / "jobs.json")
    monkeypatch.setattr(proposals, "default_store", lambda: store)
    monkeypatch.setattr(proposals, "scheduler_status", lambda: {"executable": True})
    monkeypatch.setattr(service.time, "time", lambda: 1000)
    monkeypatch.setattr(service, "resolve_delivery_target", lambda ref: DeliveryTarget(ref, "Research", "email", "configured@example.com"))
    draft = _draft()
    draft["delivery"] = {"mode": "configured", "target_ref": "research", "format": "pdf"}
    proposal = json.loads(ScheduledResearchTool().execute(action="propose_create", draft=draft))
    assert proposal["job"]["delivery"]["format"] == "pdf"
    assert "configured@example.com" not in json.dumps(proposal)
    assert store.load() == {}
    proposals.commit_proposal(proposal["proposal_id"])
    job = next(iter(store.load().values()))
    assert job.delivery_format == "pdf"
    assert job.delivery_target == "configured@example.com"


def test_origin_format_uses_session_destination(monkeypatch):
    from types import SimpleNamespace
    import api_server

    session = SimpleNamespace(config={"channel": "email", "channel_chat_id": "origin@example.com"})
    monkeypatch.setattr(api_server, "_get_session_service", lambda: SimpleNamespace(get_session=lambda sid: session))
    draft = _draft()
    draft["delivery"] = {"mode": "origin", "format": "html", "target": "injected@example.com"}
    job = build_job_from_draft(draft, session_id="s", now_ms=1000)
    assert job.delivery_target == "origin@example.com"
    assert public_job(job)["delivery"]["format"] == "html"
    import pytest
    session.config["channel"] = "slack"
    with pytest.raises(ValueError, match="only for email"):
        build_job_from_draft(draft, session_id="s", now_ms=1000)


def test_invalid_format_cannot_create_a_proposal(tmp_path, monkeypatch):
    import pytest
    from src.scheduled_research import service

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(service.time, "time", lambda: 1000)
    monkeypatch.setattr(service, "resolve_delivery_target", lambda ref: DeliveryTarget(ref, "Team", "slack", "raw"))
    for delivery in [
        {"mode": "in_app", "format": "pdf"},
        {"mode": "configured", "target_ref": "team", "format": "html"},
        {"mode": "in_app", "format": "rtf"},
    ]:
        draft = _draft()
        draft["delivery"] = delivery
        with pytest.raises(ValueError, match="format"):
            ScheduledResearchTool().execute(action="propose_create", draft=draft)
    assert not list(tmp_path.rglob("srp_*.json"))


def test_cli_confirmation_displays_format_and_legacy_relay_preserves_it(monkeypatch):
    from io import StringIO
    from rich.console import Console
    from cli.main import _render_scheduled_proposal
    from cli.commands.execution import _scheduled_proposal_from_tool_result
    from src.scheduled_research import proposals

    for fmt, label in [("html", "HTML"), ("pdf", "PDF"), (None, "纯文本")]:
        proposal = {"operation": "create", "job": {"title": "Research", "delivery": {"channel": "email", "format": fmt}}}
        monkeypatch.setattr(proposals, "load_proposal", lambda pid: proposal)
        recovered = _scheduled_proposal_from_tool_result({"tool": "scheduled_research", "status": "ok", "preview": json.dumps({"proposal_id": "srp_" + "a" * 32})})
        assert recovered == proposal
        output = StringIO()
        _render_scheduled_proposal(Console(file=output, width=200), recovered)
        assert f"邮件格式: {label}" in output.getvalue()
        assert "[y/N]" in output.getvalue()


def test_pending_review_control_cannot_follow_an_edited_task(tmp_path, monkeypatch):
    import pytest
    from src.scheduled_research import proposals, service

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    store = ScheduledResearchJobStore()
    monkeypatch.setattr(proposals, "default_store", lambda: store)
    monkeypatch.setattr(service, "default_store", lambda: store)
    monkeypatch.setattr(proposals, "scheduler_status", lambda: {"executable": True})
    for operation in ("pause", "resume", "cancel"):
        for field, value in (("project_id", "prj_000000000002"), ("prompt", "another"),
                             ("delivery_target", "other@example.test"), ("created_at", 777),
                             ("schedule", "90000"), ("config", {"scope": "different"})):
            job = ScheduledResearchJob(id="review", prompt="review", schedule="60000",
                                       project_id="prj_000000000001", paused=operation == "resume")
            store.upsert(job)
            proposal = (proposals.propose_cancel(job.id) if operation == "cancel"
                        else proposals.propose_control(job.id, operation))
            setattr(job, field, value)
            store.upsert(job)
            with pytest.raises(proposals.ProposalError, match="changed"):
                proposals.commit_proposal(proposal["proposal_id"])
            assert store.get(job.id).to_dict() == job.to_dict()
            assert "other@example.test" not in json.dumps(proposal)


def test_review_proposal_does_not_replace_an_existing_task(tmp_path, monkeypatch):
    import pytest
    from src.scheduled_research import proposals

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    store = ScheduledResearchJobStore()
    monkeypatch.setattr(proposals, "default_store", lambda: store)
    monkeypatch.setattr(proposals, "scheduler_status", lambda: {"executable": True})
    proposal = proposals.propose_create({**_draft(), "id": "review", "end_at": None})
    original = ScheduledResearchJob(id="review", prompt="review", schedule="60000", project_id="prj_000000000001")
    store.upsert(original)
    with pytest.raises(proposals.ProposalError, match="already exists"):
        proposals.commit_proposal(proposal["proposal_id"])
    assert store.get("review").to_dict() == original.to_dict()


def test_sqlite_retarget_between_confirmation_check_and_write_is_not_lost(tmp_path, monkeypatch):
    import pytest
    from src.scheduled_research import proposals

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    store = ScheduledResearchJobStore()
    concurrent = ScheduledResearchJobStore()
    monkeypatch.setattr(proposals, "default_store", lambda: store)
    monkeypatch.setattr(proposals, "scheduler_status", lambda: {"executable": True})
    verify = proposals._check_target

    def retarget(payload, target):
        verify(payload, target)
        changed = concurrent.get(target.id)
        changed.project_id = "prj_000000000002"
        assert concurrent.update_current(changed)

    monkeypatch.setattr(proposals, "_check_target", retarget)
    for operation in ("pause", "cancel"):
        job = ScheduledResearchJob(id="review", prompt="review", schedule="60000", project_id="prj_000000000001")
        store.upsert(job)
        preview = (proposals.propose_cancel(job.id) if operation == "cancel"
                   else proposals.propose_control(job.id, operation))
        with pytest.raises(proposals.ProposalError):
            proposals.commit_proposal(preview["proposal_id"])
        assert store.get(job.id).project_id == "prj_000000000002" and not store.get(job.id).paused


def test_proposal_cannot_replace_job_created_before_confirmation(tmp_path, monkeypatch):
    import pytest

    from src.scheduled_research import proposals

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(proposals, "scheduler_status", lambda: {"executable": True})
    draft = {**_draft(), "id": "collision", "end_at": None}
    proposal = proposals.propose_create(draft)
    store = ScheduledResearchJobStore()
    store.create(build_job_from_draft({**draft, "title": "Existing"}))
    before = store.get("collision").to_dict()
    with pytest.raises(proposals.ProposalError, match="already exists"):
        proposals.commit_proposal(proposal["proposal_id"])
    assert store.get("collision").to_dict() == before


def test_confirmation_binds_reviewed_job(tmp_path, monkeypatch):
    import pytest
    from src.scheduled_research import proposals
    from src.scheduled_research.playbooks import get_playbook

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(proposals, "scheduler_status", lambda: {"executable": True})
    store = proposals.default_store()
    for action in ("pause", "resume", "cancel"):
        def propose():
            if action == "cancel":
                return proposals.propose_cancel(action)["proposal_id"]
            return proposals.propose_control(action, action)["proposal_id"]

        store.create(get_playbook("premarket-brief").to_job(job_id=action))
        old = store.get(action)
        pending = propose()
        store.delete(action)
        replacement = get_playbook("portfolio-checkup").to_job(job_id=action)
        replacement.paused = action == "resume"
        store.create(replacement)
        before = store.get(action).to_dict()
        with pytest.raises(proposals.ProposalError, match="new proposal"):
            proposals.commit_proposal(pending)
        assert not store.delete(action, expected=old)
        assert store.get(action).to_dict() == before
        fresh = propose()
        assert proposals.commit_proposal(fresh)["status"] == "committed"
        assert proposals.commit_proposal(fresh)["status"] == "committed"
        if action == "cancel":
            assert store.get(action) is None
        else:
            assert store.get(action).paused == (action == "pause")


def test_old_or_recreated_job_requires_new_confirmation(tmp_path, monkeypatch):
    import pytest
    from src.scheduled_research import proposals
    from src.scheduled_research.playbooks import get_playbook

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(proposals, "scheduler_status", lambda: {"executable": True})
    store = proposals.default_store()
    job = get_playbook("premarket-brief").to_job(job_id="same")
    store.create(job)
    pending = proposals.propose_cancel(job.id)["proposal_id"]
    store.delete(job.id)
    store.create(job)
    with pytest.raises(proposals.ProposalError, match="new proposal"):
        proposals.commit_proposal(pending)

    legacy = proposals.propose_control(job.id, "pause")["proposal_id"]
    payload = proposals._read(legacy)
    payload.pop("job_revision")
    proposals._write(proposals._path(legacy), payload)
    with pytest.raises(proposals.ProposalError, match="new proposal"):
        proposals.commit_proposal(legacy)
    assert store.get(job.id).to_dict() == job.to_dict()


def test_pending_control_rejects_recreated_or_reverted_job(tmp_path, monkeypatch):
    import pytest
    from src.scheduled_research import proposals

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    store = proposals.default_store()
    for action in ("recreate", "revert"):
        job = ScheduledResearchJob(id=action, prompt="original", schedule="60000")
        store.create(job)
        pending = proposals.propose_control(job.id, "pause")
        if action == "recreate":
            assert store.delete(job.id)
            store.create(job)
        else:
            for prompt in ("edited", "original"):
                job.prompt = prompt
                assert store.update_current(job)
        with pytest.raises(proposals.ProposalError, match="new proposal"):
            proposals.commit_proposal(pending["proposal_id"])
        assert not store.get(job.id).paused


def test_global_pause_preserves_reviewed_cancellation_but_not_when_stopped(tmp_path, monkeypatch):
    import pytest
    from src.scheduled_research import proposals
    from src.scheduled_research.playbooks import get_playbook

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    runtime = {"enabled": True, "running": False, "paused": True, "executable": False}
    monkeypatch.setattr(proposals, "scheduler_status", lambda: runtime)
    store = proposals.default_store()
    job = get_playbook("premarket-brief").to_job(job_id="paused-cancel")
    store.create(job)
    pending = proposals.propose_cancel(job.id)["proposal_id"]
    with pytest.raises(proposals.ProposalError, match="not enabled and running"):
        proposals.commit_proposal(pending)
    runtime["running"] = True
    proposals.commit_proposal(pending)
    assert store.get(job.id) is None
