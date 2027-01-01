"""Repeated transcript deliveries retain first arrival, history and alert identity."""

from copy import deepcopy
from hashlib import sha256
import pytest

from src.projects.thesis_case import write
from src.projects import outlook


def test_later_duplicate_receipt_is_not_a_new_segment_or_alert(store, project):
    idea = store.create_idea(
        project.project_id,
        kind="hypothesis",
        title="incremental transcript",
        instruments=["MSFT.US"],
        source="user",
        universe="US",
    )
    p = dict(
        event="Q3 call",
        occurred=None,
        occurred_date="2025-04-30",
        published=None,
        retrieved="2026-09-08T12:00:00.123456+00:00",
        revision="final-local-1",
        speaker="CFO",
        role="management",
        locator="paragraph-1",
        source="authorized local original",
        source_file="uploads/original-call.txt",
        excerpt="Revenue guidance is 2 to 3.",
        quote="Revenue guidance is 2 to 3.",
        status="final",
    )
    d = dict(instrument="MSFT.US", event="Q3 call", as_of="2026-09-08T12:00:01+00:00", passages=[p])
    first = write(store, idea, dict(schema="call-stream/v1", input=deepcopy(d)), "user")
    assert len(first["document"]["result"]["alerts"]) == 1
    later = dict(
        d,
        previous=first["revision"],
        as_of="2026-09-08T12:05:01+00:00",
        passages=[dict(p, retrieved="2026-09-08T12:05:00.654321+00:00")],
    )
    second = write(store, idea, dict(schema="call-stream/v1", input=deepcopy(later)), "user")
    result = second["document"]["result"]
    assert result["added"] == 0 and result["alerts"] == []
    assert len(result["history"]) == len(result["rows"]) == 1
    assert result["history"][0]["retrieved"] == p["retrieved"]
    assert result["history"][0]["source_file"] == "uploads/original-call.txt"
    assert result["history"][0]["alert"] == first["document"]["result"]["alerts"][0]
    changed = dict(
        later, passages=[dict(later["passages"][0], excerpt="Different content.", quote="Different content.")]
    )
    with pytest.raises(ValueError, match="conflicting transcript revision"):
        write(store, idea, dict(schema="call-stream/v1", input=changed), "user")
    earlier = dict(later, passages=[dict(p, retrieved="2026-09-08T11:59:59+00:00")])
    with pytest.raises(ValueError, match="precedes its first recorded arrival"):
        write(store, idea, dict(schema="call-stream/v1", input=earlier), "user")


def test_repeated_current_run_proof_must_still_verify_unchanged_text(store, project):
    idea = store.create_idea(
        project.project_id,
        kind="hypothesis",
        title="source proof receipt",
        instruments=["MSFT.US"],
        source="user",
        universe="US",
    )
    quote = "Revenue guidance is 2 to 3."
    url = "https://issuer.example/original"
    snapshot = sha256((url + "\0" + quote).encode()).hexdigest()
    refs = ["a" * 64, "b" * 64]
    proofs = {ref: dict(url=url, content=quote, snapshot=snapshot) for ref in refs}
    token = outlook._READER_PROOFS.set(proofs)
    try:
        p = dict(
            event="call",
            occurred="2026-09-08T10:00:00Z",
            published="2026-09-08T11:00:00Z",
            retrieved="2026-09-08T12:00:00Z",
            revision="final",
            speaker="CFO",
            role="management",
            locator="paragraph-1",
            source=url,
            quote=quote,
            excerpt=quote,
            status="final",
            reader_snapshot=refs[0],
        )
        d = dict(instrument="MSFT.US", event="call", as_of="2026-09-08T12:10:00Z", passages=[p])
        first = write(store, idea, dict(schema="call-stream/v1", input=deepcopy(d)), "user")
        later = dict(
            d, previous=first["revision"], passages=[dict(p, retrieved="2026-09-08T12:05:00Z", reader_snapshot=refs[1])]
        )
        result = write(store, idea, dict(schema="call-stream/v1", input=deepcopy(later)), "user")["document"]["result"]
        assert result["added"] == 0 and result["alerts"] == []
        assert result["history"][0]["reader_snapshot"] == refs[0]
        assert result["history"][0]["reader_check"] == "verified"
        bad = dict(later, passages=[dict(later["passages"][0], reader_snapshot="c" * 64)])
        with pytest.raises(ValueError, match="conflicting transcript revision"):
            write(store, idea, dict(schema="call-stream/v1", input=bad), "user")
    finally:
        outlook._READER_PROOFS.reset(token)
