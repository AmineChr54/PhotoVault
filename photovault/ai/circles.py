"""Circles: people who belong together, such as a school class or friends from university. Somebody can be in several. The page
suggests some from who is in photos together and when, and nothing is saved until the user says so. Only SQL, used by the
interface. undo.py takes changes back."""
import statistics
from collections import defaultdict
from datetime import date
from itertools import combinations, islice

from . import family, people
from .people import _whole, _write

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS circle (id INTEGER PRIMARY KEY, name TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS circle_person (circle INTEGER NOT NULL, person INTEGER NOT NULL, PRIMARY KEY (circle, person))",
    # groups the user does not want to see as a suggestion again
    "CREATE TABLE IF NOT EXISTS not_circle (id INTEGER NOT NULL, person INTEGER NOT NULL, PRIMARY KEY (id, person))",
    # in the database, so that it also works when an older version joins two people: ids can be given out again
    "CREATE TRIGGER IF NOT EXISTS circle_goes_with_person AFTER DELETE ON person BEGIN "
    "DELETE FROM circle_person WHERE person=OLD.id; DELETE FROM not_circle WHERE person=OLD.id; END",
)
DAYS = 2  # so many different days in one photo, otherwise two people only happened to be there
CLOSE = .6  # of all pairs in a suggestion so many were in a photo together
APART = 730  # days between two times of a life
MOST = 20


def ready(conn) -> None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='circle_goes_with_person'").fetchone():
        for sql in SCHEMA:
            conn.execute(sql)


# ---------- reading ----------
def _members(conn) -> dict:
    """{circle: [person]} without hidden people. They keep their place for when they are shown again."""
    out = defaultdict(list)
    for r in conn.execute("SELECT c.circle, c.person FROM circle_person c JOIN person p ON p.id=c.person WHERE p.hidden=0 AND p.kind='' "
                          "ORDER BY (SELECT COUNT(DISTINCT hash) FROM face WHERE person_id=p.id AND rejected=0) DESC, p.id"):
        out[r["circle"]].append(r["person"])
    return out


def _who(conn, ids) -> list:
    """What the page shows of people."""
    out = []
    for i in ids:
        r = conn.execute("SELECT p.name, COUNT(DISTINCT f.hash) photos FROM person p LEFT JOIN face f ON f.person_id=p.id AND f.rejected=0 "
                         "WHERE p.id=? GROUP BY p.id", (i,)).fetchone()
        out.append({"id": i, "name": family.shown(r["name"]), "face": next(iter(people.person_faces(conn, i, 1)), None), "photos": r["photos"]})
    return out


def _photos(conn, ids) -> dict:
    """{photo: who of them is in it}"""
    out = defaultdict(set)
    for r in conn.execute(f"SELECT hash, person_id FROM face WHERE rejected=0 AND person_id IN ({','.join(map(str, map(int, ids)))})"):
        out[r["hash"]].add(r["person_id"])
    return out


def _friends(conn) -> set:
    """Who can be suggested: people with a real name who are not family."""
    kin = family.in_tree(conn) | {r["id"] for r, _ in family._noted(conn, ())}
    return {r["id"] for r in conn.execute("SELECT id, name, kind FROM person WHERE hidden=0") if people.real_name(r)} - kin


def _together(conn, ids) -> dict:
    """{(a, b): days on which both are in one photo}. All photos without a date count as one day."""
    day = {r["hash"]: (r["date_taken"] or "")[:10] for r in conn.execute("SELECT hash, date_taken FROM photo")}
    out = defaultdict(set)
    for h, who in _photos(conn, ids).items():
        for pair in combinations(sorted(who), 2):
            out[pair].add(day.get(h, ""))
    return out


def _middle(days):
    """The day in the middle, as a number, or None without dates."""
    n = []
    for d in days:
        try:
            n.append(date.fromisoformat(d).toordinal())
        except ValueError:
            pass
    return statistics.median(n) if n else None


def _groups(days, need) -> list:
    """Sets of people out of threes who were all in photos with each other. Two threes with two people in common are one group, if
    the others know each other too or were there around the same time: who shares a flat and a class has two circles."""
    near = defaultdict(set)
    for (a, b), d in days.items():
        if len(d) >= need:
            near[a].add(b)
            near[b].add(a)

    def both(a, b):
        return days.get((min(a, b), max(a, b)), set())
    # who knows everybody, but those don't know each other, would make one circle of all: they join at the end
    hubs = {p for p, o in near.items() if len(o) >= 8 and sum(b in near[a] for a, b in combinations(sorted(o), 2)) < .35 * len(o) * (len(o) - 1) / 2}
    up = {}

    def top(t):
        while up[t] != t:
            t = up[t]
        return t
    threes = defaultdict(list)
    for (a, b), d in sorted(days.items()):
        if len(d) < need or {a, b} & hubs:
            continue
        for c in sorted(near[a] & near[b] - hubs):
            t = tuple(sorted((a, b, c)))
            up.setdefault(t, t)
            when = _middle(both(a, c) | both(b, c))
            for other, o_when in threes[a, b]:
                if other in near[c] or when is None or o_when is None or abs(when - o_when) <= APART:
                    up[top(t)] = top(tuple(sorted((a, b, other))))
            threes[a, b].append((c, when))
    out = defaultdict(set)
    for t in up:
        out[top(t)] |= set(t)
    return [g | {h for h in hubs if len(near[h] & g) >= .6 * len(g)} for g in out.values()]


def _close(days, group) -> float:
    return sum(p in days for p in combinations(sorted(group), 2)) / (len(group) * (len(group) - 1) / 2)


def suggest(conn, limit=6) -> list:
    """Who may belong together, the surest first: [{"people": see _who(), "first", "last": years}]. Nothing is saved. Left out
    is what is mostly in a circle already, or what the user said no to."""
    ready(conn)
    family.ready(conn)
    days, found, todo = _together(conn, _friends(conn)), [], [(DAYS, None)]
    while todo:  # a loose group is looked at again, with more days together needed
        need, inside = todo.pop()
        for g in _groups({p: d for p, d in days.items() if inside is None or set(p) <= inside}, need):
            if len(g) <= MOST and _close(days, g) >= CLOSE:
                found.append(g)
            elif need < 30:
                todo.append((need + 1, g))
    known, no = [set(m) for m in _members(conn).values()], defaultdict(set)
    for r in conn.execute("SELECT id, person FROM not_circle"):
        no[r["id"]].add(r["person"])

    def strength(g):
        return sum(len(days.get(p, ())) for p in combinations(sorted(g), 2))
    out = []
    for g in sorted(found, key=lambda g: (-strength(g), sorted(g))):
        if any(len(g & k) >= .6 * len(g) for k in known) or any(len(g & n) > .5 * len(g) for n in no.values()) or any(len(g & o) > .5 * len(g) for o, _ in out):
            continue
        out.append((g, _years(d for p in combinations(sorted(g), 2) for d in days.get(p, ()))))
    return [{"people": sorted(_who(conn, g), key=lambda p: (-p["photos"], p["id"])), **y} for g, y in out[:limit]]


def _years(days) -> dict:
    """From when to when. Single days far off don't count, their date is often wrong."""
    d = sorted(x for x in days if x)
    return {"first": d[len(d) // 20][:4], "last": d[-1 - len(d) // 20][:4]} if d else {"first": None, "last": None}


def listing(conn) -> list:
    """All circles: [{"id", "name", "people", "first", "last"}], the one with the most people first."""
    ready(conn)
    who, out = _members(conn), []
    for r in conn.execute("SELECT id, name FROM circle"):
        ids = who.get(r["id"], [])
        out.append({"id": r["id"], "name": r["name"], "people": _who(conn, ids), **_years(d for x in _together(conn, ids).values() for d in x)})
    return sorted(out, key=lambda c: (-len(c["people"]), c["name"].casefold()))


def circle(conn, cid: int) -> dict:
    """One circle: {"id", "name", "people", "maybe": who else is often in photos with them, "together": photos with two or more
    of them, "all": photos of any of them}. Photos are hashes."""
    ready(conn)
    family.ready(conn)
    name, ids = _name(conn, cid), _members(conn).get(cid, [])
    photos = _photos(conn, ids)
    n, mine = defaultdict(int), set(ids)
    for (a, b), d in _together(conn, _friends(conn) | mine).items():
        if len(d) >= DAYS and (a in mine) != (b in mine):
            n[b if a in mine else a] += 1
    maybe = sorted((i for i in n if n[i] >= max(2, len(ids) / 3)), key=lambda i: (-n[i], i))[:6]
    return {"id": cid, "name": name, "people": _who(conn, ids), "maybe": _who(conn, maybe), "together": {h for h, w in photos.items() if len(w) > 1}, "all": set(photos)}


def top(conn) -> dict:
    """The two cards on top of the People page: {"family": {"people", "waiting", "faces"}, "friends": {"circles", "people", "ideas", "faces"}}"""
    ready(conn)
    family.ready(conn)
    me, tree = family.me(conn), family.in_tree(conn)
    shown = [r["id"] for r in conn.execute("SELECT id, name FROM person WHERE hidden=0 ORDER BY id=? DESC, "
                                           "(SELECT COUNT(*) FROM face WHERE person_id=person.id AND rejected=0) DESC, id", (me,))
             if r["id"] in tree and not family.UNKNOWN.fullmatch(r["name"])]
    noted = [r["id"] for r, _ in family._noted(conn, tree)]
    kin = {"people": len(shown), "waiting": len(noted), "faces": _faces(conn, shown or noted)}
    who = _members(conn)
    ids = list(dict.fromkeys(m[k] for k in range(max(map(len, who.values()), default=0)) for m in who.values() if k < len(m)))  # some of every circle
    names = [r["name"] for r in conn.execute("SELECT name FROM circle ORDER BY id")]
    ideas = [] if names else suggest(conn)
    return {"family": kin, "friends": {"circles": names, "people": len(ids), "ideas": len(ideas), "faces": _faces(conn, ids or [p["id"] for s in ideas for p in s["people"]])}}


def _faces(conn, ids) -> list:
    out = (people.person_faces(conn, i, 1) for i in ids)
    return [f[0] for f in islice((f for f in out if f), 7)]


# ---------- changing ----------
def _name(conn, cid) -> str:
    r = conn.execute("SELECT name FROM circle WHERE id=?", (cid,)).fetchone()
    if not r:
        raise ValueError("That circle is not there any more")
    return r["name"]


def _called(conn, text, but=None) -> str:
    text = " ".join(str(text or "").split())
    if not text:
        raise ValueError("Type a name first")
    if any(r["name"].casefold() == text.casefold() for r in conn.execute("SELECT name FROM circle WHERE id IS NOT ?", (but,))):
        raise ValueError(f"There is a circle called {text} already")
    return text


def _put(conn, cid, ids) -> None:
    for i in ids:
        r = conn.execute("SELECT name, hidden, kind FROM person WHERE id=?", (int(i),)).fetchone()
        if not r or r["hidden"] or r["kind"] or family.UNKNOWN.fullmatch(r["name"]):
            raise ValueError("People have changed. Open this page again")
        conn.execute("INSERT OR IGNORE INTO circle_person(circle, person) VALUES (?,?)", (cid, int(i)))


@_whole
def make(conn, name: str, ids=()) -> int:
    ready(conn)
    _write(conn)
    cid = conn.execute("INSERT INTO circle(name) VALUES (?)", (_called(conn, name),)).lastrowid
    _put(conn, cid, ids)
    return cid


@_whole
def add(conn, cid: int, ids=(), name="") -> list:
    """Puts people into a circle: by id, or whoever is called `name`. Returns their ids."""
    ready(conn)
    _write(conn)
    _name(conn, cid)
    ids = [int(i) for i in ids]
    if str(name or "").strip():
        who = family._find(conn, str(name).strip())
        if who is None:
            raise ValueError(f"Nobody is called {str(name).strip()} yet. Name their face under People first")
        ids.append(who)
    if not ids:
        raise ValueError("Choose somebody first")
    _put(conn, cid, ids)
    return ids


@_whole
def take_out(conn, cid: int, pid: int) -> None:
    ready(conn)
    _write(conn)
    if not conn.execute("DELETE FROM circle_person WHERE circle=? AND person=?", (cid, pid)).rowcount:
        raise ValueError("They are not in this circle any more")


@_whole
def rename(conn, cid: int, name: str) -> None:
    ready(conn)
    _write(conn)
    _name(conn, cid)
    conn.execute("UPDATE circle SET name=? WHERE id=?", (_called(conn, name, cid), cid))


@_whole
def remove(conn, cid: int) -> None:
    """Only the circle. The people and their photos stay."""
    ready(conn)
    _write(conn)
    _name(conn, cid)
    conn.execute("DELETE FROM circle_person WHERE circle=?", (cid,))
    conn.execute("DELETE FROM circle WHERE id=?", (cid,))


@_whole
def merge(conn, src: int, dst: int) -> None:
    """Everybody in src is in dst, and src is gone."""
    ready(conn)
    _write(conn)
    _name(conn, src), _name(conn, dst)
    if src == dst:
        raise ValueError("That is the same circle")
    conn.execute("INSERT OR IGNORE INTO circle_person(circle, person) SELECT ?, person FROM circle_person WHERE circle=?", (dst, src))
    conn.execute("DELETE FROM circle_person WHERE circle=?", (src,))
    conn.execute("DELETE FROM circle WHERE id=?", (src,))


@_whole
def refuse(conn, ids) -> None:
    """These people are no circle, so they are not suggested again."""
    ready(conn)
    _write(conn)
    ids = {int(i) for i in ids}
    if len(ids) < 2:
        raise ValueError("Choose somebody first")
    n = conn.execute("SELECT COALESCE(MAX(id),0)+1 FROM not_circle").fetchone()[0]
    conn.executemany("INSERT INTO not_circle(id, person) SELECT ?1, id FROM person WHERE id=?2", [(n, i) for i in ids])


def moved(conn, src: int, dst: int) -> None:
    """src and dst turned out to be one person: dst takes over the places of src. Part of people.take_over(), before src is
    deleted, so it does not commit."""
    ready(conn)
    _write(conn)
    conn.execute("UPDATE OR IGNORE circle_person SET person=? WHERE person=?", (dst, src))
    conn.execute("UPDATE OR IGNORE not_circle SET person=? WHERE person=?", (dst, src))


# ---------- for learn.join() and its undo ----------
PLACES = ("circle_person", "circle"), ("not_circle", "id")


def places(conn, *ids) -> dict:
    """Where these people are: {table: [[circle, person]]}"""
    ready(conn)
    return {t: [list(r) for r in conn.execute(f"SELECT {c}, person FROM {t} WHERE person IN ({','.join(map(str, map(int, ids)))})")] for t, c in PLACES}


def part(conn, a: int, b: int, was: dict) -> None:
    """a and b are two people again. was: their places() before. b is back wherever a still is."""
    now = places(conn, a)
    for t, c in PLACES:
        before = was.get(t, [])
        for g in [g for g, p in before if p == b and [g, a] in now[t]]:
            conn.execute(f"INSERT OR IGNORE INTO {t}({c}, person) VALUES (?,?)", (g, b))
            if [g, a] not in before:
                conn.execute(f"DELETE FROM {t} WHERE {c}=? AND person=?", (g, a))
