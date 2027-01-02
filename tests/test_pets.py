import math
import os
import random
import struct
import time

import pytest

from photovault.ai import pets, petsort, store
from photovault.core import lighten, marks
from tests.test_web import photo, site  # noqa: F401 - site is a fixture

DIM = 48


def unit(v):
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def blob(v):
    return struct.pack(f"<{DIM}e", *unit(v))


class World:
    """Made-up vectors: every picture is "cat" plus which cat it is plus something random (the room, the light)."""

    def __init__(self, seed=1):
        self.r = random.Random(seed)
        self.cat, self.room = self.any(), self.any()
        self.who = {"mine": self.any(.45), "other": self.any(.45), "third": self.any(.45)}

    def any(self, size=1.0):
        return [x * size for x in unit([self.r.gauss(0, 1) for _ in range(DIM)])]

    def of(self, who, noise=.5):
        return [a + b + c for a, b, c in zip(self.cat, self.who[who], self.any(noise))]


@pytest.fixture
def ai(tmp_path):
    conn = store.connect(tmp_path / "ai.db")
    yield conn
    conn.close()


def fill(conn, n=60):
    w = World()
    for who in w.who:
        for i in range(n):
            conn.execute("INSERT INTO embedding(hash, vec) VALUES (?,?)", (f"{who}{i}", blob(w.of(who))))
    for i in range(n):
        conn.execute("INSERT INTO embedding(hash, vec) VALUES (?,?)", (f"room{i}", blob([a + b for a, b in zip(w.room, w.any(.5))])))
    conn.commit()
    return w


def cats(conn):
    return {r["hash"]: .05 for r in conn.execute("SELECT hash FROM embedding WHERE hash NOT LIKE 'room%'")}


# ---------- the pets ----------
def test_add_rename_and_remove_with_a_way_back(ai):
    a = pets.add(ai, "  Mimi ", "cat")
    for bad in (("mimi", "cat"), ("", "cat"), ("Rex", "dragon")):
        with pytest.raises(ValueError):
            pets.add(ai, *bad)
    pets.edit(ai, a, "Mimi II", "other")
    assert [(p["name"], p["kind"]) for p in pets.listing(ai)] == [("Mimi II", "other")]
    pets.answer(ai, a, ["x"], True)
    pets.remove(ai, a)
    assert pets.listing(ai) == []
    with pytest.raises(LookupError):
        pets.answer(ai, a, ["y"], True)
    pets.restore(ai, a)
    assert pets.said(ai, a) == ["x"]
    pets.remove(ai, a)
    pets.add(ai, "Mimi II", "cat")
    with pytest.raises(ValueError):  # the name belongs to another one by now
        pets.restore(ai, a)


def test_answers_can_be_taken_back_but_not_over_a_newer_one(ai):
    p = pets.add(ai, "Mimi", "cat")
    first = pets.answer(ai, p, ["a", "b"], True)
    second = pets.answer(ai, p, ["b", "c"], False)
    assert second["was"] == {"b": 1, "c": None}
    assert pets.undo_answer(ai, first) == 1  # b got another answer
    assert (pets.said(ai, p), pets.said(ai, p, False)) == ([], ["b", "c"])
    pets.undo_answer(ai, second)
    assert (pets.said(ai, p), pets.said(ai, p, False)) == (["b"], [])
    assert pets.answer(ai, p, ["b"], True)["was"] == {}


# ---------- sorting ----------
def share(got, who="mine"):
    return sum(h.startswith(who) for h in got) / len(got)


def test_answers_bring_the_right_cat_to_the_front(ai):
    fill(ai)
    p = pets.add(ai, "Mimi", "cat")
    assert pets.said(ai, p) == []  # nothing is assigned by itself
    pets.answer(ai, p, ["mine0", "mine1", "mine2"], True)
    pets.answer(ai, p, ["other0", "third0"], False)
    got = pets.suggest(ai, p, limit=30, looks=cats(ai))
    assert share(got) > .7
    assert not {"mine0", "mine1", "mine2", "other0", "third0"} & set(got)
    for _ in range(2):  # what the user would say to the first page
        page = pets.suggest(ai, p, limit=12, looks=cats(ai))
        pets.answer(ai, p, [h for h in page if h.startswith("mine")], True)
        pets.answer(ai, p, [h for h in page if not h.startswith("mine")], False)
    assert share(pets.suggest(ai, p, limit=20, looks=cats(ai))) > .85
    assert pets.said(ai, p) and all(h.startswith("mine") for h in pets.said(ai, p))


def test_starts_from_a_picture_or_from_hashes(ai):
    w = fill(ai)
    p = pets.add(ai, "Mimi", "cat")
    vec = [a + b for a, b in zip(w.cat, w.who["mine"])]
    assert share(pets.suggest(ai, p, vec, 20, cats(ai))) > .85
    assert share(pets.suggest(ai, p, ["mine1", "mine2", "mine3"], 20, cats(ai))) > .7
    q = pets.add(ai, "Momo", "cat", like=vec)  # kept with the pet
    assert share(pets.suggest(ai, q, limit=20, looks=cats(ai))) > .85
    # Nobody knows which pictures show a cat: then everything is compared, and rooms still come last
    assert share(pets.suggest(ai, q, limit=20)) > .7
    with pytest.raises(ValueError):
        pets.add(ai, "Nan", "cat", like=[float("nan")] * DIM)


def test_says_how_many_look_very_much_like_it(ai):
    fill(ai)
    p = pets.add(ai, "Mimi", "cat")
    pets.answer(ai, p, ["mine0", "mine1"], True)
    assert pets._suggest(ai, p, looks=cats(ai))[1] is None  # too early to tell
    pets.answer(ai, p, [f"mine{i}" for i in range(25)], True)
    pets.answer(ai, p, [f"{w}{i}" for w in ("other", "third") for i in range(10)], False)
    got, likely, left = pets._suggest(ai, p, limit=10, looks=cats(ai))
    assert 10 <= likely <= 45 and left == 180 - 45 - 10
    assert pets._suggest(ai, p, limit=10, looks=cats(ai), skip=got)[1] == likely - 10
    pets.answer(ai, p, [f"mine{i}" for i in range(60)], True)
    assert pets._suggest(ai, p, looks=cats(ai))[1] <= 8  # only others are left


def test_first_page_is_not_ten_times_the_same_moment(ai):
    w = World()
    for i in range(20):
        ai.execute("INSERT INTO embedding(hash, vec) VALUES (?,?)", (f"burst{i}", blob([a + b for a, b in zip(w.cat, w.any(.02))])))
    for i in range(20):
        ai.execute("INSERT INTO embedding(hash, vec) VALUES (?,?)", (f"single{i}", blob(w.of("other", .8))))
    p = pets.add(ai, "Mimi", "cat")
    looks = {f"burst{i}": .1 for i in range(20)} | {f"single{i}": .05 for i in range(20)}
    got = pets.suggest(ai, p, limit=12, looks=looks)
    assert sum(h.startswith("burst") for h in got) == 1
    assert len(pets.suggest(ai, p, limit=40, looks=looks)) == 40  # but none is lost


# ---------- finding them in the library ----------
class Model:
    """Stands in for the model: knows the vector of a description."""
    status = "ready"

    def __init__(self, yes, no):
        self.yes, self.no, self.asked = unit(yes), unit(no), 0

    def __call__(self, text):
        self.asked += 1
        return self.yes if text in pets.KINDS["cat"] else self.no


@pytest.fixture
def home(site):  # noqa: F811
    """Three photos with vectors: a and b show a cat, c a room. undated.jpg was not looked at."""
    ask, app, conn, lib = site
    w, ai = World(), app.ai
    for name, v in (("a", w.of("mine")), ("b", w.of("other")), ("c", w.room)):
        path = str(lib / f"{name}.jpg")
        st = os.stat(path)
        ai.execute("INSERT INTO seen(path, size, mtime, hash) VALUES (?,?,?,?)", (path, st.st_size, st.st_mtime, f"h-{name}"))
        ai.execute("INSERT INTO embedding(hash, vec) VALUES (?,?)", (f"h-{name}", blob(v)))
    ai.commit()
    app.pet_finder.encoder = app.finder.encoder = Model(w.cat, w.room)
    ids = {r["name"][:-4]: r["id"] for r in conn.execute("SELECT id, name FROM files")}
    say = lambda p, names, yes: ask("/api/pet_say", "POST", {"id": p, "ids": [ids[n] for n in names], "yes": yes, "lib": ask("/api/timeline")[1]["version"]})
    return ask, app, conn, lib, ids, say


def more(ask, p, **how):
    for _ in range(200):
        r = ask("/api/pet_more", "POST", {"id": p, **how})[1]
        if r["state"] != "looking":
            return r
        time.sleep(.02)
    raise AssertionError("still looking")


def test_page_offers_cats_and_keeps_the_answers(home):
    ask, app, conn, _, ids, say = home
    p = ask("/api/pet_add", "POST", {"name": "Mimi", "kind": "cat"})[1]["id"]
    r = more(ask, p)
    assert {x["id"] for x in r["photos"]} == {ids["a"], ids["b"]} and r["left"] == 0
    assert [x["id"] for x in more(ask, p, skip=[ids["a"]])["photos"]] == [ids["b"]]
    asked = app.pet_finder.encoder.asked
    said = say(p, ["a"], True)[1]
    say(p, ["b"], False)
    assert more(ask, p)["photos"] == [] and app.pet_finder.encoder.asked == asked  # the model is needed only once
    got = ask(f"/api/pet?id={p}")[1]
    assert got["files"] == [ids["a"]] and got["no"] == [ids["b"]]
    row = ask("/api/pets")[1]["pets"]
    assert row[0]["name"] == "Mimi" and row[0]["photos"] == 1 and row[0]["cover"]["id"] == ids["a"]
    assert ask("/api/pet_undo", "POST", {"undo": said["undo"]})[1] == {"back": 1}
    assert ask(f"/api/pet?id={p}")[1]["files"] == []
    marks.mark(conn, [ids["a"]], hidden=True)
    assert more(ask, p)["photos"] == []  # hidden photos are not offered
    assert say(p, ["a"], "maybe")[0].status == 400 and say(999, ["a"], True)[0].status == 400


def test_without_the_model_only_what_is_known_is_compared(home):
    ask, app, _, _, ids, say = home
    app.pet_finder.encoder = type("Off", (), {"status": "off", "__call__": lambda self, text: None})()
    p = ask("/api/pet_add", "POST", {"name": "Mimi", "kind": "cat"})[1]["id"]
    assert more(ask, p)["state"] == "off"
    say(p, ["a"], True)
    r = more(ask, p)
    while r["state"] == "off":
        r = more(ask, p)
    assert [x["id"] for x in r["photos"]] == [ids["b"], ids["c"]]


def test_cover_can_be_chosen_and_taken_back(home):
    ask, _, _, _, ids, say = home
    p = ask("/api/pet_add", "POST", {"name": "Mimi", "kind": "cat"})[1]["id"]
    say(p, ["a", "b"], True)
    lib = ask("/api/timeline")[1]["version"]
    cover = lambda: ask("/api/pets")[1]["pets"][0]["cover"]["id"]
    first = cover()
    other = ({ids["a"], ids["b"]} - {first}).pop()
    was = ask("/api/pet_cover", "POST", {"id": p, "ids": [other], "lib": lib})[1]["was"]
    assert cover() == other
    ask("/api/pet_cover", "POST", {"id": p, "hash": was})
    assert cover() == first


def test_search_knows_the_name(home):
    ask, _, _, _, ids, say = home
    p = ask("/api/pet_add", "POST", {"name": "My cat", "kind": "cat"})[1]["id"]
    say(p, ["a", "undated"], True)
    r = ask("/api/search?q=my%20cat%20in%202019")[1]
    assert r["ids"] == [ids["a"]] and r["understood"][0]["kind"] == "person"
    assert set(ask("/api/search?q=My%20cat")[1]["ids"]) == {ids["a"], ids["undated"]}
    assert "My cat" in ask("/api/hints")[1]["people"]


# ---------- the same photo in other clothes ----------
def lighter(conn, lib, name, orig):
    """The file is replaced by a lighter copy, as lighten.run() leaves it."""
    path = str(lib / f"{name}.jpg")
    was = conn.execute(f"SELECT size, mtime, {marks.KEY} AS k FROM files WHERE path=?", (path,)).fetchone()
    photo(path, color=(1, 2, 3))
    os.utime(path, (1_650_000_000 + len(name),) * 2)
    st = os.stat(path)
    conn.execute("UPDATE files SET size=?, mtime=?, hash='light' WHERE path=?", (st.st_size, st.st_mtime, path))
    key = conn.execute(f"SELECT {marks.KEY} FROM files WHERE path=?", (path,)).fetchone()[0]
    conn.execute("""INSERT INTO lightened(op_id, path, key, was, size, mtime, hash, orig_size, orig_mtime, orig_hash, stage, qpath, drive, ts, state)
                    VALUES (1,?,?,?,?,?,'light',?,?,?,'s','q','d',0,'in')""", (path, key, was["k"], st.st_size, st.st_mtime, was["size"], was["mtime"], orig))
    conn.commit()


def test_answers_survive_a_lighter_copy(home):
    ask, app, conn, lib, ids, say = home
    p = ask("/api/pet_add", "POST", {"name": "Mimi", "kind": "cat"})[1]["id"]
    say(p, ["a", "undated"], True)  # the AI knows a, and never saw undated
    orig = dict(app.ai.execute("SELECT key, hash FROM pet_file").fetchall())
    key = conn.execute(f"SELECT {marks.KEY} FROM files WHERE id=?", (ids["undated"],)).fetchone()[0]
    lighter(conn, lib, "a", "h-a")
    lighter(conn, lib, "undated", orig[key])
    mine = lambda: set(ask(f"/api/pet?id={p}")[1]["files"])
    assert mine() == {ids["a"], ids["undated"]}
    lighten.link_ai(conn, app.ai)
    assert mine() == {ids["a"], ids["undated"]}
    # The AI looks at the lighter copy of the one it never saw: it has a hash of its own there
    app.ai.execute("INSERT INTO seen(path, size, mtime, hash) VALUES (?,1,1,'light')", (str(lib / "undated.jpg"),))
    app.ai.commit()
    assert mine() == {ids["a"], ids["undated"]}
    say(p, ["undated"], None)
    assert mine() == {ids["a"]}


def test_answers_survive_moving_a_file(home):
    ask, _, conn, lib, ids, say = home
    p = ask("/api/pet_add", "POST", {"name": "Mimi", "kind": "cat"})[1]["id"]
    say(p, ["a"], True)
    conn.execute("UPDATE files SET path=? WHERE id=?", (str(lib / "2019" / "a.jpg"), ids["a"]))  # the AI still knows only the old place
    conn.commit()
    assert ask(f"/api/pet?id={p}")[1]["files"] == [ids["a"]]


# ---------- added by itself ----------
def told(conn, pool, n_yes=30, n_no=20):
    """A cat with answers. Returns (pet, what is open of it, what is open of others)."""
    pet = pets.add(conn, "Mimi")
    mine, others = [h for h in pool if h.startswith("mine")], [h for h in pool if h.startswith("other")]
    pets.answer(conn, pet, mine[:n_yes], True)
    pets.answer(conn, pet, others[:n_no], False)
    return pet, mine[n_yes:], others[n_no:]


@pytest.fixture
def many(ai):
    fill(ai)
    return ai, list(cats(ai))


def test_the_sure_ones_are_added_and_few_are_asked_about(many):
    ai, pool = many
    pet, mine, others = told(ai, pool)
    assert petsort.learn(ai, pet, pool)
    added, ask, rest = (petsort.pile(ai, pet, p) for p in (petsort.MINE, petsort.ASK, petsort.OTHER))
    assert all(h.startswith("mine") for h in added) and len(added) > len(mine) * .6
    third = [h for h in pool if h.startswith("third")]
    assert len(ask) <= max(petsort.FEW, (len(pool) - 50) * petsort.SHARE) and sorted(added + ask + rest) == sorted(mine + others + third)
    assert set(pets.mine(ai, pet)) == set(added) | set(pets.said(ai, pet))


def test_the_user_has_the_last_word(many):
    ai, pool = many
    pet, *_ = told(ai, pool)
    petsort.learn(ai, pet, pool)
    wrong = petsort.pile(ai, pet, petsort.MINE)[0]
    said = pets.answer(ai, pet, [wrong], False)
    assert wrong not in pets.mine(ai, pet)  # at once, before anything is learned again
    petsort.learn(ai, pet, pool)
    assert wrong not in pets.mine(ai, pet)
    pets.undo_answer(ai, said)
    petsort.learn(ai, pet, pool)
    assert wrong in pets.mine(ai, pet) and wrong not in pets.said(ai, pet)


def test_few_answers_add_nothing(many):
    ai, pool = many
    pet, *_ = told(ai, pool, petsort.YES_NEEDED - 1)
    assert petsort.learn(ai, pet, pool) is False and pets.mine(ai, pet) == pets.said(ai, pet)


def test_learned_again_only_after_a_change(many, monkeypatch):
    ai, pool = many
    pet, mine, _ = told(ai, pool)
    calls, real = [], petsort.scores
    monkeypatch.setattr(petsort, "scores", lambda *a: calls.append(1) or real(*a))
    for _ in range(3):
        assert petsort.learn(ai, pet, pool)
    pets.answer(ai, pet, mine[:1], True)
    petsort.learn(ai, pet, pool)
    petsort.learn(ai, pet, pool[:-1])
    assert len(calls) == 3


def test_the_same_moment_as_a_no_is_not_added(many):
    ai, pool = many
    pet, mine, _ = told(ai, pool)
    vec = ai.execute("SELECT vec FROM embedding WHERE hash=?", (mine[0],)).fetchone()["vec"]
    ai.execute("INSERT INTO embedding(hash, vec) VALUES ('twin',?)", (vec,))
    pets.answer(ai, pet, ["twin"], False)
    petsort.learn(ai, pet, pool)
    assert mine[0] in petsort.pile(ai, pet, petsort.OTHER)
