"""Read-only WAN sampling. Only the local collector saves encrypted snapshots."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal, cast

from cryptography.fernet import InvalidToken
from pydantic import BaseModel

from cisco_vmanage_mcp.services.evidence import PAGE_FLAGS, complete_rows, parse_count, rows_from
from cisco_vmanage_mcp.services.fabrics import INVENTORY, EvidenceError, Fabric, Inventory
from cisco_vmanage_mcp.services.health_check import compute_device_health
from cisco_vmanage_mcp.services.persistence import (
    canonical_sha256,
    load_or_create_fernet,
    prepare_private_directory,
    private_sqlite_connection,
)
from cisco_vmanage_mcp.services.snapshots import (
    APP_ROUTE_ENDPOINT,
    DeviceSnapshot,
    FabricSnapshot,
    HealthStatus,
    RecordedEvent,
    SessionState,
    SlaSample,
    SnapshotStore,
    SnapshotStoreError,
    app_route_sample,
    read_configuration_digest,
)

BFD = "/dataservice/device/bfd/sessions"
BULK_BFD = "/dataservice/data/device/state/BFDSessions"
BULK_CONTROL = "/dataservice/data/device/state/ControlConnection"
CONTROL = "/dataservice/device/control/connections"
POLICY = "/dataservice/template/policy/vsmart"
LOGS = {
    "alarm": "/dataservice/alarms",
    "event": "/dataservice/event",
    "audit": "/dataservice/auditlog",
}


def field(row: dict, *names: str, default: str = "") -> str:
    for name in names:
        value = row.get(name)
        if isinstance(value, (int, str, float)) and str(value).strip() not in {"", "--"}:
            return str(value).strip()[:200]
    return default


def instant(value: Any) -> datetime | None:
    try:
        f = float(value)
        return datetime.fromtimestamp(f / 1000 if f > 1e11 else f, UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        try:
            date = datetime.fromisoformat(str(value))
            return date.astimezone(UTC) if date.tzinfo else None
        except (ValueError, OverflowError):
            return None


async def read(fabric: Fabric, path: str, params: dict | None = None) -> tuple[list[dict], bool]:
    try:
        payload = await fabric.reader.get(path, params)
    except Exception:
        return [], False
    if path.startswith("/dataservice/v1/config-group/") and "devices" in payload:
        payload = {**payload, "data": payload["devices"]}
    return rows_from(payload), complete_rows(payload)


def log_query(hours: int) -> dict:
    return {
        "query": json.dumps(
            {
                "query": {
                    "condition": "AND",
                    "rules": [
                        {
                            "field": "entry_time",
                            "type": "date",
                            "operator": "last_n_hours",
                            "value": [str(hours)],
                        }
                    ],
                },
                "sort": [{"field": "entry_time", "type": "date", "order": "desc"}],
            },
            separators=(",", ":"),
        )
    }


async def collect_records(
    fabric: Fabric, inv: Inventory, hours: int
) -> tuple[list[RecordedEvent], list[str]]:
    """Persist identifiers and classifications only. Exclude messages, users and audit bodies."""
    kinds: list[Literal["alarm", "event", "audit"]] = ["alarm", "event"]
    if not fabric.config.restricted:
        kinds.append("audit")
    results = await asyncio.gather(
        *(read(fabric, LOGS[k], None if k == "alarm" else log_query(hours)) for k in kinds)
    )
    records: dict[str, RecordedEvent] = {}
    issues = set()
    for kind, (rows, ok) in zip(kinds, results, strict=True):
        if not ok:
            issues.add(LOGS[kind])
        for row in rows:
            ip = field(row, "system-ip", "system_ip", "deviceId", "vdevice-name")
            site = field(row, "site-id", "site_id", "siteId")
            if kind == "alarm" and not ip and isinstance(row.get("values"), list):
                candidates = {
                    field(value, "system-ip", "system_ip", "deviceId")
                    for value in row["values"]
                    if isinstance(value, dict)
                }
                if len(candidates) == 1:
                    ip = candidates.pop()
            if ip in inv.rows:
                expected = inv.rows[ip]["site-id"]
                if site and expected != site:
                    issues.add(LOGS[kind])
                    continue
                site = expected
            if fabric.config.restricted and (ip not in inv.rows or not fabric.config.permits(site)):
                if kind == "alarm" and (not ip or (site and fabric.config.permits(site))):
                    issues.add(LOGS[kind])
                continue
            stamp = instant(
                field(row, "entry_time", "receive_time", "logtime", "timestamp", "eventTime")
            )
            if not stamp:
                issues.add(LOGS[kind])
                continue
            label = field(
                row,
                "eventname",
                "rule_name_display",
                "type",
                "action",
                "activity",
                "component",
                default=kind,
            )
            name = (
                label
                if not fabric.config.restricted and re.fullmatch(r"[A-Za-z0-9_ .:/-]{1,96}", label)
                else kind
            )
            severity = field(row, "severity", "severity_level", default="unknown").capitalize()
            if severity not in {
                "Critical",
                "Major",
                "Minor",
                "Warning",
                "Medium",
                "Info",
                "Normal",
            }:
                severity = "Unknown"
            ref = canonical_sha256(
                [
                    kind,
                    stamp.isoformat(),
                    site,
                    ip,
                    name,
                    field(row, "uuid", "id", "alarm_uuid", "eventId"),
                ]
            )[:20]
            active = (
                (
                    field(row, "active").lower() not in {"false", "0"}
                    and field(row, "cleared").lower() not in {"true", "1"}
                )
                if kind == "alarm"
                else None
            )
            records[ref] = RecordedEvent(
                observed_at=stamp,
                kind=kind,
                site_id=site or None,
                system_ip=ip or None,
                name=name,
                severity=severity,
                reference=ref,
                active=active,
            )
    return sorted(records.values(), key=lambda e: (e.observed_at, e.reference)), sorted(issues)


def active_policy_ids(policies: list[dict]) -> tuple[str, ...] | None:
    active = []
    for policy in policies:
        state = field(policy, "isPolicyActivated", "activated", "active").lower()
        if state in {"false", "0", "inactive"}:
            continue
        uid = field(policy, "policyId", "policy-id", "id")
        if not uid or state not in {"true", "1", "active"}:
            return None
        active.append(uid)
    return tuple(sorted(active))


async def assignments(
    fabric: Fabric, inv: Inventory
) -> tuple[dict[str, dict], tuple[str, ...] | None, list[str]]:
    """Resolve reviewed template and group IDs to inventory identities."""
    cfg = fabric.config
    if cfg.restricted or not inv.complete:
        return {}, None, []
    by_id = {
        field(d, "uuid", "device-uuid"): ip
        for ip, d in inv.rows.items()
        if field(d, "uuid", "device-uuid")
    }
    result: dict[str, dict] = defaultdict(dict)
    issues = []
    policies, ok = await read(fabric, POLICY)
    active = active_policy_ids(policies)
    if not ok or active is None:
        issues.append(POLICY)
        active = None
    for key, ids in (("template_id", cfg.templates), ("group_id", cfg.config_groups)):
        for uid in ids:
            base = f"/dataservice/v1/config-group/{uid}"
            path = (
                base + "/device/associate"
                if key == "group_id"
                else f"/dataservice/template/device/config/attached/{uid}"
            )
            rows, complete = await read(fabric, path)
            profiles = ()
            if key == "group_id":
                try:
                    group = await fabric.reader.get(base)
                    entries = group.get("profiles")
                    if not isinstance(entries, list):
                        complete = False
                    else:
                        profiles = tuple(
                            sorted(
                                field(p, "id", "profileId") for p in entries if isinstance(p, dict)
                            )
                        )
                        complete = complete and len(profiles) == len(entries) and "" not in profiles
                except Exception:
                    complete = False
            for row in rows:
                ref = field(row, "uuid", "deviceId", "device-id", "id")
                explicit = field(row, "system-ip", "systemIp", "deviceIP", "deviceIp")
                ip = by_id.get(ref) or explicit or ref
                if (
                    ip not in inv.rows
                    or (explicit and explicit != ip)
                    or (key in result[ip] and result[ip][key] != uid)
                ):
                    complete = False
                    continue
                result[ip][key] = uid
                if key == "group_id":
                    result[ip]["profile_ids"] = profiles
            if not complete:
                issues.append(path)
    return result, active, issues


class Detail(BaseModel):
    fingerprint: str
    session: SessionState
    samples: tuple[SlaSample, ...]
    digest: str | None = None


def fingerprint(row: dict) -> str:
    return canonical_sha256(
        [
            row.get(key)
            for key in (
                "system-ip",
                "site-id",
                "uuid",
                "device-uuid",
                "reachability",
                "state",
                "version",
                "bfdSessions",
                "controlConnections",
                "templateId",
                "configGroupId",
                "configurationUpdated",
            )
        ]
    )


class BulkSessions(BaseModel):
    observed_at: datetime
    bfd: list[dict]
    control: list[dict]


async def bulk_index(fabric: Fabric, path: str) -> dict[str, list[dict]]:
    # vdevice-name identifies the LOCAL edge. system-ip can be the remote peer.
    try:
        payload = await fabric.reader.get(path, {"count": 1000})
    except Exception:
        return {}
    page = payload.get("pageInfo")
    if (
        not complete_rows(payload)
        or not isinstance(page, dict)
        or not any(k in page for k in PAGE_FLAGS)
    ):
        return {}
    grouped = defaultdict(list)
    seen = set()
    for row in rows_from(payload):
        ip = field(row, "vdevice-name", "vdevice_name")
        if not ip:
            return {}
        key = field(row, "vdevice-dataKey", "recordId")
        if key and (ip, key) in seen:
            return {}
        seen.add((ip, key))
        grouped[ip].append(row)
    return grouped


async def get_bulk_sessions(
    fabric: Fabric, edges: dict[str, dict], pending: list[str]
) -> dict[str, BulkSessions]:
    if not fabric.config.bulk_sessions or not pending or fabric.config.restricted:
        return {}
    observed = datetime.now(UTC)
    bfd, control = await asyncio.gather(
        bulk_index(fabric, BULK_BFD), bulk_index(fabric, BULK_CONTROL)
    )
    result = {}
    for ip in pending:
        # An empty, incomplete or inconsistent slice is retried using the device-specific GETs.
        if not bfd.get(ip) or not control.get(ip):
            continue
        if any(not field(r, "state") for r in bfd[ip] + control[ip]):
            continue
        if any(not field(r, "local-color", "local_color") for r in bfd[ip]):
            continue
        if any(
            sum(field(r, "state").lower() == "up" for r in subset)
            != parse_count(edges[ip].get(key))
            for subset, key in ((bfd[ip], "bfdSessions"), (control[ip], "controlConnections"))
        ):
            continue
        result[ip] = BulkSessions(observed_at=observed, bfd=bfd[ip], control=control[ip])
    return result


async def edge_detail(
    fabric: Fabric,
    ip: str,
    row: dict,
    bulk: BulkSessions | None = None,
    *,
    include_hashes: bool = True,
) -> Detail:
    cfg = fabric.config
    path_time = datetime.now(UTC)
    observed = bulk.observed_at if bulk else path_time
    paths = [APP_ROUTE_ENDPOINT] if bulk else [BFD, CONTROL, APP_ROUTE_ENDPOINT]
    results = await asyncio.gather(*(read(fabric, path, {"deviceId": ip}) for path in paths))
    issues = {p for p, (_, ok) in zip(paths, results, strict=True) if not ok}
    bfd, control = (bulk.bfd, bulk.control) if bulk else (results[0][0], results[1][0])
    routes = results[-1][0]

    def sessions(data: list[dict], path: str) -> tuple[int | None, int | None]:
        if path in issues or any(
            field(d, "state").lower()
            not in {
                "up",
                "down",
                "init",
                "connect",
                "trying",
                "connecting",
                "inactive",
                "tear_down",
            }
            for d in data
        ):
            issues.add(path)
            return None, None
        up = sum(field(d, "state").lower() == "up" for d in data)
        return up, len(data) - up

    bup, bdown = sessions(bfd, BFD)
    cup, cdown = sessions(control, CONTROL)
    colors = tuple(
        sorted(
            {
                field(d, "local-color", "local_color")
                for d in bfd
                if field(d, "state").lower() == "up" and field(d, "local-color", "local_color")
            }
        )
    )
    if bup and any(
        not field(d, "local-color", "local_color") for d in bfd if field(d, "state").lower() == "up"
    ):
        issues.add(BFD)
    samples = []
    for raw in routes:
        sample = app_route_sample(raw, ip, site_id=row["site-id"])
        if cfg.restricted:
            sample = sample.model_copy(update={"peer_system_ip": "withheld"})
        if (
            None in (sample.loss_percent, sample.jitter_ms, sample.latency_ms)
            or sample.local_color == "unknown"
        ):
            issues.add(APP_ROUTE_ENDPOINT)
        samples.append(sample)
    if bup and not samples:
        issues.add(APP_ROUTE_ENDPOINT)
    digest = None
    if cfg.capture_hashes and include_hashes:
        uid = str(row.get("uuid") or row.get("device-uuid") or "").strip()
        digest = await read_configuration_digest(fabric.reader, uid)
        if not digest:
            issues.add("configuration-hash")
    return Detail(
        fingerprint=fingerprint(row),
        samples=tuple(samples),
        digest=digest,
        session=SessionState(
            observed_at=observed,
            path_observed_at=path_time,
            bulk_sessions=bool(bulk),
            bfd_up=bup,
            bfd_down=bdown,
            control_up=cup,
            control_down=cdown,
            colors=colors,
            issues=tuple(sorted(issues)),
        ),
    )


class Checkpoint:
    """Bounded encrypted edge checkpoints. Reuse only matching, successful and fresh details."""

    def __init__(self, fabric: Fabric):
        self.directory = fabric.directory
        prepare_private_directory(self.directory)
        self.path = self.directory / "progress.sqlite3"
        self.cipher = load_or_create_fernet(
            self.directory / "snapshots.key",
            error_type=SnapshotStoreError,
            error_message="Invalid local recorder key.",
        )
        self.scope = canonical_sha256([fabric.key, fabric.config.capture_hashes])
        with private_sqlite_connection(self.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS progress (id TEXT PRIMARY KEY, payload BLOB NOT NULL)"
            )

    def read(self, max_age: int, *, retained_ttl: int = 0) -> dict[str, Detail]:
        result = {}
        with private_sqlite_connection(self.path) as db:
            for key, payload in db.execute("SELECT id, payload FROM progress"):
                try:
                    raw = self.cipher.decrypt(payload, ttl=max_age)
                    entry = Detail.model_validate_json(raw)
                    age = (datetime.now(UTC) - entry.session.observed_at).total_seconds()
                    resume = canonical_sha256([self.scope, entry.fingerprint])
                    retained = canonical_sha256([self.scope, entry.fingerprint, "retained"])
                    if (key == resume and 0 <= age <= max_age) or (
                        key == retained and 0 <= age <= retained_ttl
                    ):
                        previous = result.get(entry.fingerprint)
                        if not previous or previous.session.observed_at < entry.session.observed_at:
                            result[entry.fingerprint] = entry
                except (ValueError, InvalidToken):
                    continue
        return result

    def write(self, details: Sequence[Detail]) -> None:
        with private_sqlite_connection(self.path) as db:
            db.executemany(
                "INSERT OR REPLACE INTO progress VALUES (?,?)",
                [
                    (
                        canonical_sha256([self.scope, d.fingerprint]),
                        self.cipher.encrypt(d.model_dump_json().encode()),
                    )
                    for d in details
                    if not d.session.issues
                ],
            )

    def finish(self, keep: Sequence[Detail]) -> None:
        with private_sqlite_connection(self.path) as db:
            db.execute("DELETE FROM progress")
            db.executemany(
                "INSERT INTO progress VALUES (?,?)",
                [
                    (
                        canonical_sha256([self.scope, d.fingerprint, "retained"]),
                        self.cipher.encrypt(d.model_dump_json().encode()),
                    )
                    for d in keep
                ],
            )


async def sample_edges(
    fabric: Fabric, inv: Inventory, checkpoint: Checkpoint | None, *, site: str | None = None
) -> tuple[dict[str, Detail], dict[str, int]]:
    cfg = fabric.config
    edges = inv.edges(site)
    selected = sorted(edges)[: cfg.max_edges] if inv.complete else []
    cache = (
        await asyncio.to_thread(
            checkpoint.read,
            max(cfg.interval_seconds, cfg.detail_ttl_seconds),
            retained_ttl=cfg.detail_ttl_seconds,
        )
        if checkpoint
        else {}
    )
    details = {}
    pending = []
    for ip in selected:
        prior = cache.get(fingerprint(edges[ip]))
        if prior and (not cfg.capture_hashes or prior.digest):
            details[ip] = prior
        else:
            pending.append(ip)
    reused = len(details)
    bulk = await get_bulk_sessions(fabric, edges, pending)
    size = max(cfg.concurrency * 2, 16)
    for start in range(0, len(pending), size):
        batch = pending[start : start + size]
        fresh = await asyncio.gather(
            *(edge_detail(fabric, ip, edges[ip], bulk.get(ip)) for ip in batch)
        )
        details.update(zip(batch, fresh, strict=True))
        if checkpoint:
            await asyncio.to_thread(checkpoint.write, fresh)
    failed = sum(bool(d.session.issues) for d in details.values())
    coverage = {
        "eligible": len(edges),
        "collected": len(details) - failed,
        "failed": failed,
        "skipped": len(edges) - len(details),
        "reused": reused,
        "refreshed": len(pending),
    }
    if cfg.bulk_sessions:
        coverage.update(bulk_edges=len(bulk), fallback_edges=len(pending) - len(bulk))
    return details, coverage


def snapshot_device(row: dict, attachment: dict, detail: Detail | None) -> DeviceSnapshot:
    device = compute_device_health(row)
    known = field(row, "reachability").lower() in {"reachable", "unreachable"}
    health = device.overall_health.value if known else "unknown"
    if health == "healthy" and field(row, "state").lower() != "green":
        health = "unknown"
    if detail and health == "healthy":
        session = detail.session
        if (
            session.bfd_down
            or session.control_down
            or session.bfd_up == 0
            or session.control_up == 0
        ):
            health = "degraded"
        elif session.issues:
            health = "unknown"
    return DeviceSnapshot(
        system_ip=device.system_ip,
        hostname=device.hostname,
        site_id=device.site_id,
        kind="edge" if device.device_type == "vedge" else "controller",
        reachable=device.reachable if known else None,
        health=cast(HealthStatus, health),
        device_uuid=field(row, "uuid", "device-uuid") or None,
        version=field(row, "version") or None,
        template_id=attachment.get("template_id")
        or field(row, "templateId", "template-id")
        or None,
        group_id=attachment.get("group_id")
        or field(row, "configGroupId", "config-group-id")
        or None,
        profile_ids=attachment.get("profile_ids", ()),
    )


def health_status(
    devices: Sequence[DeviceSnapshot], counts: dict[str, int], partial: bool
) -> HealthStatus:
    if counts.get("Critical") or any(d.health == "critical" for d in devices):
        return "critical"
    if counts.get("Major") or any(d.health == "degraded" for d in devices):
        return "degraded"
    if partial or not devices or any(d.health == "unknown" for d in devices):
        return "unknown"
    return "healthy"


def totals(sessions: dict[str, SessionState]) -> dict[str, Any]:
    return {
        key: sum(getattr(s, key) or 0 for s in sessions.values())
        for key in ("bfd_up", "bfd_down", "control_up", "control_down")
    }


async def capture(fabric: Fabric, checkpoint: Checkpoint | None = None) -> FabricSnapshot:
    start = datetime.now(UTC)
    inv = await fabric.devices(refresh=True)
    if not inv.rows:
        raise EvidenceError("No authorised devices returned.")
    issues = [] if inv.complete else [INVENTORY]
    hours = min(168, max(2, fabric.config.interval_seconds // 3600 + 2))
    (
        (records, log_issues),
        (binding, policies, config_issues),
        (details, coverage),
    ) = await asyncio.gather(
        collect_records(fabric, inv, hours),
        assignments(fabric, inv),
        sample_edges(fabric, inv, checkpoint),
    )
    issues.extend(log_issues + config_issues)
    if coverage["skipped"] or not coverage["eligible"]:
        issues.append("edge-coverage")
    sessions = {ip: d.session for ip, d in details.items()}
    issues.extend(f"{ip} {issue}" for ip, d in sessions.items() for issue in d.issues)
    devices = tuple(
        snapshot_device(row, binding.get(ip, {}), details.get(ip))
        for ip, row in sorted(inv.rows.items())
    )
    if any(d.reachable is None or d.health == "unknown" for d in devices):
        issues.append("device-health")
    counts = Counter(e.severity for e in records if e.kind == "alarm" and e.active)
    if counts.get("Unknown"):
        issues.append("alarm-severity")
    if LOGS["alarm"] not in issues:
        counts.setdefault("Critical", 0)
    return FabricSnapshot(
        captured_at=datetime.now(UTC),
        fabric=fabric.config.id,
        scope_key=fabric.key,
        partial=bool(issues),
        health=health_status(devices, counts, bool(issues)),
        devices=devices,
        alarm_counts=dict(counts),
        sessions=sessions,
        coverage=coverage,
        active_policies=policies,
        configuration_hashes={ip: d.digest for ip, d in details.items() if d.digest},
        records=tuple(records),
        sla_samples=tuple(s for d in details.values() for s in d.samples),
        source_freshness={INVENTORY: start, **{ip: d.observed_at for ip, d in sessions.items()}},
        incomplete_sources=tuple(sorted(set(issues))),
        **totals(sessions),
    )


async def save_capture(fabric: Fabric) -> FabricSnapshot:
    store = await asyncio.to_thread(SnapshotStore, fabric.directory)
    checkpoint = await asyncio.to_thread(Checkpoint, fabric)
    snapshot = await capture(fabric, checkpoint)
    await asyncio.to_thread(store.add, snapshot)
    ttl = fabric.config.detail_ttl_seconds
    keep = await asyncio.to_thread(checkpoint.read, ttl, retained_ttl=ttl) if ttl else {}
    current = set(snapshot.sessions.values())
    await asyncio.to_thread(checkpoint.finish, [d for d in keep.values() if d.session in current])
    return snapshot
