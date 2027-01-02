"""Import of a Google Photos export, with generated zips only. The external drives are folders that are said to be on other disks,
as in test_phone.py."""
import datetime as dt
import io
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import textwrap
import threading
import zipfile

import pytest
from PIL import Image

from photovault.core import (backup, config, dates, db, hashing, joblock, lighten, marks, originals, phone, places, scanner, takeout)
from tests import test_lighten as base
from tests import test_phone

TAKEN = 1_560_000_000  # 8 June 2019, 13:20 UTC
YEAR = "Takeout/Google Photos/Photos from 2019"
SIDE = ".supplemental-metadata.json"
read = test_phone.read


def note(title="a.jpg", taken=TAKEN, at=None, **more):
    lat, lon = at or (0.0, 0.0)
    return {"title": title, "description": "", "photoTakenTime": {"timestamp": str(taken), "formatted": "x"},
            "geoData": {"latitude": lat, "longitude": lon, "altitude": 0.0}, **more}


class Env(test_phone.Env):
    zips = ()

    def shot(self, **kw):
        """The content of a new photo, different each time."""
        p = self.tmp / "shot.jpg"
        base.photo(str(p), **kw)
        return p.read_bytes()

    def zip(self, *members, name="takeout-001.zip", folder=YEAR):
        """Add a zip with these (name, content) to the export. A dict becomes JSON. Names without a folder go into `folder`."""
        p = self.tmp / "E" / name
        p.parent.mkdir(exist_ok=True)
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            for n, data in members:
                z.writestr(n if "/" in n or "\\" in n else f"{folder}/{n}", json.dumps(data) if isinstance(data, dict) else data)
        self.zips = [*self.zips, str(p)]
        return p

    def plan(self, **kw):
        return takeout.plan(self.conn, self.s, self.zips, **kw)

    def imp(self, **kw):
        return takeout.run(self.conn, self.s, self.zips, **kw)

    def check(self, **kw):
        return takeout.check(self.conn, self.s, self.zips, **kw)

    def kept(self, drive):
        """{path below the folder of the import: content} on a drive."""
        top = self.tmp / drive / "Mine" / "Phone" / "Google Photos"
        return {p.relative_to(top).as_posix(): p.read_bytes() for p in top.rglob("*") if p.is_file()}

    def library(self):
        return {os.path.relpath(r["path"], self.s.inbox).replace("\\", "/"): r for r in self.conn.execute(
            f"SELECT files.*, {marks.KEY} AS key FROM files")}

    def mine(self, name="a.jpg", data=b"", on=()):
        """A file that is in the library already, and with its original on these drives."""
        for p in (self.lib / name, *(self.tmp / d / "Old" / name for d in on)):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        scanner.scan(self.s, conn=self.conn)
        for d in on:
            lighten.index_originals(self.conn, str(self.tmp / d))


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path)
    for module, name, fake in e.fakes():
        monkeypatch.setattr(module, name, fake)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(backup, "RESTORED", str(tmp_path / "_Restored"))
    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda n, *a, **kw: None if n in ("ffmpeg", "ffprobe") else which(n, *a, **kw))  # encodes nothing
    e.target("E", "F")
    yield e
    e.conn.close()


# ---------- the whole way ----------
def test_new_and_known(env):
    old, half, new, video = env.shot(), env.shot(), env.shot(), b"\0\0\0\x18ftypmp42" + b"v" * 5000
    env.mine("Trip/old.jpg", old, on="EF")
    env.mine("half.jpg", half)
    z = env.zip(("x.jpg", old), ("half.jpg", half), ("new.jpg", new), ("new.jpg" + SIDE, note("new.jpg")), ("v.mp4", video))
    before = read(z)
    p = env.plan()
    assert (p["files"], p["new"]["files"], p["known"]["files"], p["twins"], p["damaged"], p["short"]) == (4, 2, 2, 0, [], "")
    assert p["no_notes"] == 3 and {os.path.basename(i["name"]) for i in p["items"]} == {"new.jpg", "v.mp4"}
    quick = env.plan(read=False)  # remembered from the first time
    assert (quick["new"], quick["known"], quick["maybe"]["files"]) == (p["new"], p["known"], 0)
    r = env.imp()
    assert (r["status"], r["copied"], r["known"], r["one_drive"], r["skipped"], r["lighter"]) == ("ok", 2, 2, 0, [], 1)
    assert env.kept("E") == env.kept("F") == {"2026/new.jpg": new, "No date/v.mp4": video}
    row = next(r for n, r in env.library().items() if n.endswith("new.jpg"))
    assert test_phone.is_lighter(row["path"], new) and env.tidy() and read(z) == before
    c = env.check()
    assert not c["safe"] and [(os.path.basename(m["name"]), m["why"]) for m in c["missing"]] == \
           [("half.jpg", "only the library on this PC has it")]
    assert len(c["proved"]) == 3 and all({env.disk(p) for p in x["on"]} == {"E", "F"} for x in c["proved"])
    r = env.imp(also=c["missing"])
    assert (r["copied"], r["brought"]) == (0, 1) and read(env.lib / "half.jpg") == half
    c = env.check()
    assert c["safe"] and (c["files"], c["missing"], c["damaged"]) == (4, [], []) and read(z) == before
    again = env.imp()
    assert (again["copied"], again["brought"], again["known"], again["op"]) == (0, 0, 4, None)


def test_quick_plan_reads_no_photo(env, monkeypatch):
    a = env.shot()
    env.mine("a.jpg", a)
    env.zip(("a.jpg", a), ("b.jpg", env.shot()), ("a.jpg" + SIDE, note()))
    real, seen = takeout._Zip.read, []
    monkeypatch.setattr(takeout._Zip, "read", lambda z, i, c=None: (seen.append(i.filename), real(z, i, c))[1])
    p = env.plan(read=False)
    assert (p["maybe"]["files"], p["new"]["files"], p["similar"]) == (1, 1, None) and all(n.endswith(".json") for n in seen)
    p = env.plan()
    assert (p["known"]["files"], p["new"]["files"]) == (1, 1) and [n for n in seen if not n.endswith(".json")] == [YEAR + "/a.jpg"]


def test_twins_and_albums(env):
    a, b = env.shot(date=None), env.shot()
    env.zip(("a.jpg", a), ("b.jpg", b))
    env.zip(("Takeout/Google Photos/Trip/a.jpg", a), ("Takeout/Google Photos/Trip/a.jpg" + SIDE, note()), name="takeout-002.zip")
    p = env.plan()
    assert (p["files"], p["new"]["files"], p["twins"]) == (3, 2, 1)
    r = env.imp()
    assert (r["copied"], r["known"], len(env.library())) == (2, 1, 2) and len(env.kept("E")) == len(env.kept("F")) == 2
    assert "2019/a.jpg" in env.kept("E")  # the date is in the JSON next to the other one
    c = env.check()
    assert c["safe"] and len(c["proved"]) == 3


def test_same_size_and_checksum_is_not_enough(env, monkeypatch):
    """Twins are only counted by size and CRC. What is imported is decided by the content."""
    a = env.shot()
    env.zip(("a.jpg", a), ("b.jpg", env.shot()))
    real = takeout._Export.__init__

    def init(self, *args):
        real(self, *args)
        for m in self.media:
            m.size = len(a)
            m.info.CRC = 1
            m.zip.file.NameToInfo[m.info.filename] = m.info
    with zipfile.ZipFile(env.zips[0]) as z:
        sizes = {i.file_size for i in z.infolist()}
    monkeypatch.setattr(takeout._Export, "__init__", init)
    monkeypatch.setattr(takeout._Zip, "read", lambda z, i, c=None: iter([a if i.filename.endswith("a.jpg") else a[:-1] + b"x"]))
    assert env.plan()["twins"] == 1 and sizes
    assert env.imp()["copied"] == 2


def test_trash_is_left_out(env):
    a, b, c, d = (env.shot() for _ in range(4))
    album = "Takeout/Google Photos/"
    env.zip((album + "Trash/a.jpg", a), (album + "Papierkorb/b.jpg", b), (album + "Papierkorb/b.jpg" + SIDE, note("b.jpg", trashed=True)),
            ("c.jpg", c), ("d.jpg", d), (album + "Trash/d.jpg", d))
    p = env.plan()
    assert (p["files"], p["new"]["files"], p["trash"]["files"]) == (2, 2, 3)
    assert env.imp()["copied"] == 2
    r = env.check()
    assert r["safe"] and r["trash"]["files"] == 3 and len(r["trash"]["missing"]) == 2  # d is safe anyway
    assert r["warnings"] == ["2 files from Google's trash may be only in these zips"]


def test_trash_counts_only_from_the_own_json(env):
    album, clip = "Takeout/Google Photos/", os.urandom(3000)
    env.zip(("IMG_1.JPG", env.shot()), ("IMG_1.JPG" + SIDE, note("IMG_1.JPG", trashed=True)), ("IMG_1.MP4", os.urandom(999)),
            ("IMG_1-edited.JPG", env.shot()), ("img_1.jpg", env.shot()), ("P.MP.jpg", env.shot(extra=clip)), ("P.MP", clip),
            ("P.MP.jpg" + SIDE, note("P.MP.jpg", trashed=True)), (album + "Trash/kept.jpg", env.shot()),
            (album + "Trash/kept.jpg" + SIDE, note("kept.jpg")), (album + "Trash/gone.jpg", env.shot()))
    p = env.plan()
    assert {os.path.basename(x["name"]) for x in p["items"]} == {"IMG_1.MP4", "IMG_1-edited.JPG", "img_1.jpg", "kept.jpg"}
    assert p["trash"]["files"] == 4 and env.imp()["copied"] == 4
    c = env.check()
    assert c["safe"] and {os.path.basename(x["name"]) for x in c["trash"]["missing"]} == {"IMG_1.JPG", "P.MP.jpg", "P.MP", "gone.jpg"}


def test_motion_photos(env):
    """Google puts the video of a motion photo next to it once more, as .MP"""
    clip, other = b"\0\0\0\x18ftypmp42" + os.urandom(3000), b"\0\0\0\x18ftypmp42" + os.urandom(3000)
    a, b = env.shot(extra=clip), env.shot(extra=b"z" * 5000)
    env.zip(("PXL_1.MP.jpg", a), ("PXL_1.MP", clip), ("PXL_1.MP.jpg" + SIDE, note("PXL_1.MP.jpg")), ("PXL_2.MP.jpg", b), ("PXL_2.MP", other),
            ("alone.MP", other[::-1]))
    p = env.plan()
    assert (p["files"], p["inside"]["files"], p["new"]["files"]) == (2, 2, 3)
    r = env.imp()
    assert (r["copied"], r["inside"], r["skipped"]) == (4, 1, [])
    kept = {os.path.basename(n): x for n, x in env.kept("F").items()}
    assert kept == {"PXL_1.MP.jpg": a, "PXL_2.MP.jpg": b, "PXL_2.MP.mp4": other, "alone.MP.mp4": other[::-1]}
    c = env.check()
    assert c["safe"] and [os.path.basename(x["name"]) for x in c["proved"] if x.get("inside")] == ["PXL_1.MP"]
    assert env.imp()["inside"] == 1
    os.remove(env.tmp / "F" / "Mine" / "Phone" / "Google Photos" / next(n for n in env.kept("F") if n.endswith("PXL_1.MP.jpg")))
    assert {os.path.basename(x["name"]) for x in env.check()["missing"]} == {"PXL_1.MP.jpg", "PXL_1.MP"}


# ---------- the JSON files ----------
LONG = "a very long name of a picture that was saved from the web"  # 57 letters


@pytest.mark.parametrize("name, side, title", [
    ("x.jpg", "x.jpg.supplemental-metadata.json", "x.jpg"),
    ("x.jpg", "x.jpg.json", "x.jpg"),
    ("x.jpg", "x.jpg.supplemental-me.json", "x.jpg"),
    ("x.jpg", "x.jpg..json", "x.jpg"),
    ("x.JPG", "x.jpg.supplemental-metadata.json", "x.jpg"),
    ("x(1).jpg", "x.jpg.supplemental-metadata(1).json", "x.jpg"),
    ("x(1).jpg", "x.jpg(1).json", "x.jpg"),
    ("x(1).jpg", "x.jpg.suppl(1).json", "x.jpg"),
    ("x(1).jpg", "x(1).jpg.supplemental-metadata.json", "x(1).jpg"),
    ("x-edited.jpg", "x.jpg.supplemental-metadata.json", "x.jpg"),
    ("x-edited(1).jpg", "x.jpg.supplemental-metadata(1).json", "x.jpg"),
    ("x(1)-edited.jpg", "x.jpg.supplemental-metadata(1).json", "x.jpg"),
    ("x-bearbeitet.jpg", "x.jpg.supplemental-metadata.json", "x.jpg"),
    ("x-edited.jpg", "x.HEIC.supplemental-metadata.json", "x.HEIC"),
    ("x.MP4", "x.HEIC.supplemental-metadata.json", "x.HEIC"),
    (LONG[:47] + ".jpg", LONG[:46] + ".json", LONG + ".jpg"),
    (LONG[:47] + "(2).jpg", LONG[:46] + "(2).json", LONG + ".jpg"),
    (LONG[:45] + ".jpg", LONG[:45] + ".json", LONG + ".jpg"),
    (LONG[:45] + "-ed.jpg", LONG[:45] + ".json", LONG[:45] + ".jpg"),
])
def test_json_names(env, name, side, title):
    notes = takeout._Notes()
    notes.add("f", side, note(title))
    found = notes.find("f", name)
    assert found and found.taken == TAKEN and notes.find("other folder", name) is None


@pytest.mark.parametrize("name, side, title", [
    ("x.jpg", "x.jpg.supplemental-metadata(1).json", "x.jpg"),
    ("x(1).jpg", "x.jpg.supplemental-metadata.json", "x.jpg"),
    ("x(1).jpg", "x.jpg.supplemental-metadata(2).json", "x.jpg"),
    ("x.jpg", "xx.jpg.supplemental-metadata.json", "xx.jpg"),
    ("x.jpg", "metadata.json", "An album"),
    (LONG[:47] + ".jpg", LONG[:46] + ".json", LONG[:46] + "another end.jpg"),
])
def test_json_of_another_photo(env, name, side, title):
    notes = takeout._Notes()
    notes.add("f", side, note(title))
    assert notes.find("f", name) is None


def test_two_json_files_that_disagree(env):
    notes = takeout._Notes()
    notes.add("f", "x.jpg.supplemental-metadata(1).json", note("x.jpg"))
    notes.add("f", "x(1).jpg.supplemental-metadata.json", note("x(1).jpg", TAKEN + 5))
    assert notes.find("f", "x(1).jpg") is None
    notes = takeout._Notes()
    notes.add("f", "IMG.jpg.json", note("IMG.jpg"))
    notes.add("f", "IMG.JPG.json", note("IMG.JPG", TAKEN + 5))
    assert notes.find("f", "IMG.JPG").taken == TAKEN + 5 and notes.find("f", "IMG.jpg").taken == TAKEN


def test_odd_json_stops_nothing(env):
    env.zip(("a.jpg", env.shot()), ("a.jpg.json", b"{broken"), ("b.jpg", env.shot()), ("b.jpg.json", b"[1]"), ("c.jpg", env.shot()),
            ("c.jpg.json", {"photoTakenTime": {"timestamp": "soon"}, "geoData": 5, "title": 7}), ("d.jpg", env.shot(date=None)),
            ("d.jpg.json", note("d.jpg", 99_999_999_999)), ("e.jpg", env.shot()), ("e.jpg.json", b"[" * 200_000))
    r = env.imp()
    assert (r["status"], r["copied"], r["skipped"]) == ("ok", 5, [])
    unread = {os.path.basename(x["name"]) for x in r["unread"]}
    assert unread == {"a.jpg.json", "c.jpg.json", "e.jpg.json"}
    c = env.check()
    assert not c["safe"] and [os.path.basename(x["name"]) for x in c["missing"]] == ["b.jpg.json"] and len(c["unread"]) == 3


@pytest.mark.parametrize("name, data", [("inf.jpg.json", b'{"photoTakenTime": {"timestamp": Infinity}}'), ("line.json\n", b"{}"),
                                        ("big.jpg.json", b'{"photoTakenTime": {"timestamp": 1e999}, "geoData": {"latitude": 1e999, "longitude": 1}}'),
                                        ("list.jpg.json", b'{"photoTakenTime": [1]}')])
def test_hostile_json_is_reported(env, name, data):
    env.zip(("c.jpg", env.shot()), (name, data))
    r = env.imp()
    c = env.check()
    assert (r["status"], r["copied"]) == ("ok", 1) and not c["safe"] and len(c["unread"]) + len(c["missing"]) == 1


def test_damaged_json(env):
    z = env.zip(("a.jpg", env.shot(date=None)), ("a.jpg" + SIDE, note()))
    damage(z, "a.jpg" + SIDE)
    assert len(env.plan()["unread"]) == 1 and env.imp()["copied"] == 1
    c = env.check()
    assert not c["safe"] and not c["missing"] and [x["why"] for x in c["unread"]] == ["it is damaged in the zip"]


def local(ts):
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def test_dates_and_places(env):
    """The file wins, then Google. Nothing is written into the files."""
    lisbon, tokyo = (38.72, -9.13), (35.68, 139.69)
    own, without, far = env.shot(gps=True), env.shot(date=None), env.shot(date=None)
    old = env.shot(date=None)
    env.zip(("own.jpg", own), ("own.jpg" + SIDE, note("own.jpg", at=tokyo)), ("without.jpg", without), ("without.jpg" + SIDE, note("without.jpg")),
            ("far.jpg", far), ("old.jpg", old), ("old.jpg" + SIDE, note("old.jpg", -86400 * 3652)))
    env.zip(("far.jpg" + SIDE, note("far.jpg", at=tokyo)), name="takeout-002.zip")  # the JSON is in the other zip
    assert env.imp()["copied"] == 4
    rows = {os.path.basename(n): r for n, r in env.library().items()}
    assert (rows["own.jpg"]["date_taken"], rows["own.jpg"]["date_src"]) == ("2026-05-10 14:00:00", "exif")
    assert (rows["without.jpg"]["date_taken"], rows["without.jpg"]["date_src"]) == (local(TAKEN), "manual")
    if takeout._zones():
        assert rows["far.jpg"]["date_taken"] == "2019-06-08 22:20:00"
    assert rows["old.jpg"]["date_taken"][:4] in ("1959", "1960") and rows["old.jpg"]["mtime"] >= takeout.OLDEST
    where = {n: places.place(env.conn, r["id"]) for n, r in rows.items()}
    assert where["far.jpg"]["country"] == "Japan" and abs(where["own.jpg"]["lat"] - lisbon[0]) < .01 and where["without.jpg"] is None
    assert {os.path.basename(n): x for n, x in env.kept("E").items()} == {"own.jpg": own, "without.jpg": without, "far.jpg": far, "old.jpg": old}
    assert "2019/far.jpg" in env.kept("E") and "2026/own.jpg" in env.kept("E")
    scanner.scan(env.s, conn=env.conn)
    places.update(env.conn)
    after = {os.path.basename(n): r for n, r in env.library().items()}
    assert all(after[n]["date_taken"] == r["date_taken"] for n, r in rows.items())
    assert places.place(env.conn, after["far.jpg"]["id"])["country"] == "Japan"


def test_edited_version_shares_the_json(env):
    env.zip(("x.jpg", env.shot(date=None)), ("x-edited.jpg", env.shot(date=None)), ("x.jpg" + SIDE, note("x.jpg")))
    assert env.plan()["no_notes"] == 0 and env.imp()["copied"] == 2
    assert sorted(env.kept("F")) == ["2019/x-edited.jpg", "2019/x.jpg"]


def test_similar_ones_are_counted_and_imported(env):
    env.mine("a.jpg", env.shot())
    env.zip(("a.jpg", env.shot(size=(320, 240))), ("b.jpg", env.shot(date="2026:05:10 14:00:01")))
    p = env.plan()
    assert (p["new"]["files"], p["similar"]) == (2, 1) and env.imp()["copied"] == 2


def test_same_name_of_two_photos(env):
    """Only the video of a photo and an edited version borrow a JSON from a file with another ending."""
    notes = takeout._Notes()
    notes.add("f", "IMG_1.png" + SIDE, note("IMG_1.png"))
    notes.add("f", "IMG_2.mp4" + SIDE, note("IMG_2.mp4"))
    assert notes.find("f", "IMG_1.jpg") is None and notes.find("f", "IMG_2.mov") is None and notes.find("f", "IMG_2-edited.jpg") is None
    assert notes.find("f", "IMG_1.mov") and notes.find("f", "IMG_1-edited.jpg") and notes.find("f", "IMG_1.mov", True) is None


def png():
    b = io.BytesIO()
    Image.effect_noise((60, 60), 40).save(b, "PNG")
    return b.getvalue()


def test_files_that_stay_in_full_get_date_and_place_too(env):
    files = {"s.png": png(), "h.heic": os.urandom(3000), "v.mp4": b"\0\0\0\x18ftypmp42" + b"v" * 999, "l.jpg": env.shot(date=None)}
    env.zip(*(x for n, d in files.items() for x in ((n, d), (n + SIDE, note(n, at=(35.68, 139.69))))))
    r = env.imp()
    assert (r["copied"], r["lighter"], r["skipped"], env.states()) == (4, 1, [], ["done"] * 4)
    rows = env.library()
    assert len(rows) == 4 and all(r["date_src"] == "manual" and r["date_taken"][:10] == "2019-06-08" and
                                  places.place(env.conn, r["id"])["country"] == "Japan" for r in rows.values())
    assert env.check()["safe"]


def test_an_unfinished_import_is_not_safe(env, monkeypatch):
    env.zip(("a.jpg", env.shot()), ("b.jpg", env.shot()))
    real = takeout._complete

    def broken(conn, m, *a):
        if m.name == "a.jpg":
            raise OverflowError("odd")
        return real(conn, m, *a)
    monkeypatch.setattr(takeout, "_complete", broken)
    r = env.imp()
    assert (r["status"], r["copied"], len(r["skipped"])) == ("ok", 1, 1) and env.tidy()
    c = env.check()
    assert not c["safe"] and [x["why"] for x in c["missing"]] == ["its import is not finished"]
    monkeypatch.setattr(takeout, "_complete", real)
    assert env.imp()["copied"] == 1 and env.check()["safe"]


def test_a_video_with_impossible_sizes(env):
    bad = b"\0\0\0\x18ftypmp42" + b"\0" * 8 + struct.pack(">I4sQ", 1, b"moov", 2**64 - 64) + struct.pack(">I4sQ", 1, b"free", 2**63 + 5) + b"x" * 64
    env.zip(("a.mp4", bad), ("c.jpg", env.shot()))
    r = env.imp()
    assert r["status"] == "ok" and r["copied"] + len(r["skipped"]) == 2 and r["copied"] >= 1
    assert env.check()["safe"] == (r["copied"] == 2)


# ---------- favourites ----------
def stars(env):
    return sorted(r[0] for r in env.conn.execute(f"SELECT name FROM files WHERE {marks.KEY} IN (SELECT key FROM marks WHERE favorite=1)"))


def test_favourites(env):
    full, light, new, plain, mine = (env.shot() for _ in range(5))
    env.mine("full.jpg", full, on="EF")
    env.mine("light.jpg", light, on="EF")
    env.mine("plain.jpg", plain, on="EF")
    env.mine("mine.jpg", mine, on="EF")
    ids = {r["name"]: r["id"] for r in env.library().values()}
    marks.mark(env.conn, [ids["plain.jpg"], ids["mine.jpg"]], favorite=True)
    assert lighten.run(env.conn, env.s, ids=[ids["light.jpg"]])["lighter"] == 1
    fav = [x for n, d in (("full.jpg", full), ("light.jpg", light), ("new.jpg", new), ("mine.jpg", mine))
           for x in ((n, d), (n + SIDE, note(n, favorited=True, description="Sea", people=[{"name": "x"}])))]
    env.zip(*fav, ("plain.jpg", plain), ("plain.jpg" + SIDE, note("plain.jpg")), ("Takeout/Google Photos/Trip/full.jpg", full),
            ("Takeout/Google Photos/Trip/full.jpg" + SIDE, note("full.jpg", favorited=True)))
    p = env.plan()
    assert (p["favorites"], p["descriptions"], p["people"]) == (4, 4, 4)
    assert any("4 favourites" in w or "3 favourites" in w for w in env.check()["warnings"])
    r = env.imp()
    assert r["favorites"] == 3 and stars(env) == ["full.jpg", "light.jpg", "mine.jpg", "new.jpg", "plain.jpg"]  # none was taken away
    c = env.check()
    assert c["safe"] and env.imp()["favorites"] == 0 and c["notes"] == {"files": 6, "descriptions": 4, "people": 4}
    assert c["warnings"] == ["4 descriptions and 4 names of people are not saved on two drives yet. Save the notes first"]
    drives = [str(env.tmp / d / "Mine") for d in "EF"]
    assert takeout.save_notes(env.s, env.zips, drives[:1])["ok"] and env.check()["warnings"] == c["warnings"]
    saved = takeout.save_notes(env.s, env.zips, drives[1:])["saved"][0]["path"]
    assert env.check()["warnings"] == []
    good = read(saved)
    pathlib.Path(saved).write_bytes(good[:200] + b"?" + good[201:])
    assert env.check()["warnings"] == c["warnings"]
    pathlib.Path(saved).write_bytes(good)
    env.zip(("later.jpg" + SIDE, note("later.jpg", description="New")), name="later.zip")  # not in the saved ones
    assert "5 descriptions and 4 names of people are not saved on two drives yet. Save the notes first" in env.check()["warnings"]
    env.zips = env.zips[:1]
    gone = [r["id"] for r in env.library().values() if r["name"] in ("full.jpg", "light.jpg", "new.jpg", "mine.jpg")]
    marks.mark(env.conn, gone, favorite=False)
    assert env.imp()["favorites"] == 0 and stars(env) == ["plain.jpg"]
    marks.mark(env.conn, gone[:1], favorite=True)
    env.imp()
    assert len(stars(env)) == 2


def test_a_favourite_that_cant_be_told_apart(env):
    """Marks belong to size and time. Two different photos that share both: neither gets it, the others do."""
    a, c = env.shot(), env.shot()
    b = a[:-1] + bytes([a[-1] ^ 1])
    for n, d in (("a.jpg", a), ("b.jpg", b), ("c.jpg", c)):
        env.mine(n, d)
        os.utime(env.lib / n, (TAKEN, TAKEN))
    scanner.scan(env.s, conn=env.conn)
    env.zip(("a.jpg", a), ("a.jpg" + SIDE, note(favorited=True)), ("c.jpg", c), ("c.jpg" + SIDE, note("c.jpg", favorited=True)))
    assert env.imp()["favorites"] == 1 and stars(env) == ["c.jpg"] and any("1 favourites" in w for w in env.check()["warnings"])


def test_trashed_and_borrowed_favourites(env):
    env.zip(("a.jpg", env.shot()), ("a.jpg" + SIDE, note(favorited=True, trashed=True)), ("b.heic", os.urandom(999)),
            ("b.heic" + SIDE, note("b.heic", favorited=True)), ("b.mov", os.urandom(998)), ("b-edited.jpg", env.shot()))
    assert env.plan()["favorites"] == 2 and env.imp()["favorites"] == 2 and stars(env) == ["b-edited.jpg", "b.heic"]


# ---------- dates and places of photos that are here ----------
TOKYO = (35.68, 139.69)


def facts(env):
    return {r["name"]: (r["date_taken"], r["date_src"], (places.place(env.conn, r["id"]) or {}).get("country")) for r in env.library().values()}


def test_known_photos_get_date_and_place(env):
    when = "2019-06-08 22:20:00" if takeout._zones() else local(TAKEN)
    names = ("full.jpg", "light.jpg", "camera.jpg", "IMG_20180102_030405.jpg", "user.jpg", "rough.jpg", "upload.jpg", "here.jpg")
    data = {n: env.shot(date="2026:05:10 14:00:00" if n == "camera.jpg" else None, gps=n == "here.jpg") for n in names}
    for n, d in data.items():
        env.mine(n, d, on="EF")
        os.utime(env.lib / n, (TAKEN + 9 * 86400 + len(n), TAKEN + 9 * 86400 + len(n)))
    scanner.scan(env.s, conn=env.conn)
    ids = {r["name"]: r["id"] for r in env.library().values()}
    op = lighten.run(env.conn, env.s, ids=[ids["light.jpg"]])["op"]
    marks.set_date(env.conn, [ids["user.jpg"]], "2001-02-03 04:05:06")
    marks.set_date(env.conn, [ids["rough.jpg"]], "2002-02-02", rough=True)
    places.update(env.conn)
    before = facts(env)
    env.zip(*(x for n, d in data.items() for x in ((n, d), (n + SIDE, note(n, at=TOKYO, creationTime={
        "timestamp": str(TAKEN + (3 if n == "upload.jpg" else 9999))})))))
    p = env.plan()
    assert (p["known"]["files"], p["dates"], p["places"]) == (8, 3, 7) and facts(env) == before
    assert sorted(w[:27] for w in env.check()["warnings"]) == ["3 photos in the library hav", "7 photos in the library hav"]
    r = env.imp()
    assert (r["copied"], r["dates"], r["places"]) == (0, 3, 7)
    now = facts(env)
    assert now["full.jpg"] == now["light.jpg"] == (when, "manual", "Japan") and now["here.jpg"][1:] == ("manual", "Portugal")
    for n in names[2:7]:
        assert now[n] == (*before[n][:2], "Japan")
    c = env.check()
    assert c["safe"] and not c["warnings"]
    r = env.imp()
    assert (r["dates"], r["places"]) == (0, 0) and facts(env) == now
    assert env.plan()["upload_dates"] == c["upload_dates"] == 1
    lighten.undo(env.conn, env.s, op)
    assert facts(env) == now  # also for the original, when it is back
    # what the user does later stays, also when the library has no date again
    scanner.original_dates(env.conn, [ids["full.jpg"]], env.s)
    marks.set_date(env.conn, [ids["light.jpg"]], "2003-03-03 03:03:03")
    last = facts(env)
    assert last["full.jpg"][1] == "mtime" and env.imp()["dates"] == 0 and facts(env) == last


def test_new_ones_are_told_once_too(env):
    env.zip(("a.jpg", env.shot(date=None)), ("a.jpg" + SIDE, note(at=TOKYO)))
    r = env.imp()
    assert (r["dates"], r["places"]) == (1, 1)
    scanner.original_dates(env.conn, [r["id"] for r in env.library().values()], env.s)
    last = facts(env)
    r = env.imp()
    assert (r["dates"], r["places"]) == (0, 0) and facts(env) == last and last["a.jpg"][1] == "mtime"


@pytest.mark.parametrize("days, name_wins", [(1, False), (-1, False), (3, True), (-3, True)])
def test_a_date_in_the_name_of_a_new_one(env, days, name_wins):
    """IMG_20190101: Google's is more exact if it is about the same day. Otherwise it may be the time of a copy."""
    name, taken = "IMG_20190101_120000.jpg", int(dt.datetime(2019, 1, 1, 12).timestamp()) + days * 86400
    env.zip((name, env.shot(date=None)), (name + SIDE, note(name, taken)), ("IMG_20150102_030405.jpg", env.shot(date=None)))
    r = env.imp()
    f = facts(env)
    assert r["dates"] == (not name_wins) and f[name][:2] == (("2019-01-01 12:00:00", "filename") if name_wins else (local(taken), "manual"))
    assert set(env.kept("E")) == {f"{f[name][0][:4]}/{name}", "2015/IMG_20150102_030405.jpg"}  # the folder says the same as the library


def test_a_known_file_older_than_googles_date(env):
    data = {n: env.shot(date=None) for n in ("old.jpg", "near.jpg", "zero.jpg")}
    for (n, d), age in zip(data.items(), (3 * 86400, 86400, TAKEN - 1000)):
        env.mine(n, d, on="EF")
        os.utime(env.lib / n, (TAKEN - age, TAKEN - age))  # the last: no real time at all
    scanner.scan(env.s, conn=env.conn)
    env.zip(*(x for n, d in data.items() for x in ((n, d), (n + SIDE, note(n)))))
    before = facts(env)
    assert env.plan()["dates"] == 2 and env.imp()["dates"] == 2
    now = facts(env)
    assert now["old.jpg"] == before["old.jpg"] and now["near.jpg"][0] == now["zero.jpg"][0] == local(TAKEN) and not env.check()["warnings"]


@pytest.mark.parametrize("what", ["date", "favourite"])
def test_marks_of_a_second_copy_stay(env, what):
    """A full copy that the user described is set aside while only the lighter one is here."""
    a = env.shot(date=None)
    env.mine("a.jpg", a, on="EF")
    shutil.copy2(env.lib / "a.jpg", env.lib / "b.jpg")
    scanner.scan(env.s, conn=env.conn)
    ids = {r["name"]: r["id"] for r in env.library().values()}
    assert lighten.run(env.conn, env.s, ids=[ids["b.jpg"]])["lighter"] == 1
    marks.set_date(env.conn, [ids["a.jpg"]], "2001-02-03 04:05:06")
    marks.set_caption(env.conn, ids["a.jpg"], "Sea")
    os.rename(env.lib / "a.jpg", env.tmp / "aside.jpg")
    scanner.scan(env.s, conn=env.conn)
    env.zip(("a.jpg", a), ("a.jpg" + SIDE, note(at=TOKYO) if what == "date" else note(taken=0, favorited=True)))
    r = env.imp()
    assert (r["dates"], r["places"], r["favorites"]) == (0, 0, 0) and not env.check()["warnings"]
    os.rename(env.tmp / "aside.jpg", env.lib / "a.jpg")
    scanner.scan(env.s, conn=env.conn)
    row = next(r for r in env.library().values() if r["name"] == "a.jpg")
    assert row["date_taken"] == "2001-02-03 04:05:06" and marks.caption(env.conn, row["id"]) == "Sea"


def test_json_files_that_disagree_are_named(env):
    env.zip(("x(1).jpg", env.shot()), ("x.jpg.supplemental-metadata(1).json", note("x.jpg")),
            ("x(1).jpg.supplemental-metadata.json", note("x(1).jpg", TAKEN + 5)))
    env.imp()
    assert env.check()["warnings"] == ["2 JSON files could not be matched to a photo in these zips"]


def test_trash_with_a_damaged_copy(env):
    a = env.shot()
    p = env.tmp / "F" / "Old" / "a.jpg"
    p.parent.mkdir()
    p.write_bytes(a)
    lighten.index_originals(env.conn, str(env.tmp / "F"))
    env.zip(("c.jpg", env.shot()), ("a.jpg", a), ("a.jpg" + SIDE, note(trashed=True)))
    env.imp()
    assert env.check()["warnings"] == []  # one drive has it
    st = p.stat()
    p.write_bytes(a[:-1] + b"!")
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert env.check()["warnings"] == ["1 files from Google's trash may be only in these zips"]


def test_the_time_of_the_upload_is_no_date(env):
    def one(**kw):
        return takeout._Note("x", note(**kw))
    assert one(creationTime={"timestamp": str(TAKEN)}).taken is None and one(creationTime={"timestamp": str(TAKEN + 5)}).taken is None
    assert one(creationTime={"timestamp": str(TAKEN + 6)}).taken == one(creationTime={"timestamp": "x"}).taken == one().taken == TAKEN
    env.zip(("a.jpg", env.shot(date=None)), ("a.jpg" + SIDE, note(creationTime={"timestamp": str(TAKEN)})))
    r = env.imp()
    row = next(iter(env.library().values()))
    assert (r["copied"], r["dates"], row["date_src"]) == (1, 0, "mtime") and list(env.kept("E")) == ["No date/a.jpg"]


def test_one_that_cant_be_told_apart_gets_nothing(env, monkeypatch):
    monkeypatch.setattr(takeout, "BATCH", 2)
    a, c, d = (env.shot(date=None) for _ in range(3))
    for n, x in (("a.jpg", a), ("b.jpg", a[:-1] + bytes([a[-1] ^ 1])), ("c.jpg", c), ("d.jpg", d)):
        env.mine(n, x)
        os.utime(env.lib / n, (TAKEN, TAKEN))
    scanner.scan(env.s, conn=env.conn)
    env.zip(*(x for n, y in (("a.jpg", a), ("c.jpg", c), ("d.jpg", d)) for x in ((n, y), (n + SIDE, note(n)))))
    assert env.imp()["dates"] == 2 and [n for n, x in sorted(facts(env).items()) if x[1] == "manual"] == ["c.jpg", "d.jpg"]
    assert any(w.startswith("1 photos in the library have no date") for w in env.check()["warnings"])


def test_moved_by_hand_in_between(env, monkeypatch):
    """The index forgets the content of a file that was moved by hand. It still is the same photo."""
    p = png()
    env.zip(("s.png", p), ("s.png" + SIDE, note("s.png", favorited=True)))
    real = takeout._complete

    def cut(*a):
        raise OSError(5, "cut off")
    monkeypatch.setattr(takeout, "_complete", cut)
    assert env.imp()["skipped"]
    monkeypatch.setattr(takeout, "_complete", real)
    scanner.scan(env.s, conn=env.conn)
    (env.lib / "Mine").mkdir()
    shutil.move(next(iter(env.library().values()))["path"], env.lib / "Mine" / "s.png")
    scanner.scan(env.s, conn=env.conn)
    r = env.imp()
    assert (r["copied"], r["favorites"], r["dates"], len(env.library()), stars(env)) == (1, 1, 1, 1, ["s.png"]) and env.check()["safe"]


# ---------- the notes ----------
def test_save_notes(env, monkeypatch):
    album = "Takeout/Google Photos/Trip/metadata.json"
    a = env.zip(("a.jpg", env.shot()), ("a.jpg" + SIDE, note(description="Sea")), (album, {"title": "Trip"}))
    b = env.zip((album, {"title": "Trip", "more": 1}), ("print-subscriptions.json", b"[]"), name="takeout-002.zip")
    copy = env.tmp / "E" / "copy.zip"
    shutil.copy(a, copy)
    zips, goals = [str(a), str(b), str(copy)], [str(env.tmp / d / "Mine") for d in "EF"]
    before = read(a), read(b)
    r = takeout.save_notes(env.s, zips, goals)
    assert r["ok"] and r["files"] == 4 and len(r["saved"]) == 2 and not r["failed"] and (read(a), read(b)) == before
    for x in r["saved"]:
        with zipfile.ZipFile(x["path"]) as z:
            assert sorted(z.namelist()) == sorted([f"takeout-001/{YEAR}/a.jpg{SIDE}", "takeout-001/" + album, "takeout-002/" + album,
                                                   f"takeout-002/{YEAR}/print-subscriptions.json"])
            assert json.loads(z.read("takeout-002/" + album))["more"] == 1 and json.loads(z.read(f"takeout-001/{YEAR}/a.jpg{SIDE}"))["description"] == "Sea"
    first = [read(x["path"]) for x in r["saved"]]
    again = takeout.save_notes(env.s, zips, goals)
    assert again["ok"] and not {x["path"] for x in again["saved"]} & {x["path"] for x in r["saved"]} and [read(x["path"]) for x in r["saved"]] == first
    r = takeout.save_notes(env.s, zips, [str(env.tmp / "gone"), str(env.lib), goals[0]])
    assert not r["ok"] and len(r["failed"]) == 2 and len(r["saved"]) == 1
    (env.tmp / "E" / "Two").mkdir()
    r = takeout.save_notes(env.s, zips, [goals[0], str(env.tmp / "E" / "Two")])
    assert not r["ok"] and len(r["saved"]) == 2 and r["disks"] == 1  # both on one disk
    real, n = phone._read, len(env.stored("F"))
    monkeypatch.setattr(phone, "_read", lambda *x: ("0" * 64, "0"))  # the drive gives back something else
    r = takeout.save_notes(env.s, zips, goals[1:])
    assert not r["ok"] and not r["saved"] and len(env.stored("F")) == n
    monkeypatch.setattr(phone, "_read", real)
    damage(a, "a.jpg" + SIDE)
    r = takeout.save_notes(env.s, [str(a)], goals)
    assert not r["ok"] and len(r["damaged"]) == 1 and len(r["saved"]) == 2


# ---------- names ----------
def test_hostile_names(env):
    names = ["../../../evil1.jpg", "C:\\evil2.jpg", "C:evil3.jpg", "/evil4.jpg", "a/../../evil5.jpg", "x/CON.jpg", "x/nul .jpg", "x/COM1.x.jpg",
             "x/" + "n" * 240 + ".jpg", "x/ends. .jpg", "x/a:stream.jpg", "x/a\u202egpj.exe.jpg", "x/.jpg", "x/q?*<>|.jpg", "x/...jpg",
             "\\\\server\\share\\evil6.jpg", "x/COM\u00b9.jpg"]
    data = [env.shot(size=(64, 48)) for _ in names]
    before = {p for p in env.tmp.rglob("*") if p.is_file()}
    env.zip(*zip(names, data))
    r = env.imp()
    assert (r["status"], r["copied"], r["skipped"]) == ("ok", len(names), [])
    new = {p for p in env.tmp.rglob("*") if p.is_file()} - before
    tops = [env.tmp / "E" / "Mine" / "Phone" / "Google Photos", env.tmp / "F" / "Mine" / "Phone" / "Google Photos",
            pathlib.Path(env.s.inbox, "Google Photos")]
    stray = {p for p in new if not any(p.is_relative_to(t) for t in tops)}
    assert {p.name for p in stray} <= {"takeout-001.zip", "job.lock", "job.want", "lib.db-wal", "lib.db-shm"}
    for t in tops:
        files = [p for p in t.rglob("*") if p.is_file()]
        assert len(files) == len(names) and all(len(p.relative_to(t).parts) == 2 and len(p.name) < 120 for p in files)
        assert not any(os.path.isreserved(p.name) or ":" in p.name or "\u202e" in p.name for p in files)
    assert sorted(env.kept("E").values()) == sorted(data) and env.check()["safe"]


# ---------- what can go wrong ----------
def damage(path, name):
    """Change a byte in the middle of a member."""
    with zipfile.ZipFile(path) as z:
        i = z.getinfo(f"{YEAR}/{name}")
        at = i.header_offset + 30 + len(i.filename) + i.compress_size // 2
    with open(path, "r+b") as f:
        f.seek(at)
        b = f.read(1)
        f.seek(at)
        f.write(bytes([b[0] ^ 255]))


def test_damaged_member(env):
    a, b = env.shot(), env.shot()
    env.mine("b.jpg", b)
    z = env.zip(("a.jpg", a), ("b.jpg", b), ("c.jpg", env.shot()), ("empty.jpg", b""))
    damage(z, "a.jpg")
    damage(z, "b.jpg")  # this one is read by plan() already
    p = env.plan()
    assert [os.path.basename(x["name"]) for x in p["damaged"]] == ["b.jpg"] and len(p["empty"]) == 1
    r = env.imp()
    assert r["status"] == "ok" and r["copied"] == 1 and env.tidy()
    assert {(os.path.basename(x["name"]), x["why"]) for x in r["skipped"]} == \
           {("a.jpg", "it is damaged in the zip"), ("b.jpg", "it is damaged in the zip")}
    assert len(env.stored("F")) == 1
    c = env.check()
    assert not c["safe"] and {os.path.basename(x["name"]) for x in c["missing"]} == {"a.jpg", "b.jpg"} and c["empty"][0]["name"].endswith("/empty.jpg")


def test_sizes_that_are_a_lie(env):
    """Damage in the directory of the zip must not make a photo look like a folder or like an empty file."""
    def patch(z, name, at, data):
        d = bytearray(z.read_bytes())
        i = d.rfind(name.encode()) - 46
        assert d[i:i + 4] == b"PK\x01\x02"
        d[i + at:i + at + len(data)] = data
        z.write_bytes(d)
    env.zip(("c.jpg", env.shot()), ("x/folder/", b""), ("x/none.jpg", b""), name="0.zip")
    env.imp()
    c = env.check()
    assert c["safe"] and sorted(x["name"] for x in c["empty"]) == ["x/folder/", "x/none.jpg"]
    good = env.zips
    for name, at, data in (("x/lost.jpg/", 24, b""), ("x/size.jpg", 24, b"\0" * 4), ("x/crc.jpg", 16, b"\0" * 4)):
        env.zips = good
        patch(env.zip((name, env.shot()), name=f"{at}{len(data)}.zip"), name, at, data)
        env.imp()
        c = env.check()
        assert not c["safe"] and [x["name"] for x in c["missing"]] == [name], name
    env.zips = good
    z = env.zip(("x/both.jpg", env.shot()), name="both.zip")
    patch(z, "x/both.jpg", 24, b"\0" * 4)
    patch(z, "x/both.jpg", 16, b"\0" * 4)
    assert env.imp()["skipped"] and not env.check()["safe"]


def test_damaged_lzma(env):
    p = env.tmp / "E" / "l.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_LZMA) as z:
        for n in "ab":
            z.writestr(f"{YEAR}/{n}.jpg", env.shot())
    env.zips = [str(p)]
    damage(p, "a.jpg")
    r = env.imp()
    assert (r["status"], r["copied"], len(r["skipped"])) == ("ok", 1, 1) and not env.check()["safe"]


def test_which_zips_it_speaks_for(env):
    env.zip(("a.jpg", env.shot()), name="takeout-20270101T000000Z-1-001.zip")
    env.zip(("b.jpg", env.shot()), ("gone.jpg" + SIDE, note("gone.jpg")), name="takeout-20270101T000000Z-1-004.zip")
    env.zip(("c.jpg", env.shot()), name="takeout-20270101T000000Z-1-003.zip")
    env.zips.pop()
    copy = env.tmp / "E" / "the same.zip"
    shutil.copy(env.zips[0], copy)
    env.zips.append(str(copy))
    env.imp()
    c = env.check()
    assert c["safe"] and c["zips"] == ["takeout-20270101T000000Z-1-001.zip", "takeout-20270101T000000Z-1-004.zip"]
    assert c["warnings"] == ["takeout-20270101T000000Z-1-003.zip is in the same folder and was not looked at",
                             "takeout-20270101T000000Z-1-002.zip is missing", "1 JSON files could not be matched to a photo in these zips"]


def test_no_zip(env):
    (env.tmp / "x.zip").write_bytes(b"no zip")
    for p in (env.tmp / "x.zip", env.tmp / "gone.zip"):
        for what in (takeout.plan, takeout.run, takeout.check):
            with pytest.raises(RuntimeError, match=p.name):
                what(env.conn, env.s, [str(p)])
    env.zip()
    assert not env.check()["safe"]  # nothing was proved


def test_other_files_are_named(env):
    env.zip(("a.jpg", env.shot()), ("song.mp3", b"la"), ("a.jpg" + SIDE, note()))
    assert [x["size"] for x in env.plan()["other"]] == [2]
    env.imp()
    c = env.check()
    assert not c["safe"] and [os.path.basename(x["name"]) for x in c["missing"]] == ["song.mp3"] and c["notes"] == {"files": 1, "descriptions": 0, "people": 0}


def test_what_google_adds_is_no_photo(env):
    top = "Takeout/Google Photos/"
    known = [("Takeout/archive_browser.html", b"<html>"), (top + "print-subscriptions.json", b"[]"),
             (top + "Trip/metadata.json", {"title": "Trip"}), (top + "Trip/metadata(1).json", {"title": "Trip"}),
             (top + "Reise/Metadaten.json", {"title": "Reise", "date": {"timestamp": "1"}})]
    env.zip(("a.jpg", env.shot()), *known)
    env.imp()
    c = env.check()
    assert c["safe"] and len(c["extras"]) == len(env.plan()["extras"]) == 5 and c["files"] == 1
    env.zip((top + "new kind.json", {"what": 1}), name="2.zip")
    c = env.check()
    assert not c["safe"] and [x["name"] for x in c["missing"]] == [top + "new kind.json"]


def test_one_drive_is_missing(env):
    a, png = env.shot(), os.urandom(4000)
    env.zip(("a.jpg", a), ("b.png", png))
    os.rename(env.tmp / "F", env.tmp / "away")
    r = env.imp()
    assert (r["status"], r["copied"], r["one_drive"], len(r["away"]), len(r["drives"])) == ("ok", 2, 2, 1, 1)
    c = env.check()
    assert not c["safe"] and not c["proved"] and {x["why"] for x in c["missing"]} == {"only one external drive has it"}
    assert env.imp()["brought"] == 0
    os.rename(env.tmp / "away", env.tmp / "F")
    assert env.plan()["bring"]["files"] == 2 and not env.check()["safe"]
    r = env.imp()
    assert (r["copied"], r["brought"]) == (0, 2) and env.check()["safe"] and len(env.library()) == 2
    os.rename(env.tmp / "F", env.tmp / "away")  # it had everything, but nobody can look now
    c = env.check()
    assert not c["safe"] and not c["proved"] and {x["why"] for x in c["missing"]} == {"a drive that should have it is not connected"}


def test_no_drive_at_all(env):
    env.zip(("a.jpg", env.shot()))
    env.s.phone_targets.clear()
    r = env.imp()
    assert r["status"] == "stopped: " + takeout.NO_DRIVE and not env.library() and env.plan()["short"] == takeout.NO_DRIVE


def test_two_folders_on_one_disk_are_one(env, monkeypatch):
    env.zip(("a.jpg", env.shot()))
    env.imp()
    assert env.check()["safe"]
    one = {"E": "E", "F": "E"}
    monkeypatch.setattr(originals, "disk_of", lambda p: one.get(env.disk(p), env.disk(p)))
    assert not env.check()["safe"]
    monkeypatch.setattr(originals, "disk_of", lambda p: None if env.disk(p) == "F" else env.disk(p))
    assert not env.check()["safe"]


def test_full_disks(env, monkeypatch):
    env.zip(("a.jpg", env.shot()), ("b.jpg", env.shot()))
    real = shutil.disk_usage
    free = {"PC": 10**12, "E": 10**12, "F": 10**12}
    monkeypatch.setattr(shutil, "disk_usage", lambda p: real(p)._replace(free=free[env.disk(p)]))
    for disk in ("F", "PC"):
        free[disk] = takeout.RESERVE + 1000
        r = env.imp()
        assert r["status"].startswith("stopped: There is not enough free space") and env.plan()["short"] and not env.stored("F")
        free[disk] = 10**12
    write = phone._place

    def full(src, store, *a):
        if "F" == env.disk(os.path.dirname(os.path.dirname(store))):
            free["F"] = 0
            raise OSError(28, "full")
        return write(src, store, *a)
    monkeypatch.setattr(phone, "_place", full)
    r = env.imp()
    assert (r["status"], r["copied"], r["one_drive"], r["drives"][1]["problem"]) == ("ok", 2, 2, phone.FULL) and not env.check()["safe"]
    monkeypatch.setattr(phone, "_place", write)
    free["F"] = 10**12
    assert env.imp()["brought"] == 2 and env.check()["safe"]


def test_this_pc_gets_full_in_the_middle(env, monkeypatch):
    env.zip(("a.jpg", env.shot()), ("b.jpg", env.shot()))
    real = takeout._sums

    def full(m, cancel, tick=None, to=None):
        if to and m.name == "b.jpg":
            raise OSError(28, "full")
        return real(m, cancel, tick or takeout._noop, to)
    monkeypatch.setattr(takeout, "_sums", full)
    r = env.imp()
    assert (r["status"], r["copied"]) == ("stopped: The disk of this PC is full", 1) and env.tidy()
    monkeypatch.setattr(takeout, "_sums", real)
    assert env.imp()["copied"] == 1 and env.check()["safe"]


def test_no_drive_takes_it(env, monkeypatch):
    """A lighter copy alone must never be all that is left."""
    env.zip(("a.jpg", env.shot()))

    def no(*a):
        raise OSError(5, "no")
    monkeypatch.setattr(phone, "_place", no)
    r = env.imp()
    assert r["copied"] == 0 and len(r["skipped"]) == 1 and not env.library() and env.tidy()


def test_stop_and_go_on(env):
    env.zip(*((f"{n}.jpg", env.shot()) for n in "abcd"))
    stop = threading.Event()

    def progress(done, total, text):
        if text.startswith("Importing from Google Photos 3/"):
            stop.set()
    r = env.imp(progress=progress, cancel=stop)
    assert (r["status"], r["copied"]) == ("cancelled", 2) and env.tidy() and len(env.stored("F")) == 2
    r = env.imp()
    assert (r["status"], r["copied"], r["known"]) == ("ok", 2, 2) and len(env.library()) == len(env.stored("F")) == 4
    stop.set()
    c = env.check(cancel=stop)
    assert (c["status"], c["safe"]) == ("cancelled", False) and env.check()["safe"]


CRASH = """
    import os, shutil, sys
    shutil.which = lambda *a, **kw: None  # no ffmpeg
    from pathlib import Path
    from photovault.core import config, db, phone, takeout, lighter, marks
    from tests.test_takeout import Env
    e = Env(Path(sys.argv[1]))
    for module, name, fake in e.fakes():
        setattr(module, name, fake)
    import json
    e.s.phone_targets = json.loads(sys.argv[2])
    where = {"first drive": (phone, "_to_library", 1), "drive": (phone, "_place", 2), "library": (takeout, "_complete", 1)}[sys.argv[3]]
    real, n = getattr(*where[:2]), [0]
    def crash(*a, **kw):
        n[0] += 1
        if n[0] == where[2]:
            os._exit(7)
        return real(*a, **kw)
    setattr(where[0], where[1], crash)
    takeout.run(e.conn, e.s, [sys.argv[4]])
"""


@pytest.mark.parametrize("where", ["first drive", "drive", "library"])
def test_crash_in_the_middle(env, where):
    a, b = env.shot(date=None), env.shot()
    z = env.zip(("a.jpg", a), ("a.jpg" + SIDE, note()), ("b.jpg", b))
    p = subprocess.run([sys.executable, "-c", textwrap.dedent(CRASH), str(env.tmp), json.dumps(env.s.phone_targets), where, str(z)],
                       cwd=os.path.dirname(os.path.dirname(__file__)), capture_output=True, text=True,
                       env={**os.environ, "PHOTOVAULT_HOME": str(env.tmp / "app")})
    assert p.returncode == 7, p.stderr
    assert env.plan()["new"]["files"] == 2 and not env.check()["safe"]
    r = env.imp()
    assert (r["status"], r["copied"], r["skipped"]) == ("ok", 2, []) and env.tidy()
    assert sorted(env.kept("E").values()) == sorted(env.kept("F").values()) == sorted([a, b])
    rows = env.library()
    assert len(rows) == 2 and next(r for n, r in rows.items() if "a.jpg" in n)["date_taken"] == local(TAKEN)
    assert env.check()["safe"]


def test_check_notices_a_bad_original(env):
    a, b = env.shot(), env.shot()
    env.zip(("a.jpg", a), ("b.jpg", b))
    env.imp()
    top = env.tmp / "F" / "Mine" / "Phone" / "Google Photos" / "2026"
    st = os.stat(top / "a.jpg")
    (top / "a.jpg").write_bytes(a[:-9] + b"damaged!!")
    os.utime(top / "a.jpg", ns=(st.st_atime_ns, st.st_mtime_ns))
    os.remove(top / "b.jpg")
    c = env.check()
    assert not c["safe"] and {(os.path.basename(x["name"]), x["why"]) for x in c["missing"]} == \
           {("a.jpg", "the copy on a drive is damaged"), ("b.jpg", "only one external drive has it")}
    assert c["damaged"] == [str(top / "a.jpg")]
    assert env.imp()["brought"] == 2 and env.check()["safe"]
    assert read(top / "a_1.jpg") == a and read(top / "a.jpg") != a  # the damaged one is never overwritten


def test_check_looks_again_at_the_end(env, monkeypatch):
    env.zip(("a.jpg", env.shot()), ("b.jpg", env.shot()))
    env.imp()
    real, seen = takeout._prove, []

    def prove(*a):
        seen.append(real(*a))
        if len(seen) == 2:
            os.remove(seen[0].good["F"][0])
        return seen[-1]
    monkeypatch.setattr(takeout, "_prove", prove)
    c = env.check()
    assert not c["safe"] and (len(c["missing"]), len(c["proved"])) == (1, 1)


def test_backup_counts_while_the_library_has_the_photo(env, monkeypatch):
    a = env.shot()
    env.s.backup_target, env.s.backup_sources = str(env.tmp / "F" / "Backup"), [str(env.lib)]
    p = pathlib.Path(backup.dest_for(env.s, str(env.lib)), "a.jpg")
    p.parent.mkdir(parents=True)
    p.write_bytes(a)
    env.mine("a.jpg", a, on="E")
    lighten.index_originals(env.conn, str(env.tmp / "F"))
    env.zip(("a.jpg", a))
    assert env.check()["safe"]  # also if nobody had read the one in the library yet
    real = takeout._prove

    def prove(*x):
        r = real(*x)
        os.remove(env.lib / "a.jpg")
        return r
    monkeypatch.setattr(takeout, "_prove", prove)
    c = env.check()
    assert not c["safe"] and c["missing"][0]["why"] == "a copy on a drive went away while the others were checked"


def test_backup_archive_does_not_count(env):
    a = env.shot()
    env.s.backup_target = str(env.tmp / "F" / "Backup")
    p = env.tmp / "F" / "Backup" / backup.ARCHIVE / "a.jpg"
    p.parent.mkdir(parents=True)
    p.write_bytes(a)
    env.mine("a.jpg", a, on="E")
    env.conn.execute("INSERT INTO originals(volume, rel, path, size, mtime, hash) VALUES ('volume F', ?, ?, ?, ?, ?)",
                     (os.path.splitdrive(p)[1], str(p), len(a), p.stat().st_mtime, hashing.full_hash(str(p))))
    env.zip(("a.jpg", a))
    assert not env.check()["safe"]


@pytest.mark.parametrize("other", [False, True])
def test_only_in_the_backup_mirror(env, other):
    """The next backup would put it into the archive, so it does not count, but it can be brought to both drives."""
    a = env.shot()
    env.s.backup_target, env.s.backup_sources = str(env.tmp / "F" / "Backup"), [str(env.lib)]
    p = pathlib.Path(backup.dest_for(env.s, str(env.lib)), "a.jpg")
    p.parent.mkdir(parents=True)
    p.write_bytes(a)
    if other:  # the other drive has it in a folder of its own
        (env.tmp / "E" / "Old").mkdir()
        (env.tmp / "E" / "Old" / "a.jpg").write_bytes(a)
        lighten.index_originals(env.conn, str(env.tmp / "E"))
    lighten.index_originals(env.conn, str(env.tmp / "F"))
    env.zip(("a.jpg", a))
    assert env.imp()["known"] == 1
    c = env.check()
    assert not c["safe"] and env.imp(also=c["missing"])["brought"] == 1
    assert list(env.kept("F").values()) == [a] and len(env.kept("E")) == (not other) and read(p) == a and env.check()["safe"]


def test_deleted_from_the_library_stays_deleted(env):
    env.zip(("a.jpg", env.shot()))
    env.imp()
    row = next(iter(env.library().values()))
    os.remove(row["path"])
    scanner.scan(env.s, conn=env.conn)
    shutil.rmtree(env.tmp / "F" / "Mine" / "Phone")
    r = env.imp()
    assert (r["copied"], r["brought"]) == (0, 1) and not env.library()


def test_a_date_set_by_hand_stays(env):
    env.zip(("a.jpg", env.shot(date=None)), ("a.jpg" + SIDE, note()))
    env.imp()
    marks.set_date(env.conn, [next(iter(env.library().values()))["id"]], "2001-02-03 04:05:06")
    env.imp()
    assert next(iter(env.library().values()))["date_taken"] == "2001-02-03 04:05:06"


def test_the_user_goes_first(env, monkeypatch):
    env.zip(*((f"{n}.jpg", env.shot()) for n in "abc"))
    first, out, real = threading.Event(), {}, takeout._complete

    def slow(*a):
        told = real(*a)
        first.set()
        for _ in range(200):  # until the user waits
            if joblock.wanted():
                break
            threading.Event().wait(.02)
        return told
    monkeypatch.setattr(takeout, "_complete", slow)

    def job():
        conn = db.connect(env.tmp / "lib.db")
        out.update(takeout.run(conn, env.s, env.zips))
        conn.close()
    t = threading.Thread(target=job)
    t.start()
    assert first.wait(30)
    with joblock.hold(30):
        n = len(env.stored("F"))
        assert n < 3 and not env.staged()
        threading.Event().wait(.3)
        assert len(env.stored("F")) == n
    t.join(60)
    assert (out["status"], out["copied"]) == ("ok", 3) and env.tidy()
    with joblock.hold():  # the caller may have the lock already, like the server
        assert env.check()["safe"]


def test_bytes_only(env):
    """A head of a photo is enough for its camera data."""
    when, camera, *_ = dates.image_info(io.BytesIO(env.shot(size=(2000, 1500))[:takeout.HEAD]))
    assert when and camera == "Camera 1"


def test_the_drive_with_the_export_goes_away(env, monkeypatch):
    a = env.shot()
    env.mine("a.jpg", a)
    env.zip(("a.jpg", a), ("b.jpg", env.shot()))

    class Gone(io.BytesIO):
        def read(self, *a):
            raise OSError(22, "gone")
        seek = read
    real = takeout._Export.__init__

    def init(self, *args):
        real(self, *args)
        for z in self.zips:
            z.file.fp.close()
            z.file.fp = Gone()
    monkeypatch.setattr(takeout._Export, "__init__", init)
    with pytest.raises(RuntimeError, match="disconnected"):
        env.plan()
    for r in (env.imp(), env.check()):
        assert r["status"] == "stopped: The drive with the export was disconnected" and not r.get("safe") and not r.get("skipped")
