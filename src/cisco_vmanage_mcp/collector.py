"""Independent snapshot scheduler. Never started by an MCP tool."""

import asyncio
import json
import time

import click

from cisco_vmanage_mcp.client import ConfigurationError
from cisco_vmanage_mcp.services.fabrics import EvidenceError, Fabric, Fleet
from cisco_vmanage_mcp.services.history import summary
from cisco_vmanage_mcp.services.recorder import save_capture


async def collect(fabric: Fabric, watch: bool) -> bool:
    """Run at most one job per fabric. Skip missed ticks instead of queuing work."""
    while True:
        start = time.monotonic()
        try:
            result = summary(await save_capture(fabric))
            # Do not write device identities to scheduler stdout.
            result.pop("missing_sources")
            result["budget"] = fabric.config.capture_budget(result["coverage"]["eligible"])
            success = not result["partial"]
        except Exception as exc:
            result = {"error": type(exc).__name__, "partial": True}
            success = False
        elapsed = time.monotonic() - start
        interval = fabric.config.interval_seconds
        delay = interval - elapsed % interval
        click.echo(
            json.dumps(
                {
                    "fabric": fabric.config.id,
                    "elapsed_seconds": round(elapsed, 3),
                    "missed_ticks": int(elapsed // interval),
                    **result,
                }
            )
        )
        if not watch:
            return success
        await asyncio.sleep(delay)


async def run(fleet: Fleet, names: tuple[str, ...], watch: bool) -> bool:
    try:
        selected = [fleet.select(n) for n in dict.fromkeys(names or fleet.fabrics)]
        return all(await asyncio.gather(*(collect(f, watch) for f in selected)))
    finally:
        await fleet.close()


@click.command()
@click.option(
    "--fabric",
    "names",
    multiple=True,
    help="Authorised alias. Repeat to select multiple. Defaults to all.",
)
@click.option(
    "--watch", is_flag=True, help="Repeat at each fabric's configured interval until stopped."
)
def main(names: tuple[str, ...], watch: bool) -> None:
    """Read Manager evidence and store encrypted local snapshots. Default is one pass."""
    try:
        success = asyncio.run(run(Fleet.from_environment(), names, watch))
    except (ConfigurationError, EvidenceError) as exc:
        raise click.ClickException(str(exc)) from None
    if not success:
        raise click.ClickException(
            "One or more captures failed or are incomplete. Review the coverage report."
        )


if __name__ == "__main__":
    main()
