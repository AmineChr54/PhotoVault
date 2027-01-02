import datetime as dt
import os
import struct

import time

import pytest
from PIL import Image

from photovault.core import (backup, config, db, dates, dupes, health, importer, joblock, journal, marks, organize, periods,
                             quarantine, scanner, stats)


def make_jpg(path, color=(200, 30, 30), size=(400, 300), exif_date=None, pattern=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img = Image.new("RGB", size, color)
    if pattern:
        for x in range(size[0]):
            for y in range(0, size[1], 7):
                img.putpixel((x, y), ((x * 3) % 255, (y * 5) % 255, 90))
        for x in range(0, size[0] // 2):
            for y in range(size[1] // 2):
                img.putpixel((x, y), (20, 20, 20))
    exif = Image.Exif()
    if exif_date:
        exif.get_ifd(0x8769)[36867] = exif_date
        exif[272] = "Redmi 10"
    img.save(path, "JPEG", quality=90, exif=exif)


def write(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


@pytest.fixture
def env(tmp_path):
    lib = tmp_path / "Library"
    org = tmp_path / "Photos"
    s = config.Settings(library_roots=[str(lib), str(org)], organized_root=str(org),
                        quarantine_dir=str(tmp_path / "_Q"), backup_sources=[str(org)],
                        backup_target=str(tmp_path / "Backup"))
    conn = db.connect(tmp_path / "lib.db")
    return s, conn, lib, org, tmp_path


# ---------- dates ----------
@pytest.mark.parametrize("name,expected", [
    ("IMG_20210812_153012.jpg", dt.datetime(2021, 8, 12, 15, 30, 12)),
    ("PXL_20240501_101500123.jpg", dates._utc_to_local(dt.datetime(2024, 5, 1, 10, 15, 0))),
    ("Snapchat-1301239521.mp4", None),  # a random number, not a time
    ("1634567890.jpg", dt.datetime.fromtimestamp(1634567890)),
    ("WoWScrnShot_040521_224729.jpg", dt.datetime(2021, 4, 5, 22, 47, 29)),
    ("IMG-20190703-WA0012.jpg", dt.datetime(2019, 7, 3)),
    ("Screenshot_2022-01-05-21-03-44-123_com.app.jpg", dt.datetime(2022, 1, 5, 21, 3, 44)),
    ("VID_20200101_000001.mp4", dt.datetime(2020, 1, 1, 0, 0, 1)),
    ("DSC00123.JPG", None),
])
def test_filename_dates(name, expected):
    assert dates.from_filename(name) == expected


def test_mp4_creation_time(tmp_path):
    secs = int((dt.datetime(2023, 6, 15, 12, 0, 0) - dt.datetime(1904, 1, 1)).total_seconds())
    mvhd_body = bytes([0, 0, 0, 0]) + struct.pack(">II", secs, secs) + b"\x00" * 88
    mvhd = struct.pack(">I4s", 8 + len(mvhd_body), b"mvhd") + mvhd_body
    moov = struct.pack(">I4s", 8 + len(mvhd), b"moov") + mvhd
    ftyp = struct.pack(">I4s", 16, b"ftyp") + b"isom\x00\x00\x00\x00"
    p = tmp_path / "v.mp4"
    p.write_bytes(ftyp + moov)
    assert dates.mp4_created(str(p)) == dt.datetime(2023, 6, 15, 12, 0, 0)


def test_exif_date_and_camera(tmp_path):
    p = str(tmp_path / "a.jpg")
    make_jpg(p, exif_date="2020:07:14 18:22:01")
    when, cam, w, h = dates.image_info(p)
    assert when == dt.datetime(2020, 7, 14, 18, 22, 1)
    assert cam == "Redmi 10" and (w, h) == (400, 300)


# ---------- scan + duplicates + quarantine + undo ----------
def test_exact_duplicates_keep_curated_and_undo(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "tsawer lmama w baba" / "mama.jpg"), exif_date="2021:01:01 10:00:00")
    for d in ("Redmi 10 (12)", "Redmi 10 (13)"):
        os.makedirs(lib / d, exist_ok=True)
        with open(lib / "tsawer lmama w baba" / "mama.jpg", "rb") as f:
            write(str(lib / d / "IMG_1.jpg"), f.read())
    make_jpg(str(lib / "Redmi 10 (12)" / "other.jpg"), color=(1, 2, 3))
    res = scanner.scan(s, conn=conn)
    assert res["total"] == 4

    groups = dupes.exact_groups(conn, s)
    assert len(groups) == 1
    g = groups[0]
    assert "tsawer lmama w baba" in g["files"][g["keep"]]["path"]

    keep = g["files"][0]["path"]
    out = quarantine.quarantine_files(conn, s, [(f["path"], keep) for f in g["files"][1:]], "duplicate", "test")
    assert out["moved"] == 2
    assert os.path.exists(keep)
    assert not os.path.exists(lib / "Redmi 10 (13)" / "IMG_1.jpg")
    assert conn.execute("SELECT COUNT(*) FROM quarantine WHERE state='in'").fetchone()[0] == 2
    assert dupes.exact_groups(conn, s) == []

    u = journal.undo(conn, out["op"], s.library_roots, extra_dirs=[s.quarantine_dir])
    assert u["restored"] == 2
    assert os.path.exists(lib / "Redmi 10 (13)" / "IMG_1.jpg")


def test_quarantine_refuses_when_content_differs(env):
    s, conn, lib, org, tmp = env
    write(str(lib / "A" / "x.jpg"), b"aaaa")
    write(str(lib / "B" / "x.jpg"), b"bbbb")
    scanner.scan(s, conn=conn)
    out = quarantine.quarantine_files(conn, s, [(str(lib / "B" / "x.jpg"), str(lib / "A" / "x.jpg"))], "duplicate", "t")
    assert out["moved"] == 0 and os.path.exists(lib / "B" / "x.jpg")


def test_restore_and_empty(env, monkeypatch):
    s, conn, lib, org, tmp = env
    write(str(lib / "A" / "1.jpg"), b"1")
    write(str(lib / "A" / "2.jpg"), b"2")
    scanner.scan(s, conn=conn)
    quarantine.quarantine_files(conn, s, [(str(lib / "A" / "1.jpg"), None), (str(lib / "A" / "2.jpg"), None)], "junk", "t")
    ids = [r["id"] for r in conn.execute("SELECT id FROM quarantine ORDER BY id")]
    quarantine.restore(conn, s, [ids[0]])
    assert os.path.exists(lib / "A" / "1.jpg")
    trashed = []
    monkeypatch.setattr(quarantine, "send2trash", lambda p: [trashed.append(x) or os.remove(x) for x in (p if isinstance(p, list) else [p])])
    quarantine.empty(conn, s, [ids[1]])
    assert len(trashed) == 1
    assert conn.execute("SELECT state FROM quarantine WHERE id=?", (ids[1],)).fetchone()[0] == "emptied"


def test_similar_photos(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "Redmi 10" / "big.jpg"), size=(1200, 900), pattern=True, exif_date="2022:02:02 02:02:02")
    with Image.open(lib / "Redmi 10" / "big.jpg") as im:
        os.makedirs(lib / "Redmi Whatsapp", exist_ok=True)
        im.resize((400, 300)).save(lib / "Redmi Whatsapp" / "IMG-20220202-WA0001.jpg", quality=60)
    make_jpg(str(lib / "Redmi 10" / "different.jpg"), color=(10, 200, 10), size=(800, 600))
    scanner.scan(s, conn=conn)
    groups = dupes.similar_groups(conn, s)
    assert len(groups) == 1
    assert groups[0]["files"][0]["name"] == "big.jpg"  # highest resolution suggested as keeper


def test_an_edited_copy_never_replaces_its_original(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "a.jpg"), size=(1200, 900), pattern=True, exif_date="2022:02:02 02:02:02")
    with Image.open(lib / "a.jpg") as im:
        im.save(lib / "a (edited 2).jpg", quality=99, exif=im.getexif())
    assert os.path.getsize(lib / "a (edited 2).jpg") > os.path.getsize(lib / "a.jpg")
    scanner.scan(s, conn=conn)
    assert [f["name"] for f in dupes.similar_groups(conn, s)[0]["files"]] == ["a.jpg", "a (edited 2).jpg"]


# ---------- organize ----------
def test_organize_plan_apply_undo(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "Redmi 10 (3)" / "DCIM" / "Camera" / "IMG_20210812_101010.jpg"))
    make_jpg(str(lib / "Redmi 10 (3)" / "WhatsApp" / "Media" / "IMG-20200101-WA0001.jpg"), color=(1, 1, 1))
    make_jpg(str(lib / "Redmi 10 (3)" / "Pictures" / "Screenshots" / "Screenshot_2022-03-04-05-06-07.jpg"), color=(2, 2, 2))
    make_jpg(str(lib / "sif 2020" / "beach" / "a.jpg"), exif_date="2020:07:10 10:00:00", color=(3, 3, 3))
    make_jpg(str(lib / "sif 2020" / "b.jpg"), exif_date="2020:08:10 10:00:00", color=(4, 4, 4))
    make_jpg(str(lib / "2016-2019 zebda" / "c.jpg"), exif_date="2016:01:01 10:00:00", color=(5, 5, 5))
    make_jpg(str(lib / "2016-2019 zebda" / "d.jpg"), exif_date="2019:01:01 10:00:00", color=(6, 6, 6))
    make_jpg(str(lib / "ScreenshotsWoW" / "WoWScrnShot_1.jpg"), color=(7, 7, 7))
    write(str(lib / "Redmi 10 (3)" / ".thumbnails" / "t.jpg"), b"junk")
    write(str(lib / "Redmi 10 (3)" / "DCIM" / "IMG_A.jpg"), b"no date here")
    os.utime(lib / "Redmi 10 (3)" / "DCIM" / "IMG_A.jpg", (1600000000, 1600000000))
    make_jpg(str(lib / "Redmi 10 (4)" / "IMG_20210812_101010.jpg"), color=(9, 9, 9))  # name clash, different photo
    scanner.scan(s, conn=conn)

    plan = organize.build_plan(conn, s)
    dst = {os.path.relpath(i["src"], lib): os.path.relpath(i["dst"], org) for i in plan["items"]}
    J = os.path.join
    assert dst[J("Redmi 10 (3)", "DCIM", "Camera", "IMG_20210812_101010.jpg")] == J("2021", "2021-08", "IMG_20210812_101010.jpg")
    assert dst[J("Redmi 10 (4)", "IMG_20210812_101010.jpg")] == J("2021", "2021-08", "IMG_20210812_101010_1.jpg")
    assert dst[J("Redmi 10 (3)", "WhatsApp", "Media", "IMG-20200101-WA0001.jpg")] == J("Chats", "WhatsApp", "2020", "IMG-20200101-WA0001.jpg")
    assert dst[J("Redmi 10 (3)", "Pictures", "Screenshots", "Screenshot_2022-03-04-05-06-07.jpg")] == J("Screenshots & Recordings", "2022", "Screenshot_2022-03-04-05-06-07.jpg")
    assert dst[J("sif 2020", "beach", "a.jpg")] == J("2020", "2020-08 sif 2020", "beach", "a.jpg")
    assert dst[J("2016-2019 zebda", "c.jpg")] == J("Collections", "2016-2019 zebda", "c.jpg")
    assert dst[J("ScreenshotsWoW", "WoWScrnShot_1.jpg")] == J("Gaming", "World of Warcraft", "WoWScrnShot_1.jpg")
    assert dst[J("Redmi 10 (3)", "DCIM", "IMG_A.jpg")] == J("_No date", "Redmi 10 (3)", "DCIM", "IMG_A.jpg")
    assert J("Redmi 10 (3)", ".thumbnails", "t.jpg") not in dst
    assert plan["skipped_junk"] == 1

    out = organize.apply(conn, s, plan)
    assert out["moved"] == len(plan["items"])
    assert os.path.exists(org / "2021" / "2021-08" / "IMG_20210812_101010.jpg")
    assert not os.path.exists(lib / "sif 2020")  # emptied folders removed
    assert conn.execute("SELECT COUNT(*) FROM files WHERE path LIKE ?", (str(org) + "%",)).fetchone()[0] == len(plan["items"])
    assert organize.build_plan(conn, s)["items"] == []  # idempotent

    journal.undo(conn, out["op"], s.library_roots)
    assert os.path.exists(lib / "sif 2020" / "beach" / "a.jpg")
    assert not os.path.exists(org / "2021")


def test_trips_get_their_own_folder(env):
    s, conn, lib, org, tmp = env
    for name, day in (("before", "2026:04:13 23:59:59"), ("first", "2026:04:14 00:00:01"), ("last", "2026:04:16 23:59:59"), ("june", "2026:06:02 10:00:00"), ("lost", "2026:08:09 10:00:00")):
        make_jpg(str(lib / "Phone" / f"{name}.jpg"), exif_date=day, color=(len(name), 9, day.count("0")))
    make_jpg(str(lib / "Phone" / "Screenshots" / "Screenshot_2026-04-15-10-00-00.jpg"), color=(77, 1, 1))
    make_jpg(str(lib / "sif 2026" / "mine.jpg"), exif_date="2026:04:15 10:00:00", color=(78, 1, 1))  # the user's own folder stays together
    for z in (lib / "album.zip", lib / "sif 2026" / "more.RAR", lib / "sif 2026" / "more.r00", lib / "big.zip.001"):
        write(str(z), b"packed")
    for name, first, last in (("Lisbon", "2026-04-14", "2026-04-16"), ("Porto: early, summer", "2026-05-30", "2026-06-03"), ("Rome, by train", "2026-08-01", "2026-08-03"), ("Rome, by bus", "2026-08-08", "2026-08-10")):
        periods.save(conn, name, first, last, "trip")
    scanner.scan(s, conn=conn)
    conn.execute(f"INSERT INTO rough_dates(key, date) SELECT {marks.KEY}, date_taken FROM files WHERE name='first.jpg'")
    conn.commit()
    J = os.path.join
    plan = organize.build_plan(conn, s)
    dst = {os.path.relpath(i["src"], lib): os.path.relpath(i["dst"], org) for i in plan["items"]}
    assert dst == {J("Phone", "before.jpg"): J("2026", "2026-04", "before.jpg"), J("Phone", "first.jpg"): J("2026", "first.jpg"),  # only a guess
                   J("Phone", "last.jpg"): J("2026", "2026-04 Lisbon", "last.jpg"), J("Phone", "june.jpg"): J("2026", "2026-05 Porto_ early", "june.jpg"),
                   J("Phone", "lost.jpg"): J("2026", "2026-08 Rome, by bus", "lost.jpg"),  # two of that name in one month
                   J("Phone", "Screenshots", "Screenshot_2026-04-15-10-00-00.jpg"): J("Screenshots & Recordings", "2026", "Screenshot_2026-04-15-10-00-00.jpg"),
                   J("sif 2026", "mine.jpg"): J("2026", "2026-04 sif 2026", "mine.jpg")}
    organize.apply(conn, s, plan)
    assert (lib / "album.zip").exists() and (lib / "sif 2026" / "more.RAR").exists() and organize.build_plan(conn, s)["items"] == []


def test_sorted_by_year_does_not_make_a_copied_time_a_real_date(env):
    """All camera photos of the year have a true file time, a scan among the user's own pictures has the one of its copy."""
    s, conn, lib, org, tmp = env

    def add(path, day, copied=None):
        make_jpg(str(path), exif_date=day and day.strftime("%Y:%m:%d %H:%M:%S"), color=(len(path.name), 5, 5), size=(64, 48))
        t = (copied or day).timestamp()
        os.utime(path, (t, t))
    for i in range(120):
        add(lib / "Camera" / f"c{i}.jpg", dt.datetime(2021, 3, 1, 12) + dt.timedelta(days=i))
    for i in range(5):
        add(lib / "Summer" / f"s{i}.jpg", dt.datetime(2021, 8, 1, 12 + i))
    add(lib / "Summer" / "scan.jpg", None, dt.datetime(2023, 5, 5, 9))
    add(lib / "Camera" / "lost.jpg", None, dt.datetime(2021, 3, 7, 9))
    s.folder_rules = [["Summer", "curated"], ["Camera", "raw"]]

    def src(name):
        return conn.execute("SELECT date_src FROM files WHERE name=?", (name,)).fetchone()[0]
    scanner.scan(s, conn=conn)
    good = src("lost.jpg")
    assert good != "mtime" and src("scan.jpg") == "mtime"  # the first one lies among photos with true times
    organize.apply(conn, s, organize.build_plan(conn, s))
    scanner.scan(s, conn=conn)
    assert src("lost.jpg") == good and src("scan.jpg") == "mtime"


# ---------- backup ----------
def test_backup_mirror_archive_verify_restore(env):
    s, conn, lib, org, tmp = env
    write(str(org / "Life" / "2021" / "a.jpg"), b"A" * 1000)
    write(str(org / "Life" / "2021" / "b.jpg"), b"B" * 1000)
    r = backup.run(conn, s)
    assert r["copied"] == 2 and r["errors"] == 0, r
    bk = tmp / "Backup" / "Photos"
    assert (bk / "Life" / "2021" / "a.jpg").read_bytes() == b"A" * 1000
    assert (tmp / "Backup" / backup.DB_DIR / "library.db").exists()

    os.remove(org / "Life" / "2021" / "b.jpg")
    write(str(org / "Life" / "2021" / "a.jpg"), b"A2" * 600)
    write(str(org / "Life" / "2022" / "c.jpg"), b"C")
    r = backup.run(conn, s)
    assert (r["copied"], r["updated"], r["archived"]) == (1, 1, 1), r
    assert not (bk / "Life" / "2021" / "b.jpg").exists()
    archived = list((tmp / "Backup" / backup.ARCHIVE).rglob("*.jpg"))
    assert {p.name for p in archived} == {"a.jpg", "b.jpg"}  # old a.jpg version + deleted b.jpg kept
    assert (bk / "Life" / "2021" / "a.jpg").read_bytes() == b"A2" * 600

    v = backup.verify(s, full=True)
    assert v["missing"] == [] and v["different"] == [] and v["checked"] == 2

    assert backup.run(conn, s)["copied"] == 0  # nothing to do
    os.remove(org / "Life" / "2022" / "c.jpg")
    out = backup.restore(s, str(bk / "Life" / "2022" / "c.jpg"))
    assert out == str(org / "Life" / "2022" / "c.jpg") and os.path.exists(out)


def test_backup_refuses_missing_drive(env):
    s, conn, *_ = env
    s.backup_target = r"Q:\NoSuchDisk"
    if os.path.exists("Q:\\"):
        pytest.skip("Q: exists")
    with pytest.raises(RuntimeError):
        backup.run(conn, s)


def test_backup_with_missing_source_is_never_ok(env):
    s, conn, lib, org, tmp = env
    write(str(org / "a.jpg"), b"A")
    gone = str(tmp / "Gone")
    s.backup_sources = [str(org), gone]
    r = backup.run(conn, s)
    assert r["copied"] == 1  # the folder that exists is still backed up
    assert r["status"] == "incomplete" and r["errors"] == 1
    assert r["missing_sources"] == [gone] and gone in r["error_list"][0]
    assert db.get_meta(conn, "last_backup") is None
    assert backup.history(conn)[0]["status"] == "incomplete"
    assert backup.verify(s)["missing_sources"] == [gone]


def test_backup_with_no_usable_source_is_refused(env):
    s, conn, lib, org, tmp = env
    for sources in ([str(tmp / "Gone")], []):
        s.backup_sources = sources
        with pytest.raises(RuntimeError):
            backup.run(conn, s)
    assert db.get_meta(conn, "last_backup") is None and len(backup.history(conn)) == 0


def _two_sources(s, lib, org):
    """Two backed-up folders with one file each, already mirrored."""
    write(str(lib / "l.jpg"), b"L")
    write(str(org / "o.jpg"), b"O")
    s.backup_sources = [str(lib), str(org)]


def test_backup_source_that_drops_out_while_listing(env, monkeypatch):
    s, conn, lib, org, tmp = env
    _two_sources(s, lib, org)
    assert backup.run(conn, s)["status"] == "ok"
    before = db.get_meta(conn, "last_backup")
    real = backup._listing

    def listing(root, cancel=None, errors=None, linked=None, unfinished=None):
        if root == str(org):
            os.rename(org, tmp / "unplugged")
            return {}
        return real(root, cancel, errors, linked, unfinished)
    monkeypatch.setattr(backup, "_listing", listing)
    r = backup.run(conn, s)
    assert r["status"] == "incomplete" and r["archived"] == 0 and str(org) in r["missing_sources"]
    assert (tmp / "Backup" / "Photos" / "o.jpg").exists()
    assert db.get_meta(conn, "last_backup") == before


def test_backup_source_that_drops_out_while_copying(env, monkeypatch):
    s, conn, lib, org, tmp = env
    _two_sources(s, lib, org)
    for i in range(5):
        write(str(org / f"{i}.jpg"), b"x")
    real = backup.hashing.copy_with_hash

    def copy(src, dst, cancel=None):
        if src.startswith(str(org)) and org.exists():
            os.rename(org, tmp / "unplugged")
        return real(src, dst, cancel)
    monkeypatch.setattr(backup.hashing, "copy_with_hash", copy)
    r = backup.run(conn, s)
    assert r["status"] == "incomplete" and r["copied"] == 1
    assert db.get_meta(conn, "last_backup") is None


def test_backup_unreadable_files_are_not_archived_as_deleted(env, monkeypatch):
    s, conn, lib, org, tmp = env
    write(str(org / "a.jpg"), b"A")
    write(str(org / "locked" / "b.jpg"), b"B")
    assert backup.run(conn, s)["status"] == "ok"
    real = os.stat

    def stat(path, *a, **k):
        if str(path) == str(org / "locked" / "b.jpg"):
            raise PermissionError("no access")
        return real(path, *a, **k)
    monkeypatch.setattr(backup.os, "stat", stat)
    r = backup.run(conn, s)
    monkeypatch.undo()
    assert r["archived"] == 0 and r["status"] == "incomplete"
    assert (tmp / "Backup" / "Photos" / "locked" / "b.jpg").read_bytes() == b"B"


def test_backup_suddenly_empty_source_keeps_its_mirror(env):
    s, conn, lib, org, tmp = env
    _two_sources(s, lib, org)
    backup.run(conn, s)
    os.remove(org / "o.jpg")
    r = backup.run(conn, s)
    assert r["status"] == "incomplete" and r["archived"] == 0
    assert (tmp / "Backup" / "Photos" / "o.jpg").exists()
    assert backup.verify(s)["problems"]


def test_backup_refuses_layouts_that_would_mix_folders(env):
    s, conn, lib, org, tmp = env
    write(str(tmp / "x" / "Photos" / "a.jpg"), b"1")
    write(str(tmp / "y" / "Photos" / "a.jpg"), b"2")
    s.backup_sources = [str(tmp / "x" / "Photos"), str(tmp / "y" / "Photos")]
    with pytest.raises(RuntimeError, match="both called"):
        backup.run(conn, s)
    s.backup_sources = [str(tmp)]
    with pytest.raises(RuntimeError, match="inside"):
        backup.run(conn, s)
    assert not (tmp / "Backup").exists()


def test_backup_of_a_whole_drive_gets_its_own_folder():
    s = config.Settings(backup_target=r"T:\Backup")
    assert backup.dest_for(s, "R:\\") == r"T:\Backup\Drive_R"


def test_backup_never_replaces_an_unlisted_target_file(env, monkeypatch):
    s, conn, lib, org, tmp = env
    write(str(org / "a.jpg"), b"new")
    write(str(tmp / "Backup" / "Photos" / "a.jpg"), b"older")
    real = backup._listing
    monkeypatch.setattr(backup, "_listing", lambda root, cancel=None, errors=None, linked=None, unfinished=None:
                        {} if "Backup" in root else real(root, cancel, errors, linked, unfinished))
    backup.run(conn, s)
    kept = [p.read_bytes() for p in (tmp / "Backup" / backup.ARCHIVE).rglob("a.jpg")]
    assert kept == [b"older"]


def test_backup_names_library_folders_it_does_not_cover(env):
    s, conn, lib, org, tmp = env
    write(str(org / "a.jpg"), b"A")
    write(str(lib / "b.jpg"), b"B")
    assert backup.run(conn, s)["uncovered"] == [str(lib)]
    s.backup_sources = [str(tmp)]  # a parent folder covers everything below it
    assert backup.uncovered_roots(s) == []
    s.backup_sources = [str(tmp / "Lib")]  # a name that only starts the same does not
    assert backup.uncovered_roots(s) == [str(lib), str(org)]


# ---------- import ----------
def test_import_skips_existing_and_verifies(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "Redmi 10" / "old.jpg"))
    scanner.scan(s, conn=conn)
    phone = tmp / "phone"
    with open(lib / "Redmi 10" / "old.jpg", "rb") as f:
        write(str(phone / "DCIM" / "old_copy.jpg"), f.read())
    make_jpg(str(phone / "DCIM" / "PXL_20251001_101010.jpg"), color=(9, 99, 9))
    make_jpg(str(phone / "DCIM" / "PXL_20251002_101010.jpg"), color=(99, 9, 9))
    r = importer.import_folder(conn, s, str(phone), "Pixel 9")
    assert (r["total"], r["copied"], r["already"]) == (3, 2, 1)
    assert r["safe_to_delete"]
    assert os.path.exists(os.path.join(r["dest"], "DCIM", "PXL_20251001_101010.jpg"))
    assert conn.execute("SELECT COUNT(*) FROM files WHERE top='00_Inbox'").fetchone()[0] == 2
    r2 = importer.import_folder(conn, s, str(phone), "Pixel 9")
    assert r2["copied"] == 0 and r2["already"] == 3


# ---------- health + stats ----------
def test_health_finds_problems(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "A" / "good.jpg"), exif_date="2020:01:01 00:00:00")
    make_jpg(str(lib / "A" / "bad.jpg"), size=(800, 600), pattern=True)
    with open(lib / "A" / "bad.jpg", "r+b") as f:
        f.truncate(os.path.getsize(lib / "A" / "bad.jpg") // 3)
    write(str(lib / "A" / "zero.jpg"), b"")
    write(str(lib / "A" / ".nomedia"), b"")
    os.makedirs(lib / "A" / "empty")
    make_jpg(str(lib / "A" / "tiny.jpg"), size=(64, 64), color=(0, 0, 255))
    scanner.scan(s, conn=conn)
    r = health.scan(conn, s)
    names = lambda k: {os.path.basename(x["path"]) for x in r[k]}
    assert names("corrupt") == {"bad.jpg"}
    assert names("zero") == {"zero.jpg", ".nomedia"}
    assert names("tiny") == {"tiny.jpg"}
    assert any(p.endswith("empty") for p in r["empty_dirs"])
    assert health.remove_empty_dirs(r["empty_dirs"]) == 1


def test_stats_and_report(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "A" / "a.jpg"), exif_date="2020:01:01 00:00:00")
    scanner.scan(s, conn=conn)
    st = stats.collect(conn, s)
    assert st["total_files"] == 1 and st["by_year"][0][0] == "2020"
    stats.export_html(st, str(tmp / "r.html"))
    assert "Photo Vault report" in (tmp / "r.html").read_text(encoding="utf-8")


def test_curated_event_tolerates_a_few_other_years(env):
    s, conn, lib, org, tmp = env
    for i in range(5):
        make_jpg(str(lib / "sif 2021" / f"{i}.jpg"), exif_date=f"2021:08:0{i + 1} 10:00:00", color=(i, 9, 9))
    make_jpg(str(lib / "sif 2021" / "old.jpg"), exif_date="2019:01:01 10:00:00", color=(50, 9, 9))
    scanner.scan(s, conn=conn)
    dsts = {os.path.relpath(i["dst"], org).split(os.sep)[1] for i in organize.build_plan(conn, s)["items"]}
    assert dsts == {"2021-08 sif 2021"}


def test_future_dates_rejected():
    assert dates.parse_exif_date("2099:01:01 00:00:00") is None
    assert dates.from_filename("IMG_20990101_101010.jpg") is None


def test_broken_mtime_does_not_crash():
    assert dates.from_mtime(-2_000_000_000).year < 1970
    assert dates.best_date("x.bin", "other", -5, None)[1] == "mtime"


def test_incremental_scan(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "A" / "a.jpg"))
    assert scanner.scan(s, conn=conn)["new_or_changed"] == 1
    assert scanner.scan(s, conn=conn)["new_or_changed"] == 0
    os.remove(lib / "A" / "a.jpg")
    assert scanner.scan(s, conn=conn)["removed"] == 1


def test_remove_empty_dirs_never_leaves_root(tmp_path):
    root = tmp_path / "root"
    os.makedirs(root / "a" / "b")
    journal.remove_empty_dirs([str(root / "a" / "b" / "x.jpg")], stop_at=[str(root)])
    assert root.exists() and not (root / "a").exists()


# --------------------------------------------------------------- first-run defaults
@pytest.fixture
def fresh_home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "home")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "home" / "settings.json")
    return tmp_path / "home"


def test_fresh_install_uses_per_user_defaults(fresh_home):
    s = config.Settings.load()
    pictures = os.path.join(os.path.expanduser("~"), "Pictures")
    assert s.library_roots == [pictures]
    assert s.organized_root.startswith(pictures)
    assert s.quarantine_dir.startswith(pictures)
    assert s.backup_target == ""
    assert s.setup_complete is False
    blob = " ".join([*s.library_roots, s.organized_root, s.quarantine_dir, *s.backup_sources])
    assert "Library" not in blob and "F:" + chr(92) not in blob
    assert (fresh_home / "settings.json").exists()


def test_existing_settings_json_untouched(fresh_home):
    import json
    fresh_home.mkdir(parents=True)
    legacy = {"library_roots": [r"D:\Pictures\Library"], "organized_root": r"D:\Pictures\Photos",
              "quarantine_dir": r"D:\Q", "backup_sources": [r"D:\Pictures\Photos"],
              "backup_target": r"F:\PhotoVault Backup", "theme": "light"}
    f = fresh_home / "settings.json"
    f.write_text(json.dumps(legacy), encoding="utf-8")
    before = f.read_bytes()
    s = config.Settings.load()
    assert f.read_bytes() == before  # load never rewrites an existing file
    assert s.library_roots == legacy["library_roots"]
    assert s.backup_target == r"F:\PhotoVault Backup"
    assert s.setup_complete is True  # no first-run notice for current users


def test_first_run_notice_clears_after_save(fresh_home):
    s = config.Settings.load()
    assert not s.setup_complete
    s.setup_complete = True
    s.save()
    assert config.Settings.load().setup_complete is True


def test_backup_without_target_is_refused(tmp_path):
    s = config.Settings(backup_sources=[str(tmp_path)], backup_target="")
    ok, msg = backup.target_ready(s)
    assert not ok and "backup folder" in msg
    with pytest.raises(RuntimeError):
        backup.run(db.connect(str(tmp_path / "x.db")), s)


def test_default_layout_scan_skips_quarantine(tmp_path):
    pics = tmp_path / "Pictures"
    make_jpg(str(pics / "a.jpg"))
    write(str(pics / "_Duplicates_To_Review" / "b.jpg"))
    s = config.Settings(library_roots=[str(pics)], organized_root=str(pics / "Photos"),
                        quarantine_dir=str(pics / "_Duplicates_To_Review"))
    assert [os.path.basename(p) for p, _, _ in scanner.walk_roots(s)] == ["a.jpg"]


# ---------- one job at a time, safe moves, undo that can be retried ----------
def _organized(env, n=4):
    s, conn, lib, org, tmp = env
    for i in range(n):
        make_jpg(str(lib / "Redmi 10" / f"IMG_2021081{i}_101010.jpg"), color=(i * 9, 40, 90))
    scanner.scan(s, conn=conn)
    return organize.apply(conn, s, organize.build_plan(conn, s))["op"]


def _undone(conn, op):
    return conn.execute("SELECT undone FROM ops WHERE id=?", (op,)).fetchone()[0]


def test_job_lock_is_exclusive_and_released(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    with joblock.hold():
        with pytest.raises(joblock.Busy):
            with joblock.hold():
                pass
    with pytest.raises(ZeroDivisionError):
        with joblock.hold():
            1 / 0
    with joblock.hold():
        pass


def test_job_lock_works_between_processes_and_dies_with_them(tmp_path, monkeypatch):
    import subprocess
    import sys
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    code = "import sys,time; from photovault.core import joblock; c=joblock.hold(); c.__enter__(); print('held',flush=True); time.sleep(60)"
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                         env={**os.environ, "PHOTOVAULT_HOME": str(tmp_path)}, cwd=os.path.dirname(os.path.dirname(__file__)))
    try:
        assert p.stdout.readline().strip() == "held"
        with pytest.raises(joblock.Busy):
            with joblock.hold():
                pass
    finally:
        p.kill()
        p.wait()
    with joblock.hold():
        pass


def test_a_long_job_lets_others_go_first(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    order, started, stop = [], threading.Event(), threading.Event()

    def long():
        with joblock.hold():
            started.set()
            while not stop.is_set():
                order.append("long")
                if joblock.wanted():
                    assert joblock.give_way()
                time.sleep(.01)
            assert not joblock.give_way()  # nobody waits
    t = threading.Thread(target=long)
    t.start()
    started.wait(5)
    assert not joblock.wanted()  # only who holds the lock is asked for it
    for _ in range(3):
        with joblock.hold(10):
            order.append("short")
            n = len(order)
            time.sleep(.2)
            assert len(order) == n  # the long one really stands still
    stop.set()
    t.join(10)
    assert not t.is_alive() and order.count("short") == 3
    with joblock.hold():
        pass


def test_waiting_for_the_lock_ends(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    got, cancel = [], threading.Event()

    def other(**kw):
        try:
            with joblock.hold(**kw):
                got.append("in")
        except (joblock.Busy, InterruptedError) as e:
            got.append(type(e))
    with joblock.hold():
        for kw in (dict(wait=.3), dict(wait=60, cancel=cancel)):
            t = threading.Thread(target=other, kwargs=kw)
            t.start()
            time.sleep(.5)
            cancel.set()
            t.join(5)
        assert got == [joblock.Busy, InterruptedError] and not joblock.wanted()


def test_undo_can_be_retried_for_files_in_use(env, monkeypatch):
    s, conn, lib, org, tmp = env
    op = _organized(env)
    real = os.rename

    def rename(a, b):
        if "IMG_20210812" in a:
            raise PermissionError("in use")
        real(a, b)
    monkeypatch.setattr(journal.os, "rename", rename)
    r = journal.undo(conn, op, s.library_roots)
    monkeypatch.undo()
    assert (r["restored"], r["left"]) == (3, 1) and not _undone(conn, op)
    r = journal.undo(conn, op, s.library_roots)
    assert (r["restored"], r["skipped"], r["left"]) == (1, 0, 0) and _undone(conn, op)
    assert len(list((lib / "Redmi 10").iterdir())) == 4


def test_nothing_moves_when_the_journal_cannot_be_written(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "Redmi 10" / "IMG_20210812_101010.jpg"))
    scanner.scan(s, conn=conn)
    path = conn.execute("SELECT path FROM files").fetchone()[0]
    op = db.new_op(conn, "organize", "x", True)
    conn.commit()
    conn.execute("PRAGMA busy_timeout=50")
    other = db.connect(tmp / "lib.db")
    other.execute("BEGIN IMMEDIATE")
    with pytest.raises(Exception, match="locked"):
        journal.logged_move(conn, op, path, str(org / "a.jpg"), 1, "organize")
    other.rollback()
    assert os.path.exists(path) and not (org / "a.jpg").exists()


def test_failed_move_leaves_no_journal_or_quarantine_entry(env, monkeypatch):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "A" / "a.jpg"))
    scanner.scan(s, conn=conn)
    path = conn.execute("SELECT path FROM files").fetchone()[0]

    def fail(*a):
        raise PermissionError("in use")
    monkeypatch.setattr(journal.os, "rename", fail)
    r = quarantine.quarantine_files(conn, s, [(path, None)], "junk", "x")
    assert r["moved"] == 0 and r["skipped"] == 1 and os.path.exists(path)
    assert conn.execute("SELECT (SELECT COUNT(*) FROM moves)+(SELECT COUNT(*) FROM quarantine)").fetchone()[0] == 0


@pytest.mark.parametrize("trouble", ["none", "cancel", "bad copy", "original in use", "original disappears"])
def test_move_between_drives_never_loses_the_file(tmp_path, monkeypatch, trouble):
    import threading
    src, dst, data = tmp_path / "a" / "v.mp4", tmp_path / "b" / "v.mp4", os.urandom(3 << 20)
    write(str(src), data)
    monkeypatch.setattr(journal, "_same_drive", lambda a, b: False)
    cancel = threading.Event()
    if trouble == "cancel":
        cancel.set()
    elif trouble == "bad copy":
        monkeypatch.setattr(journal.hashing, "full_hash", lambda *a: "different")
    elif trouble == "original in use":
        real = os.remove
        monkeypatch.setattr(journal.os, "remove", lambda p: real(p) if str(p) != str(src) else (_ for _ in ()).throw(PermissionError("in use")))
    elif trouble == "original disappears":
        real = os.remove

        def gone(p):
            real(p)
            if str(p) == str(src):
                raise FileNotFoundError(p)
        monkeypatch.setattr(journal.os, "remove", gone)
    if trouble in ("none", "original disappears"):
        journal.safe_move(str(src), str(dst), cancel)
        assert dst.read_bytes() == data and not src.exists()
    else:
        with pytest.raises(OSError):
            journal.safe_move(str(src), str(dst), cancel)
        assert src.read_bytes() == data and list(dst.parent.iterdir()) == []


def test_classic_window_jobs_take_the_lock(tmp_path, monkeypatch):
    common = pytest.importorskip("photovault.ui.common")
    import threading
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    connect = db.connect
    monkeypatch.setattr(common.db, "connect", lambda: connect(tmp_path / "lib.db"))

    def fn(conn, prog, cancel):
        with pytest.raises(joblock.Busy):
            with joblock.hold():
                pass
        ran.append(1)
    ran, failed = [], []
    w = common._Worker(fn, threading.Event())
    w.signals.failed.connect(failed.append)
    w.run()
    assert ran == [1] and not failed
    with joblock.hold():
        w.run()
    assert ran == [1] and "still working" in failed[0]


# ---------- dates: video time zone, reliable file times, corrections by the user ----------
@pytest.mark.parametrize("name,expected", [
    ("clip.mp4", dates._utc_to_local(dt.datetime(2023, 6, 15, 23, 30))),
    ("VID_20230616_003000.mp4", dt.datetime(2023, 6, 16, 0, 30)),  # local time of the place, from the name
    ("VID_20200101_000001.mp4", dates._utc_to_local(dt.datetime(2023, 6, 15, 23, 30))),  # name is about something else
])
def test_video_time_is_local(tmp_path, monkeypatch, name, expected):
    monkeypatch.setattr(dates, "mp4_created", lambda p: dt.datetime(2023, 6, 15, 23, 30))
    assert dates.best_date(str(tmp_path / name), "video", 0) == (expected, "video")


def _dated_folder(lib, top, n=25, off=0):
    for i in range(n):
        p = lib / top / f"DSC{i:04}.jpg"
        when = dt.datetime(2021, 3, 1, 12) + dt.timedelta(days=i)
        make_jpg(str(p), color=(i * 7 % 255, len(top) * 9 % 255, 90), exif_date=when.strftime("%Y:%m:%d %H:%M:%S"))
        os.utime(p, (when.timestamp() + off, when.timestamp() + off))
    x = lib / top / "Snapchat-1301239521.jpg"
    make_jpg(str(x), color=(1, len(top), 3))
    os.utime(x, (dt.datetime(2021, 3, 9, 8).timestamp() + off,) * 2)


def test_file_time_counts_only_where_it_is_reliable(env):
    s, conn, lib, org, tmp = env
    _dated_folder(lib, "kept")
    _dated_folder(lib, "copied later", off=300 * 86400)
    scanner.scan(s, conn=conn)
    got = {r["top"]: (r["date_src"], r["date_taken"][:10]) for r in conn.execute("SELECT * FROM files WHERE name LIKE 'Snap%'")}
    assert got["kept"] == ("file", "2021-03-09") and got["copied later"][0] == "mtime"


def test_reading_dates_again_keeps_hashes_health_and_manual_dates(env):
    s, conn, lib, org, tmp = env
    for n in "ab":
        make_jpg(str(lib / "A" / f"{n}.jpg"), color=(ord(n), 9, 9))
        os.utime(lib / "A" / f"{n}.jpg", (1_600_000_000 + ord(n),) * 2)
    scanner.scan(s, conn=conn)
    conn.execute("UPDATE files SET hash='h', dhash='d', health='ok'")
    a = conn.execute("SELECT id FROM files WHERE name='a.jpg'").fetchone()[0]
    health.set_manual_date(conn, [a], "2009-07-01")
    db.set_meta(conn, "index_version", "0")
    conn.commit()
    make_jpg(str(lib / "A" / "b.jpg"), size=(900, 700))  # really changed
    scanner.scan(s, conn=conn)
    rows = {r["name"]: r for r in conn.execute("SELECT * FROM files")}
    assert (rows["a.jpg"]["hash"], rows["a.jpg"]["dhash"], rows["a.jpg"]["health"]) == ("h", "d", "ok")
    assert rows["a.jpg"]["date_src"] == "manual" and rows["a.jpg"]["date_taken"].startswith("2009-07-01")
    assert rows["b.jpg"]["hash"] is None and rows["b.jpg"]["health"] is None


def test_marks_survive_moving_and_wrong_clock_is_shifted(env):
    s, conn, lib, org, tmp = env
    for i, d in enumerate(("2012:01:01 08:00:00", "2012:01:03 21:00:00")):
        make_jpg(str(lib / "A" / f"{i}.jpg"), color=(i * 50, 3, 3), exif_date=d)
    scanner.scan(s, conn=conn)
    ids = [r[0] for r in conn.execute("SELECT id FROM files ORDER BY name")]
    before = [(lib / "A" / f"{i}.jpg").read_bytes() for i in range(2)]
    marks.set_date(conn, ids, "2013-07-10", shift=True)
    marks.mark(conn, ids[:1], hidden=True)
    os.rename(lib / "A" / "0.jpg", lib / "A" / "renamed.jpg")
    scanner.scan(s, conn=conn)
    rows = {r["name"]: r for r in conn.execute(f"SELECT *, {marks.HIDDEN} AS hid FROM files")}
    assert rows["renamed.jpg"]["date_taken"] == "2013-07-10 08:00:00" and rows["renamed.jpg"]["hid"]
    assert rows["1.jpg"]["date_taken"] == "2013-07-12 21:00:00" and not rows["1.jpg"]["hid"]
    assert [(lib / "A" / n).read_bytes() for n in ("renamed.jpg", "1.jpg")] == before
    assert scanner.original_dates(conn, [rows["1.jpg"]["id"]], s) == {"redated": 1, "skipped": 0}
    assert conn.execute("SELECT date_taken, date_src FROM files WHERE name='1.jpg'").fetchone()[:] == ("2012-01-03 21:00:00", "exif")
    with pytest.raises(ValueError):
        marks.set_date(conn, [rows["renamed.jpg"]["id"]], "2999-01-01")


def _by_name(conn):
    return {r["name"]: r for r in conn.execute("SELECT * FROM files")}


def test_dates_set_by_an_older_version_survive_the_upgrade(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "A" / "a.jpg"), exif_date="2012:01:01 08:00:00")
    scanner.scan(s, conn=conn)
    conn.execute("UPDATE files SET date_taken='1998-05-05 12:00:00', date_src='manual'")  # how it used to be stored
    db.set_meta(conn, "index_version", "2")
    conn.commit()
    scanner.scan(s, conn=conn)
    assert (_by_name(conn)["a.jpg"]["date_taken"], _by_name(conn)["a.jpg"]["date_src"]) == ("1998-05-05 12:00:00", "manual")


def test_stopping_a_re_read_keeps_dates_set_by_hand(env, monkeypatch):
    import threading
    s, conn, lib, org, tmp = env
    for i in range(6):
        make_jpg(str(lib / "A" / f"{i}.jpg"), color=(i * 30, 5, 5), size=(400 + i, 300), exif_date="2012:01:01 08:00:00")
        os.utime(lib / "A" / f"{i}.jpg", (1_600_000_000 + i,) * 2)
    scanner.scan(s, conn=conn)
    marks.set_date(conn, [r["id"] for r in _by_name(conn).values()], "2009-07-01")
    db.set_meta(conn, "index_version", "0")
    conn.commit()
    monkeypatch.setattr(scanner, "BATCH", 2)
    stop = threading.Event()
    with pytest.raises(InterruptedError):
        scanner.scan(s, lambda d, t, m: d and stop.set(), stop, conn)
    assert {r["date_taken"][:10] for r in _by_name(conn).values()} == {"2009-07-01"}


def test_different_files_with_the_same_key_are_not_marked_together(env):
    s, conn, lib, org, tmp = env
    for n, c in (("a", b"1"), ("b", b"2")):
        write(str(lib / "A" / f"{n}.bmp"), c * 500)
        os.utime(lib / "A" / f"{n}.bmp", (1_600_000_000, 1_600_000_000))
    write(str(lib / "A" / "c.bmp"), b"3" * 500)
    os.utime(lib / "A" / "c.bmp", (1_600_000_000.2, 1_600_000_000.2))
    scanner.scan(s, conn=conn)
    ids = {n: r["id"] for n, r in _by_name(conn).items()}
    with pytest.raises(ValueError):
        marks.mark(conn, [ids["a.bmp"]], hidden=True)
    marks.mark(conn, [ids["c.bmp"]], hidden=True)
    assert [r["name"] for r in conn.execute(f"SELECT name FROM files WHERE {marks.HIDDEN}")] == ["c.bmp"]


def test_shift_ignores_photos_without_a_real_date(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "A" / "a.jpg"), exif_date="2019:07:10 08:00:00")
    make_jpg(str(lib / "A" / "b.jpg"), color=(1, 2, 3), size=(410, 300), exif_date="2019:07:12 08:00:00")
    make_jpg(str(lib / "A" / "x.jpg"), color=(9, 2, 3), size=(420, 300))
    os.utime(lib / "A" / "x.jpg", (1_500_000_000,) * 2)
    scanner.scan(s, conn=conn)
    ids = {n: r["id"] for n, r in _by_name(conn).items()}
    assert marks.set_date(conn, list(ids.values()), "2020-07-10", shift=True) == 2
    assert [_by_name(conn)[n]["date_taken"][:10] for n in ("a.jpg", "b.jpg")] == ["2020-07-10", "2020-07-12"]
    assert _by_name(conn)["x.jpg"]["date_src"] == "mtime"
    with pytest.raises(ValueError):
        marks.set_date(conn, [ids["x.jpg"]], "2020-07-10", shift=True)


def test_reliable_file_time_is_remembered_after_sorting(env):
    s, conn, lib, org, tmp = env
    _dated_folder(lib, "kept")
    scanner.scan(s, conn=conn)
    os.makedirs(lib / "Mixed")
    os.rename(lib / "kept" / "Snapchat-1301239521.jpg", lib / "Mixed" / "Snapchat-1301239521.jpg")
    scanner.scan(s, conn=conn)
    assert _by_name(conn)["Snapchat-1301239521.jpg"]["date_src"] == "file"


def test_original_date_keeps_id_and_hash_and_skips_missing_files(env):
    s, conn, lib, org, tmp = env
    make_jpg(str(lib / "A" / "a.jpg"), exif_date="2019:07:10 08:00:00")
    make_jpg(str(lib / "A" / "b.jpg"), size=(410, 300), exif_date="2019:07:12 08:00:00")
    scanner.scan(s, conn=conn)
    conn.execute("UPDATE files SET hash='h'")
    ids = {n: r["id"] for n, r in _by_name(conn).items()}
    marks.set_date(conn, list(ids.values()), "2001-01-01")
    os.remove(lib / "A" / "b.jpg")
    assert scanner.original_dates(conn, list(ids.values()), s) == {"redated": 1, "skipped": 1}
    r = _by_name(conn)
    assert (r["a.jpg"]["id"], r["a.jpg"]["hash"], r["a.jpg"]["date_taken"]) == (ids["a.jpg"], "h", "2019-07-10 08:00:00")
    assert r["b.jpg"]["date_taken"][:10] == "2001-01-01" and r["b.jpg"]["date_src"] == "manual"


def test_mark_key_survives_an_exfat_disk():
    import random
    conn = db.sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE files(size, mtime REAL)")
    rnd = random.Random(1)
    for _ in range(5000):
        # NTFS keeps 100 ns, exFAT 10 ms. The last microsecond before a step is below what a float can tell apart.
        ns = rnd.randrange(120_000_000_000, 180_000_000_000) * 10**7 + rnd.randrange(0, 10**7 - 1000, 100)
        conn.execute("DELETE FROM files")
        conn.executemany("INSERT INTO files VALUES (1, ?)", [(ns * 1e-9,), (ns // 10**7 * 10**7 * 1e-9,)])
        assert conn.execute(f"SELECT COUNT(DISTINCT {marks.KEY}) FROM files").fetchone()[0] == 1, ns


def test_caption_is_kept_and_added_to_an_older_index(tmp_path):
    p = tmp_path / "old.db"
    old = db.sqlite3.connect(p)
    old.execute("CREATE TABLE marks (key TEXT PRIMARY KEY, favorite INTEGER NOT NULL DEFAULT 0, hidden INTEGER NOT NULL DEFAULT 0, "
                "trusted INTEGER NOT NULL DEFAULT 0, date TEXT)")
    old.execute("INSERT INTO marks(key, favorite) VALUES ('1|2', 1)")
    old.commit()
    old.close()
    conn = db.connect(p)
    assert conn.execute("SELECT favorite, caption FROM marks").fetchone()[:] == (1, None)
    conn.execute("INSERT INTO files(path, root, rel, top, name, ext, size, mtime, kind) "
                 "VALUES ('x', 'r', 'x', 't', 'x', '.jpg', 5, 6.5, 'image')")
    assert marks.set_caption(conn, 1, "  Our first snow ") == "Our first snow" == marks.caption(conn, 1)
    marks.mark(conn, [1], favorite=True)
    assert marks.caption(db.connect(p), 1) == "Our first snow"
    marks.set_caption(conn, 1, "")
    assert marks.caption(conn, 1) == ""


def test_on_this_day(env):
    from photovault.core import periods
    s, conn, lib, org, tmp = env
    for i, (n, d) in enumerate([("a", "2019:07:10"), ("b", "2019:07:10"), ("c", "2022:07:10"), ("d", "2022:07:11"), ("now", "2024:07:10")]):
        make_jpg(str(lib / "A" / f"{n}.jpg"), color=(i * 40, 9, 9), size=(400 + i, 300), exif_date=d + " 08:00:00")
        os.utime(lib / "A" / f"{n}.jpg", (1_600_000_000 + i,) * 2)
    scanner.scan(s, conn=conn)
    ids = {n: r["id"] for n, r in _by_name(conn).items()}
    day = periods.dt.date(2024, 7, 10)
    assert [(x["day"], x["years"], x["count"]) for x in periods.on_this_day(conn, day)] == [("2022-07-10", 2, 1), ("2019-07-10", 5, 2)]
    marks.mark(conn, [ids["c.jpg"]], hidden=True)
    a, b = (_by_name(conn)[n]["path"] for n in ("a.jpg", "b.jpg"))
    assert {periods.on_this_day(conn, day)[0]["cover"] for _ in range(40)} == {ids["a.jpg"], ids["b.jpg"]}
    assert {periods.on_this_day(conn, day, no_cover={a})[0]["cover"] for _ in range(40)} == {ids["b.jpg"]}
    assert periods.on_this_day(conn, day, no_cover={a, b})[0]["count"] == 2
    left = periods.on_this_day(conn, day, without={a})
    assert [(x["day"], x["count"], x["cover"]) for x in left] == [("2019-07-10", 1, ids["b.jpg"])]


def test_giving_way_never_loses_the_lock(tmp_path, monkeypatch):
    """A virus scanner has the second file for a moment, right while the long job waits for its turn to come back."""
    import threading
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    real, away, got, fails = joblock._open, threading.Event(), [], []

    def flaky(name):
        if name == "job.want" and threading.current_thread() is t and away.is_set() and len(fails) < 3:
            fails.append(1)
            raise PermissionError(13, "in use")
        return real(name)
    monkeypatch.setattr(joblock, "_open", flaky)
    started = threading.Event()

    def long():
        with joblock.hold():
            started.set()
            while not joblock.wanted():
                time.sleep(.01)
            got.append(joblock.give_way())
            got.append(joblock.held())
            with real("job.lock") as f:
                got.append(joblock._try(f))  # nobody else can have it
    t = threading.Thread(target=long)
    t.start()
    started.wait(5)
    with joblock.hold(10):
        away.set()
        time.sleep(.4)
        assert got == []
    t.join(10)
    assert got == [True, True, False] and len(fails) == 3
    with joblock.hold():
        pass


def test_a_job_that_gave_way_can_be_stopped(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    started, cancel, got = threading.Event(), threading.Event(), []

    def long():
        with joblock.hold():
            started.set()
            while not joblock.wanted():
                time.sleep(.01)
            try:
                joblock.give_way(cancel)
            except InterruptedError:
                got.append(joblock.held())
    t = threading.Thread(target=long)
    t.start()
    started.wait(5)
    with joblock.hold(10):
        cancel.set()
        t.join(5)
        assert not t.is_alive() and got == [False]
        with joblock._open("job.lock") as f:
            assert not joblock._try(f)  # still ours
    with joblock.hold():
        pass
