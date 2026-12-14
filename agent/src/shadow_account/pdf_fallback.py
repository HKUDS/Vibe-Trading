"""Register shared fonts for offline PDF generation."""

from __future__ import annotations

import logging
from pathlib import Path

from .fonts import system_cjk_candidates

logger = logging.getLogger(__name__)

# reportlab's TTFont only understands TrueType-flavored fonts. The first
# candidate that registers wins; .ttc files are tried with subfontIndex=0.
_FONT_FAMILY = "VibeShadowCJK"
_font_ready: bool = False  # probe ran; says nothing about what it found
_font_family: str = _FONT_FAMILY  # family actually usable after the probe


def _ensure_font() -> str:
    """Register a CJK-capable TTF once and return the family name to use."""
    global _font_ready, _font_family
    if _font_ready:
        return _font_family

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    bundled = Path(__file__).parent / "assets" / "VibeCJK-Regular.ttf"
    for path in [bundled, *system_cjk_candidates()]:
        try:
            pdfmetrics.registerFont(TTFont(_FONT_FAMILY, str(path), subfontIndex=0))
        except Exception:
            continue
        _font_ready = True
        _font_family = _FONT_FAMILY
        return _font_family

    # An unembedded CID face can parse correctly yet render as a blank page
    # in viewers without an Asian language pack. Never return such a PDF.
    raise RuntimeError("No embeddable CJK font found; reinstall the package's bundled font asset")
