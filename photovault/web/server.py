"""Local HTTP server for the interface.

Safety: binds to 127.0.0.1 only, needs a random per-launch token, checks the Host header (so another web page
cannot reach it), and only ever serves files that are in the library index, addressed by id and never by path."""
import base64
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
import time
import zlib
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .. import __version__
from ..core import backup, config, db, export, feedback, joblock, journal, marks, periods, quarantine, scanner
from ..ai import paths as ai_paths
from ..ai import people, store
from . import thumbs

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
        self.state = {"running": False, "title": "", "done": 0, "total": 0, "text": "", "error": "", "result": None}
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

    def start(self, title, fn) -> bool:
        with self.lock:
            if self.state["running"] or self.closed:
                return False
            self.cancel = threading.Event()
            self.state = {"running": True, "title": title, "done": 0, "total": 0, "text": "", "error": "", "result": None}
            self.thread = threading.Thread(target=self._run, args=(fn,), daemon=True)
            self.thread.start()
        return True

    def _progress(self, done, total, text=""):
        self.state.update(done=done, total=total, text=text)

    def _run(self, fn):
        result, error = None, ""
        try:
            with joblock.hold():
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


class App:
    """What the pages can ask for. Every method gets its own connection for the current thread."""

    def __init__(self):
        self.seen = ("", {})  # what the page was last given: its version, and id -> (path, size, modified time)
        self.pick_folder = lambda: None  # the window puts its folder dialog here
        self.token = secrets.token_urlsafe(24)
        self.jobs = Jobs()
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

    def file_row(self, file_id):
        return self.conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()

    # ----- reads
    def timeline(self, _q):
        """The whole library as compact columns, newest first; undated files last."""
        cams, cam_ids = [], {}
        ids, days, kinds, cam, fav, hid, ver, seen = [], [], [], [], [], [], [], {}
        for r in self.conn.execute("SELECT files.id, path, date_taken, date_src, kind, camera, size, mtime, m.favorite, m.hidden "
                                   f"FROM files LEFT JOIN marks m ON m.key={marks.KEY} WHERE kind IN ('image','video') "
                                   "ORDER BY (date_src IS NULL OR date_src='mtime'), date_taken DESC, files.id DESC"):
            ids.append(r["id"])
            seen[r["id"]] = (r["path"], r["size"], r["mtime"])
            ver.append(file_version(r))
            fav.append(r["favorite"] or 0)
            hid.append(r["hidden"] or 0)
            days.append(r["date_taken"][:10] if r["date_taken"] and r["date_src"] not in (None, "mtime") else "")
            kinds.append(1 if r["kind"] == "video" else 0)
            c = r["camera"] or ""
            if c not in cam_ids:
                cam_ids[c] = len(cams)
                cams.append(c)
            cam.append(cam_ids[c])
        version = secrets.token_hex(8)
        self.seen = (version, seen)
        return {"id": ids, "day": days, "video": kinds, "camera": cam, "cameras": cams, "favorite": fav, "hidden": hid,
                "v": ver, "version": version}

    def _chosen(self, b):
        """Rows of the photos the user picked. Ids can be given out again after a scan, so the page also sends which
        version of the library it was showing, and each id must still be the same file."""
        version, seen = self.seen
        ids = b.get("ids")
        if not isinstance(ids, list) or not ids:
            raise ValueError("Select something first")
        rows = [self.file_row(i) for i in dict.fromkeys(int(i) for i in ids)]
        if b.get("lib") != version or any(r is None or seen.get(r["id"]) != (r["path"], r["size"], r["mtime"]) for r in rows):
            raise LookupError("The library has changed. Select again.")
        return rows

    def periods(self, _q):
        """Life as periods, plus this day in earlier years. Covers carry their file version for the preview address."""
        def cover(x):
            r = self.file_row(x["cover"]) if x["cover"] else None
            return {**x, "v": file_version(r) if r else None}
        return {"periods": [cover(p) for p in periods.listing(self.conn)],
                "today": [cover(d) for d in periods.on_this_day(self.conn, without=people.hidden_paths(self.ai))]}

    def item(self, q):
        r = self.file_row(q["id"])
        if not r:
            raise LookupError("not found")
        keys = ("id", "name", "path", "size", "kind", "camera", "width", "height", "date_taken", "date_src")
        return {**{k: r[k] for k in keys}, "exists": os.path.exists(r["path"]), "caption": marks.caption(self.conn, r["id"]),
                "people": people.in_photo(self.ai, r["path"])}

    def care(self, _q):
        s, c = self.settings, self.conn
        ok, msg = backup.target_ready(s)
        one = lambda sql: c.execute(sql).fetchone()[0]
        last = db.get_meta(c, "last_backup")
        return {
            "backup": {"ready": ok, "message": msg, "target": s.backup_target, "last": float(last) if last else None,
                       "missing": backup.missing_sources(s), "uncovered": backup.uncovered_roots(s)},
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
        return self.local.ai

    def people(self, _q):
        c = self.ai

        def card(p):
            return {**p, "face": next(iter(people.person_faces(c, p["id"], 1)), None)}
        total = self.conn.execute("SELECT COUNT(*) FROM files WHERE kind='image'").fetchone()[0]
        return {"people": [card(p) for p in people.persons(c)], "hidden": [card(p) for p in people.persons(c, hidden=True)],
                "groups": people.clusters(c, limit=20, min_size=4), "photos": total,
                "scanned": c.execute("SELECT COUNT(*) FROM seen").fetchone()[0],
                "faces": c.execute("SELECT COUNT(*) FROM face WHERE rejected=0").fetchone()[0]}

    def person(self, q):
        """Library ids of the photos a person is in."""
        p = self.ai.execute("SELECT id, name, hidden FROM person WHERE id=?", (int(q["id"]),)).fetchone()
        if not p:
            raise LookupError("That person is not there any more")
        want = set(people.person_paths(self.ai, p["id"]))
        return {"id": p["id"], "name": p["name"], "hidden": bool(p["hidden"]),
                "files": [r["id"] for r in self.conn.execute("SELECT id, path FROM files WHERE kind='image'") if r["path"] in want]}

    def name_group(self, b):
        name = str(b.get("name") or "").strip()
        if not name:
            raise ValueError("Type a name first")
        return {"faces": people.name_cluster(self.ai, int(b["cluster"]), name)}

    def hide_group(self, b):
        return {"id": people.hide_cluster(self.ai, int(b["cluster"]))}

    def hide_person(self, b):
        people.set_hidden(self.ai, int(b["id"]), bool(b.get("hidden", True)))
        return {}

    def rename_person(self, b):
        """A new name, or the name of someone who is already there: then both become one person."""
        pid, name = int(b["id"]), str(b.get("name") or "").strip()
        if not name:
            raise ValueError("Type a name first")
        other = self.ai.execute("SELECT id FROM person WHERE lower(name)=lower(?) AND id<>?", (name, pid)).fetchone()
        if other:
            people.merge_persons(self.ai, pid, other["id"])
            return {"id": other["id"]}
        people.rename_person(self.ai, pid, name)
        return {"id": pid}

    def job(self, _q):
        return self.jobs.state

    # ----- actions
    def save_period(self, b):
        return {"id": periods.save(self.conn, b.get("name"), b.get("first_day"), b.get("last_day"),
                                   b.get("kind") or "chapter", b.get("id"))}

    def remove_period(self, b):
        periods.remove(self.conn, int(b["id"]))
        return {}

    def cover(self, b):
        periods.set_cover(self.conn, int(b["period"]), int(b["file"]))
        return {}

    def mark(self, b):
        rows = self._chosen(b)
        marks.mark(self.conn, [r["id"] for r in rows], **{k: b[k] for k in ("favorite", "hidden") if k in b})
        return {"count": len(rows)}

    def set_date(self, b):
        """Corrects the date in the library only. Without a date, the original one comes back."""
        ids = [r["id"] for r in self._chosen(b)]
        if b.get("date"):
            n = marks.set_date(self.conn, ids, b["date"], bool(b.get("shift")))
            return {"count": n, "left": len(ids) - n}
        return self._start("Reading original dates", lambda c, p, x: scanner.original_dates(c, ids, self.settings, p, x))

    def set_aside(self, b):
        rows = self._chosen(b)

        def fn(c, p, x):
            items = [(r["path"], None) for r in rows if unchanged(r)]
            res = quarantine.quarantine_files(c, self.settings, items, "chosen by you", "Set aside by you", p, x)
            res["skipped"] += len(rows) - len(items)
            return res
        return self._start("Setting aside", fn)

    def copy_to(self, b):
        paths = [r["path"] for r in self._chosen(b)]
        folder = self.pick_folder()
        if not folder:
            return {"cancelled": True}
        return self._start("Copying", lambda c, p, x: export.copy_to(paths, folder, p, x))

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

    def scan(self, _b):
        # Settings are read when the job really starts, not when it was asked for.
        return self._start("Looking for new photos", lambda c, p, x: scanner.scan(self.settings, p, x, conn=c))

    def backup(self, _b):
        return self._start("Backing up", lambda c, p, x: backup.run(c, self.settings, p, x))

    def undo(self, b):
        op = int(b["id"])

        def fn(c, p, x):
            s = self.settings
            r = journal.undo(c, op, s.library_roots, [s.quarantine_dir], p, x)
            if r.get("error"):
                raise ValueError(r["error"])
            scanner.index_paths(r.pop("paths"), s, c)
            c.commit()
            return r
        return self._start("Undoing", fn)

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
        rows = self.conn.execute("SELECT name, path, size, mtime, kind FROM files WHERE kind IN ('image','video') "
                                 "ORDER BY date_taken DESC").fetchall()

        def one(r):
            while self.jobs.state["running"] and not stop.is_set():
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

    def cancel(self, _b):
        self.jobs.cancel.set()
        return {}


GET = {"timeline", "periods", "item", "care", "job", "people", "person", "notes"}
POST = {"save_period", "remove_period", "cover", "reveal", "scan", "backup", "undo", "cancel", "classic",
        "name_group", "hide_group", "hide_person", "rename_person", "send_note", "remove_note",
        "mark", "set_date", "set_aside", "copy_to", "caption"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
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
                return self._json(getattr(self.app, parts[1])(q))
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
            name = parts[0] or "index.html"
            ext = os.path.splitext(name)[1]
            if len(parts) == 1 and re.fullmatch(r"[a-z]+\.(html|css|js)", name) and os.path.isfile(os.path.join(STATIC, name)):
                with open(os.path.join(STATIC, name), "rb") as f:
                    return self._send(200, f.read(), TYPES[ext], [("Cache-Control", "no-cache")])
            self._send(404)
        except (LookupError, ValueError) as e:
            self._json({"error": str(e)}, 404)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except OSError as e:
            self._json({"error": str(e)}, 500)

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if size > (MAX_FEEDBACK if self.path == "/api/send_note" and self._allowed() else MAX_BODY):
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
        except (LookupError, ValueError, TypeError, OSError) as e:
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
