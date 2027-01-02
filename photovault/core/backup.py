"""Backup = mirror + safety archive.

The backup folder ends up identical to the library, but nothing on the backup disk is ever deleted:
files that were removed or changed on the laptop are moved into _Deleted_Archive\\<date> first.
Where the laptop only has a lighter copy (core/lighten.py), the original on the backup disk stays exactly where it is.
This module knows one backup folder. core/drives.py does the same for every drive chosen for the originals.
"""
import contextlib
import dataclasses
import functools
import itertools
import os
import re
import shutil
import sqlite3
import stat
import time
from pathlib import Path

from . import config, db, hashing, journal, originals

ARCHIVE = "_Deleted_Archive"
DB_DIR = "_PhotoVault_Database"
RESTORED = os.path.join(config._pictures(), "_Restored")
MTIME_SLACK = originals.MTIME_SLACK
SYSTEM = {"system volume information", "$recycle.bin"}  # at the top of every drive, belongs to Windows and can't be read
_UNFINISHED = re.compile(r"(.+)\.\d+\.pvtmp", re.S)  # what run() calls a copy until it is complete: name, process
ASK_FILES, ASK_SHARE = 20, 0.2  # ask first if more files than both of these would go from a mirror to the archive


def _noop(*a):
    pass


def _listing(root, cancel=None, errors=None, linked=None, unfinished=None):
    """{relative path: (size, mtime)}. Whatever could not be read is added to `errors` ({relative path: why}): a file that is
    merely unreadable must never be mistaken for a deleted one. `linked(folder)`: why a link must not be entered, or nothing.
    `unfinished`: a list for the copies that were cut off, they are never part of the result."""
    out = {}
    errors = {} if errors is None else errors

    def left_out(p, why):
        if why:
            errors[os.path.relpath(p, root)] = why
        return bool(why)

    def closed(p):
        return linked and (os.path.isjunction(p) or os.path.islink(p)) and left_out(p, linked(p))
    if closed(root) or not os.path.isdir(root):
        return out
    for dp, dns, fns in os.walk(root, onerror=lambda e: left_out(e.filename or root, f"Could not read: {e}")):
        if cancel is not None and cancel.is_set():
            raise InterruptedError
        if dp == root and _whole_drive(root):
            dns[:] = [d for d in dns if d.lower() not in SYSTEM]
        dns[:] = [d for d in dns if not closed(os.path.join(dp, d))]
        for n in fns:
            p = os.path.join(dp, n)
            if unfinished is not None and _UNFINISHED.fullmatch(n):
                unfinished.append(os.path.relpath(p, root))
            if n.lower() in config.IGNORE_NAMES or n.endswith(".pvtmp"):
                continue
            try:
                st = os.stat(p)
            except OSError as e:
                left_out(p, f"Could not read: {e}")
                continue
            out[os.path.relpath(p, root)] = (st.st_size, st.st_mtime)
    return out


def _whole_drive(p) -> bool:
    return any(not os.path.splitdrive(x)[1].strip("\\/") for x in (os.path.abspath(p), os.path.realpath(p)))


def _mirror_listing(src, dst, cancel=None, errors=None, unfinished=None):
    """_listing of a mirror. Nobody knows whose files are behind a link in there, so it is never entered. What is not backed
    up (any more) from a whole drive is left alone there too."""
    t = _listing(dst, cancel, errors, lambda p: f"{p} is a link, so nothing was backed up there. Remove the link, then back up again", unfinished)
    return {r: x for r, x in t.items() if r.split(os.sep)[0].lower() not in SYSTEM} if _whole_drive(src) else t


def _known(conn, settings, progress=_noop, cancel=None):
    if conn:  # this index may be newer or older than the one that made the lighter copies
        originals.merge(conn, os.path.join(settings.backup_target, DB_DIR, "library.db"))
    return originals.Known(conn, cancel, progress)


def _same_names(s, t) -> tuple:
    """(the mirror's list with the names of the library, {name in the library: name in the mirror}) where only upper and lower
    case differ. For Windows both are the same file, so it must be neither archived nor copied again."""
    low, case = {}, {}
    for r in t:
        if r not in s:
            low.setdefault(os.path.normcase(r), []).append(r)
    for r in s:
        if r not in t and len(x := low.pop(os.path.normcase(r), ())) == 1:
            case[r] = x[0]
    now = {old: r for r, old in case.items()}
    return {now.get(r, r): x for r, x in t.items()}, case


def _compare(known, src, dst, s, t, case) -> dict:
    """What differs between a folder and its mirror: {"new", "changed", "removed": relative paths, "stay": originals in the
    mirror of which the library has the lighter copy, or nothing. "beside": {relative path: other name in the mirror}}.
    Where such an original has the name of a different file, or is in a folder with that name, that file is backed up next to
    it. t and case: see _same_names()"""
    def at(root, r):
        return os.path.join(root, case.get(r, r) if root == dst else r)
    new = [r for r in s if r not in t]
    changed = [r for r in s if r in t and (s[r][0] != t[r][0] or abs(s[r][1] - t[r][1]) > MTIME_SLACK)]
    removed = [r for r in t if r not in s]
    of = {r: known.copy_of(at(src, r), s[r]) for r in new + changed}  # first, it learns which originals there are
    stay = {r: h for r in changed + removed if (h := known.keep(at(dst, r), t[r]))}
    beside, here, low, folders = {}, {os.path.normcase(r) for r in s}, {os.path.normcase(r): r for r in t}, set()
    for r in stay:
        while r := os.path.dirname(r):
            folders.add(os.path.normcase(r))
    for r in [r for r in changed if r in stay and of[r] != stay[r]] + [r for r in new if os.path.normcase(r) in folders]:
        stay.pop(r, None)
        stem, ext = os.path.splitext(r)
        for n in itertools.count(1):
            name = f"{stem} (from the library{f' {n}' if n > 1 else ''}){ext}"
            name = low.get(os.path.normcase(name), name)
            if os.path.normcase(name) not in here | folders and not (name in t and known.keep(at(dst, name), t[name])):
                break
        beside[r] = name
        (changed if r in t else new).remove(r)
        if name not in t:
            new.append(r)
        elif s[r][0] != t[name][0] or abs(s[r][1] - t[name][1]) > MTIME_SLACK:
            changed.append(r)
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


def on_drive(settings, folder):
    """The settings for a backup of the sorted library into this folder, one of settings.phone_targets on a connected drive."""
    return dataclasses.replace(settings, backup_target=folder, backup_sources=[settings.organized_root])


def places(settings, folders=()) -> tuple:
    """(mirrors, archives) of every backup: the one in the settings and those in `folders`, see on_drive(). A file there is
    no safe original for good. The archive gets emptied, and what the library loses goes there with the next backup."""
    mirrors, archives = [], []
    for s in [settings, *(on_drive(settings, f) for f in folders)]:
        if s.backup_target.strip():
            here = [dest_for(s, src) for src in s.backup_sources]
            # A library called like the folder of the originals is refused by layout_problem(), so this is no mirror
            mirrors += here if s is settings else [m for m in here if os.path.basename(m).lower() != originals.STORE.lower()]
            archives.append(os.path.join(s.backup_target, ARCHIVE))
    return mirrors, archives


def _marker(mirror) -> str:
    folder, name = os.path.split(mirror)
    return os.path.join(folder, DB_DIR, name + ".mirror")


def is_ours(mirror) -> bool:
    """Did a backup of this app make this mirror? The folder of the databases alone says nothing about it."""
    return os.path.isfile(_marker(mirror))


def _claim(mirror) -> None:
    if not is_ours(mirror):
        os.makedirs(os.path.dirname(_marker(mirror)), exist_ok=True)
        with open(_marker(mirror), "w", encoding="utf-8") as f:
            f.write(f"Photo Vault made the folder {os.path.basename(mirror)} and keeps it like the one on the PC. "
                    "Without this file it does not touch that folder.\n")


def _norm(p):
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/") + os.sep


class _Place:
    """Where a folder really is, however its path is written: upper case, links, subst drives, \\\\?\\, network paths."""

    def __init__(self, path):
        p = os.path.normcase(os.path.realpath(path))
        p = "\\\\" + p[8:] if p.startswith("\\\\?\\unc\\") else p.removeprefix("\\\\?\\")
        self.path = p.rstrip("\\/") + os.sep

    @functools.cached_property
    def ids(self) -> list:
        """What Windows calls this folder and those above it, this one first. The same for \\\\this-pc\\C$\\x and C:\\x."""
        p, up = self.path if _whole_drive(self.path) else self.path[:-1], []
        while p not in up:
            up.append(p)
            p = os.path.dirname(p)
        out = []
        for p in reversed(up):
            st = originals.stat_of(p)
            out.append((st.st_dev, st.st_ino) if st and st.st_ino else (out[-1] if out else "", os.path.basename(p) or p))
        return out[::-1]

    def inside(self, other) -> bool:
        """Is this the other folder or somewhere in it?"""
        return self.path.startswith(other.path) or \
            ("\\\\" in (self.path[:2], other.path[:2]) and other.ids[0] in self.ids)


def _sources(settings) -> list:
    """The folders to back up, without those that are listed twice or are in another one that brings them along."""
    places = [(s, _Place(s)) for s in settings.backup_sources]

    def extra(i, src, p):
        for j, (other, o) in enumerate(places):
            if i == j or not p.inside(o):
                continue
            if o.inside(p):  # the same folder: the first one counts
                if j < i:
                    return True
            elif os.path.isdir(src) and os.path.isdir(other):  # one that is not there is still reported
                return True
        return False
    return [src for i, (src, p) in enumerate(places) if not extra(i, src, p)]


def _into_backup(settings):
    """For _listing of a source: a link in it that leads to the backup, which would copy itself again on every run."""
    target = settings.backup_target
    places = [_Place(p) for p in [*(dest_for(settings, s) for s in _sources(settings)), *(os.path.join(target, d) for d in (ARCHIVE, DB_DIR)),
                                  *([] if _whole_drive(target) else [target])]]

    def linked(p):
        here = _Place(p)
        if os.path.isjunction(p) and any(here.inside(x) or x.inside(here) for x in places):  # other links are not entered anyway
            return f"{p} is a link that leads to the backup, so it was left out. Remove the link"
    return linked


def layout_problem(settings) -> str:
    """Why these folders can't be backed up together safely, or an empty string."""
    if not settings.backup_target.strip():
        return ""
    target = _Place(settings.backup_target)
    own = [_Place(os.path.join(settings.backup_target, d)) for d in (ARCHIVE, DB_DIR)]
    mirrors = []
    for src in _sources(settings):
        s, dst = _Place(src), dest_for(settings, src)
        m = _Place(dst)
        if any(m.inside(o) or o.inside(m) for o in own):
            return f"{src} has a name the backup uses itself. Rename that folder first"
        if s.inside(m) or any(s.inside(o) for o in own):
            return f"{src} is part of the backup itself. Take it off the backup list"
        if target.inside(s) or m.inside(s):
            return f"The backup folder is inside {src}, so it would back up itself. Choose another backup folder"
        if s.inside(target) and not _whole_drive(target.path):  # a whole drive may also hold other things
            return f"{src} is inside the backup folder. Choose another backup folder"
        for other, o in mirrors:
            if m.inside(o) or o.inside(m):
                name = os.path.basename(dst)
                if os.path.normcase(name) == os.path.normcase(os.path.basename(dest_for(settings, other))):
                    return f"Two backup folders are both called {name}. Rename one of them first"
                return f"{other} and {src} would be backed up into the same folder. Choose another backup folder"
        mirrors.append((src, m))
    # A backup archives what its source does not have. So nobody's originals may be in there
    for folder in [*settings.backup_sources, *settings.library_roots, settings.organized_root, settings.quarantine_dir]:
        for src, m in mirrors if folder else ():
            if _Place(folder).inside(m):
                return f"{folder} is inside the backup of {src}, which would move its files away. Choose another backup folder"
    for store in _phone_stores(settings):
        p = _Place(store)
        if any(p.inside(m) or m.inside(p) for m in [*(m for _, m in mirrors), *own]):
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


def _moves(s, t, new, removed) -> list:
    """[(old, new name)] of files that seem to be only somewhere else in the library now: same size and time, and no other file
    it could be. run() compares the contents before it believes that."""
    size = {}
    for r in removed:
        size.setdefault(t[r][0], ([], []))[0].append(r)
    for r in new:
        if s[r][0] in size:
            size[s[r][0]][1].append(r)
    out = []
    for n, (old, now) in size.items():
        like = {o: [r for r in now if abs(s[r][1] - t[o][1]) <= MTIME_SLACK] for o in old} if n and now else {}
        for o, rs in like.items():
            if len(rs) == 1 and sum(rs[0] in x for x in like.values()) == 1:
                out.append((o, rs[0]))
    return out


def _large(counts) -> list:
    """Those of [{"src", "files": how many of its mirror would be archived, "of"}] where it is a large part, see plan()."""
    def large(files, of):
        return files > ASK_FILES and files > ASK_SHARE * of
    everywhere = large(sum(g["files"] for g in counts), sum(g["of"] for g in counts))
    return [dict(g) for g in counts if g["files"] and (everywhere or large(g["files"], g["of"]))]


def _begins_with(path, part, cancel=None) -> bool:
    """Is everything in the file `part` also at the beginning of this file?"""
    with open(part, "rb") as a, open(path, "rb") as b:
        while data := a.read(hashing.CHUNK):
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            if b.read(len(data)) != data:
                return False
    return True


def _size(path) -> int:
    st = originals.stat_of(path)
    return st.st_size if st else 0


def _enough_space(settings, nbytes) -> None:
    free = shutil.disk_usage(settings.backup_target).free
    if nbytes > free - 512 * 1024**2:
        raise RuntimeError(f"Not enough space on the backup disk: need {nbytes / 1024**3:.1f} GB, free {free / 1024**3:.1f} GB")


def plan(settings, progress=_noop, cancel=None, conn=None, known=None) -> dict:
    """What a backup would do. `lighter` counts originals of lighter copies on the backup disk, they are left alone. `beside`
    counts files that are backed up under another name because such an original has theirs. `moved`: files the backup only has to
    move, too. Always pass conn: without
    it, lighter copies are only known by the marker in the files. `ask`: mirrors of which a large part would be archived.
    `problems` make a backup incomplete, `notices` don't."""
    known = known or _known(conn, settings, progress, cancel)
    result = {"sources": [], "new": 0, "changed": 0, "removed": 0, "moved": 0, "bytes": 0, "lighter": 0, "beside": 0,
              "missing_sources": [], "problems": [], "notices": [], "ask": [], "counts": [], "uncovered": uncovered_roots(settings)}
    problem = layout_problem(settings)
    if problem:
        raise RuntimeError(problem)
    going, linked = [], _into_backup(settings)
    for src in _sources(settings):
        if not os.path.isdir(src):
            result["missing_sources"].append(src)
            result["problems"].append(f"Folder not found, not backed up: {src}")
            continue
        progress(0, 0, f"Comparing {src} with backup...")
        dst = dest_for(settings, src)
        unreadable, closed, unfinished = {}, {}, []
        s = _listing(src, cancel, unreadable, linked)
        t, case = _same_names(s, _mirror_listing(src, dst, cancel, closed, unfinished))
        if not os.path.isdir(src):  # the drive dropped out while it was being listed
            result["missing_sources"].append(src)
            result["problems"].append(f"Folder disappeared, not backed up: {src}")
            continue
        result["problems"] += [*unreadable.values()][:50] + [*closed.values()][:50]
        if not s and t:
            result["problems"].append(f"{src} is empty but its backup is not, so the backup was left as it is. "
                                      "If you emptied it on purpose, take it off the backup list")
        elif not s:
            result["notices"].append(f"{src} is empty, so there was nothing to back up. "
                                     "Check that it is the right folder, or take it off the backup list")
        if not s or "." in closed:
            continue
        c = _compare(known, src, dst, s, t, case)
        new, changed, removed = c["new"], c["changed"], c["removed"]
        if unreadable:  # can't tell deleted from unreadable: archive nothing this time
            removed = []
        if closed:  # what is there is not known, so nothing may be written there
            shut = tuple(os.path.normcase(x) + os.sep for x in closed)
            new = [r for r in new if not (os.path.normcase(c["beside"].get(r, r)) + os.sep).startswith(shut)]
        moved = _moves(s, t, [r for r in new if r not in c["beside"]], removed)
        gone, come = {o for o, _ in moved}, {r for _, r in moved}
        removed, new = [r for r in removed if r not in gone], [r for r in new if r not in come]
        result["lighter"] += len(c["stay"])
        result["beside"] += len(c["beside"])
        nbytes = sum(s[r][0] for r in new + changed)
        result["sources"].append({"src": src, "dst": dst, "new": new, "changed": changed,
                                  "removed": removed, "moved": moved, "beside": c["beside"], "bytes": nbytes, "files": len(s),
                                  "case": case, "stay": set(c["stay"]), "unfinished": unfinished})
        going.append({"src": src, "files": len(removed) + len(changed), "of": len(t)})
        result["new"] += len(new)
        result["changed"] += len(changed)
        result["removed"] += len(removed)
        result["moved"] += len(moved)
        result["bytes"] += nbytes
    result["ask"], result["counts"] = _large(going), going
    if conn:
        conn.commit()
    return result


def question(ask) -> str:
    """What to ask before a large part of a backup goes to the archive."""
    return "\n".join([*(f"{a['files']:,} of {a['of']:,} files in the backup of {a['src']} are missing or different on this PC."
                        for a in ask),
                      f"The backup would move them to {ARCHIVE} on the backup disk. Nothing is deleted.",
                      "Did you move, change or remove that many files yourself? If not, cancel and check the folder first."])


def run(conn, settings, progress=_noop, cancel=None, yes=None, data=(), part=False) -> dict:
    """Mirror the sources, then save the index, the settings and `data` (other SQLite files of the app, such as the names of
    people). `part`: one of several drives, core/drives.py saves these and remembers when the last backup was.
    If a large part of a mirror would be archived, nothing is archived or copied: the result has the question in `ask`. To go on,
    call again with its `yes` ({source: number of files}). If it would be more files by then, it asks again."""
    ok, msg = target_ready(settings)
    if not ok:
        raise RuntimeError(msg)
    if not settings.backup_sources:
        raise RuntimeError("No folders to back up - add one under Backup")
    known = _known(conn, settings, progress, cancel)
    p = plan(settings, progress, cancel, conn, known)
    if not p["sources"]:
        raise RuntimeError("Nothing was backed up. " + ". ".join(p["problems"] + p["notices"]))
    os.makedirs(settings.backup_target, exist_ok=True)
    _enough_space(settings, p["bytes"])

    def unanswered():
        return [a for a in p["ask"] if a["files"] > (yes or {}).get(a["src"], 0)]
    ask = unanswered()
    if ask:
        return {"copied": 0, "updated": 0, "archived": 0, "moved": 0, "errors": 0, "error_list": [question(ask)], "bytes": 0,
                "status": "is waiting for your answer", "lighter": p["lighter"], "beside": p["beside"], "seconds": 0,
                "missing_sources": p["missing_sources"], "uncovered": p["uncovered"], "notices": p["notices"],
                "ask": question(ask), "yes": {a["src"]: a["files"] for a in p["ask"]}}

    t0 = time.time()
    bid = conn.execute("INSERT INTO backups(ts_start, target, status) VALUES (?,?,?)",
                       (t0, settings.backup_target, "running")).lastrowid
    conn.commit()
    stamp = time.strftime("%Y-%m-%d_%H%M%S")
    archive_root = os.path.join(settings.backup_target, ARCHIVE, stamp)
    copied = updated = archived = moved = errors = 0
    done_bytes = 0
    error_list = []
    status = "ok"

    @functools.cache
    def check(folder, dst_root):
        """Links were left out of the list. This is the last look before anything there is moved or written."""
        if not _Place(folder).inside(_Place(dst_root)):
            raise OSError("a link in the backup leads somewhere else, so nothing was changed there. Remove the link")

    def regular(path):
        """Only files are ever moved there, never a folder with whatever is in it, or a link."""
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("there is a folder or a link with this name in the backup, it was left alone")
        return st

    def archive(dst_root, src_name, rel):
        old = os.path.join(dst_root, rel)
        check(os.path.dirname(old), dst_root)
        st = regular(old)
        if known.keep(old, (st.st_size, st.st_mtime)):  # looked at again: this is the moment that counts
            raise OSError("the original of a lighter copy is there, it was left alone")
        journal.safe_move(old, journal.unique_dest(os.path.join(archive_root, src_name, rel)))

    def renamed(a, b, folder=False):
        """The index knows originals by their place, so it follows."""
        drive, now = os.path.splitdrive(os.path.abspath(b))
        was, volume = os.path.splitdrive(os.path.abspath(a))[1], originals.volume_of(b)
        conn.execute("UPDATE OR REPLACE originals SET path=?, rel=? WHERE volume=? AND rel=?", (drive + now, now, volume, was))
        if folder:
            conn.execute("UPDATE OR REPLACE originals SET path=?1||substr(rel,?2), rel=?3||substr(rel,?2) WHERE volume=?4 AND substr(rel,1,?2)=?5",
                         (drive + now, len(was) + 1, now, volume, was + os.sep))
        conn.commit()

    def clean(src_root, dst_root, unfinished):
        """Take away what an earlier backup was copying when the drive was unplugged. Only where the library still has that file and
        nothing else is in the copy, byte for byte."""
        for rel in unfinished:
            stop()
            tmp, src = os.path.join(dst_root, rel), os.path.join(src_root, _UNFINISHED.fullmatch(rel)[1])
            with contextlib.suppress(OSError):
                check(os.path.dirname(tmp), dst_root)
                regular(tmp)
                if os.path.isfile(src) and _begins_with(src, tmp, cancel):
                    os.remove(tmp)
        stop()  # suppressed above

    def recase(dst_root, rel, old, stays) -> int:
        """The same file with other upper and lower case, also in the names of its folders. Only the looks: if it does not work, the
        file is still found under its new name."""
        n, want, have = 0, rel.split(os.sep), old.split(os.sep)
        for i, (w, h) in enumerate(zip(want, have)):
            last = i == len(want) - 1
            here = os.path.join(dst_root, *want[:i])
            if w == h or last and stays or not last and (here, w) in cased:
                continue
            cased.add((here, w))
            with contextlib.suppress(OSError):
                check(here, dst_root)
                os.rename(os.path.join(here, h), os.path.join(here, w))  # refuses if that is another file
                renamed(os.path.join(here, h), os.path.join(here, w), not last)
                n += 1
        return n

    def shift(src, dst_root, old, rel) -> str:
        """Move a file inside the mirror, if it certainly is the one the library has under the new name: "moved". Otherwise nothing
        is changed: "taken" (something has the new name), "other" (not the same content), or "copy" (the old file has to stay, or
        it can't be read or moved, so the library's file has to be copied). OSError: the library's file can't be read."""
        a, b = os.path.join(dst_root, old), os.path.join(dst_root, rel)
        for p in (a, b):
            check(os.path.dirname(p), dst_root)
        if os.path.lexists(b):
            return "taken"
        h = hashing.full_hash(src, cancel)
        try:
            st = regular(a)
            if known.keep(a, (st.st_size, st.st_mtime)):
                return "copy"
            if hashing.full_hash(a, cancel) != h:
                return "other"
            journal.safe_move(a, b)
        except InterruptedError:
            raise
        except OSError:
            return "copy"
        renamed(a, b)
        return "moved"

    def wrong(rel, e, src_root) -> bool:
        """Note what went wrong with a file. True: its whole folder is gone, so nothing more is done with this source."""
        nonlocal errors
        errors += 1
        error_list.append(f"{rel}: {e}")
        if not os.path.isdir(settings.backup_target):
            raise RuntimeError("The backup disk was disconnected") from e
        return lost(src_root)

    def lost(src_root) -> bool:
        if os.path.isdir(src_root):
            return False
        if src_root not in p["missing_sources"]:
            p["missing_sources"].append(src_root)
            p["problems"].append(f"Folder disappeared during the backup: {src_root}")
        return True

    def stop():
        if cancel is not None and cancel.is_set():
            raise InterruptedError

    cased, waiting = set(), []
    try:
        for s in p["sources"]:
            if is_ours(s["dst"]):
                clean(s["src"], s["dst"], s["unfinished"])
            _claim(s["dst"])
        # First what only gets another name there. Nothing is archived or copied yet
        for s, count in zip(list(p["sources"]), p["counts"]):
            src_root, dst_root = s["src"], s["dst"]
            for rel, old in s["case"].items():
                stop()
                moved += recase(dst_root, rel, old, rel in s["stay"])
            todo, i, gone, other = s["moved"], 0, False, []
            while todo and not gone:
                taken, copy = [], []
                for old, rel in todo:
                    stop()
                    i += 1
                    progress(min(i, len(s["moved"])), len(s["moved"]), f"Moving in the backup {min(i, len(s['moved'])):,}/{len(s['moved']):,}")
                    try:
                        what = shift(os.path.join(src_root, rel), dst_root, old, rel)
                    except InterruptedError:
                        raise
                    except OSError as e:  # unreadable is not deleted: the old file stays where it is
                        if gone := wrong(rel, e, src_root):
                            break
                        continue
                    moved += what == "moved"
                    if what != "moved":
                        {"taken": taken, "other": other, "copy": copy}[what].append((old, rel))
                journal.remove_empty_dirs([os.path.join(dst_root, o) for o, _ in s["moved"]], stop_at=[dst_root])
                if len(taken) == len(todo):  # nobody will make room any more
                    other, taken = other + taken, []
                s["new"] += [rel for _, rel in copy]
                todo = taken
            s["removed"] += [old for old, _ in other]  # like any other file: the old one to the archive, the new one copied
            s["new"] += [rel for _, rel in other]
            count["files"] += len(other)
            if gone:
                p["sources"].remove(s)
        if any(s["moved"] for s in p["sources"]):  # some of them may have to be copied and archived after all
            p["new"] = sum(len(s["new"]) for s in p["sources"])
            p["bytes"] = sum(_size(os.path.join(s["src"], r)) for s in p["sources"] for r in s["new"] + s["changed"])
            _enough_space(settings, p["bytes"])
            p["ask"] = _large(p["counts"])
            waiting = unanswered()
        for s in [] if waiting else p["sources"]:
            src_root, dst_root = s["src"], s["dst"]
            src_name = os.path.basename(dst_root)
            if lost(src_root):
                continue
            for rel in s["removed"]:
                stop()
                try:
                    archive(dst_root, src_name, rel)
                    archived += 1
                except OSError as e:
                    if wrong(rel, e, src_root):
                        break
            journal.remove_empty_dirs([os.path.join(dst_root, r) for r in s["removed"]], stop_at=[dst_root])

            changed = set(s["changed"])
            for rel in s["new"] + s["changed"]:
                stop()
                src, to = os.path.join(src_root, rel), s["beside"].get(rel, rel)
                dst = os.path.join(dst_root, to)
                tmp = f"{dst}.{os.getpid()}.pvtmp"
                try:
                    st = os.stat(src)
                    check(os.path.dirname(dst), dst_root)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    h = hashing.copy_with_hash(src, tmp, cancel)
                    if hashing.full_hash(tmp, cancel) != h:
                        raise OSError("verification failed (copy differs from original)")
                    os.utime(tmp, (st.st_atime, st.st_mtime))
                    if os.path.isdir(dst):  # only if nothing is in it
                        journal.remove_empty_dirs([os.path.join(dst, "x")], stop_at=[dst_root])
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
                    with contextlib.suppress(OSError):
                        os.remove(tmp)
                    if wrong(rel, e, src_root):
                        break
                n = copied + updated
                if n % 20 == 0 or done_bytes == p["bytes"]:
                    el = time.time() - t0
                    speed = done_bytes / el if el > 0 else 0
                    eta = (p["bytes"] - done_bytes) / speed if speed > 0 else 0
                    progress(done_bytes // 1024**2, max(1, p["bytes"] // 1024**2),
                             f"Backing up {n:,}/{p['new'] + p['changed']:,} files - "
                             f"{speed / 1024**2:.0f} MB/s - {_fmt_eta(eta)} left")
        if not part and not waiting:
            p["notices"] += save_data(conn, settings.backup_target, data, not db.get_meta(conn, "last_backup"))
    except InterruptedError:
        status = "cancelled"
    except Exception as e:
        status = f"failed: {e}"
        error_list.append(str(e))
        errors += 1
    if p["problems"]:
        errors += len(p["problems"])
        error_list[:0] = p["problems"]
    if waiting and status == "ok":
        status = "is waiting for your answer"
        error_list.insert(0, question(waiting))
    elif status == "ok" and p["problems"]:
        status = "incomplete"  # never "ok", and last_backup stays as it was
    elif status == "ok" and errors:
        status = "done with errors"
    conn.execute("UPDATE backups SET ts_end=?, copied=?, updated=?, archived=?, bytes=?, errors=?, status=? "
                 "WHERE id=?", (time.time(), copied, updated, archived, done_bytes, errors, status, bid))
    if status in ("ok", "done with errors") and not part:
        db.set_meta(conn, "last_backup", time.time())
    db.new_op(conn, "backup", f"Backup to {settings.backup_target}: {copied:,} new, {updated:,} updated, "
                              f"{archived:,} archived, {errors:,} errors ({status})"
                              + (f", {moved:,} moved" if moved else "")
                              + (f", {p['lighter']:,} originals of lighter copies left alone" if p["lighter"] else ""), False)
    conn.commit()
    return {"copied": copied, "updated": updated, "archived": archived, "moved": moved, "errors": errors,
            "error_list": error_list[:200], "bytes": done_bytes, "status": status, "lighter": p["lighter"], "beside": p["beside"],
            "missing_sources": p["missing_sources"], "uncovered": p["uncovered"], "notices": p["notices"],
            "seconds": round(time.time() - t0),
            **({"ask": question(waiting), "yes": {a["src"]: a["files"] for a in p["ask"]}} if status == "is waiting for your answer" else {})}


def _fmt_eta(sec):
    sec = int(sec)
    if sec >= 3600:
        return f"{sec // 3600}h {sec % 3600 // 60}m"
    if sec >= 60:
        return f"{sec // 60}m {sec % 60}s"
    return f"{sec}s"


_WORTH = {"files": "photos and videos", "marks": "favourites, captions and dates", "face": "faces", "face WHERE person_id IS NOT NULL": "named faces",
          "person": "people", "pet_photo": "pictures of pets"}


def _worth(path) -> dict | None:
    """How much of what can't be made again is in this database: {what: number}. None if it can't be read."""
    out = {}
    try:
        c = sqlite3.connect(Path(os.path.abspath(path)).as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            c.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
            for what in _WORTH:
                with contextlib.suppress(sqlite3.OperationalError):  # not in this one
                    out[what] = c.execute(f"SELECT COUNT(*) FROM {what}").fetchone()[0]
        finally:
            c.close()
    except sqlite3.Error:
        return None
    return out


def _dated(there) -> str:
    stem, ext = os.path.splitext(there)
    return journal.unique_dest(f"{stem} until {time.strftime('%Y-%m-%d')}{ext}")


def _snapshot(source, there) -> list:
    """A checked copy of an open database. The last one stays beside it, and if that is from today, the one from before. If there
    was much more in the last one, it gets a dated name and stays for good. Returns what the user should know about that."""
    notices = []
    tmp, before = there + ".pvtmp", " (before)".join(os.path.splitext(there))
    for p in (tmp, tmp + "-journal"):
        if os.path.exists(p):
            os.remove(p)
    try:
        out = sqlite3.connect(tmp)
        try:
            source.backup(out)
            out.execute("PRAGMA journal_mode=DELETE")
            if out.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise OSError(f"{os.path.basename(there)} could not be saved, the copy is damaged")
        finally:
            out.close()
        with open(tmp, "r+b") as f:
            os.fsync(f.fileno())
        if os.path.exists(there):
            was, now = _worth(there), _worth(tmp) or {}
            less = [(text, n, now.get(k, 0)) for k, text in _WORTH.items() if (n := (was or {}).get(k, 0)) and
                    now.get(k, 0) * 2 < n and (n >= 10 or not now.get(k, 0))]
            if less:
                keep = _dated(there)
                os.rename(there, keep)
                notices.append(f"There are far fewer {less[0][0]} than in the last backup, {less[0][2]:,} instead of {less[0][1]:,}. "
                               f"The copy from before stays there as {os.path.basename(keep)}")
            elif not os.path.exists(before) or was is not None and time.time() - os.path.getmtime(there) > 86400:
                os.replace(there, before)
        os.replace(tmp, there)
    except sqlite3.Error as e:
        raise OSError(f"{os.path.basename(there)} could not be saved: {e}") from e
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.remove(tmp)
    return notices


def save_data(conn, target, data=(), new_index=False) -> list:
    """Everything the user told the app: the index, the settings and the other SQLite files in `data`, as checked copies.
    new_index: this index never was in this backup, so keep what the lost one knew. Returns notices for the user."""
    d = os.path.join(target, DB_DIR)
    os.makedirs(d, exist_ok=True)
    conn.commit()
    there = os.path.join(d, "library.db")
    if new_index:
        for p in (there, *(os.path.join(d, os.path.basename(x)) for x in data if os.path.isfile(x))):
            if os.path.exists(p):
                os.rename(p, _dated(p))
    notices = _snapshot(conn, there)
    for x in data:
        if os.path.isfile(x):  # the AI may never have been set up
            source = sqlite3.connect(Path(os.path.abspath(x)).as_uri() + "?mode=ro", uri=True, timeout=30)
            try:
                notices += _snapshot(source, os.path.join(d, os.path.basename(x)))
            finally:
                source.close()
    if config.SETTINGS_FILE.exists():
        tmp = os.path.join(d, "settings.json.pvtmp")
        shutil.copy2(config.SETTINGS_FILE, tmp)
        os.replace(tmp, os.path.join(d, "settings.json"))
    return notices


def verify(settings, full=False, progress=_noop, cancel=None, conn=None) -> dict:
    """quick: compare names/sizes/dates. full: also compare file contents (slow). `lighter` counts the files that are a
    lighter copy here and in full on the backup; full then compares that with the content the original had. Always pass conn."""
    ok, msg = target_ready(settings)
    if not ok:
        raise RuntimeError(msg)
    missing, different, extra = [], [], []
    problems, linked = [x for x in [layout_problem(settings)] if x], _into_backup(settings)
    checked = lighter = 0
    known = _known(conn, settings, progress, cancel)
    for src in _sources(settings):
        if not os.path.isdir(src):
            problems.append(f"Folder not found: {src}")
            continue
        dst = dest_for(settings, src)
        progress(0, 0, f"Listing {src}...")
        unreadable, closed = {}, {}
        s = _listing(src, cancel, unreadable, linked)
        t, case = _same_names(s, _mirror_listing(src, dst, cancel, closed))
        problems += [*unreadable.values()][:50] + [*closed.values()][:50]
        if not s:
            problems.append(f"{src} is empty, so there was nothing to check")
        c = _compare(known, src, dst, s, t, case)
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
    for src in _sources(settings):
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
