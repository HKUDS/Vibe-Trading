"""Pin the failure classifier on reasons recorded from real runs (2026-12-10 audit)."""

import pytest

from src.product.failure_notice import FAILURE_KINDS, describe_failure

_DEEPSEEK_402 = (
    "provider_stream_error provider=openai model=deepseek-v4-1-flash-261017: APIStatusError: "
    "Error code: 402 - {'error': {'message': 'Insufficient Balance (request_id: x)', "
    "'type': 'insufficient_balance_error', 'param': None, 'code': 'insufficient_balance_error'}}"
)
_MOONSHOT_CONCURRENCY = (
    "provider_stream_error provider=moonshot model=kimi-k2.6: RateLimitError: Error code: 429 - "
    "{'error': {'message': 'Your account org-x request reached organization (kimi-k2.6) "
    "Concurrency rate limit, limit: 1', 'type': 'rate_limit_reached_error'}}"
)
_MOONSHOT_QUOTA = (
    "provider_stream_error provider=moonshot model=kimi-k2.6: RateLimitError: Error code: 429 - "
    "{'error': {'message': 'Your credit balance is running low for account <org-x>, please recharge', "
    "'type': 'exceeded_current_quota_error'}}"
)


@pytest.mark.parametrize(
    ("reason", "code", "kind", "retryable"),
    [
        (_DEEPSEEK_402, "provider_stream_error", "llm_billing", False),
        (_MOONSHOT_CONCURRENCY, "provider_stream_error", "llm_rate_limit", True),
        (_MOONSHOT_QUOTA, "provider_stream_error", "llm_billing", False),
        ("No custom provider is active; select one in Settings", "agent_loop_error", "llm_not_configured", False),
        ("provider_stream_error provider=x model=y: AuthenticationError: Error code: 401 - {}", None, "llm_auth", False),
        ("provider_stream_error provider=x model=y: APIError: Error code: 503 - overloaded", None, "llm_unavailable", True),
        ("provider_stream_error provider=x model=y: APIConnectionError: Connection error.", None, "llm_unavailable", True),
        ("Error code: 400 - {'error': {'code': 'context_length_exceeded'}}", None, "llm_context_overflow", False),
        ("Error code: 400 - {'error': {'message': 'bad tool schema'}}", None, "llm_bad_request", False),
        ("cancelled", "cancelled", "cancelled", True),
        ("KeyError: 'close'", "agent_loop_error", "internal", True),
        ("", None, "internal", True),
    ],
)
def test_describe_failure_kinds(reason, code, kind, retryable):
    notice = describe_failure(reason, code)
    assert notice.kind == kind
    assert notice.retryable is retryable
    assert notice.kind in FAILURE_KINDS


def test_parses_provider_model_and_status_without_leaking_body():
    notice = describe_failure(_MOONSHOT_QUOTA, "provider_stream_error").to_dict()
    assert notice == {
        "kind": "llm_billing", "retryable": False,
        "provider": "moonshot", "model": "kimi-k2.6", "http_status": 429,
    }
    assert "org-" not in repr(notice)
