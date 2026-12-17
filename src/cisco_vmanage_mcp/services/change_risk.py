"""Deterministic change evidence. No approval, configuration or execution capability."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from cisco_vmanage_mcp.services.fabrics import EvidenceError, Fabric
from cisco_vmanage_mcp.services.history import History, path_index
from cisco_vmanage_mcp.services.persistence import canonical_sha256
from cisco_vmanage_mcp.services.snapshots import DeviceSnapshot, FabricSnapshot, compare_snapshots


def resolve(s: FabricSnapshot, ids: list[str]) -> dict[str, DeviceSnapshot]:
    names: dict[str, list[DeviceSnapshot]] = defaultdict(list)
    for d in s.devices:
        if d.kind == "edge":
            for value in {d.system_ip, d.hostname, d.device_uuid}:
                if value and value not in {"N/A", "unknown"}:
                    names[value].append(d)
    result = {}
    for ref in ids:
        if len(names[ref]) != 1:
            raise EvidenceError("A target is missing or ambiguous in the baseline inventory.")
        edge = names[ref][0]
        if edge.system_ip in result:
            raise EvidenceError("A target was specified more than once.")
        result[edge.system_ip] = edge
    return result


def outcome(
    s: FabricSnapshot, d: DeviceSnapshot, expected: str, before: FabricSnapshot
) -> bool | None:
    name, _, value = expected.partition("=")
    if expected == "reachable":
        return d.reachable
    if expected == "healthy":
        return d.health == "healthy" if d.health != "unknown" else None
    if expected == "configuration_changed":
        first, last = (
            before.configuration_hashes.get(d.system_ip),
            s.configuration_hashes.get(d.system_ip),
        )
        return first != last if first and last else None
    if not value:
        return None
    if name == "policy":
        return value in s.active_policies if s.active_policies is not None else None
    if name == "profile":
        return value in d.profile_ids if d.profile_ids else None
    if name in {"template", "group", "version"}:
        observed = {"template": d.template_id, "group": d.group_id, "version": d.version}[name]
        return value == observed if observed else None
    return None


def verification_findings(
    a: FabricSnapshot,
    b: FabricSnapshot,
    targets: dict[str, DeviceSnapshot],
    expected: list[str],
    *,
    require_uuid: bool = True,
) -> tuple[list[str], list[str]]:
    """Inspect individual edges so a peer recovery cannot conceal a failed canary."""
    problems = []
    gaps = []
    later = {d.system_ip: d for d in b.devices}
    if len(later) != len(b.devices):
        gaps.append("Duplicate post-change identities")
    for d in a.devices:
        ip = d.system_ip
        current = later.get(ip)
        if not current:
            problems.append(f"{ip} disappeared")
            continue
        if (
            current.kind != d.kind
            or d.site_id != current.site_id
            or d.device_uuid != current.device_uuid
            or (not d.device_uuid and current.hostname != d.hostname)
        ):
            problems.append(f"{ip} identity or site changed")
            continue
        old, new = a.sessions.get(ip), b.sessions.get(ip)
        if old and new:
            if set(old.colors) - set(new.colors):
                problems.append(f"{ip} lost a transport")
            for attr in ("bfd_up", "control_up"):
                x, y = getattr(old, attr), getattr(new, attr)
                if x is None or y is None:
                    gaps.append(f"{ip} {attr} unavailable")
                elif y < x:
                    problems.append(f"{ip} {attr} decreased")
        elif require_uuid and d.kind == "edge":
            gaps.append(f"{ip} sessions unavailable")
        if d.reachable and not current.reachable:
            problems.append(f"{ip} became unreachable")
        if d.health == "healthy" and current.health in {"degraded", "critical"}:
            problems.append(f"{ip} health regressed")
        if ip not in targets:
            if (d.template_id, d.group_id, d.profile_ids, d.version) != (
                current.template_id,
                current.group_id,
                current.profile_ids,
                current.version,
            ):
                problems.append(f"{ip} non-target attachment or software changed")
            if (
                ip in a.configuration_hashes
                and ip in b.configuration_hashes
                and a.configuration_hashes[ip] != b.configuration_hashes[ip]
            ):
                problems.append(f"{ip} non-target configuration changed")
            continue
        if require_uuid and not d.device_uuid:
            gaps.append(f"{ip} has no stable device UUID")
        if current.reachable is not True or current.health != "healthy":
            problems.append(f"{ip} target is not healthy")
        for condition in expected:
            result = outcome(b, current, condition, a)
            if result is None:
                gaps.append(f"{ip} cannot verify {condition}")
            elif not result:
                problems.append(f"{ip} did not meet {condition}")
    if not targets:
        gaps.append("No targets resolved")
    if not a.partial and not b.partial:
        left, right = path_index(a), path_index(b)
        for key, values in left.items():
            if key not in right:
                problems.append(f"{key[0]} lost a measured path")
            elif values.get("loss_percent", 100) <= 1 < right[key].get("loss_percent", 0):
                problems.append(f"{key[0]} loss crossed 1% on {key[1]}")
    return list(dict.fromkeys(problems)), list(dict.fromkeys(gaps))


def assess(
    fabric: Fabric,
    before: str,
    targets: list[str],
    canaries: list[str],
    expected: list[str],
    after: str | None,
    assessment_id: str | None,
) -> dict[str, Any]:
    store = History(fabric)
    a = store.get(before)
    selected = resolve(a, targets)
    subset = resolve(a, canaries)
    if not selected or not subset or not subset.keys() <= selected.keys():
        raise EvidenceError("Select at least one canary within the target set.")
    if not expected or any(
        item not in {"reachable", "healthy", "configuration_changed"}
        and not re.fullmatch(
            r"(template|group|profile|policy|version)=[A-Za-z0-9_().:+-]{1,160}", item
        )
        for item in expected
    ):
        raise EvidenceError("Specify measurable outcomes for the targets.")
    digest = canonical_sha256(
        [
            fabric.key,
            before,
            sorted(
                (
                    ip,
                    d.device_uuid,
                    d.site_id,
                    fabric.config.sites[d.site_id].service_context()
                    if d.site_id in fabric.config.sites
                    else None,
                )
                for ip, d in selected.items()
            ),
            sorted(subset),
            sorted(expected),
        ]
    )
    blockers = []
    warnings = []
    sites = sorted({d.site_id for d in selected.values()})
    impacted = []
    cfg = fabric.config
    unselected: dict[str, list[DeviceSnapshot]] = defaultdict(list)
    for d in a.devices:
        if (
            d.kind == "edge"
            and d.system_ip not in selected
            and d.health == "healthy"
            and d.reachable
        ):
            unselected[d.site_id].append(d)
    for site in sites:
        meta = cfg.sites.get(site)
        peers = unselected[site]
        if not peers:
            warnings.append(f"{site} has no healthy edge outside the change")
        impacted.append(
            {
                "site_id": site,
                "other_healthy_edges": len(peers),
                "criticality": meta.criticality if meta else "unknown",
                "services": meta.services if meta else [],
                "owner": meta.owner if meta else None,
                "circuits": [c.reference for c in meta.circuits] if meta else [],
            }
        )
    for ip, d in selected.items():
        session = a.sessions.get(ip)
        if not d.device_uuid or not d.reachable or d.health != "healthy" or not session:
            blockers.append(f"{ip} target identity, health or session evidence insufficient")
        elif len(session.colors) < 2:
            warnings.append(f"{ip} has fewer than two up transport colors")
    if a.partial or a.health in {"unknown", "critical"}:
        blockers.append("Baseline incomplete or critical")
    elif a.health == "degraded":
        warnings.append("Baseline fabric health degraded")
    if cfg.restricted:
        warnings.append("Impact outside the authorised scope is unknown")
    oldest = min(a.source_freshness.values(), default=a.captured_at)
    if (
        a.captured_at > datetime.now(UTC)
        or oldest > a.captured_at
        or ((a.captured_at if after else datetime.now(UTC)) - oldest).total_seconds()
        > cfg.interval_seconds * 2
    ):
        blockers.append("Baseline stale or invalid. Collect fresh evidence.")
    result: dict[str, Any] = {
        "assessment_id": digest,
        "baseline": a.id,
        "execution_enabled": False,
        "precheck": "blocked" if blockers else "review" if warnings else "no_observed_blocker",
        "blockers": blockers,
        "warnings": warnings,
        "impacted_sites": impacted,
        "targets": [
            {
                "system_ip": ip,
                "canary": ip in subset,
                "site_id": d.site_id,
                "template": d.template_id,
                "group": d.group_id,
                "profiles": d.profile_ids,
            }
            for ip, d in selected.items()
        ],
        "expected": expected,
        "partial": a.partial,
        "rollback_criteria": [
            "Loss of reachability, BFD or control redundancy",
            "A measured path disappears or loss crosses 1%",
            "Unexpected change to a peer or a failed target outcome",
        ],
    }
    if after:
        if digest != assessment_id:
            raise EvidenceError("Baseline, targets, canaries or outcomes differ from the precheck.")
        b = store.get(after)
        if b.captured_at <= a.captured_at or b.captured_at > datetime.now(UTC):
            raise EvidenceError("Follow-up must be later than baseline and not in the future.")
        failures, gaps = verification_findings(a, b, selected, expected)
        if b.partial or b.health == "unknown":
            gaps.append("Follow-up evidence incomplete")
        if any(
            t > b.captured_at or (b.captured_at - t).total_seconds() > cfg.interval_seconds * 2
            for t in b.source_freshness.values()
        ):
            gaps.append("Follow-up measurements stale or invalid")
        if any(t <= a.captured_at for t in b.source_freshness.values()):
            gaps.append("Follow-up contains measurements carried over from the baseline")
        if compare_snapshots(a, b).verdict in {"mixed", "regressed"}:
            failures.append("Fabric regression detected")
        result.update(
            {
                "after": b.id,
                "partial": bool(gaps or b.partial or a.partial),
                "verification": "failed"
                if failures
                else "inconclusive"
                if gaps or blockers
                else "passed",
                "failures": failures[:100],
                "gaps": gaps[:100],
                "rollback_review": bool(failures),
            }
        )
    return result
