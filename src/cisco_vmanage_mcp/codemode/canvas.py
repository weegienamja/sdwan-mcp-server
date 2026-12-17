"""One fixed program for the authorised browser store. No web code submission."""

import asyncio
import json

from cisco_vmanage_mcp.codemode import sandbox
from cisco_vmanage_mcp.codemode.executor import MAX_EVIDENCE, more_pages
from cisco_vmanage_mcp.codemode.recipes import CHANGE_BRIEF
from cisco_vmanage_mcp.services.fabrics import EvidenceError
from cisco_vmanage_mcp.services.history import comparison_page
from cisco_vmanage_mcp.services.snapshots import FabricSnapshot


async def change_brief(before: FabricSnapshot, after: FabricSnapshot) -> dict:
    if before.captured_at >= after.captured_at:
        raise EvidenceError("Choose an earlier baseline and a later capture.")
    page = await asyncio.to_thread(comparison_page, before, after, None, 100, 0)
    payload = json.dumps(page, default=str, allow_nan=False)
    if len(payload.encode()) > MAX_EVIDENCE:
        raise EvidenceError("Comparison too large for the brief. Use Compare.")
    inputs = {"before_id": before.id, "after_id": after.id}

    async def read(name: str, raw: str) -> dict:
        if name != "compare_snapshots" or json.loads(raw) != {**inputs, "limit": 100}:
            raise EvidenceError("Unexpected operation.")
        return json.loads(payload)

    source = sandbox.prepare(CHANGE_BRIEF.program, {"compare_snapshots"})
    brief = await sandbox.run(source, inputs, read)
    return {**inputs, "partial": page["partial"], "has_more": more_pages(page), "brief": brief}
