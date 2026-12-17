"""Explicit, network-free preview of the global dashboard with fictional branches."""

from pathlib import Path

from .fabrics import INVENTORY, Deployment, FabricConfig, Fleet, Site
from .recorder import APP_ROUTE_ENDPOINT, BFD, CONTROL

# Coordinates are approximate city centres. IDs and system IPs repeat across Managers.
LOCATIONS = {
    "west": [
        ("North America", "Vancouver", "Canada", 49.28, -123.12),
        ("North America", "San Francisco", "United States", 37.77, -122.42),
        ("North America", "Dallas", "United States", 32.77, -96.8),
        ("North America", "Chicago", "United States", 41.88, -87.63),
        ("North America", "Toronto", "Canada", 43.65, -79.38),
        ("North America", "New York", "United States", 40.71, -74.01),
        ("North America", "Mexico City", "Mexico", 19.43, -99.13),
        ("South America", "Bogotá", "Colombia", 4.71, -74.07),
        ("South America", "Lima", "Peru", -12.05, -77.04),
        ("South America", "São Paulo", "Brazil", -23.55, -46.63),
        ("South America", "Santiago", "Chile", -33.45, -70.67),
        ("South America", "Buenos Aires", "Argentina", -34.6, -58.38),
    ],
    "central": [
        ("Europe", "Glasgow", "United Kingdom", 55.86, -4.25),
        ("Europe", "London", "United Kingdom", 51.51, -0.13),
        ("Europe", "Madrid", "Spain", 40.42, -3.7),
        ("Europe", "Amsterdam", "Netherlands", 52.37, 4.9),
        ("Europe", "Frankfurt", "Germany", 50.11, 8.68),
        ("Europe", "Stockholm", "Sweden", 59.33, 18.07),
        ("Europe", "Warsaw", "Poland", 52.23, 21.01),
        ("Europe", "Milan", "Italy", 45.46, 9.19),
        ("Africa", "Casablanca", "Morocco", 33.57, -7.59),
        ("Africa", "Lagos", "Nigeria", 6.52, 3.38),
        ("Africa", "Nairobi", "Kenya", -1.29, 36.82),
        ("Africa", "Cape Town", "South Africa", -33.92, 18.42),
        ("Middle East", "Dubai", "United Arab Emirates", 25.2, 55.27),
        ("Middle East", "Riyadh", "Saudi Arabia", 24.71, 46.67),
    ],
    "east": [
        ("Asia Pacific", "Mumbai", "India", 19.08, 72.88),
        ("Asia Pacific", "Delhi", "India", 28.61, 77.21),
        ("Asia Pacific", "Singapore", "Singapore", 1.35, 103.82),
        ("Asia Pacific", "Jakarta", "Indonesia", -6.21, 106.85),
        ("Asia Pacific", "Bangkok", "Thailand", 13.76, 100.5),
        ("Asia Pacific", "Seoul", "South Korea", 37.57, 126.98),
        ("Asia Pacific", "Tokyo", "Japan", 35.68, 139.69),
        ("Asia Pacific", "Perth", "Australia", -31.95, 115.86),
        ("Asia Pacific", "Sydney", "Australia", -33.87, 151.21),
        ("Asia Pacific", "Auckland", "New Zealand", -36.85, 174.76),
    ],
}


class DemoClient:
    def __init__(self, config: FabricConfig):
        self.rows = {}
        for idx, (site, meta) in enumerate(config.sites.items(), 1):
            for edge in (1, 2):
                ip = f"10.1.{idx}.{edge}"
                down = meta.city in {"Lima", "Mumbai"} or (
                    edge == 2 and meta.city in {"Dallas", "Frankfurt", "Nairobi", "Sydney"}
                )
                self.rows[ip] = {
                    "site-id": site,
                    "system-ip": ip,
                    "device-type": "vedge",
                    "host-name": f"{meta.city}-wan-{edge}",
                    "version": "17.12.1",
                    "reachability": "unreachable" if down else "reachable",
                    "state": "red" if down else "green",
                }

    async def get(self, endpoint: str, params: dict | None = None) -> dict:
        if endpoint == INVENTORY:
            return {"data": list(self.rows.values())}
        ip = (params or {})["deviceId"]
        if self.rows[ip]["state"] == "red":
            raise RuntimeError("No session data")
        if endpoint == CONTROL:
            return {"data": [{"state": "up"}] * 2}
        if endpoint not in (BFD, APP_ROUTE_ENDPOINT):
            raise ValueError("Unsupported demo read")
        return {
            "data": [
                {
                    "state": "up",
                    "local-color": color,
                    "remote-color": color,
                    "remote-system-ip": "192.0.2.10",
                    "loss": 0,
                    "latency": delay,
                    "jitter": 2,
                }
                for color, delay in (("mpls", 18), ("biz-internet", 32))
            ]
        }

    async def get_raw(self, endpoint: str, params: dict | None = None) -> str:
        raise ValueError("Unsupported demo read")

    async def close(self) -> None:
        return None


def demo_fleet() -> Fleet:
    fabrics = []
    for key, locations in LOCATIONS.items():
        sites = {}
        for index, (region, city, country, lat, lon) in enumerate(locations, 101):
            sites[str(index)] = Site.model_validate(
                {
                    "region": region.replace(" ", "-"),
                    "owner": f"{key.title()} NOC",
                    "name": city,
                    "city": city,
                    "country": country,
                    "latitude": lat,
                    "longitude": lon,
                    "criticality": "high" if index % 3 == 0 else "normal",
                    "services": ["ERP", "Voice"],
                    "circuits": [
                        {
                            "reference": f"EX-{key}-{index}",
                            "provider": "Example Transit",
                            "color": "mpls",
                        }
                    ],
                }
            )
        fabrics.append(
            FabricConfig(
                id=f"vManage-{key}", host=f"{key}.invalid", sites=sites, requests_per_second=100
            )
        )
    return Fleet(
        Deployment(tenant="local", operator="demo", fabrics=tuple(fabrics)), Path("."), DemoClient
    )
