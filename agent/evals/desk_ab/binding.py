"""Public provider metadata shared with the archived worker."""

import re
from urllib.parse import urlsplit


_GENERATION_FIELDS = (
    "langchain_temperature", "langchain_reasoning_effort", "langchain_max_tokens", "anthropic_max_tokens",
    "langchain_use_responses_api", "vibe_trading_deepseek_adapter", "vibe_trading_anthropic_prompt_cache",
    "timeout_seconds", "max_retries",
)


def provider_binding(config) -> dict:
    """Describe the resolved provider without serializing auth or endpoint paths.

    Args:
        config: Immutable provider settings supplied to the model client.

    Returns:
        JSON-safe provider selection and generation settings.

    Raises:
        ValueError: If the provider has no usable endpoint host or public model label.
    """
    from src.swarm.models import public_model_metadata, public_provider_metadata

    provider = public_provider_metadata(config.provider)
    model = public_model_metadata(config.model)
    if not provider or not model or (provider, model) != (config.provider, config.model):
        raise ValueError("The provider and model must have public experiment labels")
    endpoint = urlsplit(config.base_url)
    if not endpoint.hostname or not re.fullmatch(r"[a-z0-9.:-]+", endpoint.hostname):
        raise ValueError("The provider snapshot requires a public endpoint host")
    options = {name: getattr(config.options, name) for name in _GENERATION_FIELDS}
    return {
        "provider": provider, "model": model, "backend": config.backend, "endpoint_host": endpoint.hostname,
        "endpoint_port": endpoint.port, "endpoint_scheme": endpoint.scheme, "generation": options,
    }
