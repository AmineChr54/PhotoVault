"use strict";
const $ = (s, el = document) => el.querySelector(s);
const main = $("#main"), tools = $("#tools"), viewer = $("#viewer"), dialog = $("#dialog");
const PAGES = { periods: ["Life", "life"], photos: ["Photos", "photos"], search: ["Search", "search"], map: ["Map", "pin"], people: ["People", "people"], care: ["Care", "care"] };
const TOP = 64;  // the bar floats over this much of the page
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
let lib = null, periodList = [], covers = {}, filter = { kind: "", camera: "" }, view = null;

/* ---------- helpers ---------- */
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) el[k] = v;
    else if (k === "class") el.className = v;
    else if (v === true) el.setAttribute(k, "");
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  el.append(...kids.filter(k => k != null && k !== false));
  return el;
}
async function api(name, body) {
  const r = await fetch("/api/" + name, body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({ error: "Photo Vault did not answer" }));
  if (!r.ok) throw new Error(data.error || "Something went wrong");
  return data;
}
const ICONS = {
  check: "M5 12.500l4.500 4.500L19 7.500", life: "M4 17c4-9 6 3 9-5s4-5 7-7M4 21h16", photos: "M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4", people: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21c1-5 4-7 8-7s7 2 8 7",
  care: "M12 3l8 3v6c0 5-3.500 8-8 9.500C7.500 20 4 17 4 12V6zM8.500 12l2.500 2.500 4.500-5", back: "M19 12H5M11 6l-6 6 6 6", next: "M9 5l7 7-7 7", prev: "M15 5l-7 7 7 7", close: "M6 6l12 12M18 6L6 18",
  heart: "M12 20.500S3.500 15.500 3.500 9.300A4.700 4.700 0 0 1 12 6.600a4.700 4.700 0 0 1 8.500 2.700c0 6.200-8.500 11.200-8.500 11.200z", hide: "M3 3l18 18M10 5.300A9 9 0 0 1 21 12a13 13 0 0 1-2.500 3.500M6.500 6.700A13 13 0 0 0 3 12a10 10 0 0 0 13 5.700M9.900 9.900a3 3 0 0 0 4.200 4.200",
  show: "M3 12c2-4.500 5.500-6.500 9-6.500s7 2 9 6.500c-2 4.500-5.500 6.500-9 6.500S5 16.500 3 12zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z", date: "M5 6h14v14H5zM5 10h14M9 3.500V7M15 3.500V7", info: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 7.600v.1",
  aside: "M4 7h16v3H4zM5.500 10v9h13v-9M10 14h4", more: "M5.500 12h.1M12 12h.1M18.500 12h.1", talk: "M4 5h16v11h-9l-5 4v-4H4z", copy: "M4 7h6l2 2h8v10H4zM12 11.500v5M9.500 14h5", edit: "M4 20l1-4L16 5l3 3L8 19zM14 7l3 3", plus: "M12 5v14M5 12h14", phone: "M8 2.500h8a1.500 1.500 0 0 1 1.500 1.500v16a1.500 1.500 0 0 1-1.500 1.500H8A1.500 1.500 0 0 1 6.500 20V4A1.500 1.500 0 0 1 8 2.500zM10.500 18.500h3", search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM16.200 16.200L21 21", pin: "M12 21.500s-7-6.500-7-12a7 7 0 0 1 14 0c0 5.500-7 12-7 12zM12 12a2.600 2.600 0 1 0 0-5.200 2.600 2.600 0 0 0 0 5.200z",
  mic: "M12 14.500a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v5.500a3 3 0 0 0 3 3zM5.500 11.500a6.500 6.500 0 0 0 13 0M12 18v3", turn: "M4 9h11a5 5 0 0 1 0 10h-4M8 5L4 9l4 4", flip: "M12 3v18M9 7l-6 10h6zM15 7l6 10h-6z", grow: "M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7", minus: "M5 12h14" };
function icon(name) {
  const t = document.createElement("template");
  t.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${ICONS[name]}"/></svg>`; return t.content.firstChild;
}
function menu(from, items) {  // a few choices below a button
  const m = h("div", { class: "menu", popover: "auto" }, ...items.filter(Boolean).map(([label, fn]) => h("button", { type: "button", onclick: act(async () => { m.hidePopover(); await fn(); }) }, label))), r = from.getBoundingClientRect();
  (from.closest("dialog") || document.body).append(m); m.showPopover(); m.addEventListener("toggle", e => { if (e.newState === "closed") m.remove(); });
  m.style.left = Math.max(8, Math.min(r.left, innerWidth - m.offsetWidth - 8)) + "px"; m.style.top = (r.bottom + 6 + m.offsetHeight > innerHeight ? r.top - 6 - m.offsetHeight : r.bottom + 6) + "px"; m.firstChild.focus();
}
const ico = (name, label, onclick, props = {}) => h("button", { class: "ico", title: label, "aria-label": label, onclick, ...props }, icon(name));
const thumb = (id, v, s) => `/thumb/${id}?v=${v}${s ? "&s=" + s : ""}`;
const still = matchMedia("(prefers-reduced-motion: reduce)");
const SPRING = "linear(0, .035 2.1%, .281 6.7%, .723 12.9%, .938 16.7%, 1.05, 1.085 24.3%, 1.075 29.9%, 1.022 39.6%, .992 51%, 1)";
function morph(from, change, target) {  // a picture grows out of the place it was in, and back
  if (!document.startViewTransition || still.matches || !from?.isConnected) return change();
  let to = null; from.style.viewTransitionName = "photo";
  document.startViewTransition(() => { from.style.viewTransitionName = ""; change(); to = target(); if (to) to.style.viewTransitionName = "photo"; })
    .finished.finally(() => { if (to) to.style.viewTransitionName = ""; });
}
const spot = Object.assign(document.createElement("canvas"), { width: 6, height: 6 }).getContext("2d", { willReadFrequently: true });
function tone(img) {  // the picture's own colour, for the light around it
  if (img.tone) return img.tone; if (!img.complete || !img.naturalWidth) return null;
  spot.drawImage(img, 0, 0, 6, 6); const d = spot.getImageData(0, 0, 6, 6).data, c = [0, 0, 0]; let w = 0;
  for (let i = 0; i < d.length; i += 4) { const k = 12 + Math.max(d[i], d[i + 1], d[i + 2]) - Math.min(d[i], d[i + 1], d[i + 2]); w += k; for (let j = 0; j < 3; j++) c[j] += d[i + j] * k; }
  return img.tone = `rgb(${c.map(x => Math.round(x / w)).join(" ")})`;
}
let toastTimer;
function toast(text, label, fn, more) {  // more: [label, what it does] of a second button
  const t = $("#toast"); t.hidden = false; if (label === "Undo") fn = didStep(fn, true);
  t.replaceChildren(text, ...(label ? [h("button", { class: "btn", onclick: () => { t.hidden = true; fn(); } }, label)] : []), ...(more ? [h("button", { class: "btn", onclick: () => { t.hidden = true; more[1](); } }, more[0])] : []));
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.hidden = true, Math.max(label ? 9000 : 5000, t.textContent.length * 60));  // long texts need longer
}
const pend = e => {  // the button that was pressed shows that something is going on, if it takes longer than a blink. Not while it asks something
  const b = e instanceof Event && e.currentTarget; if (!(b instanceof HTMLButtonElement) || b.matches(".shutter, .tile, .check, #brand")) return () => {};
  const late = setTimeout(() => { if (!$("dialog[open]") || b.closest("dialog")) { b.classList.add("pending"); b.setAttribute("aria-busy", "true"); } }, 220); return () => { clearTimeout(late); b.classList.remove("pending"); b.removeAttribute("aria-busy"); };
};
const act = fn => async (...a) => { const done = pend(a[0]); try { await fn(...a); } catch (e) { toast(e.message); if (e.message.startsWith("The library has changed")) { dialog.close(); await reload(); } } finally { done(); } };
const num = n => n.toLocaleString("en");
const count = (n, one, many) => `${num(n)} ${n === 1 ? one : many}`;
const monthName = ym => `${MONTHS[+ym.slice(5, 7) - 1]} ${ym.slice(0, 4)}`;
const dayName = d => `${+d.slice(8, 10)} ${monthName(d)}`;
const about = d => `About ${d.slice(0, 4)}`;  // the user only knows roughly when it was
function span(p) {
  const a = p.first_day, b = p.last_day;
  if (!b) return `Since ${monthName(a)}`;
  if (a.slice(0, 7) === b.slice(0, 7)) return monthName(a);
  const y = a.slice(0, 4) === b.slice(0, 4);
  return `${y ? MONTHS[+a.slice(5, 7) - 1] : monthName(a)} – ${monthName(b)}`;
}

/* ---------- timeline: draws only the rows on screen, so 100,000 photos cost the same as 100 ---------- */
const SIZES = [72, 110, 150, 190, 270, 380];  // photo size per zoom step; the smallest groups by year, the largest two by day
let zoom = 3;
class Timeline {
  constructor(items, title, sub, cover, opts = {}) {
    this.flat = opts.flat; this.top = opts.top; this.extra = opts.extra; this.picker = opts.picker;  // flat: no months, the order means something else (best match first)
    this.items = items;           // indexes into lib
    this.lane = h("div", { id: "lane" });
    this.bubble = h("div", { class: "bubble" }); this.knob = h("div", { class: "knob" }, this.bubble); this.rail = h("div", { id: "rail" });
    this.live = new Map();
    this.title = title; this.sub = sub; this.cover = cover;
    main.replaceChildren(this.lane, this.rail);
    this.lane.className = "fresh"; setTimeout(() => this.lane.classList.remove("fresh"), 1100);
    this.layout();
    this.rail.onpointerdown = e => {
      if (e.button) return; e.preventDefault(); this.rail.setPointerCapture(e.pointerId); this.rail.classList.add("drag");
      const to = m => { const b = this.rail.getBoundingClientRect(); main.scrollTop = Math.max(0, Math.min(1, (m.clientY - b.top) / b.height)) * this.far; };
      to(e); this.rail.onpointermove = to; this.rail.onpointerup = this.rail.onpointercancel = () => { this.rail.onpointermove = null; this.rail.classList.remove("drag"); };
    };
    this.onscroll = () => {
      this.rail.classList.add("busy"); clearTimeout(this.calm); this.calm = setTimeout(() => this.rail.classList.remove("busy"), 1200); if (!this.frame) this.frame = requestAnimationFrame(() => { this.frame = 0; this.draw(); }); };
    this.onresize = () => { const pos = main.scrollTop > 200 ? this.first() : -1; this.layout(); if (pos >= 0) this.scrollToItem(pos); };
    main.addEventListener("scroll", this.onscroll, { passive: true });
    addEventListener("resize", this.onresize);
    this.lane.onpointermove = e => lean(this.tileAt(e), e);
    this.lane.onpointerleave = () => lean(null);
    this.lane.onpointerdown = e => { const t = e.button === 0 && e.target.closest(this.picker && e.pointerType === "mouse" && !e.target.closest(".enlarge") ? ".tile" : ".check") && this.tileAt(e); if (t) { e.preventDefault(); dragPick(this, t, e); } };
  }
  tileAt(e) { const t = document.elementFromPoint(e.clientX, e.clientY)?.closest?.(".tile"); return t && this.lane.contains(t) ? t : null; }
  zoomTo(step, at) {  // the photo under the pointer (or the first one on screen) stays where it is
    step = Math.max(0, Math.min(SIZES.length - 1, step)); if (step === zoom) return;
    const tile = at && this.tileAt(at), pos = tile ? +tile.dataset.pos : this.first();
    const off = this.row(pos).y - main.scrollTop, was = new Map();
    for (const t of this.lane.querySelectorAll(".tile")) { const r = t.getBoundingClientRect(); if (r.bottom > 0 && r.top < innerHeight) was.set(t.dataset.id, r); }
    zoom = step; this.layout(); main.scrollTop = this.row(pos).y - off; this.draw(); drawZoom();
    if (still.matches) return;
    for (const t of this.lane.querySelectorAll(".tile")) {  // every photo travels from its old place to its new one
      const r = t.getBoundingClientRect(), o = was.get(t.dataset.id); if (r.bottom < 0 || r.top > innerHeight) continue;
      t.animate(o ? [{ transformOrigin: "0 0", transform: `translate(${o.x - r.x}px,${o.y - r.y}px) scale(${o.width / r.width})` }, { transformOrigin: "0 0", transform: "none" }] : [{ opacity: 0 }, { opacity: 1 }],
        { duration: 300, easing: "cubic-bezier(.2,0,0,1)" });
    }
  }
  swap(items) {  // other items in place: pictures on screen stay, the spot stays, and the rest closes up
    const old = this.ids, from = this.first(), was = new Map(), now = new Map(items.map((ix, pos) => [lib.id[ix], pos])), off = this.row(from).y - main.scrollTop;
    this.spare = new Map();
    for (const t of this.lane.querySelectorAll(".tile")) {
      const m = t.querySelector("img"), r = t.getBoundingClientRect(); if (m?.complete) this.spare.set(m.getAttribute("src"), m);
      if (r.bottom > 0 && r.top < innerHeight) was.set(+t.dataset.id, [r, t]);
    }
    const next = p => { let k = p; while (k < old.length && !now.has(old[k])) k++; return k < old.length ? now.get(old[k]) : items.length - 1; };
    const to = next(from), here = main.scrollTop, part = this.heads.findLast(b => b.start <= from); this.items = items;
    this.layout(() => {  // the month stays where it is, so only what comes after the gap moves; if rows above are gone, the photo stays
      const same = this.heads.find(b => b.ym === part?.ym), by = same ? here + same.y - part.y : here, photo = this.row(to).y - off;
      main.scrollTop = from && Math.abs(photo - by) > this.size + 3 ? photo : by; }); this.spare = null;
    if (shown?.tl === this) { const id = old[shown.pos], gone = !now.has(id); shown.pos = next(shown.pos); if (gone) showItem(); return; }
    if (still.matches) return;
    const ease = { duration: 320, easing: "cubic-bezier(.2,0,0,1)" }, base = this.lane.getBoundingClientRect();
    for (const t of this.lane.querySelectorAll(".tile")) {
      const r = t.getBoundingClientRect(), o = was.get(+t.dataset.id)?.[0]; if (r.bottom < 0 || r.top > innerHeight || (o && o.x === r.x && o.y === r.y)) continue;
      t.animate(o ? [{ transform: `translate(${o.x - r.x}px,${o.y - r.y}px)` }, { transform: "none" }] : [{ opacity: 0 }, { opacity: 1 }], ease);
    }
    for (const [id, [r, t]] of was) if (!now.has(id)) {  // what left shrinks away where it was
      const ghost = t.cloneNode(true); ghost.removeAttribute("data-id"); ghost.inert = true; ghost.classList.remove("on");
      Object.assign(ghost.style, { position: "absolute", left: r.x - base.x + "px", top: r.y - base.y + "px", height: r.height + "px", zIndex: 1 }); this.lane.append(ghost);
      ghost.animate([{ opacity: 1 }, { opacity: 0, transform: "scale(.6)" }], { ...ease, duration: 220, fill: "forwards" }).finished.then(() => ghost.remove(), () => ghost.remove());
    }
  }
  row(pos) { return this.blocks.find(b => b.n && pos < b.from + b.n) || { y: 0 }; }
  destroy() { main.removeEventListener("scroll", this.onscroll); removeEventListener("resize", this.onresize); cancelAnimationFrame(this.frame); }
  layout(place) {  // place: where to scroll before anything is drawn
    this.ids = this.items.map(i => lib.id[i]);
    const width = main.clientWidth, gap = 2;
    const cols = Math.max(2, Math.round(width / SIZES[zoom]));
    this.size = (width - gap * (cols - 1)) / cols;
    this.blocks = [];
    let y = this.title ? 0 : this.top ?? TOP - 20, prev = null, row = null, head = null;
    const part = zoom === 0 ? 4 : zoom >= 4 ? 10 : 7, label = zoom === 0 ? d => d : zoom >= 4 ? dayName : monthName;
    if (this.title) { const tall = this.cover ? Math.round(main.clientHeight * .56) : 176; this.blocks.push({ y, h: tall, big: true }); y += tall; }
    const years = [], heads = [];
    this.items.forEach((ix, pos) => {
      const ym = this.flat ? "" : lib.rough[ix] && zoom ? lib.day[ix].slice(0, 4) + "~" : lib.day[ix].slice(0, part);
      if (ym !== prev) {
        prev = ym;
        if (row) y += this.size + gap;
        if (this.flat) { head = {}; row = null; } else {
        head = { y, h: 58, head: ym ? ym.endsWith("~") ? about(ym) : label(ym) : "No date", ym, start: pos }; this.blocks.push(head);
        heads.push(head); if (ym.slice(0, 4) !== years.at(-1)?.year) years.push({ year: ym.slice(0, 4), y });
        y += 58; row = null; }
      }
      if (!row || row.n === cols) {
        if (row) y += this.size + gap;
        row = { y, h: this.size, from: pos, n: 0 }; this.blocks.push(row);
      }
      row.n++; head.end = pos;
    });
    if (row) y += this.size;
    this.lane.style.height = y + 120 + "px";
    this.lane.replaceChildren(); this.live.clear();
    this.heads = heads; this.far = Math.max(1, y + 120 - main.clientHeight);
    const tall = this.rail.clientHeight; let last = -99;
    this.rail.hidden = this.far < main.clientHeight;
    this.rail.replaceChildren(...years.filter(m => { const at = Math.min(1, m.y / this.far) * tall; if (at - last < 24 || at > tall - 8) return false; last = at; return true; })
      .map(m => h("button", { style: `top:${Math.min(1, m.y / this.far) * 100}%`, onclick: () => main.scrollTo({ top: m.y - 8 }) }, m.year || "None")), this.knob);
    place?.(); this.draw();
  }
  find(y) { let a = 0, b = this.blocks.length; while (a < b) { const m = (a + b) >> 1; this.blocks[m].y + this.blocks[m].h < y ? a = m + 1 : b = m; } return a; }
  first() { for (let i = this.find(main.scrollTop + TOP); i < this.blocks.length; i++) if (this.blocks[i].n) return this.blocks[i].from; return 0; }
  scrollToItem(pos) {  // only moves if the row is not on screen already
    const b = this.blocks.find(b => b.n && pos < b.from + b.n);
    if (b && (b.y < main.scrollTop || b.y + b.h > main.scrollTop + main.clientHeight)) { main.scrollTop = b.y - 140; this.draw(); }
  }
  draw() {
    const top = main.scrollTop, tall = main.clientHeight, keep = new Set();
    for (let i = this.find(top - tall * .7); i < this.blocks.length && this.blocks[i].y < top + tall * 1.7; i++) {
      keep.add(i);
      if (!this.live.has(i)) { const el = this.make(this.blocks[i]); this.live.set(i, el); this.lane.append(el); }
    }
    for (const [i, el] of this.live) if (!keep.has(i)) { el.querySelectorAll("img").forEach(m => { if (!m.complete) m.src = ""; }); el.remove(); this.live.delete(i); }
    const at = this.heads.findLast(b => b.y <= top + TOP - 20) || this.heads[0];
    this.knob.style.top = Math.min(1, top / this.far) * 100 + "%"; this.bubble.textContent = at?.head || "";
    where(top < 40 || (this.title && at && at.y > top + TOP) ? "Photo Vault" : at?.head);
  }
  make(b) {
    const style = `top:${b.y}px;height:${b.h}px`;
    if (b.big) return h("div", { class: "hero", style }, this.cover && h("img", { src: thumb(this.cover.id, this.cover.v, "l"), alt: "" }), h("div", { class: "over" }, h("h1", {}, this.title), h("span", {}, this.sub), this.extra?.()));
    if (b.head) return h("div", { class: "head", style }, h("b", {}, b.head), h("button", { class: "dim", onclick: () => {
      const ids = this.items.slice(b.start, b.end + 1).map(i => lib.id[i]), on = !ids.every(i => picked.has(i));
      ids.forEach(i => on ? picked.add(i) : picked.delete(i)); drawPicks(); } }, "Select"));
    const row = h("div", { class: "row", style });
    for (let i = 0; i < b.n; i++) {
      const pos = b.from + i, ix = this.items[pos], day = lib.day[ix];
      const src = thumb(lib.id[ix], lib.v[ix], this.size * devicePixelRatio > 460 ? "m" : ""), img = this.spare?.get(src) || h("img", { alt: "", src, decoding: "async", draggable: "false" });
      img.onerror = () => img.remove();
      const id = lib.id[ix];
      row.append(h("button", { class: picked.has(id) ? "tile on" : "tile", style: `width:${this.size}px;--i:${Math.min(pos - (this.from0 ??= pos), 40)}`, "data-pos": pos, "data-id": id,
        onclick: e => { if (e.target.closest(".check") || (this.picker && e.pointerType === "mouse" && !e.target.closest(".enlarge"))) return; if (e.target.closest(".enlarge")) openViewer(this, pos, img); else if (this.picker || picked.size || e.ctrlKey || e.shiftKey) pick(this, pos, e.shiftKey); else openViewer(this, pos, img); },
        onkeydown: e => { if (e.key === "x") pick(this, pos, false); else if (this.picker && e.key === "Enter") { e.preventDefault(); openViewer(this, pos, img); } },
        "aria-label": `${lib.video[ix] ? "Video" : "Photo"}${day ? ", " + (lib.rough[ix] ? about(day) : dayName(day)) : ", no date"}` }, img, h("span", { class: "check", "aria-hidden": "true" }), this.picker ? h("span", { class: "enlarge", title: "Look at it (Enter)" }, icon("grow")) : null, lib.video[ix] ? h("i") : null, lib.favorite[ix] ? h("em", { "aria-label": "Favourite" }, icon("heart")) : null));
    }
    return row;
  }
}
let leaning = null;
function lean(tile, e) {  // the photo under the pointer lifts, leans towards it and glows in its own colour
  if (tile !== leaning) { leaning?.style.removeProperty("--lx"); leaning?.style.removeProperty("--ly"); leaning = tile; const img = tile?.querySelector("img"), c = img && tone(img); if (c) tile.style.setProperty("--tint", c); }
  if (!tile || still.matches || picked.size) return;
  const w = tile.offsetWidth, k = Math.min(1, 190 / w), r = tile.parentElement.getBoundingClientRect();
  tile.style.setProperty("--lift", 1 + Math.min(.14, 14 / w));
  tile.style.setProperty("--ly", `${((e.clientX - r.left - tile.offsetLeft) / w - .5) * 11 * k}deg`); tile.style.setProperty("--lx", `${(.5 - (e.clientY - r.top) / w) * 11 * k}deg`);
}
function select(items) {
  const cam = filter.camera === "" ? -1 : lib.cameras.indexOf(filter.camera);
  const kind = { "": () => true, "0": i => !lib.video[i], "1": i => lib.video[i], favorite: i => lib.favorite[i], hidden: () => true }[filter.kind];
  return items.filter(i => !lib.gone?.has(lib.id[i]) && !!lib.hidden[i] === (filter.kind === "hidden") && kind(i) && (cam < 0 || lib.camera[i] === cam));
}
const all = () => lib.id.map((_, i) => i);

/* ---------- selecting: tick, Ctrl or Shift click, drag over ticks, a whole month, Ctrl+A ---------- */
const picked = new Set();
let pickFrom = -1;
function pick(tl, pos, range) {
  const id = lib.id[tl.items[pos]], on = range || !picked.has(id);
  const a = range && pickFrom >= 0 ? Math.min(pickFrom, pos) : pos, b = range && pickFrom >= 0 ? Math.max(pickFrom, pos) : pos;
  for (let i = a; i <= b; i++) on ? picked.add(lib.id[tl.items[i]]) : picked.delete(lib.id[tl.items[i]]);
  pickFrom = pos; drawPicks();
}
function dragPick(tl, tile, e) {
  const from = +tile.dataset.pos, before = new Set(picked), on = !before.has(+tile.dataset.id);
  if (e.shiftKey) return pick(tl, from, true);
  let last = e, timer = 0;
  const update = () => {
    const t = tl.tileAt(last), to = t ? +t.dataset.pos : null; if (to === null) return;
    picked.clear(); before.forEach(i => picked.add(i));
    for (let i = Math.min(from, to); i <= Math.max(from, to); i++) on ? picked.add(lib.id[tl.items[i]]) : picked.delete(lib.id[tl.items[i]]);
    drawPicks();
  };
  const move = ev => { last = ev; update(); };
  const stop = () => { clearInterval(timer); removeEventListener("pointermove", move); removeEventListener("pointerup", stop); removeEventListener("pointercancel", stop); };
  timer = setInterval(() => { const r = main.getBoundingClientRect(), d = last.clientY < r.top + TOP ? -24 : last.clientY > r.bottom - 50 ? 24 : 0; if (d) { main.scrollTop += d; update(); } }, 30);
  addEventListener("pointermove", move); addEventListener("pointerup", stop); addEventListener("pointercancel", stop);
  pickFrom = from; update();
}
function clearPicks() { picked.clear(); pickFrom = -1; drawPicks(); }
function unpick(ids) { ids.forEach(i => picked.delete(i)); pickFrom = -1; drawPicks(); }  // done with these. What else is selected stays: they can be one photo that was opened from the selection
function dropPicks() {  // by Escape or Cancel: one key must not throw away long work
  const was = [...picked], v = lib.version; clearPicks();
  if (was.length > 3) toast(`Selection of ${num(was.length)} cleared`, "Undo", act(() => pickAgain(was, v)));
}
async function pickAgain(ids, v) { if (v !== lib.version) ids = (await api("follow", { ids, lib: v })).ids; const at = new Set(lib.id); ids.forEach(i => { if (at.has(i)) picked.add(i); }); drawPicks(); }
/* What is selected is kept by the server all the time, for each page, until it is used or cleared. */
let keeping = 0, kept = Promise.resolve(), unsaved = null;
function savePicks() { clearTimeout(keeping); const body = unsaved; unsaved = null; if (body) kept = kept.then(() => api("save_picks", body)).catch(() => {}); return kept; }
function keepPicks() {  // also what is on its way into quarantine: if that fails, it is selected again
  if (!view?.picks || !lib) return; clearTimeout(keeping); keeping = setTimeout(savePicks, 300);
  unsaved = { page: view.picks, lib: lib.version, ids: [...new Set([...picked, ...asides.flatMap(a => a.page === view.picks ? a.ids : [])])] };
}
async function bringPicks() {  // after the page is drawn
  const here = view, page = location.hash.slice(1) || "periods"; await savePicks();
  const { ids } = await api(`picks?page=${encodeURIComponent(page)}&lib=${lib.version}`).catch(() => ({ ids: [] })); if (view !== here) return;
  const on = new Set(here.tl?.ids || []), back = ids.filter(i => on.has(i)); here.picks = page;
  if (back.length) { const fresh = !picked.size; back.forEach(i => picked.add(i)); drawPicks(); if (fresh && !reloading) toast(`Your selection is still here: ${count(back.length, "item", "items")}`, "Clear", dropPicks); } else if (picked.size) keepPicks();
}
function drawPicks() {
  keepPicks();
  main.classList.toggle("picking", picked.size > 0);
  main.querySelectorAll(".tile").forEach(t => t.classList.toggle("on", picked.has(+t.dataset.id)));
  const bar = $("#picks"); bar.hidden = !picked.size; bar.classList.toggle("ages", !!view?.bar); document.body.classList.toggle("choosing", picked.size > 0); if (!picked.size) return; if (view.bar) return view.bar(bar);
  const ids = [...picked], ix = new Map(lib.id.map((id, i) => [id, i])), every = key => ids.every(id => lib[key][ix.get(id)]);
  const sel = { ids, lib: lib.version }, fav = every("favorite"), hid = every("hidden"), b = (name, label, fn) => h("button", { onclick: act(fn) }, icon(name), h("span", {}, label));
  bar.replaceChildren(h("b", {}, `${num(ids.length)} selected`),
    b("heart", fav ? "Not a favourite" : "Favourite", () => setMark(sel, "favorite", !fav)), b(hid ? "show" : "hide", hid ? "Show again" : "Hide", () => setMark(sel, "hidden", !hid)),
    b("date", "Change date", () => changeDate(sel)), b("copy", "Copy to folder", async () => { const r = await api("copy_to", sel); if (!r.cancelled) poll(); }),
    view.person ? b("people", `Not ${view.person.name}`, () => somebodyElse(view.person, sel)) : "", view.pet ? b("people", view.pet.no ? `This is ${view.pet.name}` : `Not ${view.pet.name}`, () => petPicks(view.pet, sel)) : "",
    view.keep ? b("check", "Keep", () => keepThem(sel)) : "", b("aside", "Set aside", () => setAside(sel)), b("close", "Cancel", dropPicks));
}
async function keepThem(sel) {  // they leave this page of Tidy up and are not suggested again
  const here = view, ids = [...sel.ids]; changes++; here.forget(ids); unpick(ids); here.redraw();
  const back = () => { changes++; here.forget(ids, true); if (view === here) here.redraw(); };
  try { await api("keep", { ...sel, ids }); } catch (e) { back(); if (view === here) await pickAgain(ids, sel.lib); throw e; }
  toast(ids.length > 1 ? `${num(ids.length)} items stay. They won't be suggested again` : "It stays. It won't be suggested again", "Undo", act(async () => { await api("keep", { ...sel, ids, undo: true }); back(); toast("Suggested again"); }));
}
let changes = 0;  // what the page changed by itself: a list that was asked for before that is out of date
async function setMark(sel, key, on, quiet) {  // shown at once, taken back if it could not be saved
  const ids = [...sel.ids], mine = lib, at = new Map(lib.id.map((id, i) => [id, i])), was = ids.map(id => lib[key][at.get(id)]);
  const put = value => { changes++; ids.forEach((id, n) => { if (at.has(id)) mine[key][at.get(id)] = value(n); }); if (lib === mine) view.redraw?.(); };
  unpick(ids); put(() => on ? 1 : 0);
  let done = ids;
  try {
    const r = await api("mark", { ids, lib: sel.lib, [key]: on }), ok = new Set(r.ids); done = ids.filter(i => ok.has(i));
    if (done.length < ids.length) { put(n => ok.has(ids[n]) ? (on ? 1 : 0) : was[n]); toast(`${count(ids.length - done.length, "photo", "photos")} changed or gone since. Nothing was done with ${ids.length - done.length === 1 ? "it" : "them"}`); }
  } catch (e) { put(n => was[n]); if (ids.length > 1) await pickAgain(ids, sel.lib); throw e; }
  if (key === "favorite" && !quiet && done.length) didStep(act(() => setMark({ ids: done.filter(id => !!was[ids.indexOf(id)] !== on), lib: lib.version }, key, !on, true)));
  if (key === "hidden" && !quiet) toast((on ? `${count(done.length, "item", "items")} hidden. Find them with the filter Hidden.` : `${count(done.length, "item is", "items are")} back`) + (done.length < ids.length ? ` ${num(ids.length - done.length)} changed or gone since.` : ""), "Undo", act(() => setMark({ ids: done, lib: lib.version }, key, !on, true)));
}
const asides = [];  // waiting to be moved into quarantine, one after the other
async function finished() {  // what was just started next to the long jobs; its progress shows only if it takes a while
  const since = Date.now();
  for (;;) {
    const j = await api("job?short=1");
    if (!j.running) { hideJob(); if (j.error) throw new Error(j.error); return j.result || {}; }
    if (Date.now() - since > 350) showJob(j, { short: true });
    await new Promise(r => setTimeout(r, 120));
  }
}
async function putAside(sel, suggested) {  // they leave the page at once, the files follow in the background
  const show = (ids, back) => { changes++; lib.gone ??= new Set(); ids.forEach(i => back ? lib.gone.delete(i) : lib.gone.add(i)); view.redraw?.(); };
  asides.push({ ids: [...sel.ids], lib: sel.lib, suggested, page: view.picks }); unpick(sel.ids); show(sel.ids);
  if (asides.length > 1) return;
  const ops = []; let moved = 0, skipped = 0;
  try {
    while (asides.length) { await api("set_aside", asides[0]); const r = await finished(); asides.shift(); ops.push(r.op); moved += r.moved; skipped += r.skipped; }
    keepPicks();
  } catch (e) {  // nothing is lost: they are back, and selected as before
    const all = asides.splice(0); all.forEach(a => show(a.ids, true)); for (const a of all) if (a.page === view.picks) await pickAgain(a.ids, a.lib);
    throw new Error(`${e.message}. Your selection is still here.`.replace("..", "."));
  }
  toast(`${count(moved, "item", "items")} set aside` + (skipped ? `, ${num(skipped)} could not be moved` : ""), moved ? "Undo" : null, act(async () => {
    for (const id of ops.reverse()) { await api("undo", { id, short: true }); await finished(); }
    toast("Back where they were"); changes++; await sync();
  }));
  refreshSoon();
}
let reloading = 0;
async function reload() {  // until the page is drawn again its tiles mean positions in the old list: they become copies that react to nothing
  const y = main.scrollTop; savePicks(); if (view) view.picks = null; clearPicks(); lib = null; reloading++; main.inert = true;
  if (!view?.map) { main.replaceChildren(...[...main.childNodes].map(n => n.cloneNode(true))); main.scrollTop = y; }
  try { await route(); } finally { if (!--reloading) main.inert = false; }
  main.scrollTop = y;
}
async function sync() {  // the library changed: take over the new list without leaving the spot
  const here = view, before = changes; if (!here?.fresh || !lib) return reload();
  const next = await api("timeline"), use = await here.fresh(), stay = picked.size ? new Set((await api("follow", { ids: [...picked], lib: lib.version })).ids) : picked; if (view !== here) return;
  if (before !== changes) return refreshSoon();
  lib = next; use?.(); for (const id of picked) if (!stay.has(id)) picked.delete(id);
  here.redraw(); drawPicks(); if (shown) showItem();
}
function changeDate(sel) {
  const ids = sel.ids, days = ids.map(id => lib.day[lib.id.indexOf(id)]).filter(Boolean).sort(), many = ids.length > 1 && days.length > 0, undated = ids.length - days.length;
  const day = h("input", { class: "field", type: "date", required: true, value: days[0] }), shift = h("input", { type: "radio", name: "how", checked: many }), same = h("input", { type: "radio", name: "how", checked: !many });
  const save = async body => {
    const r = await api("set_date", { ...sel, ...body }); dialog.close();
    if (!body.date) { closeViewer(); unpick(ids); return poll(); }
    toast(`Date changed for ${count(r.count, "item", "items")}` + (r.left ? `. ${num(r.left)} without a date left as they were.` : "")); changes++; await sync();
  };
  const form = h("form", {}, h("h1", {}, "Change date"), h("label", {}, h("span", {}, many ? "The earliest one was taken on" : "Taken on"), day),
    many && h("div", { class: "choice" }, h("label", {}, shift, " Move the others by the same number of days (the camera's clock was wrong)" + (undated ? `. ${num(undated)} without a date stay as they are.` : "")), h("label", {}, same, " Give all of them this day")),
    h("p", { class: "dim" }, "Only Photo Vault remembers this. The files stay as they are."),
    h("div", { class: "end" }, h("button", { type: "button", class: "btn left", onclick: act(() => save({})) }, "Original date"),
      h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn" }, "Save")));
  form.onsubmit = act(async e => { e.preventDefault(); await save({ date: day.value, shift: shift.checked }); });
  dialog.replaceChildren(form); dialog.showModal();
}
function setAside(sel) {  // a few go at once, with Undo; many, and whole suggestions, only after a question
  const ids = sel.ids, suggested = view.page === "tidy" && (view.keep ? "kind" : "series"), on = new Set(view.tl?.ids || ids), unseen = ids.filter(i => !on.has(i)).length; if (ids.length <= 20 && !unseen && view.fresh) return act(putAside)(sel, suggested);
  dialog.replaceChildren(h("h1", {}, `Set aside ${count(ids.length, "item", "items")}?`), unseen ? h("p", { class: "warn" }, `${count(unseen, "of them is", "of them are")} not shown with this filter.`) : "", h("p", {}, "They leave your library and wait in quarantine. Nothing is deleted, and Undo in Care brings them back."),
    h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn", onclick: act(async () => { dialog.close(); if (view.fresh) return putAside(sel, suggested); const here = view; await api("set_aside", { ...sel, suggested }); const r = await finished(); here.busy = false; closeViewer(); unpick(ids); toast(outcome({ result: r })); if (view === here) await reload(); }) }, "Set aside")));
  dialog.showModal();
}
function drawZoom() {
  const box = $("#size"); box.hidden = !view?.tl; if (box.hidden) return; const r = $("#zoom"); if (r) return r.value = zoom;
  const size = h("input", { id: "zoom", type: "range", min: 0, max: SIZES.length - 1, value: zoom, "aria-label": "Photo size", title: "Photo size (Ctrl and mouse wheel)" });
  size.oninput = () => view.tl?.zoomTo(+size.value);
  box.replaceChildren(ico("minus", "Smaller photos", () => view.tl?.zoomTo(zoom - 1)), size, ico("plus", "Larger photos", () => view.tl?.zoomTo(zoom + 1)));
}
let wheel = 0, wheelAt = 0;
main.addEventListener("wheel", e => {
  if (!e.ctrlKey || !view?.tl) return;
  e.preventDefault(); if (e.timeStamp - wheelAt > 300) wheel = 0;
  wheelAt = e.timeStamp; wheel += e.deltaY;
  if (Math.abs(wheel) >= 40) { view.tl.zoomTo(zoom - Math.sign(wheel), e); wheel = 0; }
}, { passive: false });
addEventListener("keydown", e => {
  if (!viewer.hidden || dialog.open || $(".menu") || !view?.tl || /INPUT|SELECT|TEXTAREA/.test(e.target.tagName)) return;
  if (e.key === "Escape" && picked.size) dropPicks();
  else if (e.ctrlKey && e.key === "a") { e.preventDefault(); view.tl.items.forEach(i => picked.add(lib.id[i])); drawPicks(); }
  else if (e.key === "+" || e.key === "=" || e.key === "-") { e.preventDefault(); view.tl.zoomTo(zoom + (e.key === "-" ? -1 : 1)); }
  else if (e.key === "k" && picked.size && view.keep) act(keepThem)({ ids: [...picked], lib: lib.version });
  else if (e.key === "Delete" && picked.size && !view.bar) setAside({ ids: [...picked], lib: lib.version });
});

/* ---------- viewer ---------- */
let shown = null;
function zoomable(img, stage) {  // wheel or double click zooms to the pointer, drag moves
  let z = 1, x = 0, y = 0;
  const show = () => { img.style.setProperty("--z", z); img.style.transform = z === 1 ? "" : `translate(${x}px,${y}px) scale(${z})`; stage.classList.toggle("zoomed", z > 1); shown && (shown.big = z > 1); };
  const to = (next, e) => {
    next = Math.max(1, Math.min(10, next)); const r = stage.getBoundingClientRect();
    const cx = e ? e.clientX - r.left - r.width / 2 : 0, cy = e ? e.clientY - r.top - r.height / 2 : 0;
    x = cx - (cx - x) * next / z; y = cy - (cy - y) * next / z; z = next; if (z === 1) x = y = 0; show();
  };
  stage.addEventListener("wheel", e => { e.preventDefault(); to(z * Math.exp(-e.deltaY / 400), e); }, { passive: false });
  img.ondblclick = e => to(z > 1 ? 1 : 2.5, e);
  img.onpointerdown = e => { if (z === 1 || e.button) return; e.preventDefault(); img.setPointerCapture(e.pointerId); const sx = e.clientX - x, sy = e.clientY - y; img.onpointermove = m => { x = m.clientX - sx; y = m.clientY - sy; show(); }; img.onpointerup = img.onpointercancel = () => { img.onpointermove = null; }; };
  shown.zoom = f => to(f ? z * f : 1);
  stage.addEventListener("pointerdown", e => { if (e.target === stage && z === 1 && !shown?.unmark) leaveViewer(); });
}
const frame = () => viewer.querySelector(".frame");
function openViewer(tl, pos, img) {
  if (!lib || (view.tl && tl !== view.tl)) return;  // the list is being loaded again, its positions no longer count
  shown = { tl, pos, from: document.activeElement };
  morph(img, () => { if (!shown) return; viewer.hidden = false; showItem(); }, frame);
}
function closeViewer() { if (!shown) return; const s = shown; shown = null; clearTimeout(idle); viewer.hidden = true; viewer.className = ""; viewer.replaceChildren(); s.tl.scrollToItem(s.pos); s.from?.focus?.({ preventScroll: true }); }
function leaveViewer() {
  if (shown?.unmark) return shown.unmark();  // first out of marking a face
  if (!shown || shown.leaving) return; shown.leaving = true; const { tl, pos } = shown, id = lib.id[tl.items[pos]];
  morph(shown.big ? null : frame(), closeViewer, () => view.tl?.lane.querySelector(`[data-id="${id}"] img`));
}
function step(d) { if (!shown) return; const p = shown.pos + d; if (p < 0 || p >= shown.tl.items.length) return; shown.pos = p; showItem(); }
let idle = 0, details = false;
function wake() { viewer.classList.remove("idle"); clearTimeout(idle); idle = setTimeout(() => { if (!viewer.querySelector(":popover-open") && !dialog.open && !viewer.matches(".editing, .marking")) viewer.classList.add("idle"); }, 2600); }
viewer.addEventListener("pointermove", wake);
function fit() {  // the frame is exactly as large as the picture, so it can grow out of its tile
  const f = frame(), s = f?.parentElement; if (!f) return; const w = Math.min(s.clientWidth, s.clientHeight * shown.ratio);
  f.style.width = w + "px"; f.style.height = w / shown.ratio + "px";
}
addEventListener("resize", () => shown && fit());
const SOURCE = { exif: "saved by the camera", video: "saved in the video", filename: "from the file name", file: "from the file's time", manual: "set by you" };
const bytes = n => n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`;
function showItem() {
  const ix = shown.tl.items[shown.pos], id = lib.id[ix], v = lib.v[ix], video = lib.video[ix], sel = { ids: [id], get lib() { return lib.version; } };
  const title = h("p", {}, lib.day[ix] ? (lib.rough[ix] ? about : dayName)(lib.day[ix]) : "No date"), panel = h("aside", { "aria-label": "Details" });
  shown.unmark?.(); shown.ratio = 1; shown.zoom = null; shown.big = false; viewer.classList.toggle("open", details);
  const small = h("img", { src: thumb(id, v), alt: "", draggable: "false" }), full = video ? h("video", { src: `/file/${id}?v=${v}`, controls: true, autoplay: true }) : h("img", { src: `/file/${id}?v=${v}`, alt: "", class: "full", draggable: "false" });
  const box = h("div", { class: "frame" }, small, full);
  const shape = (w, t) => { if (w && t && shown && box.isConnected) { shown.ratio = w / t; fit(); } };
  small.onload = () => { const c = tone(small); if (c && box.isConnected) viewer.style.setProperty("--tint", c); }; if (small.complete) small.onload();
  if (video) full.onloadedmetadata = () => { shape(full.videoWidth, full.videoHeight); box.classList.add("ready"); };
  else full.onload = () => { shape(full.naturalWidth, full.naturalHeight); box.classList.add("ready"); };
  full.onerror = () => { full.remove(); box.after(h("span", { class: "note" }, video ? "This video format can't play here. Use Open." : "Only a preview can be shown here. Use Open for the photo.")); };
  const flag = (key, on, off, yes, no) => { const b = ico(lib[key][ix] ? on : off, lib[key][ix] ? yes : no, act(async () => { await setMark(sel, key, !lib[key][ix]); const is = !!lib[key][ix]; b.replaceChildren(icon(is ? on : off)); b.title = is ? yes : no; b.setAttribute("aria-label", b.title); b.classList.toggle("on", is); if (key === "favorite" && is) burst(b); })); b.classList.toggle("on", !!lib[key][ix]); return b; };
  shown.fav = flag("favorite", "heart", "heart", "Not a favourite", "Favourite"); shown.fav.classList.add("love");
  const item = (label, fn) => h("button", { onclick: act(async () => { $("#more").hidePopover(); await fn(); }) }, label);
  shown.info = ico("info", "Details", () => { details = !details; viewer.classList.toggle("open", details); setTimeout(fit, 0); });
  const rail = h("div", { class: "rail", role: "group", "aria-label": "People in this photo" });
  viewer.replaceChildren(
    h("div", { class: "stage" }, box,
      rail, shown.pos > 0 && ico("prev", "Previous", () => step(-1), { class: "ico side prev" }), shown.pos < shown.tl.items.length - 1 && ico("next", "Next", () => step(1), { class: "ico side next" })),
    h("div", { class: "bar" }, ico("back", "Back", leaveViewer), title, shown.fav, ico("date", "Change date", () => changeDate(sel)), flag("hidden", "show", "hide", "Show again", "Hide"),
      video ? "" : ico("edit", "Edit", act(() => editPhoto(ix, sel))), view?.keep ? shown.keep = ico("check", "Keep, don't suggest again (K)", act(() => keepThem(sel))) : "", ico("aside", "Set aside", () => setAside(sel)), ico("talk", "Feedback about this photo", act(() => writeFeedback(sel))), shown.info, ico("more", "More", null, { popovertarget: "more" }),
      h("div", { id: "more", popover: "auto" }, view?.period && item("Use as cover", async () => { await api("cover", { period: view.period, file: id }); toast("This picture stays the cover"); }),
        ...petItems(item, sel), item("Open in another app", () => api("reveal", { id, open: true })), item("Show in folder", () => api("reveal", { id })))), panel);
  if (!video) zoomable(box, viewer.querySelector(".stage")); fit(); wake();
  const next = shown.tl.items[shown.pos + 1];
  if (next !== undefined && !lib.video[next]) new Image().src = `/file/${lib.id[next]}?v=${lib.v[next]}`;
  const facts = () => api(`item?id=${id}`).then(r => {
    if (!title.isConnected) return; title.querySelector("small")?.remove(); const add = r.faces && !video && (() => markFace(box, sel, facts)); sideFaces(rail, r.faces || [], facts, add); const dated = r.date_taken && r.date_src !== "mtime";
    if (dated) title.textContent = r.rough ? about(r.date_taken) : `${dayName(r.date_taken)}, ${r.date_taken.slice(11, 16)}`; if (r.caption) title.append(h("small", {}, r.caption));
    const note = h("textarea", { class: "field", rows: 2, id: "caption", placeholder: "Add a caption", "aria-label": "Caption" }); note.value = r.caption;
    const save = act(async () => { if (note.value.trim() === r.caption) return; r.caption = (await api("caption", { ...sel, text: note.value })).caption; toast(r.caption ? "Caption saved" : "Caption removed"); });
    note.onchange = save; note.onkeydown = e => { e.stopPropagation(); if (e.key === "Escape" || (e.key === "Enter" && !e.shiftKey)) { e.preventDefault(); note.blur(); } };
    const fact = (a, b) => b && h("div", {}, h("dt", {}, a), h("dd", {}, b)), day = dated && new Date(+r.date_taken.slice(0, 4), +r.date_taken.slice(5, 7) - 1, +r.date_taken.slice(8, 10));
    panel.replaceChildren(h("h2", {}, dated ? (r.rough ? about : dayName)(r.date_taken) : "No date"), h("p", { class: "dim" }, dated && r.rough ? "Roughly, as you said. The day is not known." : dated ? `${day.toLocaleDateString("en", { weekday: "long" })}, ${r.date_taken.slice(11, 16)}, ${SOURCE[r.date_src] || ""}` : "Only the file's own time is known, and that is often wrong."),
      h("div", { class: "line" }, h("button", { class: "btn", onclick: () => changeDate(sel) }, "Change date"), h("button", { class: "btn", onclick: act(() => writeFeedback(sel)) }, "Something is wrong")), h("div", { class: "say" }, note, r.speech ? speakInto(note) : ""),
      ...(r.people.length ? [h("div", { class: "chips" }, ...r.people.map(p => h("button", { onclick: () => go("people", p.id) }, p.name)))] : []),
      ...(r.faces?.length ? [h("h3", {}, r.faces.length > 1 ? "Faces in this photo" : "Face in this photo"), h("div", { class: "who" }, ...r.faces.map(f => h("button", { onclick: () => whoIs(f, facts) }, h("span", { class: "round" }, h("img", { src: `/face/${f.id}`, alt: "", onerror: e => e.target.remove() })), h("span", {}, f.hidden ? "Hidden" : { stranger: "Unknown", nobody: "No person", unclear: "Can't tell" }[f.kind] || f.name || "Who?"))))]
        : video ? [] : [h("p", { class: "dim" }, r.faces ? "No face was found in this photo." : "Not searched for faces yet.")]), add && h("p", {}, h("button", { class: "btn", title: "Mark a face that was not found", onclick: add }, "Add a person")) || "",
      h("dl", {}, fact("Place", r.place), fact("Camera", r.camera), fact("Size", [r.width && r.height && `${num(r.width)} × ${num(r.height)}`, bytes(r.size)].filter(Boolean).join(", ")), fact("File", r.name), fact("Folder", r.path.slice(0, -r.name.length - 1))));
  }).catch(() => {});
  facts();
}
function markFace(box, sel, done) {  // a square around a face that was not found. Kept in parts of the picture, so it stays on the face at any zoom
  if (shown.unmark || !box.classList.contains("ready")) return;
  const square = h("div", { class: "square", hidden: true }, ...["nw", "ne", "sw", "se"].map(k => h("i", { "data-k": k }))), layer = h("div", { class: "marker" }, square), hint = h("span", { role: "status" }, "Click on the face, or drag a square around it.");
  const next = h("button", { class: "main-btn", hidden: true }, "Who is this?"), bar = h("div", { class: "marks" }, hint, h("button", { class: "btn", onclick: () => stop() }, "Cancel"), next), me = shown;
  let at = null, face = null, busy = false;  // at: left, top and side of the square. The picture is 1 high and as wide as its ratio
  const stop = () => { layer.remove(); bar.remove(); if (me.unmark === stop) { me.unmark = null; viewer.classList.remove("marking"); } };
  const spot = e => { const r = box.getBoundingClientRect(); return { x: (e.clientX - r.left) / r.height, y: (e.clientY - r.top) / r.height, px: 1 / r.height }; }, clamp = (v, most) => Math.max(0, Math.min(v, most));
  const put = (x, y, s) => { const w = me.ratio; s = Math.min(s, w, 1); at = { x: clamp(x, w - s), y: clamp(y, 1 - s), s }; face = null;
    Object.assign(square.style, { left: at.x / w * 100 + "%", top: at.y * 100 + "%", width: s / w * 100 + "%", height: s * 100 + "%" }); square.hidden = next.hidden = false; hint.textContent = "Fit the square to the face: drag it, or pull a corner."; };
  const pull = (a, p) => { const left = p.x < a.x, up = p.y < a.y, s = Math.max(12 * p.px, Math.min(Math.max(Math.abs(p.x - a.x), Math.abs(p.y - a.y)), left ? a.x : me.ratio - a.x, up ? a.y : 1 - a.y)); put(left ? a.x - s : a.x, up ? a.y - s : a.y, s); };  // from a corner that stays to the pointer
  layer.ondblclick = e => e.stopPropagation();
  layer.onpointerdown = e => {
    e.stopPropagation(); if (e.button) return; e.preventDefault(); layer.setPointerCapture(e.pointerId);
    const from = spot(e), was = at, k = e.target.dataset.k, inside = e.target === square; let dragged = false;
    const fixed = k ? { x: k[1] === "w" ? was.x + was.s : was.x, y: k[0] === "n" ? was.y + was.s : was.y } : from;
    layer.onpointermove = m => { if (!dragged && Math.hypot(m.clientX - e.clientX, m.clientY - e.clientY) < 5) return; dragged = true; const p = spot(m); if (inside) put(was.x + p.x - from.x, was.y + p.y - from.y, was.s); else pull(fixed, p); };
    layer.onpointerup = layer.onpointercancel = u => {
      layer.onpointermove = layer.onpointerup = layer.onpointercancel = null;
      if (!dragged && !inside && !k && u.type === "pointerup") { const s = was?.s || Math.min(innerWidth, innerHeight) * .2 * from.px; put(from.x - s / 2, from.y - s / 2, s); }
      if (at) next.focus({ preventScroll: true });
    };
  };
  next.onclick = act(async () => {
    if (busy) return; busy = true; try { const w = me.ratio; face ||= (await api("mark_face", { ...sel, at: [at.x / w, at.y, (at.x + at.s) / w, at.y + at.s] })).face; } finally { busy = false; }  // not disabled: it would lose the focus, and Enter would do nothing after Cancel
    if (me.unmark === stop) whoIs(face, r => { stop(); done(r); });
  });
  shown.unmark = stop; viewer.classList.add("marking"); viewer.classList.remove("idle"); box.append(layer); box.parentElement.append(bar);
}
function sideFaces(rail, faces, done, add) {  // everybody in the photo next to it: one click shows all photos of them
  const known = new Map(), rest = []; for (const f of faces) if (f.person && f.name && !f.hidden && !f.kind) known.has(f.person) || known.set(f.person, f); else if (!f.person && !f.kind) rest.push(f);
  const named = [...known.values()], list = [...named, ...rest], most = Math.min(list.length, Math.max(2, Math.min(5, named.length + 2))), one = f => h("button", { title: f.person ? `All photos of ${f.name}` : "Who is this?", class: f.person ? null : "new", onclick: () => { if (!f.person) return whoIs(f, done); if (location.hash === `#people/${f.person}`) return closeViewer(); history.replaceState({ ...history.state, photo: lib.id[shown.tl.items[shown.pos]] }, ""); go("people", f.person); } },
    h("span", { class: "round" }, h("img", { src: `/face/${f.id}`, alt: "", draggable: "false", onerror: e => e.target.remove() })), h("span", {}, f.name || "Who?"));
  rail.replaceChildren(...list.slice(0, most).map(one), ...(list.length > most ? [h("button", { title: "All faces in this photo", onclick: () => { if (!details) shown.info.click(); } }, h("span", { class: "round" }, `+${list.length - most}`), h("span", {}, "more"))] : []),
    ...(add ? [h("button", { class: "add", title: "Add a person: mark a face that was not found", "aria-label": "Add a person", onclick: add }, h("span", { class: "round" }, icon("plus")), h("span", {}, "Add a person"))] : []));
}
function burst(b) {
  if (still.matches) return;
  b.firstChild.animate([{ scale: 1 }, { scale: 1.55 }, { scale: 1 }], { duration: 500, easing: SPRING });
  for (let i = 0; i < 7; i++) { const s = h("i", { class: "spark" }, icon("heart")), a = Math.PI * (.4 + i / 6 * .55), r = 46 + Math.random() * 50; b.append(s);
    s.animate([{ transform: "scale(.2)", opacity: 1 }, { transform: `translate(${Math.cos(a) * r}px,${Math.sin(a) * r}px) scale(${.5 + Math.random() * .5})`, opacity: 0 }], { duration: 700, easing: "cubic-bezier(.1,.7,.3,1)" }).finished.then(() => s.remove(), () => {}); }
}
addEventListener("keydown", e => {
  if (viewer.hidden && !dialog.open && (e.key === "/" || (e.ctrlKey && e.key === "f")) && !/TEXTAREA|INPUT/.test(e.target.tagName)) { e.preventDefault(); return toSearch(); }
  if (viewer.hidden || dialog.open || /TEXTAREA|INPUT/.test(e.target.tagName) || viewer.querySelector(":popover-open")) return; wake();
  if (viewer.classList.contains("editing")) { if (e.key === "Escape") shown.cancel(); return; }
  if (shown.unmark && !["Escape", "+", "=", "-", "0"].includes(e.key)) return;
  if (e.key === "+" || e.key === "=") shown.zoom?.(1.4); else if (e.key === "-") shown.zoom?.(1 / 1.4); else if (e.key === "0") shown.zoom?.(0);
  else if (e.key === "f") shown.fav.click(); else if (e.key === "k" && view?.keep) shown.keep.click(); else if (e.key === "Delete") setAside({ ids: [lib.id[shown.tl.items[shown.pos]]], lib: lib.version });
  else if (e.key === "i") shown.info.click(); else if (e.key === "Escape") leaveViewer(); else if (e.key === "ArrowLeft") step(-1); else if (e.key === "ArrowRight") step(1);
});

/* ---------- pages ---------- */
function filters(redraw) {
  const choose = (label, key, opts) => { const s = h("select", { "aria-label": label, onchange: () => { filter[key] = s.value; redraw(); } }, ...opts.map(([v, t]) => h("option", { value: v }, t))); s.value = filter[key]; return s; };
  const n = lib.cameras.map(() => 0); lib.camera.forEach(c => n[c]++);
  const cams = lib.cameras.map((c, i) => [c, n[i]]).filter(([c, k]) => c && k >= 20).sort((a, b) => b[1] - a[1]);
  tools.replaceChildren(choose("Kind", "kind", [["", "Photos and videos"], ["0", "Photos"], ["1", "Videos"], ["favorite", "Favourites"], ["hidden", "Hidden"]]),
    choose("Taken with", "camera", [["", "Every camera"], ...cams.map(([c]) => [c, c])]));
}
function showTimeline(from, title, sub, cover, opts = {}) {  // from: gives the items; opts.plain: show exactly these, without the filters; opts.fresh: asks the server again which ones
  let items = from();
  const pick = () => opts.plain ? items.filter(i => !lib.gone?.has(lib.id[i]) && (opts.hidden || !lib.hidden[i])) : select(items), line = list => sub && `${sub}  ·  ${count(list.length, "item", "items")}`;
  const draw = () => {
    view?.tl?.destroy();
    const list = pick(); if (!list.length) closeViewer();
    if (list.length) view.tl = new Timeline(list, title, line(list), cover, opts);
    else { view.tl = null; main.replaceChildren(h("div", { class: "page" }, title && h("h1", {}, title), !items.length && opts.empty ? opts.empty() : h("p", { class: "dim" }, items.length ? "Nothing matches this filter." : "No photos here yet."))); }
    drawZoom();
  };
  view.redraw = () => {
    items = from(); const list = pick(), y = main.scrollTop;
    if (view.tl && list.length) { view.tl.sub = line(list); view.tl.swap(list); drawZoom(); } else { draw(); main.scrollTop = y; }
  };
  view.fresh = async () => opts.fresh?.();
  if (!opts.plain) filters(() => draw());
  draw(); main.scrollTop = 0; bringPicks();
}
const draw = {
  async periods(id) {
    const shown = !id && reloading && JSON.stringify(Object.fromEntries(Object.entries(covers).map(([k, c]) => [k, [[c.cover, c.v], ...(c.pics || []).map(x => [x.id, x.v])].filter(x => x[0])])));  // only a job ended, nobody came back
    const home = view, d = await api("periods" + (shown ? "?keep=" + encodeURIComponent(shown) : "")); if (view !== home) return;
    const today = d.today.slice(0, 12); periodList = d.periods;
    if (!id) covers = Object.fromEntries(periodList.map(p => [p.id, p]));
    if (id) {
      const p = periodList.find(p => p.id === +id); if (!p) return go("periods");
      view.period = p.id; await load(); if (view !== home) return;
      const end = p.last_day || "9999", was = covers[p.id], at = was && !p.fixed ? lib.id.indexOf(was.cover) : -1;
      if (at >= 0 && lib.v[at] === was.v && !lib.hidden[at]) { p.cover = was.cover; p.v = was.v; }  // opens with the picture that was clicked
      let others = new Set(p.others), every = false;  // screenshots, wallpapers and the like only if asked for
      showTimeline(() => all().filter(i => lib.day[i] && lib.day[i] >= p.first_day && lib.day[i] <= end && (every || !others.has(lib.id[i]))), p.name, span(p), p.cover && { id: p.cover, v: p.v },
        { empty: () => noPhotos(p), fresh: async () => { const q = (await api("periods")).periods.find(x => x.id === p.id); return () => { others = new Set(q?.others); }; } });
      const n = p.others.length, more = n && h("button", { class: "btn", "aria-pressed": "false", title: "Screenshots, wallpapers and pictures from the web", onclick: () => { every = !every; more.setAttribute("aria-pressed", every); more.textContent = every ? "Only memories" : `Show ${count(n, "other picture", "other pictures")}`; view.redraw(); } }, `Show ${count(n, "other picture", "other pictures")}`);
      if (more) tools.prepend(more); return;
    }
    const over = (name, sub) => h("div", { class: "over" }, h("b", {}, name), h("span", {}, sub));
    const chapter = p => [h("div", { class: "head" }, h("button", { onclick: () => go("periods", p.id) }, h("h2", {}, p.name), h("span", { class: "dim" }, `${span(p)}  ·  ${count(p.count, "item", "items")}`)), p.childhood && p.photos ? h("button", { class: "btn", onclick: () => go("childhood") }, "Find more from your childhood") : "", ico("edit", `Edit ${p.name}`, () => editPeriod(p)), p.cover && p.photos > 1 ? otherPictures(p) : ""),
      p.cover ? wall(p) : p.photos ? "" : noPhotos(p)];
    const card = p => h("div", { class: "card" }, h("button", { onclick: () => go("periods", p.id) },
      p.cover && h("img", { src: thumb(p.cover, p.v, "m"), alt: "", loading: "lazy" }), over(p.name, `${span(p)}  ·  ${num(p.count)}`)),
      ico("edit", `Edit ${p.name}`, () => editPeriod(p), { class: "ico edit" }));
    const late = (a, b) => a.first_day > b.first_day ? -1 : a.first_day < b.first_day ? 1 : 0;
    const chapters = periodList.filter(p => p.kind === "chapter").sort(late), trips = periodList.filter(p => p.kind === "trip").sort(late);
    // Each trip belongs to the last chapter that had started by then; trips before every chapter stand alone at the end.
    const parts = chapters.map(c => ({ chapter: c, trips: [] })), loose = [];
    for (const t of trips) (parts.find(x => x.chapter.first_day <= t.first_day)?.trips || loose).push(t);
    if (loose.length) parts.push({ trips: loose });
    tools.replaceChildren(h("button", { class: "btn", onclick: () => editPeriod() }, "New period"));
    main.replaceChildren(h("div", { class: "life" }, ...(today.length ? [h("h3", {}, "On this day"), h("div", { class: "days" }, ...today.map(d => h("div", { class: "card" }, h("button", { onclick: () => go("day", d.day) }, d.cover && h("img", { src: thumb(d.cover, d.v, "m"), alt: "" }), over(count(d.years, "year ago", "years ago"), `${dayName(d.day)}  ·  ${count(d.count, "item", "items")}`)))))] : []),
      periodList.length ? null : h("div", { class: "page" }, h("h1", {}, "Your life in periods"), h("p", { class: "dim" }, "Give a time in your life a name and two dates. The photos fall in by themselves.")),
      ...parts.map(x => h("section", {}, ...(x.chapter ? chapter(x.chapter) : []), x.trips.length ? h("div", { class: "slab" }, ...x.trips.map(t => card(t))) : null))));
    where("Photo Vault");
    if (view.restore) main.scrollTop = view.restore;
  },
  async day(day) {
    const home = view; await load(); if (view !== home) return; const ago = new Date().getFullYear() - +day.slice(0, 4);
    showTimeline(() => all().filter(i => lib.day[i] === day), dayName(day), ago > 0 ? count(ago, "year ago", "years ago") : "This year");
  },
  async photos() { const home = view; await load(); if (view === home) showTimeline(all); },
  async care() {
    const home = view, c = await api("care"), b = c.backup; if (view !== home) return;
    const row = (title, text, btn, warn) => h("div", {}, h("div", {}, h("b", {}, title), h("p", { class: warn ? "warn" : "" }, text)), btn);
    const run = (name, label, cls = "btn", off = false) => h("button", { class: cls, disabled: off, onclick: act(async () => { await api(name, {}); poll(); }) }, label);
    const problem = !b.ready ? b.message : b.layout ? b.layout : b.missing.length ? `Folder not found: ${b.missing.join(", ")}` : b.uncovered.length ? `Not in the backup yet: ${b.uncovered.join(", ")}` : "";
    const last = x => x ? `Last backup ${new Date(x * 1000).toLocaleDateString("en", { day: "numeric", month: "long", year: "numeric" })}` : "Never backed up";
    const disk = d => row(d.name + (d.path ? ` (${d.path.slice(0, 2)})` : ""), `${last(d.last)}. ${d.ready ? `Connected, ${gb(d.free)} free` : d.problem}`, d.ready ? icon("check") : null, !d.ready);
    main.replaceChildren(h("div", { class: "page narrow" }, h("div", { class: "rows" },
      row("Phone", "Get new photos onto this PC and your drives, then make room on the phone", h("button", { class: "main-btn", onclick: () => go("phone") }, "Open")),
      b.drives.length ? row("Backup", `Your originals, your sorted folders, and all names, faces and dates. Each drive gets everything.${problem ? ` ${problem}` : ""}`, run("backup", "Back up now", "main-btn", !b.ready), !b.ready) :
        row("Backup", `${last(b.last)}${b.target ? `, to ${b.target}` : ""}${problem ? `. ${problem}` : ""}`, run("backup", "Back up now", "main-btn", !b.ready), problem), ...b.drives.map(disk),
      row("Childhood photos", "Find pictures of old prints, say how old you were, and see them at the right time in Life", h("button", { class: "btn", onclick: () => go("childhood") }, "Open")),
      row("Tidy up", "Near-identical photos, screenshots, blurry pictures and more. You decide what goes.", h("button", { class: "btn", onclick: () => go("tidy") }, "See suggestions")),
      row("Lighter copies", "Save space on this PC. The full versions stay on your drives.", h("button", { class: "btn", onclick: () => go("light") }, "Open")),
      row("New photos", `${count(c.files, "photo or video", "photos and videos")} in the library`, run("scan", "Look for new photos")),
      row("No date", `${count(c.undated, "file has", "files have")} no real date, so no period shows them`, null),
      row("Set aside", `${count(c.quarantine, "file", "files")} waiting in quarantine. Nothing there has been deleted.`, null),
      row("Import, duplicates, sorting and settings", "Still in the classic window while they move over here", h("button", { class: "btn", onclick: act(() => api("classic", {})) }, "Open classic window"))),
      h("details", {}, h("summary", {}, `What the app did (${num(c.ops.length)})`), h("div", { class: "rows" }, ...c.ops.map(o => row(new Date(o.ts * 1000).toLocaleDateString("en", { day: "numeric", month: "long", year: "numeric" }), o.summary,
        o.undone ? h("span", { class: "dim" }, "Undone") : o.undoable ? h("button", { class: "btn", onclick: () => confirmUndo(o) }, "Undo") : null))))));
  },
};
const noPhotos = p => h("div", { class: "none" }, h("p", {}, "No photos from this time yet."), p.others?.length ? h("p", { class: "dim" }, `${count(p.others.length, "picture looks", "pictures look")} like a screenshot, a wallpaper or something from the web.`, view.period ? "" : " ", view.period ? "" : h("button", { class: "btn", onclick: () => go("periods", p.id) }, "Look at them")) : "", ...(p.childhood ? [h("p", { class: "dim" }, "Old prints and pictures your family sent you are often filed under a much later date."), h("button", { class: "main-btn", onclick: () => go("childhood") }, "Find childhood photos")] : []));
const learned = r => `Learned from your answers. ${[r.named && `${count(r.named, "more face has", "more faces have")} a name`, r.forgotten && `${count(r.forgotten, "wrong looking one", "wrong looking ones")} taken out`].filter(Boolean).join(", ") || "Nothing new for now"}.`;
function backedUp(r) {  // one line for each drive that did not get everything, then what else the user should know
  const good = r.drives.filter(d => d.status === "ok").map(d => d.name), files = r.copied + r.updated + r.originals;
  return [good.length ? `Backup finished on ${good.join(" and ")}${files ? `, ${count(files, "file", "files")} copied` : ", nothing new to copy"}` : "Backup not finished",
    ...(r.status === "ok" ? [] : r.error_list.slice(0, r.drives.length + 1)), ...r.notices].map(t => t.replace(/\.$/, "")).join(". ");
}
function askBackup(r) {  // a large part of the backup would go to its archive: only after a yes
  dialog.replaceChildren(h("h1", {}, "Is this right?"), ...[...(r.notices || []), ...r.ask.split("\n")].map(t => h("p", {}, t)),
    h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn", onclick: act(async () => { dialog.close(); await api("backup", { yes: r.yes }); poll(); }) }, "Yes, back up")));
  dialog.showModal();
}
function confirmUndo(o) {
  dialog.replaceChildren(h("h1", {}, "Undo this?"), h("p", {}, o.summary), h("p", { class: "dim" }, "The files go back to where they were."),
    h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn", onclick: act(async () => { dialog.close(); await api("undo", { id: o.id }); poll(); }) }, "Undo")));
  dialog.showModal();
}
function editPeriod(p) {
  const f = (label, el) => h("label", {}, h("span", {}, label), el);
  const name = h("input", { class: "field", required: true, value: p?.name }), a = h("input", { class: "field", type: "date", required: true, value: p?.first_day }), b = h("input", { class: "field", type: "date", value: p?.last_day });
  const kind = h("select", {}, h("option", { value: "chapter" }, "Chapter of my life"), h("option", { value: "trip" }, "Trip")); kind.value = p?.kind || "chapter";
  const change = p?.fixed && h("input", { type: "checkbox" });
  const form = h("form", {}, h("h1", {}, p ? "Edit period" : "New period"), f("Name", name), h("div", { class: "two" }, f("First day", a), f("Last day (empty: still going)", b)), f("Kind", kind), change && h("label", { class: "tick" }, change, h("span", {}, "A different picture each time again")),
    h("div", { class: "end" }, p && h("button", { type: "button", class: "btn left", onclick: act(async () => { await api("remove_period", { id: p.id }); dialog.close(); toast("Period removed. Its photos are untouched."); go("periods"); }) }, "Remove period"),
      h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn" }, "Save")));
  form.onsubmit = act(async e => { e.preventDefault(); await api("save_period", { id: p?.id, name: name.value, first_day: a.value, last_day: b.value || null, kind: kind.value }); if (change?.checked) await api("cover", { period: p.id, file: null }); dialog.close(); go("periods"); });
  dialog.replaceChildren(form); dialog.showModal();
}
/* ---------- feedback: text, pasted screenshots, a voice message; stays on this PC ---------- */
const asBase64 = blob => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result.split(",")[1]); r.onerror = () => no(new Error("That could not be read")); r.readAsDataURL(blob); });
async function writeFeedback(about) {
  const pictures = [], page = location.hash.slice(1) || "periods";
  let voice = null, recorder = null, tick = 0;
  const text = h("textarea", { class: "field", rows: 5, "aria-label": "Your feedback", placeholder: about ? "For example: this was in summer 2019, not today." : "What should be different? Ctrl+V adds a screenshot." });
  const shots = h("div", { class: "shots" }), sound = h("div", { class: "sound" }), waiting = h("div");
  const drawShots = () => shots.replaceChildren(...pictures.map((p, i) => h("div", {}, h("img", { src: p.url, alt: `Screenshot ${i + 1}` }),
    h("button", { type: "button", class: "btn", onclick: () => { pictures.splice(i, 1); drawShots(); } }, "Remove"))));
  const stopMic = () => { clearInterval(tick); recorder?.stream.getTracks().forEach(t => t.stop()); recorder = null; };
  const finish = () => new Promise(ok => { if (!recorder) return ok(); recorder.addEventListener("stop", () => ok(), { once: true }); recorder.stop(); });
  const drawSound = () => sound.replaceChildren(...(recorder
    ? [h("button", { type: "button", class: "btn", onclick: finish }, "Stop recording"), h("span", { class: "dim", role: "timer" }, "0:00")]
    : voice ? [h("audio", { controls: true, src: URL.createObjectURL(voice) }), h("button", { type: "button", class: "btn", onclick: () => { voice = null; drawSound(); } }, "Remove")]
    : [h("button", { type: "button", class: "btn", onclick: record }, "Record voice")]));
  async function record() {
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch (e) { return toast(e.name === "NotFoundError" ? "No microphone found" : "The microphone is blocked. Allow it in the Windows privacy settings."); }
    if (!dialog.open) return stream.getTracks().forEach(t => t.stop());
    const parts = [], start = Date.now();
    recorder = new MediaRecorder(stream, { mimeType: "audio/webm;codecs=opus", audioBitsPerSecond: 48000 });
    recorder.ondataavailable = e => parts.push(e.data);
    recorder.onstop = () => { voice = new Blob(parts, { type: "audio/webm" }); stopMic(); drawSound(); };
    recorder.start(); drawSound();
    tick = setInterval(() => { const s = Math.floor((Date.now() - start) / 1000), t = sound.querySelector("[role=timer]"); if (t) t.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; }, 250);
  }
  const drawWaiting = async () => {
    const list = (await api("notes")).notes;
    waiting.replaceChildren(...(list.length ? [h("details", { open: waiting.querySelector("details")?.open }, h("summary", {}, `${count(list.length, "note", "notes")} waiting for Claude`), h("div", { class: "rows" }, ...list.map(n => h("div", {}, h("div", {},
      h("b", {}, n.text || (n.voice ? "Voice message" : "Screenshot")), h("p", {}, [new Date(n.ts * 1000).toLocaleString("en", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit", hour12: false }), n.files - n.voice ? count(n.files - n.voice, "screenshot", "screenshots") : "", n.voice && n.text ? "voice message" : ""].filter(Boolean).join("  ·  "))),
      h("button", { type: "button", class: "btn", onclick: act(async () => { await api("remove_note", { id: n.id }); drawWaiting(); }) }, "Delete")))))] : []));
  };
  const send = h("button", { class: "main-btn" }, "Save");
  const form = h("form", { class: "feedback" }, h("h1", {}, about ? "What is wrong with this photo?" : "Feedback"), about && h("img", { class: "about", src: thumb(about.ids[0], lib.v[lib.id.indexOf(about.ids[0])]), alt: "" }), text, shots, h("div", { class: "end" }, sound, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Close"), send), waiting);
  form.onpaste = e => {
    const found = [...e.clipboardData.items].filter(i => i.type === "image/png" || i.type === "image/jpeg").map(i => i.getAsFile());
    if (!found.length) return;
    e.preventDefault();
    found.forEach(f => { const r = new FileReader(); r.onload = () => { pictures.push({ blob: f, url: r.result }); drawShots(); }; r.readAsDataURL(f); });
  };
  form.onsubmit = act(async e => {
    e.preventDefault(); send.disabled = true;
    try {
      await finish();
      await api("send_note", { text: text.value, page, about, pictures: await Promise.all(pictures.map(p => asBase64(p.blob))), voice: voice && await asBase64(voice) });
      dialog.close(); toast("Saved. Tell Claude that you left feedback.");
    } finally { send.disabled = false; }
  });
  dialog.addEventListener("close", () => { if (recorder) { recorder.onstop = null; recorder.stop(); stopMic(); } }, { once: true });
  dialog.replaceChildren(form); drawSound(); dialog.showModal(); text.focus(); await drawWaiting();
}
$("#feedback").append(icon("talk")); $("#feedback").onclick = act(() => writeFeedback());
async function load(force) { if (!lib || force) lib = await api("timeline"); }

/* ---------- running job ---------- */
function outcome(j) {
  const r = j.result || {};
  if ("restored" in r) return `${count(r.restored, "file", "files")} moved back` + (r.left ? `. ${num(r.left)} could not be moved, for example because they are open. You can press Undo again.` : r.skipped ? `. ${num(r.skipped)} no longer exist.` : "");
  if ("redated" in r) return `${count(r.redated, "original date", "original dates")} back` + (r.skipped ? `. ${num(r.skipped)} could not be reached and kept theirs.` : "");
  if ("edited" in r) return `Saved as ${r.edited}. The original is unchanged.`;
  const rest = () => (r.left ? `. ${count(r.left, "file", "files")} not: ${r.why}` : "") + (r.status?.startsWith("stopped") ? `. ${r.status}` : "");
  if ("phone_new" in r) return r.phone_new ? `${count(r.phone_new, "new photo or video", "new photos and videos")} on the phone` : "Nothing new on the phone";
  if ("phone_copied" in r) return `${count(r.phone_copied, "file", "files")} copied` + (r.only_here ? `. ${num(r.only_here)} are only on this PC until a drive is connected` : "") + (r.drives?.length ? `. Not everything reached the drive ${r.drives.join(", ")}` : "") + rest();
  if ("phone_clearable" in r) return `${count(r.phone_clearable, "file is", "files are")} safely stored`;
  if ("phone_cleared" in r) return `${count(r.phone_cleared, "file", "files")} moved to the phone's trash` + rest();
  if ("caught_up" in r) return `${count(r.caught_up, "original", "originals")} copied to the drives`;
  if (r.drives && "archived" in r) return backedUp(r);
  if ("copied" in r) return r.status === "ok" ? `Backup finished: ${count(r.copied + r.updated, "file", "files")} copied${(r.notices || []).map(n => `. ${n}`).join("")}` : `Backup ${r.status}. ${(r.error_list || [])[0] || ""}`;
  if ("lighter" in r) return `${count(r.lighter, "lighter copy", "lighter copies")} made, ${gb(r.before - r.after)} smaller` + (r.left ? `. ${count(r.left, "file was", "files were")} left as they are` : "") + (r.status.startsWith("stopped") ? `. ${r.status}` : "");
  if ("originals" in r) return `${count(r.originals, "file has", "files have")} a known original on a drive` + (r.unreadable ? `. ${count(r.unreadable, "file", "files")} on the drive could not be read` : "");
  if ("series" in r) return r.series || r.kinds ? "Suggestions are ready" : "Nothing to tidy up";
  if ("exported" in r) return `${r.exported < r.asked ? `${num(r.exported)} of ` : ""}${count(r.asked, "file", "files")} copied to ${r.folder}`;
  if ("moved" in r) return `${count(r.moved, "file", "files")} set aside` + (r.skipped ? `, ${num(r.skipped)} could not be moved` : "") + ". Undo is in Care.";
  return `${j.title}: done`;
}
let soon = 0;
function refreshSoon() {  // show what a job changed, but never while someone is looking at a photo, selecting or typing
  const quiet = () => viewer.hidden && !view?.busy && !dialog.open && !picked.size && !asides.length && !(document.activeElement?.tagName === "INPUT" && document.activeElement.value && document.activeElement.type !== "range");
  clearInterval(soon);
  if (quiet()) return act(sync)();
  soon = setInterval(() => { if (quiet()) { clearInterval(soon); act(sync)(); } }, 700);
}
let polling = false, told = -1;  // told: the last job whose outcome was shown
async function poll() {
  if (polling) return; polling = true;
  try {
    for (;;) {
      const j = await api("job");
      if (!j.running) {
        document.body.classList.remove("working"); const news = told >= 0 && j.n !== told; told = j.n; hideJob(); if (news) { if (!j.error && j.result?.ask && !dialog.open) askBackup(j.result); else toast(j.error ? `${j.title}: ${j.error}` : outcome(j)); refreshSoon(); }
        break;
      }
      if (told < 0) told = j.n - 1; showJob(j, {}); document.body.classList.add("working");
      const far = $("#far"); if (far) far.textContent = j.text || j.title;
      await new Promise(r => setTimeout(r, 500));
    }
  } catch (e) { toast(e.message); } finally { polling = false; }
}

/* ---------- navigation ---------- */
const nav = $("#nav"), pill = h("i");
nav.append(pill, ...Object.entries(PAGES).map(([k, [t, i]]) => h("button", { "data-page": k, onclick: () => go(k) }, icon(i), h("span", {}, t))));
function tabs(name) {
  nav.querySelectorAll("button").forEach(b => b.dataset.page === name ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
  const b = nav.querySelector("[aria-current]"); pill.style.width = b.offsetWidth + "px"; pill.style.transform = `translateX(${b.offsetLeft}px)`;
}
addEventListener("resize", () => tabs(nav.querySelector("[aria-current]")?.dataset.page || "periods"));
main.addEventListener("scroll", () => { if (!view?.tl) where("Photo Vault"); }, { passive: true });
let lifeScroll = 0;  // coming back from a chapter lands where you left
const been = new Map();  // what the pages looked like when you left them, by their number in the history
let stepNo = history.state?.n || 0; history.replaceState({ ...history.state, n: stepNo }, "");
function goBack() {  // the button in the bar, Alt+Left and the back button of the mouse
  if (dialog.open) return; if (!viewer.hidden) return viewer.classList.contains("editing") ? shown.cancel() : leaveViewer();
  if (stepNo > 0) history.back();
}
addEventListener("keydown", e => { if (e.altKey && e.key === "ArrowLeft" && !e.ctrlKey && !e.shiftKey) { e.preventDefault(); goBack(); } });
addEventListener("mouseup", e => { if (e.button === 3) { e.preventDefault(); goBack(); } });
function go(page, id) { const to = "#" + page + (id ? "/" + id : ""); if (location.hash === to) route(); else location.hash = to; }
async function route() {
  const { photo, n = stepNo + 1 } = history.state || {}, was = n !== stepNo && been.get(n);  // photo: back from a person, to the photo you came from
  if (view && n !== stepNo) been.set(stepNo, { y: main.scrollTop, open: view.open, groups: view.groups });
  if (history.state?.n === undefined) for (const k of been.keys()) if (k >= n) been.delete(k);  // a new way: those ahead are gone
  stepNo = n; history.replaceState({ n }, ""); $("#back").disabled = !n;
  const [page, id] = (location.hash.slice(1) || "periods").split(/\/(.*)/), name = draw[page] ? page : "periods";
  if (view?.page === "periods" && !view.period) lifeScroll = main.scrollTop;
  closeViewer(); savePicks(); view?.leave?.(); if (view) view.picks = null; if (picked.size) clearPicks(); view?.tl?.destroy(); view?.map?.destroy(); view = { page: name, restore: lifeScroll, open: was?.open || new Set(), groups: was?.groups }; const home = view;
  tools.replaceChildren(); newPage(name);
  main.scrollTop = 0; $("#size").hidden = true; tabs(PAGES[name] ? name : { spot: "map", tidy: "care", light: "care", phone: "care", family: "people", friends: "people", pets: "people", ask: "people" }[name] || "periods");
  const there = soonWaiting(name, home);
  try { await draw[name](id); } catch (e) { main.replaceChildren(h("div", { class: "page" }, h("p", {}, e.message))); } finally { there(); }
  if (view !== home) return; if (was) main.scrollTop = was.y;
  const pos = photo && view.tl ? view.tl.items.findIndex(ix => lib.id[ix] === photo) : -1; if (pos >= 0) { view.tl.scrollToItem(pos); openViewer(view.tl, pos); }
}
addEventListener("hashchange", route);  // more.js draws the first page
