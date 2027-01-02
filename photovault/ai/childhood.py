"""Childhood photos: finds pictures of old prints and of small children, so that the user can say roughly when they were.

Such photos carry the date on which somebody photographed the print with a phone, or sent it in a chat. Which ones they are
is told by the picture vectors of ai.db, compared with a few descriptions; the user decides. No numpy here, see web/search.py."""
import copy
import datetime as dt
import json
import threading
import time

from ..core import db, junk, marks
from . import family, store

OLD = ("an old printed family photo from an album", "a faded photograph from the 2000s of a small child",
       "a photo of a printed photograph on a table", "a class photo of elementary school children",
       "an old birthday party of a small child, scanned photo")
NEW = ("a selfie", "a screenshot of a phone", "a photo of a young man", "a landscape", "a document", "a photo of friends",
       "food on a table", "a modern smartphone photo of a child")
CLOSER = 0.02  # so much more like one of OLD than like any of NEW
SHARED = 0.025  # less is enough for what somebody sent: most old family photos come that way
HINT = 0.005  # and a little less for a small picture, and for one with a face, if there is no camera data
SMALL = 1100  # pixels
LESS = 0.025  # with "less certain ones too"
WORDS = "childhood_vecs_v1"  # in the meta table of ai.db: the texts never change, so the model is only needed once
# Name, from this age on, up to this age.
AGES = (("Baby", 0, 1), ("1–2", 1, 3), ("3–5", 3, 6), ("6–10, elementary school", 6, 11), ("11–14", 11, 15), ("15–18", 15, 19))
CHILD = 15  # up to this age a chapter should show the user, and not their brothers and friends


# ---------- finding them
def vectors_of(ai, encoder, key, texts) -> list | None:
    """The vectors of these texts, kept in the meta table under this key, or None if there is no model to ask. Waits for it."""
    row = ai.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    try:
        got = json.loads(row["value"]) if row else {}
        if got.get("texts") == texts and len(got["vecs"]) == len(texts):
            return got["vecs"]
    except (ValueError, AttributeError, LookupError, TypeError):
        pass
    vecs = []
    for text in texts:
        while (vec := encoder(text)) is None:
            if encoder.status not in ("loading", "ready"):
                return None
            while encoder.status == "loading":  # mine, or what somebody is searching for: that goes first
                time.sleep(0.05)
        vecs.append([round(float(x), 6) for x in vec])
    ai.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, json.dumps({"texts": texts, "vecs": vecs})))
    ai.commit()
    return vecs


class Finder:
    """vectors and encoder: those of the search. Works on its own thread, so asking never waits."""

    def __init__(self, vectors, encoder):
        self.vectors, self.encoder = vectors, encoder
        self.lock, self.thread = threading.Lock(), None
        self.scores, self.upto, self.problem = None, 0, ""  # {hash: score}, last vector that is in there

    def find(self, conn, ai, more=False) -> dict:
        """{"state", "ids", "waiting"}, best first, with the less certain ones if `more`. waiting: pictures without a vector yet. state: ready, looking (ask again in a moment), none (no picture was looked at yet), off
        (AI not set up) or failed."""
        top = ai.execute("SELECT COALESCE(MAX(rowid),0) FROM embedding").fetchone()[0]
        if not top:
            return {"state": "none", "ids": [], "waiting": 0}
        with self.lock:
            busy = self.thread is not None and self.thread.is_alive()
            if self.scores is None and self.problem and not busy:
                state, self.problem = self.problem, ""  # said once, the next visit tries again
                return {"state": state, "ids": [], "waiting": 0}
            if self.upto != top and not busy:
                self.thread = threading.Thread(target=self._look, args=(ai.execute("PRAGMA database_list").fetchone()[2],), daemon=True)
                self.thread.start()
        if self.scores is None:
            return {"state": "looking", "ids": [], "waiting": 0}
        ids, waiting = self._ids(conn, ai, self.scores, more)
        return {"state": "ready", "ids": ids, "waiting": waiting}

    @staticmethod
    def _ids(conn, ai, scores, more=False) -> tuple:
        """Not the hidden ones, those whose date the user has set already, and those that are not from their childhood."""
        cur = ai.cursor()
        cur.row_factory = None
        seen = dict(cur.execute("SELECT path, hash FROM seen"))
        faces = {h for h, in cur.execute("SELECT DISTINCT hash FROM face WHERE rejected=0")}
        broken = {h for h, in cur.execute("SELECT hash FROM photo WHERE status<>'ok'")}  # could not be read, so there will be no vector
        rows = conn.execute(f"""SELECT id, path, rel, camera, date_taken, MAX(width, height) AS side FROM files WHERE kind='image' AND COALESCE(date_src,'')<>'manual'
            AND {marks.KEY} NOT IN (SELECT key FROM marks WHERE hidden=1 OR date IS NOT NULL)
            AND {marks.KEY} NOT IN (SELECT key FROM not_childhood)""").fetchall()
        found, waiting, least = [], 0, CLOSER - (LESS if more else 0)
        for r in rows:
            h = seen.get(r["path"])
            score = scores.get(h)
            if score is None:
                waiting += h not in broken
                continue
            if not r["camera"]:
                score += SHARED * junk.shared(r["rel"]) + HINT * ((r["side"] or SMALL) < SMALL) + HINT * (h in faces)
            if score > least:
                found.append((-score, r["date_taken"] or "", r["id"]))
        return [i for _, _, i in sorted(found)], waiting

    def _look(self, path):
        problem = "failed"
        try:
            ai = store.connect(path)
            try:
                top = ai.execute("SELECT COALESCE(MAX(rowid),0) FROM embedding").fetchone()[0]
                words = self._words(ai)
                if not words:
                    problem = "off" if self.encoder.status == "off" else "failed"
                    return
                self.vectors.load(ai)
                scores = self._score(words)
                if scores is not None:
                    self.scores, self.upto, problem = scores, top, ""
            finally:
                ai.close()
        finally:
            self.problem = problem

    def _words(self, ai):
        return vectors_of(ai, self.encoder, WORDS, [*OLD, *NEW])

    def _score(self, words):
        now = copy.copy(self.vectors)  # a search may load more in the meantime
        got = [now.compare(v) for v in words]
        if None in got:
            return None
        old = [max(x) for x in zip(*(s for _, s in got[:len(OLD)]))]
        new = [max(x) for x in zip(*(s for _, s in got[len(OLD):]))]
        return {h: old[i] - new[i] for h, i in got[0][0].items()}


# ---------- not from my childhood
def leave_out(conn, ids) -> list:
    """Never offer these again. Returns what bring_back() needs."""
    rows = [conn.execute(f"SELECT {marks.KEY} AS key FROM files WHERE id=?", (int(i),)).fetchone() for i in ids]
    if None in rows:
        raise LookupError("A selected photo is not there any more")
    have = {r["key"] for r in conn.execute("SELECT key FROM not_childhood")}
    new = list(dict.fromkeys(r["key"] for r in rows if r["key"] not in have))
    conn.executemany("INSERT OR IGNORE INTO not_childhood(key) VALUES (?)", [(k,) for k in new])
    conn.commit()
    return new


def bring_back(conn, keys) -> int:
    conn.executemany("DELETE FROM not_childhood WHERE key=?", [(k,) for k in keys])
    conn.commit()
    return len(keys)


# ---------- how old was I?
def birth(conn) -> dt.date | None:
    value = db.get_meta(conn, "birth_date")
    return dt.date.fromisoformat(value) if value else None


def set_birth(conn, value) -> None:
    try:
        day = dt.date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError("The date must look like 1990-07-01") from None
    if not dt.date(1900, 1, 1) <= day <= dt.date.today():
        raise ValueError("That date can't be right")
    db.set_meta(conn, "birth_date", day.isoformat())
    conn.commit()


def birthday(born, age) -> dt.date:
    try:
        return born.replace(year=born.year + age)
    except ValueError:  # 29 February
        return dt.date(born.year + age, 3, 1)


def ages(born, today=None) -> list:
    """What can be chosen: [{"name", "years"}]. Without a date of birth the years are not known."""
    today, out = today or dt.date.today(), []
    for name, a, b in AGES:
        if not born:
            out.append({"name": name, "years": ""})
        elif birthday(born, a) <= today:
            first, last = birthday(born, a).year, min(birthday(born, b) - dt.timedelta(days=1), today).year
            out.append({"name": name, "years": str(first) if first == last else f"{first}–{last}"})
    return out


def is_own(born, first, period, today=None) -> bool:
    """Is this chapter about the time when the user was a child? Most of it has to be (high school may start at 14), and it ends before they were
    grown up. Without a date of birth it is the time before first, the day of the first photo from a camera of their own
    (junk.no_memories)."""
    if period["kind"] != "chapter":
        return False
    if not born:
        return bool(first and period["last_day"] and period["last_day"] < first)
    a, b = (dt.date.fromisoformat(d) if d else today or dt.date.today() for d in (period["first_day"], period["last_day"]))
    return born <= b < birthday(born, AGES[-1][2]) and a + (b - a) / 2 < birthday(born, CHILD)


def day_for(born, age=None, year=None, today=None) -> dt.date:
    """The middle of an age (a number in AGES) or of a year: the best guess if nothing else is known."""
    today = today or dt.date.today()
    if year is not None:
        first, last = dt.date(min(max(int(year), 1), 9998), 1, 1), dt.date(min(max(int(year), 1), 9998), 12, 31)
        if born and last < born:
            raise ValueError("That was before you were born")
        first = max(first, born) if born else first
    else:
        if not born:
            raise ValueError("Say when you were born first")
        if not 0 <= int(age) < len(AGES):
            raise ValueError("Choose how old you were")
        first, last = birthday(born, AGES[int(age)][1]), birthday(born, AGES[int(age)][2]) - dt.timedelta(days=1)
    last = min(last, today)
    if first > last or first.year < 1900:
        raise ValueError("That year can't be right")
    return first + (last - first) // 2


# ---------- what the periods want to know
def faces(ai) -> dict:
    """{path: "me" (the user, see family.me(), perhaps with others), "known" (somebody else with a name), "some" or "none"} for every
    picture that was searched for faces."""
    return {r["path"]: ("none", "some", "known", "me")[r["n"]] for r in ai.execute(
        "SELECT s.path, MAX(CASE WHEN f.id IS NULL OR p.kind='nobody' THEN 0 WHEN p.id=? THEN 3 WHEN p.kind='' THEN 2 ELSE 1 END) AS n FROM seen s "
        "JOIN photo o ON o.hash=s.hash AND o.status='ok' LEFT JOIN face f ON f.hash=s.hash AND f.rejected=0 "
        "LEFT JOIN person p ON p.id=f.person_id GROUP BY s.path", (family.me(ai),))}
