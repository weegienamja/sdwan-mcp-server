# Demarc enterprise review

> This review describes the pre-implementation baseline of 21 tools. The [enterprise MCP guide](../ENTERPRISE_MCP.md) documents the five subsequent additions, access boundaries, synthetic tests and remaining staging work.


12 December 2026 · Local source based on `b3c2f48` plus the working changes

**Build the incident timeline first.** A network engineer should be able to ask “What changed at site 200 between 13:00 and 13:30 UTC, which users could be affected, and what can we prove?” Demarc already has most of the collection and comparison code. The next release can make it usable from an authorised MCP client.

## Market comparison

This is a comparison of public documentation and local code. Competitor features are publisher claims. No competing servers were installed or load tested. Tool counts can vary by release and deployment settings.

| Product | What stands out | Implication for Demarc |
| --- | --- | --- |
| [CiscoDevNet Catalyst SD-WAN community MCP](https://github.com/CiscoDevNet/catalyst-sdwan-mcp-community) | The README advertises 39 tools. Its list covers OMP routes, BGP, BFD by TLOC, SLA classes, Cloud OnRamp, certificates and cluster status. | Add route and service evidence to explain why a reachable site still cannot use an application. |
| [waqasdaar Catalyst SD-WAN MCP](https://glama.ai/mcp/servers/waqasdaar/cisco-catalyst-sdwan-mcp) | The published README describes 121 tools in read-only mode and 163 with changes enabled. Coverage includes routing protocols, configuration groups, feature profiles and OpenAPI discovery. | Breadth is already competitive. Add version-aware capability detection and a small number of focused investigation tools. |
| [pcDamasceno Cisco SD-WAN MCP](https://glama.ai/mcp/servers/pcDamasceno/cisco-sdwan-mcp) | Includes degraded tunnel search, interface statistics, configuration group variables, profiles and optional human-approved actions. | Make degradation searchable across sites. Include the applicable threshold, observation window and surviving alternatives. |
| [CiscoDevNet multi-domain inventory](https://github.com/CiscoDevNet/Cisco-multidomain-inventory-community) | Combines SD-WAN, ACI, Meraki and Catalyst Center inventory. | A customer-approved mapping of circuit, site, service owner and business criticality can make an outage report actionable across teams. |
| [Cisco SD-WAN Manager AI Assistant](https://www.cisco.com/c/en/us/td/docs/routers/sdwan/26x-later/solution/cisco-catalyst-sd-wan-solution-overview/sdwan-manager-tools.html) | A native alternative. Cisco describes tunnel troubleshooting, likely causes and TAC workflows. On-premises AI Assistant requires cloud connectivity and cloud services. | Offer a demonstrable local workflow with no external AI dependency, customer-controlled retention and replayable evidence. |

## What ships together and what is separate

- [The MCP registry](../../src/cisco_vmanage_mcp/server.py) exposes 21 read-only tools. The public catalogue supplies schemas and refuses diagnostic calls. The embedded [AI console](../../src/cisco_vmanage_mcp/ai_providers.py) defines six tools separately. A feature in one interface may be unavailable in another.
- [The browser](../../src/cisco_vmanage_mcp/webapp.py) provides topology, retained snapshots, change planning, incident history and workflow previews. Its OIDC and tenant controls cover HTTP requests. Local stdio clients need an explicit authorisation design before they can access shared investigations.
- The existing running-config tool can return complete configuration text. Read access alone does not make the result suitable for every role or AI provider. Offer an enterprise tool profile that omits it by default and provides approved summaries or hashes instead.
- [Snapshot collection](../../src/cisco_vmanage_mcp/services/snapshots.py) and [topology collection](../../src/cisco_vmanage_mcp/services/connected_context.py) normally collect detail for up to 100 edges. A partial capture cannot verify a change. Pagination indicators are useful for detecting gaps, but they do not retrieve the remaining records. The project's documented live qualification is historical and covers a small environment.
- The revised tunnel tool can read [application-route statistics](https://developer.cisco.com/docs/sdwan/create-app-route-statistics-list/) on request. Confirm field names, units, time windows and endpoint privileges per Manager release. A sample is evidence about a path. Proving which path a particular application used requires additional flow and policy evidence.

## Recommended build order

The names and acceptance criteria below are proposals. All Manager operations stay read-only.

### 1. Incident timeline and comparison

Start with `vmanage_compare_snapshots` and `vmanage_incident_timeline`. Reuse the encrypted store and comparison service. Accept a fabric, site and UTC window, then order changes, reachability, control, BFD, path quality and alarm evidence by observation time. Return the source, capture time, missing intervals, supporting and conflicting evidence, and the next discriminating check. Label a configuration hash change as a change of content. Identifying the actor requires a separate audit record.

**Acceptance test** — Replay a policy change followed by a single-carrier brownout. Preserve both events and describe the causal link as unconfirmed. Omit the alarm feed and verify that the timeline identifies the gap. Replaying the same evidence must produce the same ordered facts.

### 2. Scale and authorisation

Use a fabric identifier in every cache key, snapshot, evidence reference and audit entry. Bind access to the verified operator and allowed site set. Start with a single-customer deployment. Share an inventory read within a capture, support endpoint-specific pagination, bound concurrency per Manager, honour backoff, and schedule resumable captures. Show counts for eligible, collected, failed and skipped edges. A summary should identify the age of its oldest source.

**Acceptance test** — Replay synthetic 100, 1,000 and 5,000-edge fabrics, including duplicate system IPs across fabrics, missing pages, rate limits and expired sessions. Require zero cross-fabric results and zero false complete reports. Record p50 and p95 latency, request counts, peak memory and evidence age. Run the same cases on customer-approved staging before claiming production capacity.

### 3. Application and route explanation

Add `vmanage_explain_path` for a source site, service VPN, destination prefix and application. Join available BGP and OMP route information, TLOCs, control policy, BFD state, application-route SLA classes and measurements. Report candidate paths, policy preference, measured degradation and any observed forwarding separately. Add a fleet search for branches with only one usable transport.

**Acceptance test** — Distinguish a missing route, a policy exclusion and sustained packet loss with all devices reachable. If flow evidence is absent, label actual forwarding unknown. Never infer downtime from packet loss alone.

### 4. Target-specific change evidence

Resolve configuration groups, feature profiles, template attachments and canary device identities. Bind a plan to the observed target set. Check expected outcomes per target, unaffected peers, loss of redundancy and rollback criteria. Current verification compares snapshot health and reachability. It cannot establish that an intended template was applied.

**Acceptance test** — Recover one site while another loses service. Reject a pass when a canary disappears, an unrelated device is substituted, an approval expires or an expected outcome lacks evidence.

### 5. NOC handover and service ownership

Connect customer-approved circuit and ownership records to the existing incident workspace. Produce a redacted ServiceNow or TAC evidence package with timestamps, device aliases, affected circuits, checks performed, remaining uncertainty and a suggested next owner. Keep delivery separate from preview and approval. Add certificate expiry, Manager cluster and controller redundancy checks for preventive work.

**Acceptance test** — Give the same incident to the NOC, a service manager and an external carrier. Each export must disclose only permitted fields. Repeated exports of the same facts should agree on timing and impact.

## How to measure a lead

Replay the same de-identified cases against Demarc, the team's current Manager workflow and the strongest available alternative. Include healthy controls, incomplete telemetry, multi-site failures and unrelated changes close in time. Have two engineers independently mark the affected sites, plausible causes and missing evidence before reviewing tool output.

Track time to a defensible handover, correct affected-site identification, unsupported cause claims, false change approvals, Manager calls per case and data leaving the environment. A useful initial target is a 30% reduction in median handover time with no false approvals or unauthorised data disclosure in the test set. Publish the case count, software versions, hardware, failures and raw timing distribution alongside any performance claim.
