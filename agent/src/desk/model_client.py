"""Desk report locale and bounded model submission."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re
from typing import TYPE_CHECKING

import yaml

from src.kernel.contracts import LLMResponse
from src.providers.settings import ProviderConfig

from .lead_receipts import _chat_with_usage

if TYPE_CHECKING:
    from src.providers.chat import ChatLLM


@dataclass(frozen=True, slots=True)
class _InputCalibration:
    overhead: int
    calibration_id: str | None = None

    def __post_init__(self) -> None:
        if type(self.overhead) is not int or self.overhead < 0:
            raise ValueError("Desk input overhead must be a nonnegative integer")


def _input_calibration(config: dict, snapshot: ProviderConfig) -> _InputCalibration:
    model = config["model_budgets"].get(snapshot.provider, {}).get(snapshot.model, {})
    calibration = model.get("input_calibration")
    if calibration:
        endpoint = sha256(snapshot.base_url.rstrip("/").encode("utf-8")).hexdigest()
        if endpoint == calibration["endpoint_sha256"]:
            return _InputCalibration(calibration["overhead"], calibration["id"])
    return _InputCalibration(config["default_model_budgets"]["input_overhead"])


def _submit_bounded_chat(
    model: ChatLLM, messages: list[dict], *, tools: list[dict] | None,
    timeout: float, admit: Callable[[int, int], None],
) -> LLMResponse:
    return _chat_with_usage(model, messages, tools=tools, timeout=timeout, admit=admit)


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
