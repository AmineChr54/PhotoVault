"""Which pictures stand for a time: the cover of a period on Life, those beside it, and the ones of trips and of this day in
earlier years. They should come from the place in the name, be good ones, and be different each time.

Nothing is opened here. What is known about the pictures already is enough: date, camera, place, sharpness if it was measured,
and what the AI makes of them (ai/wall.py, handed in, since core does not know the AI)."""
import bisect
import copy
import datetime as dt
import heapq
import math
import random
import re

from . import marks, places

SHOW, SPARE = 7, 3  # the cover and six beside it, and what comes in when the user does not want one of them
MOMENT = 5 * 60  # seconds: two pictures closer than this show the same
NEAR = 3 * 3600  # so far from a photo with a place, on the same day, one without was taken there too
GOOD = .3  # a score below is shown only if there is nothing else
KEEP = 16  # the best ones of each part of a period, among which chance decides
NO_CAMERA = .3  # less without camera data: often sent by somebody
NO_TASTE = (.5, .2)  # the score with and without camera data if the AI knows nothing
KNOWN = .12  # more with somebody the user has named
ME = .15  # and so much more on top with the user themselves
FACES = {"me": 3, "known": 2, "some": 1, "none": 0}  # who is in a picture: the user, somebody else with a name, only faces without one, nobody
INSTEAD = {3: 0, 1: 1, 0: 2, None: 2, 2: 3}  # in which order they come in their childhood. None: not searched for faces yet
ENOUGH = 4  # with so many pictures of the user from their childhood, a smaller wall is better than one with others on it
DULL, DARK = .12, 40  # bestshot's "tile": sharp from here on, and "light" (0-255)
SQUASHED = .15  # blurry and dark pictures compress well: this share of each camera's pictures gets less
OTHER_NAMES = {"usa": "united states", "america": "united states", "uk": "united kingdom", "uae": "united arab emirates", "holland": "netherlands"}


# ---------- what the user does not want to see there
def leave_out(conn, file_id) -> str | None:
    """Never show this picture on Life by itself again. It stays in its period and everywhere else. Returns what bring_back()
    needs, None if it was left out already."""
    key, = marks._keys(conn, [file_id])  # refuses if a different photo has the same key
    new = conn.execute("INSERT OR IGNORE INTO not_on_wall(key) VALUES (?)", (key,)).rowcount
    conn.commit()
    return key if new else None


def bring_back(conn, key) -> None:
    """Also if there is only a lighter copy of it since then: that one has the note too."""
    there = {r[0] for r in conn.execute("SELECT key FROM not_on_wall")}
    conn.executemany("DELETE FROM not_on_wall WHERE key=?", [(k,) for k in marks._follow(conn, str(key), there)])
    conn.commit()


def is_still(conn, file_id, key) -> bool:
    """Is this file the picture that had this key, perhaps as a lighter copy by now?"""
    r = conn.execute(f"SELECT {marks.KEY} FROM files WHERE id=?", (int(file_id),)).fetchone()
    return r is not None and r[0] in marks._follow(conn, str(key), {r[0]})


# ---------- places
def _words(text):
    return " ".join(w for w in re.findall(r"[^\W_]+", places.fold(text)))


def places_in(name, known) -> dict:
    """Which of the known places the name of a period is about: {place: how far off it is}. known: {(city, region, country): words_of()}.
    0 is what the name says. If a country or region is named and also a city in it, the rest of the country is 1: better than
    an unknown place, but not what was meant."""
    text = f" {_words(name)} "
    for short, long in OTHER_NAMES.items():
        text = text.replace(f" {short} ", f" {long} ")
    hit = {}
    for p, words in known.items():
        kinds = [k for k, w in enumerate(words) if w and w in text]
        if kinds:
            hit[p] = kinds[0]  # the narrowest one that is named
    # what is named by its country only is further off if a city or region of that country is named too, and so on
    inner = {(k, p[k]) for p, n in hit.items() for k in range(n + 1, 3)}
    return {p: int((n, p[n]) in inner) for p, n in hit.items()}


def words_of(place) -> tuple:
    """The names of a place as they are looked for in a text: whole words only."""
    return tuple(w and f" {w} " for w in (_words(n or "").removeprefix("the ") for n in place))


# ---------- what is known about all pictures
def _by_key(cur, table, where="1") -> set:
    """Ids of the files with a key in this table. The size comes first, it has an index: the key is only worked out for a few."""
    return {i for i, in cur.execute(f"SELECT id FROM files WHERE size IN (SELECT CAST(key AS INTEGER) FROM {table} WHERE {where}) "
                                    f"AND {marks.KEY} IN (SELECT key FROM {table} WHERE {where})")}


def _end(last):
    """Behind every date of this day."""
    return (last or "9999-12-31") + " 99"


class Pool:
    """Everything with a date, in the order of time, and how good each picture is.

    How good they are takes a while to work out and may be a little old. What is there, when it was, and what the user does not
    want to see is quick: now() brings that up to date.
    real: SQL condition for files with a date. without: paths that are not shown by chance. odd: ids that are no memories
    (junk.no_memories). taste: {path: 0 to 1}, how much a picture looks like one to remember. faces: {path: one of FACES}."""

    def __init__(self, conn, real, without=frozenset(), odd=frozenset(), taste=None, faces=None):
        self.real, self.without, self.was_odd, self.clock = real, without, odd, {}
        self.me = "me" in (faces or {}).values()  # does anybody know what the user looks like?
        self.facts, self.id_of = self._facts(conn, taste or {}, faces or {})  # id -> size, modified time, score, good, face, place, path
        self.rows, self.marked, self.short = [], (set(),) * 6, {}  # short: period -> the best ones of each part, see _best()
        self.ids, self.days = [], []  # in the order of time
        # by id. time: None if it is only a guess. score: None if it should never be shown by chance. good: 1 if only because of who is in it, else 2
        self.day, self.time, self.score, self.good, self.face, self.place, self.wide = {}, {}, {}, {}, {}, {}, {}
        self.odd, self.videos = set(), set()
        self.odd_days, self.video_days = [], []
        self._update(conn, frozenset(), True)

    def now(self, conn, hidden=frozenset(), files=True) -> "Pool":
        """The same with the files, dates and marks of this moment, and without those in `hidden` (paths or marks.KEY). Itself if nothing changed.
        files: False if nothing was written to this database, then only `hidden` counts."""
        new = copy.copy(self)
        return new if new._update(conn, hidden, files) else self

    def _update(self, conn, hidden, files) -> bool:
        """Only what is different is looked at, so this takes as long as reading the list."""
        cur, rows = conn.cursor(), self.rows
        cur.row_factory = None
        gone, dropped, kept, rough, _, _ = self.marked
        if files:
            # One long text with the id, date, size and time of each file, only to see what is different: half the time of reading rows.
            rows = (cur.execute(f"""SELECT group_concat(id || ' ' || date_taken || size || CAST(mtime * 100 + 0.00005 AS INTEGER), '|') FROM files WHERE {self.real} AND date_taken IS NOT NULL""").fetchone()[0] or "").split("|")
            gone, dropped, rough = _by_key(cur, "marks", "hidden=1"), _by_key(cur, "not_on_wall"), _by_key(cur, "rough_dates")
            kept = _by_key(cur, "marks", "favorite=1 OR date IS NOT NULL OR COALESCE(caption,'')<>''")  # no longer odd, see junk.LOOKED_AFTER
            rough = {i for i in rough if cur.execute(f"SELECT 1 FROM files WHERE id=? AND {marks.ROUGH}", (i,)).fetchone()}
        # By the path of now and by that of the last thorough look: a file may have been moved since, and the AI may know either one.
        # Size and time find it in any case.
        theirs = {i for i, p, k in cur.execute(f"SELECT id, path, {marks.KEY} FROM files") if p in hidden or k in hidden} if hidden else set()
        theirs |= {self.id_of[p] for p in hidden if p in self.id_of}
        marked = gone, dropped, kept, rough, hidden, theirs
        other = [] if rows == self.rows else [r for two in zip(rows, self.rows) if two[0] != two[1] for r in two] \
            if len(rows) == len(self.rows) else set(rows) ^ set(self.rows)
        changed = {int(r.split(" ", 1)[0]) for r in other if r}.union(*(a ^ b for n, (a, b) in enumerate(zip(marked, self.marked)) if n != 4 and a is not b))
        self.rows, self.marked = rows, marked
        if not changed:
            return False
        for name in ("day", "time", "score", "good", "face", "place", "wide", "odd", "videos", "short"):
            setattr(self, name, copy.copy(getattr(self, name)))  # somebody may be choosing from the old one
        odd, videos = self.odd.copy(), self.videos.copy()
        better = []  # days on which something came or got better: those periods choose their best ones again
        fresh = f"SELECT id, path, date_taken, size, mtime, kind, date_src, camera, width>height, {marks.KEY} FROM files WHERE {self.real} AND date_taken IS NOT NULL"
        was = {i: [d.pop(i, None) for d in (self.day, self.score, self.good, self.time)] for i in changed}
        self.odd -= changed
        self.videos -= changed
        for row in cur.execute(fresh).fetchall() if len(changed) > 1000 else [r for i in changed for r in cur.execute(fresh + " AND id=?", (i,))]:
            i = row[0]
            if i in changed and i not in gone:
                self._add(conn, row, marked)
                day, score, good, clock = was[i]
                if self.score[i] is not None and (score is None or day != self.day[i] or clock != self.time[i] or self.score[i] > score or self.good[i] > good):
                    better.append(self.day[i])
        moved = [i for i in changed if self.day.get(i) != was[i][0]]
        if len(moved) > 1000:
            rows = sorted((d, i) for i, d in self.day.items())
            self.ids, self.days = [i for _, i in rows], [d for d, _ in rows]
        elif moved:
            self.ids, self.days = self.ids.copy(), self.days.copy()
            for i in moved:
                for day, comes in ((was[i][0], False), (self.day.get(i), True)):
                    if day is not None:
                        a, b = bisect.bisect_left(self.days, day), bisect.bisect_right(self.days, day)
                        n = bisect.bisect_left(self.ids, i, a, b)  # those of the same time are in the order of their ids
                        if comes:
                            self.ids.insert(n, i)
                            self.days.insert(n, day)
                        else:
                            del self.ids[n], self.days[n]
        if moved or self.odd != odd or self.videos != videos:
            self.odd_days, self.video_days = sorted((self.day[i], i) for i in self.odd), sorted(self.day[i] for i in self.videos - self.odd)
        if better:
            self.short = {k: v for k, v in self.short.items() if not any(k[1] <= d <= _end(k[2]) for d in better)}
        return True

    @property
    def left_out(self) -> set:
        """Ids of those the user does not want to see on Life."""
        return self.marked[1]

    @property
    def theirs(self) -> set:
        """Ids of the photos in `hidden`."""
        return self.marked[5]

    def _add(self, conn, row, marked):
        i, path, day, size, mtime, kind, src, camera, wide, key = row
        _, dropped, kept, rough, _, theirs = marked
        fact = self.facts.get(i)
        if fact and fact[:2] != (size, mtime) and not self._same(conn, fact[:2], (size, mtime), key):
            fact = None  # an id can mean another file after a scan
        if fact and i in self.was_odd and i not in kept and src != "manual":
            self.odd.add(i)
        if kind == "video":
            self.videos.add(i)
        _, _, score, good, self.face[i], self.place[i], _ = fact or (0, 0, NO_TASTE[1] if camera else 0, 0, None, None, "")  # a new one: only if there is nothing else
        never = kind == "video" or i in self.odd or i in dropped or path in self.without or i in theirs  # by chance
        self.day[i], self.time[i], self.wide[i] = day, None if i in rough else self._clock(day), bool(wide)
        self.score[i], self.good[i] = None if never else score, 0 if never else good

    @staticmethod
    def _same(conn, was, now, key) -> bool:
        """Did this file only become a lighter copy, or the original came back?"""
        old = f"{was[0]}|{int(was[1] * 100 + 0.00005)}"  # marks.KEY
        return conn.execute("SELECT 1 FROM lightened WHERE key=? AND orig_size=? AND orig_mtime=? OR key=? AND orig_size=? AND orig_mtime=?",
                            (key, *was, old, *now)).fetchone() is not None

    def _clock(self, day):
        t = self.clock.get(day)
        if t is None:
            t = self.clock[day] = dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp()
        return t

    def _facts(self, conn, taste, faces) -> tuple:
        have = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        cur = conn.cursor()
        cur.row_factory = None
        # Putting the tables together here and not in SQL: twice as fast, because the key would be calculated for each of them.
        rows = cur.execute(f"""SELECT id, path, kind='image', camera, date_taken, size, mtime, width, height, {marks.KEY} FROM files
                               WHERE {self.real} AND date_taken IS NOT NULL ORDER BY date_taken""").fetchall()
        geo = {k: tuple(p) for k, *p in cur.execute("SELECT key, city, region, country FROM geo WHERE country IS NOT NULL")} if "geo" in have else {}
        sharp = {k: p for k, *p in cur.execute("SELECT key, json_extract(data, '$.tile'), json_extract(data, '$.light') FROM quality")} if "quality" in have else {}
        rough = {i for i, in cur.execute(f"SELECT id FROM files WHERE {marks.ROUGH}")}
        full = dict(cur.execute("SELECT key, orig_size FROM lightened WHERE state IN ('in','emptied')"))  # a lighter copy says nothing about the picture
        density = {}
        for _, _, image, camera, _, size, _, width, height, key in rows:
            if image and camera and width and height:
                density.setdefault(camera, []).append(full.get(key, size) / (width * height))
        least = {c: sorted(d)[int(len(d) * SQUASHED)] for c, d in density.items() if len(d) >= 50}
        where = [geo.get(r[9]) for r in rows]
        self.known = {p: words_of(p) for p in set(where) if p}
        self._near(where, [None if r[0] in rough or not r[3] else self._clock(r[4]) for r in rows], [r[4][:10] for r in rows])
        out = {}
        for (i, path, _, camera, _, size, mtime, width, height, key), place in zip(rows, where):
            face, s = FACES.get(faces.get(path)), taste.get(path)
            less = NO_CAMERA if s is not None and not camera else 0
            s = (NO_TASTE[not camera] if s is None else s) + KNOWN * (face in (2, 3))
            tile, light = sharp.get(key, (None, None))
            if tile is not None and tile < DULL:
                s -= .3 if tile >= .05 else 1
            if light is not None and light < DARK:
                s -= .3
            if camera in least and width and height and (d := full.get(key, size) / (width * height)) < least[camera]:
                s -= .3 * (1 - d / least[camera])
            good = (s >= GOOD) + (s - KNOWN * (face in (2, 3)) >= GOOD)
            out[i] = size, mtime, s - less + ME * (face == 3), good, face, place, path
        return out, {r[1]: r[0] for r in rows}

    @staticmethod
    def _near(where, times, days):
        """A photo without a place gets the one of the nearest photo in time. Not if it has no camera data (no time here): that
        one can be from anywhere, and often only its day is known."""
        sure = [i for i, p in enumerate(where) if p and times[i] is not None]
        known = [times[i] for i in sure]
        for i, p in enumerate(where):
            if p or times[i] is None:
                continue
            n = bisect.bisect_left(known, times[i])
            near = min((sure[j] for j in (n - 1, n) if 0 <= j < len(sure)), key=lambda j: abs(times[j] - times[i]), default=None)
            if near is not None and abs(times[near] - times[i]) <= NEAR and days[near] == days[i]:
                where[i] = where[near]

    def between(self, first, last) -> list:
        """The ids of this time."""
        return self.ids[bisect.bisect_left(self.days, first):bisect.bisect_left(self.days, _end(last))]

    def count(self, first, last) -> tuple:
        """(how many, how many of them are videos, the odd ones) of this time. The odd ones don't count."""
        def part(days, key=None):
            return slice(bisect.bisect_left(days, first, key=key), bisect.bisect_left(days, _end(last), key=key))
        every, videos, odd = part(self.days), part(self.video_days), part(self.odd_days, lambda x: x[0])
        others = [i for _, i in self.odd_days[odd]]
        return every.stop - every.start - len(others), videos.stop - videos.start, others

    # ----- choosing
    def _tiers(self, name, part, own=False) -> list:
        """[(kind, pictures, all with the user)] of this time. Each group is only used if those before it don't fill the wall, and the kinds,
        (from somewhere else, not a good one), are not mixed: the worse ones are for when there is nothing better.
        own: first all with the user, good or not, and the others in the order of INSTEAD. The last value is False without it."""
        about, tiers = places_in(name, self.known), {}
        for i in part:
            if self.score[i] is not None:
                p = self.place[i]
                there = 0 if not about else 2 if not p else about.get(p, 3)  # there, near there, nobody knows, somewhere else
                who = INSTEAD[self.face[i]] if own else 1
                tiers.setdefault((who > 0, there == 3, self._poor(i, own), who, there), []).append(i)
        return [(k[1:3], tiers[k], not k[0]) for k in sorted(tiers)]

    def _poor(self, i, own) -> bool:
        """own: a name doesn't make a picture a good one there, or the brothers would come before everybody without a name."""
        return self.good[i] < 1 + own

    def _best(self, part, own=False):
        """{(part of the time, with people): [the best ones]}, few from the same moment. part is in the order of time."""
        first, last, groups = self._when(part[0]), self._when(part[-1]), {}
        for i in part:
            groups.setdefault((min(SHOW - 1, int(SHOW * (self._when(i) - first) / (last - first or 1))), bool(self.face[i])), []).append(i)
        out = {}
        for k, those in groups.items():
            taken, best = {}, []
            for i in heapq.nlargest(KEEP * 40, those, key=self.score.__getitem__):
                t = self._time(i, own)
                moment = i if t is None else t // MOMENT
                taken[moment] = taken.get(moment, 0) + 1
                if taken[moment] <= 2:
                    best.append(i)
                    if len(best) == KEEP:
                        break
            out[k] = best
        return out

    def _time(self, i, own):
        """None if nobody knows. own: also if only the day is known, as in the name of a scanned print: a whole birthday is no moment."""
        return None if own and self.day[i].endswith(" 00:00:00") else self.time[i]

    def _when(self, i):
        """Also for those whose time is only a guess: good enough to spread them."""
        return self._clock(self.day[i])

    def choose(self, name, first, last, n=SHOW + SPARE, keep=(), avoid=(), own=False) -> list:
        """Up to n ids for a period, the cover first. keep: ids that are shown already, avoid: rather not these.
        own: the childhood of the user, so with them in it. Others only come in if there are fewer than ENOUGH of those."""
        own = own and self.me
        key = name, first, last, own
        if key not in self.short:
            tiers = self._tiers(name, self.between(first, last), own)
            self.short[key] = [(kind, self._best(those, own), me) for kind, those, me in tiers], {i: kind for kind, those, _ in tiers for i in those}
        tiers, kinds = self.short[key]
        here = lambda i: i in self.day and first <= self.day[i] < _end(last)
        got = [i for i in keep if here(i)]
        keep, avoid = len(got), set(avoid)
        for kind, best, me in tiers:
            if got and not me and (kind > min((kinds[i] for i in got if i in kinds), default=kind) or own and sum(self.face[i] == 3 for i in got) >= ENOUGH):
                break
            best = {k: [i for i in b if here(i) and self.score[i] is not None and self._poor(i, own) == kind[1]] for k, b in best.items()}  # some may be gone since
            self._fill(got, best, n, avoid, own)
            self._fill(got, best, n, (), own)
        new = got[keep:]
        if not new and not keep and any(here(i) and self.score[i] is not None for i in kinds):  # all of the best ones are gone since
            del self.short[key]
            return self.choose(name, first, last, n, own=own)
        if not keep and new:  # the large one: wide, and rather a good one
            who = [INSTEAD[self.face[i]] if own else 0 for i in new[:SHOW]]
            lead = self._one([i for i, w in zip(new, who) if w == min(who)], lambda i: 2.5 if self.wide[i] else 1)
            new.remove(lead)
            new.insert(0, lead)
        return new

    def _fill(self, got, best, n, avoid, own=False):
        """Adds to got, first one from each part of the time, then from anywhere."""
        if len(got) >= n:
            return
        turns = sorted({k[0] for k in best}, key=lambda _: random.random())
        left = {k: [i for i in b if i not in avoid] for k, b in best.items()}
        for j in got:
            left = self._others(left, j, own)
        for turn in (*turns, *[None] * n):
            if len(got) >= n:
                return
            those = [i for k, b in left.items() if turn in (None, k[0]) for i in b]
            if those:
                people = sum(bool(self.face[i]) for i in got)
                more = people - (len(got) - people)  # people and places take turns
                days, towns = {self.day[i][:10] for i in got}, {self.place[i] for i in got if self.place[i]}

                def fits(i):
                    w = .15 if self.day[i][:10] in days else 1
                    if self.face[i] is not None and (more > 0) == bool(self.face[i]) and more:
                        w *= .25
                    return w * (.6 if self.place[i] in towns else 1)
                got.append(self._one(those, fits))
                left = self._others(left, got[-1], own)
            elif turn is None:
                return

    def _others(self, left, j, own=False) -> dict:
        """Without j and what was taken in the same moment."""
        t, time = self._time(j, own), {i: self._time(i, own) for b in left.values() for i in b} if own else self.time
        if t is None:
            return {k: [i for i in b if i != j] for k, b in left.items()}
        a, z = t - MOMENT, t + MOMENT
        return {k: [i for i in b if i != j and ((x := time[i]) is None or not a < x < z)] for k, b in left.items()}

    def _one(self, those, fits=lambda i: 1):
        top = max(self.score[i] or 0 for i in those)
        return random.choices(those, [fits(i) * math.exp(6 * ((self.score[i] or 0) - top)) for i in those])[0]

    def pick(self, ids) -> int | None:
        """One of these, rather a good one. None if none of them should be shown by chance."""
        those = [i for i in ids if self.score.get(i) is not None]
        those = [i for i in those if self.good[i]] or those
        return self._one(those) if those else None
