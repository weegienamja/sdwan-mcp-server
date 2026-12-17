<a name="cisco-vmanage-mcp-server"></a>

# ![WANCairn — SD-WAN diagnostics by Jamie Blair](docs/assets/sdwan-masthead.svg)

[![Cisco access · read-only](https://img.shields.io/badge/Cisco_access-read--only-005073?labelColor=0D274D)](#safety)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-0875A1?labelColor=0D274D)](#quick-start)
[![License · Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-005073?labelColor=0D274D)](LICENSE)
[![CI status on main](https://github.com/weegienamja/sdwan-mcp-server/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/weegienamja/sdwan-mcp-server/actions/workflows/ci.yml)

**WANCairn is a read-only Model Context Protocol (MCP) server for Cisco Catalyst SD-WAN Manager (vManage).** Network operations teams can ask an MCP client which branches lost connectivity, whether a voice path met its SLA, and what changed during a maintenance window. WANCairn checks Manager data and retained snapshots, identifies missing evidence and prepares a handover for the next team.

[Global dashboard](docs/GLOBAL.md) · [Code Mode guide](docs/CODE_MODE.md) · [Enterprise setup](docs/ENTERPRISE_MCP.md) · [35 Classic tools](docs/REFERENCE.md#available-tools) · [Scale tests](#collection-at-scale) · [Security](#safety) · [Windows sidebar](#set-up-wancairn-in-edge-or-chrome)

## New in v3.1 · Global infrastructure

**Which branches are down, and which vManage instance owns them?** Open one map across your Managers, select a region and follow a branch down to its WAN edges. WANCairn keeps each Manager's inventory and permissions separate, even if two sites share an ID and system IPs.

![WANCairn global dashboard showing 36 fictional sites across six regions with two down and four degraded](docs/assets/wancairn-overview.png)

| View | What you can do |
|---|---|
| **Overview** | Pan and zoom the map, expand clusters and open sites needing attention. Review unmapped sites in the directory. |
| [Regional dashboard](docs/assets/wancairn-region.png) | Compare site health and edge totals, then filter by country, Manager or status. |
| [Site dashboard](docs/assets/wancairn-site.png) | Check the owner, criticality, services and circuits alongside BFD, control connections, latency, jitter and packet loss. |
| **vManage** | Review inventory freshness and coverage for up to 40 instances per profile. Failed reads stay visible as gaps in coverage. |

**Try it offline.** Extract the [Windows x64 kit](https://github.com/weegienamja/sdwan-mcp-server/releases/download/v3.1.0/SD-WAN-Workstation-Windows-x64.zip) and run **Preview Global.cmd**. With the [Python package installed](#quick-start), run `vmanage-web --demo` instead. Open [127.0.0.1:8765](http://127.0.0.1:8765) and try **Europe → United Kingdom → Glasgow**. The screenshots and demo use 36 fictional sites, 72 WAN edges and three simulated Managers. No credentials or model are needed.

**Connect your network.** For one Manager, open **Global** in Operations Canvas. For a scoped deployment, configure a private copy of the [two-Manager profile](deploy/demarc-fabrics.example.json), supply its named credentials and set `DEMARC_FABRICS_FILE` before launching `vmanage-web` or **Start Global.cmd**. The profile makes the global dashboard the home screen and disables unscoped Canvas APIs. [Follow the deployment guide](docs/GLOBAL.md).

The bundled map uses local geography and configured or reported coordinates. It sends no site data to map providers. Status comes from edge inventory. Opening a site rechecks membership before fetching live session and path evidence. Validation used simulated Managers. Check your deployed Manager versions in staging.

**Upgrading from Demarc?** WANCairn is the new product name. Existing MCP package and tool names, `DEMARC_*` settings, recorder data and the repository URL stay compatible. The branded Windows shortcuts are now **Set up WANCairn.cmd** and **Start WANCairn.cmd**.

## Code Mode

> Which branches have just lost transport redundancy, and what does the latest site report say?

With **Code Mode**, an MCP client can compare two captures, filter the affected sites and look up each report in one investigation. WANCairn runs the program locally in a fresh Monty worker. The client receives the selected findings alongside a separate record of the evidence used, including incomplete reads and pagination.

| MCP tool | What the client can do |
|---|---|
| `demarc_search` | Discover authorised fabrics, methods and recipes. Ask for an exact name to get its argument schema or example program. |
| `demarc_execute` | Run a restricted Python program or choose a built-in change brief, transport risk screen, recurring loss investigation or site handover. |

**Try it without Cisco credentials.** After [installation](#quick-start), run `python -m cisco_vmanage_mcp.codemode` with the installed interpreter. The worker should report `Demo NOC` and zero Manager reads. To use Code Mode in an MCP client, add these settings to the server's existing `env` object and restart it.

```json
{
  "DEMARC_TOOL_MODE": "code",
  "DEMARC_CODE_LIVE": "0"
}
```

| Tool mode | Single Manager | Operator profile |
|---|---:|---:|
| `classic` (default) | 35 | 14 |
| `hybrid` | 37 | 16 |
| `code` | 2 | 2 |

The live switch controls programs only. Classic tools in Hybrid retain their existing access. Programs start with recorded snapshots and local service mappings. [Set up the recorder](docs/ENTERPRISE_MCP.md#set-up-the-recorder) before asking historical questions. [See a working program, available methods and limits](docs/CODE_MODE.md).

**Offline benchmark.** Across 100 fictional edges, the two Code Mode schemas occupied 2,608 bytes of compact JSON, compared with 48,436 bytes for the full Classic catalogue. A program combined three reads into a 701-byte response including the evidence record. Its request was 630 bytes. The three separate results occupied 1,934 bytes. These measurements exclude discovery, MCP framing and model usage. [Reproduce the comparison](docs/CODE_MODE.md#measure-the-difference).

### Run the change brief in Operations Canvas

Open **Assurance**, choose two browser captures in time order and select **Run change brief**. This fixed program highlights devices that lost or regained reachability alongside alarm and session deltas. The example uses fictional data.

![Operations Canvas change brief reporting one lost edge and an additional critical alarm](docs/assets/demarc-change-brief.png)

## One incident across 24 branches

Two routers in a 52-device fabric become unreachable. **Both serve site 101.** The four controllers are healthy, and sites 102 and 105 have separate warnings. The NOC can prioritise the unreachable branch while another engineer checks the degraded sites.

![Operations Canvas showing site 101 in red, sites 102 and 105 in amber, and all four controllers healthy](docs/assets/demarc-topology.png)

*Captured in WANCairn’s browser-based Operations Canvas with fictional Manager data. The console and the MCP server are separate ways to investigate the network. An MCP client displays tool results in its own interface.*

| What the operator needs to decide | What WANCairn shows in this incident |
|---|---|
| [Which alarm comes first?](docs/assets/demarc-actions.png) | Two control alarms and two events at site 101 form one P1 investigation. Site 102 has a separate P2 tunnel issue. |
| [What changed since the last healthy capture?](docs/assets/demarc-assurance.png) | Four device records changed. The count of critical alarms rose by two. Eight additional BFD sessions and four additional control connections went down. |
| [Should the maintenance window proceed?](docs/assets/demarc-investigate.png) | The fabric check returns **NO-GO**. The operator can pin the alarm, review the source endpoints and hand the evidence to the next shift. |
| [Can we prepare the proposed change?](docs/assets/demarc-changes.png) | The local plan records two targets, a canary, a baseline and rollback criteria. Execution stays disabled. |

<details>
<summary><b>View the investigation, prioritised alarms, before-and-after comparison and change plan</b></summary>

### Investigate and pin evidence

![An operator pins a critical alarm and receives a NO-GO recommendation with source endpoints](docs/assets/demarc-investigate.png)

### Prioritise the queue

![The Actions inbox groups control-plane alarms at site 101 and a separate BFD fault at site 102](docs/assets/demarc-actions.png)

### Compare retained snapshots

![Assurance shows the healthy and critical snapshots, session deltas and availability samples](docs/assets/demarc-assurance.png)

### Record the change plan

![A local template plan for site 102 with two targets, one canary and Apply unavailable](docs/assets/demarc-changes.png)

</details>

## What an enterprise team can ask

| Question for the MCP client | Evidence returned | Key tools |
|---|---|---|
| **“Across our regions, which fabrics need attention and how fresh are the readings?”** | Health by authorised fabric, age of the oldest source and counts of collected, skipped and failed edges. Live inventory can be refreshed separately. | `vmanage_list_fabrics` · `vmanage_fleet_health` · `vmanage_fleet_inventory` |
| **“The branch recovered before we joined the call. What happened?”** | A time-ordered replay of events, alarms, policy changes, reachability, sessions and path quality. Missing intervals and conflicting observations stay visible. | `vmanage_list_snapshots` · `vmanage_site_report` · `vmanage_incident_timeline` · `vmanage_compare_snapshots` |
| **“Why are calls breaking up when both tunnels are up?”** | VPN-specific routes, the forwarding table, BGP and OMP evidence, transport locations, BFD, SLA measurements and applicable operator preferences. | `vmanage_explain_path` · `vmanage_routing_evidence` |
| **“Which branches have lost redundancy?”** | Sites with zero or one observed BFD transport colour, sites with insufficient data, and loss, latency or jitter breaches. Independent physical circuits require ownership records. | `vmanage_find_path_risks` |
| **“Did the canary get the intended change? Did another site regress?”** | Baseline identities, site dependencies and expected outcomes checked against a later capture. A missing canary, changed peer or reused baseline measurement prevents a clean pass. | `vmanage_assess_change_risk` |
| **“Who owns this circuit, and what can we share with the supplier?”** | Mapped services, criticality, ownership and circuit references. A carrier preview limits the evidence to the selected circuit. | `vmanage_service_context` · `vmanage_handover` |
| **“What should we check before the next outage?”** | Expiring edge certificates, Manager cluster status, controller reachability and gaps in bulk state collection. | `vmanage_preventive_health` |

### Worked example — voice loss with both tunnels up

In a separate [offline test](tests/test_enterprise_operations.py), an MCP client called `vmanage_explain_path` with these arguments.

```json
{
  "fabric": "default",
  "site_id": "1",
  "system_ip": "10.0.0.1",
  "vpn": 42,
  "application": "voice",
  "destination": "203.0.113.42",
  "include_flows": false
}
```

| Candidate | BFD | Measured loss | Voice limit | Assessment |
|---|---|---:|---:|---|
| MPLS | Up | **3%** | 1% | Preferred path exceeds the loss limit |
| Business internet | Up | 0% | 1% | Excluded by the configured voice intent |

WANCairn found a forwarding entry for the destination. **The path used by the call remains unknown** because the request omitted flow evidence. The engineer now has two specific checks to make before escalating to a carrier. Verify which transport carried the call and confirm the exclusion against the effective policy.

### From diagnosis to handover

An operator can combine local service ownership records with explicitly requested **ServiceNow, CMDB, Splunk and ThousandEyes** evidence through approved feeds. The [integration guide](docs/ENTERPRISE_MCP.md#prepare-a-handover) describes the required response fields and the data sent to each provider.

Using one retained snapshot, `vmanage_handover` can prepare a technical NOC summary, a manager briefing, a ServiceNow draft, Teams or Webex text, an aliased Cisco TAC package or a circuit-specific carrier request. Each preview includes a content digest. **No ticket, message or case is sent.**

## Collection at scale

The separate `demarc-collect` process schedules each fabric independently, limits concurrent requests and saves encrypted checkpoints. It can fetch BFD and control sessions in batches, reconcile the results with inventory and retry individual devices when a batch is incomplete. Operators can see which edges were skipped or failed before relying on a report.

| Synthetic WAN edges | Individual GETs | Bulk GETs | Fewer requests |
|---:|---:|---:|---:|
| 100 | 305 | 107 | 64.9% |
| 1,000 | 3,005 | 1,008 | 66.5% |
| 5,000 | 15,005 | 5,020 | **66.5%** |

At eight request starts per second, the 5,000-edge example needs **at least 10 minutes 27 seconds** in bulk mode, compared with **31 minutes 16 seconds** for individual reads. Allow additional time for network latency, retries, extra pages and storage.

The [benchmark](scripts/benchmark_enterprise.py) used synthetic responses and checked coverage, concurrency and encrypted readback. These figures describe request volume. Validate a production schedule against the actual Manager release, permissions and route density. [Method, timing and memory measurements](docs/ENTERPRISE_MCP.md#capacity-and-validation)

## Quick start

From a checkout of this version, install WANCairn with Python 3.11–3.14 on a platform with Pydantic Monty wheels. On Windows PowerShell, use a private virtual environment.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe scripts\benchmark_enterprise.py --bulk --sizes 100 --repeats 1
```

The last command runs a local 100-edge simulation. It needs no Manager credentials. The expected result includes `"reads": 107`. [macOS and Linux setup](docs/REFERENCE.md#quick-start)

<a name="available-tools"></a>

### Choose the access model in Classic mode

| Deployment | Available tools | Intended use |
|---|---|---|
| Single Manager | **35** | A trusted operator with full fabric access. Includes 14 enterprise workflows, 16 retrieval tools, four diagnostics and a version check. The running-configuration reader can expose sensitive content. |
| Operator profile | **14** | Multiple Managers or restricted operators. Setting `DEMARC_FABRICS_FILE` removes the 21 unscoped tools. Site and region grants intersect. Some global reads require full-fabric permission. |

**For a scoped deployment**, copy the [fictional two-fabric profile](deploy/demarc-fabrics.example.json) to a private directory. Replace the sample Managers and service map. Supply the named credential variables through your approved secret store. Configure the MCP client to launch the installed interpreter, for example on Windows.

```json
{
  "mcpServers": {
    "wancairn": {
      "command": "C:\\WANCairn\\.venv\\Scripts\\python.exe",
      "args": ["-m", "cisco_vmanage_mcp"],
      "env": {
        "DEMARC_FABRICS_FILE": "C:\\ProgramData\\WANCairn\\config\\regional-noc.json",
        "DEMARC_STATE_DIR": "C:\\ProgramData\\WANCairn\\evidence"
      }
    }
  }
}
```

Start with `vmanage_list_fabrics` to inspect authorised aliases without connecting to Manager. For historical workflows, run `demarc-collect` separately with the same profile and evidence directory. Check a single capture before enabling `--watch`. [Recorder setup and permissions](docs/ENTERPRISE_MCP.md#set-up-the-recorder)

**For a trusted single Manager**, use `vmanage-mcp-install` to configure the connection and detected MCP clients. See the [tool catalogue](docs/REFERENCE.md#available-tools), [configuration variables](docs/REFERENCE.md#configuration) and [client examples](docs/REFERENCE.md#usage-with-claude-desktop).

## Safety

- **Network access.** Manager evidence uses GET requests. Session authentication uses POST. No MCP tool can apply configuration, roll back a device, start the recorder or deliver an external handover.
- **Identity.** The administrator binds a local stdio process to a profile. The host or gateway must authenticate the operator and protect the process, credentials and files. Use separate accounts and processes for different access boundaries. The browser’s OIDC roles apply to the web application only.
- **Evidence.** The recorder keeps up to 30 days or 720 snapshots, whichever limit is reached first. Protect the local key and database together. Optional configuration hashing retains digests. Audit arguments may contain operational identifiers.
- **Decision quality.** A missing source can make a result partial or inconclusive. A healthy baseline cannot establish that a proposed configuration is correct. Review any MCP client’s model and data handling before granting it access.

[Security model](docs/THREAT_MODEL.md) · [Enterprise web deployment](docs/ENTERPRISE_DEPLOYMENT.md) · [Telemetry](docs/REFERENCE.md#telemetry) · [AI provider data handling](docs/REFERENCE.md#ai-providers-and-data-egress)

## Other ways to use WANCairn

**Operations Canvas** — Run `vmanage-web` without a fabric profile and open [the loopback workspace](http://127.0.0.1:8765). Investigate live alarms, pin evidence, compare browser snapshots and record change plans. Browser snapshots and the MCP recorder use separate stores. [Guided setup](docs/SETUP_GUIDE.md)

<a name="set-up-the-windows-app-and-edge"></a>

### Set up WANCairn in Edge or Chrome

The Windows workstation can read a signed-in Manager tab and explain its snapshot locally with Qwen and a compatible GGUF model. This is a separate distribution from the MCP server. Check the published version before rollout.

[Download the Windows x64 ZIP](https://github.com/weegienamja/sdwan-mcp-server/releases/latest/download/SD-WAN-Workstation-Windows-x64.zip) · [Install or upgrade](docs/WORKSTATION.md) · [Preview the sidebar](docs/assets/demarc-sidebar.png)

## Engineering and evaluation

The offline suite exercises MCP registration, scoped access, duplicate addresses across fabrics, stale snapshots, missing pages, expired sessions, rate limits and handover filtering. For a pilot, replay a known outage and a healthy control. Measure time to a defensible handover, missed sites, unsupported cause claims and Manager requests per case.

[Technical reference](docs/REFERENCE.md) · [Run the tests](docs/REFERENCE.md#running-tests) · [Contribute](docs/REFERENCE.md#contributing) · [Roadmap](docs/ROADMAP.md) · [Apache 2.0 licence](LICENSE)
