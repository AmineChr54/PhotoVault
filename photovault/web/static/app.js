"use strict";
const $ = (s, el = document) => el.querySelector(s);
const main = $("#main"), tools = $("#tools"), viewer = $("#viewer"), dialog = $("#dialog");
const PAGES = { periods: "Periods", photos: "Photos", people: "People", care: "Care" };
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
let lib = null, periodList = [], filter = { kind: "", camera: "" }, view = null;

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
let toastTimer;
function toast(text, label, fn) {
  const t = $("#toast"); t.hidden = false;
  t.replaceChildren(text, ...(label ? [h("button", { class: "btn", onclick: () => { t.hidden = true; fn(); } }, label)] : []));
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.hidden = true, label ? 9000 : 5000);
}
const act = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message); if (e.message.startsWith("The library has changed")) { dialog.close(); await reload(); } } };
const num = n => n.toLocaleString("en");
const count = (n, one, many) => `${num(n)} ${n === 1 ? one : many}`;
const monthName = ym => `${MONTHS[+ym.slice(5, 7) - 1]} ${ym.slice(0, 4)}`;
const dayName = d => `${+d.slice(8, 10)} ${monthName(d)}`;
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
  constructor(items, title, sub) {
    this.items = items;           // indexes into lib
    this.lane = h("div", { id: "lane" });
    this.years = h("div", { id: "years" });
    this.live = new Map();
    this.title = title; this.sub = sub;
    main.replaceChildren(this.lane, this.years);
    this.layout();
    this.onscroll = () => { if (!this.frame) this.frame = requestAnimationFrame(() => { this.frame = 0; this.draw(); }); };
    this.onresize = () => { const pos = main.scrollTop > 200 ? this.first() : -1; this.layout(); if (pos >= 0) this.scrollToItem(pos); };
    main.addEventListener("scroll", this.onscroll, { passive: true });
    addEventListener("resize", this.onresize);
    this.lane.onpointerdown = e => { const t = e.button === 0 && e.target.closest(".check") && this.tileAt(e); if (t) { e.preventDefault(); dragPick(this, t, e); } };
  }
  tileAt(e) { const t = document.elementFromPoint(e.clientX, e.clientY)?.closest?.(".tile"); return t && this.lane.contains(t) ? t : null; }
  zoomTo(step, at) {  // the photo under the pointer (or the first one on screen) stays where it is
    step = Math.max(0, Math.min(SIZES.length - 1, step)); if (step === zoom) return;
    const tile = at && this.tileAt(at), pos = tile ? +tile.dataset.pos : this.first();
    const off = this.row(pos).y - main.scrollTop;
    zoom = step; this.layout(); main.scrollTop = this.row(pos).y - off; this.draw(); drawZoom();
  }
  row(pos) { return this.blocks.find(b => b.n && pos < b.from + b.n) || { y: 0 }; }
  destroy() { main.removeEventListener("scroll", this.onscroll); removeEventListener("resize", this.onresize); cancelAnimationFrame(this.frame); }
  layout() {
    const width = main.clientWidth - 88, gap = 3;
    const cols = Math.max(2, Math.round(width / SIZES[zoom]));
    this.size = (width - gap * (cols - 1)) / cols;
    this.blocks = [];
    let y = 8, prev = null, row = null, head = null;
    const part = zoom === 0 ? 4 : zoom >= 4 ? 10 : 7, label = zoom === 0 ? d => d : zoom >= 4 ? dayName : monthName;
    if (this.title) { this.blocks.push({ y, h: 84, big: true }); y += 84; }
    const years = [];
    this.items.forEach((ix, pos) => {
      const ym = lib.day[ix].slice(0, part);
      if (ym !== prev) {
        prev = ym;
        if (row) y += this.size + gap;
        head = { y, h: 58, head: ym ? label(ym) : "No date", start: pos }; this.blocks.push(head);
        if (ym.slice(0, 4) !== years.at(-1)?.year) years.push({ year: ym.slice(0, 4), y });
        y += 58; row = null;
      }
      if (!row || row.n === cols) {
        if (row) y += this.size + gap;
        row = { y, h: this.size, from: pos, n: 0 }; this.blocks.push(row);
      }
      row.n++; head.end = pos;
    });
    if (row) y += this.size;
    this.lane.style.height = y + 48 + "px";
    this.lane.replaceChildren(); this.live.clear();
    this.marks = years;
    this.years.replaceChildren(...(years.length > 1 ? years.map(m =>
      h("button", { onclick: () => main.scrollTo({ top: m.y - 4 }) }, m.year || "None")) : []));
    this.draw();
  }
  find(y) { let a = 0, b = this.blocks.length; while (a < b) { const m = (a + b) >> 1; this.blocks[m].y + this.blocks[m].h < y ? a = m + 1 : b = m; } return a; }
  first() { for (let i = this.find(main.scrollTop); i < this.blocks.length; i++) if (this.blocks[i].n) return this.blocks[i].from; return 0; }
  scrollToItem(pos) {  // only moves if the row is not on screen already
    const b = this.blocks.find(b => b.n && pos < b.from + b.n);
    if (b && (b.y < main.scrollTop || b.y + b.h > main.scrollTop + main.clientHeight)) main.scrollTop = b.y - 60;
  }
  draw() {
    const top = main.scrollTop, tall = main.clientHeight, keep = new Set();
    for (let i = this.find(top - tall * .7); i < this.blocks.length && this.blocks[i].y < top + tall * 1.7; i++) {
      keep.add(i);
      if (!this.live.has(i)) { const el = this.make(this.blocks[i]); this.live.set(i, el); this.lane.append(el); }
    }
    for (const [i, el] of this.live) if (!keep.has(i)) { el.querySelectorAll("img").forEach(m => { if (!m.complete) m.src = ""; }); el.remove(); this.live.delete(i); }
    let cur = 0; this.marks.forEach((m, i) => { if (m.y <= top + 80) cur = i; });
    [...this.years.children].forEach((b, i) => i === cur ? b.setAttribute("aria-current", "true") : b.removeAttribute("aria-current"));
  }
  make(b) {
    const style = `top:${b.y}px;height:${b.h}px`;
    if (b.big) return h("div", { style: `position:absolute;${style}` }, h("h1", {}, this.title), h("div", { class: "dim" }, this.sub));
    if (b.head) return h("div", { class: "head", style }, h("b", {}, b.head), h("button", { class: "dim", onclick: () => {
      const ids = this.items.slice(b.start, b.end + 1).map(i => lib.id[i]), on = !ids.every(i => picked.has(i));
      ids.forEach(i => on ? picked.add(i) : picked.delete(i)); drawPicks(); } }, "Select"));
    const row = h("div", { class: "row", style });
    for (let i = 0; i < b.n; i++) {
      const pos = b.from + i, ix = this.items[pos], day = lib.day[ix];
      const img = h("img", { alt: "", src: `/thumb/${lib.id[ix]}?v=${lib.v[ix]}`, decoding: "async", draggable: "false" });
      img.onerror = () => img.remove();
      const id = lib.id[ix];
      row.append(h("button", { class: picked.has(id) ? "tile on" : "tile", style: `width:${this.size}px`, "data-pos": pos, "data-id": id,
        onclick: e => { if (e.target.closest(".check")) return; if (picked.size || e.ctrlKey || e.shiftKey) pick(this, pos, e.shiftKey); else openViewer(this, pos); },
        onkeydown: e => { if (e.key === "x") pick(this, pos, false); },
        "aria-label": `${lib.video[ix] ? "Video" : "Photo"}${day ? ", " + dayName(day) : ", no date"}` }, img, h("span", { class: "check", "aria-hidden": "true" }), lib.video[ix] ? h("i") : null, lib.favorite[ix] ? h("em", { "aria-label": "Favourite" }, "♥") : null));
    }
    return row;
  }
}
function select(items) {
  const cam = filter.camera === "" ? -1 : lib.cameras.indexOf(filter.camera);
  const kind = { "": () => true, "0": i => !lib.video[i], "1": i => lib.video[i], favorite: i => lib.favorite[i], hidden: () => true }[filter.kind];
  return items.filter(i => !!lib.hidden[i] === (filter.kind === "hidden") && kind(i) && (cam < 0 || lib.camera[i] === cam));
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
  timer = setInterval(() => { const r = main.getBoundingClientRect(), d = last.clientY < r.top + 50 ? -24 : last.clientY > r.bottom - 50 ? 24 : 0; if (d) { main.scrollTop += d; update(); } }, 30);
  addEventListener("pointermove", move); addEventListener("pointerup", stop); addEventListener("pointercancel", stop);
  pickFrom = from; update();
}
function clearPicks() { picked.clear(); pickFrom = -1; drawPicks(); }
function drawPicks() {
  main.classList.toggle("picking", picked.size > 0);
  main.querySelectorAll(".tile").forEach(t => t.classList.toggle("on", picked.has(+t.dataset.id)));
  const bar = $("#picks"); bar.hidden = !picked.size; if (!picked.size) return;
  const ids = [...picked], ix = new Map(lib.id.map((id, i) => [id, i])), every = key => ids.every(id => lib[key][ix.get(id)]);
  const sel = { ids, lib: lib.version }, fav = every("favorite"), hid = every("hidden"), b = (label, fn) => h("button", { class: "btn", onclick: act(fn) }, label);
  bar.replaceChildren(h("b", {}, `${num(ids.length)} selected`),
    b(fav ? "Not a favourite" : "Favourite", () => setMark(sel, "favorite", !fav)), b(hid ? "Show again" : "Hide", () => setMark(sel, "hidden", !hid)),
    b("Change date", () => changeDate(sel)), b("Copy to folder", async () => { const r = await api("copy_to", sel); if (!r.cancelled) { clearPicks(); poll(); } }),
    b("Set aside", () => setAside(sel)), b("Cancel", clearPicks));
}
async function setMark(sel, key, on, quiet) {
  const ids = sel.ids; await api("mark", { ...sel, [key]: on });
  const want = new Set(ids); lib.id.forEach((id, i) => { if (want.has(id)) lib[key][i] = on ? 1 : 0; });
  clearPicks(); if (viewer.hidden) view.redraw?.(); else shown.dirty = true;
  if (key === "hidden" && !quiet) toast(on ? `${count(ids.length, "item", "items")} hidden. Find them with the filter Hidden.` : `${count(ids.length, "item is", "items are")} back`, "Undo", act(() => setMark(sel, key, !on, true)));
}
async function reload() { const y = main.scrollTop; clearPicks(); lib = null; await route(); main.scrollTop = y; }
function changeDate(sel) {
  const ids = sel.ids, days = ids.map(id => lib.day[lib.id.indexOf(id)]).filter(Boolean).sort(), many = ids.length > 1 && days.length > 0, undated = ids.length - days.length;
  const day = h("input", { class: "field", type: "date", required: true, value: days[0] }), shift = h("input", { type: "radio", name: "how", checked: many }), same = h("input", { type: "radio", name: "how", checked: !many });
  const save = async body => {
    const r = await api("set_date", { ...sel, ...body }); dialog.close();
    if (!body.date) { closeViewer(); clearPicks(); return poll(); }
    toast(`Date changed for ${count(r.count, "item", "items")}` + (r.left ? `. ${num(r.left)} without a date left as they were.` : "")); await reload();
  };
  const form = h("form", {}, h("h1", {}, "Change date"), h("label", {}, h("span", {}, many ? "The earliest one was taken on" : "Taken on"), day),
    many && h("div", { class: "choice" }, h("label", {}, shift, " Move the others by the same number of days (the camera's clock was wrong)" + (undated ? `. ${num(undated)} without a date stay as they are.` : "")), h("label", {}, same, " Give all of them this day")),
    h("p", { class: "dim" }, "Only Photo Vault remembers this. The files stay as they are."),
    h("div", { class: "end" }, h("button", { type: "button", class: "btn left", onclick: act(() => save({})) }, "Original date"),
      h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn" }, "Save")));
  form.onsubmit = act(async e => { e.preventDefault(); await save({ date: day.value, shift: shift.checked }); });
  dialog.replaceChildren(form); dialog.showModal();
}
function setAside(sel) {
  const ids = sel.ids;
  dialog.replaceChildren(h("h1", {}, `Set aside ${count(ids.length, "item", "items")}?`), h("p", {}, "They leave your library and wait in quarantine. Nothing is deleted, and Undo in Care brings them back."),
    h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn", onclick: act(async () => { dialog.close(); await api("set_aside", sel); closeViewer(); clearPicks(); poll(); }) }, "Set aside")));
  dialog.showModal();
}
function drawZoom() { const r = $("#zoom"); if (r) r.value = zoom; }
let wheel = 0, wheelAt = 0;
main.addEventListener("wheel", e => {
  if (!e.ctrlKey || !view?.tl) return;
  e.preventDefault(); if (e.timeStamp - wheelAt > 300) wheel = 0;
  wheelAt = e.timeStamp; wheel += e.deltaY;
  if (Math.abs(wheel) >= 40) { view.tl.zoomTo(zoom - Math.sign(wheel), e); wheel = 0; }
}, { passive: false });
addEventListener("keydown", e => {
  if (!viewer.hidden || dialog.open || !view?.tl || /INPUT|SELECT|TEXTAREA/.test(e.target.tagName)) return;
  if (e.key === "Escape" && picked.size) clearPicks();
  else if (e.ctrlKey && e.key === "a") { e.preventDefault(); view.tl.items.forEach(i => picked.add(lib.id[i])); drawPicks(); }
  else if (e.key === "+" || e.key === "=" || e.key === "-") { e.preventDefault(); view.tl.zoomTo(zoom + (e.key === "-" ? -1 : 1)); }
  else if (e.key === "Delete" && picked.size) setAside({ ids: [...picked], lib: lib.version });
});

/* ---------- viewer ---------- */
let shown = null;
function zoomable(img, stage) {  // wheel or double click zooms to the pointer, drag moves
  let z = 1, x = 0, y = 0;
  const show = () => { img.style.transform = z === 1 ? "" : `translate(${x}px,${y}px) scale(${z})`; stage.classList.toggle("zoomed", z > 1); };
  const to = (next, e) => {
    next = Math.max(1, Math.min(10, next)); const r = stage.getBoundingClientRect();
    const cx = e ? e.clientX - r.left - r.width / 2 : 0, cy = e ? e.clientY - r.top - r.height / 2 : 0;
    x = cx - (cx - x) * next / z; y = cy - (cy - y) * next / z; z = next; if (z === 1) x = y = 0; show();
  };
  stage.addEventListener("wheel", e => { e.preventDefault(); to(z * Math.exp(-e.deltaY / 400), e); }, { passive: false });
  img.ondblclick = e => to(z > 1 ? 1 : 2.5, e);
  img.onpointerdown = e => { if (z === 1 || e.button) return; e.preventDefault(); img.setPointerCapture(e.pointerId); const sx = e.clientX - x, sy = e.clientY - y; img.onpointermove = m => { x = m.clientX - sx; y = m.clientY - sy; show(); }; img.onpointerup = img.onpointercancel = () => { img.onpointermove = null; }; };
  shown.zoom = f => to(f ? z * f : 1);
}
function openViewer(tl, pos) { shown = { tl, pos, from: document.activeElement }; viewer.hidden = false; showItem(); }
function closeViewer() { if (!shown) return; viewer.hidden = true; viewer.replaceChildren(); shown.tl.scrollToItem(shown.pos); shown.from?.focus?.(); const dirty = shown.dirty; shown = null; if (dirty) view.redraw?.(); }
function step(d) { if (!shown) return; const p = shown.pos + d; if (p < 0 || p >= shown.tl.items.length) return; shown.pos = p; showItem(); }
function showItem() {
  const ix = shown.tl.items[shown.pos], id = lib.id[ix], video = lib.video[ix];
  const info = h("p", {}, lib.day[ix] ? dayName(lib.day[ix]) : "No date");
  const media = video ? h("video", { src: `/file/${id}?v=${lib.v[ix]}`, controls: true, autoplay: true, poster: `/thumb/${id}?v=${lib.v[ix]}` }) : h("img", { src: `/file/${id}?v=${lib.v[ix]}`, alt: "" });
  media.onerror = () => { media.replaceWith(h("span", {}, video ? "This video format can't play here. Use Open." : "This photo can't be shown.")); };
  const cover = view?.period ? h("button", { onclick: act(async () => { await api("cover", { period: view.period, file: id }); toast("Cover changed"); }) }, "Use as cover") : null;
  const sel = { ids: [id], lib: lib.version };
  const flag = (key, yes, no) => { const b = h("button", { onclick: act(async () => { await setMark(sel, key, !lib[key][ix]); b.textContent = lib[key][ix] ? yes : no; }) }, lib[key][ix] ? yes : no); return b; };
  shown.zoom = null; shown.fav = flag("favorite", "♥ Favourite", "♡ Favourite");
  viewer.replaceChildren(
    h("div", { class: "bar" }, info, cover, shown.fav, flag("hidden", "Show again", "Hide"),
      h("button", { onclick: () => changeDate(sel) }, "Change date"), h("button", { onclick: () => setAside(sel) }, "Set aside"),
      h("button", { onclick: act(() => api("reveal", { id, open: true })) }, "Open"),
      h("button", { onclick: act(() => api("reveal", { id })) }, "Show in folder"),
      h("button", { onclick: closeViewer }, "Close")),
    h("div", { class: "stage" },
      shown.pos > 0 && h("button", { class: "side prev", "aria-label": "Previous", onclick: () => step(-1) }, "‹"), media,
      shown.pos < shown.tl.items.length - 1 && h("button", { class: "side next", "aria-label": "Next", onclick: () => step(1) }, "›")));
  if (!video) zoomable(media, viewer.querySelector(".stage"));
  const next = shown.tl.items[shown.pos + 1];
  if (next !== undefined && !lib.video[next]) new Image().src = `/file/${lib.id[next]}?v=${lib.v[next]}`;
  api(`item?id=${id}`).then(r => { if (info.isConnected) info.textContent = [r.date_taken && r.date_src !== "mtime" ? `${dayName(r.date_taken)}, ${r.date_taken.slice(11, 16)}` : "No date", r.camera, r.name].filter(Boolean).join("  ·  "); }).catch(() => {});
}
addEventListener("keydown", e => {
  if (viewer.hidden || dialog.open) return;
  if (e.key === "+" || e.key === "=") shown.zoom?.(1.4); else if (e.key === "-") shown.zoom?.(1 / 1.4); else if (e.key === "0") shown.zoom?.(0);
  else if (e.key === "f") shown.fav.click(); else if (e.key === "Delete") setAside({ ids: [lib.id[shown.tl.items[shown.pos]]], lib: lib.version });
  else if (e.key === "Escape") closeViewer(); else if (e.key === "ArrowLeft") step(-1); else if (e.key === "ArrowRight") step(1);
});

/* ---------- pages ---------- */
function filters(redraw) {
  const choose = (label, key, opts) => { const s = h("select", { "aria-label": label, onchange: () => { filter[key] = s.value; redraw(); } }, ...opts.map(([v, t]) => h("option", { value: v }, t))); s.value = filter[key]; return s; };
  const n = lib.cameras.map(() => 0); lib.camera.forEach(c => n[c]++);
  const cams = lib.cameras.map((c, i) => [c, n[i]]).filter(([c, k]) => c && k >= 20).sort((a, b) => b[1] - a[1]);
  const size = h("input", { id: "zoom", type: "range", min: 0, max: SIZES.length - 1, value: zoom, "aria-label": "Photo size", title: "Photo size (Ctrl and mouse wheel)" });
  size.oninput = () => view.tl?.zoomTo(+size.value);
  tools.replaceChildren(size, choose("Kind", "kind", [["", "Photos and videos"], ["0", "Photos"], ["1", "Videos"], ["favorite", "Favourites"], ["hidden", "Hidden"]]),
    choose("Taken with", "camera", [["", "Every camera"], ...cams.map(([c]) => [c, c])]));
}
function showTimeline(items, title, sub) {
  const draw = () => {
    view?.tl?.destroy();
    const list = select(items);
    if (list.length) view.tl = new Timeline(list, title, sub && `${sub}  ·  ${count(list.length, "item", "items")}`);
    else { view.tl = null; main.replaceChildren(h("div", { class: "page" }, title && h("h1", {}, title), h("p", { class: "dim" }, items.length ? "Nothing matches this filter." : "No photos here yet."))); }
  };
  view.redraw = () => { const y = main.scrollTop; draw(); main.scrollTop = y; };
  filters(() => { clearPicks(); draw(); }); draw(); main.scrollTop = 0;
}
const draw = {
  async periods(id) {
    periodList = (await api("periods")).periods;
    if (id) {
      const p = periodList.find(p => p.id === +id); if (!p) return go("periods");
      view.period = p.id; await load();
      const end = p.last_day || "9999";
      return showTimeline(all().filter(i => lib.day[i] && lib.day[i] >= p.first_day && lib.day[i] <= end), p.name, span(p));
    }
    const card = p => h("div", { class: "card " + p.kind }, h("button", { onclick: () => go("periods", p.id) },
      h("div", { class: "cover" }, p.cover && h("img", { src: `/thumb/${p.cover}`, alt: "" })), h("b", {}, p.name), h("span", { class: "dim" }, `${span(p)}  ·  ${num(p.count)}`)),
      h("button", { class: "edit", "aria-label": `Edit ${p.name}`, onclick: () => editPeriod(p) }, "Edit"));
    const old = (a, b) => a.first_day < b.first_day ? -1 : a.first_day > b.first_day ? 1 : 0;
    const chapters = periodList.filter(p => p.kind === "chapter").sort(old), trips = periodList.filter(p => p.kind === "trip").sort(old);
    // Each trip belongs to the last chapter that had started by then; trips before every chapter stand alone.
    const parts = chapters.map(c => ({ chapter: c, trips: [] })), loose = [];
    for (const t of trips) (parts.findLast(x => x.chapter.first_day <= t.first_day)?.trips || loose).push(t);
    if (loose.length) parts.unshift({ trips: loose, first: loose[0] });
    const ages = p => { const a = p.first_day.slice(0, 4), b = p.last_day ? p.last_day.slice(0, 4) : "now"; return a === b ? a : `${a} – ${b}`; };
    tools.replaceChildren(h("button", { class: "btn", onclick: () => editPeriod() }, "New period"));
    main.replaceChildren(h("div", { class: "page" },
      periodList.length ? null : h("div", {}, h("h1", {}, "Your life in periods"), h("p", { class: "dim" }, "Give a time in your life a name and two dates. The photos fall in by themselves.")),
      h("ol", { class: "life" }, ...parts.map(x => h("li", {}, h("time", {}, ages(x.chapter || x.first)),
        x.chapter ? card(x.chapter) : null, x.trips.length ? h("div", { class: "trips" }, ...x.trips.map(card)) : null)))));
    if (view.restore) main.scrollTop = view.restore;
  },
  async photos() { await load(); showTimeline(all()); },
  async people(id) {
    if (id) {
      const p = await api(`person?id=${id}`); await load();
      const want = new Set(p.files);
      showTimeline(all().filter(i => want.has(lib.id[i])), p.name, "In these photos");
      tools.prepend(h("button", { class: "btn", onclick: () => renamePerson(p) }, "Rename"),
        h("button", { class: "btn", onclick: act(async () => { await api("hide_person", { id: p.id, hidden: !p.hidden }); toast(p.hidden ? `${p.name} is back` : `${p.name} is hidden. The photos stay.`); go("people"); }) }, p.hidden ? "Show again" : "Hide"));
      return;
    }
    const d = await api("people"), names = h("datalist", { id: "names" }, ...d.people.map(p => h("option", { value: p.name })));
    const face = f => h("div", { class: "round" }, f && h("img", { src: `/face/${f}`, alt: "", onerror: e => e.target.remove() }));
    const group = g => {
      const box = h("form", { class: "group" }), input = h("input", { class: "field", placeholder: "Name", "aria-label": `Name for this group of ${g.size} faces`, list: "names", autocomplete: "off" });
      const done = text => { const next = box.nextElementSibling?.querySelector("input"); box.remove(); next?.focus(); toast(text); if (!main.querySelector(".group")) route(); };
      box.append(h("div", { class: "strip" }, ...g.faces.slice(0, 4).map(face)), h("div", { class: "line" }, input,
        h("button", { class: "btn" }, "Save"), h("button", { type: "button", class: "btn", onclick: act(async () => { await api("hide_group", { cluster: g.cluster }); done("Hidden. You can bring them back below."); }) }, "Hide")));
      box.onsubmit = act(async e => { e.preventDefault(); const name = input.value.trim(); await api("name_group", { cluster: g.cluster, name }); done(`${name}: ${count(g.size, "face", "faces")} saved`); });
      return box;
    };
    const card = p => h("button", { class: "person", onclick: () => go("people", p.id) }, face(p.face), h("b", {}, p.name), h("span", { class: "dim" }, count(p.photos, "photo", "photos")));
    const missing = d.photos - d.scanned;
    main.replaceChildren(h("div", { class: "page" }, names,
      d.people.length ? h("div", { class: "people" }, ...d.people.map(card)) : null,
      d.groups.length ? h("h2", {}, "Who is this?") : null, d.groups.length ? h("div", { class: "groups" }, ...d.groups.map(group)) : null,
      !d.groups.length && h("p", { class: "dim" }, !d.faces ? "No faces found yet. The face scan has to run first." : d.people.length ? "Every larger group has a name." : `${count(d.faces, "face", "faces")} found. They still have to be sorted into groups.`),
      missing > 50 && d.faces ? h("p", { class: "dim" }, `${count(missing, "photo is", "photos are")} not scanned for faces yet.`) : null,
      d.hidden.length ? h("details", {}, h("summary", {}, count(d.hidden.length, "hidden person", "hidden people")), h("div", { class: "people" }, ...d.hidden.map(card))) : null));
  },
  async care() {
    const c = await api("care"), b = c.backup;
    const row = (title, text, btn, warn) => h("div", {}, h("div", {}, h("b", {}, title), h("p", { class: warn ? "warn" : "" }, text)), btn);
    const run = (name, label, cls = "btn", off = false) => h("button", { class: cls, disabled: off, onclick: act(async () => { await api(name, {}); poll(); }) }, label);
    const problem = !b.ready ? b.message : b.missing.length ? `Folder not found: ${b.missing.join(", ")}` : b.uncovered.length ? `Not in the backup yet: ${b.uncovered.join(", ")}` : "";
    const last = b.last ? `Last backup ${new Date(b.last * 1000).toLocaleDateString("en", { day: "numeric", month: "long", year: "numeric" })}` : "Never backed up";
    main.replaceChildren(h("div", { class: "page" }, h("div", { class: "rows" },
      row("Backup", `${last}${b.target ? `, to ${b.target}` : ""}${problem ? `. ${problem}` : ""}`, run("backup", "Back up now", "main-btn", !b.ready), problem),
      row("New photos", `${count(c.files, "photo or video", "photos and videos")} in the library`, run("scan", "Look for new photos")),
      row("No date", `${count(c.undated, "file has", "files have")} no real date, so no period shows them`, null),
      row("Set aside", `${count(c.quarantine, "file", "files")} waiting in quarantine. Nothing there has been deleted.`, null),
      row("Import, duplicates, sorting and settings", "Still in the classic window while they move over here", h("button", { class: "btn", onclick: act(() => api("classic", {})) }, "Open classic window"))),
      h("h2", {}, "What the app did"), h("div", { class: "rows" }, ...c.ops.map(o => row(new Date(o.ts * 1000).toLocaleDateString("en", { day: "numeric", month: "long", year: "numeric" }), o.summary,
        o.undone ? h("span", { class: "dim" }, "Undone") : o.undoable ? h("button", { class: "btn", onclick: () => confirmUndo(o) }, "Undo") : null)))));
  },
};
function renamePerson(p) {
  const input = h("input", { class: "field", value: p.name, required: true });
  const form = h("form", {}, h("h1", {}, "Rename"), h("label", {}, h("span", {}, "Use an existing name to join two people into one"), input),
    h("div", { class: "end" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn" }, "Save")));
  form.onsubmit = act(async e => { e.preventDefault(); const r = await api("rename_person", { id: p.id, name: input.value }); dialog.close(); go("people", r.id); });
  dialog.replaceChildren(form); dialog.showModal();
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
  const form = h("form", {}, h("h1", {}, p ? "Edit period" : "New period"), f("Name", name), h("div", { class: "two" }, f("First day", a), f("Last day (empty: still going)", b)), f("Kind", kind),
    h("div", { class: "end" }, p && h("button", { type: "button", class: "btn left", onclick: act(async () => { await api("remove_period", { id: p.id }); dialog.close(); toast("Period removed. Its photos are untouched."); go("periods"); }) }, "Remove period"),
      h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn" }, "Save")));
  form.onsubmit = act(async e => { e.preventDefault(); await api("save_period", { id: p?.id, name: name.value, first_day: a.value, last_day: b.value || null, kind: kind.value }); dialog.close(); go("periods"); });
  dialog.replaceChildren(form); dialog.showModal();
}
/* ---------- feedback: text, pasted screenshots, a voice message; stays on this PC ---------- */
const asBase64 = blob => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result.split(",")[1]); r.onerror = () => no(new Error("That could not be read")); r.readAsDataURL(blob); });
async function writeFeedback() {
  const pictures = [], page = location.hash.slice(1) || "periods";
  let voice = null, recorder = null, tick = 0;
  const text = h("textarea", { class: "field", rows: 5, "aria-label": "Your feedback", placeholder: "What should be different? Ctrl+V adds a screenshot." });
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
    waiting.replaceChildren(...(list.length ? [h("h2", {}, "Waiting for Claude"), h("div", { class: "rows" }, ...list.map(n => h("div", {}, h("div", {},
      h("b", {}, n.text || (n.voice ? "Voice message" : "Screenshot")), h("p", {}, [new Date(n.ts * 1000).toLocaleString("en", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit", hour12: false }), n.files - n.voice ? count(n.files - n.voice, "screenshot", "screenshots") : "", n.voice && n.text ? "voice message" : ""].filter(Boolean).join("  ·  "))),
      h("button", { type: "button", class: "btn", onclick: act(async () => { await api("remove_note", { id: n.id }); drawWaiting(); }) }, "Delete"))))] : []));
  };
  const send = h("button", { class: "main-btn" }, "Save");
  const form = h("form", { class: "feedback" }, h("h1", {}, "Feedback"), text, shots, sound, h("div", { class: "end" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Close"), send), waiting);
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
      await api("send_note", { text: text.value, page, pictures: await Promise.all(pictures.map(p => asBase64(p.blob))), voice: voice && await asBase64(voice) });
      dialog.close(); toast("Saved. Tell Claude that you left feedback.");
    } finally { send.disabled = false; }
  });
  dialog.addEventListener("close", () => { if (recorder) { recorder.onstop = null; recorder.stop(); stopMic(); } }, { once: true });
  dialog.replaceChildren(form); drawSound(); dialog.showModal(); text.focus(); await drawWaiting();
}
$("#feedback").onclick = act(writeFeedback);
async function load(force) { if (!lib || force) lib = await api("timeline"); }

/* ---------- running job ---------- */
function outcome(j) {
  const r = j.result || {};
  if ("restored" in r) return `${count(r.restored, "file", "files")} moved back` + (r.left ? `. ${num(r.left)} could not be moved, for example because they are open. You can press Undo again.` : r.skipped ? `. ${num(r.skipped)} no longer exist.` : "");
  if ("redated" in r) return `${count(r.redated, "original date", "original dates")} back` + (r.skipped ? `. ${num(r.skipped)} could not be reached and kept theirs.` : "");
  if ("exported" in r) return `${r.exported < r.asked ? `${num(r.exported)} of ` : ""}${count(r.asked, "file", "files")} copied to ${r.folder}`;
  if ("moved" in r) return `${count(r.moved, "file", "files")} set aside` + (r.skipped ? `, ${num(r.skipped)} could not be moved` : "") + ". Undo is in Care.";
  if ("copied" in r) return r.status === "ok" ? `Backup finished: ${count(r.copied + r.updated, "file", "files")} copied` : `Backup ${r.status}. ${(r.error_list || [])[0] || ""}`;
  return `${j.title}: done`;
}
let soon = 0;
function refreshSoon() {  // show what a job changed, but never while someone is looking at a photo, selecting or typing
  const quiet = () => viewer.hidden && !dialog.open && !picked.size && !(document.activeElement?.tagName === "INPUT" && document.activeElement.value && document.activeElement.type !== "range");
  clearInterval(soon);
  if (quiet()) return reload();
  soon = setInterval(() => { if (quiet()) { clearInterval(soon); reload(); } }, 700);
}
let polling = false;
async function poll() {
  if (polling) return; polling = true;
  const box = $("#job");
  try {
    for (;;) {
      const j = await api("job");
      if (!j.running) {
        if (!box.hidden) { box.hidden = true; toast(j.error ? `${j.title}: ${j.error}` : outcome(j)); refreshSoon(); }
        break;
      }
      box.hidden = false;
      box.replaceChildren(h("span", {}, j.text || j.title), h("button", { class: "btn", onclick: act(() => api("cancel", {})) }, "Stop"));
      await new Promise(r => setTimeout(r, 500));
    }
  } catch (e) { toast(e.message); } finally { polling = false; }
}

/* ---------- navigation ---------- */
let lifeScroll = 0;  // coming back from a chapter lands where you left
function go(page, id) { const to = "#" + page + (id ? "/" + id : ""); if (location.hash === to) route(); else location.hash = to; }
async function route() {
  const [page, id] = (location.hash.slice(1) || "periods").split("/"), name = draw[page] ? page : "periods";
  if (view?.page === "periods" && !view.period) lifeScroll = main.scrollTop;
  closeViewer(); if (picked.size) clearPicks(); view?.tl?.destroy(); view = { page: name, restore: lifeScroll };
  tools.replaceChildren();
  $("#nav").replaceChildren(...Object.entries(PAGES).map(([k, t]) => h("button", { "aria-current": k === name ? "page" : null, onclick: () => go(k) }, t)));
  try { await draw[name](id); } catch (e) { main.replaceChildren(h("div", { class: "page" }, h("p", {}, e.message))); }
}
addEventListener("hashchange", route);
route(); poll();
