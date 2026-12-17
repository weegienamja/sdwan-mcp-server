# WANCairn global dashboard

Use the global dashboard to answer “Which branches need attention, which Manager owns them and what does each edge report?” It runs as a read-only web application. You can use it without an MCP client, a local model or the sidebar.

## Try a fictional network

On Windows, extract the release ZIP and open **Preview Global.cmd**. With the Python package installed, run `vmanage-web --demo` or `python -m cisco_vmanage_mcp.webapp --demo`. Open [the dashboard](http://127.0.0.1:8765). Use Ctrl+C in the terminal to stop it.

1. The **Demo data** label identifies 36 fictional sites and 72 edges on three simulated Managers. The demo bypasses the live profile and uses no Manager credentials.
2. Select **Europe**, then **United Kingdom**. The table narrows to Glasgow and London. The map and totals retain the full regional context.
3. Open **Glasgow**. Compare BFD and control counts with the transport readings for each edge. Use the region link or browser Back to return.
4. In **Sites**, search for `101`. Vancouver, Glasgow and Mumbai share that ID and use overlapping IP addresses. The Manager alias keeps the three sites separate.
5. In **vManage**, select an instance to focus the overview. Choose **All vManage instances** to restore the global scope.

## Connect real Managers

**One trusted Manager.** Launch `vmanage-web` without a fabric profile. Configure the connection in Operations Canvas, then select **Global** or visit [/global](http://127.0.0.1:8765/global). This uses the current Canvas connection. When the inventory lacks a region or location, use a profile to supply it.

**Multiple Managers or restricted access.** Copy the [example profile](https://github.com/weegienamja/sdwan-mcp-server/blob/v3.1.0/deploy/demarc-fabrics.example.json) to a private directory. The Windows kit also includes `demarc-fabrics.example.json`. Edit the copy, replace both fictional hosts, review the grants and remove sample sites, circuits and policy intents that do not apply. Each fabric represents one Manager deployment. Give it a stable, unique alias and host/port combination. Configure up to 40 per process.

Make the username and password available to the process under the environment variable **names** in each entry. The sample uses `CORE_MANAGER_USER`, `CORE_MANAGER_PASSWORD`, `BRANCH_MANAGER_USER` and `BRANCH_MANAGER_PASSWORD`. Use read-only service accounts and an approved secret store. Keep secrets out of JSON, URLs and browser storage. Profile clients verify TLS. Set `ca_bundle` to a trusted CA file if needed.

In PowerShell, point the web process at the private copy and launch one of the following.

```powershell
$env:DEMARC_FABRICS_FILE = 'C:\ProgramData\WANCairn\config\regional-noc.json'
# Inside the extracted Windows kit
& '.\Start Global.cmd'
# Or, with the Python package installed in the active environment
vmanage-web
```

Open [the dashboard](http://127.0.0.1:8765). **vManage** shows each instance's last inventory result, observed time and mapped site count. The bundled example uses non-resolving hosts and cannot establish live connections. For Linux or macOS, export the same profile variable before running `vmanage-web`. Use `--port` to change the port. Restart after changing the profile or credentials.

### Site mapping

In each fabric's `sites` object, use the exact site ID as the key. For example, the following object describes one site.

```json
{
  "101": {
    "name": "Glasgow office",
    "region": "Europe",
    "city": "Glasgow",
    "country": "United Kingdom",
    "timezone": "Europe/London",
    "latitude": 55.8642,
    "longitude": -4.2518,
    "owner": "Network Operations",
    "criticality": "high",
    "services": ["voice", "erp"]
  }
}
```

- A configured site needs `region` and `owner`. Use the same regional key across Managers to group their sites. Use hyphens for spaces in profile keys, such as `Asia-Pacific`. Optional circuit records support provider, reference, transport colour and system IP.
- Supply both coordinates in decimal degrees or omit both. Profile coordinates take priority. Otherwise the map uses a single consistent valid inventory location. Conflicting or missing coordinates and inventory placeholders at 0°, 0° leave sites **Unmapped**. They remain in the directory, counts and filters. The application never geocodes an IP or city.
- Regions fall back to the edge inventory, then **Unassigned**. A configured, permitted site with no matching edge is **Unknown**. Give sites an explicit name for stable labelling.
- Click a marker to open a site. A numbered marker groups nearby sites and takes the most severe inventory status. Select it to zoom and choose from the list, including sites sharing coordinates. Drag to pan, use + and − or Ctrl+wheel to zoom, and use the crosshair to reset.

## Reading the evidence

| Site status | What the Manager inventory shows |
|---|---|
| Healthy | All reported edges are reachable with no reported adverse state. |
| Degraded | Some edges are unreachable or a reachable edge reports a warning or critical state. |
| Down | All observed WAN edges are explicitly unreachable in complete inventory. |
| Unknown | Inventory is incomplete, no edge is present or reachability or state is inconclusive. |

These are inventory indicators. A down site warrants investigation and a healthy site can still have poor application performance. Controllers are excluded. The overview reads inventory concurrently across Managers and refreshes roughly once a minute while the tab is active. **Refresh** bypasses the inventory cache. Automatic reads respect each profile's `refresh_seconds` (default 30). The header uses the oldest selected observation in browser local time.

A failed or timed-out Manager is marked **Offline**. Incomplete inventory is **Partial**. Site counts can understate coverage because an offline Manager contributes only its configured, permitted sites. Other instances keep their own results. Check the profile, credentials, CA and reachability at the server if an instance remains offline.

Opening a site requests fresh inventory before reading BFD, control and application-route evidence for up to eight edges per page. Incomplete inventory blocks those reads. A dash denotes unavailable data. **Other** counts sessions outside the up state. The table shows the maximum observed value of each metric per local colour across returned samples. It does not identify a specific flow, validate an SLA or compare history. Refresh the site page for new readings. Service and circuit labels come from the profile.

## Access and privacy

The default binding is loopback. In profile mode the web service exposes only the global dashboard, static files, health probes and read-only dashboard APIs. The single-Manager Canvas and setup APIs are unavailable. `allowed_sites` and `allowed_regions` intersect on the server. Region grants require mapped sites. The browser's filters narrow the visible results further.

All users reaching one web process share that profile's scope. Run separate processes and credentials for different grants. For enterprise deployments, follow the [browser deployment guide](https://github.com/weegienamja/sdwan-mcp-server/blob/v3.1.0/docs/ENTERPRISE_DEPLOYMENT.md) and ensure the OIDC tenant matches the profile. Treat coordinates, owner names, system IPs, site URLs, search history and screenshots as sensitive. The Edge sidebar continues to use the active tab's sign-in separately.

The base map is bundled locally. It uses simplified [Natural Earth 1:50m country boundaries](https://www.naturalearthdata.com/downloads/50m-cultural-vectors/50m-admin-0-countries/) in the [public domain](https://www.naturalearthdata.com/about/terms-of-use/). The dashboard makes no third-party map, tile or geocoding requests. Boundaries are illustrative.
