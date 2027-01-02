"""Learns from what the user said about faces, only on this PC.

The face model itself stays as it is. On top of it, this learns from the faces named by hand
    - in which ways one and the same person looks different in this library (age, light, angle), and looks less at those
    - from every "no", and from what is no real person, whom a face must not be given to
    - how alike is alike enough. To find out, it hides whole days, names them by itself and compares with the user's names
Faces above that limit are named, those below are forgotten again, and those in between become questions: see questions().
A face without eyes, nose and mouth to go by (people.NO_CLUE) never gets a name by itself: half of those were wrong."""
import bisect
import json
import math
from datetime import datetime

from . import people
from .people import ASSIGN_THRESHOLD, _load_faces, _whole, _write

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS question (face_id INTEGER PRIMARY KEY, person_id INTEGER NOT NULL, score REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS same_person (a INTEGER NOT NULL, b INTEGER NOT NULL, score REAL NOT NULL, PRIMARY KEY (a, b))",
    "CREATE TABLE IF NOT EXISTS not_same (a INTEGER NOT NULL, b INTEGER NOT NULL, PRIMARY KEY (a, b))",
    "CREATE TRIGGER IF NOT EXISTS question_goes_with_person AFTER DELETE ON person BEGIN DELETE FROM question WHERE person_id=OLD.id; "
    "DELETE FROM same_person WHERE OLD.id IN (a, b); DELETE FROM not_same WHERE OLD.id IN (a, b); END",
)
ENOUGH = 200, 5  # faces named by hand, and people with at least 4 of them: below that there is nothing to learn from
NOBODY = -1
FOLDS = 5
WRONG, UNSURE = .02, .10  # of 100 faces named by itself 2 may be wrong; it asks as long as 9 of 10 guesses are right so far
SAME = .45  # two people who are this alike on average may be one


def ready(conn) -> None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='question_goes_with_person'").fetchone():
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


def _named(conn):
    """(vectors, owners, day and photo of each, which are NO_CLUE) of what was named by hand, and the vectors and owners of every "no"."""
    import numpy as np
    day = {r["hash"]: (r["date_taken"] or "")[:10] for r in conn.execute("SELECT hash, date_taken FROM photo")}
    info = {r["id"]: r for r in conn.execute("SELECT f.id, f.hash, f.person_id, p.kind FROM face f JOIN person p ON p.id=f.person_id")}
    ids, x = _load_faces(conn, "manual=1 AND person_id IN (SELECT id FROM person)")
    keep = [k for k, i in enumerate(ids) if i in info]
    own = np.array([NOBODY if info[ids[k]]["kind"] in people.NO_FACE else info[ids[k]]["person_id"] for k in keep], np.int64)
    photos = [info[ids[k]]["hash"] for k in keep]
    days = [day.get(h) or h for h in photos]
    no = [(r["face_id"], r["person_id"]) for r in conn.execute("SELECT face_id, person_id FROM not_person WHERE person_id>0")]
    no_ids, no_x = _load_faces(conn, "id IN (SELECT face_id FROM not_person WHERE person_id>0)")
    at = {i: k for k, i in enumerate(no_ids)}
    no = [(at[f], p) for f, p in no if f in at]
    blank = _no_clue(conn)
    return (_unit(x[keep]), own, days, photos, np.array([ids[k] in blank for k in keep], bool), _unit(no_x[[k for k, _ in no]]) if no else no_x[:0], np.array([p for _, p in no], np.int64))


def _no_clue(conn) -> set:
    return {r["id"] for r in conn.execute(f"SELECT id FROM face WHERE {people.NO_CLUE}")}


def _limits(x, own, days, blank, no_x, no_own) -> dict:
    """How sure is sure enough, found by naming hidden days. "found": of 100 such faces, how many it names right by itself."""
    import numpy as np
    sure, right, can = [], [], []
    all_days = sorted(set(days))
    for seed in (1, 2):
        pick = np.random.default_rng(seed).integers(FOLDS, size=len(all_days))
        fold = np.array([pick[k] for k in np.searchsorted(all_days, days)])
        for f in range(FOLDS):
            new = fold == f
            if not new.any() or new.all():
                continue
            m = Model(x[~new], own[~new], no_x, no_own)
            who, s = m.guess(x[new])
            sure.append(np.where((who == NOBODY) | blank[new], -1, s))
            right.append((who == own[new]) & (who != NOBODY))
            can.append(np.isin(own[new], m.people) & (own[new] != NOBODY))
    sure, right, can = map(np.concatenate, (sure, right, can))
    order = np.argsort(-sure, kind="stable")
    s, good = sure[order], right[order]
    wrong = np.cumsum(~good) / np.arange(1, len(s) + 1)
    at = np.flatnonzero((wrong <= WRONG) & (s > 0))
    if not len(at) or not can.any():
        return {"sure": 1.01, "maybe": .5, "found": 0}
    lately = np.convolve(good, np.ones(50) / 50, "same") if len(s) >= 50 else 1 - wrong  # around here, not since the start
    far = np.flatnonzero((lately >= .5) & (s > 0))
    top = float(s[at[-1]])
    return {"sure": round(top, 4), "maybe": round(min(top, max(float(s[far[-1]]), .15) if len(far) else top), 4),
            "found": round(100 * int(good[:at[-1] + 1].sum()) / int(can.sum()))}


def _alike_people(x, own, photo) -> list:
    """[(a, b, how alike)] of people who may be one and are never in one photo together."""
    import numpy as np
    who = [p for p in np.unique(own) if p != NOBODY]
    rows = {p: np.flatnonzero(own == p) for p in who}
    mean = np.stack([x[rows[p]].mean(0) for p in who])
    alike, out = mean @ mean.T, []
    for i, j in zip(*np.nonzero(np.triu(alike, 1) >= SAME)):
        a, b = int(who[i]), int(who[j])
        if not {photo[k] for k in rows[who[i]]} & {photo[k] for k in rows[who[j]]}:
            out.append((a, b, float(alike[i, j])))
    return out


def state(conn) -> dict:
    """What was learned last: {"faces": named by hand then, "found", "sure", "maybe"}, or {}."""
    r = conn.execute("SELECT value FROM meta WHERE key='learned'").fetchone()
    return json.loads(r["value"]) if r else {}


def named_by_hand(conn) -> int:
    """Changes with everything there is to learn from."""
    return conn.execute("SELECT (SELECT COUNT(*) FROM face WHERE manual=1 AND person_id IS NOT NULL AND rejected=0 AND marked<2) "
                        "+ (SELECT COUNT(*) FROM not_person WHERE person_id>0)").fetchone()[0]


def learn(conn) -> dict | None:
    """Learn from everything said so far and look at all other faces again. What was named by hand is never changed.
    Returns {"named": faces that got a name or another one, "forgotten": that lost a wrong looking one, "questions", "same",
    "found"}, or None if there is too little to learn from."""
    try:
        import numpy as np
    except ImportError:
        return None
    with conn:
        ready(conn)
    n = named_by_hand(conn)
    then = dict(conn.execute("SELECT id, name FROM person").fetchall()), dict(conn.execute("SELECT id, person_id FROM face").fetchall())
    x, own, days, photos, blank, no_x, no_own = _named(conn)
    _, each = np.unique(own[own != NOBODY], return_counts=True)
    if len(x) < ENOUGH[0] or (each >= 4).sum() < ENOUGH[1]:
        return None
    was = state(conn)
    if not was.get("sure") or abs(n - was["faces"]) > .02 * was["faces"]:
        was = _limits(x, own, days, blank, no_x, no_own)
    limits = {**was, "faces": n}
    model = Model(x, own, no_x, no_own)
    ids, q = _load_faces(conn, "(person_id IS NULL OR manual=0)")
    who, sure = model.guess(_unit(q)) if ids else ([], [])
    blank = _no_clue(conn)
    sure = [-1 if i in blank else s for i, s in zip(ids, sure)]
    return _save(conn, limits, then, list(map(int, ids)), [int(p) for p in who], [float(s) for s in sure], _alike_people(x, own, photos))


@_whole
def _save(conn, limits, then, ids, who, sure, alike) -> dict:
    """then: the names of people and the owners of faces when learn() began. What changed since is left as it is now."""
    _write(conn)
    face = {r["id"]: r for r in conn.execute("SELECT id, hash, person_id, manual, rejected, marked FROM face")}
    never = {(r["face_id"], r["person_id"]) for r in conn.execute("SELECT face_id, person_id FROM not_person")}
    people_now = conn.execute("SELECT id, name, hidden FROM person").fetchall()
    alive = {r["id"] for r in people_now if then[0].get(r["id"]) == r["name"]}  # an id can belong to somebody else by now
    by_hand = {r["person_id"] for r in face.values() if r["manual"] and not r["rejected"] and r["marked"] < 2}
    # hidden people stay hidden in every photo, and somebody without a face named by hand can't be recognised again
    keep = {r["id"] for r in people_now if r["hidden"] or r["id"] not in by_hand}
    taken = {(r["hash"], r["person_id"]) for r in face.values() if r["manual"] and r["person_id"] is not None}
    out = {"named": 0, "forgotten": 0, "questions": 0, "same": 0, "found": limits["found"]}
    conn.execute("DELETE FROM question")
    for s, i, p in sorted(zip(sure, ids, who), reverse=True):
        r = face.get(i)
        if not r or r["manual"] or r["rejected"] or r["person_id"] != then[1].get(i) or r["person_id"] in keep or p != NOBODY and p not in alive:
            continue
        fits = p in alive and (i, p) not in never and (r["hash"], p) not in taken  # nobody is in a photo twice
        stays = fits and (s >= limits["sure"] or s >= limits["maybe"] and r["person_id"] == p)
        new = p if stays else None
        if new != r["person_id"]:  # without a group until faces are grouped the next time
            conn.execute("UPDATE face SET person_id=?, cluster=CASE WHEN ?1 IS NULL THEN -1 ELSE cluster END WHERE id=? AND manual=0", (new, i))
            out["named" if stays else "forgotten"] += 1
        if stays:
            taken.add((r["hash"], p))
        if fits and limits["maybe"] <= s < limits["sure"]:
            conn.execute("INSERT INTO question(face_id, person_id, score) VALUES (?,?,?)", (i, p, s))
            out["questions"] += 1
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


def questions(conn, pid=None, limit=30) -> list:
    """Is this them? [{"face", "person", "name", "like": faces of them, "else": who it could be instead}], the most likely first,
    people with a real name before those whose name was forgotten."""
    ready(conn)
    rows = conn.execute(f"SELECT q.face_id, q.person_id, p.name {OPEN} "
                        "ORDER BY p.name GLOB 'Forgot [0-9]*', q.score DESC LIMIT ?2", (pid, limit)).fetchall()
    like = {p: people.person_faces(conn, p, 3) for p in {r["person_id"] for r in rows}}
    other = _others(conn, {r["face_id"]: r["person_id"] for r in rows})
    return [{"face": r["face_id"], "person": r["person_id"], "name": r["name"], "like": like[r["person_id"]], "else": other.get(r["face_id"], [])} for r in rows]


def around(conn, photos) -> dict:
    """{photo: {person: (in how many photos of the same hour, and of the same half day, they were named by hand)}}"""
    def when(text):
        try:
            return datetime.fromisoformat((text or "")[:19]).timestamp()
        except (ValueError, OSError):
            return None
    at = {r["hash"]: t for r in conn.execute("SELECT hash, date_taken FROM photo WHERE date_taken IS NOT NULL") if (t := when(r["date_taken"]))}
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


def _others(conn, asked, n=3) -> dict:
    """asked: {face: the person it is asked about, or None}. {face: [{"person", "name", "face": theirs that looks most like it}]}:
    who else it may be, by likeness and by who was there at that time, without those who were ruled out or are in that photo
    already. Tried on faces with a known name: for those hard to recognise, the right one is among three in 84 instead of 37 of 100."""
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
    near_by = around(conn, {face[i]["hash"] for i in ids})
    rows, out = {int(p): np.flatnonzero(own == p) for p in np.unique(own)}, {}
    for i, near in zip(map(int, ids), _unit(q) @ x.T):
        then = near_by[face[i]["hash"]]
        fits = [(float(np.sort(near[r])[-3:].mean()) + _there(*then.get(p, (0, 0))), p, int(have[r[near[r].argmax()]])) for p, r in rows.items()
                if p != asked[i] and (i, p) not in never and (face[i]["hash"], p) not in there]
        out[i] = [{"person": p, "name": name[p], "face": f} for _, p, f in sorted(fits, reverse=True)[:n]]
    return out


def _there(hour, day) -> float:
    """What it adds to the likeness that somebody was in photos of that hour or day."""
    return .2 * bool(hour) + .1 * bool(day) + .1 * math.log1p(hour)


def count(conn, pid=None) -> int:
    ready(conn)
    return conn.execute(f"SELECT COUNT(*) {OPEN}", (pid,)).fetchone()[0]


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
        if None in two or any(p["hidden"] or p["kind"] in people.NO_FACE or not p["n"] for p in two):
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
