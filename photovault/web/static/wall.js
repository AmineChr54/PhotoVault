"use strict";
/* The pictures of a period on Life: other ones at the press of a button, and a menu on each. */
ICONS.again = "M3.500 9a9 9 0 0 1 15.500-3l2 2.500M21 3.500v5h-5M20.500 15A9 9 0 0 1 5 18l-2-2.500M3 20.500v-5h5";
const wallSize = n => n >= 6 ? 6 : n >= 4 ? 4 : n >= 2 ? 2 : 0;  // what the grid has room for, beside the cover

function wall(p) {  // p: a period as api("periods") gives it. What changes here is changed in p too, so it is still there after a reload
  const box = h("div", { class: "mosaic" });
  const now = () => p.cover ? [{ id: p.cover, v: p.v }, ...p.pics.slice(0, wallSize(p.pics.length))] : [];
  const set = list => { const [c, ...rest] = list; p.cover = c?.id; p.v = c?.v; p.pics = rest; };
  const all = () => p.cover ? [{ id: p.cover, v: p.v }, ...p.pics] : [];

  function tile(x, n) {
    const open = h("button", { class: "open", "aria-label": p.name, onclick: () => { if (!p.fixed) covers[p.id] = { cover: el.pic.id, v: el.pic.v }; go("periods", p.id); } }, picture(x, n));  // it opens with the picture that was clicked
    const more = ico("more", "What to do with this picture", () => choices(el.pic, more), { class: "ico more", "aria-haspopup": "menu" });
    const el = h("div", { class: "pic", oncontextmenu: e => { e.preventDefault(); choices(el.pic, at(e, more)); } }, open, more); el.pic = x; return el;
  }
  const at = (e, el) => e.clientX || e.clientY ? { closest: () => null, getBoundingClientRect: () => ({ left: e.clientX, top: e.clientY, bottom: e.clientY }) } : el;  // the key for menus has no place
  const picture = (x, n) => h("img", { src: thumb(x.id, x.v, n ? "m" : "l"), alt: "", loading: "lazy" });
  async function fade(el, x, n) {  // the new picture comes up over the old one, once it is there
    if (el.pic.id === x.id && el.pic.v === x.v) return; el.pic = x;
    const img = picture(x, n); img.loading = "eager"; await img.decode().catch(() => {}); if (el.pic !== x) return;  // another one was wanted in the meantime
    const open = el.firstChild, old = [...open.children]; open.append(img);
    if (!still.matches) await img.animate([{ opacity: 0, scale: 1.05 }, { opacity: 1, scale: 1 }], { duration: 520, delay: n * 55, easing: "cubic-bezier(.2, 0, 0, 1)", fill: "backwards" }).finished.catch(() => {});
    old.forEach(o => o.remove());
  }
  function show() {
    const list = now(), cls = `mosaic n${list.length - 1}`;
    if (box.className === cls && box.children.length === list.length) return list.forEach((x, n) => fade(box.children[n], x, n));
    box.className = cls; box.hidden = !list.length; box.replaceChildren(...list.map(tile));
  }

  function choices(x, from) {
    menu(from, [!(p.fixed && x.id === p.cover) && ["Use as cover", () => keep(x)], ["Don't show here", () => hide(x)],
      ["Open photo", () => { history.pushState({ photo: x.id }, "", `#periods/${p.id}`); route(); }]]);
  }
  async function keep(x) {
    const was = { list: all(), fixed: p.fixed }; await api("cover", { period: p.id, file: x.id, v: x.v });
    const list = all(), i = list.findIndex(y => y.id === x.id); if (i > 0) [list[0], list[i]] = [list[i], list[0]];
    set(list); p.fixed = true; show();
    toast("This picture stays the cover", "Undo", act(async () => { await api("cover", was.fixed ? { period: p.id, file: was.list[0].id, v: was.list[0].v } : { period: p.id, file: null }); set(was.list); p.fixed = was.fixed; show(); }));
  }
  async function hide(x) {
    const was = { list: all(), fixed: p.fixed, spare: p.spare }, i = was.list.findIndex(y => y.id === x.id); if (i < 0) return;
    const list = [...was.list], [next, ...spare] = p.spare || []; if (next) list[i] = next; else list.splice(i, 1);
    const back = () => { set(was.list); p.fixed = was.fixed; p.spare = was.spare; show(); };
    set(list); p.spare = spare; if (!i) p.fixed = false; show();  // at once, the rest is done behind it
    let r; try { r = await api("wall_hide", { period: p.id, file: x.id, v: x.v, shown: list.map(y => y.id) }); } catch (e) { back(); throw e; }
    if (p.spare === spare) p.spare = r.spare;
    toast("Not shown on Life any more. The photo itself stays where it is.", "Undo", act(async () => {
      await api("wall_show", { period: p.id, file: x.id, v: x.v, undo: r.undo });
      const list = all(), j = next ? list.findIndex(y => y.id === next.id) : -1; if (j >= 0) list[j] = x; else list.splice(i, 0, x);  // others may have changed since
      if (next) p.spare = [next, ...p.spare || []]; if (was.fixed && !i) p.fixed = true; set(list); show();
    }));
  }
  p.another = async () => {
    const was = all(), r = await api(`wall?id=${p.id}&not=${was.map(x => x.id)}`), ids = new Set(was.map(x => x.id)); if (!box.isConnected) return;
    Object.assign(p, r); show();
    if (!all().some(x => !ids.has(x.id))) toast("There are no other good pictures from this time yet");
  };
  show(); return box;
}
const otherPictures = p => { const b = ico("again", "Show other pictures", act(async () => {
  if (b.disabled) return; b.disabled = true; if (!still.matches) b.firstChild.animate([{ rotate: "0deg" }, { rotate: "360deg" }], { duration: 700, easing: SPRING });
  try { await p.another(); } finally { b.disabled = false; b.focus({ preventScroll: true }); }
})); return b; };
