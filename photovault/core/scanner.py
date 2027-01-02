"""Incremental library indexer: only new or changed files are (re)read."""
import os
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, dates, db, marks, originals

BATCH = 400
INDEX_VERSION = 3


def _noop(*a):
    pass


def _meta(item, roots):
    path, size, mtime = item
    ext = os.path.splitext(path)[1].lower()
    kind = config.kind_of(ext)
    when = cam = w = h = None
    try:
        if kind == "image" and size > 0:
            when, cam, w, h = dates.image_info(path)
        d, src = dates.best_date(path, kind, mtime, when)
    except Exception:  # one odd file must never stop a scan
        d, src = dates.from_mtime(mtime), "mtime"
    root, rel, top = db.split_path(path, roots)
    return (path, root, rel, top, os.path.basename(path), ext, kind, size, mtime,
            d.strftime("%Y-%m-%d %H:%M:%S"), src, cam, w, h)


def walk_roots(settings, progress=_noop, cancel=None, unreadable=None, roots=None):
    """[(path, size, modified time)]. Folders and files that could not be read are added to the list `unreadable`.
    roots: only these, otherwise all library folders that are there."""
    unreadable = [] if unreadable is None else unreadable
    qdir = os.path.normcase(os.path.abspath(settings.quarantine_dir))
    found = []
    last = 0
    for root in settings.existing_roots() if roots is None else roots:
        for dp, dns, fns in os.walk(root, onerror=lambda e, root=root: unreadable.append(e.filename or root)):
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            dns[:] = [d for d in dns if os.path.normcase(os.path.abspath(os.path.join(dp, d))) != qdir]
            for n in fns:
                if n.lower() in config.IGNORE_NAMES or n.endswith(".pvtmp"):
                    continue
                p = os.path.join(dp, n)
                try:
                    st = os.stat(p)
                except OSError:
                    unreadable.append(p)
                    continue
                found.append((p, st.st_size, st.st_mtime))
            if len(found) - last >= 2000:
                last = len(found)
                progress(0, 0, f"Listing files... {last:,}")
    return found


def scan(settings, progress=_noop, cancel=None, conn=None) -> dict:
    """Returns {"total", "new_or_changed", "removed", "seconds", "roots": the library folders that were there,
    "unreadable": paths that could not be looked at}."""
    conn = conn or db.connect()
    roots, unreadable = settings.existing_roots(), []
    t0 = time.time()
    found = walk_roots(settings, progress, cancel, unreadable, roots)
    existing = {r["path"]: (r["size"], r["mtime"]) for r in conn.execute("SELECT path, size, mtime FROM files")}

    # When the date/metadata rules change, INDEX_VERSION is bumped and every file is re-read once.
    reread_all = db.get_meta(conn, "index_version") != str(INDEX_VERSION)
    marks.adopt(conn)
    todo, same = [], []
    for item in found:
        old = existing.get(item[0])
        if not reread_all and old and old[0] == item[1] and abs(old[1] - item[2]) < 1:
            same.append(item[0])
        else:
            todo.append(item)

    stamp = conn.execute("SELECT COALESCE(MAX(seen), 0) + 1 FROM files").fetchone()[0]
    conn.executemany("UPDATE files SET seen=? WHERE path=?", ((stamp, p) for p in same))
    conn.commit()

    sql = """INSERT INTO files(path, root, rel, top, name, ext, kind, size, mtime, date_taken, date_src,
                               camera, width, height, seen, hash, dhash, health)
             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)
             ON CONFLICT(path) DO UPDATE SET root=excluded.root, rel=excluded.rel, top=excluded.top,
                name=excluded.name, ext=excluded.ext, kind=excluded.kind, size=excluded.size,
                mtime=excluded.mtime, date_taken=excluded.date_taken, date_src=excluded.date_src,
                camera=excluded.camera, width=excluded.width, height=excluded.height,
                seen=excluded.seen, hash=CASE WHEN {same} THEN hash END, dhash=CASE WHEN {same} THEN dhash END,
                health=CASE WHEN {same} THEN health END""".format(
        same="files.size=excluded.size AND abs(files.mtime-excluded.mtime)<1")  # re-read for its date only
    done = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        for i in range(0, len(todo), BATCH):
            if cancel is not None and cancel.is_set():
                conn.commit()
                raise InterruptedError
            chunk = todo[i:i + BATCH]
            rows = list(pool.map(lambda it: _meta(it, roots), chunk))
            conn.executemany(sql, (r + (stamp,) for r in rows))
            originals.recognise(conn, chunk)
            marks.apply_dates(conn)  # in the same commit, so stopping here never leaves a corrected date undone
            conn.commit()
            done += len(chunk)
            progress(done, len(todo), f"Reading photo info {done:,}/{len(todo):,}")

    removed = conn.execute("DELETE FROM files WHERE seen IS NULL OR seen<>?", (stamp,)).rowcount
    trust_file_times(conn)
    marks.apply_dates(conn)
    db.set_meta(conn, "last_scan", time.time())
    db.set_meta(conn, "index_version", INDEX_VERSION)
    conn.commit()
    return {"total": len(found), "new_or_changed": len(todo), "removed": removed, "unreadable": unreadable, "roots": roots,
            "seconds": round(time.time() - t0, 1)}


def trust_file_times(conn) -> None:
    """A file's modified time usually says nothing, because copying changes it. But in a folder where it matches the
    camera date of (nearly) every photo that has one, it survived, and is a good date for the others there.
    Only the very same folder counts: below the folder of a year, photos from everywhere come together."""
    folder = r"rtrim(path, replace(path, '\', ''))"  # everything up to the last backslash
    folders = conn.execute(f"""SELECT {folder} FROM files WHERE date_src IN ('exif','video') GROUP BY 1
        HAVING COUNT(*)>=20 AND AVG(abs(mtime - CAST(strftime('%s', date_taken, 'utc') AS REAL)) < 86400)>=0.95""").fetchall()
    # Remembered per file, so it still counts after the file was sorted into another folder.
    conn.executemany(f"""INSERT INTO marks(key, trusted) SELECT DISTINCT {marks.KEY}, 1 FROM files
                         WHERE {folder}=? AND date_src='mtime' ON CONFLICT(key) DO UPDATE SET trusted=1""",
                     [tuple(t) for t in folders])
    marks.apply_dates(conn)


def original_dates(conn, ids, settings, progress=_noop, cancel=None) -> dict:
    """Forget dates set by hand and read the original ones again. Files that can't be reached keep theirs."""
    roots, new = settings.existing_roots(), []
    for n, i in enumerate(ids, 1):
        if cancel is not None and cancel.is_set():
            raise InterruptedError
        r = conn.execute("SELECT id, path, size, mtime FROM files WHERE id=?", (int(i),)).fetchone()
        if r and os.path.isfile(r["path"]):
            m = _meta((r["path"], r["size"], r["mtime"]), roots)
            new.append((m[9], m[10], r["id"]))
        progress(n, len(ids), f"Reading dates {n:,}/{len(ids):,}")
    marks.forget_dates(conn, [x[2] for x in new])  # everything is read; from here on only a short write
    conn.executemany("UPDATE files SET date_taken=?, date_src=? WHERE id=?", new)
    marks.apply_dates(conn)
    conn.commit()
    return {"redated": len(new), "skipped": len(ids) - len(new)}


def index_paths(paths, settings, conn) -> None:
    """Add/refresh specific files (after import or restore) without a full scan."""
    roots = settings.existing_roots()
    stamp = conn.execute("SELECT COALESCE(MAX(seen), 0) FROM files").fetchone()[0]
    marks.adopt(conn)
    items = []
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            continue
        items.append((p, st.st_size, st.st_mtime))
    sql = """INSERT OR REPLACE INTO files(path, root, rel, top, name, ext, kind, size, mtime, date_taken,
             date_src, camera, width, height, seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
    conn.executemany(sql, (_meta(it, roots) + (stamp,) for it in items))
    originals.recognise(conn, items)
    marks.apply_dates(conn)
