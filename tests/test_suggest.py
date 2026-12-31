"""Suggestions (best photo of a series, things not worth keeping) on generated pictures. No file may ever change."""
import hashlib
import itertools
import os
import random
import shutil
import struct
import threading

import pytest
from PIL import Image, ImageDraw, ImageFilter

from photovault.core import bestshot, db, junk, marks, scanner
from tests import test_core

env, write = test_core.env, test_core.write
_clock = itertools.count(1_600_000_000)


def scene(seed, size=(1000, 750), shift=0):
    """A picture with large shapes and fine lines. shift moves it a little, like the next photo of a series."""
    rnd = random.Random(seed)
    img = Image.frombytes("L", (8, 6), bytes(rnd.randrange(40, 215) for _ in range(48)))
    img = img.resize(size, Image.Resampling.BICUBIC).convert("RGB")
    draw = ImageDraw.Draw(img)
    for _ in range(150):
        x, y = rnd.randrange(size[0]), rnd.randrange(size[1])
        draw.line((x, y, x + rnd.randrange(-90, 90), y + rnd.randrange(-90, 90)), fill=(rnd.randrange(256),) * 3, width=2)
    return img.transform(size, Image.Transform.AFFINE, (1, 0, shift, 0, 1, 0)) if shift else img


def save(path, img, when=None, camera="Camera X"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    exif = Image.Exif()
    if when:
        exif.get_ifd(0x8769)[36867] = when
    if camera:
        exif[272] = camera
    img.save(path, quality=90, exif=exif)
    os.utime(path, (1, next(_clock)))  # flat pictures have the same size, so their times have to differ


def blur(img, radius):
    return img.filter(ImageFilter.GaussianBlur(radius))


def ids(conn):
    return {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM files")}


def kinds(found):
    return {g["kind"]: set(g["ids"]) for g in found}


def snapshot(*folders):
    out = {}
    for folder in folders:
        for dp, _, names in os.walk(folder):
            for n in names:
                p = os.path.join(dp, n)
                with open(p, "rb") as f:
                    out[p] = (hashlib.sha256(f.read()).hexdigest(), os.stat(p).st_mtime_ns)
    return out


def video(path, seconds, version=0):
    if version:
        body = bytes([1, 0, 0, 0]) + struct.pack(">QQIQ", 0, 0, 1000, int(seconds * 1000)) + b"\0" * 80
    else:
        body = bytes(4) + struct.pack(">IIII", 0, 0, 1000, int(seconds * 1000)) + b"\0" * 80
    mvhd = struct.pack(">I4s", 8 + len(body), b"mvhd") + body
    write(str(path), struct.pack(">I4s", 16, b"ftyp") + b"isom\0\0\0\0" + struct.pack(">I4s", 8 + len(mvhd), b"moov") + mvhd)


@pytest.fixture
def selfies(env):
    """Three of one scene within a few seconds, the second one is the sharp one."""
    s, conn, lib, org, tmp = env
    save(str(lib / "Cam" / "a1.jpg"), blur(scene(1), 4), "2023:05:01 10:00:00")
    save(str(lib / "Cam" / "a2.jpg"), scene(1, shift=6), "2023:05:01 10:00:04")
    save(str(lib / "Cam" / "a3.jpg"), blur(scene(1, shift=12), 2), "2023:05:01 10:00:09")
    return s, conn, lib


# ---------- best shot ----------
def test_series_and_best(selfies):
    s, conn, lib = selfies
    save(str(lib / "Cam" / "other.jpg"), scene(2), "2023:05:01 10:00:12")  # close in time, looks different
    save(str(lib / "Cam" / "b1.jpg"), scene(3), "2024:01:01 08:00:00")
    save(str(lib / "Cam" / "b2.jpg"), blur(scene(3), 3), "2024:01:01 08:00:30")
    scanner.scan(s, conn=conn)
    n = ids(conn)
    seen = []
    found = bestshot.find(conn, progress=lambda *a: seen.append(a))
    assert [g["ids"] for g in found] == [[n["b1.jpg"], n["b2.jpg"]], [n["a1.jpg"], n["a2.jpg"], n["a3.jpg"]]]
    assert [g["best"] for g in found] == [n["b1.jpg"], n["a2.jpg"]]
    assert set(found[1]["reasons"]) == set(found[1]["ids"])
    assert found[1]["reasons"][n["a2.jpg"]] == "Sharpest picture of 3"
    assert "less sharp" in found[1]["reasons"][n["a1.jpg"]]
    assert seen and all(len(a) == 3 for a in seen)


def test_far_apart_or_without_time_is_no_series(env):
    s, conn, lib, org, tmp = env
    save(str(lib / "Cam" / "a.jpg"), scene(1), "2023:05:01 10:00:00")
    save(str(lib / "Cam" / "b.jpg"), scene(1, shift=5), "2023:05:01 10:05:00")
    save(str(lib / "Chat" / "IMG-20230601-WA0001.jpg"), scene(4), camera=None)  # only the day is known
    save(str(lib / "Chat" / "IMG-20230601-WA0002.jpg"), scene(4, shift=5), camera=None)
    save(str(lib / "Chat" / "x.jpg"), scene(5), camera=None)  # no date at all
    save(str(lib / "Chat" / "y.jpg"), scene(5, shift=5), camera=None)
    scanner.scan(s, conn=conn)
    assert bestshot.find(conn) == []


def test_copies_and_edits_are_no_series(env):
    s, conn, lib, org, tmp = env
    a = lib / "Cam" / "IMG_1.jpg"
    save(str(a), scene(1), "2023:05:01 10:00:00")
    os.makedirs(lib / "Backup")
    shutil.copy(a, lib / "Backup" / "IMG_1.jpg")
    shutil.copy(a, lib / "Backup" / "renamed.jpg")
    save(str(lib / "Cam" / "IMG_1 (edited).jpg"), scene(1).point(lambda v: min(255, v + 20)), "2023:05:01 10:00:00")
    scanner.scan(s, conn=conn)
    assert bestshot.find(conn) == []

    save(str(lib / "Cam" / "IMG_2.jpg"), blur(scene(1, shift=5), 3), "2023:05:01 10:00:03")
    scanner.scan(s, conn=conn)
    (g,) = bestshot.find(conn)
    assert len(g["ids"]) == 2 and ids(conn)["IMG_2.jpg"] in g["ids"] and g["best"] != ids(conn)["IMG_2.jpg"]


def test_series_marks(selfies):
    s, conn, lib = selfies
    scanner.scan(s, conn=conn)
    n = ids(conn)
    marks.mark(conn, [n["a1.jpg"]], favorite=True)
    (g,) = bestshot.find(conn)
    assert g["best"] == n["a1.jpg"] and "favourite" in g["reasons"][n["a1.jpg"]]
    assert g["reasons"][n["a2.jpg"]] == "Compared with the suggested one: picture sharper"
    marks.mark(conn, [n["a2.jpg"]], hidden=True)
    (g,) = bestshot.find(conn)
    assert g["ids"] == [n["a1.jpg"], n["a3.jpg"]]


def test_dark_or_small_one_is_not_best(env):
    s, conn, lib, org, tmp = env
    save(str(lib / "Cam" / "dark.jpg"), scene(1).point(lambda v: v // 5), "2023:05:01 10:00:00")
    save(str(lib / "Cam" / "good.jpg"), scene(1, shift=4), "2023:05:01 10:00:02")
    save(str(lib / "Cam" / "tiny.jpg"), scene(1).resize((400, 300)), "2023:05:01 10:00:04")
    scanner.scan(s, conn=conn)
    (g,) = bestshot.find(conn)
    n = ids(conn)
    assert g["best"] == n["good.jpg"]
    assert "darker" in g["reasons"][n["dark.jpg"]] and "fewer pixels" in g["reasons"][n["tiny.jpg"]]


def test_sharpness_counts_on_faces(env):
    s, conn, lib, org, tmp = env
    box, px = (0.1, 0.1, 0.4, 0.5, 0.9), (100, 75, 400, 375)
    soft_face = scene(1)
    soft_face.paste(blur(soft_face, 4).crop(px), px)
    soft_rest = blur(scene(1), 2)
    soft_rest.paste(scene(1).crop(px), px)
    save(str(lib / "Cam" / "soft_face.jpg"), soft_face, "2023:05:01 10:00:00")
    save(str(lib / "Cam" / "sharp_face.jpg"), soft_rest, "2023:05:01 10:00:02")
    scanner.scan(s, conn=conn)
    n = ids(conn)
    assert bestshot.find(conn)[0]["best"] == n["soft_face.jpg"]
    faces = {r["path"]: [box] for r in conn.execute("SELECT path FROM files")}
    (g,) = bestshot.find(conn, faces=faces)
    assert g["best"] == n["sharp_face.jpg"] and g["reasons"][g["best"]] == "Sharpest faces of 2"
    assert bestshot.find(conn)[0]["best"] == n["soft_face.jpg"]  # what is remembered about faces isn't used without them


def test_second_run_opens_nothing(selfies, monkeypatch):
    s, conn, lib = selfies
    save(str(lib / "Cam" / "alone.jpg"), scene(7), "2020:01:01 10:00:00")
    save(str(lib / "Cam" / "flat.jpg"), blur(scene(8), 12), "2020:02:01 10:00:00")
    scanner.scan(s, conn=conn)
    opened = []
    grey, dhash = bestshot._grey, bestshot.hashing.dhash
    monkeypatch.setattr(bestshot, "_grey", lambda p: opened.append(p) or grey(p))
    monkeypatch.setattr(bestshot.hashing, "dhash", lambda p: opened.append(p) or dhash(p))
    first = bestshot.find(conn)
    assert opened and not any(p.endswith(("alone.jpg", "flat.jpg")) for p in opened)  # no neighbour in time
    junk_first = junk.find(conn)
    opened.clear()
    assert bestshot.find(conn) == first and junk.find(conn) == junk_first
    assert opened == []


def test_cancel(selfies):
    s, conn, lib = selfies
    scanner.scan(s, conn=conn)
    stop = threading.Event()
    stop.set()
    for find in (bestshot.find, junk.find):
        with pytest.raises(InterruptedError):
            find(conn, cancel=stop)
    stop.clear()
    with pytest.raises(InterruptedError):  # stopped on the way
        bestshot.find(conn, progress=lambda *a: stop.set(), cancel=stop)
    assert len(bestshot.find(conn)) == 1


# ---------- things not worth keeping ----------
@pytest.fixture
def mess(env):
    s, conn, lib, org, tmp = env
    cam = lib / "Cam"
    save(str(cam / "good.jpg"), scene(1), "2023:05:01 10:00:00")
    portrait = blur(scene(2), 8)
    portrait.paste(scene(2).crop((300, 200, 700, 600)), (300, 200))  # sharp in the middle, soft background
    save(str(cam / "portrait.jpg"), portrait, "2023:05:02 10:00:00")
    save(str(cam / "blurry.jpg"), blur(scene(3), 8), "2023:05:03 10:00:00")
    save(str(cam / "black.jpg"), Image.new("RGB", (1000, 750), (6, 5, 7)), "2023:05:04 10:00:00")
    save(str(cam / "white.jpg"), Image.new("RGB", (1000, 750), (252, 252, 252)), "2023:05:05 10:00:00")
    night = Image.new("RGB", (1000, 750), (4, 4, 8))
    ImageDraw.Draw(night).ellipse((450, 300, 550, 400), fill=(240, 240, 220))
    save(str(cam / "moon.jpg"), night, "2023:05:06 10:00:00")
    fog = Image.linear_gradient("L").resize((1000, 750)).point(lambda v: 150 + v // 6).convert("RGB")
    save(str(cam / "fog.jpg"), fog, "2023:05:07 10:00:00")  # no edges anywhere, but that doesn't make it blurry
    Image.new("RGBA", (1000, 750), (0, 0, 0, 0)).save(cam / "seethrough.png")
    save(str(cam / "Screenshot_20230508-101010.jpg"), scene(4), camera=None)
    save(str(lib / "Screenshots" / "photo.jpg"), scene(5), "2023:05:09 10:00:00")  # has a camera, so it is a photo
    save(str(lib / "Chat" / "IMG-20230510-WA0001.jpg"), scene(6), camera=None)
    save(str(lib / "Chat" / "Sent" / "x.jpg"), scene(7), camera=None)
    save(str(cam / "paper.jpg"), scene(8), "2023:05:11 10:00:00")
    video(cam / "short.mp4", 1.2)
    video(cam / "short64.mov", 0.8, version=1)
    video(cam / "long.mp4", 12)
    video(cam / "good.mp4", 1.5)  # moving part of good.jpg
    write(str(cam / "broken.mp4"), b"\0\0\0\1moov")
    write(str(cam / "broken.jpg"), b"not a picture")
    scanner.scan(s, conn=conn)
    return s, conn, lib


def expected(n):
    return {"screenshots": {n["Screenshot_20230508-101010.jpg"]}, "documents": {n["paper.jpg"]},
            "forwarded": {n["IMG-20230510-WA0001.jpg"], n["x.jpg"]}, "blank": {n["black.jpg"], n["white.jpg"]},
            "blurry": {n["blurry.jpg"]}, "short_videos": {n["short.mp4"], n["short64.mov"]}}


def test_junk_kinds(mess):
    s, conn, lib = mess
    n = ids(conn)
    tags = {str(lib / "Cam" / "paper.jpg"): {"Receipt"}, str(lib / "Cam" / "good.jpg"): {"beach"}}
    found = junk.find(conn, tags)
    assert kinds(found) == expected(n)
    assert all(set(g) == {"kind", "title", "why", "ids"} and g["title"] and g["why"] for g in found)
    every = [i for g in found for i in g["ids"]]
    assert len(every) == len(set(every))
    assert "documents" not in kinds(junk.find(conn))


def test_junk_leaves_out_what_was_looked_after(mess):
    s, conn, lib = mess
    n = ids(conn)
    marks.mark(conn, [n["blurry.jpg"]], favorite=True)
    marks.mark(conn, [n["black.jpg"]], hidden=True)
    marks.set_date(conn, [n["x.jpg"]], "2020-01-01")
    marks.set_caption(conn, n["white.jpg"], "Our dog")
    found = kinds(junk.find(conn))
    assert found == {"screenshots": {n["Screenshot_20230508-101010.jpg"]}, "forwarded": {n["IMG-20230510-WA0001.jpg"]},
                     "short_videos": {n["short.mp4"], n["short64.mov"]}}


def test_keep_persists(mess):
    s, conn, lib = mess
    n = ids(conn)
    junk.keep(conn, [n["blurry.jpg"], n["short.mp4"]])
    junk.keep(conn, [n["blurry.jpg"]])
    with pytest.raises(LookupError):
        junk.keep(conn, [999999])
    os.rename(lib / "Cam" / "blurry.jpg", lib / "Cam" / "renamed.jpg")
    other = db.connect(lib.parent / "lib.db")
    scanner.scan(s, conn=other)
    found = kinds(junk.find(other))
    other.close()
    assert "blurry" not in found and found["short_videos"] == {n["short64.mov"]}


def test_no_file_changes(mess):
    s, conn, lib = mess
    for i in range(4):
        save(str(lib / "Cam" / f"s{i}.jpg"), blur(scene(9, shift=i * 4), i), f"2023:06:01 10:00:0{i}")
    scanner.scan(s, conn=conn)
    before = snapshot(lib)
    (g,) = bestshot.find(conn)
    junk.keep(conn, junk.find(conn)[0]["ids"])
    assert len(g["ids"]) == 4 and len(before) > 20
    assert snapshot(lib) == before
