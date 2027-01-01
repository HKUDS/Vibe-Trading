"""The role catalog exposes the configured model identity without reading secrets."""
import json
from types import SimpleNamespace

from src.tools.desk_tool import RunDeskTool


def test_roles_discloses_exact_configured_id_without_credentials(monkeypatch):
    class PublicConfig:
        langchain_provider = "openai"
        langchain_model_name = "doubao-seed-2-1-pro-260915"
        @property
        def openai_api_key(self):
            raise AssertionError("roles must not inspect credentials")
    tuning = SimpleNamespace(subagent_timeout=300, subagent_max_iter=50)
    monkeypatch.setattr("src.config.accessor.get_env_config", lambda: SimpleNamespace(
        llm=PublicConfig(), agent_tuning=tuning))
    response=json.loads(RunDeskTool().execute(action="roles"))
    assert response["configured_execution"] == dict(provider="openai",model_name="doubao-seed-2-1-pro-260915")
    assert "not a display name" in response["model_instructions"]
    assert not {"api_key","base_url","token","credentials"}.intersection(response["configured_execution"])
    scope = response["comparison_scope"]
    assert scope["worker_timeout_cap_seconds"] == 300
    assert scope["worker_default_iterations"] == 50
    tuning.subagent_timeout = 0
    assert json.loads(RunDeskTool().execute(action="roles"))["comparison_scope"]["worker_timeout_cap_seconds"] is None
