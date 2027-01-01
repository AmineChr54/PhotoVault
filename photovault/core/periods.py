"""Periods: life chapters and trips. A period is a name plus a date range; photos belong to it by date,
so nothing is moved or written to the files. Periods may overlap (a trip inside a chapter)."""
import bisect
import datetime as dt
import random

from .marks import HIDDEN, ROUGH

KINDS = ("chapter", "trip")
# Only photos and videos with a real date (a file's modified time says nothing about when it was taken).
DATED = f"kind IN ('image','video') AND date_src IS NOT NULL AND date_src<>'mtime' AND NOT {HIDDEN}"


def _day(value, name):
    try:
        return dt.date.fromisoformat(str(value).strip()).isoformat()
    except ValueError:
        raise ValueError(f"{name} must be a date like 2019-07-01") from None


def save(conn, name, first_day, last_day=None, kind="chapter", period_id=None) -> int:
    """Create or change a period. last_day None means it is still going on."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the period a name")
    if kind not in KINDS:
        raise ValueError(f"Unknown kind: {kind}")
    first = _day(first_day, "First day")
    last = _day(last_day, "Last day") if last_day else None
    if last and last < first:
        raise ValueError("The last day is before the first day")
    if period_id is None:
        period_id = conn.execute("INSERT INTO periods(name, first_day, last_day, kind) VALUES (?,?,?,?)",
                                 (name, first, last, kind)).lastrowid
    elif not conn.execute("UPDATE periods SET name=?, first_day=?, last_day=?, kind=? WHERE id=?",
                          (name, first, last, kind, period_id)).rowcount:
        raise ValueError("That period no longer exists")
    conn.commit()
    return period_id


def remove(conn, period_id) -> None:
    """Forget the period. Its photos are not touched."""
    conn.execute("DELETE FROM periods WHERE id=?", (period_id,))
    conn.commit()


def set_cover(conn, period_id, file_id) -> None:
    """Keep this photo as the cover. None: a different one each time again."""
    conn.execute("UPDATE periods SET cover=? WHERE id=?", (file_id, period_id))
    conn.commit()


def on_this_day(conn, today=None, without=frozenset(), no_cover=frozenset(), odd=frozenset()) -> list:
    """Photos taken on this day of the year in earlier years, newest year first: day, years ago, count and a cover, any of its photos.
    `without` are paths to leave out, for example photos of people the user has hidden. `no_cover` are paths
    that only are the cover if there is nothing else. `odd` are ids (junk.no_memories): a day with nothing else is no memory."""
    today = today or dt.date.today()
    days = {}
    for r in conn.execute(f"SELECT id, path, kind, camera, date_taken FROM files WHERE {DATED} AND NOT {ROUGH} AND substr(date_taken,6,5)=? "
                          "AND date_taken<? ORDER BY date_taken", (today.strftime("%m-%d"), today.isoformat())):
        if r["path"] not in without:
            days.setdefault(r["date_taken"][:10], []).append(r)
    out = []
    for day, rows in sorted(days.items(), reverse=True):
        if all(r["id"] in odd for r in rows):
            continue
        # A photo from a camera says more about the day than a screenshot or a forwarded picture.
        good = [r for r in rows if r["path"] not in no_cover and r["id"] not in odd] or rows
        best = [r for r in good if r["kind"] == "image" and r["camera"]] or [r for r in good if r["kind"] == "image"] or good
        out.append({"day": day, "years": today.year - int(day[:4]), "count": len(rows), "cover": random.choice(best)["id"]})
    return out


def at(conn, day) -> int | None:
    """The period to show a photo of this day in: a chapter rather than a trip."""
    r = conn.execute("SELECT id FROM periods WHERE first_day<=? AND (last_day IS NULL OR last_day>=?) "
                     "ORDER BY kind<>'chapter', first_day DESC LIMIT 1", (day, day)).fetchone()
    return r["id"] if r else None


def listing(conn, without=frozenset(), odd=frozenset()) -> list:
    """All periods, newest first, with photo count and a cover: the photo the user chose ("fixed"), else a different one each
    time, and up to six more to show beside it ("pics"). `without` are paths that are not shown by chance. They count all the same.
    `odd` are ids of pictures that are no memories (junk.no_memories): neither shown nor counted, but listed in "others".
    "photos": how many of those counted are pictures, not videos."""
    rows = conn.execute(f"SELECT id, path, kind, camera, date_taken FROM files WHERE {DATED} AND date_taken IS NOT NULL "
                        "ORDER BY date_taken").fetchall()
    days = [r["date_taken"] for r in rows]
    out = []
    for p in conn.execute("SELECT * FROM periods ORDER BY first_day DESC, id DESC").fetchall():
        mine = rows[bisect.bisect_left(days, p["first_day"]):bisect.bisect_left(days, (p["last_day"] or "9999-12-31") + " 99")]
        others, mine = [r["id"] for r in mine if r["id"] in odd], [r for r in mine if r["id"] not in odd]
        fixed = bool(p["cover"] and conn.execute(f"SELECT 1 FROM files WHERE id=? AND NOT {HIDDEN}", (p["cover"],)).fetchone())
        free = [r for r in mine if r["kind"] == "image" and r["path"] not in without]
        free = [r["id"] for r in free if r["camera"]] or [r["id"] for r in free]  # rather no screenshots and forwarded pictures
        cover = p["cover"] if fixed else random.choice(free) if free else None
        pics = [i for i in random.sample(free, min(7, len(free))) if i != cover][:6]
        out.append({"id": p["id"], "name": p["name"], "first_day": p["first_day"], "last_day": p["last_day"],
                    "kind": p["kind"], "count": len(mine), "cover": cover, "fixed": fixed, "pics": pics,
                    "photos": sum(r["kind"] == "image" for r in mine), "others": others})
    return out
