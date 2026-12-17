"""Glama's schema-only MCP entry point. Diagnostics run on the user's machine."""

import asyncio

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, TextContent

from cisco_vmanage_mcp import __version__
from cisco_vmanage_mcp.server import mcp

LOCAL_USE = (
    "This Glama release publishes the WANCairn tool schemas. "
    "Run the WANCairn Windows app or the cisco-vmanage-mcp server locally to query your Manager."
)


async def main() -> None:
    catalog = Server("WANCairn", version=__version__, instructions=LOCAL_USE)
    # Share the local schemas, without starting the Manager client or registering its handlers.
    catalog.list_tools()(mcp.list_tools)

    @catalog.call_tool()
    async def local_only(name: str, arguments: dict) -> CallToolResult:
        return CallToolResult(isError=True, content=[TextContent(type="text", text=LOCAL_USE)])

    async with stdio_server() as (reader, writer):
        await catalog.run(reader, writer, catalog.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
