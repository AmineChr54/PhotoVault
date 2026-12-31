"""Logged file moves with undo."""
import os
import shutil

from . import db, hashing


def unique_dest(dst: str, taken: set | None = None) -> str:
    """dst, or dst with _1, _2 ... appended if it already exists (on disk or in `taken`)."""
    base, ext = os.path.splitext(dst)
    cand, n = dst, 0
    while os.path.exists(cand) or (taken is not None and os.path.normcase(cand) in taken):
        n += 1
        cand = f"{base}_{n}{ext}"
    if taken is not None:
        taken.add(os.path.normcase(cand))
    return cand


def _same_drive(a: str, b: str) -> bool:
    return os.path.splitdrive(a)[0].lower() == os.path.splitdrive(b)[0].lower()


def safe_move(src: str, dst: str, cancel=None) -> None:
    """Move a file without ever overwriting one. Between drives the original is only removed once a verified
    copy has its final name, so stopping at any moment leaves at least one complete file."""
    if os.path.exists(dst):
        raise FileExistsError(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if _same_drive(src, dst):
        os.rename(src, dst)
        return
    tmp = f"{dst}.{os.getpid()}.pvtmp"
    try:
        h = hashing.copy_with_hash(src, tmp, cancel)
        with open(tmp, "r+b") as f:
            os.fsync(f.fileno())
        if hashing.full_hash(tmp, cancel) != h:
            raise OSError(f"verification failed: {src}")
        shutil.copystat(src, tmp)
        os.rename(tmp, dst)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    try:
        os.remove(src)
    except OSError:
        if not os.path.exists(src):
            return  # the original vanished or its drive dropped out: our verified copy may be the only one left
        os.chmod(dst, 0o666)  # original in use or read-only: take our copy away again
        os.remove(dst)
        raise


def logged_move(conn, op_id: int, src: str, dst: str, size: int | None, reason: str | None, cancel=None) -> None:
    """Write the journal entry first, then move. If the entry can't be saved nothing moves; if the move fails
    the entry is taken back. So a moved file is always known to undo."""
    row = record(conn, op_id, src, dst, size, reason)
    conn.commit()
    try:
        safe_move(src, dst, cancel)
    except BaseException:
        conn.execute("DELETE FROM moves WHERE id=?", (row,))
        conn.commit()
        raise


def record(conn, op_id: int, src: str, dst: str, size: int | None, reason: str | None) -> int:
    return conn.execute("INSERT INTO moves(op_id, src, dst, size, reason) VALUES (?,?,?,?,?)",
                        (op_id, src, dst, size, reason)).lastrowid


def remove_empty_dirs(paths, stop_at: list) -> int:
    """Remove now-empty parent folders of `paths`. Only folders strictly inside one of
    `stop_at` are ever removed."""
    stops = [os.path.normcase(os.path.abspath(s)) for s in stop_at]

    def inside(d):
        n = os.path.normcase(os.path.abspath(d))
        return any(n.startswith(s + os.sep) for s in stops)

    dirs = {os.path.dirname(p) for p in paths}
    removed = 0
    for d in sorted(dirs, key=len, reverse=True):
        cur = d
        while cur and inside(cur):
            try:
                if os.listdir(cur):
                    break
                os.rmdir(cur)
                removed += 1
            except OSError:
                break
            cur = os.path.dirname(cur)
    return removed


def undo(conn, op_id: int, roots: list, extra_dirs=(), progress=lambda *a: None, cancel=None) -> dict:
    """Move every file of an operation back. `extra_dirs` (e.g. quarantine) may have empty
    folders cleaned up as well. The operation only counts as undone once nothing is left to move back,
    so files that were in use can be tried again. `left` says how many those are."""
    op = conn.execute("SELECT * FROM ops WHERE id=?", (op_id,)).fetchone()
    if not op or not op["undoable"] or op["undone"]:
        return {"restored": 0, "skipped": 0, "left": 0, "paths": [], "error": "This operation can't be undone"}
    moves = conn.execute("SELECT * FROM moves WHERE op_id=? ORDER BY id DESC", (op_id,)).fetchall()
    restored = skipped = left = 0
    back = []
    stopped = False
    for i, m in enumerate(moves, 1):
        if cancel is not None and cancel.is_set():
            stopped = True
            break
        src, dst = m["src"], m["dst"]
        if os.path.exists(dst) and not os.path.exists(src):
            try:
                safe_move(dst, src, cancel)
            except OSError:
                skipped += 1
                left += 1
                continue
            db.update_path(conn, dst, src, roots)
            conn.execute("UPDATE quarantine SET state='restored' WHERE qpath=?", (dst,))
            restored += 1
            back.append(src)
        elif os.path.exists(dst):  # the old place is taken by another file
            skipped += 1
            left += 1
        elif not os.path.exists(src):  # gone, e.g. already sent to the Recycle Bin
            skipped += 1
        if i % 200 == 0:
            conn.commit()
            progress(i, len(moves), f"Undoing {i:,}/{len(moves):,}")
    remove_empty_dirs([m["dst"] for m in moves], stop_at=list(roots) + list(extra_dirs))
    if not stopped and not left:
        conn.execute("UPDATE ops SET undone=1 WHERE id=?", (op_id,))
    conn.commit()
    return {"restored": restored, "skipped": skipped, "left": left, "paths": back}
