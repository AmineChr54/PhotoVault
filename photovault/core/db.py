"""SQLite storage. Every worker thread opens its own connection via connect()."""
import os
import sqlite3
import time

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    root TEXT NOT NULL,
    rel TEXT NOT NULL,
    top TEXT NOT NULL,
    name TEXT NOT NULL,
    ext TEXT NOT NULL,
    kind TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    hash TEXT,
    dhash TEXT,
    date_taken TEXT,
    date_src TEXT,
    camera TEXT,
    width INTEGER,
    height INTEGER,
    health TEXT,
    seen INTEGER
);
CREATE INDEX IF NOT EXISTS ix_files_size ON files(size);
CREATE INDEX IF NOT EXISTS ix_files_hash ON files(hash);
CREATE INDEX IF NOT EXISTS ix_files_top ON files(top);
CREATE INDEX IF NOT EXISTS ix_files_date ON files(date_taken);
-- All that Life has to read each time it opens (core/wall.py), so that it need not go through the whole table.
CREATE INDEX IF NOT EXISTS ix_files_life ON files(date_taken, date_src, kind, size, mtime);

CREATE TABLE IF NOT EXISTS ops (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    undoable INTEGER NOT NULL DEFAULT 0,
    undone INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS moves (
    id INTEGER PRIMARY KEY,
    op_id INTEGER NOT NULL,
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    size INTEGER,
    reason TEXT
);
CREATE INDEX IF NOT EXISTS ix_moves_op ON moves(op_id);

CREATE TABLE IF NOT EXISTS quarantine (
    id INTEGER PRIMARY KEY,
    qpath TEXT UNIQUE NOT NULL,
    original TEXT NOT NULL,
    kept TEXT,
    reason TEXT NOT NULL,
    size INTEGER,
    ts REAL NOT NULL,
    op_id INTEGER,
    state TEXT NOT NULL DEFAULT 'in'
);

CREATE TABLE IF NOT EXISTS backups (
    id INTEGER PRIMARY KEY,
    ts_start REAL NOT NULL,
    ts_end REAL,
    target TEXT NOT NULL,
    copied INTEGER DEFAULT 0,
    updated INTEGER DEFAULT 0,
    archived INTEGER DEFAULT 0,
    bytes INTEGER DEFAULT 0,
    errors INTEGER DEFAULT 0,
    status TEXT
);

CREATE TABLE IF NOT EXISTS periods (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    first_day TEXT NOT NULL,
    last_day TEXT,
    kind TEXT NOT NULL DEFAULT 'chapter',
    cover INTEGER
);

CREATE TABLE IF NOT EXISTS marks (
    key TEXT PRIMARY KEY,
    favorite INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0,
    trusted INTEGER NOT NULL DEFAULT 0,
    date TEXT,
    caption TEXT
);
-- Dates the user only knows roughly ("about 2009"). Counts as long as the photo has exactly this date.
CREATE TABLE IF NOT EXISTS rough_dates (key TEXT NOT NULL, date TEXT NOT NULL, PRIMARY KEY (key, date));
-- Not from their childhood, the user said (ai/childhood.py).
CREATE TABLE IF NOT EXISTS not_childhood (key TEXT PRIMARY KEY);
-- "Don't show here" on Life (core/wall.py).
CREATE TABLE IF NOT EXISTS not_on_wall (key TEXT PRIMARY KEY);

-- Files on external drives, by content (core/lighten.py).
CREATE TABLE IF NOT EXISTS originals (
    volume TEXT NOT NULL,
    rel TEXT NOT NULL,
    path TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    hash TEXT NOT NULL,
    PRIMARY KEY (volume, rel)
);
CREATE INDEX IF NOT EXISTS ix_originals_hash ON originals(size, hash);

-- Library files that were replaced by a lighter copy. `key` and `was` are the marks.KEY of the lighter file and of the
-- original. state: moving, in (original in quarantine), emptied (it is in the Recycle Bin), undone (it is back).
CREATE TABLE IF NOT EXISTS lightened (
    id INTEGER PRIMARY KEY,
    op_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    key TEXT NOT NULL,
    was TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    hash TEXT NOT NULL,
    orig_size INTEGER NOT NULL,
    orig_mtime REAL NOT NULL,
    orig_hash TEXT NOT NULL,
    stage TEXT NOT NULL,
    qpath TEXT NOT NULL,
    drive TEXT NOT NULL,
    ts REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'moving'
);
CREATE INDEX IF NOT EXISTS ix_lightened_key ON lightened(key);
CREATE INDEX IF NOT EXISTS ix_lightened_original ON lightened(orig_hash);
CREATE INDEX IF NOT EXISTS ix_lightened_stage ON lightened(stage);
CREATE INDEX IF NOT EXISTS ix_lightened_qpath ON lightened(qpath);
CREATE TABLE IF NOT EXISTS lighten_kept (hash TEXT PRIMARY KEY, why TEXT NOT NULL);

-- Files seen on a phone (core/phone.py). A changed file is a new row. `phone` is a short hash, `path` is below the phone's
-- storage, `hash` is the one used everywhere else here. Where the originals are is in `originals`, under size and hash.
-- state: new, copying (cut off, goes on next time), done, known (was here already), left (the user does not want it).
-- offered: on the last list of what may be cleared. cleared: when it was removed from the phone.
CREATE TABLE IF NOT EXISTS phone_files (
    id INTEGER PRIMARY KEY,
    phone TEXT NOT NULL,
    model TEXT NOT NULL,
    path TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    sha256 TEXT,
    hash TEXT,
    library TEXT,
    state TEXT NOT NULL DEFAULT 'new',
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    offered REAL,
    cleared REAL,
    UNIQUE (phone, path, size, mtime)
);
CREATE INDEX IF NOT EXISTS ix_phone_files_hash ON phone_files(size, hash);
-- The same content under both kinds of hash: a phone can only calculate SHA-256.
CREATE TABLE IF NOT EXISTS checksums (
    hash TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    PRIMARY KEY (hash, size)
);
CREATE INDEX IF NOT EXISTS ix_checksums_sha256 ON checksums(sha256);

CREATE TABLE IF NOT EXISTS ignored_groups (key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def connect(path=None) -> sqlite3.Connection:
    path = str(path or config.DB_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    if not any(r["name"] == "caption" for r in conn.execute("PRAGMA table_info(marks)")):  # index from before captions
        try:
            conn.execute("ALTER TABLE marks ADD COLUMN caption TEXT")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e):  # another window was faster
                raise
    return conn


def split_path(path: str, roots: list):
    """Return (root, rel, top) for an absolute path, using the longest matching root."""
    norm = os.path.normcase(os.path.abspath(path))
    best = None
    for r in roots:
        rn = os.path.normcase(os.path.abspath(r))
        if norm.startswith(rn + os.sep) and (best is None or len(rn) > len(os.path.normcase(best))):
            best = r
    if best is None:
        best = os.path.dirname(path)
    rel = os.path.relpath(path, best)
    parts = rel.split(os.sep)
    top = parts[0] if len(parts) > 1 else "(root files)"
    return best, rel, top


def update_path(conn, old: str, new: str, roots: list) -> None:
    root, rel, top = split_path(new, roots)
    conn.execute("DELETE FROM files WHERE path=?", (new,))
    conn.execute(
        "UPDATE files SET path=?, root=?, rel=?, top=?, name=? WHERE path=?",
        (new, root, rel, top, os.path.basename(new), old),
    )


def new_op(conn, kind: str, summary: str, undoable: bool) -> int:
    cur = conn.execute(
        "INSERT INTO ops(ts, kind, summary, undoable) VALUES (?,?,?,?)",
        (time.time(), kind, summary, int(undoable)),
    )
    return cur.lastrowid


def set_op_summary(conn, op_id: int, summary: str) -> None:
    conn.execute("UPDATE ops SET summary=? WHERE id=?", (summary, op_id))


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key, value) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, str(value)))
