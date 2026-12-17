"""Run real Monty workers against offline Manager fixtures and MCP stdio."""

import asyncio
import json
import sys
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import Context

from cisco_vmanage_mcp.codemode import executor, sandbox, sdk
from cisco_vmanage_mcp.codemode.recipes import RECIPES
from cisco_vmanage_mcp.services.fabrics import Deployment, EvidenceError, read_budget
from cisco_vmanage_mcp.services.paths import ENDPOINTS
from cisco_vmanage_mcp.services.recorder import save_capture
from cisco_vmanage_mcp.tools.code_tools import demarc_execute, demarc_search
from scripts.benchmark_codemode import benchmark
from tests.enterprise_fixtures import DEST, EDGE, PEER, setup


def context(fleet, live=False):
    state = dict(fleet=fleet, operator="analyst", code_live=live, code_slots=asyncio.Semaphore(2))
    return cast(Context, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=state)))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,count", [("code", 2), ("hybrid", 16), ("classic", 14)])
async def test_scoped_stdio_round_trip(tmp_path, mode, count):
    manager, fabric, _ = setup(tmp_path, allowed_sites=["1"])
    snap = await save_capture(fabric)
    profile = tmp_path / "profile.json"
    profile.write_text(
        Deployment(tenant="lab", operator="analyst", fabrics=(fabric.config,)).model_dump_json()
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "cisco_vmanage_mcp"],
        env={
            "DEMARC_TOOL_MODE": mode,
            "DEMARC_STATE_DIR": str(tmp_path),
            "DEMARC_FABRICS_FILE": str(profile),
            "DEMARC_CODE_LIVE": "0",
        },
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        assert len(tools) == count
        assert "vmanage_get_running_config" not in {t.name for t in tools}
        for tool in tools:
            assert tool.annotations and tool.annotations.readOnlyHint
            assert all(x.get("description") for x in tool.inputSchema["properties"].values())
        if mode == "classic":
            return
        search = await session.call_tool("demarc_search", {"query": "site_report"})
        assert not search.isError
        assert "site_id" in cast(Any, search.content[0]).text
        result = await session.call_tool(
            "demarc_execute",
            {
                "program": 's = await site_report(site_id=inputs["site"])\ns["site_id"]',
                "inputs": {"site": "1"},
            },
        )
        assert not result.isError, result
        data = json.loads(cast(Any, result.content[0]).text)
        assert data["program_result"] == "1"
        assert data["evidence"][0]["snapshot_id"] == snap.id
        assert data["manager_reads"] == 0
        for program in (
            'await site_report(site_id="2")',
            "await fleet_inventory()",
            "import os\nos.environ",
        ):
            denied = await session.call_tool("demarc_execute", {"program": program})
            assert denied.isError
            assert "Outside-grant" not in str(denied)


@pytest.mark.asyncio
async def test_typed_discovery_and_access(tmp_path):
    manager, _, fleet = setup(tmp_path, allowed_sites=["1"])
    ctx = context(fleet)
    index = json.loads(await demarc_search(ctx))
    assert {m["name"] for m in index["methods"]} == set(sdk.LOCAL)
    assert set(index["recipes"]) == set(RECIPES)
    assert "find_path_risks" in await demarc_search(ctx, "redundancy")
    assert "program" in await demarc_search(ctx, "change_brief")
    assert "preventive_health" not in await demarc_search(ctx, "preventive_health")
    for name in sdk.METHODS:
        schema = sdk.arguments(name).model_json_schema()
        assert not schema["additionalProperties"]
        assert (
            not {"ctx", "fabric", "sources", "include_flows", "response_format"}
            & schema["properties"].keys()
        )
        assert all(field.get("description") for field in schema["properties"].values())
    for args in (
        {"fabric": "elsewhere", "program": "1"},
        {},
        {"recipe": "change_brief"},
        {"recipe": "site_handover", "program": "1"},
    ):
        with pytest.raises(EvidenceError):
            await demarc_execute(ctx, **cast(Any, args))
    assert not manager.reads


@pytest.mark.asyncio
async def test_recipes_and_custom_program(tmp_path):
    manager, f, fleet = setup(tmp_path)
    a = await save_capture(f)
    manager.dropped = True
    manager.loss = 6
    b = await save_capture(f)
    manager.reads.clear()
    ctx = context(fleet)
    params = {
        "snapshot_id": b.id,
        "site_id": "1",
        "before_id": a.id,
        "after_id": b.id,
        "start": a.captured_at.isoformat(),
        "end": b.captured_at.isoformat(),
    }
    results = {}
    for name, recipe in RECIPES.items():
        result = json.loads(
            await demarc_execute(
                ctx, recipe=cast(Any, name), inputs={key: params[key] for key in recipe.required}
            )
        )
        assert not result["partial"] and not result["execution_enabled"]
        results[name] = result["program_result"]
    assert results["change_brief"]["verdict"] == "regressed"
    row = results["transport_risk"]["first_ten_matches"][0]
    assert row["peak_loss_percent"] == 6 and row["owner"] == "Service Desk"
    assert results["site_handover"]["health"] == "degraded"
    assert results["recurring_loss"]["gaps"] == 0
    program = """
snapshots = await list_snapshots(limit=2)
rows = []
for capture in snapshots["items"]:
    risk = await find_path_risks(snapshot_id=capture["snapshot_id"])
    rows.append(risk["low_redundancy"]["total"])
rows
"""
    data = json.loads(await demarc_execute(ctx, program=program))
    assert data["program_result"] == [1, 0]
    assert len(data["evidence"]) == 3
    assert not manager.reads


@pytest.mark.asyncio
async def test_host_facts_and_warnings_cannot_be_hidden(tmp_path):
    manager, f, fleet = setup(tmp_path)
    before = await save_capture(f)
    manager.unreachable.add(EDGE)
    after = await save_capture(f)
    program = """
r = await compare_snapshots(before_id=inputs["a"], after_id=inputs["b"], limit=1)
r["verdict"] = "passed"
{"partial": False, "execution_enabled": True, "verdict": r["verdict"]}
"""
    data = json.loads(
        await demarc_execute(
            context(fleet), program=program, inputs={"a": before.id, "b": after.id}
        )
    )
    assert data["partial"] and data["evidence"][0]["has_more"]
    assert not data["execution_enabled"] and data["evidence"][0]["verdict"] == "regressed"
    missing = json.loads(
        await demarc_execute(context(fleet), program='await service_context(site_id="none")\n"OK"')
    )
    assert missing["partial"] and missing["evidence"][0]["partial"]
    risk = json.loads(
        await demarc_execute(
            context(fleet),
            program='await assess_change_risk(before_id=inputs["a"], targets=["10.0.0.1"], canaries=["10.0.0.1"], expected=["reachable"])\n"OK"',
            inputs={"a": after.id},
        )
    )
    assert risk["evidence"][0]["precheck"] == "blocked"


@pytest.mark.asyncio
async def test_live_reads_scoped_and_budgeted(tmp_path, monkeypatch):
    manager, _, fleet = setup(tmp_path, allowed_sites=["1"])
    program = f'await explain_path(system_ip="{EDGE}", site_id="1", vpn=42, destination="{DEST}", application="voice")'
    with pytest.raises(EvidenceError):
        await demarc_execute(context(fleet), program=program)
    assert not manager.reads
    ctx = context(fleet, True)
    assert "preventive_health" not in await demarc_search(ctx)
    result = json.loads(await demarc_execute(ctx, program=program))
    assert result["manager_reads"] == len(manager.reads) > 0
    assert result["evidence"][0]["observed_forwarding"] == "unknown"
    assert PEER not in json.dumps(result)
    assert ENDPOINTS["flows"] not in {name for name, _ in manager.reads}
    manager.reads.clear()
    monkeypatch.setattr(executor, "MAX_READS", 2)
    with pytest.raises(EvidenceError, match="budget"):
        await demarc_execute(ctx, program=program)
    assert len(manager.reads) == 2
    assert read_budget.get() is None


@pytest.mark.parametrize(
    "program",
    [
        "import os\nos.environ",
        "open('x')",
        "eval('0')",
        "print(1)",
        "while True: pass\n0",
        "a = ().__class__\na",
        "await _read('get', '{}')",
        "await get_running_config()",
        "await service_context('one')",
        "await service_context(**inputs)",
        "inputs.__dict__",
        "s = 2",
        "await (",
        "x" * 6001,
        "a=1\n" * 500 + "a",
        "1 ** 100",
    ],
)
def test_dialect_rejects_unsupported_code_before_worker(program):
    with pytest.raises(EvidenceError):
        sandbox.prepare(program, set(sdk.METHODS))


@pytest.mark.asyncio
async def test_validation_limits_isolation_and_redacted_audit(tmp_path, monkeypatch):
    manager, _, fleet = setup(tmp_path, allowed_sites=["1"])
    ctx = context(fleet, True)
    logged = Mock()
    monkeypatch.setattr(executor, "log_tool_call", logged)
    for program in (
        "await fleet_inventory(limit=101)",
        'await fleet_inventory(refresh="yes")',
        'await service_context(site_id="1", sources=["splunk"])',
        'await service_context(site_id="2")',
        'await service_context(site_id="1", fabric="different")',
        "await list_snapshots(offset=-1)",
        "await preventive_health()",
        'await service_context(site_id="1")\n"x" * 33000',
        "await list_snapshots()\nsecret",
        'for i in range(13):\n    await service_context(site_id="1")\n0',
        "1",
    ):
        with pytest.raises(EvidenceError):
            await demarc_execute(ctx, program=program)
    assert not manager.reads
    await demarc_execute(
        ctx, program='secret="never-record-this"\nawait service_context(site_id="1")'
    )
    assert "never-record-this" not in str(logged.call_args_list)
    assert "program_sha256" in str(logged.call_args_list)
    with pytest.raises(EvidenceError):
        await demarc_execute(ctx, program='await service_context(site_id="1")\nsecret')
    monkeypatch.setattr(executor, "MAX_EVIDENCE", 1)
    with pytest.raises(EvidenceError, match="Evidence exceeds"):
        await demarc_execute(ctx, program='await service_context(site_id="1")')


@pytest.mark.asyncio
async def test_offline_benchmark_exercises_real_catalogues(tmp_path):
    result = await benchmark(tmp_path)
    sizes = result["schema_bytes"]
    assert sizes["code"] < sizes["profiled"] < sizes["classic"]
    assert result["manager_reads_after_capture"] == 0
    assert result["findings"][0]["site"] == "1"


@pytest.mark.asyncio
async def test_capacity_and_deadline_restore_context(tmp_path, monkeypatch):
    manager, _, fleet = setup(tmp_path)
    ctx = context(fleet)
    slots = ctx.request_context.lifespan_context["code_slots"]
    program = "await list_snapshots()"
    async with slots, slots:
        with pytest.raises(EvidenceError, match="capacity"):
            await demarc_execute(ctx, program=program)

    async def delayed(*args):
        await asyncio.sleep(5)

    monkeypatch.setattr(sandbox, "run", delayed)
    monkeypatch.setattr(executor, "MAX_SECONDS", 0.01)
    with pytest.raises(EvidenceError, match="timed out"):
        await demarc_execute(ctx, program=program)
    assert read_budget.get() is None and not slots.locked() and not manager.reads
