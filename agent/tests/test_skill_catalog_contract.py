"""Contract for the skill catalog the system prompt carries.

The catalog is the only place the model learns a skill exists, so every
name must survive any budget, descriptions must stay short enough to fit a
normal window whole, and ``load_skill`` must point at the files a skill ships.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.config.accessor import reset_env_config
from src.product.context import skill_catalog_budget
from src.product.resources.skills import SkillsLoader, catalog_policy
from src.session.context_budget import estimate_text_tokens
from src.tools.load_skill_tool import LoadSkillTool

_SKILL_ROOT = Path(__file__).resolve().parents[1] / "src" / "skills"
_MAX_DESCRIPTION_CHARS = 250
_CATEGORIES = {
    "data-source", "strategy", "analysis", "asset-class", "crypto",
    "flow", "tool", "research", "risk-analysis",
}


@pytest.fixture(scope="module")
def loader() -> SkillsLoader:
    return SkillsLoader(skills_dir=_SKILL_ROOT, user_skills_dir=Path("/nonexistent"))


def _budget_for(window: int) -> int:
    return int(window * catalog_policy()["budget_window_fraction"])


class TestDescriptions:
    def test_every_description_is_short_english_and_present(self, loader):
        bad = [
            s.name for s in loader.skills
            if not s.description
            or len(s.description) > _MAX_DESCRIPTION_CHARS
            or re.search(r"[぀-ヿ一-鿿가-힯]", s.description)
        ]
        assert bad == []

    def test_name_matches_directory_and_category_is_known(self, loader):
        bad = [
            s.name for s in loader.skills
            if s.dir_path is None or s.dir_path.name != s.name or s.category not in _CATEGORIES
        ]
        assert bad == []

    def test_a_description_names_only_skills_that_exist(self, loader):
        names = {s.name for s in loader.skills}
        dangling = []
        for skill in loader.skills:
            for ref in re.findall(r"\buse ([a-z0-9]+(?:-[a-z0-9]+)+)\b", skill.description):
                if ref not in names:
                    dangling.append((skill.name, ref))
        assert dangling == []


class TestBudgetTiers:
    def test_a_128k_window_carries_every_full_description(self, loader):
        full = loader.get_descriptions()
        assert loader.get_descriptions(_budget_for(128_000)) == full
        assert estimate_text_tokens(full) <= _budget_for(128_000)

    def test_a_16k_window_still_lists_every_name(self, loader):
        text = loader.get_descriptions(_budget_for(16_000))
        assert estimate_text_tokens(text) <= _budget_for(16_000)
        listed = set(re.findall(r"^  - ([a-z0-9-]+)$", text, flags=re.M))
        assert listed == {s.name for s in loader.skills}

    def test_one_token_short_of_the_full_catalog_drops_to_first_sentences(self, loader):
        full = loader.get_descriptions()
        tight = loader.get_descriptions(estimate_text_tokens(full) - 1)
        assert tight != full
        assert ": " in tight
        assert estimate_text_tokens(tight) < estimate_text_tokens(full)

    def test_a_budget_below_names_only_still_returns_every_name(self, loader):
        text = loader.get_descriptions(1)
        assert len(re.findall(r"^  - ", text, flags=re.M)) == len(loader.skills)

    def test_budget_follows_the_configured_window(self, monkeypatch):
        monkeypatch.setenv("VIBE_TRADING_CONTEXT_WINDOW", "16000")
        reset_env_config()
        try:
            assert skill_catalog_budget() == _budget_for(16_000)
        finally:
            monkeypatch.delenv("VIBE_TRADING_CONTEXT_WINDOW")
            reset_env_config()


class TestLoadSkillResources:
    def test_first_read_lists_the_files_beside_skill_md(self):
        payload = json.loads(LoadSkillTool().execute(name="edgar-sec-filings"))
        resources = payload["resources"]
        on_disk = sorted(
            p.relative_to(_SKILL_ROOT / "edgar-sec-filings").as_posix()
            for p in (_SKILL_ROOT / "edgar-sec-filings").rglob("*")
            if p.is_file() and p.name != "SKILL.md"
            and "__pycache__" not in p.parts and p.suffix != ".pyc" and p.name != ".DS_Store"
        )
        assert resources["base_dir"] == "skills/edgar-sec-filings"
        assert resources["file_count"] == len(on_disk)
        assert [f["path"] for f in resources["files"]] == on_disk[: catalog_policy()["resource_list_limit"]]

    def test_a_large_tree_is_capped_and_says_so(self):
        raw = LoadSkillTool().execute(name="tushare", mode="outline")
        resources = json.loads(raw)["resources"]
        assert len(resources["files"]) == catalog_policy()["resource_list_limit"]
        assert resources["file_count"] > len(resources["files"])
        assert "more files are not listed" in resources["note"]

    def test_later_pages_do_not_repeat_the_listing(self):
        first = json.loads(LoadSkillTool().execute(name="tushare"))
        second = json.loads(LoadSkillTool().execute(name="tushare", offset=first["next_offset"]))
        assert "resources" not in second

    def test_a_skill_with_no_other_files_has_no_listing(self):
        bare = next(
            p.parent.name for p in sorted(_SKILL_ROOT.glob("*/SKILL.md"))
            if not any(q.is_file() and q.name != "SKILL.md" for q in p.parent.rglob("*"))
        )
        assert json.loads(LoadSkillTool().execute(name=bare)).get("resources") is None
