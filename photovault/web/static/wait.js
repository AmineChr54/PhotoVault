"use strict";
/* Everything that takes a moment: the shutter of the logo opens as far as the work is done. While you wait you can press it. */
const WAITING = { periods: "Opening your life", photos: "Laying out your photos", search: "Searching", map: "Unfolding the map", people: "Calling everybody together", ask: "Looking for faces to ask about", family: "Drawing the family tree", friends: "Calling your friends", pets: "Calling the pets",
  care: "Checking that all is safe", tidy: "Looking for what can go", light: "Weighing your photos", phone: "Saying hello to the phone", childhood: "Turning back time", spot: "Going there" };
function shutter(press = true) {  // .to(0 to 1, or null while nobody knows)
  const el = document.createElement(press ? "button" : "span"); el.className = "shutter idle"; if (press) { el.type = "button"; el.title = "Press me"; el.setAttribute("aria-label", "Take a picture while you wait"); } else el.setAttribute("aria-hidden", "true");
  const t = document.createElement("template"), lines = [0, 60, 120, 180, 240, 300].map(a => `<path class="line" d="M50 36 82 26" transform="rotate(${a} 50 50)"/>`).join("");
  t.innerHTML = `<svg viewBox="0 0 100 100" aria-hidden="true"><circle class="track" cx="50" cy="50" r="46"/><circle class="ring" cx="50" cy="50" r="46" pathLength="100"/><circle cx="50" cy="50" r="40" fill="#232c05"/><g class="iris">${lines}<path class="hole" d="M50 20l26 15v30L50 80 24 65V35z" fill="#ef9a6a"/></g></svg>`; el.append(t.content);
  let turned = 0; const iris = el.querySelector(".iris");
  el.to = at => { const known = at != null; el.classList.toggle("idle", !known); if (!known) return; at = Math.max(0, Math.min(1, at)); el.style.setProperty("--done", at); el.style.setProperty("--open", .12 + .88 * at); iris.style.transform = `rotate(${turned + at * 180}deg)`; };
  if (press) el.onclick = () => { el.classList.remove("snap"); void el.offsetWidth; el.classList.add("snap"); turned += 60; if (!el.classList.contains("idle")) iris.style.transform = `rotate(${turned + 180 * (+el.style.getPropertyValue("--done") || 0)}deg)`; drop(el); };
  return el;
}
let printed = 0;
function drop(from) {  // a small print falls out: one of the pictures Life has chosen, so nothing that is hidden
  const r = from.getBoundingClientRect(), all = periodList.filter(p => p.cover), p = all.length && all[(printed * 7 + 3) % all.length]; printed++;
  const el = h("div", { class: "print", "aria-hidden": "true" }, p ? h("img", { src: thumb(p.cover, p.v), alt: "" }) : h("i")); (from.closest("dialog") || document.body).append(el);
  const x = r.x + r.width / 2 - 46, y = r.y + r.height / 2 - 52, side = (printed % 2 ? 1 : -1) * (70 + printed * 37 % 130), spin = side / 5; el.style.left = x + "px"; el.style.top = y + "px";
  if (still.matches) { el.style.left = x + side * 1.5 + "px"; setTimeout(() => el.remove(), 1200); return; }
  el.animate([{ transform: "scale(.1)", opacity: 0 }, { transform: `translate(${side * .6}px, -${r.height * .7 + 30}px) rotate(${spin / 2}deg) scale(1)`, opacity: 1, offset: .22, easing: "cubic-bezier(.5,0,.8,.5)" }, { transform: `translate(${side * 1.5}px, ${innerHeight - y + 20}px) rotate(${spin * 2}deg)`, opacity: 1 }], { duration: 1900, easing: "cubic-bezier(.2,.8,.3,1)" }).finished.finally(() => el.remove());
}
function waiting(text, more = "", ...below) {  // a whole page. .tell(how far or null, text, more)
  const s = shutter(), b = h("b", {}, text), m = h("small", {}, more), el = h("div", { class: "waiting", role: "status" }, s, h("div", { class: "text" }, b, m), ...below);
  el.tell = (at, t, d) => { s.to(at); if (t && b.textContent !== t) b.textContent = t; if (d != null && m.textContent !== d) m.textContent = d; }; return el;
}
function soonWaiting(name, here) {  // only if the page is not there after a moment: most are, and then nothing flickers. Returns how to call it off
  const was = main.firstChild, late = setTimeout(() => { if (view === here && main.firstChild === was && !reloading) { main.replaceChildren(waiting(WAITING[name] || "One moment")); main.scrollTop = 0; } }, 160);
  return () => clearTimeout(late);
}
const timeLeft = s => s < 50 ? "less than a minute left" : s < 5400 ? `about ${count(Math.max(1, Math.round(s / 60)), "minute", "minutes")} left` : `about ${count(Math.round(s / 3600), "hour", "hours")} left`;
async function learning(box, work) {  // shows how far the learning is, until `work` is done
  let over = false; const since = Date.now(); work.finally(() => over = true).catch(() => {});
  while (!over && box.isConnected) {
    const s = await api("learn_state").catch(() => null), gone = (Date.now() - since) / 1000; if (over) break;
    if (s?.running && s.text) box.tell(s.at, s.text, s.at > .15 && gone > 4 ? timeLeft(gone / s.at * (1 - s.at)).replace("less than a minute left", "a few more seconds") : "You can leave this page, it goes on by itself.");
    await new Promise(r => setTimeout(r, 300));
  }
  return work;
}

/* ---------- what is running, in the bar. A click shows it large ---------- */
let doing = null, begun = null;
function showJob(j, how) {  // the same buttons stay while the text changes, so a click on them always counts
  const box = $("#job");
  if (!box.firstChild) { const s = shutter(false); box.append(h("button", { class: "what", "aria-label": "Show what is running", onclick: () => openJob() }, s, h("span")), h("button", { class: "stop" }, "Stop")); box.shutter = s; }
  const at = j.total > 0 ? j.done / j.total : null, text = j.text || j.title, key = `${j.n}${how?.short ? "s" : ""}`;
  if (begun?.key !== key) begun = { key, at: Date.now(), from: at || 0 };
  box.now = { j, at, text, how }; const s = $("span:not(.shutter)", box); s.textContent = text; s.title = text; box.shutter.to(at); box.style.setProperty("--done", at ?? 0); $(".stop", box).onclick = act(() => api("cancel", how)); box.hidden = false; doing?.tell();
}
function hideJob() { $("#job").hidden = true; if (doing) { doing = null; dialog.close(); } }
function openJob() {
  const box = $("#job"); if (dialog.open) return; const s = shutter(), title = h("h2", {}), text = h("p", { class: "dim" }), far = h("p", { class: "dim" });
  dialog.replaceChildren(h("div", { class: "doing" }, title, s, text, far, h("div", { class: "end" }, h("button", { class: "btn", onclick: act(async () => { await api("cancel", box.now.how); dialog.close(); }) }, "Stop"), h("button", { class: "main-btn", onclick: () => dialog.close() }, "Keep going"))));
  const tell = () => {
    const { j, at, text: t } = box.now, gone = (Date.now() - begun.at) / 1000, more = at - begun.from; title.textContent = j.title; text.textContent = t === j.title ? "" : t; s.to(at);
    far.textContent = at == null ? "Just started" : `${Math.floor(at * 100)}%` + (gone > 8 && more > .01 ? `, ${timeLeft(gone / more * (1 - at))}` : "");
  };
  doing = { tell }; tell(); dialog.showModal(); const over = setInterval(() => { if (!s.isConnected || !dialog.open) { clearInterval(over); if (doing?.tell === tell) doing = null; } }, 200);
}
