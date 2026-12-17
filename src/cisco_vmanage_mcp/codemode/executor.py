"""Host-owned evidence, audit trail and resource limits for one investigation."""

import asyncio
import hashlib
import json
import time
from typing import Any

from mcp.server.fastmcp import Context
from pydantic import ValidationError

from cisco_vmanage_mcp.codemode import sandbox, sdk
from cisco_vmanage_mcp.services.audit import log_tool_call
from cisco_vmanage_mcp.services.fabrics import EvidenceError, Fabric, ReadBudget, read_budget
from cisco_vmanage_mcp.tools.enterprise_tools import OPERATIONS

MAX_CALLS = 12
MAX_READS = 32
MAX_EVIDENCE = 2 * 1024 * 1024
MAX_SECONDS = 30


def more_pages(value: dict) -> bool:
    return bool(value.get("has_more")) or any(
        isinstance(v, dict) and v.get("has_more") for v in value.values()
    )


class Investigation:
    def __init__(self, ctx: Context, fabric: Fabric, live: bool):
        self.ctx = ctx
        self.fabric = fabric
        self.names = sdk.available(live, fabric.config.restricted)
        self.budget = ReadBudget(MAX_READS if live else 0)
        self.trace: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.size = 0
        self.failure: str | None = None

    async def dispatch(self, name: str, raw: str) -> dict:
        """Fail closed even if an underlying workflow converts a read error to partial data."""
        try:
            if name not in self.names or len(raw.encode()) > 8192:
                raise EvidenceError("Operation disabled or arguments too large.")
            if len(self.calls) >= MAX_CALLS:
                raise EvidenceError("Investigation exceeds 12 operations.")
            self.calls.append(name)
            args = sdk.arguments(name).model_validate_json(raw).model_dump()
            self.fabric.check_site(args.get("site_id"))
            data = await OPERATIONS[name](ctx=self.ctx, fabric=self.fabric.config.id, **args)
            if self.budget.exhausted:
                raise EvidenceError("Manager read budget exhausted.")
            payload = json.dumps(data, default=str, allow_nan=False, separators=(",", ":"))
            self.size += len(payload.encode())
            if self.size > MAX_EVIDENCE:
                raise EvidenceError("Evidence exceeds 2 MiB. Narrow the query.")
            result = json.loads(payload)
            # These fields bypass the program. Never infer approval from its result.
            stamp = {
                k: result[k]
                for k in (
                    "snapshot_id",
                    "captured_at",
                    "before_id",
                    "after_id",
                    "baseline",
                    "after",
                    "site_id",
                    "verdict",
                    "precheck",
                    "verification",
                    "rollback_review",
                    "gap_count",
                    "missing_edges",
                    "age_seconds",
                    "observed_forwarding",
                )
                if k in result
            }
            for key in ("site_id", "snapshot_id", "system_ip"):
                if args.get(key):
                    stamp[key] = args[key]
            self.trace.append(
                {
                    "method": name,
                    **stamp,
                    "partial": bool(result.get("partial", True)),
                    "has_more": more_pages(result),
                }
            )
            return result
        except ValidationError:
            self.failure = f"Invalid arguments for {name}. Check demarc_search."
        except EvidenceError as exc:
            self.failure = str(exc)
        except Exception:
            self.failure = "Evidence unavailable. Check permissions and source health."
        raise EvidenceError(self.failure)

    async def execute(self, program: str, inputs: dict[str, str]) -> dict:
        started = time.monotonic()
        token = read_budget.set(self.budget)
        success = False
        try:
            source = sandbox.prepare(program, self.names)
            async with asyncio.timeout(MAX_SECONDS):
                result = await sandbox.run(source, inputs, self.dispatch)
            if self.failure or not self.trace:
                raise EvidenceError(self.failure or "The program must read evidence.")
            # Reject non-finite values and deeply nested data before MCP serialization.
            json.dumps(result, allow_nan=False)
            success = True
            return {
                "fabric": self.fabric.config.id,
                "partial": any(row["partial"] or row["has_more"] for row in self.trace),
                "execution_enabled": False,
                "manager_reads": self.budget.used,
                "evidence": self.trace,
                "program_result": result,
            }
        except EvidenceError:
            raise
        except TimeoutError:
            raise EvidenceError("Investigation timed out.") from None
        except Exception:
            raise EvidenceError(
                self.failure or "Sandbox failed. Check fields, syntax and resource limits."
            ) from None
        finally:
            read_budget.reset(token)
            log_tool_call(
                "demarc_execute",
                {
                    "operator": self.fabric.operator,
                    "fabric": self.fabric.config.id,
                    "program_sha256": hashlib.sha256(program.encode()).hexdigest(),
                    "operations": self.calls,
                    "manager_reads": self.budget.used,
                },
                result_summary="completed" if success else None,
                error=None if success else "investigation_failed",
                duration_ms=(time.monotonic() - started) * 1000,
            )
