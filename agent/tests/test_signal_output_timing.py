"""Output delays must be distinguished from legitimate indicator lookbacks."""

import json

import pytest

from backtest.signal_timing import output_delays, validate_signal_timing
from backtest.runner import BacktestConfigSchema


def _source(lines):
    return "import pandas as pd\nclass SignalEngine:\n    def generate(self, data_map):\n" + "\n".join("        " + line for line in lines)


@pytest.mark.parametrize("expression", [
    "signal.shift(1)", "signal.shift().fillna(0).astype(float)",
    "signal.shift(periods=1).clip(0, 1)", "0.5 * signal.shift(1)",
])
def test_direct_output_shift_rejected(tmp_path, expression):
    source = _source(["signal = pd.Series([0, 1, 0])", f"return {{'SPY.US': {expression}}}"])
    path = tmp_path / "signal_engine.py"
    path.write_text(source)
    with pytest.raises(ValueError, match="signal_timing_double_delay"):
        validate_signal_timing(path)
    validate_signal_timing(path, intentional_delay=1)
    with pytest.raises(ValueError, match="signal_timing_double_delay"):
        validate_signal_timing(path, intentional_delay=2)


def test_shift_alias_forwarded_through_output_dictionary():
    source = _source([
        "out = {}", "for code, df in data_map.items():",
        "    state = [0, 1, 0]", "    sig = pd.Series(state, index=df.index).shift(1)",
        "    out[code] = sig.fillna(0)", "return out",
    ])
    assert output_delays(source) == {1}


def test_lagged_state_index_forwarded_to_signal():
    source = _source([
        "state = [0, 1, 0]", "signal = [0, 0, 0]", "for i in range(1, 3):",
        "    signal[i] = state[i - 1]", "return {'SPY.US': pd.Series(signal)}",
    ])
    assert output_delays(source) == {1}


@pytest.mark.parametrize("lookback", [
    "close.rolling(20).max().shift(1)", "close.shift(1).rolling(20).max()",
])
def test_donchian_indicator_lookback_is_allowed(lookback):
    source = _source([
        "out = {}", "for code, df in data_map.items():", "    close = df['close']",
        f"    upper = {lookback}", "    out[code] = (close > upper).astype(float)", "return out",
    ])
    assert output_delays(source) == set()


def test_overwritten_intermediate_shift_is_not_returned():
    assert output_delays(_source([
        "signal = pd.Series([0, 1, 0]).shift(1)",
        "signal = pd.Series([0, 1, 0])", "return {'SPY.US': signal}",
    ])) == set()


@pytest.mark.parametrize("bad", [-1, True, 0.5, "1"])
def test_intentional_delay_must_be_nonnegative_integer(bad):
    with pytest.raises(ValueError):
        BacktestConfigSchema(codes=["SPY.US"], start_date="2026-01-01", end_date="2026-02-01",
                             intentional_signal_delay_bars=bad)


def test_bad_syntax_is_a_recoverable_source_error(tmp_path):
    path = tmp_path / "signal_engine.py"
    path.write_text("class SignalEngine:\n this is invalid !")
    with pytest.raises(ValueError, match="Invalid signal_engine.py syntax"):
        validate_signal_timing(path)


def test_intentional_delay_is_disclosed_in_run_card(tmp_path):
    from backtest.run_card import write_run_card

    config = {"engine": "daily", "codes": ["SPY.US"], "intentional_signal_delay_bars": 1}
    card = write_run_card(tmp_path, config, {})
    assert card["signal_timing"] == {"engine_delay_bars": 1, "intentional_signal_delay_bars": 1}
    assert any("intentional extra signal-delay" in w for w in card["warnings"])


@pytest.mark.parametrize("interval", ["1D", "1H"])
def test_runner_refuses_extra_shift_before_any_data_fetch(tmp_path, monkeypatch, capsys, interval):
    import backtest.runner as runner

    (tmp_path / "code").mkdir()
    (tmp_path / "code/signal_engine.py").write_text(_source([
        "signal = pd.Series([0, 1, 0])", "return {'SPY.US': signal.shift(1)}",
    ]))
    (tmp_path / "config.json").write_text(json.dumps({
        "codes": ["SPY.US"], "start_date": "2026-01-01", "end_date": "2026-02-01",
        "source": "local", "engine": "daily", "interval": interval,
    }))
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))

    def unexpected_fetch(*args, **kwargs):
        pytest.fail("The timing guard must run before fetching data")

    monkeypatch.setattr(runner, "fetch_data_map", unexpected_fetch)
    with pytest.raises(SystemExit) as exc:
        runner.main(tmp_path)
    assert exc.value.code == 1
    assert "signal_timing_double_delay" in capsys.readouterr().out


def test_causal_daily_signals_keep_independent_calendars_and_isolate_writes():
    import pandas as pd

    from backtest.signal_timing import causal_daily_signals

    dates = pd.bdate_range("2024-05-01", periods=4)
    left = pd.DataFrame({"close": [2, 4, 6, 8]}, index=dates)
    right = pd.DataFrame({"close": [10, 30, 40]}, index=dates.delete(1))

    class Engine:
        def generate(self, frames):
            value = frames["B"].close.iloc[-1]
            frames["B"].iloc[0, 0] = -1
            return {s: pd.Series(value, index=f.index) for s, f in frames.items()}

    signals = causal_daily_signals(Engine(), {"A": left, "B": right})
    assert signals["A"].tolist() == [10, 10, 30, 40]
    assert signals["B"].equals(right.close.astype(float))
    assert right.close.iloc[0] == 10
    for bad in (left.iloc[::-1], pd.concat([left, left.iloc[-1:]])):
        with pytest.raises(ValueError, match="increasing decision dates"):
            causal_daily_signals(Engine(), {"A": bad, "B": right})


@pytest.mark.parametrize("interval", ["1W", "1m"])
def test_python_runner_does_not_rewrite_the_past(interval, tmp_path):
    """Appending a future outlier cannot change the earlier mean comparison."""
    import pandas as pd
    from backtest.engines.global_equity import GlobalEquityEngine

    class SignalEngine:
        def generate(self, frames):
            return {s: (f.close > f.close.mean()).astype(float) * 0.6 for s, f in frames.items()}

    dates = (pd.date_range("2024-04-05", periods=5, freq="W-FRI") if interval == "1W" else
             pd.date_range("2024-04-05 09:30", periods=5, freq="min", tz="America/New_York"))
    frame = pd.DataFrame({k: [10, 12, 14, 16, 100] for k in ("open", "high", "low", "close")}, index=dates)
    frame["volume"] = 10000

    class Loader:
        def fetch(self, *args, **kwargs):
            return {"AAPL.US": frame}

    config = dict(codes=["AAPL.US"], start_date="2024-04-05", end_date=str(dates[-1].date()),
                  initial_cash=100000, interval=interval, engine="daily", source="local", benchmark=None)
    engine = GlobalEquityEngine(config, market="us")
    engine.run_backtest(config, Loader(), SignalEngine(), tmp_path, emit_metrics=False)
    targets = pd.read_csv(tmp_path / "artifacts/target_positions.csv")
    assert targets["AAPL.US"].tolist() == [0, 0, 0.6, 0.6, 0.6]


def test_ordinary_calendar_keeps_exchanges_separate():
    import pandas as pd
    from backtest.action_history import validate_sessions

    config = dict(start_date="2024-07-03", end_date="2024-07-05")
    dates = pd.date_range("2024-07-03", periods=3)
    data = {"AAPL.US": pd.DataFrame(index=dates.delete(1)), "00700.HK": pd.DataFrame(index=dates)}
    validate_sessions(config, data)
    data["AAPL.US"] = data["AAPL.US"].iloc[:1]
    with pytest.raises(ValueError, match="Missing market session for us on 2024-07-05"):
        validate_sessions(config, data)


def test_window_signals_match_every_prefix_including_rounding_ties(monkeypatch):
    import pandas as pd
    from backtest import signal_timing

    class Mean:
        def generate(self, frames):
            return {s: (f.close > f.close.mean()).astype(float) * 0.6 for s, f in frames.items()}

    class Cross:
        def generate(self, frames):
            return {s: f["close"].rolling(3).mean() >= f["close"].expanding().mean() for s, f in frames.items()}

    class Lookahead:
        def generate(self, frames):
            return {s: f.close > f.close.shift(-1) for s, f in frames.items()}

    dates = pd.date_range("2025-04-02", periods=100, freq="min", tz="America/New_York")
    frame = pd.DataFrame({"close": [0.1]*32 + [1.0, 0.5, 2.0, 0.2]*17}, index=dates)
    data = {"A": frame, "B": frame * 10.0}
    assert signal_timing._window_signals(Lookahead(), data) is None
    assert not signal_timing.causal_daily_signals(Lookahead(), data)["A"].any()
    for engine in (Mean(), Cross()):
        assert signal_timing._window_signals(engine, data) is not None
        fast = signal_timing.causal_daily_signals(engine, data)
        with monkeypatch.context() as patch:
            patch.setattr(signal_timing, "_window_signals", lambda *_: None)
            slow = signal_timing.causal_daily_signals(engine, data)
        for name in data:
            pd.testing.assert_series_equal(fast[name], slow[name], check_exact=True)


@pytest.mark.parametrize(("imports", "expression", "reason"), [
    ("from datetime import datetime as dt", "dt.now()", "wall clock"),
    ("import pandas as pd", "pd.Timestamp('today')", "wall clock"),
    ("import pandas as pd", "pd.Timestamp(''.join(['to', 'day']))", "wall clock"),
    ("import numpy as np", "np.array(['now']).astype('datetime64[s]')", "wall clock"),
    ("import pandas as pd", "pd.Timestamp('to' + 'day')", "wall clock"),
    ("from pandas import DatetimeIndex as idx", "idx(['now'])", "wall clock"),
    ("import pandas as pd", "pd.date_range(start='today', periods=3)", "wall clock"),
    ("import pandas as pd", "pd.date_range(start='9:30', periods=3)", "wall clock"),
    ("import pandas as pd", "pd.Timestamp('09:30:00+08:00')", "wall clock"),
    ("import pandas as pd", "pd.to_datetime(['09:30 PM'])", "wall clock"),
    ("import pandas as pd", "pd.to_datetime('now', format='%H:%M')", "wall clock"),
    ("import pandas as pd", "pd.Period.now('D')", "wall clock"),
    ("import pandas as pd", "pd.Timestamp('Now'.lower())", "wall clock"),
    ("import pandas as pd", "pd.Timestamp(**{'ts_input':'today'})", "wall clock"),
    ("import numpy as np", "np.array(['today'], dtype='datetime64[D]')", "wall clock"),
    ("import numpy as np", "hash(np.float64('nan'))", "process identity"),
    ("", "id(object())", "process identity"),
    ("", "hash(float('nan'))", "process identity"),
    ("import numpy as np", "hash((np.nan, 1))", "process identity"),
    ("import scipy.stats", "scipy.stats.norm.rvs()", "ambient randomness"),
    ("from sklearn.ensemble import RandomForestClassifier as RF", "RF()", "ambient randomness"),
    ("import numpy as np", "np.random.normal()", "ambient randomness"),
    ("import numpy as np", "np.seterr(all='ignore')", "global settings"),
    ("from pandas import set_option as setopt", "setopt('display.precision', 1)", "global settings"),
    ("from numpy.random import default_rng as rng", "rng(None)", "ambient randomness"),
    ("import pandas as pd", "pd.read_csv('latest.csv')", "external dataset"),
    ("from pandas import read_csv as load", "load(filepath_or_buffer='history.csv')", "external dataset"),
])
def test_replay_inputs_rejected_in_runner_and_paper(tmp_path, imports, expression, reason):
    from backtest.runner import _validate_signal_engine_source
    from src.paper.strategy import _validate_source

    source = imports + "\ndef helper():\n    return " + expression + "\n" + _source(["return helper()"])
    path = tmp_path / "signal_engine.py"
    path.write_text(source)
    with pytest.raises(ValueError, match=reason):
        _validate_signal_engine_source(path)
    with pytest.raises(ValueError, match=reason):
        _validate_source(source)


@pytest.mark.parametrize(("lines", "reason"), [
    (["helper = wall", "return helper()"], "wall clock"),
    (["name = 'n' + 'ow'", "return getattr(pd.Timestamp, name)()"], "wall clock"),
    (["return pd.to_datetime({'key': 'today'}['key'])"], "wall clock"),
    (["word = 'day'", "return pd.Timestamp(f'to{word}')"], "wall clock"),
    (["return pd.Timestamp('today' if data_map else '2020')"], "wall clock"),
    (["return pd.Timestamp('not_now'[4:])"], "wall clock"),
    (["return pd.to_datetime(pd.Series(['today']).to_list())"], "wall clock"),
    (["return np.random.default_rng(*(None,))"], "ambient randomness"),
    (["return np.random.default_rng(seed=[42, None][-1])"], "ambient randomness"),
    (["return np.random.default_rng(seed=42 if data_map else None)"], "ambient randomness"),
    (["time = pd.Timestamp.fromtimestamp(0)", "return time.now()"], "wall clock"),
    (["return (np.random.default_rng,)[0]()"], "ambient randomness"),
    (["return np.random.default_rng(seed=(None,)[0])"], "ambient randomness"),
    (["getattr(pd, 'set_' + 'option')('display.precision', 3)"], "global settings"),
    (["setattr(pd.options.display, 'precision', 2)"], "global settings"),
    (["settings = pd.options.display", "settings.precision = 3"], "global settings"),
    (["import decimal", "decimal.DefaultContext.prec = 4"], "global settings"),
    (["days = np.asarray(['today'])", "return days.astype(dtype='M8[D]')"], "wall clock"),
    (["t = 'to'", "t = t + 'day'", "return pd.Timestamp(t)"], "wall clock"),
    (["seed = None", "return np.random.default_rng(seed)"], "ambient randomness"),
    (["seed = None", "return np.random.default_rng(seed or None)"], "ambient randomness"),
    (["labels = pd.Series(['09:30'])", "return pd.to_datetime(labels)"], "wall clock"),
    (["seed = None", "return f.sample(random_state=seed)"], "ambient randomness"),
    (["return hash(self)"], "process identity"),
    (["path = 'data.csv'", "return pd.read_csv(path)"], "external dataset"),
])
def test_replay_tracks_local_inputs(tmp_path, lines, reason):
    from backtest.runner import _validate_signal_engine_source
    from src.paper.strategy import _validate_source

    prefix = "import numpy as np\ndef wall():\n    return pd.Timestamp.now()\n"
    path = tmp_path / "signal_engine.py"
    path.write_text(prefix + _source(lines))
    with pytest.raises(ValueError, match=reason):
        _validate_signal_engine_source(path)
    with pytest.raises(ValueError, match=reason):
        _validate_source(path.read_text())


def test_local_rng_and_decision_time_are_reproducible():
    from src.paper.strategy import _validate_source

    _validate_source("import numpy as np\n" + _source([
        "labels = np.array(['today'])",
        "opening = pd.Timestamp('2024-01-04 09:30')",
        "times = pd.Series(['09:30'])",
        "fixed = pd.to_datetime(times, format='%H:%M')",
        "seed = 42",
        "generator = np.random.default_rng(seed)",
        "return {s: f.close * generator.random() for s, f in data_map.items()}",
    ]))


def test_trailing_loop_uses_only_completed_observations(monkeypatch):
    import numpy as np
    import pandas as pd
    from backtest import signal_timing as timing

    class Trend:
        def generate(self, frames):
            out = {}
            for code, f in frames.items():
                fast = f.close.ewm(span=12, adjust=False).mean()
                slow = f.close.ewm(span=26, adjust=False).mean()
                spread = fast - slow
                signal = spread.ewm(span=9, adjust=False).mean()
                volume = f["volume"].rolling(5).mean()
                out[code] = ((spread > signal) & (f.volume > volume)).astype(float) * 0.6
            return out

    class Future:
        def generate(self, frames):
            out = {}
            for code, f in frames.items():
                avg = f.close.rolling(3, center=True).mean()
                out[code] = (f.close > avg).astype(float)
            return out

    rng = np.random.default_rng(90)
    frame = pd.DataFrame({"close": rng.normal(size=120), "volume": rng.integers(1, 60, 120)},
                         index=pd.date_range("2024-05-01", periods=120, freq="min", tz="Asia/Hong_Kong"))
    frame.iloc[50, 0] = np.nan
    frames = {"A": frame}
    assert timing._window_signals(Future(), frames) is None
    assert not timing.causal_daily_signals(Future(), frames)["A"].any()
    fast = timing._window_signals(Trend(), frames)
    assert fast is not None
    monkeypatch.setattr(timing, "_window_signals", lambda *_: None)
    slow = timing.causal_daily_signals(Trend(), frames)
    pd.testing.assert_series_equal(fast["A"], slow["A"], check_exact=True)


def test_runner_reinitializes_module_class_and_default_arguments(tmp_path, monkeypatch):
    import pandas as pd
    from backtest import runner
    from backtest.signal_timing import causal_daily_signals

    source = tmp_path / "signal_engine.py"
    source.write_text("""import pandas as pd
seen = []
class SignalEngine:
    count = 0

    def generate(self, frames, calls=[]):
        seen.append(1)
        SignalEngine.count += 1
        calls.append(1)
        weight = (len(seen) + SignalEngine.count + len(calls)) / 10
        return {s: pd.Series(weight, index=f.index) for s, f in frames.items()}
""")
    dates = pd.date_range("2024-05-01", periods=4)
    frames = {"A": pd.DataFrame({"close": [10, 11, 12, 13]}, index=dates)}

    def check(config, run_dir, roots, factory, *, writer):
        assert writer is None
        engine = factory()
        for _ in range(2):
            assert causal_daily_signals(engine, frames)["A"].tolist() == [0.3] * 4

    monkeypatch.setattr(runner, "_run_with_signal", check)
    runner._run_signal_module({}, tmp_path, None, source)


@pytest.mark.parametrize("lines", [
    ["clock = pd.Timestamp.now", "return clock()"],
    ["return getattr(pd.Timestamp, 'today')()"],
    ["draw = np.random.default_rng", "return draw()"],
    ["return data_map['AAPL'].sample(n=1)"],
])
def test_rejects_indirect_clock_and_randomness(lines):
    from src.paper.strategy import _validate_source

    with pytest.raises(ValueError, match="wall clock|ambient randomness"):
        _validate_source("import numpy as np\n" + _source(lines))


def test_decision_replay_detects_unstable_outputs_and_indirect_reads(tmp_path):
    import pandas as pd
    from backtest.signal_timing import ReplayStrategy, verified_signals

    path = tmp_path / "future.csv"
    path.write_text("close\n42\n")
    observations = iter([1, 2])

    class Engine:
        def generate(self, frames):
            return {"X": frames["X"].close * next(observations)}

    class External:
        def generate(self, frames):
            return {"X": pd.read_csv(path).close}

    frame = pd.DataFrame({"close": [1]}, index=pd.date_range("2024-01-02", periods=1))
    with pytest.raises(ValueError, match="non_reproducible_strategy"):
        verified_signals(ReplayStrategy(Engine(), Engine), {"X": frame})
    with pytest.raises(ValueError, match="external dataset"):
        verified_signals(ReplayStrategy(External(), External), {"X": frame})
    assert pd.read_csv(path).close.iloc[0] == 42


@pytest.mark.parametrize("source", ["python", "numpy", "pandas"])
def test_indirect_global_randomness_restored_even_on_failure(source):
    import pickle
    import random
    import numpy as np
    import pandas as pd
    from backtest.strategy_replay import strategy_inputs

    draw = {"python": random.gauss, "numpy": np.random.normal,
            "pandas": pd.Series(range(10)).sample}[source]
    before = pickle.dumps((random.getstate(), np.random.get_state()))
    for fail in (False, True):
        with pytest.raises(ValueError, match="original failure" if fail else "ambient randomness"):
            with strategy_inputs():
                draw()
                if fail:
                    raise ValueError("original failure")
        assert pickle.dumps((random.getstate(), np.random.get_state())) == before
    with strategy_inputs():
        pd.Series(range(10)).sample(random_state=9)
        np.random.default_rng(17).normal()
        random.Random(17).random()


def test_seeded_sample_has_private_inputs():
    import pandas as pd
    from backtest.signal_timing import ReplayStrategy, verified_signals

    class Engine:
        def generate(self, frames):
            frame = frames["X"]
            assert frame.attrs == {} and frame.index.name == "date" and frame.index.freq is None
            assert frame.close.dtype == float
            signal = frame.close.sample(n=1, random_state=123)
            frame.columns.values[0] = "price"
            return {"X": signal}

    original = pd.DataFrame({"close": [3, 5]}, index=pd.date_range("2024-01-02", periods=2))
    original.attrs["last"] = "future"
    result = verified_signals(ReplayStrategy(Engine(), Engine), {"X": original})
    assert len(result["X"]) == 1 and original.columns.tolist() == ["close"]
    assert original.attrs and original.index.freq and original.index.name is None


def test_fast_volume_math_and_intermittent_cash_symbols():
    import pandas as pd
    from backtest.signal_timing import ReplayStrategy, causal_daily_signals

    class Volume:
        def generate(self, frames):
            out = {}
            for code, f in frames.items():
                out[code] = (f.volume * f.volume > 0).astype(float)
            return out

    class Omit:
        def generate(self, frames):
            return {s: f.volume for s, f in frames.items() if s == "A" or len(f) != 2}

    frame = pd.DataFrame({"volume": [3_500_000_000] * 3}, index=pd.date_range("2024-04-01", periods=3))
    frames = {"A": frame, "B": frame.copy()}
    result = causal_daily_signals(ReplayStrategy(Volume(), Volume), frames)
    assert result["A"].tolist() == [1, 1, 1]
    with pytest.raises(ValueError, match="each symbol on 2024-04-02"):
        causal_daily_signals(ReplayStrategy(Omit(), Omit, require_all_symbols=True), frames)


def test_replay_binds_math_source_and_model_dependencies(tmp_path):
    from backtest.runner import _validate_signal_engine_source
    from backtest.strategy_replay import runtime_identity, verify_runtime
    from src.paper.strategy import _validate_source

    source = ("from src.quantlib.indicators import compute_rsi\n"
              "from sklearn.ensemble import RandomForestClassifier as RF\n"
              + _source(["model = RF(random_state=0)", "seed = hash(str(42))", "return {}"]))
    path = tmp_path / "signal_engine.py"
    path.write_text(source)
    _validate_signal_engine_source(path)
    _validate_source(source)
    for key in ("quantlib_sha256", "scikit-learn"):
        config = {"_strategy_runtime": runtime_identity(source)}
        verify_runtime(config, source)
        assert key in config["_strategy_runtime"]["packages"]
        config["_strategy_runtime"]["packages"][key] = "changed"
        with pytest.raises(ValueError, match="strategy_runtime_mismatch"):
            verify_runtime(config, source)
    assert "quantlib_sha256" not in runtime_identity("import pandas")["packages"]


def test_editable_entry_points_only_via_distribution_reader(tmp_path):
    from importlib.metadata import PathDistribution
    from backtest.strategy_replay import strategy_inputs

    folder = tmp_path / "sample.egg-info"
    folder.mkdir()
    path = folder / "entry_points.txt"
    path.write_text("[example]\nmodel = sample:model\n")
    with strategy_inputs():
        assert next(iter(PathDistribution(folder).entry_points)).name == "model"
        with pytest.raises(ValueError, match="external dataset"):
            path.read_text()
        with pytest.raises(ValueError, match="external dataset"):
            PathDistribution(folder).read_text("future.csv")


def test_cash_replay_uses_paper_column_order_and_index_units():
    import pandas as pd
    from backtest.signal_timing import ReplayStrategy, causal_daily_signals

    class Engine:
        def generate(self, frames):
            data = frames["X"]
            assert list(data) == ["open", "high", "low", "close", "volume"]
            assert data.columns.name is None and data.index.name == "date"
            assert data.index.unit == "ns" and data.index.freq is None
            return {"X": data.iloc[:, 0] / 10}

    frame = pd.DataFrame(
        {"volume": 300, "close": 3, "high": 4, "low": 1, "open": 2, "turnover": 900},
        index=pd.date_range("2024-04-01", periods=3).as_unit("us"),
    )
    frame.columns.name = "vendor"
    engine = ReplayStrategy(Engine(), Engine, require_all_symbols=True)
    assert causal_daily_signals(engine, {"X": frame})["X"].tolist() == [0.2] * 3
    assert frame.columns.name == "vendor" and frame.index.unit == "us"


@pytest.mark.parametrize("call", ["Helper().read()", "helper_type().read()"])
def test_reachable_helper_classes_share_python_replay_checks(tmp_path, call):
    from backtest.runner import _validate_signal_engine_source
    from src.paper.strategy import _validate_source

    code = """from datetime import datetime
class Helper:
    def read(self):
        return datetime.now()
"""
    path = tmp_path / "signal_engine.py"
    lines = ["helper_type = Helper"] if "helper_type" in call else []
    source = code + _source(lines + ["return " + call])
    path.write_text(source)
    for check, arg in [(_validate_signal_engine_source, path), (_validate_source, source)]:
        with pytest.raises(ValueError, match="wall clock"):
            check(arg)
    path.write_text(code + _source(["return {}"]))
    _validate_signal_engine_source(path)


def test_replay_isolates_decimal_context_even_after_error():
    from decimal import getcontext, localcontext
    from backtest.strategy_replay import strategy_inputs

    with localcontext() as parent:
        parent.prec = 17
        with pytest.raises(RuntimeError):
            with strategy_inputs():
                assert getcontext().prec == 28
                getcontext().prec = 4
                raise RuntimeError
        with strategy_inputs():
            assert getcontext().prec == 28
        assert getcontext().prec == 17


def test_replay_copies_nested_market_data_per_decision():
    import pandas as pd
    from backtest.signal_timing import ReplayStrategy, verified_signals

    class Engine:
        def generate(self, data):
            levels = data["X"].iloc[0]["book"]["bids"]
            levels.append(2)
            return {"X": pd.Series([len(levels)])}

    original = pd.DataFrame({"book": [{"bids": [1]}]})
    signals = verified_signals(ReplayStrategy(Engine(), Engine), {"X": original})
    assert signals["X"].iat[0] == 2
    assert original.iat[0, 0]["bids"] == [1]


@pytest.mark.parametrize("args, expression, reason", [
    ("seed=None", "np.random.default_rng(seed)", "ambient randomness"),
    ("*, clock='today'", "pd.Timestamp(clock)", "wall clock"),
    ("", "np.random.default_rng({}.get('seed'))", "ambient randomness"),
    ("", "pd.Timestamp(pd.Series(['now']).iloc[0])", "wall clock"),
    ("", "pd.Timestamp('to-day'.replace('-', ''))", "wall clock"),
    ("", "len(__file__)", "process-specific path"),
])
def test_replay_rejects_implicit_inputs_in_both_paths(tmp_path, args, expression, reason):
    from backtest.runner import _validate_signal_engine_source
    from src.paper.strategy import _validate_source

    source = ("import pandas as pd\nimport numpy as np\nclass SignalEngine:\n"
              f"    def generate(self, data_map, {args}):\n        return {expression}\n")
    path = tmp_path / "signal_engine.py"
    path.write_text(source)
    for check, arg in [(_validate_signal_engine_source, path), (_validate_source, source)]:
        with pytest.raises(ValueError, match=reason):
            check(arg)
    _validate_source(source.replace(expression, "np.random.default_rng({'seed': 42}.get('seed'))"))


def test_replay_isolates_inherited_numeric_settings_and_rng_reads(monkeypatch):
    import decimal
    import random
    import numpy as np
    from backtest.strategy_replay import strategy_inputs

    monkeypatch.setattr(decimal.DefaultContext, "prec", 6)
    monkeypatch.setattr(decimal.DefaultContext, "rounding", decimal.ROUND_FLOOR)
    with np.errstate(all="raise"), np.printoptions(precision=2, linewidth=32):
        with strategy_inputs():
            assert decimal.getcontext().prec == 28
            assert decimal.getcontext().rounding == decimal.ROUND_HALF_EVEN
            assert np.geterr()["under"] == "ignore"
            assert np.get_printoptions()["precision"] == 8
            assert random.getstate() == random.Random(0).getstate()
            assert np.random.get_state()[1].tolist() == np.random.RandomState(0).get_state()[1].tolist()
        assert np.geterr()["under"] == "raise"
        assert np.get_printoptions()["precision"] == 2


@pytest.mark.parametrize("arg", ["None", "value=None", "data_map if data_map else None"])
def test_replay_tracks_null_seed_across_helpers(tmp_path, arg):
    from backtest.runner import _validate_signal_engine_source
    from src.paper.strategy import _validate_source

    helpers = ("import numpy as np\ndef make(seed):\n    return np.random.default_rng(seed)\n"
               "def forward(value):\n    return make(value)\n")
    path = tmp_path / "signal_engine.py"
    for value in ("0", arg):
        source = helpers + _source(["make(42)", "forward(123)", f"return forward({value})"])
        path.write_text(source)
        for check, obj in [(_validate_signal_engine_source, path), (_validate_source, source)]:
            if value == "0":
                check(obj)
            else:
                with pytest.raises(ValueError, match="ambient randomness"):
                    check(obj)


@pytest.mark.parametrize("expression", [
    "self.generator(None)", "self.generator(seed=None)", "self.generator(*[None])",
    "(lambda seed: np.random.default_rng(seed))(None)",
    "np.random.default_rng(pd.Series([None]).iat[0])",
    "np.random.default_rng(pd.Series(data=[1, None]).iloc[-1])",
])
def test_indirect_null_seed_rejected_without_blocking_local_rng(tmp_path, expression):
    from backtest.runner import _validate_signal_engine_source
    from src.paper.strategy import _validate_source

    source = ("import numpy as np\n" + _source(["return " + expression]) +
              "\n    def generator(self, seed=2):\n        return np.random.default_rng(seed)\n")
    path = tmp_path / "signal_engine.py"
    for seed in ("None", "42"):
        code = source.replace("None", seed)
        path.write_text(code)
        for check, arg in [(_validate_signal_engine_source, path), (_validate_source, code)]:
            if seed == "None":
                with pytest.raises(ValueError, match="ambient randomness"):
                    check(arg)
            else:
                check(arg)


def test_single_file_dependency_pin_is_stable_after_import(tmp_path, monkeypatch):
    import sys
    from importlib.util import module_from_spec, spec_from_file_location

    from backtest.strategy_replay import _dependency_digest

    monkeypatch.syspath_prepend(str(tmp_path))
    source = tmp_path / "single_dependency.py"
    source.write_text("value = 1")
    before = _dependency_digest(source.stem)
    module = module_from_spec(spec_from_file_location(source.stem, source))
    monkeypatch.setitem(sys.modules, source.stem, module)
    # Like six.moves, expose virtual submodules without a package directory.
    module.__spec__.submodule_search_locations = []
    (tmp_path / "unrelated.py").write_text("value = 2")
    assert _dependency_digest(source.stem) == before
    source.write_text("value = 3")
    assert _dependency_digest(source.stem) != before


def test_dependency_pin_checks_resolved_code_even_if_metadata_is_unchanged(tmp_path, monkeypatch):
    from hashlib import sha256
    from importlib import invalidate_caches
    import os
    import sys
    from backtest.strategy_replay import _dependency_digest, runtime_identity, verify_runtime

    monkeypatch.syspath_prepend(str(tmp_path))
    dep = tmp_path / "local_dependency"
    dep.mkdir()
    (dep / "__init__.py").write_text("raise AssertionError('fingerprinting must not import')")
    implementation = dep / "nested.py"
    implementation.write_text("value = 1")
    initial = _dependency_digest(dep.name)
    when = implementation.stat().st_mtime_ns
    implementation.write_text("value = 2")
    os.utime(implementation, ns=(when, when))
    assert initial != _dependency_digest(dep.name)
    implementation.write_text("value = 1")
    assert initial == _dependency_digest(dep.name)
    (dep / "native.so").write_bytes(b"binary")
    assert initial != _dependency_digest(dep.name)

    source = "from sklearn.ensemble import RandomForestClassifier"
    monkeypatch.delitem(sys.modules, "threadpoolctl", raising=False)
    substitute = tmp_path / "threadpoolctl.py"
    substitute.write_text("value = 1")
    # The earlier lookup may have cached tmp_path before this file existed.
    invalidate_caches()
    identity = runtime_identity(source)
    assert identity["dependency_sha256"]["threadpoolctl"] == sha256(substitute.read_bytes()).hexdigest()
    substitute.write_text("value = 2")
    assert runtime_identity(source)["packages"] == identity["packages"]
    with pytest.raises(ValueError, match="strategy_runtime_mismatch"):
        verify_runtime({"_strategy_runtime": identity}, source)
    stats = runtime_identity("from src.quantlib.timeseries import adf_test")
    assert {"statsmodels", "arch", "python-dateutil", "bottleneck", "tzdata"} <= stats["dependency_sha256"].keys()
