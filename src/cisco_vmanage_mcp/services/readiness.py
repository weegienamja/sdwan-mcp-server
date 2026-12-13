"""One read-only change recommendation for MCP and the browser."""

from dataclasses import dataclass, field

from cisco_vmanage_mcp.services.health_check import FabricHealthReport, HealthLevel


@dataclass
class ChangeReadiness:
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.blockers:
            return "no-go"
        return "caution" if self.warnings else "go"

    @property
    def reason(self) -> str:
        return {
            "no-go": "Do not proceed. Resolve critical or incomplete evidence first.",
            "caution": "Review the degraded conditions before deciding whether to proceed.",
            "go": "No blockers detected in the current read-only fabric assessment.",
        }[self.status]


def change_readiness(report: FabricHealthReport) -> ChangeReadiness:
    decision = ChangeReadiness()
    if report.partial:
        decision.blockers.append(
            "Assessment is incomplete. Required sources could not be verified."
        )
    if not report.devices:
        decision.blockers.append("No devices were returned by vManage")
    elif not any(device.device_type != "vedge" for device in report.devices):
        decision.blockers.append("No controllers visible in the inventory")
    elif not any(device.device_type == "vedge" for device in report.devices):
        decision.blockers.append("No WAN edges visible in the inventory")

    for device in report.devices:
        if not device.reachable:
            role = "WAN edge" if device.device_type == "vedge" else "Controller"
            decision.blockers.append(f"{role} unreachable: {device.hostname}")
            continue
        for signal in device.signals:
            if signal.level in (HealthLevel.CRITICAL, HealthLevel.UNKNOWN):
                decision.blockers.append(signal.summary)
            elif signal.level == HealthLevel.DEGRADED:
                decision.warnings.append(signal.summary)

    if critical := report.alarm_counts.get("Critical"):
        decision.blockers.append(f"{critical} critical alarm(s) active")
    if active := report.alarm_counts.get("Total Active"):
        decision.blockers.append(f"{active} active alarm(s) with unknown severity")
    if major := report.alarm_counts.get("Major"):
        decision.warnings.append(f"{major} major alarm(s) active")
    return decision
