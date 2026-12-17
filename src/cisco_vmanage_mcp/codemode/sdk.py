"""The same typed argument contracts drive discovery and execution."""

import inspect
import re
from functools import cache
from typing import Any

from pydantic import BaseModel, ConfigDict, create_model

from cisco_vmanage_mcp.tools.enterprise_tools import OPERATIONS

# Explicit grants. New enterprise tools and parameters require review here.
# Neither caller-supplied identities nor external connectors enter the SDK.
LOCAL = {
    "list_snapshots": (
        "limit offset",
        "items[]: snapshot_id, captured_at, health, coverage, partial",
    ),
    "site_report": (
        "site_id snapshot_id limit offset",
        "health, alarms, devices.items[], missing_sources",
    ),
    "compare_snapshots": (
        "before_id after_id site_id limit offset",
        "verdict, changes.items[]: kind, before, after, site_id, system_ip; alarm_delta, bfd_down_delta, control_down_delta",
    ),
    "incident_timeline": (
        "start end site_id limit offset",
        "events.items[], gaps, longest_repeated_loss, next_check",
    ),
    "find_path_risks": (
        "snapshot_id site_id loss_percent latency_ms jitter_ms limit offset",
        "low_redundancy.items[]: site_id, up_colors; violations.items[]: site_id, color, loss_percent, violations; unknown_sites.items[]",
    ),
    "assess_change_risk": (
        "before_id targets canaries expected after_id assessment_id",
        "precheck, blockers, assessment_id, impacted_sites, verification if after_id supplied",
    ),
    "service_context": (
        "site_id",
        "local_cmdb: owner, criticality, services, circuits[] or null. Local only.",
    ),
    "handover": (
        "site_id snapshot_id destination circuit",
        "preview, content_sha256, delivery_enabled=false",
    ),
}
LIVE = {
    "fleet_inventory": (
        "site_id refresh limit offset",
        "items[]: system_ip, site_id, reachability, version; age_seconds",
    ),
    "routing_evidence": ("system_ip source vpn limit offset", "source, items[], restricted"),
    "explain_path": (
        "system_ip site_id vpn destination application",
        "route_state, candidates[], observed_forwarding (flows disabled)",
    ),
    "preventive_health": (
        "days limit offset",
        "expiring.items[], controllers, cluster, unavailable",
    ),
}
METHODS = {**LOCAL, **LIVE}


@cache
def arguments(name: str) -> type[BaseModel]:
    signature = inspect.signature(OPERATIONS[name])
    fields: dict[str, Any] = {}
    for key in METHODS[name][0].split():
        p = signature.parameters[key]
        fields[key] = (p.annotation, ... if p.default is p.empty else p.default)
    return create_model(
        name, __config__=ConfigDict(extra="forbid", strict=True, allow_inf_nan=False), **fields
    )


def available(live: bool, restricted: bool) -> set[str]:
    names = set(METHODS if live else LOCAL)
    if restricted:
        names.discard("preventive_health")
    return names


def discover(query: str, names: set[str]) -> list[dict]:
    """Return a compact index or the exact method's validated signature."""
    words = set(re.findall(r"[a-z0-9]+", query.lower()))
    matches = []
    for name in sorted(names):
        description = inspect.getdoc(OPERATIONS[name]) or ""
        if name == "service_context":
            description = "Look up local ownership, criticality, services and carrier circuits."
        terms = set(re.findall(r"[a-z0-9]+", f"{name} {description} {METHODS[name]}".lower()))
        score = len(words & terms)
        item: dict[str, Any] = {"name": name, "live": name in LIVE, "summary": description}
        if query.strip().lower() == name:
            return [
                {
                    **item,
                    "arguments": arguments(name).model_json_schema(),
                    "returns": METHODS[name][1],
                }
            ]
        if not words or score:
            matches.append((score, item))
    return [item for _, item in sorted(matches, key=lambda pair: -pair[0])]
