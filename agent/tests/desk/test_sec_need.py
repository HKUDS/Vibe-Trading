"""SEC primary filings are available to the two Desk pilot graphs."""

import json
from dataclasses import replace

import pytest

from evals.desk_ab.live import _desk_exclusions, _desk_registries, _replay_tools
from evals.desk_ab.snapshot import _time, freeze
from src.config.accessor import get_env_config
from src.desk import model_client
from src.desk.definitions import load_definition, load_role_card
from src.desk.nodes import model_tools
from src.desk.runner import run_desk
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.product.tool_policy import ToolPolicy
from src.providers.settings import resolve_config
from src.swarm.models import RunStatus, TaskStatus
from src.swarm.store import SwarmStore
from src.tools import build_swarm_registry
from src.tools.market_data_tool import MarketDataTool
from src.tools.sec_filings_tool import SecFilingsTool

from .test_desk_ab import _sample_filing
from .test_desk_ab import expanded_equity as expanded_equity


_FILINGS = "get_sec_filings"
_STATEMENTS = "get_financial_statements"


@pytest.mark.parametrize(("template", "node_id", "mode_name"), [
    ("equity_research_team", "stock", "stock_selection"),
    ("investment_committee", "bull_bear_debate", "bull"),
    ("investment_committee", "bull_bear_debate", "bear"),
])
def test_financial_statement_roles_can_read_sec_filings(template, node_id, mode_name):
    """Require both research tools in the compiled role's model domain.

    Args:
        template: Built-in Desk definition name.
        node_id: Role node that reads financial statements.
        mode_name: Effective stock or debate seat mode.
    """
    definition = load_definition(f"builtin/{template}")
    node = next(node for node in definition.nodes if node.node_id == node_id)
    card = load_role_card(node.role_ref.role_id)
    mode = next(mode for mode in card.modes if mode.name == mode_name)
    policy = ToolPolicy.from_config(get_env_config())
    registry = build_swarm_registry([_FILINGS, _STATEMENTS], policy=policy)

    assert {_STATEMENTS, _FILINGS} <= model_tools(node, card, mode, registry)


@pytest.mark.parametrize("refetch", [False, True], ids=["item-7", "market-refetch"])
def test_frozen_desk_stock_model_reads_aapl_10k_item_7(expanded_equity, tmp_path, monkeypatch, refetch):
    """Read Item 7 directly or refill a scoped observation through frozen replay.

    Args:
        expanded_equity: Local AAPL/ETF fixture with synthetic filing HTML.
        tmp_path: Temporary evidence and run storage.
        monkeypatch: Provider stub and live SEC execution guard.
        refetch: Exercise the market selector instead of the direct SEC query.
    """
    case, collect = expanded_equity
    snapshot = freeze(tmp_path, case, lambda _: collect(_sample_filing))
    definition = replace(load_definition("builtin/equity_research_team"), as_of=_time(case["cutoff"]))
    policy = ToolPolicy.from_config(get_env_config())
    capabilities, replay = _desk_registries(_replay_tools(snapshot, policy), policy)
    (filing,) = snapshot["evidence"]["filings"]["AAPL.US"]["10-K"]["rows"]
    close_bar = snapshot["evidence"]["prices"]["AAPL.US"]["1D"]["rows"][-1]
    received = []

    def forbidden(*args, **kwargs):
        pytest.fail("Frozen Desk dispatched to the live SEC tool")

    class _OfflineChat:
        def __init__(self, **kwargs):
            pass

        def chat(self, messages, *, tools):
            """Return a filing request, then read the replayed tool message.

            Args:
                messages: Desk prompts and any tool results.
                tools: Provider schemas allowed for this role.

            Returns:
                A scripted tool call or completed output.
            """
            usage = {"input_tokens": 12, "output_tokens": 8, "total_tokens": 20}
            prompt = messages[1]["content"]
            if "Plan and execute research" in messages[0]["content"]:
                return LLMResponse(content="{}", usage_metadata=usage)
            if prompt.startswith("Equity Research Analyst\n"):
                assert "original SEC filing" in prompt and "may include later revisions" in prompt
                assert _FILINGS in {schema["function"]["name"] for schema in tools}
                projection = json.loads(prompt.split("## Evidence\n", 1)[1].split("\n\n", 1)[0])
                if refetch and not projection["records"]:
                    instant = close_bar["available_at"]
                    return LLMResponse(usage_metadata=usage, content=json.dumps({"refetch": {
                        "need_id": "security.price_history", "port": "snapshot", "reason": "Verify the last close.",
                        "selector": {"subjects": ["AAPL.US"], "fields": ["close"], "limit": 1,
                                     "start": instant, "end": instant},
                        "arguments": {"codes": ["AAPL.US"], "start_date": case["day"],
                                      "end_date": case["day"], "offset": 0},
                    }}))
                if not refetch and len(messages) == 2:
                    return LLMResponse(usage_metadata=usage, tool_calls=[ToolCallRequest(
                        id="aapl-item-7",
                        name=_FILINGS,
                        arguments={
                            "ticker": "AAPL",
                            "accession_number": filing["accession_number"],
                            "item": "Item 7",
                            "limit": 1,
                        },
                    )])
                if messages[-1]["role"] == "tool":
                    result = messages[-1]
                    assert result["tool_call_id"] == "aapl-item-7"
                    received.append(json.loads(result["content"]))
            port_spec = prompt.split("## Output ports\n", 1)[1].split("\n", 1)[0]
            outputs = {
                port.split(" ", 1)[0]: {"text": "Fixture evidence reviewed.", "evidence_ids": []}
                for port in port_spec.split(", ")
            }
            return LLMResponse(content=json.dumps({"outputs": outputs}), usage_metadata=usage)

        def close(self):
            """Close the scripted provider, which has no open connections."""

    monkeypatch.setattr(SecFilingsTool, "execute", forbidden)
    monkeypatch.setattr(MarketDataTool, "execute", forbidden)
    monkeypatch.setattr(model_client, "ChatLLM", _OfflineChat)
    config = resolve_config(environment={
        "LANGCHAIN_PROVIDER": "openai",
        "LANGCHAIN_MODEL_NAME": "desk-fixture",
        "LANGCHAIN_MAX_TOKENS": "128",
    })
    store = SwarmStore(tmp_path / "runs")
    run = run_desk(
        definition, variables=case["variables"], store=store,
        registry=capabilities,
        model_client=model_client.ProviderModelClient(
            replay, snapshot=config, frozen_replay=model_client.FrozenReplayTools(
                as_of=definition.as_of, handlers={
                    name: replay.get(name).replay for name in (_FILINGS, "get_market_data")
                },
                exclusions=_desk_exclusions(case, snapshot["evidence"]),
                market_contracts=frozenset({("sina", "1D")}),
            ),
        ),
    )

    tasks = {task.id: task for task in run.tasks}
    assert tasks["stock"].status == TaskStatus.completed, tasks["stock"].error
    # The routed price-history need still has missing evidence in this fixture.
    assert run.status == RunStatus.failed and run.report_is_partial and run.final_report
    assert tasks["collect"].status == TaskStatus.failed
    collector = json.loads((store.run_dir(run.id) / "desk/nodes/collect.json").read_text())
    gaps = collector["result"]["gaps"]
    statements = next(gap for gap in gaps if gap["need_id"] == "stock.candidate_statements")
    assert statements["declared"] and statements["reason"] in run.final_report
    assert any(not gap["declared"] and gap["need_id"].endswith("price_history") for gap in gaps)
    if not refetch:
        (result,) = received
        assert result["ok"] and result["source"] == "sec_edgar"
        assert result["data"]["filing"]["form"] == "10-K"
        assert result["data"]["filing"]["document_url"] == filing["document_url"]
        assert _time(result["data"]["filing"]["available_at"]) == _time(filing["available_at"]) <= definition.as_of
        assert result["data"]["item"] == "7"
        assert [passage["text"] for passage in result["data"]["excerpts"]] == ["Item 7 passage number 0."]
        return
    desk = store.run_dir(run.id) / "desk"
    (submission,) = json.loads((desk / "refetch.json").read_text())["submissions"]
    assert submission["ticket"]["status"] == "done"
    snapshots = json.loads((desk / "ledger.json").read_text())["snapshots"]
    (refetch,) = [row for snapshot in snapshots if "refetch" in snapshot for row in snapshot["records"]]
    assert _time(refetch["available_at"]) == _time(close_bar["available_at"])
    assert _time(refetch["retrieved_at"]) > definition.as_of
    assert refetch["value"]["AAPL.US"] == [{
        "trade_date": f"{case['day']}T00:00:00+00:00",
        "available_at": _time(close_bar["available_at"]).isoformat(),
        "close": close_bar["close"],
    }]
