"""Parameter descriptions shared by the MCP tool schemas."""

from typing import Annotated, Literal

from pydantic import Field

from cisco_vmanage_mcp.services.evidence import DEVICE_UUID_PATTERN

ResponseFormat = Annotated[
    Literal["markdown", "json"],
    Field(description="Use 'markdown' for a readable report or 'json' for structured output."),
]
SystemIP = Annotated[
    str, Field(description="Device system IP from vmanage_fleet_inventory, for example 192.0.2.10.")
]
EventSystemIP = Annotated[
    str | None,
    Field(description="Limit events to this device system IP. Omit to include all devices."),
]
PageSize = Annotated[
    int,
    Field(
        ge=1, le=100, description="Maximum matching records to return on this page. Defaults to 25."
    ),
]
PageOffset = Annotated[
    int,
    Field(
        ge=0,
        description="Number of matching records to skip. Start at 0 and advance by the page size.",
    ),
]
LookbackHours = Annotated[
    int,
    Field(
        ge=0,
        le=168,
        description="Look back this many hours from now. Use 0 to omit the time filter.",
    ),
]
AlarmSeverity = Annotated[
    str | None,
    Field(
        description="Exact severity: Critical, Major, Medium or Minor. Omit to include all severities."
    ),
]
DeviceType = Annotated[
    str | None,
    Field(
        description="Match the device role: vedge, vmanage, vsmart or vbond. Both cEdge and vEdge use vedge. Omit for all roles."
    ),
]
DeviceModel = Annotated[
    str | None,
    Field(
        description="Match the full device model, ignoring case, for example vedge-C8000V. Omit for all models."
    ),
]
Reachability = Annotated[
    str | None,
    Field(
        description="Filter inventory by 'reachable' or 'unreachable'. Omit to include both states."
    ),
]
TemplateDeviceType = Annotated[
    str | None,
    Field(
        description="Match the template's deviceType value, ignoring case. Omit to include templates for all device types."
    ),
]
DeviceUUID = Annotated[
    str,
    Field(
        pattern=DEVICE_UUID_PATTERN,
        description="Device UUID from the inventory record returned by vmanage_list_devices in JSON format."
    ),
]
IncidentAudience = Annotated[
    Literal["engineer", "executive"],
    Field(
        description="Use 'executive' for impact and next steps or 'engineer' for device evidence and diagnostic detail."
    ),
]
IncludePathQuality = Annotated[
    bool,
    Field(
        description="Also read application-route latency, jitter and loss for this device. "
        "Adds one Manager GET. Defaults to false."
    ),
]
