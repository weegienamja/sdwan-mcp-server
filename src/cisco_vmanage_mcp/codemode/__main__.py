"""Run a network-free worker and SDK check from an installed distribution."""

import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from mcp.server.fastmcp import Context

from cisco_vmanage_mcp import __version__
from cisco_vmanage_mcp.services.fabrics import Deployment, FabricConfig, Fleet, Site
from cisco_vmanage_mcp.tools.code_tools import demarc_execute


async def check() -> None:
    site = Site(region="lab", owner="Demo NOC")
    config = FabricConfig(id="demo", host="offline.invalid", sites={"1": site})
    deployment = Deployment(tenant="demo", operator="selftest", fabrics=(config,))
    with tempfile.TemporaryDirectory() as base:
        fleet = Fleet(deployment, Path(base))
        state = dict(fleet=fleet, code_slots=asyncio.Semaphore(1), code_live=False)
        ctx = cast(
            Context, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=state))
        )
        try:
            data = json.loads(
                await demarc_execute(
                    ctx,
                    fabric="demo",
                    program='site = await service_context(site_id="1")\nsite["local_cmdb"]["owner"]',
                )
            )
            if data["partial"] or data["manager_reads"] or data["program_result"] != site.owner:
                raise RuntimeError("Code Mode check failed.")
            print(
                f"WANCairn {__version__} Code Mode OK. Synthetic owner: {site.owner}. Manager reads: 0."
            )
        finally:
            await fleet.close()


if __name__ == "__main__":
    asyncio.run(check())
