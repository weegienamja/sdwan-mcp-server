"""Larger samples, missing batches, successive observations and read-only adapters."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cisco_vmanage_mcp.services.connectors import StreamableHTTPMCPToolCaller
from cisco_vmanage_mcp.services.fabrics import Deployment, EvidenceError
from cisco_vmanage_mcp.services.history import History
from cisco_vmanage_mcp.services.recorder import (
    APP_ROUTE_ENDPOINT,
    BFD,
    BULK_BFD,
    BULK_CONTROL,
    CONTROL,
    LOGS,
    capture,
    save_capture,
)
from cisco_vmanage_mcp.webapp import EvidenceAssistant
from tests.enterprise_fixtures import EDGE, OTHER, Manager, config, setup
from tests.test_webapp import WebClient


def test_sample_deployment_is_valid_and_has_no_secrets():
    path = Path(__file__).parents[1] / "deploy" / "demarc-fabrics.example.json"
    profile = Deployment.model_validate_json(path.read_bytes())
    assert all(f.host.endswith(".invalid") for f in profile.fabrics)
    assert profile.fabrics[0].bulk_sessions and profile.fabrics[1].restricted
    assert config().capture_budget(5000)["exceeds_interval"]
    assert not config(bulk_sessions=True).capture_budget(5000)["exceeds_interval"]
    assert config().capture_budget(6000)["exceeds_edge_cap"]
    with pytest.raises(ValueError):
        config(bulk_sessions=True, allowed_regions=["south"])


@pytest.mark.asyncio
async def test_large_bulk_session_capture_follows_every_page_and_reconciles_with_inventory(
    tmp_path,
):
    manager, f, _ = setup(tmp_path, Manager(1001), bulk_sessions=True)
    snap = await capture(f)
    assert not snap.partial and snap.coverage["bulk_edges"] == 1001
    assert snap.bfd_up == 2002 and snap.control_up == 1001 and snap.coverage["fallback_edges"] == 0
    assert snap.sessions[EDGE].bulk_sessions and snap.sessions[OTHER].colors == (
        "biz-internet",
        "mpls",
    )
    paths = [p for p, _ in manager.reads]
    assert paths.count(BULK_CONTROL) == 2 and paths.count(BULK_BFD) == 3
    assert paths.count(APP_ROUTE_ENDPOINT) == 1001 and BFD not in paths and CONTROL not in paths
    assert manager.peak <= f.config.concurrency


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault", ["truncated", "unavailable", "mismatch", "malformed", "duplicate"]
)
async def test_bulk_missing_or_invalid_falls_back_to_bounded_edge_reads(tmp_path, fault):
    manager, f, _ = setup(tmp_path, bulk_sessions=True, max_pages=1)
    original = manager.get

    async def get(endpoint, params=None):
        result = await original(endpoint, params)
        if endpoint == BULK_BFD:
            if fault == "truncated":
                result["pageInfo"]["moreEntries"] = True
            if fault == "unavailable":
                raise TimeoutError
            if fault == "mismatch":
                result["data"][0]["state"] = "down"
            if fault == "malformed":
                del result["data"][0]["vdevice-name"]
            if fault == "duplicate":
                result["data"].append(result["data"][0])
        return result

    manager.get = get
    snap = await capture(f)
    assert not snap.partial and snap.bfd_up == 4
    assert snap.coverage["fallback_edges"] == (1 if fault == "mismatch" else 2)
    assert (BFD, {"deviceId": EDGE}) in manager.reads
    manager.fail.add(BFD)
    incomplete = await capture(f)
    assert incomplete.partial and incomplete.coverage["failed"] > 0


@pytest.mark.asyncio
async def test_repeated_loss_evidence_is_distinct_from_single_observation_and_uptime(tmp_path):
    start = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    manager, f, _ = setup(tmp_path)
    manager.loss = 2
    first = await save_capture(f)
    await asyncio.sleep(0.01)
    manager.loss = 4
    second = await save_capture(f)
    assert all(d.reachable for d in second.devices)
    manager.loss = 0
    manager.data[LOGS["alarm"]] = [
        {
            "system-ip": EDGE,
            "severity": "critical",
            "entry_time": datetime.now(UTC).isoformat(),
            "active": True,
            "rule_name_display": "Service warning",
        }
    ]
    third = await save_capture(f)
    assert third.health == "critical"
    end = datetime.now(UTC).isoformat()

    def replay(offset=0):
        return History(f).timeline(start, end, "1", 1, offset)

    report = replay()
    assert report["longest_repeated_loss"]["observations"] == 2
    assert report["supporting_evidence"] == report["counterevidence"] == [first.id, second.id]
    assert report["events"]["has_more"] and report["events"]["total"] == sum(
        report["counts"].values()
    )
    assert replay(1)["events"]["items"] != report["events"]["items"]
    with pytest.raises(EvidenceError):
        replay(10001)


@pytest.mark.asyncio
async def test_checkpoints_are_never_counted_as_repeated_observations(tmp_path):
    start = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    manager, f, _ = setup(tmp_path, detail_ttl_seconds=120)
    manager.loss = 4
    await save_capture(f)
    second = await save_capture(f)
    assert second.coverage["reused"] == 2
    report = History(f).timeline(start, datetime.now(UTC).isoformat(), "1", 10, 0)
    assert report["longest_repeated_loss"] is None


@pytest.mark.asyncio
async def test_browser_snapshot_reuses_inventory_and_validates_detail_limits(monkeypatch):
    web = WebClient()
    calls = AsyncMock(wraps=web.get)
    monkeypatch.setattr(web, "get", calls)
    monkeypatch.setenv("VMANAGE_DETAIL_LIMIT", "5000")
    monkeypatch.setenv("VMANAGE_HASH_LIMIT", "800")
    tool = EvidenceAssistant(web)
    assert tool.detail_limit == 5000 and tool.hash_limit == 800
    result = await tool.capture_snapshot(include_configuration_hashes=True)
    assert result.configuration_hashes
    assert sum(c.args[0] == "/dataservice/device" for c in calls.await_args_list) == 1
    monkeypatch.setenv("VMANAGE_HASH_LIMIT", "0")
    with pytest.raises(ValueError, match="VMANAGE_HASH_LIMIT"):
        EvidenceAssistant(web)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "read_only,destructive", [(True, False), (False, False), (True, True), (None, None)]
)
async def test_external_mcp_hints_checked_before_call(monkeypatch, read_only, destructive):
    from mcp.client import streamable_http

    session = AsyncMock()
    hints = (
        SimpleNamespace(readOnlyHint=read_only, destructiveHint=destructive)
        if read_only is not None
        else None
    )
    session.list_tools.return_value = SimpleNamespace(
        tools=[SimpleNamespace(name="get_alerts", annotations=hints)]
    )
    session.call_tool.return_value = SimpleNamespace(
        model_dump=lambda **_: {"structuredContent": {"alerts": []}}
    )

    @asynccontextmanager
    async def streams(*args, **kwargs):
        yield None, None, None

    @asynccontextmanager
    async def client(*args, **kwargs):
        yield session

    monkeypatch.setattr(streamable_http, "streamable_http_client", streams)
    monkeypatch.setattr("mcp.ClientSession", client)
    api = StreamableHTTPMCPToolCaller("https://mock.invalid", "fake")
    if read_only and not destructive:
        assert await api.call_tool("get_alerts", {}) == {"alerts": []}
        session.call_tool.assert_awaited_once()
    else:
        with pytest.raises(ValueError, match="read-only"):
            await api.call_tool("get_alerts", {})
        session.call_tool.assert_not_called()
    with pytest.raises(ValueError):
        StreamableHTTPMCPToolCaller("https://user@mock.invalid", "fake")


@pytest.mark.asyncio
async def test_logs_ignore_conflicting_site_and_malformed_timestamps(tmp_path):
    manager, f, _ = setup(tmp_path, allowed_sites=["1"])
    now = datetime.now(UTC).isoformat()
    manager.data[LOGS["event"]] = [
        {"entry_time": now, "system-ip": EDGE, "site-id": "2", "eventname": "wrong-site"},
        {"entry_time": now, "system-ip": OTHER, "eventname": "not-allowed"},
        {"entry_time": "invalid", "system-ip": EDGE},
        {"entry_time": now, "system-ip": EDGE, "eventname": "private descriptor"},
    ]
    result = await capture(f)
    assert result.partial and len(result.records) == 1 and result.records[0].name == "event"
    assert "private" not in json.dumps(result.model_dump(mode="json"))


@pytest.mark.asyncio
async def test_unknown_alarm_scope_never_gives_a_clean_site_report(tmp_path):
    from cisco_vmanage_mcp.services.history import project

    manager, f, _ = setup(tmp_path)
    start = await capture(f)
    alarm = {"severity": "Critical", "entry_time": datetime.now(UTC).isoformat()}
    manager.data[LOGS["alarm"]] = [alarm]
    report = project(await capture(f), "1")
    assert report.partial and "unattributed-alarms" in report.incomplete_sources
    manager.data[LOGS["alarm"]] = [{**alarm, "values": [{"system-ip": EDGE}]}]
    current = await capture(f)
    assert project(current, "1").health == "critical"
    assert project(current, "2").health == "healthy"
    from cisco_vmanage_mcp.services.history import deltas

    assert any(r["kind"] == "active_alarm_count" for r in deltas(start, current))


@pytest.mark.asyncio
async def test_hash_collection_rejects_invalid_identity_and_non_configuration_responses():
    from cisco_vmanage_mcp.services.snapshots import read_configuration_digest

    client = AsyncMock()
    assert await read_configuration_digest(client, "bad/id") is None
    assert await read_configuration_digest(client, "a" * 201) is None
    client.get_raw.assert_not_called()
    client.get_raw.side_effect = ["", " <html>login", TimeoutError()]
    for _ in range(3):
        assert await read_configuration_digest(client, "uuid-1") is None
