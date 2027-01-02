"""Invalid PDF page selections must raise, not silently read nothing."""

from __future__ import annotations

import pytest

from src.tools.doc_reader_tool import _parse_pages


@pytest.mark.parametrize("pages", ["999", "0", "abc", "1-999", "0-3", "1,999"])
def test_invalid_page_selection_raises(pages: str) -> None:
    with pytest.raises(ValueError):
        _parse_pages(pages, 20)


def test_valid_page_selection_ok() -> None:
    assert _parse_pages("1,3,5-8", 20) == [0, 2, 4, 5, 6, 7]
    assert _parse_pages("20", 20) == [19]
