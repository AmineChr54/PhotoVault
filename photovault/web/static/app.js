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
function toast(text) {
  const t = $("#toast"); t.textContent = text; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.hidden = true, 5000);
}
const act = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message); } };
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
  }
  destroy() { main.removeEventListener("scroll", this.onscroll); removeEventListener("resize", this.onresize); cancelAnimationFrame(this.frame); }
  layout() {
    const width = main.clientWidth - 88, gap = 3;
    const cols = Math.max(3, Math.round(width / 190));
    this.size = (width - gap * (cols - 1)) / cols;
    this.blocks = [];
    let y = 8, prev = null, row = null;
    if (this.title) { this.blocks.push({ y, h: 84, big: true }); y += 84; }
    const years = [];
    this.items.forEach((ix, pos) => {
      const ym = lib.day[ix].slice(0, 7);
      if (ym !== prev) {
        prev = ym;
        if (row) y += this.size + gap;
        this.blocks.push({ y, h: 58, head: ym ? monthName(ym) : "No date" });
        if (ym.slice(0, 4) !== years.at(-1)?.year) years.push({ year: ym.slice(0, 4), y });
        y += 58; row = null;
      }
      if (!row || row.n === cols) {
        if (row) y += this.size + gap;
        row = { y, h: this.size, from: pos, n: 0 }; this.blocks.push(row);
      }
      row.n++;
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
    if (b.head) return h("div", { class: "head", style }, h("b", {}, b.head));
    const row = h("div", { class: "row", style });
    for (let i = 0; i < b.n; i++) {
      const pos = b.from + i, ix = this.items[pos], day = lib.day[ix];
      const img = h("img", { alt: "", src: `/thumb/${lib.id[ix]}`, decoding: "async", draggable: "false" });
      img.onerror = () => img.remove();
      row.append(h("button", { class: "tile", style: `width:${this.size}px`, onclick: () => openViewer(this, pos),
        "aria-label": `${lib.video[ix] ? "Video" : "Photo"}${day ? ", " + dayName(day) : ", no date"}` }, img, lib.video[ix] ? h("i") : null));
    }
    return row;
  }
}
function select(items) {
  const cam = filter.camera === "" ? -1 : lib.cameras.indexOf(filter.camera);
  return items.filter(i => (filter.kind === "" || lib.video[i] === +filter.kind) && (cam < 0 || lib.camera[i] === cam));
}
const all = () => lib.id.map((_, i) => i);

/* ---------- viewer ---------- */
let shown = null;
function openViewer(tl, pos) { shown = { tl, pos, from: document.activeElement }; viewer.hidden = false; showItem(); }
function closeViewer() { if (!shown) return; viewer.hidden = true; viewer.replaceChildren(); shown.tl.scrollToItem(shown.pos); shown.from?.focus?.(); shown = null; }
function step(d) { if (!shown) return; const p = shown.pos + d; if (p < 0 || p >= shown.tl.items.length) return; shown.pos = p; showItem(); }
function showItem() {
  const ix = shown.tl.items[shown.pos], id = lib.id[ix], video = lib.video[ix];
  const info = h("p", {}, lib.day[ix] ? dayName(lib.day[ix]) : "No date");
  const media = video ? h("video", { src: `/file/${id}`, controls: true, autoplay: true, poster: `/thumb/${id}` }) : h("img", { src: `/file/${id}`, alt: "" });
  media.onerror = () => { media.replaceWith(h("span", {}, video ? "This video format can't play here. Use Open." : "This photo can't be shown.")); };
  const cover = view?.period ? h("button", { onclick: act(async () => { await api("cover", { period: view.period, file: id }); toast("Cover changed"); }) }, "Use as cover") : null;
  viewer.replaceChildren(
    h("div", { class: "bar" }, info, cover,
      h("button", { onclick: act(() => api("reveal", { id, open: true })) }, "Open"),
      h("button", { onclick: act(() => api("reveal", { id })) }, "Show in folder"),
      h("button", { onclick: closeViewer }, "Close")),
    h("div", { class: "stage" },
      shown.pos > 0 && h("button", { class: "side prev", "aria-label": "Previous", onclick: () => step(-1) }, "‹"), media,
      shown.pos < shown.tl.items.length - 1 && h("button", { class: "side next", "aria-label": "Next", onclick: () => step(1) }, "›")));
  const next = shown.tl.items[shown.pos + 1];
  if (next !== undefined && !lib.video[next]) new Image().src = `/file/${lib.id[next]}`;
  api(`item?id=${id}`).then(r => { if (info.isConnected) info.textContent = [r.date_taken && r.date_src !== "mtime" ? `${dayName(r.date_taken)}, ${r.date_taken.slice(11, 16)}` : "No date", r.camera, r.name].filter(Boolean).join("  ·  "); }).catch(() => {});
}
addEventListener("keydown", e => {
  if (viewer.hidden) return;
  if (e.key === "Escape") closeViewer(); else if (e.key === "ArrowLeft") step(-1); else if (e.key === "ArrowRight") step(1);
});

/* ---------- pages ---------- */
function filters(redraw) {
  const pick = (label, key, opts) => { const s = h("select", { "aria-label": label, onchange: () => { filter[key] = s.value; redraw(); } }, ...opts.map(([v, t]) => h("option", { value: v }, t))); s.value = filter[key]; return s; };
  const n = lib.cameras.map(() => 0); lib.camera.forEach(c => n[c]++);
  const cams = lib.cameras.map((c, i) => [c, n[i]]).filter(([c, k]) => c && k >= 20).sort((a, b) => b[1] - a[1]);
  tools.replaceChildren(pick("Kind", "kind", [["", "Photos and videos"], ["0", "Photos"], ["1", "Videos"]]),
    pick("Taken with", "camera", [["", "Every camera"], ...cams.map(([c]) => [c, c])]));
}
function showTimeline(items, title, sub) {
  const draw = () => {
    view?.tl?.destroy();
    const list = select(items);
    if (list.length) view.tl = new Timeline(list, title, sub && `${sub}  ·  ${count(list.length, "item", "items")}`);
    else { view.tl = null; main.replaceChildren(h("div", { class: "page" }, title && h("h1", {}, title), h("p", { class: "dim" }, items.length ? "Nothing matches this filter." : "No photos here yet."))); }
  };
  filters(draw); draw(); main.scrollTop = 0;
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
  if ("copied" in r) return r.status === "ok" ? `Backup finished: ${count(r.copied + r.updated, "file", "files")} copied` : `Backup ${r.status}. ${(r.error_list || [])[0] || ""}`;
  return `${j.title}: done`;
}
let polling = false;
async function poll() {
  if (polling) return; polling = true;
  const box = $("#job");
  try {
    for (;;) {
      const j = await api("job");
      if (!j.running) {
        if (!box.hidden) { box.hidden = true; toast(j.error ? `${j.title}: ${j.error}` : outcome(j)); lib = null; route(); }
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
  closeViewer(); view?.tl?.destroy(); view = { page: name, restore: lifeScroll };
  tools.replaceChildren();
  $("#nav").replaceChildren(...Object.entries(PAGES).map(([k, t]) => h("button", { "aria-current": k === name ? "page" : null, onclick: () => go(k) }, t)));
  try { await draw[name](id); } catch (e) { main.replaceChildren(h("div", { class: "page" }, h("p", {}, e.message))); }
}
addEventListener("hashchange", route);
route(); poll();
