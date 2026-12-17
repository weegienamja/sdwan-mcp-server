"""Isolation, bounded collection, local-only retention and recorder failure tests."""

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from cisco_vmanage_mcp import collector
from cisco_vmanage_mcp.client import ConfigurationError
from cisco_vmanage_mcp.services.evidence import complete_rows
from cisco_vmanage_mcp.services.fabrics import (
    INVENTORY,
    Deployment,
    EvidenceError,
    Fabric,
    Fleet,
    Reader,
    inventory,
)
from cisco_vmanage_mcp.services.history import History, window
from cisco_vmanage_mcp.services.recorder import (
    APP_ROUTE_ENDPOINT,
    BFD,
    CONTROL,
    LOGS,
    POLICY,
    Checkpoint,
    capture,
    edge_detail,
    sample_edges,
    save_capture,
)
from cisco_vmanage_mcp.services.snapshots import SnapshotStore
from tests.enterprise_fixtures import EDGE, OTHER, Manager, config, setup


@pytest.mark.parametrize(
    "kw",
    [
        {"allowed_sites": [], "capture_hashes": True},
        {"allowed_regions": ["north"], "templates": ["a"]},
        {"allowed_sites": ["1"], "connectors": ["splunk"]},
        {"max_edges": 20001},
        {"concurrency": 0},
        {"host": "https://bad.invalid"},
        {"unknown_key": "ignored"},
        {"password_env": "inline secret"},
        {"id": "../bad"},
        {"interval_seconds": 1},
        {"requests_per_second": 0},
        {"config_groups": ["../bad"]},
    ],
)
def test_profile_rejects_ambiguous_or_unsafe_settings(kw):
    with pytest.raises(ValidationError):
        config(**kw)


def test_trusted_profile_fails_closed(monkeypatch, tmp_path):
    path = tmp_path / "invalid"
    path.write_text('{"password":"never-display"}')
    monkeypatch.setenv("DEMARC_FABRICS_FILE", str(path))
    with pytest.raises(ConfigurationError, match="Invalid WANCairn") as exc:
        Fleet.from_environment()
    assert "never-display" not in str(exc.value)
    with pytest.raises(ValueError, match="Duplicate fabric"):
        Deployment(tenant="lab", operator="user", fabrics=(config(), config()))
    with pytest.raises(ValueError, match="Duplicate Manager"):
        Deployment(tenant="lab", operator="user", fabrics=(config(), config(id="two")))
    with pytest.raises(ValueError, match="one fabric"):
        Deployment(
            tenant="lab",
            operator="user",
            fabrics=(
                config(connectors=["cmdb"]),
                config(id="two", host="two.invalid", connectors=["cmdb"]),
            ),
        )
    cfg = config(username_env="SYNTHETIC_USER", password_env="SYNTHETIC_PASSWORD")
    monkeypatch.delenv("SYNTHETIC_USER", raising=False)
    path.write_text(Deployment(tenant="lab", operator="a", fabrics=(cfg,)).model_dump_json())
    with pytest.raises(EvidenceError, match="credentials"):
        _ = Fleet.from_environment().select("default").reader
    monkeypatch.setenv("DEMARC_FABRICS_FILE", "")
    with pytest.raises(ConfigurationError):
        Fleet.from_environment()


@pytest.mark.asyncio
async def test_identical_addresses_separate_keys_history_and_grants(tmp_path):
    deployment = Deployment(
        tenant="lab",
        operator="team",
        fabrics=(
            config(id="a", host="a.invalid", allowed_sites=["1", "2"], allowed_regions=["north"]),
            config(id="b", host="b.invalid", allowed_sites=["1"]),
        ),
    )
    managers = {"a": Manager(), "b": Manager()}
    managers["b"].unreachable = {EDGE}
    fleet = Fleet(deployment, tmp_path, lambda cfg: managers[cfg.id])
    a, b = fleet.select("a"), fleet.select("b")
    first, other = await asyncio.gather(save_capture(a), save_capture(b))
    assert a.directory != b.directory and first.sessions.keys() == other.sessions.keys() == {EDGE}
    assert first.health == "healthy" and other.health == "critical"
    assert "192.0.2.20" not in first.model_dump_json()
    assert LOGS["audit"] not in {p for p, _ in managers["a"].reads}
    assert not any(params.get("deviceId") == OTHER for _, params in managers["a"].reads)
    assert not a.config.permits("unknown") and not a.config.permits("2")
    with pytest.raises(EvidenceError):
        History(a).get(other.id)
    with pytest.raises(EvidenceError):
        fleet.select("other")
    for actor, tenant in (("other", "lab"), ("team", "elsewhere")):
        assert Fabric(a.config, actor, tenant, tmp_path).key != a.key
    SnapshotStore(a.directory).add(other)
    with pytest.raises(EvidenceError, match="scope"):
        History(a).get(other.id)
    await fleet.close()
    assert all(manager.closed for manager in managers.values())


@pytest.mark.asyncio
async def test_inventory_cache_shared_only_while_complete(tmp_path):
    manager, f, _ = setup(tmp_path)
    results = await asyncio.gather(*(f.devices() for _ in range(10)))
    assert len(manager.reads) == 1 and results[0].complete
    manager.invalid = True
    assert not (await f.devices(refresh=True)).complete
    assert not (await f.devices()).complete and len(manager.reads) == 3
    manager.invalid = False
    manager.size = 1
    manager.version = "new"
    updated = await f.devices()
    assert updated.changes == {"added": 0, "changed": 1, "removed": 1}
    row = updated.rows[EDGE]
    duplicate = inventory({"data": [row, row]}, config(), None)
    assert not duplicate.complete and not duplicate.rows
    denied = inventory({"data": [row]}, config(allowed_sites=[]), None)
    assert not denied.complete and not denied.rows
    with pytest.raises(EvidenceError):
        denied.require(EDGE)


@pytest.mark.asyncio
async def test_maintenance_pacing_and_pagination_are_bounded():
    client = Manager()
    reader = Reader(client, config(requests_per_second=100, concurrency=2), "operator")
    await asyncio.gather(*(reader.get(BFD, {"deviceId": EDGE}) for _ in range(5)))
    assert client.peak <= 2 and reader.calls == 5
    first = {
        "data": [{"id": "1"}],
        "pageInfo": {"hasMoreData": True, "scrollId": "opaque", "total": 2},
    }
    last = {"data": [{"id": "2"}], "pageInfo": {"hasMoreData": False}}
    fake = AsyncMock(side_effect=[first, last])
    setattr(client, "get", fake)  # noqa: B010
    whole = await reader.get(LOGS["event"], {"query": "static"})
    assert complete_rows(whole) and len(whole["data"]) == 2
    assert fake.await_args_list[1].args == (LOGS["event"] + "/page",)
    assert fake.await_args_list[1].kwargs["params"] == {"scrollId": "opaque", "count": 1000}
    for second in (
        first,
        TimeoutError(),
        None,
        {"data": [{}]},
        {"data": [None]},
        {"data": []},
        {"data": [{}], "pageInfo": {"hasMoreData": "invalid"}},
    ):
        fake.side_effect = [first, second]
        assert not complete_rows(await reader.get(LOGS["event"]))
    fake.side_effect = [first]
    assert not complete_rows(await reader.get(INVENTORY))
    fake.side_effect = [first]
    assert not complete_rows(await Reader(client, config(max_pages=1), "u").get(LOGS["event"]))


@pytest.mark.parametrize(
    "info", ["invalid", {"hasMoreData": "no"}, {"totalCount": 2}, {"scrollId": "opaque"}]
)
def test_corrupt_or_incomplete_paging_never_complete(info):
    assert not complete_rows({"data": [{}], "pageInfo": info})


@pytest.mark.asyncio
async def test_checkpoint_resume_invalidation_failed_edges_and_coverage(tmp_path):
    manager, f, _ = setup(tmp_path, Manager(4), max_edges=3, detail_ttl_seconds=3600)
    inv = await f.devices()
    progress = Checkpoint(f)
    detail = await edge_detail(f, EDGE, inv.rows[EDGE])
    progress.write([detail])
    details, counts = await sample_edges(f, inv, progress)
    assert details[EDGE] == detail
    assert counts == {
        "eligible": 4,
        "collected": 3,
        "failed": 0,
        "skipped": 1,
        "reused": 1,
        "refreshed": 2,
    }
    full = await save_capture(f)
    assert (
        full.partial and full.coverage["reused"] == 3 and "edge-coverage" in full.incomplete_sources
    )
    manager.version = "17.14.1"
    manager.fail.add(CONTROL)
    partial = await save_capture(f)
    assert partial.coverage["reused"] == 2 and partial.coverage["failed"] == 1
    assert partial.sessions[EDGE].control_up is None
    manager.fail.clear()
    clean = await save_capture(f)
    assert clean.coverage["refreshed"] == 1 and not clean.coverage["failed"]
    assert b"edge-1" not in progress.path.read_bytes()
    assert b"10.0.0.1" not in progress.path.read_bytes()


@pytest.mark.asyncio
async def test_replay_with_policy_then_brownout_and_missing_feed(tmp_path):
    start = datetime.now(UTC) - timedelta(seconds=2)
    manager, f, _ = setup(tmp_path, capture_hashes=True, interval_seconds=60)
    before = await save_capture(f)
    manager.data[POLICY] = [{"policyId": "policy2", "activated": True}]
    manager.secret_config = "new private-config"
    policy = await save_capture(f)
    manager.loss = 5
    manager.fail.add(LOGS["alarm"])
    manager.data[LOGS["event"]].append(
        {"entry_time": datetime.now(UTC).isoformat(), "system-ip": EDGE, "eventname": "quality"}
    )
    after = await save_capture(f)
    history = History(f)
    end = datetime.now(UTC) + timedelta(seconds=92)

    def replay():
        return history.timeline(start.isoformat(), end.isoformat(), None, 100, 0)

    result = replay()
    assert replay() == result
    assert result["partial"] and result["gap_count"] == 1 and result["captures"] == 3
    assert LOGS["alarm"] in result["missing_sources"] and "Unconfirmed" in result["causation"]
    events = result["events"]["items"]
    kinds = [item["kind"] for item in events]
    assert kinds.index("policy") < kinds.index("path_quality")
    assert "configuration_content_changed" in kinds and kinds.count("audit") == 1
    assert kinds.count("event") == 2 and result["supporting_evidence"] == [after.id]
    assert "private" not in json.dumps(result) and "private" not in after.model_dump_json()
    details = history.compare(before.id, after.id, "1", 10, 0)
    assert details["verdict"] == "inconclusive" and details["alarm_delta"] is None
    assert history.listing(1, 1)["items"][0]["snapshot_id"] == policy.id
    with pytest.raises(EvidenceError):
        history.compare(after.id, before.id, None, 10, 0)
    with pytest.raises(EvidenceError):
        history.timeline(start.isoformat(), end.isoformat(), "no-such-site", 10, 0)
    with pytest.raises(EvidenceError):
        history.compare(before.id, after.id, "no-such-site", 10, 0)
    path = f.directory / "snapshots.sqlite3"
    assert b"edge-1" not in path.read_bytes()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE snapshots SET payload=? WHERE id=?", (b"damaged", after.id))
    data = path.read_bytes()
    with pytest.raises(EvidenceError, match="Unreadable"):
        history.get(after.id)
    assert data == path.read_bytes()


@pytest.mark.parametrize(
    "start,end",
    [
        ("bad", "bad"),
        ("2026-05-01", "2026-05-02"),
        ("2026-01-01T00:00Z", "2026-03-01T00:00Z"),
        ("2026-05-01T00:00Z", "2026-04-01T00:00Z"),
    ],
)
def test_invalid_replay_window(start, end):
    with pytest.raises(EvidenceError):
        window(start, end)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint",
    [BFD, CONTROL, APP_ROUTE_ENDPOINT, LOGS["audit"], LOGS["event"], LOGS["alarm"], POLICY],
)
async def test_source_failure_is_visible_and_sanitised(tmp_path, endpoint):
    manager, f, _ = setup(tmp_path)
    manager.fail.add(endpoint)
    result = await capture(f)
    assert result.partial and result.health != "healthy"
    assert any(endpoint in source for source in result.incomplete_sources)
    assert "private" not in result.model_dump_json()


def test_cli_selection_partial_and_no_error_disclosure(tmp_path, monkeypatch):
    manager, _, fleet = setup(tmp_path)
    monkeypatch.setattr(Fleet, "from_environment", lambda: fleet)
    runner = CliRunner()
    assert runner.invoke(collector.main, ["--fabric", "other"]).exit_code == 1
    assert not manager.reads
    res = runner.invoke(collector.main, ["--fabric", "default", "--fabric", "default"])
    assert res.exit_code == 0 and json.loads(res.output)["coverage"]["collected"] == 2
    assert manager.closed and EDGE not in res.output
    manager.fail.add(INVENTORY)
    failed = runner.invoke(collector.main, [])
    assert (
        failed.exit_code == 1 and "private" not in failed.output and "RuntimeError" in failed.output
    )


@pytest.mark.asyncio
async def test_scheduler_skips_ticks_and_shuts_down_on_cancel(tmp_path, monkeypatch):
    manager, f, fleet = setup(tmp_path, interval_seconds=60)
    result = await capture(f)
    read = AsyncMock(return_value=result)
    pause = AsyncMock(side_effect=asyncio.CancelledError())
    from types import SimpleNamespace
    from unittest.mock import Mock

    monkeypatch.setattr(collector, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 122])))
    monkeypatch.setattr(collector, "asyncio", SimpleNamespace(gather=asyncio.gather, sleep=pause))
    monkeypatch.setattr(collector, "save_capture", read)
    with pytest.raises(asyncio.CancelledError):
        await collector.run(fleet, (), True)
    pause.assert_awaited_once_with(58)
    assert read.await_count == 1 and manager.closed
