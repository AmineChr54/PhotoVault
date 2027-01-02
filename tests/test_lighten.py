"""Swapping originals for lighter copies, on generated files only. The "external drive" is a folder that is said to be on
another disk."""
import os
import pathlib
import random
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import types

import pytest
from PIL import Image

from photovault.ai import store
from photovault.core import (backup, bestshot, config, db, dupes, hashing, importer, joblock, journal, junk, lighten, lighter, marks,
                             organize, originals, places, quarantine, scanner)

T = 1_700_000_000.12
real_disk = originals.disk_of


def photo(path, date="2026:05:10 14:00:00", extra=b"", size=(640, 480), mtime=T, gps=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ex = Image.Exif()
    if date:
        ex.get_ifd(0x8769)[36867] = date
    if gps:
        ex.get_ifd(0x8825).update({1: "N", 2: (38.0, 43.0, 0.0), 3: "W", 4: (9.0, 8.0, 0.0)})
    ex[272] = "Camera 1"
    Image.merge("RGB", [Image.effect_noise(size, 40) for _ in range(3)]).save(path, "JPEG", quality=97, exif=ex)
    with open(path, "ab") as f:
        f.write(extra)
    os.utime(path, (mtime, mtime))
    return str(path)


def read(p):
    with open(p, "rb") as f:
        return f.read()


class Env:
    def __init__(self, tmp):
        self.tmp, self.lib, self.drive = tmp, tmp / "Library", tmp / "E"
        self.lib.mkdir(exist_ok=True)
        self.drive.mkdir(exist_ok=True)
        self.s = config.Settings(library_roots=[str(self.lib)], organized_root=str(tmp / "Photos"),
                                 quarantine_dir=str(tmp / "_Q"), backup_sources=[str(self.lib)], backup_target=str(tmp / "Backup"))
        self.conn = db.connect(tmp / "lib.db")

    def disk(self, path):
        """The folders E and Backup are two external drives, the rest is this PC."""
        p = os.path.normcase(os.path.abspath(path)) + os.sep
        if not os.path.exists(path):
            return None
        return next((n for n in ("E", "Backup") if p.startswith(os.path.normcase(str(self.tmp / n)) + os.sep)), "PC")

    def add(self, name="a.jpg", on_drive=True, **kw):
        """A photo in the library, with its original on the drive."""
        p = photo(str(self.lib / name), **kw)
        if on_drive:
            os.makedirs((self.drive / name).parent, exist_ok=True)
            shutil.copy2(p, self.drive / name)
        self.index()
        return p

    def index(self):
        scanner.scan(self.s, conn=self.conn)
        lighten.index_originals(self.conn, str(self.drive))

    def row(self, path):
        return self.conn.execute(f"SELECT files.*, {marks.KEY} AS key FROM files WHERE path=?", (str(path),)).fetchone()

    def run(self, **kw):
        return lighten.run(self.conn, self.s, **kw)

    def undo(self, op, raw=False):
        """raw: the way the app's pages undo any operation, without knowing about lighter copies."""
        if not raw:
            return lighten.undo(self.conn, self.s, op)
        r = journal.undo(self.conn, op, self.s.library_roots, [self.s.quarantine_dir])
        scanner.index_paths(r["paths"], self.s, self.conn)
        self.conn.commit()
        return r

    def photos(self):
        """Photos in the library, for other threads than the test's."""
        return len(list(self.lib.rglob("*.jpg")))

    def staged(self):
        return [n for _, _, f in os.walk(os.path.join(self.s.quarantine_dir, lighten.STAGE)) for n in f]

    def visible(self):
        return [r["path"] for r in self.conn.execute(f"SELECT path FROM files WHERE NOT {marks.HIDDEN}")]


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path)
    monkeypatch.setattr(originals, "disk_of", e.disk)
    monkeypatch.setattr(backup, "RESTORED", str(tmp_path / "_Restored"))
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")  # a backup copies it
    yield e
    e.conn.close()


# ---------- originals ----------
def test_index_reads_each_file_once_and_never_writes(env, monkeypatch):
    env.add("a.jpg")
    photo(str(env.drive / backup.ARCHIVE / "old.jpg"))  # the archive gets emptied some day
    (env.drive / "note.txt").write_text("x")
    before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in env.drive.rglob("*")}
    r = lighten.index_originals(env.conn, str(env.drive))
    assert (r["files"], r["new"], r["gone"], r["unreadable"]) == (1, 0, 0, [])  # read in add() already
    assert {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in env.drive.rglob("*")} == before
    photo(str(env.drive / "b.jpg"))
    os.remove(env.drive / "a.jpg")
    r = lighten.index_originals(env.conn, str(env.drive))
    assert (r["files"], r["new"], r["gone"]) == (1, 1, 1)
    with pytest.raises(RuntimeError, match="not found"):
        lighten.index_originals(env.conn, str(env.tmp / "nothing"))


def test_index_can_be_stopped_and_goes_on(env, monkeypatch):
    for n in "abc":
        photo(str(env.drive / f"{n}.jpg"))
    stop, real = threading.Event(), hashing.full_hash

    def one(path, cancel=None):
        h = real(path, cancel)
        stop.set()
        return h
    monkeypatch.setattr(hashing, "full_hash", one)
    with pytest.raises(InterruptedError):
        lighten.index_originals(env.conn, str(env.drive), cancel=stop)
    monkeypatch.setattr(hashing, "full_hash", real)
    assert lighten.index_originals(env.conn, str(env.drive))["new"] == 2


def test_index_of_an_unreadable_folder_forgets_nothing(env, monkeypatch):
    env.add()
    real = os.walk

    def walk(top, onerror=None, **kw):
        onerror(PermissionError(13, "no", str(top)))
        return iter(())
    monkeypatch.setattr(os, "walk", walk)
    r = lighten.index_originals(env.conn, str(env.drive))
    monkeypatch.setattr(os, "walk", real)
    assert r["gone"] == 0 and r["unreadable"]
    assert env.conn.execute("SELECT COUNT(*) FROM originals").fetchone()[0] == 1


def test_plan_sorts_the_library(env):
    a = env.add("a.jpg")
    b = env.add("b.jpg", on_drive=False)
    (env.lib / "c.png").write_bytes(b"x" * 500)
    env.index()
    p = lighten.plan(env.conn, env.s)
    assert p["ready"] == {"files": 1, "bytes": os.path.getsize(a), "ids": [env.row(a)["id"]], "away": 0}
    assert p["without"] == {"files": 1, "bytes": os.path.getsize(b)}
    assert p["keep"]["why"] == {"kind of file": 1}
    assert lighten.plan(env.conn, env.s, ids=[env.row(b)["id"]])["ready"]["files"] == 0


# ---------- the swap ----------
def test_swap_and_undo(env):
    a = env.add("Trip/a.jpg")
    raw, was = read(a), env.row(a)
    r = env.run()
    now = env.row(a)
    assert (r["lighter"], r["status"], r["skipped"]) == (1, "ok", []) and r["after"] < r["before"] == len(raw)
    assert os.path.getsize(a) == now["size"] == r["after"] and os.path.getmtime(a) == os.path.getmtime(env.drive / "Trip/a.jpg")
    assert [now[k] for k in ("id", "path", "date_taken", "date_src", "camera", "width", "height")] == \
           [was[k] for k in ("id", "path", "date_taken", "date_src", "camera", "width", "height")]
    assert now["hash"] == hashing.full_hash(a) != was["hash"]
    q = env.conn.execute("SELECT * FROM quarantine").fetchone()
    assert read(q["qpath"]) == raw == read(env.drive / "Trip/a.jpg") and q["original"] == a and q["state"] == "in"
    assert lighten.summary(env.conn) == {"files": 1, "saved": r["before"] - r["after"], "waiting_files": 1,
                                         "waiting": len(raw), "kept": 0}
    assert scanner.scan(env.s, conn=env.conn)["new_or_changed"] == 0
    assert env.staged() == [] and env.run()["op"] is None  # nothing left to do
    p = lighten.plan(env.conn, env.s)
    assert p["ready"]["files"] == 0 and p["lighter"]["files"] == 1

    u = env.undo(r["op"])
    assert (u["restored"], u["left"], u["paths"]) == (1, 0, []) and read(a) == raw
    back = env.row(a)
    assert {k: back[k] for k in back.keys() if k not in ("hash", "dhash", "seen", "health")} == \
           {k: was[k] for k in was.keys() if k not in ("hash", "dhash", "seen", "health")}
    assert env.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1
    assert lighten.summary(env.conn)["files"] == lighten.summary(env.conn)["waiting"] == 0
    assert env.conn.execute("SELECT undone FROM ops WHERE id=?", (r["op"],)).fetchone()[0] == 1
    # the lighter file was in the library once, so it leaves through the quarantine as well
    assert [x["reason"] for x in env.conn.execute("SELECT reason FROM quarantine WHERE state='in'")] == \
           ["lighter copy, the original is back"]
    assert env.run()["lighter"] == 1  # and all of it again


@pytest.fixture
def busy(env, monkeypatch):
    """Runs lighter copies in the background, like a long job. during(fn): fn runs while b.jpg is being made, a.jpg is swapped
    and everything after it was made ahead."""
    monkeypatch.setattr(config, "APP_DIR", env.tmp / "home")
    real, finish, calls, out, inside, first = lighter.shrink, lighten._finish, [], {}, threading.Event(), threading.Event()
    monkeypatch.setattr(lighten, "_finish", lambda *a: (finish(*a), first.set()))

    def slow(path, stage, cancel=None, **kw):
        calls.append(os.path.basename(path))
        if calls[-1] == "b.jpg" and calls.count("b.jpg") == 1:
            assert first.wait(20)
            while len(env.staged()) < env.photos() - 2:  # all but a and b
                time.sleep(.01)
            inside.set()
            for _ in range(500):
                if cancel.is_set():
                    raise InterruptedError
                time.sleep(.01)
        return real(path, stage, cancel, **kw)
    monkeypatch.setattr(lighter, "shrink", slow)

    def during(fn):
        def job():
            conn = db.connect(env.tmp / "lib.db")
            with joblock.hold():
                out.update(lighten.run(conn, env.s))
            conn.close()
        t = threading.Thread(target=job)
        t.start()
        assert inside.wait(20)
        begin = time.monotonic()
        with joblock.hold(30):
            waited = time.monotonic() - begin
            assert env.staged() == []  # nothing half done is lying around
            fn()
        t.join(30)
        assert not t.is_alive() and waited < 3
        return out, calls
    return during


def test_the_user_goes_first_while_lighter_copies_are_made(env, busy):
    p = [env.add(n) for n in ("a.jpg", "b.jpg", "c.jpg")]
    gone = []

    def aside():  # the file it was just working on
        now = {os.path.basename(x): x for x in p}
        gone.append(now[calls_now()])
        r = quarantine.quarantine_files(env.conn, env.s, [(gone[0], None)], "chosen by you", "Set aside by you")
        assert r["moved"] == 1

    def calls_now():
        return env.conn.execute("SELECT name FROM files WHERE id NOT IN (SELECT files.id FROM files JOIN lightened l ON l.path=files.path) ORDER BY id").fetchone()[0]
    out, calls = busy(aside)
    assert out["status"] == "ok" and out["lighter"] == 2 and [x for x, _ in out["skipped"]] == gone
    assert not os.path.exists(gone[0]) and env.staged() == []
    for x in set(p) - set(gone):
        assert os.path.getsize(x) < os.path.getsize(env.drive / os.path.basename(x))


def test_stopped_file_is_made_again(env, busy):
    p = [env.add(n) for n in ("a.jpg", "b.jpg", "c.jpg")]
    out, calls = busy(lambda: None)
    assert out["lighter"] == 3 and sorted(calls) == ["a.jpg", "b.jpg", "b.jpg", "c.jpg", "c.jpg"] and out["skipped"] == []
    assert env.undo(out["op"])["restored"] == 3
    assert all(read(x) == read(env.drive / os.path.basename(x)) for x in p)


def test_undone_while_it_was_running(env, busy):
    p = [env.add(n) for n in ("a.jpg", "b.jpg", "c.jpg")]
    out, _ = busy(lambda: env.undo(env.conn.execute("SELECT MAX(id) FROM ops").fetchone()[0]))
    assert "undone" in out["status"] and all(read(x) == read(env.drive / os.path.basename(x)) for x in p)
    listed = {os.path.basename(r[0]) for r in env.conn.execute("SELECT qpath FROM quarantine WHERE reason LIKE 'lighter copy%'")}
    assert set(env.staged()) <= listed and env.visible() and len(env.visible()) == 3


def test_undo_by_a_page_that_knows_nothing_about_lighter_copies(env):
    a = env.add()
    raw = read(a)
    marks.mark(env.conn, [env.row(a)["id"]], hidden=True)
    r = env.run()
    env.undo(r["op"], raw=True)
    assert read(a) == raw and [x[0] for x in env.conn.execute("SELECT path FROM files")] == [a]
    assert env.visible() == [] and lighten.summary(env.conn)["waiting"] == 0


@pytest.mark.parametrize("case", ["same disk", "in the library", "gone", "other content", "changed here", "unplugged"])
def test_nothing_happens_without_a_verified_original(env, monkeypatch, case):
    a = env.add()
    other = env.drive / "a.jpg"
    if case == "same disk":
        monkeypatch.setattr(originals, "disk_of", lambda p: "PC")
    elif case == "in the library":
        env.s.library_roots.append(str(env.drive))
    elif case == "gone":
        os.remove(other)
    elif case == "other content":  # same size and time, one byte differs
        raw = bytearray(read(other))
        raw[-5] ^= 1
        other.write_bytes(raw)
        os.utime(other, (T, T))
    elif case == "changed here":
        lighten.plan(env.conn, env.s)
        with open(a, "ab") as f:
            f.write(b"more")
    elif case == "unplugged":
        os.rename(env.drive, env.tmp / "away")
    raw = read(a)
    r = env.run()
    assert r["lighter"] == 0 and r["op"] is None and read(a) == raw and env.staged() == []
    assert [env.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("moves", "quarantine", "lightened", "ops")] == [0] * 4
    if case in ("gone", "other content", "changed here"):
        assert len(r["skipped"]) == 1 and r["skipped"][0][0] == a


def test_a_junction_does_not_look_like_another_volume(tmp_path):
    import _winapi
    a = photo(str(tmp_path / "real" / "a.jpg"))
    _winapi.CreateJunction(str(tmp_path / "real"), str(tmp_path / "junction"))
    assert originals.volume_of(str(tmp_path / "junction" / "a.jpg")) == originals.volume_of(a)


def test_comparing_reads_every_byte(tmp_path):
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    for size in (1, 4096, hashing.CHUNK, 2 * hashing.CHUNK + 777):
        data = os.urandom(size)
        for p in (a, b):
            with open(p, "wb") as f:
                f.write(data)
        assert originals.same(a, b)
        with open(b, "r+b") as f:
            f.seek(size - 1)
            f.write(bytes([data[-1] ^ 1]))
        assert not originals.same(a, b)
        with open(b, "wb") as f:
            f.write(data + b"x")
        assert not originals.same(a, b)


def test_what_cannot_be_made_smaller_is_remembered(env, monkeypatch):
    a = env.add()
    monkeypatch.setattr(lighter, "WORTH_IT", 0.01)
    raw = read(a)
    r = env.run()
    assert r["kept"] == {"would save too little": 1} and r["op"] is None and read(a) == raw and env.staged() == []
    monkeypatch.setattr(lighter, "shrink", lambda *a, **k: pytest.fail("tried again"))
    assert env.run()["kept"] == {} and lighten.plan(env.conn, env.s)["keep"]["why"] == {"would save too little": 1}
    assert lighten.try_again(env.conn) == 1 and lighten.plan(env.conn, env.s)["ready"]["files"] == 1


def test_a_missing_ffmpeg_is_not_remembered(env, monkeypatch):
    env.add()
    monkeypatch.setattr(lighter, "shrink", lambda *a, **k: "ffmpeg is not installed")
    assert env.run()["kept"] == {"ffmpeg is not installed": 1} and lighten.plan(env.conn, env.s)["ready"]["files"] == 1


def test_motion_photo_keeps_only_the_still_picture(env, tmp_path):
    a = env.add(extra=b"MotionPhoto" + os.urandom(200_000))
    assert not lighter.copy(a, str(tmp_path / "x.jpg"))["lighter"]  # unchanged for the phone import
    assert lighter.copy(a, str(tmp_path / "y.jpg"), still_only=True)["lighter"]
    assert env.run()["lighter"] == 1
    assert b"MotionPhoto" not in read(a) and b"MotionPhoto" in read(env.drive / "a.jpg")
    with Image.open(a) as im:
        im.load()


def _clip(path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=2", "-f", "lavfi",
                    "-i", "sine=duration=2", "-c:v", "libx264", "-qp", "8", "-c:a", "aac", "-metadata",
                    "creation_time=2026-05-10T14:00:00Z", "-metadata", "location=+38.7167-009.1333/", str(path)], check=True)


@pytest.mark.skipif(not shutil.which("ffmpeg") or subprocess.run(
    ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=0.2", "-c:v", "av1_amf", "-f", "null", "-"],
    capture_output=True).returncode != 0, reason="needs ffmpeg and an AMD chip with AV1")
@pytest.mark.parametrize("ext", [".mov", ".m4v"])
def test_video_keeps_its_name_date_and_place(env, ext):
    v = env.lib / f"clip{ext}"
    _clip(v)
    os.utime(v, (T, T))
    shutil.copy2(v, env.drive / v.name)
    env.index()
    was, place = env.row(v), places._read(str(v))
    assert place or ext == ".m4v"  # ffmpeg writes none into these
    r = env.run()
    assert r["lighter"] == 1, r
    assert read(v)[4:8] == b"ftyp" and lighter._probe(str(v))["codec"] == "av1"
    scanner.index_paths([str(v)], env.s, env.conn)  # as if it was read for the first time
    now = env.row(v)
    assert (now["date_taken"], now["date_src"], now["kind"]) == (was["date_taken"], "video", "video")
    p = places.place(env.conn, now["id"])  # the lighter file itself has lost it
    assert (p and (p["lat"], p["lon"])) == place


# ---------- what the app knows ----------
def notes(env, path):
    i = env.row(path)["id"]
    k = env.row(path)["key"]
    m = env.conn.execute("SELECT favorite, hidden, trusted, date, caption FROM marks WHERE key=?", (k,)).fetchone()
    there = originals.note_tables(env.conn)
    has = [t in there and bool(env.conn.execute(f"SELECT 1 FROM {t} WHERE key=?", (k,)).fetchone())
           for t in ("quality", "kept_series", "kept_suggestions")]
    p = places.place(env.conn, i)
    return tuple(m) if m else None, has, p and (p["lat"], p["city"])


def test_marks_and_notes_survive_swap_and_undo(env):
    a = env.add("a.jpg", gps=True)
    i = env.row(a)["id"]
    marks.mark(env.conn, [i], favorite=True, hidden=True)
    marks.set_caption(env.conn, i, "At the sea")
    marks.set_date(env.conn, [i], "2020-02-02")
    env.conn.execute("UPDATE marks SET trusted=1")
    places.update(env.conn)
    bestshot.remembered(env.conn, [env.row(a)], bestshot.measure)
    bestshot.keep(env.conn, [i])
    junk.keep(env.conn, [i])
    was = notes(env, a)
    assert was[0][:3] == (1, 1, 1) and was[1] == [True] * 3 and was[2][0] > 38
    date = env.row(a)["date_taken"]
    r = env.run()
    assert notes(env, a) == was and env.row(a)["date_taken"] == date
    scanner.index_paths([a], env.s, env.conn)
    assert notes(env, a) == was and env.row(a)["date_taken"] == date
    env.undo(r["op"])
    assert notes(env, a) == was and env.row(a)["date_taken"] == date


@pytest.mark.parametrize("raw", [False, True])
def test_what_is_marked_after_the_swap_survives_the_undo(env, raw):
    a = env.add()
    r = env.run()
    i = env.row(a)["id"]
    marks.mark(env.conn, [i], hidden=True)
    marks.set_caption(env.conn, i, "Later")
    junk.keep(env.conn, [i])
    env.undo(r["op"], raw)
    assert env.visible() == [] and marks.caption(env.conn, env.row(a)["id"]) == "Later"
    if not raw:
        assert notes(env, a)[1][2] and env.row(a)["id"] == i
    marks.mark(env.conn, [env.row(a)["id"]], hidden=False)  # and the user's word counts the next time
    env.run()
    assert env.visible() == [a]


def test_a_position_nobody_read_yet_is_read_before_the_swap(env):
    a = env.add(gps=True)
    env.run()
    assert places.place(env.conn, env.row(a)["id"])["city"] == "Lisbon"


def test_key_never_collides_with_another_file(env, monkeypatch):
    a = env.add()
    real = lighter.shrink
    monkeypatch.setattr(lighter, "shrink", lambda src, tmp, *x, **k: real(src, tmp, *x, **k))
    probe = str(env.tmp / "probe.jpg")
    assert not real(a, probe)
    other = env.lib / "other.jpg"
    other.write_bytes(os.urandom(os.path.getsize(probe)))
    os.utime(other, (T, T))
    env.index()
    marks.mark(env.conn, [env.row(a)["id"]], hidden=True)
    r = env.run()
    assert r["lighter"] == 1 and env.row(a)["key"] != env.row(other)["key"]
    assert env.visible() == [str(other)] and abs(os.path.getmtime(a) - T - 2) < 0.01
    env.undo(r["op"])
    assert env.visible() == [str(other)] and abs(os.path.getmtime(a) - T) < 0.01


def test_two_copies_of_one_photo(env):
    a = env.add("a.jpg")
    b = str(env.lib / "b.jpg")
    shutil.copy2(a, b)
    env.index()
    marks.mark(env.conn, [env.row(a)["id"]], hidden=True)
    r = env.run()
    assert r["lighter"] == 2 and read(a) == read(b) and env.visible() == []
    assert lighten.summary(env.conn)["files"] == 2
    marks.mark(env.conn, [env.row(b)["id"]], favorite=True)
    assert env.undo(r["op"])["restored"] == 2 and env.visible() == [] and read(a) == read(env.drive / "a.jpg")


def test_faces_and_tags_stay_attached(env):
    a = env.add()
    ai = store.connect(env.tmp / "ai.db")
    was = env.row(a)
    h = hashing.full_hash(a)
    ai.execute("INSERT INTO photo(hash, path) VALUES (?,?)", (h, a))
    ai.execute("INSERT INTO embedding VALUES (?, x'00')", (h,))
    ai.execute("INSERT INTO person(id, name) VALUES (1, 'Somebody')")
    ai.execute("INSERT INTO face(hash, emb, person_id) VALUES (?, x'00', 1)", (h,))
    ai.execute("INSERT INTO seen VALUES (?,?,?,?)", (a, was["size"], was["mtime"], h))
    store.add_photo_tag(ai, h, store.get_or_create_tag(ai, "beach", "thing"))

    def known(path):
        st = os.stat(path)
        r = ai.execute("SELECT size, mtime, hash FROM seen WHERE path=?", (path,)).fetchone()
        return r and tuple(r) == (st.st_size, st.st_mtime, h)  # what ai/indexer.py checks before it reads a file
    r = env.run(ai=ai)
    assert r["ai_linked"] == 1 and known(a) and lighten.link_ai(env.conn, ai) == 0
    assert store.person_tags_for_photo(ai, h) == ["Somebody"] and len(store.tags_for_photo(ai, h)) == 1
    env.s.folder_rules = [["*", "raw"]]
    organize.apply(env.conn, env.s, {"items": [{"src": a, "dst": str(env.lib / "x" / "new.jpg"), "size": 1}]})
    assert lighten.link_ai(env.conn, ai) == 1 and known(str(env.lib / "x" / "new.jpg"))  # moved, before the next AI run
    ai.close()


# ---------- trouble ----------
def test_a_file_held_open_is_left_alone(env):
    a, b = env.add("a.jpg"), env.add("b.jpg")
    raw = read(a)
    with open(a, "rb"):
        r = env.run()
    assert r["lighter"] == 1 and r["skipped"] == [(a, "another program is using it")]
    assert read(a) == raw and env.row(b)["size"] < os.path.getsize(env.drive / "b.jpg")
    assert env.conn.execute("SELECT COUNT(*) FROM moves").fetchone()[0] == 2 and env.staged() == []
    with open(b, "rb"):  # and the same with undo
        u = env.undo(r["op"])
    assert (u["restored"], u["left"]) == (0, 1) and env.row(b)
    assert env.undo(r["op"])["restored"] == 1 and read(b) == read(env.drive / "b.jpg")


def test_undo_with_the_original_held_open_leaves_the_lighter_copy(env):
    a = env.add()
    r = env.run()
    small = read(a)
    q = env.conn.execute("SELECT qpath FROM quarantine").fetchone()[0]
    with open(q, "rb"):
        u = env.undo(r["op"])
    assert (u["restored"], u["left"]) == (0, 1) and read(a) == small and env.row(a)["size"] == len(small)
    assert env.undo(r["op"])["restored"] == 1 and read(a) == read(env.drive / "a.jpg") and env.row(a)


@pytest.mark.parametrize("which", [1, 2])
def test_full_disk(env, monkeypatch, which):
    a = env.add()
    raw, real, calls = read(a), journal.logged_move, []

    def full(*x, **k):
        calls.append(x)
        if len(calls) == which:
            raise OSError(28, "No space left on device")
        return real(*x, **k)
    monkeypatch.setattr(journal, "logged_move", full)
    r = env.run()
    assert r["status"] == "stopped: The disk is full" and r["op"] is None and read(a) == raw and env.staged() == []
    assert [env.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("moves", "quarantine", "lightened")] == [0] * 3
    monkeypatch.setattr(journal, "logged_move", real)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: types.SimpleNamespace(free=lighten.RESERVE))
    r = env.run()
    assert r["status"].startswith("stopped: There is not enough") and read(a) == raw


def test_a_full_disk_while_making_the_copy_is_not_blamed_on_the_file(env, monkeypatch):
    a = env.add()

    def save(*x, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(Image.Image, "save", save)
    assert env.run()["status"] == "stopped: The disk is full"
    assert lighten.plan(env.conn, env.s)["ready"]["files"] == 1 and env.staged() == [] and os.path.exists(a)


def test_a_drive_unplugged_while_comparing(env, monkeypatch):
    a = env.add()
    raw = read(a)

    def gone(path):
        raise OSError(21, "The device is not ready")
    monkeypatch.setattr(originals, "open_uncached", gone)
    r = env.run()
    assert r["skipped"] == [(a, "the drive with the original can't be read")] and read(a) == raw and env.staged() == []
    assert env.conn.execute("SELECT COUNT(*) FROM originals").fetchone()[0] == 1


def test_stop_between_files_keeps_what_is_done(env):
    a, b = env.add("a.jpg"), env.add("b.jpg")
    raw, stop = read(b), threading.Event()
    r = env.run(cancel=stop, progress=lambda i, n, text: "Making" in text and stop.set())
    assert (r["lighter"], r["status"]) == (1, "cancelled") and read(b) == raw
    assert env.undo(r["op"])["restored"] == 1 and read(a) == read(env.drive / "a.jpg")


def test_originals_sent_to_the_recycle_bin_cannot_be_undone(env, monkeypatch):
    a, b = env.add("a.jpg"), env.add("b.jpg")
    r = env.run()
    small = read(a)
    monkeypatch.setattr(quarantine, "send2trash", lambda paths: [os.remove(p) for p in ([paths] if isinstance(paths, str) else paths)])
    q = env.conn.execute("SELECT id FROM quarantine WHERE original=?", (a,)).fetchone()[0]
    assert quarantine.empty(env.conn, env.s, [q])["emptied"] == 1
    assert lighten.summary(env.conn)["waiting_files"] == 1 and lighten.summary(env.conn)["files"] == 2
    env.undo(r["op"], raw=True)  # must not take the only copy on this PC out of the library
    assert read(a) == small and read(b) == read(env.drive / "b.jpg") and env.row(a)["size"] == len(small)


@pytest.mark.parametrize("raw", [False, True])
def test_originals_removed_from_quarantine_by_hand(env, raw):
    a = env.add()
    r = env.run()
    small = read(a)
    shutil.rmtree(os.path.join(env.s.quarantine_dir, "Library"))
    env.undo(r["op"], raw)
    if raw:  # the lighter copy is in staging now; the next start brings it back
        assert lighten.settle(env.conn, env.s)["restored"] == 1
    assert read(a) == small and env.row(a)["size"] == len(small) and env.staged() == []


def test_restoring_one_original_from_quarantine(env):
    a = env.add()
    marks.mark(env.conn, [env.row(a)["id"]], hidden=True)
    r = env.run()
    small = read(a)
    quarantine.restore(env.conn, env.s, [env.conn.execute("SELECT id FROM quarantine").fetchone()[0]])
    env.conn.commit()
    assert read(env.lib / "a_1.jpg") == read(env.drive / "a.jpg") and read(a) == small and env.visible() == []
    lighten.settle(env.conn, env.s)
    env.undo(r["op"], raw=True)
    assert read(a) == small


@pytest.mark.parametrize("raw", [False, True])
def test_undo_never_takes_another_file_for_the_lighter_copy(env, raw):
    a = env.add()
    r = env.run()
    os.makedirs(env.lib / "x")
    os.rename(a, env.lib / "x" / "a.jpg")
    mine = read(photo(a, size=(320, 240)))
    scanner.scan(env.s, conn=env.conn)
    u = env.undo(r["op"], raw)
    lighten.settle(env.conn, env.s)
    if raw:
        assert read(a) == read(env.drive / "a.jpg") and read(env.lib / "a_1.jpg") == mine
    else:
        assert read(a) == mine and read(env.lib / "x" / "a.jpg") == read(env.drive / "a.jpg")  # found where it is now
        assert u["left"] == 0 and lighten.summary(env.conn)["waiting_files"] == 0
    assert env.staged() == ([] if raw else ["1.jpg"]) and len(env.visible()) == (3 if raw else 2)  # aside, as after any undo


def test_quarantine_on_another_drive(env, monkeypatch):
    a = env.add()
    raw = read(a)
    monkeypatch.setattr(journal, "_same_drive", lambda a, b: False)
    r = env.run()
    assert r["lighter"] == 1 and env.staged() == [] and os.path.getmtime(a) == os.path.getmtime(env.drive / "a.jpg")
    assert env.undo(r["op"])["restored"] == 1 and read(a) == raw


def test_stop_in_the_middle_of_a_file(env, monkeypatch):
    a = env.add()
    raw, stop, real = read(a), threading.Event(), originals.same

    def same(*x):
        stop.set()
        return real(*x)
    monkeypatch.setattr(originals, "same", same)
    r = env.run(cancel=stop)
    assert (r["status"], r["op"], r["lighter"]) == ("cancelled", None, 0) and read(a) == raw and env.staged() == []


CRASH = """
    import os, sys
    from pathlib import Path
    from tests import test_lighten as t
    from photovault.core import journal, lighten, lighter, originals
    point, far = sys.argv[2], sys.argv[3] == "far"
    env = t.Env(Path(sys.argv[1]))
    originals.disk_of = env.disk
    if far:
        journal._same_drive = lambda a, b: False
    def crash(module, name, nth, before):
        real, calls = getattr(module, name), []
        def fn(*a, **k):
            calls.append(1)
            if len(calls) == nth and before:
                os._exit(7)
            r = real(*a, **k)
            if len(calls) == nth:
                os._exit(7)
            return r
        setattr(module, name, fn)
    if point.startswith("undo"):
        op = env.run()["op"]
        n = int(point[-1])
        crash(*((journal.os, "remove", n, True) if far else (journal, "safe_move", (n + 1) // 2, n % 2 == 1)))
        journal.undo(env.conn, op, env.s.library_roots, [env.s.quarantine_dir])
    else:
        crash(*{"made": (lighter, "shrink", 1, False), "announced": (journal, "safe_move", 1, True),
                "original moved": (journal, "safe_move", 1, False), "second announced": (journal, "safe_move", 2, True),
                "both moved": (journal, "safe_move", 2, False), "copied 1": (journal.os, "remove", 1, True),
                "copied 2": (journal.os, "remove", 2, True)}[point])
        env.run()
    os._exit(1)
"""


@pytest.mark.parametrize("fix", ["settle", "undo", "scan"])
@pytest.mark.parametrize("point,far", [
    ("made", ""), ("announced", ""), ("original moved", ""), ("second announced", ""), ("both moved", ""), ("undo 2", ""),
    ("undo 4", ""), ("original moved", "far"), ("copied 1", "far"), ("copied 2", "far"), ("undo 1", "far"), ("undo 2", "far")])
def test_crash_at_any_point(env, point, far, fix):
    a = env.add()
    raw = read(a)
    marks.mark(env.conn, [env.row(a)["id"]], hidden=True)
    out = subprocess.run([sys.executable, "-c", textwrap.dedent(CRASH), str(env.tmp), point, far or "near"],
                         cwd=os.path.dirname(os.path.dirname(__file__)), capture_output=True, text=True)
    assert out.returncode == 7, out.stderr
    everything = [read(os.path.join(dp, n)) for d in (env.lib, env.s.quarantine_dir) for dp, _, f in os.walk(d) for n in f
                  if not n.endswith(".pvtmp")]
    assert raw in everything  # the original is on this PC at every moment
    assert env.visible() == []
    ops = [r[0] for r in env.conn.execute("SELECT id FROM ops WHERE kind='lighten' AND undone=0")]
    if fix == "scan":  # the app is opened again and looks for new photos before anything is repaired
        scanner.scan(env.s, conn=env.conn)
        assert env.visible() == []
    if fix == "undo":
        for op in ops:
            env.undo(op)
        assert read(a) == raw
    lighten.settle(env.conn, env.s)
    assert not lighten.settle(env.conn, env.s)["problems"]
    now = read(a)
    with Image.open(a) as im:
        im.load()
    states = [r[0] for r in env.conn.execute("SELECT state FROM lightened")]
    assert states in ([[], ["undone"]] if now == raw else [["in"]])
    scanner.scan(env.s, conn=env.conn)
    assert [r[0] for r in env.conn.execute("SELECT path FROM files")] == [a] and env.visible() == []
    assert len(env.staged()) == (states == ["undone"])
    for op in ops if now != raw else ():
        assert env.undo(op)["restored"] == 1 and read(a) == raw
    env.run()
    assert len(read(a)) < len(raw) and env.visible() == []


def test_settle_deletes_nothing_it_does_not_know(env):
    d = env.tmp / "_Q" / lighten.STAGE
    os.makedirs(d / "99")
    for p in (d / "mine.jpg", d / "99" / "1.jpg"):
        p.write_bytes(b"x")
    lighten.settle(env.conn, env.s)
    assert len(env.staged()) == 2


# ---------- other parts of the app ----------
def _archived(env):
    return [p.name for p in (env.tmp / "Backup" / backup.ARCHIVE).rglob("*.jpg")]


def test_backup_never_touches_the_original_of_a_lighter_copy(env):
    a = env.add("Trip/a.jpg")
    raw = read(a)
    assert backup.run(env.conn, env.s)["copied"] == 1
    there = env.tmp / "Backup" / "Library" / "Trip" / "a.jpg"
    r = env.run()
    small = read(a)
    p = backup.plan(env.s, conn=env.conn)
    assert (p["new"], p["changed"], p["removed"], p["lighter"], p["beside"]) == (0, 0, 0, 1, 0)
    b = backup.run(env.conn, env.s)
    assert (b["copied"], b["updated"], b["archived"], b["errors"], b["lighter"], b["status"]) == (0, 0, 0, 0, 1, "ok")
    assert read(there) == raw and _archived(env) == []
    for full in (False, True):
        v = backup.verify(env.s, full, conn=env.conn)
        assert (v["different"], v["missing"], v["extra"], v["lighter"], v["checked"]) == ([], [], [], 1, 1)

    # sorted into another folder: the lighter copy is new there, the original stays
    os.makedirs(env.lib / "New")
    os.rename(a, env.lib / "New" / "a.jpg")
    b = backup.run(env.conn, env.s)
    assert (b["copied"], b["archived"], b["lighter"]) == (1, 0, 1) and read(there) == raw and _archived(env) == []
    assert backup.verify(env.s, conn=env.conn)["extra"] == []
    os.rename(env.lib / "New" / "a.jpg", a)

    out = backup.restore(env.s, str(there))  # never over the lighter copy
    try:
        assert out != a and read(out) == raw and read(a) == small
    finally:
        shutil.rmtree(os.path.dirname(out))

    env.undo(r["op"])
    b = backup.run(env.conn, env.s)
    assert b["lighter"] == 0 and read(there) == raw


def in_mirror(env):
    return env.tmp / "Backup" / "Library"


@pytest.mark.parametrize("case", ["edited", "another photo"])
def test_a_different_file_under_the_name_of_an_original_is_backed_up_beside_it(env, case):
    a = env.add()
    raw = read(a)
    backup.run(env.conn, env.s)
    env.run()
    if case == "edited":
        with open(a, "ab") as f:
            f.write(b"rating")
    else:
        os.makedirs(env.lib / "New")
        os.rename(a, env.lib / "New" / "a.jpg")
        photo(a, size=(320, 240), mtime=T + 90000)
    scanner.scan(env.s, conn=env.conn)
    beside = in_mirror(env) / "a (from the library).jpg"
    for copied in (1 if case == "edited" else 2, 0, 0):  # once, not every time
        b = backup.run(env.conn, env.s)
        assert (b["copied"], b["updated"], b["archived"], b["status"], b["beside"]) == (copied, 0, 0, "ok", 1)
        assert read(in_mirror(env) / "a.jpg") == raw and read(beside) == read(a)
        v = backup.verify(env.s, True, conn=env.conn)
        assert v["missing"] == v["different"] == v["extra"] == []
    photo(a, size=(330, 240), mtime=T + 99000)  # changed again: the copy beside is a normal mirror file
    v = backup.verify(env.s, conn=env.conn)
    assert v["different"] == [a]
    b = backup.run(env.conn, env.s)
    assert (b["copied"], b["updated"], b["archived"]) == (0, 1, 0) and read(beside) == read(a)
    assert read(in_mirror(env) / "a.jpg") == raw and _archived(env) == ["a (from the library).jpg"]


def test_the_index_is_lost(env):
    a = env.add()
    raw = read(a)
    backup.run(env.conn, env.s)
    env.run()
    backup.run(env.conn, env.s)
    env.conn.close()
    for source in ("copy on the backup disk", "marker in the file"):
        for x in env.tmp.glob("lib.db*"):
            os.remove(x)
        env.conn = db.connect(env.tmp / "lib.db")
        if source.startswith("marker"):
            shutil.rmtree(env.tmp / "Backup" / backup.DB_DIR)
        else:
            assert originals.merge(env.conn, str(env.tmp / "Backup" / backup.DB_DIR / "library.db")) == 1
            env.conn.execute("DELETE FROM lightened")
        if source.startswith("marker"):
            scanner.scan(env.s, conn=env.conn)
            assert lighten.summary(env.conn)["files"] == 1
        b = backup.run(env.conn, env.s)
        assert (b["updated"], b["archived"], b["lighter"]) == (0, 0, 1) and read(in_mirror(env) / "a.jpg") == raw
        assert lighten.summary(env.conn)["files"] == 1 or source.startswith("copy")
        env.conn.commit()
        env.conn.close()
        kept = list((env.tmp / "Backup" / backup.DB_DIR).glob("library until*.db"))
        assert len(kept) == source.startswith("copy")  # the old index is not overwritten by an empty one
    env.conn = db.connect(env.tmp / "lib.db")


def test_the_original_in_the_mirror_is_known_by_its_content(env):
    a = env.add()
    raw = read(a)
    backup.run(env.conn, env.s)
    os.utime(a, (T + 3600, T + 3600))
    env.index()
    env.run()
    os.makedirs(env.lib / "New")
    os.rename(a, env.lib / "New" / "a.jpg")
    scanner.scan(env.s, conn=env.conn)
    b = backup.run(env.conn, env.s)
    assert (b["copied"], b["archived"], b["lighter"]) == (1, 0, 1) and read(in_mirror(env) / "a.jpg") == raw


def test_the_checked_drive_copy_is_never_archived_even_if_damaged(env):
    env.drive = in_mirror(env)
    os.makedirs(env.drive)
    env.add("b.png")
    a = env.add()
    env.run()
    there = env.drive / "a.jpg"
    there.write_bytes(read(there)[:-9] + b"123456789")
    b = backup.run(env.conn, env.s)
    assert b["archived"] == b["updated"] == 0 and read(there).endswith(b"123456789")
    assert read(env.drive / "a (from the library).jpg") == read(a)
    os.remove(a)
    assert backup.run(env.conn, env.s)["archived"] == 1 and there.exists()  # only the lighter one


def test_protection_ends_once_the_original_is_back(env, monkeypatch):
    a = env.add()
    backup.run(env.conn, env.s)
    r = env.run()
    env.undo(r["op"])
    os.makedirs(env.lib / "New")
    os.rename(a, env.lib / "New" / "a.jpg")
    scanner.scan(env.s, conn=env.conn)
    monkeypatch.setattr(originals, "disk_of", lambda p: None)  # unknown means no
    p = backup.plan(env.s, conn=env.conn)
    assert (p["removed"], p["lighter"]) == (0, 1)
    monkeypatch.setattr(originals, "disk_of", env.disk)
    b = backup.run(env.conn, env.s)
    assert (b["moved"], b["copied"], b["archived"], b["lighter"]) == (1, 0, 0, 0) and read(in_mirror(env) / "New" / "a.jpg") == read(env.lib / "New" / "a.jpg")


def test_another_photo_in_the_mirror_is_not_taken_for_the_original(env):
    a = env.add()
    photo(str(in_mirror(env) / "a.jpg"), size=(200, 150), mtime=T - 9e6)
    env.run()
    v = backup.verify(env.s, conn=env.conn)
    assert (v["different"], v["lighter"]) == ([a], 0)
    b = backup.run(env.conn, env.s)
    assert (b["updated"], b["archived"], b["lighter"]) == (1, 0, 0) and read(in_mirror(env) / "a.jpg") == read(a)
    assert _archived(env) == ["a.jpg"]


def test_full_verify_notices_a_damaged_original(env):
    env.add()
    backup.run(env.conn, env.s)
    env.run()
    there = env.tmp / "Backup" / "Library" / "a.jpg"
    data = bytearray(read(there))
    data[-3] ^= 1
    there.write_bytes(data)
    assert len(backup.verify(env.s, True, conn=env.conn)["different"]) == 1


def test_the_original_is_kept_before_its_lighter_copy(env):
    a = env.add("a.jpg")
    # shapes and not only noise, so that the lighter copy reliably counts as similar
    shapes = Image.blend(Image.effect_noise((40, 30), 120).resize((640, 480), Image.Resampling.BICUBIC), Image.effect_noise((640, 480), 40), 0.3)
    with Image.open(a) as im:
        ex = im.getexif()
    shapes.convert("RGB").save(a, quality=97, exif=ex)
    os.utime(a, (T, T))
    shutil.copy2(a, env.drive / "a.jpg")
    env.index()
    assert env.run()["lighter"] == 1
    b = str(env.lib / "a much longer name than the other one.jpg")
    shutil.copy2(env.drive / "a.jpg", b)
    scanner.scan(env.s, conn=env.conn)
    env.conn.execute("UPDATE files SET date_src='mtime' WHERE path=?", (b,))  # what counted before the size
    g = dupes.similar_groups(env.conn, env.s)
    assert len(g) == 1 and [f["path"] for f in g[0]["files"]] == [b, a]
    assert dupes.exact_groups(env.conn, env.s) == []


def test_ignored_duplicates_stay_ignored(env):
    a = env.add("a.jpg")
    shutil.copy2(a, env.lib / "b.jpg")
    photo(str(env.lib / "c.jpg"))
    env.index()
    dupes.ignore_group(env.conn, dupes.exact_groups(env.conn, env.s)[0]["key"])
    dupes.similar_groups(env.conn, env.s)
    env.conn.execute("UPDATE files SET dhash=(SELECT dhash FROM files WHERE name='a.jpg'), hash=NULL")
    groups = dupes.similar_groups(env.conn, env.s)
    dupes.ignore_group(env.conn, groups[0]["key"])
    assert env.run()["lighter"] == 2
    assert dupes.exact_groups(env.conn, env.s) == [] and dupes.similar_groups(env.conn, env.s) == []


# ---------- the last original ----------
@pytest.fixture
def bin_(monkeypatch):
    """The Recycle Bin."""
    out = []

    def trash(paths):
        for p in [paths] if isinstance(paths, str) else paths:
            out.append(p)
            os.remove(p)
    monkeypatch.setattr(quarantine, "send2trash", trash)
    return out


def empty(env):
    return quarantine.empty(env.conn, env.s, [r[0] for r in env.conn.execute("SELECT id FROM quarantine WHERE state='in'")])


@pytest.mark.parametrize("case,safe", [("fine", True), ("drive away", False), ("differs", False), ("same disk", False),
                                       ("unknown disk", False), ("from the drive", False), ("lighter copy gone", False)])
def test_import_calls_a_file_deletable_only_with_another_original(env, monkeypatch, bin_, case, safe):
    a = env.add()
    raw = read(a)
    env.run()
    assert empty(env)["emptied"] == 1
    phone = env.tmp / "Phone"
    phone.mkdir()
    (phone / "IMG.jpg").write_bytes(raw)
    if case == "drive away":
        os.rename(env.drive, env.tmp / "away")
    elif case == "differs":
        (env.drive / "a.jpg").write_bytes(raw[:-1] + b"x")
    elif case == "same disk":
        monkeypatch.setattr(originals, "disk_of", lambda p: "PC")
    elif case == "unknown disk":
        monkeypatch.setattr(originals, "disk_of", lambda p: None if "Phone" in str(p) else "E")
    elif case == "lighter copy gone":
        os.remove(a)
    r = importer.import_folder(env.conn, env.s, str(env.drive if case == "from the drive" else phone), "Phone")
    assert r["safe_to_delete"]  # because it is there twice, or was imported now
    assert (r["already"], r["copied"]) == ((1, 0) if safe else (0, 1))
    if not safe:
        assert any(read(p) == raw for p in (env.tmp / "Photos").rglob("*.jpg"))


def test_import_does_not_trust_an_old_index(env):
    a = env.add()
    raw = read(a)
    lighten.plan(env.conn, env.s)  # the hash of the original is in the index
    assert not lighter.shrink(a, str(env.tmp / "x.jpg"))
    os.replace(env.tmp / "x.jpg", a)  # swapped, but the index lost it
    phone = env.tmp / "Phone"
    phone.mkdir()
    (phone / "IMG.jpg").write_bytes(raw)
    assert importer.import_folder(env.conn, env.s, str(phone), "Phone")["copied"] == 1
    assert importer.import_folder(env.conn, env.s, str(env.tmp / "Photos"), "Itself")["already"] == 0


@pytest.mark.parametrize("case,why", [("gone", "not connected"), ("differs", "not the same"), ("same disk", "another disk")])
def test_originals_stay_in_quarantine_without_a_copy_on_a_drive(env, monkeypatch, bin_, case, why):
    a = env.add()
    photo(str(env.lib / "other.jpg"), size=(100, 100))
    env.index()
    env.run()
    quarantine.quarantine_files(env.conn, env.s, [(str(env.lib / "other.jpg"), None)], "x", "x")
    if case == "gone":
        os.remove(env.drive / "a.jpg")
    elif case == "differs":
        (env.drive / "a.jpg").write_bytes(read(env.drive / "a.jpg")[:-1] + b"x")
    else:
        monkeypatch.setattr(originals, "disk_of", lambda p: "PC")
    r = empty(env)
    assert (r["emptied"], r["failed"], r["stayed"]) == (1, 0, 1) and why in list(r["stayed_why"])[0]
    assert [os.path.basename(p) for p in bin_] == ["other.jpg"] and lighten.summary(env.conn)["waiting_files"] == 1
    assert os.path.exists(a)


def test_an_original_set_aside_by_hand_stays_too(env, bin_):
    env.add()
    env.run()
    quarantine.restore(env.conn, env.s, [env.conn.execute("SELECT id FROM quarantine").fetchone()[0]])
    env.conn.commit()
    quarantine.quarantine_files(env.conn, env.s, [(str(env.lib / "a_1.jpg"), None)], "x", "x")
    os.rename(env.drive, env.tmp / "away")
    assert empty(env)["stayed"] == 1 and bin_ == []
    os.rename(env.tmp / "away", env.drive)
    assert empty(env)["emptied"] == 1


def test_disk_numbers():
    assert real_disk("C:\\") is None or real_disk("C:\\").isdigit()
    assert real_disk("Z:\\not there") is None and real_disk("\\\\127.0.0.1\\nothing\\x") is None
    assert not originals.apart(__file__, __file__)


# ---------- an index that is older than the files ----------
def test_a_swap_the_index_has_forgotten(env):
    a = env.add("Trip/a.jpg")
    raw = read(a)
    marks.mark(env.conn, [env.row(a)["id"]], hidden=True)
    env.conn.commit()
    old = db.connect(env.tmp / "old.db")
    env.conn.backup(old)
    env.run()
    env.conn.close()
    old.close()
    for x in env.tmp.glob("lib.db*"):
        os.remove(x)
    shutil.copy(env.tmp / "old.db", env.tmp / "lib.db")
    env.conn = db.connect(env.tmp / "lib.db")
    assert env.visible() == []
    assert lighten.settle(env.conn, env.s)["listed"] == 1 and lighten.settle(env.conn, env.s)["listed"] == 0
    scanner.scan(env.s, conn=env.conn)
    q = env.conn.execute("SELECT * FROM quarantine WHERE state='in'").fetchone()
    assert env.visible() == [] and read(q["qpath"]) == raw and q["original"] == a
    assert lighten.summary(env.conn)["files"] == lighten.summary(env.conn)["waiting_files"] == 1
    # the same without looking at the quarantine first
    env.conn.execute("DELETE FROM lightened")
    env.conn.execute("DELETE FROM marks WHERE key=?", (env.row(a)["key"],))
    env.conn.execute("DELETE FROM files")
    scanner.scan(env.s, conn=env.conn)
    assert env.visible() == [] and lighten.summary(env.conn)["files"] == 1


def test_only_the_first_half_of_a_swap_was_done_and_forgotten(env):
    a = env.add("Trip/a.jpg")
    raw = read(a)
    q = env.tmp / "_Q" / "Library" / "Trip" / "a.jpg"
    os.makedirs(q.parent)
    os.rename(a, q)
    stranger = photo(str(env.tmp / "_Q" / "Library" / "b.jpg"))
    assert lighten.settle(env.conn, env.s)["restored"] == 1 and read(a) == raw and os.path.exists(stranger)


def test_commits_reach_the_disk_before_files_move(env, monkeypatch):
    env.add()
    levels, real = [], journal.safe_move
    monkeypatch.setattr(journal, "safe_move", lambda *x, **k: (levels.append(
        env.conn.execute("PRAGMA synchronous").fetchone()[0]), real(*x, **k))[1])
    r = env.run()
    env.conn.execute("PRAGMA synchronous=NORMAL")
    env.undo(r["op"])
    assert levels == [2] * 4


def _sort(e):
    e.s.library_roots = [str(e.lib), e.s.organized_root]
    os.makedirs(e.s.organized_root, exist_ok=True)
    r = organize.apply(e.conn, e.s, organize.build_plan(e.conn, e.s))
    assert r["moved"] and not r["skipped"]
    return r["op"]


@pytest.mark.parametrize("first", ["lighter", "sort"])
@pytest.mark.parametrize("back", ["lighter", "sort"])
def test_lighter_copy_and_sorting_can_be_undone_in_any_order(env, first, back):
    a = env.add("Camera/a.jpg")
    raw, ids = read(a), env.row(a)["id"]
    ops = {}
    for what in (first, "sort" if first == "lighter" else "lighter"):
        ops[what] = env.run()["op"] if what == "lighter" else _sort(env)
    env.index()
    for what in (back, "sort" if back == "lighter" else "lighter"):
        r = env.undo(ops[what])
        assert (r["restored"], r["skipped"], r["left"]) == (1, 0, 0)
        files = [os.path.join(d, n) for top in (env.lib, env.s.organized_root) for d, _, fs in os.walk(top) for n in fs]
        assert len(files) == 1 and [x[0] for x in env.conn.execute("SELECT path FROM files")] == files  # never both
    assert read(a) == raw and env.row(a)["id"] == ids
    assert [x[0] for x in env.conn.execute("SELECT undone FROM ops WHERE id IN (?, ?)", tuple(ops.values()))] == [1, 1]


@pytest.mark.parametrize("moved", [("p.jpg", "twin.jpg"), ("p.jpg",), ("twin.jpg",)])
def test_undo_after_sorting_with_the_same_photo_twice(env, moved):
    """Both originals come home, whichever of the two identical lighter copies were sorted."""
    a = env.add("Camera/p.jpg")
    b = str(env.lib / "Copy" / "twin.jpg")
    os.makedirs(os.path.dirname(b))
    shutil.copy2(a, b)
    env.index()
    raw, op = read(a), env.run()["op"]
    assert read(a) == read(b) != raw
    env.s.library_roots = [str(env.lib), env.s.organized_root]
    os.makedirs(env.s.organized_root, exist_ok=True)
    plan = organize.build_plan(env.conn, env.s)
    plan["items"] = [i for i in plan["items"] if os.path.basename(i["src"]) in moved]
    sort = organize.apply(env.conn, env.s, plan)
    assert sort["moved"] == len(moved)
    u = env.undo(op)
    assert (u["restored"], u["left"]) == (2, 0)
    assert env.undo(sort["op"])["left"] == 0
    assert read(a) == read(b) == raw and sorted(env.visible()) == sorted([a, b])


def test_undo_of_a_sorted_lighter_copy_in_use_can_be_tried_again(env, monkeypatch):
    a = env.add("Camera/a.jpg")
    raw, op = read(a), env.run()["op"]
    sort, real = _sort(env), hashing.full_hash

    def used(path, *x):
        if str(path).startswith(env.s.organized_root):
            raise PermissionError(path)
        return real(path, *x)
    monkeypatch.setattr(hashing, "full_hash", used)
    u = env.undo(op)
    assert (u["restored"], u["left"]) == (0, 1) and len(env.visible()) == 1 and not os.path.exists(a)
    monkeypatch.setattr(hashing, "full_hash", real)
    assert env.undo(op)["restored"] == 1 and env.undo(sort)["left"] == 0 and read(a) == raw


def test_undo_follows_only_the_lighter_copy_itself(env):
    """Another file with the same size and time is not it."""
    a = env.add("Camera/a.jpg")
    op = env.run()["op"]
    st = os.stat(a)
    fake = env.lib / "A" / "fake.jpg"
    fake.parent.mkdir()
    fake.write_bytes(b"x" * st.st_size)
    os.utime(fake, ns=(st.st_mtime_ns, st.st_mtime_ns))
    os.remove(a)  # by somebody else, and it is nowhere
    env.index()
    env.undo(op)
    assert fake.read_bytes() == b"x" * st.st_size


def test_sorting_repairs_half_a_swap_first_and_commits_to_the_disk(env, monkeypatch):
    a = env.add("Camera/a.jpg")
    raw, real, settle, calls = read(a), journal.safe_move, lighten.settle, []

    def stop(*x):
        raise KeyboardInterrupt
    monkeypatch.setattr(lighten, "_finish", stop)
    monkeypatch.setattr(lighten, "settle", lambda *x: {} if calls else calls.append(1) or settle(*x))  # as in a crash: no repair
    with pytest.raises(KeyboardInterrupt):
        env.run()
    monkeypatch.undo()
    monkeypatch.setattr(originals, "disk_of", env.disk)
    assert env.conn.execute("SELECT state FROM lightened").fetchone()[0] == "moving"
    env.conn.execute("PRAGMA synchronous=NORMAL")
    levels = []
    monkeypatch.setattr(journal, "safe_move", lambda *x, **k: (levels.append(
        env.conn.execute("PRAGMA synchronous").fetchone()[0]), real(*x, **k))[1])
    op = _sort(env)
    assert levels and set(levels) == {2}
    assert env.conn.execute("SELECT state FROM lightened").fetchone()[0] == "in"
    env.undo(op)
    env.undo(env.conn.execute("SELECT op_id FROM lightened").fetchone()[0])
    assert read(a) == raw


def test_marks_set_during_the_swap(env, monkeypatch):
    a = env.add()
    real = lighten._finish

    def finish(conn, s, r):
        other = db.connect(env.tmp / "lib.db")
        marks.mark(other, [env.row(a)["id"]], hidden=True)
        other.close()
        real(conn, s, r)
    monkeypatch.setattr(lighten, "_finish", finish)
    env.run()
    assert env.visible() == []


def test_marks_do_not_reach_another_full_copy(env):
    a = env.add()
    b = str(env.lib / "b.jpg")
    shutil.copy2(a, b)
    env.index()
    r = env.run(ids=[env.row(a)["id"]])
    marks.set_caption(env.conn, env.row(b)["id"], "on b")
    marks.mark(env.conn, [env.row(a)["id"]], hidden=True)
    assert env.visible() == [b] and marks.caption(env.conn, env.row(b)["id"]) == "on b"
    env.undo(r["op"])  # now both are the same photo with one key again, and hidden wins
    assert env.visible() == [] and marks.caption(env.conn, env.row(b)["id"]) == "on b"


def test_a_quarantine_folder_out_of_sight_is_not_an_empty_one(env, bin_):
    a = env.add()
    r = env.run()
    small = read(a)
    old = env.s.quarantine_dir
    os.rename(old, env.tmp / "unplugged")
    for new in (old, str(env.tmp / "_Q2")):
        env.s.quarantine_dir = new
        if new != old:
            os.makedirs(new)
        lighten.settle(env.conn, env.s)
        assert empty(env)["stayed_why"] == {"the quarantine folder is not connected": 1}
        u = env.undo(r["op"])
        assert (u["restored"], u["left"]) == (0, 1) and read(a) == small and env.row(a)
        assert lighten.summary(env.conn)["waiting_files"] == 1
    os.rename(env.tmp / "unplugged", old)
    env.s.quarantine_dir = old
    assert env.undo(r["op"])["restored"] == 1 and read(a) == read(env.drive / "a.jpg")


def test_the_index_is_lost_while_originals_wait_in_quarantine(env):
    a = env.add()
    env.run()
    backup.run(env.conn, env.s)
    env.conn.close()
    for x in env.tmp.glob("lib.db*"):
        os.remove(x)
    env.conn = db.connect(env.tmp / "lib.db")
    scanner.scan(env.s, conn=env.conn)
    backup.run(env.conn, env.s)
    for _ in range(2):
        lighten.settle(env.conn, env.s)
        assert lighten.summary(env.conn)["files"] == lighten.summary(env.conn)["waiting_files"] == 1
        assert env.conn.execute("SELECT COUNT(*) FROM quarantine WHERE original=?", (a,)).fetchone()[0] == 1


def test_import_reads_a_full_copy_again_before_the_last_original_may_go(env):
    a = env.add()
    raw, b = read(a), env.lib / "b.jpg"
    shutil.copy2(a, b)
    env.index()
    env.run(ids=[env.row(a)["id"]])
    phone = env.tmp / "Phone"
    phone.mkdir()
    (phone / "IMG.jpg").write_bytes(raw)
    os.rename(env.drive, env.tmp / "away")
    b.write_bytes(raw[:-1] + b"x")  # damaged without a trace
    os.utime(b, (T, T))
    r = importer.import_folder(env.conn, env.s, str(phone), "Phone")
    assert (r["copied"], r["already"]) == (1, 0)


def test_damaged_files_never_stop_the_marker_search(env):
    """An empty comment block in a JPEG once stopped every scan."""
    good = env.add("good.jpg")
    data = read(good)
    (env.lib / "bad.jpg").write_bytes(data[:2] + b"\xff\xfe\x00\x00" + data[2:])
    assert scanner.scan(env.s, conn=env.conn) and env.row(env.lib / "bad.jpg") and env.row(good)
    env.run()
    light = read(good)
    rnd, box = random.Random(4), b"\x00\x00\x00\x18ftypisom" + bytes(12) + b"\x00\x00\x00\x40moov\x00\x00\x00\x38udta" + bytes(48)
    for name, whole in (("x.jpg", light), ("x.mp4", box)):
        p = env.tmp / name
        for _ in range(400):
            d = bytearray(whole[:rnd.choice([5, 30, 400, len(whole)])])
            for _ in range(rnd.randrange(1, 9)):
                d[rnd.randrange(min(len(d), 900))] = rnd.choice([0, 1, 2, 0xFE, 0xFF, rnd.randrange(256)])
            p.write_bytes(d)
            originals.read_marker(p)  # any answer is fine, an exception is not


def test_only_originals_in_this_quarantine_count_as_waiting(env):
    env.add()
    env.run()
    assert lighten.summary(env.conn)["waiting_files"] == 1
    env.conn.execute("DELETE FROM quarantine")  # like rows that came from another PC's index
    assert lighten.summary(env.conn)["waiting_files"] == 0


def test_stopped_while_another_job_has_the_lock(env, busy, monkeypatch):
    p, cancel = [env.add(n) for n in ("a.jpg", "b.jpg", "c.jpg")], threading.Event()
    run, settled, mine = lighten.run, [], threading.current_thread()
    monkeypatch.setattr(lighten, "run", lambda c, s: run(c, s, cancel=cancel))
    real = lighten.settle
    monkeypatch.setattr(lighten, "settle", lambda *a: (settled.append(joblock.held() or threading.current_thread() is mine), real(*a))[1])

    def stop():
        cancel.set()
        time.sleep(.5)
    out, _ = busy(stop)
    assert out["status"] == "cancelled" and out["lighter"] == 1 and all(settled) and env.staged() == []
    assert env.undo(out["op"])["restored"] == 1 and all(read(x) == read(env.drive / os.path.basename(x)) for x in p)


def test_stopping_does_not_wait_for_the_index_of_another_job(env, busy, monkeypatch):
    p, cancel, run = [env.add(n) for n in ("a.jpg", "b.jpg")], threading.Event(), lighten.run
    monkeypatch.setattr(lighten, "run", lambda c, s: run(c, s, cancel=cancel))

    def stop():
        other = db.connect(env.tmp / "lib.db")
        other.execute("BEGIN IMMEDIATE")
        cancel.set()
        begin = time.monotonic()
        while out.get("status") is None and time.monotonic() - begin < 8:
            time.sleep(.05)
        took.append(time.monotonic() - begin)
        other.rollback()
        other.close()
    out, took = {}, []
    real = lighten.run
    monkeypatch.setattr(lighten, "run", lambda c, s: (r := real(c, s), out.update(r))[0])
    busy(stop)
    assert out["status"] == "cancelled" and took[0] < 5
    assert env.undo(out["op"])["restored"] == 1 and all(read(x) == read(env.drive / os.path.basename(x)) for x in p)


# ---------- made ahead ----------
def made_ahead(env, monkeypatch, n, then):
    """then() runs once, right before the first swap, when the lighter versions of all n files are ready."""
    real, todo = lighten._swap, [then]

    def swap(*a):
        if todo:
            end = time.monotonic() + 30
            while sum(x.done.is_set() for x in a[-1]._all()) < n - 1 and time.monotonic() < end:
                time.sleep(.01)
            assert len(env.staged()) == n
            todo.pop()()
        return real(*a)
    monkeypatch.setattr(lighten, "_swap", swap)


def helpers():
    return [t for t in threading.enumerate() if "_loop" in t.name]


@pytest.mark.parametrize("case", ["saved again", "other content", "same size and time", "copied over with the same content"])
def test_a_photo_changed_after_its_lighter_version_was_made(env, monkeypatch, case):
    a, b = env.add("a.jpg"), env.add("b.jpg")
    raw, tried, shrink = read(b), [], lighter.shrink
    monkeypatch.setattr(lighter, "shrink", lambda p, *x, **k: (tried.append(p), shrink(p, *x, **k))[1])
    new = {"saved again": raw + b"more", "other content": raw[:-5] + b"12345", "same size and time": raw[:-5] + b"12345"}.get(case, raw)

    def change():
        with open(b, "wb") as f:
            f.write(new)
        # the library's times only count to a hundredth of a second, so this change is not seen by the key
        os.utime(b, (T, T) if case == "same size and time" else (T, T + .001) if case.startswith("copied") else None)
    made_ahead(env, monkeypatch, 2, change)
    r = env.run()
    if case.startswith("copied"):  # a new file with the right content: made again from what is there now
        assert r["lighter"] == 2 and tried.count(b) == 2
    else:
        assert r["lighter"] == 1 and [p for p, _ in r["skipped"]] == [b] and read(b) == new and tried.count(b) == 1
    assert env.row(a)["size"] < os.path.getsize(env.drive / "a.jpg") and env.staged() == [] and not helpers()


@pytest.mark.parametrize("when", ["while it waits", "during the comparison"])
@pytest.mark.parametrize("damage", ["cut in half", "one byte", "empty", "also its date"])
def test_a_lighter_version_that_was_damaged_is_never_used(env, monkeypatch, damage, when):
    a, b = env.add("a.jpg"), env.add("b.jpg")
    raw, verified, created = read(b), lighten._verified, lighten.dates.mp4_created
    bad = []

    def spoil():
        p, = pathlib.Path(env.s.quarantine_dir, lighten.STAGE).rglob(f"{env.row(b)['id']}.jpg")
        p = str(p)
        data = bytearray(read(p))
        data[len(data) // 2] ^= 255
        with open(p, "wb") as f:
            f.write(data[:len(data) // 2] if damage == "cut in half" else b"" if damage == "empty" else data)
        bad.append(p)

    def compare(conn, path, *x):
        r = verified(conn, path, *x)
        if path == b and not bad:
            spoil()
        return r
    if damage == "also its date":
        monkeypatch.setattr(lighten.dates, "mp4_created", lambda p: "lost" if p in bad else created(p))
    if when == "while it waits":
        made_ahead(env, monkeypatch, 2, spoil)
    else:
        monkeypatch.setattr(lighten, "_verified", compare)
    r = env.run()
    assert r["lighter"] == 1 and r["status"] == "ok" and r["skipped"] == [(b, "its lighter version was damaged before it was used")]
    assert read(b) == raw and env.staged() == [] and not env.conn.execute("SELECT 1 FROM lighten_kept").fetchone()
    assert env.run()["lighter"] == 1 and env.row(b)["size"] < len(raw)  # the next time it works


def test_stop_while_several_are_ready(env, monkeypatch):
    p = [env.add(f"{n}.jpg") for n in "abcd"]
    stop = threading.Event()
    made_ahead(env, monkeypatch, 4, stop.set)
    r = env.run(cancel=stop)
    assert (r["status"], r["lighter"], r["op"]) == ("cancelled", 0, None) and env.staged() == [] and not helpers()
    assert all(read(x) == read(env.drive / os.path.basename(x)) for x in p)


def test_the_user_goes_first_while_several_are_ready(env, busy):
    p = [env.add(f"{n}.jpg") for n in "abcdef"]
    out, calls = busy(lambda: None)  # looks that nothing is staged while the user has the lock
    assert out["lighter"] == 6 and out["skipped"] == [] and calls.count("a.jpg") == 1 and calls.count("f.jpg") == 2
    assert env.staged() == [] and not helpers()
    assert env.undo(out["op"])["restored"] == 6 and all(read(x) == read(env.drive / os.path.basename(x)) for x in p)


@pytest.mark.parametrize("error,result", [(ValueError("x"), None), (MemoryError(), None), (OSError(28, "full"), None),
                                          ("the graphics chip could not encode it", None), ("check failed", None),
                                          ("would save too little", "would save too little")])
def test_trouble_while_making_ahead_gets_a_second_try_alone(env, monkeypatch, error, result):
    """Several at once may be too much for the PC. That must not be remembered as the fault of the file."""
    for n in "abc":
        env.add(f"{n}.jpg")
    real, mine, alone = lighter.shrink, threading.current_thread(), []

    def shrink(path, stage, cancel=None, **kw):
        if os.path.basename(path) != "b.jpg":
            return real(path, stage, cancel, **kw)
        if threading.current_thread() is not mine:
            with open(stage, "wb") as f:
                f.write(b"half")
            if isinstance(error, str):
                return error
            raise error
        alone.append(path)
        return real(path, stage, cancel, **kw)
    monkeypatch.setattr(lighter, "shrink", shrink)
    r = env.run()
    assert (r["lighter"], r["status"], r["skipped"]) == (2 if result else 3, "ok", [])
    assert r["kept"] == ({result: 1} if result else {}) and len(alone) == (not result)
    assert env.staged() == [] and not helpers()


def test_an_error_nobody_expected_leaves_nothing(env, monkeypatch):
    p = [env.add(f"{n}.jpg") for n in "abc"]

    def broken():
        raise RuntimeError("bug")
    made_ahead(env, monkeypatch, 3, broken)
    with pytest.raises(RuntimeError, match="bug"):
        env.run()
    assert env.staged() == [] and not helpers() and all(read(x) == read(env.drive / os.path.basename(x)) for x in p)


def test_space_for_everything_that_is_made_ahead(env, monkeypatch):
    p = [env.add(f"{n}.jpg") for n in "abcd"]
    size, busy, most = max(map(os.path.getsize, p)), [], []
    real = lighter.shrink
    lock = threading.Lock()

    def shrink(path, *x, **k):
        with lock:
            busy.append(path)
            most.append(len(busy))
        time.sleep(.2)
        r = real(path, *x, **k)
        with lock:
            busy.remove(path)
        return r
    monkeypatch.setattr(lighter, "shrink", shrink)
    for space, at_once in ((1.5, 1), (2.5, 2)):
        most.clear()
        monkeypatch.setattr(shutil, "disk_usage", lambda d: types.SimpleNamespace(free=lighten.RESERVE + int(space * size)))
        r = env.run()
        assert (r["lighter"], r["status"], max(most)) == (4, "ok", at_once)
        env.undo(r["op"])


def test_a_disk_that_fills_up_while_several_are_ready(env, monkeypatch):
    p = [env.add(f"{n}.jpg") for n in "abc"]
    made_ahead(env, monkeypatch, 3, lambda: monkeypatch.setattr(shutil, "disk_usage", lambda d: types.SimpleNamespace(free=lighten.RESERVE)))
    r = env.run()
    assert r["status"] == "stopped: There is not enough free space on this PC" and r["op"] is None and env.staged() == []
    assert all(read(x) == read(env.drive / os.path.basename(x)) for x in p) and not helpers()


def test_nothing_is_made_in_vain_without_the_drive(env, monkeypatch):
    for n in "abc":
        env.add(f"{n}.jpg")
    plan, made = lighten.plan, []
    monkeypatch.setattr(lighten, "plan", lambda *a: (plan(*a), os.rename(env.drive, env.tmp / "away"))[0])
    monkeypatch.setattr(lighter, "shrink", lambda path, *a, **k: made.append(path) or "check failed")
    r = env.run()
    assert made == [] and r["lighter"] == 0 and {w for _, w in r["skipped"]} == {"the drive with the original is not connected"}


AHEAD = """
    import os, sys, time
    from pathlib import Path
    from tests import test_lighten as t
    from photovault.core import journal, lighten, originals
    env = t.Env(Path(sys.argv[1]))
    originals.disk_of = env.disk
    real, moves = journal.safe_move, []
    def move(*a, **k):
        moves.append(a)
        if len(moves) == 3:  # the first file is swapped, the second one on its way
            real(*a, **k)
            while len(env.staged()) < 5:
                time.sleep(.01)
            os._exit(7)
        return real(*a, **k)
    journal.safe_move = move
    env.run()
"""


def test_crash_while_several_are_ready(env):
    p = [env.add(f"{n}.jpg") for n in "abcdef"]
    raw = [read(x) for x in p]
    out = subprocess.run([sys.executable, "-c", textwrap.dedent(AHEAD), str(env.tmp)], capture_output=True, text=True,
                         cwd=os.path.dirname(os.path.dirname(__file__)))
    assert out.returncode == 7, out.stderr
    assert len(env.staged()) == 5
    r = lighten.settle(env.conn, env.s)
    assert r["restored"] == 1 and r["problems"] == [] and env.staged() == []
    assert len(read(p[0])) < len(raw[0]) and [read(x) for x in p[1:]] == raw[1:]
    assert env.run()["lighter"] == 5 and env.undo(1)["restored"] == 1


ORPHAN = """
    import os, sys, threading, time
    from photovault.core import lighter
    threading.Thread(target=lighter._run, args=(["ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc2=duration=60",
                     "-y", "-f", "rawvideo", sys.argv[1]],), daemon=True).start()
    while not os.path.exists(sys.argv[1]):
        time.sleep(.05)
    time.sleep(.3)
    os._exit(7)
"""


@pytest.mark.skipif(os.name != "nt" or not shutil.which("ffmpeg"), reason="needs Windows and ffmpeg")
def test_ffmpeg_ends_with_the_app(tmp_path):
    out = tmp_path / "x.raw"
    assert subprocess.run([sys.executable, "-c", textwrap.dedent(ORPHAN), str(out)],
                          cwd=os.path.dirname(os.path.dirname(__file__))).returncode == 7
    end = time.monotonic() + 5
    while time.monotonic() < end:
        try:
            os.remove(out)  # not possible while ffmpeg still writes it
            return
        except PermissionError:
            time.sleep(.1)
    pytest.fail("ffmpeg is still running")


def test_same_result_as_one_after_the_other(tmp_path, monkeypatch):
    """Photos and videos, one that stays as it is, one without its original, one held open."""
    monkeypatch.setattr(backup, "RESTORED", str(tmp_path / "_Restored"))
    got, real = [], lighter.shrink

    def shrink(path, stage, cancel=None, **kw):
        if not path.endswith(".mp4"):
            return real(path, stage, cancel, **kw)
        with open(path, "rb") as f:  # no graphics chip needed: a "video" is half of its content with the marker
            data = f.read()
        half = data[:24] + (15008).to_bytes(4, "big") + b"free" + data[32:15032]
        text = originals.marker_text(hashing.full_hash(path), len(data)).encode()
        box = (len(text) + 8).to_bytes(4, "big") + b"note" + text
        box = (len(box) + 8).to_bytes(4, "big") + b"udta" + box
        with open(stage, "wb") as f:
            f.write(half + (len(box) + 8).to_bytes(4, "big") + b"moov" + box)
        originals.seal(stage)
        return ""
    monkeypatch.setattr(lighter, "shrink", shrink)
    (tmp_path / "first").mkdir()
    (tmp_path / "second").mkdir()
    first = Env(tmp_path / "first")
    for i in range(5):
        first.add(f"Trip/{i}.jpg", mtime=T + i)
    first.add("small.jpg", size=(64, 48))
    Image.effect_noise((900, 700), 40).save(first.lib / "flat.jpg", quality=30)
    shutil.copy2(first.lib / "flat.jpg", first.drive / "flat.jpg")
    first.add("alone.jpg", on_drive=False)
    first.add("open.jpg")
    for i in range(4):
        v = first.lib / f"{i}.mp4"
        v.write_bytes(b"\x00\x00\x00\x18ftypisom" + bytes(12) + (30008).to_bytes(4, "big") + b"free" + os.urandom(30000))
        os.utime(v, (T, T + i))
        shutil.copy2(v, first.drive / v.name)
    shutil.copytree(first.lib, tmp_path / "second" / "Library")
    shutil.copytree(first.drive, tmp_path / "second" / "E")
    second = Env(tmp_path / "second")
    for env, at_once in ((first, 1), (second, 6)):
        for name in ("VIDEOS", "VIDEOS_AHEAD", "PHOTOS", "PHOTOS_AHEAD"):
            monkeypatch.setattr(lighten, name, at_once)
        monkeypatch.setattr(originals, "disk_of", env.disk)
        env.index()
        with open(env.lib / "open.jpg", "rb"):
            r = env.run()
        files = {os.path.relpath(os.path.join(dp, n), env.tmp): (read(os.path.join(dp, n)), os.stat(os.path.join(dp, n)).st_mtime_ns)
                 for d in (env.lib, env.drive, env.s.quarantine_dir) for dp, _, f in os.walk(d) for n in f}
        rows = [tuple(x) for x in env.conn.execute("SELECT name, size, mtime, hash, date_taken FROM files ORDER BY path")]
        light = [tuple(x) for x in env.conn.execute("SELECT key, was, hash, orig_hash, state FROM lightened ORDER BY path")]
        got.append((files, rows, light, {k: r[k] for k in ("lighter", "before", "after", "kept", "status")},
                    [(os.path.basename(p), w) for p, w in r["skipped"]]))
        env.conn.close()
    assert got[0] == got[1] and got[0][3]["lighter"] >= 9 and got[0][3]["kept"] and got[0][4] == [("open.jpg", "another program is using it")]
