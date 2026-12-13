"""Fictional, read-only responses for the enterprise workflow tests."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

from cisco_vmanage_mcp.services.fabrics import INVENTORY, Deployment, FabricConfig, Fleet
from cisco_vmanage_mcp.services.paths import ENDPOINTS
from cisco_vmanage_mcp.services.recorder import APP_ROUTE_ENDPOINT, BFD, LOGS, POLICY
from scripts.benchmark_enterprise import OfflineReader, SyntheticManager

EDGE = "10.0.0.1"
PEER = "192.0.2.20"
OTHER = "10.0.0.2"
SITE = "1"
DEST = "203.0.113.42"
BULK = "/dataservice/data/device/state/SystemStatus"
CERTS = "/dataservice/certificate/vedge/list"
CLUSTER = "/dataservice/clusterManagement/list"
GROUP = "/dataservice/v1/config-group/group1"
TEMPLATE = "/dataservice/template/device/config/attached/base"


def config(**kw) -> FabricConfig:
    raw = {
        "id": "default",
        "host": "lab.invalid",
        "sites": {
            "1": {
                "region": "north",
                "owner": "Service Desk",
                "criticality": "high",
                "services": ["voice"],
                "circuits": [
                    {
                        "reference": "abc123",
                        "provider": "Carrier",
                        "color": "mpls",
                        "system_ip": EDGE,
                    }
                ],
            },
            "2": {"region": "south", "owner": "Outside-grant"},
        },
        "intents": [
            {
                "site": "1",
                "vpn": 42,
                "application": "voice",
                "destination": "203.0.113.0/24",
                "preferred": ["mpls"],
                "excluded": ["biz-internet"],
                "sla_class": "gold",
                "latency_ms": 100,
                "jitter_ms": 30,
                "loss_percent": 1,
            }
        ],
    }
    return FabricConfig.model_validate({**raw, **kw})


class Manager(SyntheticManager):
    def __init__(self, size=2):
        super().__init__(size)
        self.reads: list[tuple[str, dict]] = []
        self.fail: set[str] = set()
        self.closed = False
        self.version = "17.12.1"
        self.loss = 0
        self.dropped = False
        self.unreachable: set[str] = set()
        self.invalid = False
        self.secret_config = "private-config"
        stamp = datetime.now(UTC)
        default = {"prefix": "0.0.0.0/0", "vpn-id": 42, "tloc-ip": "192.0.2.21"}
        exact = {"prefix": "203.0.113.0/24", "vpn-id": 42, "tloc-ip": PEER}
        self.data: dict[str, list[dict]] = {
            **{
                ENDPOINTS[k]: [default, exact, {**exact, "vpn-id": 19, "prefix": DEST + "/32"}]
                for k in ("omp_advertised", "omp_received", "bgp_routes", "forwarding")
            },
            ENDPOINTS["bgp_neighbors"]: [{"vpn-id": 42, "peer": PEER, "peer-state": "established"}],
            ENDPOINTS["tloc_received"]: [
                {"system-ip": PEER, "color": c} for c in ("mpls", "biz-internet")
            ],
            ENDPOINTS["tloc_advertised"]: [{"system-ip": EDGE, "color": "mpls"}],
            ENDPOINTS["sla_classes"]: [
                {"index": 1, "name": "gold", "latency": 100, "jitter": 30, "loss": 1}
            ],
            ENDPOINTS["cloud_onramp"]: [{"application": "voice", "state": "active"}],
            ENDPOINTS["flows"]: [
                {
                    "application": "voice",
                    "vpn": 42,
                    "dst-ip": DEST,
                    "egress-color": "mpls",
                    "timestamp": stamp.isoformat(),
                    "private": "not-visible",
                },
                {"application": "voice", "vpn": 41, "dst-ip": DEST, "egress-color": "other"},
            ],
            LOGS["event"]: [
                {
                    "entry_time": stamp.isoformat(),
                    "eventname": "interface-down",
                    "system-ip": EDGE,
                    "message": "private message",
                    "user": "private-actor",
                }
            ],
            LOGS["alarm"]: [],
            LOGS["audit"]: [
                {
                    "entry_time": stamp.isoformat(),
                    "action": "policy-update",
                    "user": "private-actor",
                }
            ],
            POLICY: [{"policyId": "policy1", "isPolicyActivated": True}],
            CERTS: [
                {"system-ip": EDGE, "notAfter": (stamp + timedelta(days=12)).isoformat()},
                {"system-ip": OTHER, "notAfter": (stamp - timedelta(days=1)).isoformat()},
            ],
            CLUSTER: [{"systemIp": "192.0.2.3", "status": "up"}],
            GROUP + "/device/associate": [{"uuid": "uuid-1"}],
            TEMPLATE: [{"deviceIP": EDGE}],
        }

    async def close(self):
        self.closed = True

    async def get(self, endpoint: str, params: dict | None = None) -> dict:
        params = params or {}
        self.reads.append((endpoint, params))
        if endpoint in self.fail:
            raise RuntimeError("private transport detail")
        if endpoint == GROUP + "/device/associate":
            return {"devices": deepcopy(self.data[endpoint])}
        if endpoint in self.data:
            return {"data": deepcopy(self.data[endpoint])}
        if endpoint == GROUP:
            return {"profiles": [{"id": "voice-profile"}]}
        if endpoint == BULK:
            return {
                "data": [{"id": "device"}],
                "pageInfo": {"endId": "abc", "moreEntries": "startId" not in params},
            }
        payload = await super().get(endpoint, params)
        if endpoint == INVENTORY:
            payload["data"][0]["version"] = self.version
            for row in payload["data"]:
                if row["system-ip"] in self.unreachable:
                    row["reachability"] = "unreachable"
            if self.invalid:
                payload["data"].append({})
        if endpoint == APP_ROUTE_ENDPOINT and params["deviceId"] == EDGE:
            payload["data"][0]["loss"] = self.loss
        if endpoint == BFD and self.dropped and params["deviceId"] == EDGE:
            payload["data"][0]["state"] = "down"
        return payload

    async def get_raw(self, endpoint: str, params: dict | None = None) -> str:
        self.reads.append((endpoint, params or {}))
        if not endpoint.startswith("/dataservice/template/config/running/uuid-"):
            raise AssertionError("unexpected config request")
        return self.secret_config if endpoint.endswith("-1") else "unchanged"


def setup(tmp_path, manager=None, **kw):
    manager = manager or Manager()
    deployment = Deployment(tenant="lab", operator="analyst", fabrics=(config(**kw),))
    fleet = Fleet(deployment, tmp_path, lambda _: manager)
    fabric = fleet.select("default")
    fabric._reader = OfflineReader(manager, fabric.config, "analyst")
    return manager, fabric, fleet
