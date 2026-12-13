"""Operational acceptance tests. No access to a Manager or external provider."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from cisco_vmanage_mcp.services.change_risk import assess, verification_findings
from cisco_vmanage_mcp.services.connectors import (
    ConnectorRegistry,
    HTTPJSONConnector,
    ThousandEyesConnector,
)
from cisco_vmanage_mcp.services.fabrics import INVENTORY, EvidenceError
from cisco_vmanage_mcp.services.handover import handover, service_context
from cisco_vmanage_mcp.services.history import History
from cisco_vmanage_mcp.services.paths import (
    ENDPOINTS,
    covers,
    explain,
    path_risks,
    preventive,
    routing,
    select_routes,
)
from cisco_vmanage_mcp.services.recorder import LOGS, POLICY, capture, save_capture
from cisco_vmanage_mcp.services.snapshots import SnapshotStore
from tests.enterprise_fixtures import (
    BULK,
    CERTS,
    CLUSTER,
    DEST,
    EDGE,
    GROUP,
    OTHER,
    PEER,
    TEMPLATE,
    setup,
)


@pytest.mark.asyncio
async def test_application_correlation_never_infers_forwarding(tmp_path):
    manager, f, _ = setup(tmp_path)

    async def query(flows=False):
        return await explain(f, EDGE, "1", 42, DEST, "VOICE", flows)

    result = await query()
    assert not result["partial"]
    assert result["active_policy_ids"] == ["policy1"]
    assert result["observed_forwarding"] == "unknown"
    assert ENDPOINTS["flows"] not in {path for path, _ in manager.reads}
    assert result["route_state"] == "forwarding_entry"
    assert result["routes"]["omp_received"] == [
        {"prefix": "203.0.113.0/24", "vpn-id": "42", "tloc-ip": PEER}
    ]
    first, second = result["candidates"]
    assert first["assessment"] == "meets_measured_limits" and first["policy_preference"] == 1
    assert first["received_tloc"] and first["sla_class"] == "gold" and first["bfd"] == "up"
    assert second["assessment"] == "excluded" and second["color"] == "biz-internet"
    assert result["cloud_onramp"][0]["state"] == "active"
    manager.loss = 3
    degraded = await query(True)
    assert degraded["candidates"][0]["assessment"] == "sla_violation"
    assert [r["color"] for r in degraded["observed_forwarding"]] == ["mpls"]
    assert "not-visible" not in json.dumps(degraded)
    manager.loss = 0
    manager.dropped = True
    assert (await query())["candidates"][0]["assessment"] == "down"
    manager.dropped = False
    manager.fail.add(ENDPOINTS["forwarding"])
    assert (await query())["route_state"] == "learned_only"
    manager.fail.clear()
    manager.data[ENDPOINTS["forwarding"]] = []
    assert (await query())["route_state"] == "learned_without_forwarding"
    manager.data[ENDPOINTS["bgp_routes"]] = []
    manager.data[ENDPOINTS["omp_received"]] = []
    missing = await query()
    assert missing["route_state"] == "no_matching_route"
    assert missing["candidates"][0]["assessment"] == "unknown" and missing["partial"]
    manager.fail.add(ENDPOINTS["forwarding"])
    assert (await query())["route_state"] == "unknown"
    with pytest.raises(EvidenceError):
        await explain(f, EDGE, "1", 42, "not an address", "voice", False)
    with pytest.raises(EvidenceError):
        await explain(f, EDGE, "2", 42, DEST, "voice", False)


@pytest.mark.asyncio
async def test_invalid_inventory_never_dispatches_live_route_reads(tmp_path):
    manager, f, _ = setup(tmp_path)
    manager.invalid = True
    with pytest.raises(EvidenceError, match="inventory"):
        await routing(f, EDGE, "bgp_routes", 42, 1, 0)
    assert manager.reads == [(INVENTORY, {})]


@pytest.mark.asyncio
async def test_restricted_paths_withhold_remote_identities_and_flow_records(tmp_path):
    manager, f, _ = setup(tmp_path, allowed_sites=["1"])
    result = await explain(f, EDGE, "1", 42, DEST, "voice", False)
    assert PEER not in json.dumps(result) and POLICY not in json.dumps(result)
    assert result["candidates"][0]["peer"] == "withheld"
    for source in ENDPOINTS:
        if source in {"policies", "flows"}:
            with pytest.raises(EvidenceError):
                await routing(f, EDGE, source, None, 1, 0)
        else:
            evidence = await routing(f, EDGE, source, None, 1, 0)
            assert PEER not in json.dumps(evidence)
    with pytest.raises(EvidenceError, match="Flow"):
        await explain(f, EDGE, "1", 42, DEST, "voice", True)
    with pytest.raises(EvidenceError):
        await routing(f, OTHER, "bgp_routes", None, 1, 0)
    with pytest.raises(EvidenceError):
        await routing(f, EDGE, "bfd", 1, 1, 0)
    with pytest.raises(EvidenceError):
        await preventive(f, 5, 1, 0)
    assert not {ENDPOINTS["flows"], POLICY, CERTS}.intersection(p for p, _ in manager.reads)


def test_ipv6_longest_prefix_and_malformed_routes():
    assert covers("2001:db8::/32", "2001:db8:2::/64")
    assert not covers("192.0.2.0/24", "192.0.2.0/23")
    assert not covers("not-ip", DEST)
    route = {"vpn": 0, "prefix": "2001:db8::", "prefix-length": 32}
    rows, valid = select_routes(
        [{"vpn": 0, "network": "::/0"}, route, {}, {"vpn": 0, "network": "bad"}], 0, "2001:db8:2::1"
    )
    assert rows == [route] and not valid


@pytest.mark.asyncio
async def test_risks_and_preventive_maintenance(tmp_path):
    manager, f, _ = setup(tmp_path)
    manager.loss = 6
    manager.dropped = True
    snapshot = await save_capture(f)
    screen = path_risks(f, snapshot.id, "1", {"loss_percent": 1}, 10, 0)
    assert screen["low_redundancy"]["items"] == [{"site_id": "1", "up_colors": ["biz-internet"]}]
    assert screen["violations"]["items"][0]["violations"] == ["loss_percent"]
    assert snapshot.devices[0].reachable
    with pytest.raises(EvidenceError):
        path_risks(f, None, "missing", {}, 1, 0)
    result = await preventive(f, 45, 1, 0)
    assert not result["partial"] and result["resource_rows"] == 2
    assert result["expiring"]["total"] == 2 and result["expiring"]["items"][0]["expired"]
    assert (BULK, {"count": 1000, "startId": "abc"}) in manager.reads
    assert result["controllers"]["vmanage"]["fewer_than_two_reachable"]
    manager.data[CERTS].append({"valid-until": "unknown"})
    manager.data[CLUSTER] = [{}]
    manager.fail.add(BULK)
    partial = await preventive(f, 1, 10, 0)
    assert partial["partial"] and partial["expiry_unknown"] == 1
    assert {"cluster_status", "system_status"} <= set(partial["unavailable"])


@pytest.mark.asyncio
async def test_target_precheck_and_post_verification_are_bound_to_baseline(tmp_path):
    manager, f, _ = setup(
        tmp_path, templates=["base"], config_groups=["group1"], capture_hashes=True
    )
    first = await save_capture(f)
    expected = [
        "healthy",
        "reachable",
        "configuration_changed",
        "version=17.12.2",
        "template=base",
        "group=group1",
        "profile=voice-profile",
        "policy=policy1",
    ]

    def check(after=None, digest=None, conditions=expected):
        return assess(f, first.id, ["edge-1"], ["uuid-1"], conditions, after, digest)

    pre = check()
    assert pre["targets"][0]["profiles"] == ("voice-profile",)
    assert pre["impacted_sites"][0]["circuits"] == ["abc123"]
    assert pre["precheck"] == "review" and not pre["execution_enabled"]
    digest = pre["assessment_id"]
    manager.version = "17.12.2"
    manager.secret_config = "different configuration"
    last = await save_capture(f)
    verified = check(last.id, digest)
    assert verified["verification"] == "passed" and not verified["rollback_review"]
    with pytest.raises(EvidenceError, match="differ"):
        check(last.id, digest, ["reachable"])
    with pytest.raises(EvidenceError, match="later"):
        check(first.id, digest)
    with pytest.raises(EvidenceError, match="differ"):
        assess(f, first.id, [OTHER], [OTHER], expected, last.id, digest)
    with pytest.raises(EvidenceError):
        check(conditions=["send change"])
    for targets, canary in ((["missing"], [EDGE]), ([EDGE, "edge-1"], [EDGE]), ([EDGE], [OTHER])):
        with pytest.raises(EvidenceError):
            assess(f, first.id, targets, canary, expected, None, None)
    manager.unreachable = {OTHER}
    failed = check((await save_capture(f)).id, digest)
    assert failed["rollback_review"] and failed["verification"] == "failed"
    assert any(OTHER in finding for finding in failed["failures"])
    manager.unreachable.clear()
    manager.loss = 2
    degraded = check((await save_capture(f)).id, digest)
    assert any("loss crossed" in s for s in degraded["failures"])
    manager.loss = 0
    manager.dropped = True
    assert check((await save_capture(f)).id, digest)["verification"] == "failed"


@pytest.mark.asyncio
async def test_verification_rejects_disappearing_canary_swapped_identity_and_peer_changes(tmp_path):
    _, f, _ = setup(tmp_path)
    base = await capture(f)
    edge, peer = base.devices
    for devices, reason in (
        ((peer,), "disappeared"),
        ((edge.model_copy(update={"device_uuid": "another-device"}), peer), "identity"),
        ((edge, peer.model_copy(update={"version": "other-version"})), "non-target"),
    ):
        result, _ = verification_findings(
            base, base.model_copy(update={"devices": devices}), {EDGE: edge}, ["healthy"]
        )
        assert any(reason in item for item in result)
    outcome, gaps = verification_findings(
        base, base, {EDGE: edge}, ["configuration_changed", "profile=new", "version=xyz"]
    )
    assert len(gaps) == 2 and len(outcome) == 1
    assert verification_findings(base, base, {}, ["healthy"])[1]


@pytest.mark.asyncio
async def test_reused_stale_or_partial_measurements_cannot_pass_verification(tmp_path):
    manager, f, _ = setup(tmp_path, detail_ttl_seconds=3600, interval_seconds=60)
    start = await save_capture(f)
    args = (f, start.id, [EDGE], [EDGE], ["reachable"])
    pre = assess(*args, None, None)
    second = await save_capture(f)
    result = assess(*args, second.id, pre["assessment_id"])
    assert result["verification"] == "inconclusive" and "carried" in result["gaps"][0]
    manager.fail.add(LOGS["audit"])
    incomplete = await save_capture(f)
    assert (
        assess(f, incomplete.id, [EDGE], [EDGE], ["healthy"], None, None)["precheck"] == "blocked"
    )
    stale = start.model_copy(
        update={"id": "stale", "source_freshness": {"x": datetime.now(UTC) - timedelta(hours=2)}}
    )
    SnapshotStore(f.directory).add(stale)
    assert assess(f, stale.id, [EDGE], [EDGE], ["healthy"], None, None)["precheck"] == "blocked"


@pytest.mark.asyncio
async def test_partial_attachments_never_claim_an_applied_profile(tmp_path):
    manager, f, _ = setup(tmp_path, config_groups=["group1"], templates=["base"])
    manager.fail.add(GROUP)
    manager.data[TEMPLATE] = [{"uuid": "unmatched"}]
    result = await capture(f)
    assert result.partial and not result.devices[0].profile_ids
    assert GROUP + "/device/associate" in result.incomplete_sources
    assert TEMPLATE in result.incomplete_sources


@pytest.mark.asyncio
async def test_audiences_share_timing_without_leaking_circuit_or_device_details(tmp_path):
    manager, f, _ = setup(tmp_path, capture_hashes=True)
    manager.unreachable.add(EDGE)
    s = await save_capture(f)
    reads = len(manager.reads)
    for name in ("carrier", "manager", "noc", "teams", "webex", "servicenow", "tac"):
        circuit = "abc123" if name == "carrier" else None
        package = handover(f, s.id, "1", name, circuit)
        assert package == handover(f, None, "1", name, circuit)
        assert not package["delivery_enabled"] and len(package["content_sha256"]) == 64
        text = json.dumps(package)
        assert s.captured_at.isoformat() in text
        assert all(x not in text for x in ("private", EDGE, OTHER, PEER, "Outside-grant", "uuid-1"))
        if name in ("carrier", "teams", "webex", "tac"):
            assert "Service Desk" not in text
        if name == "carrier":
            assert "abc123" in text and "mpls" not in text and "voice" not in text
        elif name == "manager":
            assert "unreachable_edges" in text and "abc123" not in text
        elif name == "servicenow":
            assert package["preview"]["assignment_group"] == "Service Desk"
        elif name == "tac":
            assert package["preview"]["devices"][0]["alias"] == "edge-1"
    for name, circuit in (("carrier", None), ("carrier", "other"), ("send", None)):
        with pytest.raises(EvidenceError):
            handover(f, None, "1", name, circuit)
    assert len(manager.reads) == reads and len(History(f).listing(10, 0)["items"]) == 1


@pytest.mark.asyncio
async def test_explicit_external_reads_are_limited_to_configured_feeds_and_site(tmp_path):
    _, f, _ = setup(tmp_path, connectors=["servicenow", "splunk", "cmdb", "thousandeyes"])
    registry = ConnectorRegistry()
    requests = []

    def reply(request: httpx.Request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "site_id": "1",
                        "number": "INC001",
                        "event_id": "event-1",
                        "circuit_id": "circuit-1",
                        "description": "private detail",
                        "token": "private-token",
                    },
                    {"site_id": "1", "fabric": "elsewhere", "number": "private number"},
                    {"site_id": "2", "owner": "private owner"},
                    {"site_id": "1", "notes": "private notes"},
                ]
            },
        )

    for name, cap in (("servicenow", "incidents"), ("cmdb", "ownership"), ("splunk", "events")):
        registry.register(
            HTTPJSONConnector(
                connector_id=name,
                display_name=name,
                capability=cap,
                url=f"https://{name}.invalid/evidence",
                access_credential="fake",
                transport=httpx.MockTransport(reply),
            )
        )
    mcp = AsyncMock()
    mcp.call_tool.return_value = {"alerts": [{"site_id": "1", "alertId": "te-1", "raw": "private"}]}
    registry.register(ThousandEyesConnector(caller=mcp, enabled=True))
    assert not (await service_context(f, "1", 3, [], registry))["external"]
    assert not requests and not mcp.call_tool.called
    with pytest.raises(EvidenceError):
        await service_context(f, "1", 3, ["other"], registry)
    with pytest.raises(EvidenceError):
        await service_context(f, "9", 3, ["cmdb"], registry)
    joined = await service_context(
        f, "1", 3, ["cmdb", "servicenow", "thousandeyes", "splunk"], registry
    )
    assert len(requests) == 3
    for request in requests:
        assert request.method == "GET" and dict(request.url.params) == {
            "site_id": "1",
            "window_hours": "3",
        }
    mcp.call_tool.assert_awaited_once_with("get_alerts", {"site_id": "1", "window_hours": 3})
    assert joined["partial"] and "private" not in json.dumps(joined)
    assert all(s["state"] == "ok" and len(s["items"]) == 1 for s in joined["external"])
    assert all(k in json.dumps(joined) for k in ("INC001", "event-1", "circuit-1", "te-1"))
    disabled = await service_context(f, "1", 3, ["cmdb"], ConnectorRegistry())
    assert disabled["partial"] and disabled["external"][0]["state"] == "disabled"
    invalid = ThousandEyesConnector(caller=mcp, enabled=True, alert_tool="create_incident")
    with pytest.raises(ValueError):
        await invalid.collect("alerts", {})
    assert mcp.call_tool.await_count == 1
