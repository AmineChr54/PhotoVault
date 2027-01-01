"""Search in plain words: "beach with Sam in summer 2023", "screenshots from March", "videos from the Lake trip".

parse() takes a query apart (people, trips, places, dates, kinds, favourites). Search looks the photos up and ranks them.
Encoder turns the remaining words into a vector on a background thread. Everything stays on this PC.

The app itself has no numpy (only the separate AI environment does), so the picture vectors are compared with plain
Python integers, see Vectors."""
import array
import bisect
import copy
import datetime as dt
import itertools
import math
import re
import sqlite3
import struct
import threading
import time
import unicodedata
from statistics import NormalDist

from ..ai import people, pets, store, vocab
from ..core.marks import KEY
from ..core.organize import SCREEN

MAX_TEXT = 300
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
SEASONS = {"spring": [3, 4, 5], "summer": [6, 7, 8], "autumn": [9, 10, 11], "fall": [9, 10, 11], "winter": [12, 1, 2]}  # north
NUMBERS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten".split(), 1)} | {"a": 1, "an": 1}
KINDS = {"video": r"videos?|clips?", "photo": r"photos?|photographs?|pictures?|pics?|images?",
         "screenshot": r"screen[ -]?shots?|screen[ -]?grabs?", "selfie": r"selfies?"}
FAVORITE = r"favou?rites?|favs?|starred"
# Words that only connect other words. Dropped at the edges of the free text and never looked up on their own.
STOP = set("a an and all any at by during find for from i in me my near of on or our show since some taken the "
           "to until we were was when where with & + - – — , . ; : ! ? '".split())


# Places that are also everyday words. They only count after "in", "from" and so on, or when nothing else was typed.
EVERYDAY = set("bar bath best deal essen hull male mobile nice orange reading same split tours".split())


# ---------- reading the query
def _fold(text):
    """Lower case without accents, plus where each character came from ("Zoë" -> "zoe", [0, 1, 2])."""
    out, pos = [], []
    for i, c in enumerate(text):
        for d in unicodedata.normalize("NFKD", c).casefold():
            if not unicodedata.combining(d):
                out.append(d)
                pos.append(i)
    return "".join(out), pos


def _plain(text):
    return text.lower() if text.isascii() else _fold(text)[0]


_Y = r"((?:19|20)\d\d)"
_LONG = "|".join(MONTHS)
_MON = rf"({_LONG}|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\.?"
_SEA = f"({'|'.join(SEASONS)})"
_NAMED = rf"(?:{_LONG}|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec|{'|'.join(SEASONS)})"
_NUM = rf"(\d{{1,3}}|{'|'.join(NUMBERS)})"
_UNIT = r"(day|week|month|year)s?"
_LAST = r"(?:last|past|previous)"


def _day(y, m, d):
    try:
        return dt.date(int(y), int(m), int(d))
    except ValueError:
        return None


def _month_no(word):
    return next(i for i, m in enumerate(MONTHS, 1) if m.startswith(word[:3]))


def _months(word):
    return SEASONS.get(word) or [_month_no(word)]


def _block(year, months):
    """First and last day of a month or season. A winter belongs to the year it starts in."""
    y, m = divmod(year * 12 + months[0] - 1 + len(months), 12)
    return dt.date(year, months[0], 1), dt.date(y, m + 1, 1) - dt.timedelta(days=1)


def _one(d):
    return d and (d, d)


def _unit(today, unit, n):
    """The whole day, week, month or year that lies n back."""
    if unit == "day":
        return _one(today - dt.timedelta(days=n))
    if unit == "week":
        first = today - dt.timedelta(days=today.weekday() + 7 * n)
        return first, first + dt.timedelta(days=6)
    if unit == "month":
        y, m = divmod(today.year * 12 + today.month - 1 - n, 12)
        return _block(y, [m + 1])
    return dt.date(today.year - n, 1, 1), dt.date(today.year - n, 12, 31)


def _weekend(today, n):
    sat = _unit(today, "week", n)[0] + dt.timedelta(days=5)
    return sat, sat + dt.timedelta(days=1)


def _this(today, months):
    return _block(today.year - (today.month in months and today.month < months[0]), months)  # January: winter began last year


def _latest(months, today, over=True):
    """The latest such month or season that is over (or, for "since March", has begun)."""
    y = today.year
    while _block(y, months)[1 if over else 0] >= today + dt.timedelta(days=0 if over else 1):
        y -= 1
    return _block(y, months)


def _count(word):
    return NUMBERS.get(word) or int(word)


def _yearly(d, mon):
    return {"months": [_month_no(mon)], "day": int(d)} if _day(2024, _month_no(mon), d) else None


# Tried in this order at each word. A result is (first day, last day), or {"months": [...], "day": n} for "every year".
_DATES = [(re.compile(rx + r"(?!\w)"), fn) for rx, fn in (
    (_Y + r"-(\d\d)-(\d\d)", lambda m, t: _one(_day(m[1], m[2], m[3]))),
    (r"(\d{1,2})\.(\d{1,2})\." + _Y, lambda m, t: _one(_day(m[3], m[2], m[1]))),
    (_Y + r"-(0[1-9]|1[0-2])(?!-\d)", lambda m, t: _block(int(m[1]), [int(m[2])])),
    (rf"(\d{{1,2}})\s*(?:-|–|to)\s*(\d{{1,2}})\s+{_MON},?\s+{_Y}",
     lambda m, t: _pair(_day(m[4], _month_no(m[3]), m[1]), _day(m[4], _month_no(m[3]), m[2]))),
    (rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON},?\s+{_Y}", lambda m, t: _one(_day(m[3], _month_no(m[2]), m[1]))),
    (rf"{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+{_Y}", lambda m, t: _one(_day(m[3], _month_no(m[1]), m[2]))),
    (rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}", lambda m, t: _yearly(m[1], m[2])),
    (rf"{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?", lambda m, t: _yearly(m[2], m[1])),
    (rf"winter\s+{_Y}\s*[-/]\s*(?:20|19)?\d\d", lambda m, t: _block(int(m[1]), SEASONS["winter"])),
    (rf"(?:{_MON}|{_SEA}),?\s+(?:of\s+)?{_Y}", lambda m, t: _block(int(m[3]), _months(m[1] or m[2]))),
    (rf"{_LAST}\s+(?:{_MON}|{_SEA})", lambda m, t: _latest(_months(m[1] or m[2]), t)),
    (rf"this\s+(?:{_MON}|{_SEA})", lambda m, t: _this(t, _months(m[1] or m[2]))),
    (r"today", lambda m, t: (t, t)),
    (r"yesterday|last\s+night", lambda m, t: _unit(t, "day", 1)),
    (rf"({_LAST}|this)\s+weekend", lambda m, t: _weekend(t, int(m[1] != "this"))),
    (rf"({_LAST}|this)\s+(week|month|year)", lambda m, t: _unit(t, m[2], int(m[1] != "this"))),
    (rf"{_LAST}\s+{_NUM}\s+{_UNIT}", lambda m, t: (_back(t, m[2], _count(m[1])), t)),
    (rf"{_NUM}\s+{_UNIT}\s+ago", lambda m, t: _unit(t, m[2], _count(m[1]))),
    (r"((?:19|20)\d)0'?s", lambda m, t: (dt.date(int(m[1] + "0"), 1, 1), dt.date(int(m[1] + "9"), 12, 31))),
    (r"'?([5-9])0'?s", lambda m, t: (dt.date(1900 + int(m[1]) * 10, 1, 1), dt.date(1909 + int(m[1]) * 10, 12, 31))),
    (_Y, lambda m, t: _unit(dt.date(int(m[1]), 1, 1), "year", 0)),
    (rf"(?:{_MON}|{_SEA})", lambda m, t: {"months": _months(m[1] or m[2])}),
)]
_LEAD = re.compile(r"(?:(from|between|since|after|before|until|till)\s+)?(?:the\s+)?")
_JOIN = re.compile(r"\s*(?:-|–|—)\s*(?:the\s+)?|\s+(to|until|till|through|and)\s+(?:the\s+)?")
_BEFORE = re.compile(rf"(?:(?<!\w)(?:in|from|during|since|before|after|until|till|between|this|{_LAST}|\d{{1,2}}(?:st|nd|rd|th)?)"
                     rf"\s+(?:of\s+|the\s+)?|(?<!\w){_NAMED}\s*(?:-|–|\sto\s|\sand\s|\sor\s|,)\s*)$")
_AFTER = re.compile(rf"\.?(?:,?\s+(?:of\s+)?\d{{1,4}}(?!\w)|\s*(?:-|–|\sto\s)\s*(?:{_NAMED}|\d{{4}})(?!\w)|\s+(?:{_LAST}|this)\s+year)")


def _pair(a, b):
    return (a, b) if a and b and a <= b else None


def _back(today, unit, n):
    """First day of "the last n days/weeks/months/years"."""
    if unit in ("day", "week"):
        return today - dt.timedelta(days=n * (7 if unit == "week" else 1) - 1)
    y, m = divmod(today.year * 12 + today.month - 1 - n * (12 if unit == "year" else 1), 12)
    last = _block(y, [m + 1])[1].day
    return dt.date(y, m + 1, min(today.day, last)) + dt.timedelta(days=1)


def _expr(low, at, today):
    for rx, fn in _DATES:
        m = rx.match(low, at)
        if not m:
            continue
        try:
            got = fn(m, today)
        except (ValueError, OverflowError):  # "900 years ago"
            got = None
        if isinstance(got, tuple) and got[0].year > today.year + 1:
            got = None  # 2099 is a number, not a date
        if got and len(got) == 1 and "months" in got:
            word = m[0].rstrip(".")
            # "jan", "mar" and "a fall" are only dates when something around them says so.
            if (word not in MONTHS and word not in SEASONS and not _BEFORE.search(low[:at])) or re.search(r"(?<!\w)a\s+$", low[:at]):
                got = None
        if got:
            return got, m.end()
    return None, at


def _fixed(value, today):
    """"Every March" as the latest March that has begun."""
    if isinstance(value, tuple):
        return value
    a, b = _latest(value["months"], today, over=False)
    if "day" in value:
        try:
            return _one(a.replace(day=value["day"]))
        except ValueError:
            return a, b
    return a, b


def _until(a, b, today):
    """Both ends of "March to May 2023": an end without a year takes it from the other one."""
    if isinstance(a, dict) and isinstance(b, dict):
        if "day" in a or "day" in b:
            b = _fixed(b, today)
        else:
            first, last = a["months"][0], b["months"][-1]
            return {"months": [(first - 1 + i) % 12 + 1 for i in range((last - first) % 12 + 1)]}
    if isinstance(a, dict):
        a = _fixed(a, b[1])
    elif isinstance(b, dict):
        first = _fixed(b, a[0])
        b = first if first[1] >= a[0] else _fixed(b, a[0] + dt.timedelta(days=366))
    return _pair(a[0], b[1])


def _date_at(low, at, today):
    """The date expression that starts here: (chip start, end, value for the page) or None."""
    lead = _LEAD.match(low, at)
    value, end = _expr(low, lead.end(), today)
    if not value:
        return None
    word, start = lead[1], lead.end()
    join = _JOIN.match(low, end)
    if join and word in (None, "from", "between", "since") and (join[1] != "and" or word == "between"):
        other, stop = _expr(low, join.end(), today)
        both = other and _until(value, other, today)
        if both:
            value, end, start, word = both, stop, at if word else start, None
    if word in ("since", "after", "before", "until", "till"):
        a, b = _fixed(value, today)
        one = dt.timedelta(days=1)
        value, start = {"since": (a, None), "after": (b + one, None), "before": (None, a - one)}.get(word, (None, b)), at
    if isinstance(value, tuple):
        value = {"from": value[0] and value[0].isoformat(), "to": value[1] and value[1].isoformat()}
    return start, end, value


def _is_date(low, s, e):
    """Someone may be called May, April or Summer. The name wins as soon as the app knows such a person (or trip or
    place), except where the words around it only make sense for a date: "in May", "last May", "May 2023", "12 May",
    "May to July". "with May" and "May's" always mean the person. Without such a person the word is always the month."""
    if not re.fullmatch(_NAMED, low[s:e]) or re.match(r"['’]s(?!\w)", low[e:]) or re.search(r"(?<!\w)with\s+$", low[:s]):
        return False
    return bool(_BEFORE.search(low[:s]) or _AFTER.match(low[e:]))


def parse(text, people, periods, places=(), today=None) -> dict:
    """Take a query apart. people and places are names, periods are rows with name, first_day and last_day.

    Returns {"people": [name], "periods": [{"name", "first_day", "last_day"}], "places": [name],
    "dates": [{"from", "to"} or {"months": [6, 7, 8]} or {"months": [7], "day": 12}], "kinds": ["video"], "favorite": bool,
    "rest": free text, "understood": [{"kind", "text", "value"}] in the order typed}. In "dates" both days are included
    and None means open; "text" is exactly what was typed, so taking it out of the query removes the chip."""
    text = unicodedata.normalize("NFC", str(text or ""))[:MAX_TEXT]
    today = today or dt.date.today()
    low, pos = _fold(text)
    chips = []

    def take(s, e, kind, value):
        nonlocal low
        a, b = pos[s], pos[e - 1] + 1
        chips.append((a, {"kind": kind, "text": text[a:b], "value": value}, b))
        low = low[:s] + "\0" * (e - s) + low[e:]

    known = {}
    for kind, items in (("person", [(n, n) for n in people]), ("place", [(n, n) for n in places]),
                        ("period", [(p["name"], {k: p[k] for k in ("name", "first_day", "last_day")}) for p in periods])):
        for name, value in items:
            key = " ".join(_plain(name).split())
            if key:
                known.setdefault(key, {}).setdefault(kind, value)
    for key in sorted(known, key=len, reverse=True):  # "Lake trip with Sam" before "Sam"
        if key.split()[0] not in low:
            continue
        rx = r"(?<!\w)" + r"\s+".join(map(re.escape, key.split())) + r"(?!\w)"
        for m in list(re.finditer(rx, low)):
            if _is_date(low, *m.span()):
                continue
            # One name for two things: "in Paris" is the trip or the place, "with Paris" or just "Paris" the person.
            inside = re.search(r"(?<!\w)(?:in|at|from|near|to)\s+(?:the\s+)?$", low[:m.start()])
            if key in EVERYDAY and "place" in known[key] and not inside and low.strip() != key:
                continue
            kind = next(k for k in (("period", "place", "person") if inside else ("person", "period", "place")) if k in known[key])
            own = re.match(r"['’]s(?!\w)", low[m.end():])
            take(m.start(), m.end() + (2 if own else 0), kind, known[key][kind])

    at = 0
    while at < len(low):
        if low[at] != "\0" and not low[at].isspace() and (at == 0 or not re.match(r"\w", low[at - 1])):
            got = _date_at(low, at, today)
            if got:
                take(got[0], got[1], "date", got[2])
                at = got[1]
                continue
        at += 1
    for kind, rx in KINDS.items():
        for m in list(re.finditer(rf"(?<!\w)(?:{rx})(?!\w)", low)):
            take(*m.span(), "kind", kind)
    for m in list(re.finditer(rf"(?<!\w)(?:{FAVORITE})(?!\w)", low)):
        take(*m.span(), "favorite", True)

    chips.sort(key=lambda c: c[0])
    parts, last = [], 0
    for a, _, b in chips + [(len(text), None, len(text))]:
        words = text[last:a].split()
        while words and _plain(words[0]).strip(",.;:!?'\"()") in STOP | {""}:
            words.pop(0)
        while words and _plain(words[-1]).strip(",.;:!?'\"()") in STOP | {""}:
            words.pop()
        parts += words
        last = b
    out = {"people": [], "periods": [], "places": [], "dates": [], "kinds": [], "favorite": False,
           "rest": " ".join(parts).strip(" ,.;:!?"), "understood": [c[1] for c in chips]}
    for c in out["understood"]:
        if c["kind"] == "favorite":
            out["favorite"] = True
            continue
        group = out[{"person": "people"}.get(c["kind"], c["kind"] + "s")]
        if c["value"] not in group:
            group.append(c["value"])
    return out


# ---------- comparing pictures with words
class Vectors:
    """The picture vectors of ai.db in memory, and their similarity to a text vector, without numpy.

    One long integer per dimension holds that dimension of every picture, 32 bits each. Multiplying such an integer by
    one number of the text vector handles all pictures in one go, so 23,000 x 768 takes some 50 ms and not seconds. Values
    are kept in steps of 1/2048, a hundred times finer than the differences that matter."""
    ONE = 2048
    CHUNK = 2000

    def __init__(self):
        self.state = ({}, 0, [], 0)  # hash -> position, pictures, one integer per dimension, last row read
        self.lock = threading.Lock()
        self.table = None

    def outdated(self, conn) -> bool:
        return conn.execute("SELECT COALESCE(MAX(rowid),0) FROM embedding").fetchone()[0] != self.state[3]

    def load(self, conn) -> None:
        """Read what is new. Searches keep using the old state until the new one is complete."""
        with self.lock:
            if self.table is None:
                self.table = [min(max(round(x * self.ONE), -self.ONE), self.ONE) + self.ONE if math.isfinite(x) else self.ONE
                              for x in struct.unpack("<65536e", array.array("H", range(65536)).tobytes())]
            top = conn.execute("SELECT COALESCE(MAX(rowid),0) FROM embedding").fetchone()[0]
            where, n, cols, last = self.state if top >= self.state[3] else ({}, 0, [], 0)
            where = dict(where)
            blocks = [[c.to_bytes(4 * n, "little")] for c in cols]
            while True:
                rows = conn.execute("SELECT rowid, hash, vec FROM embedding WHERE rowid>? ORDER BY rowid LIMIT ?",
                                    (last, self.CHUNK)).fetchall()
                if not rows:
                    break
                last = rows[-1][0]
                dims = len(blocks) or len(rows[0][2]) // 2
                blocks = blocks or [[] for _ in range(dims)]
                rows = [r for r in rows if len(r[2]) == 2 * dims]
                flat = array.array("I", map(self.table.__getitem__, memoryview(b"".join(r[2] for r in rows)).cast("H")))
                for j, b in enumerate(blocks):
                    b.append(flat[j::dims].tobytes())
                for r in rows:
                    where[r[1]] = n
                    n += 1
            self.state = (where, n, [int.from_bytes(b"".join(b), "little") for b in blocks], last)

    def compare(self, vec):
        """(hash -> position, cosine similarity by position), or None if there is nothing to compare."""
        where, n, cols, _ = self.state
        if not n or len(vec) != len(cols):
            return None
        scale = ((1 << 20) - len(cols)) / (sum(abs(float(x)) for x in vec) or 1)  # no sum may exceed its 32 bits
        whole = [round(float(x) * scale) for x in vec]
        plus = sum(c * x for c, x in zip(cols, whole) if x > 0)
        minus = sum(c * -x for c, x in zip(cols, whole) if x < 0)
        zero, unit = self.ONE * sum(whole), self.ONE * scale
        a, b = (array.array("I", v.to_bytes(4 * n, "little")) for v in (plus, minus))
        return where, [(x - y - zero) / unit for x, y in zip(a, b)]


CHANCE = 10       # unrelated photos we accept in a result
MAX_SIMILAR = 500


def cutoff(sims, candidates) -> float:
    """The similarity from which a photo counts as a match for the words.

    The numbers have no fixed meaning: one text gives 0.02 to 0.08, another 0.05 to 0.25. But nearly all photos have
    nothing to do with the text, so the middle and the lower half of all values show what unrelated looks like (matches
    only ever change the upper half). Two conditions:
    - Above what about CHANCE of the `candidates` would reach by luck. With all 23,000 photos that is a high bar (3.3
      spreads above the middle), among the 60 photos with Sam last summer a low one, since little can go wrong there.
    - At least half way from the middle to the best photos of the library, so a clear hit pushes vague ones out. The tenth
      best counts in a large library: one photo with the word written on it scores far above everything else."""
    s = sorted(sims, reverse=True)
    n = len(s)
    mid = s[n // 2]
    spread = mid - s[min(n - 1, round(n * 0.8413))]  # one standard deviation, if they are spread normally
    luck = NormalDist().inv_cdf(1 - min(0.1, CHANCE / max(candidates, 1)))
    return max(mid + luck * spread, mid + 0.5 * (s[min(9, n // 100)] - mid))


# ---------- finding words
def _hay(text):
    return " " + " ".join(re.findall(r"[^\W_]+", _plain(text))) + " "


class Words:
    """Finds a word in many short texts at once (texts as made by _hay)."""

    def __init__(self, hays):
        self.text = "\n".join(hays)
        self.starts = [0, *itertools.accumulate(len(h) + 1 for h in hays)]

    def find(self, word) -> dict:
        """{text number: 1 for the word itself, 0.5 for a longer word that starts with it}. "beaches" also finds "beach"."""
        s = word
        if len(s) > 4 and s.endswith("ies"):
            s = s[:-3] + "y"
        elif len(s) > 4 and s.endswith(("ches", "shes", "sses", "xes")):
            s = s[:-2]
        elif len(s) > 3 and s.endswith("s") and not s.endswith("ss"):
            s = s[:-1]
        forms = {word, s, s + "s", s + "es"} | ({s[:-1] + "ies"} if s.endswith("y") else set())
        out = {}
        for m in re.finditer(f" {re.escape(s[:-1] if s.endswith('y') and len(s) > 1 else s)}[^ ]*", self.text):
            w = m[0][1:]
            hit = 1 if w in forms else 0.5 if len(s) > 2 and w.startswith(s) else 0
            if hit:
                i = bisect.bisect_right(self.starts, m.start()) - 1
                if out.get(i, 0) < hit:
                    out[i] = hit
        return out


class Library:
    """All photos that are not hidden, newest first, ready for searching."""

    def __init__(self, conn, hays, places=None, old=None):
        dated = "(date_src IS NOT NULL AND date_src<>'mtime')"  # a modified time says nothing about when it was taken
        caption = "m.caption" if any(r[1] == "caption" for r in conn.execute("PRAGMA table_info(marks)")) else "NULL"
        cur = conn.cursor()
        cur.row_factory = None
        # (id, path, name, rel, camera, kind, day or "", favourite, caption)
        self.rows = cur.execute(f"""SELECT files.id, path, name, rel, COALESCE(camera,''), kind,
            CASE WHEN {dated} THEN substr(date_taken,1,10) ELSE '' END, COALESCE(m.favorite,0), COALESCE({caption},'')
            FROM files LEFT JOIN marks m ON m.key={KEY} WHERE kind IN ('image','video') AND COALESCE(m.hidden,0)=0
            ORDER BY NOT {dated}, date_taken DESC, files.id DESC""").fetchall()

        def hay(s):
            h = hays.get(s)
            if h is None:
                h = hays[s] = _hay(s)
            return h
        self.fields = [(3, Words([hay(r[8]) for r in self.rows])), (1.5, Words([hay(r[2]) for r in self.rows])),
                       (1, Words([hay(r[3][:-len(r[2])]) + hay(r[4]) for r in self.rows]))]  # caption, name, folder and camera
        self.link({})
        # Grouping the places is slow, and a new favourite or caption changes nothing about them.
        geo = conn.execute("SELECT 1 FROM sqlite_master WHERE name='geo'").fetchone()
        self.placed = ([r[:2] for r in self.rows], geo and tuple(conn.execute("SELECT COUNT(*), MAX(rowid) FROM geo").fetchone()))
        if old and old.placed == self.placed:
            self.places, self.place_ids = old.places, old.place_ids
        else:  # "Lisbon, Portugal" can be typed in full or as "Lisbon"
            names = [p["name"] for p in places.names(conn)] if places else []
            self.places, self.place_ids = list(dict.fromkeys(n for name in names for n in (name, name.split(",")[0]))), {}

    def link(self, seen) -> None:
        """Connect the photos with ai.db, which knows them by content. seen: {path: hash}."""
        self.hash, self.where = [seen.get(r[1]) for r in self.rows], {}
        for i, h in enumerate(self.hash):
            if h:
                self.where.setdefault(h, []).append(i)

    def filter(self, q) -> list:
        """Numbers of the photos that fit the dates, trips, kinds and favourites of a query."""
        spans = [(d["from"] or "0", d["to"] or "9999", d["from"] and d["to"]) for d in q["dates"] if "from" in d]
        half = [s for s in spans if not s[2]]    # "since 2019 ... before 2021" narrows down
        closed = [s for s in spans if s[2]]      # "2019 and 2021" is either
        yearly = tuple(f"{m:02}" + (f"-{d['day']:02}" if "day" in d else "") for d in q["dates"] if "months" in d for m in d["months"])
        trips = [(p["first_day"], p["last_day"] or "9999") for p in q["periods"]]
        dated = bool(spans or yearly or trips)
        kinds = {"video" if k == "video" else "image" for k in q["kinds"]} or {"image", "video"}

        def fits(day):
            return (all(s[0] <= day <= s[1] for s in half) and (not closed or any(s[0] <= day <= s[1] for s in closed))
                    and (not yearly or day[5:].startswith(yearly))  # "March ... 2023": the month in that year
                    and (not trips or any(a <= day <= b for a, b in trips)))
        good = {day: bool(day) and fits(day) for day in {r[6] for r in self.rows}} if dated else {}
        return [i for i, r in enumerate(self.rows) if r[5] in kinds and (not dated or good[r[6]]) and (r[7] or not q["favorite"])]


class Search:
    """Give every call the connections of its own thread (library.db, and ai.db or None).

    encoder: text -> normalised vector, or None while there is none. places: the module core/places.py (names(conn) and
    ids_for(conn, name)); without it place names are ordinary words."""

    def __init__(self, encoder=None, places=None):
        self.encoder, self.places = encoder, places
        self.vectors, self.loader = Vectors(), None
        self.lock, self.watching, self.versions = threading.Lock(), {}, {}
        self.lib, self.hays = None, {}

    def load(self, ai) -> None:
        """Read the picture vectors now instead of in the background."""
        self.vectors.load(ai)

    def close(self) -> None:
        with self.lock:
            for c in self.watching.values():
                c.close()
            self.watching, self.versions = {}, {}

    def search(self, conn, ai, text, today=None) -> dict:
        """{"ids", "understood", "rest", "semantic", "pending"}: best first with free text, else newest first. semantic: what
        the pictures show was compared too. pending: not yet, but asking again in a moment will include it."""
        names = people.called(ai) if ai else []
        animals = pets.listing(ai) if ai else []
        lib = self._library(conn, ai)
        q = parse(text, [n for n, _ in names] + [p["name"] for p in animals], conn.execute("SELECT name, first_day, last_day FROM periods").fetchall(), lib.places, today)
        pick = lib.filter(q)
        for name in q["people"]:
            faces = {r["hash"] for n, pid in names if _plain(n) == _plain(name)
                     for r in ai.execute("SELECT hash FROM face WHERE person_id=? AND rejected=0", (pid,))}
            mine = {i for p in animals if _plain(p["name"]) == _plain(name) for i in pets.photos(conn, ai, p["id"])}  # library ids
            pick = [i for i in pick if lib.hash[i] in faces or lib.rows[i][0] in mine]
        if q["places"]:
            for name in q["places"]:
                if name not in lib.place_ids:
                    lib.place_ids[name] = set(self.places.ids_for(conn, name))
            there = set().union(*(lib.place_ids[name] for name in q["places"]))
            pick = [i for i in pick if lib.rows[i][0] in there]
        special = [k for k in q["kinds"] if k in ("screenshot", "selfie")]
        if special:  # known by file or folder name or by their AI tag; "selfies and videos" keeps both
            looks = re.compile("|".join({"screenshot": SCREEN.pattern, "selfie": "selfie"}[k] for k in special), re.I)
            tagged = set().union(*(self._tagged(lib, ai, k) for k in special))
            pick = [i for i in pick if lib.rows[i][5] == "video" or i in tagged or looks.search(lib.rows[i][3])]
        semantic, words = False, [w for w in _hay(q["rest"]).split() if w not in STOP]
        if words:
            pick, semantic = self._rank(lib, ai, pick, words, q["rest"])
        return {"ids": [lib.rows[i][0] for i in pick], "understood": q["understood"], "rest": q["rest"], "semantic": semantic,
                "pending": bool(words) and not semantic and self._loading()}

    def _changed(self, conn) -> bool:
        """Did anyone write to this database since the last call? SQLite tells a connection only about the writes of others,
        so this takes one that never writes itself. That is what keeps a photo hidden a moment ago out of the results."""
        path = conn.execute("PRAGMA database_list").fetchone()[2]
        if path not in self.watching:
            self.watching[path] = sqlite3.connect(path, timeout=30, check_same_thread=False)
        version = self.watching[path].execute("PRAGMA data_version").fetchone()[0]
        old, self.versions[path] = self.versions.get(path), version
        return old != version

    def _library(self, conn, ai):
        with self.lock:
            changed = self._changed(conn)
            linked = ai is not None and self._changed(ai)
            if changed or self.lib is None:
                if len(self.hays) > 200_000:
                    self.hays = {}
                old, self.lib = self.lib, None  # if reading fails, the next search tries again
                lib = Library(conn, self.hays, self.places, old)
            else:
                lib = self.lib
            if ai is not None and (linked or changed or self.lib is None):
                if self.lib is lib:
                    lib = copy.copy(lib)  # another search may be using it
                self.lib = None
                cur = ai.cursor()
                cur.row_factory = None
                lib.link(dict(cur.execute("SELECT path, hash FROM seen")))
            self.lib = lib
            return lib

    def _tagged(self, lib, ai, word) -> dict:
        """{photo: weight} of the photos with such a tag. The synonyms of the tag list count too."""
        out = {}
        if ai is None:
            return out
        # Person tags are left out: people have names, and hidden ones must not come back this way.
        tags = ai.execute("SELECT id, name FROM tag WHERE kind<>'person'").fetchall()
        also = {v[0]: " ".join(_hay(s) for s in v[1] if " " not in s) for v in vocab.VOCAB}
        hits = Words([_hay(t["name"]) for t in tags]).find(word)
        for i, hit in Words([also.get(t["name"], "") for t in tags]).find(word).items():
            if hit == 1:
                hits.setdefault(i, 0.8)
        for t, hit in hits.items():
            for r in ai.execute("SELECT hash, source FROM photo_tag WHERE tag_id=? AND rejected=0", (tags[t]["id"],)):
                for i in lib.where.get(r[0], ()):
                    out[i] = max(out.get(i, 0), hit * (2 if r[1] == "manual" else 1.7))
        return out

    def _rank(self, lib, ai, pick, words, rest):
        """Every word must be found somewhere: caption (3), tag (2), file name (1.5), folder or camera (1). Photos that
        look like the text join in, and being found both ways puts a photo on top."""
        allowed = set(pick)
        total, found = {}, {}
        for word in words:
            best = self._tagged(lib, ai, word)
            for weight, field in lib.fields:
                for i, hit in field.find(word).items():
                    if best.get(i, 0) < weight * hit:
                        best[i] = weight * hit
            for i in best.keys() & allowed:
                total[i] = total.get(i, 0) + best[i] / (3 * len(words))
                found[i] = found.get(i, 0) + 1
        most = max(found.values(), default=0)
        need = most if most * 2 >= len(words) else len(words)  # if no photo has all words, those with the most
        like = self._similar(lib, ai, pick, rest)
        score = {i: total[i] for i, n in found.items() if n >= need}
        for i, s in (like or {}).items():
            score[i] = total.get(i, 0) + s
        return sorted(score, key=lambda i: (-score[i], i)), like is not None  # equally good: newest first

    def _similar(self, lib, ai, pick, rest):
        """{photo: 0..1} for photos that look like the text, or None if that can't be told (yet)."""
        if ai is None or self.encoder is None:
            return None
        if self.vectors.outdated(ai):
            self._load_later(ai)
        elif not self.vectors.state[1]:
            return None  # no picture was looked at yet, so don't start the model for nothing
        vec = self.encoder(rest)
        got = self.vectors.compare(vec) if vec is not None else None
        if not got:
            return None
        where, sims = got
        mine = [(sims[where[lib.hash[i]]], i) for i in pick if lib.hash[i] in where]
        if not mine:
            return {}
        cut, best = cutoff(sims, len(mine)), max(mine)[0]
        mine = sorted((x for x in mine if x[0] >= cut), key=lambda x: (-x[0], x[1]))[:MAX_SIMILAR]
        return {i: 0.05 + 0.95 * (s - cut) / ((best - cut) or 1) for s, i in mine}

    def _loading(self):
        return getattr(self.encoder, "status", "") == "loading" or bool(self.loader and self.loader.is_alive())

    def _load_later(self, ai):
        if self.loader and self.loader.is_alive():
            return
        path = ai.execute("PRAGMA database_list").fetchone()[2]

        def run():
            conn = store.connect(path)
            try:
                self.vectors.load(conn)
            finally:
                conn.close()
        self.loader = threading.Thread(target=run, daemon=True)
        self.loader.start()


class Encoder:
    """Text -> vector through the AI worker (ai/client.py), never waiting for it: an unknown text returns None and is worked
    out in the background, the next call with it returns the vector. Only the latest text is kept waiting, so typing does
    not queue up. Needs a worker command "encode" ({"text"} -> {"vec"}); without it the status is "failed"."""
    TIMEOUT = 180  # the first text loads a large model
    IDLE = 600     # then the worker is stopped to give its memory back
    RETRY = 300

    def __init__(self, client=None):
        if client is None:
            from ..ai.client import AiClient
            client = AiClient()
        self.client, self.cv = client, threading.Condition()
        self.cache, self.wanted, self.thread, self.closed = {}, "", None, False
        self.failed, self.error = None, ""

    @property
    def status(self) -> str:
        """off (not set up), loading (ask again soon), ready, or failed (see error)."""
        if self.closed or not self.client.available:
            return "off"
        return "loading" if self.wanted else "failed" if self._gave_up() else "ready"

    def _gave_up(self):
        return self.failed is not None and time.monotonic() - self.failed < self.RETRY

    def __call__(self, text):
        key = " ".join(text.lower().split())
        with self.cv:
            if key in self.cache or not key:
                return self.cache.get(key)
            if self.closed or self._gave_up() or not self.client.available:
                return None
            self.wanted = key
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
            self.cv.notify()
        return None

    def _run(self):
        while not self.closed:
            with self.cv:
                self.cv.wait_for(lambda: self.wanted or self.closed, self.IDLE)
                key = self.wanted
            if self.closed:
                break
            if not key:
                self.client.stop()
                continue
            vec, error = None, ""
            try:
                vec = [float(x) for x in self.client.request("encode", timeout=self.TIMEOUT, text=key)["vec"]]
            except Exception as e:
                error = f"{type(e).__name__}: {e}"
                self.client.stop()
            with self.cv:
                self.error, self.failed = error, None if vec else time.monotonic()
                if vec:
                    if len(self.cache) >= 500:
                        self.cache.clear()
                    self.cache[key] = vec
                if self.wanted == key or not vec:
                    self.wanted = ""
        self.client.stop()  # it may have been starting while close() ran

    def close(self) -> None:
        """Stop the worker with the app. Takes up to 5 seconds if it is in the middle of loading."""
        with self.cv:
            self.closed = True
            self.cv.notify_all()
        self.client.stop()
