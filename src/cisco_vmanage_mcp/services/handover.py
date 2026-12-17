"""Project evidence to a specific audience. No transmission or workflow mutations."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Sequence
from typing import Any

from cisco_vmanage_mcp.services.connectors import ConnectorRegistry, build_default_registry
from cisco_vmanage_mcp.services.fabrics import EvidenceError, Fabric
from cisco_vmanage_mcp.services.history import History, project
from cisco_vmanage_mcp.services.investigations import sanitize_investigation_data
from cisco_vmanage_mcp.services.persistence import canonical_sha256

CAPABILITIES = {
    "cmdb": "ownership",
    "servicenow": "incidents",
    "splunk": "events",
    "thousandeyes": "alerts",
}
PUBLIC_FIELDS = {
    "cmdb": ("circuit_id", "provider", "owner", "service", "criticality", "color"),
    "servicenow": ("number", "state", "priority", "assignment_group", "opened_at"),
    "splunk": ("event_id", "event_type", "timestamp", "severity", "count"),
    "thousandeyes": ("alertId", "testId", "alertType", "severity", "startDate", "endDate"),
}


async def service_context(
    fabric: Fabric,
    site: str,
    hours: int,
    sources: Sequence[str],
    registry: ConnectorRegistry | None = None,
) -> dict:
    fabric.check_site(site)
    cfg = fabric.config
    meta = cfg.sites.get(site)
    if not set(sources) <= set(cfg.connectors):
        raise EvidenceError("External feed not enabled for this fabric.")
    if sources and not meta:
        raise EvidenceError("External evidence requires a site in the authorised service map.")
    result: dict[str, Any] = {
        "site_id": site,
        "local_cmdb": meta.service_context() if meta else None,
        "window_hours": hours,
        "external": [],
        "partial": not bool(meta),
    }
    if not sources:
        return result
    registry = registry or build_default_registry()

    async def collect(source: str) -> dict:
        evidence = await registry.collect(
            CAPABILITIES[source], {"site_id": site, "window_hours": hours}, connector_ids={source}
        )
        rows = []
        rejected = 0
        for event in evidence.items:
            data = event.data
            if (
                str(data.get("site_id", data.get("site-id", ""))) != site
                or data.get("fabric", cfg.id) != cfg.id
            ):
                rejected += 1
                continue
            selected = {
                key: str(data[key])[:120]
                for key in PUBLIC_FIELDS[source]
                if isinstance(data.get(key), (str, int, float))
            }
            if not selected:
                rejected += 1
                continue
            rows.append(sanitize_investigation_data(selected))
        state = evidence.sources[0].state if evidence.sources else "disabled"
        return {
            "source": source,
            "state": state,
            "items": rows[:25],
            "excluded": rejected,
            "partial": state != "ok" or bool(rejected) or len(rows) > 25,
        }

    results = await asyncio.gather(*(collect(source) for source in sorted(set(sources))))
    result.update(external=results, partial=not meta or any(r["partial"] for r in results))
    return result


def handover(
    fabric: Fabric, ref: str | None, site: str, audience: str, circuit: str | None
) -> dict:
    fabric.check_site(site)
    cfg = fabric.config
    s = project(History(fabric).get(ref), site)
    if not s.devices:
        raise EvidenceError("No authorised site evidence in this snapshot.")
    meta = cfg.sites.get(site)
    edges = [d for d in s.devices if d.kind == "edge"]
    affected = sum(d.reachable is False for d in edges)
    missing = sum(d.reachable is None for d in edges)
    counts = Counter(e.kind for e in s.records)
    common: dict[str, Any] = {
        "captured_at": s.captured_at.isoformat(),
        "health": s.health,
        "edges": len(edges),
        "unreachable_edges": affected,
        "unknown_edges": missing,
        "partial": s.partial,
        "checks": ["reachability", "BFD", "control connections", "application routes", "alarms"],
        "uncertainty": "Incomplete observations. Verify the missing sources."
        if s.partial
        else "Point-in-time observations. Root cause and user impact unconfirmed.",
    }
    # Derive anonymous aliases only. Never include incoming messages, usernames or raw configurations.
    aliases = {
        d.system_ip: f"edge-{i}" for i, d in enumerate(sorted(edges, key=lambda d: d.system_ip), 1)
    }
    path_rows = [
        {
            "device": aliases[p.system_ip],
            "color": p.local_color,
            "observed_at": (
                s.sessions[p.system_ip].path_observed_at or s.sessions[p.system_ip].observed_at
            ).isoformat()
            if p.system_ip in s.sessions
            else None,
            "latency_ms": p.latency_ms,
            "jitter_ms": p.jitter_ms,
            "loss_percent": p.loss_percent,
        }
        for p in s.sla_samples
        if p.system_ip in aliases
    ]
    common["oldest_observation"] = min(
        s.source_freshness.values(), default=s.captured_at
    ).isoformat()
    common["next_owner"] = "Network operations"
    common["next_check"] = "Check alternate transports and correlate with service monitoring."
    if audience == "carrier":
        matches = [c for c in (meta.circuits if meta else ()) if c.reference == circuit]
        if len(matches) != 1:
            raise EvidenceError("Select one authorised circuit reference for a carrier handover.")
        selected = matches[0]
        if not selected.system_ip and len(edges) != 1:
            raise EvidenceError("A shared site needs an explicit circuit-to-edge binding.")
        ip = selected.system_ip or edges[0].system_ip
        if ip not in aliases:
            raise EvidenceError("Circuit is not bound to an observed edge.")
        preview = {
            "circuit": selected.reference,
            "captured_at": common["captured_at"],
            "measurements": [
                {k: v for k, v in row.items() if k not in {"color", "device"}}
                for row in path_rows
                if row["device"] == aliases[ip] and row["color"] == selected.color
            ][:25],
            "request": "Please check circuit performance during the observed interval.",
            "uncertainty": common["uncertainty"],
        }
        if not preview["measurements"]:
            raise EvidenceError("No matching path measurements for this circuit.")
    elif audience == "tac":
        preview = {
            **common,
            "record_counts": dict(counts),
            "paths": path_rows[:50],
            "circuits": [
                {"alias": f"circuit-{i}", "color": c.color, "edge": aliases.get(c.system_ip or "")}
                for i, c in enumerate(meta.circuits if meta else (), 1)
            ][:50],
            "devices": [
                {
                    "alias": aliases[d.system_ip],
                    "health": d.health,
                    "reachable": d.reachable,
                    "bfd_up": s.sessions[d.system_ip].bfd_up if d.system_ip in s.sessions else None,
                    "control_up": s.sessions[d.system_ip].control_up
                    if d.system_ip in s.sessions
                    else None,
                }
                for d in edges[:50]
            ],
        }
    else:
        title = f"Site {site} SD-WAN {s.health}. {affected} of {len(edges)} edges unreachable."
        internal = {
            **common,
            "next_owner": meta.owner if meta else "Network operations",
            "site": site,
            "services": meta.services if meta else [],
            "owner": meta.owner if meta else None,
            "criticality": meta.criticality if meta else "unknown",
        }
        body = f"{title} Observed {common['captured_at']}. {common['uncertainty']} {common['next_check']}"
        if audience == "servicenow":
            preview = {
                "short_description": title,
                "description": body,
                "category": "network",
                "assignment_group": internal["owner"],
                "evidence": internal,
            }
        elif audience == "teams":
            preview = {"type": "message", "text": body}
        elif audience == "webex":
            preview = {"markdown": body}
        elif audience == "manager":
            preview = internal
        elif audience == "noc":
            preview = {
                **internal,
                "records": dict(counts),
                "snapshot_id": s.id,
                "circuits": [c.reference for c in meta.circuits] if meta else [],
                "sources_missing": s.incomplete_sources[:25],
                "paths": path_rows[:50],
            }
        else:
            raise EvidenceError("Unknown handover audience.")
    safe = sanitize_investigation_data(preview)
    return {
        "destination": audience,
        "delivery_enabled": False,
        "partial": s.partial,
        "preview": safe,
        "content_sha256": canonical_sha256(safe),
    }
