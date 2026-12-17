"""Scoped, read-only enterprise MCP workflows."""

import asyncio
import inspect
import json
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import wraps
from typing import Annotated, Any, Literal, cast

from mcp.server.fastmcp import Context
from pydantic import Field

from cisco_vmanage_mcp.services.audit import audit_tool
from cisco_vmanage_mcp.services.change_risk import assess
from cisco_vmanage_mcp.services.fabrics import EvidenceError, Fabric, Fleet, Name
from cisco_vmanage_mcp.services.handover import handover, service_context
from cisco_vmanage_mcp.services.history import History, page, project, summary
from cisco_vmanage_mcp.services.paths import explain, path_risks, preventive, routing
from cisco_vmanage_mcp.services.recorder import field
from cisco_vmanage_mcp.tools.parameters import PageOffset, PageSize, ResponseFormat, SystemIP

FabricID = Annotated[
    Name,
    Field(
        description="Authorised fabric alias returned by vmanage_list_fabrics. Never a hostname."
    ),
]
SiteID = Annotated[
    Name, Field(description="Exact site ID within the selected fabric and operator grant.")
]
SiteFilter = Annotated[
    Name | None,
    Field(description="Limit the result to one authorised site ID. Omit for all permitted sites."),
]
Snapshot = Annotated[
    Name | None,
    Field(description="Retained snapshot ID in this fabric. Omit for the newest capture."),
]
Before = Annotated[Name, Field(description="Identifier of the baseline snapshot in this fabric.")]
After = Annotated[
    Name, Field(description="Identifier of a distinct later snapshot from the same fabric.")
]
Stamp = Annotated[
    str,
    Field(
        min_length=11,
        max_length=40,
        description="ISO 8601 timestamp including Z or an explicit UTC offset.",
    ),
]
VPN = Annotated[
    int,
    Field(ge=0, le=65535, description="Numeric service VPN ID. Routes in other VPNs are excluded."),
]
Target = Annotated[str, Field(min_length=1, max_length=200)]
Source = Literal[
    "bgp_neighbors",
    "bgp_routes",
    "omp_received",
    "omp_advertised",
    "tloc_received",
    "tloc_advertised",
    "bfd",
    "quality",
    "sla_classes",
    "cloud_onramp",
    "forwarding",
]
Feed = Literal["thousandeyes", "splunk", "servicenow", "cmdb"]
Audience = Literal["noc", "manager", "servicenow", "teams", "webex", "tac", "carrier"]

# Typed, unformatted operations. Each transport validates and audits its own calls.
OPERATIONS: dict[str, Callable[..., Awaitable[dict]]] = {}


def workflow(func):
    """One deterministic output contract, one audit event and no upstream exception text."""
    signature = inspect.signature(func)
    OPERATIONS[func.__name__.removeprefix("vmanage_")] = func

    @wraps(func)
    async def run(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        name = bound.arguments.get("fabric")
        try:
            data = await func(*args, **kwargs)
            if name:
                data = {"fabric": name, **data}
            if bound.arguments["response_format"] == "json":
                return json.dumps(data, default=str, allow_nan=False)
            title = func.__name__.removeprefix("vmanage_").replace("_", " ").title()
            lines = [f"## {title}"]
            if data.get("partial"):
                lines.append("**Partial evidence.** Check coverage and missing sources.")
            for key, value in data.items():
                if isinstance(value, (dict, list, tuple)):
                    lines.extend(
                        [
                            "",
                            f"### {key.replace('_', ' ').title()}",
                            "~~~json",
                            json.dumps(value, default=str, indent=2, allow_nan=False),
                            "~~~",
                        ]
                    )
                else:
                    lines.append(f"- {key.replace('_', ' ')}: {value}")
            return "\n".join(lines)
        except EvidenceError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            return f"Error: Evidence unavailable ({type(exc).__name__}). Check fabric access and source health."

    cast(Any, run).__signature__ = signature.replace(return_annotation=str)
    return audit_tool(func.__name__)(run)


def _fleet(ctx: Context) -> Fleet:
    return ctx.request_context.lifespan_context["fleet"]


@workflow
async def vmanage_list_fabrics(ctx: Context, response_format: ResponseFormat = "json") -> dict:
    """List local authorised aliases, collection intervals and permitted evidence sources without connecting."""
    return {
        "fabrics": [
            {
                "fabric": name,
                "restricted": f.config.restricted,
                "max_edges": f.config.max_edges,
                "interval_seconds": f.config.interval_seconds,
                "external_feeds": f.config.connectors,
            }
            for name, f in _fleet(ctx).fabrics.items()
        ]
    }


@workflow
async def vmanage_fleet_inventory(
    ctx: Context,
    fabric: FabricID = "default",
    site_id: SiteFilter = None,
    refresh: Annotated[
        bool, Field(description="Bypass the short inventory cache for a fresh read.")
    ] = False,
    limit: PageSize = 25,
    offset: PageOffset = 0,
    response_format: ResponseFormat = "json",
) -> dict:
    """List scoped inventory with sample time and changes since the last inventory refresh."""
    f = _fleet(ctx).select(fabric)
    f.check_site(site_id)
    inv = await f.devices(refresh=refresh)
    items = [
        {
            "system_ip": ip,
            "site_id": row["site-id"],
            "hostname": field(row, "host-name"),
            "type": row["device-type"],
            "version": field(row, "version"),
            "model": field(row, "device-model"),
            "reachability": field(row, "reachability"),
            "state": field(row, "state"),
        }
        for ip, row in sorted(inv.rows.items())
        if site_id is None or row["site-id"] == site_id
    ]
    return {
        "partial": not inv.complete,
        "age_seconds": round(time.time() - inv.observed, 2),
        "scope_changes": inv.changes if inv.complete else None,
        "fabric_capture_budget": f.config.capture_budget(len(inv.edges()))
        if inv.complete
        else None,
        **page(items, limit, offset),
    }


@workflow
async def vmanage_fleet_health(ctx: Context, response_format: ResponseFormat = "json") -> dict:
    """Compare latest retained evidence across fabrics, including oldest-source age, missing reads and coverage."""

    def status(f: Fabric) -> dict:
        try:
            s = History(f).get()
            age = (
                datetime.now(UTC) - min(s.source_freshness.values(), default=s.captured_at)
            ).total_seconds()
            return {
                "fabric": f.config.id,
                **summary(s),
                "age_seconds": round(age, 1),
                "stale": age > 2 * f.config.interval_seconds or age < 0,
            }
        except Exception:
            return {"fabric": f.config.id, "health": "unknown", "partial": True, "stale": True}

    rows = await asyncio.gather(
        *(asyncio.to_thread(status, f) for f in _fleet(ctx).fabrics.values())
    )
    return {"partial": any(r["partial"] or r["stale"] for r in rows), "fabrics": rows}


@workflow
async def vmanage_list_snapshots(
    ctx: Context,
    fabric: FabricID = "default",
    limit: PageSize = 25,
    offset: PageOffset = 0,
    response_format: ResponseFormat = "json",
) -> dict:
    """Discover retained snapshot IDs, coverage, freshness and missing evidence, newest first."""
    return await asyncio.to_thread(History(_fleet(ctx).select(fabric)).listing, limit, offset)


@workflow
async def vmanage_site_report(
    site_id: SiteID,
    ctx: Context,
    fabric: FabricID = "default",
    snapshot_id: Snapshot = None,
    limit: PageSize = 25,
    offset: PageOffset = 0,
    response_format: ResponseFormat = "json",
) -> dict:
    """Review site device health, software, attachments, transport redundancy and alarm evidence from one capture."""
    f = _fleet(ctx).select(fabric)
    f.check_site(site_id)
    full = await asyncio.to_thread(History(f).get, snapshot_id)
    s = project(full, site_id)
    if not s.devices:
        raise EvidenceError("Site not observed in this snapshot.")
    devices = [
        {
            **d.model_dump(exclude={"device_uuid"}),
            "sessions": s.sessions[d.system_ip].model_dump(mode="json")
            if d.system_ip in s.sessions
            else None,
        }
        for d in s.devices
    ]
    return {
        "snapshot_id": s.id,
        "captured_at": s.captured_at,
        "site_id": site_id,
        "partial": s.partial,
        "health": s.health,
        "alarms": s.alarm_counts,
        "record_counts": dict(Counter(e.kind for e in s.records)),
        "missing_sources": s.incomplete_sources[:20],
        "devices": page(devices, limit, offset),
    }


@workflow
async def vmanage_compare_snapshots(
    before_id: Before,
    after_id: After,
    ctx: Context,
    fabric: FabricID = "default",
    site_id: SiteFilter = None,
    limit: PageSize = 25,
    offset: PageOffset = 0,
    response_format: ResponseFormat = "json",
) -> dict:
    """Compare reachability, sessions, configuration hashes, path measurements and attachment changes."""
    return await asyncio.to_thread(
        History(_fleet(ctx).select(fabric)).compare, before_id, after_id, site_id, limit, offset
    )


@workflow
async def vmanage_incident_timeline(
    start: Stamp,
    end: Stamp,
    ctx: Context,
    fabric: FabricID = "default",
    site_id: SiteFilter = None,
    limit: PageSize = 50,
    offset: PageOffset = 0,
    response_format: ResponseFormat = "json",
) -> dict:
    """Replay up to 31 days of observed changes and events in order, with gaps and explicit uncertainty."""
    return await asyncio.to_thread(
        History(_fleet(ctx).select(fabric)).timeline, start, end, site_id, limit, offset
    )


@workflow
async def vmanage_routing_evidence(
    system_ip: SystemIP,
    source: Annotated[
        Source,
        Field(description="Fixed real-time routing, BFD, SLA, Cloud OnRamp or forwarding dataset."),
    ],
    ctx: Context,
    fabric: FabricID = "default",
    vpn: Annotated[
        int | None,
        Field(ge=0, le=65535, description="Optional VPN filter for routes or BGP neighbours."),
    ] = None,
    limit: PageSize = 25,
    offset: PageOffset = 0,
    response_format: ResponseFormat = "json",
) -> dict:
    """Read BGP, OMP, forwarding, TLOC, BFD, application SLA or Cloud OnRamp evidence on one authorised edge."""
    return await routing(_fleet(ctx).select(fabric), system_ip, source, vpn, limit, offset)


@workflow
async def vmanage_explain_path(
    system_ip: SystemIP,
    site_id: SiteID,
    vpn: VPN,
    destination: Annotated[
        str,
        Field(
            max_length=80, description="Destination IP or CIDR for longest-prefix route selection."
        ),
    ],
    application: Annotated[
        str,
        Field(
            min_length=1,
            max_length=100,
            description="Application name for intent, Cloud OnRamp and optional flow matching.",
        ),
    ],
    ctx: Context,
    fabric: FabricID = "default",
    include_flows: Annotated[
        bool,
        Field(
            description="Opt into application flow evidence on a full-fabric profile. Only matching transport labels and times are returned."
        ),
    ] = False,
    response_format: ResponseFormat = "json",
) -> dict:
    """Explain route candidates, SLA violations, operator intent and evidence of actual forwarding separately."""
    return await explain(
        _fleet(ctx).select(fabric), system_ip, site_id, vpn, destination, application, include_flows
    )


@workflow
async def vmanage_find_path_risks(
    ctx: Context,
    fabric: FabricID = "default",
    snapshot_id: Snapshot = None,
    site_id: SiteFilter = None,
    loss_percent: Annotated[
        float, Field(ge=0, le=100, description="Maximum loss percentage for this screen.")
    ] = 1,
    latency_ms: Annotated[
        float, Field(ge=0, le=60000, description="Maximum latency in milliseconds.")
    ] = 150,
    jitter_ms: Annotated[
        float, Field(ge=0, le=60000, description="Maximum jitter in milliseconds.")
    ] = 30,
    limit: PageSize = 25,
    offset: PageOffset = 0,
    response_format: ResponseFormat = "json",
) -> dict:
    """Find measured threshold violations and sites with zero or one up BFD transport color."""
    return await asyncio.to_thread(
        path_risks,
        _fleet(ctx).select(fabric),
        snapshot_id,
        site_id,
        {"latency_ms": latency_ms, "jitter_ms": jitter_ms, "loss_percent": loss_percent},
        limit,
        offset,
    )


@workflow
async def vmanage_assess_change_risk(
    before_id: Before,
    targets: Annotated[
        list[Target],
        Field(
            min_length=1,
            max_length=500,
            description="Distinct baseline edge system IPs, unique hostnames or UUIDs.",
        ),
    ],
    canaries: Annotated[
        list[Target],
        Field(
            min_length=1, max_length=500, description="First-wave devices within the target set."
        ),
    ],
    expected: Annotated[
        list[Target],
        Field(
            min_length=1,
            max_length=20,
            description="Per-target outcomes. Use reachable, healthy, configuration_changed or template=, group=, profile=, policy=, version= followed by the exact ID or version.",
        ),
    ],
    ctx: Context,
    fabric: FabricID = "default",
    after_id: Annotated[
        Name | None,
        Field(
            description="Optional later snapshot for read-only verification of all listed targets."
        ),
    ] = None,
    assessment_id: Annotated[
        str | None,
        Field(
            max_length=64,
            description="Digest returned by the precheck. Required with after_id to prevent changing the reviewed scope.",
        ),
    ] = None,
    response_format: ResponseFormat = "json",
) -> dict:
    """Review change targets, service impact, canaries and rollback signals. Never approves or applies changes."""
    return await asyncio.to_thread(
        assess,
        _fleet(ctx).select(fabric),
        before_id,
        targets,
        canaries,
        expected,
        after_id,
        assessment_id,
    )


@workflow
async def vmanage_service_context(
    site_id: SiteID,
    ctx: Context,
    fabric: FabricID = "default",
    sources: Annotated[
        list[Feed] | None,
        Field(
            max_length=4,
            description="Explicit approved external reads. Omit for the local CMDB only. External reads send site ID and time window.",
        ),
    ] = None,
    window_hours: Annotated[
        int,
        Field(
            ge=1, le=168, description="Lookback hours sent to explicitly selected evidence feeds."
        ),
    ] = 24,
    response_format: ResponseFormat = "json",
) -> dict:
    """Join site ownership, circuits and critical services with optional ServiceNow, CMDB, ThousandEyes and Splunk evidence."""
    return await service_context(_fleet(ctx).select(fabric), site_id, window_hours, sources or [])


@workflow
async def vmanage_handover(
    site_id: SiteID,
    ctx: Context,
    fabric: FabricID = "default",
    snapshot_id: Snapshot = None,
    destination: Annotated[
        Audience, Field(description="Preview audience or destination. No delivery is possible.")
    ] = "noc",
    circuit: Annotated[
        Name | None,
        Field(description="Exact authorised circuit reference. Required for a carrier preview."),
    ] = None,
    response_format: ResponseFormat = "json",
) -> dict:
    """Produce a repeatable audience-specific incident preview from retained evidence. Nothing is sent or filed."""
    return await asyncio.to_thread(
        handover, _fleet(ctx).select(fabric), snapshot_id, site_id, destination, circuit
    )


@workflow
async def vmanage_preventive_health(
    ctx: Context,
    fabric: FabricID = "default",
    days: Annotated[
        int, Field(ge=1, le=365, description="Certificate expiry warning window in days.")
    ] = 45,
    limit: PageSize = 25,
    offset: PageOffset = 0,
    response_format: ResponseFormat = "json",
) -> dict:
    """Inspect edge certificates, controller reachability, cluster nodes and bulk state coverage across one fabric."""
    return await preventive(_fleet(ctx).select(fabric), days, limit, offset)


ENTERPRISE_TOOLS = (
    (vmanage_list_fabrics, "List Authorised Fabrics"),
    (vmanage_fleet_inventory, "Read Scoped Inventory"),
    (vmanage_fleet_health, "Compare Fabric Health"),
    (vmanage_list_snapshots, "List Snapshot Coverage"),
    (vmanage_site_report, "Review Site Evidence"),
    (vmanage_compare_snapshots, "Compare Snapshots"),
    (vmanage_incident_timeline, "Replay Incident Timeline"),
    (vmanage_routing_evidence, "Inspect Routing Evidence"),
    (vmanage_explain_path, "Explain Application Path"),
    (vmanage_find_path_risks, "Find Path and Redundancy Risks"),
    (vmanage_assess_change_risk, "Assess Change and Verify Outcomes"),
    (vmanage_service_context, "Review Service and Circuit Ownership"),
    (vmanage_handover, "Preview Incident Handover"),
    (vmanage_preventive_health, "Check Certificates and Controllers"),
)
