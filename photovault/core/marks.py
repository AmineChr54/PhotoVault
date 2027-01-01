"""What the user decided about single photos: favourite, hidden, corrected date, caption.

Only the index knows this; the files are never changed. The key is size and modified time (to 1/100 s) instead of the
path, so a mark survives moving, renaming and a rebuilt index. The time is cut off, not rounded, because exFAT disks do
the same. `trusted` remembers that this file's modified time was
found to be its real date."""
import datetime as dt

from . import hashing

KEY = "(files.size || '|' || CAST(files.mtime * 100 + 0.00005 AS INTEGER))"
ROUGH = f"({KEY}, files.date_taken) IN (SELECT key, date FROM rough_dates)"  # the same: its day is only a guess
HIDDEN = f"{KEY} IN (SELECT key FROM marks WHERE hidden=1)"  # SQL condition on files


def _keys(conn, ids) -> list:
    """The keys of these files. Refuses if a different photo has the same key, since it would be marked too."""
    out, owners = [], {}
    for r in conn.execute(f"SELECT id, path, {KEY} AS k FROM files"):
        owners.setdefault(r["k"], []).append(r["path"])
        owners[r["id"]] = r["k"]
    for i in ids:
        k = owners.get(int(i))
        if k is None:
            raise LookupError("A selected photo is not there any more")
        if len(owners[k]) > 1 and len({hashing.full_hash(p) for p in owners[k]}) > 1:
            raise ValueError("Two different files can't be told apart by size and time. Leave this one out: " + owners[k][0])
        out.append(k)
    return out


def mark(conn, ids, **what) -> None:
    """mark(conn, ids, favorite=True) or hidden=True/False."""
    if not what or not set(what) <= {"favorite", "hidden"}:
        raise ValueError("Nothing to mark")
    keys = _keys(conn, ids)
    for name, value in what.items():
        conn.executemany(f"INSERT INTO marks(key, {name}) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET {name}=excluded.{name}",
                         [(k, int(bool(value))) for k in keys])
    conn.commit()


def set_caption(conn, file_id, text) -> str:
    """What the user wrote about a photo. Empty removes it. Returns the text as saved."""
    text = str(text or "").strip()[:2000]
    conn.execute("INSERT INTO marks(key, caption) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET caption=excluded.caption",
                 (_keys(conn, [file_id])[0], text or None))
    conn.commit()
    return text


def caption(conn, file_id) -> str:
    r = conn.execute(f"SELECT m.caption FROM files JOIN marks m ON m.key={KEY} WHERE files.id=?", (int(file_id),)).fetchone()
    return (r["caption"] if r else None) or ""


def _parse(value) -> dt.datetime:
    try:
        d = dt.datetime.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError("The date must look like 2019-07-01") from None
    if not 1900 <= d.year or d > dt.datetime.now() + dt.timedelta(days=2):
        raise ValueError("That date can't be right")
    return d


def set_date(conn, ids, date: str, shift: bool = False, rough: bool = False) -> int:
    """Give photos a date and return how many got it. With shift, the earliest one gets it and the others keep their
    distance to it, which is what a camera with a wrong clock needs; photos without a real date are left out then.
    A date without a time keeps each photo's own time of day. rough: the user only knows about when it was. All get this
    day, one second after the other in the order they have now, behind those already put there."""
    n = _set_date(conn, ids, date, shift, rough)
    conn.commit()
    return n


def _set_date(conn, ids, date, shift=False, rough=False) -> int:
    target = _parse(date)
    rows = [conn.execute("SELECT id, date_taken, date_src FROM files WHERE id=?", (int(i),)).fetchone() for i in ids]
    if None in rows:
        raise LookupError("A selected photo is not there any more")
    if shift:
        rows = [r for r in rows if r["date_src"] not in (None, "mtime")]
    if not rows:
        raise ValueError("None of these has a date to move. Give all of them this day instead.")
    if rough:
        rows = sorted({r["id"]: r for r in rows}.values(), key=lambda r: (r["date_taken"] or "", r["id"]))
    keys = _keys(conn, [r["id"] for r in rows])
    old = [dt.datetime.fromisoformat(r["date_taken"]) for r in rows]
    if rough:
        day = target.strftime("%Y-%m-%d")
        last = conn.execute("SELECT MAX(date) FROM rough_dates WHERE date>=? AND date<?", (day, day + "~")).fetchone()[0]
        start = dt.datetime.fromisoformat(last) + dt.timedelta(seconds=1) if last else dt.datetime.combine(target.date(), dt.time())
        new = [start + dt.timedelta(seconds=i) for i in range(len(rows))]
    elif len(str(date).strip()) == 10:
        first = min(old)
        new = [d + (target.date() - first.date()) if shift else dt.datetime.combine(target.date(), d.time()) for d in old]
    else:
        new = [d + (target - min(old)) if shift else target for d in old]
    for d in new:
        _parse(d.isoformat())
    conn.executemany("INSERT INTO marks(key, date) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET date=excluded.date",
                     [(k, d.strftime("%Y-%m-%d %H:%M:%S")) for k, d in zip(keys, new)])
    conn.executemany("DELETE FROM rough_dates WHERE key=?", [(k,) for k in keys])
    if rough:
        conn.executemany("INSERT INTO rough_dates(key, date) SELECT key, date FROM marks WHERE key=?", [(k,) for k in dict.fromkeys(keys)])
    apply_dates(conn)
    return len(rows)


def forget_dates(conn, ids) -> None:
    """Drop corrected dates (scanner.original_dates puts the original ones back). Does not commit."""
    conn.executemany("UPDATE marks SET date=NULL WHERE key=?", [(k,) for k in _keys(conn, ids)])


def dates_of(conn, ids) -> list:
    """What put_back() needs to bring these dates back later. Files with the same key are in it too: they share their date."""
    keys = set(_keys(conn, ids))
    own = dict(conn.execute("SELECT key, date FROM marks").fetchall())
    return [{"key": r["k"], "path": r["path"], "taken": r["date_taken"], "src": r["date_src"], "own": own.get(r["k"]), "rough": r["rough"]}
            for r in conn.execute(f"SELECT path, date_taken, date_src, {KEY} AS k, {ROUGH} AS rough FROM files") if r["k"] in keys]


def set_rough(conn, ids, day: str) -> tuple:
    """set_date(rough=True), and what put_back() needs: (was, now). In one step, so that nobody else's change gets into it."""
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        was = dates_of(conn, ids)
        _set_date(conn, ids, day, rough=True)
        now = dates_of(conn, ids)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return was, now


def _follow(conn, key, here) -> list:
    """The keys this photo has now: another one once there is only a lighter copy of it, or its original came back. Two, if
    only one of two identical files was made lighter."""
    seen, todo = {key}, [key]
    while todo:
        k = todo.pop(0)
        new = {r[0] for r in conn.execute("SELECT key FROM lightened WHERE was=?1 UNION SELECT was FROM lightened WHERE key=?1", (k,))} - seen
        seen |= new
        todo += sorted(new)
    return sorted(seen & here) or [key]


def with_lighter(conn, files) -> frozenset:
    """files: a set with keys in it, and maybe paths. Adds the keys of their lighter copies and of their originals."""
    files = set(files)
    if files:
        pairs = [tuple(r) for r in conn.execute("SELECT key, was FROM lightened")]
        while more := {x for two in pairs if (two[0] in files) != (two[1] in files) for x in two} - files:
            files |= more
    return frozenset(files)


def put_back(conn, was, now) -> int:
    """Undo of set_rough. was, now: dates_of() before and after it. A photo that got yet another date since then keeps that,
    also if it is the same day, which is then no longer a guess. Returns how many photos have their old date again. If there
    are none, nothing was changed."""
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")  # nobody sets a date between looking and writing
    try:
        here = {r[0] for r in conn.execute(f"SELECT {KEY} FROM files")}
        own = dict(conn.execute("SELECT key, date FROM marks").fetchall())
        rough = {tuple(r) for r in conn.execute("SELECT key, date FROM rough_dates")}
        cur = {k: _follow(conn, k, here) for k in {x["key"] for x in was}}
        same = {(x["key"], k) for x in now for k in cur.get(x["key"], ()) if own.get(k) == x["own"] and ((k, x["own"]) in rough) == bool(x["rough"])}
        back = {}
        for x in was:
            for k in cur[x["key"]]:
                if (x["key"], k) in same:
                    back.setdefault(k, {})[x["path"]] = x
        for k, files in back.items():
            x = next(iter(files.values()))
            conn.execute("UPDATE marks SET date=? WHERE key=?", (x["own"], k))
            conn.executemany("DELETE FROM rough_dates WHERE key=?", [(k,), (x["key"],)])
            if x["rough"]:
                conn.execute("INSERT INTO rough_dates(key, date) VALUES (?,?)", (k, x["taken"]))
        new = []
        for r in conn.execute(f"SELECT id, path, {KEY} AS k FROM files").fetchall():
            if r["k"] in back:  # renamed since then: its key still tells which one it was
                x = back[r["k"]].get(r["path"]) or next(iter(back[r["k"]].values()))
                new.append((x["taken"], x["src"], r["id"]))
        if not new:  # set aside, for example: this can be done once they are back
            conn.rollback()
            return 0
        conn.executemany("UPDATE files SET date_taken=?, date_src=? WHERE id=?", new)
        apply_dates(conn)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return len(new)


def adopt(conn) -> None:
    """Older versions kept dates set by hand only in the index. Take them over before files are read again."""
    conn.execute(f"""INSERT INTO marks(key, date) SELECT {KEY}, files.date_taken FROM files WHERE files.date_src='manual'
                     ON CONFLICT(key) DO UPDATE SET date=excluded.date WHERE marks.date IS NULL""")


def apply_dates(conn) -> None:
    conn.execute(f"""UPDATE files SET date_src='file' WHERE date_src='mtime'
                     AND {KEY} IN (SELECT key FROM marks WHERE trusted=1)""")
    conn.execute(f"""UPDATE files SET date_src='manual', date_taken=(SELECT date FROM marks WHERE key={KEY})
                     WHERE {KEY} IN (SELECT key FROM marks WHERE date IS NOT NULL)""")
