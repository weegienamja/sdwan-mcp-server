"""FastMCP server definition and tool registration."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from anyio import move_on_after
from mcp.server.fastmcp import FastMCP

from cisco_vmanage_mcp import __version__
from cisco_vmanage_mcp.services.fabrics import Fleet
from cisco_vmanage_mcp.telemetry import (
    initialize_ide_telemetry,
    shutdown_ide_telemetry,
)
from cisco_vmanage_mcp.tools import (
    alarm_tools,
    config_tools,
    device_tools,
    diagnostic_tools,
    health_tools,
    policy_tools,
    read_only_annotations,
    tunnel_tools,
    version_tools,
)
from cisco_vmanage_mcp.tools.code_tools import CODE_TOOLS
from cisco_vmanage_mcp.tools.enterprise_tools import ENTERPRISE_TOOLS

# Suppress noisy HTTP request logs that pollute MCP stdio transport
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


PROFILED = "DEMARC_FABRICS_FILE" in os.environ
MODE = os.getenv("DEMARC_TOOL_MODE", "classic")
CODE_LIVE = os.getenv("DEMARC_CODE_LIVE", "0")
if MODE not in {"classic", "hybrid", "code"} or CODE_LIVE not in {"0", "1"}:
    raise RuntimeError("Use DEMARC_TOOL_MODE=classic|hybrid|code and DEMARC_CODE_LIVE=0|1.")


@asynccontextmanager
async def app_lifespan(_server: FastMCP):
    """Bind the tool surface and the grants to the same process configuration."""
    if (
        PROFILED != ("DEMARC_FABRICS_FILE" in os.environ)
        or MODE != os.getenv("DEMARC_TOOL_MODE", "classic")
        or CODE_LIVE != os.getenv("DEMARC_CODE_LIVE", "0")
    ):
        raise RuntimeError("Restart the MCP server after changing its deployment profile.")
    fleet = Fleet.from_environment()
    state = {
        "fleet": fleet,
        "operator": next(iter(fleet.fabrics.values())).operator,
        "code_live": CODE_LIVE == "1",
        "code_slots": asyncio.Semaphore(2),
    }
    if not PROFILED and MODE != "code":
        state["vmanage"] = fleet.select("default").reader
    try:
        if not PROFILED:
            await initialize_ide_telemetry()
        yield state
    finally:
        # The transport can cancel its whole task group while the lifespan is unwinding.
        with move_on_after(10, shield=True):
            await fleet.close()
            if not PROFILED:
                await shutdown_ide_telemetry()


mcp = FastMCP(
    "cisco_vmanage_mcp",
    lifespan=app_lifespan,
)
# Official FastMCP currently exposes the low-level version only after construction.
mcp._mcp_server.version = __version__

LEGACY_TOOLS = (
    (alarm_tools.vmanage_list_alarms, "List Active Alarms"),
    (alarm_tools.vmanage_get_alarm_count, "Get Alarm Counts"),
    (alarm_tools.vmanage_list_events, "List System Events"),
    (config_tools.vmanage_get_running_config, "Get Running Config"),
    (device_tools.vmanage_list_devices, "List SD-WAN Devices"),
    (device_tools.vmanage_get_device_status, "Get Device Status"),
    (device_tools.vmanage_get_device_counters, "Get Device Counters"),
    (device_tools.vmanage_get_device_interfaces, "Get Device Interfaces"),
    (diagnostic_tools.vmanage_assess_fabric_health, "Assess Fabric Health (Correlated)"),
    (diagnostic_tools.vmanage_diagnose_device, "Diagnose Device (Deep Analysis)"),
    (diagnostic_tools.vmanage_pre_change_validation, "Pre-Change Validation"),
    (diagnostic_tools.vmanage_incident_summary, "Incident Summary"),
    (health_tools.vmanage_get_system_status, "Get System Status"),
    (health_tools.vmanage_get_control_status, "Get Control Connections"),
    (health_tools.vmanage_get_fabric_summary, "Get Fabric Summary"),
    (policy_tools.vmanage_list_policies, "List vSmart Policies"),
    (policy_tools.vmanage_list_templates, "List Device Templates"),
    (tunnel_tools.vmanage_list_tunnels, "List Device Tunnels"),
    (tunnel_tools.vmanage_get_bfd_sessions, "Get BFD Sessions"),
    (tunnel_tools.vmanage_get_omp_peers, "Get OMP Peers"),
    (version_tools.vmanage_check_version, "Check Server Version"),
)
# Legacy tool calls have no fabric/site argument. Never expose them on a scoped connection.
CLASSIC_TOOLS = ENTERPRISE_TOOLS if PROFILED else LEGACY_TOOLS + ENTERPRISE_TOOLS
REGISTERED_TOOLS = {
    "classic": CLASSIC_TOOLS,
    "hybrid": CLASSIC_TOOLS + CODE_TOOLS,
    "code": CODE_TOOLS,
}[MODE]
for function, title in REGISTERED_TOOLS:
    mcp.add_tool(function, annotations=read_only_annotations(title))


def main():
    """Entry point for the MCP server."""
    mcp.run()


if __name__ == "__main__":
    main()
