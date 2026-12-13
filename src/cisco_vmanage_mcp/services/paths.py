"""Application-aware path analysis. Preserve the distinction between intent, RIB and flows."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import UTC, datetime
from ipaddress import ip_network

from cisco_vmanage_mcp.services.fabrics import EvidenceError, Fabric, Intent
from cisco_vmanage_mcp.services.history import History, page
from cisco_vmanage_mcp.services.recorder import (
    APP_ROUTE_ENDPOINT,
    BFD,
    POLICY,
    active_policy_ids,
    field,
    instant,
    read,
)
from cisco_vmanage_mcp.services.snapshots import SlaSample, app_route_sample

ENDPOINTS = {
    "bgp_neighbors": "/dataservice/device/bgp/neighbors",
    "bgp_routes": "/dataservice/device/bgp/routes",
    "omp_received": "/dataservice/device/omp/routes/received",
    "omp_advertised": "/dataservice/device/omp/routes/advertised",
    "tloc_received": "/dataservice/device/omp/tlocs/received",
    "tloc_advertised": "/dataservice/device/omp/tlocs/advertised",
    "bfd": BFD,
    "quality": APP_ROUTE_ENDPOINT,
    "sla_classes": "/dataservice/device/app-route/sla-class",
    "cloud_onramp": "/dataservice/device/cloudx/applications",
    "forwarding": "/dataservice/device/ip/fib",
    "flows": "/dataservice/device/app/log/flows",
    "policies": POLICY,
}
ROUTES = frozenset({"bgp_routes", "omp_received", "omp_advertised", "forwarding"})
VPN_KEYS = ("vpn-id", "vpnId", "vpn_id", "vpn", "vrf-id")
APP_KEYS = ("application", "app", "application-name", "app-name", "appName", "applicationName")
COLOR_KEYS = ("local-color", "local_color", "color", "egress-color")
REMOTE_KEYS = ("remote-system-ip", "peer-system-ip", "tloc-ip", "system-ip", "ip", "originator")
VISIBLE_FIELDS = (
    "prefix",
    "network",
    "ip-prefix",
    "vpn-id",
    "vpn",
    "vpnId",
    "protocol",
    "state",
    "status",
    "path-status",
    "metric",
    "preference",
    "local-pref",
    "as-path",
    "color",
    "local-color",
    "remote-color",
    "encap",
    "site-id",
    "originator",
    "ip",
    "system-ip",
    "remote-system-ip",
    "peer",
    "peer-addr",
    "peer-state",
    "neighbor",
    "neighbor-address",
    "remote-as",
    "from-peer",
    "to-peer",
    "nexthop",
    "next-hop",
    "tloc-ip",
    "interface",
    "ifname",
    "sla-class-index",
    "sla-class-name",
    "sla-class",
    "name",
    "index",
    "loss",
    "loss-percentage",
    "latency",
    "jitter",
    "average-latency",
    "average-jitter",
    "mean-loss",
    "application",
    "app",
    "app-name",
    "best-interface",
    "best-path",
    "policyName",
    "policyId",
    "isPolicyActivated",
    "lastupdated",
)
SCOPED_FIELDS = frozenset(
    {
        "vpn-id",
        "vpn",
        "vpnId",
        "protocol",
        "state",
        "status",
        "path-status",
        "metric",
        "preference",
        "local-pref",
        "color",
        "local-color",
        "remote-color",
        "encap",
        "peer-state",
        "sla-class-index",
        "loss",
        "latency",
        "jitter",
        "average-latency",
        "average-jitter",
        "mean-loss",
        "lastupdated",
    }
)


def network(value: str):
    try:
        return ip_network(value, strict=False)
    except ValueError:
        raise EvidenceError("Supply an IPv4 or IPv6 destination address or prefix.") from None


def covers(prefix: str, destination: str) -> bool:
    try:
        route, target = ip_network(prefix, strict=False), ip_network(destination, strict=False)
        return (
            route.version == target.version
            and int(route.network_address) <= int(target.network_address)
            and int(route.broadcast_address) >= int(target.broadcast_address)
        )
    except ValueError:
        return False


def prefix(row: dict) -> str:
    value = field(
        row, "prefix", "ip-prefix", "network", "route", "destination", "dest-ip", "ip-address"
    )
    length = field(row, "prefix-length", "prefix-len", "prefixLength", "mask", "plen")
    return f"{value}/{length}" if length and "/" not in value else value


def matches_app(row: dict, app: str) -> bool:
    return field(row, *APP_KEYS).casefold() == app.casefold()


def intent_for(
    fabric: Fabric, site: str, vpn: int, application: str, destination: str
) -> Intent | None:
    options = [
        i
        for i in fabric.config.intents
        if i.site == site
        and i.vpn == vpn
        and i.application.casefold() == application.casefold()
        and covers(i.destination, destination)
    ]
    options.sort(key=lambda i: network(i.destination).prefixlen, reverse=True)
    if len(options) > 1 and options[0].destination == options[1].destination:
        raise EvidenceError("Conflicting application policies in the deployment profile.")
    return options[0] if options else None


def measurements(sample: SlaSample) -> dict:
    return {k: getattr(sample, k) for k in ("latency_ms", "jitter_ms", "loss_percent")}


def breaches(sample: SlaSample, thresholds: dict) -> list[str]:
    return [
        k
        for k, v in measurements(sample).items()
        if v is not None and thresholds.get(k) is not None and v > thresholds[k]
    ]


def sla_thresholds(row: dict) -> dict:
    result = {}
    for metric, names in {
        "latency_ms": ("latency", "latency-ms"),
        "jitter_ms": ("jitter", "jitter-ms"),
        "loss_percent": ("loss", "loss-percentage", "loss-percent"),
    }.items():
        try:
            value = float(field(row, *names))
            if 0 <= value <= (100 if metric == "loss_percent" else 60000):
                result[metric] = value
        except ValueError:
            continue
    return result


def sla_match(row: dict, classes: list[dict], rule: Intent | None) -> dict | None:
    indices = field(row, "sla-class-index", "sla_class_index").replace(",", " ").split()
    for sla in classes:
        name = field(sla, "sla-class-name", "name", "sla-class")
        index = field(sla, "sla-class-index", "index")
        if rule and rule.sla_class:
            if rule.sla_class in (name, index):
                return sla
        elif index in indices:
            return sla
    return None


def select_routes(rows: list[dict], vpn: int, destination: str) -> tuple[list[dict], bool]:
    relevant = []
    valid = True
    for row in rows:
        ident = field(row, *VPN_KEYS)
        if not ident:
            valid = False
        elif ident == str(vpn):
            try:
                net = ip_network(prefix(row), strict=False)
            except ValueError:
                valid = False
                continue
            if covers(str(net), destination):
                relevant.append((net.prefixlen, row))
    longest = max((size for size, _ in relevant), default=-1)
    return [r for size, r in relevant if size == longest], valid


def visible(row: dict, restricted: bool) -> dict:
    return {
        k: field(row, k)
        for k in VISIBLE_FIELDS
        if (not restricted or k in SCOPED_FIELDS) and field(row, k)
    }


async def routing(
    fabric: Fabric, ip: str, source: str, vpn: int | None, limit: int, offset: int
) -> dict:
    inv = await fabric.devices(refresh=fabric.config.restricted)
    inv.require(ip)
    if source not in ENDPOINTS or source in {"policies", "flows"}:
        raise EvidenceError("Unsupported routing source.")
    path = ENDPOINTS[source]
    rows, ok = await read(fabric, path, {"deviceId": ip})
    if vpn is not None:
        if source not in ROUTES and source != "bgp_neighbors":
            raise EvidenceError("VPN filters apply only to routes and BGP neighbours.")
        ok = ok and all(field(r, *VPN_KEYS) for r in rows)
        rows = [r for r in rows if field(r, *VPN_KEYS) == str(vpn)]
    values = [visible(r, fabric.config.restricted) for r in rows]
    return {
        "system_ip": ip,
        "source": path,
        "partial": not ok or any(not v for v in values),
        "restricted": fabric.config.restricted,
        **page(values, limit, offset),
    }


async def explain(
    fabric: Fabric,
    ip: str,
    site: str,
    vpn: int,
    destination: str,
    application: str,
    include_flows: bool,
) -> dict:
    fabric.check_site(site)
    destination = str(network(destination))
    rule = intent_for(fabric, site, vpn, application, destination)
    scoped = fabric.config.restricted
    if scoped and include_flows:
        raise EvidenceError("Flow evidence requires a full-fabric profile.")
    inv = await fabric.devices(refresh=scoped)
    inv.require(ip, site)
    sources = [
        k for k in ENDPOINTS if (k != "policies" or not scoped) and (k != "flows" or include_flows)
    ]
    results = await asyncio.gather(
        *(
            read(fabric, ENDPOINTS[k], None if k == "policies" else {"deviceId": ip})
            for k in sources
        )
    )
    data = {key: rows for key, (rows, _) in zip(sources, results, strict=True)}
    missing = [k for k, (_, ok) in zip(sources, results, strict=True) if not ok]
    routes = {}
    for kind in sorted(ROUTES):
        routes[kind], valid = select_routes(data[kind], vpn, destination)
        if not valid and kind not in missing:
            missing.append(kind)
    learned = routes["omp_received"] + routes["bgp_routes"]
    fib = routes["forwarding"]
    if fib:
        route_state = "forwarding_entry"
    elif "forwarding" in missing:
        route_state = "learned_only" if learned else "unknown"
    else:
        route_state = "learned_without_forwarding" if learned else "no_matching_route"
    peers = {field(r, *REMOTE_KEYS) for r in routes["omp_received"] if field(r, *REMOTE_KEYS)}
    bfd = defaultdict(set)
    for row in data["bfd"]:
        key = (
            field(row, *REMOTE_KEYS),
            field(row, *COLOR_KEYS),
            field(row, "remote-color", "color"),
        )
        bfd[key].add(field(row, "state", default="unknown").lower())
    tlocs = {
        (field(r, *REMOTE_KEYS), field(r, "color", "remote-color")) for r in data["tloc_received"]
    }
    candidates = []
    for row in data["quality"]:
        sample = app_route_sample(row, ip, site_id=site)
        peer, color = sample.peer_system_ip, sample.local_color
        if peers and peer not in peers:
            continue
        sla = sla_match(row, data["sla_classes"], rule)
        manager_limits = sla_thresholds(sla) if sla else {}
        limits = manager_limits.copy()
        if rule:
            limits.update({k: getattr(rule, k) for k in measurements(sample)})
        states = bfd.get((peer, color, sample.remote_color), set())
        state = next(iter(states)) if len(states) == 1 else "unknown"
        excluded = bool(rule and color in rule.excluded)
        violated = breaches(sample, limits)
        eligible = "unknown"
        if excluded:
            eligible = "excluded"
        elif state == "down" or sample.state == "down":
            eligible = "down"
        elif violated:
            eligible = "sla_violation"
        elif (
            fib
            and peer in peers
            and state == "up"
            and len(limits) == 3
            and all(v is not None for v in measurements(sample).values())
            and (peer, sample.remote_color) in tlocs
        ):
            eligible = "meets_measured_limits"
        candidates.append(
            {
                "peer": "withheld" if scoped else peer,
                "color": color,
                "remote_color": sample.remote_color,
                "route_peer_match": peer in peers if peers else None,
                "bfd": state,
                "received_tloc": (peer, sample.remote_color) in tlocs
                if "tloc_received" not in missing
                else None,
                "policy_preference": rule.preferred.index(color) + 1
                if rule and color in rule.preferred
                else None,
                "sla_class": field(sla, "name", "sla-class-name", "index", "sla-class-index")
                if sla
                else None,
                "limits": limits,
                "limit_source": "operator_policy"
                if rule
                else "manager_sla"
                if limits
                else "unknown",
                "manager_limits": manager_limits,
                "manager_violations": breaches(sample, manager_limits),
                "violations": violated,
                "assessment": eligible,
                **measurements(sample),
            }
        )
    candidates.sort(key=lambda c: (c["policy_preference"] or 999, c["color"], c["peer"]))
    observed = []
    for flow in data.get("flows", []):
        dest = field(flow, "dst-ip", "dest-ip", "destination-ip", "dest_ip")
        if (
            matches_app(flow, application)
            and field(flow, *VPN_KEYS) == str(vpn)
            and covers(destination, dest)
        ):
            color = field(flow, "egress-color", "local-color", "out-color")
            if color:
                stamp = instant(field(flow, "entry_time", "lastupdated", "timestamp"))
                observed.append(
                    {"color": color, "observed_at": stamp.isoformat() if stamp else None}
                )
    if not candidates or any(c["assessment"] == "unknown" for c in candidates):
        missing.append("path_correlation")
    policies = active_policy_ids(data.get("policies", []))
    if policies is None and "policies" not in missing:
        missing.append("policies")
    cloud = [visible(row, scoped) for row in data["cloud_onramp"] if matches_app(row, application)]
    return {
        "site_id": site,
        "system_ip": ip,
        "vpn": vpn,
        "destination": destination,
        "application": application,
        "route_state": route_state,
        "partial": bool(missing),
        "unavailable": missing,
        "sources": {k: {"endpoint": ENDPOINTS[k], "rows": len(data[k])} for k in sources},
        "routes": {k: [visible(r, scoped) for r in rows[:10]] for k, rows in routes.items()},
        "intent": rule.model_dump() if rule else None,
        "active_policy_ids": list(policies[:20])
        if policies is not None and not scoped and "policies" not in missing
        else None,
        "checked_at": datetime.now(UTC).isoformat(),
        "cloud_onramp": cloud[:10],
        "candidates": candidates[:50],
        "candidate_count": len(candidates),
        "observed_forwarding": observed[:20] if observed else "unknown",
        "interpretation": "Operator intent and sampled paths are separate from observed application flows. "
        "A learned route does not prove forwarding.",
    }


def path_risks(
    fabric: Fabric, ref: str | None, site: str | None, limits: dict, limit: int, offset: int
) -> dict:
    fabric.check_site(site)
    s = History(fabric).get(ref)
    groups: dict[str, set[str]] = defaultdict(set)
    issues = []
    paths = defaultdict(list)
    for sample in s.sla_samples:
        paths[sample.system_ip].append(sample)
    unknown = 0
    inputs = 0
    insufficient = set()
    for d in s.devices:
        if d.kind != "edge" or (site and d.site_id != site):
            continue
        inputs += 1
        session = s.sessions.get(d.system_ip)
        if not session or session.issues or d.reachable is None:
            unknown += 1
            insufficient.add(d.site_id)
        up = set(session.colors if session and d.reachable else ())
        groups[d.site_id].update(up)
        for path in paths[d.system_ip]:
            violations = breaches(path, limits)
            if violations:
                issues.append(
                    {
                        "site_id": d.site_id,
                        "system_ip": d.system_ip,
                        "color": path.local_color,
                        "peer": path.peer_system_ip,
                        "violations": violations,
                        **measurements(path),
                    }
                )
    if not inputs:
        raise EvidenceError("No edges at the requested site.")
    single = [
        {"site_id": k, "up_colors": sorted(v)}
        for k, v in sorted(groups.items())
        if len(v) <= 1 and k not in insufficient
    ]
    return {
        "snapshot_id": s.id,
        "captured_at": s.captured_at.isoformat(),
        "partial": s.partial or bool(unknown),
        "limits": limits,
        "missing_edges": unknown,
        "unknown_sites": page(sorted(insufficient), limit, offset),
        "low_redundancy": page(single, limit, offset),
        "violations": page(issues, limit, offset),
        "interpretation": "BFD colors are observed transport labels. Independent physical circuits require CMDB evidence.",
    }


async def preventive(fabric: Fabric, days: int, limit: int, offset: int) -> dict:
    if fabric.config.restricted:
        raise EvidenceError("Controller and certificate checks require a full-fabric profile.")
    inv = await fabric.devices(refresh=True)
    endpoints = {
        "certificates": "/dataservice/certificate/vedge/list",
        "cluster": "/dataservice/clusterManagement/list",
        "system_status": "/dataservice/data/device/state/SystemStatus",
    }
    results = await asyncio.gather(
        *(
            read(fabric, p, {"count": 1000} if k == "system_status" else None)
            for k, p in endpoints.items()
        )
    )
    missing = [k for k, (rows, ok) in zip(endpoints, results, strict=True) if not ok or not rows]
    certs, cluster, resources = (r for r, _ in results)
    now = datetime.now(UTC)
    expiring = []
    unknown = 0
    for cert in certs:
        expiry = instant(
            field(
                cert,
                "expirationDate",
                "expiration-date",
                "validityEndDate",
                "valid-until",
                "notAfter",
                "certificateExpirationDate",
                "expiryDate",
                "expiration",
            )
        )
        if not expiry:
            unknown += 1
        elif (expiry - now).total_seconds() <= days * 86400:
            expiring.append(
                {
                    "device": field(
                        cert,
                        "system-ip",
                        "systemIp",
                        "host-name",
                        "hostName",
                        default="unidentified",
                    ),
                    "expires_at": expiry.isoformat(),
                    "expired": expiry <= now,
                }
            )
    controllers = {}
    for role in ("vmanage", "vsmart", "vbond"):
        members = [r for r in inv.rows.values() if r["device-type"] == role]
        up = sum(field(r, "reachability").lower() == "reachable" for r in members)
        controllers[role] = {
            "visible": len(members),
            "reachable": up,
            "fewer_than_two_reachable": up < 2,
        }
    nodes = [
        {
            "node": field(r, "systemIp", "system-ip", "hostName", "hostname", default="unknown"),
            "state": field(r, "status", "state", "health", "deviceStatus", default="unknown"),
        }
        for r in cluster
    ]
    if any(n["state"] == "unknown" for n in nodes):
        missing.append("cluster_status")
    return {
        "partial": bool(missing or unknown or not inv.complete),
        "unavailable": missing,
        "source_paths": endpoints,
        "controllers": controllers,
        "cluster": nodes[:50],
        "resource_rows": len(resources),
        "expiry_unknown": unknown,
        "certificates_checked": len(certs),
        "expiring": page(sorted(expiring, key=lambda r: r["expires_at"]), limit, offset),
        "warning_days": days,
        "checked_at": now.isoformat(),
    }
