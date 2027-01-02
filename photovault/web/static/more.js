"use strict";
/* Search, map, tidying up and editing. Loaded after app.js. */
const positions = () => new Map(lib.id.map((id, i) => [id, i]));

/* ---------- search ---------- */
let turn = 0;
const these = ids => { const first = positions(), v = new Map(ids.map(i => [i, lib.v[first.get(i)]])); return () => { const at = positions(); return ids.filter(i => at.has(i) && lib.v[at.get(i)] === v.get(i)).map(i => at.get(i)); }; };  // the same files, also in a newer list
draw.search = async start => {
  const here = view; await load(); if (view !== here) return;
  const input = $("#q"), chips = $("#find .found");  // in the bar, where it works from every page
  if (document.activeElement !== input || !input.value.trim()) input.value = decodeURIComponent(start || "");  // somebody may be typing on
  const empty = async () => {
    const d = await api("hints"); if (input.value.trim() || view !== here) return;
    const group = (title, list) => list.length ? [h("h2", {}, title), h("div", { class: "chips" }, ...list.map(t => h("button", { onclick: () => { input.value = t + " "; input.focus(); run(); } }, t)))] : [];
    view.tl?.destroy(); view.tl = null; drawZoom(); where("Photo Vault");
    main.replaceChildren(h("div", { class: "page hints" }, h("h1", {}, "What are you looking for?"), ...group("People", d.people), ...group("Places", d.places), ...group("Periods", d.periods),
      ...group("Try", ["sunset", "food", "last summer", "videos from this year", "screenshots", "favourites"])));
  };
  const run = async () => {
    const text = input.value.trim(), my = ++turn, home = view;
    history.replaceState(history.state, "", "#search" + (text ? "/" + encodeURIComponent(text) : ""));
    if (!text) { chips.replaceChildren(); return empty(); }
    const r = await api("search?q=" + encodeURIComponent(text)); if (my !== turn || view !== home) return;
    const found = ids => { const at = positions(); return ids.map(i => at.get(i)).filter(i => i !== undefined); }, items = found(r.ids);
    const drop = c => h("button", { type: "button", title: "Remove", onclick: () => { input.value = input.value.replace(c.text, " ").replace(/\s+/g, " ").trim(); run(); input.focus(); } }, c.text, icon("close"));
    chips.replaceChildren(...r.understood.map(drop), h("span", {}, count(items.length, "result", "results") + (r.pending ? ", still comparing the pictures" : r.rest && !r.semantic ? ", by words only" : "")));
    if (viewer.hidden && !picked.size) {
      const y = main.scrollTop, same = view.asked === text; view.asked = text;
      let ids = r.ids; const fresh = async () => { const r = await api("search?q=" + encodeURIComponent(text)); return () => { ids = r.ids; }; };
      showTimeline(() => found(ids), null, null, null, { plain: true, flat: !!r.rest, top: 102, fresh }); if (same) main.scrollTop = y;
      if (!items.length) main.replaceChildren(h("div", { class: "page hints" }, h("p", { class: "dim" }, r.pending ? "Comparing the pictures. The first search takes a moment." : "Nothing found. Try fewer or other words.")));
    }
    if (r.pending) setTimeout(() => { if (my === turn && view === home) run().catch(() => {}); }, 1000);
  };
  view.find = act(run); view.redraw = () => run(); await run(); input.focus();
};

/* ---------- map ---------- */
let there = null;
/* ---------- is this them? yes or no, one face at a time ---------- */
const WHY = [["F", "I forgot the name", "forgot"], ["X", "I don't know them", "stranger"], ["0", "Not a real person", "nobody"]];  // the keys for what the menu says too
/* How many times larger the photo has to be so that the face fills almost half of it, and where its left and top edge are then, in parts
   of the frame. mx, my: how far the pointer has moved since. The photo always fills the frame. */
function closeUp([x1, y1, x2, y2], mx = 0, my = 0) {
  const z = Math.min(12, Math.max(1.8, .45 / Math.max(x2 - x1, y2 - y1, .001))), edge = c => Math.min(0, Math.max(1 - z, .5 - c * z));
  return { z, x: edge((x1 + x2) / 2 + mx), y: edge((y1 + y2) / 2 + my) };
}
function closer(box, { id, v, at }) {  // the face in the photo from close by, without the ring, while the pointer is on it. Moving the pointer looks around
  const img = box.firstChild; let from = null, sharp = false, light = 1;
  const put = (mx, my) => { const c = closeUp(at, mx, my); img.style.transform = `translate(${c.x * 100}%, ${c.y * 100}%) scale(${c.z})`; };
  const on = e => { const r = box.getBoundingClientRect(); from = e && [e.clientX, e.clientY, r.width, r.height]; light = brighter(img, at); box.classList.add("near"); img.style.filter = light > 1 ? `brightness(${light})` : ""; put(0, 0);
    if (!sharp) { sharp = true; const full = new Image(); full.onload = () => { if (box.isConnected) img.src = full.src; }; full.src = `/file/${id}?v=${v}`; } };
  const off = () => { from = null; box.classList.remove("near"); img.style.transform = img.style.filter = ""; };
  img.onload = () => { if (!box.classList.contains("near")) return; light = brighter(img, at); img.style.filter = light > 1 ? `brightness(${light})` : ""; };  // the pointer was there before the picture
  box.onpointerenter = e => { if (e.pointerType !== "touch") on(e); }; box.onpointerleave = off;
  box.onpointermove = e => { if (!box.classList.contains("near")) return; if (!from) { const r = box.getBoundingClientRect(); from = [e.clientX, e.clientY, r.width, r.height]; } const z = closeUp(at).z / 1.5; put((e.clientX - from[0]) / from[2] / z, (e.clientY - from[1]) / from[3] / z); };
  box.closer = () => box.classList.contains("near") ? off() : on(); return box;
}
const MARGIN = 95;  // of 255: a face darker than this is shown brighter
function brighter(img, [x1, y1, x2, y2] = [0, 0, 1, 1]) {  // how much brighter a dark face has to be to see who it is. Only for the eye, the photo stays as it is
  try {
    const c = Object.assign(document.createElement("canvas"), { width: 12, height: 12 }), g = c.getContext("2d"), w = img.naturalWidth, t = img.naturalHeight; g.drawImage(img, x1 * w, y1 * t, (x2 - x1) * w, (y2 - y1) * t, 0, 0, 12, 12);
    const d = g.getImageData(0, 0, 12, 12).data; let sum = 0; for (let i = 0; i < d.length; i += 4) sum += .3 * d[i] + .59 * d[i + 1] + .11 * d[i + 2];
    return Math.min(3, Math.max(1, MARGIN / Math.max(sum / 144, 1)));
  } catch { return 1; }
}
const lighter = round => { const img = round.firstChild; img.onload = () => { const b = brighter(img); if (b > 1) img.style.filter = `brightness(${b})`; }; return round; };
draw.ask = async id => {
  const side = id === "side", ask = () => api("questions" + (side ? "?side=1" : id ? `?person=${id}` : ""));  // side: faces seen from the side. Who is this, without a guess to say yes to
  const here = view, d = await ask(); if (view !== here) return;
  const back = id && !side ? () => go("people", id) : () => go("people"), todo = [...d.same.map(s => ({ same: s })), ...d.questions], done = []; let at = 0, busy = false;
  const pic = (f, cls = "round") => h("div", { class: cls }, h("img", { src: `/face/${f}`, alt: "", onerror: e => e.target.remove() }));
  const say = act(async yes => {  // true, false or null for later
    if (busy || at >= todo.length) return;
    if (!todo[at].same) return quick(q => yes === null ? api("ask_later", { face: q.face }) : api("answer", { face: q.face, person: q.person, yes }), yes === null ? { later: true } : {});
    busy = true; await line; const q = todo[at];
    try {
      if (yes === null) done.push({ later: true });
      else { const { a, b } = q.same, r = await api("same_person", { a: a.id, b: b.id, yes });
        if (yes) for (const t of todo) if (t.person === b.id) Object.assign(t, { person: a.id, name: a.name, was: b });  // asked about the one they are now
        done.push(yes ? { ...r, b: b.id } : { no: { a: a.id, b: b.id, score: r.score } }); }
      at++;
    } catch (e) { toast(e.message); todo.splice(at, 1); } finally { busy = false; }
    await show(yes);
  });
  const undo = act(async () => { if (busy || !done.length) return; busy = true; try { await line; const a = done.at(-1); if (!a) return; if (a.undo) await api("people_undo", { n: a.undo }); else if (a.joined) { await api("undo_same", { joined: a.joined }); for (const t of todo) if (t.was?.id === a.b) { Object.assign(t, { person: a.b, name: t.was.name }); delete t.was; } } else if (a.no) await api("undo_same", a.no); else if (!a.later) await api("undo_answer", a); done.pop(); at -= a.n || 1; } finally { busy = false; } await show(); });
  let line = Promise.resolve(), since = 0;  // the answers are saved one after the other while the next face is there already
  const quick = (save, a) => {
    if (busy || at >= todo.length || performance.now() - since < 250) return;  // a key pressed twice must not answer for a face nobody has seen yet
    const q = todo[at]; done.push(a); at++;
    line = line.then(() => save(q)).then(r => { Object.assign(a, r); }, e => {  // not saved: it is asked again at the end, but only once
      toast(e.message); done.splice(done.indexOf(a), 1); todo.splice(todo.indexOf(q), 1); at--; if (!q.again) todo.push({ ...q, again: true }); });
    return show(true);
  };
  const isThis = (body, then) => quick(async q => { const r = await api("this_is", { face: q.face, ...body }); then?.(r); return { undo: r.undo }; }, {});
  const cant = () => isThis({ label: "unclear" });
  const inPhoto = () => { const p = todo[at]?.photo?.id; let from = at, to = at; if (p) { while (todo[from - 1]?.photo?.id === p) from--; while (todo[to + 1]?.photo?.id === p) to++; } return { from, to, left: to - at + 1, all: to - from + 1 }; };  // the faces of one photo come one after the other
  const nobody = () => {  // all at once: the user knows neither this one nor the others that are still open in this photo
    const { left } = inPhoto(); if (busy || left < 2 || performance.now() - since < 250) return;
    const list = todo.slice(at, at + left), a = { n: left }; done.push(a); at += left;
    line = line.then(() => api("strangers", { faces: list.map(q => q.face) })).then(r => { Object.assign(a, r); }, e => { toast(e.message); done.splice(done.indexOf(a), 1); todo.splice(todo.indexOf(list[0]), left); at -= left; todo.push(...list.filter(q => !q.again).map(q => ({ ...q, again: true }))); });
    return show(true);
  };
  // What was saved is told in the card and not in a message, which would cover the next answers
  const names = everyone(), really = act(async name => {  // not them, but this one: teaches more than a plain no
    name = name.trim(); if (!name) return;
    await isThis({ name }, r => { const text = `${r.name} saved${r.more ? `, and ${count(r.more, "more face that looks", "more faces that look")} the same` : ""}`, far = $(".ask .far");
      if (far && view === here) { far.querySelector("b")?.remove(); far.append(h("b", {}, text)); }
      if (![...names.options].some(o => o.value === r.name)) names.append(h("option", { value: r.name })); });
  });
  const somebody = q => { const field = h("input", { class: "field", id: "really", placeholder: "Type a name, also a new one", "aria-label": "Who it really is", list: "everyone", autocomplete: "off", onkeydown: e => { if (e.key === "Escape") { field.value = ""; field.blur(); } } });
    return h("form", { class: "really", onsubmit: e => { e.preventDefault(); really(field.value); } }, h("span", { class: "dim" }, side ? q.else.length ? "Maybe" : "It is" : "No, it is"), ...q.else.map((p, i) => h("button", { type: "button", class: "btn", title: `This is ${p.name} (key ${i + 1})`, onclick: () => really(p.name) }, pic(p.face), h("span", {}, p.name), sure(p), h("kbd", {}, i + 1))), names, field, h("button", { class: "btn save" }, "Save")); };
  const SURE = .6, sure = p => p.sure >= SURE && h("small", {}, `${Math.round(p.sure * 100)} %`); let picks = [], on = -1;  // the answer Enter gives: the likely one if there is one, and the arrow keys move it
  const mark = n => { picks[on]?.classList.remove("on"); on = n; picks[on]?.classList.add("on"); };
  const show = async moved => {
    if (view !== here) return;
    picks = []; on = -1; if (at >= todo.length) await line; if (view !== here) return;
    if (at >= todo.length) {
      const said = done.filter(a => !a.later).length;
      main.replaceChildren(h("div", { class: "ask" }, h("h1", {}, todo.length ? "Learning from your answers" : "No questions"), h("p", { class: "dim" }, todo.length ? "This takes a few seconds." : side ? "No faces from the side are waiting." : "Every face I am unsure about has an answer.")));
      const r = said ? await api("learn", {}).catch(() => ({})) : {}; if (view !== here) return; const left = said && (await ask()).questions.length; if (view !== here) return;
      main.replaceChildren(h("div", { class: "ask" }, h("h1", {}, said ? "Thank you" : "No more questions for now"), said ? h("p", { class: "dim" }, r.named === undefined ? "Your answers are saved." : `${learned(r)}${r.found ? ` Of 100 new faces of people I know, I now name about ${r.found} by myself.` : ""}`) : "",
        h("div", { class: "answers" }, h("button", { class: left ? "btn" : "main-btn", onclick: back }, "Done"), left ? h("button", { class: "main-btn", onclick: route }, "Go on") : ""))); return;
    }
    const q = todo[at], s = q.same, next = todo[at + 1]; if (next?.face) new Image().src = `/face/${next.face}`; if (next?.photo) new Image().src = thumb(next.photo.id, next.photo.v, "l");
    const here_ = s ? null : inPhoto(), p = !s && q.photo, about = p && [p.part, p.day && dayName(p.day), p.place, here_.all > 1 && `face ${at - here_.from + 1} of ${here_.all} in this photo`].filter(Boolean).join(" · ");
    const why = s ? "" : h("div", { class: "answers why" }, here_.left > 1 ? h("button", { class: "btn", title: "This one and the others that are still open in this photo", onclick: nobody }, `I don't know these ${num(here_.left)}`, h("kbd", {}, "R")) : "", h("button", { class: "btn", onclick: cant }, "I can't tell", h("kbd", {}, "C")), h("button", { class: "btn", onclick: () => say(null) }, "Ask me later", h("kbd", {}, "Space")), ...WHY.map(([key, text, kind]) => h("button", { class: "btn", onclick: () => isThis(asBody(kind)) }, text, h("kbd", {}, key))));
    const answers = side ? "" : h("div", { class: "answers" }, h("button", { class: "btn no", onclick: () => say(false) }, "No", h("kbd", {}, "N")), s ? h("button", { class: "btn", onclick: () => say(null) }, "Ask me later", h("kbd", {}, "Space")) : "",
      h("button", { class: "main-btn", onclick: () => say(true) }, "Yes", !s && sure(q), s?.b.real ? "" : h("kbd", {}, "Y")));
    const card = s ? h("div", { class: "ask" }, h("h1", {}, "Is this the same person?"), h("div", { class: "two" }, ...[s.a, s.b].map(p => h("div", {}, h("div", { class: "strip" }, ...p.faces.map(f => pic(f))), h("b", {}, p.name)))),
        h("p", { class: "dim" }, s.b.real ? `With Yes, ${s.b.name} becomes another name of ${s.a.name}.` : `With Yes, all of them are ${s.a.name}.`), answers)
      : h("div", { class: side ? "ask" : "ask more" }, h("h1", {}, side ? "Who is this?" : `Is this ${q.name}?`), about ? h("p", { class: "dim about" }, about, p.also?.length ? h("span", {}, `With ${p.also.slice(0, 6).join(", ")}${p.also.length > 6 ? ` and ${num(p.also.length - 6)} more` : ""}`) : "") : "", h("div", { class: "look" }, lighter(pic(q.face, "round big")), q.photo ? closer(whole(q.photo), q.photo) : ""),
        ...side ? [somebody(q)] : [h("div", { class: "like" }, h("span", { class: "dim" }, `${q.name}, for comparison`), ...q.like.map(f => pic(f))), answers, somebody(q)], why);
    card.append(h("p", { class: "dim far" }, `${num(at + 1)} of ${num(todo.length)}`, !s && h("span", { class: "hint" }, "Enter takes the marked answer, arrow keys move the mark, Z or the pointer zooms in"), done.length ? h("button", { class: "btn", onclick: undo }, "Back") : ""));
    main.replaceChildren(card); since = performance.now(); picks = [...card.querySelectorAll(".really .btn:not(.save), .answers button")]; if (!s && (q.sure >= SURE || q.else[0]?.sure >= SURE)) mark(picks.findIndex(b => b.matches(q.sure >= SURE ? ".main-btn" : ".really .btn")));
    if (moved !== undefined) card.animate([{ opacity: 0, translate: "24px 0" }, { opacity: 1, translate: "0 0" }], { duration: 220, easing: "cubic-bezier(.2,.8,.2,1)" });
  };
  const rest = act(async e => {  // the last hundreds are mostly people nobody knows
    const btn = e.currentTarget, text = btn.textContent; btn.disabled = true; btn.textContent = "Comparing them, half a minute"; let d; try { await line; d = await api("sides_rest", {}); } finally { btn.disabled = false; btn.textContent = text; } if (view !== here) return;
    if (!d.faces) return toast("All that are left may be somebody you named.");
    dialog.replaceChildren(h("h1", {}, `Stop asking about ${count(d.faces, "face", "faces")}?`), h("p", {}, `They look like nobody you named. They just stay without a name. ${d.left ? `${count(d.left, "face that may be somebody you know stays", "faces that may be somebody you know stay")} in the list.` : ""} If one looks like somebody you name later, I ask again.`),
      h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn", onclick: act(async () => { dialog.close(); btn.disabled = true; btn.textContent = "Saving, half a minute"; let r; try { r = await api("sides_rest", { sure: true }); } finally { btn.disabled = false; btn.textContent = text; } if (view !== here) return; await route(); saved(`I won't ask about ${count(r.faces, "face", "faces")} any more`, r, route); }) }, "Stop asking"))); dialog.showModal();
  });
  tools.replaceChildren(side && todo.length ? h("button", { class: "btn", onclick: rest }, "Don't ask about the rest") : "", h("button", { class: "btn", onclick: back }, id && !side ? "Back to the photos" : "All people"));
  here.keys = e => { const k = e.key.toLowerCase(), face = todo[at]?.face, why = face && WHY.find(w => w[0].toLowerCase() === k);
    if (k === "enter") { if (on >= 0 && e.target.tagName !== "BUTTON") { e.preventDefault(); picks[on].click(); } } else if (k === "arrowright" || k === "arrowleft") { if (picks.length) { e.preventDefault(); const by = k === "arrowright" ? 1 : -1; mark(on < 0 ? (by > 0 ? 0 : picks.length - 1) : (on + by + picks.length) % picks.length); } }
    else if (k === "z") $(".ask .where")?.closer?.(); else if (why) isThis(asBody(why[2])); else if (k === "c") { if (face) cant(); } else if (k === "r") { if (face) nobody(); } else if (side && "yn".includes(k)) return; else if (k === "y") { if (!todo[at]?.same?.b.real) say(true); }  // two names become one: only by clicking
    else if (k === "n") say(false); else if (k === " ") { e.preventDefault(); say(null); } else if (k === "backspace") undo(); else if (todo[at]?.else?.[+k - 1]) really(todo[at].else[+k - 1].name); else if (k === "a" && $("#really")) { e.preventDefault(); $("#really").focus(); } };
  await show();
};
addEventListener("keydown", e => { if (view?.keys && !dialog.open && !$(".menu") && viewer.hidden && !e.repeat && !e.ctrlKey && !e.altKey && !e.metaKey && !/INPUT|TEXTAREA|SELECT/.test(e.target.tagName) && !(e.key === " " && e.target.tagName === "BUTTON")) view.keys(e); });
draw.family = async () => {
  const box = h("div", { id: "family" }); main.replaceChildren(box); tools.replaceChildren(h("button", { class: "btn", onclick: () => go("people") }, "All people"));
  view.map = new FamilyTree(box, { api, toast, onOpen: id => go("people", id) });
};
draw.map = async () => {
  const here = view; await load(); const [{ points }, outline] = await Promise.all([api("map"), fetch("/outline").then(r => r.json())]); if (view !== here) return;
  if (!points.length) return main.replaceChildren(h("div", { class: "page" }, h("h1", {}, "No places yet"), h("p", { class: "dim" }, "Photo Vault reads where a photo was taken from the photo itself. This happens when it looks for new photos."),
    h("button", { class: "main-btn", onclick: act(async () => { await api("scan", {}); poll(); }) }, "Look for places")));
  const at = positions(), box = h("div", { id: "map" }); main.replaceChildren(box); where("Photo Vault");
  const names = new Map(points.map(p => [p[0], p[3]]));
  view.map = new PhotoMap(box, { points: points.filter(p => at.has(p[0])), outline, thumbUrl: id => thumb(id, lib.v[at.get(id)]), onOpen: ids => {
    const n = {}; ids.forEach(i => { const p = names.get(i); if (p) n[p] = (n[p] || 0) + 1; }); const top = Object.entries(n).sort((a, b) => b[1] - a[1]);
    there = { ids, lib: lib.version, name: top.length ? top[0][0] + (top.length > 1 ? ` and ${count(top.length - 1, "place", "places")} nearby` : "") : "This place" }; go("spot");
  } });
};
draw.spot = async () => {
  const here = view; await load(); if (view !== here) return; if (!there || there.lib !== lib.version) return go("map");
  const at = positions(), items = there.ids.map(i => at.get(i)).filter(i => i !== undefined), from = these(there.ids), days = items.map(i => lib.day[i]).filter(Boolean).sort();
  const c = items.find(i => !lib.hidden[i] && !lib.video[i]) ?? items[0];
  showTimeline(from, there.name, days.length ? `${monthName(days[0])} – ${monthName(days.at(-1))}` : "", c !== undefined && { id: lib.id[c], v: lib.v[c] }, { fresh: async () => () => { there.lib = lib.version; } });
  tools.prepend(h("button", { class: "btn", onclick: () => history.back() }, "Back to the map"));
};

/* ---------- tidying up: suggestions, the user decides ---------- */
const chosen = new Map();  // what the user decided on the near-identical page. The server keeps it too, see bringPicks()
function keepChoices(version) { for (const goes of [true, false]) { const body = { page: goes ? "series goes" : "series stays", lib: version, ids: [...chosen].filter(c => c[1] === goes).map(c => c[0]) }; kept = kept.then(() => api("save_picks", body)).catch(() => {}); } }
async function bringChoices() { await kept; const [goes, stays] = await Promise.all(["goes", "stays"].map(k => api(`picks?page=series%20${k}&lib=${lib.version}`))); chosen.clear(); goes.ids.forEach(i => chosen.set(i, true)); stays.ids.forEach(i => chosen.set(i, false)); }
let looked = false;  // starts by itself once, not again after Stop
draw.tidy = async kind => {
  const here = view; await load(); const d = await api("suggestions"); if (view !== here) return;  // in this order, see server.suggestions
  const again = () => h("button", { class: "btn", onclick: act(async () => { await api("find_suggestions", {}); poll(); }) }, "Look again");
  if (!d.ready) {
    if (looked) return main.replaceChildren(h("div", { class: "page" }, h("h1", {}, "Tidy up"), h("p", { class: "dim" }, "There are no suggestions yet."), again()));
    looked = true; main.replaceChildren(h("div", { class: "page" }, h("h1", {}, "Tidy up"), h("p", { class: "dim" }, "Looking for near-identical photos, screenshots, blurry pictures and more. This takes a few minutes, and only the first time. They appear here by themselves."), h("p", { id: "far" }, "Starting")));
    try { await api("find_suggestions", {}); poll(); } catch (e) { main.firstChild.append(h("p", {}, e.message), again()); }
    return;
  }
  const at = positions();
  if (kind === "series") { await bringChoices(); if (view !== here) return; return series(d.series, at); }
  const k = d.kinds.find(k => k.kind === kind);
  if (k) {
    view.keep = true; const kept = new Set(), from = these(k.ids); view.forget = (ids, back) => ids.forEach(i => back ? kept.delete(i) : kept.add(i));
    showTimeline(() => from().filter(i => !kept.has(lib.id[i])), k.title, `${k.why} Sure about one? Select it and press Keep.`, null, { plain: true });
    const all = () => { const ids = from().map(i => lib.id[i]).filter(i => !kept.has(i) && !lib.gone?.has(i)), sel = { ids, lib: lib.version }; if (!ids.length) return;
      dialog.replaceChildren(h("h1", {}, `Keep all ${count(ids.length, "item", "items")}?`), h("p", {}, "They stay in your library and won't be suggested again."), h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn", onclick: act(async () => { dialog.close(); await keepThem(sel); }) }, "Keep all"))); dialog.showModal(); };
    tools.replaceChildren(h("button", { class: "btn", onclick: all }, "Keep all"), h("button", { class: "btn", onclick: () => go("tidy") }, "All suggestions")); return;
  }
  tools.replaceChildren(again());
  const card = (id, title, sub, to) => { const i = at.get(id); return h("div", { class: "card" }, h("button", { onclick: () => go("tidy", to) }, i !== undefined && h("img", { src: thumb(id, lib.v[i], "m"), alt: "" }), h("div", { class: "over" }, h("b", {}, title), h("span", {}, sub)))); };
  const extra = d.series.reduce((n, s) => n + s.ids.length - 1, 0);
  main.replaceChildren(h("div", { class: "tidy" }, h("div", { class: "page" }, h("h1", {}, d.series.length || d.kinds.length ? "Tidy up" : "Nothing to tidy up"), h("p", { class: "dim" }, "These are only suggestions. What you set aside waits in quarantine and can be brought back.")),
    h("div", { class: "slab" }, d.series.length ? card(d.series[0].best, "Near-identical photos", `${count(d.series.length, "series", "series")}, ${num(extra)} could go`, "series") : "",
      ...d.kinds.map(k => card(k.ids[0], k.title, count(k.ids.length, "item", "items"), k.kind)))));
};
function series(list, at) {
  const page = 30, start = reloading ? series.far || page : page, going = new Set(), version = lib.version, shots = h("div", { class: "page wide" }), decide = h("div", { id: "decide" }), shows = new Map();
  const later = () => { decide.replaceChildren(h("button", { class: "main-btn", disabled: !going.size, onclick: () => setAside({ ids: [...going], lib: version }) }, `Set aside ${count(going.size, "photo", "photos")}`)); decide.hidden = !list.length; };
  const block = s => {
    const ids = s.ids, sec = h("section", { class: "same" });
    ids.forEach(i => { const ix = at.get(i); if (!lib.favorite[ix] && (chosen.get(i) ?? i !== s.best)) going.add(i); });
    const tl = { items: ids.map(i => at.get(i)), scrollToItem() {} }, day = lib.day[at.get(ids[0])];
    sec.append(h("div", { class: "top" }, h("h2", {}, day ? dayName(day) : "No date"), h("button", { class: "btn", onclick: act(async () => { await api("keep", { ids, lib: version, series: true }); ids.forEach(i => going.delete(i)); view.busy = true; sec.remove(); later(); }) }, "Keep all")),
      h("div", { class: "shots" }, ...ids.map((i, n) => {
        const img = h("img", { src: thumb(i, lib.v[at.get(i)], "m"), alt: "" }), tag = h("b"), fig = h("figure");
        const show = () => { const out = going.has(i);  fig.className = out ? "out" : ""; tag.textContent = out ? "Goes" : i === s.best ? "Best" : "Stays"; pick.setAttribute("aria-pressed", out); };
        const pick = h("button", { "aria-label": `Photo ${n + 1} of ${ids.length}: set aside or keep`, onclick: () => { going.has(i) ? going.delete(i) : going.add(i); chosen.set(i, going.has(i)); keepChoices(version); view.busy = true; show(); later(); } }, img, tag);
        shows.set(i, show); fig.append(pick, ico("grow", "See it large", () => openViewer(tl, n, img)), h("figcaption", {}, s.reasons[i] || "")); show(); return fig;
      })));
    return sec;
  };
  view.redraw = () => { for (const [i, show] of shows) if (lib.favorite[at.get(i)] && going.delete(i)) show(); later(); };  // a favourite stays
  let shownTo = 0;
  const more = () => { more.btn?.remove(); shots.append(...list.slice(shownTo, shownTo += shownTo ? page : start).map(block)); series.far = shownTo; if (shownTo < list.length) shots.append(more.btn = h("button", { class: "btn", onclick: () => { more(); } }, `Show more (${num(list.length - shownTo)} left)`)); later(); };
  shots.append(h("h1", {}, "Near-identical photos"), h("p", { class: "dim" }, "The suggested best one stays. It is chosen by sharpness, light and size only, so look at the faces yourself. Click a photo to change your mind."));
  tools.replaceChildren(h("button", { class: "btn", onclick: () => go("tidy") }, "All suggestions")); main.replaceChildren(shots, decide); where("Photo Vault"); more();
}

/* ---------- phone ---------- */
const HOW = { no_adb: "The phone tool (adb) is missing on this PC.", no_phone: "Connect it with the USB cable. The first time, turn on USB debugging: Settings, About phone, tap Build number seven times, then System, Developer options, USB debugging.",
  unauthorized: "Unlock the phone and tap Allow. Tick Always allow, so it doesn't ask again.", several: "Unplug the other phone.", offline: "Unplug the cable and connect it again.", locked: "Unlock the phone once.", silent: "Unplug the cable and connect it again." };
draw.phone = async () => {
  const here = view, d = await api("phone"); if (view !== here) return;
  const job = (name, body = {}) => act(async () => { const r = await api(name, body); if (!r.cancelled) poll(); }), n = d.new, ready = d.targets.filter(t => t.state === "ready");
  const called = t => (t.name || t.folder || "Drive") + (t.path ? ` (${t.path.slice(0, 2)})` : "");
  const drive = t => h("div", {}, h("div", {}, h("b", {}, called(t)), h("p", { class: t.state === "refused" || t.state === "twice" ? "warn" : "" }, t.state === "ready" ? `Connected, ${gb(t.free)} free` : t.state === "away" ? "Not connected" : t.problem)), t.state === "ready" ? icon("check") : null);
  const leave = new Set(), chip = g => { const b = h("button", { class: "btn", "aria-pressed": "false", onclick: () => { leave.has(g.kind) ? leave.delete(g.kind) : leave.add(g.kind); b.setAttribute("aria-pressed", leave.has(g.kind)); b.classList.toggle("leave", leave.has(g.kind)); } }, `${g.title}: ${num(g.files)}, ${gb(g.bytes)}`); return b; };
  let top;
  if (d.state !== "ready") top = [h("h1", {}, d.state === "no_phone" ? "Connect your phone" : d.text || "The phone is not ready"), h("p", { class: "dim" }, HOW[d.state] || "")];
  else if (n) top = [h("h1", {}, n.files ? `${count(n.files, "new photo or video", "new photos and videos")}` : "Nothing new"), h("p", { class: "dim" }, n.files ? `${gb(n.bytes)}${n.videos ? `, ${count(n.videos, "video", "videos")} among them` : ""}. ` + (ready.length ? `The originals go to ${ready.map(called).join(" and ")}, this PC gets lighter copies.` : "No drive is connected, so this PC keeps the originals until one is.") : `${count(n.known, "file is", "files are")} on this PC or a drive already.`),
    n.unsure ? h("p", { class: "warn" }, `${count(n.unsure, "file", "files")} may be on a drive already that is not connected. Connect it first to avoid copying them again.`) : "", n.only_light ? h("p", { class: "warn" }, `${count(n.only_light, "file has its", "files have their")} original only on the phone, this PC has a lighter copy. Keep it there and connect a drive.`) : "", n.complete ? "" : h("p", { class: "warn" }, "Some folders on the phone could not be read."),
    n.groups.length ? h("h2", {}, "Leave something out?") : "", n.groups.length ? h("div", { class: "chips" }, ...n.groups.map(chip)) : "",
    n.files ? h("button", { class: "main-btn big", onclick: () => job("phone_copy", { leave: [...leave], partly: !n.fits })() }, n.fits ? "Continue" : "Copy what fits") : h("button", { class: "btn", onclick: job("phone_look", { phone: d.phone }) }, "Look again")];
  else top = [h("h1", {}, d.model), h("p", { class: "dim" }, "Connected. New photos are copied, compared with the phone and only then counted as safe. Nothing on the phone changes."), h("button", { class: "main-btn big", onclick: job("phone_look", { phone: d.phone }) }, "Get new photos")];
  const clear = d.clear, best = clear && (clear.choices.find(c => c.two) || clear.choices[0]);
  const room = () => {
    const pick = h("select", { "aria-label": "Which ones" }, ...clear.choices.map((c, i) => h("option", { value: i }, `${c.days ? `Older than ${c.days === 30 ? "a month" : "six months"}` : "All"}, ${c.two ? "stored on two drives" : "stored on at least one drive"}: ${num(c.files)}, ${gb(c.bytes)}`)));
    pick.value = clear.choices.indexOf(best); const note = h("p", { class: "warn" }), show = () => note.textContent = clear.choices[pick.value].two ? "" : "Some of these are on one drive only. If that drive breaks, they are gone."; pick.onchange = show; show();
    dialog.replaceChildren(h("h1", {}, "Make room on the phone?"), pick, note, h("p", {}, "Each original on the drive is read again and compared with the phone right before. They go to the phone's trash. You can usually bring them back from there for 30 days. The space is free once you empty it."),
      h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "Keep them"), h("button", { class: "main-btn", onclick: act(async () => { const c = clear.choices[pick.value]; dialog.close(); await api("phone_clear", { list: clear.list, days: c.days, two: c.two, files: c.files }); poll(); }) }, "Move to trash")));
    dialog.showModal();
  };
  main.replaceChildren(h("div", { class: "page narrow phone" }, ...top, h("h2", {}, "Drives for the originals"), h("div", { class: "rows" }, ...d.targets.map(drive),
      h("div", {}, h("div", {}, h("b", {}, d.targets.length ? "Another drive" : "Choose a folder on an external drive"), h("p", {}, "Two drives are safer than one")), h("button", { class: "btn", onclick: act(async () => { const r = await api("add_drive", {}); if (!r.cancelled) route(); }) }, "Add drive")),
      d.waiting.files ? h("div", {}, h("div", {}, h("b", {}, "Waiting for a drive"), h("p", {}, `${count(d.waiting.files, "original is", "originals are")} missing on a drive, ${gb(d.waiting.bytes)}`)), h("button", { class: "btn", disabled: !ready.length, onclick: job("catch_up") }, "Copy now")) : null),
    ...(d.state === "ready" ? [h("h2", {}, "Make room on the phone"), h("p", { class: "dim" }, `Only these folders are searched: ${[...new Set(d.folders.map(f => f.includes("com.whatsapp") ? "WhatsApp photos, videos and GIFs (not documents)" : f))].join(", ")}. Photos anywhere else on the phone are not saved by this.`), clear && !clear.complete ? h("p", { class: "warn" }, "Some folders or files on the phone could not be read. They are not saved.") : "", h("div", { class: "rows" }, h("div", {}, h("div", {}, h("b", {}, clear ? clear.choices.length ? `${count(clear.files, "file is", "files are")} safely stored` : "Nothing can be cleared yet" : "See what is safely stored"),
      h("p", {}, clear ? Object.entries(clear.kept).map(([why, x]) => `${num(x)} stay: ${why}`).join(". ") || "Every photo and video found in the searched folders has its original on a drive" : "Only photos whose original is on a connected drive are offered")), clear?.choices.length ? h("button", { class: "btn", onclick: room }, "Choose") : h("button", { class: "btn", onclick: job("phone_clearable", { phone: d.phone }) }, clear ? "Look again" : "Look")))] : [])));
  if (d.state !== "ready") setTimeout(async () => { if (view !== here || dialog.open) return; const x = await api("phone").catch(() => null); if (x && view === here && !dialog.open) x.state === d.state ? draw.phone() : route(); }, 2500);
};

/* ---------- lighter copies on this PC ---------- */
const gb = n => n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.round(n / 1e6)} MB`;
draw.light = async () => {
  const here = view, d = await api("light"); if (view !== here) return; const p = d.plan;
  const go2 = (name, label, cls = "btn", body = {}) => h("button", { class: cls, onclick: act(async () => { const r = await api(name, body); if (!r.cancelled) poll(); }) }, label);
  const row = (title, text, btn) => h("div", {}, h("div", {}, h("b", {}, title), h("p", {}, text)), btn), files = g => `${count(g.files, "file", "files")}, ${gb(g.bytes)}`;
  const start = () => {
    dialog.replaceChildren(h("h1", {}, `Make ${count(p.ready.files, "lighter copy", "lighter copies")}?`), h("p", {}, "Keep the drive connected. This can take hours, and you can stop and go on any time. Undo is in Care."), h("p", { class: "warn" }, "Once you empty the quarantine, only the drive has the full versions. Two drives are safer than one. Photo Vault on another PC has to be updated first."),
      h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn", onclick: act(async () => { dialog.close(); await api("lighten", {}); poll(); }) }, "Start")));
    dialog.showModal();
  };
  main.replaceChildren(h("div", { class: "page narrow" }, h("h1", {}, "Lighter copies"), h("p", { class: "dim" }, "Smaller versions here, the originals on your drives. Each original is checked first."),
    h("div", { class: "rows" },
      p ? row("Can be lighter", files(p.ready) + (p.ready.away ? `. Connect the drive for ${num(p.ready.away)} of them.` : ""), h("button", { class: "main-btn", disabled: !p.ready.files, onclick: start }, "Make lighter copies"))
        : d.known ? row("How much can be lighter?", "Compares this PC with your drives", go2("find_originals", "Look", "main-btn", { again: true })) : row("Where are the originals?", "Choose their folder on a drive", go2("find_originals", "Choose folder", "main-btn")),
      d.files ? row("Lighter already", `${count(d.files, "file", "files")}, ${gb(d.saved)} saved`, null) : "",
      d.waiting_files ? row("Waiting in quarantine", `${count(d.waiting_files, "full version", "full versions")}, ${gb(d.waiting)}. The space is free once you empty it.`, h("button", { class: "btn", onclick: act(() => api("classic", {})) }, "Open classic window")) : ""),
    d.known ? h("details", {}, h("summary", {}, "More"), h("div", { class: "rows" }, row("Originals on your drives", `${count(d.known, "file", "files")}, ${gb(d.known_bytes)}`, go2("find_originals", "Add a folder")),
      p && p.without.files ? row("No original on a drive", `${files(p.without)}. These stay as they are.`, null) : "", p && p.keep.files ? row("Small enough already", files(p.keep), null) : "")) : ""));
};

/* ---------- a spoken caption, written down on this PC ---------- */
function speakInto(note) {
  let rec = null;
  const b = ico("mic", "Speak the caption", act(async () => {
    if (rec) return rec.stop();
    let stream; try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); } catch (e) { throw new Error(e.name === "NotFoundError" ? "No microphone found" : "The microphone is blocked. Allow it in the Windows privacy settings."); }
    const parts = []; rec = new MediaRecorder(stream, { mimeType: "audio/webm;codecs=opus", audioBitsPerSecond: 48000 });
    rec.ondataavailable = e => parts.push(e.data);
    rec.onstop = act(async () => {
      stream.getTracks().forEach(t => t.stop()); rec = null; b.classList.remove("rec"); if (!note.isConnected) return; const hint = note.placeholder;
      b.disabled = true; note.placeholder = "Writing it down. This can take half a minute.";
      try { const { text } = await api("say", { voice: await asBase64(new Blob(parts, { type: "audio/webm" })) }); if (!note.isConnected) return; if (!text) throw new Error("Nothing was understood"); note.value = `${note.value} ${text}`.trim(); note.dispatchEvent(new Event("change")); }
      finally { b.disabled = false; note.placeholder = hint; }
    });
    const mine = rec, gone = setInterval(() => { if (mine.state === "inactive") clearInterval(gone); else if (!note.isConnected) mine.stop(); }, 200);  // photo closed: microphone off
    rec.start(); b.classList.add("rec"); toast("Listening. Press again when you are done.");
  }));
  return b;
}

/* ---------- editing: a preview here, the full picture is made by core/edits.py with the same formulas ---------- */
const PLAIN = { rotate: 0, flip: false, straighten: 0, crop: [0, 0, 1, 1], light: 0, contrast: 0, warmth: 0, colour: 0 };
function innerSize(w, h, degrees) {  // the largest upright rectangle inside the turned picture
  const a = degrees * Math.PI / 180, s = Math.abs(Math.sin(a)), c = Math.abs(Math.cos(a));
  if (Math.min(w, h) <= 2 * s * c * Math.max(w, h) || Math.abs(s - c) < 1e-9) { const m = Math.min(w, h) / 2; return w >= h ? [m / s, m / c] : [m / c, m / s]; }
  const d = c * c - s * s; return [(w * c - h * s) / d, (h * c - w * s) / d];
}
function toneTables(e) {
  const lim = x => Math.min(1, Math.max(0, x)), t = e.warmth / 100, gain = [1 + .2 * t, 1 - .1 * Math.abs(t), 1 - .2 * t], power = 2 ** (-e.light / 100), k = 1 + e.contrast / 200;
  return gain.map(g => Array.from({ length: 256 }, (_, i) => Math.floor(lim((lim(lim(i / 255 * g) ** power) - .5) * k + .5) * 255 + .5) / 255).join(" "));
}
async function editPhoto(ix, sel) {
  if (!(await api("item?id=" + sel.ids[0])).editable) throw new Error("This kind of picture can't be edited here"); if (!shown) return;
  const edit = structuredClone(PLAIN), img = h("img", { src: thumb(lib.id[ix], lib.v[ix], "l"), alt: "", draggable: "false" });
  await img.decode().catch(() => { throw new Error("This photo can't be edited here"); }); if (!shown) return;
  const W = img.naturalWidth, H = img.naturalHeight, area = h("div", { class: "area" }, ...["nw", "ne", "sw", "se"].map(k => h("i", { "data-k": k }))), box = h("div", { class: "crop" }, img, area), stage = h("div", { class: "stage" }, box), panel = h("aside", { "aria-label": "Edit" });
  const t = document.createElement("template"); t.innerHTML = '<svg class="off" aria-hidden="true"><filter id="tone" color-interpolation-filters="sRGB" x="0" y="0" width="1" height="1"><feComponentTransfer><feFuncR type="table"/><feFuncG type="table"/><feFuncB type="table"/></feComponentTransfer><feColorMatrix type="saturate"/></filter></svg>';
  const filter = t.content.firstChild, funcs = filter.querySelectorAll("feFuncR, feFuncG, feFuncB"), colour = filter.querySelector("feColorMatrix");
  let lock = 0, size = [W, H];
  const changed = () => JSON.stringify(edit) !== JSON.stringify(PLAIN);
  const show = () => {
    const [w, hh] = edit.rotate % 180 ? [H, W] : [W, H]; size = innerSize(w, hh, edit.straighten); if (!edit.straighten) size = [w, hh];
    const s = Math.min(stage.clientWidth * .9 / size[0], (stage.clientHeight - 150) / size[1]);
    box.style.width = size[0] * s + "px"; box.style.height = size[1] * s + "px"; img.style.width = W * s + "px"; img.style.height = H * s + "px";
    img.style.transform = `translate(-50%,-50%) rotate(${edit.straighten}deg) ${edit.flip ? "scaleX(-1)" : ""} rotate(${edit.rotate}deg)`;
    const [x, y, cw, ch] = edit.crop; Object.assign(area.style, { left: x * 100 + "%", top: y * 100 + "%", width: cw * 100 + "%", height: ch * 100 + "%" });
    toneTables(edit).forEach((v, i) => funcs[i].setAttribute("tableValues", v)); colour.setAttribute("values", 1 + edit.colour / 100);
    img.style.filter = edit.light || edit.contrast || edit.warmth || edit.colour ? "url(#tone)" : ""; save.disabled = !changed();
  };
  const shape = r => { lock = r; const own = size[0] / size[1], k = r ? r / own : 1; edit.crop = !r ? [0, 0, 1, 1] : k > 1 ? [0, (1 - 1 / k) / 2, 1, 1 / k] : [(1 - k) / 2, 0, k, 1]; show(); };
  area.onpointerdown = e => {
    if (e.button) return; e.preventDefault(); area.setPointerCapture(e.pointerId); const k = e.target.dataset.k, b = box.getBoundingClientRect(), [x, y, w, hh] = edit.crop, r = x + w, d = y + hh, MIN = .08, lim = (v, a, z) => Math.max(a, Math.min(z, v));
    area.onpointermove = m => {
      const dx = (m.clientX - e.clientX) / b.width, dy = (m.clientY - e.clientY) / b.height;
      if (!k) edit.crop = [lim(x + dx, 0, 1 - w), lim(y + dy, 0, 1 - hh), w, hh];
      else {
        const west = k[1] === "w", north = k[0] === "n"; let nw = lim(west ? w - dx : w + dx, MIN, west ? r : 1 - x), nh = lim(north ? hh - dy : hh + dy, MIN, north ? d : 1 - y);
        if (lock) { const f = size[0] / size[1] / lock; nh = nw * f; const max = north ? d : 1 - y; if (nh > max) { nh = max; nw = nh / f; } }
        edit.crop = [west ? r - nw : x, north ? d - nh : y, nw, nh];
      }
      show();
    };
    area.onpointerup = area.onpointercancel = () => { area.onpointermove = null; };
  };
  const slider = (label, key, max, stepBy = 1) => {
    const out = h("output", {}, "0"), r = h("input", { type: "range", min: -max, max, step: stepBy, value: 0, "aria-label": label });
    r.oninput = () => { if (Math.abs(+r.value) < max * .03) r.value = 0; edit[key] = +r.value; out.textContent = r.value; show(); }; r.ondblclick = () => { r.value = 0; r.oninput(); };
    slider.all.push(() => { r.value = edit[key]; out.textContent = Math.round(edit[key] * 10) / 10; }); return h("label", { class: "slide" }, h("span", {}, label), out, r);
  }; slider.all = [];
  const sync = () => { slider.all.forEach(f => f()); show(); };
  const done = () => { viewer.classList.remove("editing"); removeEventListener("resize", show); showItem(); };
  const save = h("button", { class: "main-btn", onclick: act(async () => { save.disabled = true; try { await api("save_edit", { ...sel, edit }); } catch (e) { save.disabled = false; throw e; } done(); poll(); }) }, "Save as new photo");
  const btn = (label, fn, name) => h("button", { class: "btn", onclick: act(fn) }, name ? icon(name) : "", label);
  panel.append(h("h2", {}, "Edit"), h("p", { class: "dim" }, "You get a second photo next to the original. The original stays as it is."),
    h("div", { class: "chips" }, btn("Auto", async () => { const a = await api("auto_edit", sel); for (const k of ["light", "contrast", "warmth", "colour"]) edit[k] = a[k]; sync(); }), btn("Turn", () => { edit.rotate = (edit.rotate + 270) % 360; edit.crop = [0, 0, 1, 1]; show(); if (lock) shape(lock); }, "turn"), btn("Mirror", () => { edit.flip = !edit.flip; show(); }, "flip")),
    slider("Light", "light", 100), slider("Contrast", "contrast", 100), slider("Warmth", "warmth", 100), slider("Colour", "colour", 100), slider("Straighten", "straighten", 20, .1),
    h("h3", {}, "Crop"), h("div", { class: "chips" }, ...[["Free", 0], ["Square", 1], ["4:3", 4 / 3], ["3:4", 3 / 4], ["16:9", 16 / 9]].map(([l, r]) => btn(l, () => shape(r)))),
    h("div", { class: "end" }, btn("Reset", () => { Object.assign(edit, structuredClone(PLAIN)); lock = 0; sync(); }), btn("Cancel", done), save));
  shown.cancel = done; viewer.classList.add("editing", "open"); viewer.classList.remove("idle"); viewer.replaceChildren(stage, panel, filter);
  addEventListener("resize", show); show(); setTimeout(() => panel.isConnected && show(), 480);
}

route(); poll();
