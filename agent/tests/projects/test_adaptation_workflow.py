"""A prepared child earns evidence from its own sealed backtest only."""

from tests.projects.ideas_fixture import SdmView
from src.tools.path_utils import FileRoots
from src.config.accessor import get_env_config

import json
import shutil
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from src.projects.adaptation_workflow import prepare_adaptation, validate_adapted_run
from src.projects.evidence_store import EvidenceStore
from src.projects.evidence_models import EvidenceRow
from src.projects.sdm_models import Artifact, ArtifactStatus, ArtifactType, ValidationStatus
from src.projects.evidence_refresh import refresh_evidence


@pytest.fixture
def context(tmp_path, monkeypatch):
    from src.projects import shared

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    projects = shared.get_store()
    project = projects.create_project("adaptation", "fixture")
    store = SdmView(projects, project_id=project.project_id)
    parent = Artifact(id="", type=ArtifactType.STRATEGY, name="parent", universe="old",
                      signal_definition="Alternate 5 held bars and 5 flat bars", entry_rules="next open",
                      exit_rules="next open", position_sizing="full position", run_dir=str(tmp_path / "parent/run"),
                      signal_engine_path=str(tmp_path / "parent/code.py"), status=ArtifactStatus.ACTIVE)
    parent_id = store.register_artifact(parent)
    evidence = EvidenceStore()
    evidence.upsert_rows([EvidenceRow(strategy_id=parent_id, regime="bull_market",
                                     trades_in_regime=40, date_ranges=("2023-01 to 2025-12",),
                                     evidence_quality="adequate", provenance="parent-run")])
    yield store, evidence, parent_id
    shared.reset()


def prepare(context, **overrides):
    values = dict(strategy_id=context[2], name="child", universe="new",
                  config={"codes": ["AAPL.US"], "start_date": "2024-01-01", "end_date": "2024-02-08",
                          "source": "local", "initial_cash": 100000, "commission": 0},
                  store=context[0], evidence_store=context[1], today=date(2026, 1, 31))
    values.update(overrides)
    return prepare_adaptation(**values)


def seal_fixture(result):
    from backtest.run_card import write_run_card
    from tests.projects.test_evidence_harness import _write_run_fixture

    root = Path(result["run_dir"])
    fixture = _write_run_fixture(root / "fixture")
    shutil.copytree(fixture / "artifacts", root / "artifacts")
    shutil.copyfile(fixture / "state.json", root / "state.json")
    (root / "code/signal_engine.py").write_text("class SignalEngine: pass\n")
    write_run_card(root, json.loads((root / "config.json").read_text()), {"trade_count": 9},
                   strategy_path=root / "code/signal_engine.py")
    return root


def test_child_starts_without_evidence_attestation_or_parent_code(context):
    result = prepare(context)
    child = context[0].get_artifact(result["idea_id"])
    assert child.derived_from == context[2]
    assert child.signal_definition == context[0].get_artifact(context[2]).signal_definition
    assert child.validation_status == ValidationStatus.UNVALIDATED
    assert child.approver is None and child.model_version is None
    assert context[1].get_rows(strategy_id=result["idea_id"]) == []
    assert child.signal_engine_path.startswith(result["run_dir"])
    assert not Path(child.signal_engine_path).exists()
    assert result["parent_evidence"][0]["provenance"] == "parent-run"


@pytest.mark.parametrize("change", ["stale", "insufficient", "disabled", "factor", "wrong-parent"])
def test_parent_refusals_leave_no_child(context, change):
    store, evidence, parent_id = context
    parent = store.get_artifact(parent_id)
    if change == "disabled":
        store.update_status(parent_id, ArtifactStatus.DISABLED)
    elif change == "factor":
        # An idea's kind is fixed, so the refused parent is a separate factor idea.
        parent_id = store.register_artifact(replace(parent, id="", type=ArtifactType.FACTOR, name="factor"))
        row = evidence.get_rows()[0]
        evidence.replace_rows([replace(row, strategy_id=parent_id)])
    else:
        row = evidence.get_rows()[0]
        updates = {"stale": {"date_ranges": ("2020-01 to 2020-12",)},
                   "insufficient": {"evidence_quality": "insufficient"},
                   "wrong-parent": {"strategy_id": "idea_000000000000"}}[change]
        evidence.replace_rows([replace(row, **updates)])
    count = len(store.list_artifacts())
    with pytest.raises(ValueError):
        prepare(context, strategy_id=parent_id)
    assert len(store.list_artifacts()) == count


def test_scoped_refresh_retains_parent_and_reports_childs_own_quality(context):
    result = prepare(context)
    root = seal_fixture(result)
    before = context[1].get_rows(strategy_id=context[2])
    validate_adapted_run(result["idea_id"], root)
    output = refresh_evidence(roots=FileRoots.from_config(get_env_config().api), runs=[{"strategy_id": result["idea_id"], "run_dir": str(root)}], scope="strategies")
    assert output["rows"] > 0, output
    assert context[1].get_rows(strategy_id=context[2]) == before
    rows = context[1].get_rows(strategy_id=result["idea_id"])
    assert all(row.matches_definition(context[0]) for row in rows)
    assert all(row.provenance != "parent-run" for row in rows)
    assert all(row.evidence_quality != "adequate" for row in rows)


@pytest.mark.parametrize("mutation", ["other-run", "dates", "codes", "description", "code", "equity", "failed", "no-card", "symlink"])
def test_alternate_or_changed_run_cannot_be_adopted(context, tmp_path, mutation):
    result = prepare(context)
    root = seal_fixture(result)
    if mutation == "other-run":
        other = tmp_path / "runs/other"
        shutil.copytree(root, other)
        root = other
    elif mutation in {"dates", "codes"}:
        config = json.loads((root / "config.json").read_text())
        config["start_date" if mutation == "dates" else "codes"] = "2020-01-01" if mutation == "dates" else ["MSFT.US"]
        (root / "config.json").write_text(json.dumps(config))
    elif mutation == "description":
        child = context[0].get_artifact(result["idea_id"])
        context[0].update_artifact(replace(child, signal_definition="different"))
    elif mutation in {"code", "equity"}:
        path = root / ("code/signal_engine.py" if mutation == "code" else "artifacts/equity.csv")
        path.write_text(path.read_text() + "\nchanged\n")
    elif mutation == "failed":
        (root / "state.json").write_text('{"status":"failed"}')
    elif mutation == "no-card":
        (root / "run_card.json").unlink()
    elif mutation == "symlink":
        path = root / "artifacts/equity.csv"
        other = tmp_path / "elsewhere.csv"
        path.rename(other)
        path.symlink_to(other)
    before = context[1].get_rows()
    output = refresh_evidence(roots=FileRoots.from_config(get_env_config().api), runs=[{"strategy_id": result["idea_id"], "run_dir": str(root)}], scope="strategies")
    assert output["rows"] == 0 and output["skipped"], output
    assert context[1].get_rows() == before


def test_real_local_backtest_to_child_evidence(context, tmp_path):
    """Real file loader, code generation write, subprocess engine and refresh; no network/model."""
    import numpy as np
    import pandas as pd
    import yaml
    from src.tools.backtest_tool import run_backtest
    from src.tools.write_file_tool import WriteFileTool

    config = {"source": "local", "codes": ["AAPL.US"], "start_date": "2024-01-01", "end_date": "2025-12-31",
              "benchmark": "AAPL.US", "initial_cash": 100000, "commission": 0, "interval": "1D", "engine": "daily"}
    result = prepare(context, config=config)
    code = '''import numpy as np
import pandas as pd
class SignalEngine:
    def generate(self, data_map):
        return {code: pd.Series((np.arange(len(frame)) % 10 < 5).astype(float), index=frame.index) for code, frame in data_map.items()}
'''
    written = json.loads(WriteFileTool(roots=FileRoots.from_config(get_env_config().api)).execute(path=str(Path(result["run_dir"]) / "code/signal_engine.py"), content=code))
    assert written["status"] == "ok"
    index = pd.bdate_range(config["start_date"], config["end_date"])
    close = 100 + np.arange(len(index)) * 0.1 + np.sin(np.arange(len(index)) / 5)
    data_file = tmp_path / "synthetic.csv"
    pd.DataFrame({"date": index, "open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 100000}).to_csv(data_file, index=False)
    local_config = Path.home() / ".vibe-trading/data-bridge/config.yaml"
    local_config.parent.mkdir(parents=True, exist_ok=True)
    local_config.write_text(yaml.safe_dump({"sources": [{"symbol": "AAPL.US", "type": "csv", "path": str(data_file)}]}))
    try:
        backtest = json.loads(run_backtest(result["run_dir"], roots=FileRoots.from_config(get_env_config().api)))
        assert backtest["status"] == "ok", backtest
        output = refresh_evidence(roots=FileRoots.from_config(get_env_config().api), runs=[{"strategy_id": result["idea_id"], "run_dir": result["run_dir"]}], scope="strategies")
        assert output["rows"] > 0 and not output["skipped"], output
        assert context[1].get_rows(strategy_id=context[2])[0].provenance == "parent-run"
    finally:
        local_config.unlink(missing_ok=True)


def test_generated_child_code_records_current_model_without_touching_active_run(context, tmp_path):
    from types import SimpleNamespace
    from src.product.write_targets import record_written_target

    result = prepare(context)
    path = Path(result["run_dir"]) / "code/signal_engine.py"
    path.write_text("class SignalEngine: pass\n")
    active = tmp_path / "runs/active"
    active.mkdir()
    record_written_target({"path": str(path)}, written_files=set(), run_dir=str(active),
                          llm_runtime=SimpleNamespace(provider="test-provider"),
                          active_model_id="actual-response-model", active_model_source="response", roots=FileRoots.from_config(get_env_config().api))
    provenance = json.loads((path.parent.parent / "strategy_provenance.json").read_text())
    assert provenance["files"]["code/signal_engine.py"]["model_id"] == "actual-response-model"
    assert not (active / "strategy_provenance.json").exists()
    elsewhere = tmp_path / "elsewhere/code"
    elsewhere.mkdir(parents=True)
    record_written_target({"path": str(elsewhere / "signal_engine.py")}, written_files=set(), run_dir=str(active),
                          llm_runtime=SimpleNamespace(provider="test-provider"),
                          active_model_id="actual-response-model", active_model_source="response", roots=FileRoots.from_config(get_env_config().api))
    assert not (elsewhere.parent / "strategy_provenance.json").exists()


def test_project_write_adapt_binds_the_child_run(context):
    from src.tools.project_tool import ProjectWriteTool

    row = context[1].get_rows()[0]
    context[1].replace_rows([replace(row, date_ranges=(f"2023-01 to {date.today():%Y-%m}",))])
    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api))
    config = {"source": "local", "codes": ["AAPL.US"], "start_date": "2024-01-01", "end_date": "2024-02-08"}
    child = json.loads(tool.execute(action="adapt", id=context[2], name="tool child", universe="new", config=config))
    assert child["status"] == "ok", child
    assert child["derived_from"] == context[2]
    assert context[0].get_adaptation_binding(child["idea_id"])["codes"] == config["codes"]
    bound = json.loads((Path(child["run_dir"]) / "config.json").read_text())
    assert bound["idea_id"] == child["idea_id"] and bound["bench_type"] == "initial"


def test_definition_change_excludes_cached_parent_without_erasing_it(context):
    from src.projects.catalog import StrategyCatalog
    from src.projects.store import idea_definition_sha256

    artifacts, evidence, sid = context
    projects = artifacts.store
    original = projects.get_idea(sid)
    digest = idea_definition_sha256(original)
    row, = evidence.get_rows(strategy_id=sid)
    evidence.upsert_rows([replace(row, definition_sha256=digest, breakeven_fee_bps=45.0)])
    catalog = StrategyCatalog(evidence_store=evidence, sdm_store=artifacts)
    assert catalog.query_strategies(include_stale=True)["count"] == 1
    assert catalog.get_strategy_evidence(sid)["rows"][0]["definition_matches"] is True
    projects.update_idea(sid, signal_definition="Changed signal")
    assert sid not in catalog._evidence_by_strategy()
    result = catalog.query_strategies(include_stale=True)
    assert result["count"] == 0 and result["definition_excluded"] == 1
    history, = catalog.get_strategy_evidence(sid)["rows"]
    assert history["definition_matches"] is False
    assert history["definition_sha256"] == digest
    with pytest.raises(ValueError, match="definition changed"):
        prepare(context)
    projects.update_idea(sid, signal_definition=original.signal_definition)
    assert prepare(context)["parent_evidence"][0]["definition_sha256"] == digest


def test_parent_edit_waits_until_adaptation_is_registered(context, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    artifacts, evidence, sid = context
    projects = artifacts.store
    original = projects.get_idea(sid)
    read_rows = evidence.get_rows
    started, completed = Event(), Event()

    def edit_parent():
        started.set()
        projects.update_idea(sid, signal_definition="Later revision")
        completed.set()

    with ThreadPoolExecutor(max_workers=1) as executor:
        edits = []

        def read_during_edit(**kwargs):
            edits.append(executor.submit(edit_parent))
            assert started.wait(5)
            assert not completed.wait(0.2)
            return read_rows(**kwargs)

        monkeypatch.setattr(evidence, "get_rows", read_during_edit)
        result = prepare(context)
        edits[0].result(timeout=5)
    assert completed.is_set()
    assert projects.get_idea(sid).signal_definition == "Later revision"
    assert projects.get_idea(result["idea_id"]).signal_definition == original.signal_definition
