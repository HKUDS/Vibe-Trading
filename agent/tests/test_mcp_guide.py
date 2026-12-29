import json
from pathlib import Path

import pytest

from src.config.schema import MCPServerConfig


def test_omdo_example_is_valid_external_mcp_config():
    guide = Path(__file__).resolve().parents[2] / "guides" / "mcp.md"
    examples = guide.read_text(encoding="utf-8").split("```json\n")[1:]
    for example in examples:
        servers = json.loads(example.split("```", 1)[0]).get("mcpServers", {})
        if "omdo" in servers:
            config = MCPServerConfig.model_validate(servers["omdo"])
            assert config.url == "https://omdo.dev/mcp"
            assert config.type == "streamableHttp"
            assert config.headers == {"X-API-Key": "YOUR_OMDO_API_KEY"}
            assert not config.readonly_tools
            return
    pytest.fail("Missing OMDO MCP example")
