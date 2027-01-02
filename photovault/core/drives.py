"""One backup for every drive chosen for the originals (settings.phone_targets).

Each of them gets three things into its folder:
    1. the originals it does not have: of what came from the phone or Google, and of every lighter copy (phone.catch_up)
    2. a copy of the sorted library, just like on this PC (core/backup.py with its mirror and archive)
    3. what the user told the app: the index, the settings and the names of people
Before that it looks for new and moved files in the library, because the index says which originals belong to it.
Drives are found by their volume, not by their letter. What goes wrong with one never stops the other, and only a drive that got
all of it has a new "last backup". Without chosen drives it is the backup of one folder as before."""
import dataclasses
import os
import time

from . import backup, config, db, lighten, originals, phone, scanner

AWAY = "It is not connected"
DEFAULT = {"copied": 0, "updated": 0, "archived": 0, "moved": 0, "bytes": 0, "errors": 0, "lighter": 0, "beside": 0}


def _noop(*a):
    pass


def _key(t) -> str:
    return f"{t['volume']}:{os.path.normcase(t['folder'])}"


def _name(t) -> str:
    return t["name"] or t["folder"] or "Drive"


def _here(t) -> bool:
    """Still the same drive under this letter?"""
    try:
        return originals.volume_of(t["root"]) == t["volume"]
    except OSError:
        return False


def _problem(settings, t) -> str:
    """Why this drive can't get a backup now, or an empty string."""
    if t["state"] != "ready":
        return t["problem"] or AWAY
    view = backup.on_drive(settings, t["path"])
    mirror = backup.dest_for(view, settings.organized_root)
    if originals.inside(mirror, [store := os.path.join(t["path"], originals.STORE)]) or originals.inside(store, [mirror]):
        return f"The sorted library has the same name as the folder with the originals, {originals.STORE}. Rename one of them"
    problem = backup.layout_problem(view)
    if not problem and os.path.isdir(mirror) and os.listdir(mirror) and not backup.is_ours(mirror):
        # somebody's files, and a mirror would move them to the archive
        problem = f"There already is a folder {mirror} with other files. Rename it first"
    return problem


def state(conn, settings) -> list:
    """The chosen drives for the user: [{"name", "path", "free", "ready", "problem", "last"}]"""
    out = []
    for t in phone.targets(settings):
        problem, last = _problem(settings, t), db.get_meta(conn, "last_backup:" + _key(t))
        out.append({"name": _name(t), "path": t["path"], "free": t["free"], "ready": not problem, "problem": problem,
                    "last": float(last) if last else None})
    return out


def uncovered(conn, settings) -> list:
    """Library folders with files that are not in the sorted library, so the copy on the drives does not have them:
    [(folder, number of files)]"""
    roots = backup.uncovered_roots(backup.on_drive(settings, "-"))
    files = [os.path.normcase(r[0]) for r in conn.execute("SELECT path FROM files")] if roots else []
    inside = backup._norm(settings.organized_root)
    out = [(r, sum(p.startswith(backup._norm(r)) and not p.startswith(inside) for p in files)) for r in roots]
    return [x for x in out if x[1]]


def _left_out(conn, settings) -> list:
    return [f"{n:,} {'file' if n == 1 else 'files'} in {folder} {'is' if n == 1 else 'are'} not in the sorted library, so "
            f"{'it is' if n == 1 else 'they are'} not in this backup" for folder, n in uncovered(conn, settings)]


def _one(conn, settings, t, progress, cancel, yes, data) -> dict:
    """Mirror and data of one drive. {"status", "message", numbers as in backup.run(), "files": errors with single files}"""
    out = {"name": _name(t), "path": t["path"], "status": "failed", "message": "", "files": [], "ask": "", "yes": None, "notices": [], **DEFAULT}

    def failed(why, status="failed"):
        out.update(status=status, message=why)
        return out
    problem = _problem(settings, t)
    if problem:
        return failed(problem, "away" if t["state"] == "away" else "failed")
    if not _here(t):
        return failed(AWAY, "away")
    view, new = backup.on_drive(settings, t["path"]), not db.get_meta(conn, "backup_data:" + _key(t))
    try:
        r = backup.run(conn, view, lambda i, n, text="": progress(i, n, f"{out['name']}: {text}"), cancel, yes, part=True)
        out.update({k: r[k] for k in DEFAULT}, files=r["error_list"])
        if r.get("ask"):
            out.update(ask=r["ask"], yes=r["yes"])
            failed("It waits for your answer", "ask")
        elif r["status"] == "cancelled":
            return failed("Stopped. The next backup goes on from there", "cancelled")
        elif r["status"] == "ok":
            out["status"] = "ok"
        elif r["status"].startswith("failed: "):
            failed(r["status"][8:])
        else:
            n = r["errors"]
            failed(f"{n:,} {'problem' if n == 1 else 'problems'}, for example: {(r['error_list'] or ['unknown'])[0]}")
    except InterruptedError:
        return failed("Stopped. The next backup goes on from there", "cancelled")
    except (RuntimeError, OSError) as e:
        failed(str(e))
    if not _here(t):
        return failed("It was disconnected in the middle. Connect it and back up again")
    try:  # names and dates are small and can't be made again, so they also go there if something above did not work
        progress(0, 0, f"{out['name']}: Saving names, faces and dates")
        out["notices"] = backup.save_data(conn, t["path"], data, new)
        db.set_meta(conn, "backup_data:" + _key(t), time.time())
    except OSError as e:
        failed(" ".join(x for x in (out["message"] and out["message"] + ".", f"Names, faces and dates were not saved: {e}") if x))
    conn.commit()
    return out


def _look(conn, settings, progress, cancel) -> str:
    """Bring the index up to date. An empty string, or why some files of the library may be missing in it. A lighter copy that was
    moved by hand would not be found otherwise, and nobody would notice that a drive does not have its original."""
    root = settings.organized_root
    progress(0, 0, "Looking for new and moved files")
    if not originals.inside(root, settings.library_roots):
        settings = dataclasses.replace(settings, library_roots=[*settings.library_roots, root])
    try:
        lighten.settle(conn, settings)  # first put right what a crash left half done
        r = scanner.scan(settings, progress, cancel, conn)
    except InterruptedError:
        raise
    except Exception as e:  # whatever it was, the drives still get what is known. Only not a new date
        conn.rollback()
        return str(e) or e.__class__.__name__
    if not originals.inside(root, r["roots"]):  # it is back by now, but the index knows nothing of it
        return f"{root} was not there for a moment"
    bad = [p for p in r["unreadable"] if not any(os.path.normcase(p) == os.path.normcase(os.path.join(top, n)) for top in r["roots"] for n in backup.SYSTEM)]
    return f"{bad[0]} could not be read" if bad else ""


def _not_all(missing) -> str:
    """Why a drive is not complete although its mirror is. missing: see phone.catch_up(), None if the drive was not there then."""
    if missing is None:
        return "It was not connected the whole time, so originals may be missing. Back up again"
    if not missing:
        return ""
    name, why = missing[0]
    why = {phone.GONE: "it was disconnected in the middle", phone.FULL: "the drive is full"}.get(why, why)
    return f"The original of {name} is not there: {why}" if len(missing) == 1 else \
        f"{len(missing):,} originals are not there, for example {name}: {why}"


def run(conn, settings, progress=_noop, cancel=None, yes=None, data=()) -> dict:
    """Back up to all chosen drives, one after the other. `data`: SQLite files of the app besides the index. Like backup.run(), it
    only asks (`ask`, `yes`) before a large part of one copy goes to its archive; the other drives are done by then.
    Returns the sums over all drives as backup.run() does, and
        status      "ok" only if every chosen drive got everything, otherwise incomplete, cancelled or is waiting for your answer
        drives      [{"name", "path", "status": ok, away, ask, cancelled or failed, "message", "copied", ...}]
        originals   how many were brought to the drives
        left_out    texts about library files that are in no backup. Care shows that all the time, so it is no news"""
    if not settings.phone_targets:
        return backup.run(conn, settings, progress, cancel, yes, data)
    if not os.path.isdir(settings.organized_root):
        raise RuntimeError(f"Nothing was backed up. Folder not found: {settings.organized_root}")
    t0, goals = time.time(), phone.targets(settings)
    if not any(t["state"] == "ready" for t in goals):
        raise RuntimeError("Nothing was backed up. " + ". ".join(f"{_name(t)}: {_problem(settings, t)}" for t in goals))
    try:
        stale = _look(conn, settings, progress, cancel)
        later = phone.catch_up(conn, settings, progress, cancel)
    except InterruptedError:
        later = {"status": "cancelled", "files": 0, "needed": 0, "drives": []}
    got = {_key(g): g["missing"] for g in later["drives"]}
    drives = []
    for t in goals:
        if later["status"] == "cancelled" or cancel is not None and cancel.is_set():
            drives.append({"name": _name(t), "path": t["path"], "status": "cancelled", "files": [], "ask": "", "yes": None, "notices": [],
                           "message": "Stopped. The next backup goes on from there", **DEFAULT})
            continue
        mine = (yes or {}).get(_key(t)) if isinstance((yes or {}).get(_key(t)), dict) else None
        d = _one(conn, settings, t, progress, cancel, mine, data)
        why = ". ".join(x for x in (stale and f"Originals may be missing, because looking for new and moved files did not work: {stale}",
                                    _not_all(got.get(_key(t)))) if x)
        if d["status"] in ("ok", "failed", "ask") and why:
            d.update(status="failed" if d["status"] == "ok" else d["status"], message=". ".join(x for x in (d["message"], why) if x))
            d["files"] += [f"{name}: the original is not there, {x}" for name, x in got.get(_key(t)) or ()]
        if d["status"] == "ok":
            db.set_meta(conn, "last_backup:" + _key(t), time.time())
        d["key"] = _key(t)
        drives.append(d)
    lost = later["needed"]
    problems = [f"{d['name']}: {d['message']}" for d in drives if d["status"] != "ok"]
    if lost:
        problems.append(f"The originals of {lost:,} {'photo' if lost == 1 else 'photos'} were not found on any connected drive")
    ask = [d for d in drives if d["ask"]]
    last = [db.get_meta(conn, "last_backup:" + _key(t)) for t in goals]
    if all(last):  # the reminder goes by the drive that waits longest
        db.set_meta(conn, "last_backup", min(map(float, last)))
    conn.commit()
    status = "is waiting for your answer" if ask else "cancelled" if any(d["status"] == "cancelled" for d in drives) else \
        "incomplete" if problems else "ok"
    notices = [f"{d['name']}: {x}" for d in drives for x in d["notices"]]
    return {**{k: sum(d[k] for d in drives) for k in DEFAULT}, "errors": sum(d["errors"] for d in drives) + len(problems),
            "status": status, "drives": drives, "originals": later["files"],
            "error_list": (problems + [f"{d['name']}: {x}" for d in drives for x in d["files"]])[:200], "notices": notices, "left_out": _left_out(conn, settings),
            "uncovered": [x for x, _ in uncovered(conn, settings)], "missing_sources": [], "seconds": round(time.time() - t0),
            **({"ask": "\n".join(f"{d['name']}: {d['ask']}" for d in ask), "yes": {d["key"]: d["yes"] for d in ask}} if ask else {})}


# ---------- for the classic window ----------
def _views(settings) -> tuple:
    """([(name, settings for this drive)], [what is wrong with the others])"""
    good, bad = [], []
    for t in phone.targets(settings):
        problem = _problem(settings, t)
        bad.append(f"{_name(t)}: {problem}") if problem else good.append((_name(t), backup.on_drive(settings, t["path"])))
    return good, bad


def ready(settings) -> tuple:
    """(ok, message) as backup.target_ready()"""
    if not settings.phone_targets:
        return backup.target_ready(settings)
    good, bad = _views(settings)
    return bool(good), ". ".join(bad)


def _each(settings, fn) -> dict:
    """The results of fn(settings for one drive), lists and numbers put together."""
    good, bad = _views(settings)
    if not good:
        raise RuntimeError(". ".join(bad))
    out = {}
    for name, view in good:
        for k, v in fn(view, name).items():
            if k == "problems":
                v = [f"{name}: {x}" for x in v]
            out[k] = v if k not in out or isinstance(v, bool) else out[k] + v
    out["problems"] = bad + out["problems"]
    return out


def plan(settings, progress=_noop, cancel=None, conn=None) -> dict:
    if not settings.phone_targets:
        return backup.plan(settings, progress, cancel, conn)
    return _each(settings, lambda view, name: backup.plan(view, progress, cancel, conn))


def verify(settings, full=False, progress=_noop, cancel=None, conn=None) -> dict:
    if not settings.phone_targets:
        return backup.verify(settings, full, progress, cancel, conn)

    def one(view, name):
        r = backup.verify(view, full, progress, cancel, conn)
        if not os.path.isfile(os.path.join(view.backup_target, backup.DB_DIR, config.DB_FILE.name)):
            r["problems"].append("Names and dates were never saved there")
        return r
    return _each(settings, one)


def restore(settings, path) -> str:
    """backup.restore() from whichever drive this file or folder is on."""
    views = [v for _, v in _views(settings)[0]] if settings.phone_targets else []
    return backup.restore(next((v for v in views if originals.inside(path, [v.backup_target])), settings), path)
