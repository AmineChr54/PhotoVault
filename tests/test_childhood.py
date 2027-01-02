"""Childhood photos: what is offered, rough dates and their undo, and what periods show. Made-up pictures and vectors only."""
import datetime as dt
import os
import shutil
import sqlite3
import struct
import time

import pytest
from PIL import Image

from photovault.ai import childhood, family, store
from photovault.core import bestshot, config, db, edits, junk, marks, organize, periods, quarantine, scanner
from photovault.web.search import Encoder, Vectors

from .test_lighten import env, photo  # noqa: F401
from .test_web import _ids, site  # noqa: F401

DAY = dt.date(2024, 6, 1)


class Words:
    """An encoder that knows the texts at once: what is OLD points one way, what is NEW the other."""
    status = "ready"

    def __init__(self):
        self.asked = 0

    def __call__(self, text):
        self.asked += 1
        return [1.0, 0.0, 0.0] if text in childhood.OLD else [0.0, 1.0, 0.0]


def vec(score):
    """A picture with this much more of OLD than of NEW."""
    a = score / 2
    return struct.pack("<3e", .5 + a, .5 - a, (1 - (.5 + a) ** 2 - (.5 - a) ** 2) ** .5)


@pytest.fixture
def lib(tmp_path):
    conn, ai = db.connect(tmp_path / "library.db"), store.connect(tmp_path / "ai.db")

    def add(rel, score=None, date="2022-03-05 10:00:00", src="exif", camera="Phone", face=None, width=4000, kind="image", size=None):
        i = conn.execute("SELECT COALESCE(MAX(id),0)+1 FROM files").fetchone()[0]
        rel = rel.replace("/", os.sep)
        path = os.path.join("L:" + os.sep, rel)
        conn.execute("INSERT INTO files(id,path,root,rel,top,name,ext,kind,size,mtime,date_taken,date_src,camera,width,height) "
                     "VALUES (?,?,'L:',?,?,?,'.jpg',?,?,?,?,?,?,?,100)",
                     (i, path, rel, rel.split(os.sep)[0], os.path.basename(rel), kind, size or 1000 + i, 1.5e9 + i, date, src, camera, width))
        if score is not None or face is not None:
            ai.execute("INSERT INTO seen(path,size,mtime,hash) VALUES (?,1,1,?)", (path, f"h{i}"))
            ai.execute("INSERT INTO photo(hash,path) VALUES (?,?)", (f"h{i}", path))
        if score is not None:
            ai.execute("INSERT INTO embedding(hash,vec) VALUES (?,?)", (f"h{i}", vec(score)))
        if face:
            pid = ai.execute("INSERT OR IGNORE INTO person(name) VALUES (?)", (face,)) and ai.execute("SELECT id FROM person WHERE name=?", (face,)).fetchone()[0] if face != "?" else None
            ai.execute("INSERT INTO face(hash,emb,person_id) VALUES (?,x'00',?)", (f"h{i}", pid))
        conn.commit()
        ai.commit()
        return i
    yield conn, ai, add
    conn.close()
    ai.close()


def found(finder, conn, ai, **kw):
    for _ in range(200):
        r = finder.find(conn, ai, **kw)
        if r["state"] != "looking":
            return r
        time.sleep(.02)
    raise AssertionError("still looking")


# ---------- candidates ----------
def test_offers_what_looks_old_best_first(lib):
    conn, ai, add = lib
    good, best, no = add("DCIM/a.jpg", .05), add("DCIM/b.jpg", .2), add("DCIM/c.jpg", -.2)
    hidden, dated, mine = add("DCIM/d.jpg", .3), add("DCIM/e.jpg", .3), add("DCIM/f.jpg", .3)
    marks.mark(conn, [hidden], hidden=True)
    marks.set_date(conn, [dated], "2001-01-01")
    back = childhood.leave_out(conn, [mine])
    f = childhood.Finder(Vectors(), Words())
    assert f.find(conn, ai)["state"] == "looking"  # never waits
    assert found(f, conn, ai) == {"state": "ready", "ids": [best, good], "waiting": 0}
    assert no not in found(f, conn, ai, more=True)["ids"]
    childhood.bring_back(conn, back)
    assert found(f, conn, ai)["ids"] == [mine, best, good]


def test_sent_pictures_need_less_and_more_goes_further_down(lib):
    conn, ai, add = lib
    phone = add("DCIM/p.jpg", 0)
    sent = [add(n, 0, src="mtime", camera=None) for n in ("Messenger/x.jpg", "Downloads/received_123456.jpeg", "Downloads/FB_IMG_1500000.jpg",
                                                          "Downloads/12345678_998877665_1122334455_n.jpg", "Downloads/IMG-20190101-WA0001.jpg")]
    plain = add("Downloads/flower.jpg", 0, src="mtime", camera=None)
    with_camera = add("Messenger/own.jpg", 0)
    f = childhood.Finder(Vectors(), Words())
    assert set(found(f, conn, ai)["ids"]) == set(sent)
    assert set(found(f, conn, ai, more=True)["ids"]) == {*sent, phone, plain, with_camera}
    small, face = add("Messenger/small.jpg", -.01, camera=None, width=600, face="?"), add("Messenger/large.jpg", -.01, camera=None)
    for _ in range(100):
        ids = found(f, conn, ai)["ids"]
        if small in ids:
            break
        time.sleep(.02)
    assert small in ids and face not in ids  # small and with a face counts a little


def test_new_pictures_come_by_themselves_and_the_model_is_asked_once(lib):
    conn, ai, add = lib
    a, later = add("DCIM/a.jpg", .1), add("DCIM/b.jpg")
    add("DCIM/broken.jpg", face="")
    ai.execute("UPDATE photo SET status='error' WHERE hash='h3'")
    ai.commit()
    words = Words()
    f = childhood.Finder(Vectors(), words)
    assert found(f, conn, ai) == {"state": "ready", "ids": [a], "waiting": 1}  # a broken one will never be looked at
    path = conn.execute("SELECT path FROM files WHERE id=?", (later,)).fetchone()[0]
    ai.execute("INSERT INTO seen(path,hash) VALUES (?,'hx')", (path,))
    ai.execute("INSERT INTO embedding(hash,vec) VALUES ('hx',?)", (vec(.3),))
    ai.commit()
    f.find(conn, ai)
    f.thread.join()
    assert found(f, conn, ai) == {"state": "ready", "ids": [later, a], "waiting": 0}
    other = Words()
    found(childhood.Finder(Vectors(), other), conn, ai)
    assert words.asked == len(childhood.OLD) + len(childhood.NEW) and other.asked == 0


def test_says_why_there_is_nothing(lib):
    conn, ai, add = lib
    words = Words()
    f = childhood.Finder(Vectors(), words)
    assert f.find(conn, ai)["state"] == "none" and not words.asked
    add("DCIM/a.jpg", .1)

    class Off:
        status = "off"

        def __call__(self, text):
            return None
    f = childhood.Finder(Vectors(), Off())
    assert found(f, conn, ai)["state"] == "off"
    f.encoder = Words()
    assert found(f, conn, ai)["state"] == "ready"  # set up since then


def test_works_with_the_encoder_of_the_search(lib):
    conn, ai, add = lib
    a = add("DCIM/a.jpg", .1)

    class Client:
        available, broken = True, True

        def request(self, cmd, timeout, text):
            if self.broken:
                raise RuntimeError("no model")
            time.sleep(.005)
            return {"vec": [1.0, 0.0, 0.0] if text in {" ".join(t.lower().split()) for t in childhood.OLD} else [0.0, 1.0, 0.0]}

        def stop(self):
            pass
    client = Client()
    e = Encoder(client)
    f = childhood.Finder(Vectors(), e)
    assert found(f, conn, ai)["state"] == "failed"
    client.broken, e.RETRY = False, 0
    assert found(f, conn, ai)["ids"] == [a]
    e.close()


# ---------- how old ----------
def test_age_and_year_become_a_day_in_the_middle(lib):
    conn = lib[0]
    with pytest.raises(ValueError):
        childhood.day_for(None, age=2)
    for bad in ("soon", "2999-01-01", "1700-01-01"):
        with pytest.raises(ValueError):
            childhood.set_birth(conn, bad)
    childhood.set_birth(conn, "1980-02-29")
    born = childhood.birth(conn)
    assert childhood.day_for(born, age=0, today=DAY) == dt.date(1980, 8, 29)
    assert childhood.day_for(born, age=3, today=DAY).year == 1988
    assert childhood.day_for(born, year=1987, today=DAY) == dt.date(1987, 7, 2) == childhood.day_for(None, year=1987, today=DAY)
    assert childhood.day_for(born, year=1980, today=DAY) > born and childhood.day_for(born, year=2024, today=DAY) < DAY
    for year in (1979, 2030, 0, 99999):
        with pytest.raises(ValueError):
            childhood.day_for(born, year=year, today=DAY)
    assert [a["years"] for a in childhood.ages(born, DAY)][:2] == ["1980–1981", "1981–1983"]
    assert len(childhood.ages(dt.date(2018, 1, 1), DAY)) == 4  # nobody was older than they are


# ---------- rough dates ----------
def state(conn):
    return [tuple(r) for r in conn.execute(f"SELECT id, date_taken, date_src, {marks.ROUGH} FROM files ORDER BY id")]


def test_rough_dates_keep_the_order_and_undo_brings_everything_back(lib):
    conn, _, add = lib
    a = add("x/a.jpg", date="2022-03-05 10:00:09")
    b = add("x/b.jpg", date="2022-03-05 10:00:01")
    c = add("x/c.jpg", date="2021-01-01 23:59:59", src="mtime")
    d = add("x/d.jpg", date="2020-01-01 08:00:00")
    marks.set_date(conn, [a], "2019-05-05 07:08:09")  # corrected by hand before
    marks.set_caption(conn, a, "at the lake")
    before = state(conn)
    was = marks.dates_of(conn, [a, b, c])
    marks.set_date(conn, [a, b, c], "2005-11-14", rough=True)
    now = marks.dates_of(conn, [a, b, c])
    got = {r[0]: r for r in state(conn)}
    assert sorted([a, b, c], key=lambda i: got[i][1]) == [a, c, b]  # as they were: 2019, 2021, 2022
    assert all(got[i][1].startswith("2005-11-14") and got[i][2:] == ("manual", 1) for i in (a, b, c)) and got[d] == before[3]
    marks.set_date(conn, [d], "2005-11-14", rough=True)  # the next batch comes after the first
    assert state(conn)[3][1] > max(got[i][1] for i in (a, b, c))
    assert marks.put_back(conn, was, now) == 3
    assert state(conn)[:3] == before[:3] and marks.caption(conn, a) == "at the lake"
    assert conn.execute("SELECT COUNT(*) FROM rough_dates").fetchone()[0] == 1  # only d
    marks.adopt(conn)
    marks.apply_dates(conn)
    assert state(conn)[:3] == before[:3]


def test_undo_twice_and_not_over_a_newer_date(lib):
    conn, _, add = lib
    a, b = add("x/a.jpg"), add("x/b.jpg")
    steps = [state(conn)]
    undo = []
    for day in ("2005-01-01", "2009-01-01"):
        was = marks.dates_of(conn, [a, b])
        marks.set_date(conn, [a, b], day, rough=True)
        undo.append((was, marks.dates_of(conn, [a, b])))
        steps.append(state(conn))
    marks.put_back(conn, *undo.pop())
    assert state(conn) == steps[1]
    marks.set_date(conn, [a], "2010-10-10")  # now the day is known
    assert state(conn)[0][3] == 0 and state(conn)[1][3] == 1
    assert marks.put_back(conn, *undo.pop()) == 1
    assert state(conn)[0][1].startswith("2010-10-10") and state(conn)[1] == steps[0][1]


def test_rough_dates_survive_a_rescan_a_rename_and_an_edit(tmp_path):
    lib = tmp_path / "Lib"
    lib.mkdir()
    s = config.Settings(library_roots=[str(lib)], organized_root=str(lib), quarantine_dir=str(tmp_path / "Q"))
    for i in range(3):
        Image.new("RGB", (300 + i, 200), (i * 60, 90, 90)).save(lib / f"{i}.jpg")
        os.utime(lib / f"{i}.jpg", (1.6e9 + i,) * 2)
    conn = db.connect(tmp_path / "library.db")
    scanner.scan(s, conn=conn)
    original, files = state(conn), [(lib / f"{i}.jpg").read_bytes() for i in range(3)]
    ids = [r[0] for r in original]
    was = marks.dates_of(conn, ids)
    marks.set_date(conn, ids, "2004-04-04", rough=True)
    now, dated = marks.dates_of(conn, ids), state(conn)
    db.set_meta(conn, "index_version", "0")  # everything is read again
    scanner.scan(s, conn=conn)
    assert state(conn) == dated and [(lib / f"{i}.jpg").read_bytes() for i in range(3)] == files
    copy = edits.save_copy(conn, s, ids[0], {"rotate": 90})
    assert conn.execute(f"SELECT {marks.ROUGH}, substr(date_taken,1,10) FROM files WHERE path=?", (copy,)).fetchone()[:] == (1, "2004-04-04")
    os.rename(lib / "2.jpg", lib / "other.jpg")
    scanner.scan(s, conn=conn)
    assert conn.execute(f"SELECT {marks.ROUGH} FROM files WHERE name='other.jpg'").fetchone()[0] == 1
    assert marks.put_back(conn, was, now) == 3
    scanner.scan(s, conn=conn)
    assert {r["date_src"] for r in conn.execute("SELECT date_src FROM files WHERE path<>?", (copy,))} == {"mtime"}
    assert sorted(r["date_taken"] for r in conn.execute("SELECT date_taken FROM files WHERE path<>?", (copy,))) == sorted(r[1] for r in original)
    conn.close()


# ---------- periods ----------
def dates(env):  # noqa: F811
    return [tuple(r) for r in env.conn.execute(f"SELECT name, date_taken, date_src, {marks.ROUGH} FROM files ORDER BY name")]


@pytest.mark.parametrize("by_hand", [False, True])
@pytest.mark.parametrize("lighter_first", [False, True])
def test_undo_finds_the_photo_after_it_was_made_lighter_or_got_its_original_back(env, by_hand, lighter_first):  # noqa: F811
    i = env.row(env.add("a.jpg"))["id"]
    if by_hand:
        marks.set_date(env.conn, [i], "2019-02-03 04:05:06")
    before = dates(env)
    op = env.run()["op"] if lighter_first else None
    undo = marks.set_rough(env.conn, [i], "2005-11-14")
    assert dates(env)[0][1:] == ("2005-11-14 00:00:00", "manual", 1)
    if lighter_first:
        env.undo(op)
    else:
        op = env.run()["op"]
        assert op
    assert dates(env)[0][3] == 1
    assert marks.put_back(env.conn, *undo) == 1 and dates(env) == before
    env.index()
    assert dates(env) == before
    if not lighter_first:
        env.undo(op)
        env.index()
        assert dates(env) == before


def test_undo_keeps_a_day_that_was_confirmed_by_hand(lib):
    conn, _, add = lib
    a, b = add("x/a.jpg"), add("x/b.jpg")
    before = state(conn)
    undo = marks.set_rough(conn, [a, b], "2005-11-14")
    marks.set_date(conn, [a], "2005-11-14")  # the same day, and now it is sure
    sure = state(conn)[0]
    assert sure[3] == 0
    assert marks.put_back(conn, *undo) == 1 and state(conn) == [sure, before[1]]


def test_a_day_confirmed_on_the_lighter_copy_is_sure_for_the_original_too(env):  # noqa: F811
    i = env.row(env.add("a.jpg"))["id"]
    undo = marks.set_rough(env.conn, [i], "2005-11-14")
    op = env.run()["op"]
    marks.set_date(env.conn, [i], "2005-11-14")
    env.undo(op)
    sure = dates(env)
    assert sure[0][1].startswith("2005-11-14") and sure[0][3] == 0
    assert marks.put_back(env.conn, *undo) == 0 and dates(env) == sure


def test_undo_reaches_both_of_two_identical_files_if_one_was_made_lighter(env):  # noqa: F811
    p = env.add("a.jpg")
    (env.lib / "sub").mkdir()
    shutil.copy2(p, env.lib / "sub" / "b.jpg")
    env.index()
    before, i = dates(env), env.row(p)["id"]
    undo = marks.set_rough(env.conn, [i], "2005-11-14")
    op = env.run(ids=[i])["op"]
    assert len({r[0] for r in env.conn.execute("SELECT size FROM files")}) == 2 and [d[3] for d in dates(env)] == [1, 1]
    assert marks.put_back(env.conn, *undo) == 2 and dates(env) == before
    env.undo(op)
    env.index()
    assert dates(env) == before


@pytest.mark.parametrize("rough", [False, True])
def test_old_marks_do_not_come_back_when_an_original_is_set_aside_again(env, rough):  # noqa: F811
    p, conn = env.add("a.jpg"), env.conn
    i = env.row(p)["id"]
    if rough:
        undo = marks.set_rough(conn, [i], "2005-11-14")
    else:
        marks.set_date(conn, [i], "2001-01-01 01:01:01")
        marks.mark(conn, [i], hidden=True)
    env.undo(env.run()["op"])
    i = env.row(p)["id"]
    if rough:
        marks.put_back(conn, *undo)
    else:
        marks.set_date(conn, [i], "2002-02-02 02:02:02")
        marks.mark(conn, [i], hidden=False)

    def look():
        return dates(env), conn.execute(f"SELECT COUNT(*) FROM files WHERE {marks.HIDDEN}").fetchone()[0]
    before = look()
    assert before[1] == 0
    env.undo(quarantine.quarantine_files(conn, env.s, [(p, None)], "x", "x")["op"], raw=True)
    assert look() == before


def test_an_original_restored_next_to_its_lighter_copy_has_a_rough_date_too(env):  # noqa: F811
    i = env.row(env.add("a.jpg"))["id"]
    env.run()
    marks.set_rough(env.conn, [i], "2005-11-14")
    quarantine.restore(env.conn, env.s, [r[0] for r in env.conn.execute("SELECT id FROM quarantine WHERE state='in'")])
    env.index()
    assert [(d[1][:10], d[3]) for d in dates(env)] == [("2005-11-14", 1)] * 2


def test_undo_says_if_there_was_nothing_to_undo_and_works_once_the_photos_are_back(lib):
    conn, _, add = lib
    a = add("x/a.jpg")
    before, row = state(conn), tuple(conn.execute("SELECT * FROM files").fetchone())
    undo = marks.set_rough(conn, [a], "2005-11-14")
    conn.execute("DELETE FROM files")  # set aside
    conn.commit()
    assert marks.put_back(conn, *undo) == 0 and not conn.in_transaction
    conn.execute(f"INSERT INTO files VALUES ({','.join('?' * len(row))})", row)
    marks.apply_dates(conn)
    conn.commit()
    assert state(conn)[0][3] == 1
    assert marks.put_back(conn, *undo) == 1 and state(conn) == before


def test_nobody_sets_a_date_between_looking_and_writing(tmp_path, lib, monkeypatch):
    conn, _, add = lib
    a = add("x/a.jpg")
    before, other, real, late = state(conn), db.connect(tmp_path / "library.db"), marks._follow, []
    other.execute("PRAGMA busy_timeout=50")

    def follow(*args):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            marks.set_date(other, [a], "2010-10-10")
        other.rollback()
        late.append(1)
        return real(*args)
    monkeypatch.setattr(marks, "_follow", follow)
    undo = marks.set_rough(conn, [a], "2005-11-14")
    assert marks.put_back(conn, *undo) == 1 and late == [1] and state(conn) == before
    monkeypatch.setattr(marks, "_set_date", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        marks.set_rough(conn, [a], "2005-11-14")
    assert not conn.in_transaction and state(conn) == before
    other.close()


def test_rough_dates_are_no_burst(tmp_path):
    s = config.Settings(library_roots=[str(tmp_path / "L")], organized_root=str(tmp_path / "O"), quarantine_dir=str(tmp_path / "Q"))
    (tmp_path / "L").mkdir()
    for i in range(4):
        Image.linear_gradient("L").resize((400 + i, 300)).save(tmp_path / "L" / f"p{i}.jpg")
        os.utime(tmp_path / "L" / f"p{i}.jpg", (1.5e9 + i * 9e6,) * 2)
    conn = db.connect(tmp_path / "l.db")
    scanner.scan(s, conn=conn)
    ids = [r[0] for r in conn.execute("SELECT id FROM files")]
    marks.set_rough(conn, ids, "2005-07-02")
    assert bestshot._candidates(conn) == []
    marks.set_date(conn, ids, "2005-07-02 10:00:00")  # the same with a real time
    assert len(bestshot._candidates(conn)) == 4
    conn.close()


def test_sorting_into_folders_takes_only_the_year_of_a_rough_date(tmp_path):
    lib, org = tmp_path / "L", tmp_path / "O"  # noqa: F811
    s = config.Settings(library_roots=[str(lib)], organized_root=str(org), quarantine_dir=str(tmp_path / "Q"))
    s.category_for = lambda top: "curated" if top == "Lisbon trip" else "raw"
    for n in range(5):
        photo(str(lib / "DCIM" / f"p{n}.jpg"), date=None, mtime=1.6e9 + n)
        photo(str(lib / "Lisbon trip" / f"t{n}.jpg"), date=f"2022:07:0{n + 1} 10:00:00", mtime=1.61e9 + n)
    conn = db.connect(tmp_path / "l.db")
    scanner.scan(s, conn=conn)

    def ids(like):
        return [r[0] for r in conn.execute("SELECT id FROM files WHERE name LIKE ? ORDER BY name", (like,))]

    def folders():
        return {os.path.relpath(os.path.dirname(x["dst"]), org).replace(os.sep, "/") for x in organize.build_plan(conn, s)["items"]}
    assert folders() == {"_No date/DCIM", "2022/2022-07 Lisbon trip"}
    marks.set_rough(conn, ids("p%"), "2005-07-02")
    marks.set_rough(conn, ids("t%")[:4], "2005-07-02")  # the one with a real date says where the folder goes
    assert folders() == {"2005", "2022/2022-07 Lisbon trip"}
    marks.set_rough(conn, ids("t%"), "2005-07-02")
    assert folders() == {"2005", "2005/2005 Lisbon trip"}
    conn.close()


def test_a_favourite_does_not_change_what_the_others_are(lib):
    conn, ai, add = lib
    old = [add(f"Cam/{i}.jpg", date=f"2005-07-{i + 1:02} 10:00:00", camera="Old Cam", face="") for i in range(junk.OWN)]
    for i in range(junk.OWN):
        add(f"DCIM/{i}.jpg", date=f"2016-12-{i + 1:02} 10:00:00", face="")
    before = junk.no_memories(conn, childhood.faces(ai))
    assert before == (set(), "2005-07-01")
    marks.mark(conn, old[:1], favorite=True)
    assert junk.no_memories(conn, childhood.faces(ai)) == before
    marks.set_rough(conn, old[1:3], "2004-07-01")
    assert junk.no_memories(conn, childhood.faces(ai)) == before


def test_web_pictures_do_not_fill_the_time_before_the_first_camera(lib):
    conn, ai, add = lib
    for i in range(junk.OWN):
        add(f"DCIM/{i}.jpg", date=f"2016-12-{i + 1:02} 10:00:00", face="")
    web = [add("Pics/a.jpg", date="2009-01-01 10:00:00", camera="Studio X", face=""), add("Pics/b.jpg", date="2008-01-01 10:00:00", camera=None),
           add("Pics/c.jpg", date="2008-02-01 10:00:00", camera=None, face="?"), add("Wallpapers/d.jpg", date="2012-01-01 10:00:00", camera="Studio X", face="?"),
           add("Wallpapers/e.jpg", date="2018-01-01 10:00:00", camera=None), add("Screenshots/f.jpg", date="2018-01-02 10:00:00", camera=None)]
    kept = [add("Pics/known.jpg", date="2009-02-01 10:00:00", camera=None, face="Sam"), add("Pics/face.jpg", date="2009-03-01 10:00:00", camera="Old Cam", face="?"),
            add("Messenger/face.jpg", date="2009-04-01 10:00:00", camera=None, face="?"), add("Messenger/none.jpg", date="2009-04-02 10:00:00", camera=None, face=""),
            add("Scans/2009-05-01.jpg", date="2009-05-01 10:00:00", src="filename", camera=None, face=""), add("Pics/unseen.jpg", date="2009-06-01 10:00:00", camera="Old Cam 2"),
            add("Sent/IMG-20180301-WA0001.jpg", date="2018-03-01 10:00:00", src="filename", camera=None, face=""), add("Pics/later.jpg", date="2018-04-01 10:00:00", camera=None, face="")]
    liked = add("Wallpapers/liked.jpg", date="2018-01-03 10:00:00", camera=None)
    marks.mark(conn, [liked], favorite=True)
    odd, first = junk.no_memories(conn, childhood.faces(ai))
    assert odd == set(web) and first == "2016-12-01" and not odd & {*kept, liked}
    periods.save(conn, "Web", "2008-01-01", "2008-12-31")
    periods.save(conn, "School", "2009-01-01", "2009-12-31")
    got = {p["name"]: p for p in periods.listing(conn, odd=odd)}
    assert (got["Web"]["count"], got["Web"]["photos"], got["Web"]["cover"], len(got["Web"]["others"])) == (0, 0, None, 2)
    assert got["School"]["count"] == 6 and got["School"]["others"] == [web[0]]
    assert periods.listing(conn)[0]["others"] == []
    day = dt.date(2024, 1, 1)
    assert [d["day"][:4] for d in periods.on_this_day(conn, day)] == ["2018", "2012", "2009", "2008"] and periods.on_this_day(conn, day, odd=odd) == []
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == junk.OWN + len(web) + len(kept) + 1


def test_scanned_prints_with_their_real_date_stay(lib):
    conn, ai, add = lib
    for i in range(junk.OWN):
        add(f"DCIM/{i}.jpg", date=f"2016-12-{i + 1:02} 10:00:00")
        add(f"Album/{i}.jpg", date=f"1995-05-{i + 1:02} 10:00:00", camera=None, face="?")
    assert junk.no_memories(conn, childhood.faces(ai))[0] == set()


def test_no_own_camera_means_nothing_is_early(lib):
    conn, ai, add = lib
    add("Pics/a.jpg", date="2009-01-01 10:00:00", camera="Studio X", face="")
    assert junk.no_memories(conn, childhood.faces(ai)) == (set(), None)


def test_a_rough_day_is_no_anniversary_and_lands_in_its_chapter(lib):
    conn, _, add = lib
    a = add("x/a.jpg")
    marks.set_date(conn, [a], "2005-06-01", rough=True)
    assert periods.on_this_day(conn, DAY) == []
    trip, school = periods.save(conn, "Trip", "2005-05-01", "2005-07-01", "trip"), periods.save(conn, "School", "2004-01-01", "2010-01-01")
    assert periods.at(conn, "2005-06-01") == school and periods.at(conn, "2011-01-01") is None and trip
    assert periods.listing(conn)[1]["cover"] == a


# ---------- the page ----------
def test_page_dates_leaves_out_and_undoes(site):  # noqa: F811
    ask, app, conn, _ = site
    app.young = childhood.Finder(Vectors(), Words())
    ids = _ids(ask, conn)
    ai = store.connect()
    for n, i in ids.items():
        ai.execute("INSERT INTO seen(path,hash) SELECT ?, ?", (conn.execute("SELECT path FROM files WHERE id=?", (i,)).fetchone()[0], n))
        ai.execute("INSERT INTO embedding(hash,vec) VALUES (?,?)", (n, vec(.2)))
    ai.commit()
    for _ in range(100):
        r = ask("/api/childhood")[1]
        if r["state"] == "ready":
            break
        time.sleep(.02)
    assert set(r["ids"]) == set(ids.values()) and r["born"] is None
    post = lambda name, **b: ask("/api/" + name, "POST", {"lib": ask.lib, **b})
    a, b = ids["a.jpg"], ids["b.jpg"]
    before = state(conn)
    assert post("date_childhood", ids=[a], age=3)[0].status == 400  # nobody knows when that was
    assert post("set_birth", date="2000-01-01")[0].status == 200
    done = post("date_childhood", ids=[a, b], age=3)[1]
    assert (done["count"], done["year"], done["period"]) == (2, 2008, None)
    assert set(ask("/api/childhood")[1]["ids"]) == set(ids.values()) - {a, b}
    assert ask(f"/api/item?id={a}")[1]["rough"] is True
    t = ask("/api/timeline")[1]
    assert {i for i, x in zip(t["id"], t["rough"]) if x} == {a, b}
    assert post("undo_childhood", undo=done["undo"])[1] == {"count": 2, "of": 2} and state(conn) == before
    assert post("undo_childhood", undo=done["undo"])[0].status == 400
    no = post("not_childhood", ids=[a])[1]
    assert a not in ask("/api/childhood")[1]["ids"]
    post("undo_childhood", undo=no["undo"])
    assert a in ask("/api/childhood")[1]["ids"]
    assert post("date_childhood", ids=[a], year=1999)[0].status == 400 and state(conn) == before


def test_life_says_which_periods_are_childhood(site):  # noqa: F811
    ask, _, conn, _ = site
    periods.save(conn, "School", "2006-01-01", "2010-12-31")
    periods.save(conn, "Now", "2019-01-01")
    _ids(ask, conn)
    life = lambda: {p["name"]: (p["childhood"], p["photos"]) for p in ask("/api/periods")[1]["periods"]}
    assert life() == {"School": (False, 0), "Now": (False, 3)}  # no own camera, no date of birth: nobody can tell
    ask("/api/set_birth", "POST", {"date": "2000-01-01"})
    assert life() == {"School": (True, 0), "Now": (False, 3)}


# ---------- Life shows the user as a child
def test_which_chapters_are_their_childhood():
    born, today = dt.date(1994, 3, 1), dt.date(2024, 1, 1)

    def own(a, b, kind="chapter", born=born, first=None):
        return childhood.is_own(born, first, {"first_day": a, "last_day": b, "kind": kind}, today)
    assert own("1994-03-01", "1999-12-31") and own("2000-09-01", "2006-06-30") and own("2006-09-01", "2009-06-30")
    assert own("1990-01-01", "1994-12-31") and not own("1985-01-01", "1993-12-31")  # before they were born
    assert not own("2008-09-01", "2012-06-30") and not own("2009-09-01", "2013-06-30")  # high school
    assert not own("1994-03-01", None) and own("1994-03-01", None, born=dt.date(2014, 1, 1))  # still going on
    assert not own("2001-07-01", "2001-07-14", kind="trip")
    assert own("2001-01-01", "2002-01-01", born=None, first="2006-05-01")  # no date of birth: before their first camera
    assert not own("2001-01-01", "2007-01-01", born=None, first="2006-05-01") and not own("2001-01-01", None, born=None, first="2006-05-01")
    assert not own("2001-01-01", "2002-01-01", born=None)


def test_the_user_is_told_from_others_with_a_name(lib):
    conn, ai, add = lib
    for name, face in (("me", "Sam"), ("brother", "Alex"), ("stranger", "?"), ("view", "")):
        add(f"x/{name}.jpg", face=face)
    who = lambda: {os.path.basename(p)[:-4]: f for p, f in childhood.faces(ai).items()}
    assert who() == {"me": "known", "brother": "known", "stranger": "some", "view": "none"}
    sam = ai.execute("SELECT id FROM person WHERE name='Sam'").fetchone()[0]
    h = ai.execute("SELECT hash FROM face WHERE person_id<>? AND person_id IS NOT NULL", (sam,)).fetchone()[0]
    before = junk.no_memories(conn, childhood.faces(ai))
    family.set_me(ai, sam)
    assert who() == {"me": "me", "brother": "known", "stranger": "some", "view": "none"} and junk.no_memories(conn, childhood.faces(ai)) == before
    ai.execute("INSERT INTO face(hash, emb, person_id) VALUES (?, x'00', ?)", (h, sam))  # both are in it
    assert who()["brother"] == "me"
