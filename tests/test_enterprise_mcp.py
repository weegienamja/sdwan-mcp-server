"""Exercise the MCP transport and the same tools with synthetic Manager evidence."""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

from cisco_vmanage_mcp import server
from cisco_vmanage_mcp.services.fabrics import Deployment, Fleet
from cisco_vmanage_mcp.services.recorder import save_capture
from cisco_vmanage_mcp.tools.enterprise_tools import ENTERPRISE_TOOLS
from tests.enterprise_fixtures import DEST, EDGE, setup

pytestmark = pytest.mark.asyncio


def files(directory: Path) -> dict:
    return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in directory.iterdir()}


async def test_all_enterprise_tools_through_mcp(monkeypatch, tmp_path):
    start = (datetime.now(UTC) - timedelta(seconds=3)).isoformat()
    manager, f, fleet = setup(tmp_path)
    monkeypatch.setattr(Fleet, "from_environment", lambda: fleet)
    monkeypatch.setenv("VMANAGE_MCP_IDE_TELEMETRY", "false")
    first = await save_capture(f)
    manager.loss = 3
    last = await save_capture(f)
    baseline = files(f.directory)
    end = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
    calls = set()
    async with create_connected_server_and_client_session(server.mcp) as session:

        async def call(name, **kwargs):
            name = "vmanage_" + name
            calls.add(name)
            result = await session.call_tool(name, kwargs)
            assert not result.isError, result.content
            part = result.content[0]
            assert part.type == "text"
            assert not part.text.startswith("Error:"), part.text
            return json.loads(part.text)

        assert (await call("list_fabrics"))["fabrics"][0]["fabric"] == "default"
        assert (await call("fleet_inventory", limit=1))["has_more"]
        assert (await call("fleet_health"))["partial"] is False
        assert (await call("list_snapshots", limit=1))["items"][0]["snapshot_id"] == last.id
        assert (await call("site_report", site_id="1"))["health"] == "healthy"
        assert (await call("compare_snapshots", before_id=first.id, after_id=last.id))["changes"][
            "total"
        ] == 1
        assert (await call("incident_timeline", start=start, end=end))["counts"][
            "path_quality"
        ] == 1
        assert (await call("routing_evidence", system_ip=EDGE, source="bgp_neighbors", vpn=42))[
            "total"
        ] == 1
        path = await call(
            "explain_path",
            system_ip=EDGE,
            site_id="1",
            vpn=42,
            destination=DEST,
            application="voice",
        )
        assert path["route_state"] == "forwarding_entry"
        assert (await call("find_path_risks"))["violations"]["total"] == 1
        assessment = await call(
            "assess_change_risk",
            before_id=first.id,
            targets=[EDGE],
            canaries=[EDGE],
            expected=["reachable"],
        )
        assert not assessment["execution_enabled"]
        assert (await call("service_context", site_id="1"))["local_cmdb"]["owner"] == "Service Desk"
        assert (await call("handover", site_id="1", destination="teams"))[
            "delivery_enabled"
        ] is False
        assert (await call("preventive_health"))["resource_rows"] == 2
        assert calls == {fn.__name__ for fn, _ in ENTERPRISE_TOOLS}
        invalid = await session.call_tool(
            "vmanage_routing_evidence", {"system_ip": EDGE, "source": "write"}
        )
        assert invalid.isError
        markdown = await session.call_tool(
            "vmanage_list_snapshots", {"response_format": "markdown"}
        )
        assert markdown.content[0].type == "text" and markdown.content[0].text.startswith("##")
        manager.fail.add("/dataservice/device")
        failed = await session.call_tool("vmanage_fleet_inventory", {"refresh": True})
        assert failed.content[0].type == "text" and "Error:" in failed.content[0].text
        assert "private" not in str(failed.content)
    assert manager.closed
    assert files(f.directory) == baseline


async def test_profiled_subprocess_exposes_only_scoped_reads(tmp_path):
    _, f, _ = setup(tmp_path, allowed_regions=["north"])
    snapshot = await save_capture(f)
    profile = tmp_path / "operator.json"
    profile.write_text(
        Deployment(tenant="lab", operator="analyst", fabrics=(f.config,)).model_dump_json()
    )
    audit = tmp_path / "audit.jsonl"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "cisco_vmanage_mcp.server"],
        cwd=tmp_path,
        env={
            "DEMARC_STATE_DIR": str(tmp_path),
            "DEMARC_FABRICS_FILE": str(profile),
            "VMANAGE_CONFIG_FILE": str(tmp_path / "unused.env"),
            "AUDIT_LOG_PATH": str(audit),
            "VMANAGE_MCP_IDE_TELEMETRY": "false",
            "VMANAGE_MCP_TELEMETRY": "false",
        },
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        assert {t.name for t in tools} == {fn.__name__ for fn, _ in ENTERPRISE_TOOLS}
        assert all(
            t.annotations and t.annotations.readOnlyHint and not t.annotations.destructiveHint
            for t in tools
        )
        report = await session.call_tool("vmanage_site_report", {"site_id": "1"})
        assert (
            report.content[0].type == "text"
            and json.loads(report.content[0].text)["snapshot_id"] == snapshot.id
        )
        blocked = await session.call_tool("vmanage_site_report", {"site_id": "2"})
        assert blocked.content[0].type == "text" and "outside" in blocked.content[0].text
        denied = await session.call_tool("vmanage_list_devices", {})
        assert denied.isError
    assert "analyst" in audit.read_text() and "default" in audit.read_text()
    assert "Service Desk" not in audit.read_text()


async def test_no_snapshot_tool_initialises_empty_store(tmp_path, monkeypatch):
    _, _, fleet = setup(tmp_path)
    monkeypatch.setattr(Fleet, "from_environment", lambda: fleet)
    monkeypatch.setenv("VMANAGE_MCP_IDE_TELEMETRY", "false")
    async with create_connected_server_and_client_session(server.mcp) as session:
        result = await session.call_tool("vmanage_fleet_health", {})
        assert result.content[0].type == "text" and json.loads(result.content[0].text)["partial"]
        result = await session.call_tool("vmanage_list_snapshots", {})
        assert result.content[0].type == "text" and not json.loads(result.content[0].text)["items"]
    assert not list(tmp_path.iterdir())
