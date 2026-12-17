// Equirectangular projection. All geography and interactions stay in this browser.
const ns = "http://www.w3.org/2000/svg";
const svg = (tag, attrs) => {
  const el = document.createElementNS(ns, tag);
  for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
  return el;
};
const project = p => [(180 + p.lon) * 3, (90 - p.lat) * 3];
const severity = ["healthy", "unknown", "degraded", "down"];
const clamp = (x, low, high) => Math.max(low, Math.min(x, high));
let shapes;

export function worldMap(sites, open, focus, siteUrl) {
  const wrap = document.createElement("section");
  wrap.className = "world";
  wrap.setAttribute("aria-label", "Site map");
  const map = svg("svg", {class: "geography", "aria-hidden": "true"});
  const surface = svg("g", {});
  const countries = svg("g", {"fill-rule": "evenodd"});
  for (let x = 0; x <= 1080; x += 90)
    surface.append(svg("path", {d: "M" + x + " 0v540"}));
  for (let y = 0; y <= 540; y += 90)
    surface.append(svg("path", {d: "M0 " + y + "h1080"}));
  surface.append(countries);
  map.append(surface);
  const pins = document.createElement("div");
  pins.className = "pins";
  const tools = document.createElement("div");
  tools.className = "map-tools";
  const list = document.createElement("div");
  list.className = "cluster-list";
  list.hidden = true;
  wrap.append(map, pins, tools, list);
  const points = sites.filter(s => s.position).map(s => ({s, xy: project(s.position)}));
  const tip = document.createElement("div");
  tip.className = "map-tip";
  tip.hidden = true;
  wrap.append(tip);
  const note = document.createElement("span");
  note.className = "map-note";
  note.textContent = points.length ? "Natural Earth" : "No coordinates in this selection";
  wrap.append(note);
  shapes ??= fetch("/assets/world.json").then(res => res.json());
  shapes.then(paths => {
    for (const d of paths) countries.append(svg("path", {d}));
  }).catch(() => {
    note.textContent = "Map unavailable";
    shapes = undefined;
  });

  let width, height, min, scale, cx, cy, drag, saved;
  wrap.viewport = () => scale && {cx,cy,scale};
  wrap.restore = view => { saved = view; };
  function fit(group = focus ? points : []) {
    const xs = group.map(p => p.xy[0]);
    const ys = group.map(p => p.xy[1]);
    // Include polar sites even when the initial extent trims unoccupied ocean.
    const bounds = (values, lo, hi) => values.reduce(([a,b], v) => [Math.min(v,a),Math.max(v,b)], [lo,hi]);
    const [x1,x2] = bounds(xs, group.length ? Infinity : 0, group.length ? -Infinity : 1080);
    const [y1,y2] = group.length ? bounds(ys, Infinity, -Infinity)
      : bounds(points.map(p => p.xy[1]), 31, 437);
    cx = (x1 + x2) / 2;
    cy = (y1 + y2) / 2;
    scale = Math.max(min, Math.min((width-48) / Math.max(1, x2-x1),
      (height-48) / Math.max(1, y2-y1), min * (group.length === 1 ? 7 : 32)));
    draw();
  }

  function zoom(by, x = width / 2, y = height / 2) {
    const next = clamp(scale * by, min, min * 32);
    cx += (x - width / 2) * (1 / scale - 1 / next);
    cy += (y - height / 2) * (1 / scale - 1 / next);
    scale = next;
    draw();
  }
  function control(label, text, action) {
    const button = document.createElement("button");
    button.setAttribute("aria-label", label);
    button.title = label;
    button.textContent = text;
    button.onclick = action;
    tools.append(button);
  }
  control("Zoom in", "+", () => zoom(1.7));
  control("Zoom out", "−", () => zoom(1 / 1.7));
  control("Reset map", "⌖", () => fit());

  function choose(group) {
    if (group.length === 1) return open(group[0].s);
    fit(group);
    list.replaceChildren();
    const close = document.createElement("button");
    close.textContent = "Close ×";
    close.onclick = () => { list.hidden = true; };
    list.append(close);
    let shown = 0;
    function more() {
      for (const {s} of group.slice(shown, shown + 50)) {
        const item = document.createElement("a");
        item.href = siteUrl(s);
        item.textContent = s.name + " · " + s.manager + " / " + s.id;
        list.append(item);
      }
      shown += 50;
      if (shown < group.length) {
        const button = document.createElement("button");
        button.textContent = "Show more";
        button.onclick = () => { button.remove(); more(); };
        list.append(button);
      }
    }
    more();
    list.hidden = false;
    list.scrollTop = 0;
    close.focus({preventScroll: true});
  }

  function draw() {
    cx = clamp(cx, 0, 1080);
    cy = clamp(cy, 0, 540);
    const ox = width / 2 - cx * scale;
    const oy = height / 2 - cy * scale;
    surface.setAttribute("transform", "translate(" + ox + " " + oy + ") scale(" + scale + ")");
    pins.replaceChildren();
    list.hidden = tip.hidden = true;
    // A spatial grid bounds neighbour checks even on dense deployments.
    const grid = new Map();
    const groups = [];
    const step = 29;
    for (const p of points) {
      const x = p.xy[0] * scale + ox, y = p.xy[1] * scale + oy;
      if (x < 0 || x > width || y < 0 || y > height) continue;
      const col = Math.floor(x / step), row = Math.floor(y / step);
      let hit;
      for (let i = col-1; i <= col+1 && !hit; i++)
        for (let j = row-1; j <= row+1 && !hit; j++)
          hit = grid.get(i + "," + j)?.find(g => Math.hypot(g.x-x, g.y-y) < step);
      if (hit) hit.items.push(p);
      else {
        const group = {x, y, items: [p]};
        const key = col + "," + row;
        if (!grid.has(key)) grid.set(key, []);
        grid.get(key).push(group);
        groups.push(group);
      }
    }
    for (const {x, y, items} of groups) {
      const {s} = items[0];
      const count = items.length;
      const rank = items.reduce((n, p) => Math.max(n, severity.indexOf(p.s.status)), 0);
      const pin = document.createElement("button");
      pin.className = "pin " + severity[rank] + (count > 1 ? " cluster" : "");
      pin.style.left = x + "px";
      pin.style.top = y + "px";
      if (count > 1) pin.textContent = count > 999 ? "999+" : count;
      const label = count === 1 ? s.name + " · " + s.manager + " / " + s.id + " · " + s.status
        : count + " sites · " + items.slice(0, 3).map(p => p.s.name).join(", ") + (count > 3 ? "…" : "");
      pin.setAttribute("aria-label", label);
      pin.onfocus = pin.onpointerenter = () => {
        tip.textContent = label;
        tip.hidden = false;
        tip.style.left = clamp(x-tip.offsetWidth/2, 6, width-tip.offsetWidth-6) + "px";
        tip.style.top = (y < 60 ? y+19 : y-19-tip.offsetHeight) + "px";
      };
      pin.onblur = pin.onpointerleave = () => { tip.hidden = true; };
      pin.onclick = () => choose(items);
      pins.append(pin);
    }
  }

  map.onpointerdown = e => {
    map.setPointerCapture(e.pointerId);
    drag = {x: e.clientX, y: e.clientY, cx, cy};
  };
  let frame;
  map.onpointermove = e => {
    if (!drag || !map.hasPointerCapture(e.pointerId)) return;
    cx = drag.cx - (e.clientX - drag.x) / scale;
    cy = drag.cy - (e.clientY - drag.y) / scale;
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(draw);
  };
  map.onlostpointercapture = () => { drag = null; };
  map.addEventListener("wheel", e => {
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    zoom(e.deltaY < 0 ? 1.25 : 0.8, e.offsetX, e.offsetY);
  }, {passive: false});
  const observer = new ResizeObserver(() => {
    if (!wrap.isConnected || !wrap.clientWidth) return;
    width = wrap.clientWidth;
    height = wrap.clientHeight;
    min = Math.min((width-48)/1080, (height-48)/540);
    if (saved) {
      ({cx,cy,scale} = saved);
      saved = undefined;
      draw();
    } else fit();
  });
  observer.observe(wrap);
  wrap.dispose = () => { cancelAnimationFrame(frame); observer.disconnect(); };
  return wrap;
}
