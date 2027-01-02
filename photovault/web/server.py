"""Local HTTP server for the interface.

Safety: binds to 127.0.0.1 only, needs a random per-launch token, checks the Host header (so another web page
cannot reach it), and only ever serves files that are in the library index, addressed by id and never by path."""
import base64
import contextlib
import functools
import json
import mimetypes
import os
import pathlib
import re
import secrets
import sqlite3
import threading
import time
import zlib
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from .. import __version__
from ..core import (backup, bestshot, config, db, drives, edits, export, feedback, joblock, junk, lighten, marks, periods, phone, places,
                    quarantine, scanner, wall)
from ..ai import paths as ai_paths
from ..ai import byhand, childhood, circles, family, learn, moved, people, pets, sides, store, think
from ..ai import wall as ai_wall
from ..ai import undo as people_log
from . import speech, thumbs
from .answers import Answers
from .search import Encoder, Search

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
CSP = "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
MAX_BODY = 1 << 20
MAX_FEEDBACK = 80 << 20  # screenshots and a voice message, as base64


def file_version(r) -> int:
    """Changes when an id means another file or the file changed. Part of the picture addresses, so the browser can
    never show an old picture for a new id."""
    return zlib.crc32(f"{r['path']}|{r['size']}|{r['mtime']}".encode("utf-8", "surrogatepass"))


def unchanged(r) -> bool:
    try:
        st = os.stat(r["path"])
    except OSError:
        return False
    return st.st_size == r["size"] and abs(st.st_mtime - r["mtime"]) < 1


class Jobs:
    """One long job at a time on a background thread, with progress and cancel."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"n": 0, "running": False, "title": "", "done": 0, "total": 0, "text": "", "error": "", "result": None}
        self.cancel = threading.Event()
        self.thread = None
        self.closed = False

    def close(self):
        """Take no new jobs, stop the running one and wait for it. Jobs look for this every megabyte or few files,
        so nothing is cut off in the middle of a file."""
        with self.lock:
            self.closed = True
            self.cancel.set()
        if self.thread:
            self.thread.join()

    WAIT = 20

    def start(self, title, fn, wait=None) -> bool:
        """wait: how many seconds for another window, or for the long job of this one that lets others go first."""
        with self.lock:
            if self.state["running"] or self.closed:
                return False
            self.cancel = threading.Event()
            # n counts the jobs, so the page also notices one that was over before it asked
            self.state = {"n": self.state["n"] + 1, "running": True, "title": title, "done": 0, "total": 0, "text": "", "error": "",
                          "result": None}
            self.thread = threading.Thread(target=self._run, args=(fn, self.WAIT if wait is None else wait), daemon=True)
            self.thread.start()
        return True

    def _progress(self, done, total, text=""):
        self.state.update(done=done, total=total, text=text)

    def _run(self, fn, wait):
        result, error = None, ""
        try:
            self._progress(0, 0, f"{self.state['title']}: starts as soon as the other work is at a safe point")  # seen only if it takes a while
            with joblock.hold(wait, self.cancel):
                self._progress(0, 0)
                conn = db.connect()
                try:
                    result = fn(conn, self._progress, self.cancel)
                finally:
                    conn.close()
        except InterruptedError:
            error = "Stopped"
        except Exception as e:
            error = str(e) or e.__class__.__name__
        self.state = {**self.state, "running": False, "error": error, "result": result}


def undoable(fn):
    """Something said about people. The page also gets "undo", the number for people_undo(), or None if nothing changed."""
    @functools.wraps(fn)
    def run(self, b):
        out, n = self.said.run(self.ai, lambda: fn(self, b))
        return {**out, "undo": n}
    return run


class App:
    """What the pages can ask for. Every method gets its own connection for the current thread."""

    def __init__(self):
        self.seen = {}  # what the page was given lately, version -> {id: (path, size, modified time)}
        self.found = self._read_found()  # the last tidy-up suggestions
        self.on_phone = self.off_phone = None  # what is new on the phone, and what could be cleared from it
        self.originals = None  # what the last look at a drive with originals said
        self.learning, self.learned = threading.Lock(), {"at": 0, "text": ""}  # how far it is
        self.answers = Answers(str(config.DB_FILE), str(ai_paths.AI_DB))
        self.moved = moved.Follower()  # tells ai.db where files are now
        self.said = people_log.Log()  # the last changes to people, to take them back
        self.encoder = Encoder()
        self.finder = Search(self.encoder, places)
        self.pet_finder = pets.Finder(self.finder.vectors, self.encoder)
        self.young = childhood.Finder(self.finder.vectors, self.encoder)
        self.taste = ai_wall.Taste(self.finder.vectors, self.encoder)
        self.redated = {}  # what Undo on the childhood page needs
        self.watching, self.odd = threading.Lock(), {}  # see _for_life()
        self.pick_folder = lambda: None  # the window puts its folder dialog here
        self.bar, self.place = False, None  # and whether the page is its title bar, see titlebar.py
        self.token = secrets.token_urlsafe(24)
        self.jobs = Jobs()
        self.short = Jobs()  # what the user does, while a long job goes on in self.jobs
        self.picks_lock = threading.Lock()
        self.local = threading.local()

    @property
    def settings(self):
        """Read fresh every time: the classic window can change them while this one is open."""
        return config.Settings.load()

    @property
    def conn(self):
        if not hasattr(self.local, "conn"):
            self.local.conn = db.connect()
        return self.local.conn

    def file_row(self, file_id, conn=None):
        return (conn or self.conn).execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()

    # ----- answers that stay true until something is written, see answers.py. True: they also depend on ai.db
    KEEP = {"timeline": False, "map": False, "hints": True, "people": True, "person": True, "questions": True, "pets": True}
    FIRST = (("timeline", ()), ("people", ()), ("questions", ()), ("hints", ()), ("map", ()))  # what most visits begin with

    def answer_to(self, name, q) -> bytes:
        """What the page gets for a question, as JSON."""
        make = lambda: json.dumps(getattr(self, name)(q), separators=(",", ":")).encode()
        if name not in self.KEEP:
            return make()
        if self.KEEP[name]:
            self.ai, self.conn  # opened, and up to date with the files, before the answer gets its stamp  # noqa: B018
        return self.answers.get((name, tuple(sorted(q.items()))), make, self.KEEP[name])

    def keep_ready(self, stop, calm=2.5) -> None:
        """While the user does nothing for a moment: work out again what they looked at lately, so that it is there when they come back."""
        was, since, begin = None, 0., time.monotonic()
        while "now" not in self.odd and time.monotonic() - begin < 6 and not stop.wait(.1):
            pass  # the page the app opens with goes first
        for name, q in self.FIRST:
            if stop.is_set():
                return
            self._ahead(name, q)
        while not stop.wait(.5):
            now = self.answers.stamp()
            if now != was:
                was, since = now, time.monotonic()
            elif time.monotonic() - since > calm and not (self.jobs.state["running"] or self.short.state["running"] or self.learning.locked()):
                if old := self.answers.old()[:6]:
                    self._ahead(*old[0])

    def _ahead(self, name, q) -> None:
        try:
            self.answer_to(name, dict(q))
        except (sqlite3.Error, LookupError, ValueError, OSError):  # for example a person who is gone: whoever asks gets to know it
            self.answers.forget((name, tuple(q)))

    # ----- reads
    def timeline(self, _q):
        """The whole library as compact columns, newest first; undated files last."""
        cams, cam_ids = [], {}
        ids, days, kinds, cam, fav, hid, rough, ver, seen = [], [], [], [], [], [], [], [], {}
        for r in self.conn.execute("SELECT files.id, path, date_taken, date_src, kind, camera, size, mtime, m.favorite, m.hidden, "
                                   f"{marks.ROUGH} AS rough FROM files LEFT JOIN marks m ON m.key={marks.KEY} WHERE kind IN ('image','video') "
                                   "ORDER BY (date_src IS NULL OR date_src='mtime'), date_taken DESC, files.id DESC"):
            ids.append(r["id"])
            seen[r["id"]] = (r["path"], r["size"], r["mtime"])
            ver.append(file_version(r))
            fav.append(r["favorite"] or 0)
            hid.append(r["hidden"] or 0)
            rough.append(r["rough"])
            days.append(r["date_taken"][:10] if r["date_taken"] and r["date_src"] not in (None, "mtime") else "")
            kinds.append(1 if r["kind"] == "video" else 0)
            c = r["camera"] or ""
            if c not in cam_ids:
                cam_ids[c] = len(cams)
                cams.append(c)
            cam.append(cam_ids[c])
        version = secrets.token_hex(8)
        self.seen = {**dict(list(self.seen.items())[-3:]), version: seen}  # a page may still be asking with the one before
        return {"id": ids, "day": days, "video": kinds, "camera": cam, "cameras": cams, "favorite": fav, "hidden": hid, "rough": rough,
                "v": ver, "version": version}

    def _chosen(self, b):
        """Rows of the photos the user picked. Ids can be given out again after a scan, so the page also sends which
        version of the library it was showing, and each id must still be the same file."""
        seen = self.seen.get(b.get("lib"))
        ids = b.get("ids")
        if not isinstance(ids, list) or not ids:
            raise ValueError("Select something first")
        rows = [self.file_row(i) for i in dict.fromkeys(int(i) for i in ids)]
        rows = [r for r in rows if r is not None and self._same(seen and seen.get(r["id"]), r)]  # not what is gone by now
        if not rows:
            raise LookupError("The library has changed. Select again.")
        return rows

    def _same(self, was, r, conn=None) -> bool:
        """Is this row still the file it was, (path, size, modified time)? Also if it became a lighter copy, or the original
        came back: for the user that is the same photo."""
        now = r["path"], r["size"], r["mtime"]
        return was is not None and (tuple(was) == now or was[0] == now[0] and (conn or self.conn).execute(
            "SELECT 1 FROM lightened WHERE path=? AND ((orig_size, orig_mtime, size, mtime)=(?,?,?,?) OR (size, mtime, orig_size, orig_mtime)=(?,?,?,?))",
            (now[0], *was[1:], *now[1:], *was[1:], *now[1:])).fetchone() is not None)

    # ----- what is selected on a page, so that it is never lost: not by an error, and not by closing the app
    PICKS_DAYS = 14

    @staticmethod
    def _picks():
        try:
            d = json.loads((config.APP_DIR / "selection.json").read_text(encoding="utf-8"))
            return {str(k): v for k, v in d.items() if time.time() - v["ts"] < App.PICKS_DAYS * 86400 and isinstance(v["files"], list)}
        except (OSError, ValueError, TypeError, AttributeError, LookupError):
            return {}

    def save_picks(self, b):
        """{"page", "lib", "ids"}: all that is selected there now."""
        seen = self.seen.get(b.get("lib"))
        if seen is None:
            raise LookupError("The library has changed.")
        files = [list(seen[int(i)]) for i in b.get("ids") or [] if int(i) in seen]
        with self.picks_lock:
            d = self._picks()
            d.pop(str(b["page"]), None)
            if files:
                d[str(b["page"])] = {"ts": time.time(), "files": files}
            f = config.APP_DIR / "selection.json"
            f.with_suffix(".tmp").write_text(json.dumps(d), encoding="utf-8")
            os.replace(f.with_suffix(".tmp"), f)
        return {}

    def picks(self, q):
        """The ids of what was selected on this page, as far as it is still there."""
        seen, out = self.seen.get(q.get("lib")) or {}, []
        files = self._picks().get(q.get("page"), {}).get("files", [])
        at = {v[0]: i for i, v in seen.items()} if files else {}
        for was in files:
            i = at.get(was[0])
            r = self.file_row(i) if i is not None else None
            if r is not None and self._same(was, r):
                out.append(i)
        return {"ids": out}

    def follow(self, b):
        """Ids from an older list that still are the same photos."""
        seen = self.seen.get(b.get("lib")) or {}
        return {"ids": [i for i in map(int, b["ids"]) if (r := self.file_row(i)) is not None and self._same(seen.get(i), r)]}

    def _with_version(self, ids) -> list:
        return [{"id": i, "v": file_version(r)} for i in ids if (r := self.file_row(i))]

    def _covered(self, x):
        """Covers carry their file version for the preview address."""
        r = self.file_row(x["cover"]) if x["cover"] else None
        return {**x, "cover": r and r["id"], "v": r and file_version(r), **{k: self._with_version(x[k]) for k in ("pics", "spare") if k in x}}

    def periods(self, q):
        """Life as periods, plus this day in earlier years. keep: {period: [[id, v]]} that are shown already and stay."""
        keep = {int(k): [int(i) for i, v in those if (r := self.file_row(i)) and file_version(r) == v] for k, those in json.loads(q.get("keep") or "{}").items()}
        now, cover = self._for_life(), self._covered
        odd, first, hidden, papers, pool = (now[k] for k in ("odd", "first", "hidden", "papers", "pool"))
        born = childhood.birth(self.conn)
        grown = childhood.birthday(born, childhood.AGES[-1][2]).isoformat() if born else ""
        # childhood: old prints may belong here. Before the first photo from an own camera, or while they were young.
        early = lambda p: p["first_day"] < grown if born else bool(first and p["last_day"] and p["last_day"] < first)
        return {"periods": [{**cover(p), "childhood": early(p)} for p in periods.listing(self.conn, pool=pool, keep=keep, own=self._own(first))],
                "today": [cover(d) for d in periods.on_this_day(self.conn, without=hidden, no_cover=papers, odd=odd, pool=pool)]}

    def _own(self, first):
        """Says of a period whether its pictures should be of the user themselves. first: from _for_life()."""
        born = childhood.birth(self.conn)
        return lambda p: childhood.is_own(born, first, p)

    LOOK_AGAIN = 30  # seconds from one thorough look for Life to the next: a job or naming people writes all the time

    def _for_life(self) -> dict:
        """What Life chooses its pictures from: junk.no_memories ("odd" and "first"), "papers", photos of "hidden" people, and the
        "pool" of all. Which pictures are good comes from the last thorough look, and if something was written since, the next one
        starts in the background. What the user sees change is always from now: the files, their dates, and what is hidden."""
        with self.watching:
            self.taste.wake(self.ai)
            now = self._written()
            if "found" not in self.odd:
                self.odd.update(found=self._look(self.conn, self.ai), version=now, at=time.monotonic())
            elif self.odd["version"] != now and not (self.odd.get("thread") and self.odd["thread"].is_alive()):
                paths = [c.execute("PRAGMA database_list").fetchone()[2] for c in (self.conn, self.ai)]
                self.odd["thread"] = threading.Thread(target=self._look_again, args=paths, daemon=True)
                self.odd["thread"].start()
            found = self.odd["found"]
            if self.odd.get("shown") != (found["pool"], now):
                last, was = self.odd.get("now"), (self.odd.get("shown") or (None, None))[1]
                if was and last["pool"].facts is found["pool"].facts:  # only what was written since the last answer
                    files, names = now[1] != was[1], now[2] != was[2]
                else:
                    last, files, names = {"pool": found["pool"]}, True, True
                theirs = people.hidden_files(self.ai) if names else last["theirs"]
                hidden = marks.with_lighter(self.conn, theirs) if names or files else last["hidden"]
                pool = last["pool"].now(self.conn, hidden, files)
                self.odd.update(now={**found, "odd": pool.odd, "theirs": theirs, "hidden": hidden, "pool": pool}, shown=(found["pool"], now))
            return self.odd["now"]

    def _written(self) -> list:
        """Changes when something was written to one of the two databases, or the AI has new scores. SQLite tells a connection only
        about the writes of others, so these never write."""
        now = [self.taste.stamp]
        for name, conn in (("files", self.conn), ("ai", self.ai)):
            if name not in self.odd:
                self.odd[name] = sqlite3.connect(conn.execute("PRAGMA database_list").fetchone()[2], timeout=30, check_same_thread=False)
            now.append(self.odd[name].execute("PRAGMA data_version").fetchone()[0])
        return now

    def _look(self, conn, ai) -> dict:
        faces = childhood.faces(ai)
        odd, first = junk.no_memories(conn, faces)
        papers = {r["path"] for r in ai.execute(
            "SELECT DISTINCT s.path FROM tag t JOIN photo_tag x ON x.tag_id=t.id JOIN seen s ON s.hash=x.hash WHERE x.rejected=0 "
            f"AND lower(t.name) IN ({','.join('?' * len(junk.DOCUMENT_TAGS))})", tuple(junk.DOCUMENT_TAGS))}
        return {"first": first, "papers": papers, "pool": periods.pool(conn, papers, odd, self.taste.of(ai), faces)}

    def _look_again(self, *paths):
        time.sleep(max(0, self.odd["at"] + self.LOOK_AGAIN - time.monotonic()))
        self.moved.catch_up(self.jobs.state["running"])
        conns = []
        try:
            for p in paths:  # only for reading
                conns.append(sqlite3.connect(pathlib.Path(p).as_uri() + "?mode=ro", uri=True, timeout=30))
                conns[-1].row_factory = sqlite3.Row
            with self.watching:
                now = [self.taste.stamp, *(self.odd[n].execute("PRAGMA data_version").fetchone()[0] for n in ("files", "ai"))]
            found = self._look(*conns)
            with self.watching:
                self.odd.update(found=found, version=now)
        except sqlite3.Error:
            pass  # busy or gone: the next time Life opens it is tried again
        finally:
            self.odd["at"] = time.monotonic()
            for c in conns:
                c.close()

    def item(self, q):
        r = self.file_row(q["id"])
        if not r:
            raise LookupError("not found")
        keys = ("id", "name", "path", "size", "kind", "camera", "width", "height", "date_taken", "date_src")
        rough = self.conn.execute(f"SELECT {marks.ROUGH} FROM files WHERE id=?", (r["id"],)).fetchone()[0]
        return {**{k: r[k] for k in keys}, "rough": bool(rough), "exists": os.path.exists(r["path"]), "caption": marks.caption(self.conn, r["id"]),
                "people": people.in_photo(self.ai, r["path"]), "faces": people.faces_in(self.ai, r["path"]), "speech": speech.available(),
                "place": self._place(r["id"]), "editable": r["kind"] == "image" and edits.editable(r["path"])}

    def _place(self, file_id):
        p = places.place(self.conn, file_id)
        return places.label(p["city"] or p["region"], p["country"]) if p and p["country"] else ""

    def search(self, q):
        return self.finder.search(self.conn, self.ai, str(q.get("q", ""))[:300])

    def hints(self, _q):
        """What can be typed into the search box."""
        return {"people": [p["name"] for p in people.persons(self.ai)[:12]] + [p["name"] for p in pets.listing(self.ai)],
                "places": [p["name"].split(",")[0] for p in places.names(self.conn) if p["kind"] == "city"][:10],
                "periods": [p["name"] for p in self.conn.execute("SELECT name FROM periods ORDER BY first_day DESC LIMIT 10")]}

    def map(self, _q):
        return {"points": places.points(self.conn)}

    # ----- tidying up: suggestions only, the user decides
    @staticmethod
    def _read_found():
        """The suggestions from before the app was closed. Files that are different now are left out by suggestions()."""
        try:
            series, kinds, was = json.loads((config.APP_DIR / "suggestions.json").read_text(encoding="utf-8"))
            if not all(isinstance(k["ids"], list) and k["kind"] and k["title"] and "why" in k for k in kinds):
                return None
            for s in series:
                s["best"], s["ids"][0]
                s["reasons"] = {int(i): v for i, v in s["reasons"].items()}
            return series, kinds, {int(i): tuple(v) for i, v in was.items()}
        except (OSError, ValueError, TypeError, AttributeError, LookupError):
            return None

    def _keep_found(self):
        f = config.APP_DIR / "suggestions.json"
        try:
            f.with_suffix(".tmp").write_text(json.dumps(self.found), encoding="utf-8")
            os.replace(f.with_suffix(".tmp"), f)
        except OSError:
            pass  # only looked for again next time

    def find_suggestions(self, _b):
        def fn(c, p, x):
            # taken first: whatever changes while this runs is left out later
            was = {r[0]: tuple(r)[1:] for r in c.execute("SELECT id, path, size, mtime FROM files")}
            self.moved.catch_up()
            ai = store.connect()
            try:
                faces, tags = {}, {}
                for r in ai.execute("SELECT s.path, f.x1, f.y1, f.x2, f.y2, f.score FROM face f JOIN seen s ON s.hash=f.hash WHERE f.rejected=0"):
                    faces.setdefault(r[0], []).append(tuple(r)[1:])
                for r in ai.execute("SELECT s.path, t.name FROM photo_tag x JOIN tag t ON t.id=x.tag_id JOIN seen s ON s.hash=x.hash "
                                    "WHERE x.rejected=0 AND t.kind='thing'"):
                    tags.setdefault(r[0], set()).add(r[1])
            finally:
                ai.close()
            series, kinds = bestshot.find(c, p, x, faces), junk.find(c, tags, p, x)
            ids = {i for s in series for i in s["ids"]} | {i for k in kinds for i in k["ids"]}
            self.found = (series, kinds, {i: was[i] for i in ids if i in was})
            self._keep_found()
            return {"series": len(series), "kinds": len(kinds)}
        return self._start("Looking for photos you may not need", fn)

    def suggestions(self, _q):
        """The last result, without files that changed, moved, or were hidden or marked as favourite since then. The page
        has to load the timeline before this, so that set_aside notices an id that means another file by now."""
        if not self.found:
            return {"ready": False, "series": [], "kinds": []}
        series, kinds, was = self.found
        same, free = set(), set()
        kept = "SELECT key FROM kept_suggestions" if self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='kept_suggestions'").fetchone() else "NULL"
        lighter = {(r["path"], r["size"], r["mtime"]): (r["path"], r["orig_size"], r["orig_mtime"]) for r in self.conn.execute("SELECT * FROM lightened")}
        for r in self.conn.execute(f"SELECT id, path, size, mtime, {marks.HIDDEN} AS hidden, {junk.LOOKED_AFTER} OR {marks.KEY} IN ({kept}) AS kept FROM files"):
            now = r["path"], r["size"], r["mtime"]
            if was.get(r["id"]) in (now, lighter.get(now, now)):
                if not r["hidden"]:
                    same.add(r["id"])
                if not r["kept"]:
                    free.add(r["id"])
        return {"ready": True, "series": [s for s in series if all(i in same for i in s["ids"])],
                "kinds": [{**k, "ids": left} for k in kinds if (left := [i for i in k["ids"] if i in free])]}

    def keep(self, b):
        """Don't suggest these again: a whole series, or single photos of the other kinds. undo: single ones may be suggested again."""
        ids = [r["id"] for r in self._chosen(b)]
        if not b.get("series"):
            (junk.unkeep if b.get("undo") is True else junk.keep)(self.conn, ids)
            return {}
        bestshot.keep(self.conn, ids)
        if self.found:
            series, kinds, was = self.found
            self.found = [s for s in series if not set(ids) >= set(s["ids"])], kinds, was
            self._keep_found()
        return {}

    # ----- edits: always a second file, the original is only read
    def auto_edit(self, b):
        with Image.open(self._chosen(b)[0]["path"]) as img:
            img.draft("RGB", (1200, 1200))
            img.thumbnail((1200, 1200))
            return edits.auto(img)

    def save_edit(self, b):
        r, edit = self._chosen(b)[0], edits.check(b.get("edit"))

        def fn(c, p, x):
            now = c.execute("SELECT path, size, mtime FROM files WHERE id=?", (r["id"],)).fetchone()
            if not now or tuple(now) != (r["path"], r["size"], r["mtime"]) or not unchanged(r):
                raise LookupError("The photo has changed. Open it again.")
            return {"edited": os.path.basename(edits.save_copy(c, self.settings, r["id"], edit))}
        return self._start("Saving the edited photo", fn)

    def say(self, b):
        """A spoken caption as text. The page puts it into the caption field."""
        return {"text": speech.text_of(base64.b64decode(b["voice"], validate=True))}

    def _backup_state(self):
        s, c = self.settings, self.conn
        last = db.get_meta(c, "last_backup")
        out = {"target": s.backup_target, "last": float(last) if last else None, "drives": [], "layout": "", "uncovered": []}
        if not s.phone_targets:
            ok, msg = backup.target_ready(s)
            return {**out, "ready": ok, "message": msg, "missing": backup.missing_sources(s), "layout": backup.layout_problem(s) if ok else "",
                    "uncovered": backup.uncovered_roots(s)}
        there, disks = os.path.isdir(s.organized_root), drives.state(c, s)
        ok = there and any(d["ready"] for d in disks)
        return {**out, "target": "", "drives": disks, "ready": ok, "missing": [] if there else [s.organized_root],
                "message": "" if ok else "Connect one of the drives." if there else f"Folder not found: {s.organized_root}",
                "uncovered": [f"{n:,} {'file' if n == 1 else 'files'} in {folder}" for folder, n in drives.uncovered(c, s)]}

    def care(self, _q):
        c = self.conn
        one = lambda sql: c.execute(sql).fetchone()[0]
        return {
            "backup": self._backup_state(),
            "files": one("SELECT COUNT(*) FROM files WHERE kind IN ('image','video')"),
            "undated": one("SELECT COUNT(*) FROM files WHERE kind IN ('image','video') AND (date_src IS NULL OR date_src='mtime')"),
            "quarantine": one("SELECT COUNT(*) FROM quarantine WHERE state='in'"),
            "ops": [dict(r) for r in c.execute("SELECT id, ts, kind, summary, undoable, undone FROM ops ORDER BY id DESC LIMIT 30")],
        }

    # ----- people (ai.db is read with plain SQLite here; no AI libraries are loaded)
    @property
    def ai(self):
        if not hasattr(self.local, "ai"):
            self.local.ai = store.connect()
        if not self.local.ai.in_transaction:  # it would wait for itself
            self.moved.catch_up(self.jobs.state["running"])
        return self.local.ai

    def people(self, q):
        c, best, show, have = self.ai, people.best_faces(self.ai), min(max(int(q.get("show") or 24), 1), 2000), self._pictures()

        def card(p):
            return {**p, "face": best.get(p["id"])}
        total = self.conn.execute("SELECT COUNT(*) FROM files WHERE kind='image'").fetchone()[0]
        # Once it has learned who is who, only groups that look like somebody with a name are asked about, and large ones
        guess, learned = learn.guesses(c), "version" in learn.state(c)
        groups = [{**g, "guess": guess.get(g["cluster"])} for g in people.clusters(c, limit=2000, min_size=4, later=False)]
        ask = sorted((g for g in groups if not learned or g["guess"] or g["size"] >= 20), key=lambda g: not g["guess"])
        rest = [g for g in groups if g not in ask]
        return {"people": [{**card(p), "also": people.also_called(c, p["id"])} for p in people.persons(c)], "hidden": [card(p) for p in people.persons(c, hidden=True)],
                **{k: [card(p) for p in people.persons(c, kind=k)] for k in people.LABELS},
                "groups": ask[:show], "all_groups": len(ask), "rest": rest[:200], "learned": learned, "photos": total,
                "later": people.clusters(c, limit=200, min_size=4, later=True), "top": None if show == 1 else circles.top(c),  # 1: only the names are needed
                "scanned": c.execute("SELECT COUNT(*) FROM seen").fetchone()[0],
                "questions": learn.count(c, None, have), "same": len(learn.same(c, 50)), "found": learn.state(c).get("found"),
                "sides": 0 if show == 1 else len(sides.waiting(c, have)),
                "behind": learn.behind(c),
                "faces": c.execute("SELECT COUNT(*) FROM face WHERE rejected=0").fetchone()[0]}

    def person(self, q):
        """Library ids of the photos a person is in."""
        p = self.ai.execute("SELECT id, name, hidden, kind FROM person WHERE id=?", (int(q["id"]),)).fetchone()
        if not p:
            raise LookupError("That person is not there any more")
        want = set(people.person_paths(self.ai, p["id"]))
        return {"id": p["id"], "name": p["name"], "also": people.also_called(self.ai, p["id"]), "hidden": bool(p["hidden"]), "kind": p["kind"],
                "questions": learn.count(self.ai, p["id"], self._pictures()), "files": [r["id"] for r in self.conn.execute("SELECT id, path FROM files WHERE kind='image'") if r["path"] in want]}

    def group(self, q):
        """Faces of an unnamed group, or of a person."""
        if q.get("person"):
            n = self.ai.execute("SELECT COUNT(*) FROM face WHERE person_id=? AND rejected=0", (int(q["person"]),)).fetchone()[0]
            return {"faces": people.person_faces(self.ai, int(q["person"]), 300), "size": n}
        n = self.ai.execute("SELECT COUNT(*) FROM face WHERE cluster=? AND person_id IS NULL AND rejected=0", (int(q["cluster"]),)).fetchone()[0]
        return {"faces": people.cluster_faces(self.ai, int(q["cluster"])), "size": n}

    # ----- learning from what is said about faces
    def learn(self, _b):
        """Takes some seconds. Not a job: it touches no photos, and a job can keep the others waiting for hours."""
        if not self.learning.acquire(blocking=False):
            return {"busy": True}
        try:
            undo, self.learned = [], {"at": 0, "text": ""}

            def keep(save):
                out, n = self.said.run(self.ai, save)
                undo.append(n)
                return out
            r = learn.learn(self.ai, keep, lambda c: think.apart(c, lambda at, text: self.learned.update(at=at, text=text)))
            return {**r, "undo": undo[0]} if r else {"little": True}
        finally:
            self.learning.release()

    def learn_state(self, _q):
        return {"running": self.learning.locked(), **self.learned}

    def questions(self, q):
        """Is this them? With the photo each face is from, and where in it the face is. With side: who
        are the faces seen from the side?"""
        side = bool(q.get("side"))
        rows = sides.questions(self.ai, self._pictures(), rest=bool(q.get("rest"))) if side else learn.questions(self.ai, int(q["person"]) if q.get("person") else None, 40, self._pictures())
        for r in rows:
            r["photo"] = self._photo_of(r["face"])
            if r["photo"]:
                r["photo"] |= self._about(r["photo"], r["face"])
        return {"questions": rows, "rest": len(sides.waiting(self.ai, self._pictures(), rest=True)) if side and not q.get("rest") else 0, "same": [] if side or q.get("person") else learn.same(self.ai)}

    def _about(self, photo, face) -> dict:
        """What helps to remember a photo: the section of life or the trip it belongs to, where it was, and who is named in it."""
        day, at = photo["day"], places.place(self.conn, photo["id"])
        part = day and self.conn.execute("SELECT name FROM periods WHERE first_day<=? AND (last_day IS NULL OR last_day>=?) ORDER BY kind='chapter', first_day DESC LIMIT 1",
                                         (day, day)).fetchone()
        also = self.ai.execute("SELECT DISTINCT p.name FROM face f JOIN person p ON p.id=f.person_id WHERE f.hash=(SELECT hash FROM face WHERE id=?1) AND f.id<>?1 AND f.rejected=0 "
                               "AND p.hidden=0 AND p.kind='' AND p.name NOT GLOB 'Forgot [0-9]*' ORDER BY f.x1", (face,)).fetchall()
        return {"part": part["name"] if part else "", "place": places.label(at["city"] or at["region"], at["country"]) if at else "", "also": [r["name"] for r in also]}

    def _photo_of(self, face: int):
        """The photo a face is from and where in it the face is, or None if the library does not have it any more."""
        for s in self.ai.execute("SELECT s.path, f.x1, f.y1, f.x2, f.y2 FROM face f JOIN seen s ON s.hash=f.hash WHERE f.id=?", (int(face),)).fetchall():
            f = self.conn.execute("SELECT * FROM files WHERE path=?", (s["path"],)).fetchone()
            if f:
                return {"id": f["id"], "v": file_version(f), "at": [s[k] for k in ("x1", "y1", "x2", "y2")], "day": (f["date_taken"] or "")[:10] if f["date_src"] not in (None, "mtime") else ""}
        return None

    def face_photo(self, q):
        return {"photo": self._photo_of(int(q["face"]))}

    def _pictures(self) -> set:
        return {r["path"] for r in self.conn.execute("SELECT path FROM files WHERE kind='image'")}

    def answer(self, b):
        return learn.answer(self.ai, int(b["face"]), int(b["person"]), b.get("yes") is True)

    def undo_answer(self, b):
        learn.undo_answer(self.ai, b)
        return {}

    def same_person(self, b):
        """Two people are one: b becomes a. Or they are not, and are not asked about again."""
        a, c = int(b["a"]), int(b["b"])
        if b.get("yes") is not True:
            return {"score": learn.not_same(self.ai, a, c)}
        return {"joined": learn.join(self.ai, a, c)}

    def undo_same(self, b):
        if b.get("joined") is None:
            learn.undo_not_same(self.ai, int(b["a"]), int(b["b"]), float(b["score"]))
        else:
            learn.undo_join(self.ai, int(b["joined"]))
        return {}

    @undoable
    def move_faces(self, b):
        """Faces of a person, or the photos they are in, belong to somebody else."""
        pid = int(b["id"])
        if b.get("faces") is not None:
            faces = self._faces(b["faces"])
        else:
            paths = [r["path"] for r in self._chosen(b)]
            faces = [f["id"] for p in paths for f in self.ai.execute(
                "SELECT f.id FROM face f JOIN seen s ON s.hash=f.hash WHERE s.path=? AND f.person_id=? AND f.rejected=0", (p, pid))]
        return people.move(self.ai, pid, faces, str(b.get("name") or ""), str(b.get("label") or ""))

    @undoable
    def take_out(self, b):
        return {"faces": people.take_out(self.ai, int(b["id"]), self._faces(b.get("faces")))}

    @staticmethod
    def _faces(ids):
        if not isinstance(ids, list):
            raise ValueError("Faces must be a list")
        return [int(i) for i in ids]

    @undoable
    def name_group(self, b):
        name = str(b.get("name") or "").strip()
        if not name:
            raise ValueError("Type a name first")
        pid, n = people.name_group(self.ai, int(b["cluster"]), name, self._faces(b.get("without") or []))
        who = self.ai.execute("SELECT name FROM person WHERE id=?", (pid,)).fetchone()
        return {"faces": n, "name": who["name"]}

    @undoable
    def this_is(self, b):
        """Who one face in a photo is: a name, a label, or hide them."""
        return people.this_is(self.ai, int(b["face"]), None if b.get("hide") is True else str(b.get("name") or ""), str(b.get("label") or ""))

    def mark_face(self, b):
        """A face the user drew a square around ("at"), for the same questions as any other. Nothing is saved until it has a name."""
        r = self._chosen(b)[0]
        if r["kind"] != "image" or not unchanged(r):
            raise LookupError("The photo has changed. Open it again.")
        face = byhand.add(self.ai, r["path"], r["size"], r["mtime"], b.get("at"))
        if face.get("new"):
            byhand.look_later(face["id"], r["path"], b["at"])
        return {"face": face}

    @undoable
    def unmark_face(self, b):
        byhand.remove(self.ai, int(b["face"]))
        return {}

    def family(self, _q):
        return family.tree(self.ai)

    def family_add(self, b):
        person = b.get("person")
        return family.add(self.ai, int(b["to"]), str(b.get("role")), str(b.get("name") or ""), None if person is None else int(person),
                          None if b.get("other") is None else int(b["other"]))

    def family_share(self, b):
        return family.share(self.ai, int(b["id"]), int(b["other"]))

    def family_unlink(self, b):
        return family.unlink(self.ai, int(b["a"]), int(b["b"]), str(b.get("kind")))

    def family_me(self, b):
        return family.set_me(self.ai, int(b["id"]))

    def family_off(self, b):
        return family.take_off(self.ai, int(b["id"]))

    def family_start(self, b):
        return family.start(self.ai, int(b["me"]), self._faces(b.get("parents") or []), self._faces(b.get("siblings") or []))

    def family_name(self, b):
        return family.name(self.ai, int(b["id"]), str(b.get("name") or ""))

    def family_undo(self, b):
        family.undo(self.ai, int(b["change"]))
        return {}

    @undoable
    def label_group(self, b):
        return {"id": people.label_group(self.ai, int(b["cluster"]), str(b.get("label") or ""))}

    @undoable
    def ask_again(self, b):
        who = b.get("people")
        if not isinstance(who, list) or not all(isinstance(p, dict) for p in who):
            raise ValueError("People must be a list")
        return people.ask_again(self.ai, [(int(p["id"]), str(p.get("name"))) for p in who])

    @undoable
    def hide_group(self, b):
        return {"id": people.hide_cluster(self.ai, int(b["cluster"]))}

    @undoable
    def hide_person(self, b):
        people.set_hidden(self.ai, int(b["id"]), bool(b.get("hidden", True)))
        return {}

    @undoable
    def person_join(self, b):
        """Two people are one, the user says: id becomes `into`, or the other way round if only id has a real name. If they are in
        a photo together nothing is done until "sure"."""
        a, c = int(b["id"]), int(b["into"])
        who = {r["id"]: r for r in self.ai.execute("SELECT id, name, kind, hidden FROM person WHERE id IN (?,?)", (a, c))}
        if len(who) < 2 or any(r["hidden"] for r in who.values()):
            raise ValueError("People have changed. Open People again")
        if people.real_name(who[a]) and not people.real_name(who[c]):
            a, c = c, a
        n = self.ai.execute("SELECT COUNT(DISTINCT f.hash) FROM face f JOIN face g ON g.hash=f.hash WHERE f.person_id=? AND g.person_id=? "
                            "AND f.rejected=0 AND g.rejected=0", (a, c)).fetchone()[0]
        if n and b.get("sure") is not True:
            return {"together": n}
        people.merge_persons(self.ai, a, c)
        return {"id": c, "name": who[c]["name"]}

    @undoable
    def ask_later(self, b):
        people.ask_later(self.ai, b.get("cluster") and int(b["cluster"]), b.get("face") and int(b["face"]), b.get("on") is not False)
        return {}

    @undoable
    def strangers(self, b):
        """The user knows none of these faces in a photo."""
        return {"faces": people.strangers(self.ai, self._faces(b.get("faces")))}

    @undoable
    def split_group(self, b):
        return {"cluster": people.split_group(self.ai, int(b["cluster"]), self._faces(b.get("faces")))}

    def people_undo(self, b):
        self.said.undo(self.ai, int(b["n"]))
        return {}

    # ----- circles: friends who belong together
    def friends(self, q):
        return {"circles": circles.listing(self.ai), "ideas": [] if q.get("short") else circles.suggest(self.ai)}

    def circle(self, q):
        """A circle with the library ids of its photos."""
        c = circles.circle(self.ai, int(q["id"]))
        paths = {r["path"]: r["hash"] for r in self.ai.execute("SELECT path, hash FROM seen") if r["hash"] in c["all"]}
        files = [(r["id"], paths[r["path"]]) for r in self.conn.execute("SELECT id, path FROM files WHERE kind='image'") if r["path"] in paths]
        return {**c, "together": [i for i, x in files if x in c["together"]], "all": [i for i, _ in files]}

    @undoable
    def circle_make(self, b):
        return {"id": circles.make(self.ai, str(b.get("name") or ""), self._faces(b.get("ids") or []))}

    @undoable
    def circle_add(self, b):
        return {"ids": circles.add(self.ai, int(b["id"]), self._faces(b.get("ids") or []), str(b.get("name") or ""))}

    @undoable
    def circle_out(self, b):
        circles.take_out(self.ai, int(b["id"]), int(b["person"]))
        return {}

    @undoable
    def circle_rename(self, b):
        circles.rename(self.ai, int(b["id"]), str(b.get("name") or ""))
        return {}

    @undoable
    def circle_remove(self, b):
        circles.remove(self.ai, int(b["id"]))
        return {}

    @undoable
    def circle_merge(self, b):
        circles.merge(self.ai, int(b["id"]), int(b["into"]))
        return {"id": int(b["into"])}

    @undoable
    def circle_no(self, b):
        circles.refuse(self.ai, self._faces(b.get("ids")))
        return {}

    # ----- pets: pictures of somebody without a human face. The user says which, the app only sorts
    def pets(self, _q):
        files, out = pets.Files(self.conn, self.ai), []
        for p in pets.listing(self.ai):
            yes = pets.mine(self.ai, p["id"])
            found = files.find(yes, pictures=True)
            cover = next(iter(found.get(p["cover"]) or [i for h in reversed(yes) for i in found[h]]), None)
            r = self.file_row(cover) if cover else None
            out.append({"id": p["id"], "name": p["name"], "kind": p["kind"], "photos": len({i for ids in files.find(yes).values() for i in ids}),
                        "cover": r and {"id": r["id"], "v": file_version(r)}})
        return {"pets": out}

    def pet(self, q):
        """Library ids of its photos, and of those the user said no to."""
        p = pets.get(self.ai, int(q["id"]))
        return {"id": p["id"], "name": p["name"], "kind": p["kind"], "files": pets.photos(self.conn, self.ai, p["id"]),
                "no": pets.photos(self.conn, self.ai, p["id"], False), "auto": pets.photos(self.conn, self.ai, p["id"], "auto")}

    def pet_add(self, b):
        return {"id": pets.add(self.ai, str(b.get("name") or ""), str(b.get("kind") or ""))}

    def pet_edit(self, b):
        pets.edit(self.ai, int(b["id"]), str(b.get("name") or ""), str(b.get("kind") or ""))
        return {}

    def pet_remove(self, b):
        pets.remove(self.ai, int(b["id"]))
        return {}

    def pet_restore(self, b):
        pets.restore(self.ai, int(b["id"]))
        return {}

    def pet_more(self, b):
        """Pictures to ask about. skip: the ids this page has shown already."""
        r = self.pet_finder.more(self.conn, self.ai, int(b["id"]), min(max(int(b.get("limit") or 24), 1), 200), self._faces(b.get("skip") or []))
        return {**{k: r[k] for k in ("state", "likely", "left")}, "photos": [{"id": i, "v": file_version(f)} for i in r["ids"] if (f := self.file_row(i))]}

    def pet_say(self, b):
        """yes: true, false, or null to take an answer back."""
        yes = b.get("yes")
        if yes not in (True, False, None):
            raise ValueError("Say yes or no")
        pets.get(self.ai, int(b["id"]))
        ids = [r["id"] for r in self._chosen(b)]
        return {"ids": ids, "undo": pets.answer(self.ai, int(b["id"]), pets.Files(self.conn, self.ai).read(ids), yes)}

    def pet_undo(self, b):
        return {"back": pets.undo_answer(self.ai, b["undo"])}

    def pet_cover(self, b):
        """The round picture of a pet. Returns the one before, as it can be given back in "hash"."""
        h = b.get("hash") if "hash" in b else pets.Files(self.conn, self.ai).read([self._chosen(b)[0]["id"]])[0]
        return {"was": pets.set_cover(self.ai, int(b["id"]), h and str(h))}

    @undoable
    def rename_person(self, b):
        """A new name, or the name of someone who is already there: then both become one person. also: their other names."""
        pid, name = int(b["id"]), str(b.get("name") or "").strip()
        was = self.ai.execute("SELECT name FROM person WHERE id=?", (pid,)).fetchone()
        name, *more = [name] if was and was["name"] == name else people.read_name(self.ai, name, pid) or [""]
        if not name:
            raise ValueError("Type a name first")
        also = b.get("also")
        if also is not None and not isinstance(also, list):
            raise ValueError("Other names must be a list")
        names = (people.also_called(self.ai, pid) if also is None else also) + more
        other = self.ai.execute("SELECT id FROM person WHERE lower(name)=lower(?) AND id<>?", (name, pid)).fetchone()
        if other:  # only the main name: a shared nickname does not make two people one
            people.set_also_called(self.ai, pid, names)
            people.merge_persons(self.ai, pid, other["id"])
            return {"id": other["id"]}
        people.rename_person(self.ai, pid, name)
        people.set_also_called(self.ai, pid, names)
        return {"id": pid}

    def job(self, q):
        if q.get("short"):
            return self.short.state
        return self.jobs.state

    # ----- actions
    def bar_size(self, b):
        """How large the page drew the three buttons of the window, in real pixels."""
        size = b.get("width"), b.get("height")
        if not all(type(n) is int and 0 < n < 2000 for n in size):
            raise ValueError("Not a size")
        if self.place:
            self.place(size)
        return {}

    def save_period(self, b):
        return {"id": periods.save(self.conn, b.get("name"), b.get("first_day"), b.get("last_day"),
                                   b.get("kind") or "chapter", b.get("id"))}

    def remove_period(self, b):
        periods.remove(self.conn, int(b["id"]))
        return {}

    def cover(self, b):
        periods.set_cover(self.conn, int(b["period"]), None if b.get("file") is None else self._pictured(b))
        return {}

    # ----- the pictures of a period on Life
    def _pictured(self, b) -> int:
        """The file of a picture on Life. Ids can be given out again after a scan, so the page also says which version it shows."""
        r = self.file_row(b["file"])
        if r is None or b.get("v") is not None and file_version(r) != b["v"]:
            raise LookupError("The library has changed. Try again.")
        return r["id"]

    def wall(self, q):
        """Other pictures for one period. not: the ids there are now."""
        now = self._for_life()
        got = periods.listing(self.conn, pool=now["pool"], only=int(q["id"]), avoid=[int(i) for i in q.get("not", "").split(",") if i], own=self._own(now["first"]))
        if not got:
            raise LookupError("That period no longer exists")
        return {k: v for k, v in self._covered(got[0]).items() if k in ("cover", "v", "fixed", "pics", "spare")}

    def wall_hide(self, b):
        """Don't show this picture on Life. shown: what is there now without it. Returns what else could come in later."""
        file, pid = self._pictured(b), int(b["period"])
        key = wall.leave_out(self.conn, file)
        fixed = self.conn.execute("SELECT 1 FROM periods WHERE id=? AND cover=?", (pid, file)).fetchone() is not None
        if fixed:
            periods.set_cover(self.conn, pid, None)
        p, shown = self.conn.execute("SELECT * FROM periods WHERE id=?", (pid,)).fetchone(), [int(i) for i in b.get("shown") or []]
        now = self._for_life()
        more = now["pool"].choose(p["name"], p["first_day"], p["last_day"], n=len(shown) + wall.SPARE, keep=shown, own=self._own(now["first"])(p)) if p else []
        return {"undo": {"key": key, "fixed": fixed}, "spare": self._with_version(more)}

    def wall_show(self, b):
        """Takes wall_hide back. undo: what it returned."""
        key, fixed = b["undo"]["key"], b["undo"]["fixed"]
        if fixed and not (key and wall.is_still(self.conn, b["file"], key)):
            self._pictured(b)  # all of it or nothing
        if key:
            wall.bring_back(self.conn, key)
        if fixed:
            periods.set_cover(self.conn, int(b["period"]), int(b["file"]))
        return {}

    def mark(self, b):
        rows = self._chosen(b)
        marks.mark(self.conn, [r["id"] for r in rows], **{k: b[k] for k in ("favorite", "hidden") if k in b})
        return {"count": len(rows), "ids": [r["id"] for r in rows]}

    def set_date(self, b):
        """Corrects the date in the library only. Without a date, the original one comes back."""
        ids = [r["id"] for r in self._chosen(b)]
        if b.get("date"):
            n = marks.set_date(self.conn, ids, b["date"], bool(b.get("shift")))
            return {"count": n, "left": len(set(b["ids"])) - n}
        return self._start("Reading original dates", lambda c, p, x: scanner.original_dates(c, ids, self.settings, p, x))

    # ----- childhood: old prints get a rough date, in the library only
    def childhood(self, q):
        born = childhood.birth(self.conn)
        return {**self.young.find(self.conn, self.ai, bool(q.get("more"))), "born": born and born.isoformat(), "ages": childhood.ages(born)}

    def set_birth(self, b):
        childhood.set_birth(self.conn, b.get("date"))
        return {}

    def date_childhood(self, b):
        """{"age": number in childhood.AGES} or {"year"}."""
        ids = [r["id"] for r in self._chosen(b)]
        day = childhood.day_for(childhood.birth(self.conn), b.get("age"), b.get("year"))
        was, now = marks.set_rough(self.conn, ids, day.isoformat())
        return {"count": len(ids), "ids": ids, "year": day.year, "period": periods.at(self.conn, day.isoformat()),
                "undo": self._keep_undo(("date", was, now))}

    def not_childhood(self, b):
        ids = [r["id"] for r in self._chosen(b)]
        return {"count": len(ids), "undo": self._keep_undo(("leave", childhood.leave_out(self.conn, ids)))}

    def _keep_undo(self, what):
        token = secrets.token_hex(8)
        self.redated = {**dict(list(self.redated.items())[-49:]), token: what}
        return token

    def undo_childhood(self, b):
        what = self.redated.get(b.get("undo"))
        if not what:
            raise LookupError("This can't be undone any more")
        n = marks.put_back(self.conn, *what[1:]) if what[0] == "date" else childhood.bring_back(self.conn, what[1])
        if n or what[0] != "date":
            self.redated.pop(b["undo"], None)
        return {"count": n, "of": len(what[1])}

    def set_aside(self, b):
        """suggested: from the tidy-up pages. "kind": single photos, chosen on the page of blurry ones, documents and so on. Otherwise
        near-identical ones, and the page has said that one of each series stays."""
        rows, asked, single = self._chosen(b), {int(i) for i in b["ids"]}, b.get("suggested") == "kind"
        series, _, was = self.found if b.get("suggested") and self.found else ([], [], {})
        if single:  # one that changed since doesn't hold up the others
            rows = [r for r in rows if self._same(was.get(r["id"]), r)]
            if not rows:
                raise LookupError("The library has changed since these suggestions were made. Look again.")
        chosen = {r["id"]: (r["path"], r["size"], r["mtime"]) for r in rows}

        def check(c):  # ids from the tidy-up pages must still be the files the suggestion was about
            if not all(self._same(was.get(r["id"]), r, c) for r in rows):
                raise LookupError("The library has changed since these suggestions were made. Look again.")
            for s in series:  # what is said to stay has to be there
                rest = [i for i in s["ids"] if i not in asked]
                if rest and len(rest) < len(s["ids"]) and not any((r := self.file_row(i, c)) and self._same(was.get(i), r, c) and unchanged(r) for i in rest):
                    raise LookupError("The photo that should stay is not there any more. Look for new photos first.")
        if b.get("suggested") and not single:
            check(self.conn)

        def fn(c, p, x):  # it may have waited for a long job: everything is looked at again
            if b.get("suggested") and not single:
                check(c)
            now = [r for i, w in chosen.items() if (r := self.file_row(i, c)) is not None and self._same(w, r, c)]
            items = [(r["path"], None) for r in now if unchanged(r)]
            res = quarantine.quarantine_files(c, self.settings, items, "chosen by you", "Set aside by you", p, x)
            res["skipped"] += len(asked) - len(items)
            return res
        return self._start_short("Setting aside", fn)

    def copy_to(self, b):
        paths = [r["path"] for r in self._chosen(b)]
        folder = self.pick_folder()
        if not folder:
            return {"cancelled": True}
        asked = len(set(b["ids"]))  # with those that are gone or changed, so that the page says it if one is missing
        return self._start("Copying", lambda c, p, x: {**export.copy_to(paths, folder, p, x), "asked": asked})

    def reveal(self, b):
        r = self.file_row(b["id"])
        if not r or r["kind"] not in ("image", "video") or not os.path.exists(r["path"]):
            raise LookupError("That file is not there any more")
        if b.get("open"):
            os.startfile(r["path"])  # noqa: S606 - a photo or video from the library, in its default app
        else:
            import subprocess
            subprocess.Popen(["explorer", "/select,", os.path.normpath(r["path"])])
        return {}

    def _start(self, title, fn):
        if not self.jobs.start(title, fn):
            raise ValueError("Something else is still running")
        return {}

    def _start_short(self, title, fn):
        """What the user does is never refused because something long is running: it waits for its turn."""
        def run(*a):
            try:
                return fn(*a)
            finally:
                self.moved.soon()  # a long job may be going on
        if not self.short.start(title, run, wait=86400):
            raise ValueError("Something else is still running")
        return {}

    def _rescan(self, c, p, x):
        lighten.settle(c, self.settings)  # first put right what a crash left half done
        return scanner.scan(self.settings, p, x, conn=c)

    def scan(self, _b):
        # Settings are read when the job really starts, not when it was asked for.
        def fn(c, p, x):
            r = self._rescan(c, p, x)
            try:
                places.update(c, p, x)
            except InterruptedError:
                raise
            except Exception:  # the photos are in the library already, only the map misses the new ones
                r = {**r, "places_failed": True}
            return r
        return self._start("Looking for new photos", fn)

    def backup(self, b):
        """If a large part would go to the archive, the result only has a question. The page asks it and sends `yes` back."""
        yes = b.get("yes") if isinstance(b.get("yes"), dict) else None
        return self._start("Backing up", lambda c, p, x: drives.run(c, self.settings, p, x, yes, [str(ai_paths.AI_DB)]))

    # ----- phone
    def phone(self, _q):
        s, seen, off = self.settings, self.on_phone, self.off_phone
        out = {**phone.status(s), "folders": s.phone_folders, "targets": phone.targets(s), "waiting": phone.waiting(self.conn), "new": None, "clear": None}
        if seen and seen["phone"] == out["phone"]:
            groups = [{"kind": k, "title": junk.KINDS[k][0], "files": len(g), "bytes": sum(i["size"] for i in g)}
                      for k in junk.KINDS if (g := [i for i in seen["items"] if i["suggest"] == k])]
            out["new"] = {**{k: seen[k] for k in ("files", "bytes", "unsure", "only_light", "known", "left", "complete", "pc")}, "groups": groups,
                          "videos": sum(i["kind"] == "video" for i in seen["items"]),
                          "fits": seen["pc"]["fits"] and all(t["fits"] is not False for t in seen["targets"])}
        if off and off["phone"] == out["phone"]:
            out["clear"] = {"list": off["list"], "complete": off["complete"] and not off["odd"], "files": off["files"], "kept": off["kept"], "choices": [{"days": d, "two": two, "files": len(g), "bytes": sum(i["size"] for i in g)}
                            for two in (True, False) for d in (0, 30, 180) if (g := self._to_clear(d, two))
                            and (two or len(g) > len(self._to_clear(d, True)))]}
        return out

    def _offer(self, found):
        self.off_phone = {**found, "list": secrets.token_hex(8)}

    def _to_clear(self, days, two):
        old = time.time() - days * 86400
        return [i for i in self.off_phone["items"] if (days == 0 or i["mtime"] < old) and (not two or i["disks"] > 1)]

    def add_drive(self, _b):
        folder = self.pick_folder()
        if not folder:
            return {"cancelled": True}
        s = self.settings
        phone.add_target(s, folder)
        s.save()
        return {}

    def phone_look(self, b):
        def fn(c, p, x):
            s = self.settings
            self.on_phone = self.off_phone = None
            self._rescan(c, p, x)
            self.on_phone = phone.look(c, s, phone.connect(s, b.get("phone")), p, x)
            return {"phone_new": self.on_phone["files"]}
        return self._start("Looking at the phone", fn)

    def phone_copy(self, b):
        """Everything from the last look except the kinds to leave out. Then finds out what could be cleared from the phone."""
        seen, leave = self.on_phone, set(b.get("leave") or ())
        if not seen:
            raise ValueError("Look at the phone first")

        def fn(c, p, x):
            s = self.settings
            device = phone.connect(s, seen["phone"])
            self._rescan(c, p, x)  # somebody may have moved files since the look
            out = [i["id"] for i in seen["items"] if i["suggest"] in leave]
            if out:
                phone.leave_out(c, out)
            self.on_phone = None
            r = phone.run_on(c, s, device, [i["id"] for i in seen["items"] if i["suggest"] not in leave], bool(b.get("partly")), p, x)
            if r["status"] == "ok":
                with contextlib.suppress(phone.PhoneError):  # unplugged right after the last file: everything was copied
                    self._offer(phone.clearable(c, s, device, p, x))
            return {"phone_copied": r["copied"], "bytes": r["bytes"], "after": r["after"], "only_here": r["only_here"],
                    "left": len(r["skipped"]), "why": r["skipped"][0][1] if r["skipped"] else "", "status": r["status"],
                    "drives": [f"{d['name'] or d['path']}: {d['problem']}" for d in r["drives"] if d["problem"]]}
        return self._start("Copying from the phone", fn)

    def phone_clearable(self, b):
        def fn(c, p, x):
            s = self.settings
            self._offer(phone.clearable(c, s, phone.connect(s, b.get("phone")), p, x))
            return {"phone_clearable": self.off_phone["files"]}
        return self._start("Looking for safely stored photos", fn)

    def phone_clear(self, b):
        """Only after the user confirmed exactly this choice: the number shown has to be the number removed."""
        off, two = self.off_phone, b.get("two") is True
        chosen = self._to_clear(int(b["days"]), two) if off and off["list"] == b.get("list") else []
        if not chosen or len(chosen) != b.get("files"):
            raise LookupError("The list has changed. Look again")

        def fn(c, p, x):
            s = self.settings
            self.off_phone = None
            r = phone.clear(c, s, phone.connect(s, off["phone"]), [i["id"] for i in chosen], 2 if two else 1, True, p, x)
            return {"phone_cleared": r["cleared"], "bytes": r["bytes"], "left": len(r["kept"]),
                    "why": r["kept"][0][1] if r["kept"] else "", "status": r["status"]}
        return self._start("Clearing the phone", fn)

    def catch_up(self, _b):
        return self._start("Copying originals to the drives", lambda c, p, x: {"caught_up": phone.catch_up(c, self.settings, p, x)["files"]})

    # ----- lighter copies: only for files whose original is on another drive
    def light(self, _q):
        drives = self.conn.execute("SELECT COUNT(*) n, COALESCE(SUM(size), 0) bytes FROM originals").fetchone()
        plan = self.originals and {k: {x: y for x, y in g.items() if x != "ids"} for k, g in self.originals.items()}
        return {**lighten.summary(self.conn), "known": drives["n"], "known_bytes": drives["bytes"], "plan": plan}

    def find_originals(self, b):
        folder = None if b.get("again") else self.pick_folder()
        if not folder and not b.get("again"):
            return {"cancelled": True}

        def fn(c, p, x):
            r = lighten.index_originals(c, folder, p, x) if folder else {}
            self.originals = lighten.plan(c, self.settings, p, x)
            return {"originals": self.originals["ready"]["files"], "unreadable": r.get("unreadable", 0)}
        return self._start("Looking for originals", fn)

    def lighten(self, _b):
        if not self.originals or not self.originals["ready"]["ids"]:
            raise ValueError("Look for originals first")

        def fn(c, p, x):
            ai = store.connect()
            try:
                r = lighten.run(c, self.settings, p, x, self.originals["ready"]["ids"], ai)
            finally:
                ai.close()
            self.originals = None
            r["left"] = len(r["skipped"])
            r["skipped"] = [[os.path.basename(f), why] for f, why in r["skipped"][:20]]
            return r
        return self._start("Making lighter copies", fn)

    def undo(self, b):
        op = int(b["id"])

        def fn(c, p, x):
            s = self.settings
            r = lighten.undo(c, s, op, p, x)
            if r.get("error"):
                raise ValueError(r["error"])
            scanner.index_paths(r.pop("paths"), s, c)
            c.commit()
            return r
        return (self._start_short if b.get("short") else self._start)("Undoing", fn)

    def classic(self, _b):
        """Open the older window for the tools that are not here yet."""
        import subprocess
        import sys
        args = [sys.executable, "--classic"] if getattr(sys, "frozen", False) else \
            [sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(STATIC))), "run.pyw"), "--classic"]
        subprocess.Popen(args)
        return {}

    def warm_previews(self, stop):
        """Build missing previews in the background, newest first, so scrolling never has to wait for them."""
        from concurrent.futures import ThreadPoolExecutor
        there = thumbs.made()  # asking for each of them alone took seconds after every start
        rows = [r for r in self.conn.execute("SELECT name, path, size, mtime, kind FROM files WHERE kind IN ('image','video') ORDER BY date_taken DESC")
                if os.path.basename(thumbs.cache_path(r)) not in there]

        def one(r):
            while (self.jobs.state["running"] or self.short.state["running"]) and not stop.is_set():
                stop.wait(0.5)  # a job may want to move files; don't hold them open
            if not stop.is_set():
                thumbs.get(r)
        with ThreadPoolExecutor(3) as pool:
            for _ in pool.map(one, rows):
                pass

    def notes(self, _q):
        return {"notes": [{**n, "files": len(n["files"]), "voice": any(f.startswith("voice") for f in n["files"])}
                          for n in feedback.listing()]}

    def send_note(self, b):
        pictures = [base64.b64decode(p, validate=True) for p in b.get("pictures") or []]
        voice = base64.b64decode(b["voice"], validate=True) if b.get("voice") else None
        about = None
        if b.get("about"):
            r = self._chosen(b["about"])[0]
            about = {k: r[k] for k in ("path", "date_taken", "date_src", "camera", "size", "mtime")}
        return {"id": feedback.save(b.get("text"), b.get("page") or "", __version__, pictures, voice, about)}

    def caption(self, b):
        return {"caption": marks.set_caption(self.conn, self._chosen(b)[0]["id"], b.get("text"))}

    def remove_note(self, b):
        feedback.remove(b.get("id"))
        return {}

    def cancel(self, b):
        (self.short if b.get("short") else self.jobs).cancel.set()
        return {}


GET = {"timeline", "pets", "pet", "periods", "item", "care", "job", "people", "person", "group", "notes", "search", "hints", "map", "suggestions", "light", "phone", "family", "friends", "circle", "questions", "face_photo", "picks", "childhood", "wall", "learn_state"}
POST = {"pet_add", "pet_edit", "pet_remove", "pet_restore", "pet_more", "pet_say", "pet_undo", "pet_cover",
        "save_period", "remove_period", "cover", "wall_hide", "wall_show", "reveal", "scan", "backup", "undo", "cancel", "classic",
        "name_group", "this_is", "mark_face", "unmark_face", "label_group", "ask_again", "take_out", "move_faces", "learn", "answer", "undo_answer", "same_person", "undo_same", "hide_group", "hide_person", "rename_person",
        "person_join", "ask_later", "strangers", "split_group", "people_undo", "circle_make", "circle_add", "circle_out", "circle_rename", "circle_remove", "circle_merge", "circle_no", "send_note", "remove_note",
        "mark", "set_date", "set_aside", "copy_to", "caption", "find_suggestions", "keep", "auto_edit",
        "save_edit", "say", "save_picks", "bar_size", "follow", "find_originals", "lighten",
        "family_add", "family_share", "family_unlink", "family_me", "family_off", "family_start", "family_name", "family_undo",
        "add_drive", "phone_look", "phone_copy", "phone_clearable", "phone_clear", "catch_up",
        "set_birth", "date_childhood", "not_childhood", "undo_childhood"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    wbufsize, disable_nagle_algorithm = 1 << 16, True  # head and body in one go, or a small picture waits for the receipt of its head
    app: App = None

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="application/json", headers=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, separators=(",", ":")).encode(), headers=[("Cache-Control", "no-store")])

    def _allowed(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return False
        c = SimpleCookie(self.headers.get("Cookie") or "").get("pv")
        return bool(c) and secrets.compare_digest(c.value.encode(), self.app.token.encode())

    def do_GET(self):
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/" and self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}" \
                and secrets.compare_digest(q.get("t", "").encode(), self.app.token.encode()):
            return self._send(303, headers=[("Location", "/index.html"), ("Set-Cookie",
                              f"pv={self.app.token}; HttpOnly; SameSite=Strict; Path=/")])
        if not self._allowed():
            return self._send(403)
        parts = url.path.strip("/").split("/")
        try:
            if parts[0] == "api" and len(parts) == 2 and parts[1] in GET:
                return self._send(200, self.app.answer_to(parts[1], q), headers=[("Cache-Control", "no-store")])
            if parts[0] in ("thumb", "file") and len(parts) == 2:
                row = self.app.file_row(parts[1])
                if row and parts[0] == "thumb":
                    p = thumbs.get(row, q.get("s", ""))
                    if p:
                        with open(p, "rb") as f:
                            keep = q.get("v") == str(file_version(row))
                            return self._send(200, f.read(), "image/webp",
                                              [("Cache-Control", "max-age=604800" if keep else "no-store")])
                elif row and row["kind"] in ("image", "video") and os.path.isfile(row["path"]):
                    return self._file(row["path"])
                return self._send(404)
            if parts[0] == "face" and len(parts) == 2:
                crop = ai_paths.FACE_CROPS / f"{int(parts[1])}.jpg"
                if not crop.is_file():
                    return self._send(404)
                return self._send(200, crop.read_bytes(), "image/jpeg", [("Cache-Control", "max-age=604800")])
            if parts == ["outline"]:  # land and borders for the map
                return self._send(200, places.outline(), "application/json", [("Content-Encoding", "gzip"), ("Cache-Control", "max-age=604800")])
            name = parts[0] or "index.html"
            ext = os.path.splitext(name)[1]
            if len(parts) == 1 and re.fullmatch(r"[a-z]+\.(html|css|js)", name) and os.path.isfile(os.path.join(STATIC, name)):
                with open(os.path.join(STATIC, name), "rb") as f:
                    body = f.read()
                if name == "index.html" and self.app.bar:  # this page is also the title bar of its window
                    body = body.replace(b"<html ", b'<html class="window" ', 1)
                return self._send(200, body, TYPES[ext], [("Cache-Control", "no-cache")])
            self._send(404)
        except (LookupError, ValueError) as e:
            self._json({"error": str(e)}, 404)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except OSError as e:
            self._json({"error": str(e)}, 500)

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if size > (MAX_FEEDBACK if self.path in ("/api/send_note", "/api/say") and self._allowed() else MAX_BODY):
            self.close_connection = True
            return self._send(413)
        raw = self.rfile.read(size)
        # A JSON content type cannot be sent by a plain form on another site.
        if not self._allowed() or self.headers.get("Content-Type") != "application/json":
            return self._send(403)
        name = urlsplit(self.path).path.removeprefix("/api/")
        if name not in POST:
            return self._send(404)
        try:
            body = json.loads(raw or b"{}")
            self._json(getattr(self.app, name)(body))
        except sqlite3.OperationalError:
            self._json({"error": "Photo Vault is busy. Try again in a moment."}, 503)
        except (LookupError, ValueError, TypeError, OSError, RuntimeError, sqlite3.Error) as e:
            self._json({"error": str(e)}, 400)

    def _file(self, path):
        """Original file with range support, so videos can be scrubbed."""
        size = os.path.getsize(path)
        first, last, code = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if m and (m[1] or m[2]):
            if m[1]:
                first, last = int(m[1]), min(int(m[2]) if m[2] else size - 1, size - 1)
            else:
                first = max(0, size - int(m[2]))
            if first > last:
                return self._send(416, headers=[("Content-Range", f"bytes */{size}")])
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(last - first + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("X-Content-Type-Options", "nosniff")
        if code == 206:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(first)
            left = last - first + 1
            while left > 0:
                b = f.read(min(1 << 18, left))
                if not b:
                    self.close_connection = True
                    break
                self.wfile.write(b)
                left -= len(b)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def handle_error(self, request, client_address):
        pass  # the window closed a request half way (fast scrolling); nothing to report


def serve():
    """Start the server on a free port. Returns (server, app, url)."""
    app = App()
    srv = Server(("127.0.0.1", 0), type("BoundHandler", (Handler,), {"app": app}))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, app, f"http://127.0.0.1:{srv.server_port}/?t={app.token}"


if __name__ == "__main__":  # python -m photovault.web.server  -> open the printed address in a browser
    _srv, _app, _url = serve()
    print(_url, flush=True)
    while True:
        time.sleep(3600)
