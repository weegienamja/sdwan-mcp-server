"""Read-only views of retained, authenticated evidence. No migration, pruning or quarantine."""

from __future__ import annotations

import heapq
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from cisco_vmanage_mcp.services.fabrics import EvidenceError, Fabric
from cisco_vmanage_mcp.services.recorder import (
    APP_ROUTE_ENDPOINT,
    BFD,
    BULK_BFD,
    BULK_CONTROL,
    CONTROL,
    INVENTORY,
    LOGS,
    POLICY,
    health_status,
    totals,
)
from cisco_vmanage_mcp.services.snapshots import FabricSnapshot, compare_snapshots


def utc(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    raise EvidenceError("Use an ISO 8601 timestamp with Z or an explicit UTC offset.")


def window(start: str, end: str) -> tuple[datetime, datetime]:
    a, b = utc(start), utc(end)
    if not a < b <= a + timedelta(days=31):
        raise EvidenceError("Choose a positive time window of at most 31 days.")
    return a, b


def page(items: list, limit: int, offset: int) -> dict:
    return {
        "total": len(items),
        "offset": offset,
        "has_more": offset + limit < len(items),
        "items": items[offset : offset + limit],
    }


def project(s: FabricSnapshot, site: str | None) -> FabricSnapshot:
    if site is None:
        return s
    devices = tuple(d for d in s.devices if d.site_id == site)
    ips = {d.system_ip for d in devices}
    records = tuple(r for r in s.records if r.site_id == site)
    counts = Counter(r.severity for r in records if r.active)
    details = {ip: d for ip, d in s.sessions.items() if ip in ips}
    missing = tuple(i for i in s.incomplete_sources if " " not in i or i.split(" ")[0] in ips)
    if any(r.active and not r.site_id for r in s.records):
        missing += ("unattributed-alarms",)
    partial = bool(missing or not devices or (s.partial and not s.incomplete_sources))
    return s.model_copy(
        update={
            "devices": devices,
            "sessions": details,
            "records": records,
            "alarm_counts": dict(counts),
            "incomplete_sources": missing,
            "partial": partial,
            "health": health_status(devices, dict(counts), partial),
            "configuration_hashes": {
                ip: h for ip, h in s.configuration_hashes.items() if ip in ips
            },
            "sla_samples": tuple(a for a in s.sla_samples if a.system_ip in ips),
            "source_freshness": {
                k: v for k, v in s.source_freshness.items() if k in ips or k == INVENTORY
            },
            **totals(details),
        }
    )


class History:
    def __init__(self, fabric: Fabric):
        self.fabric = fabric

    def _read(
        self,
        *,
        snapshot_id: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        newest: bool = False,
        limit: int = 720,
        offset: int = 0,
    ) -> Iterator[FabricSnapshot]:
        path = self.fabric.directory / "snapshots.sqlite3"
        if not path.is_file():
            return
        cipher = Fernet((self.fabric.directory / "snapshots.key").read_bytes().strip())
        query = (
            "SELECT id,captured_at FROM snapshots WHERE (? IS NULL OR id=?) "
            "AND captured_at>=? AND captured_at<=? "
            "ORDER BY captured_at DESC, id DESC LIMIT ? OFFSET ?"
            if newest
            else "SELECT id,captured_at FROM snapshots WHERE (? IS NULL OR id=?) "
            "AND captured_at>=? AND captured_at<=? "
            "ORDER BY captured_at, id LIMIT ? OFFSET ?"
        )
        args = (
            snapshot_id,
            snapshot_id,
            start.isoformat() if start else "",
            end.isoformat() if end else "z",
            limit,
            offset,
        )
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            # Release SQLite's reader lock before decrypting each capture so a replay
            # cannot hold up the collector. Detect pruning or substitution mid-read.
            for ref, stamp in db.execute(query, args).fetchall():
                row = db.execute(
                    "SELECT payload FROM snapshots WHERE id=? AND captured_at=?", (ref, stamp)
                ).fetchone()
                if not row:
                    raise EvidenceError(
                        "History changed during replay. Retry with the retained time window."
                    )
                payload = row[0]
                try:
                    s = FabricSnapshot.model_validate_json(cipher.decrypt(payload))
                except (ValueError, InvalidToken):
                    raise EvidenceError(
                        "Unreadable retained evidence. Check the recorder key and database."
                    ) from None
                if (
                    s.id != ref
                    or s.captured_at.isoformat() != stamp
                    or s.fabric != self.fabric.config.id
                    or s.scope_key != self.fabric.key
                    or any(not self.fabric.config.permits(d.site_id) for d in s.devices)
                ):
                    raise EvidenceError("Snapshot is outside the authorised fabric or scope.")
                yield s

    def get(self, ref: str | None = None) -> FabricSnapshot:
        record = next(self._read(snapshot_id=ref, newest=True, limit=1), None)
        if not record:
            raise EvidenceError(
                "Snapshot unavailable. Check the fabric and run demarc-collect locally."
            )
        return record

    def pair(self, before: str, after: str) -> tuple[FabricSnapshot, FabricSnapshot]:
        a, b = self.get(before), self.get(after)
        if a.captured_at >= b.captured_at:
            raise EvidenceError("Choose distinct snapshots in chronological order.")
        return a, b

    def listing(self, limit: int, offset: int) -> dict:
        rows = []
        for s in self._read(newest=True, limit=limit + 1, offset=offset):
            rows.append(summary(s))
        return {
            "items": rows[:limit],
            "offset": offset,
            "has_more": len(rows) > limit,
            "partial": any(r["partial"] for r in rows[:limit]),
        }

    def compare(self, before: str, after: str, site: str | None, limit: int, offset: int) -> dict:
        self.fabric.check_site(site)
        a, b = (project(s, site) for s in self.pair(before, after))
        return comparison_page(a, b, site, limit, offset)

    def timeline(self, start: str, end: str, site: str | None, limit: int, offset: int) -> dict:
        self.fabric.check_site(site)
        a, b = window(start, end)
        cadence = timedelta(seconds=self.fabric.config.interval_seconds * 1.5)
        if offset > 10000:
            raise EvidenceError("Narrow the timeline to page beyond 10,000 events.")
        gaps = []
        missing = set()
        captures = 0
        matched = False
        kinds = Counter()
        loss = LossEvidence(cadence)

        def events() -> Iterator[dict]:
            nonlocal captures, matched
            previous = None
            last = a
            seen = set()
            for full in self._read(start=a, end=b):
                s = project(full, site)
                captures += 1
                matched |= bool(s.devices)
                if s.captured_at - last > cadence:
                    gaps.append([last.isoformat(), s.captured_at.isoformat()])
                last = s.captured_at
                if s.partial:
                    missing.update(s.incomplete_sources or ["incomplete capture"])
                loss.observe(s, a)
                for event in s.records:
                    if event.reference in seen or not a <= event.observed_at <= b:
                        continue
                    if len(seen) >= 100000:
                        raise EvidenceError(
                            "More than 100,000 distinct records. Narrow the site or time window."
                        )
                    seen.add(event.reference)
                    kinds[event.kind] += 1
                    yield {
                        **event.model_dump(mode="json"),
                        "source": LOGS[event.kind],
                        "snapshot": s.id,
                        "captured_at": s.captured_at.isoformat(),
                    }
                if previous:
                    for change in deltas(previous, s):
                        when = change.pop("observed_at", s.captured_at)
                        if not a <= when <= b:
                            missing.add("measurement outside the requested time window")
                            continue
                        kinds[change["kind"]] += 1
                        yield {
                            **change,
                            "observed_at": when.isoformat(),
                            "captured_at": s.captured_at.isoformat(),
                            "snapshot": s.id,
                            "previous_snapshot": previous.id,
                        }
                previous = s
            if b - last > cadence:
                gaps.append([last.isoformat(), b.isoformat()])

        # Bound retained rows even when every edge changes in every snapshot.
        rows = heapq.nsmallest(
            offset + limit,
            events(),
            key=lambda x: (
                utc(x["observed_at"]),
                x["kind"],
                x.get("system_ip") or "",
                x.get("reference", ""),
            ),
        )
        if not matched:
            raise EvidenceError("No authorised observations in this time window.")
        total = sum(kinds.values())
        return {
            "site_id": site,
            "captures": captures,
            "partial": bool(missing or gaps or captures < 2),
            "missing_sources": sorted(missing)[:50],
            "gaps": gaps[:50],
            "gap_count": len(gaps),
            "events": {
                "total": total,
                "offset": offset,
                "has_more": total > offset + limit,
                "items": rows[offset:],
            },
            "counts": dict(kinds),
            "causation": "Unconfirmed. Event order and configuration digests alone cannot identify a cause or actor.",
            "supporting_evidence": loss.support,
            "counterevidence": loss.counter,
            "longest_repeated_loss": loss.longest,
            "next_check": (
                "Compare the affected transport with its alternate and the carrier's measurements."
                if loss.support
                else "Check route selection, control state and change audit records for this interval."
            ),
        }


def comparison_page(
    a: FabricSnapshot, b: FabricSnapshot, site: str | None, limit: int, offset: int
) -> dict:
    """Build the same evidence page for authorised recorder or browser snapshots."""
    if not a.devices and not b.devices:
        raise EvidenceError("Site not observed in either snapshot.")
    comparison = compare_snapshots(a, b).model_dump(mode="json")
    partial = a.partial or b.partial
    if partial:
        comparison["verdict"] = "inconclusive"
    if {LOGS["alarm"], "unattributed-alarms", "alarm-severity"}.intersection(
        a.incomplete_sources + b.incomplete_sources
    ):
        comparison["alarm_delta"] = None
    changes = list(deltas(a, b))
    comparison.pop("device_changes")
    comparison["configuration_changes"] = page(
        comparison["configuration_changes"], limit, offset
    )
    return {
        **comparison,
        "site_id": site,
        "partial": partial,
        "changes": page(changes, limit, offset),
        "missing": sorted(set(a.incomplete_sources + b.incomplete_sources))[:50],
    }


class LossEvidence:
    """Track consecutive distinct observations with loss above 1% on the same path."""

    def __init__(self, cadence: timedelta):
        self.cadence = cadence
        self.active: dict[tuple, tuple[datetime, datetime, int]] = {}
        self.longest: dict | None = None
        self.support: list[str] = []
        self.counter: list[str] = []

    def observe(self, s: FabricSnapshot, start: datetime) -> None:
        current = {}
        good = set()
        poor = set()
        for key, metrics in path_index(s).items():
            ip, color, remote, peer = key
            session = s.sessions.get(ip)
            value = metrics.get("loss_percent")
            if not session or session.issues or value is None:
                continue
            when = session.path_observed_at or session.observed_at
            if when < start:
                continue
            if value == 0:
                good.add((ip, color))
            if value <= 1:
                continue
            poor.add((ip, color))
            first, last, count = self.active.get(key, (when, when, 0))
            if when < last or when - last > self.cadence:
                first, count = when, 0
            if when != last or not count:
                count += 1
            current[key] = (first, when, count)
            if count >= 2 and (not self.longest or count > self.longest["observations"]):
                self.longest = {
                    "system_ip": ip,
                    "color": color,
                    "remote_color": remote,
                    "peer": peer,
                    "start": first.isoformat(),
                    "end": when.isoformat(),
                    "observations": count,
                    "threshold_percent": 1,
                    "source": APP_ROUTE_ENDPOINT,
                }
        self.active = current
        if poor and len(self.support) < 5:
            self.support.append(s.id)
        affected = {ip for ip, _ in poor}
        if len(self.counter) < 5 and any(ip in affected for ip, _ in good - poor):
            self.counter.append(s.id)


def summary(s: FabricSnapshot) -> dict:
    oldest = min(s.source_freshness.values(), default=s.captured_at)
    return {
        "snapshot_id": s.id,
        "captured_at": s.captured_at.isoformat(),
        "oldest_source": oldest.isoformat(),
        "health": s.health,
        "partial": s.partial,
        "coverage": s.coverage,
        "missing_sources": list(s.incomplete_sources[:20]),
        "missing_count": len(s.incomplete_sources),
        "devices": len(s.devices),
        "records": len(s.records),
        "hashes": len(s.configuration_hashes),
    }


def path_index(s: FabricSnapshot) -> dict[tuple, dict]:
    paths: dict[tuple, dict] = {}
    for item in s.sla_samples:
        key = (item.system_ip, item.local_color, item.remote_color, item.peer_system_ip)
        previous = paths.setdefault(key, {})
        for name in ("loss_percent", "latency_ms", "jitter_ms"):
            value = getattr(item, name)
            if value is not None:
                previous[name] = max(previous.get(name, 0), value)
    return paths


def deltas(a: FabricSnapshot, b: FabricSnapshot) -> Iterator[dict[str, Any]]:
    old = {d.system_ip: d for d in a.devices}
    new = {d.system_ip: d for d in b.devices}
    if a.active_policies != b.active_policies and None not in (
        a.active_policies,
        b.active_policies,
    ):
        yield {
            "kind": "policy",
            "scope": "fabric",
            "source": POLICY,
            "before": a.active_policies,
            "after": b.active_policies,
        }
    if not {LOGS["alarm"], "unattributed-alarms", "alarm-severity"}.intersection(
        a.incomplete_sources + b.incomplete_sources
    ):
        for severity in sorted(a.alarm_counts.keys() | b.alarm_counts.keys()):
            left_count = a.alarm_counts.get(severity, 0)
            right_count = b.alarm_counts.get(severity, 0)
            if left_count != right_count:
                yield {
                    "kind": "active_alarm_count",
                    "severity": severity,
                    "source": LOGS["alarm"],
                    "before": left_count,
                    "after": right_count,
                }
    for ip in sorted(old.keys() | new.keys()):
        x, y = old.get(ip), new.get(ip)
        device = new.get(ip) or old[ip]
        info = {"system_ip": ip, "site_id": device.site_id}
        if not x or not y:
            yield {
                **info,
                "kind": "inventory",
                "source": INVENTORY,
                "before": bool(x),
                "after": bool(y),
            }
            continue
        for name in (
            "reachable",
            "health",
            "site_id",
            "device_uuid",
            "template_id",
            "group_id",
            "profile_ids",
            "version",
        ):
            left, right = getattr(x, name), getattr(y, name)
            if left != right:
                if name == "device_uuid":
                    yield {**info, "kind": "identity_changed", "source": INVENTORY}
                else:
                    yield {
                        **info,
                        "kind": name,
                        "source": INVENTORY,
                        "before": left,
                        "after": right,
                    }
        if (
            ip in a.configuration_hashes
            and ip in b.configuration_hashes
            and a.configuration_hashes[ip] != b.configuration_hashes[ip]
        ):
            yield {
                **info,
                "kind": "configuration_content_changed",
                "source": "running configuration SHA-256",
            }
        if ip in a.sessions and ip in b.sessions:
            for attr, source in (
                ("bfd_up", BFD),
                ("bfd_down", BFD),
                ("control_up", CONTROL),
                ("control_down", CONTROL),
                ("colors", BFD),
            ):
                if b.sessions[ip].bulk_sessions:
                    source = BULK_BFD if source == BFD else BULK_CONTROL
                left, right = getattr(a.sessions[ip], attr), getattr(b.sessions[ip], attr)
                if left != right:
                    yield {
                        **info,
                        "kind": attr,
                        "source": source,
                        "before": left,
                        "after": right,
                        "observed_at": b.sessions[ip].observed_at,
                    }
    prev, current = path_index(a), path_index(b)
    for key in sorted(prev.keys() | current.keys()):
        if prev.get(key) != current.get(key):
            ip, color, remote, peer = key
            yield {
                "kind": "path_quality",
                "source": APP_ROUTE_ENDPOINT,
                "system_ip": ip,
                "site_id": (new.get(ip) or old[ip]).site_id,
                "color": color,
                "remote_color": remote,
                "peer": peer,
                "before": prev.get(key),
                "after": current.get(key),
                "observed_at": (b.sessions[ip].path_observed_at or b.sessions[ip].observed_at)
                if ip in b.sessions
                else b.captured_at,
            }
