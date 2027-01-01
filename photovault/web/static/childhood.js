"use strict";
/* Childhood photos: pick the pictures of old prints, say how old you were, and they move to the right time in Life. Loaded
   between app.js and more.js, which draws the first page. */
let unsure = false;  // also show the less certain ones, until the app is closed
const taken = [];  // what Undo can take back, the last one at the end
draw.childhood = async () => {
  const here = view, out = new Set();  // out: on their way, they leave the page before the answer is there
  const look = () => api("childhood" + (unsure ? "?more=1" : "")), gone = () => view !== here;
  let d = await look(); if (gone()) return;
  if (!d.born) return askBirth(d);
  const say = (title, text, ...more) => main.replaceChildren(h("div", { class: "ask" }, h("h1", {}, title), h("p", { class: "dim" }, text), ...more));
  while (d.state === "looking") {
    if (!main.querySelector(".ask")) say("Looking for your childhood", "Every picture is compared with what old prints look like. The first time this takes about a minute.");
    await new Promise(r => setTimeout(r, 900)); if (gone()) return; d = await look(); if (gone()) return;
  }
  if (d.state !== "ready") return d.state === "failed" ? say("That did not work", "The part of Photo Vault that understands pictures did not start. Try again in a few minutes.")
    : say("Not yet", d.state === "off" ? "Photo Vault first has to learn to see what is in a picture. Turn on the AI features in the classic window, then come back." : "Photo Vault has not looked at your pictures yet. Start that in the classic window under AI, then come back.",
      h("button", { class: "main-btn", onclick: act(() => api("classic", {})) }, "Open classic window"));
  await load(); if (gone()) return;

  const was = zoom; zoom = Math.max(zoom, 4); let timer = 0; here.leave = () => { if (zoom === 4) zoom = was; clearTimeout(timer); };
  const waiting = () => d.waiting ? `${count(d.waiting, "picture is", "pictures are")} still being looked at and will appear here` : "";
  const items = () => { const at = positions(); return d.ids.filter(i => at.has(i) && !out.has(i)).map(i => at.get(i)); };
  const send = async (name, body, text) => {  // the photos leave at once, and come back selected if it fails
    const sel = { ids: [...picked], lib: lib.version }; if (!sel.ids.length) return; let r;
    sel.ids.forEach(i => out.add(i)); clearPicks(); changes++; here.redraw();
    try { r = await api(name, { ...sel, ...body }); }
    catch (e) { sel.ids.forEach(i => out.delete(i)); if (!gone()) { here.redraw(); await pickAgain(sel.ids, sel.lib); } throw e; }
    const back = act(async () => {
      const u = await api("undo_childhood", { undo: r.undo }); if (!u.count && r.year) {  // the ones before it can still be taken back
        const i = taken.indexOf(back); if (i > 0) taken.unshift(...taken.splice(i, 1)); forget(back);
        throw new Error("Nothing was changed: these photos have another date by now, or are set aside"); }
      const i = taken.indexOf(back); if (i >= 0) taken.splice(i, 1); forget(back);
      sel.ids.forEach(i => out.delete(i)); changes++; await sync(); if (view?.tools) { view.tools(); if (!picked.size) await pickAgain(sel.ids, lib.version); }
      if (r.year && u.count < u.of) toast(`${num(u.of - u.count)} of ${num(u.of)} were changed or set aside since then and stay as they are`);
    });
    back.at = Date.now() / 1000; taken.push(back); if (taken.length > 30) taken.shift(); here.tools();
    toast(text(r), "Undo", back, r.year && ["Show in Life", () => showInLife(r)]);
    changes++; await sync(); sel.ids.forEach(i => out.delete(i));
  };
  const age = i => send("date_childhood", { age: i }, r => `${count(r.count, "photo", "photos")} put at about ${r.year}`), not = () => send("not_childhood", {}, r => `${count(r.count, "photo", "photos")} will not be offered again`);
  const n = h("b"), year = h("input", { class: "field", type: "number", min: 1900, max: new Date().getFullYear(), placeholder: "Year", "aria-label": "Or the exact year", title: "If you know the year, type it and press Enter" });
  const byYear = h("form", { onsubmit: act(async e => { e.preventDefault(); if (!year.value) return; const y = +year.value; await send("date_childhood", { year: y }, r => `${count(r.count, "photo", "photos")} put at about ${r.year}`); year.value = ""; }) }, year);
  const parts = [n, h("em", {}, "How old were you?"), ...d.ages.map((a, i) => h("button", { class: "age", title: `${a.years} (key ${i + 1})`, onclick: act(() => age(i)) }, h("strong", {}, a.name), h("small", {}, a.years))), byYear,
    h("button", { title: "Key N", onclick: act(not) }, "Not from my childhood"), ico("close", "Cancel", dropPicks)];
  here.bar = bar => { n.textContent = `${num(picked.size)} selected`; if (bar.firstChild !== n) bar.replaceChildren(...parts); };  // the same field stays, with what is typed in it
  here.keys = e => { if (!picked.size) return; if (d.ages[+e.key - 1]) act(age)(+e.key - 1); else if (e.key.toLowerCase() === "n") act(not)(); };
  const more = h("button", { class: "btn", "aria-pressed": unsure, title: "Go further down the list: these look less like old photos", onclick: act(async () => { unsure = !unsure; d = await look(); if (gone()) return; here.tools(); here.redraw(); }) });
  here.tools = () => { more.textContent = unsure ? "Only the likely ones" : "More: show less certain ones too"; more.setAttribute("aria-pressed", unsure);
    tools.replaceChildren(taken.length ? h("button", { class: "btn", onclick: () => taken.at(-1)?.() }, "Undo") : "", more, h("button", { class: "btn", onclick: () => askBirth(d, true) }, "Date of birth")); };
  here.tools();
  const sub = { toString: () => ["Click or drag to choose, then say how old you were", waiting()].filter(Boolean).join("  ·  ") };  // read again each time it is drawn
  const empty = () => h("div", { class: "none" }, h("h1", {}, "Nothing left to sort"), h("p", { class: "dim" }, waiting() || "Every picture that looks like a childhood photo has an answer."), unsure ? "" : h("button", { class: "main-btn", onclick: () => more.click() }, "Show less certain ones too"));
  showTimeline(items, "Childhood photos", sub, null, { plain: true, flat: true, picker: true, empty, fresh: async () => { const next = await look(); return () => { d = next; }; } });
  const again = async () => {  // pictures that were looked at in the meantime
    if (gone()) return; if (!picked.size && viewer.hidden && !dialog.open && !out.size) {
      const before = `${d.waiting} ${d.ids}`, next = await look().catch(() => null); if (gone()) return;
      if (next?.state === "ready" && !picked.size && `${next.waiting} ${next.ids}` !== before) { d = next; here.redraw(); } }
    if (d.waiting) timer = setTimeout(again, 20000);
  };
  if (d.waiting) timer = setTimeout(again, 20000);
};
function askBirth(d, change) {  // once, the first time; later in a dialog
  const day = h("input", { class: "field", type: "date", required: true, value: d.born, max: new Date().toISOString().slice(0, 10), "aria-label": "Date of birth" });
  const text = h("p", { class: "dim" }, change ? "Photos you already put somewhere stay there." : "Then an age is enough to put a photo in the right year. This stays on your PC.");
  const save = act(async e => { e.preventDefault(); await api("set_birth", { date: day.value }); dialog.close(); route(); });
  if (!change) { main.replaceChildren(h("form", { class: "ask born", onsubmit: save }, h("h1", {}, "When were you born?"), text, day, h("button", { class: "main-btn" }, "Find my childhood photos"))); return day.focus(); }
  dialog.replaceChildren(h("form", { onsubmit: save }, h("h1", {}, "Date of birth"), h("label", {}, day), text, h("div", { class: "end" }, h("button", { type: "button", class: "btn", onclick: () => dialog.close() }, "Cancel"), h("button", { class: "main-btn" }, "Save")))); dialog.showModal();
}
async function showInLife(r) {  // in their period, or among all photos if there is none for that time
  const page = r.period ? "periods" : "photos", want = new Set(r.ids); go(page, r.period);
  for (let i = 0; i < 60; i++) {
    await new Promise(ok => setTimeout(ok, 100)); if (i > 2 && view?.page !== page) return;
    const pos = view?.page === page && view.tl ? view.tl.ids.findIndex(id => want.has(id)) : -1; if (pos < 0) continue;
    view.tl.scrollToItem(pos); return main.querySelectorAll(".tile").forEach(t => { if (want.has(+t.dataset.id) && !still.matches) t.animate([{ boxShadow: "0 0 0 4px var(--accent)", zIndex: 2 }, { boxShadow: "0 0 0 4px transparent", zIndex: 2 }], { duration: 1800, easing: "ease-in" }); });
  }
}
