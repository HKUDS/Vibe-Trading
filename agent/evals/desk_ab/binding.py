"""Public provider metadata shared with the archived worker."""

from hashlib import sha256
import re
from urllib.parse import urlsplit


_GENERATION_FIELDS = (
    "langchain_temperature", "langchain_reasoning_effort", "langchain_max_tokens", "anthropic_max_tokens",
    "langchain_use_responses_api", "vibe_trading_deepseek_adapter", "vibe_trading_anthropic_prompt_cache",
    "timeout_seconds", "max_retries",
)


def provider_binding(config) -> dict:
    """Bind a resolved provider to its public settings and sanitized route.

    Args:
        config: Immutable provider settings supplied to the model client.

    Returns:
        JSON-safe provider selection and generation settings.

    Raises:
        ValueError: If the provider has no usable endpoint host or public model label.
    """
    try:
        from src.run_store.models import public_model_metadata, public_provider_metadata
    except ModuleNotFoundError as exc:
        # The archived D1 interpreter runs this same file against its original checkout.
        if exc.name != "src.run_store":
            raise
        from src.swarm.models import public_model_metadata, public_provider_metadata
    from src.tools.redaction import redact_text

    provider = public_provider_metadata(config.provider)
    model = public_model_metadata(config.model)
    if not provider or not model or (provider, model) != (config.provider, config.model):
        raise ValueError("The provider and model must have public experiment labels")
    endpoint = urlsplit(config.base_url)
    if (endpoint.scheme not in {"http", "https"} or not endpoint.hostname
            or not re.fullmatch(r"[a-z0-9.:-]+", endpoint.hostname)):
        raise ValueError("The provider snapshot requires a public endpoint host")
    path = endpoint.path
    for secret in (config.api_key, config.auth_token):
        if secret:
            escaped = "".join(
                f"(?:{re.escape(char)}|(?i:" + "".join(f"%{byte:02x}" for byte in char.encode()) + "))"
                for char in secret
            )
            path = re.sub(escaped, "[credential]", path)
    path_digest = sha256(redact_text(path).encode()).hexdigest()
    options = {name: getattr(config.options, name) for name in _GENERATION_FIELDS}
    return {
        "provider": provider, "model": model, "backend": config.backend, "endpoint_host": endpoint.hostname,
        "endpoint_port": endpoint.port, "endpoint_scheme": endpoint.scheme,
        "endpoint_path_sha256": path_digest, "generation": options,
    }
