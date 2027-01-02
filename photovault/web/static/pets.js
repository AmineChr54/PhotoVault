"use strict";
/* Pets: a row below the people, the photos of a pet, and the page on which the user says which pictures are theirs. Loaded after app.js.
   Every answer is saved the moment it is given, so there is no selection that could get lost. */
const PET = { cat: "cat", dog: "dog", other: "pet" };
ICONS.paw = "M12 12.500c-2.600 0-5 2.600-5 4.800 0 1.500 1.100 2.200 2.400 2.200 1 0 1.700-.500 2.600-.500s1.600.500 2.600.500c1.300 0 2.400-.700 2.400-2.200 0-2.200-2.400-4.800-5-4.800zM5.300 11.200v.100M9.300 6.800v.100M14.700 6.800v.100M18.700 11.200v.100";
let petList = null; const petNews = new Map();  // as last seen, so the row is there at once; and {pet: [when, how many may be new]}
const petPic = p => h("div", { class: "round" }, p.cover ? h("img", { src: thumb(p.cover.id, p.cover.v, "m"), alt: "", onerror: e => e.target.replaceWith(icon("paw")) }) : icon("paw"));

/* ---------- on the People page ---------- */
function petsRow() {
  const box = h("section", { class: "pets" }), home = view;
  const card = p => { const more = from => petMenu(p, from), news = h("span", { class: "dim" }, count(p.photos, "photo", "photos"));
    petHints(p).then(n => { if (n) news.replaceChildren(`${count(p.photos, "photo", "photos")}, `, h("em", {}, `${num(n)} to check`)); });
    return h("div", { class: "person", oncontextmenu: rightClick(more) }, h("button", { class: "open", onclick: () => go("pets", p.id) }, petPic(p), h("b", {}, p.name), news),
      ico("more", `More for ${p.name}`, e => more(e.currentTarget), { class: "ico dots", "aria-haspopup": "menu" })); };
  const draw = () => box.replaceChildren(h("h2", {}, "Pets"), h("div", { class: "people" }, ...(petList || []).map(card),
    h("div", { class: "person" }, h("button", { class: "open add", onclick: () => editPet() }, h("div", { class: "round" }, icon("plus")), h("b", {}, "Add a pet")))));
  const before = JSON.stringify(petList); if (petList) draw();
  api("pets").then(d => { petList = d.pets; if (view === home && (!box.firstChild || JSON.stringify(petList) !== before)) draw(); }).catch(() => {});
  return box;
}
async function petHints(p) {  // how many pictures look like one of theirs and have no answer; not asked for again and again
  if (!p.photos) return 0; const was = petNews.get(p.id); if (was && Date.now() - was[0] < 300000) return was[1];
  const r = await api("pet_more", { id: p.id, limit: 1 }).catch(() => null); if (r?.state !== "ready") return 0;
  petNews.set(p.id, [Date.now(), r.likely || 0]); return r.likely || 0;
}
function petMenu(p, from) {
  menu(from, [view.pet ? null : ["Photos", () => go("pets", p.id)], ["Find more", () => go("pets", `${p.id}/find`)], ["Name and kind", () => editPet(p)], ["Pictures you said no to", () => go("pets", `${p.id}/no`)],
    ["Remove pet", async () => { await api("pet_remove", { id: p.id }); go("people"); toast(`${p.name} is removed. The photos stay.`, "Undo", act(async () => { await api("pet_restore", { id: p.id }); go("pets", p.id); })); }]]);
}
function editPet(p, done) {  // done: what to do with a new one, otherwise its pictures are looked for
  const name = h("input", { class: "field", required: true, maxlength: 80, value: p?.name, placeholder: "Name", autocomplete: "off" });
  const kinds = [["cat", "Cat"], ["dog", "Dog"], ["other", "Other"]].map(([k, t]) => h("label", {}, h("input", { type: "radio", name: "kind", value: k, checked: (p?.kind || "cat") === k }), ` ${t}`));
  const form = h("form", {}, h("h1", {}, p ? "Name and kind" : "Add a pet"), h("label", {}, h("span", {}, "Name"), name), h("div", { class: "choice kinds", role: "radiogroup", "aria-label": "Kind" }, ...kinds),
    h("div", { class: "end" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn" }, "Save")));
  form.onsubmit = act(async e => {
    e.preventDefault(); const body = { id: p?.id, name: name.value, kind: form.elements.kind.value };
    if (p) { await api("pet_edit", body); dialog.close(); return route(); }
    const { id } = await api("pet_add", body); dialog.close(); if (done) await done({ id, name: name.value.trim() }); else go("pets", `${id}/find`);
  });
  dialog.replaceChildren(form); dialog.showModal(); name.focus();
}

/* ---------- from a photo, and from selected photos ---------- */
async function tellPet(p, sel, yes, text) {  // yes: true, false, or null for no answer
  const r = await api("pet_say", { id: p.id, ids: sel.ids, lib: sel.lib, yes }); petNews.delete(p.id);
  const again = async () => { if (view.pet?.id === p.id) { changes++; await sync(); } };
  if (!Object.keys(r.undo.was).length) return toast(yes ? `Already with ${p.name}` : "Nothing to change");
  await again(); toast(text, "Undo", act(async () => { await api("pet_undo", { undo: r.undo }); petNews.delete(p.id); await again(); }));
}
const addToPet = act(async sel => {
  const { pets } = await api("pets"); petList = pets; const put = async p => { dialog.close(); await tellPet(p, sel, true, `Added to ${p.name}`); };
  if (!pets.length) return editPet(null, put);
  dialog.replaceChildren(h("h1", {}, "Who is this?"), h("div", { class: "faces choose" }, ...pets.map(p => h("button", { type: "button", onclick: act(() => put(p)) }, petPic(p), h("span", {}, p.name))),
    h("button", { type: "button", onclick: () => editPet(null, put) }, h("div", { class: "round" }, icon("plus")), h("span", {}, "New pet"))), h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "Cancel")));
  dialog.showModal();
});
function petItems(item, sel) {  // in the More menu of a photo
  const p = view?.pet, photo = { ids: [...sel.ids], lib: sel.lib };
  if (!p) return [item("Add to a pet", () => addToPet(photo))];
  return [item(p.no ? `This is ${p.name}` : `Not ${p.name}`, () => petPicks(p, photo)), ...(p.no ? [] : [item(`Use as picture of ${p.name}`, async () => {
    const { was } = await api("pet_cover", { id: p.id, ...photo }); toast(`This is the picture of ${p.name} now`, "Undo", act(() => api("pet_cover", { id: p.id, hash: was }))); })])];
}
async function petPicks(p, sel) {  // selected photos of a pet are somebody else, or the other way round
  const s = { ids: [...sel.ids], lib: sel.lib }; unpick(s.ids); const n = count(s.ids.length, "photo", "photos");
  try { await tellPet(p, s, !!p.no, p.no ? `${n} added to ${p.name}` : `${n} taken from ${p.name}`); } catch (e) { await pickAgain(s.ids, s.lib); throw e; }
}

/* ---------- a pet ---------- */
draw.pets = async path => {
  const here = view, [id, what] = (path || "").split("/"); if (!id) return go("people");
  const p = await api(`pet?id=${id}`); await load(); if (view !== here) return;
  NAMES.pets = p.name; where("Photo Vault");
  if (what === "find") return findPet(p);
  const no = what === "no", auto = what === "auto", ids = r => new Set(no ? r.no : auto ? r.auto : r.files), find = h("button", { class: "main-btn", onclick: () => go("pets", `${p.id}/find`) }, "Find more");
  let want = ids(p); const own = () => all().filter(i => want.has(lib.id[i])), mine = own(), days = mine.map(i => lib.day[i]).filter(Boolean);
  const buttons = () => tools.prepend(find, !no && !auto && p.auto.length ? h("button", { class: "btn", title: `Photo Vault added these by itself. Select wrong ones and choose Not ${p.name}`, onclick: () => go("pets", `${p.id}/auto`) }, `Added by itself (${num(p.auto.length)})`) : "", no || auto ? h("button", { class: "btn", onclick: () => go("pets", p.id) }, `Photos of ${p.name}`) : h("button", { class: "btn", onclick: () => go("people") }, "All people"), ico("more", `More for ${p.name}`, e => petMenu(p, e.currentTarget), { "aria-haspopup": "menu" }));
  if (!mine.length) {
    main.replaceChildren(h("div", { class: "page" }, h("h1", {}, no ? `Not ${p.name}` : p.name), h("p", { class: "dim" }, no ? "You did not say no to any picture." : `No photos yet. Photo Vault shows you pictures that may be ${p.name}, and you click the right ones.`), no ? "" : h("button", { class: "main-btn big", onclick: find.onclick }, `Find ${p.name}`)));
    if (no) buttons(); return;
  }
  view.pet = { id: p.id, name: p.name, no };
  const c = no ? undefined : mine.find(i => lib.id[i] === petList?.find(x => x.id === p.id)?.cover?.id) ?? mine.find(i => !lib.hidden[i] && !lib.video[i]);
  showTimeline(own, no ? `Not ${p.name}` : auto ? `${p.name}, added by itself` : p.name, days.length ? `${monthName(days.at(-1))} – ${monthName(days[0])}` : "In these photos", c !== undefined && { id: lib.id[c], v: lib.v[c] },
    { fresh: async () => { const r = await api(`pet?id=${p.id}`); return () => { want = ids(r); }; } });
  buttons(); if (!no) petHints({ id: p.id, photos: mine.length }).then(n => { if (n && view === here) find.textContent = `Check ${num(n)}`; });
};

/* ---------- which ones are theirs? ---------- */
async function findPet(p) {
  const here = view, shown = [], said = new Map(), kind = PET[p.kind]; let tiles = [], saving = Promise.resolve(), turning = false;
  const mine = () => p.files.length + [...said.values()].filter(v => v === true).length;  // what is asked about has no answer before
  here.busy = true;  // a job that ends must not exchange the pictures under the pointer
  const line = h("p", { class: "dim" }), grid = h("div", { class: "petgrid" }), next = h("button", { class: "main-btn", onclick: () => turn() }, "Next"), rest = h("button", { class: "btn", onclick: () => others() });
  const bar = h("div", { class: "petbar" }, rest, next);
  const mark = (t, yes) => { said.set(t.photo.id, yes); t.dataset.say = yes === true ? "yes" : yes === false ? "no" : ""; t.pick.setAttribute("aria-pressed", yes === true); t.not.setAttribute("aria-pressed", yes === false); tell(); };
  const open = () => tiles.filter(t => said.get(t.photo.id) == null);
  let likely = null, left = 0;
  const tell = () => {
    const n = mine(), o = open().length;
    line.replaceChildren(`Click every picture of ${p.name}. The cross says that it is ${p.kind === "other" ? "somebody else" : `another ${kind}`}. Every answer is saved at once. `, h("b", {}, n ? `${count(n, "picture", "pictures")} so far` : ""),
      likely === 0 && n ? `. The rest looks less like ${p.name}, you can stop here` : "", n ? "." : "");
    rest.hidden = !o; rest.textContent = o === tiles.length ? "None of these" : o === 1 ? `The other one is not ${p.name}` : `The other ${num(o)} are not ${p.name}`; next.textContent = left ? "Next" : "Done";
  };
  const send = (list, yes) => {  // shown at once; taken back if it could not be saved. One after the other, so the last click counts
    const was = list.map(t => said.get(t.photo.id) ?? null), body = { id: p.id, lib: lib.version, ids: list.map(t => t.photo.id), yes }; list.forEach(t => mark(t, yes));
    const job = saving.then(async () => {
      const r = await api("pet_say", body); petNews.delete(p.id);
      didStep(act(async () => { await api("pet_undo", { undo: r.undo }); list.forEach((t, i) => { said.set(t.photo.id, was[i]); if (tiles.includes(t)) mark(t, was[i]); }); tell(); }));
    });
    saving = job.catch(() => {}); return job.catch(e => { list.forEach((t, i) => mark(t, was[i])); throw e; });
  };
  const say = act((t, yes) => send([t], said.get(t.photo.id) === yes ? null : yes));
  const closer = t => {
    const end = yes => () => { dialog.close(); if (said.get(t.photo.id) !== yes) say(t, yes); t.pick.focus(); };
    dialog.replaceChildren(h("div", { class: "wide closer" }, h("img", { src: thumb(t.photo.id, t.photo.v, "l"), alt: "" }), h("div", { class: "end" }, h("button", { class: "btn left", onclick: () => dialog.close() }, "Close"), h("button", { class: "btn", onclick: end(false) }, `Not ${p.name}`), h("button", { class: "main-btn", onclick: end(true) }, `This is ${p.name}`))));
    dialog.showModal();
  };
  const tile = (photo, i) => {
    const t = h("div", { class: "pet", style: `--i:${Math.min(i, 30)}` }); t.photo = photo;
    t.pick = h("button", { class: "pick", "aria-pressed": "false", "aria-label": `Picture ${i + 1}: this is ${p.name}`, onclick: () => say(t, true) }, h("img", { src: thumb(photo.id, photo.v, "m"), alt: "", draggable: "false", onerror: e => e.target.remove() }), h("span", { class: "mark", "aria-hidden": "true" }, icon("check")));
    t.not = ico("close", `Not ${p.name} (N)`, () => say(t, false), { class: "ico not", "aria-pressed": "false" });
    t.onkeydown = e => { const k = e.key.toLowerCase(); if (e.ctrlKey || e.altKey || e.metaKey) return; if (k === "n") say(t, false); else if (k === "l") closer(t);
      const by = { arrowright: 1, arrowleft: -1, arrowdown: cols(), arrowup: -cols() }[k]; if (by) { e.preventDefault(); tiles[tiles.indexOf(t) + by]?.pick.focus(); } };
    t.append(t.pick, t.not, ico("grow", "Look closer (L)", () => closer(t), { class: "ico close-up" })); return t;
  };
  const cols = () => getComputedStyle(grid).gridTemplateColumns.split(" ").length;
  const page = (...kids) => main.replaceChildren(h("div", { class: "page finding" }, h("h1", {}, `Which ones are ${p.name}?`), ...kids));
  const others = act(async () => { if (turning || rest.disabled) return; rest.disabled = true; try { await send(open(), false); } finally { rest.disabled = false; } await turn(); });
  const turn = act(async () => {
    if (turning) return; turning = true; next.disabled = rest.disabled = true;
    try {
      await saving; if (view !== here) return;
      if (tiles.length && !left) return go("pets", p.id);
      tiles = [];
      const note = h("p", { class: "dim" }, shown.length ? `Learning from your answers` : `Looking for ${kind}s in your photos`), slow = setTimeout(() => { if (view === here && !grid.isConnected) page(note); else grid.classList.add("waiting"); }, 250);
      let r; try { while ((r = await api("pet_more", { id: p.id, limit: 30, skip: shown })).state === "looking") { if (view !== here) return; page(note); note.textContent = `Looking for ${kind}s in your photos. The first time takes a moment.`; await new Promise(ok => setTimeout(ok, 900)); if (view !== here) return; } } finally { clearTimeout(slow); grid.classList.remove("waiting"); }
      if (view !== here) return;
      if (!r.photos.length) return page(h("p", { class: "dim" }, { none: "Your photos were not looked at yet. The AI has to run first, in the classic window.", off: `Photo Vault can't find ${kind}s by itself on this PC, because the AI features are not set up. Open a photo of ${p.name} and choose Add to a pet.` }[r.state]
        || (shown.length ? `That was every picture that looks like a ${kind}.` : `No pictures that look like a ${kind} were found.`)), h("button", { class: "main-btn", onclick: () => go(mine() ? "pets" : "people", mine() ? p.id : "") }, "Done"));
      shown.push(...r.photos.map(x => x.id)); ({ likely, left } = r); tiles = r.photos.map(tile); grid.replaceChildren(...tiles); tell();
      page(line, grid, bar); main.scrollTop = 0; tiles[0].pick.focus({ preventScroll: true, focusVisible: false });
    } finally { turning = false; next.disabled = rest.disabled = false; }
  });
  tools.replaceChildren(h("button", { class: "btn", onclick: () => go("pets", p.id) }, `Photos of ${p.name}`));
  await turn();
}
