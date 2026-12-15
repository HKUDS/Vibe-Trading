import pytest

from src.run_store.models import SwarmTask, SwarmAgentSpec
from src.run_store.task_store import validate_dag


@pytest.mark.parametrize("binding", [
    {}, {"task": "s"}, {"task": "s", "kinds": ["facts"]}, {"task": "", "kinds": ["observation"]},
    {"task": "s", "files": "../secret"}, {"task": "s", "files": ["/etc/hosts"]},
    {"task": "s", "files": ["../x"]}, {"task": "s", "files": ["a/../x"]}, {"task": "s", "files": [42]},
    {"task": "s", "kinds": ["observation"], "summary": True},
    {"task": "s", "files": [{"path": "metrics.json"}]},
    {"task": "s", "files": [{"path": "metrics.json", "pointer": "/x", "copy_to": "copy.json"}]},
    {"task": "s", "files": [{"path": "metrics.json", "copy_to": "../metrics.json"}]},
    {"task": "s", "files": [{"path": "metrics.json", "copy_to": "thread.jsonl"}]},
    {"task": "s", "files": [{"path": "metrics.json", "copy_to": "upstream/audit.json"}]},
    {"task": "s", "files": [{"path": "metrics.json", "copy_to": "tool-results/x.json"}]},
    {"task": "s", "files": [{"path": "metrics.json", "execution": "yes"}]},
])
def test_invalid_selection_is_rejected(binding):
    with pytest.raises(ValueError):
        SwarmTask(id="t", agent_id="a", prompt_template="", input_from={"data": binding})


def test_selected_dependencies_and_permissions_are_not_advisory():
    source = SwarmTask(id="s", agent_id="a", prompt_template="")
    task = SwarmTask(id="t", agent_id="a", prompt_template="", tools=[],
                     input_from={"data": {"task": "s", "kinds": ["observation"]}})
    with pytest.raises(ValueError, match="not upstream"):
        validate_dag([source, task])
    task.depends_on = ["s"]
    validate_dag([source, task])
    with pytest.raises(ValueError, match="unknown task|not upstream"):
        validate_dag([task.model_copy(update={"input_from": {"data": {"task": "ghost", "kinds": ["observation"]}}})])
    agent = SwarmAgentSpec(id="a", role="Worker", system_prompt="", tools=["read_file"])
    assert task.effective_tools(agent) == []
    assert task.model_copy(update={"tools": None}).effective_tools(agent) == ["read_file"]
    task.tools = ["bash"]
    with pytest.raises(ValueError, match="subset"):
        task.effective_tools(agent)
