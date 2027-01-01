"""Model-visible tool surface: catalog lines, catalog tiers, skill-declared tools, size caps.

The real registry is measured in a child interpreter: ``_discover_subclasses``
walks ``BaseTool.__subclasses__()`` and caches it, so a stub tool defined by an
earlier test in the same session would otherwise be measured too (see
``test_readme_counts._keyless_agent_tool_count``).
"""

from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agent.tools import BaseTool, ToolRegistry
from src.config import accessor as config_accessor
from src.config.accessor import get_env_config
from src.product.context import tool_catalog_budget
from src.product.tool_loading import DeferredToolRegistry, loading_policy
from src.product.tool_policy import ToolPolicy
from src.session.context_budget import estimate_text_tokens

AGENT_DIR = Path(__file__).resolve().parents[1]
_CREDENTIAL_GATES = ("GILDATA_TOKEN", "FRED_API_KEY", "VIBE_TRADING_IWENCAI_KEY", "VIBE_TW_STOCK_DB")
_CJK = re.compile(r"[　-鿿가-힯＀-￯]")

# Caps measured on 2026-12-08 after the catalog_summary rewrite (design doc
# docs/design/2026-12-08_tools_progressive_disclosure.md). A cap is a ceiling on
# what the model sees before it asks for anything; raise one only with the
# measurement that justifies it, never to make a new tool fit.
SUMMARY_MAX_CHARS = 120
FULL_CATALOG_MAX_TOKENS = 4_300  # measured 4,114
FIRST_TURN_DEFINITIONS_MAX_TOKENS = 3_300  # measured 3,114 (3,225 before)
# The two definition caps were re-measured after every parameter got a
# description (134 had none): +2,006 tokens over the whole registry.
SINGLE_DEFINITION_MAX_TOKENS = 1_150  # largest 1,123 save_financial_research_artifact (1,002 before)
ALL_DEFINITIONS_MAX_TOKENS = 46_500  # measured 46,370 (44,364 before)

_DUMP = r"""
import json
from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy
from src.tools import build_registry
from src.product.tool_loading import prepare_registry, request_definitions
from src.product.resources.skills import SkillsLoader
from src.session.context_budget import estimate_text_tokens

def undocumented(schema, path=""):
    for name, prop in (schema.get("properties") or {}).items():
        if not isinstance(prop, dict):
            continue
        if not prop.get("description") and "enum" not in prop:
            yield path + name
        if prop.get("type") == "object":
            yield from undocumented(prop, f"{path}{name}.")
        items = prop.get("items")
        if isinstance(items, dict) and items.get("type") == "object":
            yield from undocumented(items, f"{path}{name}[].")

source = build_registry(policy=ToolPolicy.from_config(get_env_config()), include_shell_tools=True)
deferred = prepare_registry(source)
tools = {}
for name in source.tool_names:
    tool = source.get(name)
    tools[name] = {
        "summary": getattr(tool, "catalog_summary", None),
        "schema_tokens": estimate_text_tokens(json.dumps(tool.to_openai_schema(), ensure_ascii=False)),
        "undocumented": list(undocumented(tool.to_openai_schema()["function"].get("parameters") or {})),
    }
skills = {skill.name: skill.metadata.get("tools") for skill in SkillsLoader().skills}
print(json.dumps({
    "tools": tools,
    "skills": skills,
    "catalog_tokens": estimate_text_tokens(deferred.catalog(None)),
    "first_turn_tokens": estimate_text_tokens(json.dumps(request_definitions(deferred), ensure_ascii=False)),
    "initial": sorted(deferred.exposed_names()),
}))
"""


@functools.lru_cache(maxsize=1)
def _surface() -> dict:
    """Measure the credential-free registry in a clean interpreter.

    Returns:
        Per-tool summaries and schema sizes, skill ``tools`` lists and catalog totals.
    """
    env = dict(os.environ)
    for name in _CREDENTIAL_GATES:
        env.pop(name, None)
    env["VIBE_TRADING_TOOL_LOADING"] = "lazy"
    proc = subprocess.run(
        [sys.executable, "-c", _DUMP],
        cwd=AGENT_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestCatalogLines:
    def test_every_tool_has_one_short_english_sentence(self):
        bad = {
            name: info["summary"]
            for name, info in _surface()["tools"].items()
            if not isinstance(info["summary"], str)
            or not info["summary"].strip()
            or len(info["summary"]) > SUMMARY_MAX_CHARS
            or _CJK.search(info["summary"])
            or "\n" in info["summary"]
        }
        assert not bad, bad

    def test_no_two_tools_share_a_summary(self):
        seen: dict[str, str] = {}
        for name, info in _surface()["tools"].items():
            assert info["summary"] not in seen, (name, seen.get(info["summary"]))
            seen[info["summary"]] = name


class TestParameterDocs:
    def test_every_parameter_says_what_it_is(self):
        """A nested field without a description or enum leaves the model guessing its meaning."""
        bad = {name: info["undocumented"] for name, info in _surface()["tools"].items() if info["undocumented"]}
        assert not bad, bad


class TestSurfaceSize:
    def test_full_catalog_stays_under_its_cap(self):
        assert _surface()["catalog_tokens"] <= FULL_CATALOG_MAX_TOKENS

    def test_a_128k_window_carries_the_full_catalog(self, monkeypatch):
        monkeypatch.setenv("VIBE_TRADING_CONTEXT_WINDOW", "128000")
        monkeypatch.setattr(config_accessor, "_instance", None)
        try:
            assert _surface()["catalog_tokens"] <= tool_catalog_budget()
        finally:
            monkeypatch.delenv("VIBE_TRADING_CONTEXT_WINDOW")
            monkeypatch.setattr(config_accessor, "_instance", None)

    def test_first_turn_definitions_stay_under_their_cap(self):
        assert _surface()["first_turn_tokens"] <= FIRST_TURN_DEFINITIONS_MAX_TOKENS

    def test_no_single_definition_exceeds_its_cap(self):
        big = {n: i["schema_tokens"] for n, i in _surface()["tools"].items() if i["schema_tokens"] > SINGLE_DEFINITION_MAX_TOKENS}
        assert not big, big

    def test_all_definitions_together_stay_under_their_cap(self):
        assert sum(i["schema_tokens"] for i in _surface()["tools"].values()) <= ALL_DEFINITIONS_MAX_TOKENS


class TestSkillDeclaredTools:
    def test_every_declared_tool_is_registered_and_not_already_loaded(self):
        surface = _surface()
        registered, initial = set(surface["tools"]), set(surface["initial"])
        for skill, declared in surface["skills"].items():
            if declared is None:
                continue
            assert isinstance(declared, list) and declared, skill
            assert len(declared) == len(set(declared)), skill
            assert not set(declared) - registered, (skill, set(declared) - registered)
            assert not set(declared) & initial, (skill, set(declared) & initial)


# --------------------------------------------------------------------------- in-process mechanics


class _Tool(BaseTool):
    parameters = {"type": "object", "properties": {}}

    def __init__(self, name: str, summary: str = "", description: str = "", server: str = "") -> None:
        self.name = name
        self.catalog_summary = summary
        self.description = description or f"{name} description. Second sentence."
        if server:
            self._spec = SimpleNamespace(server_name=server)

    def execute(self, **kwargs):
        return json.dumps({"status": "ok"})


class _SkillTool(BaseTool):
    name = "load_skill"
    description = "Load a skill."
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}}

    def __init__(self, skills: dict[str, list[str]]) -> None:
        self._loader = SimpleNamespace(
            skills=[SimpleNamespace(name=n, metadata={"tools": t}) for n, t in skills.items()]
        )

    def execute(self, name: str = "", **kwargs):
        if name == "missing":
            return json.dumps({"status": "error", "error": "unknown skill"})
        return json.dumps({"status": "ok", "content": f"body of {name}"})


def _registry(external: int = 0) -> DeferredToolRegistry:
    source = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    for index in range(18):
        source.register(_Tool(f"read_observation_{index}", f"Read observation number {index} from the store."))
    source.register(_Tool("price_option", "Black-Scholes price and Greeks for one option."))
    source.register(_Tool("legacy_tool", description="Old tool without a summary. It has more text."))
    for index in range(external):
        source.register(_Tool(f"remote_{index}", f"Remote capability {index}.", server="acme"))
    source.register(_SkillTool({"options": ["price_option", "not_a_tool"], "plain": []}))
    return DeferredToolRegistry(source)


class TestCatalogTiers:
    def test_unbounded_catalog_lists_every_summary(self):
        text = _registry(external=3).catalog(None)
        assert "- price_option: Black-Scholes price and Greeks for one option." in text
        assert "- remote_2: Remote capability 2." in text

    def test_a_tool_without_summary_shows_its_first_sentence(self):
        assert "- legacy_tool: Old tool without a summary." in _registry().catalog(None)

    def test_tight_budget_lists_external_tools_by_name_first(self):
        deferred = _registry(external=3)
        full = estimate_text_tokens(deferred.catalog(None))
        text = deferred.catalog(full - 1)
        assert "- price_option: Black-Scholes" in text
        assert "- remote_0\n" in text + "\n" and "Remote capability" not in text

    def test_tighter_budget_lists_each_server_on_one_line_by_short_name(self):
        deferred = _registry(external=40)
        builtin_summaries = estimate_text_tokens(deferred.catalog(None)) // 2
        text = deferred.catalog(builtin_summaries)
        line = next(row for row in text.splitlines() if "MCP server acme" in row)
        assert "40 tools" in line and "names start with remote_" in line
        assert "0, 1, 2" in line and "- remote_0\n" not in text + "\n"

    def test_a_server_line_is_capped_and_counts_what_it_leaves_out(self, monkeypatch):
        policy = dict(loading_policy(), server_names_chars=10)
        monkeypatch.setattr("src.product.tool_loading.loading_policy", lambda: policy)
        line = next(row for row in _registry(external=40).catalog(1).splitlines() if "MCP server acme" in row)
        assert "and 36 more" in line, line

    def test_a_budget_below_names_only_still_lists_every_builtin_name(self):
        deferred = _registry(external=5)
        text = deferred.catalog(1)
        for index in range(18):
            assert f"- read_observation_{index}\n" in text + "\n"
        assert "MCP server acme, 5 tools" in text

    def test_load_tools_is_never_in_its_own_catalog(self):
        assert "- load_tools" not in _registry().catalog(None)


class TestSearch:
    def test_query_ranks_name_and_summary_matches(self):
        matches = _registry().search("option greeks")
        assert matches[0]["name"] == "price_option"

    def test_load_tools_query_returns_matches_without_exposing(self):
        deferred = _registry(external=2)
        before = set(deferred.exposed_names())
        result = json.loads(deferred.execute("load_tools", {"query": "remote capability"}))
        assert result["status"] == "ok"
        assert {m["name"] for m in result["matches"]} == {"remote_0", "remote_1"}
        assert set(deferred.exposed_names()) == before

    def test_a_query_with_no_match_says_to_use_english_keywords(self):
        result = json.loads(_registry().execute("load_tools", {"query": "北向资金"}))
        assert result["matches"] == []
        assert "English keywords" in result["message"]

    def test_load_tools_needs_names_or_query(self):
        result = json.loads(_registry().execute("load_tools", {}))
        assert result["status"] == "error"

    def test_search_is_capped_by_policy(self):
        assert len(_registry().search("read observation")) == loading_policy()["search_limit"]


def test_shell_stays_discoverable_on_demand():
    source = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    source.register(_Tool("bash", "Run a shell command."))
    deferred = DeferredToolRegistry(source)
    assert "bash" in deferred.catalog()
    assert "bash" not in deferred.exposed_names()
    deferred.execute("load_tools", {"names": ["bash"]})
    assert "bash" in deferred.exposed_names()


class TestSkillExposure:
    @pytest.mark.parametrize("page", [{}, {"offset": 0}])
    def test_loading_a_skill_exposes_its_registered_tools(self, page):
        deferred = _registry()
        assert "price_option" not in deferred.exposed_names()
        result = json.loads(deferred.execute("load_skill", {"name": "options", **page}))
        assert result["loaded_tools"] == ["price_option"]
        assert result["unavailable_tools"] == ["not_a_tool"]
        assert "price_option" in deferred.exposed_names()
        assert any(d["function"]["name"] == "price_option" for d in deferred.request_definitions())

    def test_a_failed_skill_load_exposes_nothing(self):
        deferred = _registry()
        result = json.loads(deferred.execute("load_skill", {"name": "missing"}))
        assert "loaded_tools" not in result
        assert "price_option" not in deferred.exposed_names()

    def test_a_later_page_does_not_repeat_the_exposure(self):
        result = json.loads(_registry().execute("load_skill", {"name": "options", "offset": 2}))
        assert "loaded_tools" not in result

    def test_a_skill_without_tools_returns_the_result_unchanged(self):
        result = json.loads(_registry().execute("load_skill", {"name": "plain"}))
        assert result == {"status": "ok", "content": "body of plain"}


def test_prompt_tells_the_model_skills_load_their_tools():
    from src.product.context import ContextBuilder
    from src.product.resources.memory import WorkspaceMemory

    prompt = ContextBuilder(_registry(), WorkspaceMemory()).build_system_prompt()
    assert "loaded_tools" in prompt
    assert "load_tools(query=...)" in prompt
