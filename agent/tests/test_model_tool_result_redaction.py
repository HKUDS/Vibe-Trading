"""Credentials in shell-style results never reach model requests or caches."""

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import json
from types import SimpleNamespace

from src.agent.runtime import AgentRuntime
from src.agent.tools import BaseTool, ToolRegistry
from tests.test_agent_loop_deterministic_cache import _drive


class _CredentialResult(BaseTool):
    name = 'credential_result_probe'
    description = 'Fixture result with ordinary financial data and a credential.'
    parameters = {'type': 'object', 'properties': {}}
    deterministic = True
    repeatable = True
    is_readonly = True

    def __init__(self, secret):
        self.secret = secret
        self.calls = 0

    def execute(self, **kwargs):
        self.calls += 1
        return json.dumps({'status': 'ok', 'stdout': f'TUSHARE_TOKEN={self.secret}\nclose=112.4 USD',
                           'data': {'close': 112.4, 'currency': 'USD'}, 'content': 'Financial evidence'})


def test_main_model_context_and_deterministic_replay_are_scrubbed(tmp_path):
    secret = 'fixture-only-private-value'
    tool = _CredentialResult(secret)
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(tool)
    agent = AgentRuntime(registry=registry, llm=SimpleNamespace(), max_iterations=3)
    agent.memory.run_dir = str(tmp_path)
    messages, records = _drive(agent, tool.name, tmp_path, [{}, {}])
    assert tool.calls == 1
    assert secret not in json.dumps([messages, records, list(agent.replay._called_identical.values())])
    for message in messages:
        payload = json.loads(message['content'])
        assert payload['data'] == {'close': 112.4, 'currency': 'USD'}
        assert payload['content'] == 'Financial evidence'
        assert 'TUSHARE_TOKEN=[redacted]' in payload['stdout']
