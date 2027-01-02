"""Lighter copies for the library on this PC: an original is swapped for a smaller version once its exact content was found
on another physical disk. That drive is only ever read.

One file at a time, and at every moment a complete file is in the library or one step away from it:
    1. the lighter version is made in the staging folder (inside the quarantine folder). This is the slow part and touches
       nothing of the user's, so it runs ahead for the next few files, see _Ahead
    2. the original is compared byte for byte with the copy on the drive
    3. marks and other notes are copied for the lighter file, so a hidden photo is hidden from its first moment on
    4. the original moves into quarantine, the lighter file into its place, both as journaled moves of one operation
settle() repairs whatever a crash left between two steps. It and everything else here that moves files must run as a job
(core/joblock.py), never twice at the same time."""
import collections
import contextlib
import errno
import functools
import os
import queue
import re
import shutil
import sqlite3
import threading
import time

from . import backup, config, dates, db, hashing, joblock, journal, lighter, marks, originals, places, scanner
from .edits import _patient
from .originals import key_of, stat_of, volume_of

STAGE = "_Lighter"  # staging folder inside the quarantine folder
REASON = "lighter copy in its place"
RESERVE = 300 << 20  # free space that always stays
# Made at the same time, and how many may be in work or wait for their swap: enough to get over the comparison of a long video,
# few enough that not much is made again after the user wanted something in between.
VIDEOS, VIDEOS_AHEAD = 6, 8  # two of them encode (lighter._CHIP), the others are played to the end, which takes 2-3 times as long
PHOTOS, PHOTOS_AHEAD = 6, 18  # leaves most of the processor to the user
SKIP_DIRS = {backup.ARCHIVE.lower(), backup.DB_DIR.lower(), "$recycle.bin", "system volume information"}
# These say something about the PC and not about the file, so they are not remembered
_PASSING = {"ffmpeg is not installed", "can't be read", "could not be made smaller (MemoryError)"}
# These are certain from the file alone. Any other reason may come from several being made at once, so that file gets a second
# try on its own before it is believed.
_CERTAIN = {"kind of file", "not a JPEG", "unusual colours", "has a rating, keywords or other notes", "no single video track",
            "has extra tracks", "HDR video", "already small", "would save too little", "ffmpeg is not installed"}

# In the database, so that it also holds when a file is moved back by code that knows nothing about lighter copies.
# Made new before every job here, so a changed definition arrives in every index.
_MARKS = "favorite, hidden, trusted, date, caption"
_SYNC = f"""BEGIN
    INSERT INTO marks(key, {_MARKS})
    SELECT DISTINCT was, NEW.favorite, NEW.hidden, NEW.trusted, NEW.date, NEW.caption FROM lightened WHERE key=NEW.key AND was<>key
        AND NOT EXISTS (SELECT 1 FROM files WHERE files.size=lightened.orig_size AND {marks.KEY}=lightened.was)
    ON CONFLICT(key) DO UPDATE SET favorite=excluded.favorite, hidden=excluded.hidden, trusted=excluded.trusted,
        date=excluded.date, caption=excluded.caption;
END;"""
TRIGGERS = "".join(f"DROP TRIGGER IF EXISTS lightened_{x};\n" for x in (
    "mark_new", "mark_set", "original_gone", "out_new", "out_moved")) + f"""
-- What is marked on the lighter copy also counts for its original: a photo hidden later must not reappear after an undo.
-- But not while another full copy of the photo is in the library, which has the same key and its own life.
CREATE TRIGGER lightened_mark_new AFTER INSERT ON marks
WHEN EXISTS (SELECT 1 FROM lightened WHERE key=NEW.key) {_SYNC}
CREATE TRIGGER lightened_mark_set AFTER UPDATE ON marks
WHEN EXISTS (SELECT 1 FROM lightened WHERE key=NEW.key) {_SYNC}
-- Once the original has left the quarantine, undo must not take the lighter copy out of the library.
CREATE TRIGGER lightened_original_gone AFTER UPDATE OF state ON quarantine WHEN NEW.state IN ('emptied', 'restored')
BEGIN
    DELETE FROM moves WHERE (op_id, src) IN (SELECT op_id, stage FROM lightened WHERE qpath=NEW.qpath AND state IN ('moving', 'in'));
    -- The original is back: with another copy around, the marks were not passed on so far. In doubt it is hidden. Only this
    -- once: if it is set aside and brought back some day, what was decided about it in the meantime counts.
    INSERT INTO marks(key, {_MARKS}) SELECT l.was, {", ".join("m." + x for x in _MARKS.split(", "))}
    FROM lightened l JOIN marks m ON m.key=l.key WHERE l.qpath=NEW.qpath AND NEW.state='restored' AND l.state IN ('moving', 'in') AND l.was<>l.key
    ON CONFLICT(key) DO UPDATE SET favorite=MAX(favorite, excluded.favorite), hidden=MAX(hidden, excluded.hidden),
        trusted=MAX(trusted, excluded.trusted), date=COALESCE(excluded.date, date), caption=COALESCE(excluded.caption, caption);
    INSERT OR IGNORE INTO rough_dates(key, date) SELECT l.was, r.date FROM lightened l JOIN rough_dates r ON r.key=l.key
    WHERE l.qpath=NEW.qpath AND NEW.state='restored' AND l.state IN ('moving', 'in') AND l.was<>l.key;
    UPDATE lightened SET state=CASE NEW.state WHEN 'emptied' THEN 'emptied' ELSE 'undone' END
    WHERE qpath=NEW.qpath AND state IN ('moving', 'in');
END;
-- A lighter copy that was taken out again is not part of the library.
CREATE TRIGGER lightened_out_new AFTER INSERT ON files WHEN EXISTS (SELECT 1 FROM lightened WHERE stage=NEW.path)
BEGIN DELETE FROM files WHERE path=NEW.path; END;
CREATE TRIGGER lightened_out_moved AFTER UPDATE OF path ON files WHEN EXISTS (SELECT 1 FROM lightened WHERE stage=NEW.path)
BEGIN DELETE FROM files WHERE path=NEW.path; END;
"""


class _Skip(Exception):
    """This file stays as it is for now. The text says why."""


class _Stop(Exception):
    """Going on makes no sense. The text says why."""


def _noop(*a):
    pass


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError


def _full(e) -> bool:
    return isinstance(e, OSError) and (e.errno == errno.ENOSPC or getattr(e, "winerror", None) in (39, 112))


# ---------- originals on external drives ----------
def index_originals(conn, folder, progress=_noop, cancel=None) -> dict:
    """Remember the content of all photos and videos in a folder on an external drive. Only new or changed files are read.
    Can be stopped at any time and goes on from there. Recycle Bin and backup archive don't count: they get emptied."""
    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        raise RuntimeError(f"Folder not found: {folder}")
    volume, t0 = volume_of(folder), time.time()
    found, unreadable = {}, []
    for dp, dns, fns in os.walk(folder, onerror=lambda e: unreadable.append(str(e))):
        _check(cancel)
        dns[:] = [d for d in dns if d.lower() not in SKIP_DIRS and not os.path.isjunction(os.path.join(dp, d))]
        for n in fns:
            p = os.path.join(dp, n)
            if config.kind_of(os.path.splitext(n)[1]) not in ("image", "video") or os.path.islink(p):
                continue
            try:
                st = os.stat(p)
            except OSError as e:
                unreadable.append(str(e))
                continue
            if st.st_size:
                found[os.path.splitdrive(p)[1]] = (p, st.st_size, st.st_mtime)
        progress(0, 0, f"Listing files... {len(found):,}")
    known = {r["rel"]: r for r in conn.execute("SELECT * FROM originals WHERE volume=?", (volume,))}
    todo, moved = [], []
    for rel, (p, size, mtime) in found.items():
        old = known.get(rel)
        if not old or (old["size"], old["mtime"]) != (size, mtime):
            todo.append((rel, p, size, mtime))
        elif old["path"] != p:  # the drive has another letter today
            moved.append((p, volume, rel))
    conn.executemany("UPDATE originals SET path=? WHERE volume=? AND rel=?", moved)
    total, done, new = sum(x[2] for x in todo), 0, 0
    try:
        for i, (rel, p, size, mtime) in enumerate(todo, 1):
            _check(cancel)
            try:
                h = hashing.full_hash(p, cancel)
                conn.execute("INSERT OR REPLACE INTO originals(volume, rel, path, size, mtime, hash) VALUES (?,?,?,?,?,?)",
                             (volume, rel, p, size, mtime, h))
                new += 1
            except OSError as e:
                if not os.path.isdir(folder):
                    raise RuntimeError("The drive was disconnected. What was read so far is remembered.") from e
                unreadable.append(str(e))
            done += size
            if i % 50 == 0 or i == len(todo) or size > 100 << 20:
                conn.commit()
                progress(done >> 20, max(1, total >> 20), f"Reading originals {i:,}/{len(todo):,}")
    finally:
        conn.commit()
    gone = []
    if not unreadable and os.path.isdir(folder):  # otherwise a file may only be out of reach
        inside = os.path.splitdrive(folder)[1].rstrip("\\/") + os.sep
        gone = [(volume, rel) for rel in known if rel.startswith(inside) and rel not in found]
        conn.executemany("DELETE FROM originals WHERE volume=? AND rel=?", gone)
        conn.commit()
    return {"files": len(found), "bytes": sum(x[1] for x in found.values()), "new": new, "gone": len(gone),
            "unreadable": unreadable[:200], "seconds": round(time.time() - t0, 1)}


# ---------- what can be done ----------
def plan(conn, settings, progress=_noop, cancel=None, ids=None) -> dict:
    """Sort the library's photos and videos (or just `ids`). Each group has "files" and "bytes":
        ready     a known original on a drive; also "ids", and "away": how many of those drives are not connected now
        without   no known original on another physical disk, they stay as they are
        keep      can't be made smaller; also "why": {reason: files}
        lighter   lighter copies already
        missing   not there right now
    Reads the files that have no hash yet and could have an original, which can take long the first time."""
    out = {k: {"files": 0, "bytes": 0} for k in ("ready", "without", "keep", "lighter", "missing")}
    out["ready"].update(ids=[], away=0)
    why = collections.Counter()
    sizes = {r[0] for r in conn.execute("SELECT DISTINCT size FROM originals")}
    kept = {r["hash"]: r["why"] for r in conn.execute("SELECT hash, why FROM lighten_kept")}
    light = {r[0] for r in conn.execute("SELECT key FROM lightened")}
    disks = {}
    rows = conn.execute(f"SELECT id, path, ext, size, hash, {marks.KEY} AS key FROM files "
                        "WHERE kind IN ('image','video') AND size>0 ORDER BY path").fetchall()
    if ids is not None:
        ids = {int(i) for i in ids}
        rows = [r for r in rows if r["id"] in ids]

    def disk(path):
        folder = os.path.dirname(path)
        if folder not in disks:
            disks[folder] = originals.disk_of(folder)
        return disks[folder]

    @functools.cache
    def connected(root):
        return os.path.exists(root)

    def there(d):
        return connected(os.path.splitdrive(d)[0] + os.sep)

    def elsewhere(path, d):
        return there(d) and None not in (disk(path), disk(d)) and disk(path) != disk(d)

    def group(r):
        if r["key"] in light:
            return "lighter"
        if r["ext"] not in originals.KINDS:
            why["kind of file"] += 1
            return "keep"
        if r["size"] not in sizes:
            return "without"
        h = r["hash"]
        try:
            if not h:
                h = hashing.full_hash(r["path"], cancel)
                conn.execute("UPDATE files SET hash=? WHERE id=?", (h, r["id"]))
        except OSError:
            return "missing"
        drives = originals.candidates(conn, settings, r["size"], h)
        away = not any(map(there, drives))
        if not drives or not away and not any(elsewhere(r["path"], d) for d in drives):
            return "without"
        if h in kept:
            why[kept[h]] += 1
            return "keep"
        out["ready"]["away"] += away
        out["ready"]["ids"].append(r["id"])
        return "ready"

    try:
        for i, r in enumerate(rows, 1):
            _check(cancel)
            g = out[group(r)]
            g["files"] += 1
            g["bytes"] += r["size"]
            if i % 100 == 0:
                conn.commit()
                progress(i, len(rows), f"Looking for originals {i:,}/{len(rows):,}")
    finally:
        conn.commit()
    out["keep"]["why"] = dict(why)
    return out


def try_again(conn) -> int:
    """Forget which files could not be made smaller, e.g. after a new graphics driver."""
    n = conn.execute("DELETE FROM lighten_kept").rowcount
    conn.commit()
    return n


def stands_for(conn, settings, path, size, h, source, cancel=None) -> str | None:
    """Path of the lighter copy in the library that was made from this file outside the library (content hash h) - only if the
    same file could be read just now from another disk than the file's own, and not from the folder `source`."""
    for r in conn.execute(f"""SELECT DISTINCT files.path, files.size, files.mtime FROM files
                              JOIN lightened l ON l.key={marks.KEY} AND l.size=files.size WHERE l.orig_hash=?""", (h,)).fetchall():
        st = stat_of(r["path"])
        if st and st.st_size == r["size"] and abs(st.st_mtime - r["mtime"]) < 1 and not originals.inside(r["path"], [source]):
            return r["path"] if originals.proof(conn, settings, path, size, h, cancel, [source])[0] else None
    return None


def summary(conn) -> dict:
    """files: lighter copies in the library now, saved: bytes they are smaller than their originals. waiting: bytes of
    originals still in quarantine (waiting_files); only once they are emptied from there the space is really free."""
    a = conn.execute(f"""SELECT COUNT(*), COALESCE(SUM(l.orig_size - files.size), 0) FROM files
                         JOIN (SELECT key, MAX(orig_size) AS orig_size FROM lightened GROUP BY key) l ON l.key={marks.KEY}""").fetchone()
    b = conn.execute("SELECT COUNT(*), COALESCE(SUM(orig_size), 0) FROM lightened WHERE state='in' "
                     "AND qpath IN (SELECT qpath FROM quarantine WHERE state='in')").fetchone()
    return {"files": a[0], "saved": a[1], "waiting_files": b[0], "waiting": b[1],
            "kept": conn.execute("SELECT COUNT(*) FROM lighten_kept").fetchone()[0]}


# ---------- notes about a file ----------
def _own_key(conn, stage, st, was, hash_, path) -> str:
    """Give the lighter file the original's time and return its key. If a different file has this key already, the time moves
    by two seconds (every disk can store that), otherwise the two would share their marks."""
    size = os.path.getsize(stage)
    for later in (0, 2, 4, 6, 8):
        os.utime(stage, ns=(st.st_atime_ns, st.st_mtime_ns + later * 10**9))
        key = key_of(os.stat(stage))
        twin = conn.execute("SELECT 1 FROM lightened WHERE key=? AND was=? AND hash=?", (key, was, hash_)).fetchone()
        if twin or not conn.execute(f"""SELECT 1 FROM marks WHERE key=? UNION ALL SELECT 1 FROM lightened WHERE key=? UNION ALL
                                        SELECT 1 FROM files WHERE size=? AND {marks.KEY}=? AND path<>?""",
                                    (key, key, size, key, path)).fetchone():
            return key
    raise _Skip("other files have the same size and time")


def link_ai(conn, ai) -> int:
    """Faces, names and tags belong to a content hash, and `seen` says which hash a path has. Point the paths of lighter
    copies to the hash of their original: then all of it stays, and the AI does not look at them again. Call it before an
    AI run too, because files may have been moved since. After an undo nothing is needed. Returns how many were linked."""
    n = 0
    for r in conn.execute(f"""SELECT files.path, files.size, files.mtime, l.orig_hash FROM files
                              JOIN lightened l ON l.key={marks.KEY} GROUP BY files.id""").fetchall():
        old = ai.execute("SELECT size, mtime, hash FROM seen WHERE path=?", (r["path"],)).fetchone()
        if (old and tuple(old) == (r["size"], r["mtime"], r["orig_hash"])) or \
                not ai.execute("SELECT 1 FROM embedding WHERE hash=?", (r["orig_hash"],)).fetchone():
            continue
        ai.execute("INSERT OR REPLACE INTO seen(path, size, mtime, hash) VALUES (?,?,?,?)",
                   (r["path"], r["size"], r["mtime"], r["orig_hash"]))
        n += 1
    ai.commit()
    return n


# ---------- the swap ----------
def _drop(path) -> None:
    """Delete one of our own staging files that never was in the library."""
    with contextlib.suppress(FileNotFoundError):
        _patient(os.remove, path)


def _forget(conn, r) -> None:
    """The original is in its place and the lighter copy never was: take back every note about the swap."""
    conn.execute("DELETE FROM moves WHERE op_id=? AND (src=? OR dst=?)", (r["op_id"], r["stage"], r["qpath"]))
    if not os.path.exists(r["qpath"]):
        conn.execute("DELETE FROM quarantine WHERE qpath=?", (r["qpath"],))
    conn.execute("DELETE FROM lightened WHERE id=?", (r["id"],))
    if not conn.execute(f"""SELECT 1 FROM lightened WHERE key=? UNION ALL SELECT 1 FROM files WHERE size=? AND {marks.KEY}=?""",
                        (r["key"], r["size"], r["key"])).fetchone():
        for t in originals.note_tables(conn):
            conn.execute(f"DELETE FROM {t} WHERE key=?", (r["key"],))
    conn.commit()


def _finish(conn, settings, r) -> None:
    """The lighter copy is in its place: update the index. The row stays the same one and keeps its date."""
    st = os.stat(r["path"])
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")  # nobody can mark anything until this is done
    if conn.execute(f"SELECT 1 FROM files WHERE path=? AND {marks.KEY}=?", (r["path"], r["was"])).fetchone():
        originals.copy_notes(conn, r["was"], r["key"])  # again: the user may have marked it since the swap began
    if not conn.execute("UPDATE files SET size=?, mtime=?, hash=? WHERE path=?",
                        (st.st_size, st.st_mtime, r["hash"], r["path"])).rowcount:
        scanner.index_paths([r["path"]], settings, conn)
    conn.execute("UPDATE lightened SET state='in' WHERE id=? AND state='moving'", (r["id"],))
    conn.commit()


class _Stopper:
    """Like `cancel`, but also set while somebody waits for this job: the file is started again after they are done."""

    def __init__(self, cancel):
        self.cancel, self.next, self.asked = cancel, 0., False

    def is_set(self) -> bool:
        if self.cancel is not None and self.cancel.is_set():
            return True
        if time.monotonic() >= self.next:  # asked for every piece of a file
            self.asked, self.next = joblock.wanted(), time.monotonic() + .2
        return self.asked


def _sources(conn, settings, row) -> tuple:
    """(what the file is like now, its originals on other disks that are there), if it can be swapped at this moment."""
    path, size = row["path"], row["size"]
    st = os.stat(path)
    if os.path.islink(path) or st.st_size != size or key_of(st) != row["key"]:
        raise _Skip("changed since the last look for new photos")
    drives = [d for d in originals.candidates(conn, settings, size, row["hash"]) if (s := stat_of(d)) and s.st_size == size]
    if not drives:
        raise _Skip("the drive with the original is not connected")
    if not any(originals.apart(path, d) for d in drives):
        raise _Skip("the other copy is not certain to be on another disk")
    return st, drives


def _room(path, folder, size, others=0) -> bool:
    """Is there enough free space to swap this file, while the files being made ahead can grow by `others` bytes?"""
    need = size if volume_of(folder) == volume_of(path) else 2 * size
    return all(shutil.disk_usage(d).free >= n + others + RESERVE for d, n in ((folder, need), (os.path.dirname(path), size)))


class _Made:
    """The lighter version of one file, made by another thread. That thread only reads the file and writes `stage`; it knows
    nothing of the database. Also the `cancel` of its own work."""

    def __init__(self, fid, video, cancel, path=None, size=0, stage=None):
        self.fid, self.video, self.cancel, self.path, self.size, self.stage = fid, video, cancel, path, size, stage
        self.was = self.why = self.error = self.hash = None
        self.stopped, self.done = False, threading.Event()

    def is_set(self) -> bool:
        return self.stopped or self.cancel is not None and self.cancel.is_set()

    def make(self) -> None:
        try:
            _check(self)
            st = os.stat(self.path)
            self.was = st.st_size, st.st_mtime_ns  # before anything is read
            self.why = lighter.shrink(self.path, self.stage, self, still_only=True)
            if not self.why:
                self.hash = hashing.full_hash(self.stage, self)  # it may wait for minutes now, see _swap()
        except BaseException as e:  # whatever it was: it is tried again on its own, and then it counts
            self.error = e

    def take(self, path, st) -> str | None:
        """Hand over the staged file if it can be used for the file as it is now. From then on it belongs to the caller."""
        if self.error or self.path != path or self.was != (st.st_size, st.st_mtime_ns) or self.why and self.why not in _CERTAIN:
            return None
        stage, self.stage = self.stage, None
        return stage

    def drop(self) -> None:
        """Only once `done`. A staged file that was handed over is not ours any more."""
        if self.stage:
            with contextlib.suppress(OSError):  # only one try, somebody may be waiting: else settle() does it
                os.remove(self.stage)
            self.stage = None


class _Ahead:
    """Makes the lighter versions of the next few files while another file is swapped. Everything here except _Made.make() runs
    on the thread of the job. Photos and videos are two queues, because they need different parts of the PC."""

    def __init__(self, conn, settings, op, todo, cancel):
        self.conn, self.settings, self.cancel = conn, settings, cancel
        self.folder = os.path.join(settings.quarantine_dir, STAGE, str(op))
        ext = dict(conn.execute("SELECT id, ext FROM files").fetchall())
        self.left = {True: collections.deque(), False: collections.deque()}  # by "is it a video?"
        for fid in todo:
            self.left[ext.get(fid) in lighter.VIDEO_EXT].append(fid)
        self.out = {True: [], False: []}  # given to the threads or finished, in order
        self.news = threading.Event()
        self.work = {True: queue.SimpleQueue(), False: queue.SimpleQueue()}
        # Not a ThreadPoolExecutor: Python finishes everything in its queue before the app can close
        self.threads = [threading.Thread(target=self._loop, args=(self.work[v],), daemon=True)
                        for v, n in ((True, VIDEOS), (False, PHOTOS)) for _ in range(min(n, len(self.left[v])))]

    def start(self) -> None:
        for t in self.threads:
            t.start()

    def _loop(self, work) -> None:
        while (x := work.get()) is not None:
            x.make()
            x.done.set()
            self.news.set()

    def _all(self) -> list:
        return self.out[True] + self.out[False]

    def growing(self) -> int:
        """Bytes that may still be written. What is finished is in the free space of the disk already."""
        return sum(x.size for x in self._all() if not x.done.is_set())

    def _fill(self) -> None:
        for video, most in ((True, VIDEOS_AHEAD), (False, PHOTOS_AHEAD)):
            left, out = self.left[video], self.out[video]
            while left and len(out) < most:
                x = self._start(left[0], video)
                if x is None:  # no space for one more: first the others have to be done
                    break
                left.popleft()
                out.append(x)

    def _start(self, fid, video):
        x = _Made(fid, video, self.cancel)
        row = self.conn.execute(f"SELECT files.*, {marks.KEY} AS key FROM files WHERE id=?", (fid,)).fetchone()
        try:
            if row is None:
                raise _Skip
            _sources(self.conn, self.settings, row)  # without its drive nothing is made in vain
            os.makedirs(self.folder, exist_ok=True)
            if not _room(row["path"], self.folder, row["size"], self.growing()):
                if self._all():
                    return None
                raise _Skip
        except (_Skip, OSError):  # not made ahead; what is wrong is said when it is its turn
            x.done.set()
            return x
        x.path, x.size = row["path"], row["size"]
        x.stage = journal.unique_dest(os.path.join(self.folder, f"{fid}{row['ext']}"))
        self.work[video].put(x)
        return x

    def next(self, stopper) -> _Made:
        """The next file whose lighter version is finished. Photos stay in order, a long video does not hold up short ones."""
        while True:
            self.news.clear()
            self._fill()
            for x in self.out[True] + self.out[False][:1]:
                if x.done.is_set():
                    self.out[x.video].remove(x)
                    return x
            _check(stopper)
            self.news.wait(.1)

    def again(self, x) -> None:
        """This one was interrupted and comes next once more. The others stop too: somebody waits, or it is over."""
        x.drop()
        self.clear()
        self.left[x.video].appendleft(x.fid)

    def quiet(self, stopper) -> None:
        """Wait until nothing is being made."""
        for x in self._all():
            while not x.done.wait(.1):
                _check(stopper)

    def clear(self) -> None:
        """Stop everything and delete what was made. The files are made again later."""
        for x in self._all():
            x.stopped = True
        for x in self._all():
            x.done.wait()
            x.drop()
        for video, out in self.out.items():
            self.left[video].extendleft(x.fid for x in reversed(out))
            out.clear()

    def close(self) -> None:
        self.clear()
        for work in self.work.values():
            for _ in self.threads:
                work.put(None)
        for t in self.threads:
            if t.ident:  # started
                t.join()


def _sound(stage, light_hash, cancel) -> None:
    """Is the lighter version still what it was when lighter.shrink() had checked it? It may have waited for minutes."""
    m = originals.read_marker(stage)
    if not m or not m.intact or hashing.full_hash(stage, cancel) != light_hash:
        raise _Skip("its lighter version was damaged before it was used")


def _swap(conn, settings, row, op, cancel, made, ahead) -> dict:
    """One file. Returns {"after": size} or {"why": reason it can't be made smaller}. made: its lighter version, if it still fits."""
    path, size = row["path"], row["size"]
    st, drives = _sources(conn, settings, row)
    with open(path, "rb"):  # locked by another program? Then say so, before the file is called unsuitable
        pass
    folder = os.path.join(settings.quarantine_dir, STAGE, str(op))
    os.makedirs(folder, exist_ok=True)
    if not _room(path, folder, size, ahead.growing()):
        made.drop()
        ahead.clear()  # what was made ahead must not be the reason
        if not _room(path, folder, size):
            raise _Stop("There is not enough free space on this PC")
    stage = made.take(path, st) if made.stage else None
    why, light_hash = made.why, made.hash
    r, moved = None, False
    try:
        if not stage:
            made.drop()
            if _full(made.error):
                ahead.clear()
            ahead.quiet(cancel)
            stage = journal.unique_dest(os.path.join(folder, f"{row['id']}{row['ext']}"))
            why = lighter.shrink(path, stage, cancel, still_only=True)
            light_hash = None if why else hashing.full_hash(stage, cancel)
        if not why and dates.mp4_created(stage) != dates.mp4_created(path):
            _sound(stage, light_hash, cancel)  # else it is no news about the file
            why = "it would lose its date"
        if why:
            if why not in _PASSING:
                conn.execute("INSERT OR REPLACE INTO lighten_kept(hash, why) VALUES (?,?)", (row["hash"], why))
                conn.commit()
            return {"why": why}
        m = originals.read_marker(stage)
        if m and m[:2] != (row["hash"], size):
            raise _Skip("changed since the last look for new photos")
        with open(stage, "r+b") as f:
            os.fsync(f.fileno())

        drive = _verified(conn, path, drives, cancel)
        _sound(stage, light_hash, cancel)
        now = os.stat(path)
        if (now.st_size, now.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
            raise _Skip("it was just changed by another program")
        r = _announce(conn, settings, row, op, st, stage, light_hash, drive)
        _patient(journal.logged_move, conn, op, path, r["qpath"], size, REASON, cancel)
        moved = True
    finally:
        if not moved and os.path.exists(path):  # otherwise settle() has to look at it
            with contextlib.suppress(OSError):
                if stage:
                    _drop(stage)
            conn.rollback()
            if r:
                _forget(conn, r)
    try:
        _patient(journal.logged_move, conn, op, stage, path, r["size"], REASON)  # not stoppable: only half is worse
    except BaseException:
        _patient(journal.safe_move, r["qpath"], path)  # if even this fails, settle() and undo still know about it
        with contextlib.suppress(OSError):
            _drop(stage)
        conn.rollback()
        _forget(conn, r)
        raise
    _finish(conn, settings, r)
    return {"after": r["size"]}


def _verified(conn, path, drives, cancel) -> str:
    """The first copy on another physical disk that has exactly this content right now."""
    differs = False
    for d in drives:
        try:
            if not originals.apart(path, d):
                continue
            if originals.same(path, d, cancel):
                return d
        except InterruptedError:
            raise
        except OSError:
            _patient(open, path, "rb").close()  # raises if it is the library file that can't be read
            continue
        differs = True
        conn.execute("DELETE FROM originals WHERE path=?", (d,))  # the next look at the drive reads it again
        conn.commit()
    raise _Skip("the copy on the drive is not the same any more" if differs else "the drive with the original can't be read")


def remember_place(conn, key, path) -> None:
    """Note where the original `path` was taken under `key`, because the lighter file may not say it any more."""
    conn.execute(places.SCHEMA)
    if not conn.execute("SELECT 1 FROM geo WHERE key=?", (key,)).fetchone():
        try:
            found = places._named(key, places._read(path))
        except Exception:
            found = None
        if found:
            conn.execute("INSERT INTO geo(key, lat, lon, city, region, country) VALUES (?,?,?,?,?,?)", found)


def _announce(conn, settings, row, op, st, stage, light_hash, drive):
    """Write down the whole swap before anything moves. The first journaled move commits it."""
    conn.commit()
    path, was = row["path"], row["key"]
    key = _own_key(conn, stage, st, was, light_hash, path)
    new = os.stat(stage)
    remember_place(conn, was, path)
    root, rel, _ = db.split_path(path, settings.existing_roots())
    qpath = journal.unique_dest(os.path.join(settings.quarantine_dir, os.path.basename(root.rstrip("\\/")), rel))
    i = conn.execute("""INSERT INTO lightened(op_id, path, key, was, size, mtime, hash, orig_size, orig_mtime, orig_hash, stage,
                                              qpath, drive, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (op, path, key, was, new.st_size, new.st_mtime, light_hash, st.st_size, st.st_mtime, row["hash"], stage,
                      qpath, drive, time.time())).lastrowid
    originals.copy_notes(conn, was, key)
    conn.execute("INSERT OR REPLACE INTO quarantine(qpath, original, kept, reason, size, ts, op_id) VALUES (?,?,?,?,?,?,?)",
                 (qpath, path, drive, REASON, st.st_size, time.time(), op))
    return conn.execute("SELECT * FROM lightened WHERE id=?", (i,)).fetchone()


def run(conn, settings, progress=_noop, cancel=None, ids=None, ai=None) -> dict:
    """Swap everything plan() calls ready (or those of `ids` that are). `ai`: connection to the AI index, see link_ai().
    Returns {"lighter": files, "before", "after": their bytes, "kept": {reason: files}, "skipped": [(path, reason)],
    "status": "ok", "cancelled" or "stopped: ...", "op": id for undo or None, "ai_linked"}."""
    settle(conn, settings)
    marks.adopt(conn)
    conn.commit()
    todo = plan(conn, settings, progress, cancel, ids)["ready"]["ids"]
    if not todo:
        return {"lighter": 0, "before": 0, "after": 0, "kept": {}, "skipped": [], "status": "ok", "op": None, "ai_linked": None}
    op = db.new_op(conn, "lighten", "Lighter copies on this PC", True)
    conn.commit()
    kept, skipped = collections.Counter(), []
    n = before = after = 0
    status, linked = "ok", None
    paths = dict(conn.execute("SELECT id, path FROM files").fetchall())
    stopper = _Stopper(cancel)
    locked_before = joblock.held()
    ahead = _Ahead(conn, settings, op, todo, cancel)
    try:
        ahead.start()
        for i in range(1, len(todo) + 1):
            made = None
            try:
                while True:  # again, if the user wanted something in the middle of it
                    _check(cancel)
                    conn.commit()
                    if joblock.wanted():
                        ahead.clear()  # nothing of this job is going on while another one has the lock
                        if joblock.give_way(cancel) and conn.execute(
                                "SELECT 1 FROM ops WHERE id=?1 AND undone=1 UNION ALL SELECT 1 FROM lightened WHERE op_id=?1 AND state='undone'", (op,)).fetchone():
                            raise _Stop("It was undone in the meantime")
                    stopper.next = 0.
                    try:
                        made = ahead.next(stopper)
                        fid = made.fid
                        row = conn.execute(f"SELECT files.*, {marks.KEY} AS key FROM files WHERE id=?", (fid,)).fetchone()
                        if row is None or row["path"] != paths[fid]:  # set aside or moved meanwhile
                            raise _Skip("it is not there any more")
                        r = _swap(conn, settings, row, op, stopper, made, ahead)
                        break
                    except InterruptedError:
                        conn.rollback()
                        if made:
                            ahead.again(made)
                            made = None
                if "why" in r:
                    kept[r["why"]] += 1
                else:
                    n, before, after = n + 1, before + row["size"], after + r["after"]
            except InterruptedError:
                status = "cancelled"
                break
            except _Stop as e:
                status = f"stopped: {e}"
                break
            except (_Skip, OSError) as e:
                if _full(e):
                    status = "stopped: The disk is full"
                    break
                locked = getattr(e, "winerror", None) in (32, 33)
                skipped.append((paths[fid], "another program is using it" if locked else
                                "it is not there any more" if isinstance(e, FileNotFoundError) else str(e)))
            finally:
                if made:
                    made.drop()
            progress(i, len(todo), f"Making lighter copies {i:,}/{len(todo):,}")
    finally:
        ahead.close()
        mine = joblock.held() or not locked_before  # else stopped while another job has the lock: nothing is half done, and theirs is none of our business
        if mine:
            settle(conn, settings)
            with contextlib.suppress(OSError):
                os.rmdir(os.path.join(settings.quarantine_dir, STAGE, str(op)))
                os.rmdir(os.path.join(settings.quarantine_dir, STAGE))
        else:
            conn.execute("PRAGMA busy_timeout=1000")  # closing the app must not wait for theirs
        with contextlib.suppress(*(() if mine else (sqlite3.OperationalError,))):
            if conn.execute("SELECT 1 FROM moves WHERE op_id=?", (op,)).fetchone():
                db.set_op_summary(conn, op, f"{n:,} photos and videos replaced by lighter copies, {(before - after) / 1024**3:.2f} GB "
                                            "smaller. The originals are in quarantine and on the external drive")
            elif mine:
                conn.execute("DELETE FROM ops WHERE id=?", (op,))
                op = None
            conn.commit()
    if ai is not None:
        with contextlib.suppress(sqlite3.Error):  # it can be linked later, the photos are what counts
            linked = link_ai(conn, ai)
    return {"lighter": n, "before": before, "after": after, "kept": dict(kept), "skipped": skipped, "status": status, "op": op,
            "ai_linked": linked}


# ---------- after a crash, and undo ----------
def _ready(conn) -> None:
    """The index must reach the disk before files move: after a power cut, moves that nobody knows of would be left."""
    conn.commit()
    conn.execute("PRAGMA synchronous=FULL")
    conn.executescript(f"BEGIN IMMEDIATE;\n{TRIGGERS}COMMIT;")  # at no moment without them


def settle(conn, settings) -> dict:
    """Bring every swap to a clean end that was cut off by a crash, or whose undo was, and list originals in quarantine again
    that the index has forgotten. Returns {"finished", "restored", "listed", "problems": [text]}. Good to call at the start
    of the app and before a scan (as a job)."""
    out = {"finished": 0, "restored": 0, "listed": 0, "problems": []}
    _ready(conn)
    conn.execute("UPDATE moves SET op_id=-op_id WHERE op_id<0")  # see undo()
    top = os.path.join(settings.quarantine_dir, STAGE)
    staged = {os.path.normcase(os.path.join(dp, n)) for dp, _, fns in os.walk(top) for n in fns}
    for r in conn.execute("SELECT * FROM lightened WHERE state<>'undone' ORDER BY id").fetchall():
        has_stage = os.path.normcase(r["stage"]) in staged
        if r["state"] == "emptied" and not has_stage:
            continue
        try:
            _settle_one(conn, settings, r, has_stage, out)
        except OSError as e:
            conn.rollback()
            out["problems"].append(f"{r['path']}: {e}")
    known = {os.path.normcase(r["stage"]): r for r in conn.execute("SELECT * FROM lightened")} if staged else {}
    for p in staged:
        if not os.path.exists(p):
            continue
        r = known.get(p)
        if r is None:
            # Only what is certainly ours and was never moved: <op>\<file id>.<ext> of an operation we know
            m = re.fullmatch(r"(\d+)\\\d+(_\d+)?\.\w+", os.path.relpath(p, os.path.normcase(top)).replace("/", "\\"))
            if m and conn.execute("SELECT 1 FROM ops WHERE id=? AND kind='lighten'", (int(m[1]),)).fetchone():
                with contextlib.suppress(OSError):
                    _drop(p)
        elif key_of(os.stat(p)) != r["key"]:  # another file had taken the name, and an undo took it for the lighter copy
            other = journal.unique_dest(r["path"])
            journal.safe_move(p, other)
            scanner.index_paths([other], settings, conn)
        elif r["state"] == "undone":  # was in the library once, so it leaves through the quarantine like everything else
            conn.execute("INSERT OR IGNORE INTO quarantine(qpath, original, kept, reason, size, ts, op_id) VALUES (?,?,?,?,?,?,?)",
                         (r["stage"], r["path"], r["path"], "lighter copy, the original is back", r["size"], time.time(), r["op_id"]))
    conn.commit()
    _list_forgotten(conn, settings, out)
    return out


def _settle_one(conn, settings, r, has_stage, out) -> None:
    path, st = r["path"], stat_of(r["path"])
    original_here = bool(st) and key_of(st) == r["was"]
    lighter_here = bool(st) and key_of(st) == r["key"]

    def state(new):  # TRIGGERS do the rest
        if not conn.execute("UPDATE quarantine SET state=? WHERE qpath=? AND state='in'", (new, r["qpath"])).rowcount:
            conn.execute("UPDATE lightened SET state=? WHERE id=?", ("undone" if new == "restored" else new, r["id"]))

    if os.path.exists(r["qpath"]):
        if st is None and (has_stage or r["state"] == "moving"):  # stopped half way: the original goes back
            try:
                _patient(journal.safe_move, r["qpath"], path)
            except OSError:
                if not has_stage:
                    raise
                _patient(journal.safe_move, r["stage"], path)  # better the lighter one than none
                _finish(conn, settings, r)
                raise
            if r["state"] == "moving":
                if has_stage:
                    _drop(r["stage"])
                _forget(conn, r)
            else:
                state("restored")
            scanner.index_paths([path], settings, conn)
            out["restored"] += 1
        elif original_here:  # copied to or from another drive, but the first file was not removed yet: both are complete
            if has_stage and r["state"] == "moving":
                _drop(r["stage"])
            if r["state"] == "moving":
                _forget(conn, r)
            else:
                conn.execute("DELETE FROM moves WHERE op_id=? AND (src=? OR dst=?)", (r["op_id"], r["stage"], r["qpath"]))
                conn.execute("UPDATE lightened SET state='undone' WHERE id=?", (r["id"],))
        elif lighter_here:
            if has_stage and hashing.full_hash(path) == r["hash"]:  # the same with the lighter copy: one is enough
                _drop(r["stage"])
            if r["state"] == "moving":
                _finish(conn, settings, r)
                out["finished"] += 1
        elif r["state"] == "moving":  # something else is there now; the original stays in the quarantine list
            conn.execute("UPDATE lightened SET state='in' WHERE id=?", (r["id"],))
    elif original_here:
        if r["state"] == "moving":  # nothing had moved yet
            if has_stage:
                _drop(r["stage"])
            _forget(conn, r)
        else:
            state("restored")
    else:
        if st is None and has_stage:
            _patient(journal.safe_move, r["stage"], path)
            _finish(conn, settings, r)
            out["restored"] += 1
        # Removed from quarantine by hand - or only out of sight, because that folder is away or another one was chosen
        if os.path.isdir(settings.quarantine_dir) and originals.inside(r["qpath"], [settings.quarantine_dir]):
            state("emptied")
    conn.commit()


def _list_forgotten(conn, settings, out) -> None:
    """Originals in quarantine that the index does not list: it lost its last entries in a power cut, or is an older one."""
    listed = {os.path.normcase(r[0]) for r in conn.execute("SELECT qpath FROM quarantine WHERE state='in'")}
    qdir = settings.quarantine_dir
    for dp, dns, fns in os.walk(qdir):
        dns[:] = [d for d in dns if d != STAGE or os.path.normcase(dp) != os.path.normcase(qdir)]
        for n in fns:
            q = os.path.join(dp, n)
            if os.path.normcase(q) in listed or os.path.splitext(n)[1].lower() not in originals.KINDS:
                continue
            try:
                _list_again(conn, settings, q, out)
            except OSError as e:
                conn.rollback()
                out["problems"].append(f"{q}: {e}")


def _list_again(conn, settings, q, out) -> None:
    st = os.stat(q)
    was, h, place = key_of(st), None, None
    top, _, rest = os.path.relpath(q, settings.quarantine_dir).partition(os.sep)
    stem, ext = os.path.splitext(rest)
    for root in settings.existing_roots() if rest else ():
        for name in dict.fromkeys((rest, re.sub(r"_\d+$", "", stem) + ext)):
            p = os.path.join(root, name)
            if os.path.normcase(os.path.basename(root.rstrip("\\/"))) != os.path.normcase(top) or place:
                continue
            if not os.path.exists(p):
                if conn.execute(f"SELECT 1 FROM files WHERE path=? AND {marks.KEY}=?", (p, was)).fetchone():
                    _patient(journal.safe_move, q, p)  # the index says it is still there, and nothing else is
                    out["restored"] += 1
                    return
                continue
            m = originals.read_marker(p)
            if m and m.intact and m.size == st.st_size:
                h = h or hashing.full_hash(q)
                place = p if h == m.hash else None
    if not place:  # the lighter copy may have been moved since
        rows = conn.execute(f"""SELECT files.path, l.orig_hash FROM lightened l JOIN files ON l.key={marks.KEY}
                                WHERE l.orig_size=?""", (st.st_size,)).fetchall()
        if rows:
            h = hashing.full_hash(q)
            place = next((r["path"] for r in rows if r["orig_hash"] == h and os.path.exists(r["path"])), None)
        if not place:
            return
    new = os.stat(place)
    key = key_of(new)
    if not conn.execute("""UPDATE lightened SET state='in', qpath=?, was=?, orig_mtime=? WHERE id=(
                           SELECT id FROM lightened WHERE key=? AND orig_hash=? AND (state<>'in' OR qpath=?) LIMIT 1)""",
                        (q, was, st.st_mtime, key, h, q)).rowcount:
        conn.execute("""INSERT INTO lightened(op_id, path, key, was, size, mtime, hash, orig_size, orig_mtime, orig_hash, stage,
                                              qpath, drive, ts, state) VALUES (0,?,?,?,?,?,?,?,?,?,'',?,'',?,'in')""",
                     (place, key, was, new.st_size, new.st_mtime, hashing.full_hash(place), st.st_size, st.st_mtime, h, q, time.time()))
    originals.copy_notes(conn, was, key, replace=False)  # so a hidden photo is hidden before the next scan sees it
    conn.execute("INSERT OR REPLACE INTO quarantine(qpath, original, kept, reason, size, ts, op_id) VALUES (?,?,NULL,?,?,?,NULL)",
                 (q, place, REASON, st.st_size, time.time()))
    conn.commit()
    out["listed"] += 1


def _follow_moved(conn, op_id, progress=_noop, cancel=None) -> set:
    """Lighter copies that were sorted into another folder since (or back): the swap is undone where they are now. So the original
    takes exactly their place, and undoing the sorting, before or after, brings it home. Of two identical ones each gets its own.
    Returns the ids of those that are probably somewhere else but can't be read now."""
    conn.commit()  # reading files takes long, and nobody else could write meanwhile
    there, moved, found, unsure = set(), [], [], set()
    for r in conn.execute("SELECT * FROM lightened WHERE state='in'").fetchall():
        st = stat_of(r["path"])
        if st and key_of(st) == r["key"]:
            there.add(os.path.normcase(r["path"]))
        elif r["op_id"] == op_id:
            moved.append(r)
    for i, r in enumerate(moved, 1):
        if cancel is not None and cancel.is_set():
            break
        progress(i, len(moved), f"Looking for moved files {i:,}/{len(moved):,}")
        for f in conn.execute(f"SELECT path FROM files WHERE size=? AND {marks.KEY}=?", (r["size"], r["key"])).fetchall():
            st = stat_of(f["path"])
            if os.path.normcase(f["path"]) in there or not st or key_of(st) != r["key"]:
                continue
            try:
                same = hashing.full_hash(f["path"], cancel) == r["hash"]
            except OSError:
                unsure.add(r["id"])
                continue
            if same:
                unsure.discard(r["id"])
                there.add(os.path.normcase(f["path"]))
                found.append((f["path"], r))
                break
    for path, r in found:
        conn.execute("UPDATE moves SET src=? WHERE op_id=? AND dst=?", (path, op_id, r["qpath"]))
        conn.execute("UPDATE moves SET dst=? WHERE op_id=? AND src=?", (path, op_id, r["stage"]))
        conn.execute("UPDATE lightened SET path=? WHERE id=?", (path, r["id"]))
    conn.commit()
    return unsure


def undo(conn, settings, op_id, progress=_noop, cancel=None) -> dict:
    """journal.undo for any operation; use it instead. For lighter copies it first makes sure the originals are still
    there, and afterwards no photo is left out if one of the two moves failed. Photos keep their id, and `paths` only has
    files that still have to be indexed. Here restored, skipped and left count photos, not moves."""
    kind = conn.execute("SELECT kind FROM ops WHERE id=?", (op_id,)).fetchone()
    if not kind or kind["kind"] != "lighten":
        _ready(conn)
        return journal.undo(conn, op_id, settings.library_roots, [settings.quarantine_dir], progress, cancel)
    settle(conn, settings)
    unsure = _follow_moved(conn, op_id, progress, cancel)
    # A day that is sure by now is no guess any more. Another full copy in the library keeps its own
    conn.execute(f"""DELETE FROM rough_dates WHERE key IN (SELECT was FROM lightened WHERE op_id=? AND state='in')
                     AND key NOT IN (SELECT {marks.KEY} FROM files)""", (op_id,))
    for t in set(originals.note_tables(conn)) - {"marks"}:  # decided since the swap; marks are always the same for both
        cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({t})")]
        conn.executemany(f"INSERT OR IGNORE INTO {t}({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                         [tuple(r["was"] if c == "key" else r[c] for c in cols)
                          for r in conn.execute(f"SELECT l.was, t.* FROM lightened l JOIN {t} t ON t.key=l.key "
                                                "WHERE l.op_id=?", (op_id,)).fetchall()])
    rows = conn.execute("""SELECT l.*, files.id AS file_id FROM lightened l LEFT JOIN files ON files.path=l.path
                           WHERE op_id=? AND state='in'""", (op_id,)).fetchall()
    try:
        for x in rows:
            st = stat_of(x["path"])
            # Leave alone: the original or the lighter copy is out of reach, or a different or changed file is there now. For now the moves of
            # these get a number journal.undo does not look for. settle() turns it round again, also after a crash.
            if x["id"] in unsure or not os.path.exists(x["qpath"]) or (st and key_of(st) != x["key"]):
                conn.execute("UPDATE moves SET op_id=-op_id WHERE op_id=? AND (src=? OR dst=?)", (op_id, x["stage"], x["qpath"]))
        r = journal.undo(conn, op_id, settings.library_roots, [settings.quarantine_dir], progress, cancel)
    finally:
        settle(conn, settings)
    if r.get("error"):
        return r
    back = [x for x in rows if conn.execute("SELECT state FROM lightened WHERE id=?", (x["id"],)).fetchone()[0] == "undone"]
    scanner.index_paths([x["path"] for x in back], settings, conn)
    for x in back:
        conn.execute("UPDATE files SET hash=? WHERE path=?", (x["orig_hash"], x["path"]))
        if x["file_id"]:  # chapter covers refer to it
            conn.execute("UPDATE OR IGNORE files SET id=? WHERE path=?", (x["file_id"], x["path"]))
    left = len(rows) - len(back)
    if not left and not (cancel is not None and cancel.is_set()):
        conn.execute("UPDATE ops SET undone=1 WHERE id=?", (op_id,))
    elif left:
        conn.execute("UPDATE ops SET undone=0 WHERE id=?", (op_id,))
    conn.commit()
    return {"restored": len(back), "skipped": left, "left": left, "paths": []}
