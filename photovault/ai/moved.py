"""Where the photos are now. ai.db knows a photo by its content, and `seen` says which content each path has. When files are
moved (sorted into folders, undo, out of quarantine, by hand in Explorer), only library.db gets to know it.

Nobody has to report a move. A file keeps its size and modified time when it is moved, the same that favourites and captions
go by (marks.KEY). So the two databases are compared, and every path the AI does not know gets the content of the file that
had this size and time before. Only if that says nothing or not enough, the list of moves is asked: for a file that was changed
before it was moved, and for files with the same size and time. That also works after a crash between the two, for an ai.db from a backup, and for moves
by an older version. Until it has happened, photos of hidden people are left out by size and time: people.hidden_files()."""
import collections
import contextlib
import os
import pathlib
import sqlite3
import threading
import time

from ..core import config
from . import store

PAUSE = 2  # seconds from one look to the next while a job moves files all the time, or if ai.db was busy. Ten times as long as a look took if that is more
WAIT = .5  # seconds for somebody who writes to ai.db. Pages are waiting for this


def _key(size, mtime):
    return f"{size}|{int(mtime * 100 + 0.00005)}"  # marks.KEY


def _all(conn, sql) -> list:
    cur = conn.cursor()
    cur.row_factory = None
    return cur.execute(sql).fetchall()


def _read(lib, ai) -> tuple:
    """(the pictures of the library, what the AI knows, paths where the two don't fit): {path: (size, modified time[, hash])}"""
    here = {p: (size, mtime) for p, size, mtime in _all(lib, "SELECT path, size, mtime FROM files WHERE kind='image'")}
    seen = {p: (size, mtime, h) for p, size, mtime, h in _all(ai, "SELECT path, size, mtime, hash FROM seen")}
    new = {p: at for p, at in here.items() if (s := seen.get(p)) is None or s[:2] != at and s[0] is not None and s[1] is not None and _key(*s[:2]) != _key(*at)}
    return here, seen, new


def follow(lib, ai, left=None) -> tuple:
    """Brings `seen` (and the path in `photo`) up to date, in one step. lib, ai: connections nobody else is using. Returns how
    many paths were new, and those the AI knows nothing about. left: those of the last time, if nothing else was written to ai.db."""
    new = _read(lib, ai)[2]
    if not new or new == left:
        return 0, new
    ai.execute("BEGIN IMMEDIATE")  # first this, then reading: so nobody writes what was true before another window did the same
    try:
        out = _follow(lib, ai)
        ai.commit()
    except BaseException:
        ai.rollback()
        raise
    return out


def _came_from(lib):
    """A function: path -> the paths this file may have had before, the last one first, as the app itself moved it."""
    undone, back = {i for i, in _all(lib, "SELECT id FROM ops WHERE undone=1")}, {}
    for op, src, dst, size in _all(lib, "SELECT op_id, src, dst, size FROM moves ORDER BY id DESC"):
        if op in undone:
            back.setdefault(src, []).append((dst, None))
        else:
            back.setdefault(dst, []).append((src, None))
            if size is not None:  # an undo that left some files behind doesn't count as one. The size tells it from a new file there
                back.setdefault(src, []).append((dst, size))

    def before(p, size):
        out, todo = {p: None}, [p]
        for x in todo:
            for y, only in back.get(x, ()):
                if y not in out and only in (None, size):
                    out[y] = None
                    todo.append(y)
        return list(out)[1:]
    return before


def _follow(lib, ai) -> tuple:
    here, seen, new = _read(lib, ai)
    light = {k: (h, was) for k, h, was in _all(lib, "SELECT key, orig_hash, was FROM lightened ORDER BY id")}
    photo = _all(ai, "SELECT size, mtime, hash, path FROM photo WHERE status='ok'")
    known = {}  # size and time -> {content: paths it had}
    for size, mtime, h, p in [*((*s, p) for p, s in seen.items()), *photo, *_all(ai, "SELECT size, mtime, hash, '' FROM seen_before")]:
        if h and size is not None and mtime is not None:
            known.setdefault(_key(size, mtime), {}).setdefault(h, set()).add(p)
    came_from, many, taken = _came_from(lib), collections.Counter(_key(*at) for at in here.values()), set()

    def left_behind(p, size):
        """The path this file had when the AI looked at it, if what the AI knows about that path fits no file there now."""
        return next((o for o in came_from(p, size) if o in seen and seen[o][2] and o not in taken and (o not in here or o in new)), None)
    found, came = {}, set()
    for p, at in new.items():
        k = _key(*at)
        h, was = light.get(k, (None, k))  # a lighter copy counts as its original, as in lighten.link_ai
        if not h or not ai.execute("SELECT 1 FROM embedding WHERE hash=?", (h,)).fetchone():
            those = known.get(k, {})
            if those and (len(those) > 1 or many[k] > 1):  # more files with this size and time: where it was has to tell which one it is, or all its names
                o = left_behind(p, at[0])
                if o and seen[o][0] is not None and seen[o][1] is not None and _key(*seen[o][:2]) == k:
                    those = [seen[o][2]]
                    taken.add(o)
                else:
                    had = {os.path.basename(x).lower() for x in (p, *came_from(p, at[0]))}
                    those = [x for x, old in those.items() if had <= {os.path.basename(o).lower() for o in old}]
            h = next(iter(those)) if len(those) == 1 else None
        if h:
            found[p] = h
            came |= {k, was}
    # Changed, and moved before the AI looked again: what it knew about the file goes with it, with the old size and time. So it is looked at again.
    along = {}
    for p in new:
        if p not in found and p not in seen and (o := left_behind(p, new[p][0])) and not (seen[o][0] is not None and seen[o][1] is not None and _key(*seen[o][:2]) in came):  # that one was just found
            along[p] = seen[o]
            taken.add(o)
    # An old path is forgotten if its photo is somewhere else now. If it is nowhere, it may be in quarantine and come back.
    there, gone, lost = {*found.values(), *(s[2] for p, s in seen.items() if p in here and p not in new)}, set(), set()
    for p, (size, mtime, h) in seen.items():
        if h and p not in here:
            lost.add(_key(size, mtime) if size is not None and mtime is not None else None)
            if h in there:
                gone.add(p)
    # Another file has taken its place. Not if the photo may only have been changed, and what came is a copy from elsewhere.
    gone |= {p for p in new if p in seen and p not in found and seen[p][2] and (k := _key(*seen[p][:2])) in came and k not in lost}
    gone |= taken - found.keys()
    if found or along:
        ai.executemany("DELETE FROM seen WHERE path=?", [(p,) for p in gone])
        ai.executemany("INSERT OR REPLACE INTO seen(path, size, mtime, hash) VALUES (?,?,?,?)", [*((p, *here[p], h) for p, h in found.items()), *((p, *s) for p, s in along.items())])
        at, now = {h: p for _, _, h, p in photo}, found | {p: s[2] for p, s in along.items()}
        ai.executemany("UPDATE photo SET path=? WHERE hash=?", [(p, h) for p, h in now.items() if h in at and (at[h] not in here or at[h] in gone or now.get(at[h], h) != h)])
    return len(found) + len(along), {p: at for p, at in new.items() if p not in found}


class Follower:
    """Keeps ai.db up to date for a window. Asking costs nothing while nothing was written to library.db."""

    def __init__(self):
        self.lock, self.lib, self.ai = threading.Lock(), None, None
        self.version, self.left = None, (None, None)  # of library.db, see follow()
        self.at, self.failed = None, False  # when there is time for the next look, and was ai.db busy or broken

    def soon(self) -> None:
        """Don't wait for the end of the pause: something was finished."""
        self.at = None

    def catch_up(self, busy=False) -> int:
        """busy: files are being moved right now. Never raises and never waits long: if it can't be done now, it is next time."""
        with self.lock:
            try:
                if self.lib is None:
                    self.lib = _library(check_same_thread=False)
                if self.ai is None:
                    self.ai = store.connect(timeout=WAIT, check_same_thread=False)
                version = self.lib.execute("PRAGMA data_version").fetchone()[0]
                if version == self.version or (busy or self.failed) and self.at is not None and time.monotonic() < self.at:
                    return 0
                start = time.monotonic()
                ai = self.ai.execute("PRAGMA data_version").fetchone()[0]
                n, left = follow(self.lib, self.ai, self.left[1] if self.left[0] == ai else None)
                self.left = ai, left
                now = time.monotonic()
                self.version, self.at, self.failed = version, now + max(PAUSE, 10 * (now - start)), False
                return n
            except (sqlite3.Error, OSError):
                self.at, self.failed = time.monotonic() + PAUSE, True
                return 0


def _library(**more):
    """Only for reading, and never made here."""
    return sqlite3.connect(pathlib.Path(config.DB_FILE).absolute().as_uri() + "?mode=ro", uri=True, timeout=30, **more)


def catch_up(ai) -> int:
    """The same once, for the worker. ai: its connection. If it can't be done, the files are only read again."""
    try:
        with contextlib.closing(_library()) as lib:
            return follow(lib, ai)[0]
    except sqlite3.Error:
        return 0
