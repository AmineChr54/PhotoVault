"use strict";
/* The family tree: generations as rows, you in the middle.

   const tree = new FamilyTree(box, { api, onOpen, toast });
     box     an element with a size; the tree fills it
     api     (name, body) => promise, like in app.js
     onOpen  person id => show their photos
     toast   (text, label, fn) => message with an undo button
   tree.destroy() ends it. Positions are kept in tree pixels, one person is W wide, one generation is H high. */
const FamilyTree = (() => {
  const W = 128, H = 196, GAP = 34, MS = 620;
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v)), mean = l => l.reduce((a, b) => a + b, 0) / l.length;
  const spring = t => t >= 1 ? 1 : 1 - Math.exp(-6.2 * t) * Math.cos(5.2 * t);
  const ROLE = { parent: "parent", partner: "partner", child: "child", sibling: "brother or sister" };
  const el = (tag, props = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) if (k.startsWith("on")) e[k] = v; else if (v === true) e.setAttribute(k, ""); else if (v !== false && v != null) e.setAttribute(k, v);
    e.append(...kids.filter(k => k != null && k !== false)); return e;
  };

  /* ---------- who belongs where ---------- */
  function family(data) {
    const up = new Map(), down = new Map(), with_ = new Map(), ids = data.people.map(p => p.id);
    for (const i of ids) { up.set(i, []); down.set(i, []); with_.set(i, []); }
    for (const [a, b, kind] of data.links) {
      if (!up.has(a) || !up.has(b)) continue;
      if (kind === "parent") { up.get(b).push(a); down.get(a).push(b); } else { with_.get(a).push(b); with_.get(b).push(a); }
    }
    return { ids, up, down, with_ };
  }
  function generations({ ids, up, down, with_ }, me) {
    const level = new Map();
    for (const root of [me, ...ids]) {
      if (root == null || level.has(root) || !up.has(root)) continue;
      const todo = [root]; level.set(root, 0);
      for (let k = 0; k < todo.length; k++) {
        const i = todo[k], l = level.get(i);
        for (const [list, d] of [[up.get(i), -1], [down.get(i), 1], [with_.get(i), 0]]) for (const o of list) if (!level.has(o)) { level.set(o, l + d); todo.push(o); }
      }
    }
    for (let n = 0, more = true; more && n < ids.length + 2; n++) {  // somebody married into another generation: everybody stays below their parents
      more = false;
      for (const i of ids) {
        const l = Math.max(level.get(i), ...up.get(i).map(p => level.get(p) + 1), ...with_.get(i).map(p => level.get(p)));
        if (l > level.get(i)) { level.set(i, l); more = true; }
      }
    }
    return level;
  }
  /* A unit are partners, and people with a child together: they stand side by side. Units are put in an order with few crossings
     and then moved as close to their parents and children as the others in the row allow. */
  function place(f, me) {
    const level = generations(f, me), units = [], of = new Map(), pairs = new Map(f.ids.map(i => [i, new Set(f.with_.get(i))]));
    for (const i of f.ids) for (const a of f.up.get(i)) for (const b of f.up.get(i)) if (a !== b) pairs.get(a).add(b);
    const order = [], seen = new Set();
    const visit = i => {  // families that belong together start next to each other
      if (seen.has(i)) return; seen.add(i);
      for (const p of f.up.get(i)) visit(p);
      order.push(i);
      for (const p of pairs.get(i)) visit(p);
      for (const c of f.down.get(i)) visit(c);
    };
    if (me != null && f.up.has(me)) visit(me); f.ids.forEach(visit);
    for (const i of order) {
      if (of.has(i)) continue;
      const all = [i], unit = { level: level.get(i), people: [] };
      for (let k = 0; k < all.length; k++) for (const p of pairs.get(all[k])) if (level.get(p) === unit.level && !all.includes(p)) all.push(p);
      const left = [], right = [], hub = all.reduce((a, b) => pairs.get(b).size > pairs.get(a).size ? b : a);  // with two partners you stand between them
      for (const p of all) if (p !== hub) (left.length < right.length ? left : right).push(p);
      unit.people = all.length > 2 ? [...left, hub, ...right] : all;
      all.forEach(p => of.set(p, unit)); units.push(unit);
    }
    const rows = new Map(); for (const u of units) { if (!rows.has(u.level)) rows.set(u.level, []); rows.get(u.level).push(u); }
    const kids = new Map();  // one line for all children of the same parents
    for (const i of f.ids) { const p = f.up.get(i); if (p.length) { const k = [...p].sort((a, b) => a - b).join(); if (!kids.has(k)) kids.set(k, { parents: p, kids: [] }); kids.get(k).kids.push(i); } }
    const groups = [...kids.values()], x = new Map();
    const reach = way => { const all = new Map(); for (const u of units) { const s = new Set([u]); for (const v of s) for (const p of v.people) for (const o of way.get(p)) s.add(of.get(o)); all.set(u, s); } return all; };
    const below = reach(f.down), above = reach(f.up);
    const spread = u => u.people.forEach((p, n) => x.set(p, u.x + (n - (u.people.length - 1) / 2) * W));
    const settle = rounds => {
      for (const row of rows.values()) { let at = 0; for (const u of row) { u.w = u.people.length * W; u.x = at + u.w / 2; at += u.w + GAP; } for (const u of row) { u.x -= at / 2; spread(u); } }
      for (let n = 0; n < rounds; n++) {
        const want = new Map(units.map(u => [u, []]));
        for (const g of groups) {
          const top = mean(g.parents.map(p => x.get(p))), low = mean(g.kids.map(k => x.get(k))), d = low - top;
          for (const u of new Set(g.parents.map(p => of.get(p)))) want.get(u).push([u.x + d, 1]);
          for (const k of g.kids) want.get(of.get(k)).push([of.get(k).x - d, 1]);
        }
        for (const row of rows.values()) {  // the best places without overlaps: blocks that touch are moved together
          const blocks = [];
          for (const u of row) {
            const w = want.get(u), goal = w.length ? mean(w.map(a => a[0])) : u.x; let b = { us: [u], off: [0], sum: goal, n: 1, w: u.w };
            for (let p; (p = blocks.at(-1)) && p.sum / p.n + (p.off.at(-1) + p.us.at(-1).w / 2) + GAP > b.sum / b.n - b.us[0].w / 2;) {
              blocks.pop(); const shift = p.off.at(-1) + p.us.at(-1).w / 2 + GAP + b.us[0].w / 2;
              b = { us: [...p.us, ...b.us], off: [...p.off, ...b.off.map(o => o + shift)], sum: p.sum + b.sum - shift * b.n, n: p.n + b.n };
            }
            blocks.push(b);
          }
          for (const b of blocks) b.us.forEach((u, k) => { u.x = b.sum / b.n + b.off[k]; spread(u); });
        }
      }
    };
    const cost = () => {
      settle(14); let sum = 0;
      const lines = []; for (const g of groups) { const t = mean(g.parents.map(p => x.get(p))), l = level.get(g.parents[0]); for (const k of g.kids) { sum += Math.abs(x.get(k) - t); lines.push([l, t, x.get(k)]); } }
      for (const g of groups) { const s = g.kids.map(k => x.get(k)); sum += .6 * (Math.max(...s) - Math.min(...s)); }
      const bars = groups.map(g => { const s = [...g.kids.map(k => x.get(k)), mean(g.parents.map(p => x.get(p)))]; return [level.get(g.kids[0]), Math.min(...s), Math.max(...s)]; });
      for (let i = 0; i < bars.length; i++) for (let j = 0; j < i; j++) if (bars[i][0] === bars[j][0]) { const o = Math.min(bars[i][2], bars[j][2]) - Math.max(bars[i][1], bars[j][1]); if (o > 0) sum += 500 + 3 * o; }  // two families side by side, not through each other
      for (let i = 0; i < lines.length; i++) for (let j = 0; j < i; j++) if (lines[i][0] === lines[j][0] && (lines[i][1] - lines[j][1]) * (lines[i][2] - lines[j][2]) < -1) sum += 900;
      return sum;
    };
    // Two units change places, alone or with everybody below or above them
    const swap = (u, v, way) => {
      const a = new Set(way.flatMap(w => [...w.get(u)])), b = new Set(way.flatMap(w => [...w.get(v)])); a.add(u); b.add(v);
      for (const o of a) if (b.has(o)) { a.delete(o); b.delete(o); }
      for (const row of rows.values()) { const spots = [], first = [], then = []; row.forEach((o, k) => { if (a.has(o)) { spots.push(k); then.push(o); } else if (b.has(o)) { spots.push(k); first.push(o); } }); [...first, ...then].forEach((o, k) => row[spots[k]] = o); }
    };
    let best = cost(), left = Math.min(1500, Math.round(24000 / units.length));  // as long as it gets better. A count and not a time, so the tree looks the same every day
    for (let again = true; again && left > 0;) {
      again = false;
      for (const u of units) if (u.people.length === 2) { u.people.reverse(); const c = cost(); if (c < best - 1) { best = c; again = true; } else u.people.reverse(); }
      for (const row of rows.values()) for (const way of [[below], [above], [below, above], []]) for (let d = 1; d <= 3; d++) for (let i = 0; i + d < row.length && left > 0; i++) {
        const was = [...rows].map(([l, r]) => [l, [...r]]); swap(row[i], row[i + d], way); const c = cost(); left--;
        if (c < best - 1) { best = c; again = true; } else for (const [l, r] of was) rows.get(l).splice(0, r.length, ...r);
      }
    }
    settle(160);
    for (const g of groups) { const s = [...g.kids.map(k => x.get(k)), mean(g.parents.map(p => x.get(p)))]; g.from = Math.min(...s) - 12; g.to = Math.max(...s) + 12; g.lane = 0; }
    groups.sort((a, b) => a.from - b.from).forEach((g, n) => {  // families whose lines would lie on each other get their own height
      const near = groups.slice(0, n).filter(o => level.get(o.kids[0]) === level.get(g.kids[0]) && o.to > g.from).map(o => o.lane); while (near.includes(g.lane)) g.lane++;
    });
    const mid = me != null && x.has(me) ? x.get(me) : 0;
    return { at: new Map(f.ids.map(i => [i, { x: x.get(i) - mid, y: level.get(i) * H }])), groups, pairs };
  }
  /* What somebody is to you, as far as it can be said without guessing. */
  function relation(f, me, id) {
    if (me == null || !f.up.has(me) || !f.up.has(id)) return "";
    const above = i => { const d = new Map([[i, 0]]), q = [i]; for (let k = 0; k < q.length; k++) for (const p of f.up.get(q[k])) if (!d.has(p)) { d.set(p, d.get(q[k]) + 1); q.push(p); } return d; };
    const mine = above(me), blood = i => {
      let best = null; for (const [p, d] of above(i)) if (mine.has(p) && (!best || mine.get(p) + d < best[0] + best[1])) best = [mine.get(p), d];
      if (!best) return ""; const [u, d] = best;
      if (!u && !d) return "you"; if (u === 1 && d === 1) return "brother or sister";
      if (!d) return ["", "parent", "grandparent"][u] || "great-".repeat(u - 2) + "grandparent"; if (!u) return ["", "child", "grandchild"][d] || "great-".repeat(d - 2) + "grandchild";
      if (d === 1) return "great-".repeat(u - 2) + "aunt or uncle"; if (u === 1) return "great-".repeat(d - 2) + "niece or nephew"; return u === 2 && d === 2 ? "cousin" : "distant cousin";
    };
    const r = blood(id); if (r) return r;
    for (const p of f.with_.get(id)) { const q = blood(p); if (q) return q === "you" ? "partner" : `partner of your ${q}`; }
    for (const c of f.down.get(id)) { const q = blood(c); if (q && q !== "you") return `parent of your ${q}`; }
    return "";
  }

  class FamilyTree {
    constructor(box, { api, onOpen, toast }) {
      Object.assign(this, { box, api, onOpen, toast, nodes: new Map(), at: new Map(), view: { x: 0, y: 0, z: 1 }, data: null, frame: 0, holding: null });
      const key = (label, path, fn) => { const b = el("button", { type: "button", title: label, "aria-label": label, onclick: fn }); b.innerHTML = `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="${path}"/></svg>`; return b; };
      this.lines = document.createElementNS("http://www.w3.org/2000/svg", "svg"); this.lines.setAttribute("class", "lines");
      this.world = el("div", { class: "world" }, this.lines); this.tray = el("div", { class: "tray", hidden: true }); this.hint = el("div", { class: "hint", role: "status", hidden: true });
      this.root = el("div", { class: "fam", tabindex: 0, role: "group", "aria-label": "Family tree. Arrow keys go from person to person, Enter opens the menu, plus and minus zoom." }, this.world, this.tray, this.hint,
        el("div", { class: "keys" }, key("Zoom in", "M8 3v10M3 8h10", () => this.zoom(1.3)), key("Zoom out", "M3 8h10", () => this.zoom(1 / 1.3)), key("Show everybody", "M2 6V2h4M10 2h4v4M14 10v4h-4M6 14H2v-4", () => this.fit())));
      box.append(this.root);
      this.calm = matchMedia("(prefers-reduced-motion: reduce)"); this.stop = new AbortController();
      const on = (t, name, fn, more) => t.addEventListener(name, fn, { signal: this.stop.signal, ...more });
      on(this.root, "wheel", e => { if (e.target.closest(".tray, .pop, .begin")) return; e.preventDefault(); this.shut(); const d = e.deltaY * (e.deltaMode === 1 ? 33 : 1); this.zoom(Math.exp(-clamp(d, -240, 240) * (e.ctrlKey ? .008 : .0022)), this.spot(e)); }, { passive: false });
      on(this.root, "pointerdown", e => this.down(e));
      on(this.root, "click", e => { if (this.dragged) { e.stopPropagation(); e.preventDefault(); this.dragged = false; } }, { capture: true });
      on(this.root, "keydown", e => this.key(e));
      this.sizes = new ResizeObserver(() => { const w = this.root.clientWidth, h = this.root.clientHeight; if (this.w && w) { this.view.x += (w - this.w) / 2; this.view.y += (h - this.h) / 2; this.move(); } this.w = w; this.h = h; });
      this.sizes.observe(this.root);
      this.load(true).catch(e => this.toast(e.message));
    }
    destroy() { this.dead = true; cancelAnimationFrame(this.frame); this.stop.abort(); this.sizes.disconnect(); this.root.remove(); }

    /* ----- data ----- */
    async load(first) {
      const d = await this.api("family"); if (this.dead) return;
      this.data = d; this.f = family(d); this.by = new Map(d.people.map(p => [p.id, p]));
      const was = this.at, p = place(this.f, d.me); this.groups = p.groups; this.pairs = p.pairs; this.at = p.at;
      this.draw(was); this.drawTray(); this.drawCard();
      if (first) this.fit(true); else this.follow(was);
    }
    async change(name, body, text, focus) {  // save, show it, and offer the way back
      const r = await this.api(name, body); this.shut(); this.hold(null); await this.load();
      if (this.dead) return r; const id = focus === true ? r.id : focus; this.nodes.get(id)?.focus({ preventScroll: true });
      this.toast(r.others ? `${text}, also for ${r.others} ${r.others === 1 ? "brother or sister" : "brothers and sisters"}` : text, "Undo", () => this.run(async () => { await this.api("family_undo", { change: r.change }); await this.load(); }));
      return r;
    }
    run(fn) { return Promise.resolve().then(fn).catch(e => { if (!this.dead) this.toast(e.message); }); }
    name(p) { return p.unknown ? "Unknown" : p.hidden ? "Hidden" : p.name; }
    face(p) { const s = el("span", { class: "face" }), letter = p.unknown ? "?" : (p.name || "").trim().charAt(0).toUpperCase(); if (p.face) s.append(el("img", { src: `/face/${p.face}`, alt: "", draggable: "false", onerror: () => s.replaceChildren(letter) })); else s.append(letter); return s; }

    /* ----- drawing ----- */
    draw(was) {
      const have = new Set(this.at.keys()), from = new Map();
      for (const [id, n] of this.nodes) if (!have.has(id)) { this.nodes.delete(id); n.inert = true; n.style.opacity = 0; setTimeout(() => n.remove(), 300); }
      for (const [id, to] of this.at) {
        const p = this.by.get(id), n = el("button", { type: "button", class: `node${id === this.data.me ? " me" : ""}${p.unknown ? " unknown" : ""}`, "data-id": id, "aria-haspopup": "dialog", "aria-expanded": "false", onclick: () => this.click(id),
          onpointerenter: () => this.near(id), onpointerleave: () => this.near(null), onfocus: () => this.near(id), onblur: () => this.near(null) }, this.face(p), el("b", {}, this.name(p)), id === this.data.me && el("small", {}, "You"));
        const old = this.nodes.get(id), focused = old && document.activeElement === old;
        if (old) old.replaceWith(n); else { this.world.append(n); if (was.size) { n.style.opacity = 0; requestAnimationFrame(() => n.style.opacity = ""); } }
        this.nodes.set(id, n); if (focused) n.focus({ preventScroll: true });
        const close = [...this.f.up.get(id), ...this.f.with_.get(id), ...this.f.down.get(id)].find(o => was.has(o));  // somebody new grows out of who they belong to
        from.set(id, this.now?.get(id) || was.get(id) || was.get(close) || to);
      }
      this.paths = [];
      const path = cls => { const e = document.createElementNS("http://www.w3.org/2000/svg", "path"); if (cls) e.setAttribute("class", cls); return e; };
      for (const g of this.groups) for (const k of g.kids) this.paths.push({ lane: [44, 28, 58, 16][g.lane % 4], e: path(g.lane % 2 ? "other" : ""), who: [k, ...g.parents], parents: g.parents, kid: k });
      for (const [a, list] of this.pairs) for (const b of list) if (a < b) this.paths.push({ e: path(this.f.with_.get(a).includes(b) ? "pair" : ""), who: [a, b], pair: [a, b] });
      this.lines.replaceChildren(...this.paths.map(p => p.e));
      cancelAnimationFrame(this.frame); const t0 = performance.now(), calm = this.calm.matches || !was.size;
      const step = t => {
        const k = calm ? 1 : clamp((t - t0) / MS, 0, 1), s = spring(k); this.now = new Map();
        for (const [id, to] of this.at) { const a = from.get(id); this.now.set(id, { x: a.x + (to.x - a.x) * s, y: a.y + (to.y - a.y) * s }); }
        this.paint(this.now); if (k < 1 && !this.dead) this.frame = requestAnimationFrame(step);
      };
      step(t0);
    }
    paint(now) {
      for (const [id, n] of this.nodes) { const p = now.get(id); if (p) n.style.transform = `translate(${p.x.toFixed(1)}px,${p.y.toFixed(1)}px)`; }
      for (const p of this.paths) {
        if (p.pair) { let [a, b] = p.pair.map(i => now.get(i)); if (a.x > b.x) [a, b] = [b, a]; const far = Math.abs(a.y - b.y) > 4 || b.x - a.x > W * 1.5; p.e.setAttribute("d", far ? `M${a.x + 30} ${a.y - 32}Q${(a.x + b.x) / 2} ${Math.min(a.y, b.y) - 78} ${b.x - 30} ${b.y - 32}` : `M${a.x + 46} ${a.y}H${b.x - 46}`); continue; }
        const at = p.parents.map(i => now.get(i)), k = now.get(p.kid), x = mean(at.map(a => a.x)), two = at.length > 1 && Math.abs(at[0].x - at[1].x) < W * 1.5, y = Math.max(...at.map(a => a.y)) + (two ? 0 : 84), end = k.y - 46, m = end - p.lane;
        const r = Math.max(0, Math.min(22, Math.abs(k.x - x) / 2, m - y, end - m)), s = Math.sign(k.x - x);
        p.e.setAttribute("d", Math.abs(k.x - x) < 1 ? `M${x} ${y}V${end}` : `M${x} ${y}V${m - r}Q${x} ${m} ${x + s * r} ${m}H${k.x - s * r}Q${k.x} ${m} ${k.x} ${m + r}V${end}`);
      }
    }
    near(id) { this.root.classList.toggle("looking", id != null); for (const p of this.paths || []) p.e.classList.toggle("near", id != null && (p.pair ? p.pair.includes(id) : p.kid === id || p.parents.includes(id))); }
    move() { const v = this.view; this.world.style.transform = `translate(${v.x}px,${v.y}px) scale(${v.z})`; this.world.style.setProperty("--k", clamp(.82 / v.z, 1, 1.4).toFixed(2)); }
    glide(to) {
      cancelAnimationFrame(this.flying); if (this.calm.matches) { this.view = to; return this.move(); }
      const a = { ...this.view }, t0 = performance.now(), step = t => { const k = clamp((t - t0) / 460, 0, 1), s = 1 - (1 - k) ** 3; this.view = { x: a.x + (to.x - a.x) * s, y: a.y + (to.y - a.y) * s, z: a.z + (to.z - a.z) * s }; this.move(); if (k < 1 && !this.dead) this.flying = requestAnimationFrame(step); };
      this.flying = requestAnimationFrame(step);
    }
    room() { const narrow = this.root.clientWidth <= 860, side = !this.tray.hidden && !narrow ? 270 : 30; return { x0: side, x1: this.root.clientWidth - 76, y0: 84, y1: this.root.clientHeight - (narrow && !this.tray.hidden ? 300 : 110) }; }
    fit(now) {
      const r = this.room(), all = [...this.at.values()]; if (!all.length) return;
      const x0 = Math.min(...all.map(p => p.x)) - 64, x1 = Math.max(...all.map(p => p.x)) + 64, y0 = Math.min(...all.map(p => p.y)) - 50, y1 = Math.max(...all.map(p => p.y)) + 96;
      const z = clamp(Math.min((r.x1 - r.x0) / (x1 - x0), (r.y1 - r.y0) / (y1 - y0)), now ? .5 : .12, 1.15), to = { x: (r.x0 + r.x1) / 2 - (x0 + x1) / 2 * z, y: (r.y0 + r.y1) / 2 - (y0 + y1) / 2 * z, z };
      if (now && (x1 - x0) * z > r.x1 - r.x0) { to.x = (r.x0 + r.x1) / 2; }  // too large to read: start with you
      if (now) { this.view = to; this.move(); } else this.glide(to);
    }
    follow(was) {  // after a change you stay where you are, and somebody new outside the window comes into view
      const me = this.data.me, r = this.room(), fresh = [...this.at].filter(([i]) => !was.has(i)).map(a => a[1]), v = { ...this.view };
      if (!was.size) return this.fit(); if (!fresh.length || me == null) return;
      const p = fresh[0], x = p.x * v.z + v.x, y = p.y * v.z + v.y, dx = x < r.x0 + 60 ? r.x0 + 60 - x : x > r.x1 - 60 ? r.x1 - 60 - x : 0, dy = y < r.y0 + 50 ? r.y0 + 50 - y : y > r.y1 - 90 ? r.y1 - 90 - y : 0;
      if (dx || dy) this.glide({ x: v.x + dx, y: v.y + dy, z: v.z });
    }
    spot(e) { const r = this.root.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
    zoom(k, [sx, sy] = [this.root.clientWidth / 2, this.root.clientHeight / 2]) { cancelAnimationFrame(this.flying); this.shut(); const v = this.view, z = clamp(v.z * k, .12, 2.2), q = z / v.z; this.view = { x: sx - (sx - v.x) * q, y: sy - (sy - v.y) * q, z }; this.move(); }

    /* ----- mouse, finger and keyboard ----- */
    down(e) {
      if (e.button || e.target.closest(".pop, .begin, .keys, .tray")) return;
      this.shut(); const x = e.clientX, y = e.clientY, v = { ...this.view }; cancelAnimationFrame(this.flying); this.dragged = false; let on = false;
      const go = m => { if (!on && Math.hypot(m.clientX - x, m.clientY - y) < 5) return; if (!on) { on = true; this.root.setPointerCapture(e.pointerId); this.root.classList.add("drag"); } this.view = { ...v, x: v.x + m.clientX - x, y: v.y + m.clientY - y }; this.move(); };
      this.follows(e, go, () => { this.root.classList.remove("drag"); if (on) { this.dragged = true; setTimeout(() => this.dragged = false); } });
    }
    follows(e, go, done) {
      const c = new AbortController(), o = { signal: c.signal }, mine = fn => m => { if (m.pointerId === e.pointerId) fn(m); }, end = ok => mine(m => { c.abort(); done(m, ok); });
      addEventListener("pointermove", mine(go), o); addEventListener("pointerup", end(true), o); addEventListener("pointercancel", end(false), o); this.stop.signal.addEventListener("abort", () => c.abort(), { once: true });
    }
    key(e) {
      if (e.key === "Escape" && (this.pop || this.holding)) { e.stopPropagation(); e.preventDefault(); const b = this.popFor && this.nodes.get(this.popFor); this.shut(); this.hold(null); (b || this.root).focus({ preventScroll: true }); return; }
      if (e.ctrlKey || e.altKey || e.metaKey || e.target.closest(".pop, .begin, .tray")) return;
      const way = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (e.key === "+" || e.key === "=") this.zoom(1.3); else if (e.key === "-") this.zoom(1 / 1.3); else if (e.key === "0" || e.key === "Home") this.fit();
      else if (way) {
        const id = +e.target.dataset.id || null, a = id && this.at.get(id); let best = id ? null : this.data?.me ?? this.at.keys().next().value, least = Infinity;
        if (a) for (const [i, p] of this.at) { const dx = p.x - a.x, dy = p.y - a.y, along = dx * way[0] + dy * way[1], off = Math.abs(dx * way[1]) + Math.abs(dy * way[0]); if (i === id || along < 20 || (way[0] && off > 20)) continue; const c = along * (way[1] ? 2 : 1) + off; if (c < least) { least = c; best = i; } }
        if (best != null) { this.nodes.get(best).focus({ preventScroll: true }); this.show(best); }
      } else return;
      e.preventDefault(); e.stopPropagation();
    }
    show(id) { const p = this.at.get(id), v = this.view, r = this.room(), x = p.x * v.z + v.x, y = p.y * v.z + v.y, dx = clamp(x, r.x0 + 60, r.x1 - 60) - x, dy = clamp(y, r.y0 + 50, r.y1 - 90) - y; if (dx || dy) this.glide({ ...v, x: v.x + dx, y: v.y + dy }); }
    click(id) { if (this.holding) { const w = this.holding; this.ask(w, id); } else if (this.popFor === id && this.pop) this.shut(); else this.menu(id); }

    /* ----- people waiting for a place ----- */
    drawTray() {
      const list = this.data.waiting, busy = this.data.me == null; this.tray.hidden = !list.length || busy || !!(this.data.start && !this.later);
      if (this.tray.hidden) return this.tray.replaceChildren();
      const top = this.tray.querySelector("div")?.scrollTop || 0;
      this.tray.replaceChildren(el("h2", {}, "Waiting for a place"), el("p", {}, "Drag somebody onto the person they belong to, or click both."), el("div", {}, ...list.map(w =>
        el("button", { type: "button", class: "wait", "data-wait": w.id, "aria-pressed": "false", onclick: () => this.hold(this.holding?.id === w.id ? null : w), onpointerdown: e => this.carry(e, w) }, this.face(w), el("span", {}, el("b", {}, w.name), el("small", {}, w.note))))));
      this.tray.querySelector("div").scrollTop = top;
    }
    hold(w) {
      this.holding = w; this.root.classList.toggle("placing", !!w); this.hint.hidden = !w; this.hint.textContent = w ? `Now click who ${w.name} belongs to` : "";
      for (const b of this.tray.querySelectorAll(".wait")) b.setAttribute("aria-pressed", String(w?.id === +b.dataset.wait));
    }
    carry(e, w) {
      if (e.button) return; const x = e.clientX, y = e.clientY; let ghost = null, over = null;
      const under = m => { const n = document.elementFromPoint(m.clientX, m.clientY)?.closest?.(".node"); return n && this.root.contains(n) ? +n.dataset.id : null; };
      this.follows(e, m => {
        if (!ghost) { if (Math.hypot(m.clientX - x, m.clientY - y) < 6) return; this.shut(); this.hold(null); ghost = el("div", { class: "ghost" }, this.face(w)); this.root.append(ghost); }
        const [a, b] = this.spot(m), id = under(m); ghost.style.transform = `translate(${a}px,${b}px)`;
        if (id !== over) { this.nodes.get(over)?.classList.remove("target"); this.nodes.get(id)?.classList.add("target"); over = id; }
      }, (m, ok) => {
        if (!ghost) return; ghost.remove(); this.nodes.get(over)?.classList.remove("target"); this.dragged = true; setTimeout(() => this.dragged = false);
        if (ok && over != null) this.ask(w, over);
      });
    }

    /* ----- small windows ----- */
    shut() { if (this.pop) this.pop.remove(); if (this.popFor != null) this.nodes.get(this.popFor)?.setAttribute("aria-expanded", "false"); this.pop = this.popFor = null; }
    open(id, title, ...kids) {
      this.shut(); const p = this.at.get(id), v = this.view; this.popFor = id; this.nodes.get(id).setAttribute("aria-expanded", "true");
      this.pop = el("div", { class: "pop", role: "dialog", "aria-label": title }, el("h2", {}, title), ...kids); this.root.append(this.pop);
      const w = this.pop.offsetWidth, h = this.pop.offsetHeight, x = p.x * v.z + v.x, y = p.y * v.z + v.y, side = 50 * v.z + 14, right = x + side + w < this.root.clientWidth - 12;
      this.pop.style.left = clamp(right ? x + side : x - side - w, 12, Math.max(12, this.root.clientWidth - w - 12)) + "px"; this.pop.style.top = clamp(y - h / 3, 12, Math.max(12, this.root.clientHeight - h - 148)) + "px";
      (this.pop.querySelector("input") || this.pop.querySelector("button"))?.focus({ preventScroll: true });
    }
    menu(id) {
      const p = this.by.get(id), { up, down, with_ } = this.f, rel = relation(this.f, this.data.me, id), who = this.name(p), act = (text, fn, wide) => el("button", { type: "button", class: `do${wide ? " wide" : ""}`, onclick: fn }, text);
      const line = (text, a, b, kind) => el("div", { class: "rel" }, text, el("button", { type: "button", title: "Undo this connection", "aria-label": `Not ${text}`, onclick: () => this.run(() => this.change("family_unlink", { a, b, kind }, "Connection removed", id)) }, "Not right"));
      const n = i => this.name(this.by.get(i));
      this.open(id, p.unknown ? "Name not known" : who, el("p", {}, [id === this.data.me ? "You" : rel && rel.charAt(0).toUpperCase() + rel.slice(1), p.photos ? `${p.photos.toLocaleString("en")} ${p.photos === 1 ? "photo" : "photos"}` : ""].filter(Boolean).join("  ·  ") || "In the tree"),
        el("div", { class: "grid" }, up.get(id).filter(i => !this.by.get(i).unknown).length < 2 && act("Add parent", () => this.ask(null, id, "parent")), act("Add partner", () => this.ask(null, id, "partner")), act("Add child", () => this.ask(null, id, "child")), act("Add brother or sister", () => this.ask(null, id, "sibling"))),
        p.photos ? act("Photos", () => this.onOpen(id), true) : null, p.hidden ? null : act(p.unknown ? "Type the name" : "Rename", () => this.rename(id), true),
        id === this.data.me || p.unknown || p.hidden ? null : act("This is me", () => this.run(() => this.change("family_me", { id }, `The tree now starts from ${who}`, id)), true),
        ...with_.get(id).map(o => { const k = down.get(id).filter(c => !up.get(c).includes(o) && up.get(c).filter(i => !this.by.get(i).unknown).length < 2); return k.length ? act(`${this.kids(k.length, k[0])} also of ${n(o)}`, () => this.share(id, o), true) : null; }),
        id === this.data.me ? null : act(p.photos ? "Take off the tree" : "Delete from the tree", () => this.run(() => this.change("family_off", { id }, p.unknown ? "Deleted" : `${who} is off the tree${p.photos ? ". Their photos stay" : ""}`)), true),
        ...up.get(id).map(i => line(`Child of ${n(i)}`, i, id, "parent")), ...with_.get(id).map(i => line(`Partner of ${n(i)}`, id, i, "partner")), ...down.get(id).map(i => line(`Parent of ${n(i)}`, id, i, "parent")));
    }
    kids(n, one) { return n === 1 ? `${this.name(this.by.get(one))} is` : `The ${n} children are`; }
    share(id, o) { const a = this.name(this.by.get(id)), b = this.name(this.by.get(o)); return this.run(async () => { await this.change("family_share", { id, other: o }, `Children of ${a} and ${b}`, id); }); }
    joint(r) {  // two became partners: the children of one may be the children of both
      const s = (r.share || []).find(([a, b]) => this.by.has(a) && this.by.has(b)); if (!s || this.dead) return; const [a, b, n] = s, A = this.name(this.by.get(a)), B = this.name(this.by.get(b)), one = this.f.down.get(a).find(c => !this.f.up.get(c).includes(b));
      this.open(a, n === 1 ? `Is ${this.name(this.by.get(one))} also ${B}'s child?` : `Are the ${n} children of ${A} also ${B}'s?`, el("p", {}, "Then the line comes from the middle of both."), el("div", { class: "end" }, el("button", { type: "button", class: "btn", onclick: () => this.shut() }, "No"), el("button", { type: "button", class: "main-btn", onclick: () => this.share(a, b) }, "Yes")));
    }
    ask(w, id, role) {  // w: who gets a place, or null for somebody to be typed
      const to = this.by.get(id), of = id === this.data.me ? "you" : this.name(to), whose = id === this.data.me ? "your" : `${this.name(to)}'s`;
      if (w) return this.open(id, w.name, el("p", {}, `${w.note ? `You wrote “${w.note}”. ` : ""}Who are they to ${of}?`), ...["child", "partner", "parent", "sibling"].map(r =>
        el("button", { type: "button", class: "do wide", onclick: () => this.run(() => this.change("family_add", { to: id, role: r, person: w.id }, `${w.name} is ${whose} ${ROLE[r]}`, w.id).then(x => this.joint(x))) }, ROLE[r].charAt(0).toUpperCase() + ROLE[r].slice(1))),
        el("div", { class: "end" }, el("button", { type: "button", class: "btn", onclick: () => { this.shut(); this.hold(null); } }, "Cancel")));
      const input = el("input", { class: "field", placeholder: role === "parent" ? "Name, or empty if not known" : "Name", "aria-label": "Name", list: "fam-names", autocomplete: "off" }), names = el("datalist", { id: "fam-names" });
      const mates = role === "child" ? this.f.with_.get(id) : [], other = mates.length > 1 && el("select", { class: "field", "aria-label": "With whom" }, el("option", { value: "", selected: true, disabled: true }, "With whom?"), ...mates.map(i => el("option", { value: i }, `With ${this.name(this.by.get(i))}`)), el("option", { value: 0 }, "With somebody else, or not known"));
      if (other) other.required = true;
      const form = el("form", {}, names, input, other, el("div", { class: "end" }, el("button", { type: "button", class: "btn", onclick: () => this.menu(id) }, "Back"), el("button", { class: "main-btn" }, "Add")));
      form.onsubmit = e => { e.preventDefault(); this.run(async () => { const text = input.value.trim(), r = await this.change("family_add", { to: id, role, name: text, other: other ? +other.value : undefined }, `${text || "Somebody unknown"} is ${whose} ${ROLE[role]}`, true); this.joint(r); return r; }); };
      this.open(id, `${whose.charAt(0).toUpperCase() + whose.slice(1)} ${ROLE[role]}`, el("p", {}, "Type a name. People you named in photos come up by themselves."), form); this.everybody(names);
    }
    everybody(list) { this.api("people?show=1").then(d => list.replaceChildren(...d.people.filter(p => !/^(\?|Forgot) \d+$/.test(p.name)).map(p => el("option", { value: p.name })))).catch(() => {}); }
    rename(id) {
      const p = this.by.get(id), input = el("input", { class: "field", "aria-label": "Name", list: p.unknown ? "fam-names" : null, autocomplete: "off", value: p.full || "" }), names = el("datalist", { id: "fam-names" });
      const form = el("form", {}, names, input, el("div", { class: "end" }, el("button", { type: "button", class: "btn", onclick: () => this.menu(id) }, "Back"), el("button", { class: "main-btn" }, "Save")));
      form.onsubmit = e => { e.preventDefault(); this.run(() => this.change("family_name", { id, name: input.value.trim() }, `Saved as ${input.value.trim()}`, true)); };
      this.open(id, p.unknown ? "Who is this?" : "Rename", form); input.select(); if (p.unknown) this.everybody(names);
    }
    drawCard() {  // at the start: who you are, and what the notes say
      this.card?.remove(); this.card = null; const { me, start } = this.data;
      if (start?.me && !this.later) {
        const tick = (p, kind) => el("label", {}, el("input", { type: "checkbox", checked: true, "data-kind": kind, value: p.id }), this.face(p), el("span", {}, p.name), el("small", {}, p.note));
        const list = [...start.parents.map(p => tick(p, "parents")), ...start.siblings.map(p => tick(p, "siblings"))];
        this.card = el("form", { class: "begin" }, el("h2", {}, me == null ? "Start your family tree" : "More for your tree"), el("p", {}, `This is what your notes say, seen from ${start.me.name}. Take out what is wrong.`), ...list,
          el("div", { class: "end" }, el("button", { type: "button", class: "btn", onclick: () => { this.later = true; if (me == null) this.run(() => this.change("family_me", { id: start.me.id }, `The tree starts with ${start.me.name}`, start.me.id)); else { this.drawCard(); this.drawTray(); } } }, me == null ? "Start empty" : "Not now"), el("button", { class: "main-btn" }, "Put them in")));
        this.card.onsubmit = e => { e.preventDefault(); const pick = k => [...this.card.querySelectorAll(`[data-kind=${k}]:checked`)].map(i => +i.value), a = pick("parents"), b = pick("siblings"); this.later = a.length + b.length < list.length; this.run(() => this.change("family_start", { me: start.me.id, parents: a, siblings: b }, "Your family is in the tree", start.me.id).then(() => this.fit())); };
      } else if (me == null) {
        const input = el("input", { class: "field", placeholder: "Your name", "aria-label": "Your name", list: "fam-names", autocomplete: "off", required: true }), names = el("datalist", { id: "fam-names" });
        this.card = el("form", { class: "begin" }, el("h2", {}, "Who are you?"), el("p", {}, "The tree grows from you. Choose your name from the people in your photos."), names, input, el("div", { class: "end" }, el("button", { class: "main-btn" }, "Start")));
        this.card.onsubmit = e => { e.preventDefault(); this.run(async () => {
          const want = input.value.trim().toLowerCase(), p = (await this.api("people?show=1")).people.find(p => p.name.toLowerCase() === want || (p.also || []).some(n => n.toLowerCase() === want));
          if (!p) throw new Error("Nobody under People has this name. Name yourself there first"); await this.change("family_me", { id: p.id }, `The tree starts with ${p.name}`, p.id); }); };
        this.everybody(names);
      }
      if (this.card) { this.root.append(this.card); this.card.querySelector("input:not([type=checkbox])")?.focus(); }
    }
  }
  return FamilyTree;
})();
