"""Hangul and kana text must tokenize, so such memories can be recalled."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.memory.persistent import PersistentMemory, _tokenize
from src.memory.search_index import MemorySearchIndex


@pytest.mark.parametrize("text", ["메모리 검색", "ひらがなのメモ", "メモリ"])
def test_tokenizer_keeps_hangul_and_kana_words(text: str) -> None:
    assert _tokenize(text)


def test_fts_query_keeps_hangul_word() -> None:
    assert '"메모리"' in MemorySearchIndex._sanitize_fts_query("메모리 검색")


def test_korean_memory_is_recalled_for_korean_query(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VT_MEMORY_FTS_INDEX", "0")
    pm = PersistentMemory(memory_dir=tmp_path)
    pm.add(
        "메모리 검색 설정",
        "메모리 검색은 항상 최신 결과를 사용한다",
        "project",
        description="사용자 선호: 메모리 검색 설정",
    )

    titles = [entry.title for entry in pm.find_relevant("메모리 검색 방식이 뭐였지?")]

    assert "메모리 검색 설정" in titles
