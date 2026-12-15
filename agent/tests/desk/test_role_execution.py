"""Exercise role configuration through compilation and bounded model execution."""

from dataclasses import replace
from threading import Event
from time import monotonic, sleep

import pytest

from src.config.accessor import get_env_config
from src.desk import lead
from src.desk.contracts import Allocation, ExecutionSettings
from src.desk.definitions import load_definition_document
from src.desk.lead_budget import DeskModel, RunAccounting, RunBudget
from src.desk.model_client import _InputCalibration
from src.desk.playbook import compile_playbook
from src.product.tool_policy import ToolPolicy
from src.providers.settings import ModelOptions, ProviderConfig
from src.run_store.node import NodeStop

from .scripted_wire import ScriptedWire
from .test_lead import _answer, _await_finish, _call, _playbook, _provider, _step, _tool_message, sandbox as sandbox


@pytest.mark.parametrize('kwargs', [
    {'model_name': ''}, {'model_name': 'a\nb'}, {'max_iterations': 0}, {'max_iterations': True},
    {'max_retries': -1}, {'max_retries': True}, {'timeout_seconds': 0}, {'timeout_seconds': float('inf')},
])
def test_execution_rejects_invalid_limits(kwargs):
    with pytest.raises(ValueError, match='execution'):
        ExecutionSettings(**kwargs)


def test_definition_carries_role_execution_and_handoffs():
    document = load_definition_document('builtin/equity_research_team')
    role = next(n for n in document['nodes'] if n['node_id'] == 'stock')
    role['execution'] = {'model_name': 'other-model', 'max_iterations': 7, 'timeout_seconds': 45,
                         'max_retries': 2}
    role['tool_allowlist'] = []
    role['handoffs'] = [{'source': 'sector', 'path': 'memo.md', 'copy_to': 'inputs/memo.md', 'execution': False}]
    playbook = compile_playbook(document, {'goal': 'AAPL.US', 'market': 'US'}, 'en')
    step = next(s for s in playbook.steps if s.step_id == 'stock')
    assert step.execution == ExecutionSettings(model_name='other-model', max_iterations=7, timeout_seconds=45,
                                                max_retries=2)
    assert step.tool_allowlist == ()
    assert step.handoffs[0]['source'] == 'sector' and step.handoffs[0]['copy_to'] == 'inputs/memo.md'
    role['handoffs'][0]['source'] = 'stock'
    with pytest.raises(ValueError, match='direct'):
        compile_playbook(document, {'goal': 'AAPL.US', 'market': 'US'}, 'en')


def test_child_uses_own_model_and_iteration_deadline(sandbox, monkeypatch):
    seen = []
    iterations = []
    original = lead._DeskRuntime

    class Runtime(original):
        def __init__(self, **kwargs):
            if kwargs['llm'].model_name == 'role-model':
                iterations.append((kwargs['max_iterations'], kwargs['cancel_event'].deadline
                                   - kwargs['cancel_event'].started))
            super().__init__(**kwargs)

    monkeypatch.setattr(lead, '_DeskRuntime', Runtime)

    def script(messages, tools):
        if messages[0]['content'].startswith('You are the lead'):
            return _call('delegate', steps=['worker']) if _tool_message(messages) is None else _answer('Finished.')
        return _answer('Specialist completed.')

    _provider(monkeypatch, script, models=seen)
    step = replace(_step('worker'), execution=ExecutionSettings(model_name='role-model', max_iterations=3,
                                                               timeout_seconds=5, max_retries=1))
    view = _await_finish(sandbox, lead.start_desk_run(_playbook(step), as_of=None, budget=RunBudget()))
    assert view.status == 'complete'
    assert 'role-model' in seen and seen[0] == seen[-1] == 'scripted'
    assert iterations == [(3, 5)]


@pytest.mark.parametrize('unsent', [True, False])
def test_only_unsent_request_is_retried_and_every_request_is_accounted(monkeypatch, unsent):
    counter = []

    class Client(ScriptedWire):
        def _reply(self, messages, **kwargs):
            counter.append(1)
            if len(counter) == 1:
                error = RuntimeError('transport failure')
                error.desk_no_response = unsent
                raise error
            return _answer('retried safely')

    account = RunAccounting(RunBudget(), 100_000)
    account.reserve_steps(('worker',), remaining=1, factor=1, minimum=1)
    snapshot = ProviderConfig('openai', 'fixture', 'openai_compatible', 'https://test.invalid/v1', ModelOptions())
    model = DeskModel(ToolPolicy.from_config(get_env_config()), snapshot, account, 'worker', Allocation(), 100,
                      NodeStop(Event(), 5), lambda usage: None, evidence_label=lambda _: None,
                      input_calibration=_InputCalibration(0), provider=Client, max_retries=2)
    if unsent:
        assert model.stream_chat([{'role': 'user', 'content': 'go'}]).content == 'retried safely'
        assert len(counter) == 2
        assert account.usage()['total_tokens'] == 20
        receipts = list(account.usage()['request_ledger'].values())
        assert [r['token_source'] for r in receipts] == ['no_response', 'provider']
    else:
        with pytest.raises(Exception, match='transport failure'):
            model.stream_chat([{'role': 'user', 'content': 'go'}])
        assert len(counter) == 1
        assert account.usage()['unavailable_requests'] == 1
        assert account.usage()['charged_tokens'] > 0


def test_report_execution_settings_survive_compilation():
    document = load_definition_document('builtin/equity_research_team')
    report = next(n for n in document['nodes'] if n['kind'] == 'report')
    report['execution'] = {'model_name': 'report-model', 'max_iterations': 4}
    report['handoffs'] = [{'source': 'stock', 'path': 'memo.md', 'copy_to': 'memo.md'}]
    playbook = compile_playbook(document, {'goal': 'AAPL.US', 'market': 'US'}, 'en')
    assert playbook.lead_execution == ExecutionSettings(model_name='report-model', max_iterations=4)
    assert playbook.lead_handoffs == ({'source': 'stock', 'path': 'memo.md', 'copy_to': 'memo.md',
                                       'execution': False},)


def test_scoped_writer_cannot_overwrite_runtime_or_write_outside(tmp_path):
    import json

    from src.desk.role_execution import ScopedWriteFileTool

    workspace = tmp_path / 'worker'
    workspace.mkdir()
    roots = replace(ToolPolicy.from_config(get_env_config()).file_roots, confined_writes=workspace)
    tool = ScopedWriteFileTool(roots=roots)
    for path in ('../outside.txt', 'thread.jsonl', str(tmp_path / 'outside.txt')):
        result = json.loads(tool.execute(path=path, content='edited', run_dir=str(workspace)))
        assert result['status'] == 'error'
    assert not (tmp_path / 'outside.txt').exists()
    assert json.loads(tool.execute(path='scripts/research.py', content='print(1)',
                                   run_dir=str(workspace)))['status'] == 'ok'
    assert (workspace / 'scripts/research.py').read_text() == 'print(1)'


def test_legacy_authored_backtest_runs_in_required_sandbox(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from src.desk.compute import _execute
    from .test_compute import AS_OF, CONFIG, STRATEGY, _frozen

    from src.agent.tools import ToolRegistry
    from src.tools.backtest_tool import BacktestTool
    compute_registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    compute_registry.register(BacktestTool(roots=compute_registry.policy.file_roots))
    root = tmp_path / 'nodes/analyst/compute'
    (root / 'code').mkdir(parents=True)
    (root / 'config.json').write_text(json.dumps(CONFIG))
    peer = tmp_path / "nodes/peer/answer.md"
    peer.parent.mkdir()
    peer.write_text("private peer analysis")
    monkeypatch.setenv("TUSHARE_TOKEN", "test-only")
    isolation_check = f"""import os
from pathlib import Path
assert not os.environ.get("TUSHARE_TOKEN")
try:
    Path({str(peer)!r}).read_text()
except OSError:
    pass
else:
    raise RuntimeError("A different role is visible")
"""
    import shlex
    import sys
    from src.desk import isolated_backtest

    # Exercise the actual sandbox and child environment before starting the
    # engine, whose independent strategy validator disallows file access.
    original = isolated_backtest.sandbox_command

    def checked_launch(command, work, settings):
        probe = shlex.join([sys.executable, "-c", isolation_check])
        return original(probe + " && " + command, work, settings)

    monkeypatch.setattr(isolated_backtest, "sandbox_command", checked_launch)
    (root / 'code/signal_engine.py').write_text(STRATEGY)
    records = _frozen(SimpleNamespace(need_id='quant.price_panel'))
    raw, computation = _execute(tmp_path, 'analyst', compute_registry, 'backtest', {}, records, AS_OF,
                                backtest_limits={'enabled': True, 'timeout_seconds': 90, 'memory_limit_mb': 1024})
    result = json.loads(raw)
    assert result['status'] == 'ok', (result, (root / 'sandbox.log').read_text()[-1800:])
    assert computation is not None
    receipt = json.loads((computation.directory / 'receipt.json').read_text())
    assert receipt['isolation']['network'] is False
    assert receipt['isolation']['backend'] in {'sandbox-exec', 'bwrap', 'landlock'}
    assert receipt['outputs']['compute.py']


def test_legacy_python_output_has_verified_script_handoff(sandbox, monkeypatch):
    import json

    original = lead._build_desk_registry
    monkeypatch.setattr(lead, '_build_desk_registry',
                        lambda *args, policy: original(*args, policy=replace(policy, shell_tools_enabled=True)))
    script = 'import json\nfrom pathlib import Path\nPath("metrics.json").write_text(json.dumps({"value": 7}))\n'
    calls = []

    def reply(messages, tools):
        result = _tool_message(messages)
        if messages[0]['content'].startswith('You are the lead'):
            return _call('delegate', steps=['producer', 'reader']) if result is None else _answer('Finished.')
        objective = next(m['content'] for m in messages if m['role'] == 'user')
        if 'Assignment: producer' in objective:
            if result is None:
                return _call('write_file', path='compute.py', content=script)
            if not any(c == 'bash' for c in calls):
                calls.append('bash')
                return _call('bash', command='python compute.py')
            assert 'metrics.json' in result, result
            return _answer('Script produced metrics.json.')
        if result is None:
            return _call('read_file', path='metrics.json')
        assert '7' in result
        return _answer('Read the computed metric.')

    _provider(monkeypatch, reply)
    producer = replace(_step('producer'), tool_allowlist=('write_file', 'bash'))
    reader = replace(_step('reader', after=('producer',)), tool_allowlist=('read_file',),
                     handoffs=({'source': 'producer', 'path': 'metrics.json', 'copy_to': 'metrics.json',
                                'execution': True},))
    run_id = lead.start_desk_run(_playbook(producer, reader), as_of=None, budget=RunBudget())
    deadline = monotonic() + 90
    try:
        while monotonic() < deadline:
            events = sandbox.read_events(run_id)
            if events and events[-1].type == 'desk.finished':
                break
            sleep(0.05)
        else:
            pytest.fail('Legacy Python workflow did not complete within its integration deadline')
        view = lead.read_desk_run(run_id)
    finally:
        lead.cancel_desk_run(run_id)
    assert view.status == 'complete', view
    events = sandbox.read_events(view.run_id)
    done = [e.data for e in events if e.type == 'desk.step.finished']
    source = next(e for e in done if e['step_id'] == 'producer')
    metric = next(f for f in source['artifacts'] if f['path'] == 'metrics.json')
    assert metric['execution']['kind'] == 'tool_result'
    dest = next(e for e in done if e['step_id'] == 'reader')
    assert json.loads((sandbox.run_dir(view.run_id)/'nodes'/dest['attempt_id']/'metrics.json').read_text()) == {'value': 7}


def test_legacy_python_isolates_runtime_credentials_and_network(tmp_path, monkeypatch):
    import json

    from src.desk.script_execution import LegacyPythonTool

    work = tmp_path / 'run/nodes/worker'
    work.mkdir(parents=True)
    original = work / 'thread.jsonl'
    original.write_text('protected')
    monkeypatch.setenv('OPENAI_API_KEY', 'should-stay-outside-the-script')
    code = f'''import json,os,socket,subprocess
from pathlib import Path
checks = {{'scrubbed_env': 'OPENAI_API_KEY' not in os.environ}}
for key,operation in [
 ('runtime_read', lambda: Path({str(original)!r}).read_text()),
 ('runtime_write', lambda: Path({str(original)!r}).write_text('changed')),
 ('network', lambda: socket.socket()),
 ('subprocess', lambda: subprocess.run(['echo','unexpected']))]:
 try:
  operation()
  checks[key] = False
 except (OSError, PermissionError):
  checks[key] = True
Path('checks.json').write_text(json.dumps(checks))
'''
    (work / 'compute.py').write_text(code)
    policy = replace(ToolPolicy.from_config(get_env_config()), shell_tools_enabled=True)
    result = json.loads(LegacyPythonTool(work, policy, monotonic() + 60, 1024).execute(command='python compute.py'))
    assert result['status'] == 'ok', result
    assert all(json.loads((work / 'checks.json').read_text()).values())
    assert original.read_text() == 'protected'
    denied = replace(policy, shell_tools_enabled=False)
    assert json.loads(LegacyPythonTool(work, denied, monotonic()+60, 1024).execute(command='python compute.py'))['status'] == 'error'
