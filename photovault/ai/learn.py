"""Learns from what the user said about faces, only on this PC.

The face model itself stays as it is. On top of it, this learns from the faces named by hand
    - in which ways one and the same person looks different in this library (age, light, angle), and looks less at those
    - from every "no", and from what is no real person, whom a face must not be given to
    - how sure is sure enough, from all there is to know about a face and its photo: see sure.py
Only faces it is almost certain about are named. What is more likely right than wrong becomes a question, see questions(), and nobody is
asked about the rest. A face without eyes, nose and mouth to go by (people.NO_CLUE) never gets a name by itself: half of those were wrong."""
import bisect
import functools
import heapq
import importlib.util
import json
import math
from datetime import datetime

from . import eras, people
from .people import ASSIGN_THRESHOLD, _load_faces, _whole, _write

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS question (face_id INTEGER PRIMARY KEY, person_id INTEGER NOT NULL, score REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS same_person (a INTEGER NOT NULL, b INTEGER NOT NULL, score REAL NOT NULL, PRIMARY KEY (a, b))",
    "CREATE TABLE IF NOT EXISTS not_same (a INTEGER NOT NULL, b INTEGER NOT NULL, PRIMARY KEY (a, b))",
    "CREATE TABLE IF NOT EXISTS unlikely (face_id INTEGER PRIMARY KEY)",  # looks like nobody with a name, found out by learn()
    "CREATE TRIGGER IF NOT EXISTS unlikely_goes_with_face AFTER DELETE ON face BEGIN DELETE FROM unlikely WHERE face_id=OLD.id; END",
    "CREATE TRIGGER IF NOT EXISTS question_goes_with_person AFTER DELETE ON person BEGIN DELETE FROM question WHERE person_id=OLD.id; "
    "DELETE FROM same_person WHERE OLD.id IN (a, b); DELETE FROM not_same WHERE OLD.id IN (a, b); END",
)
ENOUGH = 200, 5  # faces named by hand, and people with at least 4 of them: below that there is nothing to learn from
NOBODY = -1
SAME = .45  # two people who are this alike on average may be one


def ready(conn) -> None:
    if conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('question_goes_with_person', 'unlikely_goes_with_face')").fetchone()[0] < 2:
        for sql in SCHEMA:
            conn.execute(sql)


def _unit(x):
    import numpy as np
    return x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-9)


def _space(x, owner, shrink=.3):
    """A matrix that turns down the directions in which faces of one person differ from each other."""
    import numpy as np
    d = x.shape[1]
    m, n = np.zeros((d, d)), 0.
    for p in np.unique(owner):
        k = x[owner == p]
        if p != NOBODY and len(k) >= 4:
            k = k[:200]
            k, w = k - k.mean(0), 1 / np.sqrt(len(k))  # somebody with many photos must not count for all others
            m += w * (k.T @ k)
            n += w * (len(k) - 1)
    m /= max(n, 1e-9)
    v, e = np.linalg.eigh((1 - shrink) * m + shrink * np.trace(m) / d * np.eye(d))
    return ((e * np.maximum(v, 1e-9) ** -.5) @ e.T).astype(np.float32)


class Model:
    """x, owner: faces named by hand. no_x, no_owner: faces that are not these people."""

    def __init__(self, x, owner, no_x, no_owner):
        import numpy as np
        self.space = _space(x, owner)
        self.x, self.people = _unit(x @ self.space), np.unique(owner)
        self.rows = [np.flatnonzero(owner == p) for p in self.people]
        self.centre = _unit(np.stack([self.x[r].mean(0) for r in self.rows]))
        no_x = _unit(no_x @ self.space) if len(no_x) else no_x
        self.no = [no_x[no_owner == p] for p in self.people]

    def guess(self, q):
        """(person or NOBODY, how sure) for every face."""
        import numpy as np
        who, sure = np.empty(len(q), np.int64), np.empty(len(q), np.float32)
        for s in range(0, len(q), 2000):
            part = _unit(q[s:s + 2000] @ self.space)
            near, mid = part @ self.x.T, part @ self.centre.T
            out = np.empty((len(part), len(self.people)), np.float32)
            for k, r in enumerate(self.rows):
                m = min(3, len(r))
                out[:, k] = .5 * np.partition(near[:, r], -m, axis=1)[:, -m:].mean(1) + .5 * mid[:, k]
                if len(self.no[k]):  # closer to somebody who is not them than to them
                    out[:, k] -= 2 * np.maximum(0, (part @ self.no[k].T).max(1) - out[:, k])
            at = np.arange(len(part))
            best = out.argmax(1)
            top = out[at, best].copy()
            out[at, best] = -9
            top -= .5 * np.maximum(0, .15 - (top - out.max(1)))  # two people are about as likely
            who[s:s + 2000], sure[s:s + 2000] = self.people[best], top
        return who, sure


def _alike_people(x, own, photo) -> list:
    """[(a, b, how alike)] of people who may be one and are never in one photo together. Only with faces seen from the front: all ears
    look alike, and so did groups of different people seen from the side."""
    import numpy as np
    who = [p for p in np.unique(own) if p != NOBODY]
    if len(who) < 2:
        return []
    rows = {p: np.flatnonzero(own == p) for p in who}
    mean = np.stack([x[rows[p]].mean(0) for p in who])
    alike, out = mean @ mean.T, []
    for i, j in zip(*np.nonzero(np.triu(alike, 1) >= SAME)):
        a, b = int(who[i]), int(who[j])
        if not {photo[k] for k in rows[who[i]]} & {photo[k] for k in rows[who[j]]}:
            out.append((a, b, float(alike[i, j])))
    return out


def _pairs(w) -> list:
    import numpy as np
    k = np.flatnonzero(w.hand & (w.side >= .5) & np.isin(w.own, list(w.someone)))
    there, both = {}, []
    for j in np.flatnonzero(w.hand):  # also from the side: whoever is in one photo together is not one person
        there.setdefault(int(w.own[j]), set()).add(int(w.photo[j]))
    for a, b, s in _alike_people(w.x[k], w.own[k], w.photo[k].tolist()):
        if not there[a] & there[b]:
            both.append((a, b, s))
    return both


def state(conn) -> dict:
    """What was learned last: {"faces": named by hand then, "found", "sure", "maybe"}, or {}."""
    r = conn.execute("SELECT value FROM meta WHERE key='learned'").fetchone()
    return json.loads(r["value"]) if r else {}


def named_by_hand(conn) -> int:
    """Changes with everything there is to learn from."""
    return conn.execute("SELECT (SELECT COUNT(*) FROM face WHERE manual=1 AND person_id IS NOT NULL AND rejected=0 AND marked<2) "
                        "+ (SELECT COUNT(*) FROM not_person WHERE person_id>0)").fetchone()[0]


def behind(conn) -> int:
    """How much was said since it learned last. Everything, if that was an older way of learning."""
    from . import sure
    how = state(conn)
    return named_by_hand(conn) - (how.get("faces", 0) if how.get("version") == sure.VERSION else 0)


def learn(conn, write=None, think=None) -> dict | None:
    """Learn from everything said so far and look at all other faces again. What was named by hand is never changed.
    Returns {"named": faces that got a name or another one, "forgotten": that lost a wrong looking one, "questions", "same",
    "found"}, or None if there is too little to learn from. Nothing is locked while it thinks. write: runs the function that
    saves the result, so that it can be taken back (undo.Log). think: think.apart, to do the arithmetic in another process."""
    if importlib.util.find_spec("numpy") is None:
        return None
    with conn:
        ready(conn)
    got = (think or globals()["think"])(conn)
    return got and (write or (lambda save: save()))(lambda: _save(conn, got))


def think(conn, tell=None) -> dict | None:
    """The arithmetic of learn(). Only reads. tell(how far from 0 to 1, what it is doing)"""
    try:
        import numpy as np
    except ImportError:
        return None
    from . import sure
    tell = tell or (lambda at, text: None)
    tell(0, "Looking at the faces you named")
    n = named_by_hand(conn)
    then = [[list(r) for r in conn.execute(q)] for q in ("SELECT id, name FROM person", "SELECT id, person_id FROM face")]
    w = sure.World(conn)
    own = w.own[w.hand]
    _, each = np.unique(own[own != NOBODY], return_counts=True)
    if len(own) < ENOUGH[0] or (each >= 4).sum() < ENOUGH[1]:
        return None
    how = state(conn)
    if how.get("version") != sure.VERSION or abs(n - how["faces"]) > .05 * how["faces"]:
        how = sure.study(w, lambda at: tell(.03 + .72 * at, "Testing myself on faces I already know"))
        if how is None:
            return None
        begin = .75
    else:
        begin = .03
    tell(begin, "Looking at all the other faces again")
    limits = {**how, "faces": n, "sure": sure.SURE, "keep": sure.KEEP, "maybe": sure.ASK}
    face, who, p = sure.judge(w, how, lambda at: tell(begin + (.97 - begin) * at, "Looking at all the other faces again"))
    got = [int(i) for i in w.ids[face]], [int(x) for x in who], [float(x) for x in p]
    may_be = {i for i, x, s in zip(*got) if x in w.someone and s >= sure.MAYBE}
    unlikely = [int(i) for i in w.ids[~w.hand] if int(i) not in may_be]
    tell(.98, "Saving what I learned")
    return {"limits": limits, "then": then, "found": got, "alike": _pairs(w), "unlikely": unlikely}


@_whole
def _save(conn, got) -> dict:
    """got: from think(). "then" are the names of people and the owners of faces when it began. What changed since is left as it is now."""
    limits, then, (ids, who, sure) = got["limits"], [{k: v for k, v in x} for x in got["then"]], got["found"]
    alike, unlikely = got["alike"], got["unlikely"]
    _write(conn)
    face = {r["id"]: r for r in conn.execute("SELECT id, hash, person_id, manual, rejected, marked, side FROM face")}
    never = {(r["face_id"], r["person_id"]) for r in conn.execute("SELECT face_id, person_id FROM not_person")}
    people_now = conn.execute("SELECT id, name, hidden, kind FROM person").fetchall()
    alive = {r["id"] for r in people_now if then[0].get(r["id"]) == r["name"]}  # an id can belong to somebody else by now
    by_hand = {r["person_id"] for r in face.values() if r["manual"] and not r["rejected"] and r["marked"] < 2}
    # hidden people stay hidden in every photo, and somebody without a face named by hand can't be recognised again
    keep = {r["id"] for r in people_now if r["hidden"] or r["id"] not in by_hand}
    labels = {r["id"] for r in people_now if r["kind"]}  # "I don't know them": only somebody known is worth a change, otherwise it is asked about again
    taken = {(r["hash"], r["person_id"]) for r in face.values() if r["manual"] and r["person_id"] is not None}
    out = {"named": 0, "forgotten": 0, "questions": 0, "same": 0, "found": limits["found"]}
    conn.execute("DELETE FROM question")
    for s, i, p in sorted(zip(sure, ids, who), reverse=True):
        r = face.get(i)
        if not r or r["manual"] or r["rejected"] or r["person_id"] != then[1].get(i) or r["person_id"] in keep or p != NOBODY and p not in alive:
            continue
        aside = r["side"] is not None and r["side"] < .5
        fits = p in alive and (i, p) not in never and (r["hash"], p) not in taken  # nobody is in a photo twice
        fits = fits and not (aside and p in labels)  # strangers seen from the side all look alike: their groups were a mix of people
        stays = fits and (s >= limits["sure"] or s >= limits.get("keep", limits["maybe"]) and r["person_id"] == p)
        new = p if stays else None
        if r["person_id"] in labels and not aside and (not stays or p in labels):
            new = r["person_id"]
        if new != r["person_id"]:  # without a group until faces are grouped the next time
            conn.execute("UPDATE face SET person_id=?, cluster=CASE WHEN ?1 IS NULL THEN -1 ELSE cluster END WHERE id=? AND manual=0", (new, i))
            out["named" if stays else "forgotten"] += 1
        if stays:
            taken.add((r["hash"], p))
        if fits and limits["maybe"] <= s < limits["sure"]:
            conn.execute("INSERT INTO question(face_id, person_id, score) VALUES (?,?,?)", (i, p, s))
            out["questions"] += 1
    conn.execute("DELETE FROM unlikely")
    conn.executemany("INSERT INTO unlikely(face_id) SELECT id FROM face WHERE id=? AND person_id IS NULL AND rejected=0", [(i,) for i in unlikely])
    conn.execute("DELETE FROM same_person")
    refused = {(r["a"], r["b"]) for r in conn.execute("SELECT a, b FROM not_same")}
    for a, b, s in alike:
        if (a, b) not in refused and {a, b} <= by_hand & alive:
            conn.execute("INSERT INTO same_person(a, b, score) VALUES (?,?,?)", (a, b, s))
    out["same"] = len(same(conn, 1000))
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('learned', ?)", (json.dumps(limits),))
    return out


# ---------- asking ----------
# Nobody is asked about hidden people or strangers, or about what they said no to somewhere else
OPEN = ("FROM question q JOIN face f ON f.id=q.face_id JOIN person p ON p.id=q.person_id WHERE f.manual=0 AND f.rejected=0 AND p.hidden=0 AND p.kind='' "
        "AND NOT EXISTS (SELECT 1 FROM person h WHERE h.id=f.person_id AND h.hidden=1) "
        "AND NOT EXISTS (SELECT 1 FROM not_person n WHERE n.face_id=q.face_id AND n.person_id=q.person_id) "
        f"AND q.face_id NOT IN ({people.LATER}) AND (?1 IS NULL OR q.person_id=?1)")


def with_photo(conn, have) -> set:
    """The contents of these paths, as in face.hash."""
    return {r["hash"] for r in conn.execute("SELECT path, hash FROM seen WHERE hash IS NOT NULL") if r["path"] in have}


def by_moment(conn, rows, worth, easy) -> list:
    """Faces to ask about, in an order that is easy to answer: all of one photo one after the other from left to right, then the other photos of
    that day, the newest day first. Whoever remembers the place and the day knows the people. rows: with id, hash and x1. worth(row): a number.
    Days where nothing reaches `easy` come at the end, and before them photos without a date, the best ones first."""
    when = dict(conn.execute("SELECT hash, date_taken FROM photo").fetchall())
    day, best = {}, {}
    for r in rows:
        d = eras.day_of(when.get(r["hash"]))
        day[r["hash"]] = d
        for k in {r["hash"], d or r["hash"]}:
            best[k] = max(best.get(k, -math.inf), worth(r))

    def key(r):
        h, d = r["hash"], day[r["hash"]]
        return best[d or h] < easy, d is None, -d if d else -best[h], (when[h] or "") if d else "", h, r["x1"] or 0, r["id"]
    return sorted(rows, key=key)


def first(rows, limit) -> list:
    """The first `limit`, and the rest of the photo they end in."""
    n = min(limit, len(rows))
    while 0 < n < len(rows) and rows[n]["hash"] == rows[n - 1]["hash"]:
        n += 1
    return rows[:n]


def questions(conn, pid=None, limit=30, have=None) -> list:
    """Is this them? [{"face", "person", "name", "like": faces of them, "else": who it could be instead}], in the order of by_moment(),
    photos with somebody who has a real name before those with only forgotten ones. "sure": how likely it is them, if nobody is more likely; otherwise
    the first one in "else" has it. have: the paths the library still has; without its photo nobody is asked."""
    ready(conn)
    rows = conn.execute(f"SELECT q.face_id, q.face_id AS id, q.person_id, p.name, f.hash, f.x1, p.name GLOB 'Forgot [0-9]*' AS forgot {OPEN}", (pid,)).fetchall()
    there = None if have is None else with_photo(conn, have)
    rows = first(by_moment(conn, [r for r in rows if there is None or r["hash"] in there], lambda r: -r["forgot"], 0), limit)
    like = {p: people.person_faces(conn, p, 3) for p in {r["person_id"] for r in rows}}
    sure = {}
    other = _others(conn, {r["face_id"]: r["person_id"] for r in rows}, 3, sure)
    return [{"face": r["face_id"], "person": r["person_id"], "name": r["name"], "like": like[r["person_id"]], "else": other.get(r["face_id"], []),
             **({"sure": sure[r["face_id"]]} if r["face_id"] in sure else {})} for r in rows]


def guesses(conn) -> dict:
    """{unnamed group: {"person", "name"}} for those that look like somebody with a name."""
    ready(conn)
    size = dict(conn.execute("SELECT cluster, COUNT(*) FROM face WHERE cluster>=0 AND person_id IS NULL AND rejected=0 GROUP BY cluster").fetchall())
    rows = conn.execute("SELECT f.cluster, q.person_id, p.name, SUM(q.score) AS s FROM question q JOIN face f ON f.id=q.face_id JOIN person p ON p.id=q.person_id "
                        "WHERE f.cluster>=0 AND f.person_id IS NULL AND f.rejected=0 AND p.hidden=0 AND p.kind='' AND NOT EXISTS (SELECT 1 FROM not_person n JOIN face o "
                        "ON o.id=n.face_id WHERE n.person_id=q.person_id AND o.cluster=f.cluster AND o.person_id IS NULL) GROUP BY f.cluster, q.person_id ORDER BY s").fetchall()
    return {r["cluster"]: {"person": r["person_id"], "name": r["name"]} for r in rows if r["s"] >= size[r["cluster"]] / 3}


@functools.lru_cache(65536)
def _when(text):
    try:
        return datetime.fromisoformat((text or "")[:19]).timestamp()
    except (ValueError, OSError):
        return None


def around(conn, photos) -> dict:
    """{photo: {person: (in how many photos of the same hour, and of the same half day, they were named by hand)}}"""
    at = {r["hash"]: t for r in conn.execute("SELECT hash, date_taken FROM photo WHERE date_taken IS NOT NULL") if (t := _when(r["date_taken"]))}
    known = sorted({(at[r["hash"]], r["person_id"], r["hash"]) for r in conn.execute(
        "SELECT hash, person_id FROM face WHERE manual=1 AND rejected=0 AND person_id IS NOT NULL") if r["hash"] in at})
    out = {}
    for h in photos:
        t, near = at.get(h), {}
        for s, p, o in known[bisect.bisect_left(known, (t - 43200,)):bisect.bisect_left(known, (t + 43201,))] if t else ():
            if o != h:
                hour, day = near.get(p, (0, 0))
                near[p] = hour + (abs(s - t) <= 3600), day + 1
        out[h] = near
    return out


def _others(conn, asked, n=3, sure=None) -> dict:
    """asked: {face: the person it is asked about, or None}. {face: [{"person", "name", "face": theirs that looks most like it}]}:
    who else it may be, by likeness, by who was there at that time and who was around in those years and in that country, without those who were ruled out or are in that photo
    already. Tried on faces with a known name: for those hard to recognise, the right one is among three in 84 instead of 37 of 100.
    The most likely one of all also has "sure", how likely that is right, see _sure(). If that is the person it is asked about, it
    goes into the dictionary `sure`: {face: how likely}."""
    if not asked:
        return {}
    try:
        import numpy as np
    except ImportError:
        return {}
    name = dict(conn.execute("SELECT id, name FROM person WHERE hidden=0 AND kind='' AND name NOT GLOB 'Forgot [0-9]*'").fetchall())
    ids, q = _load_faces(conn, f"id IN ({','.join(map(str, asked)) or 0})")
    have, x = _load_faces(conn, "manual=1 AND person_id IS NOT NULL")
    face = {r["id"]: r for r in conn.execute("SELECT id, hash, person_id FROM face")}
    keep = [k for k, i in enumerate(have) if i in face and face[i]["person_id"] in name]
    if not ids or not keep:
        return {}
    have, x = np.array(have)[keep], _unit(x[keep])
    own = np.array([face[i]["person_id"] for i in have.tolist()])
    never = {(r["face_id"], r["person_id"]) for r in conn.execute("SELECT face_id, person_id FROM not_person")}
    there = {(r["hash"], r["person_id"]) for r in conn.execute(
        f"SELECT hash, person_id FROM face WHERE rejected=0 AND person_id IS NOT NULL AND (manual=1 OR id NOT IN ({','.join(map(str, asked)) or 0}))")}
    near_by, era = around(conn, {face[i]["hash"] for i in ids}), eras.Eras(conn)
    order = np.argsort(own, kind="stable")
    have, x, own = have[order], x[order], own[order]
    who, start, many = np.unique(own, return_index=True, return_counts=True)
    three = np.minimum(many, 3)
    out = {}
    for i, near in zip(map(int, ids), _unit(q) @ x.T):
        then = near_by[face[i]["hash"]]
        by = np.lexsort((-near, own))  # person by person, the most alike first
        z = near[by]
        like = sum(np.where(k < three, z[np.minimum(start + k, len(z) - 1)], 0) for k in range(3)) / three
        fits = [(s + _there(*then.get(p, (0, 0))) + era.fits(p, face[i]["hash"]), p, f) for p, s, f in zip(who.tolist(), like.tolist(), have[by[start]].tolist())
                if (i, p) not in never and (face[i]["hash"], p) not in there]
        out[i] = [{"person": p, "name": name[p], "face": f} for _, p, f in sorted(x for x in fits if x[1] != asked[i])[:-n - 1:-1]]
        if len(fits) > 1:
            (one, first, _), (two, _, _) = heapq.nlargest(2, fits)
            if first != asked[i]:
                out[i][0]["sure"] = _sure(one, two)
            elif sure is not None:
                sure[i] = _sure(one, two)
    return out


def _sure(first, second) -> float:
    """How likely the first suggestion is right. Nearly all of it is how far it is ahead of the second. Fitted to 861 faces seen from
    the side that were named by hand, with whole days hidden: where this says .6 to .7 it was right in 67 of 100, from .9 on in 94 of 100.
    So it never says more than that."""
    return min(.94, round(1 / (1 + math.exp(1.3 * first - 9.4 * (first - second) - .4)), 2))


def _there(hour, day) -> float:
    """What it adds to the likeness that somebody was in photos of that hour or day."""
    return .2 * bool(hour) + .1 * bool(day) + .1 * math.log1p(hour)


def count(conn, pid=None, have=None) -> int:
    """How many questions there are. have: see questions()."""
    ready(conn)
    asked = [r[0] for r in conn.execute(f"SELECT f.hash {OPEN}", (pid,))]
    there = with_photo(conn, have) if asked and have is not None else asked
    return sum(h in there for h in asked)


@_whole
def answer(conn, face: int, pid: int, yes: bool) -> dict:
    """Yes or no to "is this them?". Returns what undo_answer() needs."""
    ready(conn)
    _write(conn)
    r = conn.execute("SELECT hash, person_id, manual FROM face WHERE id=? AND rejected=0", (face,)).fetchone()
    if not r or r["manual"] or not conn.execute("SELECT 1 FROM person WHERE id=?", (pid,)).fetchone():
        raise ValueError("This face has a name already")
    q = conn.execute(f"SELECT q.score {OPEN} AND q.face_id=?2", (pid, face)).fetchone()
    if not q:
        raise ValueError("This question is not open any more")
    other = None
    if yes:
        o = conn.execute("SELECT id FROM face WHERE hash=? AND person_id=? AND manual=0 AND id<>?", (r["hash"], pid, face)).fetchone()
        if o:  # they are in this photo once
            other = o["id"]
            conn.execute("UPDATE face SET person_id=NULL, cluster=-1 WHERE id=?", (other,))
        conn.execute("UPDATE face SET person_id=?, manual=1 WHERE id=?", (pid, face))
    else:
        conn.execute("INSERT OR IGNORE INTO not_person(face_id, person_id) VALUES (?,?)", (face, pid))
        conn.execute("UPDATE face SET person_id=NULL, cluster=-1 WHERE id=? AND person_id=?", (face, pid))
    conn.execute("DELETE FROM question WHERE face_id=?", (face,))
    return {"face": face, "person": pid, "yes": bool(yes), "was": r["person_id"], "other": other, "score": q["score"]}


@_whole
def undo_answer(conn, a: dict) -> None:
    """Take back answer(), as long as nothing else was said about this face."""
    ready(conn)
    _write(conn)
    face, pid, was = int(a["face"]), int(a["person"]), a.get("was")
    r = conn.execute("SELECT person_id, manual FROM face WHERE id=?", (face,)).fetchone()
    if not r or (r["person_id"], r["manual"]) != ((pid, 1) if a.get("yes") is True else (None, 0)) or was not in (None, pid) \
            or conn.execute("SELECT 1 FROM question WHERE face_id=?", (face,)).fetchone() \
            or not conn.execute("SELECT 1 FROM person WHERE id=?", (pid,)).fetchone():
        raise ValueError("Something else was said about this face since then")
    conn.execute("UPDATE face SET person_id=?, manual=0 WHERE id=?", (was, face))
    conn.execute("DELETE FROM not_person WHERE face_id=? AND person_id=?", (face, pid))
    conn.execute("INSERT INTO question(face_id, person_id, score) SELECT ?, id, ? FROM person WHERE id=?", (face, float(a.get("score") or 0), pid))
    if a.get("other") is not None:
        conn.execute("UPDATE face SET person_id=? WHERE id=? AND person_id IS NULL AND manual=0 "
                     "AND hash=(SELECT hash FROM face WHERE id=?)", (pid, int(a["other"]), face))


def same(conn, limit=10, once=True) -> list:
    """People who may be one: [{"a": {id, name, faces}, "b"}]. b would become a: whoever has a real name, or more photos.
    Only people with a name, or whose name was forgotten: nobody cares which stranger is which.
    Not those who are in one photo together or both have a place in the family tree. once: everybody comes up once at a time."""
    from . import family
    ready(conn)
    family.ready(conn)
    out, tree, seen = [], family.in_tree(conn), set()
    for r in conn.execute("SELECT a, b FROM same_person ORDER BY score DESC"):
        two = [conn.execute("SELECT id, name, kind, hidden, (SELECT COUNT(*) FROM face WHERE person_id=person.id) n FROM person WHERE id=?",
                            (i,)).fetchone() for i in (r["a"], r["b"])]
        both = {r["a"], r["b"]}
        if once and both & seen or both <= tree or conn.execute("SELECT 1 FROM face f JOIN face g ON g.hash=f.hash WHERE f.person_id=? AND g.person_id=? "
                                                       "AND f.rejected=0 AND g.rejected=0", (r["a"], r["b"])).fetchone():
            continue
        if None in two or any(p["hidden"] or p["kind"] or not p["n"] for p in two):
            continue
        seen |= both
        two.sort(key=lambda p: (people.real_name(p), p["n"]), reverse=True)
        out.append({k: {"id": p["id"], "name": p["name"], "real": people.real_name(p), "faces": people.person_faces(conn, p["id"], 4)} for k, p in zip("ab", two)})
        if len(out) == limit:
            break
    return out


@_whole
def not_same(conn, a: int, b: int) -> float:
    """They are two people. Returns what undo_not_same() needs."""
    _write(conn)
    ready(conn)
    a, b = sorted((int(a), int(b)))
    r = conn.execute("SELECT score FROM same_person WHERE a=? AND b=?", (a, b)).fetchone()
    if not r:
        raise ValueError("People have changed. Open People again")
    conn.execute("INSERT OR IGNORE INTO not_same(a, b) VALUES (?,?)", (a, b))
    conn.execute("DELETE FROM same_person WHERE a=? AND b=?", (a, b))
    return r["score"]


@_whole
def undo_not_same(conn, a: int, b: int, score: float) -> None:
    _write(conn)
    ready(conn)
    a, b = sorted((int(a), int(b)))
    if not conn.execute("DELETE FROM not_same WHERE a=? AND b=?", (a, b)).rowcount:
        raise ValueError("Something else was changed since then")
    conn.execute("INSERT OR IGNORE INTO same_person(a, b, score) VALUES (?,?,?)", (a, b, float(score)))


def _rows(conn, sql, *a) -> list:
    return [list(r) for r in conn.execute(sql, a)]


def _around(conn, a) -> list:
    """What join() changes besides faces and answers."""
    return [_rows(conn, "SELECT name FROM alias WHERE person_id=? ORDER BY rowid", a), _rows(conn, "SELECT a, b, kind FROM family ORDER BY rowid"),
            _rows(conn, "SELECT value FROM meta WHERE key='family_me'"), _rows(conn, "SELECT name, hidden, kind FROM person WHERE id=?", a)]


@_whole
def join(conn, a: int, b: int) -> int:
    """a and b are one person: b becomes a. Returns a number for undo_join()."""
    from . import circles, family
    _write(conn)
    ready(conn)
    family.ready(conn)
    if {a, b} not in [{x["a"]["id"], x["b"]["id"]} for x in same(conn, 1000, False)]:
        raise ValueError("People have changed. Open People again")
    was = {"a": a, "b": b, "person": _rows(conn, "SELECT name, hidden, kind FROM person WHERE id=?", b)[0], "before": _around(conn, a),
           "also": _rows(conn, "SELECT name FROM alias WHERE person_id=? ORDER BY rowid", b), "made": bool(_rows(conn, "SELECT 1 FROM family_new WHERE id=?", b)),
           "faces": [i for i, in _rows(conn, "SELECT id FROM face WHERE person_id=?", b)],
           "no": [[i for i, in _rows(conn, "SELECT face_id FROM not_person WHERE person_id=?", p)] for p in (a, b)],
           "asked": [i for i, in _rows(conn, "SELECT face_id FROM question WHERE person_id=?", b)],
           "alike": _rows(conn, "SELECT a, b, score FROM same_person WHERE ? IN (a, b) OR ? IN (a, b)", a, b), "not": _rows(conn, "SELECT a, b FROM not_same WHERE ? IN (a, b)", b),
           "circles": circles.places(conn, a, b)}
    others = [x + y - b for x, y in was["not"]]  # who is not b is not a either
    was["new_not"] = [p for p in map(sorted, ([a, i] for i in others)) if conn.execute("INSERT OR IGNORE INTO not_same(a, b) VALUES (?,?)", p).rowcount]
    conn.executemany("DELETE FROM same_person WHERE a=? AND b=?", was["new_not"])
    conn.execute("UPDATE question SET person_id=? WHERE person_id=?", (a, b))
    family.moved(conn, b, a)
    people.take_over(conn, b, a)
    was["after"] = _around(conn, a)
    all_ = json.loads((_rows(conn, "SELECT value FROM meta WHERE key='joined'") or [["[]"]])[0][0])[-19:]
    was["id"] = 1 + max((j["id"] for j in all_), default=0)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('joined', ?)", (json.dumps([*all_, was]),))
    return was["id"]


@_whole
def undo_join(conn, n: int) -> None:
    """Take the last join() back. Faces that were given to somebody else since then stay there."""
    from . import circles, family
    _write(conn)
    ready(conn)
    family.ready(conn)
    all_ = json.loads((_rows(conn, "SELECT value FROM meta WHERE key='joined'") or [["[]"]])[0][0])
    was = all_.pop() if all_ else None
    if not was or was["id"] != n or _around(conn, was["a"]) != was["after"] \
            or _rows(conn, "SELECT 1 FROM person WHERE id=? OR lower(name)=lower(?)", was["b"], was["person"][0]):
        raise ValueError("Something else was changed since then")
    a, b, (also, links, me, _) = was["a"], was["b"], was["before"]
    conn.execute("INSERT INTO person(id, name, hidden, kind) VALUES (?,?,?,?)", (b, *was["person"]))
    if {i for x in links for i in x[:2]} - {i for i, in _rows(conn, "SELECT id FROM person")}:
        raise ValueError("Something else was changed since then")
    conn.execute("DELETE FROM alias WHERE person_id=?", (a,))
    conn.executemany("INSERT INTO alias(person_id, name) VALUES (?,?)", [(a, t) for t, in also] + [(b, t) for t, in was["also"]])
    conn.executemany("UPDATE face SET person_id=? WHERE id=? AND person_id=?", [(b, i, a) for i in was["faces"]])
    no_a, no_b = was["no"]
    conn.executemany("DELETE FROM not_person WHERE face_id=? AND person_id=?", [(i, a) for i in set(no_b) - set(no_a)])
    conn.executemany("INSERT OR IGNORE INTO not_person(face_id, person_id) SELECT id, ?2 FROM face WHERE id=?1 AND person_id IS NOT ?2",
                     [(i, p) for p, no in ((a, no_a), (b, no_b)) for i in no])
    conn.executemany("UPDATE question SET person_id=? WHERE face_id=? AND person_id=?", [(b, i, a) for i in was["asked"]])
    conn.execute("DELETE FROM family")
    conn.executemany("INSERT INTO family(a, b, kind) VALUES (?,?,?)", links)
    conn.execute("DELETE FROM meta WHERE key IN ('family_me', 'family_before')")
    conn.executemany("INSERT INTO meta(key, value) VALUES ('family_me', ?)", me)
    if was["made"]:
        conn.execute("INSERT OR IGNORE INTO family_new(id) VALUES (?)", (b,))
    circles.part(conn, a, b, was.get("circles", {}))
    conn.executemany("DELETE FROM not_same WHERE a=? AND b=?", was["new_not"])
    alive = "WHERE ?1 IN (SELECT id FROM person) AND ?2 IN (SELECT id FROM person)"
    conn.executemany(f"INSERT OR IGNORE INTO same_person(a, b, score) SELECT ?1, ?2, ?3 {alive} AND NOT EXISTS (SELECT 1 FROM not_same WHERE a=?1 AND b=?2)", was["alike"])
    conn.executemany(f"INSERT OR IGNORE INTO not_same(a, b) SELECT ?1, ?2 {alive}", was["not"])
    conn.execute("UPDATE meta SET value=? WHERE key='joined'", (json.dumps(all_),))


def assign(conn) -> int:
    """Name faces by likeness: as learned, or with a fixed limit as long as there is too little to learn from."""
    r = learn(conn)
    return people.assign_known(conn, ASSIGN_THRESHOLD) if r is None else r["named"]
