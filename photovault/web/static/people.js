"use strict";
/* People: who is who, naming faces, and what can be said about a face that has no name. Loaded after app.js. */
const facePic = (f, cls = "round") => h("div", { class: cls }, f && h("img", { src: `/face/${f}`, alt: "", loading: "lazy", draggable: "false", onerror: e => e.target.remove() }));
/* ---------- the whole photo a face is from: a small face alone says little ---------- */
const whole = ({ id: p, v, at: [x1, y1, x2, y2] }) => {  // with a ring, as there can be several people in it
  const w = (x2 - x1) * .2, t = (y2 - y1) * .2, ring = h("span", { class: "ring" }); Object.assign(ring.style, { left: `${(x1 - w) * 100}%`, top: `${(y1 - t) * 100}%`, width: `${(x2 - x1 + 2 * w) * 100}%`, height: `${(y2 - y1 + 2 * t) * 100}%` });
  return h("div", { class: "where" }, h("img", { class: "whole", src: thumb(p, v, "l"), alt: "The whole photo", onerror: e => e.target.parentElement.remove() }), ring);
};
const facePhotos = new Map(), photoOf = f => { if (!facePhotos.has(f)) facePhotos.set(f, api(`face_photo?face=${f}`).then(r => r.photo).catch(() => { facePhotos.delete(f); return null; })); return facePhotos.get(f); };
function peek(el, f) {  // shown beside the face while the pointer rests on it, or while it has the keyboard focus
  let wait, box; const off = () => { clearTimeout(wait); box?.remove(); box = null; };
  const on = () => { off(); wait = setTimeout(async () => {
    const p = await photoOf(f); if (!p || box || !el.isConnected || !el.matches(":hover, :focus-visible")) return;
    box = h("div", { class: "peek", "aria-hidden": "true" }, whole(p), p.day && h("span", { class: "dim" }, dayName(p.day))); (dialog.open ? dialog : document.body).append(box);
    const put = () => { if (!box) return; const r = el.getBoundingClientRect(), b = box.getBoundingClientRect(), right = r.right + 14 + b.width < innerWidth;
      box.style.left = `${Math.max(8, right ? r.right + 14 : r.left - b.width - 14)}px`; box.style.top = `${Math.max(8, Math.min(r.top + r.height / 2 - b.height / 2, innerHeight - b.height - 8))}px`; };
    put(); box.querySelector("img").onload = put;
  }, 160); };
  el.addEventListener("pointerenter", on); el.addEventListener("pointerleave", off); el.addEventListener("focus", on); el.addEventListener("blur", off); el.addEventListener("click", off); return el;
}
function lookAt(g, at, done) {  // the faces of a group one after the other, each in its photo, and the name below
  let faces = g.faces, n = Math.max(0, faces.indexOf(at)); const pic = h("div", { class: "big" }), line = h("p", { class: "dim" }), name = h("input", { class: "field", placeholder: "Name", "aria-label": "Name", list: "everyone", autocomplete: "off", required: true });
  const show = async () => { const f = faces[n], p = await photoOf(f); if (faces[n] !== f) return; pic.replaceChildren(p ? whole(p) : facePic(f)); line.textContent = [faces.length > 1 && `${num(n + 1)} of ${num(faces.length)}`, p ? p.day && dayName(p.day) : "The photo is not in the library any more"].filter(Boolean).join(", "); prev.hidden = next.hidden = faces.length < 2; };
  const step = by => { n = (n + by + faces.length) % faces.length; return show(); }, prev = ico("prev", "Previous photo", () => step(-1)), next = ico("next", "Next photo", () => step(1));
  const form = h("form", { class: "wide lookat" }, h("h1", {}, "Who is this?"), h("div", { class: "stage" }, prev, pic, next), line, name, everyone(),
    h("div", { class: "end" }, h("button", { type: "button", class: "btn left", onclick: act(() => showFaces(g, done)) }, "All faces"), h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"),
      h("button", { type: "button", class: "btn", "aria-haspopup": "menu", onclick: e => menu(e.currentTarget, groupChoices(g, (text, r) => { dialog.close(); done(text, r); })) }, "Other"), h("button", { class: "main-btn" }, "Save")));
  form.onkeydown = e => { if (!name.value && (e.key === "ArrowLeft" || e.key === "ArrowRight") && !e.altKey) { e.preventDefault(); step(e.key === "ArrowLeft" ? -1 : 1); } };
  form.onsubmit = act(async e => { e.preventDefault(); const r = await api("name_group", { cluster: g.cluster, name: name.value.trim() }); dialog.close(); done(`${r.name}: ${count(r.faces, "face", "faces")} saved`, r); });
  dialog.replaceChildren(form); dialog.showModal(); name.focus(); show();
  api(`group?cluster=${g.cluster}`).then(r => { if (r.faces.length && form.isConnected) { const f = faces[n]; faces = r.faces; n = Math.max(0, faces.indexOf(f)); show(); } }).catch(() => {});
}
const lostName = p => /^Forgot \d+$/.test(p.name || "");
async function again() {  // the same page with what is true now, at the same spot
  const y = main.scrollTop; if (view.page === "people" && !view.person) await draw.people(); else await route(); main.scrollTop = y;
}
function saved(text, r, then = again) {  // r: the answer of the server, with the number to take it back
  toast(text, r.undo ? "Undo" : null, act(async () => { await api("people_undo", { n: r.undo }); await then(); }));
}
const atPointer = e => ({ getBoundingClientRect: () => new DOMRect(e.clientX, e.clientY, 0, 0), closest: s => e.target.closest(s) });
const fold = (key, title, ...inside) => h("details", { open: view.open.has(key), ontoggle: e => e.target.open ? view.open.add(key) : view.open.delete(key) }, h("summary", {}, title), ...inside);  // stays open when the page is drawn again
function redrawn(page) {  // faces that are on the screen already are taken along, so nothing flickers
  const old = new Map([...main.querySelectorAll("img")].filter(i => i.complete && i.naturalWidth).map(i => [i.getAttribute("src"), i]));
  for (const i of page.querySelectorAll("img")) { const o = old.get(i.getAttribute("src")); if (o) { old.delete(i.getAttribute("src")); i.replaceWith(o); } }
  main.replaceChildren(page);
}
const rightClick = open => e => { e.preventDefault(); open(atPointer(e)); };

/* ---------- a face without a name: the same choices everywhere ---------- */
const CANT = [["I forgot the name", "forgot"], ["I don't know this person", "stranger"], ["Not a real person", "nobody"], ["I can't tell from the picture", "unclear"]];
const nameless = ({ say, not, whole, split, later, hide }) => [...CANT.filter(c => c[1] !== not).map(([text, kind]) => [text, () => say(kind)]),
  whole && ["See the whole group", whole], split && ["These are different people", split], later && ["Ask me later", later], hide && ["Hide, not in memories", hide]];
const asBody = kind => kind === "forgot" ? { name: kind } : { label: kind };
const groupChoices = (g, done) => nameless({
  say: async kind => { const r = await api(kind === "forgot" ? "name_group" : "label_group", { cluster: g.cluster, ...asBody(kind) }); done(r.name ? `Saved as ${r.name}. Rename it when it comes back to you.` : "Saved. You won't be asked again.", r); },
  split: () => showFaces(g, done, true), later: g.later ? null : async () => { const r = await api("ask_later", { cluster: g.cluster }), text = "I'll ask again in a month. Until then it waits at the end of People."; if (dialog.open || view.page !== "people") done(text, r); else { await again(); saved(text, r); } },
  hide: async () => done("Hidden. You can bring them back below.", await api("hide_group", { cluster: g.cluster })) });

function whoIs(f, done, quiet) {  // one face: name them, hide them, or say that it is somebody else. quiet: the page has its own way back
  const lost = !!f.kind || lostName(f), name = h("input", { class: "field", placeholder: "Name", "aria-label": "Name", list: "everyone", autocomplete: "off", value: lost || !f.name ? "" : f.name });
  const run = fn => act(async () => { const [text, r] = await fn(); dialog.close(); if (quiet) toast(text); else saved(text, r, done); done(r); });
  const others = r => r.more ? `, and ${count(r.more, "more face that looks", "more faces that look")} the same` : "";
  const save = async () => { const n = name.value.trim(); if (lost && !f.kind) return [`${n} saved`, await api("rename_person", { id: f.person, name: n })]; const r = await api("this_is", { face: f.id, name: n }); return [`${r.name} saved${others(r)}`, r]; };
  const say = kind => run(async () => { const r = await api("this_is", { face: f.id, ...asBody(kind) }); return [kind === "forgot" ? `Saved as ${r.name}` : `Saved${others(r)}`, r]; })();
  const hide = async () => { const r = lost ? await api("hide_person", { id: f.person, hidden: true }) : await api("this_is", { face: f.id, hide: true }); return [`Hidden${others(r)}. The photos stay.`, r]; };
  const inGroup = f.group != null, later = inGroup ? { cluster: f.group } : { face: f.id };
  const choices = () => nameless({ say, not: f.kind || (lost ? "forgot" : ""), whole: inGroup ? () => { dialog.close(); return showFaces({ cluster: f.group }, (text, r) => { saved(text, r, done); done(r); }); } : f.person && !quiet && !f.hidden ? () => { dialog.close(); return showFaces({ id: f.person, name: f.name }, null, false, done); } : null,
    later: f.new || f.person && !quiet ? null : run(async () => ["I'll ask again in a month", await api("ask_later", later)]), hide: run(hide) }).concat(f.marked && !f.new ? [["Remove this mark", run(async () => ["Mark removed", await api("unmark_face", { face: f.id })])]] : []);  // new: drawn just now, Cancel is enough
  const form = h("form", {}, h("h1", {}, f.hidden ? "This person is hidden" : f.name && !lost ? `This is ${f.name}` : "Who is this?"), facePic(f.id, "round big"),
    f.name && !lost ? h("p", { class: "dim" }, "If it is somebody else, type the right name or press Other. Only this face and ones like it change.") : null, everyone(), name,
    h("div", { class: "end" }, f.person && h("button", { type: "button", class: "btn left", onclick: () => { dialog.close(); go("people", f.person); } }, "All photos"),
      h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"),
      f.hidden ? h("button", { type: "button", class: "btn", onclick: run(async () => ["Shown again", await api("hide_person", { id: f.person, hidden: false })]) }, "Show again")
        : h("button", { type: "button", class: "btn", "aria-haspopup": "menu", onclick: e => menu(e.currentTarget, choices()) }, "Other"), h("button", { class: "main-btn" }, "Save")));
  form.onsubmit = e => { e.preventDefault(); run(save)(); };
  dialog.replaceChildren(form); dialog.showModal(); name.focus(); name.select();
}
const moved = r => r.name ? `${count(r.faces, "face", "faces")} moved to ${r.name}` : `${count(r.faces, "face", "faces")} taken out. They are under Who is this?`;
function everyone() {  // names to choose from
  const list = h("datalist", { id: "everyone" });
  api("people?show=1").then(d => list.replaceChildren(...d.people.map(p => h("option", { value: p.name })))).catch(() => {}); return list;
}
function somebodyElse(p, sel) {  // the selected photos show somebody else than this person
  const name = h("input", { class: "field", placeholder: "Name", "aria-label": "Name", list: "everyone", autocomplete: "off" }), n = sel.ids.length;
  const send = act(async more => { const r = await api("move_faces", { ...sel, id: p.id, ...more }); dialog.close(); unpick(sel.ids); saved(moved(r), r, () => go("people", p.id)); if (view.person?.id === p.id) await route(); });
  const form = h("form", {}, h("h1", {}, n > 1 ? "Who is this instead?" : "Who is it instead?"), h("p", { class: "dim" }, `${count(n, "photo is", "photos are")} taken from ${p.name}. Leave the name empty to be asked later.`), everyone(), name,
    h("div", { class: "end" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"),
      h("button", { type: "button", class: "btn", "aria-haspopup": "menu", onclick: e => menu(e.currentTarget, nameless({ say: kind => send(asBody(kind)) })) }, "Other"), h("button", { class: "main-btn" }, "Save")));
  form.onsubmit = e => { e.preventDefault(); send({ name: name.value.trim() }); };
  dialog.replaceChildren(form); dialog.showModal(); name.focus();
}
/* All faces of a group (named: what to do afterwards) or of a person, to take wrong ones out. split: only to make two groups of one */
async function showFaces(x, named, split, done = route) {
  const { faces, size } = await api(named ? `group?cluster=${x.cluster}` : `group?person=${x.id}`), wrong = new Set(); if (!faces.length) throw new Error("The groups have changed. Open People again");
  const say = h("p", { class: "dim" }), name = named && !split && h("input", { class: "field", placeholder: "Name", "aria-label": "Name", list: "everyone", autocomplete: "off", required: true });
  const instead = named ? null : h("input", { class: "field", placeholder: "Who is it instead? Leave empty to be asked later", "aria-label": "Who is it instead?", list: "everyone", autocomplete: "off", hidden: true });
  const send = async more => { const r = await api("move_faces", { id: x.id, faces: [...wrong], ...more }); dialog.close(); saved(moved(r), r, done); await done(); };
  const other = split ? null : h("button", { type: "button", class: "btn", "aria-haspopup": "menu", onclick: e => menu(e.currentTarget, named ? groupChoices(x, (text, r) => { dialog.close(); named(text, r); }) : nameless({ say: kind => send(asBody(kind)) })) }, "Other");
  const apart = named && h("button", { type: "button", class: split ? "main-btn" : "btn", onclick: act(async () => { const r = await api("split_group", { cluster: x.cluster, faces: [...wrong] }); dialog.close(); if (view.page === "people" && !view.person) await again(); saved("These are two groups now", r); }) }, split ? "Split" : "Make them their own group");
  const save = split ? null : h("button", { class: "main-btn" }, "Save");
  const tell = () => {
    const n = wrong.size; if (instead) instead.hidden = !n; if (other) other.hidden = named ? !!n : !n; if (apart) { apart.hidden = !split && !n; apart.disabled = !n; } if (!named) save.disabled = !n;
    say.textContent = split ? (n ? `${count(n, "face goes", "faces go")} into a group of their own.` : "Click every face of one person. They become a group of their own.") : n ? `${count(n, "face", "faces")} taken out.${named ? " You can name them afterwards." : ""}` : "Click the faces that are somebody else.";
  };
  const one = f => { const b = h("button", { type: "button", class: "round", "aria-pressed": "false", "aria-label": split ? "This person" : "Somebody else", onclick: () => { wrong.has(f) ? wrong.delete(f) : wrong.add(f); b.setAttribute("aria-pressed", wrong.has(f)); tell(); } }, h("img", { src: `/face/${f}`, alt: "", loading: "lazy", onerror: e => e.target.remove() })); return peek(b, f); };
  const form = h("form", { class: split ? "wide split" : "wide" }, h("h1", {}, split ? "These are different people" : named ? "Who is this?" : `Faces of ${x.name}`), say, h("div", { class: "faces" }, ...faces.map(one)),
    size > faces.length && h("p", { class: "dim" }, `The clearest ${num(faces.length)} of ${num(size)}.`), name, instead, everyone(),
    h("div", { class: "end" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), other, apart, save));
  form.onsubmit = act(async e => {
    e.preventDefault(); if (split) return; if (!named) return send({ name: instead.value.trim() });
    const r = await api("name_group", { cluster: x.cluster, name: name.value.trim(), without: [...wrong] }), text = `${r.name}: ${count(r.faces, "face", "faces")} saved`; dialog.close();
    if (wrong.size && view.page === "people" && !view.person) { await again(); saved(text, r); } else named(text, r);
  });
  tell(); dialog.replaceChildren(form); dialog.showModal();
}

/* ---------- one person: a menu with everything ---------- */
async function renamePerson(p, also_) {  // also_: start with the other names
  if (!p.also) p = { ...await api(`person?id=${p.id}`), files: null };  // never save an empty list only because the page didn't know them
  const input = h("input", { class: "field", value: p.kind ? "" : p.name, placeholder: "Name", required: true }), also = h("input", { class: "field", value: p.also.join(", "), placeholder: "Nickname, last name", autocomplete: "off" });
  const form = h("form", {}, h("h1", {}, p.kind || lostName(p) ? "Who is this?" : "Names"), h("label", {}, h("span", {}, "Name"), input), h("label", {}, h("span", {}, "Also called, with commas in between"), also),
    h("p", { class: "dim" }, "Search understands all of them. To join two people into one, type the name of the other one above."),
    h("div", { class: "end" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn" }, "Save")));
  form.onsubmit = act(async e => {
    e.preventDefault(); const here = !!view.person, r = await api("rename_person", { id: p.id, name: input.value, also: also.value.split(/[,;]/) }); dialog.close();
    saved(r.id === p.id ? "Names saved" : `${p.name} and ${input.value.trim()} are one person now`, r, here ? () => go("people", p.id) : again); if (here) go("people", r.id); else await again();
  });
  dialog.replaceChildren(form); dialog.showModal(); const first = also_ ? also : input; first.focus(); first.select();
}
function choosePeople({ title, text, many, name, skip = [], button = "Save", done }) {  // faces to click, with a search field. many: several. name: also asks for a name
  const find = h("input", { class: "field", type: "search", placeholder: "Find somebody", "aria-label": "Find somebody", autocomplete: "off", spellcheck: "false" }), grid = h("div", { class: "faces choose" }, h("p", { class: "dim" }, "One moment")), chosen = new Map();
  const called = name && h("input", { class: "field", placeholder: name, "aria-label": "Name", autocomplete: "off", required: true }), save = many && h("button", { type: name ? "submit" : "button", class: "main-btn" }, button);
  const tell = () => { if (many) { save.textContent = chosen.size ? `${button} (${num(chosen.size)})` : button; save.disabled = !name && !chosen.size; } };
  const finish = act(async p => { await done(many ? [...chosen.values()] : p, called?.value.trim()); });
  const one = p => { const b = h("button", { type: "button", "aria-pressed": many ? "false" : null, onclick: () => { if (!many) return finish(p); chosen.has(p.id) ? chosen.delete(p.id) : chosen.set(p.id, p); b.setAttribute("aria-pressed", chosen.has(p.id)); tell(); } }, facePic(p.face), h("span", {}, p.name)); b.words = [p.name, ...p.also].join("\n").toLowerCase(); return b; };
  const form = h("form", { class: "wide" }, h("h1", {}, title), text && h("p", { class: "dim" }, text), called, find, grid, h("div", { class: "end" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), save));
  find.oninput = () => { const w = find.value.trim().toLowerCase(); for (const b of grid.querySelectorAll("button")) b.hidden = !b.words.includes(w); };
  find.onkeydown = e => { if (e.key !== "Enter") return; e.preventDefault(); if (find.value.trim()) { grid.querySelector("button:not([hidden])")?.click(); if (many) { find.value = ""; find.oninput(); } } };
  form.onsubmit = e => { e.preventDefault(); if (many) finish(); }; if (many && !name) save.onclick = () => finish();
  dialog.replaceChildren(form); tell(); dialog.showModal(); (called || find).focus();
  api("people?show=1").then(d => grid.replaceChildren(...d.people.filter(p => !skip.includes(p.id) && (p.photos || !many)).map(one))).catch(e => toast(e.message));
}
function samePerson(p) {
  choosePeople({ title: `Who is the same person as ${p.name}?`, text: "Their photos come together. The name that goes becomes another name.", skip: [p.id], done: async q => {
    const here = !!view.person, join = async sure => {
      const r = await api("person_join", { id: p.id, into: q.id, sure });
      if (r.together) {
        return dialog.replaceChildren(h("h1", {}, "Really the same person?"), h("p", {}, `${p.name} and ${q.name} are in ${count(r.together, "photo", "photos")} together.`),
          h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "No, two people"), h("button", { class: "main-btn", onclick: act(() => join(true)) }, "Yes, one person")));
      }
      dialog.close(); saved(`${p.name} and ${q.name} are one person now`, r, here ? () => go("people", p.id) : again); if (here) go("people", r.id); else await again();
    };
    await join(false);
  } });
}
function personMenu(p, from, more = []) {  // p.kind and p.hidden as far as the page knows them
  const here = view.person?.id === p.id, real = !p.kind && !p.hidden, who = [{ id: p.id, name: p.name }];
  menu(from, [[p.kind || lostName(p) ? "I know the name" : "Rename", () => renamePerson(p)], real && ["Other names", () => renamePerson(p, true)], !here && ["Photos", () => go("people", p.id)], ["See all faces", () => showFaces(p, null, false, again)],
    real && ["Add to a circle", () => addToCircle(p)], real && ["Same person as", () => samePerson(p)], ...more,
    (p.kind || p.hidden || lostName(p)) && ["Ask me again", async () => { const r = await api("ask_again", { people: who }); if (here) go("people"); else await again(); saved("Back under Who is this?", r); }],
    p.hidden ? ["Show again", async () => { const r = await api("hide_person", { id: p.id, hidden: false }); if (here) go("people"); else await again(); saved(`${p.name} is back`, r); }]
      : ["Hide", async () => { const r = await api("hide_person", { id: p.id, hidden: true }); if (here) go("people"); else await again(); saved(`${p.name} is hidden. The photos stay.`, r); }]]);
}
const personCard = (p, more) => h("div", { class: "person", oncontextmenu: rightClick(from => personMenu(p, from, more)) },
  h("button", { class: "open", onclick: () => go("people", p.id) }, facePic(p.face), h("b", {}, p.name), p.photos != null && h("span", { class: "dim" }, count(p.photos, "photo", "photos"))),
  ico("more", `More for ${p.name}`, e => personMenu(p, e.currentTarget, more), { class: "ico dots", "aria-haspopup": "menu" }));

/* ---------- the page ---------- */
function door(page, title, line, faces) {  // a large card that opens a page, with some of its people
  return h("button", { class: `door ${page}`, onclick: () => go(page) }, h("div", {}, h("b", {}, title), h("span", {}, line)),
    h("div", { class: "crowd", "aria-hidden": "true" }, ...(faces.length ? faces.slice(0, 6) : [0, 0, 0, 0]).map((f, i) => { const r = facePic(f); r.style.setProperty("--i", i); if (!f) r.append(icon("people")); return r; })));
}
function doors({ family: a, friends: b }) {
  const names = b.circles.slice(0, 3).join(", ") + (b.circles.length > 3 ? ` and ${num(b.circles.length - 3)} more` : "");
  return h("div", { class: "doors" }, door("family", "Family", a.people ? count(a.people, "person", "people") + (a.waiting ? `, ${num(a.waiting)} waiting for a place` : "") : a.waiting ? `${count(a.waiting, "person is", "people are")} waiting for a place` : "Your family as a tree", a.faces),
    door("friends", "Friends", b.circles.length ? `${names}: ${count(b.people, "person", "people")}` : b.ideas ? `${count(b.ideas, "group", "groups")} found that may belong together` : "Circles such as school or university", b.faces));
}
draw.people = async id => {
  const home = view;
  if (id) {
    const p = await api(`person?id=${id}`); await load(); if (view !== home) return;
    let want = new Set(p.files); const own = () => all().filter(i => want.has(lib.id[i]));
    const mine = own(), days = mine.map(i => lib.day[i]).filter(Boolean), c = mine.find(i => !lib.hidden[i] && lib.day[i]) ?? mine[0];
    view.person = p;
    showTimeline(own, p.name, days.length ? `${monthName(days.at(-1))} – ${monthName(days[0])}` : "In these photos", c !== undefined && { id: lib.id[c], v: lib.v[c] }, { fresh: async () => { const r = await api(`person?id=${id}`); return () => { want = new Set(r.files); }; } });
    tools.prepend(p.questions ? h("button", { class: "btn", onclick: () => go("ask", p.id) }, `Is this ${p.name}? (${num(p.questions)})`) : "", h("button", { class: "btn", onclick: act(() => renamePerson(p)) }, "Names"), h("button", { class: "btn", onclick: act(() => showFaces(p)) }, "Faces"),
      ico("more", `More for ${p.name}`, e => personMenu(p, e.currentTarget), { "aria-haspopup": "menu" }));
    return;
  }
  const d = await api(`people?show=${view.groups || 24}`); if (view !== home) return;
  const names = h("datalist", { id: "names" }, ...d.people.flatMap(p => [h("option", { value: p.name }), ...p.also.map(n => h("option", { value: n, label: `${n} (${p.name})` }))]));
  const group = g => {
    const box = h("form", { class: "group" }), input = h("input", { class: "field", placeholder: "Name", title: "Nicknames after a comma: Samuel, Sam", "aria-label": `Name for this group of ${g.size} faces`, list: "names", autocomplete: "off" });
    const done = (text, r) => { const next = box.nextElementSibling?.querySelector("input"); box.remove(); next?.focus({ preventScroll: true }); saved(text, r); if (!main.querySelector(".group")) again(); }, open = from => menu(from, groupChoices(g, done));
    const all = h("div", { class: "strip" }, ...g.faces.slice(0, 4).map((f, i) => peek(h("button", { type: "button", class: "one", "aria-label": `See the whole photo, face ${i + 1} of ${g.size}`, onclick: () => lookAt(g, f, done) }, facePic(f)), f)));
    box.append(all, h("div", { class: "line" }, input, h("button", { class: "btn" }, "Save"), h("button", { type: "button", class: "btn", "aria-haspopup": "menu", onclick: e => open(e.currentTarget) }, "Other"),
      g.guess && h("button", { type: "button", class: "main-btn guess", onclick: () => { input.value = g.guess.name; box.requestSubmit(); } }, `This is ${g.guess.name}`)));
    all.oncontextmenu = rightClick(open);
    box.onsubmit = act(async e => { e.preventDefault(); const r = await api("name_group", { cluster: g.cluster, name: input.value.trim() }); done(`${r.name}: ${count(r.faces, "face", "faces")} saved`, r); });
    return box;
  };
  d.people = d.people.filter(p => p.photos);  // without photos: only in the tree
  const missing = d.photos - d.scanned, lost = d.people.filter(lostName), known = d.people.filter(p => !lostName(p)), cards = (list, more) => h("div", { class: "people" }, ...list.map(p => personCard({ ...p, ...more })));
  if (d.behind >= 20) api("learn", {}).then(r => { if (r.busy || r.little || view !== home) return; saved(learned(r), r); if (!/INPUT/.test(document.activeElement?.tagName) && !dialog.open && !$(".menu")) again(); }).catch(() => {});
  redrawn(h("div", { class: "page" }, names, doors(d.top),
    d.questions || d.same ? h("div", { class: "teach" }, h("div", {}, h("b", {}, "Help me recognise people"), h("p", {}, [d.questions && `${count(d.questions, "face looks", "faces look")} like somebody you know`, d.same && `${count(d.same, "pair", "pairs")} may be the same person`].filter(Boolean).join(", ") + ". Yes or no is enough, and I learn from every answer.")), h("button", { class: "main-btn", onclick: () => go("ask") }, "Answer")) : null,
    known.length ? cards(known) : null, petsRow(),
    d.groups.length ? h("h2", {}, "Who is this?") : null, d.groups.length ? h("div", { class: "groups" }, ...d.groups.map(group)) : null,
    d.all_groups > d.groups.length ? h("p", {}, h("button", { class: "btn", onclick: act(async () => { view.groups = (view.groups || 24) + 48; await again(); }) }, `Show more (${num(d.all_groups - d.groups.length)} left)`)) : null,
    !d.groups.length && !d.rest.length && h("p", { class: "dim" }, !d.faces ? "No faces found yet. The face scan has to run first." : d.people.length ? "Every larger group has a name." : `${count(d.faces, "face", "faces")} found. They still have to be sorted into groups.`),
    d.sides && !d.learned ? h("div", { class: "teach sides" }, h("div", {}, h("b", {}, "Faces from the side"), h("p", {}, `${count(d.sides, "face", "faces")} I can't recognise by the face alone. You see each one in its whole photo${d.sides > 40 ? ", 40 at a time, the clearest first" : ""}.`)), h("button", { class: "main-btn", onclick: () => go("ask", "side") }, "Who is this?")) : null,
    missing > 50 && d.faces ? h("p", { class: "dim" }, `${count(missing, "photo is", "photos are")} not scanned for faces yet.`) : null,
    d.rest.length || d.learned && d.sides ? fold("rest", `${count(d.rest.reduce((n, g) => n + g.size, 0) + (d.learned ? d.sides : 0), "face looks", "faces look")} like nobody you named`, h("p", { class: "dim" }, "You don't have to do anything here."),
      h("div", { class: "groups" }, ...d.rest.map(group)), d.learned && d.sides ? h("p", {}, h("button", { class: "btn", onclick: () => go("ask", "side") }, `See the ${count(d.sides, "face", "faces")} from the side`)) : null) : null,
    d.later.length ? fold("later", `${count(d.later.length, "group", "groups")} for later`, h("div", { class: "groups" }, ...d.later.map(g => group({ ...g, later: true })))) : null,
    lost.length ? fold("lost", `${count(lost.length, "person", "people")} whose name you forgot`, cards(lost)) : null,
    ...[["stranger", n => `${count(n, "person", "people")} you don't know`], ["nobody", n => `${count(n, "group", "groups")} without a real person`], ["unclear", n => `${count(n, "group", "groups")} where you can't tell`]].map(([kind, text]) => d[kind].length ? fold(kind, text(d[kind].length), cards(d[kind], { kind })) : null),
    d.hidden.length ? fold("hidden", count(d.hidden.length, "hidden person", "hidden people"), h("p", {}, h("button", { class: "btn", onclick: act(async () => { const r = await api("ask_again", { people: d.hidden.map(({ id, name }) => ({ id, name })) }); await again(); saved([r.asked && `${count(r.asked, "group is", "groups are")} back under Who is this?`, r.shown && `${count(r.shown, "person", "people")} with a name shown again`].filter(Boolean).join(". "), r); }) }, "Ask me again about all of them")), cards(d.hidden, { hidden: true })) : null));
};
