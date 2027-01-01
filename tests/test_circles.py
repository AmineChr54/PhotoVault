"""Circles of friends, and taking back what was said about people. All names are made up."""
import numpy as np
import pytest

from photovault.ai import circles, family, learn, people, store, undo


@pytest.fixture
def conn(tmp_path):
    c = store.connect(tmp_path / "ai.db")
    for m in (circles, family, learn):
        m.ready(c)
    yield c
    assert not c.in_transaction
    c.close()


class World:
    """Made-up photos: shot("2020-05-01", "Ann", "Bob") is one photo of both."""

    def __init__(self, conn):
        self.conn, self.ids, self.n = conn, {}, 0

    def one(self, name, **kw):
        if name not in self.ids:
            self.ids[name] = self.conn.execute("INSERT INTO person(name, hidden, kind) VALUES (?,?,?)", (name, kw.get("hidden", 0), kw.get("kind", ""))).lastrowid
            self.conn.commit()
        return self.ids[name]

    def shot(self, day, *names):
        self.n += 1
        h = f"h{self.n}"
        self.conn.execute("INSERT INTO photo(hash, path, date_taken) VALUES (?,?,?)", (h, h, day and day + " 10:00:00"))
        for n in names:
            self.conn.execute("INSERT INTO face(hash, score, emb, person_id, manual) VALUES (?,.9,?,?,1)", (h, store.vec_to_blob(np.ones(4, np.float32), np.float32), self.one(n)))
        self.conn.commit()
        return h

    def group(self, names, year, days=3):
        for d in range(days):
            self.shot(f"{year}-0{d + 1}-1{d}", *names)

    def ideas(self):
        names = {i: n for n, i in self.ids.items()}
        return [{names[p["id"]] for p in s["people"]} for s in circles.suggest(self.conn)]


@pytest.fixture
def world(conn):
    return World(conn)


SCHOOL, UNI = ["Ann", "Bob", "Cem", "Dana"], ["Dana", "Eli", "Fay", "Gus"]


def everything(conn):
    return {t: sorted(map(tuple, conn.execute(f"SELECT {c} FROM {t}"))) for t, c in
            (("person", "*"), ("alias", "*"), ("face", "id, person_id, manual, rejected, cluster"), ("not_person", "*"), ("family", "*"), ("circle", "*"),
             ("circle_person", "*"), ("not_circle", "*"), ("ask_later", "face_id"))}


# ---------- suggestions ----------
def test_two_times_of_a_life_are_two_circles(conn, world):
    world.group(SCHOOL, 2014)
    world.group(UNI, 2021)
    assert sorted(map(sorted, world.ideas())) == sorted(map(sorted, (SCHOOL, UNI)))  # Dana is in both
    assert {(s["first"], s["last"]) for s in circles.suggest(conn)} == {("2014", "2014"), ("2021", "2021")}
    assert not conn.execute("SELECT 1 FROM circle").fetchone()  # nothing is saved


def test_two_friends_in_both_times_do_not_join_them(world):
    world.group(["Ann", "Bob", "Cem", "Dana"], 2013)
    world.group(["Ann", "Bob", "Eli", "Fay"], 2021)
    assert sorted(map(sorted, world.ideas())) == [["Ann", "Bob", "Cem", "Dana"], ["Ann", "Bob", "Eli", "Fay"]]


def test_meeting_once_is_no_circle(conn, world):
    for _ in range(9):
        world.shot("2020-05-01", "Ann", "Bob", "Cem", "Dana")  # one party
    for _ in range(9):
        world.shot(None, "Ann", "Bob", "Cem")  # nobody knows when: counts once
    world.shot("2020-06-01", "Eli", "Fay")
    world.shot("2020-07-01", "Eli", "Fay")  # only two
    assert world.ideas() == [{"Ann", "Bob", "Cem"}]  # the party, and some other day
    conn.execute("DELETE FROM photo WHERE date_taken IS NULL")
    conn.execute("DELETE FROM face WHERE hash NOT IN (SELECT hash FROM photo)")
    conn.commit()
    assert world.ideas() == []


def test_who_is_not_suggested(conn, world):
    for n, kw in (("Kid", {}), ("Mia (my cousin)", {}), ("Stranger 1", {"kind": "stranger"}), ("No person 1", {"kind": "nobody"}), ("Can't tell 1", {"kind": "unclear"}),
                  ("Forgot 1", {}), ("Secret", {"hidden": 1})):
        world.one(n, **kw)
    family.start(conn, world.one("Me"), [world.one("Kid")])
    world.group([*SCHOOL, *(n for n in world.ids if n not in SCHOOL)], 2014)
    assert world.ideas() == [set(SCHOOL)]
    world.group(["Me", "Kid", "Ann"], 2016)
    assert world.ideas() == [set(SCHOOL)]


def test_a_loose_crowd_is_looked_at_more_closely(world):
    """Everybody was with the next two now and then, and one part is often together."""
    names = [f"P{i:02}" for i in range(14)]
    for i in range(12):
        world.group(names[i:i + 3], 2019, 2)
    world.group(names[:4], 2020, 5)
    got = world.ideas()
    assert set(names[:4]) in got and all(len(g) < 8 for g in got)


def test_who_knows_everybody_does_not_make_one_circle_of_all(world):
    for k in range(3):
        world.group(["Hub", *(f"{k}{c}" for c in "abcd")], 2019)
    assert sorted(map(len, world.ideas())) == [5, 5, 5]


def test_no_means_no(conn, world):
    world.group(SCHOOL, 2014)
    circles.refuse(conn, [p["id"] for p in circles.suggest(conn)[0]["people"]])
    assert world.ideas() == []
    world.group([*SCHOOL, "Zoe"], 2014, 5)  # nearly the same
    assert world.ideas() == []
    world.group(UNI, 2021)
    assert world.ideas() == [set(UNI)]
    cid = circles.make(conn, "Uni", [world.ids[n] for n in UNI[:3]])
    assert world.ideas() == []  # mostly in a circle already
    assert [p["name"] for p in circles.circle(conn, cid)["maybe"]] == ["Gus"]


# ---------- circles ----------
def test_changing_circles(conn, world):
    both, one = world.shot("2014-01-01", "Ann", "Bob"), world.shot("2015-01-01", "Ann")
    ann, bob, cem = world.ids["Ann"], world.ids["Bob"], world.one("Cem")
    a = circles.make(conn, " High  school ", [ann, bob, bob])
    c = circles.circle(conn, a)
    assert c["name"] == "High school" and {p["id"] for p in c["people"]} == {ann, bob} and c["together"] == {both} and c["all"] == {both, one}
    with pytest.raises(ValueError, match="already"):
        circles.make(conn, "HIGH school")
    with pytest.raises(ValueError, match="Nobody is called"):
        circles.add(conn, a, name="Xaver")
    assert circles.add(conn, a, name="cem") == [cem]
    for bad in (world.one("? 1"), world.one("Stranger 1", kind="stranger"), 999):
        with pytest.raises(ValueError):
            circles.add(conn, a, [bad])
    b = circles.make(conn, "Band", [ann])
    with pytest.raises(ValueError):
        circles.rename(conn, b, "high school")
    circles.rename(conn, b, "BAND")  # its own name, written differently
    circles.take_out(conn, a, cem)
    with pytest.raises(ValueError):
        circles.take_out(conn, a, cem)
    circles.add(conn, b, [cem])
    circles.merge(conn, b, a)
    assert [(c["name"], len(c["people"])) for c in circles.listing(conn)] == [("High school", 3)]
    with pytest.raises(ValueError):
        circles.merge(conn, a, a)
    circles.remove(conn, a)
    assert circles.listing(conn) == [] and conn.execute("SELECT COUNT(*) FROM person WHERE kind='' AND hidden=0").fetchone()[0] == 4
    with pytest.raises(ValueError, match="not there"):
        circles.circle(conn, a)


def test_hidden_people_keep_their_place_unseen(conn, world):
    world.shot("2014-01-01", "Ann", "Bob")
    a = circles.make(conn, "Band", [world.ids["Ann"], world.ids["Bob"]])
    people.set_hidden(conn, world.ids["Bob"], True)
    c = circles.circle(conn, a)
    assert [p["name"] for p in c["people"]] == ["Ann"] and not c["together"]
    people.set_hidden(conn, world.ids["Bob"], False)
    assert len(circles.circle(conn, a)["people"]) == 2


def test_circles_survive_joining_renaming_and_removing(conn, world):
    world.shot("2014-01-01", "Ann", "Bob")
    world.shot("2014-01-02", "Annie")
    ann, bob, annie = (world.ids[n] for n in ("Ann", "Bob", "Annie"))
    a, b = circles.make(conn, "Band", [annie, bob]), circles.make(conn, "School", [ann, annie])
    circles.refuse(conn, [annie, bob])
    people.merge_persons(conn, annie, ann)
    inside = {c["name"]: {p["id"] for p in c["people"]} for c in circles.listing(conn)}
    assert inside == {"Band": {ann, bob}, "School": {ann}} and {r[0] for r in conn.execute("SELECT person FROM not_circle")} == {ann, bob}
    people.rename_person(conn, ann, "Anna")
    assert "Anna" in [p["name"] for p in circles.circle(conn, a)["people"]]
    conn.execute("DELETE FROM person WHERE id=?", (ann,))  # as an older version does it: a new person may get the same id
    conn.commit()
    assert not conn.execute("SELECT 1 FROM circle_person WHERE person=?", (ann,)).fetchone()
    assert circles.circle(conn, b)["people"] == []


def test_undo_of_same_person_brings_circles_back(conn, world):
    world.shot("2014-01-01", "Ann", "Bob")
    world.shot("2014-01-02", "Annie")
    ann, annie = world.ids["Ann"], world.ids["Annie"]
    circles.make(conn, "Band", [annie])
    circles.make(conn, "School", [ann, annie])
    circles.make(conn, "Work", [ann])
    conn.execute("INSERT INTO same_person VALUES (?,?,.9)", tuple(sorted((ann, annie))))
    conn.commit()
    before = everything(conn)
    n = learn.join(conn, ann, annie)
    assert {r[0] for r in conn.execute("SELECT person FROM circle_person")} == {ann}
    learn.undo_join(conn, n)
    assert everything(conn) == before


def test_an_older_version_can_have_the_database_open(tmp_path):
    old = store.connect(tmp_path / "ai.db")
    old.execute("DROP TABLE ask_later")  # as it was before
    pid = old.execute("INSERT INTO person(name) VALUES ('Ann')").lastrowid
    old.commit()
    new = store.connect(tmp_path / "ai.db")
    circles.make(new, "Band", [pid])
    old.execute("UPDATE person SET name='Anna' WHERE id=?", (pid,))
    old.commit()
    assert circles.listing(new)[0]["people"][0]["name"] == "Anna"
    old.execute("DELETE FROM person WHERE id=?", (pid,))
    old.commit()
    assert circles.listing(new)[0]["people"] == []
    old.close(), new.close()


# ---------- asking later, and two people in one group ----------
def unnamed(conn, cluster, n):
    ids = [conn.execute("INSERT INTO face(hash, score, emb, cluster) VALUES (?,.9,?,?)", (f"u{cluster}_{i}", store.vec_to_blob(np.ones(4, np.float32), np.float32), cluster)).lastrowid for i in range(n)]
    conn.commit()
    return ids


def test_ask_me_later(conn):
    unnamed(conn, 1, 6), unnamed(conn, 2, 5)
    people.ask_later(conn, 1)
    shown = lambda later: [g["cluster"] for g in people.clusters(conn, min_size=4, later=later)]  # noqa: E731
    assert shown(False) == [2] and shown(True) == [1] and shown(None) == [1, 2] and people.count_clusters(conn, 4, later=False) == 1
    conn.execute("UPDATE ask_later SET until=1")  # a month has passed
    conn.commit()
    assert shown(False) == [1, 2] and shown(True) == []
    people.ask_later(conn, 2)
    people.ask_later(conn, 2, on=False)
    assert shown(True) == []
    with pytest.raises(ValueError):
        people.ask_later(conn, 77)


def test_a_question_can_wait(conn, world):
    world.shot("2014-01-01", "Ann")
    face = unnamed(conn, -1, 1)[0]
    conn.execute("INSERT INTO question VALUES (?,?,.5)", (face, world.ids["Ann"]))
    conn.commit()
    assert learn.count(conn) == 1
    people.ask_later(conn, face=face)
    assert learn.count(conn) == 0 and learn.questions(conn) == []


def test_split_a_group(conn):
    ids = unnamed(conn, 1, 6)
    new = people.split_group(conn, 1, ids[:2])
    got = {g["cluster"]: set(people.cluster_faces(conn, g["cluster"])) for g in people.clusters(conn, min_size=4)}
    assert got == {1: set(ids[2:]), new: set(ids[:2])}  # the small one is shown too
    for bad in ([], [999], ids[2:]):
        with pytest.raises(ValueError):
            people.split_group(conn, 1, bad)


# ---------- undo ----------
def test_undo_puts_everything_back(conn, world):
    world.shot("2014-01-01", "Ann", "Bob")
    world.shot("2014-01-02", "Cem")
    ann, bob, cem = (world.ids[n] for n in ("Ann", "Bob", "Cem"))
    people.set_also_called(conn, cem, ["Cemi", "C"])
    family.start(conn, cem, [bob])
    circles.make(conn, "Band", [cem, bob])
    faces, log = unnamed(conn, 1, 5), undo.Log()
    for change in (lambda: people.merge_persons(conn, cem, ann), lambda: people.rename_person(conn, ann, "Anna"), lambda: people.set_hidden(conn, bob, True),
                   lambda: people.name_group(conn, 1, "Dora, Do", faces[:2]), lambda: people.label_group(conn, 1, "stranger"), lambda: people.hide_cluster(conn, 1),
                   lambda: people.this_is(conn, faces[0], "Ann"), lambda: people.ask_later(conn, 1), lambda: people.split_group(conn, 1, faces[:1]),
                   lambda: circles.remove(conn, 1), lambda: circles.refuse(conn, [ann, bob]), lambda: circles.take_out(conn, 1, bob)):
        before, also = everything(conn), people.also_called(conn, cem)
        _, n = log.run(conn, change)
        assert n and everything(conn) != before
        log.undo(conn, n)
        assert everything(conn) == before and people.also_called(conn, cem) == also and family.me(conn) == cem


def test_undo_goes_back_step_by_step(conn, world):
    world.shot("2014-01-01", "Ann")
    ann, log, start = world.ids["Ann"], undo.Log(), everything(conn)
    _, one = log.run(conn, lambda: people.rename_person(conn, ann, "Anna"))
    _, two = log.run(conn, lambda: circles.make(conn, "Band", [ann]))
    with pytest.raises(ValueError, match="since then"):
        log.undo(conn, one)
    log.undo(conn, two)
    log.undo(conn, one)
    assert everything(conn) == start
    with pytest.raises(ValueError):
        log.undo(conn, one)
    assert log.run(conn, lambda: 7) == (7, None)  # nothing changed


def test_undo_never_overwrites_what_came_after(conn, world):
    world.shot("2014-01-01", "Ann")
    ann, log = world.ids["Ann"], undo.Log()
    _, n = log.run(conn, lambda: people.rename_person(conn, ann, "Anna"))
    people.rename_person(conn, ann, "Hanna")  # by another window
    with pytest.raises(ValueError, match="since then"):
        log.undo(conn, n)
    assert conn.execute("SELECT name FROM person").fetchone()[0] == "Hanna"

    faces = unnamed(conn, 1, 5), unnamed(conn, 2, 4)
    _, n = log.run(conn, lambda: people.name_group(conn, 1, "Dora"))
    people.name_group(conn, 2, "Dora")
    log.undo(conn, n)  # the second group keeps her
    dora = people.find_person(conn, "Dora")
    assert dora and {r[0] for r in conn.execute("SELECT id FROM face WHERE person_id=?", (dora,))} == set(faces[1])

    _, n = log.run(conn, lambda: people.merge_persons(conn, dora, ann))
    conn.execute("INSERT INTO person(id, name) VALUES (?,'Somebody new')", (dora,))  # got the free number
    conn.commit()
    before = everything(conn)
    with pytest.raises(ValueError, match="since then"):
        log.undo(conn, n)
    assert everything(conn) == before


def test_a_failed_change_leaves_nothing_behind(conn, world):
    world.shot("2014-01-01", "Ann")
    log, before = undo.Log(), everything(conn)
    with pytest.raises(ValueError):
        log.run(conn, lambda: circles.make(conn, "Band", [world.ids["Ann"], 999]))
    assert everything(conn) == before and not conn.in_transaction


def test_split_people_stay_apart_when_faces_are_grouped_again(conn):
    ids = []
    for n in range(12):  # all look the same to the computer
        v = np.zeros(8, np.float32)
        v[0], v[1] = 1, n / 100
        ids.append(conn.execute("INSERT INTO face(hash, score, emb, cluster) VALUES (?,.9,?,1)", (f"s{n}", store.vec_to_blob(v, np.float32))).lastrowid)
    conn.commit()
    people.recluster(conn)
    assert len({r[0] for r in conn.execute("SELECT cluster FROM face")}) == 1
    people.split_group(conn, conn.execute("SELECT cluster FROM face").fetchone()[0], ids[:5])
    people.recluster(conn)
    group = dict(conn.execute("SELECT id, cluster FROM face").fetchall())
    assert {group[i] for i in ids[:5]}.isdisjoint({group[i] for i in ids[5:]})
    new = conn.execute("INSERT INTO face(hash, score, emb) SELECT 'new', .9, emb FROM face WHERE id=?", (ids[0],)).lastrowid  # somebody new may go to either side, but joins nobody
    conn.commit()
    people.recluster(conn)
    group = dict(conn.execute("SELECT id, cluster FROM face").fetchall())
    assert {group[i] for i in ids[:5]}.isdisjoint({group[i] for i in ids[5:]}) and group[new] in set(group[i] for i in ids)


def test_undo_of_a_name_takes_along_who_was_found_by_it(conn):
    faces, log = unnamed(conn, 1, 5), undo.Log()
    pid, n = log.run(conn, lambda: people.name_group(conn, 1, "Typo", faces[:4]))
    conn.execute("UPDATE face SET person_id=?, manual=0, cluster=NULL WHERE id=?", (conn.execute("SELECT id FROM person WHERE name='Typo'").fetchone()[0], faces[4]))  # by likeness
    conn.commit()
    log.undo(conn, n)
    assert not conn.execute("SELECT 1 FROM person WHERE name='Typo'").fetchone() and not conn.execute("SELECT 1 FROM face WHERE person_id IS NOT NULL").fetchone()


def test_an_older_change_of_the_tree_is_not_taken_back_after_people_changed(conn, world):
    world.shot("2014-01-01", "Ann", "Bob", "Cem")
    ann, bob, cem = (world.ids[n] for n in ("Ann", "Bob", "Cem"))
    family.set_me(conn, cem)
    log = undo.Log()
    _, n = log.run(conn, lambda: people.merge_persons(conn, bob, ann))
    change = family.add(conn, ann, "child", "Dora")["change"]
    try:
        log.undo(conn, n)
    except ValueError:
        return  # refused is fine too
    with pytest.raises(ValueError):
        family.undo(conn, change)
