"""Telegram unit tests use the installed SDK or a test-local adapter import."""

import importlib.util
import sys
import types

import pytest


@pytest.fixture
def telegram_adapter(monkeypatch):
    """Keep optional SDK doubles local to one test, even during collection."""
    if importlib.util.find_spec("telegram") is not None:
        from src.channels import telegram

        return telegram

    def _mod(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        monkeypatch.setitem(sys.modules, name, mod)
        return mod

    tg = _mod("telegram")

    class _Accepting:
        def __init__(self, *args, **kwargs) -> None:
            for key, value in kwargs.items():
                setattr(self, key, value)

    for name in (
        "BotCommand",
        "InlineKeyboardButton",
        "InlineKeyboardMarkup",
        "ReactionTypeEmoji",
        "ReplyParameters",
        "Update",
    ):
        setattr(tg, name, _Accepting)

    err = _mod("telegram.error")
    for name in ("BadRequest", "NetworkError", "TimedOut", "RetryAfter"):
        setattr(err, name, type(name, (Exception,), {}))

    ext = _mod("telegram.ext")
    for name in (
        "Application",
        "CallbackQueryHandler",
        "ContextTypes",
        "MessageHandler",
        "filters",
    ):
        setattr(ext, name, _Accepting)

    _mod("telegram.request").HTTPXRequest = _Accepting

    # Load a private module so neither the adapter nor its SDK doubles survive
    # this test in sys.modules or as an attribute on src.channels.
    spec = importlib.util.find_spec("src.channels.telegram")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module
