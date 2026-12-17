"""Trusted process configuration and bounded, isolated Manager reads."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from cisco_vmanage_mcp.client import ConfigurationError, VManageClient
from cisco_vmanage_mcp.services.evidence import PAGE_FLAGS, complete_rows, more_pages, rows_from
from cisco_vmanage_mcp.services.persistence import canonical_sha256

Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}$")]
EnvName = Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]{0,99}$")]
INVENTORY = "/dataservice/device"
PAGE_ENDPOINTS = frozenset({"/dataservice/alarms", "/dataservice/event", "/dataservice/auditlog"})
audit_scope: ContextVar[tuple[str, str] | None] = ContextVar("demarc_scope", default=None)


class EvidenceError(ValueError):
    """Safe operator-facing errors. Never include exception details from a transport."""


@dataclass
class ReadBudget:
    """Shared by the child tasks of one investigation, including pagination."""

    limit: int
    used: int = 0
    exhausted: bool = False

    def charge(self) -> None:
        if self.used >= self.limit:
            self.exhausted = True
            raise EvidenceError("Manager read budget exhausted.")
        self.used += 1


read_budget: ContextVar[ReadBudget | None] = ContextVar("demarc_read_budget", default=None)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Circuit(Settings):
    reference: Name
    provider: str = Field(min_length=1, max_length=90)
    color: Name
    system_ip: str | None = None

    @field_validator("system_ip")
    @classmethod
    def valid_address(cls, value: str | None) -> str | None:
        return str(ip_address(value)) if value is not None else value


class Site(Settings):
    region: Name
    owner: str = Field(min_length=1, max_length=90)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    country: str | None = Field(default=None, min_length=1, max_length=90)
    city: str | None = Field(default=None, min_length=1, max_length=90)
    timezone: str | None = Field(default=None, min_length=1, max_length=80)
    latitude: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    longitude: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    criticality: Literal["low", "normal", "high", "critical"] = "normal"
    services: tuple[Name, ...] = ()
    circuits: tuple[Circuit, ...] = ()

    def service_context(self) -> dict:
        """Keep dashboard location fields out of existing investigation reports."""
        return self.model_dump(include={"region", "owner", "criticality", "services", "circuits"})

    @model_validator(mode="after")
    def coordinate_pair(self) -> Site:
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Set both latitude and longitude or omit both.")
        return self


class Intent(Settings):
    """Customer-supplied expected policy. Never passed off as effective policy."""

    application: Name
    vpn: int = Field(ge=0, le=65535)
    destination: str
    site: Name
    preferred: tuple[Name, ...] = ()
    excluded: tuple[Name, ...] = ()
    sla_class: Name | None = None
    loss_percent: float = Field(ge=0, le=100)
    latency_ms: float = Field(ge=0, le=60000)
    jitter_ms: float = Field(ge=0, le=60000)

    @field_validator("destination")
    @classmethod
    def valid_network(cls, value: str) -> str:
        return str(ip_network(value))


class FabricConfig(Settings):
    id: Name
    host: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
    port: int = Field(default=443, ge=1, le=65535)
    username_env: EnvName = "VMANAGE_USERNAME"
    password_env: EnvName = "VMANAGE_PASSWORD"
    ca_bundle: str | None = None
    sites: dict[Name, Site] = Field(default_factory=dict)
    allowed_sites: tuple[Name, ...] | None = None
    allowed_regions: tuple[Name, ...] | None = None
    intents: tuple[Intent, ...] = ()
    connectors: tuple[Literal["thousandeyes", "splunk", "servicenow", "cmdb"], ...] = ()
    concurrency: int = Field(default=6, ge=1, le=32)
    requests_per_second: int = Field(default=8, ge=1, le=100)
    max_pages: int = Field(default=100, ge=1, le=500)
    max_edges: int = Field(default=5000, ge=1, le=20000)
    refresh_seconds: int = Field(default=30, ge=0, le=300)
    interval_seconds: int = Field(default=900, ge=60, le=86400)
    detail_ttl_seconds: int = Field(default=0, ge=0, le=86400)
    capture_hashes: bool = False
    bulk_sessions: bool = False
    config_groups: tuple[Name, ...] = ()
    templates: tuple[Name, ...] = ()

    @property
    def restricted(self) -> bool:
        return self.allowed_sites is not None or self.allowed_regions is not None

    def capture_budget(self, count: int) -> dict:
        """Lower bound without HTTP latency, retries, extra pages or checkpoint reuse."""
        base = 3 if self.restricted else 5 + len(self.templates) + len(self.config_groups) * 2
        edges = min(count, self.max_edges)
        requests = base + edges * (1 + int(self.capture_hashes))
        requests += 2 if self.bulk_sessions and edges else edges * 2
        seconds = (requests - 1) / self.requests_per_second
        return {
            "cold_reads_lower_bound": requests,
            "minimum_seconds": round(seconds, 2),
            "exceeds_interval": seconds >= self.interval_seconds,
            "exceeds_edge_cap": count > self.max_edges,
        }

    def permits(self, site: str) -> bool:
        if self.allowed_sites is not None and site not in self.allowed_sites:
            return False
        if self.allowed_regions is not None:
            return site in self.sites and self.sites[site].region in self.allowed_regions
        return True

    @model_validator(mode="after")
    def validate_scope(self) -> FabricConfig:
        if self.restricted and (
            self.connectors
            or self.capture_hashes
            or self.bulk_sessions
            or self.templates
            or self.config_groups
        ):
            raise ValueError(
                "Global connectors and configuration reads require a full-fabric profile"
            )
        return self


class Deployment(Settings):
    tenant: Name
    operator: Name
    fabrics: tuple[FabricConfig, ...] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def unique_managers(self) -> Deployment:
        if len({f.id for f in self.fabrics}) != len(self.fabrics):
            raise ValueError("Duplicate fabric")
        if len({(f.host.lower(), f.port) for f in self.fabrics}) != len(self.fabrics):
            raise ValueError("Duplicate Manager")
        if sum(bool(f.connectors) for f in self.fabrics) > 1:
            raise ValueError("External evidence feeds may be bound to only one fabric per process")
        return self


class Client(Protocol):
    async def get(self, endpoint: str, params: dict | None = None) -> dict: ...
    async def get_raw(self, endpoint: str, params: dict | None = None) -> str: ...
    async def close(self) -> None: ...


def _client(config: FabricConfig) -> Client:
    user, password = os.getenv(config.username_env), os.getenv(config.password_env)
    if not user or not password:
        raise EvidenceError("Manager credentials are unavailable for this fabric.")
    return VManageClient(
        host=config.host,
        port=config.port,
        username=user,
        password=password,
        verify_ssl=True,
        ca_bundle=config.ca_bundle or "",
    )


def _next_page(endpoint: str, params: dict, page: dict) -> tuple[str, dict] | None:
    """Never follow a URL supplied in a response or guess offsets on real-time APIs."""
    scroll = page.get("scrollId")
    if endpoint in PAGE_ENDPOINTS and isinstance(scroll, str) and 0 < len(scroll) <= 8192:
        return endpoint + "/page", {"scrollId": scroll, "count": 1000}
    if endpoint.startswith("/dataservice/data/device/state/"):
        end = page.get("endId", page.get("endID"))
        if isinstance(end, (str, int)) and 0 < len(str(end)) <= 128:
            return endpoint, {**params, "startId": end}
    return None


class Reader:
    """One request budget per Manager, including concurrent tool calls."""

    def __init__(self, client: Client, config: FabricConfig, operator: str):
        self.client = client
        self.config = config
        self.operator = operator
        self._slots = asyncio.Semaphore(config.concurrency)
        self._pace = asyncio.Lock()
        self._next = 0.0
        self.calls = 0

    async def _throttle(self) -> None:
        async with self._pace:
            now = time.monotonic()
            if self._next > now:
                await asyncio.sleep(self._next - now)
            self._next = time.monotonic() + 1 / self.config.requests_per_second

    async def _read(self, endpoint: str, params: dict, *, raw: bool = False) -> Any:
        async with self._slots:
            budget = read_budget.get()
            if budget is not None:
                budget.charge()
            await self._throttle()
            self.calls += 1
            token = audit_scope.set((self.config.id, self.operator))
            try:
                method = self.client.get_raw if raw else self.client.get
                return await method(endpoint, params=params or None)
            finally:
                audit_scope.reset(token)

    async def get_raw(self, endpoint: str, params: dict | None = None) -> str:
        return await self._read(endpoint, params or {}, raw=True)

    async def get(self, endpoint: str, params: dict | None = None) -> dict:
        params = params or {}
        first = await self._read(endpoint, params)
        if not isinstance(first, dict):
            raise EvidenceError("Invalid Manager response.")
        page = first.get("pageInfo")
        if not isinstance(page, dict) or not more_pages(page):
            return first
        rows = rows_from(first)
        complete = bool(rows) and len(rows) == len(first["data"])
        seen: set[str] = set()
        for _ in range(self.config.max_pages - 1):
            cursor = _next_page(endpoint, params, page)
            if not cursor or not complete or len(rows) >= 100000:
                break
            key = canonical_sha256(cursor)
            if key in seen:
                break
            seen.add(key)
            try:
                payload = await self._read(*cursor)
            except Exception:
                break
            extra = rows_from(payload)
            if not extra or len(extra) != len(payload["data"]) or len(rows) + len(extra) > 100000:
                break
            rows.extend(extra)
            page = payload.get("pageInfo")
            if not isinstance(page, dict) or not any(k in page for k in PAGE_FLAGS):
                break
            if not more_pages(page):
                totals = {
                    k: v
                    for k, v in first["pageInfo"].items()
                    if k in {"total", "totalRecords", "totalCount"}
                }
                if not complete_rows({"data": rows, "pageInfo": totals}) or not complete_rows(
                    {"data": rows, "pageInfo": page}
                ):
                    break
                return {**first, "data": rows, "pageInfo": {"hasMoreData": False}}
        return {**first, "data": rows, "pageInfo": {"hasMoreData": True}}


@dataclass(frozen=True)
class Inventory:
    rows: dict[str, dict]
    complete: bool
    observed: float
    changes: dict[str, int]

    def edges(self, site: str | None = None) -> dict[str, dict]:
        return {
            ip: row
            for ip, row in self.rows.items()
            if row["device-type"] == "vedge" and (site is None or row["site-id"] == site)
        }

    def require(self, ip: str, site: str | None = None) -> dict:
        device = self.rows.get(ip)
        if (
            not self.complete
            or not device
            or device["device-type"] != "vedge"
            or (site is not None and device["site-id"] != site)
        ):
            raise EvidenceError("Edge unavailable in the authorised inventory.")
        return device


def inventory(payload: dict, config: FabricConfig, previous: Inventory | None) -> Inventory:
    complete = complete_rows(payload)
    rows: dict[str, dict] = {}
    seen = set()
    identities = set()
    for row in rows_from(payload):
        site = str(row.get("site-id") if row.get("site-id") is not None else "").strip()
        ip = str(row.get("system-ip") or row.get("deviceId") or "")
        try:
            ip = str(ip_address(ip))
        except ValueError:
            complete = False
            continue
        role = str(row.get("device-type", "")).lower()
        if not site or ip in seen or role not in {"vedge", "vmanage", "vbond", "vsmart"}:
            complete = False
            rows.pop(ip, None)
            continue
        seen.add(ip)
        identity = str(row.get("uuid") or row.get("device-uuid") or "").strip()
        if identity and identity != "--":
            if identity in identities:
                complete = False
            identities.add(identity)
        if config.permits(site):
            rows[ip] = {**row, "site-id": site, "system-ip": ip, "device-type": role}
    old = previous.rows if previous else {}
    changes = {
        "added": len(rows.keys() - old.keys()),
        "removed": len(old.keys() - rows.keys()),
        "changed": sum(row != old[ip] for ip, row in rows.items() if ip in old),
    }
    return Inventory(rows, complete and bool(rows), time.time(), changes)


class Fabric:
    def __init__(
        self,
        config: FabricConfig,
        operator: str,
        tenant: str,
        base: Path,
        factory: Callable[[FabricConfig], Client] = _client,
    ):
        self.config = config
        self.operator = operator
        self.key = canonical_sha256(
            [
                tenant,
                operator,
                config.id,
                config.host.lower(),
                config.port,
                config.allowed_sites,
                config.allowed_regions,
                sorted(s for s in config.sites if config.permits(s)) if config.restricted else None,
            ]
        )
        self.directory = base / self.key
        self._factory = factory
        self._reader: Reader | None = None
        self._inventory: Inventory | None = None
        self._refresh = asyncio.Lock()

    @property
    def reader(self) -> Reader:
        if self._reader is None:
            self._reader = Reader(self._factory(self.config), self.config, self.operator)
        return self._reader

    async def devices(self, *, refresh: bool = False) -> Inventory:
        async with self._refresh:
            cached = self._inventory
            if (
                not refresh
                and cached
                and cached.complete
                and (0 <= time.time() - cached.observed < self.config.refresh_seconds)
            ):
                return cached
            fresh = inventory(await self.reader.get(INVENTORY), self.config, cached)
            self._inventory = fresh
            return fresh

    def check_site(self, site: str | None) -> None:
        if site is not None and not self.config.permits(site):
            raise EvidenceError("Site outside this operator's scope.")

    async def close(self) -> None:
        if self._reader:
            await self._reader.client.close()


class Fleet:
    def __init__(
        self,
        deployment: Deployment,
        base: Path,
        factory: Callable[[FabricConfig], Client] = _client,
    ):
        self.tenant = deployment.tenant
        self.fabrics = {
            f.id: Fabric(f, deployment.operator, deployment.tenant, base, factory)
            for f in deployment.fabrics
        }

    def select(self, name: str) -> Fabric:
        if name not in self.fabrics:
            raise EvidenceError("Unknown or unauthorised fabric. Use vmanage_list_fabrics.")
        return self.fabrics[name]

    async def close(self) -> None:
        await asyncio.gather(*(fabric.close() for fabric in self.fabrics.values()))

    @classmethod
    def from_environment(cls) -> Fleet:
        base = Path(os.getenv("DEMARC_STATE_DIR", "~/.vmanage-mcp/recorder")).expanduser()
        path = os.getenv("DEMARC_FABRICS_FILE")
        try:
            if path is not None:
                deployment = Deployment.model_validate_json(Path(path).expanduser().read_bytes())
                return cls(deployment, base)
            config = FabricConfig(
                id="default",
                host=os.getenv("VMANAGE_HOST", "sandbox-sdwan-2.cisco.com"),
                port=int(os.getenv("VMANAGE_PORT", "443")),
            )
            deployment = Deployment(tenant="local", operator="local-owner", fabrics=(config,))
            return cls(deployment, base, lambda _: VManageClient())
        except (OSError, ValueError):
            raise ConfigurationError(
                "Invalid WANCairn fabric configuration. Check the deployment file and environment."
            ) from None
