"""Tests for the sentiment analysis tool."""

import json
import sys
import types
from unittest.mock import patch

import pytest

from src.tools import sentiment_tool as st
from src.tools.sentiment_tool import (
    SentimentTool,
    _score_text,
    _tokenize,
)


class TestTokenize:
    def test_empty(self):
        assert _tokenize("") == []

    def test_punctuation_only(self):
        assert _tokenize("!!! $$$") == []

    def test_mixed(self):
        tokens = _tokenize("Tesla beats earnings ESTIMATES!!!")
        assert "tesla" in tokens
        assert "beats" in tokens
        assert "earnings" in tokens
        assert "estimates" in tokens
        assert "!!!" not in " ".join(tokens)

    def test_typographic_quotes_dashes_and_ellipsis(self):
        # Headlines from news feeds use curly quotes, em/en dashes and "…";
        # a lexicon word touching one of them must still be counted.
        tokens = _tokenize("Analysts turn “bullish” ‘again’")
        assert tokens == ["analysts", "turn", "bullish", "again"]
        assert _tokenize("Shares surge—analysts upgrade") == [
            "shares", "surge", "analysts", "upgrade"
        ]
        assert _tokenize("rally–then slump…") == ["rally", "then", "slump"]

    def test_hyphenated_compounds_stay_dropped(self):
        # "short-term" must not score as "short", nor "profit-taking" as "profit".
        assert _tokenize("short-term profit-taking") == []


class TestScoreText:
    def test_curly_quoted_headline_is_not_neutral(self):
        r = _score_text("Analysts turn “bullish” on chipmakers")
        assert r == {"score": 1.0, "positive": 1, "negative": 0}

    def test_strongly_bullish(self):
        r = _score_text("profit surge growth rally record beat upgrade strong")
        assert r["score"] == 1.0
        assert r["positive"] == 8
        assert r["negative"] == 0

    def test_strongly_bearish(self):
        r = _score_text("crash plunge loss decline drop scandal weak downgrade")
        assert r["score"] == -1.0
        assert r["positive"] == 0
        assert r["negative"] == 8

    def test_neutral(self):
        r = _score_text("Tesla announced quarterly results today")
        assert r["score"] == 0.0
        assert r["positive"] == 0
        assert r["negative"] == 0

    def test_flat_is_neutral(self):
        """'flat' was removed from negative terms — financial neutral."""
        r = _score_text("markets flat today")
        assert r["score"] == 0.0

    def test_mixed(self):
        r = _score_text("profit beat expectations but future outlook worry decline")
        # profit, beat = 2 pos; worry, decline = 2 neg; (2-2)/4 = 0
        assert r["score"] == 0.0

    def test_slightly_bullish(self):
        r = _score_text("earnings beat profit growth outlook worry")
        # 4 positive (beat, profit, growth) vs 1 negative (worry) → (3-1)/4 = 0.5
        # Actually: beat, profit, growth = 3 pos; worry = 1 neg; score = (3-1)/4 = 0.5
        assert r["score"] == 0.5

    def test_real_headlines(self):
        """Verify scoring makes sense on realistic financial headlines."""
        assert _score_text("Tesla crushes earnings estimates, stock surges")["score"] > 0.5
        assert _score_text("Company warns of revenue miss, shares plunge")["score"] < -0.5
        assert _score_text("Fed holds rates steady as expected")["score"] == 0.0

    def test_empty_text(self):
        r = _score_text("")
        assert r["score"] == 0.0
        assert r["positive"] == 0

    def test_no_alpha_tokens(self):
        r = _score_text("123 456 !!! ???")
        assert r["score"] == 0.0

    def test_lexicons_are_disjoint(self):
        from src.tools.sentiment_tool import _NEGATIVE, _POSITIVE
        assert _POSITIVE & _NEGATIVE == frozenset()

    def test_new_low_is_bearish(self):
        r = _score_text("shares tumbled to a new low today")
        assert r["score"] < 0
        assert r["negative"] == 1
        assert r["positive"] == 0


class TestSentimentTool:
    def test_missing_mode(self):
        tool = SentimentTool()
        result = json.loads(tool.execute())
        assert result["ok"] is False
        assert "Unknown mode" in result["error"]

    def test_unknown_mode(self):
        tool = SentimentTool()
        result = json.loads(tool.execute(mode="invalid"))
        assert result["ok"] is False

    def test_sentiment_score_missing_text(self):
        tool = SentimentTool()
        result = json.loads(tool.execute(mode="sentiment_score"))
        assert result["ok"] is False
        assert "text" in result["error"]

    def test_sentiment_score_success(self):
        tool = SentimentTool()
        result = json.loads(tool.execute(mode="sentiment_score", text="profit surge growth"))
        assert result["ok"] is True
        assert result["score"] == 1.0

    def test_sentiment_text_truncated(self):
        tool = SentimentTool()
        long_text = "bullish " * 1000
        result = json.loads(tool.execute(mode="sentiment_score", text=long_text))
        assert result["ok"] is True
        assert len(result["text"]) <= 500

    def test_fear_greed_success(self):
        tool = SentimentTool()
        mock_data = json.dumps({
            "data": [{"value": "28", "value_classification": "Fear"}]
        }).encode()
        with patch("urllib.request.urlopen", return_value=type("m", (), {"read": lambda s: mock_data, "__enter__": lambda s: s, "__exit__": lambda s,*a: None})()):
            result = json.loads(tool.execute(mode="fear_greed_index"))
        assert result["ok"] is True
        assert result["value"] == 28
        assert result["classification"] == "Fear"

    def test_fear_greed_failure(self):
        tool = SentimentTool()
        with patch("urllib.request.urlopen", side_effect=OSError("network down")):
            result = json.loads(tool.execute(mode="fear_greed_index"))
        assert result["ok"] is False
        assert "Failed to fetch" in result["error"]

    def test_fear_greed_empty_data(self):
        tool = SentimentTool()
        mock_data = json.dumps({"data": []}).encode()
        with patch("urllib.request.urlopen", return_value=type("m", (), {"read": lambda s: mock_data, "__enter__": lambda s: s, "__exit__": lambda s,*a: None})()):
            result = json.loads(tool.execute(mode="fear_greed_index"))
        assert result["ok"] is False

    def test_fear_greed_malformed_json(self):
        tool = SentimentTool()
        mock_data = b"not json"
        with patch("urllib.request.urlopen", return_value=type("m", (), {"read": lambda s: mock_data, "__enter__": lambda s: s, "__exit__": lambda s,*a: None})()):
            result = json.loads(tool.execute(mode="fear_greed_index"))
        assert result["ok"] is False

    def test_fear_greed_missing_value(self):
        tool = SentimentTool()
        mock_data = json.dumps({"data": [{"value_classification": "Neutral"}]}).encode()
        with patch("urllib.request.urlopen", return_value=type("m", (), {"read": lambda s: mock_data, "__enter__": lambda s: s, "__exit__": lambda s,*a: None})()):
            result = json.loads(tool.execute(mode="fear_greed_index"))
        assert result["ok"] is True
        assert result["value"] == 0  # default int

    def test_sentiment_unicode(self):
        """Non-ASCII text should not crash."""
        tool = SentimentTool()
        result = json.loads(tool.execute(mode="sentiment_score", text="特斯拉 profit 增长 surge 🚀"))
        assert result["ok"] is True
        assert result["score"] == 1.0  # profit + surge

    def test_sentiment_very_long(self):
        """Very long text should not crash or timeout."""
        tool = SentimentTool()
        result = json.loads(tool.execute(mode="sentiment_score", text="profit " * 5000))
        assert result["ok"] is True
        # 5000 "profit" tokens → all positive → score = 1.0
        assert result["score"] == 1.0

    def test_sentiment_no_alpha(self):
        tool = SentimentTool()
        result = json.loads(tool.execute(mode="sentiment_score", text="12345 67890 !@#$%"))
        assert result["ok"] is True
        assert result["score"] == 0.0

    def test_non_string_text_coerced(self):
        """Non-string text should be coerced to string, not crash."""
        tool = SentimentTool()
        result = json.loads(tool.execute(mode="sentiment_score", text=12345))
        assert result["ok"] is True
        assert isinstance(result["text"], str)

    def test_non_string_mode_coerced(self):
        """Non-string mode should be coerced."""
        tool = SentimentTool()
        result = json.loads(tool.execute(mode=999))
        assert result["ok"] is False


# ── Optional FinBERT scorer (Hugging Face pipeline stubbed; nothing is downloaded) ──


class _FakeFinbert:
    """Stands in for the transformers pipeline: records calls, answers from a fixed table."""

    PROBS = {
        "Shares plunge after the profit warning": {
            "positive": 0.02,
            "negative": 0.95,
            "neutral": 0.03,
        },
        "Revenue beat estimates": {"positive": 0.90, "negative": 0.04, "neutral": 0.06},
    }

    def __init__(self):
        self.calls = []

    def __call__(self, texts, **kwargs):
        self.calls.append((list(texts), kwargs))
        default = {"positive": 0.1, "negative": 0.1, "neutral": 0.8}
        return [
            [{"label": k, "score": v} for k, v in self.PROBS.get(t, default).items()]
            for t in texts
        ]


@pytest.fixture
def fake_finbert(monkeypatch):
    fake = _FakeFinbert()
    monkeypatch.setattr(st, "_load_finbert", lambda: fake)
    return fake


class TestFinbertScorer:
    def test_default_is_still_the_lexicon_and_never_loads_finbert(self, monkeypatch):
        def boom():
            raise AssertionError("FinBERT must not load for the default scorer")

        monkeypatch.setattr(st, "_load_finbert", boom)
        result = json.loads(
            SentimentTool().execute(mode="sentiment_score", text="profit surge")
        )
        assert (
            result["ok"] is True
            and result["scorer"] == "lexicon"
            and result["score"] == 1.0
        )

    def test_finbert_returns_net_score_and_all_three_probabilities(self, fake_finbert):
        result = json.loads(
            SentimentTool().execute(
                mode="sentiment_score",
                text="Shares plunge after the profit warning",
                scorer="finbert",
            )
        )
        assert result["ok"] is True and result["scorer"] == "finbert"
        assert result["score"] == pytest.approx(0.02 - 0.95)
        assert result["label"] == "negative"
        assert result["probabilities"] == {
            "positive": 0.02,
            "negative": 0.95,
            "neutral": 0.03,
        }
        assert result["model"] == "ProsusAI/finbert@0bc2ac1"

    def test_finbert_output_has_every_shared_key_of_the_lexicon_output(
        self, fake_finbert
    ):
        lex = json.loads(
            SentimentTool().execute(
                mode="sentiment_score", text="Revenue beat estimates"
            )
        )
        fin = json.loads(
            SentimentTool().execute(
                mode="sentiment_score", text="Revenue beat estimates", scorer="finbert"
            )
        )
        shared = {"ok", "mode", "text", "scorer", "score", "label"}
        assert shared <= set(lex) and shared <= set(fin)
        for key in ("score",):
            assert isinstance(lex[key], float) and isinstance(fin[key], float)
            assert -1.0 <= fin[key] <= 1.0
        assert lex["label"] in st._FINBERT_LABELS and fin["label"] in st._FINBERT_LABELS

    def test_batching_scores_unique_texts_once_shortest_first_with_the_pinned_limits(
        self, fake_finbert
    ):
        texts = [
            "Revenue beat estimates",
            "Shares plunge after the profit warning",
            "Revenue beat estimates",
            "",
        ]
        out = st.score_texts(texts, scorer="finbert")
        assert len(fake_finbert.calls) == 1
        sent, kwargs = fake_finbert.calls[0]
        assert sent == [
            "Revenue beat estimates",
            "Shares plunge after the profit warning",
        ]
        assert kwargs == {
            "batch_size": st.FINBERT_BATCH_SIZE,
            "truncation": True,
            "max_length": st.FINBERT_MAX_TOKENS,
        }
        assert [r["label"] for r in out] == [
            "positive",
            "negative",
            "positive",
            "neutral",
        ]
        assert out[3]["probabilities"] == {
            "positive": None,
            "negative": None,
            "neutral": None,
        }

    def test_missing_extra_gives_a_named_error_naming_the_install_command(
        self, monkeypatch
    ):
        st._load_finbert.cache_clear()
        monkeypatch.setitem(
            sys.modules, "transformers", None
        )  # import fails as if not installed
        result = json.loads(
            SentimentTool().execute(
                mode="sentiment_score", text="Revenue beat", scorer="finbert"
            )
        )
        assert result["ok"] is False
        assert 'pip install "vibe-trading-ai[sentiment]"' in result["error"]
        with pytest.raises(st.SentimentDependencyError):
            st.score_texts(["Revenue beat"], scorer="finbert")
        st._load_finbert.cache_clear()

    def test_pipeline_is_loaded_at_the_pinned_revision(self, monkeypatch):
        st._load_finbert.cache_clear()
        seen = {}

        def fake_pipeline(task, **kwargs):
            seen.update(task=task, **kwargs)
            return _FakeFinbert()

        monkeypatch.setitem(
            sys.modules, "transformers", types.SimpleNamespace(pipeline=fake_pipeline)
        )
        st._load_finbert()
        assert seen == {
            "task": "text-classification",
            "model": "ProsusAI/finbert",
            "revision": st.FINBERT_REVISION,
            "top_k": None,
        }
        st._load_finbert.cache_clear()

    def test_unknown_scorer_is_rejected(self):
        result = json.loads(
            SentimentTool().execute(mode="sentiment_score", text="x y", scorer="vader")
        )
        assert result["ok"] is False and "unknown scorer" in result["error"]

    def test_prepare_text_joins_title_and_body(self):
        assert (
            st.prepare_text("  Apple  beats ", "\nstrong   iPhone sales ")
            == "Apple beats strong iPhone sales"
        )
        assert st.prepare_text(None, "body only") == "body only"
        assert st.prepare_text("", None) == ""
