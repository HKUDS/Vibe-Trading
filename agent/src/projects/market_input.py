"""Materialize a saved market result without streaming bar arrays through the model."""

from datetime import datetime, time
from decimal import Decimal
from hashlib import sha256
import json
import math
import re

from src.paper.calendar import session, next_session
from src.paper.prices import normalize
from src.tools.path_utils import safe_run_dir
from .thesis_review import instant


def _receipt_label(ref):
    """Group a verified checksum only if it resembles a payment identifier."""
    from src.memory.store import find_sensitive

    if find_sensitive(ref) == "card number":
        return ":".join(ref[i:i+8] for i in range(0, len(ref), 8))
    return ref


def market_payload(ref, run_dir, roots):
    """Read a complete content-addressed price receipt from the current workspace."""
    if (
        not run_dir
        or not isinstance(ref, str)
        or not re.fullmatch(r"[0-9a-f]{64}", ref)
    ):
        raise ValueError("use only the current get_market_data _result_file.sha256 as market_result")
    root = safe_run_dir(str(run_dir), roots=roots)
    path = root / "tool-results" / ref / "result.json"
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("reselect a complete market result in this workspace")
    with path.open("rb") as stream:
        raw = stream.read(4_000_001)
    if len(raw) > 4_000_000 or sha256(raw).hexdigest() != ref:
        raise ValueError("market artifact changed or too large, fetch a smaller window")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get("_provenance"), dict) or payload.get("_unresolved"):
        raise ValueError("resolve missing symbols and fetch a complete market result")
    return payload


def materialize(schema, data, run_dir, roots):
    """Bind a local daily result by its host receipt, preserving data and field provenance."""
    from datetime import timedelta

    d = dict(data)
    ref = d.pop("market_result")
    incompatible = set(d) & {"panel", "bars", "rows", "samples", "source", "resume", "revision"}
    if incompatible:
        raise ValueError("Keep market_result and remove " + ", ".join(sorted(incompatible))
                         + ". Source and rows come from the verified receipt.")
    payload = market_payload(ref, run_dir, roots)
    model = schema == "trained-model/v1"
    if model and (not d.get("symbol") or not isinstance(d.get("features"), list) or not d["features"]):
        raise ValueError("Supply symbol and an ordered features array, e.g. [close,volume]. "
                         "Use project(action=research,query=trained-model/v1) for all training inputs.")
    symbols = [d.pop("symbol")] if model else sorted(k for k in payload if not k.startswith("_"))
    window = payload.get("_request_window") or {}
    start = window.get("analysis_start")
    end = window.get("analysis_end")
    if (start or end) and not all(isinstance(k, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", k)
                                   for k in (start, end)):
        raise ValueError("select a daily analysis window with explicit start and end dates")
    bars, dates, provenance = [], {}, {}
    fields = ("open", "high", "low", "close", "volume")
    for symbol in symbols:
        source = payload["_provenance"].get(symbol, {})
        rows = payload.get(symbol)
        if isinstance(rows, dict) and rows.get("truncated") is False:
            rows = rows.get("data")
        if (
            not rows
            or not isinstance(rows, list)
            or not source.get("source")
        ):
            raise ValueError("need unsampled daily sessions per symbol. Fetch 1D with max_rows=0")
        if source.get("timestamp_basis") != "session_date":
            raise ValueError(f"{symbol} lacks verified exchange-date labels. Fetch a fresh daily receipt "
                             "with timestamp_basis=session_date instead of reusing this source.")
        code, market = normalize(symbol)
        provenance[symbol] = {
            k: source.get(k) for k in ("source", "quote_currency", "quote_currency_basis", "volume_unit",
                                       "adjustment", "timestamp_basis", "timezone")
        }
        for r in rows:
            stamp = datetime.fromisoformat(r["trade_date"])
            day = stamp.date()
            if start and not start <= day.isoformat() <= end:
                # Acquired warm-up quotes are not training samples or test observations.
                continue
            opened = session(market, day)
            if (
                code != symbol
                or stamp.time() != time.min
                or not opened
                or not opened.scheduled
                or (symbol, day) in dates
            ):
                raise ValueError("expected one daily observation per (symbol, session)")
            dates[symbol, day] = opened.closes
            if not all(type(r.get(k)) in (float, int) and math.isfinite(r[k]) for k in fields) or r["close"] <= 0:
                raise ValueError("incomplete daily OHLCV")
            bars.append(dict(symbol=symbol, day=day.isoformat(), **{k: r[k] for k in fields}))
    if {bar["symbol"] for bar in bars} != set(symbols):
        raise ValueError("no daily quotes in the requested analysis window for one or more symbols")
    if len({r["adjustment"] for r in provenance.values()}) != 1:
        raise ValueError("incompatible adjustments")
    d["source"] = json.dumps(dict(market_result=_receipt_label(ref), series=provenance), sort_keys=True)
    if schema == "panel-part/v1":
        from .store import now_iso

        identities = d.pop("securities", {})
        d.pop("source")
        if d or not isinstance(identities, dict) or set(identities) - set(provenance):
            raise ValueError("Use only market_result and optional securities mapping. Pin membership separately.")
        if not 1 <= len(bars) <= 240 or any(
            p["adjustment"] != "raw" or p["volume_unit"] != "shares" or p["quote_currency"] != "USD"
            for p in provenance.values()
        ):
            raise ValueError("Select 1..240 raw daily USD bars in shares. Split longer periods into separate receipts.")
        records = []
        received = now_iso()
        for bar in bars:
            name, day = bar["symbol"], bar["day"]
            published = dates[name, datetime.fromisoformat(day).date()].isoformat()
            if not name.endswith(".US") or instant(published) > instant(received) or int(bar["volume"]) != bar["volume"]:
                raise ValueError("Use completed US sessions with whole share volume.")
            records.append(dict(bar, kind="bar", security=identities.get(name, name), published=published,
                                received=received, source=provenance[name]["source"], version=_receipt_label(ref),
                                volume=int(bar["volume"])))
        return dict(records=records)
    if schema == "theme/v1":
        if not bars or any(series["adjustment"] != "raw" for series in provenance.values()):
            raise ValueError("Use raw daily prices to screen by historical OHLCV.")
        points = []
        for bar in bars:
            day = datetime.fromisoformat(bar["day"]).date()
            points.append(dict(symbol=bar["symbol"], day=bar["day"],
                               available_at=dates[bar["symbol"], day].isoformat(),
                               values={k: bar[k] for k in fields}))
        return dict(d, rows=points)
    if not model:
        return dict(d, bars=bars)
    if not set(d["features"]) <= set(fields) or d.get("label", "next_close_return") != "next_close_return":
        raise ValueError("use ordered OHLCV fields and label next_close_return")
    days = d.pop("prediction_dates", None)
    if days is not None:
        if "predict" in d or not isinstance(days, list) or not 1 <= len(days) <= 100:
            raise ValueError("supply 1..100 prediction_dates instead of predict")
        # Signal is known at the next session open. Only use the immediately
        # preceding scheduled close, even after a holiday or missing quote.
        points = {}
        for bar in bars:
            prior_day = datetime.fromisoformat(bar["day"]).date()
            following = next_session(market, prior_day + timedelta(days=1))
            points[following.day.isoformat()] = dict(
                at=following.opens.isoformat(), values=[bar[k] for k in d["features"]]
            )
        if any(not isinstance(day, str) or day not in points for day in days) or days != sorted(set(days)):
            raise ValueError("select ordered unique exchange dates with preceding daily bars")
        d["predict"] = [points[day] for day in days]
    bars.sort(key=lambda b: b["day"])
    samples = []
    for a, b in zip(bars, bars[1:]):
        x, y = (datetime.fromisoformat(r["day"]).date() for r in (a, b))
        if dates[symbol, y] > instant(d["through"]):
            break
        if next_session(market, x + timedelta(days=1)).day != y:
            raise ValueError("missing next session for the requested label")
        samples.append(
            dict(
                at=dates[symbol, x].isoformat(),
                label_at=dates[symbol, y].isoformat(),
                values=[a[k] for k in d["features"]],
                label=b["close"] / a["close"] - 1,
            )
        )
    return dict(d, label="next_close_return", samples=samples)


def rolling_materialize(store, idea, data, run_dir, roots):
    """Append verified daily labels and previous-close inputs to a preview rule.

    Args:
        store: Project store containing the selected original model.
        idea: Its owning strategy.
        data: Rolling control with rule.market_result and points without values.
        run_dir: Current authorized tool workspace.
        roots: Existing file authorization roots.

    Returns:
        The ordinary rolling input with numeric samples and pinned source receipts.
    """
    from datetime import timedelta
    from .cadence import Window
    from .thesis_case import _ref
    from .trained import load

    control = dict(data)
    rule = dict(control.get("rule") or {})
    if control.get("action", "preview") != "preview" or control.get("previous"):
        raise ValueError("Materialize a new read-only preview, then confirm its saved revision in Projects.")
    if set(rule) & {"samples", "data_sources"}:
        raise ValueError("Use market_result instead of samples/data_sources; keep the original label and source.")
    ref = rule.pop("market_result")
    frozen = load(store, idea, rule["revision"])
    original = json.loads(_ref(store, idea, rule["revision"], "trained-model/v1").content)["input"]
    if "panel" in original:
        from .panel import adapt

        original = adapt(store, idea, original, "train")
    label = original["label"]
    if label not in {"next_close_return", "next observed close change in USD"}:
        raise ValueError("This market bridge supports only next_close_return or next observed close change in USD. "
                         "Keep other labels on the existing explicit, sourced sample import path.")
    features = frozen["model"]["features"]
    columns = {k: ("volume" if k == "raw_source_volume" else k) for k in features}
    if not set(columns.values()) <= {"open", "high", "low", "close", "volume"}:
        raise ValueError("A daily receipt cannot recreate this model's non-OHLCV features.")
    symbol = rule.pop("symbol", None)
    if symbol is None and len(idea.instruments) == 1:
        symbol = idea.instruments[0]
    if normalize(symbol or "") != (symbol, "us") or symbol not in idea.instruments:
        raise ValueError("Select the original strategy's qualified US symbol as rule.symbol.")
    frame = materialize("factor-search/v1", dict(market_result=ref), run_dir, roots)
    source = json.loads(frame["source"])
    current = source["series"].get(symbol)
    if not current:
        raise ValueError("Fetch the original model's symbol in the complete daily market result.")
    try:
        prior = json.loads(original["source"])["series"][symbol]
    except (ValueError, KeyError, TypeError):
        if original["source"].startswith("Sina raw; volume units unreported;"):
            # Compatibility with existing explicitly declared historical models.
            # This does not promote the unknown vendor volume unit to shares.
            prior = dict(source="sina", adjustment="raw", quote_currency="USD", volume_unit=None,
                         quote_currency_basis="instrument_market_contract")
        else:
            raise ValueError("Original quote basis is not structured. Select a model trained from a verified "
                             "market_result or use the existing explicit sample import with source evidence.") from None
    for key in ("source", "adjustment", "quote_currency", "volume_unit"):
        if key == "volume_unit" and "volume" not in columns.values():
            continue
        if prior.get(key) != current.get(key):
            raise ValueError("Rolling quote basis changed: " + key + ". Fetch the original source and adjustment; "
                             "do not mix prices or rescale an unknown volume unit.")
    if current.get("quote_currency") != "USD":
        raise ValueError("The US daily model requires known USD price units.")
    windows = [Window.model_validate(w) for w in rule["windows"]]
    through = max(instant(w.through) for w in windows)
    base_through = instant(frozen["model"]["through"])
    bars = sorted((r for r in frame["bars"] if r["symbol"] == symbol), key=lambda r: r["day"])
    samples, inputs = [], {}
    observed = []
    overlap = False
    for a, b in zip(bars, bars[1:]):
        first, second = (datetime.fromisoformat(r["day"]).date() for r in (a, b))
        if next_session("us", first + timedelta(days=1)).day != second:
            raise ValueError("Missing next exchange session in rolling labels; fetch the gap, do not skip it.")
        left, right = session("us", first), session("us", second)
        if left.closes <= base_through < right.closes:
            overlap = True
        if base_through < right.closes <= through:
            change = (float(Decimal(str(b["close"])) - Decimal(str(a["close"]))))
            samples.append(dict(at=left.closes.isoformat(), label_at=right.closes.isoformat(),
                                values=[a[columns[k]] for k in features],
                                label=b["close"] / a["close"] - 1 if label == "next_close_return" else change))
    for bar in bars:
        day = datetime.fromisoformat(bar["day"]).date()
        following = next_session("us", day + timedelta(days=1))
        inputs[following.day] = (bar, session("us", day).closes)
    if through > base_through and not overlap:
        raise ValueError("Include the preceding known daily bar at the original training cutoff in the analysis "
                         "window so the first new label can be verified.")
    points = []
    for raw in rule["points"]:
        if set(raw) - {"at", "nav", "current"}:
            raise ValueError("Market-derived points take only at, nav and current; values and labels come from quotes.")
        stamp = instant(raw["at"])
        from src.paper.calendar import local_day

        day = local_day("us", stamp)
        opened = session("us", day)
        if not opened or not opened.scheduled or stamp >= opened.closes or day not in inputs:
            raise ValueError("Use a US decision before its close with the immediately preceding session bar.")
        bar, available = inputs[day]
        if available > stamp:
            raise ValueError("The prior daily input is not visible at this decision.")
        points.append(dict(raw, values=[bar[columns[k]] for k in features]))
        observed.append(dict(at=raw["at"], input_at=available.isoformat()))
    evidence = dict(market_result=source["market_result"], symbol=symbol, series=current, original_basis=prior,
                    original_source=original["source"], label=label, appended_labels=len(samples),
                    label_start=samples[0]["label_at"] if samples else None,
                    label_end=samples[-1]["label_at"] if samples else None, decisions=observed)
    control["rule"] = dict(rule, samples=samples, points=points,
                           data_sources=[json.dumps(evidence, ensure_ascii=False, sort_keys=True)])
    return control
