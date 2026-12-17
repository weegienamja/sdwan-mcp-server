"""Scope, evidence, failure isolation and offline dashboard checks."""

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from starlette.testclient import TestClient

from cisco_vmanage_mcp.client import ConfigurationError
from cisco_vmanage_mcp.services import global_view
from cisco_vmanage_mcp.services.fabrics import INVENTORY, Deployment, Fleet, Site
from cisco_vmanage_mcp.services.global_view import edge_status, position, summary
from cisco_vmanage_mcp.services.governance import GovernanceActor
from cisco_vmanage_mcp.services.recorder import BFD
from cisco_vmanage_mcp.webapp import create_web_app
from tests.enterprise_fixtures import EDGE, Manager, config, setup
from tests.test_webapp import StaticIdentityVerifier, WebClient, _oidc_settings

API = "/api/v1/global"
SITE = API + "/site?manager=default&site=1"


def test_demo_is_local_and_independent_of_live_profile(monkeypatch):
    monkeypatch.setenv("DEMARC_FABRICS_FILE", "invalid-path")
    with pytest.raises(ConfigurationError):
        create_web_app()
    with TestClient(create_web_app(demo=True)) as browser:
        assert "WANCairn" in browser.get("/").text
        assert browser.get("/health/ready").json() == {"status": "ready"}
        for path in [
            "global.html",
            "global.js",
            "world-map.js",
            "global.css",
            "cairn.svg",
            "world.json",
        ]:
            assert browser.get("/assets/" + path).status_code == 200
        data = browser.get(API).json()
        assert data["demo"] and not data["canvas"]
        sites = [s for m in data["managers"] for s in m["sites"]]
        assert len({(s["manager"], s["id"]) for s in sites}) == len(sites) == 36
        assert len({s["region"] for s in sites}) == 6
        assert sum(s["edges"] for s in sites) == 72
        assert [s["status"] for s in sites].count("degraded") == 4
        assert [s["status"] for s in sites].count("down") == 2
        assert (
            browser.get(SITE.replace("default&site=1", "vManage-east&site=101")).json()["site"][
                "name"
            ]
            == "Mumbai"
        )
        assert (
            browser.get(SITE.replace("default&site=1", "vManage-central&site=101")).json()["site"][
                "name"
            ]
            == "Glasgow"
        )
        assert browser.get(API, headers={"Host": "untrusted.example"}).status_code == 403
    with pytest.raises(ValueError, match="local mode"):
        create_web_app(demo=True, deployment_settings=_oidc_settings())


def test_manager_and_site_isolation_with_matching_addresses(tmp_path):
    a, b = Manager(), Manager()
    a.unreachable.add(EDGE)
    b.loss = 3
    profile = Deployment(
        tenant="example",
        operator="ops",
        fabrics=(
            config(allowed_regions=("north",)),
            config(id="other", host="other.invalid", allowed_sites=("1",)),
        ),
    )
    fleet = Fleet(profile, tmp_path, lambda cfg: a if cfg.id == "default" else b)
    with TestClient(create_web_app(fleet=fleet)) as browser:
        assert browser.get("/").text == browser.get("/global").text
        for endpoint in ("/api/v1/setup", "/api/v1/overview", "/api/v1/topology", "/api/meta"):
            assert browser.get(endpoint).status_code == 404
        assert browser.post(API).status_code == 405
        result = browser.get(API)
        assert result.headers["cache-control"] == "no-store"
        assert "Outside-grant" not in result.text and "invalid" not in result.text
        first, second = result.json()["managers"]
        assert [s["status"] for s in first["sites"]] == ["down"]
        assert [s["status"] for s in second["sites"]] == ["healthy"]
        browser.get(API)
        assert a.reads == b.reads == [(INVENTORY, {})]
        for url in [SITE[:-1] + "2", SITE.replace("default", "missing"), SITE + "&offset=-8"]:
            assert browser.get(url).status_code == 404
        assert browser.get(SITE + "&offset=oops").status_code == 400
        response = browser.get(SITE.replace("default", "other"))
        device = response.json()["devices"][0]
        assert device["ip"] == EDGE and device["evidence"]["paths"]["mpls"]["loss_percent"] == 3
        assert "192.0.2.20" not in response.text and "private" not in response.text
        assert len(a.reads) == 1 and len(b.reads) == 5
        a.fail.add(INVENTORY)
        result = browser.get(API + "?refresh=1")
        first, second = result.json()["managers"]
        assert first["state"] == "offline" and first["sites"][0]["status"] == "unknown"
        assert second["state"] == "online"
        assert "private" not in result.text
        assert browser.get(SITE).status_code == 503


def test_partial_inventory_blocks_detail_and_incomplete_sessions_are_labelled(tmp_path):
    manager, _, fleet = setup(tmp_path, capture_hashes=True)
    with TestClient(create_web_app(fleet=fleet)) as browser:
        manager.invalid = True
        result = browser.get(API).json()["managers"][0]
        assert result["state"] == "partial"
        assert all(s["status"] == "unknown" for s in result["sites"])
        assert browser.get(SITE).status_code == 503
        assert all(path == INVENTORY for path, _ in manager.reads)
        manager.invalid = False
        manager.fail.add(BFD)
        result = browser.get(SITE).json()
        evidence = result["devices"][0]["evidence"]
        assert evidence["partial"] and evidence["bfd"] == [None, None]
        assert result["services"] == ["voice"] and result["circuits"][0]["reference"] == "abc123"
        assert not any("/config/" in path for path, _ in manager.reads)


def test_site_paging_and_membership_rechecked(tmp_path):
    manager, _, fleet = setup(tmp_path, requests_per_second=100)
    manager.data[INVENTORY] = [
        {
            "device-type": "vedge",
            "site-id": "1",
            "system-ip": f"10.8.0.{i}",
            "reachability": "reachable",
        }
        for i in range(1, 10)
    ]
    with TestClient(create_web_app(fleet=fleet)) as browser:
        assert len(browser.get(SITE).json()["devices"]) == 8
        assert len(browser.get(SITE + "&offset=8").json()["devices"]) == 1
        assert browser.get(SITE + "&offset=16").status_code == 404
        for row in manager.data[INVENTORY]:
            row["site-id"] = "2"
        before = len(manager.reads)
        assert browser.get(SITE).json()["devices"] == []
        assert len(manager.reads) == before + 1


def test_positions_health_and_no_location_leak_to_reports(tmp_path):
    meta = {"region": "north", "owner": "ops"}
    for bad in (
        {"latitude": 12},
        {"longitude": 1},
        {"latitude": 100, "longitude": 0},
        {"latitude": 1, "longitude": float("nan")},
    ):
        with pytest.raises(ValidationError):
            Site.model_validate({**meta, **bad})
    site = Site.model_validate({**meta, "latitude": 0, "longitude": 0})
    assert "longitude" not in site.service_context()
    row = {"latitude": "50.1", "longitude": "-4.3", "reachability": "reachable"}
    assert position(None, [row]) == {"lat": 50.1, "lon": -4.3, "source": "inventory"}
    assert position(site, [row]) == {"lat": 0, "lon": 0, "source": "profile"}
    assert position(None, [row, {**row, "latitude": 20}]) is None
    assert position(None, [{}, {"lat": 0, "lng": 0}]) is None
    assert edge_status({"state": "green"}) == "unknown"
    assert edge_status({**row, "state": "yellow"}) == "degraded"
    _, fabric, _ = setup(tmp_path)
    assert (
        summary(fabric, "1", [row, {"reachability": "unreachable"}], True)["status"] == "degraded"
    )
    assert summary(fabric, "1", [], True)["status"] == "unknown"


def test_profile_env_example_and_missing_credentials(monkeypatch):
    path = Path("deploy/demarc-fabrics.example.json")
    monkeypatch.setenv("DEMARC_FABRICS_FILE", str(path))
    for cfg in json.loads(path.read_text())["fabrics"]:
        monkeypatch.delenv(cfg["password_env"], raising=False)
    with TestClient(create_web_app()) as browser:
        data = browser.get(API)
        assert all(m["state"] == "offline" for m in data.json()["managers"])
        assert "MANAGER_PASSWORD" not in data.text and ".invalid" not in data.text
        assert browser.get("/api/v1/setup").status_code == 404


def test_oidc_tenant_and_viewer(tmp_path):
    _, _, fleet = setup(tmp_path)
    settings = _oidc_settings()
    actor = GovernanceActor(
        id="reader", tenant_id="customer-a", display_name="Operator", role="viewer"
    )
    verifier = StaticIdentityVerifier(actor)
    with pytest.raises(ValueError, match="tenant"):
        create_web_app(fleet=fleet, deployment_settings=settings, identity_verifier=verifier)
    fleet.tenant = "customer-a"
    app = create_web_app(fleet=fleet, deployment_settings=settings, identity_verifier=verifier)
    with TestClient(app, base_url="https://operations.example.com") as browser:
        assert browser.get(API).status_code == 401
        assert browser.get(API, headers={"Authorization": "Bearer signed-token"}).status_code == 200


def test_canvas_navigation_and_unconfigured_manager():
    with TestClient(create_web_app(client_factory=WebClient)) as browser:
        assert 'href="/global"' in browser.get("/").text
        assert browser.get("/global").status_code == 200
        data = browser.get(API).json()
        assert data["canvas"] and not data["demo"]
        assert [s["id"] for s in data["managers"][0]["sites"]] == ["100"]

    def unavailable():
        raise ValueError("private connection failure")

    with TestClient(create_web_app(client_factory=unavailable)) as browser:
        assert browser.get(API).status_code == 503
        assert browser.get(SITE).status_code == 503


def test_timeout_is_bounded(tmp_path, monkeypatch):
    class Slow(Manager):
        async def get(self, endpoint, params=None):
            await asyncio.sleep(1)
            return await super().get(endpoint, params)

    _, _, fleet = setup(tmp_path, Slow())
    monkeypatch.setattr(global_view, "TIMEOUT", 0.01)
    with TestClient(create_web_app(fleet=fleet)) as browser:
        assert browser.get(API).json()["managers"][0]["state"] == "offline"
