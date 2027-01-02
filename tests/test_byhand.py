"""Faces marked by hand. All made up: pictures of one colour and invented names."""
import io
import os
import sys

import numpy as np
import pytest
from PIL import Image

from photovault.ai import byhand, learn, moved, paths, people, sides, store, sure
from photovault.core import scanner

from .test_ai import run_index, sandbox  # noqa: F401
from .test_moved import _lighter, env  # noqa: F401
from .test_side import conn, face, groups, near, person  # noqa: F401
from .test_web import site  # noqa: F401

AT = [.25, .25, .5, .5]


def blank(c, photo, who=None, **kw):
    """A mark the models can make nothing of."""
    i = face(c, photo, near(0), person=who, manual=int(who is not None), **kw)
    c.execute("UPDATE face SET marked=2, side=-1, emb=? WHERE id=?", (byhand.NO_VECTOR, i))
    c.commit()
    return i


@pytest.fixture
def page(site, tmp_path, monkeypatch):  # noqa: F811
    """a.jpg was searched for faces and none was found."""
    monkeypatch.setattr(paths, "FACE_CROPS", tmp_path / "crops")
    monkeypatch.setattr(paths, "VENV_PY", tmp_path / "no python")
    ask, app, lib_db, lib = site
    ai = store.connect()
    r = lib_db.execute("SELECT * FROM files WHERE name='a.jpg'").fetchone()
    ai.execute("INSERT INTO seen VALUES (?,?,?,'ha')", (r["path"], r["size"], r["mtime"]))
    ai.execute("INSERT INTO photo(hash, path) VALUES ('ha', ?)", (r["path"],))
    ai.commit()
    version = ask("/api/timeline")[1]["version"]

    def post(route, **b):
        got, d = ask(f"/api/{route}", "POST", b)
        assert got.status == 200, d
        return d

    def mark(at=AT, i=r["id"]):
        return ask("/api/mark_face", "POST", {"ids": [i], "lib": version, "at": at})
    yield ask, post, mark, ai, r
    ai.close()


def test_mark_name_undo_and_remove(page):
    ask, post, mark, ai, r = page
    here = lambda: ask(f"/api/item?id={r['id']}")[1]
    assert here()["faces"] == []
    f = mark()[1]["face"]
    assert f["new"] and here()["faces"] == [] and ask("/api/people")[1]["faces"] == 0  # not before it has a name
    got, crop = ask(f"/face/{f['id']}")
    assert got.status == 200 and Image.open(io.BytesIO(crop)).size[0] > 10
    named = post("this_is", face=f["id"], name="Ada")
    assert named["faces"] == 1 and [(x["id"], x["name"], x["marked"]) for x in here()["faces"]] == [(f["id"], "Ada", True)]
    assert here()["people"] == [{"id": named["person"], "name": "Ada"}]
    assert ask(f"/api/person?id={named['person']}")[1]["files"] == [r["id"]]
    assert ask("/api/search?q=Ada")[1]["ids"] == [r["id"]]
    assert [(p["name"], p["face"]) for p in ask("/api/people")[1]["people"]] == [("Ada", f["id"])]

    post("people_undo", n=named["undo"])
    assert here()["faces"] == [] and not ai.execute("SELECT 1 FROM person").fetchone()
    named = post("this_is", face=f["id"], name="Ada")
    gone = post("unmark_face", face=f["id"])
    assert here()["faces"] == [] and ask(f"/api/person?id={named['person']}")[1]["files"] == []
    post("people_undo", n=gone["undo"])
    assert [x["name"] for x in here()["faces"]] == ["Ada"]
    assert mark()[1]["face"] == here()["faces"][0]  # the same spot again is the same face
    assert mark([.6, .6, .9, .9])[1]["face"]["id"] > f["id"]


def test_rename_join_label_hide(page):
    ask, post, mark, ai, r = page
    i = mark()[1]["face"]["id"]
    ada = post("this_is", face=i, name="Ada")["person"]
    other = post("this_is", face=mark([.6, .6, .9, .9])[1]["face"]["id"], name="Bo")["person"]
    join = post("person_join", id=other, into=ada, sure=True)
    who = lambda: [(f["name"], f["kind"], f["hidden"]) for f in ask(f"/api/item?id={r['id']}")[1]["faces"]]
    assert who() == [("Ada", "", False)] * 2
    post("people_undo", n=join["undo"])
    assert who() == [("Ada", "", False), ("Bo", "", False)]
    post("rename_person", id=ada, name="Adele")
    post("this_is", face=i, label="stranger")
    assert who()[0][1] == "stranger"
    post("unmark_face", face=i)
    assert not ai.execute("SELECT 1 FROM person WHERE kind<>''").fetchone()  # an empty label is nobody
    post("this_is", face=mark()[1]["face"]["id"], hide=True)
    assert who()[0] == (None, "", True)


@pytest.mark.parametrize("at", [None, [], [0, 0, 1], [0, 0, 1, "x"], [0, 0, 1, float("nan")], [.5, .5, .5, .5], [.5, .5, .4, .4], [2, 2, 3, 3]])
def test_no_square(page, at):
    got, d = page[2](at)
    assert got.status in (400, 404) and d["error"] and not page[3].execute("SELECT 1 FROM face").fetchone()


def test_not_searched_or_changed_since(page):
    ask, post, mark, ai, r = page
    assert post("this_is", face=mark()[1]["face"]["id"], name="Ada")
    ai.execute("UPDATE seen SET size=size+1")
    ai.commit()
    assert "changed" in mark()[1]["error"]
    ai.execute("DELETE FROM seen")
    ai.commit()
    assert "not searched" in mark()[1]["error"]


def test_only_marks_can_be_removed(conn):  # noqa: F811
    i = face(conn, "p", near(0))
    conn.commit()
    with pytest.raises(ValueError):
        byhand.remove(conn, i)


def test_a_turned_photo_is_cut_out_upright(tmp_path, conn):  # noqa: F811
    img = Image.new("RGB", (200, 100), "blue")
    img.paste("red", (0, 80, 20, 100))  # turned clockwise, this corner is at the top left
    ex = Image.Exif()
    ex[0x0112] = 6
    img.save(tmp_path / "t.png", exif=ex)
    st = os.stat(tmp_path / "t.png")
    conn.execute("INSERT INTO seen VALUES (?,?,?,'t')", (str(tmp_path / "t.png"), st.st_size, st.st_mtime))
    conn.commit()
    i = byhand.add(conn, str(tmp_path / "t.png"), st.st_size, st.st_mtime, [0, 0, .2, .1])["id"]
    red, _, blue = np.asarray(Image.open(paths.FACE_CROPS / f"{i}.jpg"))[5, 5]
    assert red > 200 and blue < 60


# ---------- without a vector ----------
def test_it_is_never_compared_with_anything(conn):  # noqa: F811
    ada = person(conn, "Ada")
    for n in range(5):
        face(conn, f"f{n}", near(0), side=1)
    mark = blank(conn, "m", ada)
    loose = blank(conn, "loose")
    assert set(people._load_faces(conn, "1")[0]).isdisjoint({mark, loose})
    assert people.recluster(conn) == 1 and groups(conn)[loose] in (None, -1)
    assert people.assign_known(conn) == 0  # Ada is only known from the mark
    assert people.this_is(conn, mark, "Ada")["more"] == 0
    assert not sure.World(conn).hand.any() and learn.named_by_hand(conn) == 0
    assert sides.waiting(conn) == [] and learn._others(conn, {loose: None}) == {}
    conn.execute("UPDATE face SET side=NULL WHERE id=?", (mark,))
    Image.new("RGB", (90, 90)).save(paths.FACE_CROPS / f"{mark}.jpg")
    assert sides.fill(conn, faces=object()) == 0  # its picture alone says nothing, byhand.fill() looks at the photo


def test_learning_does_not_forget_somebody_known_only_from_a_mark(conn):  # noqa: F811
    ada, bo = person(conn, "Ada"), person(conn, "Bo")
    found = face(conn, "x", near(0), side=1, person=ada)
    face(conn, "y", near(1), side=1, person=bo, manual=1)
    blank(conn, "m", ada)
    with conn:
        learn.ready(conn)
    then = [conn.execute(q).fetchall() for q in ("SELECT id, name FROM person", "SELECT id, person_id FROM face")]
    learn._save(conn, {"limits": {"sure": .5, "maybe": .3, "found": 0}, "then": then, "found": [[found], [learn.NOBODY], [.1]], "alike": [], "unlikely": []})
    assert conn.execute("SELECT person_id FROM face WHERE id=?", (found,)).fetchone()[0] == ada


# ---------- with one ----------
class Detector:
    def __init__(self, *boxes):
        self.boxes = boxes  # as parts of what it gets to see

    def detect(self, rgb):
        h, w = rgb.shape[:2]
        return [(np.array(b) * [w, h, w, h], .9, np.float32([[4, 4], [8, 4], [6, 6], [4, 8], [8, 8]])) for b in self.boxes]

    def embed(self, rgb, points):
        return np.full(512, 1 / np.sqrt(512), np.float32)


@pytest.mark.parametrize("boxes, size, good", [
    ([(.3, .3, .7, .7)], 1000, True), ([], 1000, False),
    ([(.3, .3, .7, .7)], 100, False),  # too few pixels
    ([(.0, .0, .2, .2)], 1000, False),  # somebody next to it
    ([(.3, .3, .5, .6), (.5, .3, .7, .6)], 1000, False),  # two in one square
    ([(.0, .0, .2, .2), (.3, .3, .7, .7)], 1000, True)])
def test_when_the_models_see_the_face_too(boxes, size, good):
    vec, side = byhand.look(Detector(*boxes), Image.new("RGB", (size, size)), AT)
    assert (vec is not None and len(vec) == 2048 and side > 0) if good else (vec, side) == (None, sides.NOT_FOUND)


def test_a_mark_with_a_vector_is_a_face_like_any_other(conn):  # noqa: F811
    like = face(conn, "f", np.ones(512), side=1)
    mark = blank(conn, "m", person(conn, "Ada"))
    byhand.keep(conn, mark, np.full(512, .1, np.float32).tobytes(), .9)
    assert learn.named_by_hand(conn) == 1 and people.this_is(conn, mark, "Ada")["more"] == 1
    assert conn.execute("SELECT person_id FROM face WHERE id=?", (like,)).fetchone()[0]
    byhand.keep(conn, mark, None, -1)  # only once
    assert conn.execute("SELECT marked, side FROM face WHERE id=?", (mark,)).fetchone()[:] == (1, .9)


# ---------- it stays ----------
def test_another_ai_run(sandbox, capsys, monkeypatch):  # noqa: F811
    run_index(capsys)
    ai = store.connect()
    p = str(sandbox / "A" / "green.jpg")
    s = ai.execute("SELECT * FROM seen WHERE path=?", (p,)).fetchone()
    ai.execute("DELETE FROM face")
    ai.commit()
    i = byhand.add(ai, p, s["size"], s["mtime"], AT)["id"]
    people.this_is(ai, i, "Ada")
    assert ai.execute("SELECT side FROM face WHERE id=?", (i,)).fetchone()[0] is None
    monkeypatch.setattr(sys.modules["photovault.ai.models"], "Faces", lambda *a, **k: Detector())
    run_index(capsys)  # it was not looked at yet: now it is
    assert ai.execute("SELECT side FROM face WHERE id=?", (i,)).fetchone()[0] is not None
    people.recluster(ai)
    (sandbox / "A" / "green.jpg").rename(sandbox / "other.jpg")
    run_index(capsys)
    assert [f["name"] for f in people.faces_in(ai, str(sandbox / "other.jpg"))] == ["Ada"]
    assert ai.execute("SELECT COUNT(*) FROM face").fetchone()[0] == 1
    ai.close()


def test_a_lighter_copy_and_a_move(env):  # noqa: F811
    a = env.add("a.jpg")
    with env.ai:
        i = env.ai.execute("INSERT INTO face(hash, x1, y1, x2, y2, score, emb, rejected, marked) VALUES ('h1', 0, 0, 1, 1, 0, ?, 1, 2)", (byhand.NO_VECTOR,)).lastrowid
    people.this_is(env.ai, i, "Ada")
    _lighter(env, a)
    moved.Follower().catch_up()
    assert env.who("a.jpg") == ["Ada"]
    env.organize((a, "b.jpg"))
    scanner.scan(env.s, conn=env.conn)
    moved.Follower().catch_up()
    assert env.who("b.jpg") == ["Ada"]
