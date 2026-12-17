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
    enterprise_tools,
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
    enterprise_tools,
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
async def test_runtime_registry_exposes_35_read_only_tools() -> None:
    tools = await mcp.list_tools()

    assert len(tools) == 35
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
            args: dict = {name: "192.0.2.10" for name in tool.inputSchema.get("required", [])}
            args.update({name:["edge"] for name in ("targets","canaries","expected") if name in args})
            if "source" in args:
                args["source"]="bgp_routes"
            if "vpn" in args:
                args["vpn"]=1
            if "start" in args:
                args.update(start="2026-01-01T00:00Z",end="2026-01-01T01:00Z")
            result = await session.call_tool(tool.name, args)
            assert result.isError, tool.name
            assert result.content[0].type == "text"
            assert "Run the WANCairn Windows app" in result.content[0].text


def test_every_tool_has_audit_wrapper() -> None:
    tools = list(_tool_functions())

    assert len(tools) == 35
    missing = [
        name
        for name, function in tools
        if getattr(function, "__audit_tool_name__", None) != name
    ]
    assert missing == []


@pytest.mark.asyncio
async def test_public_tool_bounds_are_in_the_actual_mcp_schemas():
    schemas = {tool.name: tool.inputSchema["properties"] for tool in await mcp.list_tools()}
    for fields in schemas.values():
        if "limit" in fields:
            assert fields["limit"]["minimum"] == 1
            assert fields["limit"]["maximum"] == 100
            assert fields["offset"]["minimum"] == 0
        assert fields["response_format"]["enum"] == ["markdown", "json"]
    lookback = schemas["vmanage_list_alarms"]["hours_back"]
    assert (lookback["minimum"], lookback["maximum"]) == (0, 168)
    assert schemas["vmanage_list_tunnels"]["include_path_quality"]["default"] is False
