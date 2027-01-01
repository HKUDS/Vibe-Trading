"""Feishu/Lark and WeCom incoming-webhook bearer URLs are scrubbed from text."""

from __future__ import annotations

import json

import pytest

from src.tools.redaction import redact_text, redact_tool_result


@pytest.mark.parametrize(
    "host",
    [
        "open.feishu.cn",
        "open.larksuite.com",
        "OPEN.FEISHU.CN",
        "OPEN.LARKSUITE.COM",
    ],
)
def test_feishu_and_lark_webhook_urls_are_redacted(host: str) -> None:
    secret = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
    url = f"https://{host}/open-apis/bot/v2/hook/{secret}"
    out = redact_text(f"post to {url} failed")
    assert secret not in out
    assert out == f"post to https://{host}/open-apis/bot/v2/hook/[redacted] failed"
    assert redact_text(out) == out


@pytest.mark.parametrize(
    "host",
    [
        "qyapi.weixin.qq.com",
        "QYAPI.WEIXIN.QQ.COM",
    ],
)
def test_wecom_webhook_urls_are_redacted(host: str) -> None:
    secret = "693a91f6-7xxx-4bc4-97a0-0ec2sifa5aaa"
    url = f"https://{host}/cgi-bin/webhook/send?key={secret}"
    out = redact_text(f"webhook post failed: {url}.")
    assert secret not in out
    assert (
        out
        == f"webhook post failed: https://{host}/cgi-bin/webhook/send?key=[redacted]."
    )
    assert redact_text(out) == out


def test_wecom_and_feishu_webhooks_are_redacted_inside_json_tool_results() -> None:
    wecom_secret = "693a91f6-7xxx-4bc4-97a0-0ec2sifa5aaa"
    feishu_secret = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
    payload = {
        "error": (
            f"failed posting to https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={wecom_secret} "
            f"and https://open.feishu.cn/open-apis/bot/v2/hook/{feishu_secret}"
        ),
        "webhook_url": f"https://open.larksuite.com/open-apis/bot/v2/hook/{feishu_secret}",
    }
    out = json.loads(redact_tool_result(json.dumps(payload)))
    serialized = json.dumps(out)
    assert wecom_secret not in serialized
    assert feishu_secret not in serialized
    assert "qyapi.weixin.qq.com/cgi-bin/webhook/send?key=[redacted]" in out["error"]
    assert "open.feishu.cn/open-apis/bot/v2/hook/[redacted]" in out["error"]
    assert (
        out["webhook_url"]
        == "https://open.larksuite.com/open-apis/bot/v2/hook/[redacted]"
    )


def test_short_webhook_lookalikes_are_left_alone() -> None:
    text = (
        "https://open.feishu.cn/open-apis/bot/v2/hook/short "
        "https://open.larksuite.com/open-apis/bot/v2/hook/demo "
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=short"
    )
    assert redact_text(text) == text
