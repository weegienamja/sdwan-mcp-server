"""Computed health signals from raw vManage API data.

This module separates data collection from health assessment.
The LLM only explains computed signals -- it does not improvise conclusions.
Every health signal is traceable to a specific API source.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from cisco_vmanage_mcp.client import VManageClient
from cisco_vmanage_mcp.services.evidence import (
    complete_rows,
    parse_alarm_counts,
    parse_count,
    rows_from,
)


class HealthLevel(StrEnum):
    """Computed health status for a component."""
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


class DataSource(StrEnum):
    """API endpoints used as evidence for health signals."""
    DEVICE_LIST = "GET /dataservice/device"
    ALARM_COUNT = "GET /dataservice/alarms/count"
    ALARMS = "GET /dataservice/alarms"
    BFD_SESSIONS = "GET /dataservice/device/bfd/sessions"
    CONTROL_CONNECTIONS = "GET /dataservice/device/control/connections"
    TUNNEL_STATS = "GET /dataservice/device/tunnel/statistics"
    SYSTEM_STATUS = "GET /dataservice/device/system/status"
    OMP_PEERS = "GET /dataservice/device/omp/peers"


@dataclass
class DataFetchResult:
    """Result of a single API fetch, tracking success/failure for partial reporting."""
    source: DataSource
    success: bool
    data: dict[str, Any] | None = None
    error: str | None = None
    duration_ms: float = 0.0

    def incomplete(self, reason: str) -> None:
        """Retain usable rows but prevent treating the source as complete."""
        self.success = False
        self.error = self.error or reason


@dataclass
class HealthSignal:
    """A single computed health observation, grounded in API data."""
    level: HealthLevel
    component: str
    summary: str
    detail: str
    source: DataSource
    evidence: dict = field(default_factory=dict)


@dataclass
class DeviceHealth:
    """Computed health for a single device."""
    hostname: str
    system_ip: str
    site_id: str
    device_type: str
    device_model: str
    reachable: bool
    bfd_sessions: int | None
    control_connections: int | None
    state: str
    signals: list[HealthSignal] = field(default_factory=list)

    @property
    def overall_health(self) -> HealthLevel:
        if not self.reachable:
            return HealthLevel.CRITICAL
        levels = [s.level for s in self.signals]
        if HealthLevel.CRITICAL in levels:
            return HealthLevel.CRITICAL
        if HealthLevel.DEGRADED in levels:
            return HealthLevel.DEGRADED
        if HealthLevel.UNKNOWN in levels:
            return HealthLevel.UNKNOWN
        return HealthLevel.HEALTHY


@dataclass
class FabricHealthReport:
    """Complete fabric health assessment with citations."""
    timestamp: float
    fetch_results: list[DataFetchResult] = field(default_factory=list)
    devices: list[DeviceHealth] = field(default_factory=list)
    signals: list[HealthSignal] = field(default_factory=list)
    alarm_counts: dict[str, int] = field(default_factory=dict)
    partial: bool = False
    incomplete_sources: list[str] = field(default_factory=list)

    @property
    def total_edge_bfd(self) -> int | None:
        counts = [d.bfd_sessions for d in self.devices if d.device_type == "vedge"]
        if not counts or None in counts or DataSource.DEVICE_LIST.value in self.incomplete_sources:
            return None
        return sum(count for count in counts if count is not None)

    def record(self, *results: DataFetchResult) -> None:
        self.fetch_results.extend(results)
        for result in results:
            if not result.success:
                self.partial = True
                self.incomplete_sources.append(result.source.value)

    @property
    def overall_health(self) -> HealthLevel:
        all_levels = [s.level for s in self.signals]
        for d in self.devices:
            all_levels.append(d.overall_health)
        if HealthLevel.CRITICAL in all_levels:
            return HealthLevel.CRITICAL
        if HealthLevel.DEGRADED in all_levels:
            return HealthLevel.DEGRADED
        if self.partial or not self.devices:
            return HealthLevel.UNKNOWN
        if HealthLevel.UNKNOWN in all_levels:
            return HealthLevel.UNKNOWN
        return HealthLevel.HEALTHY


async def _fetch_with_tracking(
    client: VManageClient,
    source: DataSource,
    endpoint: str,
    params: dict | None = None,
    timeout_s: float = 45.0,
) -> DataFetchResult:
    """Fetch an endpoint and track success/failure/duration.

    Timeout covers the entire call including authentication (which can
    take 10-20s on slow sandbox instances).
    """
    start = time.monotonic()
    try:
        data = await asyncio.wait_for(
            client.get(endpoint, params=params),
            timeout=timeout_s,
        )
        result = DataFetchResult(source, True, data if isinstance(data, dict) else None)
        if not complete_rows(data):
            result.incomplete("Missing, malformed or truncated data rows")
    except TimeoutError:
        result = DataFetchResult(source, False, error=f"Timed out after {timeout_s:.0f}s")
    except Exception as exc:
        # Upstream exception text may include private request or response details.
        result = DataFetchResult(source, False, error=type(exc).__name__)
    result.duration_ms = round((time.monotonic() - start) * 1000, 1)
    return result


def _response_rows(fetch: DataFetchResult) -> list[dict[str, Any]]:
    return rows_from(fetch.data)


def compute_device_health(raw_device: dict) -> DeviceHealth:
    """Compute health signals for a single device from the device list entry."""
    hostname = str(raw_device.get("host-name") or "N/A")
    system_ip = str(raw_device.get("system-ip") or raw_device.get("deviceId") or "N/A")
    site_id = str(raw_device.get("site-id", "N/A"))
    device_type = str(raw_device.get("device-type") or "N/A").strip().lower()
    device_model = str(raw_device.get("device-model") or "N/A")
    reachable = str(raw_device.get("reachability")).strip().lower() == "reachable"
    bfd = parse_count(raw_device.get("bfdSessions"))
    ctrl = parse_count(raw_device.get("controlConnections"))
    state = str(raw_device.get("state") or "N/A").strip().lower()

    dh = DeviceHealth(
        hostname=hostname,
        system_ip=system_ip,
        site_id=site_id,
        device_type=device_type,
        device_model=device_model,
        reachable=reachable,
        bfd_sessions=bfd,
        control_connections=ctrl,
        state=state,
    )

    if reachable and device_type == "vedge" and (bfd is None or ctrl is None):
        dh.signals.append(HealthSignal(
            level=HealthLevel.UNKNOWN,
            component=f"device/{hostname}/sessions",
            summary=f"{hostname} has incomplete session counters",
            detail="BFD or control connection counts are unavailable.",
            source=DataSource.DEVICE_LIST,
        ))

    # Signal: unreachable device
    if not reachable:
        dh.signals.append(HealthSignal(
            level=HealthLevel.CRITICAL,
            component=f"device/{hostname}",
            summary=f"{hostname} is unreachable",
            detail=(
                f"{hostname} ({system_ip}) at site {site_id} is unreachable."
            ),
            source=DataSource.DEVICE_LIST,
            evidence={"reachability": "unreachable", "bfd": bfd, "control": ctrl},
        ))

    # Signal: reachable but no BFD (WAN edges should have BFD)
    if reachable and device_type == "vedge" and bfd == 0:
        dh.signals.append(HealthSignal(
            level=HealthLevel.DEGRADED,
            component=f"device/{hostname}/bfd",
            summary=f"{hostname} is reachable but has 0 BFD sessions",
            detail=(
                f"{hostname} ({system_ip}) is reachable but reports 0 BFD sessions. "
                f"This may indicate transport issues or the device just came online."
            ),
            source=DataSource.DEVICE_LIST,
            evidence={"reachability": "reachable", "bfd": 0},
        ))

    # Signal: reachable but no control connections (WAN edges need control plane)
    if reachable and device_type == "vedge" and ctrl == 0:
        dh.signals.append(HealthSignal(
            level=HealthLevel.DEGRADED,
            component=f"device/{hostname}/control",
            summary=f"{hostname} is reachable but has 0 control connections",
            detail=(
                f"{hostname} ({system_ip}) is reachable but has no control connections "
                f"to vSmart/vBond. It cannot receive policies or route updates."
            ),
            source=DataSource.DEVICE_LIST,
            evidence={"reachability": "reachable", "control": 0},
        ))

    # Signal: device state is not green
    if state == "red":
        dh.signals.append(HealthSignal(
            level=HealthLevel.CRITICAL,
            component=f"device/{hostname}/state",
            summary=f"{hostname} is in red state",
            detail=f"{hostname} ({system_ip}) has device state 'red'.",
            source=DataSource.DEVICE_LIST,
            evidence={"state": state},
        ))
    elif state == "yellow":
        dh.signals.append(HealthSignal(
            level=HealthLevel.DEGRADED,
            component=f"device/{hostname}/state",
            summary=f"{hostname} is in yellow state",
            detail=f"{hostname} ({system_ip}) has device state 'yellow', indicating partial issues.",
            source=DataSource.DEVICE_LIST,
            evidence={"state": state},
        ))

    return dh


def compute_alarm_signals(alarm_counts: dict[str, int]) -> list[HealthSignal]:
    """Compute health signals from alarm counts."""
    signals = []

    critical = alarm_counts.get("Critical", 0)
    major = alarm_counts.get("Major", 0)

    if critical > 0:
        signals.append(HealthSignal(
            level=HealthLevel.CRITICAL,
            component="alarms",
            summary=f"{critical} critical alarm(s) active",
            detail=f"There are {critical} critical alarms requiring immediate attention.",
            source=DataSource.ALARM_COUNT,
            evidence=alarm_counts,
        ))
    elif major > 0:
        signals.append(HealthSignal(
            level=HealthLevel.DEGRADED,
            component="alarms",
            summary=f"{major} major alarm(s) active",
            detail=f"There are {major} major alarms that should be investigated.",
            source=DataSource.ALARM_COUNT,
            evidence=alarm_counts,
        ))

    return signals


async def assess_fabric_health(client: VManageClient) -> FabricHealthReport:
    """Collect data from vManage and compute health signals.

    This is the core health assessment. It:
    1. Fetches device list and alarm counts concurrently
    2. Computes health signals for each device
    3. Computes alarm-level signals
    4. Reports partial results if any fetch fails
    """
    report = FabricHealthReport(timestamp=time.time())

    # Fetch concurrently with timeout tracking
    device_fetch, alarm_fetch = await asyncio.gather(
        _fetch_with_tracking(client, DataSource.DEVICE_LIST, "/dataservice/device"),
        _fetch_with_tracking(client, DataSource.ALARM_COUNT, "/dataservice/alarms/count"),
    )

    for raw in _response_rows(device_fetch):
        if str(raw.get("reachability")).strip().lower() not in {"reachable", "unreachable"}:
            device_fetch.incomplete("Device reachability unavailable")
            continue
        device = compute_device_health(raw)
        if device.device_type not in {"vedge", "vmanage", "vsmart", "vbond"}:
            device_fetch.incomplete("Device role unavailable")
            continue
        if (
            device.system_ip == "N/A"
            or device.state not in {"green", "yellow", "red"}
            or any(signal.level == HealthLevel.UNKNOWN for signal in device.signals)
        ):
            device_fetch.incomplete("Incomplete device health fields")
        report.devices.append(device)
    if not report.devices:
        device_fetch.incomplete("No usable device inventory")

    try:
        if alarm_fetch.success:
            report.alarm_counts = parse_alarm_counts((alarm_fetch.data or {}).get("data"))
    except ValueError as exc:
        alarm_fetch.incomplete(str(exc))
    if report.alarm_counts.get("Total Active", 0):
        alarm_fetch.incomplete("Active alarm severity breakdown unavailable")
    report.signals.extend(compute_alarm_signals(report.alarm_counts))
    report.record(device_fetch, alarm_fetch)
    return report


def _bfd_detail_signal(hostname: str, sessions: list[dict[str, Any]]) -> HealthSignal | None:
    down_sessions = [session for session in sessions if str(session.get("state")).lower() != "up"]
    if not down_sessions:
        return None
    return HealthSignal(
        level=HealthLevel.DEGRADED,
        component=f"device/{hostname}/bfd-detail",
        summary=f"{len(down_sessions)} BFD session(s) not in up state",
        detail=(
            f"Out of {len(sessions)} BFD sessions, {len(down_sessions)} are not up. "
            f"Affected peers: "
            f"{', '.join(str(session.get('system-ip') or '?') for session in down_sessions[:5])}."
        ),
        source=DataSource.BFD_SESSIONS,
        evidence={
            "total": len(sessions),
            "down": len(down_sessions),
            "down_peers": [session.get("system-ip") for session in down_sessions[:5]],
        },
    )


def _control_detail_signal(
    hostname: str,
    connections: list[dict[str, Any]],
) -> HealthSignal | None:
    non_up = [connection for connection in connections if str(connection.get("state")).lower() != "up"]
    if not non_up:
        return None
    return HealthSignal(
        level=HealthLevel.DEGRADED,
        component=f"device/{hostname}/control-detail",
        summary=f"{len(non_up)} control connection(s) not up",
        detail=(
            f"Out of {len(connections)} control connections, {len(non_up)} are not in 'up' state. "
            f"Affected peers: "
            f"{', '.join(str(connection.get('system-ip') or '?') for connection in non_up[:5])}."
        ),
        source=DataSource.CONTROL_CONNECTIONS,
        evidence={"total": len(connections), "not_up": len(non_up)},
    )


def _cpu_signal(hostname: str, status: dict[str, Any]) -> HealthSignal | None:
    try:
        cpu_5 = float(status.get("min5_avg", 0))
    except (ValueError, TypeError, OverflowError):
        return None
    if not 70 < cpu_5 <= 100:
        return None
    critical = cpu_5 > 90
    return HealthSignal(
        level=HealthLevel.CRITICAL if critical else HealthLevel.DEGRADED,
        component=f"device/{hostname}/cpu",
        summary=(
            f"CPU load is {'critically high' if critical else 'elevated'} ({cpu_5:.1f}%)"
        ),
        detail=(
            f"5-minute CPU average is {cpu_5:.1f}%, which may impact forwarding."
            if critical
            else f"5-minute CPU average is {cpu_5:.1f}%."
        ),
        source=DataSource.SYSTEM_STATUS,
        evidence={"cpu_5min": cpu_5},
    )


def _memory_signal(hostname: str, status: dict[str, Any]) -> HealthSignal | None:
    try:
        mem_used = int(status.get("mem_used", 0))
        mem_free = int(status.get("mem_free", 1))
    except (ValueError, TypeError, OverflowError):
        return None
    total = mem_used + mem_free
    mem_pct = (mem_used / total) * 100 if total > 0 else 0
    if mem_pct <= 80:
        return None
    critical = mem_pct > 90
    return HealthSignal(
        level=HealthLevel.CRITICAL if critical else HealthLevel.DEGRADED,
        component=f"device/{hostname}/memory",
        summary=(
            f"Memory usage is {'critically high' if critical else 'elevated'} ({mem_pct:.0f}%)"
        ),
        detail=f"Memory usage is {mem_pct:.0f}% ({mem_used} used, {mem_free} free).",
        source=DataSource.SYSTEM_STATUS,
        evidence={"mem_used": mem_used, "mem_free": mem_free, "mem_pct": mem_pct},
    )


def _device_detail_signals(
    hostname: str,
    bfd_fetch: DataFetchResult,
    control_fetch: DataFetchResult,
    status_fetch: DataFetchResult,
) -> list[HealthSignal]:
    signals: list[HealthSignal | None] = []
    if bfd_fetch.success:
        signals.append(_bfd_detail_signal(hostname, _response_rows(bfd_fetch)))
    if control_fetch.success:
        signals.append(_control_detail_signal(hostname, _response_rows(control_fetch)))
    if status_fetch.success:
        statuses = _response_rows(status_fetch)
        if statuses:
            signals.extend(
                (_cpu_signal(hostname, statuses[0]), _memory_signal(hostname, statuses[0]))
            )
    return [signal for signal in signals if signal is not None]


async def assess_device_health(
    client: VManageClient,
    system_ip: str,
) -> tuple[DeviceHealth | None, list[DataFetchResult]]:
    """Deep health assessment for a single device.

    Fetches device list, BFD sessions, control connections, and system status
    concurrently, then computes health signals.
    """
    inventory, details = await asyncio.gather(
        _fetch_with_tracking(client, DataSource.DEVICE_LIST, "/dataservice/device"),
        fetch_device_details(client, system_ip),
    )
    target = next(
        (row for row in _response_rows(inventory)
         if system_ip in (row.get("system-ip"), row.get("deviceId"))),
        None,
    )
    device = compute_device_health(target) if target else None
    if device:
        enrich_device(device, details)
    return device, [inventory, *details]


async def fetch_device_details(
    client: VManageClient, system_ip: str,
) -> tuple[DataFetchResult, DataFetchResult, DataFetchResult]:
    bfd, control, status = await asyncio.gather(
        _fetch_with_tracking(
            client, DataSource.BFD_SESSIONS,
            "/dataservice/device/bfd/sessions",
            params={"deviceId": system_ip},
        ),
        _fetch_with_tracking(
            client, DataSource.CONTROL_CONNECTIONS,
            "/dataservice/device/control/connections",
            params={"deviceId": system_ip},
        ),
        _fetch_with_tracking(
            client, DataSource.SYSTEM_STATUS,
            "/dataservice/device/system/status",
            params={"deviceId": system_ip},
        ),
    )

    for detail in (bfd, control):
        if any(not row.get("state") for row in _response_rows(detail)):
            detail.incomplete("Session state unavailable")
    statuses = _response_rows(status)
    if not statuses or not statuses[0]:
        status.incomplete("No system status returned")
    return bfd, control, status


def enrich_device(
    device: DeviceHealth, details: tuple[DataFetchResult, DataFetchResult, DataFetchResult],
) -> None:
    device.signals.extend(_device_detail_signals(device.hostname, *details))
    for result in details:
        if not result.success:
            device.signals.append(HealthSignal(
                level=HealthLevel.UNKNOWN,
                component=f"device/{device.hostname}/detail",
                summary=f"Incomplete evidence from {result.source.value}",
                detail=result.error or "Unavailable",
                source=result.source,
            ))
