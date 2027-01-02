"""A current-run source receipt detects an internally consistent false quote."""

from copy import deepcopy
from datetime import datetime, UTC
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from src.config.accessor import get_env_config
from src.projects import outlook
from src.projects.thesis_case import write
from src.tools.path_utils import FileRoots
from src.tools.web_reader_tool import WebReaderTool
from .test_review_research import sample


def test_full_original_is_scoped_and_controls_guidance_bounds(store, project, home, monkeypatch):
    root = home / "runs" / "current"
    root.mkdir(parents=True)
    roots = FileRoots.from_config(get_env_config().api)
    url = "https://example.com/original-quarterly-call"
    quote = "EPS 4 to 5."
    full = "Title: Original call\n" + "Earlier remarks. " * 700 + quote
    calls=[]
    monkeypatch.setattr("src.tools.web_reader_tool.requests.get", lambda *a,**k:
                        calls.append(a[0]) or SimpleNamespace(status_code=200,text=full))
    receipt=json.loads(WebReaderTool(roots=roots).execute(url=url,run_dir=str(root)))
    assert quote not in receipt["content"]
    ref = receipt["source_result"]["sha256"]
    path = root / "tool-results" / ref / "result.json"
    assert sha256(path.read_bytes()).hexdigest() == ref
    original=json.loads(path.read_text())
    assert original["content"] == full and original["source_tool"] == "read_url"
    idea=store.create_idea(project.project_id,kind="hypothesis",title="Call proof",instruments=["DEMO"],source="user")
    cfg=sample("guidance")
    p=cfg["input"]["passages"][0]
    p.update(source=url,quote=quote,excerpt=quote,reader_snapshot=ref,retrieved="2025-08-01T12:00:00Z")
    cfg["input"].update(passages=[p],as_of=datetime.now(UTC).isoformat())
    def save(data, directory=root):
        with outlook.reader_context(data,directory,roots) as prepared:
            return write(store,idea,dict(schema="call-guidance/v1",input=prepared),"user")
    saved=save(cfg["input"])
    with pytest.raises(ValueError, match="No passage visible"):
        save(dict(cfg["input"], as_of="2025-08-01T12:00:00Z"))
    precise = save(dict(cfg["input"], as_of=original["retrieved_at"]))["document"]
    assert precise["result"]["latest"] == [4, 5]
    current = save(dict(cfg["input"], as_of="now"))["document"]
    assert current["result"]["latest"] == [4, 5]
    assert current["input"]["as_of"] != "now"
    assert saved["document"]["result"]["latest"] == [4,5]
    assert saved["document"]["result"]["rows"][0]["reader_check"] == "verified"
    bound=saved["document"]["input"]["passages"][0]
    assert bound["retrieved"] == original["retrieved_at"]
    assert bound["revision"] == cfg["input"]["passages"][0]["revision"]
    assert saved["document"]["result"]["rows"][0]["reader_version"] == original["snapshot"]
    fake=deepcopy(cfg["input"])
    fake["passages"][0].update(quote="EPS 19 to 20.",excerpt="EPS 19 to 20.",low=19,high=20)
    result=save(fake)["document"]["result"]
    assert result["latest"] is None and result["rows"][0]["reason"] == "source_quote_mismatch"
    other=home / "runs" / "empty"
    other.mkdir()
    result=save(cfg["input"],other)["document"]["result"]
    assert result["latest"] is None and result["rows"][0]["reason"] == "source_original_unavailable"
    wrong=deepcopy(cfg["input"])
    wrong["passages"][0]["source"]="https://example.com/another-call"
    with pytest.raises(ValueError,match="URL differs"):
        save(wrong)
    path.write_text(path.read_text()+" ")
    with pytest.raises(ValueError,match="original changed"):
        save(cfg["input"])
    assert len(calls) == 1  # No cache or network fallback while checking the quote.


def test_reader_receipt_cannot_select_another_bound_session(home):
    from src.providers.session_context import bind_llm_session_id, reset_llm_session_id

    root=home / "runs" / "another"
    root.mkdir(parents=True)
    (root/"req.json").write_text(json.dumps(dict(context=dict(session_id="other"))))
    token=bind_llm_session_id("current")
    try:
        with pytest.raises(ValueError,match="another session"):
            with outlook.reader_context(dict(passages=[dict(reader_snapshot="a"*64)]),root,
                                        FileRoots.from_config(get_env_config().api)):
                pass
    finally:
        reset_llm_session_id(token)
