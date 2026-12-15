from src.run_store.models import SwarmRun

# A real pre-cache-tracking run.json shape: every SwarmRun field that existed
# before this change, and none of the new ones.
_OLD_RUN_JSON = """
{
  "id": "9f1c0a7e-4c2e-4b7a-9f1c-0a7e4c2e4b7a",
  "preset_name": "investment_committee",
  "status": "completed",
  "user_vars": {"target": "AAPL.US"},
  "agents": [
    {
      "id": "bull",
      "role": "Bull analyst",
      "system_prompt": "Argue the bull case.",
      "tools": ["get_market_data"],
      "skills": [],
      "max_iterations": 8,
      "timeout_seconds": 300,
      "model_name": null,
      "max_retries": 1
    }
  ],
  "tasks": [
    {
      "id": "t-bull",
      "agent_id": "bull",
      "prompt_template": "Argue the bull case for {target}.",
      "depends_on": [],
      "blocked_by": [],
      "input_from": {},
      "status": "completed",
      "summary": "Bull case delivered.",
      "artifacts": [],
      "error": null,
      "started_at": "2026-09-01T10:00:00+00:00",
      "completed_at": "2026-09-01T10:05:00+00:00",
      "worker_iterations": 3
    }
  ],
  "created_at": "2026-09-01T10:00:00+00:00",
  "completed_at": "2026-09-01T10:05:00+00:00",
  "final_report": "Consensus: hold.",
  "total_input_tokens": 12345,
  "total_output_tokens": 678,
  "provider": "anthropic",
  "model": "claude-x",
  "reasoning_effort": null,
  "use_responses_api": null,
  "grounding_data": null
}
"""


def test_old_run_json_deserializes_with_default_cache_fields() -> None:
    """stale_state guard: run.json files written before cache tracking must
    still load, with the new fields at honest defaults (0 / None — never a
    fabricated 'provider' label)."""
    run = SwarmRun.model_validate_json(_OLD_RUN_JSON)
    assert run.total_input_tokens == 12345
    assert run.total_output_tokens == 678
    assert run.cache_read_tokens == 0
    assert run.cache_creation_tokens == 0
    assert run.token_source is None
