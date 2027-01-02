"""Pets: pictures of somebody without a human face. The user says which pictures are theirs. With enough answers the sure ones are added
by themselves, see petsort; what the user says always counts more.

What the app does here is sort: pictures that look like a cat (or a dog ...), those first that are most like the ones the user said yes
to and least like the ones they said no to. All of it with the picture vectors of ai.db. No numpy here, see web/search.py."""
import datetime as dt
import heapq
import json
import math
import sqlite3
import struct
import threading
import time
from statistics import fmean

from ..core import hashing, marks
from . import store
from .people import _whole, _write

SCHEMA = (
    # looks: the vector of a picture of it from outside the library. gone: when it was removed, so that it can come back
    "CREATE TABLE IF NOT EXISTS pet (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, kind TEXT NOT NULL, cover TEXT, looks BLOB, gone REAL)",
    "CREATE TABLE IF NOT EXISTS pet_photo (pet INTEGER NOT NULL, hash TEXT NOT NULL, yes INTEGER NOT NULL, PRIMARY KEY (pet, hash))",
    # the content of a file by size and time (marks.KEY): for videos and new photos, which the AI has not looked at, and for moved ones
    "CREATE TABLE IF NOT EXISTS pet_file (key TEXT PRIMARY KEY, hash TEXT NOT NULL)",
)
KINDS = {
    "cat": ("a photo of a cat", "a close-up of a cat sleeping", "a cat sitting in a room"),
    "dog": ("a photo of a dog", "a close-up of a dog lying down", "a dog running outside"),
    "other": ("a photo of a pet animal", "a photo of a bird", "a photo of a rabbit or a hamster", "a photo of a horse", "a photo of a tortoise"),
}
NOT = ("a photo of a person", "a landscape", "a screenshot", "a document", "food", "a room", "a stuffed animal", "a drawing of an animal")
CLOSER = .01     # so much more like one of its kind than like anything else. Low, because the best come first anyway
NEAR = 3         # the closest few pictures decide, so one wrong answer or one odd picture does not
ENOUGH = 5       # from so many pictures on the app knows what "looks like it" means
TWIN = .94       # nearly the same picture
MOST = 1500      # so many pictures are compared if it is not known which ones show an animal


def ready(conn) -> None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='pet_file'").fetchone():
        for sql in SCHEMA:
            conn.execute(sql)


# ---------- the pets ----------
def get(conn, pet: int):
    ready(conn)
    r = conn.execute("SELECT id, name, kind, cover, looks FROM pet WHERE id=? AND gone IS NULL", (int(pet),)).fetchone()
    if not r:
        raise LookupError("That pet is not there any more")
    return r


def listing(conn) -> list:
    ready(conn)
    return [dict(r) for r in conn.execute("SELECT id, name, kind, cover FROM pet WHERE gone IS NULL ORDER BY id")]


def _name(conn, name, but=None) -> str:
    name = " ".join(str(name or "").split())[:80]
    if not name:
        raise ValueError("Type a name first")
    if any(r["id"] != but and r["name"].casefold() == name.casefold() for r in listing(conn)):
        raise ValueError(f"There is a pet called {name} already")
    return name


def _kind(kind) -> str:
    if kind not in KINDS:
        raise ValueError("Choose cat, dog or other")
    return kind


@_whole
def add(conn, name: str, kind: str = "cat", like=None) -> int:
    """like: the vector of a picture of it that is not in the library. It is remembered, so the best ones come first from the start."""
    ready(conn)
    _write(conn)
    looks = None if like is None else struct.pack(f"<{len(like)}e", *_unit(like))
    return conn.execute("INSERT INTO pet(name, kind, looks) VALUES (?,?,?)", (_name(conn, name), _kind(kind), looks)).lastrowid


@_whole
def edit(conn, pet: int, name: str, kind: str) -> None:
    _write(conn)
    get(conn, pet)
    conn.execute("UPDATE pet SET name=?, kind=? WHERE id=?", (_name(conn, name, int(pet)), _kind(kind), int(pet)))


@_whole
def remove(conn, pet: int) -> None:
    """Its photos stay in the library, and what was said about them is kept for restore()."""
    get(conn, pet)
    conn.execute("UPDATE pet SET gone=? WHERE id=?", (time.time(), int(pet)))


@_whole
def restore(conn, pet: int) -> None:
    _write(conn)
    r = conn.execute("SELECT name FROM pet WHERE id=? AND gone IS NOT NULL", (int(pet),)).fetchone()
    if not r:
        raise ValueError("Something else was changed since then")
    _name(conn, r["name"])
    conn.execute("UPDATE pet SET gone=NULL WHERE id=?", (int(pet),))


@_whole
def set_cover(conn, pet: int, hash_=None):
    """Returns the one before."""
    was = get(conn, pet)["cover"]
    conn.execute("UPDATE pet SET cover=? WHERE id=?", (hash_, int(pet)))
    return was


# ---------- which photos ----------
def said(conn, pet: int, yes=True) -> list:
    """Content hashes the user said yes (or no) to, the latest last."""
    return [r["hash"] for r in conn.execute("SELECT hash FROM pet_photo WHERE pet=? AND yes=? ORDER BY rowid", (int(pet), int(yes)))]


@_whole
def answer(conn, pet: int, hashes, yes) -> dict:
    """These pictures are this pet (True), are not (False), or nothing was said (None). Returns what undo_answer() needs."""
    _write(conn)
    get(conn, pet)
    now, have, was = None if yes is None else int(bool(yes)), _have(conn, pet), {}
    for h in dict.fromkeys(hashes):
        if have.get(h) != now:
            was[h] = have.get(h)
            _say(conn, pet, h, now)
    return {"pet": int(pet), "was": was, "now": now}


@_whole
def undo_answer(conn, a: dict) -> int:
    """A picture that got yet another answer since then keeps that. Returns how many were taken back."""
    _write(conn)
    pet = get(conn, a["pet"])["id"]
    have = _have(conn, pet)
    back = {h: v for h, v in a["was"].items() if have.get(h) == a["now"]}
    for h, v in back.items():
        _say(conn, pet, h, None if v is None else int(bool(v)))
    return len(back)


def _have(conn, pet) -> dict:
    return {r["hash"]: r["yes"] for r in conn.execute("SELECT hash, yes FROM pet_photo WHERE pet=?", (int(pet),))}


def _say(conn, pet, h, value) -> None:
    conn.execute("DELETE FROM pet_photo WHERE pet=? AND hash=?", (int(pet), h))  # not replaced in place: the order is the order of the answers
    if value is not None:
        conn.execute("INSERT INTO pet_photo(pet, hash, yes) VALUES (?,?,?)", (int(pet), h, value))


class Files:
    """Which content each file of the library has. A lighter copy counts as its original: lighten.link_ai() tells the AI the same, but only
    about pictures it has looked at, so this asks the library too. Then an answer also survives for videos and new photos."""

    def __init__(self, conn, ai):
        """conn: library.db, ai: ai.db"""
        ready(ai)
        self.conn, self.ai = conn, ai
        self.light = {k: r["orig_hash"] for r in conn.execute("SELECT key, was, orig_hash FROM lightened ORDER BY id") for k in (r["key"], r["was"])}
        self.seen = {r["path"]: r["hash"] for r in ai.execute("SELECT path, hash FROM seen WHERE hash IS NOT NULL")}
        self.known = {r["key"]: r["hash"] for r in ai.execute("SELECT key, hash FROM pet_file")}

    def of(self, r) -> tuple:
        """Row with path and key. Mostly one; two if the AI saw only the lighter copy. None if nobody has read the file yet."""
        h = self.light.get(r["key"]), self.seen.get(r["path"])
        return tuple(dict.fromkeys(x for x in h if x)) or ((self.known[r["key"]],) if r["key"] in self.known else ())

    def read(self, ids) -> list:
        """All hashes of these files, reading the ones nobody has read. They are remembered by size and time as well: the AI knows a file
        by its path, and loses it when it is moved until it looks again."""
        out, new = [], []
        for i in ids:
            r = self.conn.execute(f"SELECT path, {marks.KEY} AS key FROM files WHERE id=?", (int(i),)).fetchone()
            if not r:
                raise LookupError("A selected photo is not there any more")
            got = self.of(r) or (hashing.full_hash(r["path"]),)
            out += got
            new.append((r["key"], got[0]))
        with self.ai:
            self.ai.executemany("INSERT OR REPLACE INTO pet_file(key, hash) VALUES (?,?)", new)
        return list(dict.fromkeys(out))

    def find(self, hashes, pictures=False) -> dict:
        """{hash: [file id, ...]}, newest first. pictures: without videos and without what is hidden."""
        out, want = {h: [] for h in hashes}, set(hashes)
        which = f"kind='image' AND NOT {marks.HIDDEN}" if pictures else "kind IN ('image','video')"
        for r in self.conn.execute(f"SELECT id, path, {marks.KEY} AS key FROM files WHERE {which} ORDER BY date_taken DESC, id DESC"):
            for h in self.of(r):
                if h in want:
                    out[h].append(r["id"])
        return out


def mine(ai, pet: int) -> list:
    """Content hashes of its pictures: what was added by itself, then what the user said yes to."""
    from . import petsort
    return petsort.pile(ai, pet, petsort.MINE)[::-1] + said(ai, pet)


def photos(conn, ai, pet: int, yes=True) -> list:
    """Library ids of everything that is this pet, or of what the user said no to. yes="auto": only what was added by itself."""
    from . import petsort
    which = petsort.pile(ai, pet, petsort.MINE) if yes == "auto" else mine(ai, pet) if yes else said(ai, pet, False)
    return list(dict.fromkeys(i for ids in Files(conn, ai).find(which).values() for i in ids))


# ---------- sorting pictures ----------
def _unit(v) -> list:
    v = [float(x) for x in v]
    if not v or not all(map(math.isfinite, v)):
        raise ValueError("Not a picture vector")
    n = math.sqrt(math.sumprod(v, v)) or 1
    return [x / n for x in v]


def _blobs(conn, hashes) -> dict:
    out = {}
    for h in hashes:
        r = conn.execute("SELECT vec FROM embedding WHERE hash=?", (h,)).fetchone()
        if r:
            out[h] = r["vec"]
    return out


def _floats(blob) -> list:
    return _unit(struct.unpack(f"<{len(blob) // 2}e", blob))


def _table(blobs):
    """A Vectors of just these, which compares one vector with a thousand in about a millisecond."""
    from ..web.search import Vectors  # here, because that module imports this package
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE embedding (hash TEXT PRIMARY KEY, vec BLOB NOT NULL)")
        db.executemany("INSERT INTO embedding(hash, vec) VALUES (?,?)", blobs.items())
        v = Vectors()
        v.load(db)
        return v
    finally:
        db.close()


def rank(blobs: dict, pool, yes, no, looks=None, like=()) -> tuple:
    """(pool, best first, and those of them that look as much like it as its own pictures do, or None if that can't be told yet).

    blobs: {hash: vector as in ai.db} of pool, yes and no. looks: {hash: how much it looks like its kind}. like: more vectors of it.
    All cats are much alike for the model. So what they share (the middle of the pool) is taken away first, and only what makes this one
    different is compared."""
    looks, pool = looks or {}, [h for h in pool if h in blobs]
    yes, no = [h for h in yes if h in blobs], [h for h in no if h in blobs]
    if not pool:
        return [], None
    if not yes and not no and not like:
        return sorted(pool, key=lambda h: -looks.get(h, 0)), None
    table = _table({h: blobs[h] for h in (*pool, *yes, *no)})
    vec = {h: _floats(blobs[h]) for h in (*yes, *no)} | {i: _unit(v) for i, v in enumerate(like)}
    dims = len(blobs[pool[0]]) // 2
    vec = {h: v for h, v in vec.items() if len(v) == dims}
    where = table.state[0]
    mid = [fmean(c) for c in zip(*(_floats(blobs[h]) for h in pool[:400]))] if len(pool) >= 30 else [0.0] * dims
    mm = math.sumprod(mid, mid)
    to_mid = table.compare(mid)[1] if mm else [0.0] * len(where)
    size = [math.sqrt(max(1 - 2 * x + mm, 1e-6)) for x in to_mid]

    def near(group, pick):
        """{hash: likeness to the closest few of the group, without itself}"""
        rows = []
        for e in group:
            v = vec[e]
            m = math.sumprod(v, mid)
            s, n = table.compare(v)[1], math.sqrt(max(1 - 2 * m + mm, 1e-6))
            rows.append((e, [(x - a - m + mm) / (b * n) for x, a, b in zip(s, to_mid, size)]))
        out = {}
        for h in pick:
            i = where[h]
            best = heapq.nlargest(NEAR, (s[i] for e, s in rows if e != h))
            out[h] = fmean(best) if best else 0.0
        return out
    mine, other = [e for e in vec if e not in set(no)], [e for e in no if e in vec]
    both = list(dict.fromkeys((*pool, *(yes if len(yes) >= ENOUGH else ()))))
    a, b = near(mine, both), near(other, both)
    score = {h: a[h] - b[h] + looks.get(h, 0) for h in both}
    pool.sort(key=lambda h: -score[h])
    if len(yes) < ENOUGH:
        return pool, None
    own = sorted(score[h] - looks.get(h, 0) for h in yes)
    bar = max(own[len(own) // 4], 0)
    return pool, {h for h in pool if score[h] - looks.get(h, 0) >= bar}


def _varied(order, blobs, limit) -> list:
    """Without an answer yet: no ten pictures of the same moment, so that the right one is likely among the first."""
    out, have, later = [], [], []
    for h in order:
        if len(out) == limit:
            break
        v = _floats(blobs[h])
        if any(math.sumprod(v, o) > TWIN for o in have):
            later.append(h)
        else:
            out.append(h)
            have.append(v)
    return (out + later)[:limit]


def suggest(conn, pet: int, like=None, limit=60, looks=None, vectors=None, skip=(), only=None) -> list:
    """Content hashes of pictures that may be this pet, best first, without those that have an answer. like: a picture vector, or hashes of
    pictures that are like it. looks: {hash: how much it looks like its kind}, see Finder; without it everything is compared."""
    return _suggest(conn, pet, like, limit, looks, vectors, skip, only)[0]


def _suggest(conn, pet, like=None, limit=60, looks=None, vectors=None, skip=(), only=None) -> tuple:
    """(hashes, how many look very much like it or None, how many more there are)"""
    p = get(conn, pet)
    yes, no = said(conn, pet), said(conn, pet, False)
    more = [_floats(p["looks"])] if p["looks"] else []
    if like is not None and len(like):
        if isinstance(like[0], str):
            more += [_floats(b) for b in _blobs(conn, like).values()]
        else:
            more.append(_unit(like))
    vectors = vectors or _vectors(conn)
    if looks is None:
        words = known_words(conn, p["kind"])
        looks = look_like(vectors, words) if words else None
    if looks is None:  # the nearest to what is known of it, whatever they show
        mine = [_floats(b) for b in _blobs(conn, yes).values()] + more
        got = vectors.compare(_unit([fmean(c) for c in zip(*mine)])) if mine else None
        near = {h: got[1][i] for h, i in got[0].items()} if got else {}
        pool = heapq.nlargest(MOST + len(yes) + len(no), near, key=near.get)
    else:
        pool = sorted(looks, key=lambda h: -looks[h])
    out = {*yes, *no}
    pool = [h for h in pool if h not in out and (only is None or h in only)]
    blobs = _blobs(conn, (*pool, *yes, *no))
    order, likely = rank(blobs, pool, yes, no, looks, more)
    skip = set(skip)
    order = [h for h in order if h not in skip]
    got = order[:limit] if yes or no or more else _varied(order, blobs, limit)
    return got, None if likely is None else len(likely - skip), len(order) - len(got)


def _vectors(conn):
    from ..web.search import Vectors
    v = Vectors()
    v.load(conn)
    return v


# ---------- what looks like a cat ----------
def _texts(kind) -> tuple:
    return NOT + tuple(t for k in ("cat", "dog") if k != kind for t in KINDS[k][:2])


def known_words(conn, kind) -> dict | None:
    """The vectors of the descriptions, {"yes": [...], "no": [...]}. They never change, so the model is needed only once."""
    r = conn.execute("SELECT value FROM meta WHERE key=?", (f"pet_words_{kind}",)).fetchone()
    try:
        got = json.loads(r["value"]) if r else {}
        if got.get("texts") == [*KINDS[kind], *_texts(kind)] and len(got["yes"]) == len(KINDS[kind]) and len(got["no"]) == len(_texts(kind)):
            return got
    except (ValueError, AttributeError, LookupError, TypeError):
        pass
    return None


def look_like(vectors, words) -> dict | None:
    """{hash: how much more it looks like this kind of animal than like anything else}, only those that do."""
    got = [vectors.compare(v) for v in (*words["yes"], *words["no"])]
    if not got or None in got:
        return None
    n = len(words["yes"])
    a, b = ([max(x) for x in zip(*(s for _, s in part))] for part in (got[:n], got[n:]))
    return {h: a[i] - b[i] for h, i in got[0][0].items() if a[i] - b[i] > CLOSER}


class Finder:
    """vectors and encoder: those of the search. What takes long happens on its own thread, so asking never waits."""

    def __init__(self, vectors, encoder):
        self.vectors, self.encoder = vectors, encoder
        self.lock, self.thread, self.looks, self.problem = threading.Lock(), None, {}, ""  # looks: {kind: (last vector in it, {hash: score})}

    def state(self, ai, kind) -> tuple:
        """(state, {hash: score} or None). state: ready, looking (ask again in a moment), none (no picture was looked at yet), or off:
        there is no model to say what a cat is, but pictures can still be compared with each other."""
        top = ai.execute("SELECT COALESCE(MAX(rowid),0) FROM embedding").fetchone()[0]
        if not top:
            return "none", None
        with self.lock:
            upto, looks = self.looks.get(kind, (0, None))
            busy = self.thread is not None and self.thread.is_alive()
            if looks is None and self.problem == kind and not busy:
                self.problem = ""  # said once, the next visit tries again
                return "off", None
            if upto != top and not busy:
                self.thread = threading.Thread(target=self._look, args=(ai.execute("PRAGMA database_list").fetchone()[2], kind), daemon=True)
                self.thread.start()
        return ("looking", None) if looks is None else ("ready", looks)

    def _look(self, path, kind):
        done = False
        try:
            ai = store.connect(path)
            try:
                top = ai.execute("SELECT COALESCE(MAX(rowid),0) FROM embedding").fetchone()[0]
                self.vectors.load(ai)
                words = known_words(ai, kind) or self._ask(ai, kind)
                looks = words and look_like(self.vectors, words)
                if looks is not None:
                    self.looks[kind], done = (top, looks), True
            finally:
                ai.close()
        finally:
            self.problem = "" if done else kind

    def _ask(self, ai, kind):
        """The model, for the descriptions. None if there is none."""
        texts, vecs = [*KINDS[kind], *_texts(kind)], []
        for text in texts:
            while (vec := self.encoder(text)) is None:
                if self.encoder.status not in ("loading", "ready"):
                    return None
                while self.encoder.status == "loading":  # mine, or what somebody is searching for: that goes first
                    time.sleep(.05)
            vecs.append([round(float(x), 6) for x in vec])
        n = len(KINDS[kind])
        got = {"texts": texts, "yes": vecs[:n], "no": vecs[n:]}
        ai.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (f"pet_words_{kind}", json.dumps(got)))
        ai.commit()
        return got

    def more(self, conn, ai, pet: int, limit=24, skip=()) -> dict:
        """{"state", "ids", "likely", "left"}: library ids of pictures to ask about, best first. skip: ids that were shown already."""
        p = get(ai, pet)
        state, looks = self.state(ai, p["kind"])
        if state in ("looking", "none"):
            return {"state": state, "ids": [], "likely": None, "left": 0}
        if looks is None and not p["looks"] and not said(ai, pet):
            return {"state": "off", "ids": [], "likely": None, "left": 0}
        if looks is None and not self.vectors.state[1]:
            self.vectors.load(ai)
        files = Files(conn, ai)
        where, skip, shown, days = {}, {int(i) for i in skip}, set(), {}
        for r in conn.execute(f"SELECT id, path, date_taken, date_src, {marks.KEY} AS key FROM files WHERE kind='image' AND NOT {marks.HIDDEN} ORDER BY date_taken DESC, id DESC"):
            for h in files.of(r):
                where.setdefault(h, r["id"])
                if r["date_src"] not in (None, "mtime"):
                    days.setdefault(h, dt.datetime.fromisoformat(r["date_taken"]).timestamp() / 86400)
                if r["id"] in skip:
                    shown.add(h)
        from . import petsort
        if looks is not None and petsort.learn(ai, pet, [h for h in looks if h in where], days):
            ask = [h for h in petsort.pile(ai, pet, petsort.ASK) if h in where and h not in shown]
            rest = [h for h in petsort.pile(ai, pet, petsort.OTHER) if h in where and h not in shown]
            got = (ask or rest)[:limit]  # never both on one page: after the last close one there is nothing that has to be answered
            return {"state": "ready", "ids": list(dict.fromkeys(where[h] for h in got)), "likely": len(ask), "left": len(ask) + len(rest) - len(got)}
        got, likely, left = _suggest(ai, pet, None, limit, looks, self.vectors, shown, where)
        return {"state": "ready", "ids": list(dict.fromkeys(where[h] for h in got)), "likely": likely, "left": left}
