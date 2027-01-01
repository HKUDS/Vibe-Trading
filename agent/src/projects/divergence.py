"""Compare sealed daily model, Lab and Paper records without rewriting orders."""

import csv
import json
from datetime import date
from decimal import Decimal
from .thesis_case import Text, _Model, _ref
from .trained import digest


class Side(_Model):
    stage: Text
    revision: str = ""
    model: str = ""
    source: str = ""
    version: str = ""
    report: str = ""


class Trace(_Model):
    left: Side
    right: Side
    start: Text
    end: Text


def _fills(rows):
    from src.personal.comparison import _trade_cash

    trades = [
        dict(symbol=s, side="sell" if q < 0 else "buy", qty=Decimal(str(abs(q))), price=p) for s, q, p, _ in rows if q
    ]
    return dict(
        fills=sorted((s, float(q), float(p)) for s, q, p, _ in rows if q),
        gross=float(_trade_cash(trades)),
        fee=sum(float(f) for *_, f in rows),
    )


def _read(store, idea, pin):
    from .strategy_stages import stages, _card, local_run

    if pin.stage == "model":
        d = json.loads(_ref(store, idea, pin.revision, "model-pair/v1").content)
        terms = d["input"]
        row = next((r for r in d["result"]["rows"] if r["revision"] == pin.model and r["eligible"]), None)
        if not row:
            raise ValueError("ineligible model")
        key = digest([row["version"], terms["symbol"], terms["cash"], terms["budget"], terms["max_weight"]])
        rows = {}
        for b, r in zip(terms["days"], row["rows"], strict=True):
            fills = _fills([(terms["symbol"], r["quantity"], r["price"], r["fee"])])
            rows[r["day"]] = dict(
                inputs=digest({k: v for k, v in b.items() if k != "outcomes"}),
                signal=r["score"],
                target=r["target"],
                limits=r["state"],
                **fills,
                cash=r.get("cash"),
                nav=r["nav"],
            )
        return key, rows
    group = [
        r
        for r in stages(store, idea)["stages"]
        if r["stage"] == pin.stage
        and r["source"] == pin.source
        and r["version"] == pin.version
        and r["report"] == pin.report
        and not r["reason"]
    ]
    if len(group) != 1:
        raise ValueError("select a verified stage and version")
    r = group[0]
    if pin.stage == "shadow":
        rows = {}
        for b in r["trace"]:
            fills = _fills(
                [
                    (o["symbol"], float(o["filled"]) * (1 if o["side"] == "buy" else -1), o["price"], o["fee"])
                    for o in b["orders"]
                    if o["filled"]
                ]
            )
            rows[b["day"]] = dict(
                signal=b.get("conditions"), target=b.get("weights"), limits=b["limits"], nav=float(b["nav"]), **fills
            )
        return pin.version, rows
    if pin.stage != "backtest":
        raise ValueError("select a backtest or Paper stage")
    root = local_run(r["run"])
    _, files, _, _ = _card(root, pin.report)

    def read(key):
        name = "artifacts/" + key
        if name not in files:
            return []
        with (root / name).open() as stream:
            return (
                list(csv.DictReader(stream))
                if name.endswith(".csv")
                else [json.loads(line) for line in stream if line.strip()]
            )

    rows = {}
    for item in read("equity.csv"):
        row = rows[item["timestamp"][:10]] = {}
        for k, col in [("cash", "cash"), ("nav", "equity")]:
            if item.get(col):
                row[k] = float(item[col])
    for col, key in [("signal", "raw_signals.csv"), ("target", "target_positions.csv")]:
        for item in read(key):
            day = next(iter(item.values()))[:10]
            if day in rows:
                rows[day][col] = {k: float(v) for k, v in list(item.items())[1:] if v and v.lower() != "nan"}
    for path in sorted(files):
        if not path.startswith("artifacts/ohlcv_") or not path.endswith(".csv"):
            continue
        for b in read(path.split("/")[-1]):
            day = next(iter(b.values()))[:10]
            if day in rows:
                rows[day].setdefault("inputs", {})[path[16:-4]] = digest(b)
    if "artifacts/fills.jsonl" in files:
        groups = {}
        for f in read("fills.jsonl"):
            groups.setdefault(f["timestamp"][:10], []).append(
                (f["symbol"], f["signed_quantity"], f["execution_price"], f["fee"])
            )
        for day, row in rows.items():
            row.update(_fills(groups.get(day, [])))
    return pin.version, rows


def compare(store, idea, data):
    d = Trace.model_validate(data)
    if date.fromisoformat(d.start) > date.fromisoformat(d.end) or d.left == d.right:
        raise ValueError("select a common window and two records")
    version, a = _read(store, idea, d.left)
    other, b = _read(store, idea, d.right)
    if version != other:
        raise ValueError("strategy version mismatch")
    return differences(a, b, d.start, d.end, version)


def differences(a, b, start, end, version):
    rows = []
    first = None
    for day in sorted(set(a) | set(b)):
        if not start <= day <= end:
            continue
        x, y = a.get(day, {}), b.get(day, {})
        gaps = []
        changes = []
        for k in ("inputs", "signal", "target", "limits", "fills", "fee", "cash", "nav"):
            if x.get(k) is None or y.get(k) is None:
                gaps.append(k)
            elif x[k] != y[k]:
                changes.append(k)
                if not first:
                    first = dict(day=day, stage=k, expected=x[k], actual=y[k])
        residual = None
        if all(k in r for r in [x, y] for k in ("gross", "fee", "cash")) and rows and rows[-1]["cash_gap"] is not None:
            residual = y["cash"] - x["cash"] - rows[-1]["cash_gap"] - (y["gross"] - x["gross"]) + (y["fee"] - x["fee"])
        rows.append(
            dict(
                day=day,
                changes=changes,
                gaps=gaps,
                expected=x,
                actual=y,
                residual=residual,
                cash_gap=None if "cash" in gaps else y["cash"] - x["cash"],
            )
        )
    if not rows or any(k not in a or k not in b for k in (start, end)):
        raise ValueError("align both window endpoints")
    return dict(
        first=first,
        version=version,
        rows=rows,
        status="different" if first else "unknown" if any(r["gaps"] for r in rows) else "matched",
    )
