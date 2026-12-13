"""Offline synthetic load test. No network, credentials, or deployment configuration."""

import argparse
import asyncio
import gc
import json
import math
import statistics
import tempfile
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path

from cisco_vmanage_mcp.services.fabrics import INVENTORY, Fabric, FabricConfig, Reader
from cisco_vmanage_mcp.services.history import History
from cisco_vmanage_mcp.services.recorder import (
    APP_ROUTE_ENDPOINT,
    BFD,
    BULK_BFD,
    BULK_CONTROL,
    CONTROL,
    LOGS,
    POLICY,
    save_capture,
)


def edge_ip(i: int) -> str:
    return f"10.{i // 62500}.{i // 250 % 250}.{i % 250 + 1}"


class SyntheticManager:
    """Only GETs returning deterministic fictional rows are possible."""

    def __init__(self, size: int):
        self.size = size
        self.running = self.peak = self.calls = 0

    async def get(self, endpoint: str, params: dict | None = None) -> dict:
        self.calls += 1
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await asyncio.sleep(0)
            if endpoint == INVENTORY:
                return {
                    "data": [
                        {
                            "system-ip": edge_ip(i),
                            "site-id": str(i + 1),
                            "uuid": f"uuid-{i + 1}",
                            "host-name": f"edge-{i + 1}",
                            "device-type": "vedge",
                            "version": "17.12.1",
                            "state": "green",
                            "reachability": "reachable",
                            "bfdSessions": 2,
                            "controlConnections": 1,
                        }
                        for i in range(self.size)
                    ]
                }
            if endpoint in LOGS.values() or endpoint == POLICY:
                return {"data": []}
            if params and endpoint in {BULK_BFD, BULK_CONTROL}:
                width = 2 if endpoint == BULK_BFD else 1
                start = int(params.get("startId", "0"))
                end = min(start + params["count"], self.size * width)
                return {
                    "pageInfo": {"endId": str(end), "moreEntries": end < self.size * width},
                    "data": [
                        {
                            "vdevice-name": edge_ip(i // width),
                            "system-ip": "192.0.2.20",
                            "state": "up",
                            "recordId": str(i),
                            "local-color": ("mpls", "biz-internet")[i % width],
                        }
                        for i in range(start, end)
                    ],
                }
            if not params or not params.get("deviceId"):
                raise AssertionError("Missing device scope")
            if endpoint == CONTROL:
                return {"data": [{"state": "up"}]}
            if endpoint in {APP_ROUTE_ENDPOINT, BFD}:
                return {
                    "data": [
                        {
                            "state": "up",
                            "local-color": color,
                            "remote-color": color,
                            "remote-system-ip": "192.0.2.20",
                            "loss": 0,
                            "latency": 20,
                            "jitter": 1,
                        }
                        for color in ("mpls", "biz-internet")
                    ]
                }
            raise AssertionError("Unexpected endpoint")
        finally:
            self.running -= 1

    async def get_raw(self, endpoint: str, params: dict | None = None) -> str:
        raise AssertionError("No configuration reads in synthetic benchmark")

    async def close(self) -> None:
        pass


class OfflineReader(Reader):
    async def _throttle(self) -> None:
        # Benchmark CPU, persistence and scheduler capacity without real-world pacing.
        pass


async def benchmark(size: int, repeats: int, bulk: bool = False) -> dict:
    manager = SyntheticManager(size)
    cfg = FabricConfig(id="synthetic", host="synthetic.invalid", max_edges=size, bulk_sessions=bulk)
    expected = 5 + (
        size + math.ceil(size / 1000) + math.ceil(2 * size / 1000) if bulk else 3 * size
    )
    timings = []
    ages = []
    with tempfile.TemporaryDirectory(prefix="demarc-offline-") as temp:
        fabric = Fabric(cfg, "load-test", "synthetic", Path(temp), lambda _: manager)
        fabric._reader = OfflineReader(manager, cfg, "load-test")
        try:
            for i in range(repeats + 1):
                gc.collect()
                if i == repeats:
                    tracemalloc.start()
                initial = manager.calls
                start = time.perf_counter()
                snapshot = await save_capture(fabric)
                elapsed = time.perf_counter() - start
                oldest = (
                    datetime.now(UTC) - min(snapshot.source_freshness.values())
                ).total_seconds()
                assert snapshot.coverage["collected"] == size and not snapshot.partial
                assert manager.peak <= cfg.concurrency and manager.running == 0
                assert manager.calls - initial == expected
                assert len(History(fabric).get(snapshot.id).sessions) == size
                if i < repeats:
                    timings.append(elapsed)
                    ages.append(oldest)
                else:
                    _, peak = tracemalloc.get_traced_memory()
                    tracemalloc.stop()
                del snapshot
        finally:
            await fabric.close()
    return {
        "edges": size,
        "repeats": repeats,
        "bulk": bulk,
        "reads": expected,
        "peak_concurrent": manager.peak,
        "p50_s": round(statistics.median(timings), 3),
        "p95_s": round(sorted(timings)[math.ceil(0.95 * repeats) - 1], 3),
        "oldest_s": round(max(ages), 3),
        "peak_python_mib": round(peak / 2**20, 1),
        "seconds": [round(t, 3) for t in timings],
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--bulk", action="store_true")
    parser.add_argument("--sizes", type=int, nargs="+", default=[100, 1000, 5000])
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("At least one repeat required")
    for size in args.sizes:
        print(json.dumps(await benchmark(size, args.repeats, args.bulk)), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
