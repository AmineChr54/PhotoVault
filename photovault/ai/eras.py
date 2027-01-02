"""Who was around when, and where: life comes in sections, each with its own place and mostly its own people.

A friend who is in photos of three years and never in another country is an unlikely guess for a photo from there ten months later. This only moves
suggestions up or down a little. It never rules anybody out: people visit, and the first photo of a visit has to be possible too.
Tried on 1,728 faces named by hand with whole days hidden: suggestions of people who were not in any photo within two years, or never in that
country, went from 13 to 4 of 100, and the right person was found as often as before."""
import bisect
import functools
import math
import re
from collections import Counter
from datetime import date

from ..core import places

NEAR = 5            # days: a photo without a place was most likely taken where the closest one with a place was
LONG, SHORT = 730, 240  # days around the photo in which somebody is looked for
LEAST = -4
SENT = re.compile(r"whatsapp|messenger|telegram|instagram|facebook|signal|snapchat|-WA\d{4}", re.I)  # somebody else may have taken it, anywhere


def day_of(text) -> int | None:
    """Number of the day a date starts with, or None."""
    return _day((text or "")[:10])


@functools.lru_cache(16384)
def _day(text):
    try:
        return date.fromisoformat(text).toordinal()
    except ValueError:
        return None


@functools.lru_cache(65536)
def _sent(path):
    return SENT.search(path) is not None


@functools.lru_cache(8192)
def _country(lat, lon):
    return (places.place_of(lat, lon) or {}).get("country")


class Eras:
    def __init__(self, conn):
        self.day, self.land, self.own, self.sent, seen = {}, {}, {}, set(), {}
        for r in conn.execute("SELECT hash, path, date_taken, lat, lon FROM photo WHERE date_taken IS NOT NULL"):
            d = day_of(r["date_taken"])
            if d is not None:
                self.day[r["hash"]] = d
                if r["lat"] is not None and r["lon"] is not None and (c := _country(round(r["lat"], 2), round(r["lon"], 2))):
                    self.land.setdefault(d, Counter())[c] += 1
                    self.own[r["hash"]] = c
                elif _sent(r["path"] or ""):
                    self.sent.add(r["hash"])
        self.placed, where = sorted(self.land), {}
        for r in conn.execute("SELECT DISTINCT f.hash, f.person_id FROM face f JOIN person p ON p.id=f.person_id WHERE f.rejected=0 AND p.kind=''"):
            if (d := self.day.get(r["hash"])) is not None:
                seen.setdefault(r["person_id"], set()).add(d)
                if c := self.place(r["hash"]):
                    where.setdefault(r["person_id"], set()).add((d, c))
        self.seen = {p: sorted(d) for p, d in seen.items()}
        self.where = where
        self.all = Counter(c for d in set(self.day.values()) if (c := self.country(d)))

    def place(self, photo) -> str | None:
        """The country of a photo. What came from a chat is only somewhere if it says so itself: being in Germany that day says nothing
        about a picture sent from home."""
        return self.own.get(photo) or (None if photo in self.sent or photo not in self.day else self.country(self.day[photo]))

    def country(self, day) -> str | None:
        i = bisect.bisect_left(self.placed, day)
        near = [d for d in self.placed[max(0, i - 1):i + 1] if abs(d - day) <= NEAR]
        return self.land[min(near, key=lambda d: abs(d - day))].most_common(1)[0][0] if near else None

    def _share(self, person, day, width) -> float:
        """How many of the other days somebody is seen on are this close, as a logarithm."""
        days = self.seen.get(person, [])
        n = bisect.bisect_right(days, day + width) - bisect.bisect_left(days, day - width)
        own = bisect.bisect_right(days, day) - bisect.bisect_left(days, day)  # the same day proves nothing here, see learn.around()
        return max(math.log((n - own + .3) / (len(days) - own + 1)), LEAST)

    def fits(self, person, photo) -> float:
        """What to add to the likeness of this person for a photo: 0 or less. 0 if nobody knows when it was taken."""
        day = self.day.get(photo)
        if day is None or person not in self.seen:
            return 0.
        out, here = .05 * self._share(person, day, LONG) + .02 * self._share(person, day, SHORT), self.place(photo)
        if here:
            other = [c for d, c in self.where.get(person, ()) if d != day]
            there, known = other.count(here), len(other)
            if known:
                usual = self.all[here] / sum(self.all.values())
                out += .02 * min(0., math.log((there + .5) / (known + 1) / usual))
        return min(0., out)
