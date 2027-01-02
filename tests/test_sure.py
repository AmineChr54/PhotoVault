"""How sure is it that a face is somebody? All made up, like in test_learn.py."""
import numpy as np

from photovault.ai import learn, people, sure, undo
from tests.test_learn import DIM, PEOPLE, unit, world  # noqa: F401


def blurred(w, k, much=5):
    return unit(w.look(k) + unit(w.rng.normal(size=DIM)) * much * np.linalg.norm(w.look(k)))


def test_an_honest_number(world):  # noqa: F811
    for k in range(PEOPLE):
        for _ in range(12):
            world.face(blurred(world, k), world.ids[k], 1)
    world.conn.commit()
    w = sure.World(world.conn)
    how = sure.study(w)
    face, person, p, right, can = sure.TRIED
    assert how["version"] == sure.VERSION and len(how["weights"]) == sure.NUMBERS + 1 and how["right"] >= 97
    assert abs(p.mean() - right.mean()) < .06 and p[right].mean() > p[~right].mean() + .2
    assert len(face) == len(set(face.tolist())) == w.hand.sum()  # every face once, each tried without itself


def test_training_finds_what_makes_somebody_different():
    """Two people who are alike in everything except one small thing, one of them with many more photos."""
    rng = np.random.default_rng(1)
    both, small = rng.normal(size=(2, DIM))
    a, b = (learn._unit(both + k * .35 * small + rng.normal(size=(n, DIM)) * .25) for k, n in ((1, 120), (-1, 12)))
    other = learn._unit(rng.normal(size=DIM) + rng.normal(size=(20, DIM)) * .25)
    x, y = np.r_[a[:60], b[:6], other].astype(np.float32), np.repeat([0, 1, 2], [60, 6, 20])
    w = sure._head(x, y, 3)
    for who, new in ((0, a[60:]), (1, b[6:])):
        share = sure._share(new.astype(np.float32), w)
        assert np.allclose(share.sum(1), 1, atol=1e-4) and (share.argmax(1) == who).mean() >= .8
    assert np.array_equal(w, sure._head(x, y, 3))  # the same answers always give the same result


def test_who_was_there_helps(world):  # noqa: F811
    a, c = (world.conn.execute("INSERT INTO person(name) VALUES (?)", (n,)).lastrowid for n in ("Kim", "Lou"))  # only on this trip
    b = world.ids[1]
    for n in range(6):
        world.face(world.look(0), a, 1, photo=f"trip{n}", day="2023-05-05")
        world.face(world.look(2), c, 1, photo=f"trip{n}", day="2023-05-05")
    there, alone = world.face(world.look(0), photo="t", day="2023-05-05"), world.face(world.look(0), photo="u", day="2021-01-01")
    world.conn.commit()
    w = sure.World(world.conn)
    near = w.around(w.at[there])
    assert near[a] == [6, 6, 6] and b not in near and w.around(w.at[alone]) == {}
    assert w.around(w.at[world.conn.execute("SELECT id FROM face WHERE hash='trip0' AND person_id=?", (a,)).fetchone()[0]])[a][0] == 5  # not the photo itself
    k = w.at[there]
    assert w.company(k, a) == 0  # nobody is named in this photo yet
    world.face(world.look(2), c, 1, photo="t", day="2023-05-05")
    world.conn.commit()
    w = sure.World(world.conn)
    assert w.company(w.at[there], a) > 1 > w.company(w.at[there], b)


def test_dates_in_file_names_and_odd_rows(world):  # noqa: F811
    c = world.conn
    f = world.face(world.look(0), photo="w")
    c.execute("UPDATE photo SET date_taken=NULL WHERE hash='w'")
    c.execute("UPDATE seen SET path=? WHERE hash='w'", (r"D:\2011-01-01\IMG-20220304-WA0001.jpg",))
    g = world.face(world.look(0), photo="bad")
    c.execute("UPDATE photo SET date_taken='0000-00-00' WHERE hash='bad'")
    c.execute("UPDATE seen SET path='20229999.jpg' WHERE hash='bad'")
    gone = world.face(world.look(0), 9999, 1)  # somebody who is not there any more
    c.commit()
    w = sure.World(c)
    assert not w.exact[w.at[f]] and learn.datetime.fromtimestamp(w.when[w.at[f]]).date().isoformat() == "2022-03-04"
    assert w.when[w.at[g]] != w.when[w.at[g]] and w.around(w.at[g]) == {} and not w.hand[w.at[gone]]
    assert learn.learn(c)


def test_no_clue_is_asked_about_but_never_named(world):  # noqa: F811
    f = world.face(world.look(3))
    world.conn.execute("UPDATE face SET side=-1 WHERE id=?", (f,))
    world.conn.commit()
    learn.learn(world.conn)
    assert world.owner(f) is None
    assert all(r["score"] < sure.KEEP for r in world.conn.execute("SELECT score FROM question WHERE face_id=?", (f,)))


def test_a_group_that_looks_like_somebody(world):  # noqa: F811
    c, (a, b, *_) = world.conn, world.ids
    learn.ready(c)
    one, two = [world.face(world.look(0), cluster=7) for _ in range(3)], [world.face(world.look(PEOPLE), cluster=8) for _ in range(5)]
    c.executemany("INSERT INTO question VALUES (?,?,?)", [(one[0], a, .8), (one[1], a, .6), (one[2], b, .55), (two[0], b, .6)])
    c.commit()
    assert learn.guesses(c) == {7: {"person": a, "name": "Person A"}}  # one of five says nothing about the others
    c.execute("INSERT INTO not_person VALUES (?,?)", (one[2], a))
    c.commit()
    assert 7 not in learn.guesses(c) or learn.guesses(c)[7]["person"] != a  # the user said no for this group
    people.set_hidden(c, b, True)
    assert learn.guesses(c) == {}


def test_learning_can_be_taken_back(world):  # noqa: F811
    c = world.conn
    new = [world.face(world.look(k)) for k in range(PEOPLE) for _ in range(5)]
    wrong = world.face(world.look(PEOPLE + 1), world.ids[3], 0)
    c.commit()
    log, n = undo.Log(), []

    def keep(save):
        out, k = log.run(c, save)
        n.append(k)
        return out
    r = learn.learn(c, keep)
    assert r["named"] >= 30 and world.owner(wrong) is None and sum(world.owner(f) is not None for f in new) >= 30
    log.undo(c, n[0])
    assert {world.owner(f) for f in new} == {None} and world.owner(wrong) == world.ids[3]
