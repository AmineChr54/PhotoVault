"""Photo edits, on generated pictures only."""
import errno
import io
import json
import os
import threading

import pytest
from PIL import ExifTags, Image, ImageCms, ImageDraw

from photovault.core import config, db, edits, marks, scanner

RED, GREEN, BLUE, WHITE = (220, 30, 30), (30, 200, 30), (30, 30, 220), (240, 240, 240)
MTIME = 1_600_000_000.12
DATE = "2019:07:01 10:20:30"


@pytest.fixture
def env(tmp_path):
    lib = tmp_path / "Library"
    lib.mkdir()
    s = config.Settings(library_roots=[str(lib)], organized_root=str(tmp_path / "Photos"),
                        quarantine_dir=str(tmp_path / "_Q"), backup_sources=[], backup_target="")
    conn = db.connect(tmp_path / "lib.db")
    yield s, conn, lib
    conn.close()


def quarters(w=80, h=60, mode="RGB"):
    """Red top left, green top right, blue bottom left, white bottom right."""
    img = Image.new("RGB", (w, h), WHITE)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, w // 2 - 1, h // 2 - 1), fill=RED)
    d.rectangle((w // 2, 0, w, h // 2 - 1), fill=GREEN)
    d.rectangle((0, h // 2, w // 2 - 1, h), fill=BLUE)
    return img.convert(mode)


def corners(img):
    """Which colour is where: top left, top right, bottom left, bottom right."""
    img = img.convert("RGB")
    w, h = img.size
    names = {"R": RED, "G": GREEN, "B": BLUE, "W": WHITE}
    return "".join(min(names, key=lambda n: sum(abs(a - b) for a, b in zip(names[n], img.getpixel(p))))
                   for p in ((w // 4, h // 4), (w * 3 // 4, h // 4), (w // 4, h * 3 // 4), (w * 3 // 4, h * 3 // 4)))


def add(env, name, img=None, data=None, **kw):
    """Put a file into the library and return (path, id)."""
    s, conn, lib = env
    p = str(lib / name)
    if data is None:
        (img or quarters()).save(p, **kw)
    else:
        with open(p, "wb") as f:
            f.write(data)
    os.utime(p, (MTIME, MTIME))
    scanner.index_paths([p], s, conn)
    conn.commit()
    return p, conn.execute("SELECT id FROM files WHERE path=?", (p,)).fetchone()[0]


def row(env, path):
    return env[1].execute("SELECT * FROM files WHERE path=?", (path,)).fetchone()


def exif(orientation=None):
    e = Image.Exif()
    e[271], e[272] = "Maker", "Camera 1"
    if orientation:
        e[274] = orientation
    e.get_ifd(0x8769).update({36867: DATE, 36868: DATE, 0xA002: 80, 0xA003: 60, 0x927C: b"maker data"})
    e.get_ifd(0x8825).update({1: "N", 2: (36.0, 48.0, 0.0), 3: "E", 4: (10.0, 10.0, 0.0)})
    return e


def only(env):
    return sorted(os.listdir(env[2]))


# ---------- the edit ----------
@pytest.mark.parametrize("bad", [
    None, [], {"blur": 1}, {"rotate": 45}, {"rotate": True}, {"rotate": "90"}, {"rotate": 360}, {"flip": 1},
    {"straighten": 46}, {"straighten": float("nan")}, {"light": float("inf")}, {"light": 101}, {"contrast": -101},
    {"warmth": "1"}, {"colour": None}, {"colour": 10 ** 400}, {"crop": [0, 0, 1]}, {"crop": "abcd"},
    {"crop": [0, 0, 0, 1]}, {"crop": [0, 0, 1, -0.0]}, {"crop": [0.5, 0, 0.6, 1]}, {"crop": [-0.1, 0, 1, 1]},
    {"crop": [0, 0, float("nan"), 1]}, {"crop": [1, 0, 1e-7, 1]}])
def test_check_refuses(bad):
    with pytest.raises(ValueError) as e:
        edits.check(bad)
    assert str(e.value)[0].isupper()


def test_check_normalises():
    assert edits.check({}) == edits.NEUTRAL == edits.check({"crop": None})
    e = edits.check({"rotate": 90.0, "light": 5, "crop": (0.2, 0, 0.8000001, 1)})
    assert e["rotate"] == 90 and isinstance(e["rotate"], int) and e["crop"][0] + e["crop"][2] <= 1
    assert edits.check(json.loads(json.dumps(e))) == e
    edits.check({})["crop"][0] = 5
    assert edits.NEUTRAL["crop"] == [0, 0, 1, 1]


# ---------- geometry ----------
@pytest.mark.parametrize("edit,want,size", [
    ({}, "RGBW", (80, 60)), ({"rotate": 90}, "BRWG", (60, 80)), ({"rotate": 180}, "WBGR", (80, 60)),
    ({"rotate": 270}, "GWRB", (60, 80)), ({"flip": True}, "GRWB", (80, 60)),
    ({"rotate": 90, "flip": True}, "RBGW", (60, 80))])
def test_rotate_and_flip(edit, want, size):
    img = quarters()
    before = img.tobytes()
    out = edits.apply(img, edit)
    assert (corners(out), out.size) == (want, size)
    assert img.tobytes() == before and out is not img


def test_crop_by_pixel():
    img = Image.new("RGB", (100, 50))
    img.putdata([(x, y, 0) for y in range(50) for x in range(100)])
    out = edits.apply(img, {"crop": [0.1, 0.2, 0.5, 0.4]})
    assert out.size == (50, 20) and out.getpixel((0, 0)) == (10, 10, 0) and out.getpixel((49, 19)) == (59, 29, 0)
    out = edits.apply(img, {"rotate": 90, "crop": [0, 0, 0.5, 0.5]})  # the crop is meant for the turned picture
    assert out.size == (25, 50) and out.getpixel((0, 0)) == (0, 49, 0)
    assert edits.apply(img, {"crop": [0.999, 0.999, 0.001, 0.001]}).size == (1, 1)


@pytest.mark.parametrize("size", [(200, 150), (150, 200), (300, 60), (101, 101), (3, 2), (1, 1)])
@pytest.mark.parametrize("angle", [-45, -30, -7.5, -0.1, 0.1, 3, 12, 44.9, 45])
def test_straighten_has_no_empty_corners(size, angle):
    out = edits.apply(Image.new("RGB", size, (255, 255, 255)), {"straighten": angle})
    assert out.size == edits.inner_size(*size, angle)
    assert out.getextrema() == ((255, 255),) * 3
    assert out.width <= max(size) and out.height <= max(size)


def test_straighten_turns_clockwise_about_the_middle():
    img = Image.new("L", (201, 201))
    ImageDraw.Draw(img).rectangle((100, 0, 100, 100), fill=255)  # a line from the middle to the top
    out = edits.apply(img, {"straighten": 20})
    cx, cy = (out.width - 1) / 2, (out.height - 1) / 2
    y = round(cy - 50)
    line = [out.getpixel((x, y)) for x in range(out.width)]
    assert abs(line.index(max(line)) - (cx + 50 * 0.36397)) <= 1  # tan 20 degrees, to the right
    w, h = edits.inner_size(4000, 3000, 5)
    assert w * h > 0.83 * 12e6 and edits.inner_size(4000, 3000, -5) == (w, h)


# ---------- tones ----------
def test_tone_formulas():
    e = edits.check({"light": 50, "contrast": 40, "warmth": 60})
    for table, gain in zip(edits.curves(e), (1.12, 0.94, 0.88)):
        for i in (0, 1, 60, 128, 200, 255):
            v = min(1, i / 255 * gain) ** (2 ** -0.5)
            v = min(1, max(0, (v - 0.5) * 1.2 + 0.5))
            assert table[i] == int(v * 255 + 0.5)
        assert table == sorted(table)
    assert edits.curves(edits.NEUTRAL) == [list(range(256))] * 3
    ramp = Image.new("RGB", (3, 1))
    ramp.putdata([(60, 128, 200), (0, 0, 0), (255, 255, 255)])
    curves = edits.curves(e)
    assert edits.apply(ramp, e).getpixel((0, 0)) == (curves[0][60], curves[1][128], curves[2][200])
    grey = edits.apply(ramp, {"colour": -100})
    want = 0.213 * 60 + 0.715 * 128 + 0.072 * 200
    assert all(abs(v - want) <= 1 for v in grey.getpixel((0, 0)))
    assert edits.apply(ramp, {"colour": 100}).getpixel((2, 0)) == (255, 255, 255)
    assert edits.apply(ramp, {}).tobytes() == ramp.tobytes()


def test_tone_directions():
    img = Image.new("RGB", (4, 4), (110, 120, 130))
    px = lambda **e: edits.apply(img, e).getpixel((0, 0))  # noqa: E731
    assert px(light=50)[1] > 120 > px(light=-50)[1]
    assert px(warmth=50)[0] > 110 and px(warmth=50)[2] < 130 and px(warmth=-50)[0] < 110 and px(warmth=-50)[2] > 130
    assert px(colour=50)[2] - px(colour=50)[0] > 20 > px(colour=-50)[2] - px(colour=-50)[0]
    assert px(contrast=50)[0] < 110


def test_auto():
    ramp = Image.linear_gradient("L").resize((200, 200))
    good = Image.merge("RGB", (ramp, ramp, ramp))
    e = edits.auto(good)
    assert all(abs(e[k]) <= 3 for k in edits.TONES) and e["crop"] == [0, 0, 1, 1]
    assert edits.auto(Image.new("RGB", (50, 50), (9, 9, 9))) == edits.NEUTRAL
    assert edits.auto(Image.new("RGBA", (50, 50), (9, 9, 9, 0))) == edits.NEUTRAL
    dark = edits.auto(good.point(lambda v: int(v * 0.35)))
    assert 5 < dark["light"] <= 40 and dark["contrast"] > 5
    assert edits.auto(good.point(lambda v: 160 + v * 95 // 255))["light"] < 0
    blueish = edits.auto(Image.merge("RGB", (ramp.point(lambda v: int(v * 0.85)), ramp, ramp)))
    assert 0 < blueish["warmth"] <= 25
    assert edits.auto(Image.merge("RGB", (ramp, ramp, ramp.point(lambda v: int(v * 0.85)))))["warmth"] < 0


# ---------- kinds of pictures ----------
EVERYTHING = {"rotate": 90, "straighten": 5, "crop": [0.1, 0.1, 0.8, 0.8], "light": 10, "contrast": 10, "warmth": 10,
              "colour": 10}


@pytest.mark.parametrize("mode", ["1", "L", "LA", "P", "PA", "RGB", "RGBA", "RGBa", "La", "CMYK", "YCbCr", "HSV", "LAB",
                                  "I", "F", "I;16", "I;16B", "RGBX"])
@pytest.mark.parametrize("edit", [{}, EVERYTHING, {"colour": 50}, {"straighten": 3}])
def test_every_mode(mode, edit):
    img = Image.new(mode, (40, 30))
    out = edits.apply(img, edit)
    assert out.mode in ("L", "LA", "RGB", "RGBA") and ("A" in out.mode) == (mode in ("LA", "PA", "RGBA", "RGBa", "La"))
    assert edits.auto(img) == edits.NEUTRAL and img.mode == mode


def test_alpha_and_16_bit_values():
    img = quarters(mode="RGBA")
    img.paste((0, 0, 0, 0), (0, 0, 40, 60))
    out = edits.apply(img, {"flip": True, "light": 30, "straighten": 2})
    assert out.getpixel((out.width - 5, 30))[3] == 0 and out.getpixel((5, 30))[3] == 255
    out = edits.apply(Image.new("I;16", (4, 4), 32768), {})
    assert out.mode == "L" and abs(out.getpixel((0, 0)) - 128) <= 1
    pal = quarters().quantize(8)
    pal.info["transparency"] = pal.getpixel((0, 0))
    assert edits.apply(pal, {}).getpixel((0, 0))[3] == 0


# ---------- saving ----------
def test_original_stays_and_details_are_kept(env):
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    src, i = add(env, "IMG_1234.JPG", exif=exif(), icc_profile=icc, quality=90)
    with open(src, "rb") as f:
        before = f.read()
    st = os.stat(src)
    out = edits.save_copy(env[1], env[0], i, {"rotate": 90, "light": 10})
    with open(src, "rb") as f:
        assert f.read() == before
    assert os.stat(src).st_mtime_ns == st.st_mtime_ns
    assert os.path.basename(out) == "IMG_1234 (edited).JPG" and os.stat(out).st_mtime_ns == st.st_mtime_ns
    with Image.open(out) as img:
        e = img.getexif()
        sub, gps = e.get_ifd(0x8769), e.get_ifd(0x8825)
        assert img.format == "JPEG" and img.size == (60, 80) and corners(img) == "BRWG"
        assert img.info["icc_profile"] == icc and img.layer[0][1:3] == (1, 1)  # 4:4:4
        assert (e[271], e[272], e[274], sub[36867]) == ("Maker", "Camera 1", 1, DATE)
        assert (sub[0xA002], sub[0xA003], sub[0x927C]) == (60, 80, b"maker data")
        assert gps[1] == "N" and gps[2] == (36.0, 48.0, 0.0) and not e.get_ifd(ExifTags.IFD.IFD1)
    a, b = row(env, src), row(env, out)
    assert (a["date_taken"], a["date_src"], a["camera"]) == (b["date_taken"], b["date_src"], b["camera"])
    assert b["date_taken"] == "2019-07-01 10:20:30" and (b["width"], b["height"]) == (60, 80)
    op = env[1].execute("SELECT * FROM ops").fetchall()
    assert len(op) == 1 and op[0]["kind"] == "edit" and not op[0]["undoable"]
    assert not env[1].in_transaction


def test_old_thumbnail_is_dropped(env):
    thumb = io.BytesIO()
    Image.new("RGB", (16, 12)).save(thumb, "JPEG")
    thumb = thumb.getvalue()
    tiff = (b"II*\0\x08\0\0\0" + b"\x01\0" + b"\x12\x01\x03\0\x01\0\0\0\x01\0\0\0" + (26).to_bytes(4, "little")
            + b"\x02\0" + b"\x01\x02\x04\0\x01\0\0\0" + (56).to_bytes(4, "little")
            + b"\x02\x02\x04\0\x01\0\0\0" + len(thumb).to_bytes(4, "little") + b"\0\0\0\0" + thumb)
    src, i = add(env, "a.jpg", exif=b"Exif\0\0" + tiff)
    with Image.open(src) as img:
        assert img.getexif().get_ifd(ExifTags.IFD.IFD1)[0x202] == len(thumb)
    out = edits.save_copy(env[1], env[0], i, {"light": 5})
    with Image.open(out) as img:
        assert not img.getexif().get_ifd(ExifTags.IFD.IFD1) and img.getexif().get(274, 1) == 1
    with open(out, "rb") as f:
        assert thumb not in f.read()


@pytest.mark.parametrize("n", range(1, 9))
def test_all_orientations(env, n):
    T = Image.Transpose
    stored = {1: None, 2: T.FLIP_LEFT_RIGHT, 3: T.ROTATE_180, 4: T.FLIP_TOP_BOTTOM, 5: T.TRANSPOSE, 6: T.ROTATE_90,
              7: T.TRANSVERSE, 8: T.ROTATE_270}[n]
    img = quarters() if stored is None else quarters().transpose(stored)
    src, i = add(env, "a.jpg", img, exif=exif(n), quality=95)
    for edit, want, size in (({}, "RGBW", (80, 60)), ({"rotate": 90}, "BRWG", (60, 80))):
        with Image.open(edits.save_copy(env[1], env[0], i, edit)) as out:
            assert (corners(out), out.size, out.getexif()[274]) == (want, size, 1)


def test_names_never_clash(env):
    s, conn, lib = env
    src, i = add(env, "a.jpg")
    (lib / "a (edited).jpg").write_bytes(b"something else")
    two = edits.save_copy(conn, s, i, {"rotate": 90})
    assert os.path.basename(two) == "a (edited 2).jpg"
    three = edits.save_copy(conn, s, row(env, two)["id"], {"rotate": 90})  # a copy of a copy
    assert os.path.basename(three) == "a (edited 3).jpg"
    assert (lib / "a (edited).jpg").read_bytes() == b"something else"


@pytest.mark.skipif(os.name != "nt", reason="os.rename only refuses to overwrite on Windows")
def test_name_taken_at_the_last_moment(env, monkeypatch):
    s, conn, lib = env
    src, i = add(env, "a.jpg")
    (lib / "a (edited).jpg").write_bytes(b"just appeared")
    monkeypatch.setattr(edits.os.path, "lexists", lambda p: False)
    assert edits.save_copy(conn, s, i, {}).endswith("a (edited 2).jpg")
    assert (lib / "a (edited).jpg").read_bytes() == b"just appeared"


def test_several_at_once(env, tmp_path):
    s, conn, lib = env
    src, i = add(env, "a.jpg")
    done, errors = [], []

    def work(n):
        c = db.connect(tmp_path / "lib.db")
        try:
            done.append(edits.save_copy(c, s, i, {"light": n * 10}))
        except Exception as e:
            errors.append(e)
        finally:
            c.close()
    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and len(set(done)) == 6 and len(only(env)) == 7
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 7


@pytest.mark.parametrize("round_", range(5))
def test_the_same_edit_twice_at_once_keeps_both_hidden(env, tmp_path, round_):
    s, conn, lib = env
    src, i = add(env, "a.jpg")
    marks.mark(conn, [i], hidden=True)
    done, errors, start = [], [], threading.Barrier(4)

    def work():
        c = db.connect(tmp_path / "lib.db")
        try:
            start.wait()
            done.append(edits.save_copy(c, s, i, {"light": 20}))
        except Exception as e:
            errors.append(e)
        finally:
            c.close()
    threads = [threading.Thread(target=work) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and len(set(done)) == 4
    assert conn.execute(f"SELECT COUNT(*) FROM files WHERE {marks.HIDDEN}").fetchone()[0] == 5
    assert conn.execute(f"SELECT COUNT(DISTINCT {marks.KEY}) FROM files").fetchone()[0] == 5


def test_a_key_taken_by_another_window_is_never_removed(env, monkeypatch):
    s, conn, lib = env
    src, i = add(env, "a.jpg")
    marks.mark(conn, [i], hidden=True)
    monkeypatch.setattr(edits, "_to_final_name", lambda *a: (_ for _ in ()).throw(OSError("no")))
    taken = []

    class Between:  # another window takes the first key between the check and the insert
        def execute(self, sql, args=()):
            if sql.startswith("INSERT OR IGNORE") and not taken:
                taken.append(args[0])
                conn.execute("INSERT INTO marks(key, favorite) VALUES (?, 1)", (args[0],))
            return conn.execute(sql, args)

        def __getattr__(self, name):
            return getattr(conn, name)
    with pytest.raises(OSError):
        edits.save_copy(Between(), s, i, {"light": 20})
    assert conn.execute("SELECT favorite FROM marks WHERE key=?", (taken[0],)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM marks").fetchone()[0] == 2 and only(env) == ["a.jpg"]


@pytest.mark.parametrize("times,saved", [(2, True), (99, False)])
def test_file_held_open_by_another_program(env, monkeypatch, times, saved):
    s, conn, lib = env
    src, i = add(env, "a.jpg")
    left, rename = [times], os.rename

    def held(a, b):
        left[0] -= 1
        if left[0] >= 0:
            raise PermissionError(errno.EACCES, "in use", a, 32)
        rename(a, b)
    monkeypatch.setattr(edits.os, "rename", held)
    monkeypatch.setattr(edits.time, "sleep", lambda s: None)
    if saved:
        assert os.path.isfile(edits.save_copy(conn, s, i, {"light": 5}))
    else:
        with pytest.raises(OSError, match="Another program"):
            edits.save_copy(conn, s, i, {"light": 5})
    assert len(only(env)) == 1 + saved


def test_copies_of_an_undated_photo_stay_undated(env):
    s, conn, lib = env
    os.makedirs(lib, exist_ok=True)
    quarters().save(lib / "x.jpg")
    os.utime(lib / "x.jpg", (MTIME, MTIME))
    scanner.scan(s, conn=conn)
    i = conn.execute("SELECT id FROM files").fetchone()[0]
    for _ in range(6):
        edits.save_copy(conn, s, i, {"light": 5})
    assert {r[0] for r in conn.execute("SELECT date_src FROM files")} == {"mtime"}


@pytest.mark.parametrize("error,text", [
    (OSError(errno.ENOSPC, "No space left"), "disk is full"), (PermissionError(errno.EACCES, "denied"), "written to"),
    (OSError(errno.EIO, "I/O error"), "could not be saved")])
@pytest.mark.parametrize("step", ["fsync", "rename"])
def test_failed_write_leaves_nothing(env, monkeypatch, error, text, step):
    s, conn, lib = env
    src, i = add(env, "a.jpg")
    marks.mark(conn, [i], hidden=True)

    def fail(*a):
        raise error
    monkeypatch.setattr(edits.os, step, fail)
    with pytest.raises(OSError, match=text):
        edits.save_copy(conn, s, i, {"light": 5})
    assert only(env) == ["a.jpg"]
    assert conn.execute("SELECT COUNT(*) FROM marks").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM ops").fetchone()[0] == 0


def test_damaged_write_is_noticed(env, monkeypatch):
    src, i = add(env, "a.jpg")

    def damage(fd):
        os.lseek(fd, 100, os.SEEK_SET)
        os.write(fd, b"XXXX")
    monkeypatch.setattr(edits.os, "fsync", damage)
    with pytest.raises(OSError, match="differs"):
        edits.save_copy(env[1], env[0], i, {})
    assert only(env) == ["a.jpg"]


def test_refusals(env):
    s, conn, lib = env
    frames = [Image.new("RGB", (20, 20), c) for c in (RED, BLUE)]
    buf = io.BytesIO()
    quarters(800, 600).save(buf, "JPEG")
    cases = [("clip.mp4", {"data": b"x" * 50}, "videos"), ("a.heic", {"data": b"x" * 50}, "HEIC"),
             ("raw.dng", {"data": b"x" * 50}, "Raw"), ("cut.jpg", {"data": buf.getvalue()[:3000]}, "damaged"),
             ("a.gif", {"img": frames[0], "save_all": True, "append_images": frames[1:]}, "Animated"),
             ("a.png", {"img": frames[0], "save_all": True, "append_images": frames[1:]}, "Animated"),
             ("a.tif", {"img": frames[0], "save_all": True, "append_images": frames[1:]}, "several pages")]
    for name, kw, text in cases:
        src, i = add(env, name, **kw)
        with pytest.raises(ValueError, match=text):
            edits.save_copy(conn, s, i, {})
    src, i = add(env, "gone.jpg")
    os.remove(src)
    with pytest.raises(LookupError, match="original"):
        edits.save_copy(conn, s, i, {})
    with pytest.raises(LookupError):
        edits.save_copy(conn, s, 999, {})
    with pytest.raises(ValueError, match="empty"):
        edits.save_copy(conn, s, i, {"crop": [0, 0, 0, 0]})
    assert only(env) == sorted(c[0] for c in cases)


def test_file_kinds(env):
    s, conn, lib = env
    see_through = quarters(mode="RGBA")
    see_through.paste((0, 0, 0, 0), (0, 0, 10, 10))
    for name, img, want, mode in (
            ("a.png", quarters(), "a (edited).png", "RGB"), ("b.png", see_through, "b (edited).png", "RGBA"),
            ("c.webp", quarters(), "c (edited).jpg", "RGB"), ("d.webp", see_through, "d (edited).png", "RGBA"),
            ("e.bmp", quarters(), "e (edited).jpg", "RGB"), ("f.tif", quarters(mode="CMYK"), "f (edited).jpg", "RGB"),
            ("g.gif", quarters(), "g (edited).jpg", "RGB"), ("h.jpeg", quarters(mode="CMYK"), "h (edited).jpeg", "RGB"),
            ("i.jpg", quarters(mode="L"), "i (edited).jpg", "L"),
            ("j.png", Image.new("I;16", (80, 60), 30000), "j (edited).png", "L")):
        src, i = add(env, name, img)
        out = edits.save_copy(conn, s, i, {"rotate": 180})
        assert os.path.basename(out) == want
        with Image.open(out) as o:
            assert (o.mode, o.size, o.format) == (mode, (80, 60), "PNG" if want.endswith("png") else "JPEG")
            if mode != "L":
                assert corners(o) == "WBGR"


def test_exif_of_png_and_tiff(env):
    for name in ("a.png", "a.tif", "a.webp"):
        e = exif(6)
        if name == "a.tif":  # Pillow only writes these into a TIFF if they are normal tags
            e[0x8769], e[0x8825] = dict(e.get_ifd(0x8769)), dict(e.get_ifd(0x8825))
        src, i = add(env, name, exif=e)
        with Image.open(edits.save_copy(env[1], env[0], i, {})) as img:
            e = img.getexif()
            assert (e[272], e[274], e.get_ifd(0x8769)[36867]) == ("Camera 1", 1, DATE)
            assert e.get_ifd(0x8825)[1] == "N" and img.size == (60, 80) and 273 not in e


def test_too_much_camera_data_keeps_the_date():
    e = exif()
    e.get_ifd(0x8769)[0x927C] = b"x" * 65000
    e.get_ifd(0x8769)[0x9286] = b"y" * 400
    data = edits._exif(e, (80, 60), 65000)
    back = Image.Exif()
    back.load(data)
    assert 0 < len(data) < 1000 and back.get_ifd(0x8769)[36867] == DATE and back.get_ifd(0x8825)[1] == "N"


def test_grey_and_print_profiles_do_not_stick_to_rgb(env):
    grey = bytearray(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    grey[16:20] = b"GRAY"  # not a working profile, so it also covers the way back to a plain conversion
    src, i = add(env, "a.jpg", quarters(mode="L"), icc_profile=bytes(grey))
    with Image.open(edits.save_copy(env[1], env[0], i, {"rotate": 90})) as img:
        assert img.mode == "L" and img.info["icc_profile"] == bytes(grey)
    with Image.open(edits.save_copy(env[1], env[0], i, {"warmth": 50})) as img:
        assert img.mode == "RGB" and "icc_profile" not in img.info


def test_motion_photo_and_second_picture(env):
    buf = io.BytesIO()
    quarters().save(buf, "JPEG", exif=exif())
    video = b"\0\0\0\x18ftypmp42" + b"v" * 5000
    src, i = add(env, "PXL_20240501_101500123.MP.jpg", data=buf.getvalue() + video)
    out = edits.save_copy(env[1], env[0], i, {})
    assert os.path.basename(out) == "PXL_20240501_101500123.MP (edited).jpg"
    with open(out, "rb") as f:
        assert b"ftypmp42" not in f.read()
    src, i = add(env, "two.jpg", format="MPO", save_all=True, append_images=[Image.new("RGB", (80, 60))])
    with Image.open(src) as img:
        assert img.format == "MPO"
    with Image.open(edits.save_copy(env[1], env[0], i, {})) as img:
        assert img.format == "JPEG" and corners(img) == "RGBW"


# ---------- marks ----------
def test_corrected_date_and_hidden_carry_over_but_not_favourite(env):
    s, conn, lib = env
    src, i = add(env, "a.jpg", exif=exif())
    marks.set_date(conn, [i], "2001-02-03 04:05:06")
    marks.mark(conn, [i], hidden=True, favorite=True)
    out = edits.save_copy(conn, s, i, {"rotate": 90})
    scanner.scan(s, conn=conn)  # and it stays that way
    r = row(env, out)
    assert (r["date_taken"], r["date_src"]) == ("2001-02-03 04:05:06", "manual")
    hidden = [x["path"] for x in conn.execute(f"SELECT path FROM files WHERE {marks.HIDDEN}")]
    assert sorted(hidden) == sorted([src, out])
    fav = conn.execute(f"SELECT path FROM files WHERE {marks.KEY} IN (SELECT key FROM marks WHERE favorite=1)").fetchall()
    assert [x["path"] for x in fav] == [src]
    with Image.open(out) as img:
        assert img.getexif().get_ifd(0x8769)[36867] == DATE  # the camera's own date is not rewritten


def test_same_edit_twice_has_its_own_marks(env):
    s, conn, lib = env
    src, i = add(env, "a.jpg")
    one = edits.save_copy(conn, s, i, {"rotate": 90})
    marks.mark(conn, [row(env, one)["id"]], favorite=True, hidden=True)
    two = edits.save_copy(conn, s, i, {"rotate": 90})
    assert os.path.getsize(one) == os.path.getsize(two) and abs(os.path.getmtime(two) - MTIME) < 0.1
    marked = conn.execute(f"SELECT path FROM files WHERE {marks.KEY} IN (SELECT key FROM marks)").fetchall()
    assert [x["path"] for x in marked] == [one]


def test_date_from_a_name_that_reads_differently_now(env):
    src, i = add(env, "1634567890.jpg")  # only a date if it is the whole name
    out = edits.save_copy(env[1], env[0], i, {})
    assert row(env, src)["date_src"] == "filename" and row(env, out)["date_taken"] == row(env, src)["date_taken"]


def test_trusted_file_time_carries_over(env):
    s, conn, lib = env
    src, i = add(env, "a.jpg")
    conn.execute(f"INSERT INTO marks(key, trusted) SELECT {marks.KEY}, 1 FROM files")
    marks.apply_dates(conn)
    out = edits.save_copy(conn, s, i, {"light": 9})
    assert row(env, src)["date_src"] == row(env, out)["date_src"] == "file"
