"""Plain-word search: understanding a query, filters, ranking, the background encoder. Made-up photos and vectors only."""
import datetime as dt
import math
import random
import threading
import time
from types import SimpleNamespace

import pytest

from photovault.ai import store
from photovault.core import db, marks
from photovault.web.search import Encoder, Search, Vectors, cutoff, parse

TODAY = dt.date(2026, 8, 12)  # a Wednesday
PEOPLE = ["Sam", "Lena", "May", "Zoë", "Ann Lee", "Paris"]
TRIPS = [{"name": "Lake trip", "first_day": "2022-07-01", "last_day": "2022-07-09"},
         {"name": "Summer 2019", "first_day": "2019-06-10", "last_day": None},
         {"name": "Trip with Sam", "first_day": "2021-01-01", "last_day": "2021-01-05"}]
PLACES = ["Lisbon", "Lisbon, Portugal", "São Tomé", "Paris", "Nice"]


def read(text, people=PEOPLE):
    return parse(text, people, TRIPS, PLACES, TODAY)


def dates(text, people=()):
    return [(d["from"], d["to"]) if "from" in d else (d["months"], d.get("day")) for d in read(text, people)["dates"]]


# ---------- understanding dates
@pytest.mark.parametrize("text, first, last", [
    ("2023", "2023-01-01", "2023-12-31"), ("in March 2023", "2023-03-01", "2023-03-31"),
    ("feb 2024", "2024-02-01", "2024-02-29"), ("summer 2023", "2023-06-01", "2023-08-31"),
    ("winter 2022", "2022-12-01", "2023-02-28"), ("winter 2022/23", "2022-12-01", "2023-02-28"),
    ("today", "2026-08-12", "2026-08-12"), ("yesterday", "2026-08-11", "2026-08-11"),
    ("this week", "2026-08-10", "2026-08-16"), ("last week", "2026-08-03", "2026-08-09"),
    ("last weekend", "2026-08-08", "2026-08-09"), ("last month", "2026-07-01", "2026-07-31"),
    ("this year", "2026-01-01", "2026-12-31"), ("last year", "2025-01-01", "2025-12-31"),
    ("last summer", "2025-06-01", "2025-08-31"),  # this summer is not over yet
    ("last march", "2026-03-01", "2026-03-31"), ("last winter", "2025-12-01", "2026-02-28"),
    ("3 years ago", "2023-01-01", "2023-12-31"), ("two months ago", "2026-06-01", "2026-06-30"),
    ("a week ago", "2026-08-03", "2026-08-09"), ("10 days ago", "2026-08-02", "2026-08-02"),
    ("the last 7 days", "2026-08-06", "2026-08-12"), ("last 3 months", "2026-05-13", "2026-08-12"),
    ("2019-2021", "2019-01-01", "2021-12-31"), ("2019 to 2021", "2019-01-01", "2021-12-31"),
    ("between 2019 and 2021", "2019-01-01", "2021-12-31"), ("March to May 2023", "2023-03-01", "2023-05-31"),
    ("november to february 2023", "2022-11-01", "2023-02-28"), ("2023-07", "2023-07-01", "2023-07-31"),
    ("2023-07-04", "2023-07-04", "2023-07-04"), ("4.7.2023", "2023-07-04", "2023-07-04"),
    ("4th of July 2023", "2023-07-04", "2023-07-04"), ("July 4, 2023", "2023-07-04", "2023-07-04"),
    ("12-15 July 2023", "2023-07-12", "2023-07-15"), ("the 90s", "1990-01-01", "1999-12-31"),
    ("2010s", "2010-01-01", "2019-12-31"), ("since 2020", "2020-01-01", None), ("since March", "2026-03-01", None),
    ("after 2020", "2021-01-01", None), ("before 2019", None, "2018-12-31"), ("until March 2019", None, "2019-03-31"),
    ("before last summer", None, "2025-05-31")])
def test_dates(text, first, last):
    got = read(text)
    assert [(d["from"], d["to"]) for d in got["dates"]] == [(first, last)]
    assert got["rest"] == "" and [c["kind"] for c in got["understood"]] == ["date"]


def test_dates_without_a_year_mean_every_year():
    assert dates("in March") == [([3], None)] and dates("summer") == [([6, 7, 8], None)] and dates("winter") == [([12, 1, 2], None)]
    assert dates("March to May") == [([3, 4, 5], None)] and dates("november to january") == [([11, 12, 1], None)]
    assert dates("24 december") == [([12], 24)] and dates("in jan") == [([1], None)]
    assert dates("summer last year") == [([6, 7, 8], None), ("2025-01-01", "2025-12-31")]


@pytest.mark.parametrize("text", ["IMG_2019.jpg", "2099", "sunset before dinner", "jan", "mar", "a fall", "1234", "31 cats", "marching", "summertime"])
def test_not_a_date(text):
    assert read(text)["dates"] == [] and read(text)["rest"]


def test_impossible_dates_do_not_fail():
    for text in ("31 Feb 2023", "2023-13-45", "900 years ago", "999 years ago since", "last 999 years", "0 days ago", "00.00.2020",
                 "between and", "since", "2021-2019", "'", "\0", "(", "since since 2020"):
        read(text)


def test_january_belongs_to_the_winter_that_began_last_year():
    winter = parse("this winter", [], [], today=dt.date(2026, 1, 10))["dates"]
    assert winter == [{"from": "2025-12-01", "to": "2026-02-28"}]


# ---------- people, trips, places, kinds
def test_the_examples():
    a = read("beach with Sam in summer 2023")
    assert (a["people"], a["rest"], a["dates"]) == (["Sam"], "beach", [{"from": "2023-06-01", "to": "2023-08-31"}])
    assert a["understood"] == [{"kind": "person", "text": "Sam", "value": "Sam"},
                               {"kind": "date", "text": "summer 2023", "value": {"from": "2023-06-01", "to": "2023-08-31"}}]
    assert read("birthday last year")["rest"] == "birthday"
    b = read("screenshots from March")
    assert (b["kinds"], b["rest"], len(b["dates"])) == (["screenshot"], "", 1)
    c = read("videos in Lisbon")
    assert (c["kinds"], c["places"], c["rest"]) == (["video"], ["Lisbon"], "")
    d = read("videos from the Lake trip")
    assert (d["kinds"], d["periods"], d["rest"]) == (["video"], [TRIPS[0]], "")


def test_names_are_whole_words_without_case_or_accents():
    assert read("ZOE and sam's cake")["people"] == ["Zoë", "Sam"] and read("ZOE and sam's cake")["rest"] == "cake"
    assert read("sample lenard")["people"] == [] and read("ann lee")["people"] == ["Ann Lee"] and read("ann")["people"] == []
    assert read("sao tome")["places"] == ["São Tomé"] and read("lisbon,  portugal")["places"] == ["Lisbon, Portugal"]
    assert read("Zoë")["understood"][0]["text"] == "Zoë"
    assert read("Sam sam SAM")["people"] == ["Sam"]


def test_the_longest_name_wins():
    got = read("trip with sam")
    assert got["people"] == [] and got["periods"] == [TRIPS[2]]
    assert read("summer 2019")["periods"] == [TRIPS[1]] and read("summer 2019")["dates"] == []


def test_may_is_a_person_or_a_month():
    for text in ("May", "with May", "may's cake", "cake may", "from Lena with May"):
        assert read(text)["people"][-1] == "May" and not read(text)["dates"], text
    for text in ("in May", "last May", "May 2023", "12 May", "May to July", "since may", "April and May"):
        assert read(text)["people"] == [] and read(text)["dates"], text
    both = read("in May with May")
    assert both["people"] == ["May"] and both["dates"] == [{"months": [5]}]
    assert read("may", people=["Sam"])["dates"] == [{"months": [5]}]


def test_a_name_that_is_a_person_and_a_place():
    assert read("dinner in Paris")["places"] == ["Paris"] and read("dinner with Paris")["people"] == ["Paris"]


def test_places_that_are_everyday_words():
    assert read("nice sunset")["places"] == [] and read("nice sunset")["rest"] == "nice sunset"
    assert read("sunset in Nice")["places"] == ["Nice"] and read("Nice")["places"] == ["Nice"]


def test_kinds_and_favourites():
    assert read("my favourite photos of dogs")["favorite"] and read("my favourite photos of dogs")["rest"] == "dogs"
    assert read("photos and videos")["kinds"] == ["photo", "video"] and read("a selfie")["kinds"] == ["selfie"]
    assert read("screen shots")["kinds"] == ["screenshot"] and read("Favorites")["favorite"]


def test_the_rest_keeps_its_words_in_order():
    assert read("dog on a couch")["rest"] == "dog on a couch"
    assert read("show me the red car with Sam, at night in 2020")["rest"] == "red car night"
    assert read("")["rest"] == "" and read(None)["understood"] == [] and read("in the")["rest"] == ""


def test_taking_out_a_chip_removes_what_it_stood_for():
    text = "beach with Sam in summer 2023"
    for chip in read(text)["understood"]:
        left = read(text.replace(chip["text"], "", 1))
        assert left["rest"] == "beach" and chip not in left["understood"] and len(left["understood"]) == 1


# ---------- searching
DIM = 32


def vec(*axes, noise=None):
    v = [0.0] * DIM
    for i, x in axes:
        v[i] = x
    if noise:
        v = [x + noise.gauss(0, 0.05) for x in v]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


class Box:
    """A small library: add photos, then search."""

    def __init__(self, tmp_path):
        self.conn, self.ai = db.connect(tmp_path / "library.db"), store.connect(tmp_path / "ai.db")
        self.n = 0

    def add(self, name, day="2023-07-01", folder="Camera", kind="image", camera="Pixel 9", src="exif", people=(), tags=(),
            v=None, **mark):
        self.n += 1
        path = f"X:\\Lib\\{folder}\\{name}"
        self.conn.execute("INSERT INTO files(id,path,root,rel,top,name,ext,kind,size,mtime,date_taken,date_src,camera) "
                          "VALUES (?,?,'X:\\Lib',?,?,?,?,?,?,?,?,?,?)",
                          (self.n, path, f"{folder}\\{name}", folder, name, name[name.rfind("."):], kind, 1000 + self.n,
                           1.6e9 + self.n, f"{day} 12:00:00", src, camera))
        for what, value in mark.items():
            self.conn.execute(f"INSERT INTO marks(key,{what}) SELECT {marks.KEY}, ? FROM files WHERE id=? "
                              f"ON CONFLICT(key) DO UPDATE SET {what}=excluded.{what}", (value, self.n))
        self.conn.commit()
        if kind == "image":
            h = f"h{self.n}"
            self.ai.execute("INSERT INTO seen(path,size,mtime,hash) VALUES (?,1,1,?)", (path, h))
            for p in people:
                self.ai.execute("INSERT OR IGNORE INTO person(name) VALUES (?)", (p,))
                self.ai.execute("INSERT INTO face(hash,emb,person_id) SELECT ?, x'00', id FROM person WHERE name=?", (h, p))
            for t in tags:
                store.add_photo_tag(self.ai, h, store.get_or_create_tag(self.ai, t, "thing"))
            if v:
                self.ai.execute("INSERT INTO embedding(hash,vec) VALUES (?,?)", (h, store.vec_to_blob(v)))
            self.ai.commit()
        return self.n


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    b.search = Search()
    b.ids = lambda text: b.search.search(b.conn, b.ai, text, TODAY)["ids"]
    yield b
    b.search.close()
    b.conn.close()
    b.ai.close()


def test_filters_work_together_newest_first(box):
    a = box.add("a.jpg", "2023-06-01", people=["Sam"])
    b = box.add("b.jpg", "2023-08-31", people=["Sam", "Lena"])
    c = box.add("c.jpg", "2023-09-01", people=["Sam"])
    d = box.add("d.mp4", "2023-07-15", kind="video")
    e = box.add("e.jpg", "2022-07-02", people=["Lena"], favorite=1)
    undated = box.add("f.jpg", "2023-07-07", src="mtime")
    box.conn.execute("INSERT INTO periods(name,first_day,last_day,kind) VALUES ('Lake trip','2022-07-01','2022-07-02','trip')")
    box.conn.commit()
    assert box.ids("") == [c, b, d, a, e, undated]
    assert box.ids("Sam in summer 2023") == [b, a] and box.ids("sam and lena") == [b]
    assert box.ids("summer 2023") == [b, d, a] and box.ids("in summer") == [b, d, a, e] and box.ids("july") == [d, e]
    assert box.ids("videos in 2023") == [d] and box.ids("photos in 2023") == [c, b, a]
    assert box.ids("Lake trip") == [e] and box.ids("videos from the Lake trip") == [] and box.ids("favourites") == [e]
    assert box.ids("2022 and 2023") == [c, b, d, a, e] and box.ids("since june 2023 before september 2023") == [b, d, a]
    assert box.ids("september last year") == [] and box.ids("1 september") == [c]


def test_screenshots_and_selfies(box):
    a = box.add("Screenshot_1.png", "2023-03-02")
    b = box.add("x.png", "2023-03-01", folder="Screenshots")
    c = box.add("c.jpg", "2023-02-01", tags=["selfie"])
    d = box.add("d.mp4", "2023-01-01", kind="video")
    box.add("e.jpg")
    assert box.ids("screenshots from March") == [a, b] and box.ids("selfies") == [c]
    assert box.ids("selfies and videos") == [c, d] and box.ids("screenshots and selfies") == [a, b, c]


def test_hidden_photos_never_show_up(box):
    a = box.add("beach.jpg", caption="beach", tags=["beach"], people=["Sam"], v=vec((0, 1)))
    b = box.add("beach2.jpg", caption="beach", tags=["beach"], people=["Sam"], v=vec((0, 1)), hidden=1)
    box.search = Search(lambda t: vec((0, 1)))
    box.search.load(box.ai)
    for text in ("", "beach", "Sam", "beach with Sam", "2023", "elephant"):
        assert b not in box.ids(text) and a in box.ids(text), text
    marks.mark(box.conn, [a], hidden=True)  # takes effect at once
    assert all(box.ids(text) == [] for text in ("", "beach", "Sam", "2023", "elephant"))
    marks.mark(box.conn, [a, b], hidden=False)
    assert box.ids("beach") == [b, a]
    box.search.close()


def test_hidden_people_are_ordinary_words(box):
    box.add("a.jpg", people=["Lena"])
    box.ai.execute("INSERT INTO tag(name,kind) VALUES ('Lena','person')")
    box.ai.execute("INSERT INTO photo_tag(hash,tag_id) SELECT 'h1', id FROM tag")
    box.ai.commit()
    assert box.ids("Lena") == [1]
    box.ai.execute("UPDATE person SET hidden=1")
    box.ai.commit()
    got = box.search.search(box.conn, box.ai, "Lena", TODAY)
    assert got["ids"] == [] and got["understood"] == [] and got["rest"] == "Lena"


def test_words_are_looked_up_everywhere_best_first(box):
    folder = box.add("1.jpg", "2024-01-05", folder="Beach days")
    name = box.add("beach_1.jpg", "2024-01-04")
    tag = box.add("3.jpg", "2024-01-03", tags=["beach"])
    old = box.add("4.jpg", "2020-01-02", caption="At the beach")
    new = box.add("5.jpg", "2024-01-02", caption="Beaches, beaches")
    part = box.add("6.jpg", "2024-01-06", caption="beachball")
    box.add("7.jpg", caption="reach")
    camera = box.add("8.jpg", camera="Nikon Z6")
    assert box.ids("beach") == [new, old, tag, part, name, folder] and box.ids("beaches")[:2] == [new, old]
    assert box.ids("seaside") == [tag] and box.ids("nikon") == [camera] and box.ids("beach nikon 2020") == [old]


def test_all_words_must_fit_if_any_photo_has_them(box):
    a = box.add("1.jpg", caption="Birthday cake")
    b = box.add("2.jpg", caption="birthday", folder="Cake")
    c = box.add("3.jpg", caption="birthday")
    assert box.ids("birthday cake") == [a, b] and set(box.ids("birthday boat")) == {a, b, c}
    assert box.ids("green birthday boat") == [] and box.ids("cité") == []


def test_rejected_tags_do_not_count(box):
    box.add("1.jpg", tags=["beach"])
    store.reject_photo_tag(box.ai, "h1", 1)
    assert box.ids("beach") == []


def test_a_library_without_captions_or_ai(box):
    a = box.add("beach.jpg")
    if any(r["name"] == "caption" for r in box.conn.execute("PRAGMA table_info(marks)")):
        box.conn.execute("ALTER TABLE marks DROP COLUMN caption")
        box.conn.commit()
    assert box.ids("beach") == [a]
    got = box.search.search(box.conn, None, "beach", TODAY)
    assert got == {"ids": [a], "understood": [], "rest": "beach", "semantic": False, "pending": False}


def test_places_come_from_the_places_module(box):
    a, b = box.add("a.jpg"), box.add("b.mp4", kind="video")
    box.add("c.jpg")
    box.search.places = SimpleNamespace(names=lambda conn: [{"name": "Lisbon, Portugal", "kind": "city", "count": 2}],
                                        ids_for=lambda conn, name: [a, b])
    assert box.ids("videos in lisbon") == [b] and box.ids("Lisbon, Portugal") == [b, a]


def test_the_real_places_follow_the_library(box):
    places = pytest.importorskip("photovault.core.places")
    a, b, c = (box.add(f"{x}.jpg") for x in "abc")
    box.search.places = places
    assert box.ids("lisbon") == []
    box.conn.execute(places.SCHEMA)

    def put(i, city):
        box.conn.execute(f"INSERT OR REPLACE INTO geo(key,lat,lon,city,region,country) SELECT {marks.KEY}, 1, 1, ?, ?, 'Portugal' "
                         "FROM files WHERE id=?", (city, city, i))
        box.conn.commit()
    put(a, "Lisbon")
    put(b, "Porto")
    assert box.ids("in lisbon") == [a] and box.ids("portugal") == [b, a]
    marks.mark(box.conn, [a], favorite=True)
    assert box.ids("in lisbon") == [a] and box.ids("favourites in porto") == []
    marks.mark(box.conn, [a], hidden=True)
    assert box.ids("in lisbon") == []
    marks.mark(box.conn, [a], hidden=False)
    put(c, "Lisbon")
    assert box.ids("in lisbon") == [c, a]


def test_what_the_pictures_show(box):
    rnd = random.Random(5)
    dogs = [box.add(f"{i}.jpg", v=vec((0, 0.3), noise=rnd)) for i in range(12)]
    sam = [box.add(f"s{i}.jpg", people=["Sam"], v=vec((0, 0.3) if i < 3 else (1, 0.3), noise=rnd)) for i in range(20)]
    for i in range(400):
        box.add(f"x{i}.jpg", v=vec((2 + i % 20, 0.1), noise=rnd))
    named = box.add("y.jpg", caption="dog", v=vec((9, 1)))
    both = box.add("z.jpg", caption="dog", v=vec((0, 1)))
    box.search = Search(lambda t: vec((0, 1)) if "dog" in t else None)
    first = box.search.search(box.conn, box.ai, "dog", TODAY)
    assert first["ids"] == [both, named] and not first["semantic"] and first["pending"]
    box.search.loader.join()
    got = box.search.search(box.conn, box.ai, "dog", TODAY)
    assert got["semantic"] and not got["pending"] and got["ids"][0] == both and named in got["ids"][:3]
    assert set(dogs + sam[:3]) <= set(got["ids"]) and len(got["ids"]) < 40
    assert set(sam[:3]) <= set(box.ids("dog with Sam")) <= set(sam)
    cat = box.search.search(box.conn, box.ai, "cat", TODAY)
    assert cat["ids"] == [] and not cat["semantic"]
    box.search.close()


def test_the_model_is_not_started_without_pictures(box):
    box.add("a.jpg")
    asked = []
    box.search = Search(asked.append)
    assert box.ids("dog") == [] and asked == []
    box.search.close()


def test_cutoff_keeps_the_matches_and_not_the_crowd():
    rnd = random.Random(2)
    for middle, spread in ((0.05, 0.01), (0.2, 0.03)):
        crowd = [rnd.gauss(middle, spread) for _ in range(20000)]
        hits = [rnd.gauss(middle + 7 * spread, spread) for _ in range(200)]
        cut = cutoff(crowd + hits, 20200)
        assert sum(x >= cut for x in hits) > 190 and sum(x >= cut for x in crowd) < 40
        cut = cutoff(crowd, 20000)
        assert sum(x >= cut for x in crowd) < 40  # nothing fits: a handful, not thousands
    assert cutoff([0.3], 1) == 0.3


def test_vectors_are_compared_precisely_and_added_later(tmp_path):
    rnd = random.Random(3)
    conn, v = store.connect(tmp_path / "ai.db"), Vectors()
    all_, q = [vec(noise=rnd) for _ in range(300)], vec(noise=rnd)
    assert v.compare(q) is None
    for part in (range(200), range(200, 300)):
        conn.executemany("INSERT INTO embedding(hash,vec) VALUES (?,?)", [(str(i), store.vec_to_blob(all_[i])) for i in part])
        conn.commit()
        assert v.outdated(conn)
        v.load(conn)
        assert not v.outdated(conn)
    where, sims = v.compare(q)
    assert len(where) == 300 and all(abs(sims[where[str(i)]] - math.sumprod(q, x)) < 0.002 for i, x in enumerate(all_))
    assert v.compare(q[:5]) is None and v.compare([0.0] * DIM)
    conn.close()


# ---------- the encoder
class Client:
    available = True

    def __init__(self, answer=lambda text: {"vec": [1, 0]}):
        self.answer, self.asked, self.stopped, self.go = answer, [], 0, threading.Event()

    def request(self, cmd, timeout=None, **kw):
        self.asked.append((cmd, kw["text"]))
        self.go.wait(5)
        return self.answer(kw["text"])

    def stop(self):
        self.stopped += 1


def wait(fn):
    end = time.monotonic() + 5
    while not fn():
        assert time.monotonic() < end
        time.sleep(0.005)


def test_encoder_never_waits():
    c = Client()
    e = Encoder(c)
    assert e.status == "ready" and e("Red  Dog") is None and e.status == "loading"
    wait(lambda: c.asked)
    assert e("blue") is None and e("blue car") is None  # typed on while the model was loading
    c.go.set()
    wait(lambda: e.status == "ready")
    assert e("red dog") == [1.0, 0.0] and e("blue car") == [1.0, 0.0]
    assert c.asked == [("encode", "red dog"), ("encode", "blue car")]
    e.close()
    e.thread.join(5)
    assert not e.thread.is_alive() and c.stopped and e("new") is None and e.status == "off"


def test_encoder_gives_up_for_a_while():
    def broken(_):
        raise RuntimeError("KeyError: 'encode'")
    c = Client(broken)
    c.go.set()
    e = Encoder(c)
    e("dog")
    wait(lambda: e.status == "failed")
    assert "encode" in e.error and e("dog") is None and len(c.asked) == 1 and c.stopped
    e.RETRY = 0
    e("dog")
    wait(lambda: len(c.asked) == 2)
    e.close()


def test_encoder_without_ai():
    c = Client()
    c.available = False
    e = Encoder(c)
    assert e("dog") is None and e.status == "off" and e.thread is None
    e.close()
