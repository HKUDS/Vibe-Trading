"""Small, data-only ridge models for reproducible daily signal experiments."""

from datetime import datetime, UTC
from hashlib import sha256
import json
import math


from pydantic import Field

from .store import canonical_json, idea_definition_sha256
from .thesis_case import _Model, Text, _ref
from .thesis_review import instant


def digest(value):
    return sha256(canonical_json(value).encode()).hexdigest()


class Sample(_Model):
    at: Text
    values: list[float]
    label: float
    label_at: Text


class Input(_Model):
    at: Text
    values: list[float]
    consensus: Text | None = None


class RunEvidence(_Model):
    run: Text
    report: Text
    version: Text


def _check_run(store, idea, pin):
    """Resolve a user-selected strategy run through the same Lab artifact checks as Projects."""
    from .strategy_stages import stages

    matches = [
        r
        for r in stages(store, idea)["stages"]
        if r["stage"] == "backtest" and not r.get("reason") and all(r.get(k) == v for k, v in pin.model_dump().items())
    ]
    if len(matches) != 1:
        raise ValueError("reselect a verified Lab run on this strategy")


class Model(_Model):
    lab: RunEvidence | None = None
    name: Text
    features: list[Text] = Field(min_length=1, max_length=40)
    label: Text
    source: Text
    through: Text
    start: Text
    end: Text
    samples: list[Sample] = Field(min_length=2, max_length=2000)
    penalty: float = Field(gt=0, le=1e8)
    previous: Text | None = None
    predict: list[Input] = Field(default_factory=list, max_length=100)


class Reload(_Model):
    revision: Text
    features: list[Text]
    predict: list[Input] = Field(min_length=1, max_length=100)


def fit(matrix, labels, penalty):
    """Fit scaling only on training rows, with an unpenalized intercept."""
    import numpy as np

    x = np.asarray(matrix, dtype=float)
    y = np.asarray(labels, dtype=float)
    mu = x.mean(axis=0)
    sigma = x.std(axis=0)
    if not np.all(sigma > 0):
        raise ValueError("constant_feature")
    z = (x - mu) / sigma
    beta = np.linalg.solve(z.T @ z + penalty * np.eye(x.shape[1]), z.T @ (y - y.mean()))
    if not np.isfinite(beta).all() or not np.isfinite(mu + sigma).all():
        raise ValueError("invalid_fit")
    return dict(mean=mu.tolist(), scale=sigma.tolist(), intercept=float(y.mean()), coefficients=beta.tolist())


def estimate(params, values):
    return params["intercept"] + sum(
        (x - m) / s * b
        for x, m, s, b in zip(values, params["mean"], params["scale"], params["coefficients"], strict=True)
    )


def load(store, idea, ref):
    """Verify stored identity and runtime. Only numeric JSON parameters are consumed."""
    from backtest.strategy_replay import verify_runtime

    saved = json.loads(_ref(store, idea, ref, "trained-model/v1").content)
    body = saved["result"]
    model = body.get("model")
    training = saved["input"]
    if training.get("panel"):
        from .panel import adapt

        if not model or body.get("panel") != training["panel"]:
            raise ValueError("model_changed")
        # Training pins the materialized sample hash. Re-verify the frozen
        # source and rebuild the same inputs, including the original label cutoff.
        if model.get("panel_input", digest(training)) != digest(training):
            raise ValueError("model_changed")
        training = adapt(store, idea, training, "train")
    if (
        not model
        or digest(model) != body["version"]
        or model["training"] != digest(training)
        or model["definition"] != idea_definition_sha256(idea)
    ):
        raise ValueError("model_changed")
    if model.get("lab"):
        _check_run(store, idea, RunEvidence.model_validate(model["lab"]))
    verify_runtime({"_strategy_runtime": model["runtime"]})
    return body


def predict(store, idea, model, features, points):
    """Use a pinned feature order and reject out-of-window marks."""
    if features != model["features"]:
        raise ValueError("feature_order")
    rows = []
    for point in points:
        if not instant(model["start"]) <= instant(point.at) < instant(model["end"]):
            raise ValueError("model_outside_window")
        values = list(point.values)
        if point.consensus:
            ref = store.get_revision(point.consensus)
            if not ref or ref.project_id != idea.project_id or ref.schema != "consensus-history/v1":
                raise ValueError("unknown_consensus")
            evidence = json.loads(ref.content)
            selected = evidence["result"]["selected"]
            if (
                not selected
                or instant(evidence["input"]["as_of"]) > instant(point.at)
                or features[-1]
                != "consensus:"
                + evidence["input"]["instrument"]
                + ":"
                + evidence["input"]["metric"]
                + ":"
                + evidence["input"]["period_end"]
            ):
                raise ValueError("consensus_not_visible")
            values.append(selected["value"])
        elif features[-1].startswith("consensus:"):
            raise ValueError("consensus_required")
        value = estimate(model["params"], values)
        if not math.isfinite(value):
            raise ValueError("invalid_prediction")
        params = model["params"]
        contributions = [
            dict(feature=f, input=x, mean=m, scale=s, coefficient=b, contribution=(x - m) / s * b)
            for f, x, m, s, b in zip(
                features, values, params["mean"], params["scale"], params["coefficients"], strict=True
            )
        ]
        rows.append(
            dict(
                at=point.at,
                value=value,
                baseline=params["intercept"],
                contributions=contributions,
                version=digest(model),
                consensus=point.consensus,
            )
        )
    return rows


def train(store, idea, data):
    """Train or reload a pinned model. Failed numerical retraining keeps its parent."""
    from backtest.strategy_replay import runtime_identity

    if idea.kind != "strategy" or idea.disabled_at:
        raise ValueError(
            f"select_active_strategy: research.id {idea.idea_id} is kind={idea.kind}, "
            f"disabled={bool(idea.disabled_at)}. Select an enabled kind=strategy idea "
            f"in project {idea.project_id} and put that idea_id in research.id. "
            "Enabling another idea does not change this request's id. "
            "Creating or training a local model does not require an account or a schedule."
        )
    if "revision" in data:
        d = Reload.model_validate(data)
        saved = load(store, idea, d.revision)
        return dict(
            status="reloaded",
            version=saved["version"],
            rows=predict(store, idea, saved["model"], d.features, d.predict),
        )
    panel = data.get("panel")
    if panel:
        panel_input = digest(data)
        from .panel import adapt

        data = adapt(store, idea, data, "train")
    d = Model.model_validate(data)
    if d.lab:
        _check_run(store, idea, d.lab)
    if d.previous:
        parent = load(store, idea, d.previous)
        if instant(parent["model"]["through"]) >= instant(d.through):
            raise ValueError("invalid_retraining_order")
    if (
        instant(d.through) > datetime.now(UTC)
        or len(set(d.features)) != len(d.features)
        or not instant(d.through) < instant(d.start) < instant(d.end)
    ):
        raise ValueError("invalid_training_window: use unique features and timestamped through < start < end. "
                         "through is the last available training label (not future), start/end bound later predictions.")
    samples = d.samples
    if any(
        not instant(r.at) < instant(r.label_at) <= instant(d.through) or len(r.values) != len(d.features)
        for r in samples
    ):
        raise ValueError("future_label_or_shape")
    if any(instant(a.at) >= instant(b.at) for a, b in zip(samples, samples[1:])):
        raise ValueError("unordered_training")
    try:
        params = fit([s.values for s in samples], [s.label for s in samples], d.penalty)
    except (ValueError, ArithmeticError) as exc:
        if not d.previous:
            raise
        return dict(status="failed", reason=str(exc), previous=d.previous, version=parent["version"])
    model = dict(
        lab=d.lab.model_dump() if d.lab else None,
        name=d.name,
        algorithm="ridge/v1",
        features=d.features,
        params=params,
        start=d.start,
        end=d.end,
        through=d.through,
        training=digest(data),
        **(dict(panel_input=panel_input) if panel else {}),
        definition=idea_definition_sha256(idea),
        runtime=runtime_identity(),
    )
    return dict(
        status="trained", model=model, version=digest(model), rows=predict(store, idea, model, d.features, d.predict),
        **(dict(panel=panel, samples=len(samples), first_sample=samples[0].at, last_label=samples[-1].label_at)
           if panel else {}),
    )


class Explanation(_Model):
    left: Text
    right: Text
    first: Input
    second: Input


def explain(store, idea, data):
    """Decompose a two-date change under a fixed first-model counterfactual."""
    d = Explanation.model_validate(data)
    a, b = [load(store, idea, k)["model"] for k in (d.left, d.right)]
    if a["features"] != b["features"] or instant(d.first.at) > instant(d.second.at):
        raise ValueError("align feature order and dates")
    x, y = [
        predict(store, idea, model, model["features"], [point])[0] for model, point in ((a, d.first), (b, d.second))
    ]
    old = estimate(a["params"], [p["input"] for p in y["contributions"]])
    return dict(
        rows=[x, y], input_change=old - x["value"], version_change=y["value"] - old, delta=y["value"] - x["value"]
    )
