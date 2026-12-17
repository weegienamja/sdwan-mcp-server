"""Run from the checkout with python -m scripts.benchmark_codemode. No network."""

import asyncio
import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from mcp.server.fastmcp import Context, FastMCP

from cisco_vmanage_mcp.server import CODE_TOOLS, ENTERPRISE_TOOLS, LEGACY_TOOLS
from cisco_vmanage_mcp.services.fabrics import Deployment, FabricConfig, Fleet
from cisco_vmanage_mcp.services.recorder import APP_ROUTE_ENDPOINT, BFD, save_capture
from cisco_vmanage_mcp.tools import read_only_annotations
from cisco_vmanage_mcp.tools.code_tools import demarc_execute
from cisco_vmanage_mcp.tools.enterprise_tools import OPERATIONS
from scripts.benchmark_enterprise import OfflineReader, SyntheticManager, edge_ip

PROGRAM = """
old = await find_path_risks(snapshot_id=inputs["before"])
new = await find_path_risks(snapshot_id=inputs["after"])
previous = [s["site_id"] for s in old["low_redundancy"]["items"]]
rows = []
for site in new["low_redundancy"]["items"]:
    key = site["site_id"]
    if key not in previous:
        report = await site_report(site_id=key, snapshot_id=inputs["after"])
        rows.append({"site": key, "health": report["health"], "up": site["up_colors"]})
rows
""".strip()


class Lab(SyntheticManager):
    degraded = False

    async def get(self, endpoint: str, params: dict | None = None) -> dict:
        result = await super().get(endpoint, params)
        if self.degraded and params and params.get("deviceId") == edge_ip(0):
            if endpoint == BFD:
                result["data"][0]["state"] = "down"
            elif endpoint == APP_ROUTE_ENDPOINT:
                result["data"][0]["loss"] = 6
        return result


def size(data: object) -> int:
    return len(json.dumps(data, default=str, separators=(",", ":")).encode())


async def schemas(tools: tuple) -> int:
    server = FastMCP("benchmark")
    for fn, title in tools:
        server.add_tool(fn, annotations=read_only_annotations(title))
    return size(
        [
            t.model_dump(mode="json", by_alias=True, exclude_none=True)
            for t in await server.list_tools()
        ]
    )


async def benchmark(root: Path, edges: int = 100) -> dict:
    manager = Lab(edges)
    cfg = FabricConfig(id="lab", host="synthetic.invalid")
    deployment = Deployment(tenant="test", operator="test", fabrics=(cfg,))
    fleet = Fleet(deployment, root, lambda _: manager)
    fabric = fleet.select("lab")
    fabric._reader = OfflineReader(manager, cfg, "test")
    state = dict(fleet=fleet, code_slots=asyncio.Semaphore(2), code_live=False)
    ctx = cast(Context, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=state)))
    try:
        a = await save_capture(fabric)
        manager.degraded = True
        b = await save_capture(fabric)
        reads = manager.calls
        direct = [
            await OPERATIONS["find_path_risks"](ctx=ctx, fabric="lab", snapshot_id=ref)
            for ref in (a.id, b.id)
        ]
        direct.append(
            await OPERATIONS["site_report"](ctx=ctx, fabric="lab", snapshot_id=b.id, site_id="1")
        )
        request = {"fabric": "lab", "inputs": {"before": a.id, "after": b.id}, "program": PROGRAM}
        started = time.monotonic()
        response = json.loads(await demarc_execute(ctx, **request))
        elapsed = time.monotonic() - started
        if (
            response["partial"]
            or manager.calls != reads
            or direct[0]["low_redundancy"]["total"]
            or direct[1]["low_redundancy"]["total"] != 1
            or response["program_result"]
            != [{"site": "1", "health": "degraded", "up": ["biz-internet"]}]
        ):
            raise RuntimeError("Unexpected investigation result")
        return {
            "edges": edges,
            "schema_bytes": {
                "classic": await schemas(LEGACY_TOOLS + ENTERPRISE_TOOLS),
                "profiled": await schemas(ENTERPRISE_TOOLS),
                "code": await schemas(CODE_TOOLS),
            },
            "direct_result_bytes": sum(size({"fabric": "lab", **item}) for item in direct),
            "code_request_bytes": size(request),
            "code_result_bytes": size(response),
            "code_elapsed_ms": round(elapsed * 1000, 1),
            "manager_reads_after_capture": manager.calls - reads,
            "findings": response["program_result"],
        }
    finally:
        await fleet.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        print(json.dumps(asyncio.run(benchmark(Path(temp))), indent=2))
