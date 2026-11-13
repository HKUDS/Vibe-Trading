"""Read-only market sentiment analysis tool.

Two capabilities:
1. ``sentiment_score`` — score arbitrary text [-1, 1] with a lexicon-based scorer,
   or with FinBERT (``scorer="finbert"``) when the ``sentiment`` extra is installed
2. ``fear_greed_index`` — fetch the current crypto Fear & Greed Index

The default lexicon path is pure Python; the Fear & Greed call is a single HTTP GET
to the free, no-auth alternative.me API. The FinBERT path lazy-imports
``transformers`` (``pip install "vibe-trading-ai[sentiment]"``) and loads
ProsusAI/finbert at a pinned revision.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from functools import lru_cache
from typing import Any

from src.data_gateway.reads import public_data_read
from src.agent.tools import BaseTool

logger = logging.getLogger(__name__)

# ASCII punctuation plus curly quotes and the ellipsis character.
_EDGE_PUNCTUATION = ".,;:!?\"'()[]{}“”‘’…"

# ── Lexicon (subset, extensible) ─────────────────────────────────────────────
_POSITIVE: frozenset[str] = frozenset({
    "beat", "beats", "bullish", "buy", "cheap", "crush", "crushed",
    "crushing", "gain", "gained", "gaining", "gains", "green",
    "growth", "high", "higher", "hit", "improve", "improved",
    "jump", "jumped", "lead", "leading", "leads", "long",
    "opportunity", "outperform", "outperformed", "profit", "profitable",
    "profits", "raise", "raised", "raises", "rally", "rallied",
    "rebound", "record", "rise", "rises", "rising", "rose",
    "strong", "stronger", "surge", "surged", "surges", "top",
    "undervalued", "up", "upgrade", "upgraded", "upside", "win",
})

_NEGATIVE: frozenset[str] = frozenset({
    "bearish", "bleed", "bottom", "bust", "crash", "crashed",
    "cut", "cuts", "cutting", "decline", "declined", "declining",
    "deficit", "downgrade", "downgraded", "downside", "drop", "dropped",
    "dropping", "fall", "falling", "fell", "fined", "firing",
    "frozen", "headwind", "headwinds", "investigation",
    "lawsuit", "layoff", "layoffs", "litigation", "lose", "loses",
    "losing", "loss", "losses", "low", "lower", "lowered",
    "miss", "missed", "missing", "negative", "overvalued", "penalty",
    "plunge", "plunged", "poor", "probe", "recall", "red",
    "risk", "risks", "sanction", "scandal", "sell", "selling",
    "short", "shrink", "sliding", "slump", "slumped", "turmoil",
    "underperform", "volatile", "volatility", "warn", "warned", "warns", "warning",
    "weak", "weaker", "worry", "worries", "worse", "worst",
})


def _tokenize(text: str) -> list[str]:
    """Lowercase, split, and strip common punctuation from each token.

    Em and en dashes separate words like spaces do. Typographic quotes and
    the ellipsis character are stripped like their ASCII forms. ASCII hyphens
    are left alone, so compounds such as "short-term" stay unscored.
    """
    spaced = text.replace("—", " ").replace("–", " ")
    stripped = [tok.strip(_EDGE_PUNCTUATION) for tok in spaced.split()]
    return [tok.lower() for tok in stripped if tok and tok.isalpha()]


def _score_text(text: str) -> dict[str, Any]:
    """Score one text snippet in [-1, 1].

    Returns a dict with ``score`` (float), ``positive`` (int), and ``negative`` (int).
    """
    tokens = _tokenize(text)
    if not tokens:
        return {"score": 0.0, "positive": 0, "negative": 0}
    pos = sum(1 for t in tokens if t in _POSITIVE)
    neg = sum(1 for t in tokens if t in _NEGATIVE)
    hits = pos + neg
    if hits == 0:
        return {"score": 0.0, "positive": 0, "negative": 0}
    return {"score": round((pos - neg) / hits, 4), "positive": pos, "negative": neg}


def _label_of(score: float) -> str:
    """Sign of a [-1, 1] score as positive / negative / neutral."""
    if score > 0:
        return "positive"
    return "negative" if score < 0 else "neutral"


# ── FinBERT (optional ``sentiment`` extra) ──────────────────────────────────
SCORERS: tuple[str, ...] = ("lexicon", "finbert")
FINBERT_MODEL_ID = "ProsusAI/finbert"
# Pinned Hugging Face commit, so scores do not change when the model repo does.
FINBERT_REVISION = "0bc2ac10dda6929bcb1f77ccc43c7ec5c424f031"
FINBERT_BATCH_SIZE = 32
FINBERT_MAX_TOKENS = 512  # BERT input limit; longer text is truncated
_FINBERT_LABELS: tuple[str, ...] = ("positive", "negative", "neutral")
_INSTALL_HINT = 'pip install "vibe-trading-ai[sentiment]"'
_SPACE = re.compile(r"\s+")


class SentimentDependencyError(RuntimeError):
    """Raised when ``scorer="finbert"`` is requested without the ``sentiment`` extra."""


def prepare_text(title: str | None, body: str | None = None) -> str:
    """Join a title and body into one scorer input, whitespace collapsed and trimmed.

    Args:
        title: Headline or post title (may be empty or None).
        body: Body text (may be empty or None).

    Returns:
        ``title + " " + body`` with runs of whitespace collapsed to one space.
    """
    parts = [p for p in (title, body) if isinstance(p, str) and p.strip()]
    return _SPACE.sub(" ", " ".join(parts)).strip()


@lru_cache(maxsize=1)
def _load_finbert() -> Any:
    """The FinBERT text-classification pipeline at the pinned revision, loaded once.

    Raises:
        SentimentDependencyError: ``transformers`` (or its torch backend) is not installed.
    """
    try:
        from transformers import pipeline  # type: ignore[import-not-found]
    except ImportError as exc:  # optional dependency
        raise SentimentDependencyError(
            f"FinBERT scoring needs the optional 'sentiment' extra: install with `{_INSTALL_HINT}`"
        ) from exc
    return pipeline(
        "text-classification",
        model=FINBERT_MODEL_ID,
        revision=FINBERT_REVISION,
        top_k=None,
    )


def _finbert_result(probs: dict[str, float]) -> dict[str, Any]:
    """FinBERT class probabilities as a result with the same keys as the lexicon scorer."""
    score = round(probs["positive"] - probs["negative"], 4)
    return {
        "scorer": "finbert",
        "score": score,
        "label": max(_FINBERT_LABELS, key=lambda k: probs[k]),
        "probabilities": {k: round(probs[k], 4) for k in _FINBERT_LABELS},
        "model": f"{FINBERT_MODEL_ID}@{FINBERT_REVISION[:7]}",
    }


def _score_finbert(
    texts: list[str], batch_size: int = FINBERT_BATCH_SIZE
) -> list[dict[str, Any]]:
    """Score texts with FinBERT in batches; identical texts are scored once, shortest first."""
    unique = sorted({t for t in texts if t}, key=len)
    by_text: dict[str, dict[str, Any]] = {}
    if unique:
        classifier = _load_finbert()
        outputs = classifier(
            unique,
            batch_size=batch_size,
            truncation=True,
            max_length=FINBERT_MAX_TOKENS,
        )
        for text, out in zip(unique, outputs, strict=True):
            probs = {d["label"].lower(): float(d["score"]) for d in out}
            by_text[text] = _finbert_result(probs)
    empty = {
        "scorer": "finbert",
        "score": 0.0,
        "label": "neutral",
        "probabilities": {k: None for k in _FINBERT_LABELS},
        "model": None,
    }
    return [dict(by_text[t]) if t in by_text else dict(empty) for t in texts]


def score_texts(texts: list[str], scorer: str = "lexicon") -> list[dict[str, Any]]:
    """Score several texts at once; one result per text, in input order.

    Every result has ``scorer``, ``score`` (in [-1, 1]) and ``label``. The lexicon adds
    ``positive``/``negative`` word counts; FinBERT adds ``probabilities`` and ``model``,
    and its score is P(positive) - P(negative).

    Args:
        texts: Texts to score (use :func:`prepare_text` for a title and body).
        scorer: ``"lexicon"`` (default, no extra dependencies) or ``"finbert"``.

    Returns:
        A list of result dicts, aligned with ``texts``.

    Raises:
        ValueError: Unknown scorer.
        SentimentDependencyError: ``"finbert"`` without the ``sentiment`` extra.
    """
    if scorer not in SCORERS:
        raise ValueError(f"unknown scorer {scorer!r}; choose one of {list(SCORERS)}")
    cleaned = [prepare_text(t) for t in texts]
    if scorer == "finbert":
        return _score_finbert(cleaned)
    out = []
    for text in cleaned:
        r = _score_text(text)
        out.append({"scorer": "lexicon", **r, "label": _label_of(r["score"])})
    return out


def _fetch_fear_greed() -> dict[str, Any] | None:
    """Fetch the latest crypto Fear & Greed Index from alternative.me."""
    url = "https://api.alternative.me/fng/?limit=1"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Vibe-Trading/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode())
    except Exception as exc:
        logger.debug("Fear & Greed fetch failed: %s", exc)
        return None
    data = body.get("data", [])
    if not data:
        return None
    item = data[0]
    return {
        "value": int(item.get("value", 0)),
        "classification": item.get("value_classification", "unknown"),
    }


class SentimentTool(BaseTool):
    """Analyze market sentiment from text and external indices.

    Two modes:
    - ``sentiment_score``: score any free-text (news headline, tweet, etc.) on [-1, 1]
    - ``fear_greed_index``: fetch the crypto Fear & Greed Index (0-100, lower = more fear)
    """

    name = "sentiment"
    description = (
        "Analyze market sentiment. Two modes: (1) 'sentiment_score' scores "
        "arbitrary text on -1 (bearish) to 1 (bullish), with an optional "
        "'scorer' of 'lexicon' (default) or 'finbert'; (2) 'fear_greed_index' "
        "returns the crypto Fear & Greed Index (0-100, lower = more fear). "
        'Example: {"mode": "sentiment_score", "text": "Tesla beats earnings estimates"}'
    )
    parameters = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "enum": ["sentiment_score", "fear_greed_index"],
                "description": (
                    "'sentiment_score' to score text; "
                    "'fear_greed_index' for the crypto F&G index."
                ),
            },
            "text": {
                "type": "string",
                "description": "Text to analyze (required when mode='sentiment_score').",
            },
            "scorer": {
                "type": "string",
                "enum": list(SCORERS),
                "default": "lexicon",
                "description": (
                    "'lexicon' (default, word list) or 'finbert' (finance-tuned model; "
                    "needs the 'sentiment' extra)."
                ),
            },
        },
        "required": ["mode"],
    }
    repeatable = True
    is_readonly = True

    @public_data_read()
    def execute(self, **kwargs: Any) -> str:
        mode = str(kwargs.get("mode", "")).strip()

        if mode == "fear_greed_index":
            fg = _fetch_fear_greed()
            if fg is None:
                return json.dumps({"ok": False, "error": "Failed to fetch Fear & Greed Index"})
            return json.dumps({"ok": True, "mode": mode, **fg})

        if mode == "sentiment_score":
            text = str(kwargs.get("text", "")).strip()
            if not text:
                return json.dumps({"ok": False, "error": "text is required for mode 'sentiment_score'"})
            scorer = str(kwargs.get("scorer") or "lexicon").strip().lower()
            try:
                result = score_texts([text], scorer)[0]
            except (ValueError, SentimentDependencyError) as exc:
                return json.dumps({"ok": False, "error": str(exc)})
            return json.dumps({"ok": True, "mode": mode, "text": text[:500], **result})

        return json.dumps({"ok": False, "error": f"Unknown mode: {mode!r}"})
