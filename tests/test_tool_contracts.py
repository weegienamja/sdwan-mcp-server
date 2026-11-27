"""Cross-cutting contracts shared by every MCP tool."""

from __future__ import annotations

import inspect
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from cisco_vmanage_mcp import __version__
from cisco_vmanage_mcp.server import mcp
from cisco_vmanage_mcp.tools import (
    alarm_tools,
    config_tools,
    device_tools,
    diagnostic_tools,
    health_tools,
    policy_tools,
    tunnel_tools,
    version_tools,
)

TOOL_MODULES = (
    alarm_tools,
    config_tools,
    device_tools,
    diagnostic_tools,
    health_tools,
    policy_tools,
    tunnel_tools,
    version_tools,
)


def _tool_functions():
    for module in TOOL_MODULES:
        for name, function in inspect.getmembers(module, inspect.iscoroutinefunction):
            if name.startswith("vmanage_"):
                yield name, function


@pytest.mark.asyncio
async def test_runtime_registry_exposes_21_read_only_tools() -> None:
    tools = await mcp.list_tools()

    assert len(tools) == 21
    assert {tool.name for tool in tools} == {name for name, _ in _tool_functions()}
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is True
        assert tool.annotations.destructiveHint is False
        assert tool.annotations.idempotentHint is True
        assert tool.annotations.openWorldHint is True
        assert "response_format" in tool.inputSchema["properties"]
        for name, field in tool.inputSchema["properties"].items():
            assert field.get("description", "").strip(), (tool.name, name)


def test_mcp_server_reports_package_version() -> None:
    assert mcp._mcp_server.version == __version__


@pytest.mark.asyncio
async def test_catalog_lists_local_schemas_and_declines_every_call(tmp_path) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "cisco_vmanage_mcp.catalog"],
        cwd=tmp_path,
        env={"VMANAGE_CONFIG_FILE": str(tmp_path / "unused.env")},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        assert tools == await mcp.list_tools()
        for tool in tools:
            args = {name: "192.0.2.10" for name in tool.inputSchema.get("required", [])}
            result = await session.call_tool(tool.name, args)
            assert result.isError, tool.name
            assert result.content[0].type == "text"
            assert "Run the Demarc Windows app" in result.content[0].text


def test_every_tool_has_audit_wrapper() -> None:
    tools = list(_tool_functions())

    assert len(tools) == 21
    missing = [
        name
        for name, function in tools
        if getattr(function, "__audit_tool_name__", None) != name
    ]
    assert missing == []
