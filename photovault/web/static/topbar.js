"use strict";
/* The bar at the top: menu, where you are, search from every page, what is running, feedback. In the window it is also the title bar
   (see titlebar.py): its three buttons are at the right end, and the free parts of the bar move the window. */
const NAMES = { spot: "Map", tidy: "Tidy up", light: "Lighter copies", phone: "Phone", family: "Family tree", ask: "Who is this?" };
function pageName() {
  const p = view?.page || "periods", part = view?.person?.name || (view?.period && periodList.find(x => x.id === view.period)?.name);
  return part || PAGES[p]?.[0] || NAMES[p] || p[0].toUpperCase() + p.slice(1);
}
function where(text) {  // text: the month on screen, or "Photo Vault" for none
  const name = pageName(), at = !text || text === "Photo Vault" ? "" : text, [b, s] = $("#where").children;
  if (b.textContent !== name) b.textContent = name; if (s.textContent !== at) s.textContent = at;
}
$("#back").append(icon("back")); $("#back").onclick = goBack;
$("#where").onclick = () => main.scrollTo({ top: 0, behavior: still.matches ? "auto" : "smooth" });

/* ---------- search ---------- */
const query = $("#q"); let typing = 0;
$("#find").prepend(icon("search"));
const ask = act(async () => { clearTimeout(typing); const text = query.value.trim(); if (view?.find) await view.find(); else if (text) go("search", encodeURIComponent(text)); });
query.oninput = () => { clearTimeout(typing); typing = setTimeout(ask, 260); };
$("#find").onsubmit = e => { e.preventDefault(); ask(); };
query.onkeydown = e => { if (e.key !== "Escape") return; if (query.value) { query.value = ""; ask(); } else query.blur(); };
function toSearch() { query.focus(); query.select(); }
function newPage(name) { clearTimeout(typing); if (name !== "search") { query.value = ""; query.blur(); $("#find .found").replaceChildren(); } where(); }

/* ---------- what is running ---------- */
function showJob(j, how) {  // the same button stays while the text changes, so a click on it always counts
  const box = $("#job"); if (!box.firstChild) box.append(h("span"), h("button", {}, "Stop"));
  const [s, b] = box.children; s.textContent = s.title = j.text || j.title; b.onclick = act(() => api("cancel", how)); box.hidden = false;
}

/* ---------- undo the last step: what this page can take back by itself, else the last thing the app did with files ---------- */
const steps = []; let toastStep = null, undoing = false;
function didStep(fn, told) {  // gives back the function for the button in the message
  const s = { fn, at: Date.now() / 1000, page: location.hash, lib: lib?.version }; s.run = () => { const i = steps.indexOf(s); if (i >= 0) steps.splice(i, 1); return fn(); };
  steps.push(s); if (steps.length > 30) steps.shift(); if (told) toastStep = s; return s.run;
}
function forget(fn) {  // taken back with another button: not a second time
  const i = steps.findIndex(s => s.fn === fn); if (i < 0) return; if (steps[i] === toastStep) $("#toast").hidden = true; steps.splice(i, 1);
}
const undoLast = act(async () => {
  if (undoing || dialog.open || viewer.classList.contains("editing")) return;
  if (view?.page === "ask") return view.keys?.({ key: "Backspace", preventDefault() {} });  // this page has its own way back
  if (asides.length) return toast("One moment, the last step is still running");
  undoing = true;
  try {
    const said = !$("#toast").hidden && steps.includes(toastStep) && $("#toast .btn") ? toastStep : null;
    while (steps.length && steps.at(-1) !== said && (steps.at(-1).page !== location.hash || steps.at(-1).lib !== lib?.version)) steps.pop();  // the list is another one now: these could hit other photos
    const s = steps.at(-1); if (s && s === said) { $("#toast").hidden = true; return await s.run(); }
    const op = (await api("care")).ops.find(o => o.undoable && !o.undone);
    const t = view?.page === "childhood" && taken.at(-1); if (t && (!s || t.at > s.at) && (!op || t.at >= op.ts)) return await t();  // kept by the page itself, for every list
    if (s && (!op || s.at >= op.ts)) { await s.run(); return $("#toast").hidden && toast("Undone"); }
    if (op) confirmUndo(op); else toast("Nothing to undo");
  } finally { undoing = false; }
});
addEventListener("keydown", e => {
  if (!e.ctrlKey || e.shiftKey || e.altKey || e.metaKey || e.key.toLowerCase() !== "z" || e.repeat) return;
  const t = e.target; if (t.isContentEditable || t.tagName === "TEXTAREA" || (t.tagName === "INPUT" && !/^(range|checkbox|radio|button)$/.test(t.type))) return;  // text has its own undo
  e.preventDefault(); undoLast();
});

/* ---------- menu ---------- */
Object.assign(ICONS, { home: "M4 11l8-7 8 7M6 9.500V20h12V9.500M10 20v-6h4v6", drive: "M4 14l2.500-9h11L20 14v5H4zM4 14h16M16.500 16.600h.1", undo: "M4 9h11a5 5 0 0 1 0 10h-4M8 5L4 9l4 4", tidy: "M12 4l1.800 5.200L19 11l-5.200 1.800L12 18l-1.800-5.200L5 11l5.200-1.800zM19 16.500v4M17 18.500h4" });
async function backUp() {  // like the button in Care; if it can't start, Care says why
  const { backup: b } = await api("care"); if (!b.ready) { go("care"); return toast(b.message || "The backup drive is not there"); }
  await api("backup", {}); poll();
}
{
  const logo = $("#brand"), line = (name, text, key) => h("span", {}, icon(name), text, key ? h("kbd", {}, key) : ""); let open = false;
  logo.onpointerdown = () => open = !!$(".menu");  // the click that closes the menu must not open it again
  logo.onclick = () => { if (open) return open = false;
    menu(logo, [[line("home", "Start page"), () => go("periods")], [line("phone", "Copy photos from the phone"), () => go("phone")], [line("drive", "Back up to the drives"), backUp],
      [line("undo", "Undo the last step", "Ctrl+Z"), undoLast], [line("tidy", "Tidy up"), () => go("tidy")], [line("care", "Care and settings"), () => go("care")], [line("talk", "Send feedback"), () => writeFeedback()]]); };
  addEventListener("keydown", e => {  // arrow keys in every menu
    const m = e.target.closest?.(".menu"); if (!m || !/^Arrow(Up|Down)$/.test(e.key)) return;
    e.preventDefault(); const all = [...m.querySelectorAll("button")]; all[(all.indexOf(document.activeElement) + (e.key === "ArrowDown" ? 1 : all.length - 1)) % all.length].focus();
  });
}

/* ---------- the window ---------- */
Object.assign(ICONS, { smaller: "M6.500 12h11", larger: "M8.500 6.500h7a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-7a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2z", restore: "M8 10h4.500a1.500 1.500 0 0 1 1.500 1.500V16a1.500 1.500 0 0 1-1.500 1.500H8A1.500 1.500 0 0 1 6.500 16v-4.500A1.500 1.500 0 0 1 8 10zM10.500 6.500h4.500a2.500 2.500 0 0 1 2.500 2.500v4.500", shut: "M7 7l10 10M17 7L7 17" });
{
  const html = document.documentElement; let win = null, told = "";
  const raise = () => { if (!win) return; if (win.matches(":popover-open")) win.hidePopover(); win.showPopover(); };  // above the dialog that just opened
  const size = () => {  // the window has to know where its buttons are, in real pixels
    if (!win) return; const r = win.getBoundingClientRect(), [width, height] = [r.width, r.height].map(n => Math.round(n * devicePixelRatio));
    if (told !== (told = width + " " + height)) api("bar_size", { width, height }).catch(() => {});
  };
  window.ownBar = look => {  // called by the window: how its buttons look, or null: it has a normal title bar after all
    html.classList.toggle("window", look !== null); if (look === null) { win?.remove(); return win = null; }
    if (!win) {
      win = h("div", { id: "win", popover: "manual", "aria-hidden": "true" }, h("i", { class: "min" }, icon("smaller")), h("i", { class: "max" }, icon("larger"), icon("restore")), h("i", { class: "close" }, icon("shut")));
      document.body.append(win); raise(); size();
    }
    win.className = look;
  };
  addEventListener("resize", size); new MutationObserver(() => dialog.open && raise()).observe(dialog, { attributes: true, attributeFilter: ["open"] });
  if (html.classList.contains("window")) ownBar("");
}
