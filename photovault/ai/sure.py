"""How sure is it that this face is that person? One honest number between 0 and 1: of the faces with .97, about 97 of 100 are right.

learn.Model says how alike faces are. That alone is not enough for small faces, for those seen from the side, and for people who look
like each other. So this also looks at how clear the face is, who was in other photos of that hour and day, and who is often in one photo
with the people next to it. How much each of these counts is learned from the faces the user named: they are hidden in parts together with
all copies of their photo, and named without them.

Rows are (face, person): the few people a face may be. Nothing here writes to the database."""
import math
import re
from collections import Counter
from datetime import datetime

from . import people

PARTS = 6
FEW = 6, 3      # people looked at closer: the most alike ones, and who else was around
COPY = .9       # two photos with a face that is so much the same are one and the same moment
EXAMPLE = .45   # so sure by likeness alone that a face named by itself is an example of this person too
HOUR, HALF_DAY, DAYS = 3600, 43200, 3 * 86400
NAME_DATE = re.compile(r"(?<!\d)(20[012]\d)[-_]?([01]\d)[-_]?([0-3]\d)(?!\d)")
PLAIN = .6      # so alike that nothing else has to be looked at: 1 of 3,000 was wrong
SURE = .95      # named by itself from here on. Tried on faces named by hand: 13 of 5,570 names were wrong, with whole days hidden 18 of 4,890
KEEP = .9       # a name it got by itself is taken away again below this
ASK = .6        # worth a question: about 8 of 10 are right
MAYBE = .2      # below that it looks like nobody with a name: nobody is asked who it is. Of 307 faces from the side that were left in the end, 299 were below
NUMBERS = 23    # for each (face, person), see rows()
VERSION = 2     # of what they mean
ROUNDS, SHARP = 60, 16  # of training, see _head(). More rounds did not find more
TRIED = []      # what study() saw last, for measuring


class World:
    """Everything that is known about all faces, read once."""

    def __init__(self, conn):
        import numpy as np
        ids, x = people._load_faces(conn, "1")
        self.ids, self.n = np.array(ids, np.int64), len(ids)
        self.at = {i: k for k, i in enumerate(ids)}
        self.x = x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-9)
        kind = {r["id"]: r["kind"] for r in conn.execute("SELECT id, kind FROM person")}
        rows = {r["id"]: r for r in conn.execute("SELECT id, hash, person_id, manual, side, score, x1, y1, x2, y2 FROM face")}
        rows = [rows[i] for i in ids]
        self.own = np.array([0 if r["person_id"] not in kind else -1 if kind[r["person_id"]] in people.NO_FACE else r["person_id"] for r in rows], np.int64)
        self.hand = np.array([bool(r["manual"]) for r in rows], bool) & (self.own != 0)
        self.someone = {p for p, k in kind.items() if k == ""}
        self.hashes, self.photo = np.unique([r["hash"] for r in rows] or np.zeros(0, str), return_inverse=True)
        self.side = np.array([1. if r["side"] is None else r["side"] for r in rows])
        self.score = np.array([r["score"] or 0. for r in rows])
        when, size = self._photos(conn)
        self.when, self.exact = when[:, 0][self.photo], when[:, 1][self.photo] > 0
        high = np.array([(r["y2"] or 0) - (r["y1"] or 0) for r in rows]) * size[self.photo]
        self.high = np.where(high > 0, high, 100.)
        self.no = [(self.at[r["face_id"]], r["person_id"]) for r in conn.execute("SELECT face_id, person_id FROM not_person WHERE person_id>0") if r["face_id"] in self.at]
        self._company()

    def _photos(self, conn):
        """Time of every photo (0 if unknown) with whether it is exact, and its longer side in pixels. A date in the file name counts as noon."""
        import numpy as np
        at = {h: k for k, h in enumerate(self.hashes.tolist())}
        when, size = np.zeros((len(at), 2)), np.zeros(len(at))
        when[:, 0] = np.nan
        for r in conn.execute("SELECT hash, date_taken, width, height FROM photo"):
            if (k := at.get(r["hash"])) is not None:
                size[k] = max(r["width"] or 0, r["height"] or 0)
                try:
                    when[k] = datetime.fromisoformat((r["date_taken"] or "")[:19]).timestamp(), 1
                except (ValueError, OSError):
                    pass
        for r in conn.execute("SELECT path, hash FROM seen WHERE hash IS NOT NULL"):
            k = at.get(r["hash"])
            if k is not None and when[k, 0] != when[k, 0] and (m := NAME_DATE.search(re.split(r"[\\/]", r["path"])[-1])):
                try:
                    when[k] = datetime(*map(int, m.groups()), 12).timestamp(), 0
                except (ValueError, OSError):
                    pass
        return when, size

    def _company(self):
        """Who is in which photo, by name, and how often two people are in one photo."""
        import numpy as np
        named = np.flatnonzero(np.isin(self.own, list(self.someone)))
        self.inside, self.often, self.together = {}, Counter(), Counter()
        for k in named:
            self.inside.setdefault(int(self.photo[k]), set()).add(int(self.own[k]))
        for who in self.inside.values():
            self.often.update(who)
            self.together.update((a, b) for a in who for b in who if a != b)
        self.by_hand = {}
        for k in np.flatnonzero(self.hand):
            self.by_hand.setdefault(int(self.photo[k]), set()).add(int(self.own[k]))
        named = named[self.when[named] == self.when[named]]
        self.line = named[np.argsort(self.when[named], kind="stable")]
        self.line_when = self.when[self.line]

    def around(self, k) -> dict:
        """{person: [photos of the same hour, of the same half day, of these days]}, without this photo and its copies"""
        import numpy as np
        t, out = self.when[k], {}
        if t != t:
            return out
        a, b = np.searchsorted(self.line_when, [t - DAYS, t + DAYS])
        near = self.line[a:b]
        if not len(near):
            return out
        near = near[(self.photo[near] != self.photo[k]) & (self.x[near] @ self.x[k] <= COPY)]
        for p, _, far, exact in {(int(self.own[j]), int(self.photo[j])): (int(self.own[j]), 0, abs(self.when[j] - t), self.exact[j]) for j in near}.values():
            h = out.setdefault(p, [0, 0, 0])
            h[0] += bool(far <= HOUR and exact and self.exact[k])
            h[1] += far <= HALF_DAY
            h[2] += 1
        return out

    def company(self, k, p) -> float:
        """How much more often than by chance p is in photos with those who are in this one."""
        photo, me, best = int(self.photo[k]), int(self.own[k]), 0.
        for o in self.inside.get(photo, ()):
            if o != me and o != p:
                both = self.together[o, p] - (p == me)  # this photo itself proves nothing
                best = max(best, math.log((both + .1) * len(self.inside) / (self.often[o] * max(self.often[p] - (p == me), 1) + 1)))
        return min(best, 5.)

    def copies(self, rows):
        """A number for each of these faces, the same for all faces of a photo and of its copies."""
        import numpy as np
        up = {}

        def top(a):
            while up.setdefault(a, a) != a:
                up[a] = a = up[up[a]]
            return a
        for s in range(0, len(rows), 1000):
            for i, j in zip(*np.nonzero(self.x[rows[s:s + 1000]] @ self.x[rows].T > COPY)):
                if i + s < j:
                    up[top(int(self.photo[rows[i + s]]))] = top(int(self.photo[rows[j]]))
        return np.array([top(int(self.photo[k])) for k in rows])


def model(w: World, hide=()):
    """learn.Model of everything named by hand except `hide`, with the sure ones among the other faces as further examples."""
    import numpy as np

    from . import learn
    hide = set(map(int, hide))
    rows = np.array([k for k in np.flatnonzero(w.hand) if int(k) not in hide], np.int64)
    no = [(k, p) for k, p in w.no if k not in hide]
    m = learn.Model(w.x[rows], w.own[rows], w.x[[k for k, _ in no]], np.array([p for _, p in no], np.int64))
    rest = np.flatnonzero(~w.hand & (w.side != -1))
    who, sure = m.guess(w.x[rest]) if len(rest) else (rest, rest)
    good = np.asarray(sure) >= EXAMPLE
    m.raw, m.more = w.x[rows], learn._unit(w.x[rest[good]] @ m.space)
    m.more_rows = [np.flatnonzero(who[good] == p) for p in m.people]
    m.head = _head(m.x, np.searchsorted(m.people, w.own[rows]), len(m.people))
    return m


def _head(x, y, n):
    """Weights that tell n people apart, trained on the faces named by hand. Likeness looks at one person at a time; this looks for
    what makes a person different from all the others. Somebody with many photos counts less for each of them."""
    import numpy as np
    w, m, v = (np.zeros((n, x.shape[1]), np.float32) for _ in range(3))
    each = 1 / np.sqrt(np.bincount(y, minlength=n)[y])
    each, at = (each / each.sum()).astype(np.float32)[:, None], np.arange(len(x))
    for i in range(1, ROUNDS + 1):
        p = _share(x, w)
        p[at, y] -= 1
        g = SHARP * (p * each).T @ x + 3e-4 * w
        m, v = .9 * m + .1 * g, .99 * v + .01 * g * g
        w -= .03 * (m / (1 - .9 ** i)) / (np.sqrt(v / (1 - .99 ** i)) + 1e-8)
    return w


def _share(x, w):
    """For each face, how 1 is shared out among the people."""
    import numpy as np
    p = SHARP * (x @ w.T)
    p = np.exp(p - p.max(1, keepdims=True))
    return p / p.sum(1, keepdims=True)


def _top(z, n=3):
    import numpy as np
    n = min(n, z.shape[1])
    return np.partition(z, -n, axis=1)[:, -n:].mean(1)


def rows(w: World, m, faces, tell=None) -> tuple:
    """(face, person, numbers) for the people each face may be. Who is in the photo by hand already is left out."""
    import numpy as np

    from . import learn
    place, who, out_f, out_p, out = {int(p): j for j, p in enumerate(m.people)}, m.people, [], [], []
    for s in range(0, len(faces), 700):
        if tell:
            tell(s / len(faces))
        part = faces[s:s + 700]
        q = learn._unit(w.x[part] @ m.space)
        share = _share(q, m.head)
        near, mid, more, raw = q @ m.x.T, q @ m.centre.T, q @ m.more.T, w.x[part] @ m.raw.T
        a, b, c = (np.empty((len(part), len(who)), np.float32) for _ in range(3))
        for j, r in enumerate(m.rows):
            z = near[:, r]
            a[:, j] = .5 * _top(z) + .5 * mid[:, j]
            no = 2 * np.maximum(0, (q @ m.no[j].T).max(1) - a[:, j]) if len(m.no[j]) else 0  # closer to somebody who is not them
            b[:, j] = _top(np.concatenate([z, more[:, m.more_rows[j]]], 1)) if len(m.more_rows[j]) else _top(z)
            c[:, j] = raw[:, r].max(1)
            for v in (a, b, c):
                v[:, j] -= no
        for i, k in enumerate(part):
            k = int(k)
            there = w.by_hand.get(int(w.photo[k]), set()) - ({int(w.own[k])} if w.hand[k] else set())
            gone = [place[p] for p in there if p in place and p > 0]
            for z in (a, b):
                z[i, gone] = -1
            near_by = w.around(k)
            order = np.argsort(-a[i], kind="stable")
            take = [int(j) for j in order[:FEW[0]]]
            take += [j for j in sorted((place[p] for p, h in near_by.items() if h[1] and p in place), key=lambda j: -a[i, j]) if j not in take][:FEW[1]]
            ta, tb = np.sort(a[i])[::-1][:2], np.sort(b[i])[::-1][:2]
            others = len(w.inside.get(int(w.photo[k]), set()) - {int(w.own[k])})
            size, dated = math.log2(min(max(w.high[k], 20), 400) / 100), w.when[k] == w.when[k]
            for j in take:
                p = int(who[j])
                if j in gone:
                    continue
                hour, day, days = near_by.get(p, (0, 0, 0))
                la, lb = (float(z[i, j] - (t[1] if len(t) > 1 and z[i, j] == t[0] else t[0])) if len(t) > 1 else .15 for z, t in ((a, ta), (b, tb)))
                v = float(a[i, j])
                out_f.append(k)
                out_p.append(p)
                out.append((v, min(max(la, -.3), .15), min(max(la, -.3), 0), float(b[i, j]), min(max(lb, -.3), .15), float(c[i, j]), w.side[k] < .5, w.side[k] == -1, size,
                            w.score[k], math.log1p(w.often[p]), hour > 0, math.log1p(hour), day > 0, math.log1p(day), days > 0, dated and not day,
                            w.company(k, p) if p in w.someone else 0., math.log1p(others), (day > 0) * v, (hour > 0) * max(la, -.3),
                            math.log(share[i, j] + 1e-5), share[i, j]))
    return np.array(out_f, np.int64), np.array(out_p, np.int64), np.array(out, np.float64).reshape(-1, NUMBERS)


def _fit(z, y, pull=1.):
    import numpy as np
    z = np.c_[z, np.ones(len(z))]
    b, hold = np.zeros(z.shape[1]), np.r_[np.full(z.shape[1] - 1, pull), 1e-6]
    for _ in range(25):
        p = 1 / (1 + np.exp(-np.clip(z @ b, -30, 30)))
        b -= np.linalg.solve((z * (p * (1 - p) + 1e-9)[:, None]).T @ z + np.diag(hold), z.T @ (p - y) + hold * b)
    return b


def value(how: dict, z):
    """The number between 0 and 1 for each row of numbers."""
    import numpy as np
    b = np.array(how["weights"])
    return 1 / (1 + np.exp(-np.clip((z - np.array(how["mean"])) / np.array(how["spread"]) @ b[:-1] + b[-1], -30, 30)))


def best(face, person, p) -> tuple:
    """(faces, the likeliest person of each, how sure, rows)"""
    import numpy as np
    o = np.lexsort((-p, face))
    o = o[np.r_[True, face[o][1:] != face[o][:-1]]] if len(o) else o
    return face[o], person[o], p[o], o


def study(w: World, tell=None) -> dict | None:
    """Find out how much each number counts: {"weights", "mean", "spread", "found", "right"}. found, right: of 100 faces of people who can
    be known, how many would get their name by themselves, and how many of the names given are right, each tried on faces it was not fitted to."""
    import numpy as np
    hand = np.flatnonzero(w.hand)
    group = w.copies(hand)
    some = np.unique(group)
    if len(some) < PARTS * 5:
        return None
    part = np.random.default_rng(3).integers(PARTS, size=len(some))[np.searchsorted(some, group)]
    got = []
    for k in range(PARTS):
        if tell:
            tell(k / PARTS)
        new = hand[part == k]
        if len(new) and len(new) < len(hand):
            m = model(w, new)
            f, p, z = rows(w, m, new)
            got.append((f, p, z, np.full(len(f), k), np.isin(w.own[f], m.people)))
    face, person, z, part, can = (np.concatenate(x) for x in zip(*got))
    y = (w.own[face] == person).astype(float)
    if not 20 < y.sum() < len(y) - 20:
        return None
    how = {"mean": z.mean(0).round(5).tolist(), "spread": np.where(z.std(0) < .001, 1, z.std(0)).round(5).tolist()}
    flat, p = (z - np.array(how["mean"])) / np.array(how["spread"]), np.zeros(len(z))
    for k in np.unique(part):
        b = _fit(flat[part != k], y[part != k])
        p[part == k] = value({**how, "weights": b}, z[part == k])
    how["weights"] = _fit(flat, y).round(5).tolist()
    face, person, p, o = best(face, person, p)
    who = np.isin(person, list(w.someone))
    named, right = who & (p >= SURE) & (w.side[face] != -1), y[o] > 0
    all_ = np.isin(w.own[face], list(w.someone)) & can[o]
    how |= {"found": round(100 * int((named & right).sum()) / max(int(all_.sum()), 1)), "right": round(100 * int((named & right).sum()) / max(int(named.sum()), 1), 1), "version": VERSION}
    TRIED[:] = [face, person, p, right, can[o]]
    return how


def judge(w: World, how: dict, tell=None) -> tuple:
    """(faces, likeliest person of each, how sure) for everything not named by hand."""
    import numpy as np
    m, rest = model(w), np.flatnonzero(~w.hand)
    if not len(rest):
        return rest, rest, np.zeros(0)
    never = {(int(j), p) for k, p in w.no for j in np.flatnonzero(w.x @ w.x[k] > COPY)} | set(w.no)  # a no also counts for the same face in a copy
    who, like = m.guess(w.x[rest])
    plain = np.array([s >= PLAIN and c != -1 and (k, p) not in never and p not in w.by_hand.get(h, ())
                      for k, p, s, c, h in zip(rest.tolist(), who.tolist(), like.tolist(), w.side[rest].tolist(), w.photo[rest].tolist())], bool)
    face, person, z = rows(w, m, rest[~plain], tell and (lambda at: tell(.4 + .6 * at)))
    fits = np.array([x not in never for x in zip(face.tolist(), person.tolist())], bool)
    face, person, p, _ = best(face[fits], person[fits], value(how, z[fits]) if fits.any() else np.zeros(0))
    p = np.where(w.side[face] == -1, np.minimum(p, KEEP - .001), p)  # no eyes, nose and mouth: never by itself, but the photo may tell
    return np.r_[rest[plain], face], np.r_[who[plain], person], np.r_[np.full(int(plain.sum()), .999), p]
