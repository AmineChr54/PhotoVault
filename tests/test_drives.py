"""The backup to every drive chosen for the originals. Generated files only; the drives E and F are folders that are said to be on
other disks, see test_phone.py."""
import os
import shutil
import sqlite3
import threading
import types

import pytest

from photovault.core import backup, config, db, drives, hashing, lighten, originals, phone, scanner, stats
from tests.test_lighten import photo
from tests.test_phone import T, env, read  # noqa: F401  (env is a fixture)


def put(env, name, data=b"x", mtime=T):  # noqa: F811
    p = env.lib / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    os.utime(p, (mtime, mtime))
    return p


def mirror(env, drive):  # noqa: F811
    return env.tmp / drive / "Mine" / "Photos"


def saved(env, drive, name="library.db"):  # noqa: F811
    return env.tmp / drive / "Mine" / backup.DB_DIR / name


def archived(env, drive):  # noqa: F811
    return sorted(p.name for p in (env.tmp / drive / "Mine" / backup.ARCHIVE).rglob("*") if p.is_file())


def go(env, **kw):  # noqa: F811
    scanner.scan(env.s, conn=env.conn)
    return drives.run(env.conn, env.s, **kw)


def last(env, n):  # noqa: F811
    return [bool(d["last"]) for d in drives.state(env.conn, env.s)][:n]


@pytest.fixture
def two(env):  # noqa: F811
    env.target("E", "F")
    put(env, "2026/2026-05/a.jpg", b"A" * 50)
    put(env, "Chats/b.jpg", b"B" * 60)
    config.SETTINGS_FILE.write_text("{}", encoding="utf-8")
    return env


def ai(env, faces=3):  # noqa: F811
    p = env.tmp / "app" / "ai.db"
    p.parent.mkdir(exist_ok=True)
    c = sqlite3.connect(p)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE IF NOT EXISTS face(name)")
    c.execute("DELETE FROM face")
    c.executemany("INSERT INTO face VALUES (?)", [("Somebody",)] * faces)
    c.commit()
    return p, c


def count(p, table):
    c = sqlite3.connect(p)
    try:
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        c.close()


def test_both_drives_get_everything(two):
    db_file, open_ = ai(two)  # still open and being used, as in the app
    r = go(two, data=[str(db_file), str(two.tmp / "never there.db")])
    open_.close()
    assert (r["status"], r["copied"], r["errors"], r["error_list"], r["notices"]) == ("ok", 4, 0, [], [])
    assert [(d["name"], d["status"], d["copied"]) for d in r["drives"]] == [(d["name"], "ok", 2) for d in drives.state(two.conn, two.s)]
    for d in "EF":
        assert read(mirror(two, d) / "2026" / "2026-05" / "a.jpg") == b"A" * 50 and read(mirror(two, d) / "Chats" / "b.jpg") == b"B" * 60
        assert (count(saved(two, d), "files"), count(saved(two, d, "ai.db"), "face")) == (2, 3) and saved(two, d, "settings.json").exists()
        assert sorted(p.name for p in saved(two, d).parent.iterdir()) == ["Photos.mirror", "ai.db", "library.db", "settings.json"]
    assert last(two, 2) == [True, True] and db.get_meta(two.conn, "last_backup")
    again = go(two)
    assert (again["status"], again["copied"], again["archived"]) == ("ok", 0, 0) and two.tidy()
    v = drives.verify(two.s, True, conn=two.conn)
    assert (v["checked"], v["missing"], v["different"], v["problems"]) == (4, [], [], [])


def test_the_drive_letter_does_not_matter_but_the_drive_does(two, monkeypatch):
    go(two)
    put(two, "c.jpg", b"C" * 70)
    monkeypatch.setattr(originals, "volume_of", lambda p: {"E": "another drive"}.get(two.disk(p), "volume " + two.disk(p)))
    r = go(two)
    assert [d["status"] for d in r["drives"]] == ["away", "ok"] and not (mirror(two, "E") / "c.jpg").exists() and r["status"] == "incomplete"


def test_a_drive_that_is_away_never_stops_the_other(two):
    (two.tmp / "E").rename(two.tmp / "away")
    r = go(two)
    assert r["status"] == "incomplete" and [d["status"] for d in r["drives"]] == ["away", "ok"]
    assert "not connected" in r["error_list"][0] and (mirror(two, "F") / "Chats" / "b.jpg").exists()
    assert last(two, 2) == [False, True] and db.get_meta(two.conn, "last_backup") is None  # one still waits for its first
    (two.tmp / "away").rename(two.tmp / "E")
    r = go(two)
    assert r["status"] == "ok" and r["copied"] == 2 and last(two, 2) == [True, True] and db.get_meta(two.conn, "last_backup")
    for d in "EF":
        (two.tmp / d).rename(two.tmp / ("away " + d))
    with pytest.raises(RuntimeError, match="not connected"):
        go(two)
    assert drives.ready(two.s)[0] is False


def test_the_reminder_goes_by_the_drive_that_waits_longest(two):
    go(two)
    db.set_meta(two.conn, "last_backup:volume E:mine", 1000.0)
    (two.tmp / "E").rename(two.tmp / "away")
    go(two)
    assert float(db.get_meta(two.conn, "last_backup")) == 1000.0


def test_a_full_drive_is_left_alone_and_the_other_is_done(two, monkeypatch):
    real = shutil.disk_usage
    monkeypatch.setattr(shutil, "disk_usage", lambda p: types.SimpleNamespace(free=0, total=1, used=1) if two.disk(p) == "E" else real(p))
    r = go(two)
    assert [d["status"] for d in r["drives"]] == ["failed", "ok"] and "Not enough space" in r["drives"][0]["message"]
    assert not mirror(two, "E").exists() and count(saved(two, "E"), "files") == 2  # the small things are still saved
    assert last(two, 2) == [False, True] and r["status"] == "incomplete"


def test_a_file_that_fails_is_told_and_gives_no_new_date(two, monkeypatch):
    real = hashing.copy_with_hash

    def copy(src, dst, *a):
        if two.disk(os.path.dirname(dst)) == "E" and src.endswith("b.jpg"):
            raise OSError("bad sector")
        return real(src, dst, *a)
    monkeypatch.setattr(hashing, "copy_with_hash", copy)
    r = go(two)
    assert [d["status"] for d in r["drives"]] == ["failed", "ok"] and "bad sector" in r["error_list"][0] and last(two, 2) == [False, True]
    assert (mirror(two, "E") / "2026" / "2026-05" / "a.jpg").exists()


def test_unplugged_in_the_middle(two, monkeypatch):
    real = hashing.copy_with_hash

    def copy(src, dst, *a):
        if src.endswith("b.jpg") and "\\E\\" in dst:
            (two.tmp / "E").rename(two.tmp / "away")
        return real(src, dst, *a)
    monkeypatch.setattr(hashing, "copy_with_hash", copy)
    r = go(two)
    assert [d["status"] for d in r["drives"]] == ["failed", "ok"] and "disconnected" in r["drives"][0]["message"]
    assert not (two.tmp / "E").exists() and last(two, 2) == [False, True]


def test_stop_and_go_on(two, monkeypatch):
    stop, real = threading.Event(), hashing.copy_with_hash

    def copy(src, dst, *a):
        r = real(src, dst, *a)
        stop.set()
        return r
    monkeypatch.setattr(hashing, "copy_with_hash", copy)
    r = go(two, cancel=stop)
    assert r["status"] == "cancelled" and [d["status"] for d in r["drives"]] == ["cancelled"] * 2 and last(two, 2) == [False, False]
    assert not mirror(two, "F").exists() and two.tidy()
    monkeypatch.undo()
    for module, name, fake in two.fakes():
        monkeypatch.setattr(module, name, fake)
    monkeypatch.setattr(config, "SETTINGS_FILE", two.tmp / "settings.json")
    r = go(two)
    assert r["status"] == "ok" and r["copied"] == 4 - r["drives"][0]["copied"] % 2


def test_originals_come_first(two):
    """Only on one drive until now. The other gets the full original, and both get the lighter copy the library has."""
    (two.tmp / "F").rename(two.tmp / "away")
    raw = two.shoot()
    two.imp()
    (two.tmp / "away").rename(two.tmp / "F")
    assert not two.on("F").exists()
    r = go(two)
    assert r["status"] == "ok" and r["originals"] == 1 and read(two.on("F")) == read(two.on("E")) == raw
    small = read(two.inbox())
    assert len(small) < len(raw)
    for d in "EF":
        assert read(mirror(two, d) / os.path.relpath(two.inbox(), two.lib)) == small


def test_a_lighter_copy_on_a_drive_is_no_original(two):
    raw = two.shoot()
    two.imp()
    go(two)
    for d in "EF":
        lighten.index_originals(two.conn, str(two.tmp / d / "Mine"))
        os.remove(two.on(d))
    size, h = len(raw), hashing.xxhash.xxh3_128_hexdigest(raw)
    assert [p for p in originals.candidates(two.conn, two.s, size, h) if os.path.exists(p)] == []
    assert two.clearable()["files"] == 0
    r = go(two)
    assert r["status"] == "incomplete" and "originals of 1 photo" in " ".join(r["error_list"])


@pytest.mark.parametrize("where", ["Photos", backup.ARCHIVE])
def test_files_of_the_backup_only_count_while_the_library_has_them(two, where):
    """In full in a mirror, or in an archive: nothing on the phone goes because of them, and they don't replace an original."""
    raw = two.shoot()
    x = two.tmp / "E" / "Mine" / where / "x.jpg"
    x.parent.mkdir(parents=True)
    x.write_bytes(raw)
    two.look()
    two.conn.execute("INSERT INTO originals VALUES ('volume E', ?, ?, ?, ?, ?)", (os.path.splitdrive(x)[1], str(x), len(raw), T, hashing.xxhash.xxh3_128_hexdigest(raw)))
    two.conn.execute("UPDATE phone_files SET state='done', hash=?, sha256=?", (hashing.xxhash.xxh3_128_hexdigest(raw), phone.hashlib.sha256(raw).hexdigest()))
    assert two.clearable()["files"] == 0
    shutil.copy2(x, put(two, "x.jpg"))
    scanner.scan(two.s, conn=two.conn)
    two.conn.execute("UPDATE files SET hash=? WHERE size=?", (hashing.xxhash.xxh3_128_hexdigest(raw), len(raw)))
    assert two.clearable()["files"] == (where == "Photos")


def test_folders_with_originals_from_before_are_not_touched(two):
    for d in "EF":
        for n in ("Old/a.jpg", "Phone/Test 9/b.jpg", "notes.zip"):
            p = two.tmp / d / "Mine" / n
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"original")
    two.s.library_roots.append(str(two.tmp / "Old"))
    two.s.backup_sources, two.s.backup_target = [str(two.tmp / "Old")], str(two.tmp / "E" / "Mine")  # as it was before
    (two.tmp / "Old").mkdir()
    r = go(two)
    assert r["status"] == "ok" and r["archived"] == 0
    for d in "EF":
        assert all(read(two.tmp / d / "Mine" / n) == b"original" for n in ("Old/a.jpg", "Phone/Test 9/b.jpg", "notes.zip")) and archived(two, d) == []


def test_a_folder_that_is_not_ours_is_never_taken_for_the_mirror(two):
    (mirror(two, "E")).mkdir()
    (mirror(two, "E") / "mine.jpg").write_bytes(b"mine")
    r = go(two)
    assert [d["status"] for d in r["drives"]] == ["failed", "ok"] and "other files" in r["error_list"][0]
    assert [p.name for p in mirror(two, "E").iterdir()] == ["mine.jpg"] and not saved(two, "E").parent.exists()
    assert not drives.state(two.conn, two.s)[0]["ready"]


def test_it_asks_for_each_drive(two):
    for i in range(40):
        put(two, f"many/{i}.jpg", b"m" * (100 + i))
    go(two)
    (two.tmp / "E").rename(two.tmp / "away")
    shutil.rmtree(two.lib / "many")
    r = go(two)
    assert r["status"] == "is waiting for your answer" and "40 of 42 files" in r["ask"] and list(r["yes"]) == ["volume F:mine"]
    assert archived(two, "F") == [] and last(two, 2) == [True, True]
    (two.tmp / "away").rename(two.tmp / "E")
    r = go(two, yes=r["yes"])  # said for F only
    assert [d["status"] for d in r["drives"]] == ["ask", "ok"] and len(archived(two, "F")) == 40 and archived(two, "E") == []
    r = go(two, yes=r["yes"])
    assert r["status"] == "ok" and len(archived(two, "E")) == 40 and "ask" not in r
    assert go(two, yes={"volume E:mine": "nonsense"})["status"] == "ok"


def full(env, drive, raw):  # noqa: F811
    return [str(p.relative_to(env.tmp / drive / "Mine")) for p in env.stored(drive) if read(p) == raw]


def make_lighter(env, name="Trip/a.jpg"):  # noqa: F811
    """A photo that is in the mirror on E in full, and lighter in the library since. Returns (its path, its original content)."""
    a = photo(str(env.lib / name))
    raw = read(a)
    go(env)
    lighten.index_originals(env.conn, str(mirror(env, "E")))
    lighten.run(env.conn, env.s)
    assert len(read(a)) < len(raw)
    return a, raw


# ---------- a drive only has a new date if every original is there ----------
def test_a_failed_original_is_not_forgotten_when_the_next_one_works(two, monkeypatch):
    (two.tmp / "F").rename(two.tmp / "away")
    raw = two.shoot("a.jpg")
    two.shoot("b.jpg", data=raw[:-2] + b"zz\xff\xd9", mtime=T + 100)
    two.imp()
    (two.tmp / "away").rename(two.tmp / "F")
    real = phone._place

    def place(src, store, rel, *a):
        if two.disk(os.path.dirname(store)) == "F" and rel.endswith("a.jpg"):
            raise OSError("bad sector")
        return real(src, store, rel, *a)
    monkeypatch.setattr(phone, "_place", place)
    r = go(two)
    assert [d["status"] for d in r["drives"]] == ["ok", "failed"] and last(two, 2) == [True, False] and two.on("F", "b.jpg").exists()
    assert "The original of a.jpg is not there: bad sector" in r["error_list"][0]
    monkeypatch.setattr(phone, "_place", real)
    assert go(two)["status"] == "ok" and read(two.on("F")) == raw and last(two, 2) == [True, True]


def test_an_original_that_is_damaged_everywhere_counts_as_missing(two):
    (two.tmp / "F").rename(two.tmp / "away")
    two.shoot()
    two.imp()
    (two.tmp / "away").rename(two.tmp / "F")
    with open(two.on("E"), "r+b") as f:
        f.seek(-5, 2)
        f.write(b"XXXXX")
    os.utime(two.on("E"), (T, T))
    r = go(two)
    assert r["drives"][1]["status"] == "failed" and "not the same" in r["drives"][1]["message"] and not two.on("F").exists()
    assert last(two, 2)[1] is False


def test_originals_that_are_only_on_the_drive_that_is_away(two):
    (two.tmp / "E").rename(two.tmp / "away E")
    raw = two.shoot()
    two.imp()
    (two.tmp / "F").rename(two.tmp / "away F")
    (two.tmp / "away E").rename(two.tmp / "E")
    r = go(two)
    assert [d["status"] for d in r["drives"]] == ["failed", "away"] and last(two, 2) == [False, False] and full(two, "E", raw) == []
    assert "The original of a.jpg is not there: the drive that has it is not connected" in r["drives"][0]["message"]
    (two.tmp / "away F").rename(two.tmp / "F")
    assert go(two)["status"] == "ok" and read(two.on("E")) == raw and last(two, 2) == [True, True]


def test_what_was_known_already_also_gets_to_the_other_drive(two):
    raw = two.shoot()
    old = two.tmp / "E" / "Mine" / "Old" / "a.jpg"
    old.parent.mkdir(parents=True)
    old.write_bytes(raw)
    os.utime(old, (T, T))
    lighten.index_originals(two.conn, str(two.tmp / "E" / "Mine"))
    (two.tmp / "F").rename(two.tmp / "away")
    two.imp()
    (two.tmp / "away").rename(two.tmp / "F")
    assert two.states() == ["known"]
    r = go(two)
    assert (r["status"], r["originals"]) == ("ok", 1) and full(two, "F", raw) == [os.path.join("Phone", "Test 9", "DCIM", "Camera", "a.jpg")]
    assert full(two, "E", raw) == [os.path.join("Old", "a.jpg")]


def test_what_is_in_the_sorted_library_in_full_is_not_copied_twice(two):
    raw = two.shoot()
    p = put(two, "Trip/a.jpg", raw)
    scanner.scan(two.s, conn=two.conn)
    two.conn.execute("UPDATE files SET hash=? WHERE path=?", (hashing.full_hash(str(p)), str(p)))
    two.imp()
    assert two.states() == ["known"]
    r = go(two)
    assert (r["status"], r["originals"]) == ("ok", 0) and [full(two, d, raw) for d in "EF"] == [[os.path.join("Photos", "Trip", "a.jpg")]] * 2


def test_the_original_of_every_lighter_copy_gets_to_the_other_drive(two):
    """It never came from a phone, and its original is only in the mirror on E."""
    (two.tmp / "F").rename(two.tmp / "away")
    _, raw = make_lighter(two)
    (two.tmp / "away").rename(two.tmp / "F")
    there = os.path.join("Phone", phone.FROM_PC, "Trip", "a.jpg")
    r = go(two)
    assert (r["status"], r["originals"]) == ("ok", 1) and full(two, "F", raw) == [there] and full(two, "E", raw) == [os.path.join("Photos", "Trip", "a.jpg")]
    assert os.path.getmtime(two.tmp / "F" / "Mine" / there) == os.path.getmtime(mirror(two, "E") / "Trip" / "a.jpg")
    r = go(two)
    assert (r["status"], r["originals"], r["copied"]) == ("ok", 0, 0) and two.tidy()


def test_the_original_of_a_lighter_copy_that_is_out_of_reach(two):
    (two.tmp / "F").rename(two.tmp / "away")
    make_lighter(two)
    (two.tmp / "E").rename(two.tmp / "away E")
    (two.tmp / "away").rename(two.tmp / "F")
    r = go(two)
    assert [d["status"] for d in r["drives"]] == ["away", "failed"] and "original of a.jpg" in r["drives"][1]["message"] and last(two, 2)[1] is False


def test_a_drive_that_was_away_while_originals_were_copied(two, monkeypatch):
    (two.tmp / "F").rename(two.tmp / "away")
    two.shoot()
    two.imp()
    (two.tmp / "away").rename(two.tmp / "F")
    real = phone.catch_up

    def blink(*a, **k):
        (two.tmp / "F").rename(two.tmp / "away")
        try:
            return real(*a, **k)
        finally:
            (two.tmp / "away").rename(two.tmp / "F")
    monkeypatch.setattr(phone, "catch_up", blink)
    r = go(two)
    assert [d["status"] for d in r["drives"]] == ["ok", "failed"] and "not connected the whole time" in r["error_list"][0] and last(two, 2) == [True, False]


def test_what_nobody_misses_does_not_hold_up_the_date(two):
    """Imported, then removed here and on every drive."""
    two.shoot()
    two.imp()
    os.remove(two.inbox())
    for d in "EF":
        os.remove(two.on(d))
    assert go(two)["status"] == "ok"


@pytest.mark.parametrize("what", ["file", "folder"])
def test_a_lighter_copy_that_was_renamed_by_hand(two, what):
    """In Explorer, and nothing was scanned since. F never had its original."""
    (two.tmp / "F").rename(two.tmp / "away")
    a, raw = make_lighter(two)
    (two.tmp / "away").rename(two.tmp / "F")
    now = two.lib / ("Trip/z.jpg" if what == "file" else "Sorted/a.jpg")
    os.rename(a, now) if what == "file" else (two.lib / "Trip").rename(two.lib / "Sorted")
    texts = []
    r = drives.run(two.conn, two.s, lambda i, n, text="": texts.append(text))
    assert (r["status"], r["originals"]) == ("ok", 1) and len(full(two, "F", raw)) == 1 and last(two, 2) == [True, True]
    assert texts[0] == "Looking for new and moved files" and any(t.startswith("Working out which originals") for t in texts)
    assert [x[0] for x in two.conn.execute("SELECT path FROM files WHERE path LIKE '%Trip%' OR path LIKE '%Sorted%'")] == [str(now)]


def test_the_library_is_looked_at_even_if_it_is_no_library_folder(two):
    (two.tmp / "F").rename(two.tmp / "away")
    a, raw = make_lighter(two)
    (two.tmp / "away").rename(two.tmp / "F")
    os.rename(a, two.lib / "z.jpg")
    two.s.library_roots = [str(two.tmp / "nothing")]
    assert drives.run(two.conn, two.s)["status"] == "ok" and len(full(two, "F", raw)) == 1


def test_no_new_date_when_looking_for_files_fails(two, monkeypatch):
    def broken(*a):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(scanner, "scan", broken)
    r = drives.run(two.conn, two.s)
    assert [d["status"] for d in r["drives"]] == ["failed"] * 2 and "disk I/O error" in r["error_list"][0] and last(two, 2) == [False, False]
    assert r["copied"] == 4 and read(mirror(two, "E") / "Chats" / "b.jpg") == b"B" * 60  # what is there is saved anyway


def test_no_new_date_when_a_folder_can_not_be_looked_at(two, monkeypatch):
    real = scanner.walk_roots

    def walk(s, progress, cancel, unreadable, roots):
        unreadable += [str(two.lib / "System Volume Information"), *([str(two.lib / "Chats")] if bad else [])]  # the first one belongs to Windows
        return real(s, progress, cancel, unreadable, roots)
    monkeypatch.setattr(scanner, "walk_roots", walk)
    bad = True
    r = drives.run(two.conn, two.s)
    assert r["status"] == "incomplete" and "Chats could not be read" in r["error_list"][0] and last(two, 2) == [False, False]
    bad = False
    assert drives.run(two.conn, two.s)["status"] == "ok"


def test_no_new_date_when_another_library_folder_can_not_be_read(two, monkeypatch):
    """The lighter copy is in there, and its original is not on F."""
    old = two.tmp / "Old"
    old.mkdir()
    two.s.library_roots.append(str(old))
    (two.tmp / "F").rename(two.tmp / "away")
    a, raw = make_lighter(two)
    shutil.move(a, old / "a.jpg")
    go(two)
    (two.tmp / "away").rename(two.tmp / "F")
    real = os.scandir

    def scandir(p):
        if str(p) == str(old):
            raise PermissionError(13, "Access is denied", str(p))
        return real(p)
    monkeypatch.setattr(os, "scandir", scandir)
    r = drives.run(two.conn, two.s)
    assert r["status"] == "incomplete" and f"{old} could not be read" in r["error_list"][0] and last(two, 2)[1] is False and full(two, "F", raw) == []
    monkeypatch.setattr(os, "scandir", real)
    assert drives.run(two.conn, two.s)["status"] == "ok" and len(full(two, "F", raw)) == 1


def test_no_new_date_when_the_library_was_away_for_a_moment(two, monkeypatch):
    (two.tmp / "F").rename(two.tmp / "away")
    _, raw = make_lighter(two)
    (two.tmp / "away").rename(two.tmp / "F")
    real, before = scanner.scan, db.get_meta(two.conn, "last_backup:volume E:mine")

    def blink(*a, **k):
        two.lib.rename(two.tmp / "gone")
        try:
            return real(*a, **k)
        finally:
            (two.tmp / "gone").rename(two.lib)
    monkeypatch.setattr(scanner, "scan", blink)
    r = drives.run(two.conn, two.s)
    assert [d["status"] for d in r["drives"]] == ["failed"] * 2 and "was not there for a moment" in r["error_list"][0] and r["archived"] == 0
    assert last(two, 2)[1] is False and db.get_meta(two.conn, "last_backup:volume E:mine") == before
    monkeypatch.setattr(scanner, "scan", real)
    assert drives.run(two.conn, two.s)["status"] == "ok" and len(full(two, "F", raw)) == 1


def test_what_a_crash_left_half_done_is_put_right_first(two, monkeypatch):
    done = []
    settle, scan = lighten.settle, scanner.scan
    monkeypatch.setattr(lighten, "settle", lambda *a: done.append("settle") or settle(*a))
    monkeypatch.setattr(scanner, "scan", lambda *a: done.append("scan") or scan(*a))
    assert drives.run(two.conn, two.s)["status"] == "ok" and done == ["settle", "scan"]


def test_unreadable_folders_are_told_by_the_scan(two, monkeypatch):
    real = os.scandir

    def scandir(p):
        if str(p) == str(two.lib / "Chats"):
            raise PermissionError(13, "Access is denied", str(p))
        return real(p)
    assert scanner.scan(two.s, conn=two.conn)["unreadable"] == []
    monkeypatch.setattr(os, "scandir", scandir)
    assert scanner.scan(two.s, conn=two.conn)["unreadable"] == [str(two.lib / "Chats")]


@pytest.mark.parametrize("when", ["Looking for new", "Working out which"])
def test_stopped_before_anything_is_copied(two, when):
    stop = threading.Event()
    r = drives.run(two.conn, two.s, lambda i, n, text="": text.startswith(when) and stop.set(), stop)
    assert r["status"] == "cancelled" and [d["status"] for d in r["drives"]] == ["cancelled"] * 2 and last(two, 2) == [False, False]
    assert not mirror(two, "E").exists() and db.get_meta(two.conn, "last_backup") is None


# ---------- what was cut off ----------
def test_unfinished_copies_of_an_earlier_backup_go(two):
    go(two)
    put(two, "new.jpg", b"new photo" * 9)
    for d in "EF":
        for n, data in (("new.jpg.99999999.pvtmp", b"new photo" * 4), ("Chats/b.jpg.99999999.pvtmp", b"B" * 60),  # ours
                        ("Chats/gone.jpg.99999999.pvtmp", b"B" * 9), ("2026/2026-05/a.jpg.99999999.pvtmp", b"AAx"),  # has something of its own
                        ("b.jpg.pvtmp", b"B"), ("notes.pvtmp", b"n")):
            (mirror(two, d) / n).write_bytes(data)
        for p in (two.tmp / d / "Mine" / phone.STORE / phone.TEMP, two.tmp / d / "Mine" / phone.STORE / "Old" / phone.TEMP, two.tmp / d / "Mine" / "c.jpg.1.pvtmp"):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"half")
    r = go(two)
    assert (r["status"], r["copied"], r["archived"]) == ("ok", 2, 0)
    for d in "EF":
        left = sorted(str(p.relative_to(two.tmp / d / "Mine")).replace(os.sep, "/") for p in (two.tmp / d).rglob("*.pvtmp"))
        assert left == ["Phone/Old/photovault-copy.pvtmp", "Photos/2026/2026-05/a.jpg.99999999.pvtmp", "Photos/Chats/gone.jpg.99999999.pvtmp",
                        "Photos/b.jpg.pvtmp", "Photos/notes.pvtmp", "c.jpg.1.pvtmp"]


def test_nothing_is_cleaned_in_a_folder_that_is_not_ours(two):
    two.s.phone_targets, two.s.backup_target = [], str(two.tmp / "Disk")
    tmp = two.tmp / "Disk" / "Photos" / "Chats" / "b.jpg.123.pvtmp"
    tmp.parent.mkdir(parents=True)
    tmp.write_bytes(b"B")
    assert go(two)["status"] == "ok" and tmp.exists()
    assert go(two)["status"] == "ok" and not tmp.exists()  # by now it is the mirror of this app


# ---------- files that are only somewhere else now ----------
def test_sorting_the_library_only_moves_files_in_the_backup(two, monkeypatch):
    for i in range(40):
        put(two, f"00_Inbox/{i}.jpg", b"m" * (100 + i), T + i)
    go(two)
    (two.lib / "00_Inbox").rename(two.lib / "Trip")
    copied = []
    real = hashing.copy_with_hash
    monkeypatch.setattr(hashing, "copy_with_hash", lambda *a: copied.append(a) or real(*a))
    p = drives.plan(two.s, conn=two.conn)
    assert (p["moved"], p["new"], p["removed"], p["bytes"], p["ask"]) == (80, 0, 0, 0, [])
    r = go(two)
    assert (r["status"], r["moved"], r["copied"], r["archived"]) == ("ok", 80, 0, 0) and copied == []
    for d in "EF":
        assert read(mirror(two, d) / "Trip" / "7.jpg") == b"m" * 107 and not (mirror(two, d) / "00_Inbox").exists() and archived(two, d) == []
    assert drives.verify(two.s, True, conn=two.conn)["different"] == []


def test_same_size_and_time_but_another_photo(two):
    go(two)
    os.remove(two.lib / "Chats" / "b.jpg")
    put(two, "Other/c.jpg", b"C" * 60)
    r = go(two)
    assert (r["status"], r["moved"], r["copied"], r["archived"]) == ("ok", 0, 2, 2)
    for d in "EF":
        assert read(mirror(two, d) / "Other" / "c.jpg") == b"C" * 60 and archived(two, d) == ["b.jpg"]


def test_when_it_could_be_several_nothing_is_guessed(two):
    for n in "12":
        put(two, f"x/{n}.jpg", n.encode() * 90)
    go(two)
    (two.lib / "x").rename(two.lib / "y")
    r = go(two)
    assert (r["moved"], r["copied"], r["archived"]) == (0, 4, 4)
    assert read(mirror(two, "E") / "y" / "1.jpg") == b"1" * 90


def test_the_original_of_a_lighter_copy_is_not_moved(two):
    """In full in the mirror, then lighter in the library: this one is the original now."""
    two.s.phone_targets = two.s.phone_targets[:1]
    a = photo(str(two.lib / "Trip" / "a.jpg"))
    raw = read(a)
    go(two)
    there = mirror(two, "E") / "Trip" / "a.jpg"
    lighten.index_originals(two.conn, str(mirror(two, "E")))
    lighten.run(two.conn, two.s)
    assert len(read(a)) < len(raw)
    (two.lib / "Trip").rename(two.lib / "Sorted")
    r = go(two)
    assert (r["status"], r["moved"], r["archived"]) == ("ok", 0, 0) and read(there) == raw
    assert read(mirror(two, "E") / "Sorted" / "a.jpg") == read(two.lib / "Sorted" / "a.jpg")


def test_a_moved_file_is_still_known_as_an_original(two):
    go(two)
    lighten.index_originals(two.conn, str(mirror(two, "E")))
    (two.lib / "Chats").rename(two.lib / "Talks")
    go(two)
    rows = [r[0] for r in two.conn.execute("SELECT path FROM originals WHERE size=60")]
    assert rows == [str(mirror(two, "E") / "Talks" / "b.jpg")]


def test_unreadable_is_not_gone(two, monkeypatch):
    """The library's file can't be read just now: the one in the backup stays where it is."""
    go(two)
    (two.lib / "Chats").rename(two.lib / "Talks")
    real = hashing.full_hash

    def bad(p, *a):
        if str(p) == str(two.lib / "Talks" / "b.jpg"):
            raise OSError("bad sector")
        return real(p, *a)
    monkeypatch.setattr(hashing, "full_hash", bad)
    r = go(two)
    assert [(d["status"], d["moved"], d["archived"]) for d in r["drives"]] == [("failed", 0, 0)] * 2 and "bad sector" in r["error_list"][0]
    assert read(mirror(two, "E") / "Chats" / "b.jpg") == b"B" * 60 and archived(two, "E") == []
    monkeypatch.setattr(hashing, "full_hash", real)
    r = go(two)
    assert (r["status"], r["moved"]) == ("ok", 2)


def test_an_unreadable_file_in_the_backup_does_not_stop_the_new_one(two, monkeypatch):
    go(two)
    (two.lib / "Chats").rename(two.lib / "Talks")
    real = hashing.full_hash

    def bad(p, *a):
        if str(p).endswith(os.path.join("Chats", "b.jpg")):
            raise OSError("bad sector")
        return real(p, *a)
    monkeypatch.setattr(hashing, "full_hash", bad)
    r = go(two)
    assert (r["status"], r["copied"], r["archived"]) == ("ok", 2, 0) and read(mirror(two, "E") / "Talks" / "b.jpg") == b"B" * 60
    assert read(mirror(two, "E") / "Chats" / "b.jpg") == b"B" * 60


def test_the_library_drops_out_while_files_are_moved(two, monkeypatch):
    for i in range(60):
        put(two, f"Inbox/{i}.jpg", b"m" * (100 + i), T + i)
    go(two)
    (two.lib / "Inbox").rename(two.lib / "Trip")
    scanner.scan(two.s, conn=two.conn)
    real, n = hashing.full_hash, []

    def drop(p, *a):
        if str(p).startswith(str(two.lib / "Trip")):
            n.append(p)
            if len(n) == 5:
                two.lib.rename(two.tmp / "gone")
        return real(p, *a)
    monkeypatch.setattr(hashing, "full_hash", drop)
    r = drives.run(two.conn, two.s)
    assert r["drives"][0]["moved"] == 4 and "Folder disappeared" in r["drives"][0]["message"] and r["status"] == "incomplete"
    assert [archived(two, d) for d in "EF"] == [[], []] and sum(p.is_file() for p in mirror(two, "E").rglob("*")) == 62


def test_only_upper_and_lower_case(two):
    for i in range(60):
        put(two, f"Trip/sub/{i}.jpg", b"m" * 100, T)  # all of one size and time
    go(two)
    for a, b in (("Trip", "TRIP"), ("TRIP/sub/7.jpg", "TRIP/sub/7.JPG")):
        os.rename(two.lib / a, two.lib / "x")
        os.rename(two.lib / "x", two.lib / b)
    put(two, "TRIP/sub/8.jpg", b"changed")
    r = go(two)
    assert (r["status"], r["archived"], r["copied"], r["updated"], "ask" in r) == ("ok", 0, 0, 2, False)
    for d in "EF":
        assert "TRIP" in os.listdir(mirror(two, d)) and {"7.JPG", "8.jpg"} <= set(os.listdir(mirror(two, d) / "TRIP" / "sub"))
        assert read(mirror(two, d) / "TRIP" / "sub" / "8.jpg") == b"changed" and archived(two, d) == ["8.jpg"]
    r = go(two)
    assert (r["status"], r["moved"], r["archived"], r["copied"]) == ("ok", 0, 0, 0)
    assert drives.verify(two.s, True, conn=two.conn)["missing"] == []


def test_originals_in_a_folder_with_other_case_are_still_known(two):
    go(two)
    lighten.index_originals(two.conn, str(mirror(two, "E")))
    os.rename(two.lib / "Chats", two.lib / "x")
    os.rename(two.lib / "x", two.lib / "CHATS")
    go(two)
    assert [r[0] for r in two.conn.execute("SELECT path FROM originals WHERE size=60")] == [str(mirror(two, "E") / "CHATS" / "b.jpg")]


def test_a_lighter_copy_with_other_case(two):
    """Its original is in the mirror under the old name and stays. That must not be a problem on every run."""
    two.s.phone_targets = two.s.phone_targets[:1]
    a, raw = make_lighter(two)
    os.rename(a, two.lib / "x.jpg")
    os.rename(two.lib / "x.jpg", two.lib / "Trip" / "A.jpg")
    os.rename(two.lib / "Trip", two.lib / "x")
    os.rename(two.lib / "x", two.lib / "TRIP")
    for _ in range(2):
        r = go(two)
        assert (r["status"], r["error_list"], r["archived"], r["copied"]) == ("ok", [], 0, 0)
        assert read(mirror(two, "E") / "Trip" / "a.jpg") == raw
    v = drives.verify(two.s, True, conn=two.conn)
    assert (v["missing"], v["different"], v["extra"], v["lighter"]) == ([], [], [], 1)


def test_other_photos_of_the_same_size_and_time_are_asked_about_first(two, monkeypatch):
    two.s.phone_targets = two.s.phone_targets[:1]
    for i in range(40):
        put(two, f"x/{i}.jpg", b"m" * (100 + i), T + i)
    go(two)
    shutil.rmtree(two.lib / "x")
    for i in range(40):
        put(two, f"y/{i}.jpg", b"n" * (100 + i), T + i)
    assert drives.plan(two.s, conn=two.conn)["moved"] == 40  # it can't know better before it reads them
    r = go(two)
    assert r["status"] == "is waiting for your answer" and "40 of 42 files" in r["ask"] and (r["archived"], r["copied"]) == (0, 0)
    assert archived(two, "E") == [] and read(mirror(two, "E") / "x" / "7.jpg") == b"m" * 107
    real = shutil.disk_usage
    monkeypatch.setattr(shutil, "disk_usage", lambda p: types.SimpleNamespace(free=512 * 1024**2 + 10, total=1, used=1) if two.disk(p) == "E" else real(p))
    full_ = go(two, yes=r["yes"])
    assert "Not enough space" in full_["drives"][0]["message"] and archived(two, "E") == []
    monkeypatch.setattr(shutil, "disk_usage", real)
    r = go(two, yes=r["yes"])
    assert (r["status"], r["archived"], r["copied"]) == ("ok", 40, 40) and read(mirror(two, "E") / "y" / "7.jpg") == b"n" * 107


def test_a_file_moves_to_the_name_of_its_folder(two):
    """Nothing makes room by itself here: the folder is only free once the file in it is gone."""
    put(two, "x.jpg/a.jpg", b"m" * 99)
    go(two)
    os.rename(two.lib / "x.jpg" / "a.jpg", two.lib / "t")
    os.rmdir(two.lib / "x.jpg")
    os.rename(two.lib / "t", two.lib / "x.jpg")
    r = go(two)
    assert r["status"] == "ok" and read(mirror(two, "E") / "x.jpg") == b"m" * 99


def test_files_that_swap_places_in_a_chain(two):
    for n, size in (("a", 70), ("b", 71), ("c", 72)):
        put(two, f"x/{n}.jpg", n.encode() * size, T)
    go(two)
    for a, b in (("c", "d"), ("b", "c"), ("a", "b")):
        os.rename(two.lib / "x" / f"{a}.jpg", two.lib / "x" / f"{b}.jpg")
    r = go(two)
    assert r["status"] == "ok" and [read(mirror(two, "E") / "x" / f"{n}.jpg")[:1] for n in "bcd"] == [b"a", b"b", b"c"]


def test_a_photo_with_the_name_of_a_folder_that_has_an_original(two):
    two.s.phone_targets = two.s.phone_targets[:1]
    _, raw = make_lighter(two, "Trip.jpg/a.jpg")
    (two.lib / "Trip.jpg").rename(two.lib / "Sorted")
    put(two, "Trip.jpg", b"new photo with that name")
    for copied in (2, 0):
        r = go(two)
        assert (r["status"], r["copied"], r["archived"]) == ("ok", copied, 0)
        assert read(mirror(two, "E") / "Trip.jpg" / "a.jpg") == raw and archived(two, "E") == []
        assert read(mirror(two, "E") / "Trip (from the library).jpg") == b"new photo with that name"
    assert drives.verify(two.s, True, conn=two.conn)["missing"] == []


def test_a_folder_is_never_moved_to_the_archive(two, monkeypatch):
    """Something turned into a folder after it was looked at."""
    go(two)
    os.remove(two.lib / "Chats" / "b.jpg")
    put(two, "new.jpg", b"new")
    real = backup.plan

    def late(s, *a):
        out = real(s, *a)
        for n in ("Chats/b.jpg", "new.jpg"):
            p = mirror(two, two.disk(s.backup_target)) / n
            if p.is_file():
                p.unlink()
            p.mkdir()
            (p / "only copy.jpg").write_bytes(b"only copy")
        return out
    monkeypatch.setattr(backup, "plan", late)
    r = go(two)
    assert [(d["status"], d["archived"]) for d in r["drives"]] == [("failed", 0)] * 2 and "was left alone" in r["error_list"][0]
    for n in ("Chats/b.jpg", "new.jpg"):
        assert read(mirror(two, "E") / n / "only copy.jpg") == b"only copy"
    assert archived(two, "E") == [] and two.tidy()


@pytest.mark.parametrize("n", [1, 40])
def test_an_older_backup_beside_it_does_not_make_the_folder_ours(two, n):
    saved(two, "E").parent.mkdir()
    saved(two, "E").write_bytes(b"")
    mirror(two, "E").mkdir()
    for i in range(n):
        (mirror(two, "E") / f"mine{i}.jpg").write_bytes(b"only copy %d" % i)
    r = go(two)
    assert [d["status"] for d in r["drives"]] == ["failed", "ok"] and "other files" in r["error_list"][0] and archived(two, "E") == []
    assert len(os.listdir(mirror(two, "E"))) == n and not backup.is_ours(str(mirror(two, "E"))) and backup.is_ours(str(mirror(two, "F")))


# ---------- names, faces and dates ----------
def test_when_most_names_are_gone_the_good_copy_stays_for_good(two):
    p, c = ai(two, 500)
    go(two, data=[str(p)])
    c.execute("DELETE FROM face WHERE rowid>5")
    c.commit()
    for day in range(4):
        for d in "EF":
            for f in saved(two, d).parent.glob("*.db"):
                os.utime(f, (os.path.getmtime(f) - 90000,) * 2)
        r = go(two, data=[str(p)])
        assert r["status"] == "ok" and len(r["notices"]) == (0 if day else 2)
        assert day or "far fewer faces" in r["notices"][0] and "5 instead of 500" in r["notices"][0]
    c.close()
    for d in "EF":
        kept = list(saved(two, d).parent.glob("ai until *.db"))
        assert len(kept) == 1 and count(kept[0], "face") == 500 and count(saved(two, d, "ai.db"), "face") == 5


def test_a_damaged_copy_does_not_replace_the_one_before(two):
    p, c = ai(two)
    for day in range(2):
        go(two, data=[str(p)])
    c.close()
    there, before = saved(two, "E", "ai.db"), saved(two, "E", "ai (before).db")
    there.write_bytes(b"SQLite format 3\0" + b"broken" * 2000)
    os.utime(there, (T, T))
    assert go(two, data=[str(p)])["status"] == "ok" and (count(there, "face"), count(before, "face")) == (3, 3)


def test_the_last_copy_stays_until_a_new_one_is_good(two, monkeypatch):
    p, c = ai(two)
    go(two, data=[str(p)])
    c.execute("DELETE FROM face WHERE rowid=1")
    c.commit()
    go(two, data=[str(p)])
    before = saved(two, "E", "ai (before).db")
    assert (count(saved(two, "E", "ai.db"), "face"), count(before, "face")) == (2, 3)
    go(two, data=[str(p)])  # the same day: the good one is not pushed out
    assert count(before, "face") == 3
    c.close()
    for x in ("", "-wal", "-shm"):
        if os.path.exists(str(p) + x):
            os.remove(str(p) + x)
    p.write_bytes(b"SQLite format 3\0" + b"broken" * 2000)
    r = go(two, data=[str(p)])
    assert r["status"] == "incomplete" and "ai.db could not be saved" in r["error_list"][0] and count(saved(two, "E", "ai.db"), "face") == 2
    assert count(saved(two, "E"), "files") == 2 and not list(saved(two, "E").parent.glob("*.pvtmp*"))


def test_a_new_index_does_not_replace_what_the_lost_one_knew(two):
    p, c = ai(two)
    c.close()
    go(two, data=[str(p)])
    two.conn.close()
    two.conn = db.connect(two.tmp / "new.db")
    r = go(two, data=[str(p)])
    assert r["status"] == "ok"
    names = sorted(x.name for x in saved(two, "E").parent.iterdir())
    assert len([n for n in names if " until " in n]) == 2 and {"library.db", "ai.db"} <= set(names)
    go(two, data=[str(p)])
    assert len([n for n in saved(two, "E").parent.iterdir() if " until " in n.name]) == 2


# ---------- what the user is told ----------
def test_library_files_outside_the_sorted_folders_are_named(two):
    old = two.tmp / "Old"
    (old / "x").mkdir(parents=True)
    two.s.library_roots.append(str(old))
    assert go(two)["left_out"] == []  # nothing in there
    (old / "x" / "1.jpg").write_bytes(b"1")
    r = go(two)
    assert r["status"] == "ok" and r["uncovered"] == [str(old)] and "1 file in" in r["left_out"][0]
    assert r["notices"] == []  # Care shows it all the time, so it is not said after every backup
    two.s.library_roots = [str(two.tmp / "nothing")]


def test_no_library_no_backup(two):
    go(two)
    db.set_meta(two.conn, "last_backup", 5.0)
    shutil.move(two.lib, two.tmp / "gone")
    with pytest.raises(RuntimeError, match="Folder not found"):
        drives.run(two.conn, two.s)
    two.lib.mkdir()
    r = drives.run(two.conn, two.s)  # empty: the copies stay as they are
    assert r["status"] == "incomplete" and [d["status"] for d in r["drives"]] == ["failed"] * 2 and (mirror(two, "E") / "Chats" / "b.jpg").exists()
    assert float(db.get_meta(two.conn, "last_backup")) != 0 and archived(two, "E") == []


def test_the_places_of_one_target_are_closed_for_the_next(two):
    for n in ("Photos", backup.ARCHIVE, backup.DB_DIR):
        p = two.tmp / "E" / "Mine" / n / "x"
        p.mkdir(parents=True)
        with pytest.raises(ValueError, match="backup"):
            phone.add_target(two.s, str(p))
    (two.tmp / "E" / "Other").mkdir()
    phone.add_target(two.s, str(two.tmp / "E" / "Other"))
    assert [t["state"] for t in phone.targets(two.s)] == ["ready"] * 3


def test_a_library_called_like_the_folder_of_the_originals(two):
    two.s.organized_root = str(two.tmp / "other" / "Phone")
    two.s.backup_target = ""
    (two.tmp / "other" / "Phone").mkdir(parents=True)
    (two.tmp / "other" / "Phone" / "a.jpg").write_bytes(b"a")
    assert [t["state"] for t in phone.targets(two.s)] == ["ready"] * 2
    assert backup.places(two.s, [str(two.tmp / "E" / "Mine")])[0] == []  # the originals there go on counting
    r = drives.run(two.conn, two.s)
    assert [d["status"] for d in r["drives"]] == ["failed"] * 2 and not (two.tmp / "E" / "Mine" / "Phone").exists()


def test_without_drives_it_is_the_backup_of_one_folder(two):
    two.s.phone_targets = []
    two.s.backup_target = str(two.tmp / "Disk")
    p, c = ai(two)
    c.close()
    r = drives.run(two.conn, two.s, data=[str(p)])
    assert (r["status"], r["copied"]) == ("ok", 2) and "drives" not in r and db.get_meta(two.conn, "last_backup")
    assert count(two.tmp / "Disk" / backup.DB_DIR / "ai.db", "face") == 3
    assert drives.verify(two.s, conn=two.conn)["missing"] == [] and drives.ready(two.s) == (True, "")


def test_restore_from_either_drive_and_the_dashboard(two):
    go(two)
    os.remove(two.lib / "Chats" / "b.jpg")
    assert drives.restore(two.s, str(mirror(two, "F") / "Chats" / "b.jpg")) == str(two.lib / "Chats" / "b.jpg")
    assert read(two.lib / "Chats" / "b.jpg") == b"B" * 60
    assert stats.collect(two.conn, two.s)["disk_backup"]
