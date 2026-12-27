"""Continuing a source reads its immutable capture without refetching upstream."""
import json
from types import SimpleNamespace

from src.tools import web_reader_tool as reader


def test_a_continuation_still_requires_its_original_url():
    result = json.loads(reader.WebReaderTool().execute(offset=8000, snapshot="a" * 64))
    assert result["status"] == "error" and "url is required on every page" in result["error"]


def test_paging_never_mixes_updated_text_or_urls(monkeypatch):
    calls=[]
    body='Title: Quarterly Call\n'+('CFO guidance and Q&A. '*1000)
    current=SimpleNamespace(status_code=200,text=body)
    def fetch(*args,**kwargs):calls.append(args[0]);return current
    monkeypatch.setattr(reader.requests,'get',fetch)
    first=json.loads(reader.read_url('https://example.com/frozen-call'))
    current.text='Title: Revised\n'+('Different release '*1000)
    second=json.loads(reader.read_url('https://example.com/frozen-call',offset=first['next_offset'],snapshot=first['snapshot']))
    assert len(calls)==1
    assert second['content']==body[8000:16000]
    assert second['captured_at']==first['captured_at']
    wrong=json.loads(reader.read_url('https://example.com/another-call',offset=8000,snapshot=first['snapshot']))
    assert wrong['status']=='error' and len(calls)==1
    assert json.loads(reader.read_url('https://example.com/frozen-call',offset=8000,snapshot='../secret'))['status']=='error'
    assert json.loads(reader.read_url('https://example.com/frozen-call',offset=8000,snapshot=first['snapshot'],no_cache=True))['status']=='error'
    fresh=json.loads(reader.read_url('https://example.com/frozen-call',no_cache=True))
    assert fresh['snapshot']!=first['snapshot'] and len(calls)==2
