"""Parameter descriptions shared by the MCP tool schemas."""

from typing import Annotated

from pydantic import Field

ResponseFormat = Annotated[
    str, Field(description="Use 'markdown' for a readable report or 'json' for structured output.")
]
SystemIP = Annotated[
    str, Field(description="Device system IP from vmanage_list_devices, for example 192.0.2.10.")
]
EventSystemIP = Annotated[
    str | None,
    Field(description="Limit events to this device system IP. Omit to include all devices."),
]
PageSize = Annotated[
    int, Field(description="Maximum matching records to return on this page. Defaults to 25.")
]
PageOffset = Annotated[
    int,
    Field(
        description="Number of matching records to skip. Start at 0 and advance by the page size."
    ),
]
LookbackHours = Annotated[
    int, Field(description="Look back this many hours from now. Use 0 to omit the time filter.")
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
        description="Device UUID from the inventory record returned by vmanage_list_devices in JSON format."
    ),
]
IncidentAudience = Annotated[
    str,
    Field(
        description="Use 'executive' for impact and next steps or 'engineer' for device evidence and diagnostic detail."
    ),
]
