"""Normalize the report locale for Desk entry points."""

import re
from functools import lru_cache
from pathlib import Path

import yaml


_LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}")


@lru_cache(maxsize=1)
def _report_locales() -> dict[str, str]:
    path = Path(__file__).with_name("desk.yaml")
    return {locale.casefold(): locale for locale in yaml.safe_load(path.read_text(encoding="utf-8"))["report_locales"]}


def _report_language(language: str | None) -> str:
    if language is None:
        return "en"
    if not isinstance(language, str) or not _LANGUAGE_TAG.fullmatch(language):
        raise ValueError("Desk language must be a locale tag, such as en or zh-CN.")
    return _report_locales().get(language.casefold(), "en")
