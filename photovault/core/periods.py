"""Periods: life chapters and trips. A period is a name plus a date range; photos belong to it by date,
so nothing is moved or written to the files. Periods may overlap (a trip inside a chapter)."""
import datetime as dt

from .marks import HIDDEN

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
    conn.execute("UPDATE periods SET cover=? WHERE id=?", (file_id, period_id))
    conn.commit()


def on_this_day(conn, today=None, without=frozenset()) -> list:
    """Photos taken on this day of the year in earlier years, newest year first: day, years ago, count and a cover.
    `without` are paths to leave out, for example photos of people the user has hidden."""
    today = today or dt.date.today()
    days = {}
    for r in conn.execute(f"SELECT id, path, kind, camera, date_taken FROM files WHERE {DATED} AND substr(date_taken,6,5)=? "
                          "AND date_taken<? ORDER BY date_taken", (today.strftime("%m-%d"), today.isoformat())):
        if r["path"] not in without:
            days.setdefault(r["date_taken"][:10], []).append(r)
    out = []
    for day, rows in sorted(days.items(), reverse=True):
        # A photo from a camera says more about the day than a screenshot or a forwarded picture.
        best = [r for r in rows if r["kind"] == "image" and r["camera"]] or [r for r in rows if r["kind"] == "image"] or rows
        out.append({"day": day, "years": today.year - int(day[:4]), "count": len(rows), "cover": best[len(best) // 2]["id"]})
    return out


def _range(p):
    return p["first_day"], (p["last_day"] or "9999-12-31") + " 99"


def listing(conn) -> list:
    """All periods, newest first, with photo count and a cover photo id."""
    out = []
    for p in conn.execute("SELECT * FROM periods ORDER BY first_day DESC, id DESC").fetchall():
        rng = _range(p)
        n = conn.execute(f"SELECT COUNT(*) FROM files WHERE {DATED} AND date_taken>=? AND date_taken<?", rng).fetchone()[0]
        cover = p["cover"]
        if cover and not conn.execute(f"SELECT 1 FROM files WHERE id=? AND NOT {HIDDEN}", (cover,)).fetchone():
            cover = None
        if not cover and n:
            row = conn.execute(f"SELECT id FROM files WHERE {DATED} AND kind='image' AND date_taken>=? AND date_taken<? "
                               "ORDER BY (camera IS NULL), date_taken LIMIT 1 OFFSET "
                               f"(SELECT COUNT(*)/2 FROM files WHERE {DATED} AND kind='image' AND camera IS NOT NULL "
                               "AND date_taken>=? AND date_taken<?)", rng + rng).fetchone()
            cover = row["id"] if row else None
        out.append({"id": p["id"], "name": p["name"], "first_day": p["first_day"], "last_day": p["last_day"],
                    "kind": p["kind"], "count": n, "cover": cover})
    return out
