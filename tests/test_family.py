"""The family tree. All names are made up."""
import numpy as np
import pytest

from photovault.ai import family, people, store


@pytest.fixture
def conn(tmp_path):
    c = store.connect(tmp_path / "ai.db")
    yield c
    assert not c.in_transaction
    c.close()


def someone(conn, name, photos=0, hidden=0, also=()):
    pid = conn.execute("INSERT INTO person(name, hidden) VALUES (?,?)", (name, hidden)).lastrowid
    for n in range(photos):
        conn.execute("INSERT INTO face(hash,score,emb,person_id) VALUES (?,.9,?,?)", (f"{name}{n}", store.vec_to_blob(np.ones(4, np.float32), np.float32), pid))
    conn.executemany("INSERT INTO alias(person_id, name) VALUES (?,?)", [(pid, a) for a in also])
    conn.commit()
    return pid


def links(conn):
    names = dict(conn.execute("SELECT id, name FROM person").fetchall())
    return {(names[a], names[b], k) for a, b, k in family.tree(conn)["links"]}


def test_notes():
    say = family.note_of
    assert say("Ann", ["Annie", "my cousin"]) == "my cousin" and say("Bob (my nephew)") == "my nephew" and say("Carl, My Brother") == "My Brother"
    assert say("Dan (husband of my aunt)") == "husband of my aunt" and say("Mama") == "Mama" and say("Eve", ["Mom"]) == "Mom"
    assert not say("Myra Sonntag") and not say("Mason", ["Dada", "Motherwell"]) and not say("Brother Louie")
    assert [family._means(x) for x in ("my dad", "Mom", "my little sister", "my cousin", "husband of my aunt", "my brother in law", "my half brother")] \
        == ["parent", "parent", "sibling", None, None, None, None]

    for a, b in (("Bob (my nephew)", "Bob"), ("Carl, my brother", "Carl"), ("Dan Berg (husband of my aunt)", "Dan Berg"), ("Mama", "Mama"),
                 ("Ann, Annie", "Ann, Annie"), ("Eva (Berlin)", "Eva (Berlin)")):
        assert family.shown(a) == b


def test_a_note_behind_the_name_does_not_make_a_second_person(conn):
    me, ben = someone(conn, "Ida"), someone(conn, "Ben (my nephew)", 2)
    assert family.add(conn, me, "sibling", "Karl")["id"] != ben
    assert family.add(conn, me, "child", "ben")["id"] == ben
    p = next(p for p in family.tree(conn)["people"] if p["id"] == ben)
    assert p["name"] == "Ben" and p["full"] == "Ben (my nephew)"
    someone(conn, "Ben (my cousin)")
    with pytest.raises(ValueError, match="2 people"):
        family.add(conn, me, "child", "Ben")


def test_start_is_only_a_proposal(conn):
    me, dad, mom = someone(conn, "Ida", 9, also=["me"]), someone(conn, "Otto", 5, also=["My Dad"]), someone(conn, "Mama", 7)
    bro, niece = someone(conn, "Karl, my brother", 3), someone(conn, "Lia (my niece)", 1)
    someone(conn, "Secret", 4, hidden=1, also=["my sister"])
    t = family.tree(conn)
    assert t["me"] is None and t["people"] == [] and {w["id"] for w in t["waiting"]} == {dad, mom, bro, niece}
    s = t["start"]
    assert s["me"]["id"] == me and {p["id"] for p in s["parents"]} == {dad, mom} and [p["id"] for p in s["siblings"]] == [bro] and not t["links"]
    c = family.start(conn, me, [dad, mom], [bro])["change"]
    assert links(conn) == {("Otto", "Ida", "parent"), ("Mama", "Ida", "parent"), ("Otto", "Karl, my brother", "parent"),
                           ("Mama", "Karl, my brother", "parent"), ("Otto", "Mama", "partner")}
    t = family.tree(conn)
    assert t["me"] == me and [w["note"] for w in t["waiting"]] == ["my niece"] and t["start"] is None
    family.undo(conn, c)
    assert links(conn) == set() and family.tree(conn)["me"] is None


def test_siblings_share_an_unknown_parent_who_gets_a_name_later(conn):
    me = someone(conn, "Ida")
    family.set_me(conn, me)
    r = family.add(conn, me, "sibling", "Karl")
    family.add(conn, me, "sibling", "Lena")
    t = family.tree(conn)
    q = next(p for p in t["people"] if p["unknown"])
    assert q["name"] is None and len(t["people"]) == 4 and len(t["links"]) == 3
    otto = someone(conn, "Otto", 2)
    c = family.name(conn, q["id"], "otto")
    assert c["id"] == otto and {b for a, b, _ in links(conn) if a == "Otto"} == {"Ida", "Karl", "Lena"}
    assert not conn.execute("SELECT 1 FROM person WHERE name LIKE '?%'").fetchone()
    family.undo(conn, c["change"])
    assert next(p for p in family.tree(conn)["people"] if p["unknown"])["id"] == q["id"]
    a = family.add(conn, r["id"], "parent", "Mona")  # takes the place of the question mark, for all three
    assert a["others"] == 2 and len(links(conn)) == 3
    assert family.add(conn, me, "parent", "Nick")["others"] == 2 and len(links(conn)) == 6


def test_children_of_a_couple(conn):
    a, b = someone(conn, "Ann"), someone(conn, "Ben")
    family.link(conn, b, a, "partner")
    assert family.tree(conn)["links"] == [[a, b, "partner"]]
    kid = family.add(conn, b, "child", "Kim")["id"]
    assert {("Ann", "Kim", "parent"), ("Ben", "Kim", "parent")} <= links(conn)
    family.unlink(conn, a, kid, "parent")
    assert ("Ann", "Kim", "parent") not in links(conn) and ("Ben", "Kim", "parent") in links(conn)
    with pytest.raises(ValueError, match="not connected"):
        family.unlink(conn, a, kid, "parent")
    family.unlink(conn, b, a, "partner")
    assert links(conn) == {("Ben", "Kim", "parent")}


def test_what_makes_no_sense_is_refused(conn):
    gran, mum, me = someone(conn, "Gran"), someone(conn, "Mum"), someone(conn, "Ida")
    family.link(conn, gran, mum, "parent")
    family.link(conn, mum, me, "parent")
    before = family.tree(conn)
    for bad, why in (((me, gran, "parent"), "other way round"), ((me, me, "parent"), "themselves"), ((me, me, "partner"), "themselves"),
                     ((me, mum, "partner"), "parent and child"), ((me, 999, "parent"), "not there"), ((me, gran, "friend"), "Unknown")):
        with pytest.raises(ValueError, match=why):
            family.link(conn, *bad)
    family.add(conn, me, "parent", "Dad")
    with pytest.raises(ValueError, match="two parents already"):
        family.add(conn, me, "parent", "Third")
    with pytest.raises(ValueError, match="already"):
        family.add(conn, me, "parent", person=mum)
    for role, who in (("child", gran), ("sibling", me)):
        with pytest.raises(ValueError):
            family.add(conn, me, role, person=who)
    someone(conn, "Ghost", hidden=1)
    with pytest.raises(ValueError, match="hidden"):
        family.add(conn, me, "child", "ghost")
    assert not conn.execute("SELECT 1 FROM person WHERE name='Third'").fetchone()
    assert len(family.tree(conn)["links"]) == len(before["links"]) + 1


def test_siblings_who_have_parents_already(conn):
    a, b, c = (someone(conn, n) for n in ("A", "B", "C"))
    for kid, names in ((a, ("P", "Q")), (b, ("R",)), (c, ("S",))):
        for n in names:
            family.add(conn, kid, "parent", n)
    with pytest.raises(ValueError, match="different parents"):
        family.add(conn, a, "sibling", person=b)
    family.add(conn, b, "sibling", person=c)  # one each: together they are the two parents
    assert {x for x, y, _ in links(conn) if y == "B"} == {x for x, y, _ in links(conn) if y == "C"} == {"R", "S"}
    d, e = someone(conn, "D"), someone(conn, "E")
    family.add(conn, d, "sibling", person=e)  # both below a question mark
    family.add(conn, a, "sibling", person=d)
    assert {x for x, y, _ in links(conn) if y in "DE"} == {"P", "Q"} or {x for x, y, _ in links(conn) if y == "D"} == {"P", "Q"}
    assert not [p for p in family.tree(conn)["people"] if p["unknown"]]


def test_taking_off_keeps_the_others_together(conn):
    gran, mum, me = someone(conn, "Gran"), someone(conn, "Mum", 2), someone(conn, "Ida")
    family.set_me(conn, me)
    family.link(conn, gran, mum, "parent")
    family.link(conn, mum, me, "parent")
    c = family.take_off(conn, mum)["change"]
    t = family.tree(conn)
    assert [p["unknown"] for p in t["people"]].count(True) == 1 and mum not in {p["id"] for p in t["people"]} and len(t["links"]) == 2
    assert conn.execute("SELECT COUNT(*) FROM face WHERE person_id=?", (mum,)).fetchone()[0] == 2
    family.undo(conn, c)
    assert links(conn) == {("Gran", "Mum", "parent"), ("Mum", "Ida", "parent")}
    with pytest.raises(ValueError, match="something else|Something else"):
        family.undo(conn, c)
    family.take_off(conn, gran)
    assert links(conn) == {("Mum", "Ida", "parent")}
    with pytest.raises(ValueError, match="This is you"):
        family.take_off(conn, me)
    kid = family.add(conn, me, "child", "Kim")["id"]  # nobody without photos stays behind
    c = family.take_off(conn, kid)["change"]
    assert not conn.execute("SELECT 1 FROM person WHERE name='Kim'").fetchone()
    family.undo(conn, c)
    assert ("Ida", "Kim", "parent") in links(conn) and family.tree(conn)["me"] == me


def test_hidden_people_have_no_name(conn):
    me, ex = someone(conn, "Ida"), someone(conn, "Ghost", 3, hidden=1, also=["my wife"])
    family.link(conn, me, ex, "partner")
    p = next(p for p in family.tree(conn)["people"] if p["id"] == ex)
    assert p == {"id": ex, "name": None, "full": None, "also": [], "face": None, "photos": 0, "unknown": False, "hidden": True}
    assert "Ghost" not in str(family.tree(conn))


def test_joining_and_deleting_people(conn):
    me, a, twin, kid = (someone(conn, n, 1) for n in ("Ida", "Ann", "Annie", "Kim"))
    family.set_me(conn, twin)
    family.link(conn, twin, kid, "parent")
    family.link(conn, a, twin, "partner")
    family.link(conn, me, kid, "parent")
    with conn:
        family.moved(conn, twin, a)
        conn.execute("DELETE FROM person WHERE id=?", (twin,))
    assert links(conn) == {("Ann", "Kim", "parent"), ("Ida", "Kim", "parent")} and family.tree(conn)["me"] == a
    conn.execute("DELETE FROM person WHERE id=?", (kid,))
    conn.commit()
    assert family.tree(conn)["links"] == []


def test_names(conn):
    a, b = someone(conn, "Ann", also=["Annie"]), someone(conn, "Ben")
    family.link(conn, a, b, "partner")
    with pytest.raises(ValueError, match="already"):
        family.name(conn, a, "ben")
    for bad in ("", "Ann, Annie"):
        with pytest.raises(ValueError):
            family.name(conn, a, bad)
    c = family.name(conn, a, "Anna  Stone")["change"]
    assert people.find_person(conn, "anna stone") == a
    family.undo(conn, c)
    assert people.find_person(conn, "Ann") == a
    for role in ("child", "partner", "sibling"):
        with pytest.raises(ValueError, match="Type a name"):
            family.add(conn, a, role, " ")
    family.add(conn, a, "parent")
    assert [p["unknown"] for p in family.tree(conn)["people"]].count(True) == 1


def test_an_empty_place_with_faces_keeps_them(conn):
    me, anna = someone(conn, "Ida"), someone(conn, "Anna", 1)
    family.set_me(conn, me)
    family.add(conn, me, "sibling", "Karl")
    q = next(p for p in family.tree(conn)["people"] if p["unknown"])["id"]
    with pytest.raises(ValueError):
        people.name_group(conn, 1, "? 1")
    assert people.persons(conn)[0]["id"] == anna and q not in {p["id"] for p in people.persons(conn)}
    c = family.name(conn, q, "Rosa")["change"]
    someone_else = conn.execute("INSERT INTO face(hash,score,emb,person_id) VALUES ('r',.9,?,?)", (store.vec_to_blob(np.ones(4, np.float32), np.float32), q)).lastrowid
    conn.commit()
    with pytest.raises(ValueError, match="photos of this person"):
        family.undo(conn, c)
    conn.execute("UPDATE person SET name='? 1' WHERE id=?", (q,))  # the way an older undo left it
    conn.commit()
    assert q in {p["id"] for p in people.persons(conn)}  # with faces nobody is left out
    family.set_me(conn, q)
    family.name(conn, q, "Anna")
    assert conn.execute("SELECT person_id FROM face WHERE id=?", (someone_else,)).fetchone()[0] == anna
    assert family.tree(conn)["me"] == anna and people.also_called(conn, anna) == []
    new = someone(conn, "Zoe")
    assert family.tree(conn)["me"] == anna != new and not conn.execute("SELECT 1 FROM face WHERE person_id=?", (new,)).fetchone()


def test_undo_notices_what_changed_elsewhere(conn):
    me = someone(conn, "Ida")
    family.set_me(conn, me)
    rosa = family.add(conn, me, "parent", "Rosa")["id"]
    people.set_also_called(conn, rosa, ["Nana"])
    c = family.take_off(conn, rosa)["change"]  # without photos she goes away, and comes back with her nickname
    family.undo(conn, c)
    assert people.also_called(conn, rosa) == ["Nana"] and ("Rosa", "Ida", "parent") in links(conn)
    c = family.take_off(conn, rosa)["change"]
    assert someone(conn, "Tom") == rosa  # the number is given out again
    with pytest.raises(ValueError, match="changed since"):
        family.undo(conn, c)
    assert links(conn) == set()
    c = family.name(conn, me, "Ida Stone")["change"]
    people.rename_person(conn, me, "Ida Marie")
    with pytest.raises(ValueError, match="changed since"):
        family.undo(conn, c)
    assert people.find_person(conn, "Ida Marie") == me


def test_asking_again_keeps_an_empty_place(conn):
    me, lost = someone(conn, "Ida"), someone(conn, "Forgot 1", 5)
    family.set_me(conn, me)
    family.link(conn, lost, me, "parent")
    people.ask_again(conn, [(lost, "Forgot 1")])
    t = family.tree(conn)
    assert t["me"] == me and [p["unknown"] for p in t["people"]].count(True) == 1 and len(t["links"]) == 1


def test_asking_again_keeps_relatives_without_photos(conn):
    ben, lost = someone(conn, "Ben"), someone(conn, "Forgot 1", 5)
    family.set_me(conn, ben)
    family.link(conn, ben, lost, "partner")
    karl = family.add(conn, lost, "parent", "Karl")["id"]
    people.set_also_called(conn, karl, ["Grandpa Karl"])
    people.ask_again(conn, [(lost, "Forgot 1")])
    other = family.add(conn, ben, "child", "Kim")["id"]
    family.take_off(conn, other)  # the next change tidies up too
    assert people.find_person(conn, "Grandpa Karl") == karl and karl in {p["id"] for p in family.tree(conn)["people"]}
    two, three = someone(conn, "Forgot 2", 5), someone(conn, "Forgot 3", 5)
    family.link(conn, karl, two, "parent")
    family.link(conn, karl, three, "parent")
    people.ask_again(conn, [(two, "Forgot 2"), (three, "Forgot 3")])  # next to several empty places
    family.add(conn, ben, "sibling", "Lena")
    family.take_off(conn, next(p["id"] for p in family.tree(conn)["people"] if p["name"] == "Lena"))
    assert people.find_person(conn, "Grandpa Karl") == karl and len([x for x in family.tree(conn)["links"] if karl in x]) >= 2
    for bad in ("? 7", "? 1"):
        with pytest.raises(ValueError, match="Type a name"):
            family.name(conn, karl, bad)
        with pytest.raises(ValueError):
            family.add(conn, ben, "child", bad)


def test_children_of_both_partners(conn):
    a = people.person_id(conn, "Anna")
    conn.commit()
    family.set_me(conn, a)
    kids = [family.add(conn, a, "child", n)["id"] for n in ("Ben", "Cleo")]
    r = family.add(conn, a, "partner", "Dan")
    dan = r["id"]
    assert r["share"] == [[a, dan, 2]] and all(family._parents(conn, k) == [a] for k in kids)
    s = family.share(conn, a, dan)
    assert s["children"] == 2 and all(set(family._parents(conn, k)) == {a, dan} for k in kids)
    with pytest.raises(ValueError, match="already"):
        family.share(conn, a, dan)
    family.undo(conn, s["change"])
    assert all(family._parents(conn, k) == [a] for k in kids)


def test_a_child_with_one_of_several_partners(conn):
    a = people.person_id(conn, "Anna")
    conn.commit()
    family.set_me(conn, a)
    dan, eli = (family.add(conn, a, "partner", n)["id"] for n in ("Dan", "Eli"))
    one = family.add(conn, a, "child", "Ben", other=eli)["id"]
    two = family.add(conn, a, "child", "Cleo", other=0)["id"]
    assert set(family._parents(conn, one)) == {a, eli} and family._parents(conn, two) == [a]
    with pytest.raises(ValueError, match="partners"):
        family.add(conn, a, "child", "Finn", other=one)
    with pytest.raises(ValueError, match="partners"):
        family.share(conn, a, one)
    assert family.share(conn, a, dan)["children"] == 1 and set(family._parents(conn, two)) == {a, dan} and set(family._parents(conn, one)) == {a, eli}


def test_a_known_second_parent_replaces_the_unknown_one(conn):
    a = people.person_id(conn, "Anna")
    conn.commit()
    family.set_me(conn, a)
    kid = family.add(conn, a, "child", "Ben")["id"]
    family.add(conn, kid, "parent")
    assert len(family._parents(conn, kid)) == 2
    dan = family.add(conn, a, "partner", "Dan")["id"]
    assert family.share(conn, a, dan)["children"] == 1 and set(family._parents(conn, kid)) == {a, dan}
    assert not [p for p in family.tree(conn)["people"] if p["unknown"]]  # nobody needs the question mark any more
