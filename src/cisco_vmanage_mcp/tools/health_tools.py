"""System health and fabric summary MCP tools."""

import json
from collections import Counter

from mcp.server.fastmcp import Context

from cisco_vmanage_mcp.services.audit import audit_tool
from cisco_vmanage_mcp.services.evidence import severity_available
from cisco_vmanage_mcp.services.health_check import assess_fabric_health
from cisco_vmanage_mcp.tools.parameters import ResponseFormat, SystemIP
from cisco_vmanage_mcp.utils.errors import handle_api_error
from cisco_vmanage_mcp.utils.formatters import (
    _safe_str,
    format_control_connections_markdown,
    format_fabric_summary_markdown,
    format_system_status_markdown,
)


@audit_tool("vmanage_get_system_status")
async def vmanage_get_system_status(
    system_ip: SystemIP,
    ctx: Context,
    response_format: ResponseFormat = "markdown",
) -> str:
    """Get system-level stats for a device: CPU load, memory, disk usage, uptime.

    Requires the device system IP. Use vmanage_list_devices to find valid system IPs.
    """
    try:
        vmanage = ctx.request_context.lifespan_context["vmanage"]
        data = await vmanage.get(
            "/dataservice/device/system/status",
            params={"deviceId": system_ip},
        )

        statuses = data.get("data", [])

        if response_format == "json":
            return json.dumps(
                {
                    "system_ip": system_ip,
                    "status": [
                        {
                            "cpu_load_1min": _safe_str(s.get("min1_avg")),
                            "cpu_load_5min": _safe_str(s.get("min5_avg")),
                            "cpu_load_15min": _safe_str(s.get("min15_avg")),
                            "mem_used": _safe_str(s.get("mem_used")),
                            "mem_free": _safe_str(s.get("mem_free")),
                            "disk_used": _safe_str(s.get("disk_used")),
                            "disk_avail": _safe_str(s.get("disk_avail")),
                            "uptime": _safe_str(s.get("uptime")),
                        }
                        for s in statuses
                    ],
                },
                indent=2,
            )
        else:
            return format_system_status_markdown(statuses, system_ip)

    except Exception as e:
        return handle_api_error(e)


@audit_tool("vmanage_get_control_status")
async def vmanage_get_control_status(
    system_ip: SystemIP,
    ctx: Context,
    response_format: ResponseFormat = "markdown",
) -> str:
    """Get control connections for a device: peer type, peer system IP, state, uptime.

    Critical for verifying vSmart/vBond connectivity. If control connections
    are down, the device cannot receive policies or route updates.

    Requires the device system IP.
    """
    try:
        vmanage = ctx.request_context.lifespan_context["vmanage"]
        data = await vmanage.get(
            "/dataservice/device/control/connections",
            params={"deviceId": system_ip},
        )

        connections = data.get("data", [])

        if response_format == "json":
            return json.dumps(
                {
                    "system_ip": system_ip,
                    "count": len(connections),
                    "connections": [
                        {
                            "peer_type": _safe_str(c.get("peer-type")),
                            "peer_system_ip": _safe_str(c.get("system-ip")),
                            "state": _safe_str(c.get("state")),
                            "uptime": _safe_str(c.get("uptime")),
                        }
                        for c in connections
                    ],
                },
                indent=2,
            )
        else:
            return format_control_connections_markdown(connections, system_ip)

    except Exception as e:
        return handle_api_error(e)


@audit_tool("vmanage_get_fabric_summary")
async def vmanage_get_fabric_summary(
    ctx: Context,
    response_format: ResponseFormat = "markdown",
) -> str:
    """Get an overall SD-WAN fabric health summary.

    This is a composite tool that calls multiple endpoints internally and
    synthesises the results into a single overview. It returns:
    - Total devices by type (controllers vs WAN edges)
    - Reachable vs unreachable device counts
    - Device state summary (green/yellow/red)
    - Alarm counts by severity
    - Total BFD sessions across all WAN edges
    - List of any unreachable devices

    This is the best tool to call first for a quick overview of fabric health.
    """
    try:
        vmanage = ctx.request_context.lifespan_context["vmanage"]

        report = await assess_fabric_health(vmanage)
        roles = Counter(d.device_type for d in report.devices)
        states = Counter(d.state for d in report.devices)
        edges = [d for d in report.devices if d.device_type == "vedge"]
        counts = report.alarm_counts
        known = severity_available(counts)
        summary = {
            "partial": report.partial,
            "incomplete_sources": report.incomplete_sources,
            "controllers": len(report.devices) - len(edges),
            "vmanage_count": roles["vmanage"],
            "vsmart_count": roles["vsmart"],
            "vbond_count": roles["vbond"],
            "wan_edges": len(edges),
            "wan_edges_reachable": sum(d.reachable for d in edges),
            "wan_edges_unreachable": sum(not d.reachable for d in edges),
            "state_green": states["green"],
            "state_yellow": states["yellow"],
            "state_red": states["red"],
            "alarm_counts": counts,
            **{
                f"alarms_{severity.lower()}": counts.get(severity, 0) if known else None
                for severity in ("Critical", "Major", "Medium", "Minor")
            },
            "total_bfd_sessions": report.total_edge_bfd,
            "unreachable_devices": [
                {"hostname": d.hostname, "system_ip": d.system_ip, "site_id": d.site_id}
                for d in report.devices if not d.reachable
            ],
        }

        if response_format == "json":
            return json.dumps(summary, indent=2)
        else:
            return format_fabric_summary_markdown(summary)

    except Exception as e:
        return handle_api_error(e)
