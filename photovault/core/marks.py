"""What the user decided about single photos: favourite, hidden, corrected date.

Only the index knows this; the files are never changed. The key is size and modified time instead of the path, so
a mark survives moving, renaming and a rebuilt index."""
import datetime as dt

KEY = "(files.size || '|' || CAST(ROUND(files.mtime) AS INTEGER))"
HIDDEN = f"{KEY} IN (SELECT key FROM marks WHERE hidden=1)"  # SQL condition on files


def _keys(conn, ids) -> list:
    out = []
    for i in ids:
        r = conn.execute(f"SELECT {KEY} FROM files WHERE id=?", (int(i),)).fetchone()
        if not r:
            raise LookupError("A selected photo is not there any more")
        out.append(r[0])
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


def _parse(value) -> dt.datetime:
    try:
        d = dt.datetime.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError("The date must look like 2019-07-01") from None
    if not 1900 <= d.year or d > dt.datetime.now() + dt.timedelta(days=2):
        raise ValueError("That date can't be right")
    return d


def set_date(conn, ids, date: str, shift: bool = False) -> None:
    """Give photos a date. With shift, the earliest one gets it and the others keep their distance to it, which is
    what a camera with a wrong clock needs. A date without a time keeps each photo's own time of day."""
    keys, target = _keys(conn, ids), _parse(date)
    old = [dt.datetime.fromisoformat(conn.execute("SELECT date_taken FROM files WHERE id=?", (int(i),)).fetchone()[0]) for i in ids]
    if not old:
        return
    if len(str(date).strip()) == 10:
        first = min(old)
        new = [d + (target.date() - first.date()) if shift else dt.datetime.combine(target.date(), d.time()) for d in old]
    else:
        new = [d + (target - min(old)) if shift else target for d in old]
    for d in new:
        _parse(d.isoformat())
    conn.executemany("INSERT INTO marks(key, date) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET date=excluded.date",
                     [(k, d.strftime("%Y-%m-%d %H:%M:%S")) for k, d in zip(keys, new)])
    apply_dates(conn)
    conn.commit()


def clear_date(conn, ids) -> list:
    """Forget the corrected date. Returns the paths, to be indexed again."""
    conn.executemany("UPDATE marks SET date=NULL WHERE key=?", [(k,) for k in _keys(conn, ids)])
    conn.commit()
    return [conn.execute("SELECT path FROM files WHERE id=?", (int(i),)).fetchone()[0] for i in ids]


def apply_dates(conn) -> None:
    conn.execute(f"""UPDATE files SET date_src='manual', date_taken=(SELECT date FROM marks WHERE key={KEY})
                     WHERE {KEY} IN (SELECT key FROM marks WHERE date IS NOT NULL)""")
