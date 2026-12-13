"""Safety-boundary tests for diagnostic MCP tools."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from cisco_vmanage_mcp.services.health_check import (
    DataSource,
    FabricHealthReport,
)
from cisco_vmanage_mcp.tools import diagnostic_tools
from tests.test_retrieval_tools import DEVICE, RESPONSES, tool_context


class DiagnosticClient:
    def __init__(self, unhealthy: bool = False) -> None:
        self.unhealthy = unhealthy

    async def get(self, endpoint: str, params=None) -> dict:
        if endpoint == "/dataservice/device":
            controller = {
                **DEVICE,
                "host-name": "vmanage-1",
                "system-ip": "10.0.0.10",
                "deviceId": "10.0.0.10",
                "device-type": "vmanage",
                "device-model": "vmanage",
                "site-id": "1",
                "bfdSessions": "--",
                "controlConnections": 2,
            }
            edge = dict(DEVICE)
            if self.unhealthy:
                edge.update(
                    reachability="unreachable",
                    state="red",
                    bfdSessions=0,
                    controlConnections=0,
                )
            return {"data": [controller, edge]}
        if endpoint == "/dataservice/alarms/count":
            return {
                "data": [{"severity": "Critical", "count": 1 if self.unhealthy else 0}]
            }
        return RESPONSES[endpoint]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("report", "expected_blocker"),
    [
        (
            FabricHealthReport(
                timestamp=0,
                partial=True,
                incomplete_sources=[DataSource.ALARM_COUNT.value],
            ),
            "Assessment is incomplete",
        ),
        (
            FabricHealthReport(timestamp=0),
            "No devices were returned",
        ),
    ],
)
async def test_pre_change_validation_fails_closed(
    monkeypatch,
    report,
    expected_blocker,
) -> None:
    monkeypatch.setattr(
        diagnostic_tools,
        "assess_fabric_health",
        AsyncMock(return_value=report),
    )

    raw_result = await diagnostic_tools.vmanage_pre_change_validation(
        ctx=tool_context(object()),
        response_format="json",
    )
    result = json.loads(raw_result)

    assert result["recommendation"] == "NO-GO"
    assert any(expected_blocker in blocker for blocker in result["blockers"])


@pytest.mark.asyncio
@pytest.mark.parametrize("response_format", ["json", "markdown"])
async def test_assess_fabric_health_formats(response_format) -> None:
    result = await diagnostic_tools.vmanage_assess_fabric_health(
        ctx=tool_context(DiagnosticClient()),
        response_format=response_format,
    )

    if response_format == "json":
        assert json.loads(result)["overall_health"] == "healthy"
    else:
        assert "Fabric Health: HEALTHY" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("response_format", ["json", "markdown"])
async def test_diagnose_device_formats(response_format) -> None:
    result = await diagnostic_tools.vmanage_diagnose_device(
        system_ip="10.0.0.1",
        ctx=tool_context(DiagnosticClient(unhealthy=True)),
        response_format=response_format,
    )

    if response_format == "json":
        assert json.loads(result)["device"]["health"] == "critical"
    else:
        assert "Device-Specific Analysis" in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("unhealthy", "recommendation"),
    [(False, "GO"), (True, "NO-GO")],
)
async def test_pre_change_validation_health_decision(
    unhealthy,
    recommendation,
) -> None:
    result = await diagnostic_tools.vmanage_pre_change_validation(
        ctx=tool_context(DiagnosticClient(unhealthy)),
        response_format="json",
    )

    assert json.loads(result)["recommendation"] == recommendation


@pytest.mark.asyncio
@pytest.mark.parametrize("audience", ["executive", "engineer"])
@pytest.mark.parametrize("response_format", ["json", "markdown"])
async def test_incident_summary_formats_and_audiences(
    audience,
    response_format,
) -> None:
    result = await diagnostic_tools.vmanage_incident_summary(
        ctx=tool_context(DiagnosticClient(unhealthy=True)),
        audience=audience,
        response_format=response_format,
    )

    if response_format == "json":
        payload = json.loads(result)
        assert payload["audience"] == audience
        assert payload["overall_health"] == "critical"
    elif audience == "executive":
        assert "Fabric Status Summary" in result
    else:
        assert "Incident Report (Engineer)" in result


class EvidenceClient(DiagnosticClient):
    def __init__(self, *, edge=None, alarms=None, failures=(), truncated=False):
        super().__init__()
        self.edge = edge or {}
        self.alarms = alarms
        self.failures = failures
        self.truncated = truncated
        self.calls = []

    async def close(self) -> None:
        pass

    async def get(self, endpoint, params=None):
        self.calls.append(endpoint)
        if endpoint in self.failures:
            raise RuntimeError("private upstream detail")
        result = await super().get(endpoint, params)
        if endpoint == "/dataservice/device":
            result["data"][1].update(self.edge)
            result["pageInfo"] = {"hasMoreData": self.truncated}
        if endpoint == "/dataservice/alarms/count" and self.alarms is not None:
            return {"data": self.alarms}
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("inputs", "expected", "partial"),
    [
        ({"edge": {"bfdSessions": 0}}, "PROCEED WITH CAUTION", False),
        ({"edge": {"controlConnections": 0}}, "PROCEED WITH CAUTION", False),
        ({"edge": {"state": "RED"}}, "NO-GO", False),
        ({"edge": {"state": "yellow"}}, "PROCEED WITH CAUTION", False),
        ({"edge": {"reachability": None}}, "NO-GO", True),
        ({"edge": {"bfdSessions": "--"}}, "NO-GO", True),
        ({"truncated": True}, "NO-GO", True),
        ({"alarms": [{"count": 2, "cleared_count": 4}]}, "NO-GO", True),
        ({"alarms": [{"count": 0, "cleared_count": 4}]}, "GO", False),
        ({"alarms": [{"severity": "CRITICAL", "count": "1"}]}, "NO-GO", False),
        ({"alarms": [{"severity": "Major", "count": "2"}]}, "PROCEED WITH CAUTION", False),
        ({"alarms": [{"severity": "Critical", "count": -1}]}, "NO-GO", True),
        ({"alarms": [{"severity": "Critical", "count": True}]}, "NO-GO", True),
        ({"alarms": [{"severity": "Critical"}]}, "NO-GO", True),
        ({"alarms": [{"severity": "Critical", "count": 0}, None]}, "NO-GO", True),
        ({"alarms": []}, "NO-GO", True),
    ],
)
async def test_readiness_agrees_across_mcp_and_browser(inputs, expected, partial):
    from cisco_vmanage_mcp.webapp import EvidenceAssistant

    client = EvidenceClient(**inputs)
    result = json.loads(await diagnostic_tools.vmanage_pre_change_validation(
        ctx=tool_context(client), response_format="json",
    ))
    assert result["recommendation"] == expected
    assert result["partial"] is partial
    if partial:
        assert result["incomplete_sources"]
        assert any(not source["success"] for source in result["data_sources"])
    answer = await EvidenceAssistant(client).ask("Is it safe to push a change?")
    assert answer["status"] == {"PROCEED WITH CAUTION": "caution"}.get(expected, expected.lower())


@pytest.mark.asyncio
async def test_diagnosis_uses_one_inventory_and_reports_missing_detail():
    source = "/dataservice/device/bfd/sessions"
    client = EvidenceClient(failures=(source,))
    result = await diagnostic_tools.vmanage_diagnose_device(
        "10.0.0.1", ctx=tool_context(client), response_format="json",
    )
    assert client.calls.count("/dataservice/device") == 1
    assert len(client.calls) == 5
    payload = json.loads(result)
    assert payload["partial"] is True
    assert payload["incomplete_sources"] == [f"GET {source}"]
    assert payload["device"]["health"] == "unknown"
    markdown = await diagnostic_tools.vmanage_diagnose_device("10.0.0.1", ctx=tool_context(client))
    assert "partial" in markdown
    assert "No issues detected" not in markdown
    assert "private upstream detail" not in markdown
