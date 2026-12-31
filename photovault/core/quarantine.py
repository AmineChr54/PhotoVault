"""Quarantine: files are moved here instead of being deleted. Restore or empty (to Recycle Bin) later."""
import collections
import csv
import os
import time

from send2trash import send2trash

from . import db, hashing, journal, originals, scanner


def _noop(*a):
    pass


def quarantine_files(conn, settings, items, reason: str, summary: str, progress=_noop, cancel=None) -> dict:
    """items: list of (path, kept_path_or_None). When kept_path is given, the file is only moved
    if it is still byte-identical to the kept copy (duplicates)."""
    roots = settings.existing_roots()
    qdir = settings.quarantine_dir
    op = db.new_op(conn, "quarantine", summary, True)
    moved = skipped = 0
    size_total = 0
    for i, (path, kept) in enumerate(items, 1):
        if cancel is not None and cancel.is_set():
            break
        if not os.path.isfile(path):
            skipped += 1
            continue
        if kept:
            if not os.path.isfile(kept) or os.path.normcase(kept) == os.path.normcase(path):
                skipped += 1
                continue
            try:
                if os.path.getsize(kept) != os.path.getsize(path) or \
                        hashing.full_hash(kept, cancel) != hashing.full_hash(path, cancel):
                    skipped += 1
                    continue
            except OSError:
                skipped += 1
                continue
        root, rel, _ = db.split_path(path, roots)
        dst = journal.unique_dest(os.path.join(qdir, os.path.basename(root.rstrip("\\/")), rel))
        size = os.path.getsize(path)
        try:
            # Listed before it is moved (logged_move commits both), so it can't end up unlisted.
            conn.execute("INSERT OR REPLACE INTO quarantine(qpath, original, kept, reason, size, ts, op_id) "
                         "VALUES (?,?,?,?,?,?,?)", (dst, path, kept, reason, size, time.time(), op))
            journal.logged_move(conn, op, path, dst, size, reason, cancel)
        except OSError:
            conn.execute("DELETE FROM quarantine WHERE qpath=?", (dst,))
            conn.commit()
            skipped += 1
            continue
        conn.execute("DELETE FROM files WHERE path=?", (path,))
        moved += 1
        size_total += size
        if i % 100 == 0:
            conn.commit()
            progress(i, len(items), f"Moving to quarantine {i:,}/{len(items):,}")
    db.set_op_summary(conn, op, f"{summary}: {moved:,} files ({size_total / 1024**3:.2f} GB) moved to quarantine")
    conn.commit()
    return {"moved": moved, "skipped": skipped, "bytes": size_total, "op": op}


def restore(conn, settings, ids, progress=_noop, cancel=None) -> dict:
    roots = settings.existing_roots()
    rows = conn.execute(f"SELECT * FROM quarantine WHERE state='in' AND id IN ({','.join('?' * len(ids))})",
                        list(ids)).fetchall()
    ok = failed = 0
    back = []
    for i, r in enumerate(rows, 1):
        if cancel is not None and cancel.is_set():
            break
        dst = r["original"]
        if os.path.exists(dst):
            dst = journal.unique_dest(dst)
        try:
            journal.safe_move(r["qpath"], dst, cancel)
        except OSError:
            failed += 1
            continue
        conn.execute("UPDATE quarantine SET state='restored' WHERE id=?", (r["id"],))
        conn.commit()
        back.append(dst)
        ok += 1
        if i % 200 == 0:
            progress(i, len(rows), f"Restoring {i:,}/{len(rows):,}")
    scanner.index_paths(back, settings, conn)
    journal.remove_empty_dirs([r["qpath"] for r in rows], stop_at=[settings.quarantine_dir])
    db.new_op(conn, "restore", f"Restored {ok:,} files from quarantine", False)
    conn.commit()
    return {"restored": ok, "failed": failed}


def _reachable(settings, qpath) -> bool:
    """Would the file be found if it was still there? Not if the quarantine is on a drive that is away, or was changed."""
    return os.path.isdir(settings.quarantine_dir) and originals.inside(qpath, [settings.quarantine_dir])


def empty(conn, settings, ids, progress=_noop, cancel=None) -> dict:
    """Send quarantined files to the Windows Recycle Bin. The original of a lighter copy only goes if the same file was found
    on another disk just now. Returns {"emptied", "failed", "bytes", "stayed": files that had to stay, "stayed_why":
    {reason: files}}."""
    rows = conn.execute(f"SELECT * FROM quarantine WHERE state='in' AND id IN ({','.join('?' * len(ids))})",
                        list(ids)).fetchall()
    known = originals.Known(conn, cancel)
    waiting = {r["qpath"]: r["orig_hash"] for r in conn.execute("SELECT qpath, orig_hash FROM lightened WHERE state IN ('moving', 'in')")}
    done = failed = size = 0
    stayed = collections.Counter()

    def gone(r):
        nonlocal done, size
        if not os.path.exists(r["qpath"]):
            conn.execute("UPDATE quarantine SET state='emptied' WHERE id=?", (r["id"],))
            done += 1
            size += r["size"] or 0

    def single(r) -> str:
        """Empty string if this file may go, otherwise why it has to stay."""
        n, h = os.path.getsize(r["qpath"]), waiting.get(r["qpath"])
        if not h and n in known.hashes:
            h = hashing.full_hash(r["qpath"], cancel)
            h = h if h in known.hashes[n] else None
        if not h:
            return ""
        why = originals.proof(conn, settings, r["qpath"], n, h, cancel)[1]
        if not why:
            send2trash(r["qpath"])  # at once, while the proof is fresh
            gone(r)
        return why

    batch = 200
    try:
        for i in range(0, len(rows), batch):
            chunk = []
            for j, r in enumerate(rows[i:i + batch], i + 1):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError
                if not os.path.exists(r["qpath"]):
                    if _reachable(settings, r["qpath"]):
                        conn.execute("UPDATE quarantine SET state='emptied' WHERE id=?", (r["id"],))
                    else:
                        stayed["the quarantine folder is not connected"] += 1
                    continue
                try:
                    why = single(r)
                except OSError:
                    failed += 1
                    continue
                if why:
                    stayed[why] += 1
                elif os.path.exists(r["qpath"]):
                    chunk.append(r)
                conn.commit()
                progress(j, len(rows), f"Checking {j:,}/{len(rows):,}")
            try:
                if chunk:
                    send2trash([r["qpath"] for r in chunk])
            except OSError:
                for r in chunk:
                    try:
                        send2trash(r["qpath"])
                    except OSError:
                        failed += 1
            for r in chunk:
                gone(r)
            conn.commit()
            progress(min(i + batch, len(rows)), len(rows), f"Sending to Recycle Bin {min(i + batch, len(rows)):,}/{len(rows):,}")
    except InterruptedError:
        pass
    journal.remove_empty_dirs([r["qpath"] for r in rows], stop_at=[settings.quarantine_dir])
    db.new_op(conn, "empty", f"Sent {done:,} quarantined files ({size / 1024**3:.2f} GB) to the Recycle Bin"
              + (f", {stayed.total():,} stayed" if stayed else ""), False)
    conn.commit()
    return {"emptied": done, "failed": failed, "bytes": size, "stayed": stayed.total(), "stayed_why": dict(stayed)}


def import_legacy_log(conn, settings) -> int:
    """Register files moved by the earlier one-off script (_moved_log.csv) so the app manages them."""
    log = os.path.join(settings.quarantine_dir, "_moved_log.csv")
    if not os.path.isfile(log) or db.get_meta(conn, "legacy_log_imported"):
        return 0
    rows = []
    with open(log, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            q = r.get("quarantine_path")
            if q and os.path.isfile(q):
                rows.append((q, r["original_path"], r.get("kept_copy"), os.path.getsize(q)))
    if rows:
        op = db.new_op(conn, "quarantine", f"Earlier duplicate cleanup: {len(rows):,} files moved to quarantine", True)
        mtime = os.path.getmtime(log)
        for q, orig, kept, size in rows:
            journal.record(conn, op, orig, q, size, "duplicate")
            conn.execute("INSERT OR IGNORE INTO quarantine(qpath, original, kept, reason, size, ts, op_id) "
                         "VALUES (?,?,?,?,?,?,?)", (q, orig, kept, "duplicate", size, mtime, op))
    db.set_meta(conn, "legacy_log_imported", 1)
    conn.commit()
    return len(rows)
