# WANCairn 3.0 · Code Mode

An MCP client can ask WANCairn to run a short investigation on the operator's machine. Each program sees one authorised fabric, a dictionary of string inputs and a selection of read-only operations. WANCairn returns a compact result with a separate host-generated evidence record. No cloud execution service or additional model account is required.

## Install and check

Use a fresh Python 3.11–3.14 environment on a platform with native Monty wheels. From a checkout, use the commands below. For a downloaded wheel, replace `.` with the path to the wheel. The Windows kit already contains the runtime. Run its check with `.\python\python.exe -m cisco_vmanage_mcp.codemode` from the extracted directory.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m cisco_vmanage_mcp.codemode
```

Expect a synthetic owner of **Demo NOC** and zero Manager reads. This check exercises worker startup, a validated SDK call and the returned result. It does not test Manager access.

## Configure a client

Set process environment variables in the MCP client before startup. Keep the existing operator profile and evidence directory when upgrading. Replace the paths in this example with private local paths.

```json
{
  "mcpServers": {
    "demarc": {
      "command": "C:\\WANCairn\\.venv\\Scripts\\python.exe",
      "args": ["-m", "cisco_vmanage_mcp"],
      "env": {
        "DEMARC_TOOL_MODE": "code",
        "DEMARC_CODE_LIVE": "0",
        "DEMARC_FABRICS_FILE": "C:\\ProgramData\\WANCairn\\config\\regional-noc.json",
        "DEMARC_STATE_DIR": "C:\\ProgramData\\WANCairn\\evidence"
      }
    }
  }
}
```

For a trusted single Manager, omit the profile variable and use the alias `default`. Use the same Manager host, port and state directory for collection and reading. See the [enterprise guide](https://github.com/weegienamja/sdwan-mcp-server/blob/v3.0.0/docs/ENTERPRISE_MCP.md) for recorder setup, role boundaries and configuration. The recorder runs separately. Reuse its existing captures or run `demarc-collect` in the same environment with authorised credentials.

- **classic** is the default. Existing tools and grants remain unchanged.
- **hybrid** adds discovery and execution to Classic. The live switch only affects program calls. Direct Classic tools retain their existing privileges.
- **code** exposes only `demarc_search` and `demarc_execute`. With live reads disabled, use this for local evidence review.

Restart the MCP client after changing its settings. Set `DEMARC_TOOL_MODE=classic` to revert the tool surface. A downgrade to 2.6.0 requires reinstalling the earlier package. The recorder format is unchanged.

## Run an investigation

Call `demarc_search` with `{}` to discover fabric aliases, available methods and recipe names. Pass a fabric to check grants for that alias. A keyword such as `loss` filters the index. An exact method name such as `find_path_risks` returns argument constraints and output fields. An exact recipe name returns its source and required inputs.

First, use this `demarc_execute` request to find two captures. Use your own alias if the operator profile has no `default` fabric.

```json
{
  "fabric": "default",
  "program": "captures = await list_snapshots(limit=2)\ncaptures['items']"
}
```

The first item is newest. Check timestamps, coverage, missing sources and the oldest observation. Supply two distinct IDs in chronological order.

```json
{
  "fabric": "default",
  "recipe": "change_brief",
  "inputs": {"before_id": "older-id", "after_id": "newer-id"}
}
```

| Recipe | Required string inputs | What to look for |
|---|---|---|
| `change_brief` | `before_id`, `after_id` | Verdict, alarm and session deltas, plus lost and recovered IPs from the first 100 changes. Added and removed devices are separate inventory changes. |
| `transport_risk` | `snapshot_id` | First ten sites in the returned pages with at most one up BFD colour and a loss measurement above 1%. Providers are local site mappings. The affected path and the surviving path can differ. |
| `site_handover` | `site_id`, `snapshot_id` | Health, alarm counts and a preview with a digest. No delivery. |
| `recurring_loss` | `site_id`, `start`, `end` | Repeated loss, gaps, counts and the next check. Use ISO 8601 timestamps with offsets, up to 31 days apart. |

Alternatively, pass the following text as `program` with a `snapshot_id` in `inputs`. It groups sites by the number of observed active BFD colours. Establish physical circuit independence from service records.

```python
risk = await find_path_risks(snapshot_id=inputs["snapshot_id"], limit=100)
sites = risk["low_redundancy"]["items"]
{"none_up": [s["site_id"] for s in sites if not s["up_colors"]],
 "one_up": [s["site_id"] for s in sites if len(s["up_colors"]) == 1],
 "unknown": risk["unknown_sites"]["total"]}
```

Programs use named SDK arguments, assignments, conditions, bounded execution of `for` loops, comprehensions, dictionary access, slicing, simple arithmetic and a final JSON-compatible expression. Common helpers include `len`, `sum`, `min`, `max`, `sorted`, `range`, `enumerate`, `get` and `append`. Imports, user functions, print, while loops, arbitrary attribute access and exception handlers are unavailable. Inputs are data. Never put credentials into code or inputs.

## Available operations

| Access | Methods |
|---|---|
| Recorder | `list_snapshots`, `site_report`, `compare_snapshots`, `incident_timeline`, `find_path_risks`, `assess_change_risk`, `handover` |
| Local service map | `service_context` |
| Additional reads with `DEMARC_CODE_LIVE=1` | `fleet_inventory`, `routing_evidence`, `explain_path`, plus `preventive_health` on full profiles only |

For example, with live reads enabled, `await fleet_inventory(site_id="101", limit=10)` asks for scoped inventory. A live path investigation can combine routing and SLA observations. Application flow collection, raw configuration, external connectors, arbitrary URLs, configuration changes and message delivery are unavailable to programs.

## Read the evidence first

- `program_result` is an untrusted calculation. It can be wrong or omit important data. WANCairn independently supplies `fabric`, `manager_reads`, `execution_enabled: false`, `partial` and one `evidence` entry per successful SDK call. Review the host verdict, precheck and verification fields when present. A program cannot approve a change.
- `partial` is conservative. It stays true if any call returned incomplete evidence or indicated another page, even when the program continued paging. Review each `has_more`, pass a narrower scope or advance `offset` by the page size. Never infer full coverage from an empty result. Use explicit snapshot IDs to keep related reads consistent.
- Use **Assurance → Run change brief** in Operations Canvas to run the fixed comparison against two browser captures. Browser and recorder stores remain separate. The browser accepts no submitted program.

## Limits and deployment

| Per investigation | Limit |
|---|---:|
| Program | 6,000 UTF-8 bytes, 800 syntax nodes |
| SDK operations | 12 |
| Manager reader calls including pages | 32 when enabled, otherwise 0 |
| Intermediate evidence | 2 MiB of compact JSON |
| Program result | 32 KiB, plus the host evidence record |
| Worker | 16 MiB interpreter allocation budget, 2 seconds of interpreter execution |
| Host | 30 seconds, two concurrent MCP investigations per process |

The reader count measures logical reads. Authentication, retries and transport traffic can add network requests. The host deadline cancels the waiting operation. A synchronous background read already in progress may finish. Narrow large queries by time, site or page. A failed operation aborts the program. After a worker startup failure, rerun the installed-package check and verify the native executable is installed and allowed by endpoint controls.

Each investigation starts a fresh [Monty](https://pydantic.dev/docs/monty/concepts/security/) worker with language-level isolation. WANCairn supplies a validated JSON bridge with no filesystem mounts, OS callbacks, credential objects or general network access. The host runs with its own permissions. Use dedicated OS accounts, protected executable paths and OS-level resource isolation for untrusted workloads. The interpreter budget covers interpreter allocations, not total process memory.

Enable `AUDIT_LOG_PATH` or `AUDIT_STDERR=true` for audit output. The investigation log records the program digest, operator, fabric, operation names, reader count, duration and outcome. Keep logs private. A client may store prompts, programs and returned network data or send them to a model provider. Review that boundary separately.

## Measure the difference

From an installed source checkout, run `python -m scripts.benchmark_codemode`. It creates two temporary encrypted captures for a fixed 100-edge inventory, degrades one synthetic transport, compares two path-risk reports and fetches the matching site. It verifies the finding and zero further Manager reads. It also serialises the three tool catalogues.

| Compact JSON measured locally | Bytes |
|---|---:|
| Classic schemas / scoped Classic schemas / Code Mode schemas | 48,436 / 22,730 / 2,608 |
| Three direct results | 1,934 |
| Program request / result including host evidence | 630 / 701 |

The request includes the program and both capture IDs. Direct request arguments, discovery, model reasoning, transport framing and initial collection are excluded. Schema sizes can vary by dependency version. Clients that already defer tool loading may see smaller gains. Test representative incidents and healthy controls against the intended Manager version before a production rollout.
