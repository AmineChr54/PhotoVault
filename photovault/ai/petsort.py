"""Which of the pictures nobody has said anything about are this pet? Learned from the answers of the user, who always has the last word:
what is decided here is kept apart from what they said (pet_photo), is never learned from, and goes away when they answer.

Three piles: surely this pet (added by itself), too close to call (asked about, never more than a tenth) and the others.
No numpy here, see web/search.py."""
import hashlib
import heapq
import math
import struct

from . import pets
from .people import _whole, _write

SCHEMA = "CREATE TABLE IF NOT EXISTS pet_auto (pet INTEGER NOT NULL, hash TEXT NOT NULL, pile INTEGER NOT NULL, score REAL NOT NULL, PRIMARY KEY (pet, hash))"
MINE, ASK, OTHER = 1, 0, -1
YES_NEEDED, NO_NEEDED = 20, 10  # fewer answers than that say too little
LAST = 600       # answers learned from, the latest: more only takes longer
SURE = 1.75      # from here on it is added. On 300 real answers, each asked about without its own moment: 173 right, 3 wrong
HOPELESS = -1.0  # below it nothing is asked. 3 of 232 pictures of the pet were there
SHARE, FEW = .1, 12  # asked about: at most this share of what is open, but that many are never too much
ALIKE = .93      # two pictures of the same moment
ROUNDS, PULL, STEEP = 300, .02, 8
NEAR, FAR = 3, .25  # as close to its nearest pictures as its own are to each other, without the most unusual quarter of them


def _train(gram, y) -> tuple:
    """Logistic regression, yes and no weighing the same: (weight of each answer, constant)"""
    n, yes = len(y), sum(y)
    share = [.5 / yes if v else .5 / (n - yes) for v in y]
    gram = [[STEEP * x for x in row] for row in gram]
    a, b = [0.0] * n, 0.0
    for _ in range(ROUNDS):
        off = [(1 / (1 + math.exp(-max(min(math.sumprod(row, a) + b, 50), -50))) - v) * s for row, v, s in zip(gram, y, share)]
        a = [x - 2 * (STEEP * d + PULL * x) for x, d in zip(a, off)]
        b -= 2 * sum(off)
    return a, b


def _when(day, days, y) -> float:
    """Was there more of this pet or of others around that day? 0 if the day is not known."""
    if day is None:
        return 0.0
    out = 0.0
    for width in (7, 60):
        near = [0.0 if d is None else math.exp(-abs(d - day) / width) for d in days]
        yes = sum(x for x, v in zip(near, y) if v)
        out += math.log((yes * (len(y) - sum(y)) / sum(y) + .15) / (sum(near) - yes + .15))
    return out / 2


def scores(blobs: dict, pool, yes, no, days=None) -> dict | None:
    """{hash: how surely it is this pet} for pool; above 0 is more yes than no. None with too few answers.
    blobs: {hash: vector as in ai.db}. days: {hash: day number} of those with a date one can trust."""
    days, pool = days or {}, [h for h in pool if h in blobs]
    yes, no = [h for h in yes if h in blobs], [h for h in no if h in blobs]
    if len(yes) < YES_NEEDED or len(no) < NO_NEEDED:
        return None
    if not pool:
        return {}
    yes, no = yes[-max(LAST - len(no), LAST // 2):], no[-LAST // 2:]
    told = [*yes, *no]
    y = [1] * len(yes) + [0] * len(no)
    table = pets._table({h: blobs[h] for h in (*pool, *told)})
    where = table.state[0]
    vec = [pets._floats(blobs[h]) for h in told]
    # All cats are much alike for the model, so what they share is taken away first
    some = [pets._floats(blobs[h]) for h in (*pool, *told)][:800]
    mid = [math.fsum(c) / len(some) for c in zip(*some)]
    mm = math.sumprod(mid, mid)
    to_mid = table.compare(mid)[1]
    size = [math.sqrt(max(1 - 2 * x + mm, 1e-6)) for x in to_mid]
    plain = [table.compare(v)[1] for v in vec]
    rows = [[(x - a - to_mid[where[h]] + mm) / (s * size[where[h]]) for x, a, s in zip(row, to_mid, size)] for h, row in zip(told, plain)]
    a, b = _train([[row[where[h]] for h in told] for row in rows], y)
    told_days, out = [days.get(h) for h in told], {}
    own = list(zip(yes, rows))

    def near(h):
        i = where[h]
        return math.fsum(heapq.nlargest(NEAR, (row[i] for e, row in own if e != h))) / NEAR
    close = sorted(map(near, yes))[int(len(yes) * FAR)]
    for h in pool:
        i = where[h]
        out[h] = STEEP * math.sumprod(a, [row[i] for row in rows]) + b + .6 * _when(days.get(h), told_days, y)
        if out[h] >= SURE and near(h) < close:  # a cat nobody has said anything about can be on the right side of the line too
            out[h] = SURE - .01
        twins = {v for row, v in zip(plain, y) if row[i] > ALIKE}
        if twins == {0}:  # the same moment as one the user said no to
            out[h] = min(out[h], HOPELESS - .1)
    return out


def piles(score: dict) -> dict:
    """{hash: MINE, ASK or OTHER}"""
    out = {h: MINE if s >= SURE else OTHER for h, s in score.items()}
    close = sorted((h for h, s in score.items() if HOPELESS < s < SURE), key=lambda h: -score[h])
    out.update(dict.fromkeys(close[:max(FEW, int(len(score) * SHARE))], ASK))
    return out


# ---------- in ai.db ----------
def ready(conn) -> None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='pet_auto'").fetchone():
        conn.execute(SCHEMA)


def _state(conn, pet, pool) -> str:
    """Changes with every answer and every new picture."""
    text = repr((SURE, sorted(tuple(r) for r in conn.execute("SELECT hash, yes FROM pet_photo WHERE pet=?", (int(pet),))), sorted(pool)))
    return hashlib.sha256(text.encode()).hexdigest()


def learn(conn, pet: int, pool, days=None) -> bool:
    """Sorts pool, unless nothing has changed since the last time. True if the piles are there."""
    ready(conn)
    key, state = f"pet_auto_{int(pet)}", _state(conn, pet, pool)
    was = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if not was or was["value"].split(" ")[0] != state:
        yes, no = pets.said(conn, pet), pets.said(conn, pet, False)
        told = {*yes, *no}
        pool = [h for h in pool if h not in told]
        got = scores(pets._blobs(conn, (*pool, *told)), pool, yes, no, days)
        _keep(conn, pet, key, f"{state} {int(got is not None)}", got or {})
        return got is not None
    return was["value"].endswith(" 1")


@_whole
def _keep(conn, pet, key, state, score) -> None:
    _write(conn)
    conn.execute("DELETE FROM pet_auto WHERE pet=?", (int(pet),))
    conn.executemany("INSERT INTO pet_auto(pet, hash, pile, score) VALUES (?,?,?,?)", [(int(pet), h, p, score[h]) for h, p in piles(score).items()])
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, state))


def pile(conn, pet: int, which: int) -> list:
    """Content hashes without an answer, best first."""
    ready(conn)
    return [r["hash"] for r in conn.execute("SELECT hash FROM pet_auto a WHERE pet=? AND pile=? AND NOT EXISTS "
                                            "(SELECT 1 FROM pet_photo p WHERE p.pet=a.pet AND p.hash=a.hash) ORDER BY score DESC", (int(pet), which))]
