"use strict";
/* Friends: circles of people who belong together, such as school or university. Loaded after people.js. */
const yearsOf = c => !c.first ? "" : c.first === c.last ? c.first : `${c.first} – ${c.last}`;
const circleNames = list => list.slice(0, 4).map(p => p.name.split(" ")[0]).join(", ") + (list.length > 4 ? ` and ${num(list.length - 4)} more` : "");

function newCircle() {
  choosePeople({ title: "New circle", many: true, name: "Name, such as High school", button: "Create", done: async (list, name) => { const r = await api("circle_make", { name, ids: list.map(p => p.id) }); dialog.close(); go("friends", r.id); saved(`${name} created`, r, () => go("friends")); } });
}
async function addToCircle(p) {  // one person: into a circle that is there, or a new one
  const { circles } = await api("friends?short=1"), input = h("input", { class: "field", placeholder: circles.length ? "Or a new circle" : "Name, such as High school", "aria-label": "Name of a new circle", autocomplete: "off", required: true });
  const finish = async (text, r) => { dialog.close(); if (view.circle) await again(); saved(text, r); };
  const form = h("form", {}, h("h1", {}, `Add ${p.name} to a circle`), h("div", { class: "into" }, ...circles.map(c => { const is = c.people.some(x => x.id === p.id);
    return h("button", { type: "button", "aria-pressed": String(is), onclick: act(async () => is ? finish(`${p.name} is no longer in ${c.name}`, await api("circle_out", { id: c.id, person: p.id })) : finish(`${p.name} is in ${c.name}`, await api("circle_add", { id: c.id, ids: [p.id] }))) },
      h("span", { class: "crowd small" }, ...c.people.slice(0, 3).map(x => facePic(x.face))), h("span", {}, c.name), is ? icon("check") : icon("plus")); })), input,
    h("div", { class: "end" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn" }, "Create")));
  form.onsubmit = act(async e => { e.preventDefault(); const name = input.value.trim(); await finish(`${p.name} is in ${name}`, await api("circle_make", { name, ids: [p.id] })); });
  dialog.replaceChildren(form); dialog.showModal(); (form.querySelector(".into button") || input).focus();
}
function renameCircle(c) {
  const input = h("input", { class: "field", value: c.name, "aria-label": "Name", autocomplete: "off", required: true });
  const form = h("form", {}, h("h1", {}, "Rename circle"), input, h("div", { class: "end" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn" }, "Save")));
  form.onsubmit = act(async e => { e.preventDefault(); const r = await api("circle_rename", { id: c.id, name: input.value }); dialog.close(); await again(); saved("Name saved", r); });
  dialog.replaceChildren(form); dialog.showModal(); input.select();
}
async function mergeCircle(c) {
  const others = (await api("friends?short=1")).circles.filter(o => o.id !== c.id); if (!others.length) throw new Error("This is the only circle");
  dialog.replaceChildren(h("h1", {}, `Put ${c.name} into`), h("div", { class: "into" }, ...others.map(o => h("button", { type: "button", onclick: act(async () => { const r = await api("circle_merge", { id: c.id, into: o.id }); dialog.close(); if (view.circle) go("friends", o.id); else await again(); saved(`Everybody from ${c.name} is in ${o.name}`, r, () => go("friends", view.circle ? c.id : "")); }) },
    h("span", { class: "crowd small" }, ...o.people.slice(0, 3).map(x => facePic(x.face))), h("span", {}, o.name), icon("next")))), h("div", { class: "end" }, h("button", { class: "btn", onclick: () => dialog.close() }, "Cancel")));
  dialog.showModal();
}
const addPeople = c => choosePeople({ title: `Add people to ${c.name}`, many: true, skip: c.people.map(p => p.id), button: "Add", done: async list => { const r = await api("circle_add", { id: c.id, ids: list.map(p => p.id) }); dialog.close(); await again(); saved(`${circleNames(list)} added`, r); } });
const circleMenu = (c, from) => menu(from, [["Add people", () => addPeople(c)], ["Rename", () => renameCircle(c)], ["Merge with another circle", () => mergeCircle(c)],
  ["Remove circle", async () => { const here = view.circle, r = await api("circle_remove", { id: c.id }); if (here) go("friends"); else await again(); saved(`${c.name} is removed. The people and photos stay.`, r, () => here ? go("friends", c.id) : again()); }]]);

draw.friends = async id => {
  if (id) return drawCircle(+id);
  const here = view, d = await api("friends"); if (view !== here) return;
  const card = c => h("div", { class: "circle", oncontextmenu: rightClick(from => circleMenu(c, from)) }, h("button", { class: "open", onclick: () => go("friends", c.id) },
    h("div", { class: "crowd" }, ...c.people.slice(0, 7).map((p, i) => { const r = facePic(p.face); r.style.setProperty("--i", i); return r; }), c.people.length > 7 ? h("i", {}, `+${num(c.people.length - 7)}`) : ""), h("b", {}, c.name), h("span", { class: "dim" }, [count(c.people.length, "person", "people"), yearsOf(c)].filter(Boolean).join("  ·  "))),
    ico("more", `More for ${c.name}`, e => circleMenu(c, e.currentTarget), { class: "ico dots", "aria-haspopup": "menu" }));
  const idea = s => {
    const out = new Set(), ids = () => s.people.map(p => p.id).filter(i => !out.has(i)), input = h("input", { class: "field", placeholder: "Name, such as High school", "aria-label": "Name of this circle", autocomplete: "off", required: true }), save = h("button", { class: "main-btn" }, "Save");
    const one = p => { const b = h("button", { type: "button", "aria-pressed": "true", title: "Click to leave out", onclick: () => { out.has(p.id) ? out.delete(p.id) : out.add(p.id); b.setAttribute("aria-pressed", !out.has(p.id)); save.disabled = !ids().length; } }, facePic(p.face), h("span", {}, p.name)); return b; };
    const form = h("form", { class: "idea" }, h("div", { class: "members" }, ...s.people.map(one)), h("p", { class: "dim" }, `Often in photos together${s.first ? `, ${yearsOf(s)}` : ""}. Click a face to leave somebody out.`),
      h("div", { class: "line" }, input, save, h("button", { type: "button", class: "btn", onclick: act(async () => { const r = await api("circle_no", { ids: s.people.map(p => p.id) }); await again(); saved("This group won't be suggested again", r); }) }, "Not a circle")));
    form.onsubmit = act(async e => { e.preventDefault(); const r = await api("circle_make", { name: input.value, ids: ids() }); await again(); saved(`${input.value.trim()} saved`, r); });
    return form;
  };
  tools.replaceChildren(h("button", { class: "btn", onclick: () => go("people") }, "All people"), h("button", { class: "btn", onclick: newCircle }, "New circle"));
  main.replaceChildren(h("div", { class: "page friends" }, h("h1", {}, "Friends"), h("p", { class: "dim" }, d.circles.length ? "Your circles. One person can be in several." : d.ideas.length ? "Circles of people who belong together, such as school or university. Give a group below a name, or start a new one." : "Circles of people who belong together, such as school or university. Start with New circle. Once more faces have names, I suggest some too."),
    d.circles.length ? h("div", { class: "circles" }, ...d.circles.map(card)) : null,
    d.ideas.length ? h("h2", {}, "Do they belong together?") : null, d.ideas.length ? h("div", { class: "ideas" }, ...d.ideas.map(idea)) : null));
};
async function drawCircle(id) {
  const here = view; let c = await api(`circle?id=${id}`); await load(); if (view !== here) return;
  view.circle = c; let everybody = !c.together.length;
  const own = () => { const want = new Set(everybody ? c.all : c.together); return all().filter(i => want.has(lib.id[i])); };
  const join = p => act(async () => { const r = await api("circle_add", { id, ids: [p.id] }); await again(); saved(`${p.name} is in ${c.name}`, r); });
  const out = p => [["Take out of this circle", async () => { const r = await api("circle_out", { id, person: p.id }); await again(); saved(`${p.name} is no longer in ${c.name}`, r); }]];
  const crew = () => h("div", { class: "crew" }, ...c.people.map(p => personCard({ ...p, photos: null, also: null }, out(p))), h("button", { class: "add", onclick: () => addPeople(c) }, h("div", { class: "round" }, icon("plus")), h("b", {}, "Add")),
    ...(c.maybe.length ? [h("small", {}, "Maybe also"), ...c.maybe.map(p => h("button", { class: "add maybe", title: `Add ${p.name}`, onclick: join(p) }, facePic(p.face), h("b", {}, p.name)))] : []));
  const show = () => {
    const mine = own(), days = mine.map(i => lib.day[i]).filter(Boolean), cover = mine.find(i => !lib.hidden[i] && !lib.video[i] && lib.day[i]) ?? mine[0];
    if (mine.length) showTimeline(own, c.name, days.length ? `${monthName(days.at(-1))} – ${monthName(days[0])}` : "In these photos", { id: lib.id[cover], v: lib.v[cover] }, { extra: crew, fresh: async () => { const r = await api(`circle?id=${id}`); return () => { c = view.circle = r; }; } });
    else main.replaceChildren(h("div", { class: "page" }, h("h1", {}, c.name), crew(), h("p", { class: "dim" }, c.people.length ? "No photos of them yet." : "Nobody is in this circle yet.")));
    const view_ = (label, on) => h("button", { "aria-pressed": String(everybody === on), onclick: () => { if (everybody !== on) { everybody = on; show(); } } }, label);
    tools.prepend(h("button", { class: "btn", onclick: () => go("friends") }, "All circles"), c.together.length ? h("div", { class: "seg", role: "group", "aria-label": "Which photos" }, view_("Together", false), view_("Everybody", true)) : "", ico("more", `More for ${c.name}`, e => circleMenu(c, e.currentTarget), { "aria-haspopup": "menu" }));
  };
  show();
}
