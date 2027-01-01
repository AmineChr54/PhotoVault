"use strict";
/* A world map of photos that needs no internet and no library.

   const map = new PhotoMap(box, { points, outline, thumbUrl, onOpen });
     box       an element with a size; the map fills it
     points    [[file id, lat, lon, place name], ...], best preview first (newest first)
     outline   the parsed data_geo/outline.json.gz
     thumbUrl  id => picture address
     onOpen    ids => show these photos
   map.setPoints(points), map.fit() and map.destroy() do what they say.

   Positions are kept as x, y from 0 to 1 on a Mercator world, 256 * 2^zoom pixels wide. All colours come from the page's
   --bg, --raised, --line, --text, --dim and --accent. */
const PhotoMap = (() => {
  const MAX = 14, SPACE = 64, MOVE = 280, NEAR = 11;  // deepest zoom, px between previews, ms, zoom for a single place
  const GONE = 85.0511;
  const px = z => 256 * 2 ** z;
  const ease = t => 1 - (1 - t) ** 3;
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const toX = lon => lon / 360 + .5;
  const toY = lat => .5 - Math.asinh(Math.tan(clamp(lat, -GONE, GONE) * Math.PI / 180)) / (2 * Math.PI);
  const CSS = `
.pmap { position: relative; width: 100%; height: 100%; overflow: hidden; background: var(--bg); touch-action: none; cursor: grab;
  user-select: none; }
.pmap.drag, .pmap.drag * { cursor: grabbing; }
.pmap canvas { position: absolute; inset: 0; width: 100%; height: 100%; }
.pmap .pin { position: absolute; left: 0; top: 0; padding: 0; border: 0; width: var(--s); height: var(--s); margin: calc(-7px - var(--s)) 0 0 calc(var(--s) / -2);
  background: var(--bg); border-radius: 10px; cursor: pointer; outline: 1px solid var(--line); will-change: transform; }
.pmap .pin, .pmap .pin:active { scale: none; transition: none; } .pmap .pin span { transition: scale .3s; } .pmap .pin:active span { scale: .93; }  /* a scaled pin would jump: its place is a transform */
.pmap .pin::before { content: ""; position: absolute; left: 50%; bottom: -5px; width: 12px; height: 12px; margin-left: -6px; background: var(--bg);
  border: solid var(--line); border-width: 0 1px 1px 0; transform: rotate(45deg); }
.pmap .pin span { position: absolute; inset: 0; border: 3px solid var(--bg); border-radius: 10px; background: var(--raised); overflow: hidden; }
.pmap .pin img { width: 100%; height: 100%; object-fit: cover; display: block; border-radius: 7px; }
.pmap .pin b { position: absolute; top: -8px; right: -8px; min-width: 22px; padding: 0 6px; box-sizing: border-box; border-radius: 11px;
  background: var(--accent); color: var(--bg); font-family: inherit; font-size: 12px; line-height: 20px; font-weight: 600;
  text-align: center; font-variant-numeric: tabular-nums; border: 1px solid var(--bg); }
.pmap .pin:hover, .pmap .pin:focus-visible { outline: 2px solid var(--accent); outline-offset: 0; }
.pmap .tools { position: absolute; right: 22px; top: 84px; display: flex; flex-direction: column; border: 1px solid var(--line); border-radius: 9px;
  overflow: hidden; background: var(--bg); z-index: 100000; }
.pmap .tools button { width: 36px; height: 36px; padding: 0; border: 0; background: none; color: var(--text); cursor: pointer; display: grid; place-items: center; }
.pmap .tools button + button { border-top: 1px solid var(--line); }
.pmap .tools button:hover { background: var(--raised); }
.pmap .tools button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.pmap .tools svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; }
.pmap .credit { position: absolute; right: 6px; bottom: 6px; padding: 1px 6px; border-radius: 5px; font-size: 11px; color: var(--dim); background: var(--bg); pointer-events: none; }
.pmap .sum { position: absolute; left: 22px; bottom: 24px; padding: 9px 18px; border-radius: 99px; background: color-mix(in srgb, var(--accent) 34%, var(--raised)); color: var(--text); pointer-events: none; z-index: 1; }
.pmap .sum[hidden] { display: none; }
.pmap:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }`;

  /* Where the photos were taken: marks the pieces of land with a photo on them, and says how many towns and countries it were. */
  function inside(xy, x, y) {
    let odd = false;
    for (let i = 0, j = xy.length - 2; i < xy.length; j = i, i += 2)
      if (xy[i + 1] > y !== xy[j + 1] > y && x < (xy[j] - xy[i]) * (y - xy[i + 1]) / (xy[j + 1] - xy[i + 1]) + xy[i]) odd = !odd;
    return odd;
  }
  function visits(points, land) {
    const spots = new Map(), towns = new Map(), countries = new Set();
    for (const [, lat, lon, name] of points) {
      const x = toX(lon), y = toY(lat), cut = name ? name.lastIndexOf(", ") : -1;
      spots.set(`${Math.round(x * 2e4)},${Math.round(y * 2e4)}`, [x, y]);  // one for every two kilometres is enough
      if (name) countries.add(name.slice(cut + 1).trim());
      if (name && !towns.has(name)) towns.set(name, [cut < 0 ? name : name.slice(0, cut), x, y]);
    }
    for (const r of land) r.been = false;
    for (const [x, y] of spots.values())  // the smallest one around it: a country inside another one comes last
      for (let i = land.length - 1; i >= 0; i--) {
        const r = land[i];
        if (r.hole || x < r.x0 || x > r.x1 || y < r.y0 || y > r.y1 || !inside(r.xy, x, y)) continue;
        r.been = true; break;
      }
    return { towns, countries: countries.size };
  }

  /* Clusters are made once for every whole zoom step, from the deepest up, each step out of the one below. So a cluster
     always splits into exactly the ones it was made of. A cluster that stays the same is the same object. */
  function cluster(points) {
    let nodes = points.map((p, i) => {
      const x = toX(p[2]), y = toY(p[1]);
      return { x, y, n: 1, first: i, x0: x, x1: x, y0: y, y1: y, kids: null, up: null, level: MAX + 1 };
    });
    const levels = [];
    for (let z = MAX; z >= 0; z--) {
      const r = SPACE / px(z), grid = new Map(), next = [], used = new Set();
      const key = (a, b) => a * 67108864 + b;
      for (const n of nodes) {
        const k = key(Math.floor(n.x / r), Math.floor(n.y / r)), cell = grid.get(k);
        if (cell) cell.push(n); else grid.set(k, [n]);
      }
      for (const n of [...nodes].sort((a, b) => b.n - a.n || a.first - b.first)) {
        if (used.has(n)) continue;
        used.add(n);
        const kids = [n], cx = Math.floor(n.x / r), cy = Math.floor(n.y / r);
        for (let a = cx - 1; a <= cx + 1; a++) for (let b = cy - 1; b <= cy + 1; b++) for (const o of grid.get(key(a, b)) || [])
          if (!used.has(o) && (o.x - n.x) ** 2 + (o.y - n.y) ** 2 < r * r) { used.add(o); kids.push(o); }
        if (kids.length === 1) { next.push(n); continue; }
        const c = { x: 0, y: 0, n: 0, first: Infinity, x0: 1, x1: 0, y0: 1, y1: 0, kids, up: null, level: z };
        for (const k of kids) {
          k.up = c; c.n += k.n; c.x += k.x * k.n; c.y += k.y * k.n; c.first = Math.min(c.first, k.first);
          c.x0 = Math.min(c.x0, k.x0); c.x1 = Math.max(c.x1, k.x1); c.y0 = Math.min(c.y0, k.y0); c.y1 = Math.max(c.y1, k.y1);
        }
        c.x /= c.n; c.y /= c.n; next.push(c);
      }
      levels[z] = nodes = next;
    }
    return levels;
  }
  function members(node, out = []) {
    if (node.kids) for (const k of node.kids) members(k, out); else out.push(node.first);
    return out;
  }

  /* The outline as rings of x, y pairs, thinned out per zoom step to what can be seen there. */
  function decode(rings, scale) {
    return rings.map(r => {
      const xy = new Float64Array(r.length); let x = 0, y = 0, x0 = 1, x1 = 0, y0 = 1, y1 = 0, area = 0;
      for (let i = 0; i < r.length; i += 2) {
        x += r[i]; y += r[i + 1];
        const a = xy[i] = toX(x / scale), b = xy[i + 1] = toY(y / scale);
        if (i) area += xy[i - 2] * b - a * xy[i - 1];
        if (a < x0) x0 = a; if (a > x1) x1 = a; if (b < y0) y0 = b; if (b > y1) y1 = b;
      }
      return { xy, x0, x1, y0, y1, hole: area < 0 };  // holes run the other way round
    });
  }
  function thin(rings, gap) {
    const out = [];
    for (const r of rings) {
      if (r.x1 - r.x0 < gap && r.y1 - r.y0 < gap) continue;
      const xy = [r.xy[0], r.xy[1]]; let x = xy[0], y = xy[1];
      for (let i = 2; i < r.xy.length; i += 2)
        if (Math.abs(r.xy[i] - x) > gap || Math.abs(r.xy[i + 1] - y) > gap) xy.push(x = r.xy[i], y = r.xy[i + 1]);
      if (xy.length >= 6) out.push({ ...r, xy });
    }
    return out;
  }

  class PhotoMap {
    constructor(box, { points = [], outline, thumbUrl, onOpen }) {
      Object.assign(this, { box, thumbUrl, onOpen, pins: new Map(), leaving: new Set(), w: 0, h: 0, frame: 0, flight: null, wheel: null });
      const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
      const icon = (label, path, fn) => {
        const b = el("button", { type: "button", title: label, innerHTML: `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="${path}"/></svg>` });
        b.setAttribute("aria-label", label); b.onclick = fn; return b;
      };
      this.canvas = el("canvas"); this.layer = el("div");
      this.tools = el("div", { className: "tools" }, icon("Zoom in", "M8 3v10M3 8h10", () => this.zoomBy(1)), icon("Zoom out", "M3 8h10", () => this.zoomBy(-1)),
        icon("Show all photos", "M2 6V2h4M10 2h4v4M14 10v4h-4M6 14H2v-4", () => this.fit()));
      this.root = el("div", { className: "pmap", tabIndex: 0 }, el("style", { textContent: CSS }), this.canvas, this.layer, this.tools,
        this.sum = el("div", { className: "sum" }), el("div", { className: "credit", textContent: "Places: GeoNames. Outlines: Natural Earth" }));
      this.root.setAttribute("role", "group");
      this.root.setAttribute("aria-label", "Map of photos. Plus and minus zoom, arrow keys move.");
      this.probe = {};
      for (const name of ["bg", "raised", "text", "dim", "accent", "been"]) {  // the browser turns light-dark(), var() and so on into a plain colour
        const p = el("i", { hidden: true }); p.style.color = name === "been" ? "color-mix(in srgb, var(--accent) 34%, var(--raised))" : `var(--${name})`; this.root.append(p); this.probe[name] = getComputedStyle(p);
      }
      box.append(this.root);
      this.g = this.canvas.getContext("2d");
      this.land = [decode(outline.land, outline.scale)]; this.lakes = [decode(outline.lakes, outline.scale)];
      this.land[0].sort((a, b) => (b.x1 - b.x0) * (b.y1 - b.y0) - (a.x1 - a.x0) * (a.y1 - a.y0));  // large ones first, so they don't cover the small ones inside
      this.prepareLabels(outline); this.visited(points);
      this.stop = new AbortController();
      const on = (t, name, fn, more) => t.addEventListener(name, fn, { signal: this.stop.signal, ...more }), again = () => this.redraw();
      this.calm = matchMedia("(prefers-reduced-motion: reduce)");
      on(matchMedia("(prefers-color-scheme: dark)"), "change", again);
      this.themes = new MutationObserver(again);
      for (const t of [document.documentElement, document.body]) this.themes.observe(t, { attributes: true });
      this.sizes = new ResizeObserver(() => this.resize()); this.sizes.observe(this.root);
      on(window, "resize", again);  // also fires when the window moves to a screen with another pixel density
      on(this.root, "wheel", e => this.onWheel(e), { passive: false });
      on(this.root, "pointerdown", e => this.onDown(e));
      on(this.root, "click", e => { if (this.dragged) { e.stopPropagation(); e.preventDefault(); } }, { capture: true });
      on(this.root, "dblclick", e => { if (!e.target.closest(".pin, .tools")) this.zoomBy(1, this.spot(e)); });
      on(this.root, "keydown", e => this.onKey(e));
      this.view = { x: .5, y: .4, z: 0 };
      this.levels = cluster(points); this.points = points;
      this.resize();
    }
    destroy() {
      cancelAnimationFrame(this.frame); this.dead = true;
      this.stop.abort(); this.themes.disconnect(); this.sizes.disconnect(); this.root.remove();
      this.pins.clear(); this.leaving.clear();
    }
    visited(points) {
      const { towns, countries } = visits(points, this.land[0]), near = new Map(); this.land.length = 1;  // the thinned copies are made again
      for (const [name, x, y] of towns.values()) near.set(name, [...near.get(name) || [], [x, y]]);
      for (const t of this.towns) t.been = (near.get(t.text) || []).some(([x, y]) => Math.hypot(x - t.x, y - t.y) < .002);  // about 80 km, there is more than one Berlin
      const n = (k, one, many) => `${k.toLocaleString("en")} ${k === 1 ? one : many}`;
      this.sum.textContent = countries ? `${n(towns.size, "place", "places")} in ${n(countries, "country", "countries")}` : ""; this.sum.hidden = !countries;
    }
    setPoints(points) {
      this.visited(points);
      for (const p of [...this.pins.values(), ...this.leaving]) p.el.remove();
      this.pins.clear(); this.leaving.clear();
      this.points = points; this.levels = cluster(points); this.redraw();
    }

    /* ----- view ----- */
    get least() { return Math.log2(Math.max(this.w, this.h, 256) / 256); }  // the world always fills the box
    limit(v) {
      const z = clamp(v.z, this.least, MAX), s = px(z), a = this.w / 2 / s, b = this.h / 2 / s;
      return { x: clamp(v.x, a, 1 - a), y: clamp(v.y, b, 1 - b), z };
    }
    resize() {
      const w = this.root.clientWidth, h = this.root.clientHeight, first = !this.w;
      if (!w || !h) return;
      this.w = w; this.h = h;
      if (first) this.view = this.limit(this.whole()); else { this.view = this.limit(this.view); this.flight = this.wheel = null; }
      cancelAnimationFrame(this.frame); this.tick(performance.now());  // at once, so nothing flashes while resizing
    }
    around(x0, y0, x1, y1, most) {
      const side = 70, below = 50, z = Math.min(Math.log2(Math.max(this.w - 2 * side, 80) / Math.max(x1 - x0, 1e-9) / 256),
        Math.log2(Math.max(this.h - 2 * side - below, 80) / Math.max(y1 - y0, 1e-9) / 256), most);
      return { x: (x0 + x1) / 2, y: (y0 + y1) / 2 + (below / 2 - 25) / px(z), z };  // pins stand above their place, the menu floats below
    }
    whole() {
      const all = this.levels[0];
      if (!all.length) return { x: .5, y: .4, z: 0 };
      const f = (k, fn) => all.reduce((m, n) => fn(m, n[k]), all[0][k]);
      return this.around(f("x0", Math.min), f("y0", Math.min), f("x1", Math.max), f("y1", Math.max), NEAR);
    }
    fit() { this.flyTo(this.whole(), 600); }
    flyTo(to, ms) {
      this.wheel = null; to = this.limit(to);
      if (this.calm.matches) { this.view = to; this.flight = null; } else this.flight = { from: this.view, to, ms, t0: performance.now() };
      this.redraw();
    }
    spot(e) { const r = this.root.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
    zoomBy(step, [sx, sy] = [this.w / 2, this.h / 2]) {
      const z = clamp((this.wheel ? this.wheel.z : this.flight ? this.flight.to.z : this.view.z) + step, this.least, MAX), s = px(this.view.z);
      this.flight = null;
      this.wheel = { z, sx, sy, x: this.view.x + (sx - this.w / 2) / s, y: this.view.y + (sy - this.h / 2) / s };
      this.redraw();
    }
    onWheel(e) {
      e.preventDefault();
      const d = e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);
      this.zoomBy(clamp(-d * (e.ctrlKey ? .012 : .0045), -1.5, 1.5), this.spot(e));  // ctrl: two fingers on a touchpad
    }
    onKey(e) {
      if (e.ctrlKey || e.altKey || e.metaKey) return;
      const move = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (e.key === "+" || e.key === "=") this.zoomBy(1);
      else if (e.key === "-" || e.key === "_") this.zoomBy(-1);
      else if (e.key === "0" || e.key === "Home") this.fit();
      else if (move) {
        const v = this.flight ? this.flight.to : this.view, s = px(v.z);
        this.flyTo({ x: v.x + move[0] * 140 / s, y: v.y + move[1] * 140 / s, z: v.z }, 220);
      } else return;
      e.preventDefault(); e.stopPropagation();
    }
    onDown(e) {
      if (e.button || e.target.closest(".tools")) return;
      this.dragged = false; this.flight = this.wheel = null;
      const from = this.view, s = px(from.z), done = new AbortController(), signal = AbortSignal.any([done.signal, this.stop.signal]);
      const end = () => { done.abort(); this.root.classList.remove("drag"); };
      this.root.addEventListener("pointermove", m => {
        if (m.pointerId !== e.pointerId) return;
        const dx = m.clientX - e.clientX, dy = m.clientY - e.clientY;
        if (!this.dragged) {
          if (Math.hypot(dx, dy) < 5) return;
          this.dragged = true; this.root.setPointerCapture(e.pointerId); this.root.classList.add("drag");
        }
        this.view = this.limit({ x: from.x - dx / s, y: from.y - dy / s, z: from.z }); this.redraw();
      }, { signal });
      for (const n of ["pointerup", "pointercancel"]) window.addEventListener(n, u => u.pointerId === e.pointerId && end(), { signal });
    }
    open(node, all) {
      if (all || !node.kids || node.level === MAX) return this.onOpen?.(members(node).sort((a, b) => a - b).map(i => this.points[i][0]));
      const to = this.around(node.x0, node.y0, node.x1, node.y1, MAX);
      this.flyTo({ ...to, z: Math.max(to.z, node.level + 1.01) }, 550);  // at least so far that it splits
    }

    /* ----- one frame ----- */
    redraw() { if (!this.frame && !this.dead) this.frame = requestAnimationFrame(t => this.tick(t)); }
    tick(now) {
      this.frame = 0;
      if (this.dead || !this.w) return;
      const dt = Math.min(50, now - (this.last || now)) || 16; this.last = now;
      let more = false;
      if (this.wheel) {
        const g = this.wheel, left = g.z - this.view.z;
        const z = this.calm.matches || Math.abs(left) < .003 ? g.z : this.view.z + left * (1 - Math.exp(-dt / 75)), s = px(z);
        this.view = this.limit({ x: g.x - (g.sx - this.w / 2) / s, y: g.y - (g.sy - this.h / 2) / s, z });
        if (z === g.z) this.wheel = null; else more = true;
      } else if (this.flight) {
        const { from, to, ms, t0 } = this.flight, t = clamp((now - t0) / ms, 0, 1), e = t < .5 ? 4 * t ** 3 : 1 - (2 - 2 * t) ** 3 / 2;
        if (t === 1) { this.view = to; this.flight = null; } else {
          const z = from.z + (to.z - from.z) * e, a = 1 / px(from.z), b = 1 / px(to.z);
          const f = Math.abs(a - b) < a * 1e-3 ? e : (a - 1 / px(z)) / (a - b);  // so one point of the map stands still
          this.view = { x: from.x + (to.x - from.x) * f, y: from.y + (to.y - from.y) * f, z }; more = true;
        }
      }
      this.paint();
      if (this.place(now)) more = true;
      if (more) this.redraw();
    }

    /* ----- photos ----- */
    place(now) {
      const { x, y, z } = this.view, s = px(z), W = this.w, H = this.h, calm = this.calm.matches;
      const at = n => [(n.x - x) * s + W / 2, (n.y - y) * s + H / 2];
      const spot = p => { const t = calm ? 1 : ease(clamp((now - p.t0) / MOVE, 0, 1)); return { x: p.from.x + (p.node.x - p.from.x) * t, y: p.from.y + (p.node.y - p.from.y) * t }; };
      const nodes = this.levels[clamp(Math.floor(z + 1e-6), 0, MAX)], show = new Set();
      for (const n of nodes) { const [a, b] = at(n); if (a > -60 && a < W + 60 && b > -20 && b < H + 80) show.add(n); }
      const before = new Map(this.pins);
      for (const [n, p] of before) if (!show.has(n)) {  // joins the bigger cluster it is now part of, or is out of sight
        this.pins.delete(n);
        let up = n.up; while (up && !show.has(up)) up = up.up;
        if (document.activeElement === p.el) this.root.focus({ preventScroll: true });
        if (up && !calm) { p.from = spot(p); p.node = up; p.t0 = now; p.out = true; p.el.style.pointerEvents = "none"; p.el.tabIndex = -1; this.leaving.add(p); }
        else p.el.remove();
      }
      const joined = new Set([...this.leaving].map(p => p.node));
      for (const n of show) if (!this.pins.has(n)) {
        let up = n.up; while (up && !before.has(up)) up = up.up;
        const p = { node: n, el: this.pin(n), from: up ? spot(before.get(up)) : n, t0: now, fade: !up && joined.has(n) };
        this.pins.set(n, p); this.layer.append(p.el);
      }
      let more = false;
      for (const p of [...this.pins.values(), ...this.leaving]) {
        const t = calm ? 1 : clamp((now - p.t0) / MOVE, 0, 1);
        if (p.out && t === 1) { p.el.remove(); this.leaving.delete(p); continue; }
        const [a, b] = at(spot(p)), st = p.el.style;
        st.transform = `translate(${a.toFixed(1)}px,${b.toFixed(1)}px)`;
        st.opacity = p.out ? 1 - t ** 3 : p.fade ? t : 1;
        const level = Math.round(clamp(b, 0, 9999)) + (p.out ? 0 : 10000);  // the ones in front are lower on the screen
        if (p.level !== level) st.zIndex = p.level = level;
        if (t < 1) more = true;
      }
      return more;
    }
    pin(n) {
      const el = document.createElement("button"), text = this.describe(n), face = document.createElement("span"), img = new Image();
      el.type = "button"; el.className = "pin"; el.title = text; el.setAttribute("aria-label", text);
      el.style.setProperty("--s", (n.n === 1 ? 46 : n.n < 100 ? 54 : 62) + "px");
      img.alt = ""; img.draggable = false; img.decoding = "async"; img.onerror = () => img.remove(); img.src = this.thumbUrl(this.points[n.first][0]);
      face.append(img); el.append(face);
      if (n.n > 1) { const b = document.createElement("b"); b.textContent = n.n < 10000 ? n.n.toLocaleString("en") : Math.floor(n.n / 1000) + "k"; el.append(b); }
      el.onclick = e => this.open(n, e.shiftKey);
      return el;
    }
    describe(n) {
      if (n.text) return n.text;
      const names = new Map();
      for (const i of members(n)) { const p = this.points[i][3]; if (p) names.set(p, (names.get(p) || 0) + 1); }
      const top = [...names].sort((a, b) => b[1] - a[1])[0], more = names.size - 1;
      return n.text = [n.n === 1 ? "1 photo" : `${n.n.toLocaleString("en")} photos`,
        top && top[0] + (more > 0 ? ` and ${more} more ${more === 1 ? "place" : "places"}` : "")].filter(Boolean).join(", ");
    }

    /* ----- land, borders and names ----- */
    rings(cache, z) {
      const k = clamp(Math.floor(z), 0, 7);
      return cache[k + 1] ||= k === 7 ? cache[0] : thin(cache[0], 1 / px(k + 1));
    }
    /* Ring by ring, because one path with all of them is fifty times slower. */
    trace(rings, draw) {
      const { g, w, h } = this, { x, y, z } = this.view, s = px(z), ox = w / 2 - x * s, oy = h / 2 - y * s;
      const x0 = -ox / s, x1 = (w - ox) / s, y0 = -oy / s, y1 = (h - oy) / s;
      for (const r of rings) {
        if (r.x1 < x0 || r.x0 > x1 || r.y1 < y0 || r.y0 > y1) continue;
        const p = r.xy, side = i => (p[i] < x0 ? 1 : p[i] > x1 ? 2 : 0) | (p[i + 1] < y0 ? 4 : p[i + 1] > y1 ? 8 : 0);
        g.beginPath(); g.moveTo(p[0] * s + ox, p[1] * s + oy);
        let off = side(0), wait = 0;  // a stretch that stays off the same side of the screen becomes one line
        for (let i = 2; i < p.length; i += 2) {
          const c = side(i);
          if (off & c) { off &= c; wait = i; continue; }
          if (wait) { g.lineTo(p[wait] * s + ox, p[wait + 1] * s + oy); off = side(wait) & c; wait = 0; }
          if (off) wait = i; else { g.lineTo(p[i] * s + ox, p[i + 1] * s + oy); off = c; }
        }
        if (wait) g.lineTo(p[wait] * s + ox, p[wait + 1] * s + oy);
        g.closePath(); draw(r);
      }
    }
    paint() {
      const { g, w, h, canvas } = this, dpr = window.devicePixelRatio || 1, W = Math.round(w * dpr), H = Math.round(h * dpr);
      if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
      const c = {}; for (const k in this.probe) c[k] = this.probe[k].color;
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.fillStyle = c.bg; g.fillRect(0, 0, w, h);
      g.lineJoin = "round"; g.lineWidth = 1; g.strokeStyle = c.dim;
      const land = this.rings(this.land, this.view.z), lakes = this.rings(this.lakes, this.view.z);
      this.trace(land, r => { if (!r.hole) { g.fillStyle = r.been ? c.been : c.raised; g.fill(); } });  // a hole in a country is another country
      g.globalAlpha = .3; this.trace(land, () => g.stroke());
      g.globalAlpha = 1; this.trace(lakes, r => { g.fillStyle = r.hole ? c.raised : c.bg; g.fill(); });  // or an island
      g.globalAlpha = .3; this.trace(lakes, () => g.stroke()); g.globalAlpha = 1;
      this.paintLabels(c);
    }
    prepareLabels({ countries, cities }) {
      this.font = getComputedStyle(this.root).fontFamily;
      const label = (text, lat, lon, land, from) => ({ text, x: toX(lon), y: toY(lat), land, from, w: text.length * (land ? 7 : 6.4) });
      this.lands = countries.map(([t, a, o, z]) => label(t, a, o, true, z)); this.towns = cities.map(([t, a, o]) => label(t, a, o, false, 0));
      this.shown = [];
    }
    /* Which names fit without touching each other, per whole zoom step. Big cities win; from far away, countries do. */
    labels(z) {
      if (this.shown[z]) return this.shown[z];
      const s = px(z), grid = new Map(), out = [];
      const put = l => {
        const a = l.w / 2 + 8, b = 13, x = l.x * s, y = l.y * s, cells = [];
        for (let i = Math.floor((x - a) / 128); i <= Math.floor((x + a) / 128); i++)
          for (let j = Math.floor((y - b) / 128); j <= Math.floor((y + b) / 128); j++) cells.push(i * 67108864 + j);
        for (const k of cells) for (const o of grid.get(k) || [])
          if (Math.abs(o.x * s - x) < a + o.w / 2 + 8 && Math.abs(o.y * s - y) < 2 * b) return;
        for (const k of cells) { const cell = grid.get(k); if (cell) cell.push(l); else grid.set(k, [l]); }
        out.push(l);
      };
      const towns = this.towns.slice(0, z < 3 ? 0 : 80 * 4 ** (z - 3)), first = z < 5 ? 0 : 600;
      towns.slice(0, first).forEach(put);
      this.lands.filter(l => z + .5 >= l.from && z < l.from + 5).forEach(put);
      towns.slice(first).forEach(put);
      return this.shown[z] = out;
    }
    fontOf(l) { return l.land ? `600 12px ${this.font}` : `12px ${this.font}`; }
    paintLabels(c) {
      const { g, w, h } = this, { x, y, z } = this.view, s = px(z);
      g.textAlign = "center"; g.textBaseline = "middle"; g.lineWidth = 3; g.strokeStyle = c.raised;
      for (const land of [false, true]) {
        g.font = this.fontOf({ land }); g.fillStyle = land ? c.dim : c.text;
        for (const l of this.labels(clamp(Math.floor(z + 1e-6), 0, MAX))) {
          if (l.land !== land) continue;
          const a = (l.x - x) * s + w / 2, b = (l.y - y) * s + h / 2;
          if (a < -l.w || a > w + l.w || b < -20 || b > h + 20) continue;
          if (!land) { g.fillStyle = l.been ? c.accent : c.text; g.beginPath(); g.arc(a, b, l.been ? 3.5 : 2, 0, 7); g.fill(); }
          const t = land ? b : b + 11; if (!land) g.fillStyle = l.been ? c.accent : c.text;
          g.strokeText(l.text, a, t); g.fillText(l.text, a, t);
        }
      }
    }
  }
  return PhotoMap;
})();
