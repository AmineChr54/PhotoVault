"""The AI still knows a photo after its file was moved, and somebody who is hidden never comes back that way. Made-up files only."""
import datetime as dt
import itertools
import os
import shutil
import sqlite3
import threading
import time

import pytest

from photovault.ai import moved, people, store
from photovault.core import config, db, journal, lighten, marks, organize, periods, quarantine, scanner

from .test_web import site  # noqa: F401


class Env:
    def __init__(self, tmp):
        self.lib, self.n = tmp / "Library", itertools.count(1)
        self.s = config.Settings(library_roots=[str(self.lib)], organized_root=str(self.lib), quarantine_dir=str(tmp / "_Q"), backup_sources=[], backup_target="")
        self.lib.mkdir()
        self.conn, self.ai = db.connect(), store.connect()

    def add(self, name, person=None, data=None, looked=True):
        """A file the library knows, and if looked the AI too: with a face of this person and a tag."""
        p, n = self.lib / name, next(self.n)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data or b"x" * (100 + n))
        os.utime(p, (1_600_000_000 + n,) * 2)
        self.scan()
        if looked:
            self.look(str(p), f"h{n}", person)
        return str(p)

    def look(self, p, h, person=None):
        st = os.stat(p)
        self.ai.execute("INSERT OR REPLACE INTO seen VALUES (?,?,?,?)", (p, st.st_size, st.st_mtime, h))
        self.ai.execute("INSERT OR IGNORE INTO photo(hash, path, size, mtime) VALUES (?,?,?,?)", (h, p, st.st_size, st.st_mtime))
        self.ai.execute("INSERT OR IGNORE INTO embedding VALUES (?, x'00')", (h,))
        if person:
            self.ai.execute("INSERT OR IGNORE INTO person(name) VALUES (?)", (person,))
            self.ai.execute("INSERT INTO face(hash, emb, person_id) SELECT ?, x'00', id FROM person WHERE name=?", (h, person))
        self.ai.commit()

    def scan(self):
        scanner.scan(self.s, conn=self.conn)
        self.conn.execute("UPDATE files SET kind='image', camera='Cam', date_src='exif', date_taken='2019-07-10 10:00:00'")
        self.conn.commit()

    def organize(self, *pairs):
        pairs = [(str(a), str(self.lib / b)) for a, b in pairs]
        return organize.apply(self.conn, self.s, {"items": [{"src": a, "dst": b, "size": os.path.getsize(a) if os.path.exists(a) else None} for a, b in pairs]})["op"]

    def undo(self, op):
        return journal.undo(self.conn, op, self.s.library_roots, [self.s.quarantine_dir])

    def who(self, name):
        return [p["name"] for p in people.in_photo(self.ai, str(self.lib / name))]

    def seen(self):
        return {os.path.relpath(r["path"], self.lib): r["hash"] for r in self.ai.execute("SELECT path, hash FROM seen")}

    def hide(self, name):
        self.ai.execute("UPDATE person SET hidden=1 WHERE name=?", (name,))
        self.ai.commit()

    def today(self, pool=None):
        """Names of what "this day" counts as not hidden."""
        without = marks.with_lighter(self.conn, people.hidden_files(self.ai))
        return sum(d["count"] for d in periods.on_this_day(self.conn, dt.date(2024, 7, 10), without=without, pool=pool))


@pytest.fixture
def env(tmp_path, monkeypatch):
    from photovault.ai import paths
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "home")
    monkeypatch.setattr(config, "DB_FILE", tmp_path / "home" / "library.db")
    monkeypatch.setattr(paths, "AI_DB", tmp_path / "home" / "ai" / "ai.db")
    e = Env(tmp_path)
    yield e
    e.conn.close()
    e.ai.close()


def test_a_chain_of_moves_and_undo(env):
    a, other = env.add("a.jpg", "Ann"), env.add("o.jpg", "Bob")
    f = moved.Follower()
    assert f.catch_up() == 0 and env.who("a.jpg") == ["Ann"]
    ops = [env.organize((a, "x/b.jpg"))]
    assert f.catch_up() == 1 and env.who("x/b.jpg".replace("/", os.sep)) == ["Ann"]
    ops += [env.organize((env.lib / "x" / "b.jpg", "y/c.jpg")), env.organize((env.lib / "y" / "c.jpg", "z/d.jpg"))]  # two at once
    assert f.catch_up() == 1 and env.seen() == {os.path.join("z", "d.jpg"): "h1", "o.jpg": "h2"}
    assert env.ai.execute("SELECT path FROM photo WHERE hash='h1'").fetchone()[0] == str(env.lib / "z" / "d.jpg")  # the classic window goes by this
    for op in reversed(ops):
        assert env.undo(op)["restored"] == 1
    assert f.catch_up() == 1 and env.seen() == {"a.jpg": "h1", "o.jpg": "h2"} and env.who("a.jpg") == ["Ann"] and os.path.exists(other)
    assert f.catch_up() == 0


def test_two_files_swap_their_names(env):
    a, b = env.add("a.jpg", "Ann"), env.add("b.jpg", "Bob")
    env.organize((a, "t.jpg"), (b, "a.jpg"), (env.lib / "t.jpg", "b.jpg"))
    assert moved.Follower().catch_up() == 2
    assert env.seen() == {"a.jpg": "h2", "b.jpg": "h1"} and env.who("a.jpg") == ["Bob"] and env.who("b.jpg") == ["Ann"]
    assert dict(env.ai.execute("SELECT hash, path FROM photo").fetchall()) == {"h1": b, "h2": a}


def test_a_new_file_at_an_old_path_gets_nothing_from_the_one_before(env):
    a = env.add("a.jpg", "Ann")
    env.organize((a, "b.jpg"))
    env.add("a.jpg", looked=False)
    assert moved.Follower().catch_up() == 1
    assert env.seen() == {"b.jpg": "h1"} and env.who("a.jpg") == [] and people.faces_in(env.ai, a) is None


def test_a_file_that_was_only_changed_keeps_its_people_until_the_ai_looks(env):
    a, c = env.add("a.jpg", "Ann"), str(env.lib / "c.jpg")
    shutil.copy2(a, c)
    env.scan()
    env.look(c, "h1")
    with open(a, "ab") as fh:
        fh.write(b"turned")
    env.scan()
    env.organize((c, "d.jpg"))
    assert moved.Follower().catch_up() == 1  # the copy
    env.hide("Ann")
    assert env.who("a.jpg") == [] and env.seen()["a.jpg"] == "h1" and env.today() == 0


def test_only_upper_and_lower_case(env):
    a = env.add("a.jpg", "Ann")
    os.rename(a, env.lib / "A.JPG")
    env.scan()
    assert moved.Follower().catch_up() == 1 and env.seen() == {"A.JPG": "h1"} and env.who("A.JPG") == ["Ann"]


def test_moved_by_hand_and_found_by_the_scanner(env):
    a = env.add("a.jpg", "Ann")
    os.makedirs(env.lib / "new")
    os.rename(a, env.lib / "new" / "other name.jpg")
    env.scan()
    assert moved.Follower().catch_up() == 1 and env.seen() == {os.path.join("new", "other name.jpg"): "h1"}


def _lighter(env, path, size=50):
    """What lighten leaves in library.db after a swap, before anybody tells the AI."""
    st = os.stat(path)
    was = env.conn.execute(f"SELECT {marks.KEY} FROM files WHERE path=?", (path,)).fetchone()[0]
    with open(path, "wb") as fh:
        fh.write(b"l" * size)
    os.utime(path, (st.st_atime, st.st_mtime))
    env.conn.execute("UPDATE files SET size=? WHERE path=?", (size, path))
    env.conn.execute("INSERT INTO lightened(op_id,path,key,was,size,mtime,hash,orig_size,orig_mtime,orig_hash,stage,qpath,drive,ts,state) "
                     f"SELECT 0, path, {marks.KEY}, ?, size, mtime, 'light', ?, mtime, ?, 's', 'q', 'd', 0, 'in' FROM files WHERE path=?",
                     (was, st.st_size, env.ai.execute("SELECT hash FROM seen WHERE path=?", (path,)).fetchone()[0], path))
    env.conn.commit()


@pytest.mark.parametrize("linked", [True, False])
def test_made_lighter_and_then_moved(env, linked):
    a = env.add("a.jpg", "Ann")
    _lighter(env, a)
    if linked:
        assert lighten.link_ai(env.conn, env.ai) == 1
    op = env.organize((a, "b.jpg"))
    env.hide("Ann")
    assert env.today() == 0  # also before anybody told the AI
    assert moved.Follower().catch_up() == 1 and env.seen() == {"b.jpg": "h1"} and env.today() == 0
    assert lighten.link_ai(env.conn, env.ai) == 0  # says the same
    env.undo(op)
    assert env.today() == 0 and moved.Follower().catch_up() == 1 and env.seen() == {"a.jpg": "h1"}


def test_twins_and_one_of_them_moved_or_set_aside(env):
    a = env.add("a.jpg", "Ann")
    c = str(env.lib / "c.jpg")
    shutil.copy2(a, c)
    env.scan()
    env.look(c, "h1")
    f = moved.Follower()
    op = env.organize((a, "b.jpg"))
    assert f.catch_up() == 1 and env.seen() == {"b.jpg": "h1", "c.jpg": "h1"}
    env.undo(op)
    assert f.catch_up() == 1 and env.seen() == {"a.jpg": "h1", "c.jpg": "h1"}
    quarantine.quarantine_files(env.conn, env.s, [(a, c)], "duplicate", "Duplicates")
    f.catch_up()
    env.add("a.jpg")  # something else is there by now, and the AI has looked at it
    env.organize((c, "d.jpg"))
    f.catch_up()
    ids = [r[0] for r in env.conn.execute("SELECT id FROM quarantine WHERE state='in'")]
    assert quarantine.restore(env.conn, env.s, ids)["restored"] == 1
    f.catch_up()
    assert env.seen()["d.jpg"] == "h1" and env.who("d.jpg") == ["Ann"] and env.who("a.jpg") == []
    assert "a_1.jpg" not in env.seen()  # it has the size and time of d.jpg, but a name nobody knows: the AI looks
    env.hide("Ann")
    assert env.today() == 1  # only the other one, also until then


def test_back_from_quarantine_while_the_ai_looked_at_another_file_there(env):
    a = env.add("a.jpg", "Ann")
    env.hide("Ann")
    quarantine.quarantine_files(env.conn, env.s, [(a, None)], "odd", "Set aside")
    env.add("a.jpg")
    env.ai.execute("DELETE FROM photo WHERE hash='h1'")  # even if only the note about the old path knows it
    env.ai.commit()
    assert env.today() == 1
    quarantine.restore(env.conn, env.s, [r[0] for r in env.conn.execute("SELECT id FROM quarantine")])
    assert os.path.exists(env.lib / "a_1.jpg")
    assert env.today() == 1 and moved.Follower().catch_up() == 1 and env.seen()["a_1.jpg"] == "h1" and env.today() == 1


def test_different_photos_with_the_same_size_and_time(env):
    a, b = env.add("a.jpg", "Ann", b"1" * 500), env.add("b.jpg", "Bob", b"2" * 500)
    os.utime(b, (os.stat(a).st_atime, os.stat(a).st_mtime))
    env.scan()
    env.look(b, "h2")
    env.ai.execute("DELETE FROM photo")
    env.ai.execute("DELETE FROM seen_before")
    env.ai.commit()
    env.organize((a, "x/a.jpg"), (b, "x/other.jpg"))
    assert moved.Follower().catch_up() == 2 and env.who(os.path.join("x", "a.jpg")) == ["Ann"] and env.who(os.path.join("x", "other.jpg")) == ["Bob"]
    env.hide("Ann")
    assert env.today() == 0  # in doubt both are left out


def _same_time(env, a, b):
    os.utime(b, (os.stat(a).st_atime, os.stat(a).st_mtime))
    env.scan()


def test_a_photo_the_ai_has_not_read_gets_nothing_from_one_with_the_same_size_and_time(env):
    a, b = env.add("one/a.jpg", "Ann", b"1" * 500), env.add("two/b.jpg", looked=False, data=b"2" * 500)
    _same_time(env, a, b)
    f, name = moved.Follower(), lambda *x: os.path.join(*x)
    assert f.catch_up() == 0 and env.seen() == {name("one", "a.jpg"): "h1"}  # so the AI reads the other one
    op = env.organize((a, "x/new name.jpg"), (b, "x/a.jpg"))  # the list of moves knows better than the name
    assert f.catch_up() == 1 and env.seen() == {name("x", "new name.jpg"): "h1"}
    env.undo(op)
    assert f.catch_up() == 1 and env.seen() == {name("one", "a.jpg"): "h1"}
    os.makedirs(env.lib / "y")
    os.rename(a, env.lib / "y" / "A.JPG")  # by hand: then the name has to do
    os.rename(b, env.lib / "y" / "c.jpg")
    env.scan()
    assert f.catch_up() == 1 and env.seen() == {name("y", "A.JPG"): "h1"}


def _change(env, p):
    with open(p, "ab") as fh:
        fh.write(b"turned")
    env.scan()


@pytest.mark.parametrize("told", [True, False])
def test_changed_and_then_moved_before_the_ai_looked_again(env, told):
    """told: the AI hears of each step, or only of all together."""
    a, f = env.add("a.jpg", "Ann"), moved.Follower()
    env.hide("Ann")
    _change(env, a)

    def check(name):
        if told:
            f.catch_up()
            assert env.seen() == {name: "h1"} and env.today() == 0
    check("a.jpg")
    ops = [env.organize((a, "b.jpg"))]
    check("b.jpg")
    ops += [env.organize((env.lib / "b.jpg", "c.jpg"))]
    check("c.jpg")
    _change(env, env.lib / "c.jpg")
    check("c.jpg")
    f.catch_up()
    assert env.seen() == {"c.jpg": "h1"} and env.today() == 0
    st = os.stat(env.lib / "c.jpg")
    assert env.ai.execute("SELECT size FROM seen").fetchone()[0] != st.st_size  # the AI still has to look at it
    for op, name in zip(reversed(ops), ("b.jpg", "a.jpg")):
        env.undo(op)
        check(name)
    f.catch_up()
    assert env.seen() == {"a.jpg": "h1"} and env.today() == 0


def test_changed_and_moved_while_an_unchanged_copy_is_still_there(env):
    a, c = env.add("a.jpg", "Ann"), str(env.lib / "c.jpg")
    shutil.copy2(a, c)
    env.scan()
    env.look(c, "h1")
    _change(env, a)
    env.organize((a, "b.jpg"))
    env.hide("Ann")
    assert moved.Follower().catch_up() == 1 and env.seen() == {"b.jpg": "h1", "c.jpg": "h1"} and env.today() == 0


def test_changed_moved_and_another_file_took_its_place(env):
    a, c = env.add("a.jpg", "Ann"), env.add("c.jpg", "Bob")
    _change(env, a)
    env.organize((a, "b.jpg"), (c, "a.jpg"))
    env.add("c.jpg", looked=False)
    f = moved.Follower()
    assert f.catch_up() == 2 and env.seen() == {"a.jpg": "h2", "b.jpg": "h1"}
    os.remove(env.lib / "a.jpg")
    env.scan()
    f.catch_up()
    assert env.who("c.jpg") == []  # a new one, although the list of moves knows its path and Bob's photo is gone


def test_changed_moved_and_an_undo_that_left_a_file_behind(env):
    a, b = env.add("a.jpg", "Ann"), env.add("b.jpg", "Bob")
    _change(env, a)
    op, f = env.organize((a, "x/a.jpg"), (b, "x/b.jpg")), moved.Follower()
    f.catch_up()
    (env.lib / "b.jpg").write_bytes(b"in the way")
    assert env.undo(op)["left"] == 1
    f.catch_up()
    env.hide("Ann")
    assert env.seen()["a.jpg"] == "h1" and env.today() == 1


def test_a_crash_between_the_two_databases(env, monkeypatch):
    a, b = env.add("a.jpg", "Ann"), env.add("b.jpg", "Bob")
    env.hide("Ann")
    env.organize((a, "x/a.jpg"), (b, "x/b.jpg"))
    before, f = env.seen(), moved.Follower()
    real = moved._follow

    def cut(lib, ai):
        real(lib, ai)
        raise sqlite3.OperationalError("power cut")
    monkeypatch.setattr(moved, "_follow", cut)
    assert f.catch_up() == 0 and env.seen() == before and env.today() == 1
    monkeypatch.setattr(moved, "_follow", real)
    assert moved.Follower().catch_up() == 2 and env.who(os.path.join("x", "b.jpg")) == ["Bob"] and env.today() == 1


def test_ai_db_is_locked_or_missing(env, monkeypatch):
    from photovault.ai import paths
    monkeypatch.setattr(moved, "WAIT", .05)
    a = env.add("a.jpg", "Ann")
    f = moved.Follower()
    f.catch_up()
    env.hide("Ann")
    env.ai.execute("BEGIN IMMEDIATE")
    env.organize((a, "b.jpg"))
    t = time.monotonic()
    assert f.catch_up() == 0 and f.catch_up() == 0 and time.monotonic() - t < 1  # asked again only after a pause
    env.ai.rollback()
    assert env.today() == 0
    f.soon()
    assert f.catch_up() == 1 and env.seen() == {"b.jpg": "h1"}
    monkeypatch.setattr(paths, "AI_DB", paths.AI_DB.with_name("new.db"))
    assert moved.Follower().catch_up() == 0  # nothing known, nothing to do
    monkeypatch.setattr(config, "DB_FILE", config.DB_FILE.with_name("none.db"))
    assert moved.Follower().catch_up() == 0 and moved.catch_up(env.ai) == 0 and not config.DB_FILE.exists()


def test_two_windows(env):
    """Both follow the same moves while they go on, and agree in the end."""
    names = [env.add(f"{i}.jpg", "Ann") for i in range(12)]
    stop, errors = threading.Event(), []

    def window():
        f = moved.Follower()
        try:
            while not stop.is_set():
                f.catch_up()
        except Exception as e:
            errors.append(e)
    threads = [threading.Thread(target=window) for _ in range(2)]
    for t in threads:
        t.start()
    for turn in range(6):
        ops = env.organize(*[(p, os.path.join(f"t{turn}", os.path.basename(p))) for p in names])
        if turn % 2:
            env.undo(ops)
        names = [r["path"] for r in env.conn.execute("SELECT path FROM files ORDER BY path")]
    stop.set()
    for t in threads:
        t.join()
    moved.Follower().catch_up()
    assert not errors and set(env.seen()) == {os.path.relpath(p, env.lib) for p in names} and len(env.seen()) == 12
    assert all(people.in_photo(env.ai, p) for p in names)


def test_it_only_looks_if_something_was_written_and_not_all_the_time_during_a_job(env, monkeypatch):
    a, looks, real = env.add("a.jpg", "Ann"), [], moved.follow
    monkeypatch.setattr(moved, "follow", lambda *x: looks.append(1) or real(*x))
    f = moved.Follower()
    for _ in range(5):
        f.catch_up(True)
    assert len(looks) == 1
    op = env.organize((a, "b.jpg"))
    assert f.catch_up(True) == 0 and len(looks) == 1  # a job is moving files: a pause
    f.soon()
    assert f.catch_up(True) == 1
    env.undo(op)
    assert f.catch_up() == 1  # the job is over: at once


def test_files_the_ai_never_looks_at_cost_no_lock(env):
    env.add("shot.jpg", looked=False)
    f = moved.Follower()
    f.catch_up()
    env.ai.execute("BEGIN IMMEDIATE")
    marks.mark(env.conn, [1], favorite=True)
    t = time.monotonic()
    assert f.catch_up() == 0 and not f.failed and time.monotonic() - t < .3
    env.ai.rollback()


def test_the_worker_does_not_read_a_moved_file_again(env):
    a = env.add("a.jpg", "Ann")
    env.organize((a, "b.jpg"))
    assert moved.catch_up(env.ai) == 1
    st = os.stat(env.lib / "b.jpg")
    assert tuple(env.ai.execute("SELECT size, mtime FROM seen WHERE path=?", (str(env.lib / "b.jpg"),)).fetchone()) == (st.st_size, st.st_mtime)


# ---------- the page
@pytest.mark.parametrize("locked", [False, True])
@pytest.mark.parametrize("how", ["organize", "undo", "restore", "restore elsewhere", "scan", "lighter"])
def test_somebody_hidden_never_comes_back_with_a_move(site, monkeypatch, how, locked):  # noqa: F811
    """Also if the AI can't be told (locked), and after the next thorough look."""
    ask, app, conn, lib = site
    monkeypatch.setattr(moved, "WAIT", .01)
    monkeypatch.setattr(app, "LOOK_AGAIN", 0)
    dated = "UPDATE files SET kind='image', camera='Cam', date_src='exif', date_taken='2019-' || ? || ' 10:00:00'"
    monkeypatch.setattr(periods, "on_this_day", lambda *a, real=periods.on_this_day, **kw: real(*a, today=dt.date(2024, 7, 10), **kw))

    def date():
        conn.execute(dated, ("07-10",))
        conn.commit()
    date()
    periods.save(conn, "Everything", "2019-01-01", "2019-12-31")
    a = str(lib / "a.jpg")
    ai = store.connect()
    st = os.stat(a)
    for p in lib.glob("*.jpg"):
        ai.execute("INSERT INTO seen VALUES (?,?,?,?)", (str(p), p.stat().st_size, p.stat().st_mtime, p.name))
        ai.execute("INSERT INTO embedding VALUES (?, x'0000')", (p.name,))
    ai.execute("INSERT INTO person(name, hidden) VALUES ('Sam', 1)")
    ai.execute("INSERT INTO face(hash, emb, person_id) VALUES ('a.jpg', x'00', 1)")
    ai.commit()
    s = app.settings

    def check():
        mine = {r[0] for r in conn.execute("SELECT id FROM files WHERE mtime=?", (st.st_mtime,))}
        for _ in range(4):
            r = ask("/api/periods")[1]
            assert not mine & {x["id"] for p in r["periods"] for x in [{"id": p["cover"]}, *p["pics"], *p["spare"]] if x["id"]}
            left = len(list(conn.execute("SELECT 1 FROM files"))) - len(mine)
            unsure = locked and how == "restore elsewhere"  # the file at the old path counts as the one before until the AI is told
            assert [d["count"] for d in r["today"]] in ([left], [left - unsure]) and r["today"][0]["cover"] not in mine
        return mine
    assert len(check()) == 1
    lock = ai if locked else None
    if lock:
        lock.execute("BEGIN IMMEDIATE")
    move = {"items": [{"src": a, "dst": str(lib / "x" / "z.jpg"), "size": st.st_size}]}
    if how in ("organize", "undo"):
        op = organize.apply(conn, s, move)["op"]
        assert len(check()) == 1
        if how == "undo":
            journal.undo(conn, op, s.library_roots)
    elif how.startswith("restore"):
        quarantine.quarantine_files(conn, s, [(a, None)], "odd", "Set aside")
        assert not check()
        if how == "restore elsewhere":
            shutil.copy(lib / "b.jpg", a)
            scanner.index_paths([a], s, conn)
            date()
        quarantine.restore(conn, s, [r[0] for r in conn.execute("SELECT id FROM quarantine")])
        date()
    elif how == "scan":
        os.makedirs(lib / "x")
        os.rename(a, lib / "x" / "other.jpg")
        scanner.scan(s, conn=conn)
        date()
    else:
        conn.execute(f"""INSERT INTO lightened(op_id,path,key,was,size,mtime,hash,orig_size,orig_mtime,orig_hash,stage,qpath,drive,ts,state)
            SELECT 0, path, '50|' || CAST(mtime * 100 + 0.00005 AS INTEGER), {marks.KEY}, 50, mtime, 'l', size, mtime, 'a.jpg', 's', 'q', 'd', 0, 'in' FROM files WHERE path=?""", (a,))
        conn.execute("UPDATE files SET size=50 WHERE path=?", (a,))
        conn.commit()
        organize.apply(conn, s, move)
    assert len(check()) == 1
    for _ in range(3):  # the thorough look that started in the meantime
        if app.odd.get("thread"):
            app.odd["thread"].join(10)
        assert len(check()) == 1
    if lock:
        lock.rollback()
        app.moved.soon()
    assert len(check()) == 1
    now = conn.execute("SELECT path FROM files WHERE mtime=?", (st.st_mtime,)).fetchone()[0]
    assert ai.execute("SELECT hash FROM seen WHERE path=?", (now,)).fetchone()[0] == "a.jpg"


def test_people_of_a_photo_are_there_right_after_the_move(site):  # noqa: F811
    ask, app, conn, lib = site
    a = str(lib / "a.jpg")
    ai = store.connect()
    st = os.stat(a)
    ai.execute("INSERT INTO seen VALUES (?,?,?,'h')", (a, st.st_size, st.st_mtime))
    ai.execute("INSERT INTO person(name) VALUES ('Sam')")
    ai.execute("INSERT INTO face(hash, emb, person_id) VALUES ('h', x'00', 1)")
    ai.commit()
    i = conn.execute("SELECT id FROM files WHERE path=?", (a,)).fetchone()[0]
    got = lambda: ([p["name"] for p in ask(f"/api/item?id={i}")[1]["people"]], ask("/api/person?id=1")[1]["files"], ask("/api/search?q=Sam")[1]["ids"])
    assert got() == (["Sam"], [i], [i])
    op = organize.apply(conn, app.settings, {"items": [{"src": a, "dst": str(lib / "x" / "z.jpg"), "size": st.st_size}]})["op"]
    assert got() == (["Sam"], [i], [i])
    journal.undo(conn, op, app.settings.library_roots)
    assert got() == (["Sam"], [i], [i])
    ai.execute("UPDATE person SET hidden=1")
    ai.commit()
    organize.apply(conn, app.settings, {"items": [{"src": a, "dst": str(lib / "y" / "z.jpg"), "size": st.st_size}]})
    assert i not in ask("/api/search?q=Sam")[1]["ids"]
