import {worldMap} from "./world-map.js";

const missingValue = "\u2013";
const $ = id => document.getElementById(id);
function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children);
  return node;
}
const div = (cls, ...children) => el("div", cls, ...children);
const span = (cls, text) => el("span", cls, text);
const muted = text => span("muted", text);
const icons = {
  globe: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M2 12h20M12 2q-9 10 0 20 9-10 0-20",
  sites: "M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0M15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  managers: "M3 3h18v7H3zM3 14h18v7H3zM7 6.5h1M7 17.5h1",
  refresh: "M20 10a8 8 0 1 0-1 7M20 4v6h-6",
  menu: "M3 5h18M3 12h18M3 19h18",
  arrow: "M5 12h14m-6-6 6 6-6 6",
  back: "M19 12H5m6-6-6 6 6 6",
  right: "M9 6l6 6-6 6",
  alert: "M12 8v5m0 3v.3M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0",
};
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", icons[name]);
  svg.append(path);
  return svg;
}
function link(url, cls, ...content) {
  const a = el("a", cls, ...content);
  a.href = url;
  return a;
}
function button(label, action) {
  const b = el("button", "action", label);
  b.onclick = action;
  return b;
}
function select(label, options, value, change) {
  const control = el("select");
  control.setAttribute("aria-label", label);
  for (const [key, name] of options) control.add(new Option(name, key));
  control.value = value;
  control.onchange = () => change(control.value);
  return control;
}
const stamp = time => time ? new Date(time * 1000).toLocaleTimeString([], {hour12: false}) : missingValue;
const label = region => region.replaceAll("-", " ");
const states = ["down", "degraded", "unknown", "healthy"];
const labels = {healthy: "Healthy", degraded: "Degraded", down: "Down", unknown: "Unknown",
  online: "Online", partial: "Partial", offline: "Offline"};
const badge = status => span("badge " + status, labels[status]);
const rank = site => states.indexOf(site.status);
const compare = (a,b) => rank(a)-rank(b) || a.name.localeCompare(b.name);
const count = (items, status) => items.filter(s => s.status === status).length;
const sum = rows => rows.reduce((n, s) => n + s.edges, 0);
const groupBy = (rows, key) => {
  const groups = new Map();
  for (const row of rows) {
    if (!groups.has(row[key])) groups.set(row[key], []);
    groups.get(row[key]).push(row);
  }
  return [...groups].sort(([a], [b]) => a.localeCompare(b));
};
function page(name, params = {}) {
  const query = new URLSearchParams(Object.entries(params).filter(([,v]) => v !== "" && v != null));
  return "#" + name + (query.size ? "?" + query : "");
}
function route() {
  const [path, search] = location.hash.slice(1).split("?");
  const query = new URLSearchParams(search);
  const get = key => query.get(key) || "";
  return {
    view: ["region","site","managers","sites"].includes(path) ? path : "overview",
    manager: get("manager"), region: get("region"), site: get("site"), status: get("status"),
    country: get("country"), offset: Number(get("offset")) || 0, search: get("search"),
  };
}
const siteUrl = s => page("site", {manager: s.manager, site: s.id});
const regionUrl = (region, manager) => page("region", {region, manager});
let data, map, sequence = 0, busy = false, previousHash, loadedAt = 0;
function frame(r, all, current) {
  const nav = $("navigation");
  nav.replaceChildren();
  function item(url, name, active, symbol, number) {
    const a = link(url, "nav-item", symbol ? icon(symbol) : span("bullet", ""), name);
    if (number !== undefined) a.append(span("number", String(number)));
    if (active) a.setAttribute("aria-current", "page");
    nav.append(a);
  }
  const manager = ["site", "managers"].includes(r.view) ? "" : r.manager;
  item(page("overview", {manager}), "Overview", r.view === "overview", "globe");
  item(page("sites", {manager}), "Sites", ["sites","site"].includes(r.view), "sites");
  item("#managers", "vManage", r.view === "managers", "managers");
  nav.append(el("h3", "", "Regions"));
  for (const [region, sites] of groupBy(all, "region"))
    item(regionUrl(region, manager), label(region), r.view === "region" && region === r.region, null, sites.length);
  const crumb = $("crumb");
  crumb.replaceChildren(link("#overview", "", "Network"));
  if (current) crumb.append(icon("right"), link(regionUrl(current.region, ""), "", label(current.region)));
  crumb.append(icon("right"), span("", current?.name || ({region: label(r.region), site:"Site",
    sites:"Sites", overview:"Overview", managers:"vManage"})[r.view]));
  $("demo").hidden = !data.demo;
  $("canvas").hidden = !data.canvas;
  $("version").textContent = "v" + data.version + "  ·  Read-only";
  $("notice").replaceChildren();
  const failed = data.managers.filter(m => m.state !== "online" && (!r.manager || m.id === r.manager));
  if (failed.length) $("notice").append(link("#managers", "", failed.map(m => m.id + " " + m.state).join(", ") +
    ". Inventory is incomplete. Review vManage connections →"));
}
function title(name, ...controls) {
  document.title = name + " | WANCairn";
  $("title").replaceChildren(el("h1", "", name), div("controls", ...controls));
}
function managerPicker(r) {
  return select("vManage instance", [["","All vManage instances"], ...data.managers.map(m => [m.id, m.id])],
    r.manager, manager => {
      location.hash = page(r.view, {manager, region:r.region});
    });
}
function metrics(sites, r) {
  const box = div("metrics");
  for (const [status, name, value] of [
    ["", "Total sites", sites.length], ["healthy","Healthy",count(sites,"healthy")],
    ["degraded","Degraded",count(sites,"degraded")], ["down","Down",count(sites,"down")],
    ["unknown","Unknown",count(sites,"unknown")], ["edges","WAN edges",sum(sites)]
  ]) {
    const url = page(r.view === "region" ? "region" : "sites",
      {manager:r.manager, region:r.region, status: status === "edges" ? "" : status});
    const metric = link(url, "metric", span(status && status !== "edges" ? "badge " + status : "", name),
      el("strong", "", value.toLocaleString()));
    box.append(metric);
  }
  return box;
}
function geography(sites, focus) {
  map = worldMap(sites, s => { location.hash = siteUrl(s); }, focus, siteUrl);
  return map;
}
function mapPanel(sites, r) {
  const missing = sites.filter(s => !s.position).length;
  const strip = div("map-strip", ...["healthy","degraded","down","unknown"].map(badge));
  if (missing) strip.append(link(page(r.view === "region" ? "region" : "sites",
    {manager: r.manager, region:r.region, status: "unmapped"}), "", missing + " unmapped"));
  return div("map-panel", geography(sites, r.view === "region" || !!r.manager), strip);
}
function attention(sites, r) {
  const issues = sites.filter(s => s.status !== "healthy").sort(compare);
  const header = div("section-head", el("h2", "", "Needs attention"), span("number", String(issues.length)));
  const panel = div("attention", header);
  if (!issues.length) panel.append(div("empty", sites.length ? "No site issues in inventory." : "No sites in scope."));
  for (const s of issues.slice(0, 6)) {
    panel.append(link(siteUrl(s), "issue", span("symbol " + s.status, icon("alert")),
      div("issue-name", el("strong", "", s.name), muted(r.view === "region" ? s.manager : label(s.region))),
      span("severity " + s.status, labels[s.status]), icon("right")));
  }
  if (issues.length > 6)
    panel.append(link(page(r.view === "region" ? "region" : "sites",
      {manager:r.manager, region:r.region, status:"attention"}), "more", "View all issues", icon("arrow")));
  if (r.view === "region" && issues.length < 5) {
    const groups = groupBy(sites, "country").filter(([name]) => name);
    const section = div("countries");
    if (groups.length) section.append(div("section-head", el("h2","","Sites by country")));
    for (const [country, group] of groups.sort((a,b) => b[1].length - a[1].length)) {
      const a = link(page("region", {region:r.region,manager:r.manager,country}),
        "country", span("", country), distribution(group), span("number", String(group.length)));
      section.append(a);
    }
    panel.append(section);
  }
  return panel;
}
function table(headers, rows) {
  const numeric = headers.map(h => ["ID","Sites","Edges","WAN edges","Healthy","Degraded","Down","Unknown",
    "Mapped","Latency","Jitter","Loss","BFD up / other","Control up / other"].includes(h) ? "numeric" : "");
  const tr = el("tr", "", ...headers.map((h,i) => el("th", numeric[i], h)));
  const body = el("tbody");
  for (const cells of rows) {
    const row = el("tr", "", ...cells.map((cell,i) => el("td", numeric[i], cell)));
    const target = row.querySelector("a");
    if (target) {
      row.className = "clickable";
      row.onclick = e => { if (!e.target.closest("a")) target.click(); };
    }
    body.append(row);
  }
  return div("scroll", el("table", "", el("thead", "", tr), body));
}
function distribution(sites) {
  const bar = div("bar");
  for (const status of ["healthy","degraded","down","unknown"]) {
    const n = count(sites, status);
    if (!n) continue;
    const block = span(status, "");
    block.style.flex = String(n);
    block.title = n + " " + status;
    bar.append(block);
  }
  return bar;
}
function regions(sites, manager) {
  const rows = groupBy(sites, "region").map(([name, group]) => [
    link(regionUrl(name, manager), "cell-link", label(name)), group.length, sum(group),
    distribution(group), ...["healthy","degraded","down","unknown"].map(state => count(group, state)), icon("right")
  ]);
  return div("block", div("section-head", el("h2", "", "Regional health"),
    link(page("sites", {manager}), "more", "All sites", icon("arrow"))),
    table(["Region","Sites","Edges","Site health","Healthy","Degraded","Down","Unknown",""], rows));
}
function managers() {
  title("vManage instances");
  const rows = data.managers.map(m => [
    link(page("overview", {manager:m.id}), "cell-link", m.id), badge(m.state), stamp(m.observed),
    m.sites.length, sum(m.sites), m.sites.filter(s => s.position).length, icon("right")
  ]);
  return div("block", table(["Instance","Inventory","Observed","Sites","WAN edges","Mapped",""], rows),
    el("p", "hint", "Each instance uses its own site permissions. Offline totals include only configured sites."));
}
function pager(start, size, total, go) {
  const prev = button("Previous", () => go(start-size));
  const next = button("Next", () => go(start+size));
  prev.disabled = start <= 0;
  next.disabled = start+size >= total;
  return div("pager", muted((total ? start+1 : 0) + "–" + Math.min(total,start+size) + " of " + total), prev, next);
}
function directory(sites, r) {
  const host = div("block");
  const body = div("");
  let start = Math.max(0,r.offset);
  const search = el("input");
  search.type = "search";
  search.placeholder = "Find a site, ID or owner";
  search.setAttribute("aria-label", "Search sites");
  search.value = r.search;
  search.oninput = () => update(true);
  const filter = select("Site health", [["","All statuses"],["attention","Needs attention"],
    ...states.map(k => [k,labels[k]]),["unmapped","Unmapped"]], r.status, () => update(true));
  const countries = groupBy(sites, "country").filter(([c]) => c).map(([c]) => [c,c]);
  const country = select("Country", [["","All countries"],...countries], r.country, () => update(true));
  const heading = el("h2", "", "Sites");
  const controls = div("controls", search, country, filter);
  host.append(div("section-head", heading, controls), body);
  function update(reset) {
    if (reset) start = 0;
    const q = search.value.trim().toLowerCase(), state = filter.value;
    const matches = sites.filter(s => (!country.value || s.country === country.value) &&
      (!state || s.status === state || (state === "attention" && s.status !== "healthy") ||
        (state === "unmapped" && !s.position)) &&
      (!q || [s.id,s.name,s.manager,s.owner,s.region,s.city,s.country].join(" ").toLowerCase().includes(q))).sort(compare);
    if (start >= matches.length || !Number.isSafeInteger(start)) start = 0;
    const url = page(r.view, {region:r.region,manager:r.manager,search:search.value,status:state,
      country:country.value,offset:start || ""});
    history.replaceState(null,"",url);
    heading.textContent = "Sites (" + matches.length + ")";
    const rows = matches.slice(start, start+15).map(s => [
      link(siteUrl(s), "cell-link", s.name), s.id, badge(s.status), label(s.region),
      s.country || missingValue, s.manager, s.edges, s.position ? "Mapped" : "Unmapped", icon("right")
    ]);
    body.replaceChildren(rows.length ? table(["Site","ID","Status","Region","Country","vManage","Edges","Map",""],rows)
      : div("empty","No sites match this selection."));
    if (matches.length > 15) body.append(pager(start, 15, matches.length, next => { start=next; update(false); }));
  }
  update(false);
  return host;
}

function info(name, value) {
  return div("field", muted(name), el("strong", "", value || missingValue));
}
function siteSummary(s, details) {
  title(s.name, badge(s.status), link(regionUrl(s.region,""),"action",icon("back"),label(s.region)));
  const place = [...new Set([s.city,s.country].filter(Boolean))].join(", ");
  const fields = div("fields",
    info("vManage", s.manager), info("Site ID", s.id), info("Location", place),
    info("Owner", s.owner), info("Criticality", s.criticality), info("WAN edges", String(s.edges)),
    info("Position source", s.position?.source), info("Time zone", details?.timezone),
    info("Services", details?.services.join(", ")));
  return div("site-summary", fields, geography([s], true));
}
function deviceTable(details) {
  const {devices, site:s, offset, pageSize, circuits} = details;
  const sessions = values => values && values[0] != null ? values.join(" / ") : missingValue;
  const rows = devices.map(d => [d.hostname, d.ip, d.version || missingValue, badge(d.status),
    sessions(d.evidence?.bfd), sessions(d.evidence?.control),
    d.evidence ? (d.evidence.partial ? "Partial" : stamp(d.evidence.observed)) : "Unavailable"]);
  const block = div("block", div("section-head", el("h2", "", "WAN edges"), muted("Inventory at " + stamp(details.observed))));
  block.append(rows.length ? table(["Device","System IP","Version","Inventory","BFD up / other","Control up / other","Evidence"], rows)
    : div("empty", "No edges found for this configured site."));
  if (s.edges > pageSize) block.append(pager(offset, pageSize, s.edges,
    next => { location.hash = siteUrl(s) + "&offset=" + next; }));
  const unit = (value, suffix) => value == null ? missingValue : value + suffix;
  const paths = devices.flatMap(d => Object.entries(d.evidence?.paths || {}).map(([color,p]) =>
    [d.hostname, color, unit(p.latency_ms," ms"), unit(p.jitter_ms," ms"), unit(p.loss_percent,"%")]));
  block.append(el("h2","","Transport measurements"), muted("Highest observed value per local colour on this page"),
    paths.length ? table(["Device","Local colour","Latency","Jitter","Loss"],paths) : div("empty","No path measurements available."));
  if (circuits.length) block.append(el("h2","","Provisioned circuits"),
    table(["Reference","Provider","Colour","System IP"],circuits.map(c => [c.reference,c.provider,c.color,c.system_ip || missingValue])));
  return block;
}
async function read(url) {
  const response = await fetch(url, {cache:"no-store",signal:AbortSignal.timeout(50000)});
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "Access unavailable.");
  return payload;
}
async function render(id) {
  const r = route();
  const all = data.managers.filter(m => !r.manager || r.view === "site" || m.id === r.manager).flatMap(m => m.sites);
  const current = all.find(s => s.manager === r.manager && s.id === r.site);
  frame(r, all, current);
  const sites = r.view === "region" ? all.filter(s => s.region === r.region) : all;
  const root = $("content");
  const viewport = previousHash === location.hash ? map?.viewport?.() : null;
  map?.dispose();
  root.replaceChildren();
  if (r.view === "site") {
    if (!current) {
      title("Site unavailable");
      root.append(link("#overview", "more", "Return to overview"));
      return;
    }
    root.append(siteSummary(current), div("empty","Checking site inventory and sessions…"));
    try {
      const details = await read("/api/v1/global/site?" + new URLSearchParams({
        manager:r.manager, site:r.site, offset:String(r.offset)
      }));
      if (id !== sequence) return;
      map.dispose();
      root.replaceChildren(siteSummary(details.site,details), deviceTable(details));
    } catch (error) {
      if (id === sequence) root.lastChild.replaceChildren(error.message, " ", button("Retry", () => load(true)));
    }
  } else if (r.view === "managers") {
    root.append(managers());
  } else {
    title(r.view === "region" ? label(r.region) : r.view === "overview" ? "Global infrastructure" : "Site directory",
      managerPicker(r));
    if (r.view !== "sites") {
      root.append(metrics(sites,r), div("panels", mapPanel(sites,r), attention(sites,r)));
    }
    if (viewport && r.view !== "sites") map.restore(viewport);
    root.append(r.view === "overview" ? regions(sites,r.manager) : directory(sites,r));
    if (r.view === "region" && (r.status || r.country) && previousHash !== location.hash)
      root.lastChild.scrollIntoView({block:"nearest"});
  }
}
async function load(refresh = false, navigate = false) {
  const id = ++sequence;
  busy = true;
  $("refresh").disabled = true;
  $("time").textContent = "Updating…";
  try {
    if (!data || !navigate || Date.now() - loadedAt >= 60000) {
      const fresh = await read("/api/v1/global" + (refresh ? "?refresh=1" : ""));
      if (id !== sequence) return;
      data = fresh;
      loadedAt = Date.now();
    }
    await render(id);
    if (id !== sequence) return;
    const observations = data.managers.filter(m => m.observed && (!route().manager || route().manager === m.id)).map(m => m.observed);
    $("time").textContent = observations.length ? "Inventory " + stamp(Math.min(...observations)) : "No inventory";
    previousHash = location.hash;
  } catch (err) {
    if (id !== sequence) return;
    data = null;
    map?.dispose();
    $("content").replaceChildren();
    $("title").replaceChildren();
    $("time").textContent = "Unavailable";
    $("notice").replaceChildren(err.message, " ", button("Retry", () => load(true)));
    if (err.message.includes("Operations Canvas")) $("canvas").hidden = false;
  } finally {
    if (id === sequence) {
      busy = false;
      $("refresh").disabled = false;
    }
  }
}
function menu(open) {
  $("menu").setAttribute("aria-expanded", String(open));
  $("rail").classList.toggle("open", open);
}
document.querySelector(".skip").onclick = e => { e.preventDefault(); $("main").focus(); };
$("refresh").append(icon("refresh"), span("", "Refresh"));
$("refresh").onclick = () => load(true);
$("menu").append(icon("menu"));
$("menu").onclick = () => menu(!$("rail").classList.contains("open"));
$("navigation").onclick = () => menu(false);
document.addEventListener("keydown", e => { if (e.key === "Escape") menu(false); });
window.addEventListener("hashchange", () => {

  menu(false);
  window.scrollTo(0,0);
  load(false,true);
});
setInterval(() => {
  if (!busy && !document.hidden && !document.activeElement.closest("input,select,.world") &&
      ["overview","region","managers","sites"].includes(route().view)) load();
}, 60000);
load();
