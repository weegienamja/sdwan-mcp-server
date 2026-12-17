# WANCairn enterprise MCP

The five priorities from the [December comparison](research/2026-12-enterprise-comparison.md) are available in this checkout. They cover incident replay, multi-fabric collection, application path evidence, change verification and incident handover. Validation used synthetic data and local transports. A staging run against each supported Manager release is still needed.

## Global infrastructure in the browser

Use the same private profile for the [global, regional and site dashboards](GLOBAL.md). Set `DEMARC_FABRICS_FILE` for the `vmanage-web` process. Profile mode serves only the scoped dashboard, its read-only APIs, assets and health probes. Existing recorder deployments can add site names and coordinates without changing the profile grants.

## Choose a deployment mode

The counts below apply to Classic. [Code Mode](CODE_MODE.md) retains these operator grants and exposes two tools. Hybrid adds both tools alongside Classic.

| Mode | Available tools | Identity and data |
|---|---|---|
| Single Manager, no `DEMARC_FABRICS_FILE` | 35 | The existing 21 tools plus 14 workflows. The fabric alias is `default`. Only use this mode for a trusted local owner with full Manager access. It includes the existing running-configuration reader. |
| Operator profile, `DEMARC_FABRICS_FILE` set | 14 | Only the scoped workflows below are registered. Specify a configured fabric alias with each request. Invalid profiles fail startup. |

WANCairn uses a **trusted local stdio process**. The administrator binds its tenant, operator, Manager accounts and allowed sites before startup. A tool caller cannot switch operator, supply a URL or open a different state directory. The operator name is an audit label. The host or MCP gateway must authenticate each user, enforce which process they may launch and protect its environment. Use separate service accounts, files and processes for different trust boundaries. Never expose a shared privileged stdio process to users with different grants.

Set `allowed_sites` or `allowed_regions` to restrict a fabric. Setting both takes the intersection. An empty list allows none and region filtering requires a site mapping. These grants filter local results. The Manager account may still receive full source data, so use the narrowest available Manager permissions. Restricted profiles withhold remote peer addresses and raw log labels, skip global audit and policy collection, and reject bulk session collection, configuration reads, global attachments, external feeds, application flow reads and preventive checks. Health and impact apply only to the permitted scope. A site filter on a full profile is a query filter.

The browser console, Edge sidebar, embedded AI console and public schema catalogue remain separate interfaces. A fabric profile governs the MCP and recorder only. Browser OIDC settings do not authenticate stdio. The catalogue exposes schemas and declines tool calls.

## Set up the recorder

1. Install the checkout with Python 3.11 or newer using `python -m pip install -e .`. For tests use `python -m pip install -e ".[dev]"`.
2. Copy the [fictional two-fabric example](../deploy/demarc-fabrics.example.json) to an administrator-controlled path outside the checkout and cloud sync. Replace the `.invalid` hosts and sample records. Set the named credential environment variables through an approved secret store. The JSON accepts environment variable names, never literal passwords. Profile connections verify TLS. Set `ca_bundle` per Manager if it uses a private CA.
3. Set the following environment variables for both processes. Give the recorder write access and the MCP process read access to its evidence. Keep keys, databases, deployment files and logs private. On Windows set directory ACLs explicitly.

```powershell
$env:DEMARC_FABRICS_FILE = 'C:\ProgramData\WANCairn\config\regional-noc.json'
$env:DEMARC_STATE_DIR = 'C:\ProgramData\WANCairn\evidence'
$env:AUDIT_LOG_PATH = 'C:\ProgramData\WANCairn\logs\mcp.jsonl'
```

4. On an approved Manager, run `demarc-collect --fabric core` for one capture. The module form is `python -m cisco_vmanage_mcp.collector`. Omit `--fabric` for all configured fabrics or repeat it to select several. A one-shot run exits nonzero if any result failed or was partial. Run `demarc-collect --watch` under a service supervisor for continuous capture. Use one recorder per profile. Scheduling starts immediately, runs independently per fabric and skips overlapping ticks. The summary includes missed ticks, elapsed time and evidence coverage. Use separate audit log files for separate processes.
5. Configure the MCP client to start `python -m cisco_vmanage_mcp` using the installed interpreter and the same profile and evidence directory. Restart both after editing the profile. Test `vmanage_list_fabrics` and `vmanage_list_snapshots` first. They require no Manager connection.

**Read-only boundary.** Manager data requests use GET. Manager sign-in uses POST. No tool applies a change, starts collection, marks an incident resolved, creates a ticket, opens a TAC case or delivers a message. The recorder writes encrypted local snapshots and checkpoints. MCP history queries open SQLite in read-only mode. Local audit logs can record operator, alias, time and arguments, including site and device identifiers. Treat them as sensitive. In the default mode leave optional telemetry disabled for isolated deployments.

The recorder partitions storage by tenant, operator, fabric alias, Manager address and site grants. Changing a binding may intentionally select a new history. Snapshot payloads are authenticated and encrypted with a local Fernet key. IDs and capture times are visible to SQLite. The key is stored alongside the database, so disk encryption, access controls and secure backup remain important. Retention is bounded to **30 days or 720 snapshots**, whichever is reached first, enforced on insertion. At a 15-minute cadence this gives about 7.5 days. A stopped recorder does not prune old data. MCP cannot purge evidence.

## Investigate an incident

All examples assume fabric `core` in the example profile. Use `response_format="json"` for machines or `"markdown"` for reading. List tools default to 25 items per page, except the timeline at 50. Use `limit` up to 100 and advance `offset`. Tool failures return a sanitised error. Partial data can still contain actionable faults.

| Step | Tool | Interpretation |
|---|---|---|
| 1 | `vmanage_list_fabrics` | Lists authorised aliases, collection interval, configured feeds and scope. |
| 2 | `vmanage_fleet_inventory` | Reads live inventory, optional `site_id` and `refresh`. Shows local cache changes and a lower bound for full capture time. |
| 3 | `vmanage_fleet_health` | Compares retained health, age of oldest evidence and coverage. A missing capture or readings older than two intervals need investigation. |
| 4 | `vmanage_list_snapshots` | Lists immutable IDs, capture times, coverage, oldest source and missing evidence. |
| 5 | `vmanage_site_report` | Reviews one site, optionally at a specific `snapshot_id`. Includes sessions, reachability, alarms and attachments. |
| 6 | `vmanage_compare_snapshots` | Requires `before_id` and a later `after_id`. Compares devices, controls, transports, policies, attachments, measured paths and available hashes. Partial comparisons are inconclusive. |
| 7 | `vmanage_incident_timeline` | Requires `start` and `end` with UTC offsets. Filter with `site_id`. Gives observed order, sources, gaps and a next check. |

Example timeline input using fictional timestamps

```json
{"fabric":"core","site_id":"101","start":"2026-12-01T08:00:00Z","end":"2026-12-01T10:00:00Z"}
```

Capture times select the snapshots. The timeline includes events in the requested window and orders observations within those captures. It deduplicates repeated records. It reports a gap after 1.5 configured intervals, missing sources, and fewer than two captures as partial. Narrow the query for more than 31 days, 100,000 distinct log records or an offset above 10,000. A fabric-wide policy change is labelled globally even in a site comparison. Configuration hashes only establish that content changed. The recorder drops raw configurations, audit bodies, usernames and free-form messages.

`longest_repeated_loss` tracks consecutive, distinct observations above 1% on a path. Cached samples cannot lengthen the run. The report points to captures with affected paths and simultaneous zero-loss alternatives. Sampled loss cannot prove continuous downtime or who caused it. A configuration event followed by packet loss is a lead for investigation.

## Explain routing and path quality

Call `vmanage_explain_path` with a scoped source edge, site, VPN, application and destination IP or prefix.

```json
{"fabric":"core","site_id":"101","system_ip":"192.0.2.11","vpn":42,"application":"voice","destination":"203.0.113.42","include_flows":false}
```

WANCairn matches the longest covering prefix per VPN and table and separates learned routes, forwarding entries and observed flows. It joins OMP peers and TLOCs to BFD and application-route observations and returns Cloud OnRamp evidence for the application. The optional `intents` array supplies operator preferences, exclusions and thresholds. Manager SLA values and policy activation are shown separately. This is evidence for troubleshooting and does not simulate all control or application policies. Actual forwarding remains unknown without matching flow evidence. `include_flows` requires a full grant, reads application flows and returns only matching transport labels and timestamps.

`vmanage_routing_evidence` accepts a system IP and one source from `bgp_neighbors`, `bgp_routes`, `omp_received`, `omp_advertised`, `tloc_received`, `tloc_advertised`, `bfd`, `quality`, `sla_classes`, `cloud_onramp` and `forwarding`. Optional VPN filters apply to route and BGP neighbour reads. Inspect the source and partial flags when a Manager release uses a different response shape. See Cisco's [real-time monitoring guide](https://developer.cisco.com/docs/sdwan/20-9/device-realtime-monitoring/) and [application flow API](https://developer.cisco.com/docs/sdwan/get-app-log-flows/).

`vmanage_find_path_risks` screens retained measurements against configurable loss, latency and jitter thresholds. Defaults are 1%, 150 ms and 30 ms. It distinguishes missing observations from sites with zero or one usable BFD colour. Two transport labels do not establish physical circuit diversity.

## Review a change without executing it

Use `vmanage_assess_change_risk` before an independently managed change. The baseline must identify the targets and canaries. Use system IPs, unique hostnames or UUIDs. Use a separate assessment for each independently verified wave.

```json
{
  "fabric":"core",
  "before_id":"replace-with-baseline-id",
  "targets":["192.0.2.11"],
  "canaries":["192.0.2.11"],
  "expected":["healthy","reachable","version=17.12.2"]
}
```

The precheck lists site impact, local ownership, other healthy edges, attachments, warnings and rollback criteria. The digest binds the baseline, service map for affected sites, device identities, canaries and expected outcomes. It provides a consistency check. Approval remains external. Repeat the call with the **same inputs** plus the returned `assessment_id` and a later `after_id` to check all listed targets and inspect peers for regressions. Results are `passed`, `failed` or `inconclusive`. Reused baseline samples or unsupported outcomes prevent a pass.

Additional outcomes are `template=ID`, `group=ID`, `profile=ID`, `policy=ID` and `configuration_changed`. Configure reviewed `templates` and `config_groups` ID arrays in the full profile to read attachments and [configuration group associations](https://developer.cisco.com/docs/sdwan/get-config-group-association/). Policy activation is fabric-wide. `capture_hashes=true` opts into one running-configuration read per sampled edge. Hashing occurs in memory. Raw content stays out of the recorder. For fresh verification keep `detail_ttl_seconds` at zero.

## Prepare a handover

`vmanage_service_context` returns the local service map for `site_id`. The `sources` array must explicitly request each approved feed, also named in that fabric's `connectors` list. Only one fabric per process can bind external sources. Use a dedicated feed per fabric. A service map entry is required. WANCairn sends the site ID and lookback in hours to selected feeds. The default window is 24 hours.

| Feed | Environment | Evidence accepted |
|---|---|---|
| `servicenow` | `SERVICENOW_EVIDENCE_URL`, `SERVICENOW_EVIDENCE_TOKEN` | Incident number, priority, state, assignment group and opening time |
| `cmdb` | `CMDB_EVIDENCE_URL`, `CMDB_EVIDENCE_TOKEN` | Circuit ID, provider, owner, service, criticality and colour |
| `splunk` | `SPLUNK_EVIDENCE_URL`, `SPLUNK_EVIDENCE_TOKEN` | Event ID, classification, timestamp, severity and count |
| `thousandeyes` | `THOUSANDEYES_MCP_URL`, `THOUSANDEYES_MCP_TOKEN` | Alert and test IDs, type, severity and timing. The configured tool must advertise read-only access. |

The first three connectors expect a customer-approved HTTPS GET feed. Provide normalised rows in `items`, `data`, `results` or `result`. Each row must include `site_id` or `site-id`. An optional `fabric` must match. Example response

```json
{"items":[{"site_id":"101","fabric":"core","number":"INC0000123","priority":"2","state":"Investigating"}]}
```

ThousandEyes uses an approved MCP adapter, default tool `get_alerts`. Its rows also require site attribution. Check remote credentials and permissions independently. Tool hints alone cannot enforce provider behaviour. WANCairn filters returned fields, reports rejected rows and limits output to 25 items per source. It does not run arbitrary searches or queries.

`vmanage_handover` accepts `site_id`, optional `snapshot_id` and a `destination` of `noc`, `manager`, `teams`, `webex`, `servicenow`, `tac` or `carrier`. A carrier preview requires the exact `circuit` reference. For a multi-edge site bind the circuit to a `system_ip` in the service map. TAC previews use aliases. Carrier previews include only the requested circuit and matched measurements. Each preview has a content digest and `delivery_enabled=false`. Review before sharing, especially when a deployment has configured identifying labels.

`vmanage_preventive_health` checks edge certificate expiry, cluster node state, controller reachability and bulk resource coverage. The default warning window is 45 days. Fewer than two reachable members of a controller role is a review signal. Assess that against your design. Missing feeds and unrecognised certificate dates are reported.

## Capacity and validation

A Manager reader defaults to six concurrent reads and eight request starts per second, per process. Account for the total across all processes, retries and authentication. Profiles can set `requests_per_second`, `concurrency`, `max_pages`, `max_edges`, `interval_seconds`, `refresh_seconds` and `detail_ttl_seconds`. Default detail cap is 5,000 edges, configurable up to 20,000. Incomplete inventory stops edge reads. Pagination follows known Manager cursors and flags missing pages. A capture records eligible, collected, failed, skipped, reused and refreshed counts. Encrypted checkpoints permit resuming fresh, successful observations with the same device fingerprint. Cross-run reuse is disabled by default.

Enable `bulk_sessions` in a full profile after testing [Cisco's bulk API](https://developer.cisco.com/docs/sdwan/20-14/bulk-api/). WANCairn pages BFD and control sessions, groups by local device identity and validates counts against inventory. If a batch is missing, ambiguous or inconsistent it retries the affected devices individually. Application-route measurements remain per edge. The profile uses a 30-minute example interval to allow room for pagination and retries.

### Synthetic benchmark on Windows, Python 3.12.10

The fixed fixture uses one site per edge, two BFD sessions, one control connection and two path samples. Five timed runs measured collection through encrypted persistence. A separate run traced peak Python allocations including readback. Each run checked complete coverage, concurrency, request count and decryption. There was no Manager, network, authentication or pacing delay. The p95 is the nearest-rank maximum of five observations, useful for regression testing only.

| Edges | Session reads | GETs | p50 seconds | p95 seconds | Oldest source, seconds | Peak Python MiB |
|---:|---|---:|---:|---:|---:|---:|
| 100 | Individual | 305 | 0.101 | 0.133 | 0.108 | 1.4 |
| 100 | Bulk | 107 | 0.113 | 0.135 | 0.113 | 1.4 |
| 1,000 | Individual | 3,005 | 0.816 | 0.901 | 0.897 | 13.8 |
| 1,000 | Bulk | 1,008 | 0.802 | 0.948 | 0.910 | 13.7 |
| 5,000 | Individual | 15,005 | 4.565 | 4.832 | 4.828 | 68.3 |
| 5,000 | Bulk | 5,020 | 4.455 | 4.574 | 4.572 | 68.0 |

At eight reads per second, 5,020 requests alone need about 10 minutes 27 seconds. The individual path needs about 31 minutes 16 seconds. Actual capture time also depends on page size, route density, TLS, latency, authentication, retries and storage. Use the inventory budget and the collector's observed elapsed time before choosing a cadence.

Run the local checks from the project root with the development dependencies installed

```powershell
python -m pytest -q --cov
python -m ruff check src tests scripts/live_readonly_audit.py scripts/benchmark_enterprise.py
python -m pyright
python -m bandit -c pyproject.toml -r src
node --test tests/edge_collector.test.mjs
python scripts/benchmark_enterprise.py
python scripts/benchmark_enterprise.py --bulk
```

Before production, use approved staging to verify Manager releases and RBAC, certificate formats, cursor behaviour, flow attribution, host permissions, operator isolation, evidence retention, restore and provider schemas. Replay a known outage, a healthy control and unrelated changes. Measure time to a defensible handover and check every claimed cause and affected site. The offline results establish neither production throughput nor a competitive ranking.
