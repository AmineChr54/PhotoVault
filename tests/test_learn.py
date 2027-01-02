"""Learning from faces named by hand. All made up: everybody is a direction, and everybody changes in the same few ways."""
import numpy as np
import pytest

from photovault.ai import eras, family, learn, people, sides, store

PEOPLE, DIM = 8, 64


def unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


class World:
    def __init__(self, conn):
        self.conn, self.rng, self.n = conn, np.random.default_rng(5), 0
        self.who = [self.rng.normal(size=DIM) for _ in range(PEOPLE + 2)]
        self.ways = self.rng.normal(size=(4, DIM))  # light, age and so on: big differences that say nothing about who it is

    def look(self, k):
        return unit(self.who[k] + self.rng.normal(size=4) @ self.ways * .9 + self.rng.normal(size=DIM) * .35)

    def face(self, v, person=None, manual=0, photo=None, cluster=-1, day=None):
        self.n += 1
        photo = photo or f"h{self.n}"
        self.conn.execute("INSERT OR IGNORE INTO photo(hash, path, date_taken) VALUES (?,?,?)", (photo, photo + ".jpg", f"{day or '2024-01-%02d' % (self.n % 28 + 1)} 10:00:00"))
        self.conn.execute("INSERT OR IGNORE INTO seen(path, size, mtime, hash) VALUES (?,1,1,?)", (photo + ".jpg", photo))
        return self.conn.execute("INSERT INTO face(hash, score, emb, cluster, person_id, manual) VALUES (?,.9,?,?,?,?)",
                                 (photo, store.vec_to_blob(v, np.float32), cluster, person, manual)).lastrowid

    def owner(self, face):
        return self.conn.execute("SELECT person_id FROM face WHERE id=?", (face,)).fetchone()[0]


@pytest.fixture
def world(tmp_path):
    c = store.connect(tmp_path / "ai.db")
    w = World(c)
    w.ids = [c.execute("INSERT INTO person(name) VALUES (?)", (f"Person {chr(65 + k)}",)).lastrowid for k in range(PEOPLE)]
    w.named = [w.face(w.look(k), pid, 1) for k, pid in enumerate(w.ids) for _ in range(40)]
    c.commit()
    yield w
    assert not c.in_transaction
    c.close()


def blurry(w, k):
    return unit(w.look(k) + unit(w.rng.normal(size=DIM)) * .8)


def test_too_little_to_learn_from(tmp_path):
    c = store.connect(tmp_path / "ai.db")
    assert learn.learn(c) is None and learn.assign(c) == 0 and learn.questions(c) == [] and learn.same(c) == [] and learn.state(c) == {}
    c.close()


def test_it_learns_who_is_who(world):
    new = [(world.face(world.look(k)), pid) for k, pid in enumerate(world.ids) for _ in range(20)]
    strange = [world.face(world.look(PEOPLE)) for _ in range(20)]
    world.conn.commit()
    old = people.assign_known(world.conn)
    fixed = sum(world.owner(f) == p for f, p in new)
    world.conn.execute("UPDATE face SET person_id=NULL WHERE manual=0")
    world.conn.commit()
    r = learn.learn(world.conn)
    good, bad = sum(world.owner(f) == p for f, p in new), sum(world.owner(f) not in (None, p) for f, p in new) + sum(world.owner(f) is not None for f in strange)
    assert good >= fixed * .9 and bad <= 6 and good >= 110 and old, (old, fixed, good, bad, r)
    assert r["found"] >= 70 and learn.state(world.conn)["faces"] == learn.named_by_hand(world.conn)
    again = learn.learn(world.conn)
    assert (again["named"], again["forgotten"]) == (0, 0)  # the same answers, the same result


def test_a_newer_way_of_learning_starts_over(world):
    c = world.conn
    assert learn.behind(c) == learn.named_by_hand(c) >= 20 and learn.learn(c) and learn.behind(c) == 0
    with c:
        c.execute("UPDATE meta SET value=json_set(value, '$.version', 0) WHERE key='learned'")
    assert learn.behind(c) == learn.named_by_hand(c)  # the page learns again by itself from 20 on


def test_named_by_hand_is_never_changed(world):
    odd = world.face(world.look(1), world.ids[0], 1)  # looks like somebody else, but the user said so
    hidden = world.face(world.look(2), world.ids[2], 1)
    people.set_hidden(world.conn, world.ids[2], True)
    before = dict(world.conn.execute("SELECT id, person_id FROM face WHERE manual=1").fetchall())
    learn.learn(world.conn)
    assert before == dict(world.conn.execute("SELECT id, person_id FROM face WHERE manual=1").fetchall()) and {odd, hidden} <= set(before)


def test_no_means_no_also_for_faces_like_it(world):
    twin = world.look(0)
    wrong = world.face(twin, world.ids[0], 0)
    world.conn.commit()
    people.take_out(world.conn, world.ids[0], [wrong])
    like = world.face(unit(twin + world.rng.normal(size=DIM) * .002))
    world.conn.commit()
    learn.learn(world.conn)
    assert world.owner(wrong) != world.ids[0] and world.owner(like) != world.ids[0]


def test_wrong_looking_ones_are_taken_out_and_nobody_is_in_a_photo_twice(world):
    wrong = world.face(world.look(PEOPLE + 1), world.ids[3], 0)
    a, b = world.face(world.look(4), photo="both"), world.face(world.look(4), photo="both")
    c = world.face(world.look(5), photo=world.conn.execute("SELECT hash FROM face WHERE person_id=? AND manual=1", (world.ids[5],)).fetchone()[0])
    world.conn.commit()
    r = learn.learn(world.conn)
    assert world.owner(wrong) is None and r["forgotten"] >= 1
    assert [world.owner(a), world.owner(b)].count(world.ids[4]) <= 1 and world.owner(c) != world.ids[5]


def test_a_question_says_who_else_it_could_be(world):
    conn, (a, b, c, d, e, *_) = world.conn, world.ids
    mix = world.who[0] + .9 * world.who[1] + .8 * world.who[2] + 2 * world.who[3] + .6 * world.who[4]
    f = world.face(unit(mix), photo="party")
    world.face(world.look(1), b, 1, photo="party")  # B is in this photo already
    learn.ready(conn)
    conn.execute("INSERT INTO question(face_id, person_id, score) VALUES (?,?,.4)", (f, a))
    conn.execute("INSERT INTO not_person(face_id, person_id) VALUES (?,?)", (f, c))  # and C was ruled out
    conn.execute("UPDATE person SET name='Forgot 1' WHERE id=?", (e,))  # a name that says nothing
    conn.commit()
    q = next(x for x in learn.questions(conn, a) if x["face"] == f)
    got = [x["person"] for x in q["else"]]
    assert got[0] == d and len(got) == 3 and not {a, b, c, e} & set(got)
    assert all(world.owner(x["face"]) == x["person"] and x["name"].startswith("Person ") for x in q["else"])
    people.set_hidden(conn, d, True)
    assert d not in [x["person"] for x in next(x for x in learn.questions(conn, a) if x["face"] == f)["else"]]
    people.this_is(conn, f, "Somebody New")  # the answer can also be a new person
    assert all(x["face"] != f for x in learn.questions(conn, a))


def test_questions_and_answers(world):
    conn, pid = world.conn, world.ids[0]
    learn.learn(conn)
    a, b = world.face(world.look(0), photo="two"), world.face(world.look(0), pid, 0, photo="two")
    conn.executemany("INSERT OR REPLACE INTO question(face_id, person_id, score) VALUES (?,?,?)", [(a, pid, .4), (b, pid, .3)])
    conn.commit()
    q = learn.questions(conn, pid)
    assert [x["face"] for x in q][:2] == [a, b] and q[0]["name"] == "Person A" and len(q[0]["like"]) == 3 and learn.count(conn, pid) >= 2
    yes = learn.answer(conn, a, pid, True)
    assert world.owner(a) == pid and world.owner(b) is None  # they are in this photo once
    learn.undo_answer(conn, yes)
    assert world.owner(a) is None and world.owner(b) == pid and learn.questions(conn, pid)[0]["face"] == a
    no = learn.answer(conn, b, pid, False)
    assert world.owner(b) is None and conn.execute("SELECT COUNT(*) FROM not_person").fetchone()[0] == 1
    learn.undo_answer(conn, no)
    assert world.owner(b) == pid and not conn.execute("SELECT 1 FROM not_person").fetchone()
    learn.answer(conn, b, pid, False)
    with pytest.raises(ValueError):
        learn.answer(conn, b, pid, True)  # not asked any more
    people.this_is(conn, b, "Zed")
    with pytest.raises(ValueError):
        learn.undo_answer(conn, no)  # something else was said since then
    assert conn.execute("SELECT name FROM person WHERE id=?", (world.owner(b),)).fetchone()[0] == "Zed"
    people.set_hidden(conn, pid, True)
    assert learn.questions(conn, pid) == [] and learn.count(conn, pid) == 0  # never asked about hidden people


def test_one_person_under_two_names(world):
    conn = world.conn
    two = people._typed(conn, "forgot")
    for _ in range(6):
        world.face(unit(world.who[6] + world.rng.normal(size=DIM) * .2), two, 1)
        world.face(unit(world.who[6] + world.rng.normal(size=DIM) * .2), world.ids[6], 1)
    conn.commit()
    learn.learn(conn)
    s = next(x for x in learn.same(conn) if x["b"]["id"] == two)
    assert s["a"]["id"] == world.ids[6] and s["a"]["real"] and not s["b"]["real"]  # the real name stays
    score = learn.not_same(conn, two, world.ids[6])
    assert two not in {x["b"]["id"] for x in learn.same(conn)}
    learn.undo_not_same(conn, two, world.ids[6], score)
    assert two in {x["b"]["id"] for x in learn.same(conn)}
    with pytest.raises(ValueError):
        learn.undo_not_same(conn, two, world.ids[6], score)
    learn.not_same(conn, two, world.ids[6])
    learn.learn(conn)
    assert two not in {x["b"]["id"] for x in learn.same(conn)}
    conn.execute("DELETE FROM person WHERE id=?", (two,))
    conn.commit()
    assert not conn.execute("SELECT 1 FROM not_same").fetchone()


def test_moving_faces_to_somebody_else(world):
    conn, (a, b) = world.conn, world.ids[:2]
    f = [r["id"] for r in conn.execute("SELECT id FROM face WHERE person_id=? LIMIT 4", (a,))]
    assert people.move(conn, a, f[:1], "person b") == {"faces": 1, "person": b, "name": "Person B"} and world.owner(f[0]) == b
    assert people.move(conn, a, f[1:2])["person"] is None and world.owner(f[1]) is None
    assert people.move(conn, a, f[2:3], kind="unclear")["name"] == "Can't tell 1"
    assert {(r[0], r[1]) for r in conn.execute("SELECT face_id, person_id FROM not_person")} == {(i, a) for i in f[:3]}
    for bad in (dict(name="Person A"), dict(kind="cat")):
        with pytest.raises(ValueError):
            people.move(conn, a, f[3:], **bad)
    with pytest.raises(ValueError, match="changed"):
        people.move(conn, a, f[:1], "Person B")  # an old page
    assert world.owner(f[3]) == a
    lost = people._typed(conn, "forgot")
    conn.execute("UPDATE face SET person_id=? WHERE id=?", (lost, f[3]))
    conn.commit()
    people.move(conn, lost, [f[3]], "Person A")
    assert not conn.execute("SELECT 1 FROM person WHERE id=?", (lost,)).fetchone()  # an empty "Forgot 1" goes away


def test_answers_typed_as_a_name(world):
    for text, kind in (("not a real person", "nobody"), ("i dont know from the picture", "unclear"), ("I don't know", "stranger")):
        f = world.face(world.look(0), cluster=900)
        world.conn.commit()
        pid, _ = people.name_group(world.conn, 900, text)
        assert world.conn.execute("SELECT kind FROM person WHERE id=?", (pid,)).fetchone()[0] == kind and world.owner(f) == pid
    store._migrate(world.conn)  # opening it again does not take a label for a name
    world.conn.commit()
    assert [p["name"] for p in people.persons(world.conn, kind="unclear")] == ["Can't tell 1"]


def test_hidden_people_stay_hidden(world):
    conn, pid = world.conn, world.ids[2]
    blurry = [world.face(unit(world.look(2) + world.rng.normal(size=DIM) * .3), pid, 0) for _ in range(20)]
    asked = world.face(world.look(0), pid, 0)
    conn.commit()
    people.set_hidden(conn, pid, True)
    learn.learn(conn)
    assert {world.owner(f) for f in [*blurry, asked]} == {pid}
    conn.execute("INSERT OR REPLACE INTO question VALUES (?,?,.4)", (asked, world.ids[0]))  # a face of somebody hidden is not shown
    conn.commit()
    assert learn.questions(conn, world.ids[0]) == [] == learn.questions(conn) and learn.count(conn) == 0


def test_somebody_without_a_face_named_by_hand_is_left_alone(world):
    pid = world.conn.execute("INSERT INTO person(name) VALUES ('Only found')").lastrowid
    f = world.face(world.look(PEOPLE), pid, 0)
    world.conn.commit()
    learn.learn(world.conn)
    assert world.owner(f) == pid


def test_changes_while_it_thinks(world, monkeypatch):
    conn = world.conn
    last = conn.execute("INSERT INTO person(name) VALUES ('Last')").lastrowid
    for _ in range(40):
        world.face(world.look(PEOPLE), last, 1)
    new = [world.face(world.look(PEOPLE)) for _ in range(10)]
    renamed, moved = world.face(world.look(3), world.ids[3], 0), world.face(world.look(4), world.ids[4], 0)
    conn.commit()
    real = learn._save

    def meanwhile(*a):
        people.merge_persons(conn, last, world.ids[0])
        assert conn.execute("INSERT INTO person(name) VALUES ('Somebody new')").lastrowid == last  # the id is given out again
        conn.execute("UPDATE person SET name='Other' WHERE id=?", (world.ids[3],))
        conn.execute("UPDATE face SET person_id=? WHERE id=?", (last, moved))
        conn.commit()
        return real(*a)
    monkeypatch.setattr(learn, "_save", meanwhile)
    learn.learn(conn)
    assert {world.owner(f) for f in new} == {None} and world.owner(renamed) == world.ids[3] and world.owner(moved) == last


def test_a_no_from_somewhere_else_counts(world):
    conn, pid = world.conn, world.ids[0]
    f = world.face(world.look(0), pid, 0)
    learn.ready(conn)
    conn.execute("INSERT INTO question VALUES (?,?,.3)", (f, pid))
    conn.commit()
    people.take_out(conn, pid, [f])
    assert learn.questions(conn) == [] and learn.count(conn, pid) == 0
    with pytest.raises(ValueError):
        learn.answer(conn, f, pid, False)
    assert conn.execute("SELECT COUNT(*) FROM not_person").fetchone()[0] == 1


def test_an_answer_about_somebody_who_is_gone_stays(world):
    conn = world.conn
    lost = people._typed(conn, "forgot")
    f = world.face(world.look(0), lost, 0)
    learn.ready(conn)
    conn.execute("INSERT INTO question VALUES (?,?,.3)", (f, lost))
    conn.commit()
    a = learn.answer(conn, f, lost, False)
    people.merge_persons(conn, lost, world.ids[0])
    with pytest.raises(ValueError):
        learn.undo_answer(conn, a)
    assert world.owner(f) is None


def everything(conn):
    return {t: sorted(map(repr, map(tuple, conn.execute(f"SELECT * FROM {t}")))) for t in
            ("person", "alias", "face", "not_person", "question", "same_person", "not_same", "family", "family_new")} | {
            "me": [tuple(r) for r in conn.execute("SELECT * FROM meta WHERE key='family_me'")]}


def pair(world, a, b):
    learn.ready(world.conn)
    world.conn.execute("INSERT INTO same_person VALUES (?,?,.8)", tuple(sorted((a, b))))
    world.conn.commit()


def test_joining_two_people_can_be_taken_back(world):
    conn, (a, b, c, d) = world.conn, world.ids[:4]
    family.start(conn, b)
    family.link(conn, b, c, "parent")
    people._set_also(conn, a, ["Al"])
    people._set_also(conn, b, ["Bo", "Bobby"])
    mine, his, asked = world.named[0], world.named[40], world.face(world.look(1))
    conn.executemany("INSERT INTO not_person VALUES (?,?)", [(mine, b), (his, a), (world.named[120], a), (world.named[121], b)])
    pair(world, a, b)
    conn.execute("INSERT INTO question VALUES (?,?,.3)", (asked, b))
    conn.execute("INSERT INTO not_same VALUES (?,?)", (b, d))
    conn.commit()
    before = everything(conn)
    n = learn.join(conn, a, b)
    assert not conn.execute("SELECT 1 FROM person WHERE id=?", (b,)).fetchone() and world.owner(his) == a and a in family.in_tree(conn)
    assert conn.execute("SELECT 1 FROM not_same WHERE a=? AND b=?", (a, d)).fetchone()  # who is not b is not a either
    assert people.also_called(conn, a) == ["Al", "Person B", "Bo", "Bobby"] and learn.questions(conn)[0]["person"] == a
    learn.undo_join(conn, n)
    assert everything(conn) == before
    with pytest.raises(ValueError):
        learn.undo_join(conn, n)
    n = learn.join(conn, a, b)
    people.move(conn, a, [his], "Person D")  # moved on since then: it stays there
    learn.undo_join(conn, n)
    assert world.owner(his) == d and world.owner(world.named[41]) == b
    n = learn.join(conn, a, b)
    people.set_hidden(conn, a, True)
    with pytest.raises(ValueError):  # the photos of b would be back in view
        learn.undo_join(conn, n)
    people.set_hidden(conn, a, False)
    conn.execute("INSERT INTO person(name) VALUES ('person b')")
    conn.commit()
    after = everything(conn)
    with pytest.raises(ValueError):
        learn.undo_join(conn, n)
    assert everything(conn) == after


def test_who_is_not_asked_about_as_one(world):
    conn, (a, b, c, d) = world.conn, world.ids[:4]
    pair(world, a, b)
    pair(world, a, c)
    assert len(learn.same(conn)) == 1 and len(learn.same(conn, once=False)) == 2
    world.face(world.look(1), b, 0, photo=conn.execute("SELECT hash FROM face WHERE id=?", (world.named[0],)).fetchone()[0])
    conn.commit()
    assert [{x["a"]["id"], x["b"]["id"]} for x in learn.same(conn, once=False)] == [{a, c}]  # a and b are in one photo
    family.start(conn, a)
    family.link(conn, a, c, "parent")
    assert learn.same(conn) == []  # two places in the family tree
    with pytest.raises(ValueError):
        learn.join(conn, a, c)


def test_notes_and_other_names_are_not_taken_for_answers(world):
    conn, pid = world.conn, world.ids[0]
    people._set_also(conn, pid, ["Nobody"])
    assert people._typed(conn, "nobody") == pid
    p = people._typed(conn, "Unknown (the wedding)")
    assert conn.execute("SELECT name, kind FROM person WHERE id=?", (p,)).fetchone()[:] == ("Stranger 1", "stranger") and people.also_called(conn, p) == ["the wedding"]
    assert people._typed(conn, "unknown") != p  # two strangers are two people
    u = people._labelled(conn, "unclear")
    conn.execute("UPDATE person SET kind='' WHERE kind NOT IN ('', 'stranger', 'nobody') OR name NOT GLOB 'x*'")  # the version before
    store._migrate(conn)
    assert conn.execute("SELECT kind FROM person WHERE id=?", (u,)).fetchone()[0] == "unclear"


def test_groups_of_strangers_are_no_mix_of_side_faces_and_not_asked_about(world):
    c, ear = world.conn, unit(world.rng.normal(size=DIM))  # everybody looks like this from the side

    def aside():
        return unit(ear + world.rng.normal(size=DIM) * .03)
    strangers = [c.execute("INSERT INTO person(name, kind) VALUES (?,'stranger')", (f"Stranger {k}",)).lastrowid for k in (1, 2)]
    hand = [world.face(aside(), p, 1) for p in strangers for _ in range(4)]
    added, loose = [world.face(aside(), p) for p in strangers for _ in range(3)], world.face(aside())
    twin = [c.execute("INSERT INTO person(name) VALUES (?)", (n,)).lastrowid for n in ("Ella", "Forgot 1")]  # only known from the side
    both = [world.face(aside(), p, 1) for p in twin for _ in range(4)]
    c.executemany("UPDATE face SET side=.1 WHERE id=?", [(f,) for f in (*hand, *added, loose, *both)])
    c.commit()
    learn.learn(c)
    assert all(world.owner(f) in strangers for f in hand) and all(world.owner(f) in twin for f in both)  # what was said stays
    assert not any(world.owner(f) in strangers for f in (*added, loose))
    assert not {x for r in c.execute("SELECT a, b FROM same_person") for x in r} & {*strangers, *twin}
    c.execute("INSERT INTO same_person VALUES (?,?,.9)", strangers)  # left from an older version
    c.commit()
    assert not {s[k]["id"] for s in learn.same(c, 50) for k in "ab"} & set(strangers)


def test_the_same_person_from_the_front_is_still_asked_about(world):
    c = world.conn
    one, two = [c.execute("INSERT INTO person(name) VALUES (?)", (n,)).lastrowid for n in ("Ella", "Forgot 7")]
    for p in (one, two):
        for _ in range(12):
            world.face(unit(world.who[PEOPLE] + world.rng.normal(size=DIM) * .5), p, 1)
    c.commit()
    learn.learn(c)
    assert [(s["a"]["id"], s["b"]["id"]) for s in learn.same(c, 50)] == [(one, two)]


def test_how_sure_the_first_suggestion_is(world):
    assert learn._sure(.9, .3) == .94  # never more than what was measured
    assert learn._sure(.6, .6) < .5 < learn._sure(.6, .5) < learn._sure(.6, .4)
    clear = world.face(unit(world.who[2]))
    between = world.face(unit(unit(world.who[0]) + unit(world.who[1])))
    world.conn.commit()
    got = learn._others(world.conn, {clear: None, between: None}, 5)
    assert got[clear][0]["person"] == world.ids[2] and [len(v) for v in got.values()] == [5, 5]
    assert got[clear][0]["sure"] > .9 > got[between][0]["sure"] and not any("sure" in e for v in got.values() for e in v[1:])


def test_faces_of_one_photo_and_one_day_are_asked_about_together(world):
    conn = world.conn
    for photo, day in (("old", "2019-07-01"), ("new", "2024-05-05"), ("new2", "2024-05-05"), ("undated", "2020-01-01")):
        for k in (2, 0, 1):
            f = world.face(unit(world.who[k]), photo=photo, day=day)
            conn.execute("UPDATE face SET side=.2, x1=?, y1=.2, x2=?, y2=.6 WHERE id=?", (k * .3, k * .3 + .2, f))
    conn.execute("UPDATE photo SET date_taken=NULL WHERE hash='undated'")
    conn.commit()
    at = {r["id"]: (r["hash"], r["x1"]) for r in conn.execute("SELECT id, hash, x1 FROM face")}
    asked = [at[q["face"]] for q in sides.questions(conn)]
    assert asked == [(p, k * .3) for p in ("new", "new2", "old", "undated") for k in range(3)]  # left to right, the newest day first
    assert [at[q["face"]][0] for q in sides.questions(conn, limit=4)] == ["new"] * 3 + ["new2"] * 3  # never in the middle of a photo


def test_who_was_around_then_and_there(world):
    conn, (a, b, c) = world.conn, world.ids[:3]
    conn.execute("UPDATE photo SET lat=36.8, lon=10.18")  # Tunis, January 2024: everybody
    for n in range(8):
        world.face(world.look(1), b, 1, photo=f"g{n}", day=f"2025-03-{n + 1:02}")  # only b also came to Germany
    conn.execute("UPDATE photo SET lat=52.52, lon=13.4 WHERE hash LIKE 'g%'")
    for h, day in (("there", "2025-03-12"), ("home", "2024-01-15"), ("long", "2031-01-01"), ("when", "2025-03-12")):
        world.face(unit(unit(world.who[0]) + unit(world.who[1])), photo=h, day=day)
    conn.execute("UPDATE photo SET date_taken=NULL WHERE hash='when'")
    conn.commit()
    e = eras.Eras(conn)
    assert e.country(e.day["there"]) == "Germany" and e.country(e.day["home"]) == "Tunisia" and e.country(e.day["long"]) is None
    assert e.fits(b, "there") > e.fits(a, "there") + .05 and abs(e.fits(a, "home") - e.fits(c, "home")) < .01
    assert -.4 < e.fits(a, "long") < e.fits(a, "home") <= 0 == e.fits(a, "when") == e.fits(9999, "there")
    world.face(world.look(0), a, 1, photo="sent", day="2025-03-05")  # sent from home while b was in Germany
    conn.execute("UPDATE photo SET path='WhatsApp/IMG-20250305-WA0001.jpg' WHERE hash='sent'")
    conn.commit()
    e = eras.Eras(conn)
    assert e.place("sent") is None and e.place("there") == "Germany" and {c for _, c in e.where[a]} == {"Tunisia"} and {c for _, c in e.where[b]} == {"Tunisia", "Germany"}
    face = conn.execute("SELECT id FROM face WHERE hash='there'").fetchone()[0]
    assert learn._others(conn, {face: None})[face][0]["person"] == b


def test_nobody_is_asked_about_faces_that_look_like_nobody(world):
    conn = world.conn
    known, other = world.face(blurry(world, 0)), world.face(unit(world.who[PEOPLE]))
    conn.execute("UPDATE face SET side=.2 WHERE id IN (?,?)", (known, other))
    conn.commit()
    assert set(sides.waiting(conn)) == {known, other} and sides.waiting(conn, rest=True) == []  # not looked at yet
    learn.learn(conn)
    conn.execute("UPDATE face SET person_id=NULL WHERE id=?", (known,))
    conn.execute("DELETE FROM question")
    conn.commit()
    assert sides.waiting(conn) == [known] and sides.waiting(conn, rest=True) == [q["face"] for q in sides.questions(conn, rest=True)] == [other]
    new = conn.execute("INSERT INTO person(name) VALUES ('Nora')").lastrowid  # now it does look like somebody
    for _ in range(12):
        world.face(unit(world.who[PEOPLE] + world.rng.normal(size=DIM) * .1), new, 1)
    conn.commit()
    learn.learn(conn)
    assert sides.waiting(conn, rest=True) == [] and (world.owner(other) == new or learn.questions(conn, new))


def test_strangers_in_a_photo_all_at_once(world):
    conn = world.conn
    a, b = (world.face(unit(world.who[PEOPLE + k]), photo="crowd") for k in range(2))
    conn.commit()
    assert people.strangers(conn, [a, b, world.named[0], 99999]) == 2 and world.owner(world.named[0]) == world.ids[0]
    assert {conn.execute("SELECT kind FROM person WHERE id=?", (world.owner(f),)).fetchone()[0] for f in (a, b)} == {"stranger"}


def test_faces_from_the_side_with_a_sure_suggestion(world):
    unsure = [world.face(unit(unit(world.who[k]) + unit(world.who[k + 1]))) for k in range(3)]
    sure = [world.face(unit(world.who[k])) for k in range(3)]
    world.conn.execute(f"UPDATE face SET side=.2, x1=.2, y1=.2, x2=.5, y2=.6 WHERE id IN ({','.join(map(str, unsure + sure))})")
    world.conn.commit()
    asked = sides.questions(world.conn)
    first = {q["face"]: q["else"][0] for q in asked}
    assert set(first) == {*sure, *unsure} and min(first[f]["sure"] for f in sure) > max(first[f]["sure"] for f in unsure)
    assert [first[f]["person"] for f in sure] == world.ids[:3]


def test_nobody_is_asked_about_a_face_without_its_photo(world):
    conn, a = world.conn, world.ids[0]
    faces = [world.face(unit(world.who[0]), photo=f"p{k}") for k in range(3)]
    learn.ready(conn)
    conn.executemany("INSERT INTO question(face_id, person_id, score) VALUES (?,?,?)", [(f, a, .5 - k / 10) for k, f in enumerate(faces)])
    conn.commit()
    have = {"p1.jpg", "p2.jpg"}  # p0 was set aside
    assert [q["face"] for q in learn.questions(conn, have=have)] == faces[:0:-1] and learn.count(conn, have=have) == learn.count(conn, a, have) == 2
    assert [q["face"] for q in learn.questions(conn, limit=1, have=have)] == [faces[2]]  # the newest day first
    assert learn.questions(conn, have=set()) == [] and learn.count(conn, have=set()) == 0 and learn.count(conn) == 3


def test_a_question_says_how_sure_it_is(world):
    conn, (a, b) = world.conn, world.ids[:2]
    right, wrong = world.face(unit(world.who[0])), world.face(unit(world.who[1]))
    learn.ready(conn)
    conn.executemany("INSERT INTO question(face_id, person_id, score) VALUES (?,?,.5)", [(right, a), (wrong, a)])
    conn.commit()
    q = {x["face"]: x for x in learn.questions(conn)}
    assert q[right]["sure"] > .9 and not any("sure" in e for e in q[right]["else"]) and a not in [e["person"] for e in q[right]["else"]]
    assert "sure" not in q[wrong] and q[wrong]["else"][0]["person"] == b and q[wrong]["else"][0]["sure"] > .9
