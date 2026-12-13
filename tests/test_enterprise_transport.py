"""End-to-end Manager HTTP contract for the recorder, with networking replaced by a fixture."""

import json
from collections import Counter
from unittest.mock import Mock

import httpx
import pytest

from cisco_vmanage_mcp.client import VManageClient
from cisco_vmanage_mcp.services import audit
from cisco_vmanage_mcp.services.fabrics import INVENTORY, Deployment, Fleet
from cisco_vmanage_mcp.services.history import History
from cisco_vmanage_mcp.services.recorder import BFD, LOGS, save_capture
from tests.enterprise_fixtures import EDGE, Manager, config


@pytest.mark.asyncio
async def test_approved_fabric_http_methods_reauthentication_and_audit(tmp_path, monkeypatch):
    manager = Manager(2)
    profile = tmp_path / "profile.json"
    cfg = config(
        requests_per_second=100,
        username_env="LAB_USER",
        password_env="LAB_PASS",
        capture_hashes=True,
    )
    profile.write_text(
        Deployment(tenant="test", operator="network-reader", fabrics=(cfg,)).model_dump_json()
    )
    monkeypatch.setenv("DEMARC_FABRICS_FILE", str(profile))
    monkeypatch.setenv("DEMARC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LAB_USER", "fixture-reader")
    monkeypatch.setenv("LAB_PASS", "fixture-credential")
    monkeypatch.setenv("VMANAGE_MAX_RETRIES", "2")
    monkeypatch.setenv("VMANAGE_VERIFY_SSL", "false")
    logger = Mock()
    monkeypatch.setattr(audit, "_audit_logger", logger)
    requests = []
    counts = Counter()

    async def reply(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requests.append((request.method, path, request.url.host))
        counts[path] += 1
        if path == "/j_security_check":
            return httpx.Response(200)
        if path == "/dataservice/client/token":
            return httpx.Response(200, text=f"session-{counts[path]}")
        if path == "/logout":
            return httpx.Response(200)
        if path == INVENTORY and counts[path] == 1:
            return httpx.Response(401)
        if path == INVENTORY and counts[path] == 2:
            return httpx.Response(429, headers={"Retry-After": "0"})
        if path.startswith("/dataservice/template/config/running/"):
            return httpx.Response(200, text=await manager.get_raw(path))
        if path == LOGS["event"]:
            return httpx.Response(
                200,
                json={
                    "data": manager.data[path],
                    "pageInfo": {"scrollId": "opaque", "hasMoreData": True},
                },
            )
        if path == LOGS["event"] + "/page":
            return httpx.Response(
                200,
                json={
                    "data": [{**manager.data[LOGS["event"]][0], "eventname": "next"}],
                    "pageInfo": {"hasMoreData": False},
                },
            )
        return httpx.Response(200, json=await manager.get(path, dict(request.url.params)))

    real_http = httpx.AsyncClient

    def simulated(*args, **kwargs):
        return real_http(*args, transport=httpx.MockTransport(reply), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", simulated)
    fleet = Fleet.from_environment()
    f = fleet.select("default")
    try:
        client = f.reader.client
        assert isinstance(client, VManageClient) and client.verify_ssl
        snapshot = await save_capture(f)
        assert not snapshot.partial
        assert len(snapshot.configuration_hashes) == 2 and EDGE in snapshot.configuration_hashes
        assert sum(record.kind == "event" for record in snapshot.records) == 2
        assert History(f).get() == snapshot
    finally:
        await fleet.close()
    assert counts[INVENTORY] == 3 and counts["/j_security_check"] == 2 and counts["/logout"] == 1
    assert counts[BFD] == 2 and counts[LOGS["event"] + "/page"] == 1
    assert all(host == "lab.invalid" for _, _, host in requests)
    assert all(
        method == "GET" or (method, path) == ("POST", "/j_security_check")
        for method, path, _ in requests
    )
    entries = [json.loads(call.args[0]) for call in logger.info.call_args_list]
    assert entries and all(
        e["fabric"] == "default" and e["operator"] == "network-reader" for e in entries
    )
    assert all(
        x not in json.dumps(entries)
        for x in ("fixture-credential", "session-", "private-config", "opaque")
    )
