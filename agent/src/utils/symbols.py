"""Pure symbol normalization shared by market data and broker adapters."""


def normalize_base(symbol: str) -> str:
    """Normalize an MT5-style instrument while preserving its broker suffix.

    Args:
        symbol: Symbol with optional separators or a project ``.FX`` tag.

    Returns:
        Uppercase symbol without separators or the trailing ``.FX`` tag.
        Broker suffixes remain, so EURUSDm becomes EURUSDM.
    """
    token = symbol.strip().upper()
    if token.endswith(".FX"):
        token = token[: -len(".FX")]
    for separator in ("/", "-", "_", " "):
        token = token.replace(separator, "")
    return token
