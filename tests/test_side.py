"""Faces seen from the side: all made up."""
import sqlite3
import sys
import threading
import types

import numpy as np
import pytest
from PIL import Image

from photovault.ai import indexer, learn, paths, people, sides, store

FRONT = [[40, 40], [80, 40], [60, 60], [45, 80], [75, 80]]
RNG = np.random.default_rng(1)
SIDE = [[40, 40], [52, 40], [20, 60], [42, 80], [50, 80]]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "FACE_CROPS", tmp_path / "crops")
    paths.FACE_CROPS.mkdir()
    c = store.connect(tmp_path / "ai.db")
    yield c
    assert not c.in_transaction
    c.close()


def face(c, photo, v, side=None, person=None, manual=0, cluster=-1, date="2024-03-02 10:00:00", size=.3):
    c.execute("INSERT OR IGNORE INTO photo(hash, path, date_taken, width, height) VALUES (?,?,?,1000,1000)", (photo, photo + ".jpg", date))
    c.execute("INSERT OR IGNORE INTO seen(path, size, mtime, hash) VALUES (?,1,1,?)", (photo + ".jpg", photo))
    v = np.asarray(v, np.float32)
    return c.execute("INSERT INTO face(hash, x1, y1, x2, y2, score, emb, cluster, person_id, manual, side) VALUES (?,.1,.1,?,?,.9,?,?,?,?,?)",
                     (photo, .1 + size, .1 + size, store.vec_to_blob(v / np.linalg.norm(v), np.float32), cluster, person, manual, side)).lastrowid


def person(c, name):
    return c.execute("INSERT INTO person(name) VALUES (?)", (name,)).lastrowid


def near(k, far=.3):
    v = RNG.normal(size=32) * far / np.sqrt(32)
    v[k] += 1
    return v


def groups(c):
    return dict(c.execute("SELECT id, cluster FROM face").fetchall())


def test_the_number():
    assert sides.number(FRONT) == 1 and sides.number(SIDE) < .5


def test_an_existing_database_gets_the_column(tmp_path):
    c = sqlite3.connect(tmp_path / "ai.db")
    c.executescript(store.SCHEMA)
    c.execute("INSERT INTO face(hash, emb) VALUES ('a', x'00')")
    c.commit()
    new = store.connect(tmp_path / "ai.db")
    assert new.execute("SELECT side FROM face").fetchone()[0] is None
    c.execute("INSERT INTO face(hash, emb) VALUES ('b', x'00')")  # an older version that is still open
    c.commit()
    assert new.execute("SELECT COUNT(*) FROM face WHERE side IS NULL").fetchone()[0] == 2
    store.connect(tmp_path / "ai.db").close()
    c.close()
    new.close()


class Detector:
    """Finds what the colour of the crop says: red from the front, green from the side, blue nothing."""
    DET = 0

    def __init__(self, *a, then=lambda: None, **k):
        self.seen, self.then = [], then

    def detect(self, rgb):
        h, w = rgb.shape[:2]
        colour = int(rgb[h // 2, w // 2].argmax())
        self.seen.append((self.DET, colour))
        self.then()
        mid = (w / 3, h / 3, w * 2 / 3, h * 2 / 3)
        far = ((0, 0, w / 10, h / 10), .99, np.float32(FRONT))  # somebody else at the edge
        return [far] if colour == 2 else [far, (mid, .5, np.float32([FRONT, SIDE][colour]))]


def crop(i, colour):
    Image.new("RGB", (90, 90), [(200, 0, 0), (0, 200, 0), (0, 0, 200)][colour]).save(paths.FACE_CROPS / f"{i}.jpg")


def test_filling_in_from_the_crops(conn):
    ben = person(conn, "Ben")
    named, alone, grouped, blank, gone = (face(conn, p, near(0), person=ben if p == "a" else None, manual=int(p == "a"), cluster=7 if p == "c" else -1) for p in "abcde")
    conn.commit()
    for i, colour in ((named, 1), (alone, 0), (grouped, 1), (blank, 2)):
        crop(i, colour)
    d = Detector()
    assert sides.fill(conn, faces=d, limit=1) == 1 and d.seen == [(160, 1)]  # those in groups first
    assert groups(conn)[grouped] == -1
    assert sides.fill(conn, faces=d) == 3
    got = dict(conn.execute("SELECT id, side FROM face").fetchall())
    assert got[alone] == 1 and got[named] == got[grouped] < .5 and got[blank] == sides.NOT_FOUND and got[gone] is None
    assert [c for _, c in d.seen].index(0) < [c for _, c in d.seen].index(1, 1)  # unnamed ones before named ones
    assert conn.execute("SELECT person_id, manual FROM face WHERE id=?", (named,)).fetchone()[:] == (ben, 1)
    assert sides.fill(conn, faces=d) == 0


def test_it_can_be_stopped_and_locks_nobody_out(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(sides, "BATCH", 2)
    for k in range(7):
        crop(face(conn, f"p{k}", near(0)), 0)
    conn.commit()
    other, stop = sqlite3.connect(tmp_path / "ai.db", timeout=0), threading.Event()

    def meanwhile():  # somebody is naming people while the model works
        other.execute("UPDATE face SET score=score+1")
        other.commit()
        if len(d.seen) == 5:
            stop.set()
    d = Detector(then=meanwhile)
    assert sides.fill(conn, stop, faces=d) == 5
    assert conn.execute("SELECT COUNT(*) FROM face WHERE side IS NULL").fetchone()[0] == 2
    assert sides.fill(conn, faces=Detector()) == 2
    other.close()


def test_indexing_stores_it_and_looks_at_older_faces(tmp_path, monkeypatch, capsys):
    for k in ("AI_DB", "THUMBS", "FACE_CROPS"):
        monkeypatch.setattr(paths, k, tmp_path / "ai" / k)
    fake = types.ModuleType("photovault.ai.models")

    class Model(Detector):
        def detect(self, rgb):
            return [((2, 2, rgb.shape[1] - 2, rgb.shape[0] - 2), .9, np.float32(SIDE))] if not self.DET else super().detect(rgb)

        def embed(self, rgb, points):
            return near(0)

    class Pictures:
        def __init__(self, *a):
            pass

        def prep(self, img):
            return np.ones(4, np.float32)

        def encode_images(self, x):
            return x
    fake.Faces, fake.SigLIP = Model, Pictures
    monkeypatch.setitem(sys.modules, "photovault.ai.models", fake)
    p = tmp_path / "a.png"
    Image.new("RGB", (200, 200), (200, 0, 0)).save(p)
    monkeypatch.setattr(indexer, "list_photos", lambda: [(str(p), p.stat().st_size, p.stat().st_mtime)])
    indexer.run(workers=1)
    c = store.connect()
    assert c.execute("SELECT side FROM face").fetchone()[0] < .5
    c.execute("UPDATE face SET side=NULL")
    c.commit()
    indexer.run(workers=1)  # nothing new, but this one is from an older version
    assert c.execute("SELECT side FROM face").fetchone()[0] == 1  # the crop is red
    assert '"sides", "faces": 1' in capsys.readouterr().out
    c.close()


def test_groups_are_made_of_faces_from_the_front(conn):
    ben = person(conn, "Ben")
    front = [face(conn, f"f{k}", near(0), .9) for k in range(5)]
    new = [face(conn, f"n{k}", near(0)) for k in range(2)]  # not looked at yet
    side = [face(conn, f"s{k}", near(1), .2, cluster=3) for k in range(6)] + [face(conn, f"t{k}", near(0), sides.NOT_FOUND, cluster=3) for k in range(2)]
    hand = face(conn, "h", near(1), .2, ben, 1, cluster=3)
    conn.commit()
    assert people.recluster(conn) == 1
    g = groups(conn)
    assert len({g[i] for i in front + new}) == 1 and g[front[0]] >= 0 and {g[i] for i in side} == {-1} and g[hand] == 3
    assert conn.execute("SELECT person_id FROM face WHERE id=?", (hand,)).fetchone()[0] == ben


def test_a_split_stays_when_they_are_grouped_again(conn):
    a = [face(conn, f"a{k}", near(0), .9, cluster=1) for k in range(8)]
    face(conn, "s", near(0), .2, cluster=1)
    conn.commit()
    people.split_group(conn, 1, a[:4])
    people.recluster(conn)
    g = groups(conn)
    assert len({g[i] for i in a[:4]}) == len({g[i] for i in a[4:]}) == 1 and g[a[0]] != g[a[7]]


def test_who_was_there_is_suggested(conn):
    who = [person(conn, n) for n in ("Ada", "Ben", "Cleo", "Dora", "Emil", "Finn")]
    for k, p in enumerate(who):  # everybody on another day
        for j in range(3):
            face(conn, f"{k}{j}", near(k), .9, p, 1, date=f"2023-0{k + 1}-11 10:00:00")
    look = near(0) + near(1) * .9 + near(2) * .8  # the face alone says Ada, Ben or Cleo
    face(conn, "x", look, .2)
    x = conn.execute("SELECT MAX(id) FROM face").fetchone()[0]
    conn.commit()
    names = lambda: [e["name"] for e in learn._others(conn, {x: None})[x]]  # noqa: E731
    assert set(names()) == {"Ada", "Ben", "Cleo"}
    for j in range(6):
        face(conn, f"d{j}", near(3), .9, who[3], 1, date="2024-03-02 10:20:00")
    face(conn, "x", near(0), .9, who[0], 1)  # Ada is in that photo already
    conn.commit()
    assert learn.around(conn, {"x"}) == {"x": {who[3]: (6, 6)}}
    assert "Dora" in names() and "Ada" not in names()


def test_what_is_asked_and_in_which_order(conn):
    ben = person(conn, "Ben")
    face(conn, "b", near(0), .9, ben, 1, date="2024-05-05 12:00:00")
    small = face(conn, "small", near(1), .2, size=.03)
    large = face(conn, "large", near(1), .2)
    known = face(conn, "known", near(1), sides.NOT_FOUND, date="2024-05-05 12:30:00")
    crowd = [face(conn, "crowd", near(k), .2) for k in range(1, 7)]
    front, grouped, later, asked = face(conn, "f", near(1), .9), face(conn, "g", near(1), .2, cluster=4), face(conn, "l", near(1), .2), face(conn, "q", near(0), .2)
    learn.ready(conn)
    conn.execute("INSERT INTO question VALUES (?,?,.3)", (asked, ben))
    conn.commit()
    people.ask_later(conn, face=later)
    w = sides.waiting(conn)
    assert w[:2] == [known, large] and w[-1] == small and set(w) == {small, large, known, *crowd} and front not in w and grouped not in w
    assert large not in sides.waiting(conn, {"small.jpg", "known.jpg"})
    assert [q["face"] for q in sides.questions(conn, limit=2)] == [known, large]
    learn.answer(conn, asked, ben, False)  # not Ben, so who is it?
    assert asked in sides.waiting(conn)
    people.this_is(conn, large, kind="unclear")
    assert large not in sides.waiting(conn)


def test_a_face_from_the_side_brings_no_others_along(conn):
    one, two = face(conn, "1", near(0), .2), face(conn, "2", near(0), .2)
    front, blank = face(conn, "3", near(0), .9), face(conn, "4", near(0), sides.NOT_FOUND)
    conn.commit()
    r = people.this_is(conn, one, "Ben")
    own = dict(conn.execute("SELECT id, person_id FROM face").fetchall())
    assert r["more"] == 1 and own[front] == own[one] == r["person"] and own[two] is own[blank] is None
    assert people.this_is(conn, blank, "Cleo")["more"] == 0


def test_no_name_by_itself_without_eyes_nose_and_mouth(conn):
    for k in range(8):
        p = person(conn, f"Person {chr(65 + k)}")
        for j in range(40):
            face(conn, f"{k}-{j}", near(k, .6), .9, p, 1, date=f"2024-01-{j % 28 + 1:02} 10:00:00")
    clear, blank = face(conn, "c", near(2), .2), face(conn, "b", near(2), sides.NOT_FOUND)
    conn.commit()
    learn.learn(conn)
    own = dict(conn.execute("SELECT id, person_id FROM face").fetchall())
    assert own[clear] is not None and own[blank] is None
    assert [q["face"] for q in learn.questions(conn)] == [blank] and sides.waiting(conn) == []  # a likely one is asked about with the name
