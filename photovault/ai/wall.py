"""How much a picture looks like one to remember, for the pictures shown on Life (core/wall.py).

The picture vectors of ai.db are compared with a few descriptions of good memories and of what gets in by accident. The
result is kept in ai.db, so the next start has it at once. Everything slow happens on its own thread. No numpy here, see
web/search.py."""
import copy
import json
import statistics
import threading
import time

from . import childhood, store

GOOD = ("a beautiful travel photo of a landmark", "a group of friends smiling at the camera", "a family photo", "a portrait of a happy person",
        "a scenic landscape with mountains or the sea", "a city street on a sunny day", "friends having dinner together at a restaurant",
        "people celebrating at a party", "a sunset over the sea", "a selfie of friends")
DARK = "a very dark photo"
BAD = (DARK, "a blurry out of focus photo", "an accidental photo of the floor", "a photo of a computer screen", "a screenshot of a phone",
       "a photo of a document with text", "a photo of a receipt", "a close-up of fabric or clothing", "a photo of a whiteboard or lecture slide",
       "a photo of a finger covering the lens", "a product label or package", "a meme with text", "a photo of an electronic device or cable",
       "a blank wall or ceiling", "a photo of a television screen")
FROM_DARK = 1.2  # spreads above the middle: so much like DARK is less welcome, one spread more costs half of everything
AGAIN = 300  # seconds until new pictures are looked at, or a model that did not answer is asked again
WORDS, DONE = "wall_vecs_v1", "wall_done"  # in the meta table of ai.db
SCHEMA = "CREATE TABLE IF NOT EXISTS wall_taste (hash TEXT PRIMARY KEY, taste REAL NOT NULL)"


class Taste:
    """vectors and encoder: those of the search."""

    def __init__(self, vectors, encoder):
        self.vectors, self.encoder = vectors, encoder
        self.lock, self.thread, self.looked = threading.Lock(), None, None
        self.scores, self.upto, self.stamp = None, 0, 0  # {hash: 0 to 1}, last vector that is in there; the stamp changes with them

    def wake(self, ai) -> int:
        """Starts looking at what is new, if it is time. Returns the stamp of the scores there are now."""
        with self.lock:
            if self.scores is None:
                self._remembered(ai)
            busy = self.thread is not None and self.thread.is_alive()
            if not busy and (self.looked is None or time.monotonic() - self.looked > AGAIN) and self._top(ai) != self.upto:
                self.looked = time.monotonic()
                self.thread = threading.Thread(target=self._look, args=(ai.execute("PRAGMA database_list").fetchone()[2],), daemon=True)
                self.thread.start()
            return self.stamp

    def of(self, ai) -> dict:
        """{path: taste}. Pictures without a vector are missing, and all of them until the first look is done."""
        scores = self.scores or {}
        cur = ai.cursor()
        cur.row_factory = None
        return {p: scores[h] for p, h in cur.execute("SELECT path, hash FROM seen") if h in scores} if scores else {}

    @staticmethod
    def _top(ai):
        return ai.execute("SELECT COALESCE(MAX(rowid),0) FROM embedding").fetchone()[0]

    def _remembered(self, ai):
        row = ai.execute("SELECT value FROM meta WHERE key=?", (DONE,)).fetchone()
        if row:
            cur = ai.cursor()
            cur.row_factory = None
            self.scores, self.stamp = dict(cur.execute("SELECT hash, taste FROM wall_taste")), 1
            done = json.loads(row["value"])
            self.upto = done["upto"] if done["texts"] == [*GOOD, *BAD] else -1  # other texts by now: good enough until they are compared

    def _look(self, path):
        ai = store.connect(path)
        try:
            top, words = self._top(ai), childhood.vectors_of(ai, self.encoder, WORDS, [*GOOD, *BAD])
            if not words:
                return
            self.vectors.load(ai)
            scores = self._score(words)
            if not scores:
                return
            ai.execute(SCHEMA)
            ai.execute("DELETE FROM wall_taste")
            ai.executemany("INSERT INTO wall_taste(hash, taste) VALUES (?,?)", scores.items())
            ai.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (DONE, json.dumps({"texts": [*GOOD, *BAD], "upto": top})))
            ai.commit()
            self.scores, self.upto, self.stamp = scores, top, self.stamp + 1
        finally:
            ai.close()

    def _score(self, words) -> dict | None:
        """The place of each picture among all, from 0 to 1, by how much more it is like one of GOOD than like any of BAD."""
        now, got = copy.copy(self.vectors), []  # a search may load more in the meantime
        for v in words:
            got.append(now.compare(v))
            time.sleep(0.01)  # whoever scrolls goes first
        if None in got:
            return None
        sims = [s for _, s in got]
        order = sorted((max(x[:len(GOOD)]) - max(x[len(GOOD):]), i) for i, x in enumerate(zip(*sims)))
        place = {i: n / max(1, len(order) - 1) for n, (_, i) in enumerate(order)}
        dark = sims[len(GOOD)]
        middle, spread = statistics.median(dark), statistics.pstdev(dark) or 1
        return {h: round(place[i] - .5 * min(1, max(0, (dark[i] - middle) / spread - FROM_DARK)), 4) for h, i in got[0][0].items()}
