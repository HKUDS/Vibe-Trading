"""Tests for the sentiment analysis tool."""

import json
from unittest.mock import patch

import pytest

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

    @pytest.mark.parametrize("item", [
        {"value_classification": "Neutral"},
        {"value": "", "value_classification": "Neutral"},
        {"value": None},
        {"value": "101"},
    ])
    def test_fear_greed_missing_or_invalid_value_is_an_error_not_zero(self, item):
        # 0 means extreme fear; a reading the API did not give must not become one.
        tool = SentimentTool()
        mock_data = json.dumps({"data": [item]}).encode()
        with patch("urllib.request.urlopen", return_value=type("m", (), {"read": lambda s: mock_data, "__enter__": lambda s: s, "__exit__": lambda s,*a: None})()):
            result = json.loads(tool.execute(mode="fear_greed_index"))
        assert result["ok"] is False

    def test_fear_greed_string_value_parses(self):
        tool = SentimentTool()
        mock_data = json.dumps({"data": [{"value": "0", "value_classification": "Extreme Fear"}]}).encode()
        with patch("urllib.request.urlopen", return_value=type("m", (), {"read": lambda s: mock_data, "__enter__": lambda s: s, "__exit__": lambda s,*a: None})()):
            result = json.loads(tool.execute(mode="fear_greed_index"))
        assert result["ok"] is True and result["value"] == 0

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
