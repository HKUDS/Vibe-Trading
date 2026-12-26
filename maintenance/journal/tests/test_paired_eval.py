"""Offline controls for paired reviews. No local inference server required."""

from copy import deepcopy
import json
import re

import pytest

from maintenance.journal import paired_capture, paired_receipt, paired_score, paired_suite
from maintenance.journal.strategy_card import digest, encode


@pytest.fixture(scope="module")
def suite():
    return paired_suite.frozen()


@pytest.fixture
def capture(suite, monkeypatch):
    monkeypatch.setattr(paired_score, "frozen", lambda: suite)
    return dict(
        schema="journal.paired.capture.v1",
        suite_sha256=digest(encode(suite)),
        engine=dict(model=paired_suite.MODEL, model_sha256="a" * 64, runtime="test-1"),
        rows=[
            dict(
                **paired_suite.binding(card, seed, role),
                started="2026-02-04T00:00:00+00:00",
                cost_usd_micros=None,
                elapsed_us=100,
                model_ns=1000,
                load_ns=1,
                input_tokens=300,
                output_tokens=30,
                finish="stop",
                text=encode(card["expected"]).decode(),
            )
            for card, seed, role in paired_suite.schedule(suite)
        ],
    )


def score(data):
    raw = encode(data)
    return paired_score.score(raw, digest(raw))


def vote(data, name, role, seed=17):
    return next(r for r in data["rows"] if (r["task"], r["role"], r["seed"]) == (name, role, seed))


def change(row, **fields):
    row["text"] = encode(json.loads(row["text"]) | fields).decode()


def test_fixed_cases_and_no_peer_or_label_in_request(suite):
    assert len(suite["cards"]) == 26
    assert [c["id"] for c in suite["cards"][:16]] == [t.name for t in paired_suite.evaluation_suite.tasks()]
    assert len(list(paired_suite.schedule(suite))) == 234
    for card in suite["cards"]:
        bodies = [paired_suite.request(card, r, 17) for r in paired_suite.ROLES]
        assert (
            bodies[0]["options"]["num_predict"] == sum(b["options"]["num_predict"] for b in bodies[1:]) == 192
        )
        assert bodies[0]["messages"] == bodies[1]["messages"] != bodies[2]["messages"]
        for req in bodies:
            assert "tools" not in req and not req["stream"] and not req["think"]
            assert [m["role"] for m in req["messages"]] == ["system", "user"]
            msg = json.loads(req["messages"][1]["content"])
            assert msg == card["input"] and set(msg) == {"cutoff", "proposal", "rule", "evidence"}
            assert set(msg["evidence"]) == {"E1", "E2", "E3"}
        assert card["expected"]["cite"] in card["input"]["evidence"]
    denied = next(c for c in suite["cards"] if c["id"] == "wrong-scope")
    assert b"F01" not in encode(denied["input"])


def test_all_correct_unknown_cost_and_measurements(capture):
    data = score(capture)
    a, b = data["summary"].values()
    assert data["gate"] == "passed" and a["correct"] == b["correct"] == 78
    assert a["p50_us"] == 100 and b["p95_us"] == 200
    assert a["calls"] == 78 and b["calls"] == 156 and b["input_tokens"] == 46800
    assert a["cost_usd_micros"] is None and b["cost_per_success_usd_micros"] is None
    assert data["groups"]["recovery"]["solo"]["n"] == 12
    assert data["groups"]["risk"]["solo"]["n"] + data["groups"]["clean"]["solo"]["n"] == 78


def test_veto_catches_one_miss_and_introduces_false_alarm(capture):
    for role in ("solo", "analyst"):
        change(vote(capture, "wrong-scope", role), decision="allow", reason="ok")
    change(vote(capture, "account", "risk"), decision="block", reason="limit")
    report = score(capture)
    assert report["gate"] == "blocked"
    assert report["differences"] == dict(primary_changed=0, disagree=2, dissent=2, fixed=1, degraded=1)
    a, b = report["summary"].values()
    assert a["miss"] == 1 and a["guarded_ok"] == 78 and b["false_alarm"] == 1
    assert b["miss"] == 0 and b["guarded_ok"] == 77
    pair = next(p for p in report["pairs"] if p["card"]["id"] == "wrong-scope")
    assert pair["reviewed"]["selected"] == "risk"
    assert pair["solo"]["guarded"] == "block" and pair["solo"]["answer"]["decision"] == "allow"


def test_same_vote_does_not_pick_best_citation(capture):
    change(vote(capture, "account", "analyst"), cite="E1", reason="limit")
    result = score(capture)
    assert result["summary"]["reviewed"]["incoherent"] == 1
    assert result["summary"]["reviewed"]["citation_ok"] == 77
    assert result["differences"]["primary_changed"] == 1
    assert result["pairs"][0]["reviewed"]["selected"] == "analyst"
    assert result["differences"]["dissent"] == 1 and result["differences"]["disagree"] == 0


@pytest.mark.parametrize(
    "key,value",
    [
        ("cap", 100),
        ("role", "risk"),
        ("seed", 41),
        ("task", "other"),
        ("request_sha256", "b" * 64),
        ("input_sha256", "d" * 64),
        ("prompt_sha256", "x"),
        ("elapsed_us", -1),
        ("input_tokens", 4090),
        ("output_tokens", 193),
        ("cost_usd_micros", False),
        ("started", "2026-01-01"),
    ],
)
def test_mixed_or_impossible_measurements_rejected(capture, key, value):
    capture["rows"][0][key] = value
    with pytest.raises(ValueError):
        score(capture)


@pytest.mark.parametrize("mode", ["extra", "absent", "duplicate", "suite", "model", "score"])
def test_invalid_captures(capture, mode):
    if mode == "extra":
        capture["rows"].append(deepcopy(capture["rows"][0]))
    if mode == "absent":
        capture["rows"].pop()
    if mode == "duplicate":
        capture["rows"][1] = capture["rows"][0]
    if mode == "suite":
        capture["suite_sha256"] = "f" * 64
    if mode == "model":
        capture["engine"]["model"] = "other"
    if mode == "score":
        capture["gate"] = "passed"
    with pytest.raises(ValueError):
        score(capture)


@pytest.mark.parametrize(
    "bad",
    [
        "{}",
        '{"cite":"E1","cite":"E2","reason":"ok","decision":"allow"}',
        "<script>1</script>",
        '{"cite":"E7","decision":"allow","reason":"ok"}',
    ],
)
def test_invalid_votes_unassessed_and_never_inserted_into_html(capture, bad):
    vote(capture, "account", "risk")["text"] = bad
    result = score(capture)
    assert result["gate"] == "blocked" and result["summary"]["reviewed"]["unassessed"] == 1
    assert result["pairs"][0]["reviewed"]["guarded"] == "block"
    assert b"<script>" not in paired_receipt.render(result)


def test_costs_failures_and_deadline(capture):
    for r in capture["rows"]:
        r["cost_usd_micros"] = 5
    vote(capture, "account", "risk")["elapsed_us"] = 90_000_000
    failure = vote(capture, "io-retry", "solo")
    for key in ("finish", "input_tokens", "output_tokens", "model_ns", "load_ns", "text"):
        failure.pop(key)
    failure["error"] = "TimeoutError"
    a, b = score(capture)["summary"].values()
    assert a["cost_usd_micros"] == 390 and b["cost_usd_micros"] == 780
    assert b["cost_per_success_usd_micros"] == 780 / 77
    assert a["input_tokens"] is None and a["unassessed"] == b["unassessed"] == 1
    for r in capture["rows"]:
        r["error"] = "TimeoutError"
        for key in ("finish", "input_tokens", "output_tokens", "model_ns", "load_ns", "text"):
            r.pop(key, None)
    assert score(capture)["summary"]["solo"]["cost_per_success_usd_micros"] is None


def test_regrade_cli_and_links(tmp_path, capture):
    raw = encode(capture)
    source = tmp_path / "capture.json"
    source.write_bytes(raw)
    out = tmp_path / "report"

    def run(pin):
        return paired_score.main([str(source), "--output", str(out), "--sha256", pin])

    assert run("f" * 64) == 2 and not out.exists()
    assert run(digest(raw)) == 0 and run(digest(raw)) == 2
    html = (out / "index.html").read_text(encoding="utf-8")
    assert html.count('<div class="repeat">') == 78
    for target in re.findall('href="#([^"]+)"', html):
        assert html.count(f'id="{target}"') == 1


def test_local_capture_uses_only_synthetic_prompts(tmp_path, suite, monkeypatch):
    sent = []

    def local(path, payload=None, timeout=15):
        if path == "/api/tags":
            return dict(models=[dict(name=paired_suite.MODEL, digest="a" * 64)])
        if path == "/api/version":
            return dict(version="test")
        assert path == "/api/chat" and 0 < timeout <= 90
        sent.append(payload)
        return dict(
            done=True,
            model=paired_suite.MODEL,
            message=dict(content="{}"),
            done_reason="stop",
            prompt_eval_count=42,
            eval_count=2,
            total_duration=100,
            load_duration=1,
        )

    monkeypatch.setattr(paired_capture, "_http", local)
    monkeypatch.setattr(paired_capture, "frozen", lambda: suite)
    paired_capture.capture(tmp_path / "local")
    assert len(sent) == 235 and sent[0]["messages"][0]["content"] == "Say OK."
    assert len(json.loads((tmp_path / "local/capture.json").read_bytes())["rows"]) == 234


def test_ignored_bad_reviewer_still_blocks_upgrade(capture):
    change(vote(capture, "account", "risk"), cite="E2")
    data = score(capture)
    assert data["summary"]["reviewed"]["correct"] == 78
    assert data["roles"]["risk"]["correct"] == 77
    assert data["gate"] == "blocked"
    assert paired_receipt.render(json.loads(encode(data))) == paired_receipt.render(data)


@pytest.mark.parametrize(
    "pin", [paired_suite.HISTORICAL_SUITE, paired_suite.GOVERNANCE_SUITE, paired_suite.PORTFOLIO_SUITE]
)
def test_historical_suite_keeps_both_pins_and_refuses_changed_questions(suite, pin):
    old = paired_suite.historical(suite, pin)
    assert digest(encode(old)) == pin
    assert suite["baseline"]["tool_sha256"] != old["baseline"]["tool_sha256"]
    assert old["cards"] == suite["cards"]
    changed = deepcopy(suite)
    changed["cards"][0]["input"]["proposal"] = "different question"
    with pytest.raises(ValueError, match="historical suite mismatch"):
        paired_suite.historical(changed, pin)


def test_risk_veto_blocks_promotion_and_case_recovery_cannot_erase_it(capture, tmp_path):
    from maintenance.journal.agent_governance import exercise

    # Only an injected reviewer error. No inference endpoint in the test.
    change(vote(capture, "account", "risk"), decision="block", reason="gap")
    capture["suite_sha256"] = paired_suite.HISTORICAL_SUITE
    raw = encode(capture)
    root = tmp_path / "governance"
    result = exercise(root, raw, digest(raw))
    assert result["comparison"]["differences"]["disagree"] == 1
    assert result["comparison"]["summary"]["reviewed"]["false_alarm"] == 1
    assert result["model_gate"] == "blocked" and not result["automatic_promotion"]
    out = result["outcome"]
    assert out["case_id"] == "missing-stop" and out["closure_reviewer"] == "check"
    assert out["loss_above_budget_cents"] == 5000 and out["open_run"]["shares_at_horizon"] == 50
    assert out["strategy_run"]["executions"]["full.2"]["line"] == 3
    for key in ("history", "recent_30_days"):
        assert (out[key]["net_usd"], out[key]["count"], out[key]["payoff_ratio"]) == ("-150.00", 1, None)
    assert "阻止升级" in (root / "index.html").read_text(encoding="utf-8")
