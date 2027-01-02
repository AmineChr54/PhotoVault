"""The pictures of a period on Life: from the right place, good ones, different ones, and what the user does not want there.
Made-up files and vectors only."""
import collections
import copy
import datetime as dt
import json
import os
import random
import struct
import time
from urllib.parse import quote

import pytest

from photovault.ai import childhood, family, store
from photovault.ai import wall as taste
from photovault.core import bestshot, db, marks, originals, periods, places, wall
from photovault.web.search import Vectors

from .test_web import _ids, site  # noqa: F401

LISBON, PORTO, ROME = ("Lisbon", "Lisbon District", "Portugal"), ("Porto", "Porto District", "Portugal"), ("Rome", "Lazio", "Italy")


@pytest.fixture
def lib(tmp_path):
    conn = db.connect(tmp_path / "library.db")
    conn.execute(places.SCHEMA)
    conn.execute(bestshot.TABLE)

    def add(when, place=None, camera="Cam", tile=None, size=3_000_000, **more):
        i = conn.execute("SELECT COALESCE(MAX(id),0)+1 FROM files").fetchone()[0]
        row = {"id": i, "path": f"L:\\{i}.jpg", "root": "L:", "rel": f"{i}.jpg", "top": "", "name": f"{i}.jpg", "ext": ".jpg", "kind": "image", "size": size + i,
               "mtime": 1.5e9 + i, "date_taken": when, "date_src": "exif", "camera": camera, "width": 4000, "height": 3000, **more}
        conn.execute(f"INSERT INTO files({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        key = conn.execute(f"SELECT {marks.KEY} FROM files WHERE id=?", (i,)).fetchone()[0]
        if place:
            conn.execute("INSERT INTO geo VALUES (?,1,1,?,?,?)", (key, *place))
        if tile is not None:
            conn.execute("INSERT INTO quality VALUES (?,1,'[]',?)", (key, f'{{"tile": {tile}, "light": 120}}'))
        conn.commit()
        return i
    return conn, add


def day(n, clock="10:00:00"):
    return f"{dt.date(2022, 5, 1) + dt.timedelta(days=n)} {clock}"


def shown(conn, times=40, **kw):
    """All ids that come up on the wall of the only period, and the walls."""
    walls = [[p["cover"], *p["pics"]] for p in (periods.listing(conn, **kw)[0] for _ in range(times))]
    return {i for w in walls for i in w if i}, walls


# ---------- places
def test_the_place_in_a_name():
    known = {p: wall.words_of(p) for p in (LISBON, PORTO, ROME, ("Split", "Split-Dalmatia", "Croatia"), (None, "Lazio", "Italy"), ("Nijmegen", "Gelderland", "The Netherlands"))}
    said = lambda name: wall.places_in(name, known)
    assert said("Lisbon") == {LISBON: 0} == said("  LÌSBON, spring!")
    assert said("Lisbon, Portugal") == {LISBON: 0, PORTO: 1}  # the rest of the country only if the city is not enough
    assert said("Back in Portugal") == {LISBON: 0, PORTO: 0} and said("Lisbon and Rome") == {LISBON: 0, ROME: 0}
    assert said("Lazio") == {ROME: 0, (None, "Lazio", "Italy"): 0}
    assert said("Holland 2019") == said("Netherlands") != {}
    assert said("Splitting up") == said("Promenade") == said("School") == said("") == {}


def test_only_photos_from_there_if_there_are_enough(lib):
    conn, add = lib
    there = [add(day(n), LISBON) for n in range(0, 20, 2)]
    for n in range(1, 20, 2):
        add(day(n), ROME)
        add(day(n, "20:00:00"), camera="Other")
    periods.save(conn, "Lisbon", "2022-05-01", "2022-06-30")
    got, walls = shown(conn)
    assert got == set(there) and all(len(w) == len(set(w)) == 7 for w in walls)


def test_unknown_places_fill_up_and_others_only_if_there_is_nothing_else(lib):
    conn, add = lib
    there, unknown = [add(day(n), LISBON) for n in range(3)], [add(day(n)) for n in range(5, 7)]
    away = [add(day(n), ROME) for n in range(10, 20)]
    pid = periods.save(conn, "Lisbon", "2022-05-01", "2022-06-30")
    got, walls = shown(conn)
    assert got == {*there, *unknown} and all(len(w) == 5 for w in walls)
    periods.save(conn, "Lisbon", "2022-05-10", "2022-06-30", period_id=pid)  # Lisbon is known, but there is nothing from it in this time
    assert shown(conn)[0] == set(away)


def test_a_photo_without_a_place_was_taken_where_the_one_before_it_was(lib):
    conn, add = lib
    for n in range(7):
        add(day(n), LISBON)
    add(day(10, "12:00:00"), ROME)
    near, far, next_day = add(day(10, "14:00:00")), add(day(10, "16:00:00")), add(day(11, "00:30:00"))
    sent = add(day(10, "12:30:00"), camera=None)
    pool = periods.pool(conn)
    where = lambda i: pool.place[i]
    assert where(near) == ROME and where(far) is where(next_day) is where(sent) is None


# ---------- good ones
def test_blurry_and_unwelcome_ones_stay_away_but_a_time_is_never_empty(lib):
    conn, add = lib
    blurry, dull = add(day(0), tile=.03), add(day(1), tile=.5)
    good = [add(day(n), tile=.5) for n in range(2, 6)]
    like = {f"L:\\{i}.jpg": .8 for i in (blurry, *good)} | {f"L:\\{dull}.jpg": .1}
    periods.save(conn, "Spring", "2022-05-01", "2022-06-30")
    assert shown(conn, pool=periods.pool(conn, taste=like))[0] == set(good)
    periods.save(conn, "First day", "2022-05-01", "2022-05-01", period_id=1)
    assert shown(conn, pool=periods.pool(conn, taste=like))[0] == {blurry}


def test_better_ones_and_named_people_come_up_more_often(lib):
    conn, add = lib
    a, b, c = (add(day(0, f"{h}:00:00")) for h in (10, 12, 14))
    path = "L:\\{}.jpg".format
    pool = periods.pool(conn, taste={path(a): .5, path(b): .9, path(c): .5}, faces={path(a): "none", path(c): "known"})
    n = collections.Counter(pool.pick([a, b, c]) for _ in range(600))
    assert n[b] > n[c] > n[a] > 0
    assert pool.pick([]) is None


def test_small_files_of_a_camera_count_less_but_not_lighter_copies(lib):
    conn, add = lib
    ids = [add(day(n), size=3_000_000 + n * 1000) for n in range(60)]
    small, light = add(day(70), size=400_000), add(day(71), size=400_001)
    key = conn.execute(f"SELECT {marks.KEY} FROM files WHERE id=?", (light,)).fetchone()[0]
    conn.execute("INSERT INTO lightened(op_id,path,key,was,size,mtime,hash,orig_size,orig_mtime,orig_hash,stage,qpath,drive,ts,state) "
                 "VALUES (0,'',?,'',1,1,'',3100000,1,'','','','',1,'in')", (key,))
    pool = periods.pool(conn)
    assert pool.score[small] < pool.score[light] == pool.score[ids[30]]


# ---------- different ones
def test_spread_over_the_time_and_never_the_same_moment(lib):
    conn, add = lib
    for n in range(60):  # a hundred days, but most photos are from one afternoon
        add(day(0, f"15:{n:02}:00"))
    late = {add(day(n)) for n in range(20, 100, 10)}
    periods.save(conn, "Spring", "2022-05-01", "2022-12-31")
    pool = periods.pool(conn)
    got, walls = shown(conn, pool=pool)
    assert len({tuple(w) for w in walls}) > 20 and got >= late
    for w in walls:
        times = sorted(pool.time[i] for i in w)
        assert len(w) == 7 and all(b - a >= wall.MOMENT for a, b in zip(times, times[1:])) and len(late & set(w)) >= 5


def test_photos_with_a_rough_date_are_not_one_moment(lib):
    conn, add = lib
    ids = [add(day(n)) for n in range(5)]
    marks.set_date(conn, ids, "2009-06-01", rough=True)
    periods.save(conn, "School", "2009-01-01", "2009-12-31")
    assert all(set(w) == set(ids) for w in shown(conn, 5)[1])


def test_people_and_places_take_turns(lib):
    conn, add = lib
    ids = [add(day(n)) for n in range(40)]
    faces = {f"L:\\{i}.jpg": "none" if i % 4 == 0 else "some" for i in ids}
    periods.save(conn, "Spring", "2022-05-01", "2022-12-31")
    walls = shown(conn, 200, pool=periods.pool(conn, faces=faces))[1]
    views = sum(i % 4 == 0 for w in walls for i in w) / len(walls)
    assert 2.2 < views < 4.5  # by chance it would be 1.75 of 7


def test_others_on_request_and_the_same_after_a_job(lib):
    conn, add = lib
    for n in range(40):
        add(day(n))
    periods.save(conn, "Spring", "2022-05-01", "2022-12-31")
    pool = periods.pool(conn)
    p = periods.listing(conn, pool=pool)[0]
    was = [p["cover"], *p["pics"]]
    assert len(was) == 7 and len(p["spare"]) == 3 and not {*was} & {*p["spare"]}
    q = periods.listing(conn, pool=pool, only=p["id"], avoid=was)[0]
    assert len(q["pics"]) == 6 and not {q["cover"], *q["pics"]} & {*was}
    q = periods.listing(conn, pool=pool, keep={p["id"]: was})[0]
    assert [q["cover"], *q["pics"]] == was
    marks.mark(conn, [was[0], was[3]], hidden=True)
    q = periods.listing(conn, keep={p["id"]: was})[0]
    assert [q["cover"], *q["pics"]][:5] == [was[i] for i in (1, 2, 4, 5, 6)] and len(q["pics"]) == 6
    periods.set_cover(conn, p["id"], was[5])
    q = periods.listing(conn, pool=pool, only=p["id"], avoid=was)[0]
    assert q["fixed"] and q["cover"] == was[5] and was[5] not in q["pics"] and not {*q["pics"]} & {*was}


# ---------- not here
def test_left_out_for_good_also_as_a_lighter_copy(lib):
    conn, add = lib
    ids = [add(day(n)) for n in range(4)]
    periods.save(conn, "Spring", "2022-05-01", "2022-12-31")
    key = wall.leave_out(conn, ids[0])
    assert key and wall.leave_out(conn, ids[0]) is None and shown(conn)[0] == set(ids[1:])
    p = periods.listing(conn)[0]
    assert p["count"] == p["photos"] == 4 and p["others"] == []  # it still is in its period
    assert periods.pool(conn).pick([ids[0]]) is None
    originals.copy_notes(conn, key, "1|2")
    assert {r[0] for r in conn.execute("SELECT key FROM not_on_wall")} == {key, "1|2"}
    wall.bring_back(conn, key)
    assert shown(conn)[0] == set(ids)
    with pytest.raises(LookupError):
        wall.leave_out(conn, 999)


def test_this_day_takes_a_good_one(lib):
    conn, add = lib
    a, b = add("2020-05-01 10:00:00"), add("2020-05-01 12:00:00")
    pool = periods.pool(conn, taste={f"L:\\{a}.jpg": .1, f"L:\\{b}.jpg": .7})
    assert {periods.on_this_day(conn, dt.date(2022, 5, 1), pool=pool)[0]["cover"] for _ in range(30)} == {b}
    wall.leave_out(conn, b)
    assert {periods.on_this_day(conn, dt.date(2022, 5, 1), pool=periods.pool(conn))[0]["cover"] for _ in range(30)} == {a}


# ---------- what the AI makes of them
class Words:
    status = "ready"

    def __init__(self):
        self.asked = 0

    def __call__(self, text):
        self.asked += 1
        return [1.0, 0.0, 0.0] if text in taste.GOOD else [0.0, .6, .8] if text == taste.DARK else [0.0, 1.0, 0.0]


def _ready(t, ai):
    t.wake(ai)
    t.thread.join(20)
    return t.of(ai)


def test_taste_is_remembered_for_the_next_start(tmp_path):
    ai = store.connect(tmp_path / "ai.db")
    vec = {"nice": (1, 0, 0), "fine": (.8, .6, 0), "paper": (0, 1, 0), "dark": (.6, .2, .77)}
    for n, v in vec.items():
        ai.execute("INSERT INTO seen(path,hash) VALUES (?,?)", (f"{n}.jpg", n))
        ai.execute("INSERT INTO embedding(hash,vec) VALUES (?,?)", (n, struct.pack("<3e", *v)))
    ai.commit()
    words = Words()
    t = taste.Taste(Vectors(), words)
    assert t.of(ai) == {}  # nothing yet, and nobody waits for it
    got = _ready(t, ai)
    assert got["nice.jpg"] == 1 > got["fine.jpg"] > got["paper.jpg"] == 0 and words.asked == len(taste.GOOD) + len(taste.BAD)
    again = taste.Taste(Vectors(), None)  # no model at all, and no thread
    assert again.wake(ai) and again.thread is None and again.of(ai) == got
    ai.execute("INSERT INTO seen(path,hash) VALUES ('new.jpg','new')")
    ai.execute("INSERT INTO embedding(hash,vec) VALUES ('new',?)", (struct.pack("<3e", 1, 0, 0),))
    ai.commit()
    stamp = t.stamp
    assert t.wake(ai) == stamp and "new.jpg" not in t.of(ai)  # not every time something is added
    t.looked = time.monotonic() - taste.AGAIN - 1
    assert "new.jpg" in _ready(t, ai) and t.stamp > stamp and words.asked == len(taste.GOOD) + len(taste.BAD)


def test_without_ai_there_still_are_pictures(tmp_path):
    class Off(Words):
        status = "off"
        __call__ = lambda self, text: None
    ai = store.connect(tmp_path / "ai.db")
    t = taste.Taste(Vectors(), Off())
    assert t.wake(ai) == 0 and t.thread is None  # no vectors
    ai.execute("INSERT INTO embedding(hash,vec) VALUES ('a',?)", (struct.pack("<3e", 1, 0, 0),))
    ai.commit()
    assert _ready(t, ai) == {} and childhood.vectors_of(ai, Off(), "x", ["y"]) is None
    first = t.thread
    assert t.wake(ai) == 0 and t.thread is first  # asked again later, not each time


# ---------- at once, although something was written
def _dated(conn):
    conn.execute("UPDATE files SET kind='image', camera='Cam', date_src='exif', date_taken='2019-07-0' || id || ' 10:00:00'")
    conn.commit()


def test_answers_at_once_with_the_old_result_but_never_with_something_hidden_since(site, monkeypatch):  # noqa: F811
    ask, app, conn, lib = site
    ids = list(_ids(ask, conn).values())
    _dated(conn)
    pid = periods.save(conn, "Everything", "2019-01-01", "2019-12-31")
    looks, look = [], app._look
    monkeypatch.setattr(app, "_look", lambda *a: looks.append(a) or look(*a))

    def life():
        p = ask("/api/periods")[1]["periods"][0]
        return p, {x["id"] for x in [{"id": p["cover"]}, *p["pics"], *p["spare"]] if x["id"]}
    assert life()[1] == set(ids) and len(looks) == 1
    a, b, c, d = ids[:4]
    marks.mark(conn, [a], hidden=True)
    p, got = life()
    assert got == {b, c, d} and p["count"] == 3
    marks.mark(conn, [a], hidden=False)
    assert life()[1] == set(ids)
    key = wall.leave_out(conn, b)
    p, got = life()
    assert got == {a, c, d} and p["count"] == 4
    wall.bring_back(conn, key)
    marks.set_date(conn, [c], "2015-03-01")
    early = periods.save(conn, "Before", "2015-01-01", "2015-12-31")
    p, got = life()
    assert got == {a, b, d} and p["count"] == 3
    before = next(p for p in ask("/api/periods")[1]["periods"] if p["id"] == early)
    assert before["cover"] == c and before["count"] == 1
    ai = store.connect()
    who = ai.execute("INSERT INTO person(name) VALUES ('Sam')").lastrowid
    ai.execute("INSERT INTO seen(path,hash) SELECT ?, 'h'", (conn.execute("SELECT path FROM files WHERE id=?", (d,)).fetchone()[0],))
    ai.execute("INSERT INTO face(hash,emb,person_id) VALUES ('h',x'00',?)", (who,))
    ai.commit()
    assert d in life()[1]
    ai.execute("UPDATE person SET hidden=1")
    ai.commit()
    p, got = life()
    assert got == {a, b} and p["count"] == 3
    periods.set_cover(conn, pid, b)
    assert life()[0]["fixed"] and life()[0]["cover"] == b
    conn.execute("DELETE FROM files WHERE id=?", (a,))
    conn.commit()
    assert life()[1] == {b} and life()[0]["count"] == 2
    assert len(looks) == 1 and app.odd["thread"].is_alive()  # all of that from one look, and one is waiting for its turn


def test_an_id_that_means_another_file_now_comes_last(lib):
    conn, add = lib
    ids = [add(day(n)) for n in range(4)]
    periods.save(conn, "Spring", "2022-05-01", "2022-12-31")
    pool = periods.pool(conn, odd={ids[3]})
    assert pool.now(conn) is pool  # nothing changed, nothing to do
    conn.execute("UPDATE files SET path='L:\\other.jpg', size=77 WHERE id IN (?,?)", (ids[0], -1))
    conn.execute("UPDATE files SET size=78 WHERE id=?", (ids[3],))
    conn.commit()
    now = pool.now(conn)
    assert shown(conn, pool=now)[0] == {ids[1], ids[2]} and periods.listing(conn, pool=now)[0]["others"] == []
    conn.execute("DELETE FROM files WHERE id IN (?,?)", (ids[1], ids[2]))
    assert shown(conn, pool=pool.now(conn))[0] == {ids[0], ids[3]}  # better than an empty period


def test_a_lighter_copy_is_still_the_same_picture(lib):
    conn, add = lib
    ids = [add(day(n), LISBON) for n in range(4)]
    pool = periods.pool(conn, taste={"L:\\1.jpg": .9})
    size, mtime = conn.execute("SELECT size, mtime FROM files WHERE id=1").fetchone()
    conn.execute("UPDATE files SET size=500 WHERE id IN (1,2)")
    conn.execute("INSERT INTO lightened(op_id,path,key,was,size,mtime,hash,orig_size,orig_mtime,orig_hash,stage,qpath,drive,ts,state) "
                 f"SELECT 0,path,{marks.KEY},'',size,mtime,'',?,?,'','','','',1,'in' FROM files WHERE id=1", (size, mtime))
    now = pool.now(conn)
    assert (now.score[1], now.place[1]) == (.9, LISBON) and not now.good[2] and now.good[3] and pool.good[2]  # the old one is as it was
    marks.mark(conn, [1], hidden=True)
    assert now.now(conn).ids == ids[1:]


def test_bringing_up_to_date_gives_the_same_as_starting_over(lib):
    conn, add = lib
    rnd = random.Random(7)
    ids = [add(day(rnd.randrange(60)), rnd.choice([None, LISBON, ROME]), camera=rnd.choice(["Cam", None]), kind=rnd.choice(["image"] * 4 + ["video"])) for _ in range(60)]
    odd = frozenset(ids[::7])
    path = lambda i: f"L:\\{i}.jpg"
    pool = first = periods.pool(conn, odd=odd)
    spans = [("Lisbon", "2022-05-01", "2022-05-20"), ("x", "2022-05-10", None)]
    for _ in range(120):
        i = rnd.choice(ids)
        what, hidden = rnd.randrange(7), frozenset(path(j) for j in rnd.sample(ids, rnd.randrange(3)))
        there = conn.execute("SELECT 1 FROM files WHERE id=?", (i,)).fetchone()
        if what == 0 and there:
            marks.mark(conn, [i], hidden=rnd.random() < .6)
        elif what == 1 and there:
            marks.mark(conn, [i], favorite=rnd.random() < .6)
        elif what == 2 and there:
            marks.set_date(conn, [i], day(rnd.randrange(60))[:10], rough=rnd.random() < .5)
        elif what == 3 and there:
            wall.leave_out(conn, i)
        elif what == 4:
            conn.execute("DELETE FROM not_on_wall")
        elif what == 5 and rnd.random() < .3:
            conn.execute("DELETE FROM files WHERE id=?", (i,))
        conn.commit()
        for s in spans:
            pool.choose(*s)
        pool = pool.now(conn, hidden)
        new = copy.copy(first)
        new.rows, new.marked, new.short = [], (set(),) * 6, {}
        new.ids, new.days, new.day, new.odd, new.videos = [], [], {}, set(), set()
        new._update(conn, hidden, True)
        for name in ("ids", "days", "day", "odd", "videos"):
            assert getattr(pool, name) == getattr(new, name), name
        assert all((pool.score[i], pool.good[i], pool.time[i]) == (new.score[i], new.good[i], new.time[i]) for i in new.ids)
        for s in spans:
            got, can = pool.choose(*s), {i for i in new.between(*s[1:]) if new.score[i] is not None}
            assert set(got) <= can and bool(got) == bool(can)
            part = new.between(*s[1:])
            assert pool.count(*s[1:])[:2] == (sum(i not in new.odd for i in part), sum(i in new.videos - new.odd for i in part)) and set(pool.count(*s[1:])[2]) == new.odd & set(part)


def test_the_next_look_is_in_the_background(site, monkeypatch):  # noqa: F811
    ask, app, conn, lib = site
    _dated(conn)
    periods.save(conn, "Everything", "2019-01-01")
    monkeypatch.setattr(app, "LOOK_AGAIN", 0)
    ask("/api/periods")
    old, me = app.odd["found"], []
    look = app._look
    monkeypatch.setattr(app, "_look", lambda c, a: me.append(c) or time.sleep(.2) or look(c, a))
    for i in (1, 2):
        conn.execute("UPDATE files SET camera=NULL WHERE id=?", (i,))
        conn.commit()
        ask("/api/periods")
        assert app.odd["found"] is old
    app.odd["thread"].join(10)
    assert len(me) == 1 and me[0] is not conn and app.odd["found"] is not old
    w = ask("/api/periods")[1]["periods"][0]
    assert ask("/api/periods?keep=" + quote(json.dumps({w["id"]: [[w["cover"], w["v"]]]})))[1]["periods"][0]["cover"] == w["cover"]


# ---------- the page
def test_page_hides_undoes_and_shows_others(site):  # noqa: F811
    ask, app, conn, lib = site
    ids = _ids(ask, conn)
    conn.execute("UPDATE files SET kind='image', camera='Cam', date_src='exif', date_taken='2019-07-0' || id || ' 10:00:00'")
    conn.commit()
    pid = periods.save(conn, "Everything", "2000-01-01")
    life = lambda: ask("/api/periods")[1]["periods"][0]
    files = sorted(os.listdir(lib))
    p = life()
    pics = [{"id": p["cover"], "v": p["v"]}, *p["pics"]]
    assert {x["id"] for x in pics} == set(ids.values()) and p["spare"] == []
    a, rest = pics[0], [x["id"] for x in pics[1:]]
    assert ask("/api/wall_hide", "POST", {"period": pid, "file": a["id"], "v": a["v"] + 1, "shown": rest})[0].status == 400  # another file by now
    assert ask("/api/cover", "POST", {"period": pid, "file": a["id"], "v": a["v"]})[0].status == 200 and life()["fixed"]
    r = ask("/api/wall_hide", "POST", {"period": pid, "file": a["id"], "v": a["v"], "shown": rest})[1]
    assert r["undo"]["fixed"] and r["spare"] == []
    p = life()
    assert not p["fixed"] and a["id"] not in {p["cover"], *(x["id"] for x in p["pics"])} and p["count"] == len(ids)
    assert ask("/api/wall_show", "POST", {"period": pid, "file": a["id"], "v": a["v"], "undo": r["undo"]})[0].status == 200
    assert life()["fixed"] and life()["cover"] == a["id"]
    w = ask(f"/api/wall?id={pid}&not={rest[0]}")[1]
    assert w["cover"] == a["id"] and {x["id"] for x in w["pics"]} == set(rest)
    assert ask("/api/wall?id=99")[0].status == 404 and sorted(os.listdir(lib)) == files


@pytest.mark.parametrize("known_as", ["new", "old", "both"])
def test_a_photo_that_was_moved_is_hidden_with_its_person(site, known_as):  # noqa: F811
    """Moved after the last thorough look, and the AI knows its old path, its new one or both."""
    ask, app, conn, _ = site
    _dated(conn)
    periods.save(conn, "Everything", "2019-01-01", "2019-12-31")

    def life():
        r = ask("/api/periods")[1]
        return {x["id"] for p in r["periods"] for x in [{"id": p["cover"]}, *p["pics"], *p["spare"]]}
    old = conn.execute("SELECT path FROM files WHERE id=1").fetchone()[0]
    new = os.path.join(os.path.dirname(old), "moved.jpg")
    assert 1 in life()
    os.rename(old, new)
    db.update_path(conn, old, new, [os.path.dirname(old)])
    conn.commit()
    assert 1 in life()
    ai = store.connect()
    who = ai.execute("INSERT INTO person(name, hidden) VALUES ('Sam', 1)").lastrowid
    ai.executemany("INSERT INTO seen(path, hash) VALUES (?,'h')", [(p,) for p, k in ((old, "old"), (new, "new")) if known_as in (k, "both")])
    ai.execute("INSERT INTO face(hash, emb, person_id) VALUES ('h', x'00', ?)", (who,))
    ai.commit()
    assert all(1 not in life() for _ in range(5))
    ai.execute("UPDATE person SET hidden=0")
    ai.commit()
    assert 1 in life()


def test_this_day_without_the_ones_left_out(lib):
    conn, add = lib
    a = add("2020-05-01 10:00:00")
    key = wall.leave_out(conn, a)
    assert periods.on_this_day(conn, dt.date(2022, 5, 1), pool=periods.pool(conn)) == []
    b = add("2020-05-01 12:00:00", camera=None)
    assert [(d["cover"], d["count"]) for d in periods.on_this_day(conn, dt.date(2022, 5, 1), pool=periods.pool(conn))] == [(b, 2)]
    assert periods.on_this_day(conn, dt.date(2022, 5, 1), odd={b}, pool=periods.pool(conn, odd={b})) == []  # only a screenshot is left
    wall.bring_back(conn, key)
    assert {periods.on_this_day(conn, dt.date(2022, 5, 1), pool=periods.pool(conn))[0]["cover"] for _ in range(30)} >= {a}


def _lighter(conn, i):
    """As core/lighten.py leaves it: another size and time, the note is there for both."""
    was, size, mtime = conn.execute(f"SELECT {marks.KEY}, size, mtime FROM files WHERE id=?", (i,)).fetchone()
    conn.execute("UPDATE files SET size=size/3, mtime=mtime+5 WHERE id=?", (i,))
    key = conn.execute(f"SELECT {marks.KEY} FROM files WHERE id=?", (i,)).fetchone()[0]
    cols = {"key": key, "was": was, "orig_size": size, "orig_mtime": mtime, "state": "in"}
    for c in conn.execute("PRAGMA table_info(lightened)").fetchall():
        if c["notnull"] and c["dflt_value"] is None and not c["pk"]:
            cols.setdefault(c["name"], 0 if c["type"] in ("INTEGER", "REAL") else "")
    conn.execute(f"INSERT INTO lightened({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", tuple(cols.values()))
    conn.execute("INSERT OR IGNORE INTO not_on_wall SELECT ? WHERE EXISTS (SELECT 1 FROM not_on_wall WHERE key=?)", (key, was))
    conn.commit()


def test_undo_of_left_out_after_it_became_a_lighter_copy(site):  # noqa: F811
    ask, app, conn, _ = site
    _dated(conn)
    periods.save(conn, "Everything", "2019-01-01", "2019-12-31")
    pid = conn.execute("SELECT id FROM periods").fetchone()[0]
    ask("/api/cover", "POST", {"period": pid, "file": 1})
    v = ask("/api/periods")[1]["periods"][0]["v"]
    undo = ask("/api/wall_hide", "POST", {"period": pid, "file": 1, "v": v, "shown": []})[1]["undo"]
    assert undo["fixed"]
    _lighter(conn, 1)
    assert conn.execute("SELECT COUNT(*) FROM not_on_wall").fetchone()[0] == 2
    assert ask("/api/wall_show", "POST", {"period": pid, "file": 1, "v": v, "undo": undo})[0].status == 200
    assert conn.execute("SELECT COUNT(*) FROM not_on_wall").fetchone()[0] == 0
    assert conn.execute("SELECT cover FROM periods").fetchone()[0] == 1


def test_undo_of_left_out_does_all_or_nothing(site):  # noqa: F811
    ask, app, conn, _ = site
    _dated(conn)
    periods.save(conn, "Everything", "2019-01-01", "2019-12-31")
    pid = conn.execute("SELECT id FROM periods").fetchone()[0]
    ask("/api/cover", "POST", {"period": pid, "file": 1})
    v = ask("/api/periods")[1]["periods"][0]["v"]
    undo = ask("/api/wall_hide", "POST", {"period": pid, "file": 1, "v": v, "shown": []})[1]["undo"]
    conn.execute("UPDATE files SET size=size+1, mtime=mtime+9 WHERE id=1")  # another file has this id now
    conn.commit()
    assert ask("/api/wall_show", "POST", {"period": pid, "file": 1, "v": v, "undo": undo})[0].status != 200
    assert conn.execute("SELECT COUNT(*) FROM not_on_wall").fetchone()[0] == 1
    assert conn.execute("SELECT cover FROM periods").fetchone()[0] is None


def test_two_different_photos_with_one_key_are_not_left_out_together(lib, tmp_path):
    conn, add = lib
    for i, text in ((add(day(0)), b"one"), (add(day(1)), b"two")):
        p = tmp_path / f"{i}.jpg"
        p.write_bytes(text)
        conn.execute("UPDATE files SET path=?, size=3, mtime=7 WHERE id=?", (str(p), i))
    conn.commit()
    with pytest.raises(ValueError):
        wall.leave_out(conn, 1)
    assert conn.execute("SELECT COUNT(*) FROM not_on_wall").fetchone()[0] == 0


# ---------- the childhood of the user: they should be in it, and not their brothers and friends
def _kid(add, **counts):
    """Photos on different days: {"me": ids, "known": ids, "some": ids, "none": ids}, and the faces for a pool."""
    ids, n = {}, 0
    for who in ("me", "known", "some", "none"):
        ids[who] = [add(day(n := n + 1)) for _ in range(counts.get(who, 0))]
    return ids, {f"L:\\{i}.jpg": who for who, those in ids.items() for i in those}


def _kid_walls(conn, pool, times=40, own=lambda p: True, **kw):
    """[cover, the others on the wall, spare] each time."""
    return [(p["cover"], p["pics"], p["spare"]) for p in (periods.listing(conn, pool=pool, own=own, **kw)[0] for _ in range(times))]


@pytest.mark.parametrize("n, wall_, spare", [(50, 7, 3), (10, 7, 3), (8, 7, 1), (5, 5, 0), (4, 4, 0)])
def test_enough_photos_of_the_user_and_nobody_else_comes_in(lib, n, wall_, spare):
    conn, add = lib
    ids, faces = _kid(add, me=n, known=12, some=12, none=12)
    periods.save(conn, "Little kid", "2022-05-01", "2022-12-31")
    pool = periods.pool(conn, faces=faces)
    for cover, pics, more in _kid_walls(conn, pool):
        assert {cover, *pics, *more} <= set(ids["me"]) and (1 + len(pics), len(more)) == (wall_, spare)
    first = periods.listing(conn, pool=pool, own=lambda p: True)[0]
    assert first["count"] == n + 36  # all of them still are in the chapter
    for cover, pics, more in _kid_walls(conn, pool, avoid=[first["cover"], *first["pics"]]):  # "Show other pictures"
        assert {cover, *pics, *more} <= set(ids["me"])


def test_others_fill_up_in_order_if_there_are_few_of_the_user(lib):
    conn, add = lib
    ids, faces = _kid(add, me=3, known=12, some=2, none=3)
    periods.save(conn, "Little kid", "2022-05-01", "2022-12-31")
    for cover, pics, more in _kid_walls(conn, periods.pool(conn, faces=faces)):
        assert cover in ids["me"] and {cover, *pics[:2]} == set(ids["me"]) and set(pics[2:4]) == set(ids["some"])
        assert set(pics[4:]) | set(more[:1]) == set(ids["none"]) and len(more) == 3 and set(more[1:]) <= set(ids["known"])


def test_a_childhood_without_any_photo_of_the_user(lib):
    conn, add = lib
    ids, faces = _kid(add, known=12, some=3, none=3)
    add("2023-02-01 10:00:00")  # a later one, so that it is known what they look like
    faces["L:\\19.jpg"] = "me"
    periods.save(conn, "Little kid", "2022-05-01", "2022-12-31")
    for cover, pics, more in _kid_walls(conn, periods.pool(conn, faces=faces)):
        assert cover in ids["some"] and {cover, *pics[:5]} == {*ids["some"], *ids["none"]} and {*pics[5:], *more} <= set(ids["known"]) and len(more) == 3


def test_a_name_does_not_make_the_brothers_better_than_the_others(lib):
    """Old prints without camera data, and the AI has no opinion: only a name would lift them over the limit."""
    conn, add = lib
    mine, known, some = ([add(day(n + k), camera=None) for n in range(0, 24, 3)] for k in range(3))
    path = "L:\\{}.jpg".format
    faces = {path(i): w for w, those in (("me", mine[:3]), ("known", known), ("some", some)) for i in those}
    periods.save(conn, "Little kid", "2022-05-01", "2022-12-31")
    got = {i for cover, pics, _ in _kid_walls(conn, periods.pool(conn, faces=faces)) for i in (cover, *pics)}
    assert got >= set(mine[:3]) and not got & set(known)


def test_bad_pictures_do_not_fill_up_but_those_of_the_user_all_count(lib):
    conn, add = lib
    mine, dull = [add(day(n), tile=.5) for n in range(3)], [add(day(n), tile=.03) for n in range(5, 15)]
    faces = {f"L:\\{i}.jpg": "me" for i in mine}
    periods.save(conn, "Little kid", "2022-05-01", "2022-12-31")
    assert {(frozenset((c, *pics)), *more) for c, pics, more in _kid_walls(conn, periods.pool(conn, faces=faces))} == {(frozenset(mine),)}
    faces |= {f"L:\\{i}.jpg": "me" for i in dull[:4]}
    assert all({c, *pics} == {*mine, *dull[:4]} for c, pics, _ in _kid_walls(conn, periods.pool(conn, faces=faces)))


def test_prints_of_which_only_the_day_is_known_are_not_one_moment(lib):
    conn, add = lib
    mine = [add("2022-07-15 00:00:00", camera=None) for _ in range(8)]  # "2022-07-15 (1).jpg" and so on
    other = [add(day(n)) for n in range(20)]
    faces = {f"L:\\{i}.jpg": "me" if i in mine else "known" for i in mine + other}
    periods.save(conn, "Little kid", "2022-05-01", "2022-12-31")
    pool = periods.pool(conn, faces=faces)
    assert all({c, *pics, *more} == set(mine) for c, pics, more in _kid_walls(conn, pool))
    assert all(len({c, *pics} & set(mine)) <= 1 for c, pics, _ in _kid_walls(conn, pool, own=None))  # other times as before
    burst = [add(f"2023-02-01 10:0{n}:00") for n in range(4)]
    periods.save(conn, "Little kid", "2023-01-01", "2023-12-31", period_id=1)
    pool = periods.pool(conn, faces=faces | {f"L:\\{i}.jpg": "me" for i in burst})
    assert all(c in burst and pics == [] for c, pics, _ in _kid_walls(conn, pool))  # with a real time they still are


def test_a_fixed_cover_stays_also_without_the_user(lib):
    conn, add = lib
    ids, faces = _kid(add, me=10, known=5)
    pid = periods.save(conn, "Little kid", "2022-05-01", "2022-12-31")
    periods.set_cover(conn, pid, ids["known"][0])
    for cover, pics, more in _kid_walls(conn, periods.pool(conn, faces=faces)):
        assert cover == ids["known"][0] and {*pics, *more} <= set(ids["me"]) and len(pics) == 6


def test_without_a_me_childhood_is_like_any_other_time(lib):
    conn, add = lib
    ids, faces = _kid(add, known=10, some=10, none=10)
    periods.save(conn, "Little kid", "2022-05-01", "2022-12-31")
    pool = periods.pool(conn, faces=faces)
    for seed in range(20):
        random.seed(seed)
        strict = _kid_walls(conn, pool, 1)
        random.seed(seed)
        assert strict == _kid_walls(conn, pool, 1, own=None)


def test_elsewhere_photos_of_the_user_only_come_up_more_often(lib):
    conn, add = lib
    ids, faces = _kid(add, me=20, known=20, none=20)
    periods.save(conn, "University", "2022-05-01", "2022-12-31")
    pool, n = periods.pool(conn, faces=faces), collections.Counter()
    for cover, pics, _ in _kid_walls(conn, pool, 300, own=lambda p: False):
        n.update(faces[f"L:\\{i}.jpg"] for i in (cover, *pics))
    assert n["me"] > 1.2 * n["known"] > 0 and n["none"] > 300
    a, b = ids["me"][0], ids["known"][0]
    day_ = collections.Counter(pool.pick([a, b]) for _ in range(600))  # on this day
    assert day_[a] > day_[b] > 100


def test_life_shows_the_user_as_a_child_as_soon_as_it_is_known_who_they_are(site, monkeypatch):  # noqa: F811
    ask, app, conn, _ = site
    row = dict(conn.execute("SELECT * FROM files WHERE name='a.jpg'").fetchone())
    conn.execute("DELETE FROM files")
    for i in range(1, 25):
        row.update(id=i, path=f"{row['root']}\\k{i}.jpg", rel=f"k{i}.jpg", name=f"k{i}.jpg", size=1000 + i, camera="Cam", date_src="exif",
                   date_taken=f"{1999 if i <= 12 else 2012}-07-{i:02} 10:00:00")
        conn.execute(f"INSERT INTO files({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
    childhood.set_birth(conn, "1994-03-01")
    kid, grown = periods.save(conn, "Little kid", "1998-01-01", "2000-12-31"), periods.save(conn, "High school", "2008-06-01", "2013-06-30")
    ai = store.connect()
    who = {n: ai.execute("INSERT INTO person(name) VALUES (?)", (n,)).lastrowid for n in ("Sam", "Alex")}
    for i in range(1, 25):
        ai.execute("INSERT INTO seen(path,hash) VALUES (?,?)", (f"{row['root']}\\k{i}.jpg", f"h{i}"))
        ai.execute("INSERT INTO photo(hash,path) VALUES (?,?)", (f"h{i}", f"k{i}.jpg"))
        ai.execute("INSERT INTO face(hash,emb,person_id) VALUES (?,x'00',?)", (f"h{i}", who["Sam" if 0 < i % 12 < 5 else "Alex"]))
    ai.commit()
    monkeypatch.setattr(app, "LOOK_AGAIN", 0)

    def life(pid):
        p = next(p for p in ask("/api/periods")[1]["periods"] if p["id"] == pid)
        return p, {p["cover"], *(x["id"] for x in p["pics"] + p["spare"])}
    assert len(life(kid)[1]) == 10
    family.set_me(ai, who["Sam"])
    life(kid)
    app.odd["thread"].join(10)
    sam = {1, 2, 3, 4}
    p, got = life(kid)
    assert got == sam and p["count"] == 12 and len(life(grown)[1]) == 10
    w = ask(f"/api/wall?id={kid}&not=1,2,3")[1]
    assert {w["cover"], *(x["id"] for x in w["pics"])} == sam
    v = next(x["v"] for x in [{"id": w["cover"], "v": w["v"]}, *w["pics"]] if x["id"] == 1)
    r = ask("/api/wall_hide", "POST", {"period": kid, "file": 1, "v": v, "shown": [2, 3, 4]})[1]
    assert len(r["spare"]) == 3 and not {x["id"] for x in r["spare"]} & sam  # only three are left, so others may come in


def test_a_chapter_before_there_is_any_photo_with_a_date(lib):
    conn, add = lib
    periods.save(conn, "Kid", "1998-01-01", "2000-12-31")
    shown = lambda p: [(x["name"], x["count"], x["pics"]) for x in periods.listing(conn, pool=p)]  # noqa: E731
    pool = periods.pool(conn)
    assert shown(pool) == shown(pool.now(conn)) == [("Kid", 0, [])] and periods.on_this_day(conn, pool=pool) == []
    add("1999-05-05 10:00:00")
    assert [p["count"] for p in periods.listing(conn, pool=pool.now(conn))] == [1]
