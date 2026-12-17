"""Public readers must reacquire data after non-finite provider snapshots."""

from collections import deque
import json
import math
import time

import pytest

from src.data_gateway.config import Config
from src.data_gateway.reads import read
from src.data_gateway.service import MarketDataGateway


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    cache_dir = tmp_path / "gateway"
    monkeypatch.setenv("VIBE_GATEWAY_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    instance = MarketDataGateway(Config(cache_dir=cache_dir))
    yield instance
    instance.close()


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e400", "-1e400"])
@pytest.mark.parametrize("as_text", [True, False])
def test_nonfinite_snapshots_pass_through_without_hiding_recovery(gateway, token, as_text):
    bad = '{"ok": true, "data": [{"value": ' + token + '}]}'
    good = '{"ok": true, "data": [{"value": 0}]}'
    if not as_text:
        bad, good = json.loads(bad), json.loads(good)
    responses = deque([bad, good])
    calls = []

    def acquire():
        calls.append(1)
        return responses.popleft()

    first = read(gateway, "strict", {}, acquire)
    if as_text:
        assert first == bad
    else:
        assert not math.isfinite(first["data"][0]["value"])
    assert not gateway.cache.memory
    assert not list(gateway.config.cache_dir.glob("*.json"))
    assert read(gateway, "strict", {}, acquire) == good
    assert read(gateway, "strict", {}, acquire) == good
    assert len(calls) == 2
    assert len(list(gateway.config.cache_dir.glob("*.json"))) == 1


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e400"])
@pytest.mark.parametrize("repeated_key", [False, True], ids=["one_value", "overwritten_value"])
@pytest.mark.parametrize("memory", [True, False], ids=["memory", "cold_disk"])
def test_legacy_string_snapshots_are_replaced_before_use(gateway, token, repeated_key, memory):
    good = '{"ok": true, "value": 17}'
    assert read(gateway, "legacy", {}, lambda: good) == good
    key = next(iter(gateway.cache.memory))
    bad = '{"ok": true, "value": ' + token + (', "value": 0}' if repeated_key else '}')
    # The former cache writer accepted these strings because their outer JSON
    # envelope was valid. Seed that exact legacy entry in the real cache.
    gateway.cache.put(key, {"value": bad})
    if not memory:
        with gateway.cache.lock:
            gateway.cache.memory.clear()
            gateway.cache.last_access.clear()
            gateway.cache.memory_size = 0
    calls = []

    def recover():
        calls.append(1)
        return good

    assert read(gateway, "legacy", {}, recover) == good
    assert read(gateway, "legacy", {}, recover) == good
    assert len(calls) == 1
    assert gateway.cache.get(key)["payload"]["value"] == good


@pytest.mark.parametrize("token", ["NaN", "Infinity", "1e400"])
def test_legacy_native_nonfinite_envelopes_are_not_returned(gateway, token):
    good = {"ok": True, "data": [0]}
    assert read(gateway, "native", {}, lambda: good) == good
    key = next(iter(gateway.cache.memory))
    # Also cover an old/corrupt raw numeric snapshot on disk. New writes already
    # reject native NaN through the cache's strict JSON encoder.
    raw = '{"stored_at": ' + repr(time.time()) + ', "payload": {"value": {"data": [' + token + ']}}}'
    (gateway.config.cache_dir / (key + ".json")).write_text(raw, encoding="utf-8")
    with gateway.cache.lock:
        gateway.cache.memory.clear()
        gateway.cache.last_access.clear()
        gateway.cache.memory_size = 0
    assert read(gateway, "native", {}, lambda: good) == good


@pytest.mark.parametrize("as_text", [True, False])
def test_text_labels_and_finite_json_values_still_use_the_cache(gateway, as_text):
    good = {"ok": True, "data": [{"label": "NaN Infinity 1e400", "value": 0.0, "missing": None}], "empty": []}
    if as_text:
        good = json.dumps(good)
    calls = []

    def acquire():
        calls.append(1)
        return good

    assert read(gateway, "finite", {}, acquire) == good
    assert read(gateway, "finite", {}, acquire) == good
    assert len(calls) == 1


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_nonfinite_values_are_rejected_before_a_duplicate_key_can_hide_them(gateway, token):
    bad = '{"ok": true, "data": [{"value": ' + token + ', "value": 0}]}'
    calls = []

    def acquire():
        calls.append(1)
        return bad

    assert read(gateway, "duplicates", {}, acquire) == bad
    assert read(gateway, "duplicates", {}, acquire) == bad
    assert len(calls) == 2
    assert not gateway.cache.memory
    assert not list(gateway.config.cache_dir.glob("*.json"))


@pytest.mark.parametrize("payload", [None, [], "not an envelope", {}, {"other": 1}])
def test_malformed_legacy_payload_is_reacquired(gateway, payload):
    good = {"ok": True, "data": [0]}
    assert read(gateway, "malformed", {}, lambda: good) == good
    key = next(iter(gateway.cache.memory))
    gateway.cache.put(key, payload)
    calls = []

    def acquire():
        calls.append(1)
        return good

    assert read(gateway, "malformed", {}, acquire) == good
    assert len(calls) == 1
