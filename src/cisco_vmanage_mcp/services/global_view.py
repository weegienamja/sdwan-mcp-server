"""Read-only fleet summaries and scoped, on-demand site evidence."""

from __future__ import annotations

import asyncio
import math
from collections import defaultdict

from .fabrics import EvidenceError, Fabric, Fleet, Site
from .recorder import edge_detail, field

PAGE_SIZE = 8
TIMEOUT = 20


def position(meta: Site | None, rows: list[dict]) -> dict | None:
    if meta and meta.latitude is not None:
        return {"lat": meta.latitude, "lon": meta.longitude, "source": "profile"}
    points = set()
    for row in rows:
        try:
            lat = float(field(row, "latitude", "lat"))
            lon = float(field(row, "longitude", "lon", "lng"))
        except ValueError:
            continue
        if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
            points.add((lat, lon))
    if len(points) != 1:
        return None
    lat, lon = points.pop()
    return {"lat": lat, "lon": lon, "source": "inventory"}


def edge_status(row: dict) -> str:
    reach = field(row, "reachability").lower()
    if reach == "unreachable":
        return "down"
    if reach != "reachable":
        return "unknown"
    state = field(row, "state").lower()
    if state in {"yellow", "orange", "red", "warning", "critical"}:
        return "degraded"
    return "healthy" if state in {"", "green", "normal", "up"} else "unknown"


def summary(fabric: Fabric, site: str, rows: list[dict], complete: bool) -> dict:
    meta = fabric.config.sites.get(site)
    states = [edge_status(row) for row in rows]
    counts = {key: states.count(key) for key in ("down", "degraded", "healthy", "unknown")}
    status = "unknown"
    if complete and states:
        if counts["down"] == len(states):
            status = "down"
        elif counts["down"] or counts["degraded"]:
            status = "degraded"
        elif not counts["unknown"]:
            status = "healthy"
    row = rows[0] if rows else {}
    regions = {field(d, "region", "region-name", "region-id") for d in rows} - {""}
    region = regions.pop() if len(regions) == 1 else "Unassigned"
    return {
        "manager": fabric.config.id,
        "id": site,
        "name": (meta and meta.name) or field(row, "site-name", "siteName", default=f"Site {site}"),
        "region": meta.region if meta else region,
        "city": (meta and meta.city) or field(row, "city"),
        "country": (meta and meta.country) or field(row, "country"),
        "position": position(meta, rows),
        "status": status,
        "edges": len(rows),
        "counts": counts,
        "owner": meta.owner if meta else None,
        "criticality": meta.criticality if meta else None,
    }


async def manager_view(fabric: Fabric, refresh: bool) -> dict:
    cfg = fabric.config
    grouped: dict[str, list[dict]] = defaultdict(list)
    for key in cfg.sites:
        if cfg.permits(key):
            grouped[key] = []
    state, observed = "offline", None
    try:
        async with asyncio.timeout(TIMEOUT):
            inventory = await fabric.devices(refresh=refresh)
        state = "online" if inventory.complete else "partial"
        observed = inventory.observed
        for row in inventory.edges().values():
            grouped[row["site-id"]].append(row)
    except Exception:
        # Never expose Manager errors, URLs, response payloads or credentials.
        state = "offline"
    return {
        "id": cfg.id,
        "state": state,
        "observed": observed,
        "sites": [summary(fabric, key, rows, state == "online") for key, rows in grouped.items()],
    }


async def overview(fleet: Fleet, refresh: bool) -> list[dict]:
    return list(await asyncio.gather(*(manager_view(f, refresh) for f in fleet.fabrics.values())))


async def inspect_edge(fabric: Fabric, ip: str, row: dict) -> dict:
    result = {
        "ip": ip,
        "hostname": field(row, "host-name", "hostname", default=ip),
        "version": field(row, "version"),
        "status": edge_status(row),
        "evidence": None,
    }
    try:
        async with asyncio.timeout(TIMEOUT):
            detail = await edge_detail(fabric, ip, row, include_hashes=False)
        session = detail.session
        paths: dict[str, dict] = {}
        for sample in detail.samples:
            metrics = paths.setdefault(sample.local_color, {})
            for key in ("loss_percent", "latency_ms", "jitter_ms"):
                value = getattr(sample, key)
                if value is not None and math.isfinite(value) and value >= 0:
                    metrics[key] = max(metrics.get(key, value), value)
        result["evidence"] = {
            "partial": bool(session.issues),
            "bfd": [session.bfd_up, session.bfd_down],
            "control": [session.control_up, session.control_down],
            "paths": paths,
            "observed": session.observed_at.timestamp(),
        }
    except Exception:
        return result
    return result


async def inspect_site(fleet: Fleet, manager: str, site: str, offset: int) -> dict:
    fabric = fleet.select(manager)
    fabric.check_site(site)
    if not site or offset < 0 or offset % PAGE_SIZE:
        raise EvidenceError("Invalid selection")
    # Revalidate membership on every page, even if the overview is cached.
    async with asyncio.timeout(TIMEOUT):
        inventory = await fabric.devices(refresh=True)
    if not inventory.complete:
        raise RuntimeError("Incomplete inventory")
    rows = inventory.edges(site)
    meta = fabric.config.sites.get(site)
    if (not rows and not meta) or (offset and offset >= len(rows)):
        raise EvidenceError("Unavailable site")
    addresses = sorted(rows)[offset : offset + PAGE_SIZE]
    details = await asyncio.gather(*(inspect_edge(fabric, ip, rows[ip]) for ip in addresses))
    return {
        "site": summary(fabric, site, list(rows.values()), True),
        "observed": inventory.observed,
        "services": meta.services if meta else (),
        "timezone": meta.timezone if meta else None,
        "circuits": [c.model_dump() for c in meta.circuits] if meta else [],
        "devices": details,
        "pageSize": PAGE_SIZE,
        "offset": offset,
    }
