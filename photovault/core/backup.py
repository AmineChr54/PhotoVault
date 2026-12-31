"""Backup = mirror + safety archive.

The backup folder ends up identical to the library, but nothing on the backup disk is ever deleted:
files that were removed or changed on the laptop are moved into _Deleted_Archive\\<date> first.
Where the laptop only has a lighter copy (core/lighten.py), the original on the backup disk stays exactly where it is.
"""
import itertools
import os
import re
import shutil
import sqlite3
import time

from . import config, db, hashing, journal, originals

ARCHIVE = "_Deleted_Archive"
DB_DIR = "_PhotoVault_Database"
RESTORED = os.path.join(config._pictures(), "_Restored")
MTIME_SLACK = originals.MTIME_SLACK


def _noop(*a):
    pass


def _listing(root, cancel=None, errors=None):
    """{relative path: (size, mtime)}. Whatever could not be read is added to `errors`: a file that is
    merely unreadable must never be mistaken for a deleted one."""
    out = {}
    errors = [] if errors is None else errors
    if not os.path.isdir(root):
        return out
    for dp, dns, fns in os.walk(root, onerror=lambda e: errors.append(str(e))):
        if cancel is not None and cancel.is_set():
            raise InterruptedError
        for n in fns:
            if n.lower() in config.IGNORE_NAMES or n.endswith(".pvtmp"):
                continue
            p = os.path.join(dp, n)
            try:
                st = os.stat(p)
            except OSError as e:
                errors.append(str(e))
                continue
            out[os.path.relpath(p, root)] = (st.st_size, st.st_mtime)
    return out


def _known(conn, settings, progress=_noop, cancel=None):
    if conn:  # this index may be newer or older than the one that made the lighter copies
        originals.merge(conn, os.path.join(settings.backup_target, DB_DIR, "library.db"))
    return originals.Known(conn, cancel, progress)


def _compare(known, src, dst, s, t) -> dict:
    """What differs between a folder and its mirror: {"new", "changed", "removed": relative paths, "stay": originals in the
    mirror of which the library has the lighter copy, or nothing. "beside": {relative path: other name in the mirror}}.
    Where such an original has the name of a different file, that file is backed up next to it."""
    def at(root, r):
        return os.path.join(root, r)
    new = [r for r in s if r not in t]
    changed = [r for r in s if r in t and (s[r][0] != t[r][0] or abs(s[r][1] - t[r][1]) > MTIME_SLACK)]
    removed = [r for r in t if r not in s]
    of = {r: known.copy_of(at(src, r), s[r]) for r in new + changed}  # first, it learns which originals there are
    stay = {r: h for r in changed + removed if (h := known.keep(at(dst, r), t[r]))}
    beside, here = {}, {os.path.normcase(r) for r in s}
    for r in [r for r in changed if r in stay and of[r] != stay[r]]:
        del stay[r]
        stem, ext = os.path.splitext(r)
        for n in itertools.count(1):
            name = f"{stem} (from the library{f' {n}' if n > 1 else ''}){ext}"
            if os.path.normcase(name) not in here and not (name in t and known.keep(at(dst, name), t[name])):
                break
        beside[r] = name
        if name not in t:
            new.append(r)
        elif s[r][0] != t[name][0] or abs(s[r][1] - t[name][1]) > MTIME_SLACK:
            continue
        changed.remove(r)
    used = set(beside.values())
    return {"new": new, "changed": [r for r in changed if r not in stay], "beside": beside, "stay": stay,
            "removed": [r for r in removed if r not in stay and r not in used]}


def target_ready(settings):
    """(ok, message) - is the backup disk connected?"""
    if not settings.backup_target.strip():
        return False, "No backup folder chosen yet - pick one under Backup > Backup to"
    drive = os.path.splitdrive(settings.backup_target)[0]
    if drive and not os.path.exists(drive + "\\"):
        return False, f"Backup disk {drive} is not connected"
    return True, ""


def dest_for(settings, source):
    """Mirror folder of a source. A whole drive gets its own folder too, never the target folder itself."""
    path = os.path.abspath(source)
    name = os.path.basename(path.rstrip("\\/")) or "Drive_" + re.sub(r"\W", "", os.path.splitdrive(path)[0])
    return os.path.join(settings.backup_target, name)


def _norm(p):
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/") + os.sep


def layout_problem(settings) -> str:
    """Why these folders can't be backed up together safely, or an empty string."""
    seen = {}
    target = _norm(settings.backup_target)
    for src in settings.backup_sources:
        dst = _norm(dest_for(settings, src))
        if dst in (_norm(os.path.join(settings.backup_target, d)) for d in (ARCHIVE, DB_DIR)):
            return f"{src} has a name the backup uses itself. Rename that folder first"
        if target.startswith(_norm(src)):
            return f"The backup folder is inside {src}, so it would back up itself"
        if _norm(src).startswith(dst) or dst.startswith(_norm(src)):
            return f"{src} is part of the backup itself"
        if dst in seen and seen[dst] != _norm(src):
            return f"Two backup folders are both called {os.path.basename(dst.rstrip(os.sep))}. Rename one of them first"
        seen[dst] = _norm(src)
    mirrors = [*seen, *(os.path.join(settings.backup_target, d) for d in (ARCHIVE, DB_DIR))]
    for store in _phone_stores(settings):
        if any(originals.inside(store, [m]) or originals.inside(m, [store]) for m in mirrors):  # also through links
            return f"The originals from the phone are in {store}, where this backup puts its own files. " \
                   "Choose another backup folder"
    return ""


def _phone_stores(settings) -> list:
    """The folders with originals from the phone that are on the backup disk. They may be the only ones there are."""
    root = os.path.splitdrive(os.path.realpath(settings.backup_target))[0] + os.sep  # it may be a link to another drive
    if not settings.phone_targets or not settings.backup_target.strip() or not os.path.exists(root):
        return []
    volume = originals.volume_of(root)
    return [os.path.join(root, t["folder"], originals.STORE) for t in settings.phone_targets if t["volume"] == volume]


def missing_sources(settings) -> list:
    """Backup source folders that are not there right now (moved, renamed, drive unplugged)."""
    return [s for s in settings.backup_sources if not os.path.isdir(s)]


def uncovered_roots(settings) -> list:
    """Library folders (and the organized folder) that no backup source includes."""
    sources = [_norm(s) for s in settings.backup_sources]
    out = []
    for root in [*settings.library_roots, settings.organized_root]:
        if root and os.path.isdir(root) and not any(_norm(root).startswith(s) for s in sources) \
                and _norm(root) not in [_norm(o) for o in out]:
            out.append(root)
    return out


def plan(settings, progress=_noop, cancel=None, conn=None, known=None) -> dict:
    """What a backup would do. `lighter` counts originals of lighter copies on the backup disk, they are left alone. `beside`
    counts files that are backed up under another name because such an original has theirs. Always pass conn: without
    it, lighter copies are only known by the marker in the files."""
    known = known or _known(conn, settings, progress, cancel)
    result = {"sources": [], "new": 0, "changed": 0, "removed": 0, "bytes": 0, "lighter": 0, "beside": 0,
              "missing_sources": [], "problems": [], "uncovered": uncovered_roots(settings)}
    problem = layout_problem(settings)
    if problem:
        raise RuntimeError(problem)
    for src in settings.backup_sources:
        if not os.path.isdir(src):
            result["missing_sources"].append(src)
            result["problems"].append(f"Folder not found, not backed up: {src}")
            continue
        progress(0, 0, f"Comparing {src} with backup...")
        dst = dest_for(settings, src)
        unreadable = []
        s = _listing(src, cancel, unreadable)
        t = _listing(dst, cancel)
        if not os.path.isdir(src):  # the drive dropped out while it was being listed
            result["missing_sources"].append(src)
            result["problems"].append(f"Folder disappeared, not backed up: {src}")
            continue
        if not s and t:
            result["problems"].append(f"{src} is empty but its backup is not, so the backup was left as it is. "
                                      "If you emptied it on purpose, take it off the backup list")
            continue
        c = _compare(known, src, dst, s, t)
        new, changed, removed = c["new"], c["changed"], c["removed"]
        if unreadable:  # can't tell deleted from unreadable: archive nothing this time
            removed = []
            result["problems"] += [f"Could not read: {u}" for u in unreadable[:50]]
        result["lighter"] += len(c["stay"])
        result["beside"] += len(c["beside"])
        nbytes = sum(s[r][0] for r in new + changed)
        result["sources"].append({"src": src, "dst": dst, "new": new, "changed": changed,
                                  "removed": removed, "beside": c["beside"], "bytes": nbytes, "files": len(s)})
        result["new"] += len(new)
        result["changed"] += len(changed)
        result["removed"] += len(removed)
        result["bytes"] += nbytes
    if conn:
        conn.commit()
    return result


def run(conn, settings, progress=_noop, cancel=None) -> dict:
    ok, msg = target_ready(settings)
    if not ok:
        raise RuntimeError(msg)
    if not settings.backup_sources:
        raise RuntimeError("No folders to back up - add one under Backup")
    known = _known(conn, settings, progress, cancel)
    p = plan(settings, progress, cancel, conn, known)
    if not p["sources"]:
        raise RuntimeError("Nothing was backed up. " + ". ".join(p["problems"]))
    os.makedirs(settings.backup_target, exist_ok=True)
    free = shutil.disk_usage(settings.backup_target).free
    if p["bytes"] > free - 512 * 1024**2:
        raise RuntimeError(f"Not enough space on the backup disk: need {p['bytes'] / 1024**3:.1f} GB, "
                           f"free {free / 1024**3:.1f} GB")

    t0 = time.time()
    bid = conn.execute("INSERT INTO backups(ts_start, target, status) VALUES (?,?,?)",
                       (t0, settings.backup_target, "running")).lastrowid
    conn.commit()
    stamp = time.strftime("%Y-%m-%d_%H%M%S")
    archive_root = os.path.join(settings.backup_target, ARCHIVE, stamp)
    copied = updated = archived = errors = 0
    done_bytes = 0
    error_list = []
    status = "ok"

    def archive(dst_root, src_name, rel):
        old = os.path.join(dst_root, rel)
        st = os.stat(old)
        if known.keep(old, (st.st_size, st.st_mtime)):  # looked at again: this is the moment that counts
            raise OSError("the original of a lighter copy is there, it was left alone")
        journal.safe_move(old, journal.unique_dest(os.path.join(archive_root, src_name, rel)))

    try:
        for s in p["sources"]:
            src_root, dst_root = s["src"], s["dst"]
            src_name = os.path.basename(dst_root)
            for rel in s["removed"]:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError
                try:
                    archive(dst_root, src_name, rel)
                    archived += 1
                except OSError as e:
                    errors += 1
                    error_list.append(f"{rel}: {e}")
            journal.remove_empty_dirs([os.path.join(dst_root, r) for r in s["removed"]], stop_at=[dst_root])

            changed = set(s["changed"])
            for rel in s["new"] + s["changed"]:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError
                src, to = os.path.join(src_root, rel), s["beside"].get(rel, rel)
                dst = os.path.join(dst_root, to)
                tmp = f"{dst}.{os.getpid()}.pvtmp"
                try:
                    st = os.stat(src)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    h = hashing.copy_with_hash(src, tmp, cancel)
                    if hashing.full_hash(tmp, cancel) != h:
                        raise OSError("verification failed (copy differs from original)")
                    os.utime(tmp, (st.st_atime, st.st_mtime))
                    if os.path.exists(dst):  # also when it was not listed: never replace without archiving
                        archive(dst_root, src_name, to)
                    if rel in changed:
                        updated += 1
                    else:
                        copied += 1
                    os.replace(tmp, dst)
                    done_bytes += st.st_size
                except InterruptedError:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                    raise
                except OSError as e:
                    errors += 1
                    error_list.append(f"{rel}: {e}")
                    if os.path.exists(tmp):
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
                    if not os.path.isdir(settings.backup_target):
                        raise RuntimeError("The backup disk was disconnected") from e
                    if not os.path.isdir(src_root):
                        p["missing_sources"].append(src_root)
                        p["problems"].append(f"Folder disappeared during the backup: {src_root}")
                        break
                n = copied + updated
                if n % 20 == 0 or done_bytes == p["bytes"]:
                    el = time.time() - t0
                    speed = done_bytes / el if el > 0 else 0
                    eta = (p["bytes"] - done_bytes) / speed if speed > 0 else 0
                    progress(done_bytes // 1024**2, max(1, p["bytes"] // 1024**2),
                             f"Backing up {n:,}/{p['new'] + p['changed']:,} files - "
                             f"{speed / 1024**2:.0f} MB/s - {_fmt_eta(eta)} left")
        _copy_database(conn, settings)
    except InterruptedError:
        status = "cancelled"
    except Exception as e:
        status = f"failed: {e}"
        error_list.append(str(e))
        errors += 1
    if p["problems"]:
        errors += len(p["problems"])
        error_list[:0] = p["problems"]
    if status == "ok" and p["problems"]:
        status = "incomplete"  # never "ok", and last_backup stays as it was
    elif status == "ok" and errors:
        status = "done with errors"
    conn.execute("UPDATE backups SET ts_end=?, copied=?, updated=?, archived=?, bytes=?, errors=?, status=? "
                 "WHERE id=?", (time.time(), copied, updated, archived, done_bytes, errors, status, bid))
    if status in ("ok", "done with errors"):
        db.set_meta(conn, "last_backup", time.time())
    db.new_op(conn, "backup", f"Backup to {settings.backup_target}: {copied:,} new, {updated:,} updated, "
                              f"{archived:,} archived, {errors:,} errors ({status})"
                              + (f", {p['lighter']:,} originals of lighter copies left alone" if p["lighter"] else ""), False)
    conn.commit()
    return {"copied": copied, "updated": updated, "archived": archived, "errors": errors,
            "error_list": error_list[:200], "bytes": done_bytes, "status": status, "lighter": p["lighter"], "beside": p["beside"],
            "missing_sources": p["missing_sources"], "uncovered": p["uncovered"],
            "seconds": round(time.time() - t0)}


def _fmt_eta(sec):
    sec = int(sec)
    if sec >= 3600:
        return f"{sec // 3600}h {sec % 3600 // 60}m"
    if sec >= 60:
        return f"{sec // 60}m {sec % 60}s"
    return f"{sec}s"


def _copy_database(conn, settings):
    d = os.path.join(settings.backup_target, DB_DIR)
    os.makedirs(d, exist_ok=True)
    conn.commit()
    there = os.path.join(d, "library.db")
    if os.path.exists(there) and not db.get_meta(conn, "last_backup"):  # this index is new: keep what the lost one knew
        os.rename(there, journal.unique_dest(os.path.join(d, f"library until {time.strftime('%Y-%m-%d')}.db")))
    out = sqlite3.connect(there)
    with out:
        conn.backup(out)
    out.close()
    if config.SETTINGS_FILE.exists():
        shutil.copy2(config.SETTINGS_FILE, os.path.join(d, "settings.json"))


def verify(settings, full=False, progress=_noop, cancel=None, conn=None) -> dict:
    """quick: compare names/sizes/dates. full: also compare file contents (slow). `lighter` counts the files that are a
    lighter copy here and in full on the backup; full then compares that with the content the original had. Always pass conn."""
    ok, msg = target_ready(settings)
    if not ok:
        raise RuntimeError(msg)
    missing, different, extra, problems = [], [], [], []
    checked = lighter = 0
    known = _known(conn, settings, progress, cancel)
    for src in settings.backup_sources:
        if not os.path.isdir(src):
            problems.append(f"Folder not found: {src}")
            continue
        dst = dest_for(settings, src)
        progress(0, 0, f"Listing {src}...")
        unreadable = []
        s = _listing(src, cancel, unreadable)
        t = _listing(dst, cancel, unreadable)
        problems += [f"Could not read: {u}" for u in unreadable[:50]]
        if not s:
            problems.append(f"{src} is empty, so there was nothing to check")
        c = _compare(known, src, dst, s, t)
        extra += [os.path.join(dst, r) for r in c["removed"]]
        items = list(s.items())
        for i, (rel, (size, mtime)) in enumerate(items, 1):
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            to = c["beside"].get(rel, rel)
            if to not in t:
                missing.append(os.path.join(src, rel))
                continue
            if rel in c["stay"]:
                lighter += 1
                try:
                    if full and hashing.full_hash(os.path.join(dst, rel), cancel) != c["stay"][rel]:
                        different.append(os.path.join(src, rel))
                except OSError:
                    different.append(os.path.join(src, rel))
            elif t[to][0] != size:
                different.append(os.path.join(src, rel))
            elif full:
                try:
                    if hashing.full_hash(os.path.join(src, rel), cancel) != hashing.full_hash(os.path.join(dst, to), cancel):
                        different.append(os.path.join(src, rel))
                except OSError:
                    different.append(os.path.join(src, rel))
            checked += 1
            if full and i % 50 == 0:
                progress(i, len(items), f"Checking file contents {i:,}/{len(items):,}")
    if conn:
        conn.commit()
    return {"checked": checked, "lighter": lighter, "missing": missing, "different": different, "extra": extra, "full": full,
            "missing_sources": missing_sources(settings), "problems": problems, "uncovered": uncovered_roots(settings)}


def restore(settings, backup_path: str) -> str:
    """Copy one file or folder from the backup back to the laptop. Never overwrites: if the
    original location is taken, it goes to <Pictures>\\_Restored instead. Returns where it went."""
    bp = os.path.abspath(backup_path)
    original = None
    for src in settings.backup_sources:
        dst_root = os.path.abspath(dest_for(settings, src))
        if os.path.normcase(bp) == os.path.normcase(dst_root) or os.path.normcase(bp).startswith(os.path.normcase(dst_root) + os.sep):
            original = os.path.join(src, os.path.relpath(bp, dst_root))
            break
    if original is None or os.path.exists(original):
        original = os.path.join(RESTORED, time.strftime("%Y-%m-%d_%H%M%S"), os.path.basename(bp))
    if os.path.isdir(bp):
        shutil.copytree(bp, original, dirs_exist_ok=False)
    else:
        os.makedirs(os.path.dirname(original), exist_ok=True)
        shutil.copy2(bp, original)
    return original


def history(conn, limit=50):
    return conn.execute("SELECT * FROM backups ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
